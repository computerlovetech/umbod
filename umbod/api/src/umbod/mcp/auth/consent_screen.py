from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from fastmcp.server.auth.oauth_proxy import consent as fastmcp_consent
from fastmcp.server.auth.oauth_proxy import ui as fastmcp_ui
from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape


_REQUIRED_OPTION_KEYS = ("client_id", "redirect_uri", "scopes", "txn_id", "csrf_token")
_DEFAULT_CSP_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src https: data:; base-uri 'none'"
)
_IDENTITY_SCOPES = frozenset({"openid", "email", "profile"})
_SCOPE_LABELS = {
    "tools": "Discover and run tools made available through Umbod.",
    "prompts": "View and use prompt templates made available through Umbod.",
    "resources": "View resources made available through Umbod.",
    "openid": "Confirm your identity",
    "profile": "View your basic profile",
    "email": "View your email address",
    "groups": "Read your group memberships",
    "offline_access": "Stay connected when you’re away",
}
_TEMPLATE = Environment(
    loader=PackageLoader("umbod.mcp.auth"),
    autoescape=select_autoescape(("html",)),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
).get_template("consent.html")


@dataclass(frozen=True)
class ConsentInputs:
    client_id: str
    redirect_uri: str
    scopes: list[str]
    txn_id: str
    csrf_token: str


@dataclass(frozen=True)
class ConsentGroupChoice:
    group_id: str
    label: str


@dataclass(frozen=True)
class _GroupOption:
    value: str
    label: str
    description: str


def create_umbod_consent_html(*args: object, **options: object) -> str:
    inputs, display_options = _consent_arguments(args, options)
    return _render_consent(inputs, display_options, "", ())


def install_umbod_consent_screen() -> None:
    fastmcp_ui.create_consent_html = create_umbod_consent_html
    fastmcp_consent.create_consent_html = create_umbod_consent_html


def _consent_arguments(
    args: tuple[object, ...],
    options: dict[str, object],
) -> tuple[ConsentInputs, dict[str, object]]:
    display_options = dict(options)
    if args:
        values = args
    else:
        values = tuple(display_options.pop(key, None) for key in _REQUIRED_OPTION_KEYS)
    if len(values) != 5:
        raise TypeError("create_umbod_consent_html requires 5 arguments")
    client_id, redirect_uri, scopes, txn_id, csrf_token = values
    if not isinstance(client_id, str) or not isinstance(redirect_uri, str):
        raise TypeError("client_id and redirect_uri must be strings")
    if not isinstance(txn_id, str) or not isinstance(csrf_token, str):
        raise TypeError("txn_id and csrf_token must be strings")
    if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
        raise TypeError("scopes must be a list of strings")
    return ConsentInputs(client_id, redirect_uri, scopes, txn_id, csrf_token), display_options


def _render_consent(
    inputs: ConsentInputs,
    options: dict[str, object],
    action: str,
    groups: tuple[_GroupOption, ...],
) -> str:
    return _TEMPLATE.render(
        inputs=inputs,
        action=action,
        groups=groups,
        permissions=_permission_labels(inputs.scopes),
        title=_string_option(options.get("title"), "") or "Umbod Access Request",
        client_name=_string_option(options.get("client_name"), "") or inputs.client_id,
        client_website=_string_option(options.get("client_website_url"), "") or "N/A",
        server_name=_string_option(options.get("server_name"), "") or "Umbod",
        server_website=_string_option(options.get("server_website_url"), ""),
        server_icon=_string_option(options.get("server_icon_url"), ""),
        verified_domain=_string_option(options.get("cimd_domain"), "")
        if options.get("is_cimd_client") is True else "",
        csp_policy=_string_option(options.get("csp_policy"), _DEFAULT_CSP_POLICY),
    )


def _permission_labels(scopes: list[str]) -> tuple[str, ...]:
    combine_identity = _IDENTITY_SCOPES.issubset(scope.lower() for scope in scopes)
    labels = (
        "See your identity, email, and profile"
        if combine_identity and scope.lower() in _IDENTITY_SCOPES
        else _SCOPE_LABELS.get(scope.lower(), f"Additional access: {scope}")
        for scope in scopes
    )
    return tuple(dict.fromkeys(labels))


def create_group_consent_html(
    inputs: ConsentInputs,
    action: str,
    choices: tuple[ConsentGroupChoice, ...],
    display_options: dict[str, object],
) -> str:
    all_groups = _GroupOption("all", "All my groups", "Uses all your group permissions.")
    label_counts = Counter(choice.label for choice in choices)
    label_counts[all_groups.label] += 1
    groups = tuple(
        _GroupOption(
            f"one:{choice.group_id}",
            choice.label,
            f"Group ID: {choice.group_id}" if label_counts[choice.label] > 1 else "",
        )
        for choice in choices
    )
    return _render_consent(inputs, display_options, action, (*groups, all_groups))


def _string_option(value: object, fallback: str) -> str:
    return value if isinstance(value, str) else fallback
