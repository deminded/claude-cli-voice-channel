#!/usr/bin/env bash
# Phase A smoke test — send a voice utterance to the running MCP server's HTTP intake.
# The server must already be running (Claude Code session with voice MCP active).
curl -s -X POST http://127.0.0.1:8910/utterance \
  -H 'Content-Type: application/json' \
  -d '{"text": "Привет, это тестовое голосовое сообщение", "user": "voice", "utterance_id": "test-001"}' \
  | python3 -m json.tool
