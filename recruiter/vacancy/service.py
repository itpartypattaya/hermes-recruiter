"""The vacancy tools: check, the publication options, a draft in the hh account and its publication.

Each write is a draft → confirm pair on the gate of the RecruiterService it works for (see recruiter.service and
recruiter.vacancy.publish for what the human sees). A publication is kept in a journal by (employer, hh draft)
(core.state, vacancy_publications), reserved before the POST:

    none / refused ──reserve──▶ sending ──201 with vacancy ids──▶ published
                                   ├──hh refused (4xx but 409)──▶ refused (a new attempt may go)
                                   ├──no clear answer──▶ unknown
                                   └──a crash: stays sending; after STALE_S it counts as unknown

While a request is sending nothing else is sent for the draft. An unknown publication is not repeated, from this
process or another using the same data folder, until a person decides: the refusal shows what is known (is the
draft still on hh, which vacancies with its name the managers got since the attempt). Only a new draft made with
retry_unknown — whose preview warns the human and shows the evidence, read again after the approval — may reserve it
again, and only while the attempt it saw is still the last one. A person who found the vacancy in the hh account
marks the attempt published (publish_check_*, with their approval): nothing is published from that draft again.
Another data folder (the MCP server and the Hermes
plugin keep their own, often on other machines) has its own journal: there the duplicates hh finds are the guard.
"""
from __future__ import annotations

import json
import re
import sqlite3

from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import code
from recruiter.core.confirm import OTHER_EMPLOYER, OTHER_MANAGER, TTL_SECONDS, ConfirmError, Draft
from recruiter.service import JOURNAL_DAYS, Approve, RecruiterService, Refused, preview_text, reason, refused_by_hh
from recruiter.vacancy import publish as P
from recruiter.vacancy.check import check

STALE_S = 600          # a request to hh ends well within this (60 s timeout, a token refresh, Hermes's own wait)
# A timeout or a cancelled call does not stop a request hh may be doing already: in Hermes it goes on in a thread for
# its whole timeout. A retry after an unknown outcome waits this long, so its evidence is read after that request.
RETRY_WAIT_S = 2 * hh.REQUEST_TIMEOUT_S
EVIDENCE_PAGES = 4     # pages of 50 active vacancies looked at for the evidence


_VACANCY_ID = re.compile(r"^[0-9]{1,15}$")


def _vacancy_ids(value) -> list[str]:
    return list(dict.fromkeys(str(i).strip() for i in value)) if isinstance(value, (list, tuple)) else []


def check_payload(hh_draft_id, vacancy_ids) -> dict:
    """What a mark «published» holds and its confirmation repeats."""
    return {"hh_draft_id": str(hh_draft_id or ""), "vacancy_ids": _vacancy_ids(vacancy_ids)}


def _probe(draft: Draft) -> Draft:
    """The same draft with a digest of full length: to measure its preview before it is stored."""
    return Draft("", draft.kind, "", draft.payload, "0" * 64, 0.0, draft.preview)


class VacancyService:
    def __init__(self, svc: RecruiterService):
        self.svc = svc

    @property
    def client(self) -> hh.HHClient:
        return self.svc.client

    @property
    def state(self):
        return self.svc.state

    # ── read ─────────────────────────────────────────────────────────────────

    @staticmethod
    def check(fields: dict) -> dict:
        return check(fields)

    async def publications(self, area_id: str, professional_role_id: str) -> dict:
        """The publication types the employer can use for this region and role, with the count left of each and
        of each package; `usable_here` false — hh does not let that package be spent here. No prices: hh has none."""
        data = await self.client.available_publications(area_id, professional_role_id)
        return {"variants": [P.variant_view(v) for v in data.get("publication_variants") or []]}

    # ── a draft in the hh account ────────────────────────────────────────────

    async def save_draft(self, fields: dict, hh_draft_id: str | None = None, employer_service_id: str | None = None,
                         unfit=None) -> dict:
        self.client.require_vacancy_writes()
        checked = check(fields)
        if checked["problems"]:
            raise Refused("The vacancy is not saved: " + "; ".join(checked["problems"]))
        f = P.normalize(fields)
        hid = hh.seg(hh_draft_id) if hh_draft_id else ""
        package = hh.seg(employer_service_id) if employer_service_id else ""
        account = await self.client.account()
        current: dict = {}
        if hid:
            self._not_published(account["employer"], hid)
            current = await self.client.vacancy_draft(hid)
            blocked = P.untouchable(current, hid)
            if blocked:
                raise Refused("Not changed: " + "; ".join(blocked) + ".")
        try:                                     # the human checks names, not hh's numbers
            area = str((await self.client.area(f["area_id"])).get("name") or "")
        except hh.HHError as e:
            if e.status not in (400, 404):
                raise
            area = ""
        roles = {str(r.get("id")): str(r.get("name") or "")
                 for c in (await self.client.professional_roles()).get("categories") or [] if isinstance(c, dict)
                 for r in c.get("roles") or [] if isinstance(r, dict)}
        unknown = ([f"hh knows no region {f['area_id']}"] if not area else []) + \
                  ([f"hh knows no professional role {f['professional_role_id']}"]
                   if not roles.get(str(f["professional_role_id"])) else [])
        wanted = {"experience": [f["experience_id"]] if f.get("experience_id") else [],
                  "employment_form": [f["employment_form_id"]] if f.get("employment_form_id") else [],
                  "work_format": f.get("work_format_ids") or []}
        listed = await self.client.dictionaries() if any(wanted.values()) else {}
        named: dict[str, list[str]] = {}
        for key, ids in wanted.items():
            names = {str(x.get("id")): str(x.get("name") or "") for x in listed.get(key) or [] if isinstance(x, dict)}
            unknown += [f"hh knows no {key.replace('_', ' ')} {i}" for i in ids if not names.get(i)]
            named[key] = [names.get(i, "") for i in ids]
        if unknown:
            raise Refused("The vacancy is not saved: " + "; ".join(unknown) + ".")
        preview = {"employer_name": account["employer_name"], "manager_name": account["manager_name"],
                   "area": area, "role": roles[str(f["professional_role_id"])], "work_format": named["work_format"]}
        for key in ("experience", "employment_form"):  # hh merges a PUT: one not given stays as it is in hh
            if named[key]:
                preview[key] = named[key][0]
            elif (current.get(key) or {}).get("name"):
                preview[key] = f"{current[key]['name']} (как сейчас в черновике hh)"
        if current and not f.get("salary"):            # …and so does the salary
            now = P.salary_text(current.get("salary_range") or current.get("salary"))
            preview["salary"] = f"{now} (как сейчас в черновике hh)" if now != P.salary_text(None) else now
        lost = self.svc.lost_before(P.SAVE, account["employer"], lambda p: not p["hh_draft_id"]
                                    and p["fields"].get("name") == f["name"])
        if lost:
            preview["unclear"] = [row["id"] for row, _ in lost]    # a change of the draft found in hh settles them too
            if not hid:
                shown = P.when(lost[0][0]["created_at"])
                preview["warning"] = f"⚠ Черновик от {shown[:5]}{shown[10:]} мог сохраниться, см. hh"
        if package:
            found = P.find_package(await self.client.available_publications(f["area_id"], f["professional_role_id"]),
                                   package)
            if isinstance(found, str):
                raise Refused("The vacancy is not saved: " + found + ".")
            variant = found[0]
            preview.update(variant=(variant.get("appearance") or {}).get("title") or "",
                           types=P.types_of((variant.get("vacancy_properties") or {}).get("required")))
        payload = P.save_payload(f, hid, package)
        self._fits(Draft("", P.SAVE, "", payload, "", 0.0, preview), unfit)
        draft = self.svc.gate.draft(P.SAVE, payload, preview, account["employer"], account["manager"])
        out = {**({"warning": preview["warning"]} if preview.get("warning") else {}),
               "draft_id": draft.id, "hh_draft_id": hid or None, "fields": payload["fields"],
               "employer_service_id": package or None, "preview": preview_text(draft),
               "expires_in_seconds": TTL_SECONDS,
               "next": "Show the human the preview as it is. To save it in the hh account, call "
                       "hh_vacancy_save_confirm with the same draft_id, fields, hh_draft_id and employer_service_id; "
                       "the human is asked to approve it. Saving publishes nothing."}
        if checked["warnings"]:
            out["warnings"] = checked["warnings"]
        return out

    async def save_confirm(self, draft_id: str, fields: dict, hh_draft_id: str | None,
                           employer_service_id: str | None, approve: Approve) -> dict:
        payload = P.save_payload(fields, hh_draft_id, employer_service_id)
        self.client.require_vacancy_writes()
        self._new_once(self.svc.gate.check(draft_id, P.SAVE, payload, *await self.client.current_account()))

        async def save(d: Draft) -> tuple[dict, dict]:
            self._new_once(d)          # the object claimed: another confirmation may have lost its answer meanwhile
            hid, package = d.payload["hh_draft_id"], d.payload["employer_service_id"]
            body = P.body_of(d.payload["fields"], package, d.preview.get("types") or (), change=bool(hid))
            if hid:            # a schedule or a publication may have started while the human decided
                blocked = P.untouchable(await self.client.vacancy_draft(hid), hid)
                if blocked:
                    raise Refused("Not changed: " + "; ".join(blocked) + ".")
                self._not_published(d.employer, hid)        # last, right before the PUT
            answer = await self.client.save_vacancy_draft(body, hid or None)
            saved = str(answer.get("id") or hid)
            ignored = [code(x) for x in answer.get("ignored_fields") or []]       # hh's own text stays out
            out = {"saved": True, "hh_draft_id": saved, "publication_ready": bool(answer.get("publication_ready")),
                   "ignored_fields": ignored,
                   "validation_errors": [{"field": code(e.get("value")), "reason": code(e.get("reason"))}
                                         for e in answer.get("validation_errors") or [] if isinstance(e, dict)],
                   "next": "Saved in the hh account, not published. To publish it, call hh_vacancy_publish_draft "
                           "with this hh_draft_id."}
            lost = sorted({"employer_service_id", "vacancy_properties"} & set(ignored)) if package else []
            if lost:
                out["warnings"] = [f"hh did not take the package choice ({', '.join(lost)}): publishing this draft is "
                                   "refused until it has one — save it again with a package from "
                                   "hh_vacancy_publications."]
            return {"hh_draft_id": saved, "ignored_fields": ignored}, out
        return await self.svc._confirm(draft_id, P.SAVE, payload, approve, save)

    # ── publication ──────────────────────────────────────────────────────────

    async def publish_draft(self, hh_draft_id: str, retry_unknown: bool = False, unfit=None) -> dict:
        self.client.require_vacancy_writes()
        hid = hh.seg(hh_draft_id)
        account = await self.client.account()
        row = self.state.publication(account["employer"], hid)
        if row is not None and row["status"] == "published":
            return {"already_published": True, "hh_draft_id": hid, "vacancy_ids": json.loads(row["vacancy_ids"]),
                    "next": "This draft was published from here already; nothing more is done."}
        after = None
        if row is not None and row["status"] == "sending" and not self._stale(row):
            raise Refused(P.sending_refusal(hid, row["updated_at"], STALE_S))
        if row is not None and row["status"] in ("unknown", "sending"):
            if not retry_unknown:
                raise Refused(P.unknown_refusal(hid, row["created_at"], await self._evidence(account, row),
                                                json.loads(row["vacancy_ids"] or "[]")))
            if row["status"] == "unknown" and self.svc._clock() < row["updated_at"] + RETRY_WAIT_S:
                raise Refused(P.retry_wait_refusal(hid, row["updated_at"], RETRY_WAIT_S))
            after = row["attempt"]
        elif retry_unknown:
            raise Refused(f"retry_unknown is only for a publication whose outcome is unknown; draft {hid} has none. "
                          "Make the draft without it.")
        found, draft_now = await self._facts(account, hid, row if after else None)
        preview = {**found, "employer_name": account["employer_name"], "manager_name": account["manager_name"],
                   "after": after}
        payload = {"hh_draft_id": hid}
        self._fits(Draft("", P.PUBLISH, "", payload, "", 0.0, preview), unfit)
        draft = self.svc.gate.draft(P.PUBLISH, payload, preview, account["employer"], account["manager"])
        return {"draft_id": draft.id, "hh_draft_id": hid, "preview": preview_text(draft), "name": found["name"],
                "salary": found["salary"], "description": P.plain(str(draft_now.get("description") or "")),
                **({"evidence_vacancy_ids": found["evidence_ids"]} if "evidence_ids" in found else {}),
                "publication_type": found["variant"], "available_publications": found["available"],
                "package": found["package"], "package_count": found["package_count"],
                "duplicates": found["duplicates"], "expires_in_seconds": TTL_SECONDS,
                "next": "Show the human the preview as it is, and the description above: the approval screen has no "
                        "room for it, and this is the text that goes out. The publication is paid and candidates will "
                        "see it. To publish, call hh_vacancy_publish_confirm with the same draft_id and hh_draft_id; "
                        "the human is asked to approve it."}

    async def publish_confirm(self, draft_id: str, hh_draft_id: str, approve: Approve) -> dict:
        """account → check → journal → claim → the human → the account and hh's facts again → reserve → POST."""
        payload = {"hh_draft_id": str(hh_draft_id)}
        if str(draft_id) in self.svc._done_unlogged:
            raise ConfirmError("used", "This draft was already confirmed and done.")
        self.client.require_vacancy_writes()
        draft = self.svc.gate.check(draft_id, P.PUBLISH, payload, *await self.client.current_account())
        hid, after = draft.payload["hh_draft_id"], draft.preview.get("after")
        self._may_publish(draft, hid, after)
        self.svc.gate.claim(draft)
        try:
            await self.svc._approved(draft, approve, preview_text(draft))
            account = await self.client.account()
            if account["employer"] != draft.employer:
                raise ConfirmError("other_employer", OTHER_EMPLOYER)
            if account["manager"] != draft.manager:
                raise ConfirmError("other_manager", OTHER_MANAGER)
            row = self.state.publication(draft.employer, hid) if after else None
            moved = P.changed(draft.preview, (await self._facts(account, hid, row))[0])
            if moved:
                raise Refused(f"Draft {hid}, its quota or its duplicates changed since the preview ({', '.join(moved)}): "
                              "nothing was published. Make a new draft and show the human its preview.")
            now = self.svc._clock()
            if not self.state.publication_reserve(draft.employer, hid, draft.manager, draft.preview["assignee"],
                                                  draft.id, draft.preview["name"], now, after,
                                                  stale_before=now - STALE_S, keep_after=now - JOURNAL_DAYS * 86400):
                raise Refused(f"Draft {hid} is being published by another confirmation, or was: nothing was sent. "
                              "Call hh_vacancy_publish_draft to see where it stands.")
        except BaseException as exc:
            self.svc._release(draft, exc, unclear=False)
            raise
        try:
            status, answer = await self.client.publish_vacancy_draft(hid)
        except BaseException as exc:
            refused = (isinstance(exc, Exception) and refused_by_hh(exc)
                       and not (isinstance(exc, hh.HHError) and (exc.status == 409 or exc.status < 400)))
            surely_not = refused and after is None
            warning = self._mark(draft, "refused" if surely_not else "unknown", error=type(exc).__name__)
            if warning:
                exc.add_note(warning)
            self.svc._release(draft, exc, unclear=not surely_not)
            if surely_not or not isinstance(exc, Exception):
                raise
            raise Refused(self._unclear(hid, reason(exc))) from exc
        named = [str(i) for i in (answer.get("vacancy_ids") if isinstance(answer, dict) else None) or []]
        ids = named if status == 201 else []
        if not ids:                     # hh documents 201 with the ids: anything else is no clear yes
            self._mark(draft, "unknown", vacancy_ids=named or None, error=f"status {status}")
            self.svc._release(draft, RuntimeError(f"status {status}"), unclear=True)
            raise Refused(self._unclear(hid, f"hh answered {status} " + (f"and named vacancies {', '.join(named)}"
                                                                         if named else "without the ids of the vacancies")))
        out = {"published": True, "hh_draft_id": hid, "vacancy_ids": ids,
               "next": "Published. hh may show it after moderation; the vacancy ids are above."}
        warning = self._mark(draft, "published", vacancy_ids=ids)
        if warning:
            out["warning"] = warning
        return self.svc._log_done(draft, {"vacancy_ids": ids}, out)

    # ── a check by hand ───────────────────────────────────────────────────────

    async def publish_check_draft(self, hh_draft_id: str, vacancy_ids=None, unfit=None) -> dict:
        """A draft of a person's mark, after they looked in the hh account, that the publication of hh draft
        `hh_draft_id` with no clear answer went through (vacancy_ids: the vacancies they found, maybe none). «Not
        published» is no mark: it is publish_draft with retry_unknown."""
        hid = hh.seg(hh_draft_id)
        ids = _vacancy_ids(vacancy_ids)
        bad = [i for i in ids if not _VACANCY_ID.match(i)]
        if bad:
            raise Refused(f"Not hh vacancy ids: {', '.join(code(i) for i in bad)}. Pass the numbers from the hh account.")
        account = await self.client.account()
        row = self.state.publication(account["employer"], hid)
        if row is None or row["status"] not in ("unknown", "sending"):
            raise Refused(f"Draft {hid} has no publication with an unknown outcome here" + (
                ": it is published already" if row is not None and row["status"] == "published" else "")
                + ". Nothing to mark.")
        if row["status"] == "sending" and not self._stale(row):
            raise Refused(P.sending_refusal(hid, row["updated_at"], STALE_S))
        payload = {"hh_draft_id": hid, "vacancy_ids": ids}
        preview = {"name": row["name"], "attempt": row["attempt"], "employer_name": account["employer_name"],
                   "manager_name": account["manager_name"], "named": json.loads(row["vacancy_ids"] or "[]")}
        self._fits(Draft("", P.CHECK, "", payload, "", 0.0, preview), unfit)
        draft = self.svc.gate.draft(P.CHECK, payload, preview, account["employer"], account["manager"])
        return {"draft_id": draft.id, **payload, "preview": preview_text(draft), "expires_in_seconds": TTL_SECONDS,
                "next": "Show the person the preview as it is. When they confirm the vacancy is published, call "
                        "hh_vacancy_publish_check_confirm with the same draft_id, hh_draft_id and vacancy_ids; the "
                        "server asks them to approve it."}

    async def publish_check_confirm(self, draft_id: str, hh_draft_id: str, vacancy_ids, approve: Approve) -> dict:
        """Mark the publication published after the person approved it: only while the attempt the draft saw is the
        last one and still has no clear outcome."""
        payload = check_payload(hh_draft_id, vacancy_ids)

        async def mark(d: Draft) -> tuple[dict, dict]:
            hid, ids, now = d.payload["hh_draft_id"], d.payload["vacancy_ids"], self.svc._clock()
            if not self.state.publication_check(d.employer, hid, d.preview["attempt"], ids, now, now - STALE_S, d.id):
                raise Refused(f"The publication of draft {hid} is no longer the one this mark was made for: nothing was "
                              "marked. Call hh_vacancy_publish_draft to see where it stands.")
            kept = json.loads(self.state.publication(d.employer, hid)["vacancy_ids"] or "[]")
            return ({"vacancy_ids": kept}, {"marked_published": True, "hh_draft_id": hid, "vacancy_ids": kept,
                                            "next": "Marked as published: it is not published from here again."})
        return await self.svc._confirm(draft_id, P.CHECK, payload, approve, mark)

    # ── parts ────────────────────────────────────────────────────────────────

    async def _facts(self, account: dict, hid: str, unknown=None) -> tuple[dict, dict]:
        """What hh says now about publishing draft `hid` (and the hh draft itself), or Refused with what blocks it.
        unknown: the journal row of an unknown attempt this is a retry of — its evidence is part of the facts."""
        draft = await self.client.vacancy_draft(hid)
        blocked = P.blockers(draft, hid)
        if blocked:
            raise Refused("Not published: " + "; ".join(blocked) + ".")
        area, role = draft["areas"][0].get("id"), draft["professional_roles"][0].get("id")
        chosen = P.choose(await self.client.available_publications(area, role), draft)
        if isinstance(chosen, str):
            raise Refused("Not published: " + chosen + ".")
        found = P.facts(account, draft, *chosen, await self.client.vacancy_draft_duplicates(hid))
        short = P.short_of(found)
        if short:
            raise Refused("Not published: " + short + ".")
        found["warning"], found["evidence"] = [], None
        if unknown is not None:
            ev = await self._evidence(account, unknown)
            found["warning"], found["evidence"] = P.retry_warning(unknown["created_at"], ev), P.evidence_key(ev)
            found["evidence_ids"] = [v["id"] for v in ev["vacancies"] or []]
        if P.digest_of(await self.client.vacancy_draft(hid)) != found["draft_digest"]:      # read last, before POST
            raise Refused(f"Draft {hid} changed while it was being read: nothing was published. Make a new draft.")
        return found, draft

    def _stale(self, row) -> bool:
        return row["updated_at"] < self.svc._clock() - STALE_S

    def _may_publish(self, draft: Draft, hid: str, after: str | None) -> None:
        row = self.state.publication(draft.employer, hid)
        if row is not None and row["status"] == "published":
            raise Refused(f"Draft {hid} was published already: vacancies {', '.join(json.loads(row['vacancy_ids']))}. "
                          "Nothing was sent.")
        if row is not None and row["status"] in ("unknown", "sending") and row["attempt"] != after:
            raise Refused(f"The publication of draft {hid} is in an unknown state or being sent (hh gave no clear "
                          "answer to an attempt, or has not answered yet): nothing is sent until a person decides. Call "
                          "hh_vacancy_publish_draft to see the evidence.")
        if after and (row is None or not (row["status"] == "unknown" or row["status"] == "sending"
                                          and self._stale(row))):
            raise Refused(f"The publication of draft {hid} is no longer in the unknown state this retry was made for: "
                          "nothing was sent. Call hh_vacancy_publish_draft to see where it stands.")

    def _not_published(self, employer: str, hid: str) -> None:
        row = self.state.publication(employer, hid)
        if row is not None and row["status"] in ("sending", "unknown", "published"):
            raise Refused(f"Draft {hid} is published, being published or may have been: it is not changed from here. "
                          "Make a new draft (without hh_draft_id) for another vacancy.")

    @staticmethod
    def _new_once(draft: Draft) -> None:
        if draft.status == "unknown" and not draft.payload["hh_draft_id"]:
            raise Refused("An earlier confirmation of this draft got no clear answer from hh: the new draft may be in "
                          "the hh account already, and saving again would make a second one. Look at the drafts in "
                          "the hh account; to change one, make a new draft with its hh_draft_id.")

    async def _evidence(self, account: dict, row) -> dict:
        """What is known after an attempt with no clear answer: is the draft still on hh; the active vacancies with its
        name, of the manager signed in and of the one hh gives it to, created since the attempt. Each part is asked
        on its own; a part hh does not answer is reported as not checked — the refusal it goes into stands anyway."""
        hid = row["hh_draft"]
        ev: dict = {"draft": "present", "vacancies": None, "more": False}
        try:
            await self.client.vacancy_draft(hid)
        except hh.HHError as exc:
            ev["draft"] = "gone" if exc.status == 404 else f"hh {exc.status}"
        except Exception as exc:  # noqa: BLE001 - evidence only: the publication stays blocked
            ev["draft"] = reason(exc)
        managers = list(dict.fromkeys(m for m in (account["manager"], row["assignee"]) if m))
        try:
            items, page, pages = [], 0, 1
            while page < min(pages, EVIDENCE_PAGES):
                data = await self.client.manager_vacancies(managers, row["name"], page)
                items += data.get("items") or []
                pages, page = int(data.get("pages") or 0), page + 1
            ev["vacancies"], ev["more"] = P.since(items, row["created_at"]), pages > EVIDENCE_PAGES
        except Exception as exc:  # noqa: BLE001 - evidence only: the publication stays blocked
            ev["vacancies_error"] = reason(exc)
        return ev

    def _mark(self, draft: Draft, status: str, **fields) -> str | None:
        """The attempt after hh answered. If the journal fails here, the attempt stays unknown: never repeated."""
        try:
            self.state.publication_mark(draft.employer, draft.payload["hh_draft_id"], draft.id, status,
                                        self.svc._clock(), **fields)
        except sqlite3.Error as exc:
            return (f"The local journal could not record the outcome ({type(exc).__name__}); this draft is kept as "
                    "unknown, so it is not published from here again.")
        return None

    @staticmethod
    def _unclear(hid: str, why: str) -> str:
        return (f"hh gave no clear answer to the publication of draft {hid} ({why}): the vacancy may have been "
                "published. Its outcome is unknown, and it is not published again from here until a person decides: "
                "ask them to look at the vacancies in the hh account; hh_vacancy_publish_draft shows what is known.")

    @staticmethod
    def _fits(probe: Draft, unfit) -> None:
        """A preview the human would not see whole where they approve is refused now, not at the confirmation."""
        why = unfit(preview_text(_probe(probe))) if unfit else None
        if why:
            raise Refused(why)
