"""Auth-on-/utterance: shared-secret protection for the loopback intake.

Without these checks, any local process could POST to 127.0.0.1:8910 and
inject prompts into the active Claude Code session.

The handler is exercised directly with a stub Request rather than via an
aiohttp TestClient — keeps the test sync-fast and avoids the test-server
shutdown race that fired ClientConnectionError on the first attempt.
"""
from __future__ import annotations

import sys

import pytest

sys.path.insert(0, "/home/claude-user/voice-channel-plugin")

import server


class _StubRequest:
    def __init__(self, headers=None, body=None):
        self.headers = headers or {}
        self._body = body or {"text": "ping", "user": "voice", "utterance_id": "t-1"}

    async def json(self):
        return self._body


@pytest.mark.asyncio
async def test_no_secret_configured_keeps_intake_open(monkeypatch):
    """Backward compat: empty VOICE_INTAKE_SECRET leaves the endpoint open
    so existing single-user setups keep working until they rotate."""
    monkeypatch.setattr(server, "_current_intake_secret", lambda: "")
    monkeypatch.setattr(server, "_active_session", None)
    resp = await server.handle_utterance(_StubRequest())
    assert resp.status != 401


@pytest.mark.asyncio
async def test_missing_header_rejected_when_secret_set(monkeypatch):
    monkeypatch.setattr(server, "_current_intake_secret", lambda: "s3cret")
    resp = await server.handle_utterance(_StubRequest())
    assert resp.status == 401


@pytest.mark.asyncio
async def test_wrong_header_rejected(monkeypatch):
    monkeypatch.setattr(server, "_current_intake_secret", lambda: "s3cret")
    resp = await server.handle_utterance(
        _StubRequest(headers={"X-Voice-Intake-Secret": "wrong"})
    )
    assert resp.status == 401


@pytest.mark.asyncio
async def test_correct_header_accepted(monkeypatch):
    monkeypatch.setattr(server, "_current_intake_secret", lambda: "s3cret")
    monkeypatch.setattr(server, "_active_session", None)
    resp = await server.handle_utterance(
        _StubRequest(headers={"X-Voice-Intake-Secret": "s3cret"})
    )
    # No active session in test env -> handler queues with 200; the auth
    # check must have passed.
    assert resp.status == 200


@pytest.mark.asyncio
async def test_utterance_id_with_path_traversal_rejected(monkeypatch):
    """Slashes / dots / non-ASCII garbage must not flow into outbox/ filenames."""
    monkeypatch.setattr(server, "_current_intake_secret", lambda: "")
    monkeypatch.setattr(server, "_active_session", None)
    body = {
        "text": "ping",
        "user": "voice",
        "utterance_id": "../../etc/passwd",  # would escape outbox if not sanitised
    }
    resp = await server.handle_utterance(_StubRequest(body=body))
    assert resp.status == 200
    # Server must have replaced the bad value with a safe utt-* prefix.
    # Inspect the JSON body of the response — the queued status path doesn't
    # echo utterance_id, but the success path does. We don't have an active
    # session in tests, so we instead verify _safe_utterance_id directly.
    assert server._safe_utterance_id("../../etc/passwd", prefix="utt").startswith("utt-")
    assert server._safe_utterance_id("ok-id_42.v1", prefix="utt") == "ok-id_42.v1"
    assert server._safe_utterance_id("", prefix="utt").startswith("utt-")
    assert server._safe_utterance_id("a" * 200, prefix="utt").startswith("utt-")
