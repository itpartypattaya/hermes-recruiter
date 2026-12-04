"""An assessment task given to a model, and the binding of its answer to the task.

prepare_*() builds the prompt and a Task: the kind, the version of the prompt template, the card version it was
built for, the sha256 of every source text. The task id is a digest of all that, so the same input gives the same
task. The task (without any source text) is stored under the employer account (State.insert_task); an answer is
accepted only for a task issued under the same account, against the same card version and the same source
texts, and it must repeat the task id. A model that answers a task for another candidate, or after the resume
changed, is refused instead of scored.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass

from recruiter.assess import Rejected
from recruiter.assess.source import Source
from recruiter.core.state import State


@dataclass(frozen=True)
class Task:
    id: str
    kind: str                     # fit | pair | summary | card
    prompt_version: str
    sources: dict                 # role → {"ref": ..., "digest": sha256 of the text}
    card: dict | None = None      # {"vacancy": ..., "version": ..., "digest": ...} for a fit or a summary
    negotiation: str | None = None  # the hh response a fit scores: its score is kept (recruiter.assess.scoring)

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "prompt_version": self.prompt_version, "sources": self.sources,
                "card": self.card, "negotiation": self.negotiation}

    @classmethod
    def from_dict(cls, data: dict) -> Task:
        return cls(id=data["id"], kind=data["kind"], prompt_version=data["prompt_version"], sources=data["sources"],
                   card=data.get("card"), negotiation=data.get("negotiation"))


@dataclass(frozen=True)
class Prepared:
    task: Task
    prompt: str


def new_task(kind: str, prompt_version: str, sources: list[Source], card: dict | None = None,
             negotiation: str | None = None) -> Task:
    body = {"kind": kind, "prompt_version": prompt_version, "card": card,
            "sources": {s.role: {"ref": s.ref, "digest": s.digest} for s in sources}}
    if negotiation is not None:      # a task bound to a response is another task than the same resume alone
        body["negotiation"] = negotiation
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return Task(id=hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24], **body)


def issue(state: State, employer: str, task: Task, now: float | None = None) -> None:
    state.insert_task(employer, task.id, task.kind, task.to_dict(), time.time() if now is None else now)


def load(state: State, employer: str, task_id: str, kind: str | None = None) -> Task:
    """The task issued under this employer account, or Rejected: an answer without a prepared task is not taken.
    kind None: a task of any kind (the task itself says what it is)."""
    row = state.get_task(employer, task_id) if isinstance(task_id, str) else None
    if row is None or (kind is not None and row["kind"] != kind):
        raise Rejected("unknown_task", f"No {kind or 'assessment'} task {task_id!r} was prepared under this account: "
                                       "prepare it first.")
    return Task.from_dict(json.loads(row["payload"]))


def bind(task: Task, kind: str, sources: list[Source], card: dict | None = None) -> dict[str, Source]:
    """The sources by role, checked against the task: the same roles, the same documents (two resumes stripped of
    names can have the same text, so the id counts too), the same texts, the same card version."""
    if task.kind != kind:
        raise Rejected("wrong_task", f"Task {task.id} is a {task.kind} task, not {kind}.")
    by_role = {s.role: s for s in sources}
    if set(by_role) != set(task.sources):
        raise Rejected("wrong_task", f"Task {task.id} was prepared for {sorted(task.sources)}, not {sorted(by_role)}.")
    for role, ref in task.sources.items():
        if by_role[role].ref != ref["ref"]:
            raise Rejected("wrong_task", f"Task {task.id} was prepared for {ref['ref']} as {role}, "
                                         f"not {by_role[role].ref}.")
        if by_role[role].digest != ref["digest"]:
            raise Rejected("stale_task", f"The {role} changed since task {task.id} was prepared: prepare it again.")
    if task.card != card:
        raise Rejected("stale_task", f"Task {task.id} was prepared for another version of the criteria card: "
                                     "prepare it again.")
    return by_role


def check_echo(summary: dict, task: Task, kind: str) -> list[str]:
    """The answer must name the task it answers."""
    errors = []
    if summary.get("kind") != kind:
        errors.append(f"kind must be {kind}")
    if summary.get("task_id") != task.id:
        errors.append(f"task_id must be {task.id}: copy it from the task")
    return errors
