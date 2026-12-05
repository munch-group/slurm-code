# Plan v2: generic environment activation (--pixi / --conda / --uv) without generated files

v2 incorporates two adversarial reviews (A: hook & tool semantics; B: design, UX, migration, security).
Builds on the merged SLURM env hook (69eac76): `src/slurm_code/data/slurm-env-hook.sh` → `~/.slurm-code-hook.sh`, sourced from
`~/.bashrc`, selects the slurm-code job on the node (squeue `%i\t%k\t%j\t%Z`, cwd ⊂ WorkDir, tie → nothing) and exports VS_SLURM_*.

## Problem
`--pixi` writes `<DIRECTORY>/.slurm-code-pixi-env.sh` (login-node snapshot incl. its PATH), sourced via the RELATIVE bashrc line
`[ -f .slurm-code-pixi-env.sh ] && source .slurm-code-pixi-env.sh`: left behind, stale, runs a plantable file from any cwd, pixi-only.

## Facts (GenomeDK, 2026-12-05: pixi 0.81.0, Slurm 25.11.6, bash 5.1, NFS home)
- No conda/uv/modules for the user; conda users self-install. pixi in ~/.pixi/bin.
- Job comment round-trips verbatim via `squeue %k` (spaces, `;=/:`), ≥1024 chars OK, 1500 rejected. **The owner can change it on a
  running job: `scontrol update JobId=… Comment=…` works.**
- `pixi shell-hook --as-is`: ~90 ms warm / 413 ms cold on a compute node; never installs or touches the lock; for a NOT installed env it
  exits 0 and prints activation for a non-existent prefix. `--frozen` installs if missing. Concurrent installs are safe (pixi locks).
  `pixi lock --check` and `pixi install --locked|--frozen` exist.
- conda: `conda.sh` ~5 ms; `conda activate` 18.6 s cold / ~0.3 s warm on a compute node. venv activate ~5 ms.

## Definition of done
1. No activation file written anywhere; old `.slurm-code-pixi-env.sh` removed where found; the relative bashrc line is never added and is
   removed (with consent) where found.
2. `submit DIRECTORY --pixi [--pixi-env E] | --conda NAME_OR_PREFIX | --uv [--venv PATH]`; profile key `env =`; `--no-env`.
3. A terminal opened in DIRECTORY (or below) on the job node has the env active *after all of ~/.bashrc has run*, equivalent to running the
   tool's own activation by hand at that moment.
4. Never activates outside DIRECTORY, in job steps, during VSCODE_RESOLVING_ENVIRONMENT, or twice for the same env in nested shells.
5. Terminal start never installs, never touches pixi.lock; activation is interruptible (Ctrl-C) and bounded by a timeout; slow cold starts
   are reported, not silent.
6. Bad choices fail before sbatch where possible; node-side failures (install) are reported with the option to cancel the job.
7. Works under the user's set -e/-u/-f, aliases, nullglob/failglob, custom IFS; activation scripts see a normal top-level shell.
8. Tests (bash 3.2 + 5) incl. real-style `activate.d` scripts; GenomeDK end-to-end for all three tools.

## Design

### 0. Prerequisite bug fix: quote the sbatch command
`build_sbatch_command` joins unquoted options and `run_remote` wraps them in `ssh host '…'` (core.py:33-35, 91-137): a `;` in the comment,
or a DIRECTORY/conda path with spaces or `'`, breaks or injects. Change to building an argv list, `shlex.join` it, and run via
`ssh host bash -s` with the command on stdin (no outer single quotes). Test: run the produced command through `sh -c` with a fake
`sbatch` that records argv; assert exact argv incl. `;`, spaces, quotes, `$`.

### 1. CLI and profiles (fixes Click optional-value ambiguity, verified by reviewer: `submit --pixi ~/proj` ate DIRECTORY)
- Flags: `--pixi` (flag), `--pixi-env NAME` (implies --pixi), `--conda NAME_OR_PREFIX` (required value), `--uv` (flag), `--venv PATH`
  (implies --uv; relative to DIRECTORY), `--no-env` (drop a profile's env). More than one kind → usage error.
- All kinds require DIRECTORY (B7: without it WorkDir=$HOME and every shell under ~ would activate).
- Profile: `env = pixi | pixi:NAME | conda:NAME_OR_PREFIX | uv | uv:PATH`; legacy `pixi = true` ≡ `env = pixi`; both in the same
  resolved profile (incl. DEFAULT) → error. CLI beats profile.
- Parsing tests for every order: `submit --pixi DIR`, `submit DIR --pixi`, `--pixi --partition x DIR`, `--pixi-env cuda DIR`, etc.

### 2. Carrier: versioned job comment
`slurm-code;v=1;env=pixi;penv=NAME` | `…;env=conda;prefix=/abs;conda=/abs/bin/conda` | `…;env=uv;venv=/abs`. No env → `slurm-code`.
Values: no `;`, tab, newline, leading/trailing space; total ≤ 1000 → error. Hook accepts `slurm-code` and `slurm-code;*`, ignores
unknown fields, and does no activation if `v` is newer than it understands (prints one line). Paths in comments are visible to other
users via squeue like WorkDir already is — documented.

### 3. Submit flow
Pre-flight on the login node, before sbatch (one `ssh host bash -s` script; nothing submitted on error):
- pixi: pixi found (`command -v pixi || ~/.pixi/bin/pixi`); manifest discovered as pixi does (DIRECTORY or parents; pixi.toml or
  pyproject.toml with [tool.pixi]) via `pixi info --json --manifest-path DIR`; NAME is an environment of it; lock policy check (D3).
- conda: find conda: profile/CLI override `conda_exe`, else `CONDA_EXE`/`type -P conda` from `bash -ic` (user's own init), else
  `~/miniforge3 ~/mambaforge ~/miniconda3 ~/anaconda3 ~/micromamba`… `bin/conda`. Resolve NAME exactly as conda does: run
  `conda shell.posix activate NAME` and read CONDA_PREFIX from it (handles `base`, envs_dirs order, environments.txt). Error lists envs.
- uv: venv = `--venv` or `DIRECTORY/.venv`; `bin/activate` and `bin/python` exist.
After allocation, on the node (`ssh node bash -s`), replacing `setup_pixi_env`:
- pixi: `pixi install --manifest-path DIR -e NAME` with the D3 lock flag (on the node so GPU `system-requirements` like `__cuda` resolve),
  then a timed dry activation (warm-up). conda: timed dry activation. uv: `"$venv/bin/python" -c ''` (catches broken interpreter links).
- Failure → print the error and ask "Cancel job N? [Y/n]".
`reconnect DIR [--pixi …|--conda …|--uv …|--no-env]` (D7): runs the same pre-flight + node prep and `scontrol update JobId=… Comment=…`,
so the env can be set for jobs from older versions or changed without resubmitting. Without options reconnect warns if the job has no
env field but `DIRECTORY/.slurm-code-pixi-env.sh` existed.

### 4. Hook: decide at bashrc time, activate at first prompt (A2, A3, B3)
- Decision (inside the existing function, at bashrc time): after VS_SLURM_*, parse the comment fields (split on `;`, first `=`, no eval);
  activate only if env= present, cwd inside the job's WorkDir (realpath; never via the single-candidate fallback), SLURM_CODE_NO_ACTIVATE
  != 1, and the same env is not already active (realpath compare of PIXI_PROJECT_ROOT+PIXI_ENVIRONMENT_NAME / CONDA_PREFIX /
  VIRTUAL_ENV). A *different* active env (e.g. conda base from auto_activate_base) does not block: activating on top is what typing the
  command does. Store the decision in globals `_SLURM_CODE_ACT_*` and prepend a one-shot entry to PROMPT_COMMAND.
- Activation (at the first prompt, i.e. after the whole ~/.bashrc incl. later conda init/PATH/PS1; top-level scope, so `declare` in
  activation scripts is global): the PROMPT_COMMAND entry sources `~/.slurm-code-hook.sh`, which sees the pending globals and runs the
  activation at file top level (not in a function), then removes its PROMPT_COMMAND entry (string removal; works with bash 3.2 strings
  and bash 5 arrays left untouched) and unsets the globals. Around the activation it saves and restores: `set +e +u +f`,
  `shopt -u expand_aliases nullglob failglob nocasematch`, IFS default.
  - pixi: `out=$(builtin command timeout --foreground 10 "$pixi" shell-hook --manifest-path "$wd" -e "$penv" --shell bash --as-is 2>/dev/null)`;
    verify in a subshell `( eval "$out"; [ -d "$CONDA_PREFIX/conda-meta" ] )`; then `eval "$out"`.
  - conda: `. "$condabase/etc/profile.d/conda.sh"` (defines `conda`, needed for `conda deactivate`, also in nested shells);
    `out=$(builtin command timeout --foreground 30 "$conda_exe" shell.posix activate "$prefix")` then `eval "$out"` and `hash -r`
    — identical to what conda's own `conda activate` function does, but bounded and interruptible.
  - uv: `. "$venv/bin/activate"`.
  - Timing: if activation took > 2 s print `slurm-code: activated <kind> env in N s (cold file cache)`; on failure/timeout one line
    `slurm-code: could not activate <kind> env <x>: <reason>`. Ctrl-C only aborts the activation (bashrc already finished).
  - Commands run as `bash -ic 'cmd'` show no prompt → no activation (acceptable; documented).
- Hook file carries `# slurm-code-hook-version: N`; the installer refuses to replace a newer version (old clients still can → docs:
  upgrade all clients; the next new submit/reconnect restores it).

### 5. Removing the old mechanism
- Delete setup_pixi_env, PIXI_ENV_SCRIPT writing, PIXI_BASHRC_LINE; the bashrc prompt only adds the hook line.
- Env-hook setup also `rm -f DIRECTORY/.slurm-code-pixi-env.sh`. Docs: `find -L ~ /faststorage/… -name .slurm-code-pixi-env.sh` guidance.
- Old relative line (D2): if present (exact line match, commented-out lines ignored), prompt "Remove the unsafe line … from ~/.bashrc?
  [Y/n]"; back up to `~/.bashrc.slurm-code.bak`; rewrite by `cat > ~/.bashrc` through the link (never `sed -i`, which replaces symlinks);
  remove the preceding "# Added by slurm-code" comment only if it then has no slurm-code line under it.

### 6. Tests
- Hook: fake squeue comments (v1 fields, unknown fields, newer v, malicious values `$(…)`, backticks, quotes never executed); fake pixi
  shell-hook output that sources a fixture `activate.d` script which uses an unset variable, `declare`, and relies on globbing; fake conda
  base with real-shaped `conda.sh` + `conda shell.posix activate` emitter; fake venv. Run the PROMPT_COMMAND phase (`bash -i` with a
  script that sources bashrc-like content then evaluates PROMPT_COMMAND) under set -e/-u/-f, aliases (`alias cd=…`), nullglob/failglob.
  Cases: activation after a later "conda init + auto_activate_base" block wins; PROMPT_COMMAND entry removed after one run and user's
  PROMPT_COMMAND preserved; nested shell same env → skip; different env active → activates on top; outside WorkDir / fallback job → none;
  missing prefix → warning; timeout → warning (fake tool sleeping); realpath (symlinked DIRECTORY) handling.
- Python: sbatch argv quoting (§0); Click parsing matrix (§1); profile `env` parsing and conflict with `pixi`; comment build/validate;
  pre-flight and node scripts via fake ssh; bashrc line removal (symlinked .bashrc, commented line untouched, backup written); hook
  version no-downgrade.
- GenomeDK end-to-end (short jobs): pixi default + named env with an `activate.d` package (e.g. openjdk), conda (temporary Miniforge in a
  scratch dir) incl. `--conda base`, uv venv; reconnect switching env via scontrol update; terminal opened ≥10 min after warm-up to
  measure real cold/warm behaviour. Only a real VSCode session can confirm PROMPT_COMMAND interplay with VSCode shell integration —
  user check.

### 7. Docs
submit.md "Environment activation" (options, comment carrier, first-prompt activation, scope = DIRECTORY, opt-out
SLURM_CODE_NO_ACTIVATE, timing messages, `bash -ic` caveat; extension host / Python interpreter / Jupyter kernels do NOT get it — select the
env's interpreter in VSCode; set `python.terminal.activateEnvironment: false` (and the Python Environments extension's auto-activation
setting) to avoid double activation; security: activation runs code from the project (pixi [activation] scripts, activate.d, venv
activate) — keep project dirs non-group-writable). reconnect.md (new options). profiles.md (`env`, `conda_exe`, legacy `pixi`).
Upgrade notes.

## Decisions (made by the user, 2026-12-05)
- D2: old relative pixi line → prompt to remove, default Yes, with backup `~/.bashrc.slurm-code.bak`.
- D3: never rewrite pixi.lock → pre-flight `pixi lock --check`; outdated → fail with "run `pixi install` first"; install with `--frozen`.
- D7: `reconnect` can set/change the env via `scontrol update` (incl. jobs from older versions).

## Rejected review suggestions
- "Skip if any other env is active" (B10): would never activate for conda users with auto_activate_base; activating on top matches
  manual use. Same-env check kept.
- Lock-mtime staleness warning (B10): no reliable pixi install stamp verified; `--as-is` + D3 keeps the lock authoritative. Revisit later.
- Warn on group-writable project dirs (A11): docs only for now.

## Non-goals
mamba/micromamba envs as a kind (extensible via `env=`), modules, zsh/fish.

## Implementation notes (2026-12-05)

- **Changed during implementation:** GenomeDK compute nodes have no internet access ("Network unreachable"
  from `pixi install` on a node). pixi environments are therefore installed with `pixi install --frozen` on
  the login node before `sbatch` (shared filesystem; this also fails fast before allocation). If that fails
  (e.g. GPU `system-requirements` the login node lacks), the node retries `pixi install --frozen` from the
  shared package cache. The node step otherwise only warms up the activation.
- `pixi lock --check` alone rewrites/creates pixi.lock; the pre-flight uses `pixi lock --check --dry-run`.
- VSCode shell integration runs a saved copy of PROMPT_COMMAND (`__vsc_original_prompt_command`) inside a
  function; the hook removes its entry from both. In that copy, activation runs inside a function, so
  `declare` in an activation script would be local there (rare; not fixable from the hook).
- Verified end-to-end on GenomeDK (job on cn-1057, user's real ~/.bashrc with iTerm2/bash-preexec):
  pixi default and `extra` (real `activate.d` from `proj`: PROJ_DATA set), conda prefix env incl. `conda
  deactivate`, uv venv incl. `deactivate`, `--no-env`, reconnect switching env via `scontrol update`,
  activation only inside DIRECTORY, no double activation in nested shells. First-prompt cost: pixi ~0.4–0.5 s,
  conda ~0.8 s, uv ~30 ms.
- Warm-up persistence: a conda terminal opened 11 min after the warm-up activated in 0.4–0.5 s (vs 18.6 s
  fully cold). Measured on an otherwise idle job; heavy memory pressure in the job could still evict caches.
