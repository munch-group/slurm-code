"""Tests for the SLURM environment hook (src/slurm_code/data/slurm-env-hook.sh).

The hook is sourced in a real bash with fake ``squeue``/``scontrol``/``timeout``
executables on PATH. Every available bash (macOS /bin/bash 3.2, the bash on
PATH, and ``$SLURM_CODE_TEST_BASH``) is tested, because the hook must work
with old local bash as well as the cluster's modern bash.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOOK = REPO / "src" / "slurm_code" / "data" / "slurm-env-hook.sh"
FIXTURE = (Path(__file__).parent / "fixtures" / "scontrol_show_job.txt").read_text().strip()

# Real `scontrol -o show job` output from GenomeDK (anonymised): a 1-CPU,
# --mem-per-cpu=1g job named sc-envcheck-test with WorkDir=/home/user.
FIXTURE_EXPECTED = {
    "VS_SLURM_JOB_ID": "11505765",
    "VS_SLURM_JOB_PARTITION": "short",
    "VS_SLURM_JOB_ACCOUNT": "user",
    "VS_SLURM_JOB_NUM_NODES": "1",
    "VS_SLURM_CPUS_ON_NODE": "1",
    "VS_SLURM_JOB_NODELIST": "cn-1042",
    "VS_SLURM_TIMELIMIT": "00:10:00",
    "VS_SLURM_CPUS_PER_TASK": "1",
    "VS_SLURM_NTASKS": "1",
    "VS_SLURM_MEM_PER_CPU": "1024",
}


def _bash_candidates() -> list[str]:
    paths = ["/bin/bash", shutil.which("bash"), os.environ.get("SLURM_CODE_TEST_BASH")]
    seen, result = set(), []
    for p in paths:
        if p and os.path.exists(p):
            real = os.path.realpath(p)
            if real not in seen:
                seen.add(real)
                result.append(p)
    return result


BASHES = _bash_candidates()


def scontrol_line(jobid: str, **overrides: str) -> str:
    """Fixture line with JobId and other ``Key=Value`` fields replaced."""
    tokens = FIXTURE.split(" ")
    overrides = {"JobId": jobid, **overrides}
    out = []
    for tok in tokens:
        key = tok.split("=", 1)[0]
        if key in overrides:
            val = overrides.pop(key)
            if val is None:
                continue
            tok = f"{key}={val}"
        out.append(tok)
    out.extend(f"{k}={v}" for k, v in overrides.items() if v is not None)
    return " ".join(out)


def _write_exe(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Cluster:
    """Fake SLURM commands in a temporary bin directory."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.jobs = tmp / "jobs"
        self.jobs.mkdir()
        self.log = tmp / "calls.log"
        self.log.touch()
        self.squeue_out = tmp / "squeue.out"
        self.squeue_out.write_text("")
        _write_exe(
            self.bin / "squeue",
            "#!/bin/sh\n"
            f'echo "squeue $*" >> "{self.log}"\n'
            '[ -n "${FAKE_SQUEUE_SLEEP:-}" ] && exec sleep "$FAKE_SQUEUE_SLEEP"\n'
            '[ -n "${FAKE_SQUEUE_RC:-}" ] && exit "$FAKE_SQUEUE_RC"\n'
            f'cat "{self.squeue_out}"\n',
        )
        _write_exe(
            self.bin / "scontrol",
            "#!/bin/sh\n"
            f'echo "scontrol $*" >> "{self.log}"\n'
            'id="$4"\n'
            f'[ -f "{self.jobs}/$id" ] || exit 1\n'
            f'cat "{self.jobs}/$id"\n',
        )
        # macOS has no `timeout`; emulate it (alarm survives exec).
        _write_exe(
            self.bin / "timeout",
            "#!/usr/bin/perl\nmy @a = @ARGV; shift @a if $a[0] eq '--foreground';\n"
            "my $t = shift @a; alarm $t; exec @a or exit 127;\n",
        )

    def add_job(self, jobid: str, workdir: str, name: str | None = None,
                comment: str = "slurm-code", **scontrol: str) -> None:
        name = name or f"sc-{os.path.basename(workdir.rstrip('/')) or 'root'}"
        with self.squeue_out.open("a") as f:
            f.write(f"{jobid}\t{comment}\t{name}\t{workdir}\n")
        (self.jobs / jobid).write_text(
            scontrol_line(jobid, JobName=name.replace(" ", "_"), WorkDir=workdir, **scontrol) + "\n"
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def run(self, bash: str, cwd: Path, pre: str = "", env: dict[str, str] | None = None,
            interactive: bool = True, timeout: float = 30) -> Result:
        out = self.tmp / "hook.out"
        err = self.tmp / "hook.err"
        script = (
            f"{pre}\n"
            f'. "{HOOK}" > "{out}" 2> "{err}"\n'
            'echo "RC=$?"\n'
            "env | grep '^VS_SLURM_' | sort\n"
            "echo '--LEFTOVER--'\n"
            "declare -F | grep -i _sc_\n"
            "compgen -v _sc_\n"
            "shopt nocasematch\n"
        )
        base_env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.tmp),
            "USER": "user",
            "TERM": "dumb",
        }
        base_env.update(env or {})
        args = [bash, "--norc", "--noprofile"] + (["-i"] if interactive else []) + ["-c", script]
        proc = subprocess.run(args, cwd=cwd, env=base_env, stdin=subprocess.DEVNULL,  # noqa: UP022
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=timeout)
        return Result(proc, out.read_text() if out.exists() else "",
                      err.read_text() if err.exists() else "")


class Result:
    def __init__(self, proc, hook_out: str, hook_err: str):
        self.proc = proc
        self.hook_out = hook_out
        self.hook_err = hook_err
        lines = proc.stdout.splitlines()
        self.rc_line = next((l for l in lines if l.startswith("RC=")), None)  # noqa: E741
        sep = lines.index("--LEFTOVER--") if "--LEFTOVER--" in lines else len(lines)
        self.vars = dict(l.split("=", 1) for l in lines[:sep] if l.startswith("VS_SLURM_"))  # noqa: E741
        self.leftover = [l for l in lines[sep + 1:] if "_sc_" in l]  # noqa: E741
        self.nocasematch = next((l for l in lines[sep + 1:] if l.startswith("nocasematch")), "")  # noqa: E741

    def assert_clean(self) -> None:
        assert self.rc_line == "RC=0", self.proc.stdout + self.proc.stderr
        assert self.hook_out == ""
        assert self.hook_err == ""
        assert self.leftover == []


@pytest.fixture(params=BASHES)
def bash(request) -> str:
    return request.param


@pytest.fixture
def cluster(tmp_path: Path) -> Cluster:
    return Cluster(tmp_path)


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "projects" / "proj"
    p.mkdir(parents=True)
    return p.resolve()


# --------------------------------------------------------------------------
# Basic behaviour
# --------------------------------------------------------------------------

def test_single_job_exports_all_vars(bash, cluster, proj):
    cluster.add_job("11505765", str(proj), name="sc-proj-1205-1022")
    r = cluster.run(bash, proj)
    r.assert_clean()
    expected = dict(FIXTURE_EXPECTED, VS_SLURM_JOB_NAME="sc-proj-1205-1022",
                    VS_SLURM_SUBMIT_DIR=str(proj))
    assert r.vars == expected


def test_single_job_used_when_cwd_outside_workdir(bash, cluster, proj, tmp_path):
    cluster.add_job("101", str(proj))
    r = cluster.run(bash, tmp_path)
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "101"


def test_squeue_invocation(bash, cluster, proj):
    cluster.add_job("101", str(proj))
    cluster.run(bash, proj).assert_clean()
    squeue_calls = [c for c in cluster.calls() if c.startswith("squeue")]
    assert squeue_calls == ["squeue -h --me -t R -w localhost -o %i\t%k\t%j\t%Z"]
    assert "scontrol -o show job 101" in cluster.calls()


@pytest.mark.parametrize("value,expected", [
    ("8G", "8192"), ("8g", "8192"), ("512M", "512"), ("512", "512"),
    ("1T", "1048576"), ("08G", "8192"), ("7.5G", None),
])
def test_mem_per_cpu_conversion(bash, cluster, proj, value, expected):
    cluster.add_job("101", str(proj), MinMemoryCPU=value)
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert r.vars.get("VS_SLURM_MEM_PER_CPU") == expected


def test_mem_per_node_job_has_no_mem_per_cpu(bash, cluster, proj):
    cluster.add_job("101", str(proj), MinMemoryCPU=None, MinMemoryNode="16G")
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert "VS_SLURM_MEM_PER_CPU" not in r.vars
    assert r.vars["VS_SLURM_JOB_ID"] == "101"


def test_multinode_job(bash, cluster, proj):
    cluster.add_job("101", str(proj), NodeList="cn-[1041,1053-1055]", NumNodes="4",
                    NumCPUs="16")
    r = cluster.run(bash, proj)
    assert r.vars["VS_SLURM_JOB_NODELIST"] == "cn-[1041,1053-1055]"
    assert r.vars["VS_SLURM_JOB_NUM_NODES"] == "4"
    assert r.vars["VS_SLURM_CPUS_ON_NODE"] == "16"


def test_reqnodelist_does_not_shadow_nodelist(bash, cluster, proj):
    cluster.add_job("101", str(proj), ReqNodeList="cn-9", ExcNodeList="cn-8")
    r = cluster.run(bash, proj)
    assert r.vars["VS_SLURM_JOB_NODELIST"] == "cn-1042"


# --------------------------------------------------------------------------
# Job selection
# --------------------------------------------------------------------------

def test_cwd_selects_job_among_several(bash, cluster, tmp_path):
    a = (tmp_path / "a").resolve(); a.mkdir()  # noqa: E702
    b = (tmp_path / "b").resolve(); b.mkdir()  # noqa: E702
    cluster.add_job("201", str(a))
    cluster.add_job("202", str(b))
    assert cluster.run(bash, a).vars["VS_SLURM_JOB_ID"] == "201"
    assert cluster.run(bash, b).vars["VS_SLURM_JOB_ID"] == "202"


def test_cwd_in_subdirectory(bash, cluster, tmp_path):
    a = (tmp_path / "a").resolve(); (a / "sub" / "deeper").mkdir(parents=True)  # noqa: E702
    b = (tmp_path / "b").resolve(); b.mkdir()  # noqa: E702
    cluster.add_job("201", str(a))
    cluster.add_job("202", str(b))
    assert cluster.run(bash, a / "sub" / "deeper").vars["VS_SLURM_JOB_ID"] == "201"


def test_longest_workdir_wins(bash, cluster, tmp_path):
    home = tmp_path.resolve()
    p = (tmp_path / "proj").resolve(); p.mkdir()  # noqa: E702
    cluster.add_job("201", str(home))   # e.g. job submitted without DIRECTORY
    cluster.add_job("202", str(p))
    assert cluster.run(bash, p).vars["VS_SLURM_JOB_ID"] == "202"
    assert cluster.run(bash, home).vars["VS_SLURM_JOB_ID"] == "201"


def test_sibling_prefix_is_not_a_match(bash, cluster, tmp_path):
    proj = (tmp_path / "proj").resolve(); proj.mkdir()  # noqa: E702
    proj2 = (tmp_path / "proj2").resolve(); proj2.mkdir()  # noqa: E702
    other = (tmp_path / "other").resolve(); other.mkdir()  # noqa: E702
    cluster.add_job("201", str(proj))
    cluster.add_job("202", str(other))
    # cwd proj2 matches neither job; two candidates -> ambiguous -> nothing
    r = cluster.run(bash, proj2)
    r.assert_clean()
    assert r.vars == {}


def test_ambiguous_without_match_sets_nothing(bash, cluster, tmp_path):
    a = (tmp_path / "a").resolve(); a.mkdir()  # noqa: E702
    b = (tmp_path / "b").resolve(); b.mkdir()  # noqa: E702
    c = (tmp_path / "c").resolve(); c.mkdir()  # noqa: E702
    cluster.add_job("201", str(a))
    cluster.add_job("202", str(b))
    r = cluster.run(bash, c)
    r.assert_clean()
    assert r.vars == {}


def test_tie_on_same_workdir_sets_nothing(bash, cluster, proj):
    cluster.add_job("201", str(proj), name="sc-proj-1205-1000")
    cluster.add_job("202", str(proj), name="sc-proj-1205-1100")
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert r.vars == {}


def test_root_workdir(bash, cluster, proj):
    cluster.add_job("201", "/")
    cluster.add_job("202", "/nonexistent/elsewhere")
    assert cluster.run(bash, proj).vars["VS_SLURM_JOB_ID"] == "201"


def test_workdir_with_spaces_and_glob_chars(bash, cluster, tmp_path):
    weird = (tmp_path / "my proj [x]*?").resolve(); weird.mkdir()  # noqa: E702
    other = (tmp_path / "my proj x").resolve(); other.mkdir()  # noqa: E702
    cluster.add_job("201", str(weird), name="sc-my proj [x]*?-1205")
    cluster.add_job("202", str(other))
    r = cluster.run(bash, weird)
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"
    assert r.vars["VS_SLURM_SUBMIT_DIR"] == str(weird)
    assert r.vars["VS_SLURM_JOB_NAME"] == "sc-my proj [x]*?-1205"
    # The glob characters must not make "my proj x" match the other pattern
    assert cluster.run(bash, other).vars["VS_SLURM_JOB_ID"] == "202"


def test_custom_name_recognised_by_comment(bash, cluster, proj):
    cluster.add_job("201", str(proj), name="my-analysis", comment="slurm-code")
    assert cluster.run(bash, proj).vars["VS_SLURM_JOB_ID"] == "201"


@pytest.mark.parametrize("name", ["sc-proj-0318-1430", "slurm-code-proj"])
def test_legacy_untagged_job_recognised_by_prefix(bash, cluster, proj, name):
    cluster.add_job("201", str(proj), name=name, comment="(null)")
    assert cluster.run(bash, proj).vars["VS_SLURM_JOB_ID"] == "201"


def test_non_slurm_code_job_ignored(bash, cluster, proj):
    cluster.add_job("201", str(proj), name="my-batch-job", comment="(null)")
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert r.vars == {}
    assert not any(c.startswith("scontrol") for c in cluster.calls())


# --------------------------------------------------------------------------
# Guards
# --------------------------------------------------------------------------

def test_non_interactive_does_nothing(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, interactive=False)
    r.assert_clean()
    assert r.vars == {}
    assert cluster.calls() == []


def test_opt_out(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env={"SLURM_CODE_NO_ENV": "1"})
    r.assert_clean()
    assert r.vars == {}
    assert cluster.calls() == []


def test_inside_job_step_untouched(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env={"SLURM_JOB_ID": "999", "VS_SLURM_JOB_ID": "201"})
    r.assert_clean()
    assert r.vars == {"VS_SLURM_JOB_ID": "201"}
    assert cluster.calls() == []


def _fake_parent(tmp: Path, *argv: str) -> dict[str, str]:
    """Env making the hook see *argv* as its parent's /proc cmdline (the
    bash under test is a direct child of this Python process)."""
    proc = tmp / "proc"
    d = proc / str(os.getpid())
    d.mkdir(parents=True, exist_ok=True)
    (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
    return {"_SLURM_CODE_PROC": str(proc)}


@pytest.mark.parametrize("argv", [
    ("pixi", "shell"),
    ("/home/user/.pixi/bin/pixi", "shell", "-e", "cuda"),
    ("pixi", "s"),
    ("pixi", "-v", "--color", "always", "shell"),
    ("pixi", "--color=never", "-q", "shell", "--manifest-path", "/x/pixi.toml"),
])
def test_pixi_shell_child_skips_hook(bash, cluster, proj, tmp_path, argv):
    # `pixi shell` waits only 3 s for the prompt: no squeue/scontrol, and the
    # VS_SLURM_* inherited from the parent shell are kept as they are.
    cluster.add_job("201", str(proj))
    env = _fake_parent(tmp_path, *argv)
    env["VS_SLURM_JOB_ID"] = "201"
    r = cluster.run(bash, proj, env=env)
    r.assert_clean()
    assert r.vars == {"VS_SLURM_JOB_ID": "201"}
    assert cluster.calls() == []


@pytest.mark.parametrize("argv", [
    ("pixi", "run", "bash", "-i"),
    ("pixi", "--color", "shell", "run", "bash"),  # "shell" is --color's value
    ("pixi-shell",),
    ("python", "shell"),
    ("/usr/bin/bash", "-i"),
    (),
])
def test_other_parents_run_hook(bash, cluster, proj, tmp_path, argv):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env=_fake_parent(tmp_path, *argv))
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"


def test_missing_proc_runs_hook(bash, cluster, proj, tmp_path):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env={"_SLURM_CODE_PROC": str(tmp_path / "noproc")})
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"


def test_stale_inherited_vars_are_replaced(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env={"VS_SLURM_JOB_ID": "old", "VS_SLURM_NTASKS": "99",
                                     "VS_SLURM_SOMETHING_OLD": "x"})
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"
    assert r.vars["VS_SLURM_NTASKS"] == "1"
    assert "VS_SLURM_SOMETHING_OLD" not in r.vars


def test_stale_inherited_vars_cleared_when_no_job(bash, cluster, proj):
    r = cluster.run(bash, proj, env={"VS_SLURM_JOB_ID": "old"})
    r.assert_clean()
    assert r.vars == {}


def test_vscode_env_resolution_gets_no_vars(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env={"VSCODE_RESOLVING_ENVIRONMENT": "1",
                                     "VS_SLURM_JOB_ID": "old"})
    r.assert_clean()
    assert r.vars == {}
    assert cluster.calls() == []


def test_squeue_missing(bash, cluster, proj):
    (cluster.bin / "squeue").unlink()
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert r.vars == {}


@pytest.mark.parametrize("rc", ["1", "2"])
def test_squeue_error(bash, cluster, proj, rc):
    """E.g. `-w localhost` on a login node: 'Invalid node name localhost', rc 1."""
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, env={"FAKE_SQUEUE_RC": rc})
    r.assert_clean()
    assert r.vars == {}


def test_squeue_empty(bash, cluster, proj):
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert r.vars == {}


def test_scontrol_failure(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    (cluster.jobs / "201").unlink()
    r = cluster.run(bash, proj)
    r.assert_clean()
    assert r.vars == {}


def test_hanging_squeue_is_cut_off(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    start = time.monotonic()
    r = cluster.run(bash, proj, env={"FAKE_SQUEUE_SLEEP": "20"})
    elapsed = time.monotonic() - start
    r.assert_clean()
    assert r.vars == {}
    assert elapsed < 8


def test_slurm_clusters_env_not_passed(bash, cluster, proj):
    _write_exe(cluster.bin / "squeue",
               "#!/bin/sh\n"
               f'echo "SLURM_CLUSTERS=${{SLURM_CLUSTERS:-unset}}" >> "{cluster.log}"\n')
    cluster.run(bash, proj, env={"SLURM_CLUSTERS": "other"}).assert_clean()
    assert cluster.calls() == ["SLURM_CLUSTERS=unset"]


# --------------------------------------------------------------------------
# Robustness against the user's shell configuration
# --------------------------------------------------------------------------

@pytest.mark.parametrize("pre", ["set -e", "set -u", "set -euo pipefail"])
def test_strict_modes(bash, cluster, proj, pre):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj, pre=pre)
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"


@pytest.mark.parametrize("pre", ["set -e", "set -u", "set -euo pipefail"])
def test_strict_modes_with_failing_squeue(bash, cluster, proj, pre):
    r = cluster.run(bash, proj, pre=pre, env={"FAKE_SQUEUE_RC": "1"})
    r.assert_clean()
    assert r.vars == {}


def test_aliases_and_functions_do_not_interfere(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    pre = (
        # functions first: defining them after the aliases would expand the aliases
        "squeue() { echo 'HIJACKED'; }\n"
        "scontrol() { echo 'HIJACKED'; }\n"
        "pwd() { echo /nowhere; }\n"
        "export() { echo HIJACKED; }\n"
        "unset() { echo HIJACKED; }\n"
        "command() { echo HIJACKED; }\n"
        "shopt -s expand_aliases\n"
        "alias squeue='echo HIJACKED'\n"
        "alias scontrol='echo HIJACKED'\n"
        "alias pwd='echo /nowhere'\n"
        "alias read='echo HIJACKED'\n"
    )
    r = cluster.run(bash, proj, pre=pre)
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"
    assert r.vars["VS_SLURM_JOB_PARTITION"] == "short"


def test_custom_ifs_and_shell_options(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    pre = "IFS=:\nshopt -s nocasematch\nshopt -s nullglob\nset -f\n"
    r = cluster.run(bash, proj, pre=pre)
    r.assert_clean()
    assert r.vars["VS_SLURM_JOB_ID"] == "201"
    assert r.vars["VS_SLURM_MEM_PER_CPU"] == "1024"
    assert r.nocasematch.split() == ["nocasematch", "on"]


def test_nocasematch_off_preserved(bash, cluster, proj):
    cluster.add_job("201", str(proj))
    r = cluster.run(bash, proj)
    assert r.nocasematch.split() == ["nocasematch", "off"]


def test_hook_parses_under_all_bashes(bash):
    subprocess.run([bash, "-n", str(HOOK)], check=True)
