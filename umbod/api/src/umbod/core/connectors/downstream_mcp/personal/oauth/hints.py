from .authorization import PersonalOAuthProviderUnsupported
from .failures import OAuthEvidenceError
from .metadata import AutomaticIssuerSelection, DiscoverPersonalOAuthMetadata, PersonalOAuthMetadataResult
from .proposal import (
    ConfidentialSuggestion,
    DiscoveredHint,
    IssuerSelectionHint,
    ManualHint,
    PersonalOAuthHint,
    PublicSuggestion,
    SupportedMethod,
    UnavailableSuggestion,
)


_METHOD_PREFERENCE: tuple[SupportedMethod, ...] = ("none", "client_secret_basic", "client_secret_post")


def _project(result: PersonalOAuthMetadataResult) -> PersonalOAuthHint:
    if result.kind == "issuer_selection_required":
        return IssuerSelectionHint(kind=result.kind, endpoint_url=result.endpoint_url, issuer_urls=result.issuer_urls)
    client = result.automatic_client
    suggestion: ConfidentialSuggestion | PublicSuggestion | UnavailableSuggestion
    if client.kind == "dynamic_confidential":
        suggestion = ConfidentialSuggestion(kind=client.kind, token_endpoint_auth_method=client.token_endpoint_auth_method)
    elif client.kind == "dynamic_public":
        suggestion = PublicSuggestion(kind=client.kind)
    else:
        suggestion = UnavailableSuggestion(kind=client.kind)
    return DiscoveredHint(
        kind=result.kind,
        endpoint_url=result.endpoint_url,
        issuer_url=result.issuer_url,
        available_scopes=result.available_scopes,
        scope_source=result.scope_source,
        automatic_registration=result.automatic_registration,
        automatic_client=suggestion,
        token_endpoint_auth_methods=tuple(method for method in _METHOD_PREFERENCE if method in result.token_endpoint_auth_methods),
    )


async def discover_personal_hint(endpoint_url: str, *, require_public_ip: bool) -> PersonalOAuthHint:
    if not endpoint_url:
        return ManualHint(reason="missing_endpoint")
    try:
        from ...adapters.personal_oauth.factory import configured_personal_oauth_metadata_provider

        command = DiscoverPersonalOAuthMetadata(
            endpoint_url=endpoint_url, issuer_selection=AutomaticIssuerSelection(kind="automatic"),
        )
        async with configured_personal_oauth_metadata_provider(require_public_ip=require_public_ip) as provider:
            result = await provider.discover(command)
        if result.endpoint_url != endpoint_url:
            return ManualHint(reason="invalid_response")
        return _project(result)
    except OAuthEvidenceError as error:
        if error.evidence.reason == "invalid_response":
            return ManualHint(reason="invalid_response")
        return ManualHint(reason="unsupported" if isinstance(error, PersonalOAuthProviderUnsupported) else "unavailable")
    except ValueError:
        return ManualHint(reason="invalid_response")
    except Exception:
        return ManualHint(reason="unavailable")
