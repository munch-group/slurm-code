"""Click-based CLI for slurm-code."""

import os
import sys

import click

from slurm_code.activation import (
    EnvError,
    build_comment,
    describe_comment,
    parse_comment,
    select_env_spec,
)
from slurm_code.config import (
    coerce_profile_value,
    get_config_path,
    get_profile,
    load_config,
)
from slurm_code.core import (
    HOOK_BASHRC_LINE,
    JOB_NAME_PREFIX,
    LEGACY_PIXI_BASHRC_LINE,
    add_bashrc_lines,
    build_sbatch_args,
    cancel_job,
    cancel_managed_jobs,
    check_remote_directory,
    get_job_comment,
    has_hook_line,
    install_env_on_login,
    list_managed_jobs,
    open_vscode,
    prepare_env_on_node,
    read_remote_bashrc,
    remove_legacy_pixi_lines,
    run_preflight,
    set_job_comment,
    setup_env_hook,
    submit_and_wait_for_job,
    write_remote_bashrc,
)
from slurm_code.vscode_settings import interpreter_warning


def _env_options(f):
    """Environment activation options shared by submit and reconnect."""
    options = [
        click.option(
            "--pixi",
            is_flag=True,
            help="Activate the pixi environment of the workspace containing DIRECTORY.",
        ),
        click.option(
            "--pixi-env",
            metavar="NAME",
            help="pixi environment to activate (implies --pixi; default: default).",
        ),
        click.option(
            "--conda",
            metavar="NAME_OR_PREFIX",
            help="Activate this conda environment (name or prefix path).",
        ),
        click.option(
            "--conda-exe",
            metavar="PATH",
            help="conda executable on the cluster (default: auto-detect).",
        ),
        click.option(
            "--uv",
            is_flag=True,
            help="Activate the virtual environment DIRECTORY/.venv (uv or venv).",
        ),
        click.option(
            "--venv",
            metavar="PATH",
            help="Virtual environment to activate, relative to DIRECTORY (implies --uv).",
        ),
        click.option(
            "--no-env",
            is_flag=True,
            help="Do not activate any environment (overrides the profile).",
        ),
    ]
    for option in reversed(options):
        f = option(f)
    return f


def _install_env_hook(host, directory=None):
    """Install/refresh the env hook on the remote, warning on failure."""
    setup = setup_env_hook(directory, host)
    if not setup.ok:
        click.echo(
            "Warning: Failed to install the environment hook "
            "(~/.slurm-code-hook.sh) on the cluster.",
            err=True,
        )
    elif setup.newer_kept:
        click.echo(
            "Note: a newer slurm-code installed ~/.slurm-code-hook.sh; it was kept. "
            "Consider upgrading this slurm-code.",
            err=True,
        )
    return setup


def _resolve_env(host, directory, spec, conda_exe):
    """Check the requested environment on the cluster before submitting."""
    if spec is None:
        return None
    if directory is None:
        click.echo(
            "Error: --pixi, --conda and --uv (or a profile env) require a DIRECTORY.",
            err=True,
        )
        sys.exit(1)
    click.echo(f"Checking the {spec.describe()} on {host}...")
    try:
        resolved = run_preflight(spec, directory, host, conda_exe)
    except EnvError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)
    if resolved.spec.kind == "pixi":
        # Compute nodes may have no internet: download/install on the login node
        click.echo(f"Installing the {spec.describe()} on {host} (if needed)...")
        error = install_env_on_login(resolved, host)
        if error:
            click.echo(
                f"Warning: pixi install failed on {host}; it will be retried on the "
                f"compute node (which may lack internet access):\n{error}",
                err=True,
            )
    return resolved


def _prepare_env(resolved, node, jobid, host, offer_cancel=True):
    """Install/warm up the environment on the node. Returns False on failure."""
    click.echo(f"Preparing the {resolved.spec.describe()} on {node}...")
    try:
        seconds = prepare_env_on_node(resolved, node)
    except EnvError as e:
        click.echo(f"Error: {e}", err=True)
        if offer_cancel:
            if click.confirm(f"Cancel job {jobid}?", default=True):
                cancel_job(jobid, host)
                click.echo(f"Cancelled job {jobid}.")
                sys.exit(1)
            click.echo("Continuing; terminals will report why activation fails.")
        return False
    if seconds is not None:
        click.echo(f"Environment ready ({seconds} s).")
    return True


def _warn_vscode_interpreter(host, directory, comment):
    """Warn if the project's VSCode interpreter setting is missing or mismatched.

    *comment* is the job comment that decides what terminals activate.
    Advisory only: never fails the command.
    """
    if not directory:
        return
    message = interpreter_warning(
        directory, parse_comment(comment), describe_comment(comment), host
    )
    if message:
        click.echo(message, err=True)


def _ensure_bashrc(host):
    """Remove the unsafe legacy pixi line and make sure the hook line is there."""
    try:
        content = read_remote_bashrc(host)
    except RuntimeError as e:
        click.echo(f"Warning: {e}", err=True)
        return
    _, removed = remove_legacy_pixi_lines(content)
    if removed and click.confirm(
        "~/.bashrc on the cluster contains this line from an older slurm-code:\n"
        f"  {LEGACY_PIXI_BASHRC_LINE}\n"
        "It runs .slurm-code-pixi-env.sh from any directory a shell starts in, "
        "which is unsafe and no longer needed. Remove it? "
        "(backup: ~/.bashrc.slurm-code.bak)",
        default=True,
    ):
        content, removed = remove_legacy_pixi_lines(read_remote_bashrc(host))
        if removed:
            write_remote_bashrc(content, host)
            click.echo("Removed. Backup saved as ~/.bashrc.slurm-code.bak.")

    if not has_hook_line(content):
        if click.confirm(
            "Add slurm-code hook to ~/.bashrc on the cluster? "
            "(Provides SLURM environment variables and environment activation "
            "in VSCode terminals)"
        ):
            add_bashrc_lines([HOOK_BASHRC_LINE], host)
            click.echo("Added slurm-code hook to ~/.bashrc.")
        else:
            click.echo(
                "Skipped. To set up manually, add this line to ~/.bashrc:\n"
                f"  {HOOK_BASHRC_LINE}"
            )


@click.group()
@click.option(
    "--host", "-H", default="gdk", show_default=True, help="SSH host alias."
)
@click.pass_context
def slurm_code(ctx, host):
    """Submit and manage SLURM jobs on GenomeDK with VSCode integration."""
    ctx.ensure_object(dict)
    ctx.obj["host"] = host


@slurm_code.command()
@click.argument("directory", required=False, default=None)
@click.option("-A", "--account", help="Charge job to specified account.")
@click.option(
    "-c", "--cpus-per-task", default="1", show_default=True, help="CPUs per task."
)
@click.option("-e", "--error", help="File for batch script's standard error.")
@click.option("-J", "--job-name", default=None, help="Job name (default: sc-<dir basename>).")
@click.option(
    "-n", "--ntasks", default="1", show_default=True, help="Number of tasks."
)
@click.option("--no-requeue", is_flag=True, help="Do not requeue the job.")
@click.option("--ntasks-per-node", help="Tasks per node.")
@click.option("-N", "--nodes", help="Number of nodes (N = min[-max]).")
@click.option(
    "--oom-kill-step", type=click.Choice(["0", "1"]), help="OOMKillStep behaviour."
)
@click.option("-p", "--partition", help="Partition requested.")
@click.option("--requeue", is_flag=True, help="Permit the job to be requeued.")
@click.option("--thread-spec", help="Count of reserved threads.")
@click.option(
    "-t",
    "--walltime",
    default="08:00:00",
    show_default=True,
    help="Time limit (e.g. 08:00:00).",
)
@click.option("--use-min-nodes", is_flag=True, help="Prefer smaller node count.")
@click.option("--mem", help="Minimum real memory (e.g. 4g).")
@click.option("--mincpus", help="Minimum logical processors per node.")
@click.option("-w", "--nodelist", help="Request specific hosts.")
@click.option("-x", "--exclude", help="Exclude specific hosts.")
@click.option(
    "-m",
    "--mem-per-cpu",
    default="8g",
    show_default=True,
    help="Memory per allocated CPU.",
)
@click.option("--cpus-per-gpu", help="CPUs per allocated GPU.")
@_env_options
@click.option(
    "-P",
    "--profile",
    default=None,
    help="Submit profile from config file.",
)
@click.pass_context
def submit(
    ctx, directory, profile, pixi, pixi_env, conda, conda_exe, uv, venv, no_env, **kwargs
):
    """Submit a SLURM job, wait for allocation, and open VSCode.

    DIRECTORY is the optional path on the remote host to open in VSCode.
    If omitted, VSCode opens the welcome screen on the allocated node.
    """
    host = ctx.obj["host"]

    if directory is not None:
        # Expand ~ to $HOME for remote resolution
        if not directory.startswith("/"):
            directory = f"$HOME/{directory}"

        expanded = check_remote_directory(directory, host)
        if not expanded:
            click.echo(
                f"Error: Directory '{directory}' does not exist on {host}",
                err=True,
            )
            sys.exit(1)

        directory = expanded

    # Load profile settings
    config = load_config()
    profile_values = get_profile(config, profile)

    # Environment to activate: CLI options win, then the profile's env
    try:
        spec = select_env_spec(
            pixi=pixi,
            pixi_env=pixi_env,
            conda=conda,
            uv=uv,
            venv=venv,
            no_env=no_env,
            profile=profile_values,
        )
    except EnvError as e:
        raise click.UsageError(str(e))  # noqa: B904
    conda_exe = conda_exe or profile_values.get("conda_exe")
    resolved = _resolve_env(host, directory, spec, conda_exe)
    try:
        comment = build_comment(resolved)
    except EnvError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)
    _warn_vscode_interpreter(host, directory, comment)

    params = {"comment": comment}
    if directory is not None:
        params["directory"] = directory

    # Map click option names to param dict keys
    key_map = {
        "account": "account",
        "cpus_per_task": "cpus_per_task",
        "error": "error",
        "job_name": "job_name",
        "ntasks": "ntasks",
        "no_requeue": "no_requeue",
        "ntasks_per_node": "ntasks_per_node",
        "nodes": "nodes",
        "oom_kill_step": "oom_kill_step",
        "partition": "partition",
        "requeue": "requeue",
        "thread_spec": "thread_spec",
        "walltime": "walltime",
        "use_min_nodes": "use_min_nodes",
        "mem": "mem",
        "mincpus": "mincpus",
        "nodelist": "nodelist",
        "exclude": "exclude",
        "mem_per_cpu": "mem_per_cpu",
        "cpus_per_gpu": "cpus_per_gpu",
    }

    for click_key, param_key in key_map.items():
        source = ctx.get_parameter_source(click_key)
        if source == click.core.ParameterSource.COMMANDLINE:
            # Explicit CLI flag always wins
            value = kwargs.get(click_key)
            if value is not None and value is not False:
                params[param_key] = value
        elif param_key in profile_values:
            # Profile value (includes DEFAULT inheritance)
            params[param_key] = coerce_profile_value(
                param_key, profile_values[param_key]
            )
        else:
            # Fall back to Click default
            value = kwargs.get(click_key)
            if value is not None and value is not False:
                params[param_key] = value

    sbatch_args = build_sbatch_args(params)

    try:
        jobid, node = submit_and_wait_for_job(sbatch_args, host)
    except RuntimeError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    if resolved is not None:
        _prepare_env(resolved, node, jobid, host)

    _install_env_hook(host, directory)
    _ensure_bashrc(host)

    open_vscode(node, directory)


@slurm_code.command()
@click.option(
    "--all-states", is_flag=True, help="Include PENDING jobs (default: RUNNING only)."
)
@click.pass_context
def jobs(ctx, all_states):
    """List running slurm-code managed jobs."""
    host = ctx.obj["host"]
    job_list = list_managed_jobs(host, all_states=all_states)

    if not job_list:
        click.echo("No slurm-code jobs found.")
        return

    # Header matching sacct format
    click.echo(
        f"{'JOBID':>10}  {'NAME':<30}  {'PARTITION':<12}  {'REQMEM':<8}  "
        f"{'CPUS':<6}  {'TIMELIMIT':<12}  {'ELAPSED':<12}  {'STATE':<10}"
    )
    click.echo("-" * 106)
    for j in job_list:
        click.echo(
            f"{j['jobid']:>10}  {j['name']:<30}  {j['partition']:<12}  "
            f"{j['reqmem']:<8}  {j['reqcpus']:<6}  {j['timelimit']:<12}  "
            f"{j['elapsed']:<12}  {j['state']:<10}"
        )


@slurm_code.command()
@click.argument("job_id_or_name", required=False)
@click.option("--all", "cancel_all", is_flag=True, help="Cancel all slurm-code jobs.")
@click.pass_context
def cancel(ctx, job_id_or_name, cancel_all):
    """Cancel slurm-code managed jobs.

    Optionally specify a JOB_ID_OR_NAME to cancel a specific job.
    Use --all to cancel all slurm-code jobs.
    """
    host = ctx.obj["host"]

    if not job_id_or_name and not cancel_all:
        click.echo("Error: Specify a job ID/name or use --all.", err=True)
        sys.exit(1)

    try:
        if cancel_all:
            cancel_managed_jobs(host, cancel_all=True)
        elif job_id_or_name and job_id_or_name.isdigit():
            cancel_managed_jobs(host, job_id=job_id_or_name)
        else:
            cancel_managed_jobs(host, job_name=job_id_or_name)
    except RuntimeError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@slurm_code.command()
@click.argument("directory")
@_env_options
@click.pass_context
def reconnect(ctx, directory, pixi, pixi_env, conda, conda_exe, uv, venv, no_env):
    """Reconnect VSCode to a running slurm-code job.

    DIRECTORY is the path on the remote host (used to match the job name).
    With --pixi, --conda, --uv or --no-env, the job's environment is set or
    changed first (applies to terminals opened afterwards).
    """
    host = ctx.obj["host"]

    # Expand ~ to $HOME for remote resolution
    if not directory.startswith("/"):
        directory = f"$HOME/{directory}"

    expanded = check_remote_directory(directory, host)
    if not expanded:
        click.echo(
            f"Error: Directory '{directory}' does not exist on {host}",
            err=True,
        )
        sys.exit(1)

    directory = expanded
    basename = os.path.basename(directory.rstrip("/"))

    from slurm_code.core import expand_node_list, get_job_node

    running_jobs = list_managed_jobs(host, all_states=False)
    matches = [j for j in running_jobs if j["name"].startswith(f"{JOB_NAME_PREFIX}{basename}")]

    if not matches:
        click.echo(
            f"No running job found matching '{basename}'.\n"
            f"Use 'slurm-code jobs --all-states' to see all jobs.",
            err=True,
        )
        sys.exit(1)

    if len(matches) == 1:
        job = matches[0]
    else:
        click.echo("Multiple matching jobs found:")
        for i, j in enumerate(matches, 1):
            click.echo(f"  [{i}] {j['jobid']}  {j['elapsed']}  {j['state']}")

        choice = click.prompt(
            "Select job number", type=click.IntRange(1, len(matches))
        )
        job = matches[choice - 1]

    # Get node allocation via squeue
    nodelist = get_job_node(job["jobid"], host)
    if not nodelist:
        click.echo(f"Job {job['jobid']} has no node allocated yet.", err=True)
        sys.exit(1)

    nodes = expand_node_list(nodelist)
    node = nodes[0]

    jobid = job["jobid"]
    change_env = any([pixi, pixi_env, conda, uv, venv, no_env])
    if change_env:
        try:
            spec = select_env_spec(
                pixi=pixi, pixi_env=pixi_env, conda=conda, uv=uv, venv=venv, no_env=no_env
            )
        except EnvError as e:
            raise click.UsageError(str(e))  # noqa: B904
        resolved = _resolve_env(host, directory, spec, conda_exe)
        if resolved is not None and not _prepare_env(
            resolved, node, jobid, host, offer_cancel=False
        ):
            sys.exit(1)
        try:
            set_job_comment(jobid, build_comment(resolved), host)
        except (EnvError, RuntimeError) as e:
            click.echo(f"Error: {e}", err=True)
            sys.exit(1)
        if resolved is None:
            click.echo(f"Job {jobid}: no environment will be activated in new terminals.")
        else:
            click.echo(
                f"Job {jobid}: new terminals will activate the {resolved.spec.describe()}."
            )

    setup = _install_env_hook(host, directory)
    comment = build_comment(resolved) if change_env else get_job_comment(jobid, host)
    if not change_env and setup.legacy_pixi_removed and not describe_comment(comment):
        click.echo(
            "Note: this job used pixi activation from an older slurm-code. To activate "
            f"pixi in new terminals, run: slurm-code reconnect {directory} --pixi",
            err=True,
        )
    _warn_vscode_interpreter(host, directory, comment)

    click.echo(f"Connecting to {node} (job {jobid})...")
    open_vscode(node, directory)


@slurm_code.command()
def profiles():
    """Show config file path and available submit profiles."""
    path = get_config_path()
    click.echo(f"Config file: {path}")

    if not path.exists():
        click.echo("No config file found.")
        return

    config = load_config()
    defaults = config.defaults()

    if defaults:
        click.echo("\n[DEFAULT]")
        for key, value in defaults.items():
            click.echo(f"  {key} = {value}")

    sections = config.sections()
    if not sections and not defaults:
        click.echo("No profiles defined.")
        return

    for section in sections:
        click.echo(f"\n[{section}]")
        for key, value in config[section].items():
            click.echo(f"  {key} = {value}")
