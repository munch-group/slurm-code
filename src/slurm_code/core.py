"""Core business logic for slurm-code CLI."""

import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from importlib import resources
from typing import Optional

JOB_NAME_PREFIX = "sc-"
# Also match jobs created with the old prefix
_KNOWN_PREFIXES = ("sc-", "slurm-code-")


def run_command(command):
    """Run a shell command and return the output.

    Raises RuntimeError on non-zero exit code.
    """
    result = subprocess.run(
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


def check_remote_directory(directory, host="gdk"):
    """Check if a directory exists on the remote server and return its expanded path.

    Returns the expanded absolute path if it exists, None otherwise.
    """
    result = subprocess.run(
        f"ssh {host} 'realpath {directory}'",
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return None

    expanded_path = result.stdout.strip()

    test_result = subprocess.run(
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


def build_sbatch_command(params):
    """Build sbatch command from a parameter dict.

    The dict may contain keys matching sbatch long-option names (underscores OK).
    Sets --chdir to the resolved directory if provided. Derives the job name from
    the directory basename (or a timestamp if no directory) unless an explicit
    job_name is provided.
    """
    cmd_parts = ["sbatch"]

    directory = params.get("directory")
    if directory:
        cmd_parts.append(f"--chdir={directory}")

    job_name = params.get("job_name") or derive_job_name(directory)
    cmd_parts.append(f"--job-name={job_name}")
    # Tag the job so the shell env hook recognises it even with a custom name
    cmd_parts.append(f"--comment={JOB_COMMENT}")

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

    cmd_parts.append('--wrap="sleep 6d"')
    return " ".join(cmd_parts)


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


PIXI_ENV_SCRIPT = ".slurm-code-pixi-env.sh"
HOOK_SCRIPT = ".slurm-code-hook.sh"  # static env hook in ~, sourced from ~/.bashrc
HOOK_BASHRC_LINE = f"[ -f ~/{HOOK_SCRIPT} ] && . ~/{HOOK_SCRIPT}"
PIXI_BASHRC_LINE = f"[ -f {PIXI_ENV_SCRIPT} ] && source {PIXI_ENV_SCRIPT}"
JOB_COMMENT = "slurm-code"  # sbatch --comment tag identifying slurm-code jobs

# Files written by slurm-code <= 0.1.32; removed by setup_env_hook().
LEGACY_SLURM_ENV_SCRIPT = ".slurm-code-slurm-env.sh"
LEGACY_LOADER_SCRIPT = ".slurm-code-env.sh"

_HOOK_EOF = "SLURM_CODE_HOOK_EOF"


def load_env_hook() -> str:
    """Return the content of the static SLURM environment hook script."""
    return (
        resources.files("slurm_code")
        .joinpath("data/slurm-env-hook.sh")
        .read_text(encoding="utf-8")
    )


def build_env_hook_setup_script(directory: Optional[str] = None) -> str:
    """Build the remote bash script that installs the hook and removes legacy files.

    The script, run with ``bash -s`` on the remote host:

    1. Writes ``~/.slurm-code-hook.sh`` atomically (temp file + ``mv``), so a
       shell starting concurrently never sources a half-written file.
    2. Removes the legacy loader ``~/.slurm-code-env.sh`` and the per-project
       ``.slurm-code-slurm-env.sh`` file it points to.
    3. Removes ``<directory>/.slurm-code-slurm-env.sh`` if *directory* is given.
    """
    hook = load_env_hook()
    if _HOOK_EOF in hook:
        raise ValueError("Hook script must not contain the heredoc delimiter")
    if not hook.endswith("\n"):
        hook += "\n"
    lines = [
        "set -u",
        "umask 022",
        f"tmp=\"$HOME/{HOOK_SCRIPT}.tmp.$$\"",
        f"if cat > \"$tmp\" <<'{_HOOK_EOF}'",
        hook + _HOOK_EOF,
        "then",
        f"    mv -f \"$tmp\" \"$HOME/{HOOK_SCRIPT}\" || {{ rm -f \"$tmp\"; exit 1; }}",
        "else",
        "    rm -f \"$tmp\"",
        "    exit 1",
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
        lines.append(
            f"rm -f -- {shlex.quote(directory.rstrip('/') + '/' + LEGACY_SLURM_ENV_SCRIPT)}"
        )
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def setup_env_hook(directory: Optional[str] = None, host: str = "gdk") -> bool:
    """Install the static SLURM env hook on the remote and remove legacy env files.

    The hook (``~/.slurm-code-hook.sh``) looks up the slurm-code job running
    on the current node each time an interactive shell starts, so no
    job-specific state is ever written to disk. It is identical for every
    job; rewriting it on each submit/reconnect just keeps it up to date.

    Returns True on success, False on failure.
    """
    result = subprocess.run(
        ["ssh", host, "bash", "-s"],
        input=build_env_hook_setup_script(directory),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.returncode == 0


def setup_pixi_env(node, directory, host="gdk"):
    """Set up pixi environment activation for a project directory.

    Runs ``pixi shell-hook`` on the login host (which shares the home
    filesystem with compute nodes) and writes the output to
    ``<directory>/.slurm-code-pixi-env.sh``.

    Returns True on success, False on failure.
    """
    # Run pixi shell-hook on the login host — pixi is installed there and
    # the home filesystem is shared with compute nodes.
    # Use the default pixi install path since non-interactive SSH sessions
    # may not have ~/.pixi/bin on PATH.
    result = subprocess.run(
        f"ssh {host} 'cd {directory} && $HOME/.pixi/bin/pixi shell-hook --shell bash'",
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return False

    hook_script = result.stdout.strip()
    if not hook_script:
        return False

    # Write the activation script into the project directory
    script_path = f"{directory}/{PIXI_ENV_SCRIPT}"
    write_cmd = f"ssh {host} 'cat > {script_path}'"
    write_result = subprocess.run(
        write_cmd,
        shell=True,
        input=hook_script + "\n",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return write_result.returncode == 0


def missing_bashrc_lines(host="gdk", include_pixi=False):
    """Return the slurm-code lines that are missing from ~/.bashrc on the remote.

    Always checks for the SLURM env hook line; checks for the pixi line only
    if *include_pixi* is true. Lines are returned in the order they should be
    appended.
    """
    wanted = [(HOOK_SCRIPT, HOOK_BASHRC_LINE)]
    if include_pixi:
        wanted.append((PIXI_ENV_SCRIPT, PIXI_BASHRC_LINE))
    missing = []
    for marker, line in wanted:
        result = subprocess.run(
            f"ssh {host} 'grep -qF {marker} ~/.bashrc'",
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            missing.append(line)
    return missing


def add_bashrc_lines(lines, host="gdk"):
    """Append the given slurm-code lines to ~/.bashrc on the remote.

    The env hook line sources ``~/.slurm-code-hook.sh`` (SLURM variables in
    every interactive shell on a job node). The pixi line uses a relative
    path so it only activates when the shell starts in the project directory.
    """
    snippet = "\n# Added by slurm-code for environment activation\n" + "".join(
        f"{line}\n" for line in lines
    )
    cmd = f"ssh {host} 'cat >> ~/.bashrc'"
    subprocess.run(
        cmd,
        shell=True,
        input=snippet,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )


def submit_and_wait_for_job(sbatch_cmd, host="gdk", pixi_dir=None):
    """Submit a SLURM job and wait for it to start running.

    If *pixi_dir* is given, sets up pixi environment activation on the
    allocated node after SSH connectivity is confirmed.

    Returns the first allocated node name.
    Raises RuntimeError if no nodes are found.
    """
    output = run_remote(sbatch_cmd, host)
    jobid = output.split()[-1]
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
        result = subprocess.run(
            f"ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new {node} true",
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if result.returncode == 0:
            break
        time.sleep(5)

    if pixi_dir:
        print(f"Setting up pixi environment from {pixi_dir}...")
        if not setup_pixi_env(node, pixi_dir, host):
            print(
                "Warning: Failed to set up pixi environment. "
                "Check that pixi is installed and the directory contains a pixi project."
            )

    return node


def clear_host_key(node):
    """Remove a stale SSH host key for a compute node.

    Compute nodes get reimaged frequently, so their host keys change.
    Clearing the old key avoids an interactive fingerprint mismatch prompt
    when VSCode connects.
    """
    subprocess.run(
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
