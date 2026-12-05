---
title: Reconnecting to Jobs
---

slurm-code provides commands to list, cancel, and reconnect to jobs that were submitted through `slurm-code submit`. These commands identify managed jobs by their `sc-` name prefix.

## Reconnecting to a job {#reconnecting-to-a-job}

If VSCode disconnects or you close the window, use `reconnect` to reopen it on the same node:

```bash
slurm-code reconnect ~/my-project
```

This finds the running job that matches the directory name and opens VSCode on its allocated node. Relative paths are resolved relative to `$HOME`.

If multiple jobs match the directory name, you'll be prompted to select one:

```
Multiple matching jobs found:
  [1] 1234567  01:23:45  RUNNING
  [2] 1234568  00:45:12  RUNNING
Select job number:
```

### Usage

```bash
slurm-code reconnect [OPTIONS] DIRECTORY
```

| Argument | Description |
|----------|-------------|
| `DIRECTORY` | Path on the remote host (used to match the job name) |

### Setting or changing the environment

`reconnect` accepts the same environment options as [`submit`](submit.md#environment-activation): `--pixi`, `--pixi-env`, `--conda`, `--conda-exe`, `--uv`, `--venv` and `--no-env`. With one of them, slurm-code checks and prepares the environment, then records it in the running job (`scontrol update ... Comment=...`), so terminals opened afterwards activate it. Terminals that are already open keep what they have. Like `submit`, `reconnect` also warns if the project's `.vscode/settings.json` points VSCode at a Python interpreter that is missing or outside that environment.

```bash
# switch the running job to the project's cuda pixi environment
slurm-code reconnect ~/my-project --pixi-env cuda

# stop activating an environment
slurm-code reconnect ~/my-project --no-env
```

This is also how to add environment activation to a job started by an older slurm-code (0.1.32 or earlier), which recorded no environment. `reconnect` points this out when it finds that job's old `.slurm-code-pixi-env.sh` file.
