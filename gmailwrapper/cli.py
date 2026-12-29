"""
Read-only mailbox scan: label/query in, structured JSON out.

Install with the ``cli`` extra: ``pip install "gmailwrapper[cli]"``.
"""

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from .api import GmailAPICaller
from .exceptions import GmailWrapperError

PAGE_SIZE = 500  # Gmail's maximum for messages.list
CONCURRENCY = 10
HEADERS = ("date", "from", "to", "subject")
# "metadata" returns headers only: no body or attachment is downloaded.
GET_PARAMS = {
    "format": "metadata",
    "metadataHeaders": [name.title() for name in HEADERS],
}

app = typer.Typer(add_completion=False)


async def _label_ids(client: Any, names: list[str]) -> list[str]:
    """Resolve label names (or ids) to label ids, ignoring case."""
    if not names:
        return []
    labels = (await client.get("labels")).get("labels", [])
    known = {}
    for label in labels:
        known[label["name"].lower()] = label["id"]
        known[label["id"].lower()] = label["id"]
    missing = [name for name in names if name.lower() not in known]
    if missing:
        raise ValueError(f"Unknown label(s): {', '.join(missing)}")
    return [known[name.lower()] for name in names]


async def _message_ids(
    caller: GmailAPICaller, query: str, label_ids: list[str], limit: int
) -> list[str]:
    """Page through messages.list until ``limit`` ids or the last page."""
    ids: list[str] = []
    params: dict[str, Any] = {}
    if query:
        params["q"] = query
    if label_ids:
        params["labelIds"] = label_ids
    while len(ids) < limit:
        params["maxResults"] = min(PAGE_SIZE, limit - len(ids))
        page = await caller.client.get(
            caller.config.MESSAGES_ENDPOINT, params=dict(params)
        )
        ids.extend(item["id"] for item in page.get("messages", []))
        token = page.get("nextPageToken")
        if not token:
            break
        params["pageToken"] = token
    return ids[:limit]


def _record(message: dict[str, Any]) -> dict[str, Any]:
    """Flatten one Gmail message into the output shape.

    No body and no snippet: a snippet is the opening body text and can carry
    one-time codes or reset links.
    """
    found = {
        header["name"].lower(): header["value"]
        for header in message.get("payload", {}).get("headers", [])
    }
    return {
        "id": message.get("id"),
        "thread_id": message.get("threadId"),
        **{name: found.get(name, "") for name in HEADERS},
        "label_ids": message.get("labelIds", []),
    }


async def scan(
    caller: GmailAPICaller,
    query: str = "",
    labels: list[str] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """
    Return matching messages as flat records. Makes GET requests only.

    Args:
        caller: Gmail API caller
        query: Gmail search syntax, e.g. ``from:a@b.com newer_than:7d``
        labels: Label names or ids; a message must carry all of them
        limit: Maximum number of messages

    Returns:
        list[dict[str, Any]]: One record per message, in Gmail's order
    """
    label_ids = await _label_ids(caller.client, labels or [])
    ids = await _message_ids(caller, query, label_ids, limit)
    gate = asyncio.Semaphore(CONCURRENCY)

    async def fetch(message_id: str) -> dict[str, Any]:
        async with gate:
            endpoint = f"{caller.config.MESSAGES_ENDPOINT}/{message_id}"
            return _record(await caller.client.get(endpoint, params=GET_PARAMS))

    return list(await asyncio.gather(*(fetch(i) for i in ids)))


async def _run(query: str, labels: list[str], limit: int) -> list[dict]:
    caller = GmailAPICaller()
    try:
        return await scan(caller, query, labels, limit)
    finally:
        await caller.close()


@app.command()
def main(
    query: Annotated[
        str, typer.Option("--query", "-q", help="Gmail search query.")
    ] = "",
    label: Annotated[
        list[str] | None,
        typer.Option("--label", "-l", help="Label name or id. Repeatable."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1)] = 50,
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Write JSON here instead of stdout."),
    ] = None,
) -> None:
    """Scan the mailbox and print matching messages as JSON."""
    if not query and not label:
        typer.echo("Give --query and/or --label.", err=True)
        raise typer.Exit(2)
    try:
        records = asyncio.run(_run(query, label or [], limit))
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except GmailWrapperError as exc:
        typer.echo(f"Gmail error: {exc}", err=True)
        raise typer.Exit(1) from exc
    text = json.dumps(records, indent=2)
    if out:
        out.write_text(text, encoding="utf-8")
    else:
        typer.echo(text)


if __name__ == "__main__":
    app()
