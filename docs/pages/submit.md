---
title: Submitting Jobs
---

The `submit` command creates a SLURM job, waits for a node to be allocated and ready, then opens VSCode connected to that node.

## Usage

```bash
slurm-code submit [OPTIONS] [DIRECTORY]
```

`DIRECTORY` is an optional path on the remote host to open in VSCode. Relative paths are resolved relative to `$HOME`. If omitted, VSCode opens the welcome screen on the allocated node.

## Examples

Submit with default settings and open a project directory:

```bash
slurm-code submit ~/my-project
```

Request more memory and a longer walltime:

```bash
slurm-code submit -m 16g -t 12:00:00 ~/my-project
```

Submit to the GPU partition with a named profile:

```bash
slurm-code submit -P gpu ~/my-project
```

Override a profile's walltime from the command line:

```bash
slurm-code submit -P gpu -t 24:00:00 ~/my-project
```

Activate the project's pixi environment (or its `cuda` environment) in terminals:

```bash
slurm-code submit --pixi ~/my-project
slurm-code submit --pixi-env cuda ~/my-project
```

Activate a conda environment, or the project's `.venv` (uv):

```bash
slurm-code submit --conda myenv ~/my-project
slurm-code submit --uv ~/my-project
```

Submit without opening a specific directory:

```bash
slurm-code submit -A my_account
```

## Options

### Resource allocation

| Option | Default | Description |
|--------|---------|-------------|
| `-A`, `--account` | | Charge job to specified account |
| `-c`, `--cpus-per-task` | `1` | CPUs per task |
| `-n`, `--ntasks` | `1` | Number of tasks |
| `-N`, `--nodes` | | Number of nodes (`N` or `min-max`) |
| `--ntasks-per-node` | | Tasks per node |
| `--mincpus` | | Minimum logical processors per node |
| `--cpus-per-gpu` | | CPUs per allocated GPU |

### Memory

| Option | Default | Description |
|--------|---------|-------------|
| `-m`, `--mem-per-cpu` | `8g` | Memory per allocated CPU |
| `--mem` | | Minimum total real memory (e.g. `4g`) |

### Time and scheduling

| Option | Default | Description |
|--------|---------|-------------|
| `-t`, `--walltime` | `08:00:00` | Time limit (e.g. `08:00:00`) |
| `-p`, `--partition` | | Partition requested |

### Job identity

| Option | Default | Description |
|--------|---------|-------------|
| `-J`, `--job-name` | `sc-<dirname>` | Job name (auto-derived from directory if not set) |
| `-e`, `--error` | | File for batch script's standard error |

### Node selection

| Option | Description |
|--------|-------------|
| `-w`, `--nodelist` | Request specific hosts |
| `-x`, `--exclude` | Exclude specific hosts |
| `--use-min-nodes` | Prefer smaller node count |

### Job behaviour

| Option | Description |
|--------|-------------|
| `--requeue` | Permit the job to be requeued |
| `--no-requeue` | Do not requeue the job |
| `--oom-kill-step` | OOMKillStep behaviour (`0` or `1`) |
| `--thread-spec` | Count of reserved threads |

### Environment

| Option | Description |
|--------|-------------|
| `--pixi` | Activate the [pixi](https://pixi.sh) environment of the workspace containing DIRECTORY |
| `--pixi-env NAME` | pixi environment to activate (implies `--pixi`; default: `default`) |
| `--conda NAME_OR_PREFIX` | Activate a conda environment, by name (as for `conda activate`) or prefix path |
| `--conda-exe PATH` | conda executable on the cluster (default: auto-detect) |
| `--uv` | Activate the virtual environment `DIRECTORY/.venv` (created by uv or `python -m venv`) |
| `--venv PATH` | Virtual environment to activate, relative to DIRECTORY (implies `--uv`) |
| `--no-env` | Activate no environment, even if the profile sets one |

At most one environment can be chosen, and it requires a `DIRECTORY`.

#### SLURM environment variables

VSCode integrated terminals run outside the job's process tree, so they don't get the job's SLURM environment variables. slurm-code provides them under a `VS_` prefix (`VS_SLURM_JOB_ID`, `VS_SLURM_JOB_NAME`, `VS_SLURM_JOB_PARTITION`, `VS_SLURM_JOB_ACCOUNT`, `VS_SLURM_JOB_NUM_NODES`, `VS_SLURM_CPUS_ON_NODE`, `VS_SLURM_JOB_NODELIST`, `VS_SLURM_TIMELIMIT`, `VS_SLURM_SUBMIT_DIR`, `VS_SLURM_CPUS_PER_TASK`, `VS_SLURM_NTASKS` and `VS_SLURM_MEM_PER_CPU` in MB). The prefix avoids colliding with native SLURM variables, which would interfere with `sbatch` and `srun`.

The variables are looked up live each time an interactive shell starts on a compute node. Nothing job-specific is written to disk, so there is nothing to clean up and nothing goes stale. The lookup runs `squeue` and `scontrol` for the current node, which takes a few milliseconds. On a login node it does nothing.

Which job is used:

- slurm-code jobs are recognised by their `--comment=slurm-code` tag, or by the `sc-` name prefix for jobs submitted with older versions. Other jobs you run on the node are ignored.
- If several slurm-code jobs run on the node, the job whose working directory (the `DIRECTORY` you submitted) contains the shell's current directory is used. VSCode terminals start in the project folder, so this picks the right job.
- If the current directory is in none of the jobs' directories and there is exactly one slurm-code job on the node, that job is used.
- If the choice is ambiguous (for example two jobs on the same directory), no variables are set.

Shells started inside a job step (where `SLURM_JOB_ID` is set) are left alone. Set `SLURM_CODE_NO_ENV=1` to turn the lookup off.

#### Environment activation

With `--pixi`, `--conda` or `--uv` (or `env` in a [submit profile](profiles.md)), terminals you open in the job's `DIRECTORY`, or below it, start with that environment active. Nothing is written to the project or your home directory: the choice is stored in the job's SLURM comment (for example `slurm-code;v=1;env=conda;prefix=...`) and disappears with the job.

Before submitting, slurm-code checks the environment on the login node and stops with an explanation if something is wrong, for example a missing environment, a missing `.venv`, or conda that cannot be found:

- **pixi**: the workspace is found as pixi finds it (DIRECTORY or a parent with `pixi.toml` or `pyproject.toml`), and the environment must be defined in it. slurm-code never changes `pixi.lock`: if the lock file is missing or out of date with the manifest, run `pixi install` in the workspace first.
- **conda**: conda is found from your own conda setup (`conda init`), `PATH`, or the usual install locations (`~/miniforge3`, `~/mambaforge`, `~/miniconda3`, ...). Use `--conda-exe` or `conda_exe` in a profile if it is elsewhere. Names are resolved exactly as `conda activate` resolves them, so `--conda base` works too.
- **uv**: the virtual environment must exist (create it with `uv sync` or `uv venv` on the cluster).

A pixi environment is then installed with `pixi install --frozen` on the login node, before the job is submitted: compute nodes may have no internet access, and the environment lives on the shared filesystem. If that fails (for example a GPU environment whose system requirements only a GPU node meets), it is retried on the compute node once the job runs, using the shared package cache.

Once the job runs, slurm-code prepares the environment on the allocated node: it runs the activation once (and `pixi install --frozen` again, a no-op if already installed), so files are cached on the node and the first terminal opens quickly. If this fails, you are asked whether to cancel the job.

When a terminal opens, the [bashrc hook](#bashrc-hook) activates the environment at the first prompt, after the rest of your `~/.bashrc` has run. Later lines in `~/.bashrc`, such as a `conda init` block that activates `base`, therefore cannot undo it. The activation is the tool's own, so the result is the same as typing it:

- pixi: `pixi shell-hook --as-is` (never installs anything at terminal start)
- conda: `conda activate` (`conda deactivate` works as usual)
- uv: `source .venv/bin/activate` (`deactivate` works as usual)

Details:

- Activation only happens in terminals started inside the job's `DIRECTORY`. Other shells on the node, such as a plain `ssh` login that starts in `~`, still get the `VS_SLURM_*` variables but no environment.
- If the same environment is already active (for example in a nested shell), it is not activated again. A *different* active environment, such as conda's `base`, does not prevent activation; the job's environment is activated on top, as typing the command would do.
- Activation is limited to 10 s (pixi) or 30 s (conda) and can be interrupted with Ctrl-C. If it takes longer than 2 s, or fails, a one-line message says so.
- Commands run as `bash -ic '...'` show no prompt and are not activated.
- The hook does nothing in a shell started by `pixi shell`: pixi activates its own environment and warns ("Did not detect successful shell initialization within 3 second(s)") if the prompt takes longer than 3 s to appear. Such a shell keeps the `VS_SLURM_*` variables of the terminal it was started from.
- Set `SLURM_CODE_NO_ACTIVATE=1` to turn off activation, keeping the `VS_SLURM_*` variables.
- Use `slurm-code reconnect DIRECTORY --pixi` (or `--conda`, `--uv`, `--no-env`) to set or change the environment of a running job. This applies to terminals opened afterwards.

::: {.callout-note}
Only terminals are activated. The VSCode Python extension, Jupyter kernels and tasks choose their interpreter themselves: select the environment's Python in VSCode (for pixi it is in `.pixi/envs/<env>/bin/python`). To avoid the Python extension activating another environment in the same terminals, set `"python.terminal.activateEnvironment": false` in VSCode's settings.
:::

If the project's `.vscode/settings.json` sets `python.defaultInterpreterPath`, `submit` and `reconnect` check it on the cluster and print a warning if that interpreter does not exist (VSCode would otherwise say "An invalid Python interpreter is selected"), or a note if it is outside the environment terminals will activate. slurm-code only reads the file; it never changes it. Bare commands such as `"python"` and paths using `${env:...}` are not checked.

::: {.callout-warning}
Activation runs code from the project: pixi activation scripts, conda `activate.d` scripts and `.venv/bin/activate`. Anyone who can write to the project directory can change what runs in your terminals there, so don't make project directories group-writable unless you trust the group.
:::

Job comments, including environment paths, are visible to other users via `squeue`, like the job's working directory.

#### Bashrc hook

On every `submit` and `reconnect`, slurm-code writes the hook script to `~/.slurm-code-hook.sh` on the cluster. The script is the same for every job; rewriting it just keeps it up to date, and a newer version installed by a newer slurm-code is never replaced by an older one. On first use, you will be prompted to add this line to `~/.bashrc` on the cluster:

```bash
[ -f ~/.slurm-code-hook.sh ] && . ~/.slurm-code-hook.sh
```

In interactive shells on a compute node it provides the `VS_SLURM_*` variables and schedules [environment activation](#environment-activation) for the first prompt.

##### Upgrading from slurm-code 0.1.32 or earlier

Older versions wrote the variables to `<DIRECTORY>/.slurm-code-slurm-env.sh` and a loader `~/.slurm-code-env.sh`. These files went stale after the job ended. The next `submit` or `reconnect` deletes the loader, the project file it pointed to, and the file in the submitted `DIRECTORY`. The old `~/.slurm-code-env.sh` line in `~/.bashrc` then does nothing and can be removed. To delete leftover files in other projects:

```bash
find ~ -name .slurm-code-slurm-env.sh -delete
```

Older versions also implemented `--pixi` with a file `<DIRECTORY>/.slurm-code-pixi-env.sh` and this line in `~/.bashrc`:

```bash
[ -f .slurm-code-pixi-env.sh ] && source .slurm-code-pixi-env.sh
```

That line runs `.slurm-code-pixi-env.sh` from whatever directory a shell starts in, so anyone able to create that file in a directory you `cd` into could run code in your shell. `submit` offers to remove the line (default yes; a backup is saved as `~/.bashrc.slurm-code.bak`) and deletes the file in the submitted `DIRECTORY`. Jobs started by an older version have no environment recorded; `reconnect` tells you so and you can add one with `slurm-code reconnect DIRECTORY --pixi`. To delete leftover files elsewhere (including project directories reached through symlinks):

```bash
find -L ~ -name .slurm-code-pixi-env.sh -delete
```

If an older slurm-code is still used against the same cluster account (for example on another computer), it recreates the old files and lines and replaces the hook with its own version. Upgrade all installations.

### Profiles

| Option | Description |
|--------|-------------|
| `-P`, `--profile` | Apply a named submit profile from the config file |

See [Submit Profiles](profiles.md) for details on setting up and using profiles.

## What happens when you submit

1. The remote directory is verified on the host (if specified)
2. If an environment is chosen (`--pixi`, `--conda`, `--uv` or the profile's `env`), it is checked on the login node (and a pixi environment installed there)
3. The project's `.vscode/settings.json` interpreter setting is checked (warning only)
4. An `sbatch` command is built from CLI flags, profile values, and defaults, and the job is submitted via SSH
5. slurm-code polls `squeue` until the job enters RUNNING state
6. SSH connectivity to the allocated node is verified
7. If an environment is chosen, it is warmed up on the node
8. The environment hook `~/.slurm-code-hook.sh` is installed or refreshed, and files from older versions are removed
9. `~/.bashrc` is checked: the hook line is added and the unsafe line from older versions removed (prompts)
10. VSCode opens with a remote connection to the node

## Job naming

Jobs are automatically named `sc-<dirname>` based on the directory basename. For example, submitting `~/projects/my-analysis` creates a job named `sc-my-analysis`. If no directory is given, the name is `sc-<timestamp>`. You can override this with `--job-name`.

The `sc-` prefix is how slurm-code identifies its own jobs for the `jobs`, `cancel`, and `connect` commands.
