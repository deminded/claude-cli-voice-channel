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
claude --dangerously-load-development-channels plugin:voice@voice-marketplace \
       --channels plugin:telegram@claude-plugins-official
```

> **Do not** also list `plugin:voice` under `--channels` — duplicating the registration removes the handler. See `--dangerously-load-development-channels` semantics.
>
> Earlier versions of this README suggested adding `--dangerously-skip-permissions`. **Do not.** It removes per-tool confirmations, and combined with the plugin's `/utterance` intake (which speaks straight into the active session) it turns any local process into a silent prompt-injector. If you really want unattended voice turns, set `VOICE_INTAKE_SECRET` first (see Configuration) and consider the threat model section below.

Restart Claude Code after editing `~/.mcp.json` (MCP servers attach at session start).

## Configuration

The plugin reads two secrets from a `.env` file. By default it probes
`./env`, `../voice-agent/.env`, and `~/voice-agent/.env`; override with
`VOICE_AGENT_ENV_PATH` if your layout differs. Claude Code launches MCP
servers with a clean environment, so the file is loaded explicitly via
`python-dotenv`, and re-read on every reply so a key rotation takes effect
without restarting Claude Code.

```
VOICE_AGENT_ACCESS_TOKEN=<token sent to voice-agent /say>
VOICE_INTAKE_SECRET=<shared secret required on /utterance>
```

`VOICE_INTAKE_SECRET` is critical: without it, the loopback `/utterance`
intake accepts unauthenticated POSTs and any local process can inject
prompts into the active Claude Code session. The plugin logs a clear
warning at boot if the secret is missing, but boot still proceeds in
"unauthenticated mode" so existing single-user setups don't break.

Generate both:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

## Threat model

The intake binds to `127.0.0.1` only — remote attackers cannot reach it
without a separate compromise. The boundary is the *local* user account
running the plugin. The risks worth knowing:

- Any process running as the same UID as Claude Code can read the `.env`
  file and impersonate the voice-agent on `/utterance`. `VOICE_INTAKE_SECRET`
  raises the bar from "any local process" to "any process that can read
  the secret".
- Whatever lands in `<channel>` is processed by Claude as user input.
  Treat your STT output as untrusted text — voice transcripts can carry
  prompt-injection payloads. The plugin prepends a `[voice mode: …]`
  hint, which is a *style* directive, not a security boundary.
- Replies are written to `outbox/` for inspection. If you point a
  multi-user system at the same outbox, treat its contents as
  attacker-controlled. Files are written 0600 by the plugin.
- Echo-loop: anything Claude says is spoken by the voice-agent and may
  re-enter the agent's STT through the room mic if the operator listens
  on a speaker. The voice-agent has its own state machine that mutes
  the mic while the agent speaks (see `voice-agent/client/web/lk.html`),
  but a misconfigured AEC or shared-room setup can re-amplify TTS as
  STT and create a loop. Use headphones for sensitive conversations.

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
