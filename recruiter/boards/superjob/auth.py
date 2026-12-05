"""Signing in to SuperJob as an employer (experimental; OAuth code flow), without tokens on screen.

    hermes-recruiter auth superjob url
        → the SuperJob sign-in link. Open it where you are signed in to SuperJob as the employer; SuperJob sends the
          browser to your app's redirect URI with ?code=… — only the code from the address bar is needed.
    hermes-recruiter auth superjob exchange <code>
        → swap the code for tokens, check user/current/ and write sj_tokens.json (0600) in RECRUITER_HOME; a job
          seeker's sign-in is refused and not kept (the API's reads are the employer's).
    hermes-recruiter auth superjob check
        → is the sign-in alive and an employer's (renews the access token when it is about to expire).
"""
from __future__ import annotations

import asyncio
import sys

from recruiter.boards.superjob.client import SJAuthError, SJClient, SJConfig, SJError, SJNotEmployer, employer
from recruiter.core.home import ensure_dir

LIVE_CHECK = "Экспериментально: вход SuperJob ещё не проверен на живом аккаунте — напишите, если что-то пошло не так."
NOT_EMPLOYER = ("Вошли не как работодатель: {who}. Нужен аккаунт работодателя: выйдите на superjob.ru из аккаунта "
                "соискателя, войдите работодателем и повторите `hermes-recruiter auth superjob url`")


def describe(me: dict) -> str:
    """An employer has firstname/lastname (its `name` is the company's); a job seeker has `name` only."""
    who = " ".join(str(me.get(k)) for k in ("lastname", "firstname") if me.get(k)) or me.get("name") or "?"
    return f"{who} (id {me.get('id', '—')})"


async def _exchange(cfg: SJConfig, code: str) -> str:
    try:
        async with SJClient(cfg) as sj:
            me = await sj.exchange(code)
    except SJNotEmployer as exc:                       # its tokens are not saved; an earlier sign-in stays
        raise SJAuthError(NOT_EMPLOYER.format(who=describe(exc.me)) + "; этот вход не сохранён") from None
    if employer(me) is None:
        return (f"⚠️ Подключено, но SuperJob не сообщил, работодатель ли это (нет поля hr): {describe(me)}. "
                f"Проверьте, видны ли вакансии (`sj_vacancies`). {LIVE_CHECK}")
    return f"✅ Подключено: {describe(me)}. Записано в {cfg.tokens_file}. {LIVE_CHECK}"


async def _check(cfg: SJConfig) -> str:
    async with SJClient(cfg) as sj:
        me = await sj.me()
    if employer(me) is False:
        raise SJAuthError(NOT_EMPLOYER.format(who=describe(me)))
    return f"✅ SuperJob: {describe(me)}"


def main(argv: list[str]) -> int:
    cfg = SJConfig.load()
    if not cfg.configured:
        print("❌ Нет настроек SuperJob: RECRUITER_SJ_CLIENT_ID, RECRUITER_SJ_CLIENT_SECRET, RECRUITER_SJ_REDIRECT_URI "
              "в RECRUITER_HOME/.env — см. docs/setup/superjob.md", file=sys.stderr)
        return 1
    step = argv[0] if argv else ""
    try:
        if step == "url":
            from recruiter.boards.superjob.client import authorize_url
            print(authorize_url(cfg))
            return 0
        if step == "exchange" and len(argv) == 2:
            ensure_dir(cfg.home)
            print(asyncio.run(_exchange(cfg, argv[1].strip())))
            return 0
        if step == "check":
            print(asyncio.run(_check(cfg)))
            return 0
    except SJError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2
