# Changelog

## Unreleased

### Scoring responses, the matrix and the shortlist

- A fit made for an hh response (`negotiation_id`) takes the resume and the vacancy from the response, never from
  ids the model passes, and its score is kept locally under the employer account and the card version (SQLite
  schema 4): the statuses of the criteria, the model's explanations, verdict and interview questions, without
  quotes from the resume; the name, response date, experience and age as hh shows them, for sorting. Rows older
  than 180 days are deleted.
- «Not yet scored» means no score under the card's latest version: a second pass asks the model nothing again;
  after the card changes every response waits again. The whole hh list is read, page by page; a response listed
  on two pages counts once.
- A response whose resume hh no longer gives (403/404), or that the model twice failed to answer, is kept as
  failed and skipped until a retry is asked. An hh limit (429) stops a pass without marking anyone.
- MCP: `recruiter_score_queue`; `recruiter_fit_prepare` takes `negotiation_id`; `recruiter_submit` keeps the
  score (now a local write: `readOnlyHint` false). Hermes: `recruiter_score_responses` (3 per call by default, up
  to 5; no new candidate after 15 minutes, as the gateway ends a turn after 30 minutes without activity);
  `recruiter_fit` takes `negotiation_id`.
- Both: `recruiter_matrix` (candidates × criteria of one card version; by score with the unscored after and
  knock-outs last, by response date, experience or age; age shown only when sorting by it; failed responses and
  those scored only under an older card listed apart) and `recruiter_shortlist` (Markdown: the chosen responses
  or the top by score without knock-outs; criteria with explanations, verdict, interview questions; no contacts,
  no age). A branded PDF/DOCX comes with the resume renderer of v0.2.

### Candidate assessment in the MCP server and the Hermes plugin

- MCP: `recruiter_card` and `recruiter_card_save` (the card as you set it, whole or by edits, every change a
  version); `recruiter_card_prepare`, `recruiter_fit_prepare`, `recruiter_pair_prepare`,
  `recruiter_summary_prepare` give the client's model a task, and one `recruiter_submit` checks the answer. The
  task is kept under the hh employer account without any resume text, so `recruiter_submit` reads the resume and
  the vacancy from hh again: a task of another account is unknown, a resume changed on hh makes the task stale.
  A refusal says what to fix and to submit again.
- Hermes: `recruiter_card`, `recruiter_card_save`, `recruiter_card_draft`, `recruiter_fit`, `recruiter_compare`,
  `recruiter_summary`. The model is the plugin's own auxiliary task `recruiter_assess` (`ctx.llm`; the profile's
  main model until the person picks another one; 240 s per answer); an answer refused for its content goes back
  once with the reasons, then the tool reports them. The provider's error text is not passed on.
- A vacancy of hh (`GET /vacancies/{id}`) is the source of a card draft: its HTML description as plain lines;
  the contacts, the address and the age restriction of the vacancy are left out.

### Candidate assessment core

- Criteria cards per vacancy: knock-out, required, preferred and red-flag criteria with relative weights, free
  instructions, role templates (sales manager, head of sales, logistics); every save is a new version; a model may
  draft a card from the vacancy text, the user edits it. A knock-out names its professional basis (location, work
  permit, licence, experience, education, language, schedule, salary); one without it ("other") is never applied
  by the code alone.
- Age (also as a range: "до 35 лет", "от 25 до 40"), gender, photo and appearance, marital status and children,
  citizenship, nationality, race and religion are refused everywhere by one check: in a card, in a model's draft of
  a card, in the themes of a comparison and in whatever the model writes back. The permission to work is a
  criterion.
- Fit to the card: the model gives a status, an explanation and verbatim quotes per criterion; the code checks
  that the answer is for this task (card version, resume id and snapshot, the exact set of criteria, before
  anything is clipped), looks every quote up in the resume and computes the score, the coverage and the
  knock-outs itself. A claim counts only when every quote is found, otherwise a human looks. "Not mentioned" is a
  status of its own, outside the coverage: with less than half of the weight mentioned there is no score and the
  candidate goes to a human. A knock-out fires only on explicit evidence: quotes found, in one place of the
  resume, speaking of the criterion.
- Candidate against candidate: a neutral side-by-side table of two resumes; any number, a winner field, wording
  that names a winner or a repeated theme is refused.
- Candidate summary: every fact names one job or section of the resume, and its company, period, quotes and
  numbers must all be found there; a fact glued from two jobs is removed; a risk needs a quote found; in a plain
  text resume a fact's company, period and figures must stand in one quote, otherwise it is shown as "to check".
  The match with a vacancy comes only from the fit result of the same resume and card version.
- Quote grounding (`recruiter.core.grounding`) tolerant to formatting, never to invented words or cut numbers
  (also "30" inside "0,30" or "000" of "120 000").

### Hermes plugin

- The recruiter tools as a Hermes plugin (`plugin.yaml` manifest v2 and `__init__.py` at the repo root, code in
  `recruiter.hermes`): the same reads and draft → confirm pairs as the MCP server.
- Sign-in to hh through Hermes only: the `oauth:` entry `hh` (`hermes auth add hermes-recruiter:hh`, redirect
  `http://127.0.0.1:18765/callback`, `refresh_margin_seconds: 0`), requests through `credentialed_provider_request`,
  settings through `agent.secret_scope.get_secret`. The plugin has no token file and never refreshes a token.
- Confirmation through Hermes's approval: the `pre_tool_call` hook sends `*_confirm` to the human-approval gate
  with a preview of the stored draft, a rule key unique to each call; `post_approval_response` records the
  answer; the tool acts only on that evidence, once. YOLO, approvals off, unattended runs and calls that skip
  the hook change nothing on hh.
- The evidence belongs to the call it was given for (`tool_call_id`, which Hermes hands to the approval hooks and
  binds for the handler); with no call id nothing is approved. One open approval question per chat: a second
  confirmation is refused until the first is answered, so `/approve all` cannot approve two writes at once.
- A confirmation goes to the person only when Hermes will show the whole preview where they answer: Telegram keeps
  500 UTF-16 units of HTML-escaped text, Discord 300, Slack 500, the local approval panel 10 rows; other platforms
  get no writes. A longer text is refused before anyone is asked, and its draft says so.
- Access: `allowed_user_ids` (`"<platform>:<id>"`) and `dm_only` in messaging platforms, `allow_local_sessions`
  for CLI, TUI, Desktop and ACP; never in cron, kanban or one-shot runs. Drafts and confirmations only in a
  direct chat (or locally), whatever `dm_only` says: in a group another member could answer the approval.
- `recruiter_doctor` warns when this Hermes has no `refresh_margin_seconds` (the hh sign-in may be dropped about
  every 14 days; NousResearch/hermes-agent#164074).
- Setup guide `docs/setup/hermes.md` (Russian); tests on a fake Hermes.

### Confirmation in Telegram (plan step v0.1.2)

- MCP clients without an enabled form elicitation can confirm writes through the owner's own Telegram bot
  (`RECRUITER_TELEGRAM_BOT_TOKEN`, `RECRUITER_TELEGRAM_CHAT_ID`; `docs/setup/telegram-confirm.md`). The server
  sends the preview with ✅/❌ to the owner's private chat and acts only on a press it fetched itself
  (`getUpdates`): from the owner, in that chat, on that message, carrying the one-time id of the confirmation and
  the start of the draft digest, first answer only, before the draft expires.
- Channel order: form elicitation of an enabled client → Telegram → read-only; a decline, cancel or timeout ends
  the attempt in the channel that was asked.
- One reader per bot: the bot is polled only while a confirmation waits, under an inter-process lock; while it is
  held, another confirmation that needs the bot is refused at once. A 409 from Telegram stops the attempt.
- `doctor` reports the Telegram setup; the preview text no longer carries the form's instruction (the form adds it).
- A press counts only while the message still shows the text and buttons it was sent with: whoever has the bot
  token can edit the bot's messages. The bot lock is one per OS user (`~/.recruiter/locks`), not per
  `RECRUITER_HOME`, so two data folders sharing a bot do not both read it.

### What the human approves is what is sent (review of the merged code)

- A draft's digest seals everything it is: the payload, the preview the human is shown (candidate, vacancy,
  stages), the session, the hh employer and manager, the time. `Gate.check` refuses a row that no longer matches
  its digest (`corrupt`) and returns the stored, checked draft; the preview and the write are built from it, the
  values of the call are only compared with it.
- A draft remembers the hh manager who made it (`/me`): another manager of the same employer gets `other_manager`,
  before the human is asked and again after the answer. State schema 3 (`drafts.manager`); drafts of schema 2 are
  refused, not sent.

## 0.1.0 — unreleased

First release: the core package, hh.ru and the MCP server.

- Read tools: active vacancies, response collections, responses, one response with its allowed actions,
  resume, resume PDF, dictionaries.
- Draft → confirm for a message to a candidate (hh chats, idempotency key derived from the draft; a 409 on a
  repeated key counts as sent) and for a change of stage (the action URL hh lists for the response; refused
  when the response moved since the draft, not repeated when it is already applied). Confirmations are refused
  when unknown, expired (10 minutes), from another session, used or different from the draft.
- In MCP the server asks the human through the client (form elicitation, both protocol revisions) and acts only
  on "accept" with the box ticked; writing is enabled per client (`RECRUITER_MCP_CONFIRM_CLIENTS`), otherwise
  the server is read-only.
- OAuth sign-in (`auth url|exchange|check`), refresh of an expired access token under an inter-process
  lock that a cancelled call cannot abandon half-way, retried atomic writes of the token file on Windows, no
  redirects for requests that carry the token, access watch (`watch`), `doctor`.
- MCP server over stdio (`hermes-recruiter mcp`): `readOnlyHint` on reads and drafts, `destructiveHint` on
  confirmations; refusals reach the model with hh's error codes.
- Vacancy drafts and publication on hh are off.
- Setup guide (`docs/setup/hh.md`, Russian) and the `recruiter-setup` agent skill (`skills install`).
