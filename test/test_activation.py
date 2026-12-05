"""Tests for slurm_code.activation: choosing, checking and recording environments.

The pre-flight and node scripts are run for real (bash) against fake pixi /
conda installations and a fake venv, through a fake ``ssh`` that runs the
command locally.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from slurm_code import activation as act
from slurm_code import core
from slurm_code.activation import EnvError, EnvSpec, ResolvedEnv


def _exe(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


FAKE_TIMEOUT = (
    "#!/usr/bin/perl\n"
    "my @a = @ARGV; shift @a if $a[0] eq '--foreground';\n"
    "my $t = shift @a; alarm $t; exec @a or exit 127;\n"
)


# ---------------------------------------------------------------------------
# select_env_spec / parse_env_value
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs,expected", [
    ({}, None),
    ({"pixi": True}, EnvSpec("pixi")),
    ({"pixi_env": "cuda"}, EnvSpec("pixi", "cuda")),
    ({"pixi": True, "pixi_env": "cuda"}, EnvSpec("pixi", "cuda")),
    ({"conda": "myenv"}, EnvSpec("conda", "myenv")),
    ({"uv": True}, EnvSpec("uv")),
    ({"venv": "envs/x"}, EnvSpec("uv", "envs/x")),
])
def test_select_from_cli(kwargs, expected):
    assert act.select_env_spec(**kwargs) == expected


@pytest.mark.parametrize("kwargs", [
    {"pixi": True, "conda": "x"},
    {"pixi_env": "a", "uv": True},
    {"conda": "x", "venv": "v"},
    {"pixi": True, "no_env": True},
])
def test_select_conflicts(kwargs):
    with pytest.raises(EnvError):
        act.select_env_spec(**kwargs)


@pytest.mark.parametrize("profile,expected", [
    ({"env": "pixi"}, EnvSpec("pixi")),
    ({"env": "pixi:cuda"}, EnvSpec("pixi", "cuda")),
    ({"env": " Conda : my env "}, EnvSpec("conda", "my env")),
    ({"env": "uv"}, EnvSpec("uv")),
    ({"env": "uv:.venv-gpu"}, EnvSpec("uv", ".venv-gpu")),
    ({"env": "none"}, None),
    ({"env": ""}, None),
    ({"pixi": "true"}, EnvSpec("pixi")),       # legacy
    ({"pixi": "yes"}, EnvSpec("pixi")),
    ({"pixi": "false"}, None),
    ({"partition": "short"}, None),
])
def test_select_from_profile(profile, expected):
    assert act.select_env_spec(profile=profile) == expected


def test_cli_beats_profile_and_no_env_drops_it():
    profile = {"env": "conda:base"}
    assert act.select_env_spec(uv=True, profile=profile) == EnvSpec("uv")
    assert act.select_env_spec(no_env=True, profile=profile) is None


@pytest.mark.parametrize("profile", [
    {"env": "pixi", "pixi": "true"},
    {"env": "poetry"},
    {"env": "conda"},
])
def test_bad_profiles(profile):
    with pytest.raises(EnvError):
        act.select_env_spec(profile=profile)


# ---------------------------------------------------------------------------
# Comment
# ---------------------------------------------------------------------------

def test_comment_roundtrip():
    r = ResolvedEnv(EnvSpec("pixi", "cuda"), {
        "penv": "cuda", "manifest": "/p/my proj/pixi.toml",
        "prefix": "/p/my proj/.pixi/envs/cuda", "pixi": "/h/.pixi/bin/pixi"})
    c = act.build_comment(r)
    assert c == ("slurm-code;v=1;env=pixi;penv=cuda;manifest=/p/my proj/pixi.toml;"
                 "prefix=/p/my proj/.pixi/envs/cuda;pixi=/h/.pixi/bin/pixi")
    f = act.parse_comment(c)
    assert f["env"] == "pixi" and f["prefix"] == "/p/my proj/.pixi/envs/cuda"
    assert act.describe_comment(c) == "pixi environment 'cuda'"


def test_comment_without_env():
    assert act.build_comment(None) == "slurm-code"
    assert act.parse_comment("slurm-code") == {}
    assert act.describe_comment("slurm-code") is None
    assert act.describe_comment("") is None


@pytest.mark.parametrize("bad", ["/a;b", "/a\tb", "/a\nb", " /a", "/a ", ""])
def test_comment_rejects_bad_values(bad):
    r = ResolvedEnv(EnvSpec("uv"), {"venv": bad})
    with pytest.raises(EnvError):
        act.build_comment(r)


def test_comment_length_limit():
    r = ResolvedEnv(EnvSpec("uv"), {"venv": "/" + "x" * 1000})
    with pytest.raises(EnvError, match="too long"):
        act.build_comment(r)


# ---------------------------------------------------------------------------
# Fake cluster
# ---------------------------------------------------------------------------

@pytest.fixture
def remote(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    bindir = tmp_path / "bin"
    _exe(bindir / "ssh", '#!/bin/sh\nshift\nexec /bin/sh -c "$*"\n')
    _exe(bindir / "timeout", FAKE_TIMEOUT)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(home))
    return home


def make_pixi(tmp_path: Path, ws: Path, envs=("default", "cuda"), log: Path = None) -> Path:
    """Fake pixi workspace in *ws* and a fake pixi executable; returns the exe."""
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "pixi.toml").write_text("[workspace]\n")
    info = {
        "project_info": {"name": "w", "manifest_path": str(ws / "pixi.toml")},
        "environments_info": [{"name": e, "prefix": str(ws / ".pixi" / "envs" / e)} for e in envs],
    }
    (tmp_path / "info.json").write_text(json.dumps(info))
    log = log or tmp_path / "pixi.log"
    exe = tmp_path / "pixibin" / "pixi"
    _exe(exe, f"""#!/bin/bash
echo "pixi $*" >> "{log}"
case "$1" in
  info) [ -n "${{FAKE_NO_WS:-}}" ] && {{ echo '{{"project_info": null, "environments_info": []}}'; exit 0; }}
        cat "{tmp_path / 'info.json'}" ;;
  lock) exit "${{FAKE_LOCK_RC:-0}}" ;;
  install) [ -n "${{FAKE_INSTALL_RC:-}}" ] && {{ echo "install failed" >&2; exit "$FAKE_INSTALL_RC"; }}
           env=default; while [ $# -gt 0 ]; do [ "$1" = -e ] && env=$2; shift; done
           mkdir -p "{ws}/.pixi/envs/$env/conda-meta" "{ws}/.pixi/envs/$env/bin" ;;
  shell-hook) env=default; while [ $# -gt 0 ]; do [ "$1" = -e ] && env=$2; shift; done
           echo "export CONDA_PREFIX={ws}/.pixi/envs/$env"
           echo "export PATH={ws}/.pixi/envs/$env/bin:\\$PATH" ;;
esac
""")
    return exe


def make_conda(base: Path, envs=("myenv",)) -> Path:
    """Fake conda installation at *base*; returns base/bin/conda."""
    (base / "conda-meta").mkdir(parents=True)
    for e in envs:
        (base / "envs" / e / "conda-meta").mkdir(parents=True)
    _exe(base / "etc" / "profile.d" / "conda.sh",
         f'export CONDA_EXE="{base}/bin/conda"\nconda() {{ echo "conda function $*"; }}\n')
    exe = base / "bin" / "conda"
    _exe(exe, f"""#!/bin/bash
[ "$1" = shell.posix ] && [ "$2" = activate ] || exit 2
n=$3
if [ -d "$n/conda-meta" ]; then p=$n
elif [ "$n" = base ]; then p="{base}"
elif [ -d "{base}/envs/$n/conda-meta" ]; then p="{base}/envs/$n"
else echo "EnvironmentNameNotFound: $n" >&2; exit 1; fi
echo "export CONDA_PREFIX='$p'"
echo "export CONDA_SHLVL='1'"
echo "export PATH='$p/bin:$PATH'"
""")
    return exe


def make_venv(path: Path, python_ok: bool = True) -> None:
    _exe(path / "bin" / "activate", f'export VIRTUAL_ENV="{path}"\n')
    _exe(path / "bin" / "python", "#!/bin/sh\nexit 0\n" if python_ok else "#!/bin/sh\nexit 1\n")


# ---------------------------------------------------------------------------
# Pre-flight: pixi
# ---------------------------------------------------------------------------

def test_pixi_preflight(remote, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    exe = make_pixi(tmp_path, ws)
    monkeypatch.setenv("PATH", f"{exe.parent}:{os.environ['PATH']}")
    (ws / "sub").mkdir()
    r = core.run_preflight(EnvSpec("pixi", "cuda"), str(ws / "sub"), "fake")
    assert r.fields == {
        "penv": "cuda", "manifest": str(ws / "pixi.toml"),
        "prefix": str(ws / ".pixi/envs/cuda"), "pixi": str(exe)}
    log = (tmp_path / "pixi.log").read_text()
    assert "pixi lock --check --dry-run" in log          # never rewrites the lock
    assert "install" not in log                          # pre-flight changes nothing


def test_pixi_preflight_found_in_home(remote, tmp_path):
    exe = make_pixi(tmp_path, tmp_path / "ws")
    home_pixi = remote / ".pixi" / "bin" / "pixi"
    home_pixi.parent.mkdir(parents=True)
    home_pixi.symlink_to(exe)
    r = core.run_preflight(EnvSpec("pixi"), str(tmp_path / "ws"), "fake")
    assert r.fields["pixi"] == str(home_pixi)
    assert r.fields["penv"] == "default"


def test_pixi_preflight_errors(remote, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    exe = make_pixi(tmp_path, ws)
    with pytest.raises(EnvError, match="pixi was not found"):
        core.run_preflight(EnvSpec("pixi"), str(ws), "fake")
    monkeypatch.setenv("PATH", f"{exe.parent}:{os.environ['PATH']}")
    with pytest.raises(EnvError, match="'nope' is not defined.*available: cuda, default"):
        core.run_preflight(EnvSpec("pixi", "nope"), str(ws), "fake")
    monkeypatch.setenv("FAKE_LOCK_RC", "1")
    with pytest.raises(EnvError, match="never rewrites pixi.lock"):
        core.run_preflight(EnvSpec("pixi"), str(ws), "fake")
    monkeypatch.delenv("FAKE_LOCK_RC")
    monkeypatch.setenv("FAKE_NO_WS", "1")
    with pytest.raises(EnvError, match="No pixi workspace"):
        core.run_preflight(EnvSpec("pixi"), str(ws), "fake")


def test_preflight_missing_directory(remote, tmp_path):
    with pytest.raises(EnvError):
        core.run_preflight(EnvSpec("uv"), str(tmp_path / "missing"), "fake")


# ---------------------------------------------------------------------------
# Pre-flight: conda
# ---------------------------------------------------------------------------

def test_conda_preflight_autodetect_miniforge(remote, tmp_path):
    exe = make_conda(remote / "miniforge3")
    proj = tmp_path / "proj"
    proj.mkdir()
    r = core.run_preflight(EnvSpec("conda", "myenv"), str(proj), "fake")
    assert r.fields == {"prefix": str((remote / "miniforge3/envs/myenv").resolve()),
                        "conda": str(exe)}


def test_conda_preflight_from_users_conda_init(remote, tmp_path):
    exe = make_conda(tmp_path / "faststorage" / "conda")
    (remote / ".bashrc").write_text(f'export CONDA_EXE="{exe}"\necho noise from bashrc\n')
    proj = tmp_path / "proj"
    proj.mkdir()
    r = core.run_preflight(EnvSpec("conda", "base"), str(proj), "fake")
    assert r.fields == {"prefix": str((tmp_path / "faststorage/conda").resolve()),
                        "conda": str(exe)}


def test_conda_preflight_explicit_exe_and_prefix(remote, tmp_path):
    exe = make_conda(tmp_path / "c")
    other = tmp_path / "elsewhere env"
    (other / "conda-meta").mkdir(parents=True)
    proj = tmp_path / "proj"
    proj.mkdir()
    r = core.run_preflight(EnvSpec("conda", str(other)), str(proj), "fake", conda_exe=str(exe))
    assert r.fields["prefix"] == str(other.resolve())


def test_conda_preflight_errors(remote, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    with pytest.raises(EnvError, match="conda was not found"):
        core.run_preflight(EnvSpec("conda", "myenv"), str(proj), "fake")
    exe = make_conda(tmp_path / "c")
    with pytest.raises(EnvError, match="cannot activate 'nope'"):
        core.run_preflight(EnvSpec("conda", "nope"), str(proj), "fake", conda_exe=str(exe))
    bogus = tmp_path / "bogus" / "bin" / "conda"
    _exe(bogus, "#!/bin/sh\n")
    with pytest.raises(EnvError, match="does not look like a conda installation"):
        core.run_preflight(EnvSpec("conda", "x"), str(proj), "fake", conda_exe=str(bogus))


# ---------------------------------------------------------------------------
# Pre-flight: uv
# ---------------------------------------------------------------------------

def test_uv_preflight(remote, tmp_path):
    proj = tmp_path / "proj"
    make_venv(proj / ".venv")
    make_venv(proj / "envs" / "gpu")
    assert core.run_preflight(EnvSpec("uv"), str(proj), "fake").fields == {
        "venv": str((proj / ".venv").resolve())}
    assert core.run_preflight(EnvSpec("uv", "envs/gpu"), str(proj), "fake").fields == {
        "venv": str((proj / "envs/gpu").resolve())}


def test_uv_preflight_errors(remote, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    with pytest.raises(EnvError, match="uv sync or uv venv"):
        core.run_preflight(EnvSpec("uv"), str(proj), "fake")
    (proj / ".venv").mkdir()
    with pytest.raises(EnvError, match="is not a virtual environment"):
        core.run_preflight(EnvSpec("uv"), str(proj), "fake")
    # bin/python is a dangling symlink (e.g. the uv-managed python was removed)
    make_venv(proj / "broken")
    (proj / "broken/bin/python").unlink()
    (proj / "broken/bin/python").symlink_to(tmp_path / "gone")
    with pytest.raises(EnvError, match="is not a virtual environment"):
        core.run_preflight(EnvSpec("uv", "broken"), str(proj), "fake")


# ---------------------------------------------------------------------------
# Node preparation
# ---------------------------------------------------------------------------

def test_prepare_pixi_installs_frozen(remote, tmp_path):
    ws = tmp_path / "ws"
    exe = make_pixi(tmp_path, ws)
    r = ResolvedEnv(EnvSpec("pixi", "cuda"), {
        "penv": "cuda", "manifest": str(ws / "pixi.toml"),
        "prefix": str(ws / ".pixi/envs/cuda"), "pixi": str(exe)})
    assert core.prepare_env_on_node(r, "node") in (0, 1, 2)
    log = (tmp_path / "pixi.log").read_text()
    assert f"pixi install --frozen --manifest-path {ws}/pixi.toml -e cuda" in log
    assert (ws / ".pixi/envs/cuda/conda-meta").is_dir()


def test_prepare_pixi_install_failure(remote, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    exe = make_pixi(tmp_path, ws)
    monkeypatch.setenv("FAKE_INSTALL_RC", "1")
    r = ResolvedEnv(EnvSpec("pixi"), {
        "penv": "default", "manifest": str(ws / "pixi.toml"),
        "prefix": str(ws / ".pixi/envs/default"), "pixi": str(exe)})
    with pytest.raises(EnvError, match="install failed"):
        core.prepare_env_on_node(r, "node")


def test_prepare_conda(remote, tmp_path):
    exe = make_conda(tmp_path / "c")
    prefix = str((tmp_path / "c/envs/myenv").resolve())
    r = ResolvedEnv(EnvSpec("conda", "myenv"), {"prefix": prefix, "conda": str(exe)})
    assert core.prepare_env_on_node(r, "node") in (0, 1, 2)
    bad = ResolvedEnv(EnvSpec("conda", "x"), {"prefix": str(tmp_path / "nope"), "conda": str(exe)})
    with pytest.raises(EnvError, match="could not activate"):
        core.prepare_env_on_node(bad, "node")


def test_prepare_uv(remote, tmp_path):
    make_venv(tmp_path / "ok")
    make_venv(tmp_path / "bad", python_ok=False)
    assert core.prepare_env_on_node(
        ResolvedEnv(EnvSpec("uv"), {"venv": str(tmp_path / "ok")}), "node") in (0, 1, 2)
    with pytest.raises(EnvError, match="does not run on the node"):
        core.prepare_env_on_node(ResolvedEnv(EnvSpec("uv"), {"venv": str(tmp_path / "bad")}), "node")


def test_login_install(remote, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    exe = make_pixi(tmp_path, ws)
    r = ResolvedEnv(EnvSpec("pixi", "cuda"), {
        "penv": "cuda", "manifest": str(ws / "pixi.toml"),
        "prefix": str(ws / ".pixi/envs/cuda"), "pixi": str(exe)})
    assert core.install_env_on_login(r, "fake") is None
    assert f"pixi install --frozen --manifest-path {ws}/pixi.toml -e cuda" in (tmp_path / "pixi.log").read_text()
    assert (ws / ".pixi/envs/cuda/conda-meta").is_dir()
    monkeypatch.setenv("FAKE_INSTALL_RC", "1")
    assert "install failed" in core.install_env_on_login(r, "fake")


def test_login_install_noop_for_conda_and_uv(remote):
    assert core.install_env_on_login(ResolvedEnv(EnvSpec("uv"), {"venv": "/x"}), "fake") is None
    assert core.install_env_on_login(
        ResolvedEnv(EnvSpec("conda", "x"), {"prefix": "/x", "conda": "/c/bin/conda"}), "fake") is None
