# hermes-recruiter

[Читать по-русски](https://github.com/itpartypattaya/hermes-recruiter/blob/main/README.ru.md) · [Quick start](#quick-start) · [Tool reference](#what-it-does) · [Setup guides](#setup-guides)

A recruiter's toolkit for AI agents, built around hh.ru, the largest job board in Russia. Your agent reads
vacancies, responses and resumes, lays two candidates side by side and summarises one with every quote checked
against the resume, makes a client-ready resume in your agency's brand, and drafts the messages. Anything a candidate or an employer would see
— a message, a stage change, a vacancy — leaves only after you approve that very action.

It is for agency recruiters, freelance recruiters and in-house HR who already live in the hh.ru employer account
and want an agent to do the reading and the paperwork, not the deciding.

> **Release · [v0.1.7](https://github.com/itpartypattaya/hermes-recruiter/releases/tag/v0.1.7).**
> Reading hh.ru and saving vacancy drafts were tried on a live employer account through MCP. In Hermes, the sign-in
> and reading vacancies and responses were tried on a live account. Candidate messages, stage changes and paid
> publication have test coverage using simulated services.
> SuperJob is experimental, read-only and has only been tested with synthetic responses.
>
> **No candidate scoring.** Scoring responses against a criteria card was removed: in a benchmark on three real
> vacancies it kept 83–100% of the applicants the recruiter invited but filtered out only 0–14% of those they
> rejected, and the recruiter's decisions turned out to rest largely on things a resume does not show. Releases up to
> v0.1.2 still include it. The comparison and the summary lay out the evidence; who moves forward is your call.

<!-- mcp-name: io.github.itpartypattaya/hermes-recruiter -->

## Quick start

> [!IMPORTANT]
> **For hh.ru tools, register your own app at [dev.hh.ru](https://dev.hh.ru)** and sign in as an employer.
> Allow time for hh.ru to review the application: it promises up to 15 working days, ours took a few. While you wait, you can print the setup guide,
> clean contacts from a local resume file or check a supplied list of companies with a DaData key.

### MCP server

Use [uv](https://docs.astral.sh/uv/) and Python 3.11 or later. `uvx` takes the package from
[PyPI](https://pypi.org/project/hermes-recruiter/); to pin a release, run it as
`uvx --from hermes-recruiter==0.1.7 hermes-recruiter …`. GitHub also provides the wheel and source archive on the [release page](https://github.com/itpartypattaya/hermes-recruiter/releases/tag/v0.1.7).

Start by checking that the tool launches and reading the built-in setup guide in Russian:

```text
uvx hermes-recruiter version
uvx hermes-recruiter setup-guide
```

Register the MCP server using the example for your client (run one command):

```text
claude mcp add recruiter -- uvx hermes-recruiter mcp
codex mcp add recruiter -- uvx hermes-recruiter mcp
```

For Claude Desktop and other stdio clients that use an `mcpServers` JSON block:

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

If a desktop client cannot find `uvx`, use its absolute path as `command`.

1. Use the [hh.ru setup guide](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hh.md) to register a redirect URL you control. Put `HH_CLIENT_ID`,
   `HH_CLIENT_SECRET` and `HH_USER_AGENT` in `~/.recruiter/.env`. Set `HH_REDIRECT_URI` to the URL
   registered for your app. Enter the secrets directly in the file.
2. Print the sign-in URL, open it as an employer, and exchange the code returned by hh.ru. Replace `YOUR_CODE`
   with that code. If you set `RECRUITER_HOME`, use the same directory for the CLI and your MCP client.

   ```text
   uvx hermes-recruiter auth url
   uvx hermes-recruiter auth exchange YOUR_CODE
   uvx hermes-recruiter doctor
   ```

3. Once `doctor: OK` appears, restart your MCP client and ask it to list your open hh.ru vacancies. Enable writes
   only after checking the [approval flow](#a-draft-and-its-confirmation-are-separate-steps) in your client.
4. To try it without hh.ru, create `inbox` under the data folder, put a synthetic `.txt` resume there, and ask
   the agent to run `recruiter_cv_clean` on the file. This uses the local L0 contact-removal tool.

For frequent CLI use, install it with `uv tool install hermes-recruiter`. The CLI also includes
`hermes-recruiter watch` for scheduled token health checks. See the [watch setup](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hh.md).

### Hermes Agent plugin

```text
hermes plugins install itpartypattaya/hermes-recruiter --enable
```

Accept the dependency installation. Follow the [Hermes guide](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hermes.md) to set the redirect address of
your hh app (exactly `http://127.0.0.1:18765/callback`) and configure the Hermes profile. Then run
`hermes auth add hermes-recruiter:hh --timeout 600` and ask the agent to run `recruiter_doctor`. See [In Hermes](#in-hermes)
for the callback and token-refresh caveats.

## One core, two shells

The same Python core runs in two shells. Pick the one that matches where you already work:

- **A [Hermes Agent](https://hermes-agent.nousresearch.com) plugin.** Hermes keeps your hh sign-in, asks you to
  approve each write in its own approval window (the terminal, Desktop, or buttons in Telegram, Discord and Slack),
  and writes comparisons, summaries and client versions with its own model.
- **An MCP server** for Claude Code, Claude Desktop, Codex, Kimi Code, Codewhale and other MCP clients over stdio.
  The client's model does the reasoning; the server checks its work, keeps the drafts and talks to hh.

![Architecture: where you work, the two shells, the core and the network](https://raw.githubusercontent.com/itpartypattaya/hermes-recruiter/main/docs/diagrams/architecture.svg)

| | Hermes plugin | MCP server |
|---|---|---|
| Sign-in to hh | `hermes auth add hermes-recruiter:hh`; Hermes stores and refreshes it, the plugin never sees the token | `hermes-recruiter auth`; a token file in `~/.recruiter` (mode 600 on Linux and macOS) |
| Who approves a write | Hermes's approval of this one call | a form in a client you enabled, or your own Telegram bot |
| Who runs the model | Hermes, through the plugin's auxiliary task `recruiter_assess` | your MCP client |
| Data folder | `plugin-data/hermes-recruiter` in Hermes's home | `~/.recruiter` (`RECRUITER_HOME`) |
| Setup guide (Russian) | [docs/setup/hermes.md](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hermes.md) | [docs/setup/hh.md](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hh.md) |

## A draft and its confirmation are separate steps

The main idea fits in one line: **a draft and its confirmation are separate steps in the server, and writing over
MCP is off by default.**

Every action a candidate sees is split into two tools. `*_draft` checks the request against hh, stores it and
returns the exact text and the recipient. `*_confirm` must name the same draft, and only then is the person asked —
with the candidate, the vacancy and the exact text in front of them. The server refuses a confirmation of a draft
it does not know, one of another kind, one older than 10 minutes, one made in another session or under another hh
account, one already used or being confirmed right now, or one whose values differ from the draft. A message carries
an idempotency key derived from its draft, so a retry after a network failure does not send it twice.

![A message to a candidate: the draft, the checks, the person's answer, the send](https://raw.githubusercontent.com/itpartypattaya/hermes-recruiter/main/docs/diagrams/confirm-flow.svg)

**In the MCP server** the question goes out as MCP elicitation: a form with a box to tick, shown by the client to
you and not to the model. Clients behave differently with such forms in auto-approve modes, so writing stays off
until you enable a client you have checked: put its name into `RECRUITER_MCP_CONFIRM_CLIENTS` in
`~/.recruiter/.env` (comma-separated; `name@2.` pins a version prefix). Any other client can confirm through
**your own Telegram bot** (`RECRUITER_TELEGRAM_BOT_TOKEN`, `RECRUITER_TELEGRAM_CHAT_ID`, see
[docs/setup/telegram-confirm.md](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/telegram-confirm.md)): the server sends the preview to your private
chat with ✅/❌ and acts only on a press it reads from Telegram itself. The order is fixed — the form of an enabled
client, else the bot, else read-only — and a "no", a cancel or a timeout ends the attempt without asking again in
the other channel.

Checked by hand (December 2026, the real server in front of a fake hh):

| Client | Name for the setting | What was checked |
|---|---|---|
| Claude Code 2.1.325 (desktop app) | `claude-code` | in the bypass-permissions mode the form still appears; accept with the box sends once, decline and accept without the box send nothing |
| Codex CLI 0.169 | `codex-mcp-client` | the form appears; accept with the box sends once |

**In Hermes** the confirmation is Hermes's own approval. The plugin's `pre_tool_call` hook asks for it, and the
write runs only with evidence from `post_approval_response` for that very call: "allow for the session" or
"always" does not carry over to the next message, and YOLO mode, disabled approvals, cron jobs, kanban workers and
`hermes -z` send nothing. The hh account a draft belongs to is compared after your approval, so a card may come up
for a draft of another account; nothing is written then. A text must fit the approval window whole, or the plugin
will not ask. A batch list or a vacancy description is too long for any window, so the plugin posts it to the chat
as a message of its own that ends with a random check code, and the approval card shows the same code. The model
never gets the code, so it cannot forge a preview that matches. Compare the code before you approve.

What this does not cover: a model that has a shell in a no-questions mode can read a token file — the server's or
Hermes's own — and call hh directly, around both shells. No local tool protects against that; do not combine such
modes with write access.

**Batches.** One text to up to 20 candidates (a polite refusal to those not chosen, say), or one stage change for up
to 20 responses with or without a message, is one preview and one approval. The server journals every response in
the batch and reserves it before its request. When hh says "too many requests", the batch stops and tells you where;
going on later sends only what was not sent. When hh gives no clear answer — a timeout, a server error — that
candidate may already have the message, so the batch never writes to them again until you look in the hh account
and say what you found (`hh_batch_check_draft`, itself a write with your approval). A stage change needs no such
check: the stage is read before the request and read back after an unclear answer, and the message to that response
goes only once it is on the new stage. The guard against sending the same text to the same
response twice covers one data folder and 180 days.

## What it does

| Tool | Kind |
|---|---|
| `hh_vacancies`, `hh_response_collections`, `hh_responses`, `hh_response`, `hh_resume`, `hh_resume_pdf`, `hh_dictionaries` | read from hh.ru. `hh_resume` gives the model a resume with the person's name and birth date but without the contacts and other personal fields; the PDF, which has them, is **off unless `RECRUITER_HH_FULL_RESUME=1`** ([what the model sees](#what-the-model-sees-of-a-candidate)). `hh_responses` carries each resume's preview; a full resume (`hh_resume`, the PDF, a comparison, a summary, a client version or the employer check by `resume_id`) the manager has not opened yet spends a view of the employer's daily resume-view limit on hh |
| `hh_message_draft` → `hh_message_confirm` | a message to a candidate in the chat of their response |
| `hh_stage_draft` → `hh_stage_confirm` | change the stage of a response (invite, consider, refuse…) |
| `hh_message_batch_draft` → `hh_message_batch_confirm` | one message to up to 20 candidates under one confirmation |
| `hh_stage_batch_draft` → `hh_stage_batch_confirm` | one stage change for up to 20 responses, with one message to them or without |
| `hh_batch_check_draft` → `hh_batch_check_confirm` | you looked at a chat hh gave no clear answer about: "the message is there" or "it is not" |
| `hh_vacancy_check`, `hh_vacancy_publications` | check a vacancy text against hh's own requirements before it goes to hh, without the network; the publication types and packages left for a region and role |
| `hh_vacancy_save_draft` → `hh_vacancy_save_confirm` | save the vacancy as a draft in your hh account (candidates do not see it); **off unless `RECRUITER_HH_VACANCY_WRITES=1`** |
| `hh_vacancy_publish_draft` → `hh_vacancy_publish_confirm` | publish an hh draft (paid); **off unless `RECRUITER_HH_VACANCY_WRITES=1`** |
| `hh_vacancy_publish_check_draft` → `hh_vacancy_publish_check_confirm` | a publication hh gave no clear answer to turned out to be there: mark it published, so it is never published again |
| `recruiter_doctor`, `recruiter_setup_guide` | check the setup; walk you through registering an hh app |
| `recruiter_pair_prepare`, `recruiter_summary_prepare` → `recruiter_submit` | a task for your client's model: two resumes side by side, a candidate summary; neither scores |
| `recruiter_cv_prepare` → `recruiter_cv_submit`, `recruiter_cv_clean` | a client version of a resume (hh or a PDF/DOCX/TXT file) as PDF or DOCX in your brand |
| `recruiter_market` | the market for a role: similar vacancies on hh.ru and «Работа России» (with your Apify token also Avito Rabota, rabota.ru, LinkedIn, Indeed), pay ranges computed by the program, who hires most |
| `recruiter_verify_companies` | the employers of a resume in the Russian company register (DaData, your key): a reference, not a verdict |
| `recruiter_reference_consent`, `recruiter_reference_request`, `recruiter_reference_note`, `recruiter_references`, `recruiter_reference_delete` | references from people the candidate agreed to have asked: the consent recorded first, the letter sent by you |
| `sj_vacancies`, `sj_responses`, `sj_resume` | SuperJob, **experimental and read-only**: built from SuperJob's API docs, not checked on a live account ([docs/setup/superjob.md](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/superjob.md)). **SuperJob's employer API is paid** (SuperJob's own docs; the price is in its price list, ask SuperJob): without paid access these tools cannot read your vacancies and responses |

The table lists the MCP tools. The Hermes plugin has the same hh, market, company-check and reference tools and
`recruiter_cv_clean`; there the comparison and the summary run on Hermes's model as `recruiter_compare` and
`recruiter_summary`, and client versions as `recruiter_client_cv`. SuperJob is MCP-only. The full list is in [plugin.yaml](https://github.com/itpartypattaya/hermes-recruiter/blob/main/plugin.yaml).

**Other boards (optional).** `recruiter_market` can add Avito Rabota, rabota.ru, LinkedIn and Indeed with your
`APIFY_TOKEN`. It sets a dollar cap per run based on its estimate and `RECRUITER_APIFY_MAX_USD` (default ceiling
$0.25). [Apify Free](https://apify.com/pricing) includes $5 monthly credit with no card and pauses access when the credit runs out. Based on the documented
prices and a batch of 50 Avito listings, that is roughly 14,000 Avito listings per month, or 1,600 on rabota.ru.
The updated Avito collector returned 20 vacancies in a live search. See [Apify setup, costs and test results](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/apify.md).

The repository also ships agent skills for MCP clients (setup, client CV, market, vacancy, company check and a
TenHunter assistant that makes no network calls): `hermes-recruiter skills install` copies them into
`~/.agents/skills`, where Codex, Kimi Code and Codewhale look for them.

## How candidates are compared and summarised

There is no score. Two resumes side by side get no winner either: the comparison only lays out the evidence, theme
by theme. In a candidate summary every fact names one place of the resume, and a company, a period or a number that
this place does not contain is dropped. The model gets the resume without hh's fields for the name, contacts, photo,
birth date and age, sex, citizenship and recommenders, and with phones, e-mails and links cut out of what the candidate
wrote in free text (job descriptions, «О себе»); a name or an age written there may stay. The prompts ask the model to leave age, sex, photo,
marital status, citizenship, nationality, race and religion out; the program does not check what it writes on these
topics. An answer that breaks the format is refused
with the reasons: over MCP the client's model fixes it and submits again; in Hermes the plugin asks once more.

## What the model sees of a candidate

The model gets what a recruiter selects by; the person's own data you look at on hh.ru yourself.

- **A resume (`hh_resume`).** The name, birth date, position, city, conditions, pay, the permission to work (a country, often the same as the
  citizenship), jobs, education, skills, languages, «О себе», the resume
  id and its hh.ru link. Not the contacts, sex, citizenship, photo, recommenders, certificates,
  portfolio or links. The program passes on a list of allowed fields, so a field hh adds later stays out.
- **Free text.** Phones, e-mails, messenger names with a handle and links the candidate typed into the text are replaced
  with «[контакт удалён]», in the list of responses too. This is pattern matching, and it misses some: a number written
  in words or without a city code, «name (собака) mail», a nickname without a messenger's name, or after it without a
  colon where it may be a product or a word of the trade («Telegram IvanPetrov» reads like «Telegram Premium»), a site
  without `www` or `https`, an address without the word «Адрес». **A name in free text cannot be removed reliably** — the candidate's («ИП Иванов»), or a
  recommender's — and neither can an age the candidate wrote themselves.
- **The list of responses** (`hh_responses`, `hh_response`) give the name and the age: you recognise the candidate
  by the name, and the age is for sorting. The drafts of messages and stage changes name the person too, so you see whom
  you approve.
- **Comparison, summary, client versions.** The model gets the resume without the name and the birth date too.
- **Files.** A client version at L1 and the L0 cleanup hold the name and the age, for you. The tool returns only the
  path, but an agent that can read files on your computer can open them. A blind version (L2, L3) is refused when its
  text holds the name, the age or the birth date; the refusal does not repeat it, but a model that guesses can
  still learn from it that a guess was right.
- **SuperJob** (`sj_resume`) still gives the whole resume but its contacts and photo: the name, the birth date and the
  age included.
- **The whole hh resume and its PDF.** Set `RECRUITER_HH_FULL_RESUME=1` in the settings and restart the client:
  `hh_resume` then gives every field of hh's answer but the photo, the owner's record and hh's service links. No tool
  has a parameter for it, so the model cannot switch it on by a call. An agent with a terminal on your computer could
  still edit the settings file or read what is on the disk: the setting limits the tools, not such an agent.

This is not anonymisation under Russian law 152-FZ, and it does not lift the restrictions of the hh.ru terms (4.6): the
resume still goes to your model's provider, and a person can be recognised by the jobs and the education alone.

## In Hermes

- **Sign-in.** Run `hermes auth add hermes-recruiter:hh --timeout 600` in your own terminal (the default wait is
  3 minutes); Hermes keeps the sign-in in the profile and refreshes it. hh refuses any redirect address but the
  one in your app's settings, and Hermes sends `http://127.0.0.1:18765/callback`, so register exactly that address
  (dev.hh.ru accepts it: an app with it was approved on 12.12.2026). Do not press Ctrl+C in that terminal to copy
  the link: it cancels the sign-in. With Hermes on a server, open the link in your browser, sign in, and paste the
  whole address from the browser's address bar (with `?code=…&state=…`) into the same terminal. An SSH tunnel
  (`ssh -L 18765:127.0.0.1:18765`) works too, but a browser that reloads a tab from an earlier attempt sends a stale
  `state`, and Hermes aborts with `callback state mismatch`.
- **The Hermes version.** hh refuses to refresh a token before it expires, and Hermes up to 0.23.6 refreshes two
  minutes early and then drops the sign-in. The plugin asks Hermes to refresh at expiry (`refresh_margin_seconds: 0`
  in [plugin.yaml](https://github.com/itpartypattaya/hermes-recruiter/blob/main/plugin.yaml)), which Hermes honours only after
  [NousResearch/hermes-agent#164074](https://github.com/NousResearch/hermes-agent/pull/164074), not merged yet.
  Until then the sign-in is lost if the agent calls hh in the last two minutes of the token's two-week life: sign in
  again. `recruiter_doctor` warns about it.
- **Who may use the tools.** On this machine (CLI, TUI, Desktop, editor) — yes by default. In Telegram and other
  messengers — only the people in `allowed_user_ids`, and by default only in a direct chat with the bot, plus the
  group chats or forum topics listed in `allowed_chats` (`"<platform>:<chat id>"` or `"<platform>:<chat id>/<thread
  id>"`) — reads only there. `dm_only: false` opens every group instead. Writes are
  approved only in a direct chat or on this machine: in a group, anyone allowed to `/approve` could press the
  button. Of the messengers, writes are approved in Telegram, Discord and Slack; in others the plugin does not ask.
  Scheduled jobs, kanban workers and `hermes -z` get none of the tools that read candidates or write (only the static
  setup guide).
- **Files sent to the chat.** The resume-file tools read the documents Hermes's gateway saved for this profile —
  by default from any chat of the profile, not only the current one — so anyone allowed to use the tools can
  process a file someone sent in another chat of the same profile if they know its path. To keep resumes to one
  chat or topic, set `attachments_chat` in the plugin's settings, in the same form as an `allowed_chats` entry:
  elsewhere, local sessions included, the tools then read only the plugin's inbox and `RECRUITER_CV_DIRS`.
- **The model.** Comparisons, summaries and client versions use the plugin's auxiliary task `recruiter_assess`: the
  profile's main model until you pick another one in `hermes model`.
- **Long previews** (batches, a vacancy draft) are posted as a message of their own, which needs a chat of the
  messaging gateway on Hermes 0.23.6 or later. In Hermes on the computer, use the MCP server or the hh account for
  those.

## Client versions of a resume

The model writes the wording; the program writes the facts and checks the rest. From an hh resume the header,
every position, period and company and the education come from hh; the model never sees the name, age, contacts or
salary. Every number of a bullet point must be in the text of that same place of work, with the same unit. Levels:
**L1** — no contacts, links or salary; **L2** — blind, «Кандидат A», no name or age; **L3** — also no employer
names, each described by words of that job's own text; **L0** only removes the contacts (and, from hh, the photo),
without a model and without a brand. A file (PDF with text, DOCX, TXT) is read only from the `inbox` folder, from
documents sent to the Hermes chat, and from the folders you list in `RECRUITER_CV_DIRS`; for a file, L2 and L3 need
you to list what to hide. The finished PDF or DOCX is released only after the text that can be extracted from it —
pages, footer, properties — passed the contact scan and the fact checks; pictures in it are not read. Your brand:
`brand/brand.json` in the data folder (name, footer, colours, logo, the contacts printed in the header), see
[docs/brand-demo](https://github.com/itpartypattaya/hermes-recruiter/tree/main/docs/brand-demo); house rules for the wording: `house-rules.md` next to it. This hides data; it
is not anonymisation under Russian law 152-FZ.

## Publishing a vacancy

The model writes the text from your brief and checks it with `hh_vacancy_check`, without the network. With
`RECRUITER_HH_VACANCY_WRITES=1` it can save it as a draft in your hh account and then publish that draft. Publishing
is paid, so its preview shows what hh says now: the publication type, how many publications of that type are left,
how many hh will spend (when hh reports it), the duplicates hh found and who the vacancy will belong to. hh's API has
no prices, so none are shown. After your approval the draft, the quota and the duplicates are read again; if anything
changed, nothing is published and you are asked for a new draft. If hh gives no clear answer, the vacancy may be
published already: nothing is published again from that draft until you check the hh account. Then either mark it
published (`hh_vacancy_publish_check_draft`) or retry with a new draft made with `retry_unknown` (not sooner than two minutes
after the unclear attempt), whose preview warns you first.

## Network calls

The plugin talks only to the services below, and only when a tool that needs them runs. It has no telemetry, no
usage reports and no update checks.

| Service | When | What goes there | Shell |
|---|---|---|---|
| `api.hh.ru` | every tool that works with hh data: reading and writing, comparisons, summaries and client versions of hh resumes, the company check by resume id, `recruiter_market`, `recruiter_doctor`; the CLI's `watch` | your requests to hh. In Hermes they go through Hermes, which attaches your sign-in | both |
| `hh.ru` sign-in page, `api.hh.ru` token endpoint | sign-in and token refresh | your app's id to the sign-in page; the app secret with the sign-in code, later with the refresh token, to the token endpoint. In Hermes, Hermes does all of this itself | both |
| `opendata.trudvsem.ru` («Работа России» open data) | `recruiter_market` | the search text and the region; no key | both |
| `api.apify.com` (only with your `APIFY_TOKEN`) | `recruiter_market` for Avito Rabota, rabota.ru, LinkedIn, Indeed; hh.ru only when requested explicitly and the direct hh search failed due to missing sign-in | the search text, the region and the board, with your token; each run capped in dollars | both |
| `suggestions.dadata.ru` | `recruiter_verify_companies`, only with `RECRUITER_DADATA_KEY` set | employer names or tax ids (INN, OGRN) from the resume, with your key. Lines that look like a person's name are left out by a heuristic, which can miss; a tax id is sent as given | both |
| the model | comparisons, summaries, client versions | the resume without hh's name, contact, photo, age, sex and citizenship fields (free text goes without contacts), the vacancy text for a client version, your house rules. Hermes: through Hermes's own model call. MCP: the server calls no model, your client's model does the work | both |
| the chat you work in, through Hermes's gateway | a batch, or a vacancy draft to save | the whole preview (recipients and text, or the description), posted before you approve | Hermes |
| `api.telegram.org` | only if you set up the confirmation bot | the preview of an action to your own chat; your presses are read back. The message stays in the chat afterwards, edited to show the outcome | MCP |
| `api.superjob.ru`, `www.superjob.ru` sign-in | `sj_*` tools and `hermes-recruiter auth superjob` | your requests and sign-in. SuperJob's API takes the app secret and the refresh token as query parameters of a GET when the token is refreshed | MCP |

`egrul.nalog.ru` appears in the register check only as a link for you to open; the plugin does not call it.

## What is stored, where and for how long

Everything lives in one data folder: `plugin-data/hermes-recruiter` in Hermes's home for the plugin (it follows the
active profile), `~/.recruiter` (`RECRUITER_HOME`) for the MCP server and the CLI. A folder the plugin creates gets
mode 0700 on Linux and macOS, and token files 600; on Windows the permissions of your user profile apply. There is no
candidate database to search, but the SQLite file does hold rows that name candidates — see the table. Deletion is
lazy: old rows and files go the next time the plugin works with that table or folder, not on a timer.

| What | Where | How long |
|---|---|---|
| Settings and app secrets | Hermes: the profile's `.env`, read through Hermes. MCP: `~/.recruiter/.env` or the `env` block of the client config | until you remove them |
| hh sign-in | Hermes: Hermes's own credential store; the plugin never reads it. MCP: `hh_tokens.json`, written atomically and rotated under a lock (`hh_tokens.json.lock` stays; a process killed mid-write may leave a `.tmp` copy) | as hh sets it (the access token lives about two weeks) |
| SuperJob sign-in | MCP: `sj_tokens.json` and its lock | as SuperJob sets it |
| The token watch state | MCP: `cache/hh-token-watch-state.json` | updated by each `watch` |
| Drafts, approved or not: the text, the recipient, the preview (it names the candidate), the outcome | `state.sqlite` (with its `-wal`/`-shm` files) | a draft with a known outcome is deleted after 30 days; one whose outcome is unknown, or that is stuck mid-confirmation, is kept until checked. Do not delete the file to clean up: it also holds the journals that stop a second send or publication |
| The batch journal | `state.sqlite` | 180 days after a row last changed |
| Vacancy publications | `state.sqlite` | a refused one 180 days; a published or unclear one is kept, as it blocks a second publication |
| Comparison and summary tasks (a digest of the resume, not its text); client-version tasks (the file path and the lines you asked to hide) | `state.sqlite` | kept |
| References: the consent you recorded and the referee's answer | `state.sqlite` | 180 days from the consent, or earlier with `recruiter_reference_delete` |
| Downloaded resume PDFs (only with `RECRUITER_HH_FULL_RESUME=1`) | `cache/resumes` | older than 30 days: deleted at the next call of `hh_resume` or `hh_resume_pdf` |
| Client versions you made | `files` | older than 30 days: deleted when the next file is made |
| Your brand, house rules, resume inbox | `brand/`, `house-rules.md`, `inbox/` | yours |
| The Telegram bot lock | `~/.recruiter/locks` (MCP) | an empty file per bot, left in place |

Outside its folder the plugin reads only what you point it to: documents Hermes's gateway saved for the profile
(`HERMES_HOME/cache/documents`, from any chat of the profile or only the one in `attachments_chat`) and the folders in `RECRUITER_CV_DIRS`. It runs no shell
commands and no background processes; the MCP server is a process your client starts and stops.

## Privacy and the hh.ru terms

Resumes are personal data, and stay so without the name and contacts. Reading them through an AI model passes them to
the model's provider. The hh.ru terms
(4.3, 4.6, 4.9) limit building your own database, passing data to third parties and taking actions without the
user's knowledge. This tool takes no visible action without your approval, builds no candidate database and keeps
resumes only in a short cache; the legal decision stays with you. Hiding data in client versions is not
anonymisation under Russian law 152-FZ. This is not legal advice.

**What the Hermes catalog says.** When the plugin was accepted into the Hermes plugin catalog (8 December 2026),
the Nous Research maintainer added this disclosure to [its entry](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/hermes-recruiter.yaml):

> Disclosure — resumes, responses and other candidate personal data from hh.ru are sent to your model provider (the chat model and the plugin's auxiliary task `recruiter_assess`) and stored in the profile's plugin-data/hermes-recruiter folder; messages to candidates, stage changes and vacancy saves are made on your hh employer account, and vacancy publication spends paid hh publications, each only after you approve that call in Hermes; with your APIFY_TOKEN the market tool runs paid Apify scrapers billed to your Apify account.


## Setup guides

The detailed guides are in Russian.

| Need | Guide |
|---|---|
| Connect the MCP server to an hh.ru employer account | [hh.ru](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hh.md) |
| Configure the plugin, sign-in and access in Hermes | [Hermes Agent](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/hermes.md) |
| Confirm MCP writes in a private Telegram chat | [Telegram confirmation](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/telegram-confirm.md) |
| Add public vacancy sources and control their costs | [Apify](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/apify.md) |
| Read SuperJob vacancies and applications over MCP | [SuperJob](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/setup/superjob.md) |
| Customize the PDF/DOCX brand | [Brand example](https://github.com/itpartypattaya/hermes-recruiter/blob/main/docs/brand-demo/README.md) |

See the [changelog](https://github.com/itpartypattaya/hermes-recruiter/blob/main/CHANGELOG.md), [roadmap](https://github.com/itpartypattaya/hermes-recruiter/blob/main/ROADMAP.md) and [GitHub issues](https://github.com/itpartypattaya/hermes-recruiter/issues).
When reporting a problem, include the shell, client version and the error with secrets and candidate data removed.

### Optional settings

Put settings needed by the MCP server in `~/.recruiter/.env` and settings needed by the plugin in the Hermes
profile’s `.env`. For MCP, values passed in the client’s `env` block override the same keys in the local file.

| Enable or configure | Settings |
|---|---|
| Confirm writes via your MCP client or your Telegram bot | `RECRUITER_MCP_CONFIRM_CLIENTS` or `RECRUITER_TELEGRAM_BOT_TOKEN` and `RECRUITER_TELEGRAM_CHAT_ID` |
| Save and publish vacancies on hh.ru, with individual approval | Set `RECRUITER_HH_VACANCY_WRITES` to `1` |
| Give the model the whole hh resume, with the contacts, and the PDF | Set `RECRUITER_HH_FULL_RESUME` to `1` |
| Add folders the resume-file tools can read | `RECRUITER_CV_DIRS` |
| Check companies in DaData | `RECRUITER_DADATA_KEY` |
| Add vacancy sources through Apify | `APIFY_TOKEN` and optionally `RECRUITER_APIFY_MAX_USD` |
| Connect SuperJob over MCP | `RECRUITER_SJ_CLIENT_ID`, `RECRUITER_SJ_CLIENT_SECRET` and `RECRUITER_SJ_REDIRECT_URI` |

## Compatibility

| | Tested |
|---|---|
| Python | 3.11, 3.13 (CI: Linux and Windows) |
| Hermes Agent | 0.23.6 (`requires_hermes: ">=0.23.6"`); see "In Hermes" for the sign-in caveat |
| MCP Python SDK | 2.1 or newer, below 3 (elicitation over protocol 2025-11-25 and the input-required flow of 2026-07-28) |
| MCP clients | stdio clients; writing needs form elicitation enabled per client, or the Telegram bot |

## Licenses and credits

The code is MIT-licensed ([LICENSE](https://github.com/itpartypattaya/hermes-recruiter/blob/main/LICENSE)). Parts of the core — the contact scan, the quote grounding, the
comparison schema and the resume renderer — were ported from the author's own earlier projects and are released
here under the same license.

The PDF renderer bundles **DejaVu Sans** (`recruiter/cv/fonts`): Bitstream Vera fonts with DejaVu's changes in the
public domain, under the Bitstream Vera license, which allows using and redistributing the fonts with software
(not selling them on their own). The full text is in
[recruiter/cv/fonts/LICENSE](https://github.com/itpartypattaya/hermes-recruiter/blob/main/recruiter/cv/fonts/LICENSE).

The dependencies are installed, not bundled: aiohttp (Apache-2.0), the MCP Python SDK (MIT), pypdf (BSD-3-Clause),
reportlab (BSD).

Made by Anton Vaskov ([t.me/passone](https://t.me/passone)).

## Development

```
uv run python -m unittest discover -s tests -t .
```

Tests make no requests outside the machine (two of them run a local HTTP server): hh is a fake that follows the hh
OpenAPI specification, with synthetic fixtures. Hermes is a fake too, built from the parts of its plugin API the shell
uses.
