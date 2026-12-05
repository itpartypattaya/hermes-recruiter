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
| `hh_message_batch_draft` → `hh_message_batch_confirm` | one message to up to 20 candidates — a refusal to those not chosen, say — under one confirmation |
| `hh_stage_batch_draft` → `hh_stage_batch_confirm` | one stage change for up to 20 responses — «Отказ», say — with one message to them or without, under one confirmation |
| `hh_batch_check_draft` → `hh_batch_check_confirm` | after you looked at a chat hh gave no clear answer about: «the message is there» or «it is not» (then a batch may send it again) |
| `hh_vacancy_check`, `hh_vacancy_publications` | check a vacancy text before it goes to hh, without the network (a limit by age, sex and the like is refused, as hh refuses it); the publication types and packages left for a region and role |
| `hh_vacancy_save_draft` → `hh_vacancy_save_confirm` | save the vacancy as a draft in your hh account (candidates do not see it) |
| `hh_vacancy_publish_draft` → `hh_vacancy_publish_confirm` | publish an hh draft (paid): the preview shows the publication type, what is left of the quota and the duplicates hh found; **off unless `RECRUITER_HH_VACANCY_WRITES=1`** |
| `hh_vacancy_publish_check_draft` → `hh_vacancy_publish_check_confirm` | after a publication hh gave no clear answer to, you found it in the hh account: mark it published, so it is never published again |
| `recruiter_doctor`, `recruiter_setup_guide` | check the setup, walk the user through registering an hh app |
| `recruiter_card`, `recruiter_card_save` | the criteria card of a vacancy, set by you and versioned (local, hh is not touched) |
| `recruiter_card_prepare`, `recruiter_fit_prepare`, `recruiter_pair_prepare`, `recruiter_summary_prepare` → `recruiter_submit` | a task for your client's model (draft a card, fit to the card, two resumes side by side, a candidate summary); the server checks the answer, every quote against the resume, and computes the score itself |
| `recruiter_score_queue` → `recruiter_fit_prepare` with `negotiation_id` → `recruiter_submit` | score the responses to a vacancy not yet scored under its card; each score is kept locally |
| `recruiter_matrix`, `recruiter_shortlist` | the candidates × criteria table, sorted by score, response date, experience or age (age is never a criterion and is shown only when you sort by it); the shortlist as a Markdown document or a PDF/DOCX in your brand, without contacts and age |
| `recruiter_cv_prepare` → `recruiter_cv_submit`, `recruiter_cv_clean` | a client version of a resume (hh or a PDF/DOCX/TXT file) as PDF or DOCX in your brand: L1 without contacts and salary, L2 blind, L3 blind with employers generalised; L0 only removes contacts, no model |
| `recruiter_market` | the market for a role: similar vacancies on hh.ru and «Работа России» with pay ranges computed by the program (medians and quartiles, monthly roubles), and who hires most |
| `sj_vacancies`, `sj_responses`, `sj_resume` | SuperJob, **experimental and read only**: vacancies, responses and resumes without contacts — built on SuperJob's API docs, not checked on a live account yet ([docs/setup/superjob.md](docs/setup/superjob.md), Russian) |
| `recruiter_verify_companies`; `recruiter_reference_consent`, `recruiter_reference_request`, `recruiter_reference_note`, `recruiter_references`, `recruiter_reference_delete` | the employers of a resume in the Russian register (DaData, your key): a reference, not a verdict; references from people the candidate agreed to have asked — the consent recorded first, the letter sent by you, the answer shown apart in the candidate summary |

Vacancy drafts and publication are off until you set `RECRUITER_HH_VACANCY_WRITES=1` (see "Publishing a vacancy"
below). In the Hermes plugin the same assessment runs on Hermes's own model
(`recruiter_card_draft`, `recruiter_fit`, `recruiter_compare`, `recruiter_summary`; `recruiter_score_responses`
scores a few responses per call, `recruiter_matrix` and `recruiter_shortlist` as above; `recruiter_client_cv` and
`recruiter_cv_clean` for client versions): see
[docs/setup/hermes.md](docs/setup/hermes.md).

## How confirmation works

Every action the candidate sees is split in two tools. The `*_draft` tool checks the request against hh,
stores it and returns the exact text and target. The `*_confirm` tool must repeat the same values, and then
**the server itself asks you** through your client (MCP elicitation): a form with the candidate, the vacancy
and the exact text or stage change, and a box to tick. Only "accept" with the box ticked sends anything; the
model does not see that question and cannot answer it. The server also refuses a confirmation that is
unknown, older than 10 minutes, made in another session, already used, or does not match the draft. A message
carries an idempotency key derived from its draft, so a retry after a network failure never sends it twice.

**One text to many candidates** is a batch: up to 20 responses, one preview, one confirmation. The preview names
the hh account it is sent from, the exact number of recipients, each candidate with the vacancy and the response
id, and the text once. The server keeps a journal of every response in the batch and reserves each one before
its request to hh. When hh says "too many requests" or "the candidate must reply first", the batch stops and says
at which candidate and why; confirming the same draft again later (or, after 10 minutes, a new draft of the same
batch) sends only what was not sent. When hh gives no clear answer — a timeout, a server error — that candidate
may already have the message: the batch never writes to them again and asks you to look at their chat in hh. A
batch is tied to the hh account that drafted it and stops if another one signs in. Your approval holds only for
the list you were shown: if it changed before sending, you are asked again. A list whose preview would not be shown
whole where you confirm (a Telegram message, Hermes's approval window) is refused with how many fit. The journal
lives in the data folder and keeps a batch for 180 days: the guard against sending the same text twice covers one
installation (the MCP server and the Hermes plugin keep separate folders) and that time. In Hermes, batches are
confirmed only in a direct chat with the bot: the plugin posts the whole list and the text as its own message (all 20
fit one Telegram message with a usual text) ending with a random check code, and the approval card names that code.
The model writes to the chat through the same bot, so it never gets the code, and a code serves one card: after you
decline or do not answer, the list is posted again with a new one. Compare the code before you approve.

**Moving many responses to one stage** — «Отказ» with a polite message, say — is a stage batch: the same journal,
preview and single confirmation. For each response the stage changes first and the message goes only after hh
confirmed it (or the response is already on that stage); a response that moved to another stage since the preview
is not touched. If hh refuses the message after the stage changed, going on sends only the message. A stage change
needs no reservation: it is read before the request and read back when hh gives no clear answer, so a repeat finds it
done.

**When hh gave no clear answer** — a message of a batch, a publication — nothing is repeated until you look in the hh
account and say what you found, and that answer is a write of its own with your approval: «the message is there»
closes it, «it is not» lets a new draft of the batch send it again with the same idempotency key; «the vacancy is
published» stops any further publication of that draft (if it was not published, retry the publication instead).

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

## Publishing a vacancy

The model writes the text from your brief and checks it with `hh_vacancy_check` (no network). With
`RECRUITER_HH_VACANCY_WRITES=1` it can save it as a draft in your hh account — you approve the account, the fields
(the region and the role by their hh names; an id hh does not know is refused) and the whole description — and then
publish that draft. Publishing is paid, so its preview shows what hh says now:
the publication type, how many publications of that type are left and how many the chosen package holds, how many
hh says it will spend, the duplicates hh found, and who the vacancy will belong to. hh's API has no prices, so none
are shown. A draft without a chosen package (hh would pick one itself), with a schedule or an automatic publication,
not ready, or short of publications is not published from here. After your approval the draft, the quota and the
duplicates are read again; if anything changed, nothing is published and you see a new preview.

Each publication is kept in the data folder by employer and hh draft, and reserved before the request to hh. If hh
gives no clear answer — a timeout, a server error, a cancelled call, a crash — the vacancy may be published already:
nothing is published again from that draft, from any process using the folder, until you decide (while a request
may still be running, not even then). The MCP server and the Hermes plugin keep separate folders, often on separate
machines: between them only hh's own duplicates, shown in every preview, warn of a publication. The refusal shows
what is known: whether the draft is still in hh and which vacancies with its name you got since the attempt (a new
one may show up only after hh's moderation). If you checked hh and it was not published, a retry is a new draft
made with `retry_unknown`, not sooner than two minutes after the attempt went unclear (its request may still
reach hh), whose preview warns you first. A draft published from here returns its vacancy ids
instead of being published again.

In Hermes the save preview (it holds the whole description) does not fit the approval card, so the plugin posts it
to the chat as its own message, and the card shows the vacancy's name and the draft number the message ends with.
The approval holds only for the text posted. This works in a chat of the messaging gateway (Telegram, Discord,
Slack) of Hermes 0.23.6 or later; in Hermes on the computer, save the draft in the hh account or through the MCP
server.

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
resumes and the client versions you made (deleted after 30 days). No candidate database is built: a score row holds the response and resume ids,
the name, response date, experience and age as hh shows them, the statuses of the criteria and the model's
explanations — no resume text and no quotes from it.

## Client versions of a resume

The model writes the wording; the program writes the facts and checks the rest. From an hh resume the header,
every position, period and company and the education come from hh; the model never sees the name, age,
contacts or salary. Every number of a bullet point must be in the text of that same place of work, with the
same unit. Levels: **L1** — no contacts, links or salary; **L2** — blind, «Кандидат A», no name or age; **L3** —
also no employer names, each described by words of that job's own text. From a file (PDF with text, DOCX, TXT —
no job board needed; read only from `RECRUITER_HOME/inbox` and the folders you list in `RECRUITER_CV_DIRS`)
L2/L3 need the human to list what to hide. **L0** only removes the contacts, without a
model and without a brand. The file is released only after the text a reader sees in it — pages, footer,
properties — passed the same checks; it goes to `RECRUITER_HOME/files` under a neutral name and is deleted after
30 days. Your brand: `RECRUITER_HOME/brand/brand.json` (name, footer, colours, logo, the contacts printed in the
header) — see [docs/brand-demo](docs/brand-demo); house rules for the wording: `RECRUITER_HOME/house-rules.md`.
This is hiding data, not anonymisation under 152-FZ.

## Check the screening against your own decisions

Before you trust the scores on a vacancy, measure them against what you already decided in its hh funnel:
the responses you moved on (call, consider, interview…) and those you refused. `etalon` scores a sample of both
with one fixed model and tells you how many of the people you invited the plugin would have dropped:

```
uvx hermes-recruiter etalon sample --vacancy <id> --model <name> --base-url https://<provider>/v1
uvx hermes-recruiter etalon run --vacancy <id>        # key in RECRUITER_ETALON_API_KEY
uvx hermes-recruiter etalon report --vacancy <id>
```

`sample` fixes everything the result depends on before the model answers anything: which responses, the
criteria card, the model, the score below which the plugin would drop someone, and the thresholds (recall on the
invited ≥ 90 %, rejected dropped ≥ 40 %, knock-outs ≤ 5 % of the invited — all at once). The report shows counts
and rates with a 95 % interval, never names or ids; responses that could not be scored count against the plugin
in a second, whole-sample view. `--history` (needs paid hh API access) counts a refusal after a call as an
invitation. The resumes go to the model's provider (any OpenAI-compatible API); the run folder in
`RECRUITER_HOME/etalon` keeps ids and scores, no resume text, and is deleted after 180 days. The vacancy's own
scores and matrix are not touched.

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
