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
| `--pixi` | Activate the [pixi](https://pixi.sh) environment from DIRECTORY on the allocated node |

#### SLURM environment variables

VSCode integrated terminals run outside the job's process tree, so they don't get the job's SLURM environment variables. slurm-code provides them under a `VS_` prefix (`VS_SLURM_JOB_ID`, `VS_SLURM_JOB_NAME`, `VS_SLURM_JOB_PARTITION`, `VS_SLURM_JOB_ACCOUNT`, `VS_SLURM_JOB_NUM_NODES`, `VS_SLURM_CPUS_ON_NODE`, `VS_SLURM_JOB_NODELIST`, `VS_SLURM_TIMELIMIT`, `VS_SLURM_SUBMIT_DIR`, `VS_SLURM_CPUS_PER_TASK`, `VS_SLURM_NTASKS` and `VS_SLURM_MEM_PER_CPU` in MB). The prefix avoids colliding with native SLURM variables, which would interfere with `sbatch` and `srun`.

The variables are looked up live each time an interactive shell starts on a compute node. Nothing job-specific is written to disk, so there is nothing to clean up and nothing goes stale. The lookup runs `squeue` and `scontrol` for the current node, which takes a few milliseconds. On a login node it does nothing.

Which job is used:

- slurm-code jobs are recognised by their `--comment=slurm-code` tag, or by the `sc-` name prefix for jobs submitted with older versions. Other jobs you run on the node are ignored.
- If several slurm-code jobs run on the node, the job whose working directory (the `DIRECTORY` you submitted) contains the shell's current directory is used. VSCode terminals start in the project folder, so this picks the right job.
- If the current directory is in none of the jobs' directories and there is exactly one slurm-code job on the node, that job is used.
- If the choice is ambiguous (for example two jobs on the same directory), no variables are set.

Shells started inside a job step (where `SLURM_JOB_ID` is set) are left alone. Set `SLURM_CODE_NO_ENV=1` to turn the lookup off.

#### Pixi activation

When `--pixi` is used, slurm-code runs `pixi shell-hook` in the project directory and writes the activation commands to `<DIRECTORY>/.slurm-code-pixi-env.sh`. You can also set `pixi = true` in a [submit profile](profiles.md) to always activate pixi for that profile.

#### Bashrc hook

On every `submit` and `reconnect`, slurm-code writes the lookup script to `~/.slurm-code-hook.sh` on the cluster. The script is the same for every job; rewriting it just keeps it up to date. On first use, you will be prompted to add these lines to `~/.bashrc` on the cluster (the pixi line only when a `DIRECTORY` is given):

```bash
[ -f ~/.slurm-code-hook.sh ] && . ~/.slurm-code-hook.sh
[ -f .slurm-code-pixi-env.sh ] && source .slurm-code-pixi-env.sh
```

1. The first line provides the `VS_SLURM_*` variables in interactive shells on compute nodes, as described above.
2. The second line sources `.slurm-code-pixi-env.sh` using a **relative** path, so pixi activation only happens when the shell starts in the project directory (as VSCode integrated terminals do). A regular SSH login starts in `~` and is unaffected.

##### Upgrading from slurm-code 0.1.32 or earlier

Older versions wrote the variables to `<DIRECTORY>/.slurm-code-slurm-env.sh` and a loader `~/.slurm-code-env.sh`. These files went stale after the job ended. The next `submit` or `reconnect` deletes the loader, the project file it pointed to, and the file in the submitted `DIRECTORY`. The old `~/.slurm-code-env.sh` line in `~/.bashrc` then does nothing and can be removed. To delete leftover files in other projects:

```bash
find ~ -name .slurm-code-slurm-env.sh -delete
```

If an older slurm-code is still used against the same cluster account (for example on another computer), it recreates the old files. The new hook line comes later in `~/.bashrc` and overrides those values, but upgrade all installations to stop the files being written.

### Profiles

| Option | Description |
|--------|-------------|
| `-P`, `--profile` | Apply a named submit profile from the config file |

See [Submit Profiles](profiles.md) for details on setting up and using profiles.

## What happens when you submit

1. The remote directory is verified on the host (if specified)
2. An `sbatch` command is built from CLI flags, profile values, and defaults
3. The job is submitted via SSH
4. slurm-code polls `squeue` until the job enters RUNNING state
5. SSH connectivity to the allocated node is verified
6. If `--pixi` is set, the pixi environment activation script is generated
7. The SLURM environment hook `~/.slurm-code-hook.sh` is installed or refreshed, and files from older versions are removed
8. Bashrc lines are configured (prompts on first use)
9. VSCode opens with a remote connection to the node

## Job naming

Jobs are automatically named `sc-<dirname>` based on the directory basename. For example, submitting `~/projects/my-analysis` creates a job named `sc-my-analysis`. If no directory is given, the name is `sc-<timestamp>`. You can override this with `--job-name`.

The `sc-` prefix is how slurm-code identifies its own jobs for the `jobs`, `cancel`, and `connect` commands.
