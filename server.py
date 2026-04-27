"""
Voice channel MCP server for Claude Code.

Receives voice utterances via HTTP POST and injects them into the Claude Code
session as <channel source="plugin:voice:voice"> blocks. Exposes a reply tool
so Claude can acknowledge or respond to utterances.
"""

import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import anyio
import httpx
import mcp.types as types
from aiohttp import web
from dotenv import load_dotenv
from mcp.server import Server
from mcp.server.lowlevel.server import NotificationOptions
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage
from mcp.types import JSONRPCMessage, JSONRPCNotification

PLUGIN_DIR = Path(__file__).parent
OUTBOX_DIR = PLUGIN_DIR / "outbox"
OUTBOX_DIR.mkdir(exist_ok=True)
# Reply text is for the operator only — keep the directory and its contents
# private (default umask leaves it 0775, group/world-readable).
try:
    os.chmod(OUTBOX_DIR, 0o700)
except OSError:
    pass
LOG_FILE = PLUGIN_DIR / "server.log"

# utterance_id flows from HTTP request bodies and tool arguments straight
# into filenames in outbox/ and into log strings. Restrict to a tight charset
# so a hostile value can't escape the outbox directory or break log parsers.
_UTTERANCE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _safe_utterance_id(raw: str | None, *, prefix: str) -> str:
    """Return raw if it matches _UTTERANCE_ID_RE, else a fresh server-generated id.
    Never raises — keeps the intake path always responsive."""
    if raw and _UTTERANCE_ID_RE.match(raw):
        return raw
    return f"{prefix}-{int(time.time() * 1000)}"

HTTP_HOST = "127.0.0.1"
HTTP_PORT = 8910

# Claude Code MCP launches the plugin with a clean env, so secrets from a
# .env file never reach us via the parent environment. Load explicitly. The
# path is taken from VOICE_AGENT_ENV_PATH if set, otherwise probed from a
# couple of conventional locations — keeping all tokens in one file.
def _resolve_env_path() -> str:
    explicit = os.environ.get("VOICE_AGENT_ENV_PATH", "").strip()
    if explicit:
        return explicit
    for candidate in [
        PLUGIN_DIR / ".env",
        PLUGIN_DIR.parent / "voice-agent" / ".env",
        Path.home() / "voice-agent" / ".env",
    ]:
        if candidate.is_file():
            return str(candidate)
    return str(PLUGIN_DIR / ".env")  # nominal default; fine if missing


_ENV_FILE = _resolve_env_path()
load_dotenv(_ENV_FILE, override=False)

VOICE_AGENT_URL = "http://127.0.0.1:8765/say"


def _current_voice_agent_token() -> str:
    """Re-read the access token on every call so a rotated .env takes effect
    without a Claude Code restart. The cost (one file read per reply) is
    negligible compared to the TTS round-trip and avoids a stale-token failure
    mode the operator hit during the first key rotation."""
    load_dotenv(_ENV_FILE, override=True)
    return os.environ.get("VOICE_AGENT_ACCESS_TOKEN", "").strip()


def _current_intake_secret() -> str:
    """Shared secret expected from clients posting to /utterance. When unset,
    intake stays open (legacy behaviour) and a warning is logged at boot."""
    load_dotenv(_ENV_FILE, override=True)
    return os.environ.get("VOICE_INTAKE_SECRET", "").strip()


def file_log(msg: str) -> None:
    """Persistent file log — survives stdio detachment."""
    try:
        first = not LOG_FILE.exists()
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()} {msg}\n")
        if first:
            try:
                os.chmod(LOG_FILE, 0o600)
            except OSError:
                pass
    except Exception:
        pass

# Holds the active ServerSession once MCP connection is established.
# Set from within the lifespan context.
_active_session: object = None  # will be mcp.server.session.ServerSession


def log(msg: str) -> None:
    """Write to stderr so MCP stdio transport is not polluted."""
    sys.stderr.write(f"voice channel: {msg}\n")
    sys.stderr.flush()


# Prepended to every voice utterance so the main CC-session knows to respond
# concisely (voice turns must be short — no markdown, 1-2 sentences).
VOICE_PREFIX = "[voice mode: отвечай коротко, 1-2 предложения, без markdown]\n"


async def send_channel_notification(session, utterance_id: str, user: str, text: str) -> None:
    """
    Send notifications/claude/channel directly via the write stream.

    The Python MCP SDK's send_notification() only accepts typed ServerNotification
    objects and does not have a path for custom methods. We bypass it by sending
    a raw JSONRPCNotification onto the session's write stream — the same wire
    format the TypeScript Telegram plugin uses.
    """
    iso_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{datetime.now(timezone.utc).microsecond // 1000:03d}Z"
    params = {
        "content": VOICE_PREFIX + text,
        "meta": {
            "chat_id": "voice",
            "message_id": utterance_id,
            "user": user,
            "user_id": user,
            "ts": iso_ts,
        },
    }
    notification = JSONRPCNotification(
        jsonrpc="2.0",
        method="notifications/claude/channel",
        params=params,
    )
    session_msg = SessionMessage(message=JSONRPCMessage(notification))
    file_log(f"PRE-SEND notification={json.dumps({'jsonrpc':'2.0','method':'notifications/claude/channel','params':params}, ensure_ascii=False)}")
    file_log(f"PRE-SEND write_stream={type(session._write_stream).__name__} id={id(session._write_stream)}")
    try:
        await session._write_stream.send(session_msg)
        file_log(f"POST-SEND ok utterance_id={utterance_id}")
    except Exception as e:
        file_log(f"POST-SEND error utterance_id={utterance_id} err={type(e).__name__}: {e}")
        raise


# aiohttp request handler — receives POSTs from voice-agent or test scripts
async def handle_utterance(request: web.Request) -> web.Response:
    # /utterance writes directly into the active Claude Code session; without
    # a shared secret any local process can inject prompts. We compare in
    # constant time to avoid a timing oracle on the secret value.
    expected = _current_intake_secret()
    if expected:
        import hmac
        provided = request.headers.get("X-Voice-Intake-Secret", "")
        if not hmac.compare_digest(provided, expected):
            return web.Response(status=401, text="unauthorized")

    try:
        body = await request.json()
    except Exception as e:
        return web.Response(status=400, text=f"bad json: {e}")

    text = body.get("text", "").strip()
    user = body.get("user", "voice")
    utterance_id = _safe_utterance_id(body.get("utterance_id"), prefix="utt")

    if not text:
        return web.Response(status=400, text="text required")

    if _active_session is None:
        # MCP client not connected yet — log and still accept the request
        log(f"would emit notification (no session yet): utterance_id={utterance_id} user={user} text={text!r}")
        return web.json_response({"status": "queued", "note": "no active session yet"})

    log(f"emitting notification: utterance_id={utterance_id} user={user} text={text!r}")
    file_log(f"HTTP utterance_id={utterance_id} user={user} text_len={len(text)}")
    try:
        await send_channel_notification(_active_session, utterance_id, user, text)
        return web.json_response({"status": "ok", "utterance_id": utterance_id})
    except Exception as e:
        log(f"failed to emit notification: {e}")
        return web.Response(status=500, text=str(e))


async def run_http_server() -> None:
    """Run aiohttp intake server in the background."""
    app = web.Application()
    app.router.add_post("/utterance", handle_utterance)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HTTP_HOST, HTTP_PORT)
    await site.start()
    if _current_intake_secret():
        log(f"HTTP intake listening on {HTTP_HOST}:{HTTP_PORT} (auth: VOICE_INTAKE_SECRET)")
    else:
        log(
            f"HTTP intake listening on {HTTP_HOST}:{HTTP_PORT} (UNAUTHENTICATED — "
            f"set VOICE_INTAKE_SECRET in {_ENV_FILE} to require X-Voice-Intake-Secret)"
        )
    # Run forever (cancelled by task group on shutdown)
    await asyncio.Event().wait()


def make_server() -> Server:
    server = Server("voice")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name="reply",
                description=(
                    "Acknowledge or reply to a voice utterance. "
                    "In Phase A the reply is written to outbox/ for inspection. "
                    "Later phases will POST it to the voice-agent for TTS."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Reply text"},
                        "utterance_id": {
                            "type": "string",
                            "description": "utterance_id from the inbound <channel> block (optional)",
                        },
                    },
                    "required": ["text"],
                },
            )
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
        if name != "reply":
            return [types.TextContent(type="text", text=f"unknown tool: {name}")]

        text = arguments.get("text", "").strip()
        utterance_id = _safe_utterance_id(arguments.get("utterance_id"), prefix="reply")

        if not text:
            return [types.TextContent(type="text", text="error: text required")]

        ts = int(time.time() * 1000)
        outfile = OUTBOX_DIR / f"{ts}-{utterance_id}.txt"
        outfile.write_text(text, encoding="utf-8")
        try:
            os.chmod(outfile, 0o600)
        except OSError:
            pass
        log(f"reply written: {outfile}")

        # Phase B: forward to voice-agent for TTS. Errors are non-fatal —
        # text is already persisted in outbox so nothing is lost.
        try:
            headers = {}
            token = _current_voice_agent_token()
            if token:
                # voice-agent middleware checks X-Voice-Access-Token (not Bearer)
                headers["X-Voice-Access-Token"] = token
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.post(
                    VOICE_AGENT_URL,
                    json={"text": text},
                    headers=headers,
                )
            if r.status_code == 200:
                log(f"TTS dispatched: {r.json()}")
            elif r.status_code == 409:
                file_log(f"TTS skip: no active room (utterance_id={utterance_id})")
            else:
                file_log(f"TTS error: status={r.status_code} body={r.text[:200]}")
        except Exception as e:
            file_log(f"TTS post failed: {type(e).__name__}: {e}")

        return [types.TextContent(type="text", text="ok")]

    return server


async def main() -> None:
    global _active_session

    # Diagnostic tee: capture every byte the MCP transport writes to stdout into
    # a file. Lets us confirm whether our notifications/claude/channel actually
    # reach the wire toward Claude Code, and what the init-handshake looked like.
    import io as _io

    class _StdoutTee:
        def __init__(self, original, log_path):
            self._orig = original
            self._log = open(log_path, "ab", buffering=0)
            try:
                os.chmod(log_path, 0o600)
            except OSError:
                pass

        def write(self, data):
            try:
                stamp = datetime.now(timezone.utc).isoformat().encode()
                self._log.write(b"[OUT " + stamp + b"] " + data)
                if not data.endswith(b"\n"):
                    self._log.write(b"\n")
            except Exception:
                pass
            return self._orig.write(data)

        def flush(self):
            return self._orig.flush()

        def __getattr__(self, name):
            return getattr(self._orig, name)

    sys.stdout = _io.TextIOWrapper(
        _StdoutTee(sys.stdout.buffer, str(PLUGIN_DIR / "stdout-trace.log")),
        encoding="utf-8",
        write_through=True,
    )
    file_log("STDOUT TEE installed")

    server = make_server()

    # experimental_capabilities carries 'claude/channel' so Claude Code
    # activates the channel-injection rendering path for this plugin.
    init_options = server.create_initialization_options(
        notification_options=NotificationOptions(),
        experimental_capabilities={"claude/channel": {}, "claude/channel/permission": {}},
    )

    async with stdio_server() as (read_stream, write_stream):
        # Grab the write stream reference so HTTP handlers can push notifications.
        # We wrap the server.run() call inside a task group so the HTTP server
        # can run concurrently on the same event loop.

        # Capture session by patching the write_stream — we create a thin
        # proxy object that exposes _write_stream directly.
        class _SessionProxy:
            def __init__(self, ws):
                self._write_stream = ws

        _active_session = _SessionProxy(write_stream)
        log("MCP stdio connected, starting HTTP intake")
        file_log(f"BOOT _active_session set, write_stream id={id(write_stream)}")

        async with anyio.create_task_group() as tg:
            tg.start_soon(run_http_server)
            tg.start_soon(
                server.run,
                read_stream,
                write_stream,
                init_options,
            )


if __name__ == "__main__":
    anyio.run(main)
