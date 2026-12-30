"""Mail scan tests. A fake HTTP client stands in; no mail is touched."""

import json

import pytest
from typer.testing import CliRunner

from gmailwrapper import cli
from gmailwrapper.config import GmailConfig
from gmailwrapper.exceptions import GmailAPIError
from gmailwrapper.resources import GmailMessages


class FakeClient:
    """Serves two list pages; only ``get`` exists, so writes would fail."""

    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    async def get(self, endpoint, params=None, headers=None):
        self.calls.append((endpoint, params or {}))
        if self.fail:
            raise GmailAPIError("boom", status_code=500)
        if endpoint == "labels":
            return {"labels": [{"id": "Label_1", "name": "Jobs"}]}
        if endpoint == "messages":
            if "pageToken" not in params:
                return {"messages": [{"id": "a"}], "nextPageToken": "p2"}
            return {"messages": [{"id": "b"}, {"id": "c"}]}
        message_id = endpoint.split("/")[1]
        return {
            "id": message_id,
            "threadId": f"t-{message_id}",
            "snippet": "hi",
            "labelIds": ["Label_1"],
            "payload": {"headers": [{"name": "Subject", "value": "S"}]},
        }

    async def close(self):
        pass


class FakeCaller:
    def __init__(self, client):
        self.client = client
        self.config = GmailConfig()
        self.messages = GmailMessages(client, self.config)

    async def close(self):
        await self.client.close()


def invoke(monkeypatch, client, *args):
    monkeypatch.setattr(cli, "GmailAPICaller", lambda: FakeCaller(client))
    return CliRunner().invoke(cli.app, list(args))


def test_label_and_query_paginate_to_json(monkeypatch):
    client = FakeClient()
    result = invoke(monkeypatch, client, "-l", "jobs", "-q", "x", "-n", "2")

    assert result.exit_code == 0, result.output
    records = json.loads(result.stdout)
    assert [r["id"] for r in records] == ["a", "b"]
    assert records[0]["subject"] == "S"
    assert records[0]["from"] == ""
    assert records[0]["thread_id"] == "t-a"
    assert "snippet" not in records[0]
    gets = [p for e, p in client.calls if e.startswith("messages/")]
    assert len(gets) == 2
    assert all(p["format"] == "metadata" for p in gets)
    lists = [p for e, p in client.calls if e == "messages"]
    assert lists[0] == {"q": "x", "labelIds": ["Label_1"], "maxResults": 2}
    assert lists[1]["pageToken"] == "p2"
    assert lists[1]["maxResults"] == 1


def test_out_file(monkeypatch, tmp_path):
    target = tmp_path / "scan.json"
    result = invoke(monkeypatch, FakeClient(), "-q", "x", "-o", str(target))

    assert result.exit_code == 0, result.output
    assert len(json.loads(target.read_text(encoding="utf-8"))) == 3


@pytest.mark.parametrize(
    "args, fail, code",
    [([], False, 2), (["-l", "nope"], False, 2), (["-q", "x"], True, 1)],
)
def test_errors(monkeypatch, args, fail, code):
    result = invoke(monkeypatch, FakeClient(fail), *args)
    assert result.exit_code == code, result.output
