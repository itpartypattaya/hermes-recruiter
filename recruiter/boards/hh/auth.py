"""Signing in to hh.ru as an employer (OAuth authorization code), without curl and without tokens on screen.

    hermes-recruiter auth url
        → the hh sign-in link. Open it in a browser where you are signed in to hh as the employer.
          After sign-in hh sends the browser to the redirect URI of your app with ?code=… in the address;
          the page itself may not open — only the code from the address bar is needed.
    hermes-recruiter auth exchange <code>
        → swap the code for tokens, check /me (it must be an employer account; when HH_EMPLOYER_ID is
          set, exactly that employer) and write hh_tokens.json (0600) in RECRUITER_HOME.
          Running MCP servers pick the new file up by themselves.
    hermes-recruiter auth check
        → is the current access token alive (read-only, no rotation).

    --redirect-uri=<uri>  overrides HH_REDIRECT_URI for url and exchange.
"""
from __future__ import annotations

import sys

from recruiter.boards.hh import oauth
from recruiter.core.home import ensure_dir
from recruiter.core.locking import FileLock, LockTimeout

LOCK_TIMEOUT_S = 60     # another process may be in the middle of a refresh (its POST is capped at 30 s)


def describe(data: dict) -> str:
    emp = data.get("employer") or {}
    who = " ".join(x for x in (data.get("last_name"), data.get("first_name")) if x) or "?"
    return f"менеджер {who}, работодатель {emp.get('name', '?')} (id {emp.get('id', '—')})"


def cmd_url(cfg: oauth.HHConfig, redirect_uri: str | None) -> None:
    print(oauth.authorize_url(cfg, redirect_uri or ""))


def cmd_exchange(cfg: oauth.HHConfig, code: str, redirect_uri: str | None) -> None:
    form = {"grant_type": "authorization_code", "code": code}
    if redirect_uri or cfg.redirect_uri:
        form["redirect_uri"] = redirect_uri or cfg.redirect_uri
    status, data = oauth.post_token(cfg, form)
    if status != 200 or not data.get("access_token"):
        sys.exit(f"❌ hh не выдал токен ({status}): {oauth.why(data)}")

    ensure_dir(cfg.home)
    st, profile = oauth.get_me(cfg, data["access_token"])
    if st != 200:
        # the code is spent: put the unverified pair next to the working file, not over it,
        # so a one-off network failure does not cost one more sign-in
        side = cfg.tokens_file.with_name(cfg.tokens_file.name + ".unverified")
        oauth.save_tokens(side, data["access_token"], data.get("refresh_token", ""))
        sys.exit(f"⚠️ Токены получены, но /me не подтвердил аккаунт ({st} {oauth.why(profile)}). Пара лежит в {side}; "
                 f"если аккаунт верный — переименуйте этот файл в {cfg.tokens_file.name} и запустите "
                 "`hermes-recruiter auth check`.")
    emp_id = str((profile.get("employer") or {}).get("id") or "")
    if not emp_id:
        sys.exit(f"❌ Вход выполнен не аккаунтом работодателя: {describe(profile)}. Файл токенов не тронут.")
    if cfg.employer_id and emp_id != cfg.employer_id:
        sys.exit(f"❌ Вход выполнен не тем аккаунтом: {describe(profile)}; "
                 f"в настройках HH_EMPLOYER_ID={cfg.employer_id}. Файл токенов не тронут.")
    try:
        with FileLock(cfg.lock_file, timeout=LOCK_TIMEOUT_S):
            oauth.save_tokens(cfg.tokens_file, data["access_token"], data.get("refresh_token", ""))
    except (LockTimeout, OSError) as e:
        # the code is spent: keep the verified pair aside rather than lose it
        side = cfg.tokens_file.with_name(cfg.tokens_file.name + ".unverified")
        oauth.save_tokens(side, data["access_token"], data.get("refresh_token", ""))
        sys.exit(f"⚠️ Вход подтверждён ({describe(profile)}), но файл токенов занят или не записался "
                 f"({type(e).__name__}). Пара лежит в {side}: закройте другие клиенты, переименуйте её в "
                 f"{cfg.tokens_file.name} и запустите `hermes-recruiter auth check`.")
    days = int(data.get("expires_in", 0)) // 86400
    print(f"✅ Подключено: {describe(profile)}. Токен доступа живёт ~{days} дн., дальше он продлевается сам. "
          f"Записано в {cfg.tokens_file}.")


def cmd_check(cfg: oauth.HHConfig) -> None:
    pair = oauth.read_tokens(cfg.tokens_file)
    if pair is None:
        sys.exit(f"❌ Не прочитать {cfg.tokens_file}: вход ещё не выполнен (`hermes-recruiter auth url`).")
    st, data = oauth.get_me(cfg, pair[0])
    if st == 200:
        print(f"✅ Токен жив: {describe(data)}")
    else:
        sys.exit(f"❌ /me → {st}: {oauth.why(data)}")


def main(argv: list[str], cfg: oauth.HHConfig | None = None) -> int:
    args = [a for a in argv if not a.startswith("--redirect-uri=")]
    redirect = next((a.split("=", 1)[1] for a in argv if a.startswith("--redirect-uri=")), None)
    if not args or args[0] not in ("url", "exchange", "check") or (args[0] == "exchange" and len(args) != 2):
        sys.exit(__doc__)
    cfg = cfg or oauth.HHConfig.load()
    if cfg.missing():
        sys.exit(f"❌ В настройках нет {', '.join(cfg.missing())}: допишите их в {cfg.home / '.env'} "
                 "(как — в `hermes-recruiter setup-guide`).")
    if args[0] == "url":
        cmd_url(cfg, redirect)
    elif args[0] == "exchange":
        cmd_exchange(cfg, args[1].strip(), redirect)
    else:
        cmd_check(cfg)
    return 0
