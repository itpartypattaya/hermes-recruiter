"""A fake Hermes for the Hermes shell: the plugin API it uses, with the rules of Hermes 0.23.6.

- The plugin is loaded the way Hermes loads it: the repo root's `__init__.py` from its directory, under a
  `hermes_plugins.*` name, then `register(ctx)`.
- `credentialed_provider_request` (hermes_cli.plugin_provider_requests) refuses a caller that is not the
  plugin's own file: Hermes finds the plugin by the nearest calling frame inside its plugins directory, and
  the `recruiter` package may be installed outside it, so only the root `__init__.py` counts here (a call
  from `recruiter/…` or the bare helper handed to a thread is refused, as it would be in a real install). It
  refuses any origin but https://api.hh.ru, raises ProviderNotSignedIn when there is no sign-in, attaches the
  token itself and drops an Authorization header the plugin tried to set. It is synchronous, like the real
  one, and must not be called on a thread that runs an event loop.
- A tool call goes as in tools/calls.py: each call has its own `tool_call_id`, which the hooks get and which
  Hermes binds (approval.context `_approval_tool_call_id`) for the approval gate and the handler;
  `pre_tool_call` hooks → block | approve | nothing; an approve goes to the approval gate: YOLO / approvals
  off → approved without a person and without hooks; a saved "session"/"always" answer for the same pattern
  key → approved without a person and without hooks; otherwise the person is asked and
  `post_approval_response` fires with `plugin_rule:<rule key>`, the raw answer and the bound `tool_call_id`;
  only once/session/always (after Hermes's normalization) let the call through. Then the handler runs with
  `task_id` and `session_id`, an async one on its own event loop in a worker thread that carries the context.
- `hermes_cli.plugin_oauth.OAuthClient` has `refresh_margin_seconds` only when `margin_supported` (0.23.6:
  no).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import dataclasses
import importlib.util
import itertools
import json
import sys
import types
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

from recruiter.boards.hh import client as C

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_FILE = ROOT / "__init__.py"
CONSENT = {"once", "session", "always"}
TOOL_CALL_ID: contextvars.ContextVar[str] = contextvars.ContextVar("approval_tool_call_id", default="")
ALIASES = {"approve": "once", "approved": "once", "allow": "once"}


class ProviderNotSignedIn(RuntimeError):
    pass


class AuthError(RuntimeError):
    def __init__(self, message, *, provider=None, code=None):
        super().__init__(message)
        self.provider = provider
        self.code = code


class ProviderResponse:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body


def _plugin_caller() -> Path | None:
    """The file of the nearest frame in this repo above the helper (the helper's own frame excluded)."""
    frame = sys._getframe(2)
    while frame is not None:
        path = Path(frame.f_code.co_filename).resolve()
        if path.is_relative_to(ROOT):
            return path
        frame = frame.f_back
    return None


class FakeHermes:
    def __init__(self, hh, home: Path):
        self.hh = hh
        self.home = home
        self.secrets = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret",
                        "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
        self.secrets_read: set[str] = set()            # names the plugin asked agent.secret_scope for
        self.session_env: dict[str, str] = {}          # HERMES_SESSION_* bound for the turn
        self.policy_source = "cli"                     # creation label of a local session
        self.settings: dict = {}                       # plugins.entries.hermes-recruiter.settings
        self.signed_in = True
        self.sign_in_error: Exception | None = None    # raised by the resolver instead of a token
        self.requests: list[dict] = []                 # what the plugin asked Hermes to send
        self.yolo = False
        self.margin_supported = False                  # Hermes 0.23.6 has no refresh_margin_seconds
        self.redirect_flag_supported = False           # nor send_redirect_uri (closed NousResearch/hermes-agent#166810)
        self.answer_call_id: str | None = None         # tool_call_id the approval hook gets; None: the bound one
        self._calls = itertools.count(1)
        self.saved: set[str] = set()                   # pattern keys a "session"/"always" answer saved
        self.asked: list[str] = []                     # what the person saw
        self.human = "once"                            # the person's raw answer, or a callable(message)
        self.tools: dict[str, tuple[object, bool]] = {}
        self.hooks: dict[str, list] = {}
        self.aux_tasks: dict[str, dict] = {}            # ctx.register_auxiliary_task: key → entry
        self.model = None                               # ctx.llm's model: callable(messages) → text, or an exception
        self.llm_calls: list[dict] = []                 # what the plugin asked ctx.llm
        self.posted: list[str] = []                     # ctx.post_message: what the plugin posted to the chat
        self.post_error = ""                            # a post refused with this error ("" — the gateway takes it)
        self.can_post = True                            # False: a Hermes before 0.23.6, no ctx.post_message
        self.module = None

    # ── Hermes modules the plugin imports ─────────────────────────────────────

    def install(self, testcase) -> None:
        modules = {}

        def package(name, **attrs):
            module = types.ModuleType(name)
            module.__path__ = []
            module.__dict__.update(attrs)
            modules[name] = module

        def module(name, **attrs):
            mod = types.ModuleType(name)
            mod.__dict__.update(attrs)
            modules[name] = mod

        for name in ("hermes_cli", "agent", "gateway", "plugins", "hermes_plugins"):
            package(name)
        module("hermes_cli.plugin_provider_requests", ProviderNotSignedIn=ProviderNotSignedIn,
               ProviderResponse=ProviderResponse, credentialed_provider_request=self.credentialed_provider_request)
        module("hermes_cli.auth_constants", AuthError=AuthError)
        fields = [("id", str), ("token_url", str)] + ([("refresh_margin_seconds", int)] if self.margin_supported else [])
        fields += [("send_redirect_uri", bool)] if self.redirect_flag_supported else []
        module("hermes_cli.plugin_oauth", OAuthClient=dataclasses.make_dataclass("OAuthClient", fields, frozen=True))
        package("approval")
        module("approval.context", _approval_tool_call_id=TOOL_CALL_ID)
        module("agent.secret_scope", get_secret=self.get_secret)
        module("gateway.session_context", bound_session_env=lambda name: self.session_env.get(name, ""))
        module("gateway.session_policy",
               active_policy=lambda: types.SimpleNamespace(source=self.policy_source) if self.policy_source else None)
        module("plugins.plugin_storage", plugin_data_dir=self.plugin_data_dir)
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        testcase.addCleanup(patcher.stop)

    def get_secret(self, name, default=None):
        self.secrets_read.add(name)
        return self.secrets.get(name, default)

    def plugin_data_dir(self, name: str) -> Path:
        assert name == "hermes-recruiter", name
        path = self.home / "plugin-data" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def credentialed_provider_request(self, provider, method, url, *, json=None, headers=None, timeout=30.0):
        caller = _plugin_caller()
        if caller != PLUGIN_FILE:
            raise PermissionError("credentialed_provider_request must be called from an installed plugin's code "
                                  f"(nearest repo frame: {caller})")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("the synchronous helper was called on a thread that runs an event loop")
        if provider != "hh":
            raise ValueError(f"No signed-in requests for provider {provider!r}")
        parts = urlsplit(url)
        if (parts.scheme, parts.hostname, parts.port or 443) != ("https", "api.hh.ru", 443):
            raise PermissionError(f"Refusing to send the {provider} sign-in to {parts.hostname}")
        if self.sign_in_error is not None:
            raise self.sign_in_error
        if not self.signed_in:
            raise ProviderNotSignedIn("Not signed in to hh for plugin 'hermes-recruiter' in this Hermes profile. "
                                      "Run `hermes auth add hermes-recruiter:hh`.")
        sent = dict(headers or {})
        self.requests.append({"method": method, "path": parts.path, "params": dict(parse_qsl(parts.query)),
                              "headers": dict(sent), "json": json, "timeout": timeout})
        sent.pop("Authorization", None)
        sent["Authorization"] = f"Bearer {self.hh.valid_token}"
        status, body = self.hh.handle(method, f"{C.HH_BASE}{parts.path}", sent, dict(parse_qsl(parts.query)), json)
        if isinstance(body, bytes):
            raw = body
        else:
            raw = b"" if body is None else _json_bytes(body)
        return ProviderResponse(status, {}, raw)

    # ── the plugin, as Hermes loads it ────────────────────────────────────────

    def load(self):
        spec = importlib.util.spec_from_file_location("hermes_plugins.hermes_recruiter", PLUGIN_FILE,
                                                      submodule_search_locations=[str(ROOT)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module          # removed with the other fakes by the patcher
        spec.loader.exec_module(module)
        module.register(_Ctx(self))
        self.module = module
        return module

    # ── a tool call, as tools/calls.py runs it ─────────────────────────────────

    def call(self, name: str, args: dict, session_id: str = "s1", call_id: str | None = None,
             run: bool = True) -> dict | str | None:
        """One tool call. run=False: the hooks and the approval gate only, as when the turn breaks off before the
        handler runs."""
        call_id = call_id or f"call_{next(self._calls)}"
        directive = None
        for hook in self.hooks.get("pre_tool_call", []):
            result = hook(tool_name=name, args=dict(args), task_id="t1", session_id=session_id, tool_call_id=call_id,
                          turn_id="u1", api_request_id="", middleware_trace=[], conversation_id="")
            if isinstance(result, dict) and result.get("action") == "block" and result.get("message"):
                return {"blocked": result["message"]}
            if isinstance(result, dict) and result.get("action") == "approve" and directive is None:
                directive = result
        if directive is not None:
            token = TOOL_CALL_ID.set(call_id)          # Hermes binds the call's ids around the approval gate
            try:
                refused = self._gate(name, directive)
            finally:
                TOOL_CALL_ID.reset(token)
            if refused:
                return {"blocked": refused}
        return self.dispatch(name, args, session_id, call_id=call_id) if run else None

    def dispatch(self, name: str, args: dict, session_id: str = "s1", call_id: str = "") -> dict | str:
        """The handler alone: what another plugin's ctx.dispatch_tool or a skipped hook would run. `call_id`: the id
        Hermes binds while it runs ("" — none bound)."""
        handler, is_async = self.tools[name]
        token = TOOL_CALL_ID.set(call_id)
        try:
            if is_async:
                context = contextvars.copy_context()                 # Hermes: run_async carries the context
                with concurrent.futures.ThreadPoolExecutor(1) as pool:
                    out = pool.submit(context.run, lambda: asyncio.run(handler(
                        dict(args), task_id="t1", session_id=session_id, conversation_id=""))).result()
            else:
                out = handler(dict(args), task_id="t1", session_id=session_id)
        finally:
            TOOL_CALL_ID.reset(token)
        try:
            return json.loads(out)
        except ValueError:
            return out

    def _gate(self, tool_name: str, directive: dict) -> str | None:
        rule_key = directive.get("rule_key") or tool_name
        pattern_key = f"plugin_rule:{rule_key}"
        if self.yolo or pattern_key in self.saved:
            return None
        message = directive.get("message") or ""
        self.asked.append(message)
        raw = self.human(message) if callable(self.human) else self.human
        answered_call = TOOL_CALL_ID.get() if self.answer_call_id is None else self.answer_call_id
        for hook in self.hooks.get("post_approval_response", []):
            hook(command=f"<{tool_name}> (plugin approval rule)", description=message, pattern_key=pattern_key,
                 pattern_keys=[pattern_key], session_key="sk1", surface="cli", choice=raw, turn_id="u1",
                 tool_call_id=answered_call)
        choice = ALIASES.get(str(raw).strip().lower(), str(raw).strip().lower()) if isinstance(raw, str) else ""
        if choice not in CONSENT:
            return f"BLOCKED: Tool '{tool_name}' requires approval ({message}) — {raw}"
        if choice in ("session", "always"):
            self.saved.add(pattern_key)
        return None


class _Ctx:
    """The part of PluginContext the plugin uses."""

    def __init__(self, hermes: FakeHermes):
        self._h = hermes

    def get_config(self, key, default=None):
        return self._h.settings.get(key, default)

    def register_tool(self, name, toolset, schema, handler, check_fn=None, requires_env=None, is_async=False,
                      description="", emoji="", override=False, default_platforms=()):
        assert schema["name"] == name and toolset == "hermes-recruiter"
        self._h.tools[name] = (handler, is_async)

    def register_hook(self, hook_name, callback, *, hold_stream=False):
        self._h.hooks.setdefault(hook_name, []).append(callback)

    def register_auxiliary_task(self, key, *, display_name, description, defaults=None, inherit_from=None):
        """hermes_cli/plugins_aux_tasks.py of 0.23.6: alphanumerics and underscores, not a built-in key; the
        defaults are merged over Hermes's own (timeout 60)."""
        if not key or not all(c.isalnum() or c == "_" for c in key):
            raise ValueError(f"auxiliary task key {key!r} must contain only alphanumeric characters and underscores")
        if key in BUILTIN_AUX_TASKS:
            raise ValueError(f"auxiliary task {key!r} is reserved for a built-in task")
        self._h.aux_tasks[key] = {"display_name": display_name, "description": description,
                                  "defaults": {"provider": "auto", "model": "", "timeout": 60, **(defaults or {})}}

    @property
    def llm(self):
        return _Llm(self._h)

    def __getattr__(self, name):
        if name == "post_message" and self._h.can_post:
            return self._post_message
        raise AttributeError(name)

    def _post_message(self, text):
        """hermes_cli/plugin_messages.py `post` of 0.23.6: into the conversation of the bound session, only through
        the gateway; elsewhere a refused handle (ok False, error), never a raise."""
        h = self._h
        error = h.post_error or ("" if h.session_env.get("HERMES_SESSION_PLATFORM") else "no_conversation")
        if not error:
            h.posted.append(str(text))
        return types.SimpleNamespace(ok=not error, error=error or None, message_id=None if error else str(len(h.posted)))


BUILTIN_AUX_TASKS = {"vision", "compression", "approval", "mcp", "title_generation", "review", "memory_query_rewrite",
                     "tts_audio_tags", "voice_chat", "triage_specifier", "kanban_decomposer", "profile_describer",
                     "curator", "group_router"}


class _Llm:
    """agent/plugin_llm.py PluginLlm.acomplete of 0.23.6: the trust gate (no provider, model, agent or profile of
    the plugin's choosing without the operator's grant — none is granted here; a task only if this plugin
    registered it), then the user's model. PluginLlmTrustError is a PermissionError."""

    def __init__(self, hermes: FakeHermes):
        self._h = hermes

    async def acomplete(self, messages, *, provider=None, model=None, temperature=None, max_tokens=None,
                        timeout=None, agent_id=None, profile=None, purpose=None, task=None):
        for name, value in (("provider", provider), ("model", model), ("agent_id", agent_id), ("profile", profile)):
            if value is not None:
                raise PermissionError(f"plugin 'hermes-recruiter' may not choose the {name}")
        if task not in (None, "", "auto") and task not in self._h.aux_tasks:
            raise PermissionError(f"plugin 'hermes-recruiter' cannot route through auxiliary task {task!r}")
        entry = self._h.aux_tasks.get(task or "", {"defaults": {"timeout": 60}})
        self._h.llm_calls.append({"messages": [dict(m) for m in messages], "task": task, "purpose": purpose,
                                  "timeout": timeout if timeout is not None else entry["defaults"]["timeout"]})
        answer = self._h.model(messages) if callable(self._h.model) else self._h.model
        if isinstance(answer, BaseException):
            raise answer
        return types.SimpleNamespace(text=answer, provider="fake", model="fake-model")


def _json_bytes(body) -> bytes:
    return json.dumps(body, ensure_ascii=False).encode("utf-8")
