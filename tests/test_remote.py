"""The remote server's login, end to end, with no network."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from mcp.server import MCPServer
from starlette.testclient import TestClient

from zepp_mcp import auth, remote
from zepp_mcp import client as api

URL = "https://zepp.example.com"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
CHATGPT = "https://chatgpt.com/connector/oauth/abc123"
ENV = {"ZEPP_PUBLIC_URL": URL, "ZEPP_ACCESS_PASSWORD": "correct horse battery",
       "ZEPP_SECRET_KEY": "k" * 48}
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(
    hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


def build(**changes):
    server = MCPServer(name="test")

    @server.tool()
    def zepp_raw_request() -> str:
        return "raw"

    @server.tool()
    def ping() -> str:
        return "pong"

    return remote.build_app(server, {**ENV, **changes})


@pytest.fixture
def web():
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


def login(web, client, uri=CLAUDE, password=ENV["ZEPP_ACCESS_PASSWORD"]):
    location = start(web, client, uri).headers["location"]
    request = parse_qs(urlsplit(location).query)["request"][0]
    return web.post("/login", data={"request": request, "password": password})


def redeem(web, client, code, uri=CLAUDE, verifier=VERIFIER):
    return web.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": uri,
        "client_id": client["client_id"], "code_verifier": verifier,
        **({"client_secret": client["client_secret"]}
           if client.get("client_secret") else {})})


def code_from(response):
    return parse_qs(urlsplit(response.headers["location"]).query)["code"][0]


def tokens(web, uri=CLAUDE, method="client_secret_post"):
    client = register(web, uri, method).json()
    return client, redeem(web, client, code_from(login(web, client, uri)), uri).json()


def rpc(web, token=None, method="tools/list", params=None, **headers):
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method,
                                  "params": params or {}},
                    headers={"accept": "application/json, text/event-stream",
                             **({"authorization": f"Bearer {token}"} if token else {}),
                             **headers})


@pytest.mark.parametrize("uri", [CLAUDE, CHATGPT])
@pytest.mark.parametrize("method", ["client_secret_post", "none"])
def test_login_reaches_the_tools(web, uri, method):
    client, issued = tokens(web, uri, method)
    listed = rpc(web, issued["access_token"])
    assert listed.status_code == 200
    assert [t["name"] for t in listed.json()["result"]["tools"]] == ["ping"]
    called = rpc(web, issued["access_token"], "tools/call",
                 {"name": "ping", "arguments": {}})
    assert called.json()["result"]["content"][0]["text"] == "pong"


def test_state_survives_the_redirect(web):
    response = login(web, register(web).json())
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert response.headers["location"].startswith(CLAUDE)
    assert query["state"] == ["st&ate"]


def test_no_token_is_refused_and_points_at_the_login(web):
    response = rpc(web)
    assert response.status_code == 401
    where = response.headers["www-authenticate"].split('resource_metadata="')[1][:-1]
    meta = web.get(where).json()
    assert meta["resource"] == f"{URL}/mcp"
    server = web.get("/.well-known/oauth-authorization-server").json()
    assert server["registration_endpoint"] == f"{URL}/register"
    assert "S256" in server["code_challenge_methods_supported"]


def test_restart_keeps_the_session(web):
    client, issued = tokens(web)
    with TestClient(build(), base_url=URL) as fresh:
        assert rpc(fresh, issued["access_token"]).status_code == 200
        again = fresh.post("/token", data={
            "grant_type": "refresh_token", "refresh_token": issued["refresh_token"],
            "client_id": client["client_id"], "client_secret": client["client_secret"]})
        assert rpc(fresh, again.json()["access_token"]).status_code == 200


@pytest.mark.parametrize("change", [
    {"ZEPP_SECRET_KEY": "z" * 48}, {"ZEPP_ACCESS_PASSWORD": "another long password"}])
def test_changing_a_secret_signs_everyone_out(web, change):
    _, issued = tokens(web)
    with TestClient(build(**change), base_url=URL) as fresh:
        assert rpc(fresh, issued["access_token"]).status_code == 401


def test_tokens_are_not_interchangeable_or_editable(web):
    client, issued = tokens(web)
    data, mac = issued["access_token"].split(".")
    for bad in (issued["refresh_token"], client["client_id"], "", ".", "x.y",
                data + ".", data[:-2] + "AA." + mac):
        assert rpc(web, bad).status_code == 401


def test_expired_access_token_is_refused(web, monkeypatch):
    _, issued = tokens(web)
    now = remote.time.time()
    monkeypatch.setattr(remote.time, "time", lambda: now + remote.ACCESS_TTL + 5)
    assert rpc(web, issued["access_token"]).status_code == 401


def test_refresh_token_belongs_to_one_client(web):
    _, issued = tokens(web)
    other = register(web).json()
    response = web.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": issued["refresh_token"],
        "client_id": other["client_id"], "client_secret": other["client_secret"]})
    assert response.status_code == 400


def test_code_works_once_for_its_own_client_and_verifier(web):
    client, other = register(web).json(), register(web).json()
    code = code_from(login(web, client))
    assert redeem(web, other, code).status_code == 400
    assert redeem(web, client, code, verifier="w" * 64).status_code == 400
    assert redeem(web, {**client, "client_secret": "no"}, code).status_code == 401
    assert redeem(web, client, code).status_code == 200
    assert redeem(web, client, code).status_code == 400


def test_wrong_password_then_lockout(web):
    client = register(web).json()
    for _ in range(remote.MAX_FAILURES):
        response = login(web, client, password="nope")
        assert response.status_code == 401 and "location" not in response.headers
    # Even the right password waits, or guessing could continue.
    assert login(web, client).status_code == 429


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


def test_login_cannot_be_pointed_elsewhere(web):
    client = register(web).json()
    assert start(web, client, uri=CHATGPT).status_code == 400
    wrong = start(web, client, resource="https://other.example/mcp")
    assert "error=invalid_target" in wrong.headers["location"]
    assert web.get("/login", params={"request": "x.y"}).status_code == 400


def test_login_page_is_locked_down(web):
    page = web.get(start(web, register(web).json()).headers["location"])
    assert page.status_code == 200 and "claude.ai" in page.text
    policy = page.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in policy
    assert "form-action 'self' https://claude.ai" in policy


def test_unexpected_host_or_origin_is_refused(web):
    _, issued = tokens(web)
    assert rpc(web, issued["access_token"], host="evil.example").status_code == 421
    assert rpc(web, issued["access_token"],
               origin="https://evil.example").status_code == 403


@pytest.mark.parametrize("change", [
    {"ZEPP_PUBLIC_URL": ""}, {"ZEPP_PUBLIC_URL": "http://zepp.example.com"},
    {"ZEPP_PUBLIC_URL": URL + "/mcp"}, {"ZEPP_ACCESS_PASSWORD": "short"},
    {"ZEPP_SECRET_KEY": ""}, {"ZEPP_PASSWORD": ENV["ZEPP_ACCESS_PASSWORD"]}])
def test_unsafe_settings_refuse_to_start(change):
    with pytest.raises(remote.ConfigError):
        build(**change)


def test_every_real_tool_is_marked_read_only():
    from zepp_mcp.server import server
    tools = server._tool_manager.list_tools()
    assert len(tools) == 14
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


def test_failed_zepp_login_is_not_repeated(monkeypatch):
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
