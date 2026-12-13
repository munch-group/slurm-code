"""Tests for the VSCode interpreter-setting check (vscode_settings.py).

The remote scripts run locally through a fake ``ssh`` (as in test_env_setup).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from slurm_code import vscode_settings as vs

# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_strip_jsonc_comments_and_trailing_commas():
    text = """{
      // a comment with "quotes"
      "python.defaultInterpreterPath": "${workspaceFolder}/.venv/bin/python", /* x */
      "url": "http://example.org/a//b",
      "odd": "a,}",
      "list": [1, 2,],
    }"""
    assert vs.read_interpreter_setting(text) == "${workspaceFolder}/.venv/bin/python"
    import json
    data = json.loads(vs.strip_jsonc(text))
    assert data["url"] == "http://example.org/a//b"
    assert data["odd"] == "a,}"
    assert data["list"] == [1, 2]


def test_strip_jsonc_escaped_quote_in_string():
    text = '{"a": "x\\" // not a comment", "python.defaultInterpreterPath": "/p"}'
    assert vs.read_interpreter_setting(text) == "/p"


@pytest.mark.parametrize("text", [
    "", "not json", "[]", '{"python.defaultInterpreterPath": 3}', '{"other": "x"}',
])
def test_read_interpreter_setting_absent_or_invalid(text):
    assert vs.read_interpreter_setting(text) is None


@pytest.mark.parametrize("value,expected", [
    ("${workspaceFolder}/.pixi/envs/default/bin/python", "/w/proj/.pixi/envs/default/bin/python"),
    (".venv/bin/python", "/w/proj/.venv/bin/python"),
    ("./.venv/bin/python", "/w/proj/.venv/bin/python"),
    ("/opt/py/bin/python3", "/opt/py/bin/python3"),
    ("~/miniforge3/bin/python", "/h/miniforge3/bin/python"),
    ("${userHome}/x/bin/python", "/h/x/bin/python"),
    ("/x/${workspaceFolderBasename}/bin/python", "/x/proj/bin/python"),
    ("python", None),
    ("python3", None),
    ("", None),
    ("  ", None),
    ("${env:CONDA_PREFIX}/bin/python", None),
])
def test_resolve_interpreter_path(value, expected):
    assert vs.resolve_interpreter_path(value, "/w/proj", "/h") == expected


def test_env_root():
    assert vs.env_root({"env": "pixi", "prefix": "/p"}) == "/p"
    assert vs.env_root({"env": "conda", "prefix": "/c"}) == "/c"
    assert vs.env_root({"env": "uv", "venv": "/v"}) == "/v"
    assert vs.env_root({}) is None


def test_parse_settings_output():
    out = "SC:home=/h\nSC:settings-begin\n{\n}\n\nSC:settings-end\n"
    assert vs.parse_settings_output(out) == {"home": "/h", "settings": "{\n}\n"}
    assert vs.parse_settings_output("SC:home=/h\n") == {"home": "/h"}


# ---------------------------------------------------------------------------
# End to end through a fake ssh
# ---------------------------------------------------------------------------

def _exe(path: Path, content: str = "#!/bin/sh\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def proj(tmp_path: Path, monkeypatch) -> Path:
    bindir = tmp_path / "bin"
    _exe(bindir / "ssh", '#!/bin/sh\nshift\nexec /bin/sh -c "$*"\n')
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    p = tmp_path / "my proj"  # space: paths must be quoted
    (p / ".vscode").mkdir(parents=True)
    return p.resolve()


def _settings(proj: Path, value: str) -> None:
    (proj / ".vscode" / "settings.json").write_text(
        '{\n  // comment\n  "python.defaultInterpreterPath": "%s",\n}\n' % value  # noqa: UP031
    )


def _uv(proj: Path):
    venv = f"{proj}/.venv"
    return {"env": "uv", "venv": venv}, f"virtual environment {venv}"


def test_missing_interpreter_warns(proj):
    """The real case: settings point at a pixi env that is not installed."""
    _settings(proj, "${workspaceFolder}/.pixi/envs/default/bin/python")
    _exe(proj / ".venv" / "bin" / "python")
    fields, desc = _uv(proj)
    msg = vs.interpreter_warning(str(proj), fields, desc, "host")
    assert msg is not None and msg.startswith("Warning:")
    assert "does not exist" in msg and "invalid Python interpreter" in msg
    assert f"{proj}/.pixi/envs/default/bin/python" in msg


def test_missing_interpreter_warns_without_env(proj):
    _settings(proj, ".venv/bin/python")
    msg = vs.interpreter_warning(str(proj), {}, None, "host")
    assert msg is not None and "does not exist" in msg


def test_mismatched_env_notes(proj):
    _settings(proj, "${workspaceFolder}/.pixi/envs/default/bin/python")
    _exe(proj / ".pixi" / "envs" / "default" / "bin" / "python")
    _exe(proj / ".venv" / "bin" / "python")
    fields, desc = _uv(proj)
    msg = vs.interpreter_warning(str(proj), fields, desc, "host")
    assert msg is not None and msg.startswith("Note:")
    assert desc in msg
    assert f"({proj}/.venv)" not in msg  # path already in the description


def test_matching_env_is_quiet(proj):
    _settings(proj, "${workspaceFolder}/.venv/bin/python")
    _exe(proj / ".venv" / "bin" / "python")
    fields, desc = _uv(proj)
    assert vs.interpreter_warning(str(proj), fields, desc, "host") is None


def test_symlinked_venv_python_matches(proj, tmp_path):
    """A venv's python is a symlink to a base interpreter elsewhere: still a match."""
    base = tmp_path / "base" / "bin" / "python3"
    _exe(base)
    (proj / ".venv" / "bin").mkdir(parents=True)
    (proj / ".venv" / "bin" / "python").symlink_to(base)
    _settings(proj, ".venv/bin/python")
    fields, desc = _uv(proj)
    assert vs.interpreter_warning(str(proj), fields, desc, "host") is None


def test_env_reached_through_symlinked_dir_matches(proj, tmp_path):
    real = tmp_path / "real-envs" / "default"
    _exe(real / "bin" / "python")
    (proj / ".pixi" / "envs").mkdir(parents=True)
    (proj / ".pixi" / "envs" / "default").symlink_to(real)
    _settings(proj, "${workspaceFolder}/.pixi/envs/default/bin/python")
    fields = {"env": "pixi", "prefix": str(real)}
    assert vs.interpreter_warning(str(proj), fields, "pixi environment 'default'", "h") is None


def test_existing_interpreter_without_env_is_quiet(proj):
    _settings(proj, "/bin/sh")
    assert vs.interpreter_warning(str(proj), {}, None, "host") is None


def test_no_settings_file_or_setting_is_quiet(proj):
    fields, desc = _uv(proj)
    assert vs.interpreter_warning(str(proj), fields, desc, "host") is None
    (proj / ".vscode" / "settings.json").write_text('{"editor.tabSize": 4}')
    assert vs.interpreter_warning(str(proj), fields, desc, "host") is None


def test_bare_command_is_not_checked(proj):
    _settings(proj, "python")
    assert vs.interpreter_warning(str(proj), {}, None, "host") is None


def test_ssh_failure_is_quiet(proj, tmp_path):
    _exe(tmp_path / "bin" / "ssh", "#!/bin/sh\nexit 255\n")
    _settings(proj, ".venv/bin/python")
    assert vs.interpreter_warning(str(proj), {}, None, "host") is None


def test_missing_interpreter_inside_env_being_prepared_is_quiet(proj):
    """pixi may only get installed on the compute node, after this check."""
    _settings(proj, "${workspaceFolder}/.pixi/envs/default/bin/python")
    fields = {"env": "pixi", "prefix": f"{proj}/.pixi/envs/default"}
    assert vs.interpreter_warning(str(proj), fields, "pixi environment 'default'", "h") is None
