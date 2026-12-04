# Changelog

## Unreleased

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
