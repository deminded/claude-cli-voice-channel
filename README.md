# claude-cli-voice-channel

Voice channel for Claude Code — talk to your CLI session from a browser, hear it talk back.

A Model Context Protocol (MCP) plugin that bridges a LiveKit-based voice agent (separate process) into a Claude Code session as a `<channel source="plugin:voice:voice">…</channel>` block. Voice in → STT → injected into Claude Code. Reply out → TTS in the browser room.

This plugin is the *Claude Code side* of the bridge. It pairs with a voice-agent that runs the STT/LLM/TTS pipeline. The reference implementation lives at [`deminded/voice-agent`](https://github.com/deminded/voice-agent) (LiveKit + SaluteSpeech / Yandex SpeechKit / ElevenLabs), but the wire protocol is provider-agnostic — any process that POSTs transcripts to `/utterance` and accepts TTS payloads on `/say` works.

## Status

- **Phase A — incoming voice → CC session.** HTTP intake on `127.0.0.1:8910/utterance`, injects `notifications/claude/channel` to Claude Code.
- **Phase B — outgoing TTS bridge.** `reply` tool POSTs to the voice-agent `/say` endpoint; the agent speaks via the active LiveKit room.
- **Phase C — two-mode `/lk` UI.** Toggle between *Voice Agent* (low-latency direct reply from worker LLM) and *CLI* (transcript routed into the Claude Code main session, reply spoken back).

## How it fits together

```
browser (/lk) ──audio──> voice-agent worker ──STT──> transcript
                                                         │
                       mode=cli ─────POST /utterance────►│
                                                         ▼
                                       voice-channel-plugin  (this repo)
                                                         │
                                            inject channel block
                                                         ▼
                                                 Claude Code session
                                                         │
                                                 reply tool
                                                         │
                                                 POST /say
                                                         ▼
                                              voice-agent → TTS → browser
```

When `mode=agent`, the worker LLM answers directly (low latency). When `mode=cli`, the worker LLM is silenced (via an `llm_node` short-circuit) and the transcript is forwarded to Claude Code via this plugin.

## Install

Add to your `~/.mcp.json`:

```json
{
  "mcpServers": {
    "voice": {
      "command": "/path/to/voice-channel-plugin/.venv/bin/python",
      "args": ["/path/to/voice-channel-plugin/server.py"]
    }
  }
}
```

Then start Claude Code with the channel enabled. Example for development with both telegram and voice channels:

```bash
claude --dangerously-skip-permissions \
       --dangerously-load-development-channels plugin:voice@voice-marketplace \
       --channels plugin:telegram@claude-plugins-official
```

> **Do not** also list `plugin:voice` under `--channels` — duplicating the registration removes the handler. See `--dangerously-load-development-channels` semantics.

Restart Claude Code after editing `~/.mcp.json` (MCP servers attach at session start).

## Configuration

Token for the voice-agent `/say` endpoint is read from `voice-agent/.env`:

```
VOICE_AGENT_ACCESS_TOKEN=<your-token>
```

The plugin loads it via `python-dotenv` at startup. Claude Code launches MCP servers with a clean environment, so the token must come from a file the plugin can read directly — putting it in `~/.mcp.json` env would require it to live in two places.

## Test

```bash
bash test_inject.sh
```

Sends a synthetic utterance to the intake. Claude Code's conversation should show:

```
<channel source="plugin:voice:voice" ...>[voice mode: …]
Привет, это тестовое голосовое сообщение</channel>
```

Claude responds via the `voice` MCP `reply` tool. Output lands in `outbox/` and (if voice-agent is reachable) is spoken in the browser room.

## Run unit tests

```bash
.venv/bin/pytest tests/
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).
