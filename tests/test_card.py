import json
from pathlib import Path

from starlette.testclient import TestClient

from sre_agent.server import build_app, load_card

RESUMABLE = "urn:nasiko:a2a:resumable-tasks:v1"


def test_agent_card_json_declares_resumable_tasks_and_streaming():
    card = json.loads(Path("AgentCard.json").read_text())

    assert card["capabilities"]["streaming"] is True
    ext = [e for e in card["capabilities"]["extensions"] if e["uri"] == RESUMABLE]
    assert ext and ext[0]["required"] is False


def test_served_card_declares_resumable_tasks_and_streaming():
    card = load_card()

    assert card.capabilities.streaming is True
    assert [(e.uri, e.required) for e in card.capabilities.extensions] == [(RESUMABLE, False)]


def test_well_known_card_shows_the_extension_without_diagrid(monkeypatch):
    for key in ("DAPR_APP_ID", "DAPR_GRPC_ENDPOINT", "DAPR_HTTP_ENDPOINT", "DAPR_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    with TestClient(build_app()) as client:
        body = client.get("/.well-known/agent-card.json").json()

    assert body["capabilities"]["streaming"] is True
    assert body["capabilities"]["extensions"][0]["uri"] == RESUMABLE
