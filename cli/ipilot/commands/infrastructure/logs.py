import time
from typing import Any, Callable, List, Optional, Set

import typer

from ...client import ApiClient
from ...config import DEFAULT_API_URL, load_config
from ...output.formatters import print_output

app = typer.Typer(help="Log management")


# Logs are the system's diary; unfortunately, it writes in stack traces.
def _get_client(ctx: typer.Context) -> ApiClient:
    config = load_config(profile=ctx.obj.get("profile"))
    return ApiClient(config.get("api_url", DEFAULT_API_URL), config.get("token"))


def _entry_key(entry: Any) -> str:
    if isinstance(entry, dict) and entry.get("id") is not None:
        return f"id:{entry['id']}"
    return f"raw:{entry}"


def _entry_text(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("message", entry))
    return str(entry)


def _matches(entry: Any, filter_text: Optional[str]) -> bool:
    if not filter_text:
        return True
    return filter_text.lower() in _entry_text(entry).lower()


def _follow_logs(
    client: Any,
    server: str,
    lines: int,
    filter_text: Optional[str] = None,
    interval: float = 2.0,
    max_polls: Optional[int] = None,
    sleep: Optional[Callable[[float], None]] = None,
    emit: Callable[[str], None] = typer.echo,
) -> int:
    """Poll the log endpoint and emit only lines not seen before.

    The panel API returns a paginated snapshot, so follow mode is a
    deduping poll loop (idea #78). Returns the number of lines
    emitted. ``max_polls`` bounds the loop for tests; the CLI passes
    ``None`` and runs until Ctrl-C.
    """
    seen: Set[str] = set()
    emitted = 0
    polls = 0
    sleep_fn = sleep if sleep is not None else time.sleep
    while max_polls is None or polls < max_polls:
        polls += 1
        result = client.get_logs(server, lines, True)
        entries: List[Any] = result if isinstance(result, list) else []
        for entry in entries:
            key = _entry_key(entry)
            if key in seen:
                continue
            seen.add(key)
            if _matches(entry, filter_text):
                emit(_entry_text(entry))
                emitted += 1
        if max_polls is not None and polls >= max_polls:
            break
        sleep_fn(interval)
    return emitted


@app.command()
def fetch(
    ctx: typer.Context,
    server: str = typer.Argument(..., help="Server ID or name"),
    lines: int = typer.Option(50, "--lines", "-n", help="Number of lines"),
    follow: bool = typer.Option(False, "--follow", "-f", help="Follow log output"),
    filter_text: Optional[str] = typer.Option(
        None, "--filter", help="Only show lines containing this text"
    ),
    interval: float = typer.Option(
        2.0, "--interval", help="Follow poll interval in seconds"
    ),
) -> None:
    """Fetch server logs

    With --follow, polls the log endpoint and prints new lines as
    they appear (Ctrl-C to stop). --filter keeps only matching lines
    in both modes.

    Args:
        ctx: Typer context for accessing config and output format.

    Returns:
        None (output is printed via print_output).
    """
    client = _get_client(ctx)
    if follow:
        try:
            _follow_logs(client, server, lines, filter_text, interval)
        except KeyboardInterrupt:
            typer.echo("Stopped following logs.")
        return
    result = client.get_logs(server, lines, follow)
    if filter_text and isinstance(result, list):
        result = [entry for entry in result if _matches(entry, filter_text)]
    print_output(result, ctx.obj.get("output", "table"))
