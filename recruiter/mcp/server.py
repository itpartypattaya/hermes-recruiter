"""MCP server over stdio: the recruiter tools for Claude, Codex, Kimi Code, Codewhale and other MCP clients.

Reads carry `readOnlyHint`. Every action a candidate sees is a pair: `*_draft` (read-only, stores the
request) and `*_confirm` (`destructiveHint`). The hint is not the safeguard: `*_confirm` acts only after the
human accepted the server's own question — in the client, if the owner enabled it, or else in the owner's
Telegram bot, if it is set up (recruiter.mcp.approval, recruiter.mcp.telegram); otherwise the server is read-only.

Assessment (criteria cards, fit, comparison, summary) uses the harness's own model: `recruiter_*_prepare` gives
it a task, `recruiter_submit` checks its answer and computes the score (recruiter.assess.service). A fit made for an
hh response keeps its score locally: `recruiter_score_queue` lists the responses still to score, `recruiter_matrix`
and `recruiter_shortlist` show the kept scores. Client versions of a resume (recruiter.cv.service) go the same way:
`recruiter_cv_prepare` → `recruiter_cv_submit`; `recruiter_cv_clean` is a cleanup made by the program alone.
"""

import asyncio
import time
from typing import Annotated

from mcp.server.elicitation import ElicitationResult
from mcp.server.mcpserver import Context, Elicit, MCPServer, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from recruiter import __version__, doctor
from recruiter.assess import Rejected
from recruiter.assess.service import Assessments
from recruiter.assess.scoring import ScoreError
from recruiter.assess.service import explain as explain_rejected
from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import ConfirmError
from recruiter.core.home import load_settings
from recruiter.core.locking import LockTimeout
from recruiter.core.scorecard import CardError
from recruiter.core.state import NewerSchema
from recruiter.cv.brand import BrandError
from recruiter.market.apify import ApifyError, Where
from recruiter.market.apify import from_settings as apify_from_settings
from recruiter.market.snapshot import MarketError, snapshot
from recruiter.boards.superjob.client import SJClient, SJConfig, SJError
from recruiter.verify.companies import VerifyError, verify
from recruiter.verify.references import ReferenceError_, References
from recruiter.cv.service import ClientVersions, CvError, ReleaseBlocked, resume_dirs, shortlist_file
from recruiter.vacancy import publish as vacancy
from recruiter.mcp import telegram as tg
from recruiter.mcp.approval import (SETTING, Approval, accepted, ask, client_identity, parse_clients, telegram_for,
                                    telegram_of)
from recruiter.service import (BATCH, BATCH_CHECK, MESSAGE, STAGE, STAGE_BATCH, RecruiterService, Refused,
                               batch_payload, check_payload, normalize_text, setup_guide_text, stage_batch_payload)
from recruiter.vacancy.service import check_payload as publication_check_payload

INSTRUCTIONS = """\
Recruiter tools for hh.ru (employer side). Reading vacancies, responses and resumes is free and safe.
Anything the candidate sees — a message, a change of stage of a response (a refusal included) — is a pair:
first the *_draft tool; show the human the candidate, the vacancy and the exact text or stage change; when the
human wants it done, call the *_confirm tool with the same values. The server then asks the human to approve
it — in this client, or with buttons in the human's own Telegram bot; nothing happens without that approval, and
a Telegram confirmation waits until the human presses a button. Where no confirmation channel is set up the
server is read-only: give the human the draft to act on in the hh account. Drafts live 10 minutes.
One text to many responses (a refusal to those not chosen, say) is a batch: hh_message_batch_draft with up to 20
negotiation_ids, then hh_message_batch_confirm — one approval for the whole list. If hh stops the batch (too many
requests, a candidate who must reply first), the result names the response and why; go on later by confirming the
same draft again, or after it expired by hh_message_batch_draft with the batch's operation — only what was not sent
goes out. Responses whose outcome is unclear are never sent again by the batch: the human checks them in hh.
Moving many responses to one stage — a refusal, with one polite message or without — is a stage batch:
hh_stage_batch_draft with up to 20 negotiation_ids, the hh action (from hh_response, e.g. discard_by_employer) and an
optional text, then hh_stage_batch_confirm — one approval; each response's stage changes first, then it gets the
message. When the human has checked in hh a response that waits for a check, record what they found with
hh_batch_check_draft → hh_batch_check_confirm (delivered: the message is in the chat; not_delivered: it is not —
then a new draft of the batch may send it again). Never mark it on your own guess.
Vacancies: write the text from the human's brief, check it with hh_vacancy_check (no network: a limit by age, sex
and the like is refused, as hh refuses it), see the publication types and packages with hh_vacancy_publications,
save it as a draft in the hh account (hh_vacancy_save_draft → hh_vacancy_save_confirm: candidates do not see it),
then publish that hh draft (hh_vacancy_publish_draft → hh_vacancy_publish_confirm: paid, candidates see it; the
preview shows the publication type, what is left of the quota and the duplicates hh found). A publication whose
outcome is unknown is never repeated until the human decides; hh_vacancy_publish_draft shows the evidence. If
the human found it published in hh, record it with hh_vacancy_publish_check_draft → hh_vacancy_publish_check_confirm;
if not, a retry is hh_vacancy_publish_draft with retry_unknown.
If hh tools fail with a sign-in or settings problem, call recruiter_doctor and follow recruiter_setup_guide.

Assessing candidates: a vacancy's criteria card is set by the human (recruiter_card, recruiter_card_save;
recruiter_card_prepare drafts one from the vacancy for the human to correct). recruiter_fit_prepare,
recruiter_pair_prepare and recruiter_summary_prepare give you a task: answer its prompt yourself with the JSON
it asks for and pass it to recruiter_submit with the task_id. The program checks every quote against the resume
and computes the score itself; show the human the report it returns. Age, gender, photo, family status and
nationality are never criteria.

Scoring responses: recruiter_score_queue lists the responses to a vacancy not yet scored under its card; for each,
recruiter_fit_prepare with its negotiation_id, answer, recruiter_submit — the score is kept. recruiter_matrix shows
the candidates × criteria table, sorted as the human asks; recruiter_shortlist writes the shortlist document.

Client versions of a resume (for a client of an agency): recruiter_cv_prepare (an hh resume_id, or a path to a
PDF, DOCX or TXT file in RECRUITER_HOME/inbox or a folder of RECRUITER_CV_DIRS; level L1 client version, L2 blind, L3 blind with employers generalised) gives you a task:
answer it and pass the JSON to recruiter_cv_submit, which checks every number against the resume and the level
(no contacts, no salary; at L2/L3 no name or age) and writes the PDF or DOCX. For a file at L2/L3 ask the human
what to hide (the name, the employers) and pass it as hide — never guess it. recruiter_cv_clean (L0) only removes
contacts, no model. Give the human the file path the tool returns."""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
LOCAL = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
DOWNLOAD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
CARD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)
# reads, but may start a paid run on the user's Apify account (recruiter_market with boards): not read-only
PAID = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)

# Refusals the model must read to act on (wrong draft, hh limit, sign-in lost): their text is safe by
# construction (no tokens, only hh codes). Anything else stays a generic "Error executing tool".
EXPLAINED = (ConfirmError, Refused, hh.HHError, hh.HHAuthError, hh.NoChatError, hh.StageActionError,
             hh.UnsafeId, hh.UnsafeURL, hh.VacancyWritesDisabled, LockTimeout, NewerSchema, CardError, ScoreError,
             CvError, ReleaseBlocked, BrandError, MarketError, VerifyError, ReferenceError_,
             SJError)


async def explained(coro):
    try:
        return await coro
    except Rejected as exc:                # an answer or a task the assessment checks refused, with what to do
        raise ToolError(explain_rejected(exc)) from exc
    except EXPLAINED as exc:
        raise ToolError(str(exc)) from exc
    except OSError as exc:                 # network failures of aiohttp and timeouts are OSError
        raise ToolError(f"Network or file error ({type(exc).__name__}); try again.") from exc


def decided(answer: bool, shown: dict[str, list[str]], draft_id: str):
    """The human's answer, already collected by the resolver, in the shape the service asks for. The service builds
    the preview again when it acts, and a yes holds only when every preview the forms showed for this draft since the
    last yes is that one: the answer does not say which form it came from, and a batch's list may change between
    forms. A yes clears what was shown; a no keeps it."""
    async def approve(draft, preview: str) -> bool:
        seen = shown.pop(draft_id, []) if answer else shown.get(draft_id, [])
        return answer and bool(seen) and all(text == preview for text in seen)
    return approve


def approver(approval, ctx: Context, shown: dict[str, list[str]], draft_id: str):
    """The service's `approve`: the elicitation answer the resolver collected, held against the previews `shown`
    for the draft, or — when the resolver picked Telegram — a question to the owner's bot, asked after the service
    claimed the draft."""
    channel = telegram_of(approval)
    if channel is not None:
        name, version = client_identity(ctx)
        return channel.approver(f"{name} {version}".strip()[:60])
    return decided(accepted(approval), shown, str(draft_id))


def build_server(service: RecruiterService, confirm_clients: frozenset[str] = frozenset(),
                 telegram: tg.TelegramChannel | None = None) -> MCPServer:
    server = MCPServer(name="hermes-recruiter", version=__version__, instructions=INSTRUCTIONS)

    # Resolvers run before the confirm tools' bodies: they check the draft and ask the human in the client, or
    # pick the Telegram channel; async, so the SQLite handle stays on the event-loop thread. Every preview a form
    # showed is kept by draft id for the bodies (`decided`). In the newer protocol the client answers by repeating the
    # call: the resolver runs again, and its preview, not shown, must be the same as the one that was.
    shown: dict[str, list[str]] = {}

    async def show(draft_id: str, kind: str, payload: dict) -> str:
        text = await explained(service.preview(draft_id, kind, payload))
        shown.setdefault(str(draft_id), []).append(text)
        return text

    async def ask_message(draft_id: str, negotiation_id: str, text: str, ctx: Context) -> Elicit[Approval]:
        payload = {"negotiation_id": str(negotiation_id), "text": normalize_text(text)}
        return await ask(ctx, confirm_clients, lambda: show(draft_id, MESSAGE, payload), telegram)

    async def ask_stage(draft_id: str, negotiation_id: str, action: str, ctx: Context) -> Elicit[Approval]:
        payload = {"negotiation_id": str(negotiation_id), "action": action}
        return await ask(ctx, confirm_clients, lambda: show(draft_id, STAGE, payload), telegram)

    async def ask_batch(draft_id: str, negotiation_ids: list[str], text: str, ctx: Context) -> Elicit[Approval]:
        payload = batch_payload(negotiation_ids, text)
        return await ask(ctx, confirm_clients, lambda: show(draft_id, BATCH, payload), telegram)

    async def ask_stage_batch(draft_id: str, negotiation_ids: list[str], action: str, ctx: Context,
                              text: str = "") -> Elicit[Approval]:
        payload = stage_batch_payload(negotiation_ids, action, text)
        return await ask(ctx, confirm_clients, lambda: show(draft_id, STAGE_BATCH, payload), telegram)

    async def ask_batch_check(draft_id: str, operation: str, ctx: Context, delivered: list[str] | None = None,
                              not_delivered: list[str] | None = None) -> Elicit[Approval]:
        payload = check_payload(operation, delivered, not_delivered)
        return await ask(ctx, confirm_clients, lambda: show(draft_id, BATCH_CHECK, payload), telegram)

    async def ask_publish_check(draft_id: str, hh_draft_id: str, ctx: Context,
                                vacancy_ids: list[str] | None = None) -> Elicit[Approval]:
        payload = publication_check_payload(hh_draft_id, vacancy_ids)
        return await ask(ctx, confirm_clients, lambda: show(draft_id, vacancy.CHECK, payload), telegram)

    @server.tool(annotations=READ)
    async def hh_vacancies(page: int = 0) -> dict:
        """Active vacancies of the employer on hh.ru with response counters."""
        return await explained(service.vacancies(page))

    @server.tool(annotations=READ)
    async def hh_response_collections(vacancy_id: str) -> dict:
        """Collections (stages) of responses of a vacancy with counters: response, consider, phone_interview…"""
        return await explained(service.collections(vacancy_id))

    @server.tool(annotations=READ)
    async def hh_responses(vacancy_id: str, collection: str = "response", page: int = 0, per_page: int = 20) -> dict:
        """Responses of a vacancy in one collection: candidate, resume id, age if given, experience, chat, actions.
        per_page: 1–50 (hh's largest page), default 20."""
        return await explained(service.responses(vacancy_id, collection, page, per_page))

    @server.tool(annotations=READ)
    async def hh_response(negotiation_id: str) -> dict:
        """One response: candidate, vacancy, current stage and the stage actions hh allows for it now."""
        return await explained(service.response(negotiation_id))

    @server.tool(annotations=READ)
    async def hh_resume(resume_id: str) -> dict:
        """Full resume as hh returns it to the employer (photo and download links left out)."""
        return await explained(service.resume(resume_id))

    @server.tool(annotations=DOWNLOAD)
    async def hh_resume_pdf(resume_id: str) -> dict:
        """Download the resume PDF into RECRUITER_HOME/cache/resumes (kept 30 days); returns the local path."""
        return await explained(service.resume_pdf(resume_id))

    async def ask_vacancy_save(draft_id: str, fields: dict, ctx: Context, hh_draft_id: str | None = None,
                               employer_service_id: str | None = None) -> Elicit[Approval]:
        payload = vacancy.save_payload(fields, hh_draft_id, employer_service_id)
        return await ask(ctx, confirm_clients, lambda: show(draft_id, vacancy.SAVE, payload), telegram)

    async def ask_vacancy_publish(draft_id: str, hh_draft_id: str, ctx: Context) -> Elicit[Approval]:
        payload = {"hh_draft_id": str(hh_draft_id)}
        return await ask(ctx, confirm_clients, lambda: show(draft_id, vacancy.PUBLISH, payload), telegram)

    @server.tool(annotations=READ)
    async def hh_dictionaries(names: list[str] | None = None) -> dict:
        """hh dictionaries (employment, schedule, experience…). Without names — the list of available ones."""
        return await explained(service.dictionaries(names))

    @server.tool(annotations=READ)
    async def hh_message_draft(negotiation_id: str, text: str) -> dict:
        """Prepare a message to the candidate in the chat of their response. Sends nothing.
        Show the result to the human; to send it, call hh_message_confirm."""
        return await explained(service.message_draft(negotiation_id, text))

    @server.tool(annotations=WRITE)
    async def hh_message_confirm(draft_id: str, negotiation_id: str, text: str,
                                 approval: Annotated[ElicitationResult[Approval], Resolve(ask_message)],
                                 ctx: Context) -> dict:
        """Send a drafted message. Pass exactly the draft_id, negotiation_id and text that hh_message_draft
        returned. The server asks the human to approve it (in this client or in their Telegram bot) and sends
        only on approval."""
        return await explained(service.message_confirm(draft_id, negotiation_id, text,
                                                       approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=READ)
    async def hh_stage_draft(negotiation_id: str, action: str) -> dict:
        """Prepare a change of stage of a response (e.g. consider, phone_interview, discard_by_employer).
        The candidate sees it. Changes nothing; show it to the human first."""
        return await explained(service.stage_draft(negotiation_id, action))

    @server.tool(annotations=WRITE)
    async def hh_stage_confirm(draft_id: str, negotiation_id: str, action: str,
                               approval: Annotated[ElicitationResult[Approval], Resolve(ask_stage)],
                               ctx: Context) -> dict:
        """Apply a drafted stage change. Pass exactly the draft_id, negotiation_id and action that
        hh_stage_draft returned. The server asks the human to approve it (in this client or in their Telegram
        bot) first."""
        return await explained(service.stage_confirm(draft_id, negotiation_id, action,
                                                     approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=READ)
    async def hh_message_batch_draft(negotiation_ids: list[str], text: str, ctx: Context,
                                     operation: str | None = None) -> dict:
        """Prepare one message to up to 20 candidates (their response ids). Sends nothing. Show the human the preview
        it returns; to send it, call hh_message_batch_confirm. operation: go on with a batch that stopped — what was
        sent or waits for a check is left out."""
        channel = telegram_for(ctx, confirm_clients, telegram)
        return await explained(service.message_batch_draft(negotiation_ids, text, operation,
                                                           unfit=channel.unfit if channel else None))

    @server.tool(annotations=WRITE)
    async def hh_message_batch_confirm(draft_id: str, negotiation_ids: list[str], text: str,
                                       approval: Annotated[ElicitationResult[Approval], Resolve(ask_batch)],
                                       ctx: Context) -> dict:
        """Send a drafted batch. Pass exactly the draft_id, negotiation_ids and text that hh_message_batch_draft
        returned. The server asks the human to approve the whole batch once (in this client or in their Telegram
        bot), then sends in order and stops at the first response hh does not take, saying which and why."""
        return await explained(service.message_batch_confirm(draft_id, negotiation_ids, text,
                                                             approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=READ)
    async def hh_stage_batch_draft(negotiation_ids: list[str], action: str, ctx: Context, text: str = "",
                                   operation: str | None = None) -> dict:
        """Prepare one stage change for up to 20 responses — an hh action from hh_response, e.g. discard_by_employer
        — with one message to them (text) or without. Changes nothing. Show the human the preview it returns; to do
        it, call hh_stage_batch_confirm. operation: go on with a batch that stopped — what is done or waits for a
        check is left out, a response whose stage changed keeps only its message."""
        channel = telegram_for(ctx, confirm_clients, telegram)
        return await explained(service.stage_batch_draft(negotiation_ids, action, text, operation,
                                                         unfit=channel.unfit if channel else None))

    @server.tool(annotations=WRITE)
    async def hh_stage_batch_confirm(draft_id: str, negotiation_ids: list[str], action: str,
                                     approval: Annotated[ElicitationResult[Approval], Resolve(ask_stage_batch)],
                                     ctx: Context, text: str = "") -> dict:
        """Run a drafted stage batch. Pass exactly the draft_id, negotiation_ids, action and text that
        hh_stage_batch_draft returned. The server asks the human to approve it once (in this client or in their
        Telegram bot); then each response's stage changes and, with a text, it gets the message — in order, stopping
        at the first response hh does not take or that moved, saying which and why."""
        return await explained(service.stage_batch_confirm(draft_id, negotiation_ids, action, text,
                                                           approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=READ)
    async def hh_batch_check_draft(operation: str, ctx: Context, delivered: list[str] | None = None,
                                   not_delivered: list[str] | None = None) -> dict:
        """Prepare marking responses of a batch that wait for a check, after the human looked at their chats in the
        hh account: delivered — the message is there (never sent again); not_delivered — it is not (a new draft of
        the batch may send it again). Only what the human said; changes nothing yet."""
        channel = telegram_for(ctx, confirm_clients, telegram)
        return await explained(service.batch_check_draft(operation, delivered, not_delivered,
                                                         unfit=channel.unfit if channel else None))

    @server.tool(annotations=CARD)
    async def hh_batch_check_confirm(draft_id: str, operation: str,
                                     approval: Annotated[ElicitationResult[Approval], Resolve(ask_batch_check)],
                                     ctx: Context, delivered: list[str] | None = None,
                                     not_delivered: list[str] | None = None) -> dict:
        """Record the marks of hh_batch_check_draft. Pass exactly its draft_id, operation, delivered and
        not_delivered. The server asks the human to approve them first."""
        return await explained(service.batch_check_confirm(draft_id, operation, delivered, not_delivered,
                                                           approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=LOCAL)
    async def hh_vacancy_check(fields: dict) -> dict:
        """Check a vacancy before it goes to hh, without the network. fields: name, description (text or hh's HTML),
        area_id, professional_role_id, salary {from, to, currency, gross}, key_skills [..], experience_id,
        employment_form_id, work_format_ids [..]. Returns ok, problems (they block a draft) and warnings."""
        return service.vacancy.check(fields)

    @server.tool(annotations=READ)
    async def hh_vacancy_publications(area_id: str, professional_role_id: str) -> dict:
        """The publication types (Стандарт, …) the employer can use for this region and role: how many publications
        of each are left, and the packages (employer_service_id) with their counts and whether they can be spent
        here. hh's API gives no prices."""
        return await explained(service.vacancy.publications(area_id, professional_role_id))

    @server.tool(annotations=READ)
    async def hh_vacancy_save_draft(fields: dict, ctx: Context, hh_draft_id: str | None = None,
                                    employer_service_id: str | None = None) -> dict:
        """Prepare saving a vacancy as a draft in the hh account (hh_draft_id: change that hh draft instead of making
        a new one; employer_service_id: the package to publish it with, from hh_vacancy_publications). Checks it
        first; sends nothing. Show the human the preview; to save it, call hh_vacancy_save_confirm."""
        channel = telegram_for(ctx, confirm_clients, telegram)
        return await explained(service.vacancy.save_draft(fields, hh_draft_id, employer_service_id,
                                                          unfit=channel.unfit if channel else None))

    @server.tool(annotations=WRITE)
    async def hh_vacancy_save_confirm(draft_id: str, fields: dict,
                                      approval: Annotated[ElicitationResult[Approval], Resolve(ask_vacancy_save)],
                                      ctx: Context, hh_draft_id: str | None = None,
                                      employer_service_id: str | None = None) -> dict:
        """Save a drafted vacancy in the hh account. Pass exactly the draft_id, fields, hh_draft_id and
        employer_service_id that hh_vacancy_save_draft returned. The server asks the human to approve it first.
        Publishes nothing; candidates do not see a draft."""
        return await explained(service.vacancy.save_confirm(draft_id, fields, hh_draft_id, employer_service_id,
                                                            approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=READ)
    async def hh_vacancy_publish_draft(hh_draft_id: str, ctx: Context, retry_unknown: bool = False) -> dict:
        """Prepare the paid publication of an hh vacancy draft. Sends nothing. The preview shows the vacancy, the
        account, the publication type, what is left of the quota and the duplicates hh found; show it to the human.
        A draft published from here already returns its vacancy ids. retry_unknown: only when an earlier attempt got
        no clear answer and the human checked hh and said it was not published; not sooner than two minutes after
        that attempt (the refusal names the time)."""
        channel = telegram_for(ctx, confirm_clients, telegram)
        return await explained(service.vacancy.publish_draft(hh_draft_id, retry_unknown,
                                                             unfit=channel.unfit if channel else None))

    @server.tool(annotations=WRITE)
    async def hh_vacancy_publish_confirm(draft_id: str, hh_draft_id: str,
                                         approval: Annotated[ElicitationResult[Approval], Resolve(ask_vacancy_publish)],
                                         ctx: Context) -> dict:
        """Publish a drafted vacancy on hh (paid; candidates see it). Pass exactly the draft_id and hh_draft_id that
        hh_vacancy_publish_draft returned. The server asks the human to approve it, reads the draft, the quota and
        the duplicates again and publishes only if nothing changed."""
        return await explained(service.vacancy.publish_confirm(draft_id, hh_draft_id,
                                                               approver(approval, ctx, shown, draft_id)))

    @server.tool(annotations=READ)
    async def hh_vacancy_publish_check_draft(hh_draft_id: str, ctx: Context,
                                             vacancy_ids: list[str] | None = None) -> dict:
        """Prepare marking a publication with an unknown outcome as published, after the human found it in the hh
        account (vacancy_ids: the vacancies they found, if they have the numbers). Changes nothing yet. If the human
        found it not published, use hh_vacancy_publish_draft with retry_unknown instead."""
        channel = telegram_for(ctx, confirm_clients, telegram)
        return await explained(service.vacancy.publish_check_draft(hh_draft_id, vacancy_ids,
                                                                   unfit=channel.unfit if channel else None))

    @server.tool(annotations=CARD)
    async def hh_vacancy_publish_check_confirm(draft_id: str, hh_draft_id: str,
                                               approval: Annotated[ElicitationResult[Approval],
                                                                   Resolve(ask_publish_check)],
                                               ctx: Context, vacancy_ids: list[str] | None = None) -> dict:
        """Record the mark of hh_vacancy_publish_check_draft. Pass exactly its draft_id, hh_draft_id and vacancy_ids.
        The server asks the human to approve it first; then nothing is published from that hh draft again."""
        return await explained(service.vacancy.publish_check_confirm(draft_id, hh_draft_id, vacancy_ids,
                                                                     approver(approval, ctx, shown, draft_id)))

    async def assessing(method: str, *args, **kwargs):
        # The state is opened inside the coroutine, so a broken database is explained like any other refusal.
        return await getattr(Assessments(service.client, service.state), method)(*args, **kwargs)

    @server.tool(annotations=READ)
    async def recruiter_card(vacancy_id: str, version: int | None = None) -> dict:
        """The criteria card of a vacancy (the latest version, or the one given) with its version history; without a
        card, the role templates to start from. Cards are kept per hh employer account, locally."""
        return await explained(assessing("card", vacancy_id, version))

    @server.tool(annotations=CARD)
    async def recruiter_card_save(vacancy_id: str, card: dict | None = None, edits: list[dict] | None = None,
                                  note: str | None = None) -> dict:
        """Save the criteria card of a vacancy as the human set it; every save is a new version. Pass either
        `card` — {"title", "instructions", "criteria": [{"id": "snake_case", "label", "kind": "knockout" |
        "required" | "preferred" | "red_flag", "weight": 1-100 (required and preferred only), "hint",
        "basis" (knockout only: location, work_permit, license, experience, education, language, schedule,
        salary, other)}]} — or `edits` to the latest version: {"op": "add", "criterion": {...}},
        {"op": "update", "id", "set": {...}}, {"op": "remove", "id"}, {"op": "title" | "instructions", "text"}.
        Age, gender, photo, family status and nationality are refused as criteria. Local only: hh is not touched."""
        return await explained(assessing("card_save", vacancy_id, card, edits, note))

    @server.tool(annotations=READ)
    async def recruiter_card_prepare(vacancy_id: str, template: str | None = None) -> dict:
        """A task for you: draft a criteria card from the hh vacancy (optionally from a role template listed by
        recruiter_card). Answer the prompt and pass the JSON to recruiter_submit; the result is a proposal the
        human corrects before recruiter_card_save."""
        return await explained(assessing("prepare", "card", vacancy_id=vacancy_id, template=template))

    @server.tool(annotations=READ)
    async def recruiter_fit_prepare(negotiation_id: str | None = None, vacancy_id: str | None = None,
                                    resume_id: str | None = None) -> dict:
        """A task for you: judge a resume against the saved criteria card of the vacancy, criterion by criterion,
        with verbatim quotes. Pass negotiation_id (an hh response: its resume and vacancy are used, and the score is
        kept for recruiter_matrix), or vacancy_id and resume_id. Answer the prompt and pass the JSON to
        recruiter_submit."""
        return await explained(assessing("prepare", "fit", negotiation_id=negotiation_id, vacancy_id=vacancy_id,
                                         resume_id=resume_id))

    @server.tool(annotations=READ)
    async def recruiter_pair_prepare(resume_a_id: str, resume_b_id: str) -> dict:
        """A task for you: compare two resumes side by side, without a score and without naming who is better.
        Answer the prompt and pass the JSON to recruiter_submit."""
        return await explained(assessing("prepare", "pair", resume_a_id=resume_a_id, resume_b_id=resume_b_id))

    @server.tool(annotations=READ)
    async def recruiter_summary_prepare(resume_id: str, vacancy_id: str | None = None) -> dict:
        """A task for you: a grounded summary of a candidate (who, strengths, risks, questions), in the light of the
        vacancy's criteria card when vacancy_id is given. Answer the prompt and pass the JSON to recruiter_submit."""
        return await explained(assessing("prepare", "summary", resume_id=resume_id, vacancy_id=vacancy_id))

    @server.tool(annotations=CARD)
    async def recruiter_submit(task_id: str, answer: dict | str) -> dict:
        """Your answer to a task from a recruiter_*_prepare tool: the JSON object it asked for. The program checks
        it (the task, the criteria, every quote against the resume) and returns the report with the score it
        computed; the score of a fit prepared for an hh response is kept locally. A refusal lists what to fix —
        then submit the whole corrected answer again."""
        return await explained(assessing("submit", task_id, answer))

    @server.tool(annotations=READ)
    async def recruiter_score_queue(vacancy_id: str, collection: str = "response", limit: int = 20,
                                    retry_failed: bool = False) -> dict:
        """The responses to a vacancy not yet scored under the latest version of its criteria card (the whole hh
        list of the collection is read). Score each with recruiter_fit_prepare(negotiation_id) and recruiter_submit.
        Responses that could not be scored (resume gone from hh) are listed apart; retry_failed lists them again."""
        return await explained(assessing("score_queue", vacancy_id, collection, limit, retry_failed))

    @server.tool(annotations=READ)
    async def recruiter_matrix(vacancy_id: str, sort: str = "score", order: str | None = None,
                               card_version: int | None = None) -> dict:
        """The kept scores of a vacancy's responses as a table «candidates × criteria» of one card version (the
        latest by default). sort: score (default; without a score after, knock-outs last), date, experience, age;
        order: asc or desc (each sort has its own default). Age is shown only when sorting by it."""
        return await explained(assessing("matrix", vacancy_id, sort, order, card_version))

    @server.tool(annotations=READ)
    async def recruiter_shortlist(vacancy_id: str, negotiation_ids: list[str] | None = None, top: int | None = None,
                                  card_version: int | None = None, format: str | None = None) -> dict:
        """The shortlist document (Markdown) of a vacancy: the responses named in negotiation_ids, in that order,
        or the top by score without knock-outs (5 by default): criteria with explanations, verdict, interview
        questions. No contacts and no age. format pdf or docx also writes it as a file in the brand of
        RECRUITER_HOME/brand (released only without a candidate's contact)."""
        async def make():
            out = await assessing("shortlist", vacancy_id, negotiation_ids, top, card_version)
            if format:
                out["file"] = str(shortlist_file(out["document"], service.cfg.home,
                                                 f"shortlist-{hh.seg(vacancy_id)}-v{out['card_version']}",
                                                 str(format).lower(), time.time()))
                out["next"] = "Give the human the file; it holds no contacts and no age."
            return out
        return await explained(make())

    async def versions(method: str, *args, **kwargs):
        home = service.cfg.home
        dirs = resume_dirs(home, load_settings(home).get("RECRUITER_CV_DIRS", ""))
        return await getattr(ClientVersions(service.client, service.state, home, dirs=dirs), method)(*args, **kwargs)

    @server.tool(annotations=READ)
    async def recruiter_cv_prepare(resume_id: str | None = None, path: str | None = None, level: str = "L1",
                                   vacancy_id: str | None = None, hide: list[str] | None = None,
                                   alias: str = "A") -> dict:
        """A task for you: the client version of a resume — from an hh resume (resume_id) or a local file (path:
        PDF, DOCX, TXT). level: L1 client version (no contacts, no salary), L2 blind («Кандидат A», no name, no
        age), L3 blind with employers generalised. vacancy_id: an hh vacancy to put the accents for. hide: for a
        file at L2/L3, what the human said to hide (the name, the employers), as written in the file. Answer the
        prompt and pass the JSON to recruiter_cv_submit."""
        return await explained(versions("prepare", resume_id=resume_id, path=path, level=level,
                                        vacancy_id=vacancy_id, hide=hide, alias=alias))

    @server.tool(annotations=CARD)
    async def recruiter_cv_submit(task_id: str, answer: dict | str, format: str = "pdf") -> dict:
        """Your answer to a recruiter_cv_prepare task. The program checks it (the task, every number against the
        resume, the level) and writes the file (pdf or docx) in the brand of RECRUITER_HOME/brand; the file is
        released only after its text passed the same checks. A refusal lists what to fix — submit the whole
        corrected answer again."""
        return await explained(versions("submit", task_id, answer, format))

    @server.tool(annotations=CARD)
    async def recruiter_cv_clean(resume_id: str | None = None, path: str | None = None, format: str = "pdf") -> dict:
        """L0: the resume as it is without the candidate's contacts (and the photo), made by the program alone —
        no model, no brand. From an hh resume (resume_id) or a local file (path)."""
        return await explained(versions("clean", resume_id=resume_id, path=path, format=format))

    @server.tool(annotations=PAID)
    async def recruiter_market(text: str, area_id: str | None = None, trudvsem_region: str | None = None,
                               boards: list[str] | None = None, avito_city: str | None = None,
                               rabota_region_id: int | None = None, abroad_location: str | None = None,
                               indeed_country: str | None = None, apify_limit: int | None = None) -> dict:
        """The market for a role: similar vacancies on hh.ru (the public search, area_id — an hh area) and on «Работа
        России» (open data; trudvsem_region — its 13-digit region code), with pay ranges computed by the program —
        medians and quartiles of «от» and «до», monthly roubles only (abroad: monthly, per currency) — and the
        employers that post most. Listings, not wages.
        boards — only when the human asks for them: avito, rabota (rabota.ru), linkedin, indeed (roles abroad), hh
        (only for a user with no hh sign-in: hh's terms forbid collecting from the site). They run on the user's own
        Apify account (APIFY_TOKEN), each a pinned actor, up to apify_limit listings (default 50, max 200) and a
        money cap per run; each run costs Apify credit — tell the human before. avito_city: as in an Avito address
        (moskva, rostov-na-donu; default all); rabota_region_id: a rabota.ru region number; abroad_location: «Berlin,
        Germany»; indeed_country: two letters (default us)."""
        try:
            account = apify_from_settings(load_settings(service.cfg.home).get)
        except ApifyError as exc:
            raise ToolError(str(exc)) from None
        where = Where(avito_city=avito_city or "all", rabota_region=rabota_region_id, abroad=abroad_location,
                      indeed_country=(indeed_country or "us").lower(), hh_area=area_id)
        return await explained(snapshot(service.client, text, area_id, trudvsem_region, boards=boards or (),
                                        apify=account, where=where, limit=apify_limit))

    @server.tool(annotations=READ)
    async def recruiter_verify_companies(resume_id: str | None = None, jobs: list[dict] | None = None) -> dict:
        """Check the employers of a resume in the Russian register of companies (DaData, the user's
        RECRUITER_DADATA_KEY): an hh resume (resume_id), or the places of work the human confirmed for a file (jobs:
        [{"company", "period": "03.2018 — 05.2024", "inn"?, "city"?}]). Only company names and INN go out. A reference, not a
        verdict: «расхождение» only for an INN/OGRN the human gave."""
        key = load_settings(service.cfg.home).get("RECRUITER_DADATA_KEY", "")
        return await explained(verify(service.client, key, resume_id, jobs))

    def refs():
        return References(service.client, service.state)

    @server.tool(annotations=CARD)
    async def recruiter_reference_consent(referee: str, purpose: str, evidence: str, resume_id: str | None = None,
                                          label: str | None = None, organization: str | None = None) -> dict:
        """Record that the candidate agreed to have this referee asked — only after the human says so: what for
        (purpose) and how the candidate agreed (evidence: «согласие в чате hh 05.12», «по телефону»). The candidate:
        resume_id (hh) or label (a candidate from a file). Without it no request is drafted and no answer noted."""
        return await explained(refs().consent(referee, purpose, evidence, resume_id, label, organization))

    @server.tool(annotations=READ)
    async def recruiter_reference_request(referee: str, resume_id: str | None = None,
                                          label: str | None = None) -> dict:
        """A draft of the reference request to a referee the candidate agreed to have asked, for the purpose of
        that consent. The human adds the candidate's name and sends it."""
        return await explained(refs().request(referee, resume_id, label))

    @server.tool(annotations=CARD)
    async def recruiter_reference_note(referee: str, text: str, resume_id: str | None = None,
                                       label: str | None = None) -> dict:
        """Note a referee's answer as the human tells it; a candidate summary shows it apart, dated, «со слов
        рекомендателя». Kept 180 days at most."""
        return await explained(refs().note(referee, text, resume_id, label))

    @server.tool(annotations=READ)
    async def recruiter_references(resume_id: str | None = None, label: str | None = None) -> dict:
        """The consents and noted answers kept for a candidate."""
        return await explained(refs().show(resume_id, label))

    @server.tool(annotations=CARD)
    async def recruiter_reference_delete(resume_id: str | None = None, label: str | None = None,
                                         referee: str | None = None) -> dict:
        """Delete what is kept about a candidate's references (all, or one referee): when hiring ends or the
        candidate withdraws the consent."""
        return await explained(refs().delete(resume_id, label, referee))

    async def superjob(method: str, *args):
        async with SJClient(SJConfig.load(service.cfg.home)) as sj:
            return await getattr(sj, method)(*args)

    @server.tool(annotations=READ)
    async def sj_vacancies(page: int = 0) -> dict:
        """SuperJob (experimental, read only): the vacancies of the signed-in user, all but archived — a page of 50,
        with resumes_all / resumes_new (all and new responses). complete is false when more pages follow, null when
        SuperJob did not say; SuperJob gives no more than 500 items of a list (warning says how many are cut)."""
        return await explained(superjob("vacancies", page))

    @server.tool(annotations=READ)
    async def sj_responses(vacancy_id: str, page: int = 0, since: str | None = None,
                           until: str | None = None) -> dict:
        """SuperJob (experimental, read only): the responses candidates sent to a vacancy — candidate, title, town,
        date of the response, is_new, cover letter; no contacts. A page of 50. Only responses within a window of days
        (YYYY-MM-DD, UTC, both included): the last 90 days unless since / until are given; the answer names it in
        window. SuperJob gives no more than 500 items of a list: narrow the window to read past them."""
        return await explained(superjob("responses", vacancy_id, page, since, until))

    @server.tool(annotations=READ)
    async def sj_resume(resume_id: str) -> dict:
        """SuperJob (experimental, read only): a resume without its contacts and photo. Paid contact opening is
        never called."""
        return await explained(superjob("resume", resume_id))

    @server.tool(annotations=LOCAL)
    async def recruiter_doctor() -> str:
        """Check the setup: data folder, hh settings, sign-in, access to hh, how writes are confirmed. Read-only."""
        ok, lines = await asyncio.to_thread(doctor.run, service.cfg, None, confirm_clients)
        return "\n".join(lines)

    @server.tool(annotations=LOCAL)
    def recruiter_setup_guide() -> str:
        """Step-by-step guide (Russian) to register an hh.ru app and sign in; walk the user through it."""
        return setup_guide_text()

    return server


def main() -> int:
    cfg = HHConfig.load()
    settings = load_settings(cfg.home)
    try:
        telegram = tg.from_settings(settings)
    except tg.SettingsError:
        telegram = None            # recruiter_doctor names the setting to fix; writes stay off meanwhile
    build_server(RecruiterService(cfg), parse_clients(settings.get(SETTING, "")), telegram).run("stdio")
    return 0
