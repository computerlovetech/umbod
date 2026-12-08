from collections.abc import Mapping
from contextvars import ContextVar
from functools import cached_property
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from time import time
from typing import Any, Protocol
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
from key_value.aio.adapters.pydantic import PydanticAdapter
from mcp.server.auth.provider import AuthorizationCode, RefreshToken, TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import TypeAdapter
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from umbod.core.callers.membership import (
    GroupMembershipResolver,
    MembershipRuleAvailability,
)
from umbod.mcp.auth.consent_screen import ConsentInputs, create_group_consent_html
from umbod.mcp.auth.group_scope import (
    ALL_MCP_GROUPS,
    GroupScopedAccessToken,
    McpGroupScope,
    OneMcpGroup,
    restrict_group_membership,
)
from umbod.proxies import Model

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


class ScopeMembershipSource(Protocol):
    async def capture(self) -> GroupMembershipResolver: ...


class PendingGroupConsent(Model):
    code: ClientCode
    csrf: str
    client_state: str


def _group_consent_cookie(csrf: str) -> str:
    return f"umbod_mcp_group_{sha256(csrf.encode()).hexdigest()[:32]}"


def _authorization_error() -> HTMLResponse:
    return HTMLResponse(
        "Authorization could not be completed. Restart sign-in from your MCP client.",
        status_code=400,
        headers=_PRIVATE_HEADERS,
    )


def _submitted_scope(value: str) -> McpGroupScope:
    if value == "all":
        return ALL_MCP_GROUPS
    selector, separator, group = value.partition(":")
    if selector == "one" and separator and group:
        return OneMcpGroup(kind="one", group_id=group)
    raise ValueError("Invalid MCP group scope")


def _signed_scope(payload: Mapping[str, object]) -> McpGroupScope:
    claims = payload.get("upstream_claims")
    if not isinstance(claims, Mapping) or _SCOPE_KEY not in claims:
        return ALL_MCP_GROUPS
    return _SCOPE_ADAPTER.validate_python(claims[_SCOPE_KEY])


class ScopedOAuthProxy(OAuthProxy):
    scope_memberships: ScopeMembershipSource

    @cached_property
    def _pending_group_consent(self) -> PydanticAdapter[PendingGroupConsent]:
        return PydanticAdapter(
            key_value=self._client_storage,
            pydantic_model=PendingGroupConsent,
            default_collection="umbod-pending-group-consent",
            raise_on_validation_error=True,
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
        if not claims:
            return _authorization_error()
        rules = await self.scope_memberships.capture()
        groups = rules.resolve_verified(claims)
        csrf = token_urlsafe(32)
        pending = PendingGroupConsent(code=code, csrf=csrf, client_state=client_state)
        lifetime = code.expires_at - time()
        if lifetime <= 0 or not await self._code_store.delete(key=code.code):
            return _authorization_error()
        handle = token_urlsafe(32)
        await self._pending_group_consent.put(key=handle, value=pending, ttl=lifetime)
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
            groups.group_ids,
            display_options,
        )
        response = HTMLResponse(page, headers=_PRIVATE_HEADERS)
        response.set_cookie(
            _group_consent_cookie(csrf),
            handle,
            max_age=int(lifetime),
            httponly=True,
            secure=url.startswith("https:"),
            samesite="lax",
        )
        return response

    async def _approve_group_consent(self, request: Request) -> Response:
        async with request.form(max_fields=8, max_files=0) as form:
            csrf = form.get("csrf_token")
            action = form.get("action")
            selections = form.getlist("group_scope")
        if not isinstance(csrf, str) or len(csrf) != 43 or not csrf.isascii():
            return _authorization_error()
        handle = request.cookies.get(_group_consent_cookie(csrf), "")
        if not handle:
            return _authorization_error()
        pending = await self._pending_group_consent.get(key=handle)
        if (
            pending is None
            or pending.code.expires_at <= time()
            or not compare_digest(csrf, pending.csrf)
        ):
            return _authorization_error()
        if action == "deny" and await self._pending_group_consent.delete(key=handle):
            return self._finish_group_consent(pending, {"error": "access_denied"})
        selected = selections[0] if selections else "all"
        if action != "approve" or len(selections) > 1 or not isinstance(selected, str):
            return _authorization_error()
        try:
            scope = _submitted_scope(selected)
        except ValueError:
            return _authorization_error()
        return await self._approve_scope(handle, pending, scope)

    async def _approve_scope(
        self, handle: str, pending: PendingGroupConsent, scope: McpGroupScope
    ) -> Response:
        code = pending.code
        claims = await self._code_claims(code)
        if not claims or not self._validate_client_redirect_uri(code.redirect_uri):
            return _authorization_error()
        rules = await self.scope_memberships.capture()
        if (
            isinstance(scope, OneMcpGroup)
            and not restrict_group_membership(rules, claims, scope).group_ids
        ):
            return _authorization_error()
        lifetime = code.expires_at - time()
        if lifetime <= 0 or not await self._pending_group_consent.delete(key=handle):
            return _authorization_error()
        issued = token_urlsafe(32)
        tokens = {**code.idp_tokens, _SCOPE_KEY: scope.model_dump()}
        await self._code_store.put(
            key=issued,
            value=code.model_copy(update={"code": issued, "idp_tokens": tokens}),
            ttl=lifetime,
        )
        return self._finish_group_consent(pending, {"code": issued})

    def _finish_group_consent(
        self, pending: PendingGroupConsent, result: dict[str, str]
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
        if (
            isinstance(scope, OneMcpGroup)
            and await self.load_access_token(renewed.access_token) is None
        ):
            raise TokenError(
                "invalid_grant", "Selected group access is no longer available"
            )
        return renewed

    async def _extract_upstream_claims(
        self, idp_tokens: dict[str, Any]
    ) -> dict[str, Any]:
        upstream = await super()._extract_upstream_claims(idp_tokens)
        return {**(upstream or {}), _SCOPE_KEY: _ISSUING_SCOPE.get().model_dump()}

    async def load_access_token(self, token: str) -> AccessToken | None:
        verified = await super().load_access_token(token)
        if verified is None:
            return None
        try:
            payload = self.jwt_issuer.verify_token(token)
            scope = _signed_scope(payload)
        except JoseError, ValueError:
            return None
        if isinstance(scope, OneMcpGroup):
            rules = await self.scope_memberships.capture()
            if not restrict_group_membership(rules, verified.claims, scope).group_ids:
                if rules.overrides is not MembershipRuleAvailability.UNAVAILABLE:
                    mapping = await self._jti_mapping_store.get(key=payload["jti"])
                    if mapping is not None:
                        await self._end_grant(mapping.upstream_token_id)
                return None
        return GroupScopedAccessToken(**verified.model_dump(), group_scope=scope)


class ScopedGoogleProvider(ScopedOAuthProxy, GoogleProvider):
    pass


class ScopedAzureProvider(ScopedOAuthProxy, AzureProvider):
    pass


class ScopedAuth0Provider(ScopedOAuthProxy, Auth0Provider):
    pass
