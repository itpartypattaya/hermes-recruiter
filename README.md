# hermes-recruiter

A recruiter toolkit for AI agents. Read vacancies, responses and resumes on **hh.ru** from Claude, Codex,
Kimi Code, Codewhale or any other MCP client — and write to candidates or move a response to another
stage **only after a human confirms**, with the confirmation enforced inside the server itself.

> Status: **v0.1, alpha.** hh.ru and the MCP server. A Hermes Agent plugin, client-ready resumes,
> screening by your own criteria and other job boards follow — see [ROADMAP.md](ROADMAP.md).
> Русская версия — [README.ru.md](README.ru.md).

## What it does (v0.1)

| Tool | Kind |
|---|---|
| `hh_vacancies`, `hh_response_collections`, `hh_responses`, `hh_response`, `hh_resume`, `hh_resume_pdf`, `hh_dictionaries` | read |
| `hh_message_draft` → `hh_message_confirm` | message to a candidate in the chat of their response |
| `hh_stage_draft` → `hh_stage_confirm` | change the stage of a response (invite, consider, refuse…) |
| `recruiter_doctor`, `recruiter_setup_guide` | check the setup, walk the user through registering an hh app |
| `recruiter_card`, `recruiter_card_save` | the criteria card of a vacancy, set by you and versioned (local, hh is not touched) |
| `recruiter_card_prepare`, `recruiter_fit_prepare`, `recruiter_pair_prepare`, `recruiter_summary_prepare` → `recruiter_submit` | a task for your client's model (draft a card, fit to the card, two resumes side by side, a candidate summary); the server checks the answer, every quote against the resume, and computes the score itself |
| `recruiter_score_queue` → `recruiter_fit_prepare` with `negotiation_id` → `recruiter_submit` | score the responses to a vacancy not yet scored under its card; each score is kept locally |
| `recruiter_matrix`, `recruiter_shortlist` | the candidates × criteria table, sorted by score, response date, experience or age (age is never a criterion and is shown only when you sort by it); the shortlist as a Markdown document, without contacts and age |

Publishing vacancies is off in this version. In the Hermes plugin the same assessment runs on Hermes's own model
(`recruiter_card_draft`, `recruiter_fit`, `recruiter_compare`, `recruiter_summary`; `recruiter_score_responses`
scores a few responses per call, `recruiter_matrix` and `recruiter_shortlist` as above): see
[docs/setup/hermes.md](docs/setup/hermes.md).

## How confirmation works

Every action the candidate sees is split in two tools. The `*_draft` tool checks the request against hh,
stores it and returns the exact text and target. The `*_confirm` tool must repeat the same values, and then
**the server itself asks you** through your client (MCP elicitation): a form with the candidate, the vacancy
and the exact text or stage change, and a box to tick. Only "accept" with the box ticked sends anything; the
model does not see that question and cannot answer it. The server also refuses a confirmation that is
unknown, older than 10 minutes, made in another session, already used, or does not match the draft. A message
carries an idempotency key derived from its draft, so a retry after a network failure never sends it twice.

Clients differ in what they do with such a question in auto-approve modes, so **writing is off until you
enable it for a client** you have checked: put its name into `RECRUITER_MCP_CONFIRM_CLIENTS` in
`~/.recruiter/.env` (comma-separated; `name@2.` pins a version prefix). The refusal of a client that is not
enabled names it.

Any other client can confirm through **your own Telegram bot** (`RECRUITER_TELEGRAM_BOT_TOKEN`,
`RECRUITER_TELEGRAM_CHAT_ID`; setup in [docs/setup/telegram-confirm.md](docs/setup/telegram-confirm.md),
Russian): the server sends the same preview to your private chat with ✅/❌ and acts only on your own press,
which it reads from Telegram itself. The order is fixed — the form of an enabled client, else the bot, else
read-only — and a "no", a cancel or a timeout ends the attempt without asking in the other channel. Without
either channel the server reads, drafts, and leaves the action to you in the hh account.

Checked by hand (December 2026, a fake hh behind the real server):

| Client | Name for the setting | What was checked |
|---|---|---|
| Claude Code 2.1.325 (desktop app) | `claude-code` | in the bypass-permissions mode the form still appears; accept with the box sends once, decline and accept without the box send nothing |
| Codex CLI 0.169 | `codex-mcp-client` | the form appears; accept with the box sends once |

What this does not cover: a model that has a shell in a no-questions mode can read the token file and call
hh directly, around the server. No local tool protects against that; do not combine such modes with write
access.

## Install

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/). Add the server to your MCP client:

```json
{
  "mcpServers": {
    "recruiter": {
      "command": "uvx",
      "args": ["hermes-recruiter", "mcp"]
    }
  }
}
```

Claude Code: `claude mcp add recruiter -- uvx hermes-recruiter mcp`. Codex: the same command in
`~/.codex/config.toml` under `[mcp_servers.recruiter]`. Kimi Code: `~/.kimi-code/mcp.json`. Codewhale:
`~/.codewhale/mcp.json`.

Agent skills (setup guide for the agent): `uvx hermes-recruiter skills install` copies them into
`~/.agents/skills`, where Codex, Kimi Code and Codewhale look for them.

## Connect hh.ru

Each user registers their own hh.ru application (the app secret cannot be shared in open source). The
step-by-step guide is in Russian, since hh.ru is a Russian job board: [docs/setup/hh.md](docs/setup/hh.md).
Your agent can walk you through it: ask it to run `recruiter_setup_guide`. In short:

1. Register an app at dev.hh.ru (review takes up to 15 working days).
2. Put `HH_CLIENT_ID`, `HH_CLIENT_SECRET`, `HH_USER_AGENT` into `~/.recruiter/.env`.
3. `uvx hermes-recruiter auth url` → sign in as the employer → `uvx hermes-recruiter auth exchange <code>`.
4. `uvx hermes-recruiter doctor` → `doctor: OK`.

Optional: `uvx hermes-recruiter watch` on a weekly schedule refreshes an idle token before it dies and
prints a line only when access is lost.

Data lives in `RECRUITER_HOME` (default `~/.recruiter`): settings, the token file (mode 600), a small
SQLite with drafts, criteria cards and the scores of responses (deleted after 180 days), a cache of downloaded
resumes (deleted after 30 days). No candidate database is built: a score row holds the response and resume ids,
the name, response date, experience and age as hh shows them, the statuses of the criteria and the model's
explanations — no resume text and no quotes from it.

## Privacy and the hh.ru terms

Resumes are personal data. Reading them through an AI model passes them to the model provider; the hh.ru
terms (4.3, 4.6, 4.9) limit building your own database, passing data to third parties and taking actions
without the user's knowledge. This tool takes no action without a confirmation, keeps no copy of resumes
beyond a short cache, and leaves the legal decision to you. Hiding data from client-ready resumes comes in
v0.2 and is **not** anonymisation in the sense of Russian law 152-FZ. This is not legal advice.

## Compatibility

| | Tested |
|---|---|
| Python | 3.11, 3.13 (CI: Linux and Windows) |
| MCP Python SDK | 2.1+ (elicitation over protocol 2025-11-25 and the input-required flow of 2026-07-28) |
| MCP clients | stdio clients; writing needs form elicitation enabled per client, or the Telegram bot (see above) |

## Development

```
uv run python -m unittest discover -s tests
```

Tests use no network: hh is a fake that follows the hh OpenAPI specification, with synthetic fixtures.

## License

MIT
