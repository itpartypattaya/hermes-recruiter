"""`recruiter etalon sample | run | report` — the etalon run (recruiter.assess.etalon says what is measured and why).

    sample --vacancy ID --model NAME --base-url URL [--reasoning-effort LEVEL] [--per-class 40] [--seed 1]
           [--cut-score 50] [--invited a,b,...] [--rejected c,...] [--history] [--dir DIR]
        reads the vacancy's funnel from hh and fixes, before the model answers anything, the sample (response →
        resume → class), the criteria card, the model and the rules in DIR/manifest.json (default
        RECRUITER_HOME/etalon/<vacancy>). Nothing is sent to the model. --reasoning-effort is fixed with the model
        and sent with every request (OpenAI's reasoning models take the run's temperature 0 only with `none`). --history reads hh's history of every
        rejected response of the funnel, before sampling, and counts one first moved to an invited stage as
        invited (one hh request per rejected response; hh gives the history only with paid API access and keeps
        the last 10 changes of a response).
    run [--vacancy ID | --dir DIR] [--api-key-env NAME]
        scores the sample with the manifest's model through the same fit check the tools use, one line per
        response in DIR/results.jsonl; stops on an hh limit or a model failure, and goes on from there next time.
        The key is read from the environment or RECRUITER_HOME/.env (default RECRUITER_ETALON_API_KEY).
    report [--vacancy ID | --dir DIR]
        counts and rates only → DIR/report.md and DIR/report.json, and the Markdown on stdout.

The resumes go to the model's provider and nowhere else; the folder keeps response and resume ids with the
recruiter's decisions and the scores (no resume text), and a folder in RECRUITER_HOME/etalon older than 180 days
is deleted at the next `sample`. Scores of the etalon are not written into the vacancy's working scores: the
fits go by resume, not by response, so the matrix of the vacancy stays as the human made it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from recruiter.assess import Rejected, cards
from recruiter.assess import etalon as E
from recruiter.assess.llm import ChatModel, ModelError, check_base_url
from recruiter.assess.service import UNAVAILABLE, Assessments
from recruiter.boards.hh import client as hh
from recruiter.core.home import ensure_dir, write_private
from recruiter.core.locking import FileLock, LockTimeout
from recruiter.core.scorecard import SCORED, CardError

MANIFEST, RESULTS = "manifest.json", "results.jsonl"
API_KEY_ENV = "RECRUITER_ETALON_API_KEY"
PAGE = hh.NEGOTIATIONS_PAGE         # hh's largest page of responses
MAX_PAGES = 2000 // PAGE             # hh lists at most 2000 items
KEEP_SECONDS = 180 * 86400


def default_dir(home: Path, vacancy: str) -> Path:
    return home / "etalon" / hh.seg(vacancy)


def load_manifest(folder: Path) -> dict:
    try:
        m = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise E.EtalonError(f"no sample in {folder}: fix one first with `recruiter etalon sample`") from None
    except ValueError as exc:
        raise E.EtalonError(f"{folder / MANIFEST} is not readable JSON ({exc}): fix a new sample in a new folder") \
            from None
    if not isinstance(m, dict) or m.get("format") != E.FORMAT or not isinstance(m.get("run"), str):
        raise E.EtalonError(f"{folder / MANIFEST} was written by another version of the etalon: fix a new sample")
    return m


def load_results(folder: Path, run_id: str) -> dict[str, dict]:
    """negotiation → its result in this run (a line of another sample in the same folder is not this run's); the
    first line of a response wins, a line cut off mid-write is skipped (that response waits)."""
    out: dict[str, dict] = {}
    try:
        text = (folder / RESULTS).read_text(encoding="utf-8")
    except FileNotFoundError:
        return out
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("run") == run_id and isinstance(row.get("negotiation"), str) \
                and row.get("status") in ("scored", "failed"):
            out.setdefault(row["negotiation"], row)
    return out


def purge_old(home: Path, now: float) -> list[Path]:
    """Delete the etalon folders in RECRUITER_HOME/etalon whose sample was fixed more than 180 days ago. The file
    with the ids and scores goes first: a purge cut short must not leave it without the manifest that dates it."""
    gone = []
    for manifest in sorted((home / "etalon").glob(f"*/{MANIFEST}")):
        try:
            created = float(json.loads(manifest.read_text(encoding="utf-8"))["created_at"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if now - created > KEEP_SECONDS:
            (manifest.parent / RESULTS).unlink(missing_ok=True)
            shutil.rmtree(manifest.parent)
            gone.append(manifest.parent)
    return gone


async def _collection_ids(client: hh.HHClient, vacancy: str) -> list[str]:
    data = await client.negotiation_collections(vacancy)
    ids = []
    for c in data.get("collections") or []:
        ids.append(str(c.get("id") or ""))
        ids += [str(s.get("id") or "") for s in c.get("sub_collections") or []]
    return [i for i in ids if i]


def _classes(given: str | None, default: tuple[str, ...], available: list[str], what: str) -> list[str]:
    if given:
        names = [n.strip() for n in given.split(",") if n.strip()]
        unknown = [n for n in names if n not in available]
        if unknown:
            raise E.EtalonError(f"the vacancy has no collection {', '.join(unknown)} ({what}); it has: "
                                f"{', '.join(available) or 'none'}")
    else:
        names = [n for n in default if n in available]
    if not names:
        raise E.EtalonError(f"the vacancy has none of the collections for «{what}» ({', '.join(default)}); "
                            f"name them with --{what}: it has {', '.join(available) or 'none'}")
    return names


async def _read(client: hh.HHClient, vacancy: str, collection: str) -> tuple[list[dict], bool]:
    """Every response of a collection, page by page: (items, whether hh gave fewer than it found)."""
    items, page, pages, found = [], 0, 1, 0
    while page < min(pages, MAX_PAGES):
        data = await client.negotiations(vacancy, collection=collection, page=page, per_page=PAGE)
        pages, found = int(data.get("pages") or 0), int(data.get("found") or 0)
        items += data.get("items") or []
        page += 1
    return items, found > len(items)


async def sample(a: Assessments, home: Path, vacancy: str, model: str, base_url: str, *, folder: Path | None = None,
                 per_class: int = E.PER_CLASS, seed: int = E.SEED, cut_score: int = E.CUT_SCORE,
                 invited: str | None = None, rejected: str | None = None, history: bool = False,
                 reasoning_effort: str | None = None) -> dict:
    vacancy = hh.seg(vacancy)
    try:
        base_url = check_base_url(base_url)
    except ValueError as exc:
        raise E.EtalonError(str(exc)) from None
    if not model.strip():
        raise E.EtalonError("name the model with --model: the run is repeatable only with one fixed model")
    if not 1 <= per_class <= E.MAX_PER_CLASS:
        raise E.EtalonError(f"--per-class must be 1..{E.MAX_PER_CLASS}")
    if not 0 < cut_score <= 100:
        raise E.EtalonError("--cut-score must be 1..100")
    folder = folder or default_dir(home, vacancy)
    now = a.clock()
    purge_old(home, now)
    if (folder / MANIFEST).exists() or (folder / RESULTS).exists():
        raise E.EtalonError(f"a sample is already fixed in {folder}: report on it, or start a new one in another "
                            "folder (--dir) or after removing this whole folder")
    employer = await a.employer()
    stored = cards.load(a.state, employer, vacancy)
    if stored is None:
        raise E.EtalonError(f"vacancy {vacancy} has no saved criteria card: make it from the vacancy text and save "
                            "it before fixing the sample")
    if not any(c.kind in SCORED for c in stored.card.criteria):
        raise E.EtalonError("the card has no weighted criteria (required/preferred): there is no score to compare")
    available = await _collection_ids(a.client, vacancy)
    classes = {"invited": _classes(invited, E.INVITED, available, "invited"),
               "rejected": _classes(rejected, E.REJECTED, available, "rejected")}
    if set(classes["invited"]) & set(classes["rejected"]):
        raise E.EtalonError("a collection cannot be both invited and rejected")
    seen: dict[str, dict] = {}
    both: set[str] = set()
    truncated, no_resume = False, 0
    for label in E.LABELS:
        for name in classes[label]:
            items, cut_short = await _read(a.client, vacancy, name)
            truncated |= cut_short
            for item in items:
                nid = str(item.get("id") or "")
                resume = str((item.get("resume") or {}).get("id") or "")
                if not nid or not resume:
                    no_resume += 1
                    continue
                if nid in seen and seen[nid]["label"] != label:
                    both.add(nid)                 # moved between the lists while they were read: unclear, left out
                    continue
                seen.setdefault(nid, {"negotiation": nid, "resume": resume, "collection": name, "label": label})
    for nid in both:
        seen.pop(nid, None)
    relabeled = 0
    if history:
        # every rejected response of the funnel, before sampling: one called and refused later belongs to the
        # invited pool, or the invited sample would miss exactly the people the recruiter called and dropped
        for item in sorted(seen.values(), key=lambda i: i["negotiation"]):
            if item["label"] != "rejected":
                continue
            try:
                past = await a.client.resume_negotiations_history(item["resume"])
            except hh.HHError as exc:
                if exc.status == 403:
                    raise E.EtalonError("hh gives the response history only with paid API access: fix the sample "
                                        "without --history (the report will say that rejections after a call may "
                                        "be among the rejected)") from None
                if exc.status == 404:
                    continue                      # the resume is gone: the run marks it as not scored
                raise
            if E.invited_before(past, vacancy, tuple(classes["invited"])):
                item.update(label="invited", relabeled=True)
                relabeled += 1
    pool = {label: [i for i in seen.values() if i["label"] == label] for label in E.LABELS}
    chosen = E.pick(pool, per_class, seed)
    manifest = {"format": E.FORMAT, "run": uuid.uuid4().hex, "created_at": now, "employer": employer,
                "vacancy": vacancy,
                "card": {"version": stored.version, "digest": stored.card.digest},
                "model": {"name": model.strip(), "base_url": base_url, "host": urlsplit(base_url).hostname,
                          "reasoning_effort": (reasoning_effort or "").strip() or None},
                "classes": classes, "per_class": per_class, "seed": seed, "cut_score": cut_score,
                "grid": list(E.GRID), "thresholds": dict(E.THRESHOLDS),
                "population": {"invited": len(pool["invited"]), "rejected": len(pool["rejected"]),
                               "truncated": truncated, "in_both": len(both), "without_resume": no_resume},
                "history": "used" if history else "not_used", "relabeled": relabeled, "sample": chosen}
    ensure_dir(folder)
    write_private(folder / MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
    return manifest


def _seal(path: Path) -> None:
    """End a line cut off mid-write, so the next result does not stick to it and get lost with it."""
    try:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            ended = f.read(1) == b"\n"
    except OSError:                             # no file yet, or an empty one: nothing to end
        return
    if not ended:
        with open(path, "ab") as f:
            f.write(b"\n")


def _append(path: Path, row: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _network(exc: BaseException) -> bool:
    """hh or the network failed on the way (a timeout, a dropped connection): the run stops and goes on later."""
    return isinstance(exc, (asyncio.TimeoutError, OSError)) or type(exc).__module__.startswith("aiohttp")


async def run(a: Assessments, folder: Path, model_factory, progress=None) -> dict:
    """Score what the sample still lacks. model_factory(manifest_model) → an async context giving `generate`.
    One run per folder at a time; every fit is made under the card version the sample fixed, whatever the
    recruiter saves meanwhile."""
    m = load_manifest(folder)
    try:
        lock = FileLock(folder / "run.lock", timeout=0)
        lock.acquire()
    except LockTimeout:
        raise E.EtalonError(f"another run is going on in {folder}: wait for it to end") from None
    try:
        return await _run(a, folder, m, model_factory, progress)
    finally:
        lock.release()


async def _run(a: Assessments, folder: Path, m: dict, model_factory, progress) -> dict:
    employer = await a.employer()
    if employer != m["employer"]:
        raise E.EtalonError("the sample was fixed under another hh employer account: sign in with that one")
    stored = cards.load(a.state, employer, m["vacancy"], m["card"]["version"])
    if stored is None or stored.card.digest != m["card"]["digest"]:
        raise E.EtalonError(f"the criteria card version {m['card']['version']} the sample was fixed with is gone or "
                            "differs: fix a new sample in another folder")
    done = load_results(folder, m["run"])
    todo = [i for i in m["sample"] if i["negotiation"] not in done]
    scored = failed = 0
    stopped = None
    if todo:
        _seal(folder / RESULTS)
        async with model_factory(m["model"]) as generate:
            for item in todo:
                row = {"run": m["run"], "negotiation": item["negotiation"], "at": a.clock()}
                try:
                    out = await a.run("fit", generate, vacancy_id=m["vacancy"], resume_id=item["resume"],
                                      card_version=m["card"]["version"])
                    row.update(status="scored", score=out["score"], coverage=out["coverage"],
                               outcome=out["outcome"], knocked_out=len(out["knocked_out"]))
                except Rejected as exc:
                    row.update(status="failed", error=exc.code)
                except hh.HHError as exc:
                    if exc.status not in UNAVAILABLE:
                        stopped = f"hh: {exc}"            # a limit or an hh failure: the rest waits for the next run
                        break
                    row.update(status="failed", error="resume_unavailable")
                except ModelError as exc:
                    stopped = f"model: {exc}"
                    break
                except Exception as exc:
                    if not _network(exc):
                        raise
                    stopped = f"network: {type(exc).__name__}"
                    break
                _append(folder / RESULTS, row)
                scored += row["status"] == "scored"
                failed += row["status"] == "failed"
                if progress:
                    progress(len(done) + scored + failed, len(m["sample"]))
    left = len(todo) - scored - failed
    return {"scored": scored, "failed": failed, "left": left, "stopped": stopped}


def report(folder: Path) -> tuple[str, dict]:
    m = load_manifest(folder)
    outcome = E.evaluate(m, load_results(folder, m["run"]))
    text = E.report(m, outcome)
    summary = {k: m[k] for k in ("vacancy", "card", "classes", "per_class", "seed", "cut_score", "grid",
                                 "thresholds", "population", "history", "relabeled")}
    summary["model"] = {"name": m["model"]["name"], "host": m["model"]["host"],
                        "reasoning_effort": m["model"].get("reasoning_effort")}
    write_private(folder / "report.md", text)
    write_private(folder / "report.json", json.dumps({**summary, **outcome}, ensure_ascii=False, indent=1))
    return text, outcome


# ── command line ─────────────────────────────────────────────────────────────

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="recruiter etalon", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="step", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--vacancy", required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--base-url", required=True)
    s.add_argument("--reasoning-effort")
    s.add_argument("--per-class", type=int, default=E.PER_CLASS)
    s.add_argument("--seed", type=int, default=E.SEED)
    s.add_argument("--cut-score", type=int, default=E.CUT_SCORE)
    s.add_argument("--invited")
    s.add_argument("--rejected")
    s.add_argument("--history", action="store_true")
    s.add_argument("--dir")
    for name in ("run", "report"):
        r = sub.add_parser(name)
        r.add_argument("--vacancy")
        r.add_argument("--dir")
        if name == "run":
            r.add_argument("--api-key-env", default=API_KEY_ENV)
    return p


def _folder(args, home: Path) -> Path:
    if args.dir:
        return Path(args.dir).expanduser()
    if not args.vacancy:
        raise E.EtalonError("name the run with --vacancy ID or --dir DIR")
    return default_dir(home, args.vacancy)


async def _main(args, service, settings: dict) -> int:
    home = service.cfg.home
    a = Assessments(service.client, service.state)
    if args.step == "sample":
        m = await sample(a, home, args.vacancy, args.model, args.base_url,
                         folder=Path(args.dir).expanduser() if args.dir else None,
                         per_class=args.per_class, seed=args.seed, cut_score=args.cut_score, invited=args.invited,
                         rejected=args.rejected, history=args.history, reasoning_effort=args.reasoning_effort)
        counts = {label: sum(1 for i in m["sample"] if i["label"] == label) for label in E.LABELS}
        print(f"✅ Sample fixed: {counts['invited']} invited, {counts['rejected']} rejected "
              f"(of {m['population']['invited']} and {m['population']['rejected']} in the funnel); card version "
              f"{m['card']['version']}, model {m['model']['name']} at {m['model']['host']}"
              + (f" (reasoning {m['model']['reasoning_effort']})" if m["model"]["reasoning_effort"] else "")
              + f", cut score "
              f"{m['cut_score']}. Nothing was sent to the model. Next: recruiter etalon run "
              + (f'--dir "{args.dir}"' if args.dir else f"--vacancy {m['vacancy']}")
              + (f" (the resumes go to {m['model']['host']})" if m["sample"] else ""))
        return 0
    folder = _folder(args, home)
    if args.step == "report":
        text, _ = report(folder)
        print(text)
        return 0
    key = os.environ.get(args.api_key_env, "").strip() or settings.get(args.api_key_env, "").strip()
    if not key:
        raise E.EtalonError(f"no model key: put it into the environment or RECRUITER_HOME/.env as "
                            f"{args.api_key_env}")
    res = await run(a, folder, lambda model: ChatModel(model["base_url"], model["name"], key,
                                                        reasoning_effort=model.get("reasoning_effort")),
                    progress=lambda n, total: print(f"  {n}/{total}", flush=True))
    print(f"scored {res['scored']}, not scored {res['failed']}, waiting {res['left']}")
    if res["stopped"]:
        print(f"⏸ Stopped: {res['stopped']}. Run again to go on from here.", file=sys.stderr)
        return 3
    print("Next: recruiter etalon report " + (f'--dir "{folder}"' if args.dir else f"--vacancy {args.vacancy}"))
    return 0


def main(argv: list[str]) -> int:
    from recruiter.boards.hh.oauth import HHConfig
    from recruiter.core.home import load_settings
    from recruiter.service import RecruiterService
    args = _parser().parse_args(argv)
    cfg = HHConfig.load()
    service = RecruiterService(cfg)
    try:
        return asyncio.run(_main(args, service, load_settings(cfg.home)))
    except (E.EtalonError, CardError, hh.HHError, hh.HHAuthError, hh.UnsafeId) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        if not _network(exc):
            raise
        print(f"❌ network: {type(exc).__name__} — nothing is lost; run the same command again", file=sys.stderr)
        return 3
    finally:
        if service._state is not None:
            service.state.close()


if __name__ == "__main__":    # pragma: no cover
    sys.exit(main(sys.argv[1:]))
