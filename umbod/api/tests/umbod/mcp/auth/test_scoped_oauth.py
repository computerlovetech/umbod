from base64 import urlsafe_b64encode
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from hashlib import sha256
import re
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import pytest_asyncio
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.auth.oauth_proxy.proxy import OAuthProxy
from fastmcp.server.auth.oauth_proxy.upstream import AsyncOAuth2Client
from key_value.aio.stores.memory import MemoryStore
from starlette.applications import Starlette

from umbod.core.callers.membership import (
    GroupMembershipResolver,
    MembershipRuleAvailability,
    ProviderGroupOverrides,
    ProviderMembershipClaim,
    UNAVAILABLE_GROUP_MEMBERSHIP,
)
from umbod.mcp.auth.scoped_oauth import ScopedOAuthProxy
from umbod.mcp.auth.scoped_token import resolve_mcp_groups

pytestmark = pytest.mark.asyncio

_ISSUER = "https://identity.test/"
_REDIRECT = "http://127.0.0.1:57847/callback"
_VERIFIER = "a" * 43
_CHALLENGE = urlsafe_b64encode(sha256(_VERIFIER.encode()).digest()).decode().rstrip("=")


class TestIdentityVerifier(TokenVerifier):
    __test__ = False

    def __init__(self, account_claims: Mapping[str, object]) -> None:
        super().__init__(required_scopes=["groups"])
        self.account_claims = account_claims

    async def verify_token(self, token: str) -> AccessToken | None:
        if token != "verified-access":
            return None
        return AccessToken(
            token=token,
            client_id="umbod",
            scopes=["groups"],
            claims={
                **self.account_claims,
                "iss": _ISSUER,
                "sub": "user-1",
                "groups": ["role-a", "role-b", "role-c"],
            },
        )


class TestIdentityClient(AsyncOAuth2Client):
    __test__ = False

    async def _request_token(
        self, url: str, data: dict[str, object]
    ) -> dict[str, object]:
        assert url == f"{_ISSUER}token"
        assert data["grant_type"] in {"authorization_code", "refresh_token"}
        return {
            "access_token": "verified-access",
            "refresh_token": "verified-refresh",
            "expires_in": 3600,
            "scope": "groups",
        }


class TestScopedOAuth(ScopedOAuthProxy):
    __test__ = False

    def _create_upstream_oauth_client(self) -> AsyncOAuth2Client:
        return TestIdentityClient(client_id="umbod")


@dataclass
class Memberships:
    mappings: Mapping[str, tuple[str, ...]] | MembershipRuleAvailability

    async def capture(self) -> GroupMembershipResolver:
        if isinstance(self.mappings, MembershipRuleAvailability):
            return UNAVAILABLE_GROUP_MEMBERSHIP
        return GroupMembershipResolver(
            ProviderGroupOverrides(
                ProviderMembershipClaim(_ISSUER, "groups"), self.mappings
            )
        )


@dataclass
class OAuthFlow:
    provider: TestScopedOAuth
    memberships: Memberships
    browser: httpx2.AsyncClient


async def _read_group_labels(group_ids: tuple[str, ...]) -> Mapping[str, str]:
    labels = {"admin": "Administrators", "private": "Private workspace"}
    return {group_id: labels[group_id] for group_id in group_ids if group_id in labels}


@pytest.fixture
def account_claims(request: pytest.FixtureRequest) -> Mapping[str, object]:
    return getattr(request, "param", {})


@pytest.fixture
def storage() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def administrator(storage: MemoryStore) -> OAuthProxy:
    return OAuthProxy(
        upstream_authorization_endpoint=f"{_ISSUER}authorize",
        upstream_token_endpoint=f"{_ISSUER}token",
        upstream_client_id="umbod",
        token_verifier=TestIdentityVerifier({}),
        base_url="https://admin.umbod.test",
        client_storage=storage,
        jwt_signing_key="a" * 32,
    )


@pytest_asyncio.fixture
async def flow(account_claims: Mapping[str, object], storage: MemoryStore) -> AsyncIterator[OAuthFlow]:
    memberships = Memberships(
        {
            "role-a": ("admin",),
            "role-b": ("research",),
            "role-c": ("private",),
            "role-d": ("unheld",),
        }
    )
    provider = TestScopedOAuth(
        upstream_authorization_endpoint=f"{_ISSUER}authorize",
        upstream_token_endpoint=f"{_ISSUER}token",
        upstream_client_id="umbod",
        token_verifier=TestIdentityVerifier(account_claims),
        base_url="https://umbod.test",
        client_storage=storage,
        jwt_signing_key="a" * 32,
    )
    provider.scope_memberships = memberships
    provider.read_consent_group_labels = _read_group_labels
    app = Starlette(routes=provider.get_routes("/mcp"))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://umbod.test"
    ) as browser:
        yield OAuthFlow(provider, memberships, browser)


async def _start_login(browser: httpx2.AsyncClient) -> tuple[str, str]:
    registration = await browser.post(
        "/register",
        json={
            "redirect_uris": [_REDIRECT],
            "client_name": "MCP test client",
            "token_endpoint_auth_method": "none",
        },
    )
    assert registration.status_code == 201, registration.text
    client_id = registration.json()["client_id"]
    initial = await browser.get(
        "/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": _REDIRECT,
            "response_type": "code",
            "scope": "groups",
            "state": "client-state",
            "code_challenge": _CHALLENGE,
            "code_challenge_method": "S256",
        },
    )
    assert initial.is_redirect, initial.text
    login = await browser.get(initial.headers["location"])
    assert login.is_redirect and login.headers["location"].startswith(
        f"{_ISSUER}authorize?"
    ), login.text
    return client_id, _query(login, "state")


async def _start_consent(browser: httpx2.AsyncClient) -> tuple[str, httpx2.Response]:
    client_id, state = await _start_login(browser)
    return client_id, await _complete_login(browser, state)


async def _complete_login(browser: httpx2.AsyncClient, state: str) -> httpx2.Response:
    return await browser.get(
        "/auth/callback", params={"code": "provider-code", "state": state}
    )


def _field(response: httpx2.Response, name: str) -> str:
    match = re.search(rf'name="{name}" value="([^"]+)"', response.text)
    assert match is not None, response.text
    return match.group(1)


def _query(response: httpx2.Response, name: str) -> str:
    return parse_qs(urlsplit(response.headers["location"]).query)[name][0]


async def _approve(
    browser: httpx2.AsyncClient,
    page: httpx2.Response,
    selection: str | tuple[str, ...],
    *,
    action: str = "approve",
) -> httpx2.Response:
    selector = {"group_scope": selection} if selection else {}
    return await browser.post(
        "/consent?group=1",
        data={
            "action": action,
            "csrf_token": _field(page, "csrf_token"),
            **selector,
        },
    )


async def _exchange(
    browser: httpx2.AsyncClient, client_id: str, approval: httpx2.Response
) -> httpx2.Response:
    return await browser.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": _REDIRECT,
            "code_verifier": _VERIFIER,
            "code": _query(approval, "code"),
        },
    )


@pytest.mark.parametrize(
    ("account_claims", "expected"),
    [
        (
            {"email": " alex<work>@example.test ", "preferred_username": "alex"},
            "Signed in as <strong>alex&lt;work&gt;@example.test</strong>",
        ),
        (
            {"email": " ", "preferred_username": "alex.work"},
            "Signed in as <strong>alex.work</strong>",
        ),
        (
            {"email": "\u200b", "preferred_username": "alex.work"},
            "Signed in as <strong>alex.work</strong>",
        ),
        (
            {"email": "\ud800", "upn": "alex@work.example"},
            "Signed in as <strong>alex@work.example</strong>",
        ),
        (
            {"email": ["alex@example.test"], "preferred_username": False},
            "Account details unavailable",
        ),
        ({}, "Account details unavailable"),
    ],
    indirect=["account_claims"],
)
async def test_public_consent_shows_verified_account_before_permissions(
    flow: OAuthFlow, expected: str,
) -> None:
    _, page = await _start_consent(flow.browser)

    assert page.status_code == 200
    assert page.text.index(expected) < page.text.index("Permissions requested")
    assert page.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("action", "selection", "allowed"),
    [
        ("approve", "one:admin", ("admin",)),
        ("approve", ("one:research", "one:admin"), ("admin", "research")),
        ("approve", "all", ("admin", "private", "research")),
        ("approve_all", (), ("admin", "private", "research")),
    ],
)
async def test_scoped_consent_binds_a_connection_and_its_refreshed_token(
    flow: OAuthFlow, action: str, selection: str | tuple[str, ...], allowed: tuple[str, ...]
) -> None:
    client_id, page = await _start_consent(flow.browser)
    assert page.status_code == 200 and "location" not in page.headers
    approval = await _approve(flow.browser, page, selection, action=action)
    assert approval.status_code == 303 and _query(approval, "state") == "client-state"
    issued = await _exchange(flow.browser, client_id, approval)
    assert issued.status_code == 200, issued.text
    refresh = await flow.browser.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": issued.json()["refresh_token"],
        },
    )
    assert refresh.status_code == 200, refresh.text
    rules = await flow.memberships.capture()
    for response in (issued, refresh):
        token = await flow.provider.verify_token(response.json()["access_token"])
        assert token is not None
        assert resolve_mcp_groups(rules, token).group_ids == allowed


async def test_scoped_consent_displays_labels_only_for_resolved_memberships(flow: OAuthFlow) -> None:
    _, page = await _start_consent(flow.browser)

    assert '<span>Administrators</span>' in page.text
    assert '<span>research</span>' in page.text
    assert '<span>Private workspace</span>' in page.text
    assert 'value="one:unheld"' not in page.text


async def test_urlencoded_consent_accepts_more_than_eight_explicit_groups(flow: OAuthFlow) -> None:
    group_ids = tuple(f"group-{index}" for index in range(10))
    flow.memberships.mappings = {"role-a": (*group_ids, "unselected")}
    client_id, page = await _start_consent(flow.browser)

    approval = await _approve(flow.browser, page, tuple(f"one:{group_id}" for group_id in group_ids))
    issued = await _exchange(flow.browser, client_id, approval)

    token = await flow.provider.verify_token(issued.json()["access_token"])
    assert token is not None
    assert resolve_mcp_groups(await flow.memberships.capture(), token).group_ids == group_ids


async def test_pending_consent_is_not_an_authorization_code_on_either_listener(
    flow: OAuthFlow, administrator: OAuthProxy,
) -> None:
    client_id, page = await _start_consent(flow.browser)
    assert page.status_code == 200
    client = await administrator.get_client(client_id)
    assert client is not None
    pending = next(
        cookie.value
        for cookie in flow.browser.cookies.jar
        if cookie.name.startswith("umbod_mcp_group_")
    )
    assert await flow.provider.load_authorization_code(client, pending) is None
    assert await administrator.load_authorization_code(client, pending) is None


async def test_denied_consent_returns_the_client_state_without_an_authorization_code(flow: OAuthFlow) -> None:
    _, page = await _start_consent(flow.browser)
    denial = await flow.browser.post("/consent?group=1", data={"action": "deny", "csrf_token": _field(page, "csrf_token")})

    assert denial.status_code == 303
    assert _query(denial, "error") == "access_denied"
    assert _query(denial, "state") == "client-state"
    assert "code" not in parse_qs(urlsplit(denial.headers["location"]).query)


async def test_scoped_consent_requires_an_explicit_group_selection(flow: OAuthFlow) -> None:
    _, page = await _start_consent(flow.browser)
    rejected = await _approve(flow.browser, page, "")
    assert rejected.status_code == 400 and "location" not in rejected.headers


@pytest.mark.parametrize("selection", ["one:unheld", ("one:admin", "one:unheld")])
async def test_scoped_consent_rejects_a_group_not_available_to_the_user(
    flow: OAuthFlow, selection: str | tuple[str, ...]
) -> None:
    _, page = await _start_consent(flow.browser)
    rejected = await _approve(flow.browser, page, selection)
    assert rejected.status_code == 400 and "location" not in rejected.headers


async def test_separate_all_approval_rejects_submitted_individual_choices(flow: OAuthFlow) -> None:
    _, page = await _start_consent(flow.browser)

    rejected = await _approve(flow.browser, page, ("one:admin", "all"), action="approve_all")

    assert rejected.status_code == 400 and "location" not in rejected.headers


async def test_public_login_callback_requires_the_browser_that_started_sign_in(
    flow: OAuthFlow,
) -> None:
    _, state = await _start_login(flow.browser)
    flow.browser.cookies.clear()
    rejected = await _complete_login(flow.browser, state)
    assert rejected.status_code == 403 and "location" not in rejected.headers


async def test_scoped_consent_rejects_an_unbound_browser_submission(
    flow: OAuthFlow,
) -> None:
    _, page = await _start_consent(flow.browser)
    flow.browser.cookies.clear()
    rejected = await _approve(flow.browser, page, "one:admin")
    assert rejected.status_code == 400 and "location" not in rejected.headers


@pytest.mark.parametrize(
    ("selection", "lost_role"),
    [
        ("one:admin", "role-a"),
        (("one:research", "one:admin"), "role-a"),
        (("one:research", "one:admin"), "role-b"),
    ],
)
async def test_refresh_requires_new_authorization_when_a_selected_membership_was_lost(
    flow: OAuthFlow, selection: str | tuple[str, ...], lost_role: str
) -> None:
    client_id, page = await _start_consent(flow.browser)
    approval = await _approve(flow.browser, page, selection)
    issued = await _exchange(flow.browser, client_id, approval)
    assert issued.status_code == 200
    original = flow.memberships.mappings
    assert isinstance(original, Mapping)
    flow.memberships.mappings = {role: groups for role, groups in original.items() if role != lost_role}
    refreshed = await flow.browser.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": issued.json()["refresh_token"],
        },
    )
    assert refreshed.status_code == 401 and refreshed.json()["error"] == "invalid_grant"
    flow.memberships.mappings = original
    assert await flow.provider.verify_token(issued.json()["access_token"]) is None


async def test_scoped_connection_recovers_after_temporary_membership_unavailability(flow: OAuthFlow) -> None:
    client_id, page = await _start_consent(flow.browser)
    approval = await _approve(flow.browser, page, ("one:admin", "one:research"))
    issued = await _exchange(flow.browser, client_id, approval)
    token = issued.json()["access_token"]
    original = flow.memberships.mappings
    flow.memberships.mappings = MembershipRuleAvailability.UNAVAILABLE
    assert await flow.provider.verify_token(token) is None

    flow.memberships.mappings = original
    verified = await flow.provider.verify_token(token)
    assert verified is not None
    assert resolve_mcp_groups(await flow.memberships.capture(), verified).group_ids == ("admin", "research")


async def test_refresh_during_membership_outage_keeps_the_explicit_scope(flow: OAuthFlow) -> None:
    client_id, page = await _start_consent(flow.browser)
    approval = await _approve(flow.browser, page, ("one:admin", "one:research"))
    issued = await _exchange(flow.browser, client_id, approval)
    original = flow.memberships.mappings
    flow.memberships.mappings = MembershipRuleAvailability.UNAVAILABLE

    refreshed = await flow.browser.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": issued.json()["refresh_token"],
        },
    )

    assert refreshed.status_code == 200
    token = refreshed.json()["access_token"]
    assert await flow.provider.verify_token(token) is None
    flow.memberships.mappings = original
    verified = await flow.provider.verify_token(token)
    assert verified is not None
    assert resolve_mcp_groups(await flow.memberships.capture(), verified).group_ids == ("admin", "research")


@pytest.mark.parametrize("selection", ["one:admin", ("one:admin", "one:research")])
async def test_scoped_connection_requires_new_authorization_after_membership_loss(
    flow: OAuthFlow, selection: str | tuple[str, ...]
) -> None:
    client_id, page = await _start_consent(flow.browser)
    approval = await _approve(flow.browser, page, selection)
    issued = await _exchange(flow.browser, client_id, approval)
    access_token = issued.json()["access_token"]
    assert await flow.provider.verify_token(access_token) is not None
    original = flow.memberships.mappings
    flow.memberships.mappings = {"role-b": ("research",)}
    assert await flow.provider.verify_token(access_token) is None
    flow.memberships.mappings = original
    assert await flow.provider.verify_token(access_token) is None
