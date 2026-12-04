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
