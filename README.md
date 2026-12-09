# Electrium Discord Bot

Discord bot for the Electrium Mobility team.

## Prerequisites

- **Python 3.12** — <https://www.python.org/downloads/> (on Windows, tick **"Add python.exe to PATH"** during install). On macOS, the built-in `python3` is 3.9, which is too old; install 3.12 with `brew install python@3.12`.
- **Git**

## 1. Create your bot

> Each contributor should use **their own** bot and **their own** test server, so you don't collide while developing.

1. Go to <https://discord.com/developers/applications> → **New Application**.
2. **Bot** → **Reset Token** → copy the token (keep it secret — it goes in `.env`).
3. **Bot** → enable **Server Members Intent** → **Save Changes**.
4. **OAuth2 → URL Generator** → scopes **`bot`** + **`applications.commands`**; bot permissions **Manage Roles**, **Send Messages**, **View Channels**. Open the generated URL and add the bot to your test server.

## 2. Install

```bash
git clone https://github.com/Electrium-Mobility/electrium-discord-bot.git
cd electrium-discord-bot
python -m venv .venv          #Windows
# python3.12 -m venv .venv    #macOS

# activate the venv:
.\.venv\Scripts\activate      # Windows (PowerShell)
# source .venv/bin/activate   # macOS / Linux

pip install -r requirements.txt
```

## 3. Configure

Copy `.env.example` to `.env` and fill in:

- `DISCORD_TOKEN` — your bot token from step 1
- `GUILD_ID` — your test server's ID (enable **Developer Mode** in Discord → right-click the server icon → **Copy Server ID**)

## 4. Run

```bash
python bot.py
```

Type `/ping` in your test server — the bot replies **Pong**.

---

Opening the folder in **VS Code**? On Windows it's preconfigured to use `.venv` (via `.vscode/settings.json`). 
On **macOS/Linux** that setting points to the Windows path, so imports will show as unresolved: run **Cmd+Shift+P → Python: Select Interpreter → Enter interpreter path...** and enter `.venv/bin/python`.
## Onboarding agent (optional)

An LLM assistant that answers new members' questions from the team's Outline docs.
Ask with `/ask` in an allowed channel, or DM the bot. Each answer links the docs it
used and has 👍/👎 buttons. Admins can run `/agent-stats`.

It is off by default. To turn it on, set these in `.env` (or Railway → Variables):

| Variable | Notes |
|---|---|
| `AGENT_ENABLED` | `true` to load the feature |
| `DEEPSEEK_API_KEY` | LLM API key |
| `OUTLINE_API_URL` | e.g. `https://docs.electriummobility.com` |
| `OUTLINE_API_TOKEN` | Outline → Settings → API, read access is enough |
| `AGENT_CHANNEL_IDS` | channel ids where `/ask` works, comma-separated |

Optional: `LLM_BASE_URL`, `LLM_MODEL` (any OpenAI-compatible API), `AGENT_USER_PER_MINUTE` (5),
`AGENT_USER_PER_DAY` (50), `AGENT_GLOBAL_PER_DAY` (300), `AGENT_TIMEOUT_SECONDS` (45).

Phase 2 adds actions for new members (all optional):

| Variable | Notes |
|---|---|
| `AGENT_ASSIGNABLE_ROLES` | roles the agent may offer, comma-separated |
| `AGENT_ESCALATION_CHANNEL_ID` | where hand-offs to a lead are posted |
| `AGENT_ESCALATION_ROLES` | role to ping per team, e.g. `default=123,electrical=456` |
| `AGENT_ESCALATIONS_PER_DAY` | per member, default 2 |
| `AGENT_WELCOME_DM` | DM new members an intro, default `true` |

How it behaves:
- The model can call `search_docs` and `read_doc`, up to 5 rounds per question.
- Links in an answer must come from tool results; any other link is removed.
- Every question is logged in the `agent_queries` table. `outcome` is `answered`
  (cited a doc), `no_answer`, `max_rounds`, `timeout` or `error`. Rate-limited
  requests are rejected before logging.
- Only the person who asked can rate an answer.
- Member tools (`get_member_profile`, `get_checklist`, `update_checklist`, `propose_role`,
  `escalate_to_lead`) only ever act on the person asking. The LLM can't pick a user.
- `propose_role` only creates an offer. The role is added when that member clicks
  **Add role**; the checks run again on the click, and offers expire after 24 h.
- Roles named like lead / management / co-op / admin, roles with moderator
  permissions, and roles above the bot are always refused, whatever the config says.
- New members get an intro DM a few seconds after the onboarding welcome. The
  checklist lives in `agent/members.py` (`CHECKLIST`); "joined a sub-team" is ticked
  from real roles, not from what the member says.
- `outcome = handled` means a member tool did something useful and no doc link was
  needed (e.g. showing the checklist). `/agent-stats` shows answered, handled and both.

### Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests never call a real API: Outline and the LLM are replaced by a local fake server.
