"""hh.ru access watch: run it on a schedule (weekly is enough); an empty stdout means all is well.

The client refreshes tokens only when it is used. An unused refresh token dies after a few months, and the
user learns about it from a failed request. The watch:

  1. asks hh /me with the current access token — is access alive and is it the right employer;
  2. if the access token expired (`token-expired`), refreshes it like the client does, under the same
     inter-process lock, and saves the new pair (so the refresh token never sits idle for months);
  3. tells three troubles apart: access lost (🔴 with the steps to sign in again), wrong settings
     (🔴 about the settings) and "could not check" (⚠️ — network, 5xx, rate limit; state unchanged).
     While broken — 🔴 on every run; once fixed — ✅ once.

Tokens never reach the output. `--report` checks and prints without refreshing or writing anything.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from recruiter.boards.hh import oauth
from recruiter.core.home import ensure_dir
from recruiter.core.locking import FileLock

RETRY_S = 10   # pause before a retry after a network failure / 5xx / 429
RACE_S = 3     # pause before re-reading the file after a lost refresh (a writer that takes no lock)
MANUAL = "Проверить вручную: `hermes-recruiter watch --report`."

get_me = oauth.get_me


def refresh(cfg: oauth.HHConfig, refresh_token: str):
    return oauth.post_token(cfg, {"grant_type": "refresh_token", "refresh_token": refresh_token})


def repair_steps(cfg: oauth.HHConfig) -> str:
    text = ("Нужен новый вход работодателя: `hermes-recruiter auth url` → открыть ссылку в браузере, где вы вошли в hh "
            "как работодатель → после входа скопировать code из адресной строки → `hermes-recruiter auth exchange <код>`.")
    return f"{text} {cfg.repair_note}" if cfg.repair_note else text


def state_file(cfg: oauth.HHConfig) -> Path:
    return cfg.home / "cache" / "hh-token-watch-state.json"


def _flaky(status) -> bool:
    return status is None or status >= 500 or status == 429


def me(cfg: oauth.HHConfig, access: str):
    status, body = get_me(cfg, access)
    if _flaky(status):
        time.sleep(RETRY_S)
        status, body = get_me(cfg, access)
    return status, body


def _codes(body: dict) -> set:
    return {body.get("oauth_error"), body.get("error")} | {
        e.get("value") for e in (body.get("errors") or []) if isinstance(e, dict)}


def assess(cfg: oauth.HHConfig, status, body: dict) -> tuple[str, str]:
    """An /me answer without a refresh → (kind, text). Kind: ok / lost / unknown."""
    if status == 200:
        emp = body.get("employer") or {}
        emp_id = str(emp.get("id") or "")
        if not emp_id:
            return "lost", f"вход выполнен не аккаунтом работодателя — вакансии и отклики недоступны. {repair_steps(cfg)}"
        if cfg.employer_id and emp_id != cfg.employer_id:
            return "lost", (f"токен принадлежит не тому работодателю ({emp.get('name', '?')}, id {emp_id}; "
                            f"в настройках HH_EMPLOYER_ID={cfg.employer_id}). {repair_steps(cfg)}")
        return "ok", ""
    if status in (401, 403):
        return "lost", (f"hh не принимает токен ({status} {oauth.why(body)}) — вакансии, отклики и резюме "
                        f"не читаются. {repair_steps(cfg)}")
    return "unknown", f"не удалось проверить доступ к hh ({status or oauth.why(body)}). {MANUAL}"


def check(cfg: oauth.HHConfig, report: bool) -> tuple[str, str, str]:
    """(kind, text of the trouble, line for --report). Kind: ok / lost / config / unknown."""
    if cfg.missing():
        return "config", (f"в настройках нет {', '.join(cfg.missing())} — без них работать с hh нельзя "
                          f"(файл {cfg.home / '.env'} или переменные окружения)."), "нет настроек"
    pair = oauth.read_tokens(cfg.tokens_file)
    if pair is None:
        return "lost", f"нет или испорчен файл токенов {cfg.tokens_file}. {repair_steps(cfg)}", "файл токенов не читается"
    status, body = me(cfg, pair[0])
    if status not in (401, 403) or not ({"token-expired", "token_expired"} & _codes(body)):
        kind, text = assess(cfg, status, body)
        return kind, text, f"/me → {status} {'ok' if status == 200 else oauth.why(body)}"
    if report:
        return "ok", "", f"/me → {status} {oauth.why(body)}: access истёк, в --report не продлеваю"

    with FileLock(cfg.lock_file):
        current = oauth.read_tokens(cfg.tokens_file)
        if current and current != pair:          # another process rotated while we were asking /me
            rotated_by_other, rstatus, rbody = current, None, {}
        else:
            rotated_by_other = None
            rstatus, rbody = refresh(cfg, pair[1])
            if rstatus == 200 and rbody.get("access_token"):
                try:
                    oauth.save_tokens(cfg.tokens_file, rbody["access_token"], rbody.get("refresh_token", pair[1]))
                except OSError as e:
                    return "lost", (f"hh выдал новую пару токенов, но записать её не удалось ({type(e).__name__}) — "
                                    f"старая пара уже погашена. {repair_steps(cfg)}"), "продлено, но не записано"
    if rotated_by_other:
        return (*assess(cfg, *me(cfg, rotated_by_other[0])), "продлено другим процессом")
    if rstatus == 200 and rbody.get("access_token"):
        return (*assess(cfg, *me(cfg, rbody["access_token"])), "продлено")
    time.sleep(RACE_S)
    current = oauth.read_tokens(cfg.tokens_file)
    if current and current != pair:              # a writer without the lock got there first
        return (*assess(cfg, *me(cfg, current[0])), "продлено другим процессом")
    if _flaky(rstatus):
        return "unknown", f"не удалось продлить доступ к hh ({rstatus or oauth.why(rbody)}). {MANUAL}", "рефреш не ответил"
    if rbody.get("error") == "invalid_client":
        return "config", (f"hh не принимает HH_CLIENT_ID / HH_CLIENT_SECRET ({oauth.why(rbody)}) — проверьте "
                          "приложение на dev.hh.ru и настройки; заново входить не нужно."), \
            f"рефреш → {rstatus} {oauth.why(rbody)}"
    if rbody.get("error") == "invalid_grant" and "token not expired" in oauth.why(rbody):
        # hh refreshes only an expired access token; the pair on disk is still valid
        return "unknown", f"hh отложил продление ({oauth.why(rbody)}): текущий токен ещё действует. {MANUAL}", \
            f"рефреш → {rstatus} {oauth.why(rbody)}"
    if rbody.get("error") == "invalid_grant":
        return "lost", (f"доступ к hh потерян: продлить токен нельзя ({oauth.why(rbody)}) — вакансии, отклики "
                        f"и резюме не читаются. {repair_steps(cfg)}"), f"рефреш → {rstatus} {oauth.why(rbody)}"
    return "unknown", f"hh отказал в продлении ({rstatus} {oauth.why(rbody)}). {MANUAL}", \
        f"рефреш → {rstatus} {oauth.why(rbody)}"


def main(argv=None, cfg: oauth.HHConfig | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hermes-recruiter watch", description=__doc__.splitlines()[0])
    ap.add_argument("--report", action="store_true", help="проверить и напечатать, ничего не меняя")
    args = ap.parse_args(argv)
    cfg = cfg or oauth.HHConfig.load()
    try:
        kind, text, line = check(cfg, args.report)
    except Exception as e:  # noqa: BLE001 — an empty stdout means "all is well", so a crash must still say something
        kind, text, line = "unknown", f"сторож не смог проверить доступ ({type(e).__name__}). {MANUAL}", "сбой сторожа"
    if args.report:
        print(line)
        if text:
            print("⚠️ " + text)
        return 0

    path = state_file(cfg)
    try:
        prev = json.loads(path.read_text(encoding="utf-8"))
        was_broken = bool(prev.get("broken")) if isinstance(prev, dict) else False
    except (OSError, ValueError):
        was_broken = False
    broken = was_broken
    if kind in ("lost", "config"):
        print(f"🔴 hh.ru: {text}")
        broken = True
    elif kind == "unknown":
        print(f"⚠️ hh.ru: {text}")           # we do not know — the state stays as it was
    else:
        if was_broken:
            print("✅ hh.ru: доступ к hh снова работает.")
        broken = False
    try:
        ensure_dir(path.parent)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"broken": broken, "last_run": int(time.time())}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        print("⚠️ hh.ru: не удалось записать состояние сторожа — о починке он может не сообщить.", file=sys.stderr)
    return 0
