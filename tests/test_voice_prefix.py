"""Test that VOICE_PREFIX is prepended to all channel notifications."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

# Import the module-level constant and the function under test
import sys
sys.path.insert(0, "/home/claude-user/voice-channel-plugin")

from server import send_channel_notification, VOICE_PREFIX


@pytest.mark.asyncio
async def test_voice_prefix_prepended_to_content():
    """send_channel_notification must prepend VOICE_PREFIX to the text."""
    session = MagicMock()
    session._write_stream = AsyncMock()
    session._write_stream.send = AsyncMock()

    await send_channel_notification(session, "utt-1", "voice", "привет, как дела?")

    call_args = session._write_stream.send.call_args
    assert call_args is not None

    # The SessionMessage wraps a JSONRPCNotification; unwrap to get params
    session_msg = call_args[0][0]
    notification = session_msg.message.root
    content = notification.params["content"]

    assert content.startswith(VOICE_PREFIX), (
        f"Expected content to start with VOICE_PREFIX, got: {content!r}"
    )
    assert "привет, как дела?" in content


@pytest.mark.asyncio
async def test_voice_prefix_constant_value():
    """VOICE_PREFIX must contain the key instruction words."""
    assert "voice mode" in VOICE_PREFIX
    assert "коротко" in VOICE_PREFIX
    assert "markdown" in VOICE_PREFIX


@pytest.mark.asyncio
async def test_voice_prefix_applied_to_different_texts():
    """VOICE_PREFIX is prepended regardless of text content."""
    session = MagicMock()
    session._write_stream = AsyncMock()
    session._write_stream.send = AsyncMock()

    test_texts = ["hello", "что такое марксизм?", "ok"]
    for text in test_texts:
        session._write_stream.send.reset_mock()
        await send_channel_notification(session, "utt-x", "voice", text)

        session_msg = session._write_stream.send.call_args[0][0]
        notification = session_msg.message.root
        content = notification.params["content"]
        assert content == VOICE_PREFIX + text, f"Mismatch for text={text!r}"
