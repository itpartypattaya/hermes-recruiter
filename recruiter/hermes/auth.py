"""hh requests through Hermes's own sign-in (`client.Auth` for the Hermes shell).

Hermes owns the hh grant: `hermes auth add hermes-recruiter:hh` signs in (the `oauth:` entry `hh` of
plugin.yaml), the grant lives in the profile's auth store, Hermes refreshes it, and
`credentialed_provider_request("hh", ...)` attaches the bearer for api.hh.ru only and never follows a
redirect. This module never sees a token, never calls hh's token endpoint and keeps no token file.

The call itself is made by a function in the plugin's root `__init__.py` (`request` below): Hermes finds the
calling plugin by the file of the nearest frame inside its plugins directory, and the `recruiter` package
may be installed outside it. The helper is synchronous (httpx), so it runs in a worker thread; the thread
starts inside that function, never with the bare helper, which would leave no plugin frame on the stack.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from urllib.parse import urlencode

from recruiter.boards.hh import client as hh
from recruiter.boards.hh.client import REQUEST_TIMEOUT_S, HHAuthError

PROVIDER = "hh"                       # the `id` of the oauth: entry in plugin.yaml
SIGN_IN = "hermes auth add hermes-recruiter:hh"

# request(method, url, headers, json_body, timeout) -> (status, body bytes)
Request = Callable[[str, str, dict, object, float], tuple[int, bytes]]


class SignInUnavailable(hh.SignInDown):
    """Hermes could not get a token right now (its refresh failed on the network or at hh); the sign-in stays."""


class NotRouted(hh.NotRouted):
    """Hermes refused to send the request with the hh sign-in (a setup problem, not a refusal of hh)."""


class HermesAuth:
    def __init__(self, request: Request):
        self._request = request

    async def send(self, method: str, url: str, headers: dict, **kwargs) -> tuple[int, bytes]:
        params = kwargs.pop("params", None)
        body = kwargs.pop("json", None)
        if kwargs:
            raise TypeError(f"not supported through Hermes: {', '.join(sorted(kwargs))}")
        if params:
            url = f"{url}{'&' if '?' in url else '?'}{urlencode(params, doseq=True)}"
        try:
            return await asyncio.to_thread(self._request, method, url, dict(headers), body, float(REQUEST_TIMEOUT_S))
        except Exception as exc:  # noqa: BLE001 - every failure is translated, or raised as it is
            raise translated(exc) from None


def translated(exc: Exception) -> Exception:
    """A Hermes sign-in failure as the error the tools explain to the model; anything else as it is. Hermes
    builds these errors without the token, so their text is safe to show."""
    not_signed_in, auth_error = _hermes_errors()
    if isinstance(exc, not_signed_in):          # Hermes's text names the sign-in command
        hint = "" if SIGN_IN in str(exc) else f" Sign in: `{SIGN_IN}`."
        return HHAuthError(f"{exc}{hint} The person runs it in their own terminal, not in this chat.")
    if isinstance(exc, auth_error):
        code = str(getattr(exc, "code", "") or "")
        if code == "oauth_refresh_failed":
            return SignInUnavailable("Hermes could not renew the hh sign-in just now (oauth_refresh_failed); "
                                     "try again in a minute.")
        if code in ("oauth_client_id_missing", "oauth_client_secret_missing"):
            return HHAuthError("HH_CLIENT_ID or HH_CLIENT_SECRET is not set in this Hermes profile: add them to "
                               f"the profile's .env, then `{SIGN_IN}`.")
        return HHAuthError(f"hh refused the app's sign-in ({code or 'no code'}): check HH_CLIENT_ID and "
                           f"HH_CLIENT_SECRET, then `{SIGN_IN}`.")
    if isinstance(exc, PermissionError):
        return NotRouted(f"Hermes did not send the request with the hh sign-in: {exc}")
    if type(exc).__module__.split(".")[0] == "httpx":
        return ConnectionError(f"Network error ({type(exc).__name__})")
    return exc


def _hermes_errors() -> tuple[tuple[type, ...], tuple[type, ...]]:
    """(ProviderNotSignedIn, AuthError) of this Hermes; empty tuples (nothing matches) outside Hermes."""
    try:
        from hermes_cli.plugin_provider_requests import ProviderNotSignedIn
        not_signed_in: tuple[type, ...] = (ProviderNotSignedIn,)
    except ImportError:
        not_signed_in = ()
    try:
        from hermes_cli.auth_constants import AuthError
        auth_error: tuple[type, ...] = (AuthError,)
    except ImportError:
        auth_error = ()
    return not_signed_in, auth_error
