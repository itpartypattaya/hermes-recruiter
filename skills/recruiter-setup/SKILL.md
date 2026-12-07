---
name: recruiter-setup
description: Walk a recruiter through connecting hh.ru to hermes-recruiter (MCP server or Hermes plugin) — registering their own hh.ru app, writing the settings, signing in and getting `doctor: OK`. Use when the user wants to set up or reconnect hh.ru, when hh tools fail with a sign-in or settings error, or when they ask how to start with hermes-recruiter.
---

# Connecting hh.ru to hermes-recruiter

The user is usually a recruiter, not a developer. Speak their language (the guide is in Russian; hh.ru is a
Russian job board), one step at a time, and wait for them to finish a step before the next one.

## Steps

1. Call `recruiter_doctor`. Its lines say what is already done; start from the first ❌.
2. Call `recruiter_setup_guide` — it returns the guide for the active shell (MCP or Hermes). Follow it from the
   matching step. Do not invent hh.ru screens or field names that are not in the guide; if the user sees something
   else, ask them what is on the screen.
3. Registering the app (step 1 of the guide): help the user write an honest description — an AI assistant
   prepares drafts, a person confirms every message and stage change. Tell them hh reviews it for up to 15
   working days.
4. Settings and sign-in: follow `recruiter_setup_guide` for the active shell.
   - **MCP server:** the user writes `HH_CLIENT_SECRET` into `.env` **themselves** (never paste secrets into chat);
     sign in via `uvx hermes-recruiter auth url` and `uvx hermes-recruiter auth exchange <code>`.
   - **Hermes plugin:** configure through Hermes (`hermes auth add hermes-recruiter:hh` and plugin settings as
     described in `recruiter_setup_guide`); Hermes manages tokens itself and ignores `~/.recruiter/tokens.json`.
5. Call `recruiter_doctor` again. Reading works when the last line is `doctor: OK`.
6. Writing:
   - **MCP server:** the user enables this client in `RECRUITER_MCP_CONFIRM_CLIENTS` after checking that it shows
     the server's confirmation form, or confirms via their own Telegram bot (`docs/setup/telegram-confirm.md`, bot
     token written into `.env` **themselves**). Never tell the user it is safe to enable an unchecked client.
   - **Hermes plugin:** confirmation goes through Hermes's own approval panel (and chat previews for batches and
     vacancy drafts); `RECRUITER_MCP_CONFIRM_CLIENTS` does not apply.
7. On MCP, offer the weekly access watch (step 6 of the guide).

## Rules

- Never print, store or repeat tokens or the app secret.
- If `doctor` says the access token expired, that is fine: it refreshes itself on the first request.
- If hh refused the app, help rewrite the description; do not suggest using someone else's app.
