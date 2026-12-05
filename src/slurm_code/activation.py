"""Environment activation (pixi / conda / uv) for slurm-code jobs.

The chosen environment is recorded in the SLURM job's comment, e.g.::

    slurm-code;v=1;env=pixi;penv=default;manifest=/p/pixi.toml;prefix=/p/.pixi/envs/default;pixi=/h/.pixi/bin/pixi
    slurm-code;v=1;env=conda;prefix=/h/miniforge3/envs/x;conda=/h/miniforge3/bin/conda
    slurm-code;v=1;env=uv;venv=/p/.venv

The shell hook (``data/slurm-env-hook.sh``) reads the comment of the job
running on the node and activates the environment at the first prompt of a
terminal opened inside the job's directory. Nothing is written to disk, and
the setting disappears with the job.

This module validates the user's choice, builds the bash scripts that check
the environment on the cluster (pre-flight, before ``sbatch``) and prepare it
on the allocated node, and builds/parses the comment.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

KINDS = ("pixi", "conda", "uv")
COMMENT_TAG = "slurm-code"
COMMENT_VERSION = "1"
MAX_COMMENT_LEN = 1000
_TRUE = ("true", "yes", "1", "on")
_FIELD_ORDER = {
    "pixi": ("penv", "manifest", "prefix", "pixi"),
    "conda": ("prefix", "conda"),
    "uv": ("venv",),
}
_OUT_PREFIX = "SC:"


class EnvError(Exception):
    """A user-facing problem with the requested environment."""


@dataclass(frozen=True)
class EnvSpec:
    """The environment the user asked for (before resolving it on the cluster).

    *name* is the pixi environment (pixi), the env name or prefix (conda) or
    the venv path relative to DIRECTORY (uv); None means the default.
    """

    kind: str
    name: Optional[str] = None

    def describe(self) -> str:
        if self.kind == "pixi":
            return f"pixi environment '{self.name or 'default'}'"
        if self.kind == "conda":
            return f"conda environment '{self.name}'"
        return f"virtual environment '{self.name or '.venv'}'"


@dataclass
class ResolvedEnv:
    """An environment resolved on the cluster, ready to be put in a comment."""

    spec: EnvSpec
    fields: Dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Choosing the environment (CLI flags and profile)
# ---------------------------------------------------------------------------

def parse_env_value(value: str) -> Optional[EnvSpec]:
    """Parse a profile ``env`` value: ``pixi[:NAME]``, ``conda:NAME``, ``uv[:PATH]``.

    ``none``/``false``/``no``/empty mean no environment.
    """
    text = value.strip()
    if text.lower() in ("", "none", "false", "no", "off"):
        return None
    kind, _, name = text.partition(":")
    kind = kind.strip().lower()
    name = name.strip() or None
    if kind not in KINDS:
        raise EnvError(
            f"Invalid env '{value}' in profile: use pixi[:NAME], conda:NAME or uv[:PATH]."
        )
    if kind == "conda" and not name:
        raise EnvError("Profile env 'conda' needs a name or prefix: env = conda:NAME")
    return EnvSpec(kind, name)


def select_env_spec(
    *,
    pixi: bool = False,
    pixi_env: Optional[str] = None,
    conda: Optional[str] = None,
    uv: bool = False,
    venv: Optional[str] = None,
    no_env: bool = False,
    profile: Optional[Mapping[str, str]] = None,
) -> Optional[EnvSpec]:
    """Combine CLI options and profile values into one EnvSpec (or None).

    CLI options win over the profile; ``--no-env`` drops a profile's env.
    The legacy profile key ``pixi = true`` means ``env = pixi``; setting both
    ``pixi`` and ``env`` is an error.
    """
    chosen: List[EnvSpec] = []
    if pixi or pixi_env:
        chosen.append(EnvSpec("pixi", pixi_env or None))
    if conda:
        chosen.append(EnvSpec("conda", conda))
    if uv or venv:
        chosen.append(EnvSpec("uv", venv or None))
    if len(chosen) > 1:
        raise EnvError("Choose only one of --pixi, --conda and --uv.")
    if chosen and no_env:
        raise EnvError("--no-env cannot be combined with --pixi, --conda or --uv.")
    if chosen:
        return chosen[0]
    if no_env:
        return None

    profile = profile or {}
    if "env" in profile and "pixi" in profile:
        raise EnvError(
            "The profile sets both 'env' and the legacy 'pixi' key; remove 'pixi' "
            "(use env = pixi instead)."
        )
    if "env" in profile:
        return parse_env_value(profile["env"])
    if str(profile.get("pixi", "")).strip().lower() in _TRUE:
        return EnvSpec("pixi")
    return None


# ---------------------------------------------------------------------------
# Job comment
# ---------------------------------------------------------------------------

def _check_value(key: str, value: str) -> None:
    if not value:
        raise EnvError(f"Empty value for '{key}'.")
    bad = [c for c in (";", "\t", "\n", "\r") if c in value]
    if bad or value != value.strip():
        raise EnvError(
            f"Cannot use '{value}' ({key}): paths and names must not contain ';', "
            "tabs, newlines or leading/trailing spaces."
        )


def build_comment(resolved: Optional[ResolvedEnv]) -> str:
    """Build the sbatch ``--comment`` value tagging a slurm-code job."""
    if resolved is None:
        return COMMENT_TAG
    kind = resolved.spec.kind
    parts = [COMMENT_TAG, f"v={COMMENT_VERSION}", f"env={kind}"]
    for key in _FIELD_ORDER[kind]:
        value = resolved.fields[key]
        _check_value(key, value)
        parts.append(f"{key}={value}")
    comment = ";".join(parts)
    if len(comment) > MAX_COMMENT_LEN:
        raise EnvError(
            f"The environment paths are too long to record in the job comment "
            f"({len(comment)} > {MAX_COMMENT_LEN} characters)."
        )
    return comment


def parse_comment(comment: str) -> Dict[str, str]:
    """Parse a job comment into its fields ({} if it is not a slurm-code env comment)."""
    if not comment.startswith(COMMENT_TAG + ";"):
        return {}
    fields: Dict[str, str] = {}
    for part in comment[len(COMMENT_TAG) + 1:].split(";"):
        key, sep, value = part.partition("=")
        if sep:
            fields[key] = value
    return fields


def describe_comment(comment: str) -> Optional[str]:
    """Human-readable description of the environment in a comment, if any."""
    fields = parse_comment(comment)
    kind = fields.get("env")
    if kind == "pixi":
        return f"pixi environment '{fields.get('penv', 'default')}'"
    if kind == "conda":
        return f"conda environment {fields.get('prefix', '?')}"
    if kind == "uv":
        return f"virtual environment {fields.get('venv', '?')}"
    return None


# ---------------------------------------------------------------------------
# Remote scripts
# ---------------------------------------------------------------------------

def _q(value: Optional[str]) -> str:
    return shlex.quote(value or "")


def _fail(msg_expr: str) -> str:
    return f'{{ printf "%s\\n" {msg_expr} >&2; exit 3; }}'


def preflight_script(spec: EnvSpec, directory: str, conda_exe: Optional[str] = None) -> str:
    """Bash script run on the login node before ``sbatch``.

    Checks that the environment exists (without changing anything) and
    prints ``SC:key=value`` lines that :func:`parse_preflight` turns into a
    :class:`ResolvedEnv`. Exits 3 with a message on stderr on failure.
    """
    head = f"set -u\ndir={_q(directory)}\ncd -- \"$dir\" || exit 3\n"
    if spec.kind == "pixi":
        return head + (
            "pixi=$(command -v pixi 2>/dev/null || true)\n"
            '[ -n "$pixi" ] || pixi="$HOME/.pixi/bin/pixi"\n'
            '[ -x "$pixi" ] || '
            + _fail("\"pixi was not found on the cluster (looked on PATH and in ~/.pixi/bin).\"")
            + "\n"
            'echo "SC:pixi=$pixi"\n'
            'info=$("$pixi" info --json 2>/dev/null) || '
            + _fail("\"'pixi info' failed in $dir.\"")
            + "\n"
            'echo "SC:json-begin"\nprintf "%s\\n" "$info"\necho "SC:json-end"\n'
            # --dry-run: `pixi lock --check` alone rewrites (or creates) pixi.lock
            'if "$pixi" lock --check --dry-run >/dev/null 2>&1; then echo "SC:lock=ok"; '
            'else echo "SC:lock=outdated"; fi\n'
        )
    if spec.kind == "conda":
        return head + (
            f"name={_q(spec.name)}\n"
            f"ce={_q(conda_exe)}\n"
            # The user's own conda setup (conda init) in an interactive shell
            'if [ -z "$ce" ]; then\n'
            "    ce=$(timeout 30 bash -ic 'printf \"\\nSC:%s\\n\" \"${CONDA_EXE:-}\"' </dev/null 2>/dev/null"
            " | sed -n 's/^SC://p' | tail -n 1)\n"
            "fi\n"
            '[ -n "$ce" ] || ce=$(type -P conda 2>/dev/null || true)\n'
            'for d in "$HOME/miniforge3" "$HOME/mambaforge" "$HOME/miniconda3" "$HOME/anaconda3" '
            '"$HOME/micromamba" "$HOME/conda"; do\n'
            '    [ -z "$ce" ] && [ -x "$d/bin/conda" ] && ce="$d/bin/conda"\n'
            "done\n"
            '[ -n "$ce" ] && [ -x "$ce" ] || '
            + _fail(
                "\"conda was not found on the cluster. Set conda_exe in your profile or pass "
                "--conda-exe PATH (e.g. ~/miniforge3/bin/conda).\""
            )
            + "\n"
            'base=${ce%/*}; base=${base%/*}\n'
            '[ -f "$base/etc/profile.d/conda.sh" ] || '
            + _fail("\"$ce does not look like a conda installation (no $base/etc/profile.d/conda.sh).\"")
            + "\n"
            # Resolve NAME exactly as `conda activate NAME` would
            'out=$("$ce" shell.posix activate "$name" 2>&1) || '
            + _fail("\"conda cannot activate '$name': $out\"")
            + "\n"
            "prefix=$( eval \"$out\" >/dev/null 2>&1; printf '%s' \"${CONDA_PREFIX:-}\" )\n"
            '[ -n "$prefix" ] && [ -d "$prefix/conda-meta" ] || '
            + _fail("\"conda environment '$name' not found.\"")
            + "\n"
            'prefix=$(cd -- "$prefix" && pwd -P)\n'
            'echo "SC:prefix=$prefix"\necho "SC:conda=$ce"\n'
        )
    if spec.kind == "uv":
        return head + (
            f"venv={_q(spec.name or '.venv')}\n"
            '[ -d "$venv" ] || '
            + _fail(
                "\"No virtual environment at $dir/$venv. Create it on the cluster first "
                "(uv sync or uv venv).\""
            )
            + "\n"
            'v=$(cd -- "$venv" && pwd -P) || exit 3\n'
            '[ -f "$v/bin/activate" ] && [ -e "$v/bin/python" ] || '
            + _fail("\"$v is not a virtual environment (no bin/activate or bin/python).\"")
            + "\n"
            'echo "SC:venv=$v"\n'
        )
    raise ValueError(f"unknown environment kind {spec.kind!r}")


def _parse_output(stdout: str) -> Tuple[Dict[str, str], str]:
    values: Dict[str, str] = {}
    json_lines: List[str] = []
    in_json = False
    for line in stdout.splitlines():
        if line == "SC:json-begin":
            in_json = True
        elif line == "SC:json-end":
            in_json = False
        elif in_json:
            json_lines.append(line)
        elif line.startswith(_OUT_PREFIX) and "=" in line:
            key, _, value = line[len(_OUT_PREFIX):].partition("=")
            values[key] = value
    return values, "\n".join(json_lines)


def parse_preflight(spec: EnvSpec, directory: str, stdout: str) -> ResolvedEnv:
    """Turn the output of :func:`preflight_script` into a ResolvedEnv.

    Raises EnvError with a user-facing message if the environment is unusable.
    """
    values, json_text = _parse_output(stdout)
    if spec.kind == "pixi":
        try:
            info = json.loads(json_text)
        except ValueError as e:
            raise EnvError(f"Could not read 'pixi info --json' output: {e}") from e
        project = info.get("project_info") or info.get("workspace_info")
        if not project or not project.get("manifest_path"):
            raise EnvError(
                f"No pixi workspace found in {directory} or its parent directories "
                "(pixi.toml, or pyproject.toml with [tool.pixi])."
            )
        manifest = project["manifest_path"]
        name = spec.name or "default"
        envs = {e.get("name"): e for e in info.get("environments_info") or []}
        if name not in envs:
            available = ", ".join(sorted(str(n) for n in envs)) or "none"
            raise EnvError(
                f"pixi environment '{name}' is not defined in {manifest} "
                f"(available: {available})."
            )
        prefix = envs[name].get("prefix")
        if not prefix:
            raise EnvError(f"pixi did not report where environment '{name}' is installed.")
        if values.get("lock") != "ok":
            manifest_dir = manifest.rsplit("/", 1)[0]
            raise EnvError(
                f"pixi.lock in {manifest_dir} is missing or out of date with the manifest. "
                f"Run `pixi install` there first; slurm-code never rewrites pixi.lock."
            )
        return ResolvedEnv(
            spec,
            {"penv": name, "manifest": manifest, "prefix": prefix, "pixi": values.get("pixi", "")},
        )
    if spec.kind == "conda":
        if not values.get("prefix") or not values.get("conda"):
            raise EnvError("Could not resolve the conda environment.")
        return ResolvedEnv(spec, {"prefix": values["prefix"], "conda": values["conda"]})
    if spec.kind == "uv":
        if not values.get("venv"):
            raise EnvError("Could not resolve the virtual environment.")
        return ResolvedEnv(spec, {"venv": values["venv"]})
    raise ValueError(f"unknown environment kind {spec.kind!r}")


def login_install_script(resolved: ResolvedEnv) -> str:
    """Bash script installing a pixi environment on the login node.

    Compute nodes may have no internet access (as on GenomeDK), so packages
    are downloaded and the environment installed on the login node, which
    shares the filesystem. ``--frozen`` installs exactly what pixi.lock says
    and never touches it. A no-op if the environment is already installed.
    """
    if resolved.spec.kind != "pixi":
        raise ValueError("only pixi environments are installed by slurm-code")
    f = resolved.fields
    return "\n".join([
        "set -u",
        f"pixi={_q(f['pixi'])}; manifest={_q(f['manifest'])}; penv={_q(f['penv'])}",
        '[ -x "$pixi" ] || pixi=$(command -v pixi) || pixi="$HOME/.pixi/bin/pixi"',
        '"$pixi" install --frozen --manifest-path "$manifest" -e "$penv" >&2 || exit 3',
    ]) + "\n"


def node_prepare_script(resolved: ResolvedEnv) -> str:
    """Bash script run on the allocated node after the job starts.

    pixi: ``pixi install --frozen`` again -- a no-op when the login node
    already installed the environment; otherwise (e.g. a GPU environment
    whose system requirements only the node satisfies) it installs from
    the shared package cache. Never touches pixi.lock.
    All kinds: runs the activation once and starts the environment's Python,
    so the node's file caches are warm when the first terminal opens.
    Prints ``SC:seconds=N``; exits non-zero with a message on failure.
    """
    f = resolved.fields
    kind = resolved.spec.kind
    lines = ["set -u", "start=$(date +%s)", "to=''", "command -v timeout >/dev/null 2>&1 && to='timeout 300'"]
    if kind == "pixi":
        lines += [
            f"pixi={_q(f['pixi'])}; manifest={_q(f['manifest'])}; penv={_q(f['penv'])}; prefix={_q(f['prefix'])}",
            '[ -x "$pixi" ] || pixi=$(command -v pixi) || pixi="$HOME/.pixi/bin/pixi"',
            # no timeout: a first install can legitimately take minutes
            '"$pixi" install --frozen --manifest-path "$manifest" -e "$penv" >&2 || '
            + _fail("\"pixi install --frozen -e $penv failed.\""),
            'out=$($to "$pixi" shell-hook --manifest-path "$manifest" -e "$penv" --shell bash --as-is) || '
            + _fail("\"pixi shell-hook failed.\""),
            '( eval "$out" >/dev/null 2>&1; [ -d "$prefix/conda-meta" ] ) || '
            + _fail("\"pixi environment $penv is not installed at $prefix.\""),
            '[ -x "$prefix/bin/python" ] && ( eval "$out" >/dev/null 2>&1; $to "$prefix/bin/python" -c "" ) >/dev/null 2>&1',
        ]
    elif kind == "conda":
        lines += [
            f"prefix={_q(f['prefix'])}; ce={_q(f['conda'])}",
            'base=${ce%/*}; base=${base%/*}',
            '( . "$base/etc/profile.d/conda.sh" && out=$($to "$ce" shell.posix activate "$prefix") '
            '&& eval "$out" >/dev/null 2>&1 && [ "${CONDA_PREFIX:-}" = "$prefix" ] ) || '
            + _fail("\"conda could not activate $prefix on the node.\""),
            '[ -x "$prefix/bin/python" ] && $to "$prefix/bin/python" -c "" >/dev/null 2>&1',
        ]
    elif kind == "uv":
        lines += [
            f"venv={_q(f['venv'])}",
            '$to "$venv/bin/python" -c "" || '
            + _fail("\"$venv/bin/python does not run on the node (broken virtual environment?).\""),
        ]
    else:
        raise ValueError(f"unknown environment kind {kind!r}")
    lines += ['echo "SC:seconds=$(( $(date +%s) - start ))"', "exit 0"]
    return "\n".join(lines) + "\n"


def parse_seconds(stdout: str) -> Optional[int]:
    """Seconds reported by :func:`node_prepare_script`, if any."""
    values, _ = _parse_output(stdout)
    try:
        return int(values["seconds"])
    except (KeyError, ValueError):
        return None
