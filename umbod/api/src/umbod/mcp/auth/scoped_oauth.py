from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from functools import cached_property, partial
from hashlib import sha256
from secrets import token_urlsafe
from time import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.oauth_proxy.models import (
    ClientCode,
    ProxyDCRClient,
    UpstreamTokenSet,
)
from fastmcp.server.auth.oauth_proxy.proxy import OAuthProxy
from fastmcp.server.auth.providers.auth0 import Auth0Provider
from fastmcp.server.auth.providers.azure import AzureProvider
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.auth.redirect_validation import build_client_redirect
from joserfc.errors import JoseError
from mcp.server.auth.provider import AuthorizationCode, RefreshToken, TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import TypeAdapter
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from umbod.mcp.auth.consent_screen import (
    ConsentGroupChoice,
    ConsentInputs,
    create_group_consent_html,
)
from umbod.mcp.auth.group_consent import (
    BoundConsent,
    ConsentPrompt,
    ConsentRejection,
    GroupConsent,
    PendingGroupConsent,
    parse_group_selection,
)
from umbod.mcp.auth.group_scope import (
    ALL_MCP_GROUPS,
    AllMcpGroups,
    GroupScopePolicy,
    GroupScopeStatus,
    McpGroupScope,
    ScopeMembershipSource,
)
from umbod.mcp.auth.scoped_consent_store import ScopedConsentStore
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken

_GROUP_CONSENT_PATH = "/consent?group=1"
_LOGIN_BINDING_TTL = 15 * 60
_SCOPE_KEY = "umbod_mcp_group_scope"
_SCOPE_ADAPTER: TypeAdapter[McpGroupScope] = TypeAdapter(McpGroupScope)
_ISSUING_SCOPE: ContextVar[McpGroupScope] = ContextVar(
    "umbod_issuing_mcp_scope", default=ALL_MCP_GROUPS
)
_PRIVATE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def _group_consent_cookie(csrf: str) -> str:
    return f"umbod_mcp_group_{sha256(csrf.encode()).hexdigest()[:32]}"


def _authorization_error() -> HTMLResponse:
    return HTMLResponse(
        "Authorization could not be completed. Restart sign-in from your MCP client.",
        status_code=400,
        headers=_PRIVATE_HEADERS,
    )


def _signed_scope(payload: Mapping[str, object]) -> McpGroupScope:
    claims = payload.get("upstream_claims")
    if not isinstance(claims, Mapping) or _SCOPE_KEY not in claims:
        return ALL_MCP_GROUPS
    return _SCOPE_ADAPTER.validate_python(claims[_SCOPE_KEY])


def _consent_account_label(claims: Mapping[str, object]) -> str:
    for key in ("email", "preferred_username", "upn", "unique_name"):
        value = claims.get(key)
        if isinstance(value, str) and (label := value.strip()) and label.isprintable():
            return label
    return ""


ReadConsentGroupLabels = Callable[[tuple[str, ...]], Awaitable[Mapping[str, str]]]


class ScopedOAuthProxy(OAuthProxy):
    scope_memberships: ScopeMembershipSource
    read_consent_group_labels: ReadConsentGroupLabels

    @cached_property
    def _scope_policy(self) -> GroupScopePolicy:
        return GroupScopePolicy(self.scope_memberships)

    @cached_property
    def _group_consent(self) -> GroupConsent[ClientCode]:
        return GroupConsent(
            ScopedConsentStore(self._client_storage),
            self._scope_policy,
            time,
            partial(token_urlsafe, 32),
        )

    async def _handle_consent(self, request: Request) -> Response:
        if request.method == "POST" and request.query_params.get("group") == "1":
            return await self._approve_group_consent(request)
        return await super()._handle_consent(request)

    async def _show_consent_page(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        transaction_id = request.query_params.get("txn_id", "")
        if not transaction_id:
            return _authorization_error()
        transaction = await self._transaction_store.get(key=transaction_id)
        if (
            transaction is None
            or transaction.consent_token
            or not self._validate_client_redirect_uri(transaction.client_redirect_uri)
        ):
            return _authorization_error()
        binding = token_urlsafe(32)
        transaction.consent_token = binding
        await self._transaction_store.put(
            key=transaction_id, value=transaction, ttl=_LOGIN_BINDING_TTL
        )
        upstream = self._build_upstream_authorize_url(
            transaction_id, transaction.model_dump()
        )
        response = RedirectResponse(upstream, status_code=302, headers=_PRIVATE_HEADERS)
        self._set_consent_binding_cookie(response, transaction_id, binding)
        return response

    async def _handle_idp_callback(
        self, request: Request
    ) -> HTMLResponse | RedirectResponse:
        response = await super()._handle_idp_callback(request)
        if not isinstance(response, RedirectResponse):
            return response
        query = parse_qs(
            urlsplit(response.headers["location"]).query, keep_blank_values=True
        )
        codes = query.get("code", [])
        if not codes:
            return response
        if len(codes) != 1 or len(query.get("state", [])) != 1:
            return _authorization_error()
        code = await self._code_store.get(key=codes[0])
        if not isinstance(code, ClientCode):
            return _authorization_error()
        page = await self._show_group_consent(code, query["state"][0])
        for cookie in response.headers.getlist("set-cookie"):
            page.headers.append("Set-Cookie", cookie)
        return page

    async def _show_group_consent(
        self, code: ClientCode, client_state: str
    ) -> HTMLResponse:
        claims = await self._code_claims(code)
        prompt = await self._group_consent.begin(
            code, client_state, claims, self._retire_unapproved_code
        )
        if isinstance(prompt, ConsentRejection):
            return _authorization_error()
        return await self._render_group_consent(prompt, _consent_account_label(claims))

    async def _retire_unapproved_code(self, code: ClientCode) -> bool:
        return await self._code_store.delete(key=code.code)

    async def _render_group_consent(
        self, prompt: ConsentPrompt[ClientCode], account_label: str
    ) -> HTMLResponse:
        code = prompt.binding.pending.code
        csrf = prompt.binding.pending.csrf
        url = f"{str(self.base_url).rstrip('/')}{_GROUP_CONSENT_PATH}"
        client = await self.get_client(code.client_id)
        verified_domain = (
            isinstance(client, ProxyDCRClient) and client.cimd_document is not None
        )
        display_options = {
            "client_name": client.client_name if client else "",
            "client_website_url": str(client.client_uri)
            if client and client.client_uri
            else "",
            "is_cimd_client": verified_domain,
            "cimd_domain": urlsplit(code.client_id).hostname if verified_domain else "",
            "csp_policy": self._consent_csp_policy,
        }
        page = create_group_consent_html(
            ConsentInputs(code.client_id, code.redirect_uri, code.scopes, "", csrf),
            url,
            await self._consent_group_choices(prompt.group_ids),
            display_options,
            account_label=account_label,
        )
        response = HTMLResponse(page, headers=_PRIVATE_HEADERS)
        response.set_cookie(
            _group_consent_cookie(csrf),
            prompt.binding.handle,
            max_age=int(prompt.lifetime),
            httponly=True,
            secure=url.startswith("https:"),
            samesite="lax",
        )
        return response

    async def _consent_group_choices(
        self, group_ids: tuple[str, ...]
    ) -> tuple[ConsentGroupChoice, ...]:
        if not group_ids:
            return ()
        labels = await self.read_consent_group_labels(group_ids)
        return tuple(
            ConsentGroupChoice(group_id, labels.get(group_id) or group_id)
            for group_id in group_ids
        )

    async def _approve_group_consent(self, request: Request) -> Response:
        async with request.form(max_files=0, max_fields=128, max_part_size=4096) as form:
            csrf = form.get("csrf_token")
            action = form.get("action")
            selections = form.getlist("group_scope")
        if not isinstance(csrf, str) or len(csrf) != 43 or not csrf.isascii():
            return _authorization_error()
        handle = request.cookies.get(_group_consent_cookie(csrf), "")
        if not handle:
            return _authorization_error()
        binding = await self._group_consent.bind(handle, csrf)
        if isinstance(binding, ConsentRejection):
            return _authorization_error()
        if action == "deny" and await self._group_consent.deny(binding):
            return self._finish_group_consent(
                binding.pending, {"error": "access_denied"}
            )
        if action == "approve_all" and not selections:
            return await self._approve_scope(binding, ALL_MCP_GROUPS)
        if action != "approve":
            return _authorization_error()
        scope = parse_group_selection(selections)
        if isinstance(scope, ConsentRejection):
            return _authorization_error()
        return await self._approve_scope(binding, scope)

    async def _approve_scope(
        self,
        binding: BoundConsent[ClientCode],
        scope: McpGroupScope,
    ) -> Response:
        code = binding.pending.code
        claims = await self._code_claims(code)
        if not self._validate_client_redirect_uri(code.redirect_uri):
            return _authorization_error()
        approval = await self._group_consent.approve(binding, scope, claims)
        if isinstance(approval, ConsentRejection):
            return _authorization_error()
        issued = token_urlsafe(32)
        tokens = {**code.idp_tokens, _SCOPE_KEY: approval.scope.model_dump()}
        await self._code_store.put(
            key=issued,
            value=code.model_copy(update={"code": issued, "idp_tokens": tokens}),
            ttl=approval.lifetime,
        )
        return self._finish_group_consent(binding.pending, {"code": issued})

    def _finish_group_consent(
        self, pending: PendingGroupConsent[ClientCode], result: dict[str, str]
    ) -> RedirectResponse:
        url = build_client_redirect(
            pending.code.redirect_uri,
            {**result, "state": pending.client_state},
            iss=str(self.issuer_url),
        )
        response = RedirectResponse(url, status_code=303, headers=_PRIVATE_HEADERS)
        response.delete_cookie(_group_consent_cookie(pending.csrf))
        return response

    async def _code_claims(self, code: ClientCode) -> Mapping[str, object]:
        access_token = code.idp_tokens.get("access_token")
        if not isinstance(access_token, str):
            return {}
        upstream = UpstreamTokenSet(
            upstream_token_id="",
            access_token=access_token,
            refresh_token=None,
            refresh_token_expires_at=None,
            expires_at=code.expires_at,
            token_type="Bearer",
            scope=" ".join(code.scopes),
            client_id=code.client_id,
            created_at=code.created_at,
            raw_token_data=code.idp_tokens,
        )
        verification_token = self._get_verification_token(upstream)
        if not isinstance(verification_token, str):
            return {}
        verified = await self._token_validator.verify_token(verification_token)
        return verified.claims if verified else {}

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        code = await self._code_store.get(key=authorization_code.code)
        if not isinstance(code, ClientCode) or _SCOPE_KEY not in code.idp_tokens:
            raise TokenError("invalid_grant", "Group consent was not completed")
        scope = _SCOPE_ADAPTER.validate_python(code.idp_tokens[_SCOPE_KEY])
        binding = _ISSUING_SCOPE.set(scope)
        try:
            return await super().exchange_authorization_code(client, authorization_code)
        finally:
            _ISSUING_SCOPE.reset(binding)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        try:
            scope = _signed_scope(
                self.jwt_issuer.verify_token(
                    refresh_token.token, expected_token_use="refresh"
                )
            )
        except JoseError, ValueError:
            raise TokenError("invalid_grant", "Invalid group scope") from None
        binding = _ISSUING_SCOPE.set(scope)
        try:
            renewed = await super().exchange_refresh_token(
                client, refresh_token, scopes
            )
        finally:
            _ISSUING_SCOPE.reset(binding)
        if isinstance(scope, AllMcpGroups):
            return renewed
        checked = await self._load_scoped_access_token(renewed.access_token)
        if isinstance(checked, GroupScopedAccessToken) or checked is GroupScopeStatus.UNAVAILABLE:
            return renewed
        raise TokenError("invalid_grant", "Selected group access is no longer available")

    async def _extract_upstream_claims(
        self, idp_tokens: dict[str, Any]
    ) -> dict[str, Any]:
        upstream = await super()._extract_upstream_claims(idp_tokens)
        return {**(upstream or {}), _SCOPE_KEY: _ISSUING_SCOPE.get().model_dump()}

    async def load_access_token(self, token: str) -> AccessToken | None:
        checked = await self._load_scoped_access_token(token)
        return checked if isinstance(checked, GroupScopedAccessToken) else None

    async def _load_scoped_access_token(
        self, token: str
    ) -> GroupScopedAccessToken | GroupScopeStatus | None:
        verified = await super().load_access_token(token)
        if verified is None:
            return None
        try:
            payload = self.jwt_issuer.verify_token(token)
            scope = _signed_scope(payload)
        except JoseError, ValueError:
            return None
        status = await self._scope_policy.check(verified.claims, scope)
        if status is GroupScopeStatus.MEMBERSHIP_LOST:
            mapping = await self._jti_mapping_store.get(key=payload["jti"])
            if mapping is not None:
                await self._end_grant(mapping.upstream_token_id)
        if status is not GroupScopeStatus.ALLOWED:
            return status
        return GroupScopedAccessToken(**verified.model_dump(), group_scope=scope)


class ScopedGoogleProvider(ScopedOAuthProxy, GoogleProvider):
    pass


class ScopedAzureProvider(ScopedOAuthProxy, AzureProvider):
    pass


class ScopedAuth0Provider(ScopedOAuthProxy, Auth0Provider):
    pass
