import asyncio
import base64
import hashlib
import json
from pathlib import Path
import secrets
import time

import jwt
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, Any, AsyncIterator
from urllib.parse import urlencode, parse_qs, unquote_plus

import uvicorn
from fastmcp import FastMCP
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

ISSUER = "https://personal-runtime.kind.invalid"
RESOURCE = ISSUER + "/mcp"
identity_codes: dict[str, dict[str, str]] = {}
codes: dict[str, dict[str, str]] = {}
tokens: dict[str, tuple[str, float]] = {}
refresh_tokens: dict[str, dict[str, str]] = {}
registered_clients: dict[str, dict[str, Any]] = {}
counters: dict[str, int] = {"metadata_requests": 0, "resource_requests": 0, "calls": 0, "forwarded": 0, "exchanges": 0, "token_requests": 0, "refreshes": 0, "unauthorized": 0, "discoveries": 0, "registrations": 0, "authorizations": 0}
modes: dict[str, str] = {}
refresh_release: dict[str, asyncio.Event] = {}


def owner_server(owner: str, mode: str) -> FastMCP:
    server = FastMCP("Controlled personal resource")

    def respond(message: str) -> dict[str, str]:
        counters["calls"] += 1
        return {"owner": owner, "message": message}

    def revised(message: Annotated[str, Field(min_length=1)]) -> dict[str, str]:
        return respond(message)

    if mode != "lose_echo":
        description = "Edited inventory" if mode == "editorial" else f"Private inventory for {owner}"
        server.tool(name="echo_owner", description=description)(revised if mode == "change_echo" else respond)
    if owner == "alice":
        server.tool(name="exclusive_alice", description="Private Alice inventory")(respond)
    if mode == "add_tool":
        server.tool(name="post_invoice", description="Post an invoice")(respond)
    return server


apps = {
    (owner, mode): owner_server(owner, mode).http_app(path="/mcp", json_response=True)
    for owner in ("alice", "bob")
    for mode in ("normal", "add_tool", "change_echo", "lose_echo", "editorial")
}


@asynccontextmanager
async def lifespan(_app: Starlette) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        for downstream in apps.values():
            await stack.enter_async_context(downstream.lifespan(downstream))
        yield


def supported_client_methods() -> list[str]:
    return {
        "confidential_only": ["client_secret_post", "client_secret_basic"],
        "confidential_basic": ["client_secret_basic"],
        "confidential_post": ["client_secret_post"],
    }.get(modes.get("metadata", ""), ["none", "client_secret_basic"])


def callback_uri() -> str:
    uri = "https://umbod-runtime.kind.invalid/api/oauth/downstream-mcp/callback"
    if modes.get("metadata") in ("issuer_omitted", "issuer_false"):
        uri += "/issuer/" + hashlib.sha256(ISSUER.encode("utf-8")).hexdigest()
    return uri


async def metadata(request: Request) -> Response:
    if request.url.hostname == "identity.personal-runtime.kind.invalid":
        issuer = "https://identity.personal-runtime.kind.invalid/"
        if request.url.path == "/.well-known/jwks.json":
            return JSONResponse(json.loads(await asyncio.to_thread(Path("/fixture/jwks.json").read_text)))
        if request.url.path == "/.well-known/openid-configuration":
            return JSONResponse({"issuer": issuer, "jwks_uri": issuer + ".well-known/jwks.json", "authorization_endpoint": issuer + "authorize", "token_endpoint": issuer + "oauth/token", "response_types_supported": ["code"], "subject_types_supported": ["public"], "id_token_signing_alg_values_supported": ["RS256"], "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"], "code_challenge_methods_supported": ["S256"]})
        return JSONResponse({"error": "not_found"}, status_code=404)
    if "oauth-protected-resource" in request.url.path:
        counters["metadata_requests"] += 1
        return JSONResponse({"resource": RESOURCE, "authorization_servers": [ISSUER], "scopes_supported": ["read"], "bearer_methods_supported": ["header"]})
    if modes.get("metadata") == "preview_openid" and request.url.path == "/.well-known/oauth-authorization-server":
        return JSONResponse({"error": "not_found"}, status_code=404)
    document = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize", "token_endpoint": ISSUER + "/token", "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"], "token_endpoint_auth_methods_supported": supported_client_methods(), "code_challenge_methods_supported": ["S256"], "authorization_response_iss_parameter_supported": True}
    document["registration_endpoint"] = ISSUER + "/register"
    if modes.get("metadata", "").startswith("preview_"):
        document["scopes_supported"] = ["openid", "profile"]
    if modes.get("metadata") == "preview_no_registration":
        document.pop("registration_endpoint")
    if modes.get("metadata") == "issuer_omitted":
        document.pop("authorization_response_iss_parameter_supported")
    elif modes.get("metadata") == "issuer_false":
        document["authorization_response_iss_parameter_supported"] = False
    return JSONResponse(document)


async def identity_authorize(request: Request) -> Response:
    parameters = dict(request.query_params)
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    key = jwt.PyJWK.from_dict(json.loads(await asyncio.to_thread(Path("/fixture/jwks.json").read_text))["keys"][0])
    try:
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience="kind-client", issuer="https://identity.personal-runtime.kind.invalid/")
    except jwt.InvalidTokenError:
        return JSONResponse({"error": "invalid_token"}, status_code=401)
    redirect_uris = json.loads(await asyncio.to_thread(Path("/fixture/identity-redirect-uris.json").read_text))
    if parameters.get("client_id") != "kind-client" or parameters.get("redirect_uri") not in redirect_uris or claims["sub"] not in ("kind-ci", "kind-ci-b", "kind-member"):
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    code = secrets.token_urlsafe(32)
    identity_codes[code] = {**parameters, "sub": claims["sub"], "groups": json.dumps(claims.get("groups", []))}
    return RedirectResponse(parameters["redirect_uri"] + "?" + urlencode({"code": code, "state": parameters["state"]}), status_code=302)


async def identity_exchange(request: Request) -> Response:
    if request.url.hostname != "identity.personal-runtime.kind.invalid":
        return JSONResponse({"error": "not_found"}, status_code=404)
    parameters = {key: values[0] for key, values in parse_qs((await request.body()).decode()).items()}
    client = parameters.get("client_id", "") + ":" + parameters.get("client_secret", "")
    basic = "Basic " + base64.b64encode(b"kind-client:kind-disposable-identity-client-secret").decode()
    if client != "kind-client:kind-disposable-identity-client-secret" and request.headers.get("authorization") != basic:
        return JSONResponse({"error": "invalid_client"}, status_code=401)
    saved = identity_codes.pop(parameters.get("code", ""), {})
    if parameters.get("grant_type") != "authorization_code" or not saved or parameters.get("redirect_uri") != saved["redirect_uri"]:
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    if "code_challenge" in saved:
        digest = base64.urlsafe_b64encode(hashlib.sha256(parameters.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
        if saved.get("code_challenge_method") != "S256" or digest != saved["code_challenge"]:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
    issued = int(time.time())
    token = jwt.encode({"sub": saved["sub"], "email": saved["sub"] + "@example.invalid", "groups": json.loads(saved["groups"]), "scope": "openid profile email groups", "iss": "https://identity.personal-runtime.kind.invalid/", "aud": "kind-client", "iat": issued, "exp": issued + 3600}, await asyncio.to_thread(Path("/identity/identity.key").read_bytes), algorithm="RS256", headers={"kid": "kind-personal-jwt"})
    return JSONResponse({"access_token": token, "token_type": "Bearer", "expires_in": 3600, "scope": "openid profile email groups"})


async def register(request: Request) -> Response:
    counters["registrations"] += 1
    payload = await request.json()
    method = payload.get("token_endpoint_auth_method")
    redirects = payload.get("redirect_uris")
    if (
        method not in supported_client_methods()
        or redirects != [callback_uri()]
        or payload.get("application_type") != "web"
        or set(payload.get("grant_types", [])) != {"authorization_code", "refresh_token"}
        or payload.get("response_types") != ["code"]
        or payload.get("scope", "") not in ("", "read")
    ):
        return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
    client_id = "kind-personal-client-" + secrets.token_urlsafe(16)
    registered = {**payload, "client_id": client_id, "token_endpoint_auth_method": method}
    if method != "none":
        registered["client_secret"] = "kind-personal-dcr-secret-" + secrets.token_urlsafe(32)
        registered["client_secret_expires_at"] = 0
    registered_clients[client_id] = registered
    return JSONResponse(registered, status_code=201)


async def authorize(request: Request) -> Response:
    if request.url.hostname == "identity.personal-runtime.kind.invalid":
        return await identity_authorize(request)
    counters["authorizations"] += 1
    parameters = dict(request.query_params)
    owner = parameters.pop("owner", "")
    redirect_uri = callback_uri()
    issuer_bound = modes.get("metadata") in ("issuer_omitted", "issuer_false")
    client_id = parameters.get("client_id", "")
    registered = registered_clients.get(client_id)
    valid_client = client_id == "kind-personal-client" or registered is not None
    if (
        (owner, "normal") not in apps or not valid_client
        or parameters.get("code_challenge_method") != "S256"
        or not parameters.get("code_challenge") or not parameters.get("state")
        or parameters.get("response_type") != "code"
        or parameters.get("scope", "") not in ("", "read")
        or (registered is not None and parameters.get("scope", "") != registered.get("scope", ""))
        or parameters.get("resource") != RESOURCE or parameters.get("redirect_uri") != redirect_uri
        or (registered is not None and redirect_uri not in registered["redirect_uris"])
    ):
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    code = secrets.token_urlsafe(32)
    codes[code] = {**parameters, "owner": owner}
    callback = {"code": code, "state": parameters["state"]}
    if not issuer_bound:
        callback["iss"] = ISSUER
    return RedirectResponse(parameters["redirect_uri"] + "?" + urlencode(callback), status_code=302)


def authenticated_client(request: Request, parameters: dict[str, str]) -> str:
    header = request.headers.get("authorization", "")
    client_id = parameters.get("client_id", "")
    secret = parameters.get("client_secret", "")
    method = "client_secret_post" if "client_secret" in parameters else "none"
    if header:
        if not header.startswith("Basic ") or "client_secret" in parameters:
            return ""
        try:
            encoded_id, encoded_secret = base64.b64decode(header[6:], validate=True).decode().split(":", 1)
        except (ValueError, UnicodeDecodeError):
            return ""
        basic_id, secret = unquote_plus(encoded_id), unquote_plus(encoded_secret)
        if client_id and client_id != basic_id:
            return ""
        client_id, method = basic_id, "client_secret_basic"
    if client_id == "kind-personal-client":
        return client_id if method == "none" else ""
    registered = registered_clients.get(client_id)
    if registered is None or registered["token_endpoint_auth_method"] != method:
        return ""
    if method != "none" and not secrets.compare_digest(secret, registered["client_secret"]):
        return ""
    return client_id


async def exchange(request: Request) -> Response:
    counters["token_requests"] += 1
    parameters = {key: values[0] for key, values in parse_qs((await request.body()).decode(), keep_blank_values=True).items()}
    client_id = authenticated_client(request, parameters)
    if not client_id:
        return JSONResponse({"error": "invalid_client"}, status_code=401)
    parameters["client_id"] = client_id
    if parameters.get("grant_type") == "refresh_token":
        counters["refreshes"] += 1
        saved_refresh = refresh_tokens.get(parameters.get("refresh_token", ""), {})
        owner = saved_refresh.get("owner", "")
        if not owner or client_id != saved_refresh["client_id"] or parameters.get("resource") != RESOURCE or "scope" in parameters:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        refresh_tokens.pop(parameters["refresh_token"])
        mode = modes.get(owner, "normal")
        if mode == "refresh_hold":
            await refresh_release[owner].wait()
        if mode == "refresh_slow":
            await asyncio.sleep(2)
        if mode == "refresh_denied":
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        if mode == "refresh_uncertain":
            return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)
        tokens.pop(saved_refresh["access_token"], None)
        return issue_grant(owner, client_id, 3600)
    if parameters.get("grant_type") != "authorization_code":
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
    saved = codes.pop(parameters.get("code", ""), {})
    digest = base64.urlsafe_b64encode(hashlib.sha256(parameters.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
    if not saved or digest != saved["code_challenge"] or any(parameters.get(key) != saved[key] for key in ("resource", "redirect_uri", "client_id")):
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    counters["exchanges"] += 1
    expires_in = 3 if modes.get(saved["owner"]) == "short_lived" else 3600
    return issue_grant(saved["owner"], client_id, expires_in)


def issue_grant(owner: str, client_id: str, expires_in: int) -> JSONResponse:
    token = "kind-personal-downstream-token-" + secrets.token_urlsafe(32)
    refresh = "kind-personal-refresh-token-" + secrets.token_urlsafe(32)
    tokens[token] = (owner, time.monotonic() + expires_in)
    refresh_tokens[refresh] = {"owner": owner, "client_id": client_id, "access_token": token}
    return JSONResponse({"access_token": token, "token_type": "Bearer", "expires_in": expires_in, "scope": "read", "refresh_token": refresh})


async def control(request: Request) -> Response:
    if request.method == "POST":
        payload = await request.json()
        owner = payload["owner"]
        modes[owner] = payload["mode"]
        if payload["mode"] == "refresh_hold":
            refresh_release[owner] = asyncio.Event()
        elif owner in refresh_release:
            refresh_release[owner].set()
    return JSONResponse(counters)


router = Starlette(routes=[Route("/.well-known/{path:path}", metadata), Route("/authorize", authorize), Route("/token", exchange, methods=["POST"]), Route("/register", register, methods=["POST"]), Route("/oauth/token", identity_exchange, methods=["POST"]), Route("/control", control, methods=["GET", "POST"]), Route("/health", control)], lifespan=lifespan)


def invalid_token() -> JSONResponse:
    counters["unauthorized"] += 1
    return JSONResponse({"error": "invalid_token"}, status_code=401, headers={"WWW-Authenticate": f'Bearer error="invalid_token", resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"'})


async def discard_response(_message: dict[str, Any]) -> None:
    return None


async def application(scope: dict[str, Any], receive: Any, send: Any) -> None:
    if scope["type"] == "http" and scope["path"] == "/mcp":
        counters["resource_requests"] += 1
        token = dict(scope["headers"]).get(b"authorization", b"").decode().removeprefix("Bearer ")
        owner, deadline = tokens.get(token, ("", 0.0))
        if owner and modes.get(owner) == "reject_once" and scope["method"] == "POST":
            modes[owner] = "normal"
            tokens.pop(token)
            owner = ""
        if not owner or modes.get(owner) == "unauthorized" or time.monotonic() >= deadline:
            await invalid_token()(scope, receive, send)
            return
        if modes.get(owner) == "forbidden":
            response = JSONResponse({"error": "insufficient_scope"}, status_code=403)
            await response(scope, receive, send)
            return
        app = apps.get((owner, modes.get(owner, "normal")), apps[owner, "normal"])
        if scope["method"] == "POST":
            body = await Request(scope, receive).body()
            method = json.loads(body).get("method")
            if method == "tools/call":
                counters["forwarded"] += 1
            if method == "tools/list":
                counters["discoveries"] += 1

            body_delivered = False

            async def replay_body() -> dict[str, Any]:
                nonlocal body_delivered
                if body_delivered:
                    return await receive()
                body_delivered = True
                return {"type": "http.request", "body": body, "more_body": False}

            if method == "tools/call" and modes.get(owner) == "reject_after_execution":
                modes[owner] = "normal"
                await app(scope, replay_body, discard_response)
                await invalid_token()(scope, receive, send)
                return
            await app(scope, replay_body, send)
            return
        await app(scope, receive, send)
        return
    await router(scope, receive, send)


if __name__ == "__main__":
    uvicorn.run(application, host="0.0.0.0", port=8443, ssl_certfile="/tls/tls.crt", ssl_keyfile="/tls/tls.key", access_log=False, log_level="warning")
