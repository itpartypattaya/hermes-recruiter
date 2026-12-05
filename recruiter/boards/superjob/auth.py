"""Signing in to SuperJob as an employer (experimental; OAuth code flow), without tokens on screen.

    hermes-recruiter auth superjob url
        → the SuperJob sign-in link. Open it where you are signed in to SuperJob as the employer; SuperJob sends the
          browser to your app's redirect URI with ?code=… — only the code from the address bar is needed.
    hermes-recruiter auth superjob exchange <code>
        → swap the code for tokens, check user/current/ and write sj_tokens.json (0600) in RECRUITER_HOME.
    hermes-recruiter auth superjob check
        → is the sign-in alive (renews the access token when it is about to expire).
"""
from __future__ import annotations

import asyncio
import sys

from recruiter.boards.superjob.client import SJClient, SJConfig, SJError
from recruiter.core.home import ensure_dir

LIVE_CHECK = "Экспериментально: вход SuperJob ещё не проверен на живом аккаунте — напишите, если что-то пошло не так."


def describe(me: dict) -> str:
    who = " ".join(str(me.get(k)) for k in ("lastname", "firstname") if me.get(k)) or "?"
    return f"{who} (id {me.get('id', '—')})"


async def _exchange(cfg: SJConfig, code: str) -> str:
    async with SJClient(cfg) as sj:
        await sj.exchange(code)
        me = await sj.me()
    if me.get("is_hr") is False:                       # 1C reads «is_hr»; absent means unknown, not «no»
        return f"⚠️ Вошли не как работодатель: {describe(me)}. {LIVE_CHECK}"
    return f"✅ Подключено: {describe(me)}. Записано в {cfg.tokens_file}. {LIVE_CHECK}"


async def _check(cfg: SJConfig) -> str:
    async with SJClient(cfg) as sj:
        return f"✅ SuperJob: {describe(await sj.me())}"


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
