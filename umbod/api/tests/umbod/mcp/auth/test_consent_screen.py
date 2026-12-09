import base64
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastmcp.server.auth.oauth_proxy import consent as fastmcp_consent
from fastmcp.server.auth.oauth_proxy import ui as fastmcp_ui

from umbod.mcp.auth.consent_screen import (
    ConsentGroupChoice,
    ConsentInputs,
    create_group_consent_html,
    create_umbod_consent_html,
    install_umbod_consent_screen,
)


def test_umbod_consent_screen_uses_umbod_visual_language() -> None:
    html = create_umbod_consent_html(
        client_id="client-1",
        redirect_uri="https://example.com/callback",
        scopes=["tools"],
        txn_id="txn-1",
        csrf_token="csrf-1",
        client_name="Test Client",
        server_name="Umbod MCP",
    )

    favicon = re.search(r'href="data:image/svg\+xml;base64,([^"]+)"', html)
    assert favicon is not None
    assert base64.b64decode(favicon.group(1)) == (
        Path(__file__).resolve().parents[6] / "website/public/umbod-logo.svg"
    ).read_bytes()
    assert "Umbod" in html
    assert "color-scheme: light" in html
    assert "radial-gradient" not in html
    assert 'aria-label="Application header"' in html
    assert "Signed in as" not in html
    assert "Account details unavailable" not in html
    assert '<svg class="logo-mark"' in html
    assert '>AC</span>' not in html
    assert "outline: 3px solid var(--admin-focus)" in html
    assert "Allow access" in html
    assert "https://example.com/callback" in html
    assert "Permissions requested" in html
    assert "Discover and run tools made available through Umbod." in html
    assert 'class="shell"' in html


def test_umbod_consent_screen_theme_tokens_match_frontend() -> None:
    html = create_umbod_consent_html(
        client_id="client-1",
        redirect_uri="https://example.com/callback",
        scopes=[],
        txn_id="txn-1",
        csrf_token="csrf-1",
    )
    frontend_styles = (
        Path(__file__).resolve().parents[5] / "frontend/src/lib/styles/admin.css"
    ).read_text()
    palette = re.findall(r"--admin-[\w-]+: [^;]+;", html)

    assert palette
    assert all(token in frontend_styles for token in palette)


def test_umbod_consent_screen_explains_each_requested_scope() -> None:
    html = create_umbod_consent_html(
        client_id="client-1",
        redirect_uri="https://example.com/callback",
        scopes=["prompts", "resources", "custom<scope>"],
        txn_id="txn-1",
        csrf_token="csrf-1",
    )

    assert "View and use prompt templates made available through Umbod." in html
    assert "View resources made available through Umbod." in html
    assert "<li>Additional access: custom&lt;scope&gt;</li>" in html
    assert "<code>prompts, resources, custom&lt;scope&gt;</code>" in html


@pytest.mark.parametrize(
    ("scopes", "expected"),
    [
        (["openid", "email", "profile"], ["See your identity, email, and profile"]),
        (["profile"], ["View your basic profile"]),
        (["openid", "email"], ["Confirm your identity", "View your email address"]),
    ],
)
def test_consent_summary_describes_only_requested_identity_scopes(
    scopes: list[str], expected: list[str],
) -> None:
    page = create_umbod_consent_html("client-1", "/callback", scopes, "txn-1", "csrf-1")

    assert re.findall(r"<li>(.*?)</li>", page) == expected


def test_group_consent_distinguishes_membership_access_from_the_permission_picker() -> None:
    page = create_group_consent_html(
        ConsentInputs("client-1", "https://example.com/callback", ["groups"], "txn-1", "csrf-1"),
        "/consent?group=1",
        (ConsentGroupChoice('admin"team', "Admin < Team"),),
        {},
        account_label="",
    )

    assert "Read your group memberships" in page
    assert "<legend>Which groups should this app use?</legend>" in page
    assert 'type="checkbox" name="group_scope" value="one:admin&#34;team"' in page
    assert '<span>Admin &lt; Team</span>' in page
    assert 'value="approve_all" form="all-groups-consent">All my groups</button>' in page
    assert page.index("Admin &lt; Team") < page.index("Allow selected groups")
    assert page.index("Allow selected groups") < page.index("All my groups") < page.index("Technical details")
    assert page.index("<button type=\"submit\" name=\"action\" value=\"deny\"") < page.index("<details>")
    assert not re.search(r'<input[^>]*\bchecked\b', page)
    assert 'value="deny" class="secondary" formnovalidate' in page


class _ConsentFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, str | None]] = []
        self.inputs: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "form":
            self.forms.append(dict(attrs))
        if tag == "input":
            self.inputs.append(dict(attrs))


def test_group_consent_preserves_parsed_form_target_and_values() -> None:
    action = "/consent?group=1&mode=scope"
    parsed = _ConsentFormParser()
    parsed.feed(
        create_group_consent_html(
            ConsentInputs("client-1", "/callback", [], 'txn-"1', "csrf-<&>"),
            action,
            (ConsentGroupChoice('admin"&<>', "Admin"),),
            {},
            account_label="alex@example.test",
        )
    )

    assert parsed.forms == [
        {"method": "POST", "action": action},
        {"method": "POST", "action": action, "id": "all-groups-consent", "hidden": None},
    ]
    assert [(field["name"], field["value"]) for field in parsed.inputs] == [
        ("txn_id", 'txn-"1'),
        ("csrf_token", "csrf-<&>"),
        ("submit", "true"),
        ("group_scope", 'one:admin"&<>'),
        ("csrf_token", "csrf-<&>"),
    ]


def test_group_consent_offers_only_all_or_deny_when_no_memberships_are_available() -> None:
    page = create_group_consent_html(
        ConsentInputs("client-1", "/callback", [], "txn-1", "csrf-1"),
        "/consent?group=1",
        (),
        {},
        account_label="",
    )

    assert 'name="group_scope"' not in page
    assert 'name="action" value="approve"' not in page
    assert 'name="action" value="approve_all"' in page
    assert 'name="action" value="deny"' in page


def test_group_consent_distinguishes_groups_with_the_same_label() -> None:
    page = create_group_consent_html(
        ConsentInputs("client-1", "https://example.com/callback", [], "txn-1", "csrf-1"),
        "/consent?group=1",
        (ConsentGroupChoice("support-1", "Support"), ConsentGroupChoice("support-2", "Support")),
        {},
        account_label="",
    )

    assert "<span>Support<small>Group ID: support-1</small></span>" in page
    assert "<span>Support<small>Group ID: support-2</small></span>" in page


def test_umbod_consent_screen_preserves_consent_form_and_escapes_client_data() -> None:
    html = create_umbod_consent_html(
        client_id="client-1",
        redirect_uri='https://example.com/callback?value="unsafe"',
        scopes=[],
        txn_id='txn-"1',
        csrf_token='csrf-"1',
        client_name="<script>untrusted</script>",
    )

    assert "&lt;script&gt;untrusted&lt;/script&gt;" in html
    assert "No additional permissions" in html
    assert 'https://example.com/callback?value=&#34;unsafe&#34;' in html
    assert '<form method="POST" action="">' in html
    assert 'name="group_scope"' not in html
    assert 'name="txn_id" value="txn-&#34;1"' in html
    assert 'name="csrf_token" value="csrf-&#34;1"' in html
    assert 'name="submit" value="true"' in html
    assert 'name="action" value="approve"' in html
    assert 'name="action" value="deny"' in html
    assert "Content-Security-Policy" in html


@pytest.mark.parametrize("verified", [True, False])
def test_consent_shows_verified_domain_only_for_verified_clients(verified: bool) -> None:
    page = create_umbod_consent_html(
        "client-1", "/callback", [], "txn-1", "csrf-1",
        is_cimd_client=verified,
        cimd_domain="pi.dev",
    )

    assert ("Verified domain: <strong>pi.dev</strong>" in page) is verified


@pytest.mark.parametrize("policy", ["", "default-src 'self'"])
def test_consent_preserves_explicit_csp_policy(policy: str) -> None:
    page = create_umbod_consent_html(
        "client-1", "/callback", [], "txn-1", "csrf-1", csp_policy=policy,
    )

    assert ('http-equiv="Content-Security-Policy"' in page) is bool(policy)
    if policy:
        assert 'content="default-src &#39;self&#39;"' in page


def test_install_umbod_consent_screen_replaces_fastmcp_renderer() -> None:
    install_umbod_consent_screen()

    assert fastmcp_consent.create_consent_html is create_umbod_consent_html
    assert fastmcp_ui.create_consent_html is create_umbod_consent_html
