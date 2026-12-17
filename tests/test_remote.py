"""The hosted server: sign-in end to end, and that people stay separate.
Zepp is faked throughout; nothing here touches the network."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from mcp.server import MCPServer
from starlette.testclient import TestClient

from zepp_mcp import auth, context, remote, vault
from zepp_mcp import client as api
from zepp_mcp import server as tools

URL = "https://zepp.example.com"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
CHATGPT = "https://chatgpt.com/connector/oauth/abc123"
ENV = {"ZEPP_PUBLIC_URL": URL, "ZEPP_SECRET_KEY": "k" * 48}
GOOD = "right-password"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(
    hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


class FakeZepp:
    def __init__(self):
        self.logins, self.devices, self.ended = [], [], set()
        self.failure = None

    def login(self, http, email, password, country="US", device=None):
        self.logins.append(email)
        self.devices.append(device)
        if self.failure:
            raise self.failure
        if password != GOOD:
            raise auth.LoginError("no", rejected=True, attempts="1", maximum="10")
        name = email.split("@")[0]
        return auth.Credential(f"token-{name}", f"id-{name}", f"{name}.zepp.test",
                               "US", time.time() + 30 * 86400)

    def answer(self, request):
        token = request.headers["apptoken"]
        if token in self.ended:
            return httpx.Response(401, json={})
        time.sleep(0.01)  # let requests from different people overlap
        return httpx.Response(200, json={"token": token, "host": request.url.host})


@pytest.fixture
def zepp(monkeypatch):
    fake = FakeZepp()

    class Client(httpx.Client):
        def __init__(self, **kwargs):
            super().__init__(**{"transport": httpx.MockTransport(fake.answer), **kwargs})

    monkeypatch.setattr(auth, "login", fake.login)
    monkeypatch.setattr(api.httpx, "Client", Client)
    monkeypatch.setenv("ZEPP_MIN_REQUEST_INTERVAL", "0")
    # An account in the environment must never be used for someone's request.
    monkeypatch.setenv("ZEPP_EMAIL", "operator@example.com")
    monkeypatch.setenv("ZEPP_PASSWORD", "operator-password")
    yield fake
    context.install(None)


def build(**changes):
    server = MCPServer(name="test")

    @server.tool()
    def zepp_raw_request() -> str:
        return "raw"

    @server.tool()
    def whoami() -> str:
        outcome = tools._get_client().get("/who", use_cache=False)
        return json.dumps({"seen": outcome.data, "note": outcome.note,
                           "zone": str(tools._user_tz()),
                           "today": context.today().isoformat()})

    server.tool()(tools.zepp_auth_status)
    return remote.build_app(server, {**ENV, **changes})


@pytest.fixture
def web(zepp):
    with TestClient(build(), base_url=URL, follow_redirects=False) as client:
        yield client


def register(web, uri=CLAUDE, method="client_secret_post"):
    return web.post("/register", json={
        "redirect_uris": [uri], "token_endpoint_auth_method": method,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "client_name": "t"})


def start(web, client, uri=CLAUDE, **extra):
    return web.get("/authorize", params={
        "client_id": client["client_id"], "redirect_uri": uri,
        "response_type": "code", "code_challenge": CHALLENGE,
        "code_challenge_method": "S256", "state": "st&ate", "scope": remote.SCOPE,
        "resource": f"{URL}/mcp", **extra})


def sign_in(web, client, uri=CLAUDE, email="ann@example.com", password=GOOD,
            tz="Asia/Calcutta", **extra):
    location = start(web, client, uri).headers["location"]
    request = parse_qs(urlsplit(location).query)["request"][0]
    return web.post("/login", data={"request": request, "email": email,
                                    "password": password, "tz": tz, **extra})


def redeem(web, client, code, uri=CLAUDE, verifier=VERIFIER):
    return web.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": uri,
        "client_id": client["client_id"], "code_verifier": verifier,
        **({"client_secret": client["client_secret"]}
           if client.get("client_secret") else {})})


def refresh(web, client, issued):
    return web.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": issued["refresh_token"],
        "client_id": client["client_id"], "client_secret": client["client_secret"]})


def code_from(response):
    return parse_qs(urlsplit(response.headers["location"]).query)["code"][0]


def connect(web, uri=CLAUDE, method="client_secret_post", **person):
    client = register(web, uri, method).json()
    code = code_from(sign_in(web, client, uri, **person))
    return client, redeem(web, client, code, uri).json()


def rpc(web, token=None, method="tools/list", params=None, **headers):
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method,
                                  "params": params or {}},
                    headers={"accept": "application/json, text/event-stream",
                             **({"authorization": f"Bearer {token}"} if token else {}),
                             **headers})


def call(web, token, name="whoami", **headers):
    result = rpc(web, token, "tools/call", {"name": name, "arguments": {}}, **headers)
    return json.loads(result.json()["result"]["content"][0]["text"])


# -- signing in --------------------------------------------------------------

@pytest.mark.parametrize("uri", [CLAUDE, CHATGPT])
@pytest.mark.parametrize("method", ["client_secret_post", "none"])
def test_sign_in_reaches_the_persons_own_account(web, uri, method):
    _, issued = connect(web, uri, method)
    listed = rpc(web, issued["access_token"]).json()["result"]["tools"]
    assert [t["name"] for t in listed] == ["whoami", "zepp_auth_status"]
    me = call(web, issued["access_token"])
    assert me["seen"] == {"token": "token-ann", "host": "ann.zepp.test"}
    assert me["zone"] == "Asia/Kolkata"
    status = call(web, issued["access_token"], "zepp_auth_status")
    assert status["region_host"] == "ann.zepp.test"
    assert "stores neither" in status["note"]


def test_state_survives_the_redirect(web):
    location = sign_in(web, register(web).json()).headers["location"]
    assert location.startswith(CLAUDE)
    assert parse_qs(urlsplit(location).query)["state"] == ["st&ate"]


def test_no_token_is_refused_and_points_at_the_sign_in(web):
    response = rpc(web)
    assert response.status_code == 401
    where = response.headers["www-authenticate"].split('resource_metadata="')[1][:-1]
    assert web.get(where).json()["resource"] == f"{URL}/mcp"
    meta = web.get("/.well-known/oauth-authorization-server").json()
    assert meta["registration_endpoint"] == f"{URL}/register"
    assert "S256" in meta["code_challenge_methods_supported"]


def test_today_follows_the_person_not_the_server(web):
    _, east = connect(web, email="east@example.com", tz="Pacific/Kiritimati")  # +14
    _, west = connect(web, email="west@example.com", tz="Pacific/Pago_Pago")  # -11
    assert (call(web, east["access_token"])["today"]
            > call(web, west["access_token"])["today"])


def test_signing_in_again_is_the_same_device_to_zepp(web, zepp):
    connect(web)
    connect(web, email=" ANN@example.com ")
    connect(web, email="bob@example.com")
    assert zepp.devices[0] == zepp.devices[1] != zepp.devices[2]


# -- separation --------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"mcp-protocol-version": "2025-06-18"}])
def test_people_never_see_each_other_under_load(web, headers):
    names = [f"user{i}" for i in range(6)]
    issued = {n: connect(web, email=f"{n}@example.com")[1]["access_token"]
              for n in names}

    def check(i):
        name = names[i % len(names)]
        return name, call(web, issued[name], **headers)["seen"]["token"]

    with ThreadPoolExecutor(12) as pool:
        for name, seen in pool.map(check, range(120)):
            assert seen == f"token-{name}"


def test_more_people_than_warm_clients(web, monkeypatch):
    monkeypatch.setattr(remote, "MAX_WARM_CLIENTS", 2)
    issued = {n: connect(web, email=f"{n}@example.com")[1] for n in "abcd"}
    for name in "abcdabcd":
        assert (call(web, issued[name]["access_token"])["seen"]["token"]
                == f"token-{name}")


def test_unattributed_work_fails_rather_than_using_the_operator(web, zepp):
    with pytest.raises(auth.LoginError):
        tools._get_client()
    assert "operator@example.com" not in zepp.logins


def test_tokens_reveal_nothing(web):
    client, issued = connect(web)
    for value in (issued["access_token"], issued["refresh_token"], client["client_id"]):
        raw = base64.urlsafe_b64decode(value + "==")
        for secret in (b"token-ann", b"id-ann", b"ann@", GOOD.encode(), b"claude"):
            assert secret not in raw


def test_the_password_and_email_go_no_further_than_sign_in(web):
    client = register(web).json()
    code = code_from(sign_in(web, client))
    provider = web.app.state.provider
    assert GOOD not in repr(provider._codes[code].grant)
    assert "ann@example.com" not in repr(provider._codes[code].grant)
    rejected = sign_in(web, client, password="typo-password")
    assert "typo-password" not in rejected.text


# -- sessions ----------------------------------------------------------------

def test_restart_keeps_everyone_signed_in(web):
    client, issued = connect(web)
    with TestClient(build(), base_url=URL) as fresh:
        assert call(fresh, issued["access_token"])["seen"]["token"] == "token-ann"
        again = refresh(fresh, client, issued).json()
        assert call(fresh, again["access_token"])["seen"]["token"] == "token-ann"


def test_changing_the_key_signs_everyone_out(web):
    _, issued = connect(web)
    with TestClient(build(ZEPP_SECRET_KEY="z" * 48), base_url=URL) as fresh:
        assert rpc(fresh, issued["access_token"]).status_code == 401


def test_zepp_ending_the_sign_in_asks_the_person_to_reconnect(web, zepp):
    client, ann = connect(web)
    _, bob = connect(web, email="bob@example.com")
    zepp.ended.add("token-ann")
    logins = len(zepp.logins)
    assert "reconnect" in call(web, ann["access_token"])["note"]
    assert rpc(web, ann["access_token"]).status_code == 401
    assert refresh(web, client, ann).status_code == 400
    assert len(zepp.logins) == logins
    assert call(web, bob["access_token"])["seen"]["token"] == "token-bob"


def test_nothing_outlives_the_zepp_sign_in(web, monkeypatch):
    client, issued = connect(web)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + remote.ACCESS_TTL + 5)
    assert rpc(web, issued["access_token"]).status_code == 401
    assert refresh(web, client, issued).status_code == 200
    monkeypatch.setattr(time, "time", lambda: now + 30 * 86400)
    assert refresh(web, client, issued).status_code == 400


def test_tokens_are_not_interchangeable_or_editable(web):
    client, issued = connect(web)
    token = issued["access_token"]
    flipped = token[:60] + ("A" if token[60] != "A" else "B") + token[61:]
    for bad in (issued["refresh_token"], client["client_id"], "", "x", "x.y",
                token[:-4], flipped):
        assert rpc(web, bad).status_code == 401


def test_refresh_token_belongs_to_one_client(web):
    _, issued = connect(web)
    assert refresh(web, register(web).json(), issued).status_code == 400


def test_code_works_once_for_its_own_client_and_verifier(web):
    client, other = register(web).json(), register(web).json()
    code = code_from(sign_in(web, client))
    assert redeem(web, other, code).status_code == 400
    assert redeem(web, client, code, verifier="w" * 64).status_code == 400
    assert redeem(web, {**client, "client_secret": "no"}, code).status_code == 401
    assert redeem(web, client, code).status_code == 200
    assert redeem(web, client, code).status_code == 400


# -- abuse -------------------------------------------------------------------

def test_bad_passwords_stop_well_before_zepp_locks_the_account(web, zepp):
    client = register(web).json()
    for _ in range(vault.ACCOUNT_FAILURES):
        response = sign_in(web, client, password="nope")
        assert response.status_code == 401 and "1 of 10" in response.text
    for email in ("ann@example.com", "ANN@example.com "):
        assert sign_in(web, client, email=email).status_code == 429
    assert len(zepp.logins) == vault.ACCOUNT_FAILURES
    assert sign_in(web, client, email="bob@example.com").status_code == 303


def test_guessing_across_many_accounts_is_capped(web, zepp):
    client = register(web).json()
    codes = [sign_in(web, client, email=f"u{i}@example.com",
                     password="nope").status_code
             for i in range(vault.TOTAL_FAILURES + 5)]
    assert codes.count(401) == len(zepp.logins) == vault.TOTAL_FAILURES


def test_a_zepp_outage_is_not_held_against_anyone(web, zepp):
    client = register(web).json()
    for failure in (auth.LoginError("HTTP 500"), httpx.ConnectTimeout("slow")):
        zepp.failure = failure
        for _ in range(vault.ACCOUNT_FAILURES + 1):
            assert sign_in(web, client).status_code == 502
    zepp.failure = None
    assert sign_in(web, client).status_code == 303


def test_invite_code_is_checked_before_zepp_is_contacted(zepp):
    with TestClient(build(ZEPP_INVITE_CODE="friends"), base_url=URL,
                    follow_redirects=False) as web:
        client = register(web).json()
        assert sign_in(web, client, invite="guess").status_code == 401
        assert not zepp.logins
        assert sign_in(web, client, invite="friends").status_code == 303


@pytest.mark.parametrize("tz", ["", "Nowhere/Land", "../../etc/passwd", "/etc/passwd"])
def test_bad_timezone_is_explained_without_a_sign_in(web, zepp, tz):
    assert sign_in(web, register(web).json(), tz=tz).status_code == 400
    assert not zepp.logins


@pytest.mark.parametrize("uri", [
    "https://evil.example/api/mcp/auth_callback",
    "http://claude.ai/api/mcp/auth_callback",
    "https://claude.ai.evil.example/api/mcp/auth_callback",
    "https://claude.ai@evil.example/api/mcp/auth_callback",
    "https://claude.ai:8443/api/mcp/auth_callback",
    "https://claude.ai/api/mcp/auth_callback/../../x",
    "https://claude.ai/api/mcp/auth_callback?next=x",
    "https://chatgpt.com/connector/oauth/",
    "https://chatgpt.com/connector/oauth/%2e%2e/x",
    "https://chatgpt.com/share/x",
    "http://localhost:1234/callback",
])
def test_other_callbacks_cannot_register(web, uri):
    assert register(web, uri).status_code == 400


def test_sign_in_cannot_be_pointed_elsewhere(web):
    client = register(web).json()
    assert start(web, client, uri=CHATGPT).status_code == 400
    wrong = start(web, client, resource="https://other.example/mcp")
    assert "error=invalid_target" in wrong.headers["location"]
    assert web.get("/login", params={"request": "x.y"}).status_code == 400


def test_sign_in_page_is_honest_and_locked_down(web):
    page = web.get(start(web, register(web).json()).headers["location"])
    assert page.status_code == 200 and "claude.ai" in page.text
    assert "not run by Zepp" in page.text
    policy = page.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in policy
    assert "form-action 'self' https://claude.ai" in policy
    script = re.search(r"<script>(.*?)</script>", page.text).group(1)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"'sha256-{digest}'" in policy


def test_the_form_escapes_what_was_typed(web):
    page = sign_in(web, register(web).json(), tz='"><script>alert(1)</script>')
    assert "<script>alert" not in page.text


def test_unexpected_host_or_origin_is_refused(web):
    _, issued = connect(web)
    assert rpc(web, issued["access_token"], host="evil.example").status_code == 421
    assert rpc(web, issued["access_token"],
               origin="https://evil.example").status_code == 403


@pytest.mark.parametrize("change", [
    {"ZEPP_PUBLIC_URL": ""}, {"ZEPP_PUBLIC_URL": "http://zepp.example.com"},
    {"ZEPP_PUBLIC_URL": URL + "/mcp"}, {"ZEPP_SECRET_KEY": ""},
    {"ZEPP_SECRET_KEY": "short"}])
def test_unsafe_settings_refuse_to_start(change):
    with pytest.raises(remote.ConfigError):
        build(**change)


# -- shared with the local server --------------------------------------------

def test_every_real_tool_is_marked_read_only():
    listed = tools.server._tool_manager.list_tools()
    assert len(listed) == 14
    assert all(t.annotations and t.annotations.read_only_hint for t in listed)


def test_failed_local_login_is_not_repeated(monkeypatch):
    calls = []

    def refuse(*args):
        calls.append(1)
        raise auth.LoginError("bad password")

    monkeypatch.setenv("ZEPP_TOKEN_CACHE", "off")
    monkeypatch.setattr(api, "login", refuse)
    c = api.ZeppClient("u@example.com", "pw", http=httpx.Client(), min_interval=0)
    for _ in range(5):
        with pytest.raises(auth.LoginError):
            c.credential()
    assert len(calls) == 1
