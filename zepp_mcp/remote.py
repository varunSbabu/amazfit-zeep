"""Serve the tools over HTTPS for clients that cannot spawn a local process
(the Claude and ChatGPT web and phone apps), behind a single-user OAuth login.

Health data sits behind this endpoint, so it refuses to start without an
access password and a signing key, and it only ever redirects a login back to
known Claude and ChatGPT callback URLs.

Everything except the short-lived login code is a signed, self-contained
value rather than a stored record. Small hosts have disposable disks and
restart often; a stored session table would sign the user out every time.
The cost is that one session cannot be revoked alone: changing
ZEPP_SECRET_KEY or ZEPP_ACCESS_PASSWORD signs every client out at once.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import time
import uuid
from collections import deque
from typing import Any
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

SCOPE = "zepp:read"
SUBJECT = "owner"

ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
LOGIN_TTL = 600
CODE_TTL = 120

MIN_PASSWORD = 16
MIN_SECRET = 32

# Failed passwords allowed per window, across all callers. Per-IP counting
# would trust a proxy header the caller can set.
MAX_FAILURES = 10
FAILURE_WINDOW = 900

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


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Signer:
    """Signs small JSON payloads. Each `kind` has its own key, so a value
    issued for one purpose never verifies as another."""

    def __init__(self, secret: str, password: str) -> None:
        # The password is mixed in so that changing it signs everyone out.
        # The random secret is what keeps a client id, which anyone can
        # request, from being a way to guess the password offline.
        self._root = hmac.new(secret.encode(), b"v1\0" + password.encode(),
                              hashlib.sha256).digest()

    def mac(self, kind: str, data: str) -> str:
        key = hmac.new(self._root, kind.encode(), hashlib.sha256).digest()
        return _b64(hmac.new(key, data.encode(), hashlib.sha256).digest())

    def sign(self, kind: str, payload: dict[str, Any]) -> str:
        data = _b64(json.dumps(payload, separators=(",", ":")).encode())
        return f"{data}.{self.mac(kind, data)}"

    def verify(self, kind: str, value: str) -> dict[str, Any] | None:
        data, _, mac = value.partition(".")
        if not hmac.compare_digest(self.mac(kind, data).encode(), mac.encode()):
            return None
        payload = json.loads(_unb64(data))
        if "exp" in payload and payload["exp"] < time.time():
            return None
        return payload


def _fingerprint(client_id: str) -> str:
    return _b64(hashlib.sha256(client_id.encode()).digest())


class SingleUserProvider(
        OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, public_url: str, password: str, secret: str) -> None:
        self.public_url = public_url
        self.resource = f"{public_url}/mcp"
        self._password = password
        self._signer = Signer(secret, password)
        self._codes: dict[str, AuthorizationCode] = {}
        self._failures: deque[float] = deque()

    # -- clients ---------------------------------------------------------
    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(callback_allowed(u) for u in uris):
            raise RegistrationError(
                "invalid_redirect_uri",
                "Only Claude and ChatGPT callback URLs are accepted.")
        # The registration itself travels inside the client id, and the
        # client secret is derived from it, so neither needs storing.
        client_info.client_id = self._signer.sign("client", {
            "r": uris, "m": client_info.token_endpoint_auth_method,
            "g": client_info.grant_types, "n": secrets.token_hex(4)})
        if client_info.client_secret is not None:
            client_info.client_secret = self._signer.mac(
                "client-secret", client_info.client_id)
            client_info.client_secret_expires_at = 0

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        payload = self._signer.verify("client", client_id)
        if payload is None:
            return None
        return OAuthClientInformationFull.model_validate({
            "client_id": client_id,
            "client_secret": (None if payload["m"] == "none" else
                              self._signer.mac("client-secret", client_id)),
            "redirect_uris": payload["r"], "grant_types": payload["g"],
            "token_endpoint_auth_method": payload["m"], "scope": SCOPE,
        })

    # -- login -----------------------------------------------------------
    async def authorize(self, client: OAuthClientInformationFull,
                        params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") not in (
                self.resource, self.public_url):
            raise AuthorizeError("invalid_target", "Unknown resource.")
        request = self._signer.sign("login", {
            "c": client.client_id, "u": str(params.redirect_uri),
            "x": params.redirect_uri_provided_explicitly,
            "p": params.code_challenge, "s": params.state,
            "exp": time.time() + LOGIN_TTL})
        return construct_redirect_uri(f"{self.public_url}/login", request=request)

    def login_request(self, value: str) -> dict[str, Any] | None:
        return self._signer.verify("login", value)

    def throttled(self) -> bool:
        while self._failures and self._failures[0] < time.time() - FAILURE_WINDOW:
            self._failures.popleft()
        return len(self._failures) >= MAX_FAILURES

    def check_password(self, given: str) -> bool:
        if hmac.compare_digest(given.encode(), self._password.encode()):
            return True
        self._failures.append(time.time())
        return False

    def finish_login(self, request: dict[str, Any]) -> str:
        """Issue a one-time code and return where to send the browser."""
        now = time.time()
        self._codes = {k: c for k, c in self._codes.items() if c.expires_at > now}
        code = secrets.token_urlsafe(32)
        self._codes[code] = AuthorizationCode(
            code=code, scopes=[SCOPE], expires_at=now + CODE_TTL,
            client_id=request["c"], code_challenge=request["p"],
            redirect_uri=request["u"],
            redirect_uri_provided_explicitly=request["x"],
            resource=self.resource, subject=SUBJECT)
        return construct_redirect_uri(request["u"], code=code, state=request["s"])

    # -- tokens ----------------------------------------------------------
    async def load_authorization_code(
            self, client: OAuthClientInformationFull,
            authorization_code: str) -> AuthorizationCode | None:
        return self._codes.get(authorization_code)

    async def exchange_authorization_code(
            self, client: OAuthClientInformationFull,
            authorization_code: AuthorizationCode) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "Code already used.")
        return self._issue(client)

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> RefreshToken | None:
        payload = self._signer.verify("refresh", refresh_token)
        if payload is None or payload["c"] != _fingerprint(client.client_id or ""):
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id or "",
                            scopes=[SCOPE], expires_at=payload["exp"],
                            subject=SUBJECT)

    async def exchange_refresh_token(self, client: OAuthClientInformationFull,
                                     refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        return self._issue(client)

    async def load_access_token(self, token: str) -> AccessToken | None:
        payload = self._signer.verify("access", token)
        if payload is None or payload["a"] != self.resource:
            return None
        return AccessToken(token=token, client_id=payload["c"], scopes=[SCOPE],
                           expires_at=payload["exp"], resource=self.resource,
                           subject=SUBJECT)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        """Not advertised: signed tokens end by expiry or a key change."""

    def _issue(self, client: OAuthClientInformationFull) -> OAuthToken:
        now = int(time.time())
        who = _fingerprint(client.client_id or "")
        return OAuthToken(
            access_token=self._signer.sign("access", {
                "c": who, "a": self.resource, "exp": now + ACCESS_TTL}),
            refresh_token=self._signer.sign("refresh", {
                "c": who, "exp": now + REFRESH_TTL, "n": secrets.token_hex(8)}),
            expires_in=ACCESS_TTL, scope=SCOPE)


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect to Zepp</title><style>
:root{{color-scheme:light dark}}
body{{font:16px/1.5 system-ui,sans-serif;max-width:22rem;margin:12vh auto;padding:0 1.25rem}}
input,button{{font:inherit;width:100%;box-sizing:border-box;padding:.7rem;margin-top:.5rem}}
[role=alert]{{color:#c62828}}</style></head><body>
<h1>Connect to Zepp</h1>{body}</body></html>"""


def _page(body: str, status: int = 200, redirect_origin: str = "") -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body), status, headers={
        # Browsers apply form-action to the redirect after the form as well.
        "Content-Security-Policy":
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            f"frame-ancestors 'none'; form-action 'self' {redirect_origin}".strip(),
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff"})


def _form(value: str, origin: str, error: str = "", status: int = 200) -> Response:
    alert = f'<p role="alert">{html.escape(error)}</p>' if error else ""
    return _page(
        f"<p><strong>{html.escape(urlsplit(origin).hostname or '')}</strong> is asking "
        "to read your Zepp health data. Continue only if you started this "
        f"yourself just now.</p>{alert}"
        '<form method="post" action="/login">'
        f'<input type="hidden" name="request" value="{html.escape(value)}">'
        '<label>Access password<input type="password" name="password" required '
        'autofocus autocomplete="current-password"></label>'
        "<button>Allow access</button></form>", status, origin)


async def login_page(provider: SingleUserProvider, request: Request) -> Response:
    if request.method == "POST":
        fields: Any = await request.form()
    else:
        fields = request.query_params
    value = str(fields.get("request") or "")
    pending = provider.login_request(value)
    if pending is None:
        return _page("<p>This login link has expired. Start again from your "
                     "assistant's connector settings.</p>", 400)
    target = urlsplit(pending["u"])
    origin = f"{target.scheme}://{target.netloc}"
    if request.method != "POST":
        return _form(value, origin)
    if provider.throttled():
        return _form(value, origin, "Too many wrong passwords. Wait 15 minutes.", 429)
    if not provider.check_password(str(fields.get("password") or "")):
        return _form(value, origin, "That password is not right.", 401)
    return RedirectResponse(provider.finish_login(pending), 303,
                            headers={"Cache-Control": "no-store"})


def build_app(server: Any, env: dict[str, str]) -> Any:
    """Attach the login to `server` and return the web app to serve."""
    url = (env.get("ZEPP_PUBLIC_URL") or env.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1")
    if not parts.hostname or parts.path or parts.query or not (
            parts.scheme == "https" or (local and parts.scheme == "http")):
        raise ConfigError("ZEPP_PUBLIC_URL must be this server's address, such as "
                          "https://my-zepp.example.com, with no path.")
    password = env.get("ZEPP_ACCESS_PASSWORD", "")
    secret = env.get("ZEPP_SECRET_KEY", "")
    if len(password) < MIN_PASSWORD:
        raise ConfigError(f"ZEPP_ACCESS_PASSWORD must be at least {MIN_PASSWORD} characters.")
    if len(secret) < MIN_SECRET:
        raise ConfigError(f"ZEPP_SECRET_KEY must be at least {MIN_SECRET} random characters.")
    if password == env.get("ZEPP_PASSWORD"):
        raise ConfigError("ZEPP_ACCESS_PASSWORD must differ from your Zepp password.")

    provider = SingleUserProvider(url, password, secret)
    # An unmodelled endpoint can return data the named tools strip out, such
    # as device pairing keys. Keep that on the local, stdio-only server.
    server.remove_tool("zepp_raw_request")

    @server.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        return await login_page(provider, request)

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    # The constructor's own wiring, applied late so that the stdio server
    # never carries auth settings.
    from mcp.server.auth.provider import ProviderTokenVerifier
    server.settings.auth = AuthSettings(
        issuer_url=url, resource_server_url=provider.resource,
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]))
    server._auth_server_provider = provider
    server._token_verifier = ProviderTokenVerifier(provider)

    return server.streamable_http_app(
        # No session state, so a restart mid-conversation is invisible.
        stateless_http=True, json_response=True, host="0.0.0.0",
        transport_security=TransportSecuritySettings(
            allowed_hosts=[parts.netloc], allowed_origins=_BROWSER_ORIGINS))


def prepare_environment() -> None:
    """Settings a disposable cloud machine needs, before any tool runs."""
    zone = os.environ.get("ZEPP_TIMEZONE")
    if not zone:
        raise ConfigError("ZEPP_TIMEZONE is required, such as Asia/Kolkata. The host "
                          "runs in UTC, which would put 'today' on the wrong day.")
    os.environ["TZ"] = zone
    if hasattr(time, "tzset"):
        time.tzset()
    # Without this, each restart would look like a new phone to Zepp.
    os.environ.setdefault("ZEPP_DEVICE_ID", str(uuid.uuid5(
        uuid.NAMESPACE_OID, "zepp-mcp:" + os.environ.get("ZEPP_EMAIL", ""))))


def main() -> None:
    import uvicorn

    from .server import server
    try:
        prepare_environment()
        app = build_app(server, dict(os.environ))
    except ConfigError as exc:
        raise SystemExit(f"zepp-mcp-remote: {exc}") from None
    # Access logs would record login links.
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"),
                port=int(os.environ.get("PORT", "8000")), access_log=False)


if __name__ == "__main__":
    main()
