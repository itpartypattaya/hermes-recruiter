---
name: recruiter-setup
description: Walk a recruiter through connecting hh.ru to the hermes-recruiter MCP server — registering their own hh.ru app, writing the settings, signing in and getting `doctor: OK`. Use when the user wants to set up or reconnect hh.ru, when hh tools fail with a sign-in or settings error, or when they ask how to start with hermes-recruiter.
---

# Connecting hh.ru to hermes-recruiter

The user is usually a recruiter, not a developer. Speak their language (the guide is in Russian; hh.ru is a
Russian job board), one step at a time, and wait for them to finish a step before the next one.

## Steps

1. Call `recruiter_doctor`. Its lines say what is already done; start from the first ❌.
2. Call `recruiter_setup_guide` and follow it from the matching step. Do not invent hh.ru screens or field
   names that are not in the guide; if the user sees something else, ask them what is on the screen.
3. Registering the app (step 1 of the guide): help the user write an honest description — an AI assistant
   prepares drafts, a person confirms every message and stage change. Tell them hh reviews it for up to 15
   working days.
4. Settings (step 2): the user writes `HH_CLIENT_SECRET` into the `.env` file **themselves**. Never ask them to
   paste the secret into the chat. You may create the file with empty values for them to fill in.
5. Sign-in (step 3): if you have a shell, run `uvx hermes-recruiter auth url`, give the user the link, ask for
   the `code` from the address bar after sign-in and run `uvx hermes-recruiter auth exchange <code>` right away
   (the code is one-time and short-lived). Without a shell, tell the user the commands to run.
6. Call `recruiter_doctor` again. Reading works when the last line is `doctor: OK`.
7. Writing (step 5 of the guide): to message candidates or change stages through you, the user enables this
   client in `RECRUITER_MCP_CONFIRM_CLIENTS` after checking that it shows the server's confirmation form to
   them. You cannot approve that form yourself, and you must not tell the user it is safe to enable a client
   they have not checked. A client without such a form can confirm through the user's own Telegram bot
   (`docs/setup/telegram-confirm.md`): the user writes the bot token into `.env` **themselves**, never into the chat.
8. Offer the weekly access watch (step 6 of the guide).

## Rules

- Never print, store or repeat tokens or the app secret.
- If `doctor` says the access token expired, that is fine: it refreshes itself on the first request.
- If hh refused the app, help rewrite the description; do not suggest using someone else's app.
