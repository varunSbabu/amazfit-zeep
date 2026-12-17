"""Serve the tools over HTTPS for clients that cannot spawn a local process
(the Claude and ChatGPT web and phone apps). Each person signs in with their
own Zepp account and reaches only that account.

There is no user table. Signing in to Zepp yields an API token that lasts
about 30 days; it is encrypted into the OAuth tokens handed to the person's
own assistant, and decrypted for the length of each request. The password is
used once and dropped. So the server has nothing to leak from disk, and a
restart (frequent on small hosts) signs nobody out.

The cost is that one connection cannot be revoked alone. Changing
ZEPP_SECRET_KEY ends all of them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio.to_thread
import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    ProviderTokenVerifier,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from . import auth, context, events, login_page
from .auth import Credential, LoginError
from .client import ZeppClient
from .vault import Throttle, Vault, b64

log = logging.getLogger("zepp_mcp.remote")

SCOPE = "zepp:read"

ACCESS_TTL = 3600
LOGIN_TTL = 900
CODE_TTL = 120
MIN_SECRET = 32

# People whose clients (and in-memory response caches) are kept warm.
MAX_WARM_CLIENTS = 32

RECONNECT = ("The Zepp sign-in for this connection has ended. Disconnect and "
             "reconnect the Zepp connector to sign in again.")

# (host, path, whether the path is a prefix)
_CALLBACKS = (
    ("claude.ai", "/api/mcp/auth_callback", False),
    ("claude.com", "/api/mcp/auth_callback", False),
    ("chatgpt.com", "/connector_platform_oauth_redirect", False),
    ("chatgpt.com", "/connector/oauth/", True),
)
_BROWSER_ORIGINS = ["https://claude.ai", "https://claude.com", "https://chatgpt.com"]


class ConfigError(RuntimeError):
    """The deployment is missing or misusing a setting."""


def callback_allowed(uri: str) -> bool:
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return False
    if (parts.scheme != "https" or port not in (None, 443) or parts.username
            or parts.password or parts.query or parts.fragment
            or ".." in parts.path or "%" in parts.path):
        return False
    return any(
        parts.hostname == host
        and (parts.path.startswith(path) and len(parts.path) > len(path)
             if prefix else parts.path == path)
        for host, path, prefix in _CALLBACKS)


def canonical_zone(name: str) -> str | None:
    """A usable IANA name, or None. Browsers still report legacy aliases."""
    name = name.strip()
    name = events._LEGACY_ZONES.get(name, name)
    try:
        return ZoneInfo(name).key if name else None
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


class HostedClient(ZeppClient):
    """A client for one signed-in person. It holds no password, so when Zepp
    ends the sign-in the person has to connect again."""

    def __init__(self, credential: Credential) -> None:
        # Its own HTTP client: a shared one would carry cookies between people.
        super().__init__("", "")
        self._credential = credential
        self.ended = False

    def credential(self) -> Credential:
        if self.ended or self._credential is None or self._credential.expired:
            raise LoginError(RECONNECT)
        return self._credential

    def _reauthenticate(self) -> Credential:
        self.ended = True
        raise LoginError(RECONNECT)


class People:
    """Warm clients for recently active people, keyed by their Zepp token."""

    def __init__(self) -> None:
        self._clients: OrderedDict[str, HostedClient] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _key(grant: dict[str, Any]) -> str:
        z = grant["z"]
        return hashlib.sha256(json.dumps(
            [z["user_id"], z["app_token"], z["region_host"]]).encode()).hexdigest()

    def client(self, grant: dict[str, Any]) -> HostedClient:
        key = self._key(grant)
        with self._lock:
            client = self._clients.get(key)
            if client is None:
                client = HostedClient(Credential.from_json(grant["z"]))
                self._clients[key] = client
            self._clients.move_to_end(key)
            while len(self._clients) > MAX_WARM_CLIENTS:
                self._clients.popitem(last=False)
            return client

    def ended(self, grant: dict[str, Any]) -> bool:
        with self._lock:
            client = self._clients.get(self._key(grant))
            return client is not None and client.ended

    def current(self) -> context.Session:
        """The person whose token authorised the request being served."""
        token = get_access_token()
        grant = token.claims if token else None
        if not grant or "z" not in grant:
            raise LoginError("This request is not signed in.")
        return context.Session(self.client(grant), ZoneInfo(grant["tz"]))


def _fingerprint(client_id: str) -> str:
    return b64(hashlib.sha256(client_id.encode()).digest())


class GrantCode(AuthorizationCode):
    grant: dict[str, Any]


class GrantRefresh(RefreshToken):
    grant: dict[str, Any]


class ZeppProvider(
        OAuthAuthorizationServerProvider[GrantCode, GrantRefresh, AccessToken]):
    """OAuth for this server. A `grant` is one person's Zepp credential and
    timezone; codes and tokens carry it from sign-in to each request."""

    def __init__(self, public_url: str, secret: str, invite: str = "") -> None:
        self.public_url = public_url
        self.resource = f"{public_url}/mcp"
        self.invite = invite
        self.people = People()
        self.throttle = Throttle()
        self._vault = Vault(secret)
        self._codes: dict[str, GrantCode] = {}

    # -- clients ---------------------------------------------------------
    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(callback_allowed(u) for u in uris):
            raise RegistrationError(
                "invalid_redirect_uri",
                "Only Claude and ChatGPT callback URLs are accepted.")
        # The registration itself travels inside the client id, and the
        # client secret is derived from it, so neither needs storing.
        client_info.client_id = self._vault.seal("client", {
            "r": uris, "m": client_info.token_endpoint_auth_method,
            "g": client_info.grant_types})
        if client_info.client_secret is not None:
            client_info.client_secret = self._vault.mac(
                "client-secret", client_info.client_id)
            client_info.client_secret_expires_at = 0

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        payload = self._vault.open("client", client_id)
        if payload is None:
            return None
        return OAuthClientInformationFull.model_validate({
            "client_id": client_id,
            "client_secret": (None if payload["m"] == "none" else
                              self._vault.mac("client-secret", client_id)),
            "redirect_uris": payload["r"], "grant_types": payload["g"],
            "token_endpoint_auth_method": payload["m"], "scope": SCOPE,
        })

    # -- login -----------------------------------------------------------
    async def authorize(self, client: OAuthClientInformationFull,
                        params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") not in (
                self.resource, self.public_url):
            raise AuthorizeError("invalid_target", "Unknown resource.")
        request = self._vault.seal("login", {
            "c": client.client_id, "u": str(params.redirect_uri),
            "x": params.redirect_uri_provided_explicitly,
            "p": params.code_challenge, "s": params.state,
            "exp": time.time() + LOGIN_TTL})
        return construct_redirect_uri(f"{self.public_url}/login", request=request)

    def login_request(self, value: str) -> dict[str, Any] | None:
        return self._vault.open("login", value)

    def account_key(self, email: str) -> str:
        """Stands in for the email address, which is never kept."""
        return self._vault.mac("account", email.strip().lower())

    def zepp_login(self, email: str, password: str) -> Credential:
        """Blocking. The device id is stable per account so that signing in
        again does not look like another new phone."""
        digest = hashlib.sha256(b"device" + self.account_key(email).encode()).digest()
        device = str(uuid.UUID(bytes=digest[:16], version=4))
        with httpx.Client(timeout=20) as http:
            return auth.login(http, email.strip(), password, device=device)

    def finish_login(self, request: dict[str, Any], credential: Credential,
                     zone: str) -> str:
        """Issue a one-time code and return where to send the browser."""
        now = time.time()
        self._codes = {k: c for k, c in self._codes.items() if c.expires_at > now}
        code = secrets.token_urlsafe(32)
        self._codes[code] = GrantCode(
            code=code, scopes=[SCOPE], expires_at=now + CODE_TTL,
            client_id=request["c"], code_challenge=request["p"],
            redirect_uri=request["u"],
            redirect_uri_provided_explicitly=request["x"],
            resource=self.resource,
            grant={"z": credential.to_json(), "tz": zone})
        return construct_redirect_uri(request["u"], code=code, state=request["s"])

    # -- tokens ----------------------------------------------------------
    async def load_authorization_code(
            self, client: OAuthClientInformationFull,
            authorization_code: str) -> GrantCode | None:
        return self._codes.get(authorization_code)

    async def exchange_authorization_code(
            self, client: OAuthClientInformationFull,
            authorization_code: GrantCode) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "Code already used.")
        return self._issue(client, authorization_code.grant)

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> GrantRefresh | None:
        payload = self._vault.open("refresh", refresh_token)
        if (payload is None or payload["c"] != _fingerprint(client.client_id or "")
                or self.people.ended(payload["g"])):
            return None
        return GrantRefresh(token=refresh_token, client_id=client.client_id or "",
                            scopes=[SCOPE], expires_at=payload["exp"],
                            grant=payload["g"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull,
                                     refresh_token: GrantRefresh,
                                     scopes: list[str]) -> OAuthToken:
        return self._issue(client, refresh_token.grant)

    async def load_access_token(self, token: str) -> AccessToken | None:
        payload = self._vault.open("access", token)
        # Once Zepp has ended a sign-in, refusing the token here makes the
        # assistant offer to reconnect rather than fail on every question.
        if (payload is None or payload["a"] != self.resource
                or self.people.ended(payload["g"])):
            return None
        return AccessToken(
            token=token, client_id=payload["c"], scopes=[SCOPE],
            expires_at=payload["exp"], resource=self.resource,
            subject=self._vault.mac("subject", payload["g"]["z"]["user_id"]),
            claims=payload["g"])

    async def revoke_token(self, token: AccessToken | GrantRefresh) -> None:
        """Not advertised: connections end by expiry or a key change."""

    def _issue(self, client: OAuthClientInformationFull,
               grant: dict[str, Any]) -> OAuthToken:
        now = int(time.time())
        # Nothing outlives the Zepp sign-in it carries.
        end = int(grant["z"]["expires_at"]) - 3600
        if end <= now:
            raise TokenError("invalid_grant", "The Zepp sign-in has expired.")
        who = _fingerprint(client.client_id or "")
        access_end = min(now + ACCESS_TTL, end)
        return OAuthToken(
            access_token=self._vault.seal("access", {
                "c": who, "a": self.resource, "exp": access_end, "g": grant}),
            refresh_token=self._vault.seal("refresh", {
                "c": who, "exp": end, "g": grant}),
            expires_in=access_end - now, scope=SCOPE)


async def handle_login(provider: ZeppProvider, request: Request) -> Response:
    source: Any = (await request.form() if request.method == "POST"
                   else request.query_params)
    fields = {k: v for k, v in source.items() if isinstance(v, str)}
    pending = provider.login_request(fields.get("request", ""))
    if pending is None:
        return login_page.page(
            "<p>This sign-in link has expired. Start again from your "
            "assistant's connector settings.</p>", 400)
    target = urlsplit(pending["u"])
    origin = f"{target.scheme}://{target.netloc}"
    needs_invite = bool(provider.invite)
    if request.method != "POST":
        return login_page.form({"request": fields["request"]}, origin, needs_invite)

    def again(error: str, status: int) -> Response:
        return login_page.form(fields, origin, needs_invite, error, status)

    email, password = fields.get("email", "").strip(), fields.get("password", "")
    zone = canonical_zone(fields.get("tz", ""))
    if not email or not password:
        return again("Enter your Zepp email and password.", 400)
    if zone is None:
        return again("That timezone is not recognised. Use a name such as "
                     "Asia/Kolkata or Europe/London.", 400)

    account = provider.account_key(email)
    stamp = provider.throttle.reserve(account)
    if stamp is None:
        return again("Too many failed sign-ins. Wait an hour, and check the "
                     "password in the Zepp app first.", 429)
    if needs_invite and not hmac.compare_digest(
            fields.get("invite", "").encode(), provider.invite.encode()):
        return again("That invite code is not right.", 401)
    try:
        credential = await anyio.to_thread.run_sync(
            provider.zepp_login, email, password)
    except LoginError as exc:
        if exc.rejected:
            count = (f" Zepp counts this as failed attempt {exc.attempts} of "
                     f"{exc.maximum} before it locks the account."
                     if exc.attempts and exc.maximum else "")
            return again("Zepp did not accept that email and password. If you "
                         "normally sign in with Google, Apple or similar, the "
                         f"account may need its own password first.{count}", 401)
        provider.throttle.release(account, stamp)
        log.warning("Zepp sign-in failed: %s", exc)
        return again("Zepp sign-in is not working right now. Try later.", 502)
    except httpx.HTTPError as exc:
        provider.throttle.release(account, stamp)
        log.warning("Zepp unreachable: %s", type(exc).__name__)
        return again("Zepp could not be reached. Try again in a minute.", 502)
    provider.throttle.release(account, stamp)
    return RedirectResponse(provider.finish_login(pending, credential, zone), 303,
                            headers={"Cache-Control": "no-store"})


def build_app(server: Any, env: dict[str, str]) -> Any:
    """Attach the sign-in to `server` and return the web app to serve."""
    url = (env.get("ZEPP_PUBLIC_URL") or env.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1")
    if not parts.hostname or parts.path or parts.query or not (
            parts.scheme == "https" or (local and parts.scheme == "http")):
        raise ConfigError("ZEPP_PUBLIC_URL must be this server's address, such as "
                          "https://my-zepp.example.com, with no path.")
    secret = env.get("ZEPP_SECRET_KEY", "")
    if len(secret) < MIN_SECRET:
        raise ConfigError(
            f"ZEPP_SECRET_KEY must be at least {MIN_SECRET} random characters.")

    provider = ZeppProvider(url, secret, env.get("ZEPP_INVITE_CODE", ""))
    context.install(provider.people.current)
    # An unmodelled endpoint can return data the named tools strip out, such
    # as device pairing keys. Keep that on the local, stdio-only server.
    server.remove_tool("zepp_raw_request")

    @server.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        return await handle_login(provider, request)

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    # The constructor's own wiring, applied late so that the stdio server
    # never carries auth settings.
    server.settings.auth = AuthSettings(
        issuer_url=url, resource_server_url=provider.resource,
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]))
    server._auth_server_provider = provider
    server._token_verifier = ProviderTokenVerifier(provider)

    app = server.streamable_http_app(
        # No session state, so a restart mid-conversation is invisible.
        stateless_http=True, json_response=True, host="0.0.0.0",
        transport_security=TransportSecuritySettings(
            allowed_hosts=[parts.netloc], allowed_origins=_BROWSER_ORIGINS))
    app.state.provider = provider
    return app


def main() -> None:
    import uvicorn

    from .server import server
    try:
        app = build_app(server, dict(os.environ))
    except ConfigError as exc:
        raise SystemExit(f"zepp-mcp-remote: {exc}") from None
    # Access logs would record sign-in links.
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"),
                port=int(os.environ.get("PORT", "8000")), access_log=False)


if __name__ == "__main__":
    main()
