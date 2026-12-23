# 25 — Using paul's model gate

One page: how to point a program at paul, which model name to use, what leaves
the house, and how to switch parts off. `T` is the gate token
(`BLAZEN_GATEWAY_TOKEN` in paul's `~/.config/blazen/secrets.env`). Addresses: at
home `192.168.50.102`, anywhere with Tailscale `100.87.206.37`, on paul
`127.0.0.1`. Background: [`22-KNOWLEDGE-RAG.md`](22-KNOWLEDGE-RAG.md); services
and repairs: [`paul/services.md`](paul/services.md).

## Which name

| Model | For | Who answers | Cloud? |
|---|---|---|---|
| `paul-code` | a coding agent, long work | rachel's Qwen4, else paul's 3090 | never |
| `paul-code-fast` | short coding requests | paul's 3090 (10–15 s to wake), else rachel | never |
| `…+rag` | the same with passages from your projects | the same | never |
| `paul-rag` | questions about your code and documents | Claude, then ChatGPT, then local | **yes**, except when the best passage is private |
| `jessica-chat` | conversation | Claude, then ChatGPT, then local | **yes**, with the same exception |

## Clients

**JetBrains AI Assistant.** Settings → Tools → AI Assistant → Providers & API
keys → *OpenAI-compatible*: URL `http://100.87.206.37:18100/v1`, key `T`, model
`paul-rag` or `paul-code`. Without a key: the *Ollama* provider with
`http://100.87.206.37:11500`, which offers `paul-rag` and `jessica-chat`.

**JetBrains Air** gets your knowledge base as a tool. In
`~/.jetbrains/mcp/mcp.json`, then restart:

```json
{ "mcpServers": { "paul-knowledge": { "type": "http",
    "url": "http://100.87.206.37:18100/mcp",
    "headers": { "Authorization": "Bearer <T>" } } } }
```

**Claude Code**, knowledge base only (Claude stays the model):

```sh
claude mcp add --transport http paul-knowledge http://100.87.206.37:18100/mcp \
  --header "Authorization: Bearer <T>"
```

**Claude Code on the local models**: `llm-gate code --claude` on paul, for one
session. Elsewhere, set `ANTHROPIC_BASE_URL=http://100.87.206.37:18100` and
`ANTHROPIC_API_KEY=<T>`. Every Claude name is answered by `paul-code`. Anthropic
does not support this; an update may break it. Plain `claude` is back to normal.

**An OpenAI-style agent**: base URL `http://100.87.206.37:18100/v1`, key `T`,
model `paul-code`. Tools and streaming work.

**curl**:

```sh
curl -s http://100.87.206.37:18100/v1/chat/completions -H "Authorization: Bearer $T" \
  -d '{"model": "paul-code", "messages": [{"role": "user", "content": "Say hello."}]}'
```

## What leaves the house

* **Can go to Claude or ChatGPT:** with `paul-rag` and `jessica-chat`, your
  question, the conversation so far, and passages from the shareable sources: all
  of `~/dev` (**client projects included**), your commit messages, the system
  state. With the MCP tool, the same passages, into whatever agent asked.
* **Never goes there from the gate:** passages from Jessica's memory, what was
  heard at home, `~/Documents`, `/data`. If the best match is one of these, a
  local model answers. Nothing sent to `paul-code…` goes to a cloud.
* **What the gate cannot know:** private text you paste into a question yourself,
  and what an agent does with an answer. An agent holding the full token can ask
  for private passages (`include_private`); give a cloud agent the shareable token
  ([`paul/services.md`](paul/services.md) §4).
* **Money:** Claude stops at the budget (IDEs $1 a day, all $200 a month). ChatGPT
  has **no limit**: when Claude's is used up, `paul-rag` goes on there.

## Switching parts off

In `~/.config/blazen/`, then `systemctl --user restart blazend-llm-gateway`:

| To stop | Do |
|---|---|
| all cloud use | remove `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` from `secrets.env` |
| ChatGPT only | take `gpt-5.5` out of `routing.tasks` in `llm.yaml` |
| cloud for the IDEs only | `code: [rachel-bielik-11b-tb, rachel-bielik-11b, bocian-s]` there |
| the door without a token | `gateway.ollama.enabled: false` |
| one source of knowledge | `enabled: false` on it in `rag.yaml` |
| … or keep it from the cloud | `private: true` on it |
| the whole knowledge base | `enabled: false` at the top of `rag.yaml` |
| Jessica reading notices aloud | `enabled: false` in `notify.yaml` |
| the 3090 for coding | `systemctl --user stop vllm-fast-proxy.socket vllm-fast-proxy.service` (no gate restart) |
| everything | `systemctl --user stop blazend-llm-gateway`; Jessica on the Pi falls back to her own small model |

Is it all right? `scripts/llm-gate-health`.
