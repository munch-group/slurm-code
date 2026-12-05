"""Warn when a project's VSCode interpreter setting won't work on the cluster.

VSCode's Python extension uses ``python.defaultInterpreterPath`` from the
project's ``.vscode/settings.json`` (until an interpreter is picked by hand).
If that path does not exist, it shows "An invalid Python interpreter is
selected"; if it is a different environment from the one slurm-code activates
in terminals, IntelliSense/debugging/tests and the terminal disagree.

slurm-code only reads the settings file; it never changes it.
"""

import json
import posixpath
import re
import shlex
from typing import Dict, Optional

SETTINGS_FILE = ".vscode/settings.json"
SETTING_KEY = "python.defaultInterpreterPath"

_BEGIN = "SC:settings-begin"
_END = "SC:settings-end"


def _string_end(text: str, i: int) -> int:
    """Index just past the JSON string literal starting at ``text[i] == '"'``."""
    j, n = i + 1, len(text)
    while j < n and text[j] != '"':
        j += 2 if text[j] == "\\" else 1
    return j + 1


def strip_jsonc(text: str) -> str:
    """Remove ``//`` and ``/* */`` comments and trailing commas (VSCode's JSONC).

    String literals are left untouched, so ``"http://..."`` survives.
    """
    out = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            j = _string_end(text, i)
            out.append(text[i:j])
            i = j
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(text[i])
            i += 1
    text = "".join(out)
    # Second pass: drop commas directly followed (after whitespace) by } or ].
    out = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            j = _string_end(text, i)
            out.append(text[i:j])
            i = j
            continue
        if text[i] == ",":
            m = re.match(r"\s*[}\]]", text[i + 1:])
            if m:
                i += 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def read_interpreter_setting(text: str) -> Optional[str]:
    """Return ``python.defaultInterpreterPath`` from settings text, if set."""
    try:
        data = json.loads(strip_jsonc(text))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    value = data.get(SETTING_KEY)
    return value if isinstance(value, str) else None


def resolve_interpreter_path(value: str, directory: str, home: str) -> Optional[str]:
    """Turn the setting into an absolute path on the cluster.

    Returns None when the value is not a path we can check: empty, a bare
    command such as ``python`` (looked up on PATH), or containing variables
    other than ``${workspaceFolder}``, ``${workspaceFolderBasename}`` and
    ``${userHome}``.
    """
    v = value.strip()
    if not v:
        return None
    v = v.replace("${workspaceFolder}", directory)
    v = v.replace("${workspaceFolderBasename}", posixpath.basename(directory.rstrip("/")))
    if home:
        v = v.replace("${userHome}", home)
        if v == "~" or v.startswith("~/"):
            v = home + v[1:]
    if "${" in v or v.startswith("~"):
        return None
    if "/" not in v:
        return None
    if not v.startswith("/"):
        v = posixpath.join(directory, v)
    return posixpath.normpath(v)


def env_root(fields: Dict[str, str]) -> Optional[str]:
    """Directory of the activated environment, from job-comment style fields."""
    kind = fields.get("env")
    if kind in ("pixi", "conda"):
        return fields.get("prefix") or None
    if kind == "uv":
        return fields.get("venv") or None
    return None


def read_settings_script(directory: str) -> str:
    """Bash script printing $HOME and the project's settings file (if any)."""
    path = posixpath.join(directory, SETTINGS_FILE)
    return "\n".join([
        'printf "SC:home=%s\\n" "$HOME"',
        f"if [ -f {shlex.quote(path)} ]; then",
        f"  echo {_BEGIN}; cat {shlex.quote(path)}; echo; echo {_END}",
        "fi",
    ]) + "\n"


def parse_settings_output(stdout: str) -> Dict[str, str]:
    """Parse :func:`read_settings_script` output into ``home`` and ``settings``."""
    result: Dict[str, str] = {}
    lines = stdout.splitlines()
    for idx, line in enumerate(lines):
        if line.startswith("SC:home=") and "home" not in result:
            result["home"] = line[len("SC:home="):]
        elif line == _BEGIN and "settings" not in result:
            body = []
            for rest in lines[idx + 1:]:
                if rest == _END:
                    break
                body.append(rest)
            result["settings"] = "\n".join(body)
    return result


def check_path_script(path: str, root: Optional[str]) -> str:
    """Bash script reporting whether *path* is runnable and where it really lives.

    Prints the physical directory of the interpreter (symlinks in the
    directory resolved, but not the interpreter itself, since a venv's
    ``python`` is normally a symlink to a base interpreter elsewhere), and the
    physical path of the environment root.
    """
    lines = [
        f"p={shlex.quote(path)}",
        'if [ -x "$p" ] && [ ! -d "$p" ]; then echo SC:exists=1; else echo SC:exists=0; fi',
        'd=$(cd "$(dirname "$p")" 2>/dev/null && pwd -P) && printf "SC:pdir=%s\\n" "$d"',
    ]
    if root:
        lines += [
            f"r={shlex.quote(root)}",
            'rr=$(cd "$r" 2>/dev/null && pwd -P) && printf "SC:root=%s\\n" "$rr"',
        ]
    # A non-zero exit means "ssh failed" to the caller; missing paths are not that.
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def _values(stdout: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for line in stdout.splitlines():
        if line.startswith("SC:") and "=" in line:
            key, _, value = line[3:].partition("=")
            values.setdefault(key, value)
    return values


def build_warning(
    value: str,
    path: str,
    check_stdout: str,
    env_description: Optional[str],
    root: Optional[str],
) -> Optional[str]:
    """Decide what (if anything) to warn about, from :func:`check_path_script` output."""
    values = _values(check_stdout)
    shown = value if value == path else f"{value} (= {path})"
    inside_env = bool(root) and (path + "/").startswith(
        posixpath.normpath(root) + "/"
    )
    if values.get("exists") != "1":
        if inside_env:
            # slurm-code installs/prepares that environment itself (pixi may
            # only be installed on the compute node), so it is not wrong.
            return None
        return (
            f"Warning: {SETTINGS_FILE} sets {SETTING_KEY} to {shown}, which does not "
            "exist on the cluster. VSCode will say \"An invalid Python interpreter is "
            "selected\". Point the setting at an existing interpreter, or remove it."
        )
    if not (env_description and root):
        return None
    pdir = values.get("pdir") or posixpath.dirname(path)
    rroot = values.get("root") or root
    if (pdir + "/").startswith(rroot.rstrip("/") + "/"):
        return None
    where = "" if root in env_description else f" ({root})"
    return (
        f"Note: {SETTINGS_FILE} sets {SETTING_KEY} to {shown}, but terminals will "
        f"activate the {env_description}{where}. VSCode's Python features "
        "(IntelliSense, debugging, tests) may then use a different environment than "
        "your terminals. Change or remove the setting if that is not intended."
    )


def interpreter_warning(
    directory: str,
    fields: Dict[str, str],
    env_description: Optional[str],
    host: str = "gdk",
) -> Optional[str]:
    """Check the project's VSCode interpreter setting on *host*.

    *fields* are the job-comment fields of the environment terminals will
    activate ({} for none). Returns a message to show, or None. Never raises:
    this is advice, and must not stop a submit or reconnect.
    """
    from slurm_code.core import run_remote_script

    try:
        result = run_remote_script(read_settings_script(directory), host)
        if result.returncode != 0:
            return None
        out = parse_settings_output(result.stdout)
        if "settings" not in out:
            return None
        value = read_interpreter_setting(out["settings"])
        if value is None:
            return None
        path = resolve_interpreter_path(value, directory, out.get("home", ""))
        if path is None:
            return None
        root = env_root(fields)
        check = run_remote_script(check_path_script(path, root), host)
        if check.returncode != 0:
            return None
        return build_warning(value, path, check.stdout, env_description, root)
    except Exception:  # noqa: BLE001 - advisory check only
        return None
