"""`hermes-recruiter doctor`: is this machine ready to work with hh.ru? Never refreshes or writes tokens; the one thing
it changes is the temporary token files of processes that no longer run, when they hold nothing new
(clear_leftovers)."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from recruiter.boards.hh import oauth
from recruiter.core.home import ensure_dir, load_settings, pid_alive, temp_files
from recruiter.core.state import NewerSchema, State

OK, WARN, FAIL = "✅", "⚠️", "❌"
# The same line in the Hermes doctor (recruiter.hermes.plugin): what spends hh's daily resume-view limit.
VIEW_LIMIT = ("дневной лимит просмотров резюме на hh: каждое полное резюме отклика, которое менеджер ещё не открывал, "
              "тратит из него один просмотр (hh_resume, PDF, сравнение, саммари, клиентская версия, проверка "
              "работодателей). Сначала агент отбирает по превью в списке откликов — оно полных резюме не открывает")

# What hh_resume gives the model, by the owner's setting; the same lines in the Hermes doctor.
FULL_RESUME = {False: "резюме hh уходит модели без полей с именем, контактами, датой рождения, возрастом, полом, "
                      "гражданством и рекомендателями; PDF не скачивается — их человек смотрит на hh.ru",
               True: "RECRUITER_HH_FULL_RESUME=1: модель получает резюме hh целиком, с именем и контактами, и может "
                     "скачать PDF. Уберите настройку, если это не нужно"}


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return None


def _whole(pair) -> bool:
    """A pair to sign in with: both tokens (hh's reader gives a tuple, SuperJob's a dict)."""
    if isinstance(pair, dict):
        return bool(pair.get("access_token") and pair.get("refresh_token"))
    return bool(pair) and all(pair)


def clear_leftovers(token_file: Path, read) -> tuple[list[Path], list[Path], bool]:
    """The temporary files `<token file>.<pid>.tmp` of processes that no longer run (a process killed while saving
    a pair, core.home.write_private): (removed, kept, whether the token file holds a whole pair). Nothing is removed
    unless the token file holds a whole pair: a leftover may be the only one that works (a save that failed after hh
    had burnt the old refresh token; boards.hh.client tells the person to rename it). With a whole pair there, a
    half-written leftover goes, and so does one the token file was replaced after or that holds the same pair; a
    whole pair newer than the token file is kept. A file of a running process is never touched. `read` — the reader
    of that token file (None for no pair)."""
    removed, kept = [], []
    current = read(token_file)
    usable = _whole(current)
    for tmp, pid in temp_files(token_file):
        if pid_alive(pid):
            continue
        pair = read(tmp)
        main, own = _mtime(token_file), _mtime(tmp)
        if own is None:                       # removed meanwhile (another doctor)
            continue
        if usable and (pair is None or pair == current or (main is not None and main > own)):
            tmp.unlink(missing_ok=True)
            removed.append(tmp)
        else:
            kept.append(tmp)
    return removed, kept, usable


def run(cfg: oauth.HHConfig, get_me=None, confirm_clients: frozenset[str] | None = None,
        settings: dict[str, str] | None = None) -> tuple[bool, list[str]]:
    """confirm_clients — MCP clients the owner enabled for writes (None: the write channels are not checked);
    settings — where the Telegram setup is read from (default: RECRUITER_HOME/.env and the environment)."""
    get_me = get_me or oauth.get_me
    lines: list[str] = []
    failed = False

    def add(mark: str, text: str) -> None:
        nonlocal failed
        failed = failed or mark == FAIL
        lines.append(f"{mark} {text}")

    try:
        ensure_dir(cfg.home)
        add(OK, f"папка данных: {cfg.home}")
    except OSError as e:
        add(FAIL, f"папку данных {cfg.home} не создать ({type(e).__name__}); задайте RECRUITER_HOME")
        return False, lines + ["doctor: FAIL"]

    try:
        state = State(cfg.home / "state.sqlite")
        add(OK, f"база состояния: схема {state.version}")
        state.close()
    except NewerSchema as e:
        add(FAIL, str(e))
    except Exception as e:  # noqa: BLE001 — any failure to open the database is the finding itself
        add(FAIL, f"база состояния не открывается ({type(e).__name__})")

    from recruiter.boards.superjob.client import SJConfig
    from recruiter.boards.superjob.client import read_tokens as read_sj_tokens
    sj = SJConfig.load(cfg.home)
    for token_file, read in ((cfg.tokens_file, oauth.read_tokens), (sj.tokens_file, read_sj_tokens)):
        try:
            removed, kept, usable = clear_leftovers(token_file, read)
        except OSError as e:
            add(WARN, f"временные файлы токенов рядом с {token_file.name} не убрать ({type(e).__name__})")
            continue
        if removed:
            add(OK, f"убраны временные файлы токенов от прерванных процессов: {', '.join(p.name for p in removed)}")
        for tmp in kept:
            why = (f"пара в этом файле новее {token_file.name}" if usable else
                   f"{token_file.name} не читается или в нём нет полной пары, поэтому временный файл оставлен")
            add(WARN, f"{tmp.name}: сохранение токенов прервалось, {why}. Если вход перестал работать — переименуйте "
                      f"{tmp.name} в {token_file.name} или войдите заново")

    missing = cfg.missing()
    if missing:
        add(FAIL, f"в настройках нет {', '.join(missing)} — допишите в {cfg.home / '.env'} "
                  "(инструкция: `hermes-recruiter setup-guide`)")
    else:
        add(OK, "настройки hh: HH_CLIENT_ID, HH_CLIENT_SECRET, HH_USER_AGENT заданы")

    pair = oauth.read_tokens(cfg.tokens_file)
    if pair is None:
        add(FAIL, "вход в hh не выполнен: `hermes-recruiter auth url`, затем `hermes-recruiter auth exchange <код>`")
    else:
        if os.name == "posix":
            mode = stat.S_IMODE(cfg.tokens_file.stat().st_mode)
            if mode & 0o077:
                add(WARN, f"файл токенов доступен не только вам (права {mode:o}): chmod 600 {cfg.tokens_file}")
    if os.name == "posix":
        for label, private_file in ((".env", cfg.home / ".env"), ("sj_tokens.json", cfg.home / "sj_tokens.json"),
                                    *((name, cfg.home / name) for name in ("state.sqlite", "state.sqlite-wal",
                                                                          "state.sqlite-shm"))):
            try:
                mode = stat.S_IMODE(private_file.stat().st_mode)
            except FileNotFoundError:       # never made, or -wal/-shm removed as another process closed the database
                continue
            if mode & 0o077:
                add(WARN, f"файл {label} доступен не только вам (права {mode:o}): chmod 600 {private_file}")
    if pair is not None:
        if not missing:
            status, body = get_me(cfg, pair[0])
            emp = (body.get("employer") or {}) if status == 200 else {}
            codes = {body.get("oauth_error")} | {e.get("value") for e in body.get("errors") or [] if isinstance(e, dict)}
            if status == 200 and not emp.get("id"):
                add(FAIL, "вход выполнен не аккаунтом работодателя — войдите заново как работодатель")
            elif status == 200 and cfg.employer_id and str(emp.get("id")) != cfg.employer_id:
                add(FAIL, f"токен другого работодателя (id {emp.get('id')}), в настройках HH_EMPLOYER_ID={cfg.employer_id}")
            elif status == 200:
                add(OK, f"hh: работодатель {emp.get('name', '?')} (id {emp.get('id')})")
            elif status in (401, 403) and {"token-expired", "token_expired"} & codes:
                add(OK, "hh: токен доступа истёк — продлится сам при первом запросе")
            elif status in (401, 403):
                add(FAIL, f"hh не принимает токен ({oauth.why(body)}): войдите заново — `hermes-recruiter auth url`")
            else:
                add(FAIL, f"hh не ответил ({status or oauth.why(body)}): проверьте сеть и повторите")
    add(OK, VIEW_LIMIT)
    add(WARN if cfg.full_resume else OK, FULL_RESUME[cfg.full_resume])

    if confirm_clients is not None:
        from recruiter.mcp import telegram
        bot = None
        try:
            bot = telegram.from_settings(load_settings(cfg.home) if settings is None else settings)
        except telegram.SettingsError as e:
            add(FAIL, f"подтверждение в Telegram настроено с ошибкой: {e} (docs/setup/telegram-confirm.md)")
        if confirm_clients:
            add(OK, f"запись через MCP (с вашим подтверждением в клиенте): {', '.join(sorted(confirm_clients))}")
        if bot is not None:
            add(OK, f"запись через MCP в остальных клиентах — с подтверждением кнопкой в Telegram (бот id {bot.bot_id}); "
                    "токен и chat id проверяются при первом подтверждении")
        elif not confirm_clients:
            add(WARN, "запись через MCP выключена: ни один клиент не включён в RECRUITER_MCP_CONFIRM_CLIENTS и "
                      "Telegram-бот не настроен (чтение работает; как включить — в README)")

    if sj.client_id or sj.client_secret or sj.redirect_uri:
        if not sj.configured:
            add(WARN, "SuperJob (экспериментально): не хватает RECRUITER_SJ_CLIENT_ID / _CLIENT_SECRET / _REDIRECT_URI "
                      "(docs/setup/superjob.md)")
        elif read_sj_tokens(sj.tokens_file) is None:
            add(WARN, "SuperJob (экспериментально): вход не выполнен — `hermes-recruiter auth superjob url`")
        else:
            add(OK, "SuperJob (экспериментально): настройки и токены на месте; живой вход проверяет "
                    "`hermes-recruiter auth superjob check`")

    from recruiter.market import apify
    try:
        account = apify.from_settings((load_settings(cfg.home) if settings is None else settings).get)
    except apify.ApifyError as e:
        add(WARN, f"Apify: {e} (docs/setup/apify.md)")
    else:
        if account is not None:
            add(OK, f"Apify: токен задан, потолок ${account.max_usd:.2f} на прогон актора — рынок с Авито, rabota.ru, "
                    "LinkedIn и Indeed по запросу; токен проверяется при первом прогоне")

    lines.append("doctor: FAIL" if failed else "doctor: OK")
    return not failed, lines
