"""Tests for environment activation in the shell hook (phase 1 decision at
~/.bashrc time, phase 2 activation at the first prompt via PROMPT_COMMAND).

Reuses the fake SLURM cluster from test_env_hook. The "first prompt" is
simulated with ``eval "$PROMPT_COMMAND"``, as bash does before each prompt.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from .test_env_hook import BASHES, HOOK, Cluster
from .test_env_hook import _write_exe as _write_exe_flat


def _write_exe(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_exe_flat(path, content)

ACTIVATE_D = r"""
declare FOO_DECLARED=1
: "${UNSET_VAR_X}"
n=0; for f in "$CONDA_PREFIX"/*; do n=$((n+1)); done; export GLOB_COUNT=$n
cd "$CONDA_PREFIX/bin" && export CD_WORKED=$(pwd -P) && cd - >/dev/null
"""


class Env:
    """Fake pixi/conda/uv environments around a project directory."""

    def __init__(self, cluster: Cluster, proj: Path):
        self.c = cluster
        self.proj = proj
        self.pixi_log = cluster.tmp / "pixi.log"
        self.pixi_log.touch()
        self.conda_log = cluster.tmp / "conda.log"
        self.conda_log.touch()

    # -- pixi --------------------------------------------------------------
    def pixi(self, env: str = "default", installed: bool = True) -> str:
        prefix = self.proj / ".pixi" / "envs" / env
        if installed:
            (prefix / "conda-meta").mkdir(parents=True, exist_ok=True)
            (prefix / "bin").mkdir(exist_ok=True)
            act = prefix / "etc" / "conda" / "activate.d"
            act.mkdir(parents=True, exist_ok=True)
            (act / "x.sh").write_text(ACTIVATE_D)
        exe = self.c.tmp / "pixihome" / "pixi"
        exe.parent.mkdir(exist_ok=True)
        _write_exe(exe, f"""#!/bin/bash
echo "pixi $*" >> "{self.pixi_log}"
[ -n "${{FAKE_PIXI_SLEEP:-}}" ] && exec sleep "$FAKE_PIXI_SLEEP"
env=default; m=
while [ $# -gt 0 ]; do case $1 in -e) env=$2; shift;; --manifest-path) m=$2; shift;; esac; shift; done
p="$(dirname "$m")/.pixi/envs/$env"
echo "export CONDA_PREFIX=\\"$p\\""
echo "export PIXI_ENVIRONMENT_NAME=$env"
echo "export PATH=\\"$p/bin:\\$PATH\\""
echo ". \\"$p/etc/conda/activate.d/x.sh\\""
""")
        return (f"slurm-code;v=1;env=pixi;penv={env};manifest={self.proj}/pixi.toml;"
                f"prefix={prefix};pixi={exe}")

    def pixi_calls(self) -> List[str]:
        return self.pixi_log.read_text().splitlines()

    # -- conda -------------------------------------------------------------
    def conda(self, name: str = "myenv") -> str:
        base = self.c.tmp / "miniforge3"
        prefix = base / "envs" / name
        (prefix / "conda-meta").mkdir(parents=True, exist_ok=True)
        (prefix / "bin").mkdir(exist_ok=True)
        _write_exe(base / "etc" / "profile.d" / "conda.sh",
                   f'export CONDA_EXE="{base}/bin/conda"\n'
                   'conda() { echo "conda function $*"; }\n')
        _write_exe(base / "bin" / "conda", f"""#!/bin/bash
echo "conda $*" >> "{self.conda_log}"
[ "$1" = shell.posix ] && [ "$2" = activate ] || exit 2
echo "export CONDA_PREFIX='$3'"
echo "export CONDA_DEFAULT_ENV='$(basename "$3")'"
echo "export PATH='$3/bin:$PATH'"
""")
        return f"slurm-code;v=1;env=conda;prefix={prefix};conda={base}/bin/conda"

    def conda_calls(self) -> List[str]:
        return self.conda_log.read_text().splitlines()

    # -- uv ----------------------------------------------------------------
    def uv(self) -> str:
        venv = self.proj / ".venv"
        _write_exe(venv / "bin" / "activate",
                   f'deactivate() {{ :; }}\nexport VIRTUAL_ENV="{venv}"\nexport PATH="{venv}/bin:$PATH"\n')
        return f"slurm-code;v=1;env=uv;venv={venv}"


class Run:
    def __init__(self, proc, tmp: Path):
        self.proc = proc
        self.err1 = (tmp / "p1.err").read_text() if (tmp / "p1.err").exists() else ""
        self.err2 = (tmp / "p2.err").read_text() if (tmp / "p2.err").exists() else ""
        self.out2 = (tmp / "p2.out").read_text() if (tmp / "p2.out").exists() else ""
        self.v: Dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if line.startswith("@"):
                k, _, val = line[1:].partition("=")
                self.v[k] = val

    def __getitem__(self, k: str) -> str:
        return self.v.get(k, "")


def run(cluster: Cluster, bash: str, cwd: Path, *, pre: str = "", post: str = "",
        prompts: int = 1, env: Optional[Dict[str, str]] = None, timeout: float = 60) -> Run:
    """Source the hook (phase 1), run *post* (rest of .bashrc), then *prompts*
    simulated prompts (phase 2), then dump state as @KEY=VALUE lines."""
    t = cluster.tmp
    # `\eval` bypasses the aliases some tests define; `if` keeps set -e quiet
    prompt = (
        f'if \\eval "${{PROMPT_COMMAND-}}" >> "{t}/p2.out" 2>> "{t}/p2.err"; '
        'then echo "@PROMPT_RC=0"; else echo "@PROMPT_RC=$?"; fi\n'
    )
    script = (
        f"{pre}\n"
        f'. "{HOOK}" > "{t}/p1.out" 2> "{t}/p1.err"\n'
        f"{post}\n"
        "echo \"@PC_AFTER_RC=${PROMPT_COMMAND-}\"\n"
        "! true\n"  # $? = 1 without tripping set -e
        + prompt * prompts +
        "set +u\n"
        "echo \"@FLAGS=$-\"\n"
        "for k in VS_SLURM_JOB_ID CONDA_PREFIX CONDA_DEFAULT_ENV PIXI_ENVIRONMENT_NAME VIRTUAL_ENV "
        "FOO_DECLARED GLOB_COUNT CD_WORKED PROMPT_COMMAND __vsc_original_prompt_command; do "
        "echo \"@$k=${!k}\"; done\n"
        "echo \"@PATH1=${PATH%%:*}\"\n"
        "echo \"@CONDA_FN=$(declare -F conda)\"\n"
        "echo \"@DEACTIVATE=$(type -t deactivate)\"\n"
        "echo \"@IFS=$(printf %q \"$IFS\")\"\n"
        "echo \"@TRAP=$(trap -p INT)\"\n"
        "echo \"@NOCASEMATCH=$(shopt -p nocasematch)\"\n"
        "echo \"@LEFTOVER=$(compgen -v | grep -E '^_SLURM_CODE|^_slurm_code_[^r]' | tr '\\n' ' ')"
        "$(declare -F | grep -E '_sc_|slurm_code' | tr '\\n' ' ')\"\n"
    )
    base_env = {"PATH": f"{cluster.bin}:/usr/bin:/bin", "HOME": str(t),
                "USER": "user", "TERM": "dumb"}
    base_env.update(env or {})
    proc = subprocess.run([bash, "--norc", "--noprofile", "-i", "-c", script], cwd=cwd,
                          env=base_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=timeout)
    return Run(proc, t)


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
    (p / "sub").mkdir()
    return p.resolve()


@pytest.fixture
def env(cluster, proj) -> Env:
    return Env(cluster, proj)


# ---------------------------------------------------------------------------
# pixi
# ---------------------------------------------------------------------------

def test_pixi_activates_at_first_prompt(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, proj / "sub")
    assert r.err1 == "" and r.err2 == "", (r.err1, r.err2, r.proc.stderr)
    prefix = str(proj / ".pixi/envs/default")
    assert r["CONDA_PREFIX"] == prefix
    assert r["PATH1"] == f"{prefix}/bin"
    assert r["PIXI_ENVIRONMENT_NAME"] == "default"
    assert r["VS_SLURM_JOB_ID"] == "301"
    # activate.d ran at top level: declare made a global, globbing worked
    assert r["FOO_DECLARED"] == "1"
    assert int(r["GLOB_COUNT"]) >= 3
    # one-shot: entry removed, $? preserved for the user's prompt
    assert r["PROMPT_COMMAND"] == ""
    assert r["PROMPT_RC"] == "1"
    assert r["LEFTOVER"].strip() == ""
    calls = env.pixi_calls()
    assert len(calls) == 1 and "--as-is" in calls[0] and "-e default" in calls[0]


def test_nothing_activated_before_prompt(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, proj, prompts=0)
    assert r["CONDA_PREFIX"] == ""
    assert "_SLURM_CODE_PHASE=activate" in r["PC_AFTER_RC"]
    assert env.pixi_calls() == []


def test_user_prompt_command_preserved_and_runs_once(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, proj, pre="PROMPT_COMMAND='echo user-pc'", prompts=3)
    assert r["PROMPT_COMMAND"] == "echo user-pc"
    assert r.out2.count("user-pc") == 3
    assert len(env.pixi_calls()) == 1


def test_later_bashrc_lines_do_not_undo_activation(bash, cluster, proj, env):
    """E.g. a conda init block with auto_activate_base after the hook line."""
    cluster.add_job("301", str(proj), comment=env.pixi())
    post = ("export CONDA_PREFIX=/opt/base; export PATH=/opt/base/bin:$PATH; "
            "PROMPT_COMMAND=\"history -a${PROMPT_COMMAND:+;$PROMPT_COMMAND}\"")
    r = run(cluster, bash, proj, post=post)
    prefix = str(proj / ".pixi/envs/default")
    assert r["CONDA_PREFIX"] == prefix
    assert r["PATH1"] == f"{prefix}/bin"
    assert r["PROMPT_COMMAND"] == "history -a"


def test_vscode_saved_prompt_command_cleaned(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi())
    # VSCode shell integration copies PROMPT_COMMAND after .bashrc and runs the copy
    post = '__vsc_original_prompt_command=$PROMPT_COMMAND; PROMPT_COMMAND=\'eval "$__vsc_original_prompt_command"\''
    r = run(cluster, bash, proj, post=post, prompts=2)
    assert r["CONDA_PREFIX"] == str(proj / ".pixi/envs/default")
    assert r["__vsc_original_prompt_command"] == ""
    assert len(env.pixi_calls()) == 1


@pytest.mark.parametrize("pre", [
    "set -euo pipefail",
    "set -f; shopt -s nullglob failglob nocasematch",
    "IFS=:; trap 'echo user-int' INT",
    "shopt -s expand_aliases; alias cd='echo HIJACK'; alias eval='echo HIJACK'",
])
def test_user_shell_options_neutralised_and_restored(bash, cluster, proj, env, pre):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, proj, pre=pre)
    assert r["CONDA_PREFIX"] == str(proj / ".pixi/envs/default"), (r.err1, r.err2)
    assert r["FOO_DECLARED"] == "1" and int(r["GLOB_COUNT"]) >= 3
    assert r["CD_WORKED"] == str(proj / ".pixi/envs/default/bin")
    assert r.err2 == ""
    if "set -e" in pre:
        assert "e" in r["FLAGS"]
    if "set -f" in pre:
        assert "f" in r["FLAGS"]
        assert r["NOCASEMATCH"] == "shopt -s nocasematch"
    if "IFS=:" in pre:
        assert r["IFS"] == ":"
        assert "user-int" in r["TRAP"]
    if "trap" not in pre:
        assert r["TRAP"] == ""


def test_pixi_not_installed_warns(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi("cuda", installed=False))
    r = run(cluster, bash, proj)
    assert "could not activate pixi environment" in r.err2
    assert "pixi install -e cuda" in r.err2
    assert r["CONDA_PREFIX"] == "" and r["VS_SLURM_JOB_ID"] == "301"
    assert r["PROMPT_COMMAND"] == ""
    assert env.pixi_calls() == []


def test_pixi_hang_times_out(cluster, proj, env):
    bash = BASHES[0]
    cluster.add_job("301", str(proj), comment=env.pixi())
    start = time.monotonic()
    r = run(cluster, bash, proj, env={"FAKE_PIXI_SLEEP": "60"})
    assert time.monotonic() - start < 30
    assert "timed out" in r.err2
    assert r["CONDA_PREFIX"] == ""


def test_pixi_found_without_recorded_exe(bash, cluster, proj, env):
    comment = env.pixi().rsplit(";pixi=", 1)[0] + ";pixi=/nonexistent/pixi"
    (cluster.tmp / ".pixi" / "bin").mkdir(parents=True)
    (cluster.tmp / ".pixi" / "bin" / "pixi").symlink_to(cluster.tmp / "pixihome" / "pixi")
    cluster.add_job("301", str(proj), comment=comment)
    r = run(cluster, bash, proj)
    assert r["CONDA_PREFIX"] == str(proj / ".pixi/envs/default")


# ---------------------------------------------------------------------------
# conda and uv
# ---------------------------------------------------------------------------

def test_conda_activates(bash, cluster, proj, env):
    comment = env.conda()
    cluster.add_job("301", str(proj), comment=comment)
    r = run(cluster, bash, proj)
    prefix = str(cluster.tmp / "miniforge3/envs/myenv")
    assert r.err2 == ""
    assert r["CONDA_PREFIX"] == prefix and r["CONDA_DEFAULT_ENV"] == "myenv"
    assert r["PATH1"] == f"{prefix}/bin"
    assert r["CONDA_FN"] == "conda"
    assert env.conda_calls() == [f"conda shell.posix activate {prefix}"]


def test_conda_nested_shell_gets_functions_only(bash, cluster, proj, env):
    comment = env.conda()
    prefix = str(cluster.tmp / "miniforge3/envs/myenv")
    cluster.add_job("301", str(proj), comment=comment)
    r = run(cluster, bash, proj, env={"CONDA_PREFIX": prefix})
    assert r["CONDA_FN"] == "conda"
    assert env.conda_calls() == []


def test_conda_over_other_active_env(bash, cluster, proj, env):
    comment = env.conda()
    cluster.add_job("301", str(proj), comment=comment)
    r = run(cluster, bash, proj, env={"CONDA_PREFIX": str(cluster.tmp)})  # e.g. base
    assert r["CONDA_PREFIX"] == str(cluster.tmp / "miniforge3/envs/myenv")


def test_uv_activates(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.uv())
    r = run(cluster, bash, proj / "sub")
    assert r["VIRTUAL_ENV"] == str(proj / ".venv")
    assert r["DEACTIVATE"] == "function"
    assert r.err2 == ""


@pytest.mark.parametrize("kind", ["pixi", "conda", "uv"])
def test_same_env_already_active_is_skipped(bash, cluster, proj, env, kind):
    comment = getattr(env, kind)()
    cluster.add_job("301", str(proj), comment=comment)
    if kind == "uv":
        inherited = {"VIRTUAL_ENV": str(proj / ".venv")}
    elif kind == "pixi":
        inherited = {"CONDA_PREFIX": str(proj / ".pixi/envs/default")}
    else:
        inherited = {"CONDA_PREFIX": str(cluster.tmp / "miniforge3/envs/myenv")}
    r = run(cluster, bash, proj, env=inherited, prompts=0)
    if kind == "conda":   # functions-only pass still scheduled
        assert "_SLURM_CODE_PHASE" in r["PC_AFTER_RC"]
    else:
        assert r["PC_AFTER_RC"] == ""


# ---------------------------------------------------------------------------
# When not to activate
# ---------------------------------------------------------------------------

def test_not_outside_job_directory(bash, cluster, proj, env, tmp_path):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, tmp_path)   # single-candidate fallback: vars yes, env no
    assert r["VS_SLURM_JOB_ID"] == "301"
    assert r["CONDA_PREFIX"] == "" and r["PC_AFTER_RC"] == ""


def test_opt_out(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, proj, env={"SLURM_CODE_NO_ACTIVATE": "1"})
    assert r["VS_SLURM_JOB_ID"] == "301" and r["CONDA_PREFIX"] == ""


@pytest.mark.parametrize("kind", ["pixi", "conda", "uv"])
def test_not_in_pixi_shell(bash, cluster, proj, env, kind):
    # `pixi shell` activates its own environment and wants the prompt fast.
    from .test_env_hook import _fake_parent
    cluster.add_job("301", str(proj), comment=getattr(env, kind)())
    r = run(cluster, bash, proj, env=_fake_parent(cluster.tmp, "pixi", "shell"))
    assert r["PC_AFTER_RC"] == "" and r["PROMPT_COMMAND"] == ""
    assert r["CONDA_PREFIX"] == "" and r["VIRTUAL_ENV"] == ""
    assert env.pixi_calls() == [] and env.conda_calls() == []
    assert cluster.calls() == []


def test_vscode_environment_resolution(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.pixi())
    r = run(cluster, bash, proj, env={"VSCODE_RESOLVING_ENVIRONMENT": "1"})
    assert r["CONDA_PREFIX"] == "" and r["PC_AFTER_RC"] == ""


def test_plain_comment_and_name_prefix_jobs_do_not_activate(bash, cluster, proj):
    cluster.add_job("301", str(proj), comment="slurm-code")
    r = run(cluster, bash, proj)
    assert r["VS_SLURM_JOB_ID"] == "301" and r["PC_AFTER_RC"] == ""


def test_newer_format_reported(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment=env.uv().replace("v=1", "v=2"))
    r = run(cluster, bash, proj)
    assert "update slurm-code" in r.err1
    assert r["VIRTUAL_ENV"] == "" and r["VS_SLURM_JOB_ID"] == "301"


def test_unknown_kind_and_fields_ignored(bash, cluster, proj, env):
    cluster.add_job("301", str(proj), comment="slurm-code;v=1;env=poetry;x=y")
    r = run(cluster, bash, proj)
    assert r["PC_AFTER_RC"] == "" and r.err1 == ""
    cluster2 = cluster
    (cluster2.squeue_out).write_text("")
    cluster2.add_job("302", str(proj), comment=env.uv() + ";future=1")
    assert run(cluster2, bash, proj)["VIRTUAL_ENV"] == str(proj / ".venv")


@pytest.mark.parametrize("value", [
    "$(touch {p})", "`touch {p}`", "x; touch {p}", "x' ; touch '{p}", 'x" ; touch "{p}',
])
def test_comment_values_are_never_executed(bash, cluster, proj, value):
    pwn = cluster.tmp / "PWNED"
    v = value.format(p=pwn)
    for comment in (
        f"slurm-code;v=1;env=uv;venv={v}",
        f"slurm-code;v=1;env=conda;prefix={v};conda={v}",
        f"slurm-code;v=1;env=pixi;penv={v};manifest={v};prefix={v};pixi={v}",
    ):
        cluster.squeue_out.write_text("")
        cluster.add_job("301", str(proj), comment=comment.replace(";", ";").replace("\t", " "))
        run(cluster, bash, proj)
        assert not pwn.exists(), comment
