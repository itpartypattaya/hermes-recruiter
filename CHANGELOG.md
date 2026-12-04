# Changelog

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
