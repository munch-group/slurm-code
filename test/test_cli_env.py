"""CLI tests for environment options of `submit` and `reconnect`.

Everything that talks to the cluster is replaced by fakes recording calls.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
from click.testing import CliRunner

from slurm_code import cli
from slurm_code.activation import EnvError, EnvSpec, ResolvedEnv
from slurm_code.core import HOOK_BASHRC_LINE, LEGACY_PIXI_BASHRC_LINE, HookSetup

PROJ = "/home/u/proj"


class Fake:
    def __init__(self):
        self.calls: List[tuple] = []
        self.bashrc = f"# mine\n{HOOK_BASHRC_LINE}\n".encode()
        self.prepare_error = None
        self.login_install_error = None
        self.hook_setup = HookSetup(ok=True)
        self.job_comment = "slurm-code"
        self.vscode_warning = None

    def rec(self, name, *args):
        self.calls.append((name,) + args)

    def names(self) -> List[str]:
        return [c[0] for c in self.calls]

    def get(self, name) -> List[tuple]:
        return [c for c in self.calls if c[0] == name]


def _resolve(spec: EnvSpec) -> ResolvedEnv:
    if spec.kind == "pixi":
        name = spec.name or "default"
        return ResolvedEnv(spec, {"penv": name, "manifest": f"{PROJ}/pixi.toml",
                                  "prefix": f"{PROJ}/.pixi/envs/{name}", "pixi": "/h/pixi"})
    if spec.kind == "conda":
        return ResolvedEnv(spec, {"prefix": f"/h/mf/envs/{spec.name}", "conda": "/h/mf/bin/conda"})
    return ResolvedEnv(spec, {"venv": f"{PROJ}/{spec.name or '.venv'}"})


@pytest.fixture
def fake(monkeypatch, tmp_path) -> Fake:
    f = Fake()
    monkeypatch.setenv("SLURM_CODE_CONFIG", str(tmp_path / "config.ini"))
    monkeypatch.setattr(cli, "check_remote_directory", lambda d, h: PROJ)

    def run_preflight(spec, directory, host, conda_exe=None):
        f.rec("preflight", spec, directory, conda_exe)
        return _resolve(spec)

    def submit_and_wait_for_job(args, host):
        f.rec("submit", args)
        return "4242", "cn-1"

    def prepare_env_on_node(resolved, node):
        f.rec("prepare", resolved.spec, node)
        if f.prepare_error:
            raise EnvError(f.prepare_error)
        return 3

    def install_env_on_login(resolved, host):
        f.rec("login_install", resolved.spec)
        return f.login_install_error

    monkeypatch.setattr(cli, "run_preflight", run_preflight)
    monkeypatch.setattr(cli, "install_env_on_login", install_env_on_login)
    monkeypatch.setattr(cli, "submit_and_wait_for_job", submit_and_wait_for_job)
    monkeypatch.setattr(cli, "prepare_env_on_node", prepare_env_on_node)
    monkeypatch.setattr(cli, "setup_env_hook", lambda d, h: (f.rec("hook", d), f.hook_setup)[1])
    monkeypatch.setattr(cli, "read_remote_bashrc", lambda h: f.bashrc)
    monkeypatch.setattr(cli, "write_remote_bashrc", lambda c, h: (f.rec("write_bashrc", c), setattr(f, "bashrc", c)))
    monkeypatch.setattr(cli, "add_bashrc_lines", lambda lines, h: f.rec("add_bashrc", lines))
    monkeypatch.setattr(cli, "cancel_job", lambda j, h: f.rec("cancel", j))
    monkeypatch.setattr(cli, "open_vscode", lambda n, d: f.rec("vscode", n, d))
    monkeypatch.setattr(cli, "set_job_comment", lambda j, c, h: f.rec("set_comment", j, c))
    monkeypatch.setattr(cli, "get_job_comment", lambda j, h: f.job_comment)

    def interpreter_warning(directory, fields, description, host):
        f.rec("vscode_check", directory, fields, description)
        return f.vscode_warning

    monkeypatch.setattr(cli, "interpreter_warning", interpreter_warning)
    monkeypatch.setattr(cli, "list_managed_jobs", lambda h, all_states=False: [
        {"jobid": "4242", "name": "sc-proj-1205-1200", "elapsed": "1:00", "state": "RUNNING"}])
    import slurm_code.core as core
    monkeypatch.setattr(core, "get_job_node", lambda j, h: "cn-1")
    return f


def invoke(args, input=None):
    return CliRunner().invoke(cli.slurm_code, args, input=input)


def comment_of(fake: Fake) -> str:
    (args,) = fake.get("submit")[0][1:]
    (c,) = [a for a in args if a.startswith("--comment=")]
    return c[len("--comment="):]


# ---------------------------------------------------------------------------
# Option parsing (the reason --pixi has no optional value)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("args,spec", [
    (["submit", "--pixi", "proj"], EnvSpec("pixi")),
    (["submit", "proj", "--pixi"], EnvSpec("pixi")),
    (["submit", "--pixi", "--partition", "short", "proj"], EnvSpec("pixi")),
    (["submit", "--pixi-env", "cuda", "proj"], EnvSpec("pixi", "cuda")),
    (["submit", "proj", "--pixi", "--pixi-env", "cuda"], EnvSpec("pixi", "cuda")),
    (["submit", "--conda", "myenv", "proj"], EnvSpec("conda", "myenv")),
    (["submit", "proj", "--uv"], EnvSpec("uv")),
    (["submit", "--venv", "envs/gpu", "proj"], EnvSpec("uv", "envs/gpu")),
])
def test_parsing(fake, args, spec):
    r = invoke(args)
    assert r.exit_code == 0, r.output
    (pre,) = fake.get("preflight")
    assert pre[1] == spec and pre[2] == PROJ
    assert f"--chdir={PROJ}" in fake.get("submit")[0][1]
    c = comment_of(fake)
    assert c.startswith(f"slurm-code;v=1;env={spec.kind};")
    assert fake.names().index("prepare") > fake.names().index("submit")
    assert fake.names()[-1] == "vscode"


def test_partition_still_applied(fake):
    r = invoke(["submit", "--pixi", "--partition", "short", "proj"])
    assert r.exit_code == 0
    assert "--partition=short" in fake.get("submit")[0][1]


def test_no_env_plain_comment(fake):
    r = invoke(["submit", "proj"])
    assert r.exit_code == 0
    assert comment_of(fake) == "slurm-code"
    assert "preflight" not in fake.names() and "prepare" not in fake.names()


def test_env_needs_directory(fake):
    r = invoke(["submit", "--pixi"])
    assert r.exit_code == 1
    assert "require a DIRECTORY" in r.output
    assert "submit" not in fake.names()


def test_two_kinds_is_usage_error(fake):
    r = invoke(["submit", "--pixi", "--conda", "x", "proj"])
    assert r.exit_code == 2 and "only one of" in r.output
    assert "submit" not in fake.names()


def test_preflight_error_prevents_submission(fake, monkeypatch):
    def bad(*a, **k):
        raise EnvError("pixi.lock is out of date")
    monkeypatch.setattr(cli, "run_preflight", bad)
    r = invoke(["submit", "--pixi", "proj"])
    assert r.exit_code == 1 and "pixi.lock is out of date" in r.output
    assert "submit" not in fake.names()


def test_bad_path_rejected_before_submission(fake, monkeypatch):
    monkeypatch.setattr(cli, "run_preflight",
                        lambda spec, d, h, c=None: ResolvedEnv(spec, {"venv": "/p/a;b"}))
    r = invoke(["submit", "--uv", "proj"])
    assert r.exit_code == 1 and "must not contain ';'" in r.output
    assert "submit" not in fake.names()


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

def write_config(tmp_path: Path, text: str) -> None:
    (tmp_path / "config.ini").write_text(text)


def test_profile_env(fake, tmp_path):
    write_config(tmp_path, "[gpu]\nenv = pixi:cuda\npartition = gpu\n")
    r = invoke(["submit", "-P", "gpu", "proj"])
    assert r.exit_code == 0, r.output
    assert fake.get("preflight")[0][1] == EnvSpec("pixi", "cuda")


def test_profile_conda_exe(fake, tmp_path):
    write_config(tmp_path, "[c]\nenv = conda:myenv\nconda_exe = /fs/conda/bin/conda\n")
    r = invoke(["submit", "-P", "c", "proj"])
    assert r.exit_code == 0, r.output
    assert fake.get("preflight")[0][3] == "/fs/conda/bin/conda"
    r = invoke(["submit", "-P", "c", "--conda-exe", "/x/bin/conda", "proj"])
    assert fake.get("preflight")[1][3] == "/x/bin/conda"


def test_legacy_profile_pixi(fake, tmp_path):
    write_config(tmp_path, "[DEFAULT]\npixi = true\n")
    assert invoke(["submit", "proj"]).exit_code == 0
    assert fake.get("preflight")[0][1] == EnvSpec("pixi")


def test_cli_overrides_and_no_env(fake, tmp_path):
    write_config(tmp_path, "[DEFAULT]\nenv = conda:base\n")
    assert invoke(["submit", "--uv", "proj"]).exit_code == 0
    assert fake.get("preflight")[0][1] == EnvSpec("uv")
    assert invoke(["submit", "--no-env", "proj"]).exit_code == 0
    assert len(fake.get("preflight")) == 1


def test_profile_conflict(fake, tmp_path):
    write_config(tmp_path, "[DEFAULT]\npixi = true\n[p]\nenv = uv\n")
    r = invoke(["submit", "-P", "p", "proj"])
    assert r.exit_code == 2 and "legacy 'pixi'" in r.output


# ---------------------------------------------------------------------------
# Node preparation failure
# ---------------------------------------------------------------------------

def test_prepare_failure_cancel(fake):
    fake.prepare_error = "pixi install --frozen -e default failed."
    r = invoke(["submit", "--pixi", "proj"], input="y\n")
    assert r.exit_code == 1
    assert ("cancel", "4242") in fake.calls
    assert "vscode" not in fake.names()


def test_prepare_failure_keep_job(fake):
    fake.prepare_error = "boom"
    r = invoke(["submit", "--pixi", "proj"], input="n\n")
    assert r.exit_code == 0
    assert "cancel" not in fake.names() and fake.names()[-1] == "vscode"


# ---------------------------------------------------------------------------
# ~/.bashrc
# ---------------------------------------------------------------------------

def test_legacy_line_removed_on_confirm(fake):
    fake.bashrc = f"{HOOK_BASHRC_LINE}\n{LEGACY_PIXI_BASHRC_LINE}\n".encode()
    r = invoke(["submit", "proj"], input="\n")      # default Yes
    assert r.exit_code == 0, r.output
    assert "unsafe" in r.output
    (w,) = fake.get("write_bashrc")
    assert w[1] == f"{HOOK_BASHRC_LINE}\n".encode()


def test_legacy_line_kept_on_decline(fake):
    fake.bashrc = f"{HOOK_BASHRC_LINE}\n{LEGACY_PIXI_BASHRC_LINE}\n".encode()
    r = invoke(["submit", "proj"], input="n\n")
    assert r.exit_code == 0
    assert "write_bashrc" not in fake.names()


def test_hook_line_offered_once(fake):
    fake.bashrc = b"# mine\n"
    r = invoke(["submit", "proj"], input="y\n")
    assert r.exit_code == 0
    assert fake.get("add_bashrc") == [("add_bashrc", [HOOK_BASHRC_LINE])]


def test_no_prompts_when_all_set(fake):
    r = invoke(["submit", "proj"])
    assert r.exit_code == 0
    assert "add_bashrc" not in fake.names() and "write_bashrc" not in fake.names()


# ---------------------------------------------------------------------------
# reconnect
# ---------------------------------------------------------------------------

def test_reconnect_sets_env(fake):
    r = invoke(["reconnect", "proj", "--conda", "myenv"])
    assert r.exit_code == 0, r.output
    (sc,) = fake.get("set_comment")
    assert sc[1] == "4242"
    assert sc[2] == "slurm-code;v=1;env=conda;prefix=/h/mf/envs/myenv;conda=/h/mf/bin/conda"
    assert fake.names().index("prepare") < fake.names().index("set_comment")
    assert "new terminals will activate" in r.output


def test_reconnect_no_env(fake):
    r = invoke(["reconnect", "proj", "--no-env"])
    assert r.exit_code == 0
    assert fake.get("set_comment") == [("set_comment", "4242", "slurm-code")]
    assert "preflight" not in fake.names()


def test_reconnect_prepare_failure_leaves_comment(fake):
    fake.prepare_error = "broken venv"
    r = invoke(["reconnect", "proj", "--uv"])
    assert r.exit_code == 1
    assert "set_comment" not in fake.names() and "cancel" not in fake.names()


def test_reconnect_plain_does_not_touch_env(fake):
    r = invoke(["reconnect", "proj"])
    assert r.exit_code == 0
    assert "set_comment" not in fake.names() and "preflight" not in fake.names()


def test_reconnect_legacy_pixi_job_hint(fake):
    fake.hook_setup = HookSetup(ok=True, legacy_pixi_removed=True)
    r = invoke(["reconnect", "proj"])
    assert "reconnect /home/u/proj --pixi" in r.output
    fake.job_comment = "slurm-code;v=1;env=pixi;penv=default;manifest=m;prefix=p;pixi=x"
    r = invoke(["reconnect", "proj"])
    assert "--pixi" not in r.output


# ---------------------------------------------------------------------------
# pixi install on the login node (compute nodes may lack internet)
# ---------------------------------------------------------------------------

def test_pixi_installed_on_login_before_submit(fake):
    r = invoke(["submit", "--pixi", "proj"])
    assert r.exit_code == 0
    names = fake.names()
    assert names.index("preflight") < names.index("login_install") < names.index("submit")
    assert names.index("submit") < names.index("prepare")


def test_login_install_failure_falls_back_to_node(fake):
    fake.login_install_error = "nothing provides __cuda"
    r = invoke(["submit", "--pixi-env", "cuda", "proj"])
    assert r.exit_code == 0, r.output
    assert "retried on the compute node" in r.output and "__cuda" in r.output
    assert "submit" in fake.names() and "prepare" in fake.names()


@pytest.mark.parametrize("args", [["--conda", "x"], ["--uv"]])
def test_login_install_only_for_pixi(fake, args):
    # the real install_env_on_login is a no-op for conda/uv; the CLI calls it for pixi only
    assert invoke(["submit", *args, "proj"]).exit_code == 0
    assert "login_install" not in fake.names()


# ---------------------------------------------------------------------------
# VSCode interpreter setting check
# ---------------------------------------------------------------------------

def test_submit_checks_vscode_interpreter_against_chosen_env(fake):
    fake.vscode_warning = "Warning: interpreter gone"
    r = invoke(["submit", "--uv", "proj"])
    assert r.exit_code == 0, r.output
    (chk,) = fake.get("vscode_check")
    assert chk[1] == PROJ
    assert chk[2] == {"v": "1", "env": "uv", "venv": f"{PROJ}/.venv"}
    assert chk[3] == f"virtual environment {PROJ}/.venv"
    assert "Warning: interpreter gone" in r.output
    # Checked before submitting, so the user sees it early
    assert fake.names().index("vscode_check") < fake.names().index("submit")


def test_submit_without_env_still_checks(fake):
    r = invoke(["submit", "proj"])
    assert r.exit_code == 0, r.output
    (chk,) = fake.get("vscode_check")
    assert chk[2] == {} and chk[3] is None


def test_submit_without_directory_skips_check(fake):
    r = invoke(["submit"])
    assert "vscode_check" not in fake.names()


def test_reconnect_checks_against_job_comment(fake):
    fake.job_comment = "slurm-code;v=1;env=uv;venv=/home/u/proj/.venv"
    fake.vscode_warning = "Note: mismatch"
    r = invoke(["reconnect", "proj"])
    assert r.exit_code == 0, r.output
    (chk,) = fake.get("vscode_check")
    assert chk[2]["env"] == "uv"
    assert "Note: mismatch" in r.output
    assert fake.names()[-1] == "vscode"


def test_reconnect_checks_against_new_env(fake):
    fake.job_comment = "slurm-code;v=1;env=uv;venv=/home/u/proj/.venv"
    r = invoke(["reconnect", "proj", "--pixi"])
    assert r.exit_code == 0, r.output
    (chk,) = fake.get("vscode_check")
    assert chk[2]["env"] == "pixi" and chk[2]["prefix"] == f"{PROJ}/.pixi/envs/default"
