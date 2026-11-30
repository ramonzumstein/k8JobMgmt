"""The kjob command line: create, list, inspect, delete, logs, wait and login.

Writes (create, delete) go through the job API with a token (D24). Reads (list, inspect,
logs, wait) use the Kubernetes API with the user's kubeconfig and need read rights only.
"""

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime

import click
from jobcore import constants
from jobcore.constants import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RUNNING,
)
from jobcore.errors import JobError, NotFound, Unavailable
from jobcore.models import iso
from jobcore.spec import MAX_NAME_LENGTH, NAME_RE, validate_command, validate_name
from jobcore.status import job_status, to_info

from kjob.api import ApiError
from kjob.formatting import jobs_table, one_line, render_inspect
from kjob.inspect_data import collect
from kjob.state import DEFAULT_NAMESPACE, DEFAULT_SERVER, State, token_file_path

STATUSES = (STATUS_PENDING, STATUS_RUNNING, STATUS_COMPLETED, STATUS_FAILED)
USERS_NAMESPACE = constants.USERS_NAMESPACE
AUDIENCE = constants.AUTH_AUDIENCE
POLL_SECONDS = 2.0
EXIT_TIMEOUT = 2
_EPOCH = datetime.min.replace(tzinfo=UTC)

output_option = click.option(
    "-o",
    "--output",
    type=click.Choice(["text", "json"]),
    default="text",
    show_default=True,
    help="Output format.",
)
name_argument = click.argument("name")


class KjobGroup(click.Group):
    """Print platform errors as one line on stderr. Exit code 1."""

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except ApiError as exc:
            raise click.ClickException(_api_message(exc)) from exc
        except Unavailable as exc:
            raise click.ClickException(f"Kubernetes unavailable: {one_line(exc)}") from exc
        except JobError as exc:
            raise click.ClickException(one_line(exc)) from exc


def _existing_name(name: str) -> None:
    """Names that cannot exist give 'not found', as in the API."""
    if len(name) > MAX_NAME_LENGTH or not NAME_RE.match(name):
        raise click.ClickException(f"job {name} not found")


@contextmanager
def _job_not_found(name: str):
    try:
        yield
    except NotFound:
        raise click.ClickException(f"job {name} not found") from None


@click.group(cls=KjobGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--namespace",
    "-n",
    envvar="KJOB_NAMESPACE",
    default=DEFAULT_NAMESPACE,
    show_default=True,
    show_envvar=True,
    help="Namespace of the jobs.",
)
@click.option("--context", help="kubeconfig context to use. Default: the current context.")
@click.option(
    "--server",
    envvar="KJOB_SERVER",
    default=DEFAULT_SERVER,
    show_default=True,
    show_envvar=True,
    help="URL of the job API, used by create and delete.",
)
@click.option(
    "--token",
    envvar="KJOB_TOKEN",
    show_envvar=True,
    help="Token for the job API. Default: the file written by `kjob login`, then a bearer "
    "token from the kubeconfig.",
)
@click.version_option(package_name="kjob")
@click.pass_context
def main(
    ctx: click.Context, namespace: str, context: str | None, server: str, token: str | None
) -> None:
    """Manage jobs on the job platform.

    create and delete go through the job API and need a token (run `kjob login`).
    list, inspect, logs and wait read the cluster in your kubeconfig and need read rights
    only: jobs, pods, pods/log and events (the Role jobplatform-viewer).

    \b
    Exit codes:
      0  success
      1  failure (details on stderr)
      2  usage error, or `kjob wait` timed out
    """
    state = ctx.obj if isinstance(ctx.obj, State) else State()
    state.namespace = namespace
    state.context = context
    state.server = server
    state.token = token or state.token
    ctx.obj = state


def _api_message(exc: ApiError) -> str:
    if exc.status == 401:
        return f"authentication failed: {exc}. Run `kjob login` or set KJOB_TOKEN"
    if exc.status == 403:
        return f"not allowed: {exc}"
    if exc.status == 0:
        return f"job API unavailable: {exc}"
    if exc.code == "unavailable":
        return f"Kubernetes unavailable: {exc}"
    return str(exc)


@main.command()
@click.argument("name")
@click.option("--command", "-c", required=True, help="Shell command the job runs (sh -c).")
@click.pass_obj
def create(state: State, name: str, command: str) -> None:
    """Create a job through the job API. Repeating the same name and command changes nothing.

    The same name with a different command fails. Needs a token (`kjob login`).
    """
    # Checked here too, for a fast answer without a round trip. The API checks again.
    try:
        validate_name(name)
        validate_command(command)
    except JobError as exc:
        raise click.ClickException(one_line(exc)) from None
    _, created = state.api().create(name, command)
    click.echo(f"Job {name} created" if created else f"Job {name} already exists, unchanged")


@main.command("list")
@click.option(
    "--status",
    type=click.Choice(STATUSES, case_sensitive=False),
    help="Show only jobs with this status.",
)
@output_option
@click.pass_obj
def list_jobs(state: State, status: str | None, output: str) -> None:
    """List jobs, newest first."""
    infos = [to_info(job) for job in state.client().list_jobs()]
    if status:
        infos = [info for info in infos if info.status.lower() == status.lower()]
    infos.sort(key=lambda info: info.name)
    infos.sort(key=lambda info: info.created_at or _EPOCH, reverse=True)
    if output == "json":
        click.echo(json.dumps({"items": [info.to_dict() for info in infos]}, indent=2))
    elif infos:
        click.echo(jobs_table(infos, state.now()))
    else:
        click.echo(f"No jobs found in namespace {state.namespace}", err=True)


@main.command()
@name_argument
@output_option
@click.pass_obj
def inspect(state: State, name: str, output: str) -> None:
    """Show a job and its pod in detail.

    Prints the job, status, pod, node, restarts and failure reason first, then the number of
    attempts, exit code, termination message, start and finish times and recent events.
    """
    _existing_name(name)
    with _job_not_found(name):
        data = collect(state.client(), name, warn=lambda m: click.echo(f"warning: {m}", err=True))
    if output == "json":
        click.echo(json.dumps(data.to_dict(), indent=2))
    else:
        click.echo(render_inspect(data, state.now()))


@main.command()
@name_argument
@click.pass_obj
def delete(state: State, name: str) -> None:
    """Delete a job and its pods through the job API. Needs a token (`kjob login`)."""
    _existing_name(name)
    try:
        state.api().delete(name)
    except ApiError as exc:
        if exc.status == 404:
            raise click.ClickException(f"job {name} not found") from None
        raise
    click.echo(f"Job {name} deleted")


@main.command()
@click.option(
    "--user",
    "user",
    envvar="KJOB_USER",
    default="demo",
    show_default=True,
    show_envvar=True,
    help="ServiceAccount in the users namespace to get a token for.",
)
@click.option(
    "--users-namespace",
    default=USERS_NAMESPACE,
    show_default=True,
    help="Namespace of the user ServiceAccounts.",
)
@click.option(
    "--duration",
    type=click.IntRange(min=600, max=7 * 24 * 3600),
    default=24 * 3600,
    show_default=True,
    metavar="SECONDS",
    help="Lifetime of the token. The cluster may shorten it.",
)
@click.pass_obj
def login(state: State, user: str, users_namespace: str, duration: int) -> None:
    """Get a token for the job API and store it for create and delete.

    The token is a Kubernetes ServiceAccount token for the audience job-api (TokenRequest).
    The Kubernetes API itself does not accept it. Your kubeconfig needs the right to create
    tokens for that ServiceAccount. The token goes to ~/.config/kjob/token (KJOB_TOKEN_FILE),
    readable by you only.
    """
    token, expiry = state.client().create_token(user, users_namespace, AUDIENCE, duration)
    path = token_file_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(token + "\n")
    os.chmod(path, 0o600)
    until = f", valid until {iso(expiry)}" if expiry else ""
    click.echo(f"Logged in as system:serviceaccount:{users_namespace}:{user}{until}")
    click.echo(f"Token stored in {path}")


@main.command()
@name_argument
@click.option("--follow", "-f", is_flag=True, help="Stream the log until the pod ends.")
@click.pass_obj
def logs(state: State, name: str, follow: bool) -> None:
    """Print the log of the job's newest pod.

    With -f, wait for a pod that has not started yet and keep streaming. Needs the pods/log
    permission.
    """
    _existing_name(name)
    k8s = state.client()
    with _job_not_found(name):
        k8s.get_job(name)
    try:
        for line in k8s.pod_logs(name, follow=follow):
            click.echo(line)
    except KeyboardInterrupt:
        raise click.exceptions.Exit(130) from None


@main.command()
@name_argument
@click.option(
    "--timeout",
    type=click.FloatRange(min=0),
    metavar="SECONDS",
    help="Stop waiting after SECONDS. Default: wait without limit.",
)
@click.pass_obj
def wait(state: State, name: str, timeout: float | None) -> None:
    """Wait until a job is done.

    \b
    Exit code 0 when the job Completed, 1 when it Failed, 2 on timeout.
    """
    _existing_name(name)
    k8s = state.client()
    started = state.clock()
    while True:
        with _job_not_found(name):
            status = job_status(k8s.get_job(name))
        if status == STATUS_COMPLETED:
            click.echo(f"Job {name} completed")
            return
        if status == STATUS_FAILED:
            click.echo(f"Job {name} failed")
            raise click.exceptions.Exit(1)
        elapsed = state.clock() - started
        if timeout is not None and elapsed >= timeout:
            click.echo(
                f"Error: timed out after {timeout:g}s waiting for job {name} ({status})", err=True
            )
            raise click.exceptions.Exit(EXIT_TIMEOUT)
        pause = POLL_SECONDS if timeout is None else min(POLL_SECONDS, timeout - elapsed)
        state.sleep(pause)
