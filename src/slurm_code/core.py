"""Core business logic for slurm-code CLI."""

import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from importlib import resources

from slurm_code.activation import (
    EnvError,
    EnvSpec,
    ResolvedEnv,
    login_install_script,
    node_prepare_script,
    parse_preflight,
    parse_seconds,
    preflight_script,
)

JOB_NAME_PREFIX = "sc-"
# Also match jobs created with the old prefix
_KNOWN_PREFIXES = ("sc-", "slurm-code-")


def run_command(command):
    """Run a shell command and return the output.

    Raises RuntimeError on non-zero exit code.
    """
    result = subprocess.run(  # noqa: UP022
        command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result.stdout.strip()


def run_remote(command, host="gdk"):
    """Run a command via SSH on the given host."""
    return run_command(f"ssh {host} '{command}'")


def run_remote_script(script: str, host: str = "gdk") -> subprocess.CompletedProcess:
    """Run a bash script on *host* (``ssh host bash -s``, script on stdin).

    Unlike :func:`run_remote`, nothing is wrapped in quotes, so arguments
    quoted with :func:`shlex.quote` inside the script arrive intact.
    """
    return subprocess.run(  # noqa: UP022
        ["ssh", host, "bash", "-s"],
        input=script,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def check_remote_directory(directory, host="gdk"):
    """Check if a directory exists on the remote server and return its expanded path.

    Returns the expanded absolute path if it exists, None otherwise.
    """
    result = subprocess.run(  # noqa: UP022
        f"ssh {host} 'realpath {directory}'",
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return None

    expanded_path = result.stdout.strip()

    test_result = subprocess.run(  # noqa: UP022
        f"ssh {host} 'test -d {expanded_path}'",
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if test_result.returncode == 0:
        return expanded_path
    return None


def derive_job_name(directory=None):
    """Derive a job name from a directory path, or from a timestamp if no directory.

    A short timestamp suffix ensures uniqueness when multiple jobs target
    the same directory.

    E.g. ~/projects/my-analysis -> sc-my-analysis-0318-1430
         None -> sc-20260302-143022
    """
    ts = datetime.now().strftime("%m%d-%H%M")
    if directory:
        basename = os.path.basename(directory.rstrip("/"))
        return f"{JOB_NAME_PREFIX}{basename}-{ts}"
    return f"{JOB_NAME_PREFIX}{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def build_sbatch_args(params) -> list[str]:
    """Build the sbatch argument list from a parameter dict.

    The dict may contain keys matching sbatch long-option names (underscores OK).
    Sets --chdir to the resolved directory if provided. Derives the job name from
    the directory basename (or a timestamp if no directory) unless an explicit
    job_name is provided. ``comment`` overrides the default ``--comment`` tag
    (it carries the environment to activate, see :mod:`slurm_code.activation`).
    """
    cmd_parts = ["sbatch"]

    directory = params.get("directory")
    if directory:
        cmd_parts.append(f"--chdir={directory}")

    job_name = params.get("job_name") or derive_job_name(directory)
    cmd_parts.append(f"--job-name={job_name}")
    # Tag the job so the shell env hook recognises it even with a custom name
    cmd_parts.append(f"--comment={params.get('comment') or JOB_COMMENT}")

    option_map = {
        "account": "--account",
        "cpus_per_task": "--cpus-per-task",
        "error": "--error",
        "ntasks": "--ntasks",
        "ntasks_per_node": "--ntasks-per-node",
        "nodes": "--nodes",
        "oom_kill_step": "--oom-kill-step",
        "partition": "--partition",
        "thread_spec": "--thread-spec",
        "walltime": "--time",
        "mem": "--mem",
        "mincpus": "--mincpus",
        "nodelist": "--nodelist",
        "exclude": "--exclude",
        "mem_per_cpu": "--mem-per-cpu",
        "cpus_per_gpu": "--cpus-per-gpu",
    }

    for key, flag in option_map.items():
        value = params.get(key)
        if value is not None:
            cmd_parts.append(f"{flag}={value}")

    bool_flags = {
        "no_requeue": "--no-requeue",
        "requeue": "--requeue",
        "use_min_nodes": "--use-min-nodes",
    }

    for key, flag in bool_flags.items():
        if params.get(key):
            cmd_parts.append(flag)

    cmd_parts.append("--wrap=sleep 6d")
    return cmd_parts


def build_sbatch_command(params) -> str:
    """The sbatch command line for *params*, quoted for a POSIX shell."""
    return shlex.join(build_sbatch_args(params))


def expand_node_list(nodelist):
    """Expand SLURM node list format to individual node names.

    Examples:
        "cn-1041" -> ["cn-1041"]
        "cn-[1041,1053-1055]" -> ["cn-1041", "cn-1053", "cn-1054", "cn-1055"]
        "cn-[1041],gn-[50-52]" -> ["cn-1041", "gn-50", "gn-51", "gn-52"]
    """
    nodes = []
    node_groups = []
    current = ""
    bracket_depth = 0

    for char in nodelist:
        if char == "[":
            bracket_depth += 1
            current += char
        elif char == "]":
            bracket_depth -= 1
            current += char
        elif char == "," and bracket_depth == 0:
            if current.strip():
                node_groups.append(current.strip())
            current = ""
        else:
            current += char

    if current.strip():
        node_groups.append(current.strip())

    for group in node_groups:
        match = re.match(r"^(\S+?)\[([^\]]+)\]$", group)
        if match:
            prefix = match.group(1)
            ranges = match.group(2)
            for part in ranges.split(","):
                part = part.strip()
                if "-" in part:
                    start, end = part.split("-", 1)
                    for num in range(int(start), int(end) + 1):
                        nodes.append(f"{prefix}{num}")
                else:
                    nodes.append(f"{prefix}{part}")
        else:
            nodes.append(group)

    return nodes


HOOK_SCRIPT = ".slurm-code-hook.sh"  # static env hook in ~, sourced from ~/.bashrc
HOOK_BASHRC_LINE = f"[ -f ~/{HOOK_SCRIPT} ] && . ~/{HOOK_SCRIPT}"
BASHRC_MARKER = "# Added by slurm-code for environment activation"
JOB_COMMENT = "slurm-code"  # sbatch --comment tag identifying slurm-code jobs

# Files written by slurm-code <= 0.1.32; removed by setup_env_hook().
LEGACY_SLURM_ENV_SCRIPT = ".slurm-code-slurm-env.sh"
LEGACY_LOADER_SCRIPT = ".slurm-code-env.sh"
LEGACY_PIXI_ENV_SCRIPT = ".slurm-code-pixi-env.sh"
# Sources the file from *any* directory a shell starts in -- unsafe.
LEGACY_PIXI_BASHRC_LINE = (
    f"[ -f {LEGACY_PIXI_ENV_SCRIPT} ] && source {LEGACY_PIXI_ENV_SCRIPT}"
)

_HOOK_EOF = "SLURM_CODE_HOOK_EOF"


_HOOK_VERSION_RE = re.compile(r"^# slurm-code-hook-version: (\d+)$", re.MULTILINE)


def load_env_hook() -> str:
    """Return the content of the static SLURM environment hook script."""
    return (
        resources.files("slurm_code")
        .joinpath("data/slurm-env-hook.sh")
        .read_text(encoding="utf-8")
    )


def hook_version(text: str) -> int:
    """The ``slurm-code-hook-version`` stamped in a hook script (0 if none)."""
    match = _HOOK_VERSION_RE.search(text)
    return int(match.group(1)) if match else 0


@dataclass
class HookSetup:
    """Outcome of :func:`setup_env_hook`."""

    ok: bool
    legacy_pixi_removed: bool = False  # DIRECTORY had an old .slurm-code-pixi-env.sh
    newer_kept: bool = False  # a newer hook was installed; left in place


def build_env_hook_setup_script(directory: str | None = None) -> str:
    """Build the remote bash script that installs the hook and removes legacy files.

    The script, run with ``bash -s`` on the remote host:

    1. Writes ``~/.slurm-code-hook.sh`` atomically (temp file + ``mv``), so a
       shell starting concurrently never sources a half-written file.
    2. Removes the legacy loader ``~/.slurm-code-env.sh`` and the per-project
       ``.slurm-code-slurm-env.sh`` file it points to.
    3. Removes ``<directory>/.slurm-code-slurm-env.sh`` and
       ``<directory>/.slurm-code-pixi-env.sh`` if *directory* is given
       (prints ``SC:legacy_pixi=1`` if the latter existed).

    A hook with a higher ``slurm-code-hook-version`` (installed by a newer
    slurm-code) is never replaced; the script then prints ``SC:newer=1``.
    """
    hook = load_env_hook()
    if _HOOK_EOF in hook:
        raise ValueError("Hook script must not contain the heredoc delimiter")
    if not hook.endswith("\n"):
        hook += "\n"
    version = hook_version(hook)
    lines = [
        "set -u",
        "umask 022",
        f"cur=$(sed -n 's/^# slurm-code-hook-version: \\([0-9][0-9]*\\)$/\\1/p' "
        f"\"$HOME/{HOOK_SCRIPT}\" 2>/dev/null | head -n 1)",
        f"if [ \"${{cur:-0}}\" -gt {version} ]; then",
        "    echo SC:newer=1",
        "else",
        f"tmp=\"$HOME/{HOOK_SCRIPT}.tmp.$$\"",
        f"if cat > \"$tmp\" <<'{_HOOK_EOF}'",
        hook + _HOOK_EOF,
        "then",
        f"    mv -f \"$tmp\" \"$HOME/{HOOK_SCRIPT}\" || {{ rm -f \"$tmp\"; exit 1; }}",
        "else",
        "    rm -f \"$tmp\"",
        "    exit 1",
        "fi",
        "fi",
        f"loader=\"$HOME/{LEGACY_LOADER_SCRIPT}\"",
        "if [ -f \"$loader\" ]; then",
        "    sed -n 's|^\\[ -f \\(.*/" + LEGACY_SLURM_ENV_SCRIPT.replace(".", "\\.")
        + "\\) \\].*|\\1|p' \"$loader\" |",
        "        while IFS= read -r f; do rm -f -- \"$f\"; done",
        "    rm -f -- \"$loader\"",
        "fi",
    ]
    if directory:
        base = directory.rstrip("/") + "/"
        pixi_file = shlex.quote(base + LEGACY_PIXI_ENV_SCRIPT)
        lines += [
            f"rm -f -- {shlex.quote(base + LEGACY_SLURM_ENV_SCRIPT)}",
            f"if [ -f {pixi_file} ]; then rm -f -- {pixi_file} && echo SC:legacy_pixi=1; fi",
        ]
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def setup_env_hook(directory: str | None = None, host: str = "gdk") -> HookSetup:
    """Install the static env hook on the remote and remove legacy env files.

    The hook (``~/.slurm-code-hook.sh``) looks up the slurm-code job running
    on the current node each time an interactive shell starts (SLURM
    variables and environment activation), so no job-specific state is ever
    written to disk. It is identical for every job; rewriting it on each
    submit/reconnect just keeps it up to date.
    """
    result = run_remote_script(build_env_hook_setup_script(directory), host)
    out = result.stdout.splitlines()
    return HookSetup(
        ok=result.returncode == 0,
        legacy_pixi_removed="SC:legacy_pixi=1" in out,
        newer_kept="SC:newer=1" in out,
    )


def run_preflight(
    spec: EnvSpec, directory: str, host: str = "gdk", conda_exe: str | None = None
) -> ResolvedEnv:
    """Check the requested environment on the login node, before ``sbatch``.

    Changes nothing on the cluster. Raises EnvError with a user-facing
    message if the environment cannot be used.
    """
    result = run_remote_script(preflight_script(spec, directory, conda_exe), host)
    if result.returncode != 0:
        msg = result.stderr.strip() or f"checking the {spec.describe()} failed"
        raise EnvError(msg)
    return parse_preflight(spec, directory, result.stdout)


def install_env_on_login(resolved: ResolvedEnv, host: str = "gdk") -> str | None:
    """Install a pixi environment on the login node (no-op for conda/uv).

    Returns None on success, else the tail of pixi's error output.
    """
    if resolved.spec.kind != "pixi":
        return None
    result = run_remote_script(login_install_script(resolved), host)
    if result.returncode == 0:
        return None
    lines = result.stderr.strip().splitlines()
    return "\n".join(lines[-15:]) or "pixi install failed"


def prepare_env_on_node(resolved: ResolvedEnv, node: str) -> int | None:
    """Install (pixi) and warm up the environment on the allocated node.

    Returns the seconds it took. Raises EnvError on failure.
    """
    result = run_remote_script(node_prepare_script(resolved), node)
    if result.returncode != 0:
        msg = result.stderr.strip().splitlines()
        raise EnvError("\n".join(msg[-15:]) or f"preparing the {resolved.spec.describe()} failed")
    return parse_seconds(result.stdout)


def get_job_comment(jobid: str, host: str = "gdk") -> str:
    """The comment of a job ('' if unknown)."""
    result = run_remote_script(f"squeue -h -j {shlex.quote(str(jobid))} -o %k\n", host)
    comment = result.stdout.strip() if result.returncode == 0 else ""
    return "" if comment == "(null)" else comment


def set_job_comment(jobid: str, comment: str, host: str = "gdk") -> None:
    """Replace a running job's comment (allowed for the job's owner)."""
    script = shlex.join(["scontrol", "update", f"JobId={jobid}", f"Comment={comment}"]) + "\n"
    result = run_remote_script(script, host)
    if result.returncode != 0:
        raise RuntimeError(
            f"Could not update the comment of job {jobid}: "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )


def cancel_job(jobid: str, host: str = "gdk") -> None:
    """Cancel one job."""
    run_remote_script(f"scancel {shlex.quote(str(jobid))}\n", host)


# ---------------------------------------------------------------------------
# ~/.bashrc on the cluster
# ---------------------------------------------------------------------------

def read_remote_bashrc(host: str = "gdk") -> bytes:
    """Content of ~/.bashrc on the remote (b'' if it does not exist)."""
    result = subprocess.run(  # noqa: UP022
        ["ssh", host, "cat ~/.bashrc 2>/dev/null || true"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Could not read ~/.bashrc on {host}")
    return result.stdout


def has_hook_line(bashrc: bytes) -> bool:
    """Whether ~/.bashrc already mentions the env hook (also if commented out,
    which is taken as the user's choice)."""
    return HOOK_SCRIPT.encode() in bashrc


def remove_legacy_pixi_lines(bashrc: bytes) -> tuple[bytes, int]:
    """Remove the unsafe relative pixi line(s) written by slurm-code <= 0.1.32.

    Only lines that are exactly that line (ignoring surrounding whitespace)
    are removed; commented-out copies are left alone. The "Added by
    slurm-code" marker comment above it is removed too when nothing from
    slurm-code follows it any more. Returns (new content, number removed).
    """
    target = LEGACY_PIXI_BASHRC_LINE.encode()
    marker = BASHRC_MARKER.encode()
    lines = bashrc.splitlines(keepends=True)
    kept = [ln for ln in lines if ln.strip() != target]
    removed = len(lines) - len(kept)
    if not removed:
        return bashrc, 0
    result = []
    for i, ln in enumerate(kept):
        if ln.strip() == marker:
            nxt = kept[i + 1] if i + 1 < len(kept) else b""
            if b".slurm-code-" not in nxt:
                continue
        result.append(ln)
    return b"".join(result), removed


def write_remote_bashrc(content: bytes, host: str = "gdk") -> None:
    """Replace ~/.bashrc on the remote, keeping a backup.

    Writes through a symlinked ~/.bashrc (``cat >``, not ``mv``/``sed -i``).
    """
    subprocess.run(  # noqa: UP022
        ["ssh", host, "cp -p ~/.bashrc ~/.bashrc.slurm-code.bak && cat > ~/.bashrc"],
        input=content,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )


def add_bashrc_lines(lines, host="gdk"):
    """Append the given slurm-code lines to ~/.bashrc on the remote."""
    snippet = f"\n{BASHRC_MARKER}\n" + "".join(f"{line}\n" for line in lines)
    subprocess.run(  # noqa: UP022
        ["ssh", host, "cat >> ~/.bashrc"],
        input=snippet,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )


def submit_and_wait_for_job(sbatch_args, host="gdk") -> tuple[str, str]:
    """Submit a SLURM job and wait for it to start running.

    *sbatch_args* is the argument list from :func:`build_sbatch_args`.
    Returns ``(jobid, first allocated node)``.
    Raises RuntimeError if submission fails or no nodes are found.
    """
    result = run_remote_script(shlex.join(sbatch_args) + "\n", host)
    if result.returncode != 0:
        raise RuntimeError(
            f"sbatch failed: {result.stderr.strip() or result.stdout.strip()}"
        )
    jobid = result.stdout.split()[-1]
    print(f"Slurm job id: {jobid}")

    is_running = ""
    while not is_running:
        time.sleep(5)
        is_running = run_remote(f"squeue -j {jobid} -t RUNNING -h", host)

    nodelist = run_remote(f"squeue -j {jobid} -h -o %N", host)
    nodes = expand_node_list(nodelist)

    if not nodes:
        raise RuntimeError(f"No nodes found for job {jobid}")

    node = nodes[0]
    print(f"Job allocated to node(s): {', '.join(nodes)}")

    # Remove any stale host key before checking connectivity, so that
    # the StrictHostKeyChecking=accept-new probe adds the current key
    # and VSCode won't prompt about a changed fingerprint.
    clear_host_key(node)

    # Wait for SSH on the node to become reachable.
    # We connect locally (relying on ProxyJump in ~/.ssh/config) so that
    # StrictHostKeyChecking=accept-new populates the *local* known_hosts —
    # preventing VSCode from prompting for the host fingerprint.
    print(f"Waiting for {node} to accept SSH connections...")
    for _ in range(12):
        result = subprocess.run(  # noqa: UP022
            f"ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new {node} true",
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode == 0:
            break
        time.sleep(5)

    return jobid, node


def clear_host_key(node):
    """Remove a stale SSH host key for a compute node.

    Compute nodes get reimaged frequently, so their host keys change.
    Clearing the old key avoids an interactive fingerprint mismatch prompt
    when VSCode connects.
    """
    subprocess.run(  # noqa: UP022
        ["ssh-keygen", "-R", node],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def open_vscode(node, directory=None):
    """Open VSCode connected to a remote node via SSH.

    If directory is given, opens that folder. Otherwise opens the VSCode
    welcome screen on the remote node.
    """
    if directory:
        vscode_uri = f"vscode-remote://ssh-remote+{node}{directory}"
        run_command(f"code --folder-uri '{vscode_uri}'")
    else:
        run_command(f"code --remote ssh-remote+{node}")


def _is_managed_job(name):
    """Check if a job name was created by slurm-code."""
    return any(name.startswith(p) for p in _KNOWN_PREFIXES)


def list_managed_jobs(host="gdk", all_states=False):
    """List slurm-code managed jobs using sacct.

    Uses sacct with a pipe delimiter to reliably parse output.
    Matches jobs whose name starts with any known prefix (sc-, slurm-code-).
    Returns a list of dicts with keys: jobid, name, partition, reqmem,
    reqcpus, timelimit, elapsed, state.
    """
    states = "RUNNING,PENDING" if all_states else "RUNNING"
    cmd = (
        f"sacct -X --state={states} --parsable2 "
        f'--format="jobid,jobname%30,partition,ReqMem,ReqCPUS,timelimit,elapsed,state"'
    )
    try:
        output = run_remote(cmd, host)
    except RuntimeError:
        return []

    if not output:
        return []

    jobs = []
    lines = output.strip().splitlines()
    # --parsable2 includes a header line; skip it
    for line in lines[1:]:
        parts = line.split("|")
        if len(parts) < 8:
            continue
        name = parts[1].strip()
        if not _is_managed_job(name):
            continue
        jobs.append(
            {
                "jobid": parts[0].strip(),
                "name": name,
                "partition": parts[2].strip(),
                "reqmem": parts[3].strip(),
                "reqcpus": parts[4].strip(),
                "timelimit": parts[5].strip(),
                "elapsed": parts[6].strip(),
                "state": parts[7].strip(),
            }
        )
    return jobs


def get_job_node(jobid, host="gdk"):
    """Get the node list for a running job via squeue."""
    try:
        return run_remote(f"squeue -j {jobid} -h -o %N", host)
    except RuntimeError:
        return None


def cancel_managed_jobs(host="gdk", job_id=None, job_name=None, cancel_all=False):
    """Cancel slurm-code managed jobs.

    Exactly one of job_id, job_name, or cancel_all must be specified.
    """
    if job_id:
        run_remote(f"scancel {job_id}", host)
        print(f"Cancelled job {job_id}")
    elif job_name:
        # If user passed a bare name without any known prefix, add the current one
        if not _is_managed_job(job_name):
            job_name = f"{JOB_NAME_PREFIX}{job_name}"
        # Names now include a timestamp suffix, so match by prefix
        jobs = list_managed_jobs(host, all_states=True)
        matches = [j for j in jobs if j["name"].startswith(job_name)]
        if not matches:
            raise RuntimeError(f"No jobs found matching '{job_name}'")
        match_ids = " ".join(j["jobid"] for j in matches)
        run_remote(f"scancel {match_ids}", host)
        print(f"Cancelled {len(matches)} job(s) matching '{job_name}'")
    elif cancel_all:
        jobs = list_managed_jobs(host, all_states=True)
        if not jobs:
            print("No slurm-code jobs to cancel.")
            return
        job_ids = " ".join(j["jobid"] for j in jobs)
        run_remote(f"scancel {job_ids}", host)
        print(f"Cancelled {len(jobs)} slurm-code job(s)")
    else:
        raise ValueError("Must specify job_id, job_name, or cancel_all")
