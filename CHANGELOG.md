# Changelog

## Unreleased

### Candidate assessment core (not wired to the MCP server or Hermes yet)

- Criteria cards per vacancy: knock-out, required, preferred and red-flag criteria with relative weights, free
  instructions, role templates (sales manager, head of sales, logistics); every save is a new version; a model may
  draft a card from the vacancy text, the user edits it. Age, gender, photo and appearance, marital status and
  children, nationality, race and religion are refused as criteria.
- Fit to the card: the model gives a status, an explanation and verbatim quotes per criterion; the code checks
  that the answer is for this task (card version, resume snapshot, the exact set of criteria), looks every quote
  up in the resume and computes the score, the coverage and the knock-outs itself. A criterion claimed without a
  quote found goes to a human; under half of the weight covered there is no score.
- Candidate against candidate: a neutral side-by-side table of two resumes; any number, a winner field or
  wording that names a winner is refused.
- Candidate summary: every fact names one job or section of the resume, and its company, period, quotes and
  numbers must all be found there; a fact glued from two jobs is removed.
- Quote grounding (`recruiter.core.grounding`) tolerant to formatting, never to invented words or cut numbers.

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
- Access: `allowed_user_ids` (`"<platform>:<id>"`) and `dm_only` in messaging platforms, `allow_local_sessions`
  for CLI, TUI, Desktop and ACP; never in cron, kanban or one-shot runs.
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
