# T04 — Gateway: Anthropic Messages endpoint, retire the second proxy stack

Read `00-CONTEXT.md` first. Needs T03. Use plan mode.

## Why

Claude Code and other Anthropic-protocol clients reach the local models
today through `claude-proxy` (:12082), a third-party translation proxy
copied from GitHub in September, bound to every address with no auth, in
front of LiteLLM. The owner wants his own proxy. After T03 the gateway can
do everything those two do except speak the Anthropic wire format.

**Checked 2026-12-23:** Claude Code's docs say routing it to non-Claude
models through a gateway is not supported. It works in practice (the old
`claude-proxy` did it), but treat it as a convenience that an update may
break, test it against the Claude Code version installed, and do not make
the cascade of T11 depend on it: there, Claude Code stays on Claude models
and reaches local agents through MCP.

## What to build

`POST /v1/messages` (and `POST /v1/messages/count_tokens` if clients need
it; find out) on the gateway, translating to the pass-through path of T03:

- Take the wire format from the official Anthropic API documentation, not
  from memory and not by copying `claude-proxy`: use the `claude-api` skill
  and the platform docs tools available to you. Cover what Claude Code
  actually sends: system prompts as string or blocks, text / image /
  `tool_use` / `tool_result` blocks, `tools` with `input_schema`,
  `tool_choice`, `stop_sequences`, `max_tokens`, streaming with the full
  event sequence (`message_start`, `content_block_start/delta/stop`,
  `input_json_delta` for tool arguments, `message_delta` with `stop_reason`
  and usage, `message_stop`), thinking blocks mapped from the upstream's
  `reasoning_content`, and error bodies in Anthropic's shape. Ignore
  `cache_control` markers cleanly; drop fields the upstream cannot honour
  without failing the request.
- Capture real traffic to get this right: run Claude Code against a tiny
  recording stub for one short session and keep the request bodies (scrubbed)
  as test fixtures under `rpi5/tests/fixtures/`.
- **Model mapping in config**, not code: which requested Claude model names
  go to `paul-code`, which to `paul-code-fast` (the old proxy sent
  opus/sonnet to the deep tier and haiku to the fast one). An unmapped name
  is an error naming the valid ones.
- **Never forward to Anthropic's cloud from this endpoint by accident.** A
  client pointed at the local endpoint expects local models. Whether a
  mapping to real Claude should exist at all is the owner's decision (D2 in
  `README.md`); if he wants it, it goes through the spend ledger with its own
  purpose and daily cap, and the private-passage rule applies.
- Auth: the gateway token, accepted both as `Authorization: Bearer` and as
  `x-api-key` (Claude Code sends the latter when `ANTHROPIC_API_KEY` is set).
  `allow_from` applies as everywhere.

## Retire the old stack

Once a real Claude Code session works through the gateway
(`ANTHROPIC_BASE_URL=http://<paul>:18100`): stop and disable
`claude-proxy.service` and the LiteLLM unit on paul; on rachel, repoint or
unload `com.vibe.claude-proxy` and `com.vibe.litellm-router` so rachel's
clients use paul's gateway **when reachable** and rachel's own llama-server
directly when not (rachel must keep working standalone: keep a minimal local
route there, and say which one you kept). Keep the directories and unit
files; removal is the owner's call. Update the client env file
(`rachel ~/dev/vibe_coding_workstation/rachel/vibe_coding_env.sh`) and both
runbooks.

## Verify

- Unit tests from the recorded fixtures: request translation, the streaming
  event sequence byte-for-byte for a text turn and a tool-call turn, error
  mapping, auth, model mapping.
- `make test-fast` green.
- Live: a real Claude Code session doing a multi-file change with tests in a
  scratch project under `_test_projects/`, from paul and from rachel over
  Thunderbolt; cancel mid-stream and confirm the upstream stops generating;
  rachel's model down → the session still works on paul's tier.
- Compare with the old `claude-proxy` path on the same task (time, tool-call
  failures) so the owner can see the switch was not a regression.

## Done when

Claude Code works through :18100 from both machines, ports 12082 and 4000
are closed on paul, docs match, and the report lists exactly what was
stopped and how to bring it back.
