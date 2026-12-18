import hashlib
import hmac
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from secrets import token_bytes
from typing import Annotated, Literal, Never

from fastapi import Depends, HTTPException, Request, Response
from pydantic import Field

from umbod.config.secret_derivation import derive_secret
from umbod.core.callers import CallerContext, SubjectIdentity
from umbod.proxies import Model
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

_LOCAL_KEY = token_bytes(32)
_NO_STORE = {"Cache-Control": "no-store"}
_CURSOR = r"[A-Za-z0-9_-]{1,256}"
Cursor = Annotated[str, Field(min_length=1, max_length=256, pattern=f"^{_CURSOR}$")]


class PageInfo(Model):
    next_cursor: Annotated[Cursor | None, Field(description="Opaque continuation, null on the last page.")]
    has_more: bool


class CollectionPage[T](Model):
    items: Sequence[T]
    page: PageInfo


class PaginationIssue(Model):
    path: Literal["query", "query.cursor"]
    code: Literal["invalid_pagination", "invalid_cursor"]


class PaginationFailure(Model):
    code: Literal["validation_error"]
    issues: tuple[PaginationIssue]


class PaginationError(Model):
    detail: PaginationFailure


PAGE_PARAMETERS = {
    "parameters": [
        {
            "name": "page_size", "in": "query", "required": False,
            "description": "Supply once as unpadded ASCII digits to request a page. Omit both parameters "
            "for the complete collection. No other query parameters allowed when paging.",
            "schema": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        {
            "name": "cursor", "in": "query", "required": False,
            "description": "Supply the previous next_cursor once with the same page_size. "
            "Omit on the first page. On invalid_cursor restart without a cursor.",
            "schema": {"type": "string", "minLength": 1, "maxLength": 256, "pattern": f"^{_CURSOR}$"},
        },
    ],
}
PAGE_RESPONSES = {
    401: {"description": "Authentication required"},
    403: {"description": "Access denied or no stable caller identity for paging"},
    422: {"model": PaginationError, "description": "Invalid pagination request or cursor"},
}


@dataclass(frozen=True)
class Complete:
    pass


@dataclass(frozen=True)
class PageRequest:
    size: int
    cursor: str | None


def _invalid(issue: PaginationIssue) -> Never:
    failure = PaginationFailure(code="validation_error", issues=(issue,))
    raise HTTPException(422, detail=failure.model_dump(mode="json"), headers=_NO_STORE)


def _invalid_cursor() -> Never:
    _invalid(PaginationIssue(path="query.cursor", code="invalid_cursor"))


def read_page_request(request: Request) -> Complete | PageRequest:
    params = request.query_params
    if "page_size" not in params and "cursor" not in params:
        return Complete()
    size = params.get("page_size", "")
    if (
        len(params.multi_items()) != len(params)
        or set(params) - {"page_size", "cursor"}
        or not re.fullmatch(r"[1-9][0-9]{0,2}", size)
        or int(size) > 200
    ):
        _invalid(PaginationIssue(path="query", code="invalid_pagination"))
    cursor = params.get("cursor")
    if cursor is not None and not re.fullmatch(_CURSOR, cursor):
        _invalid_cursor()
    return PageRequest(int(size), cursor)


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def collection_page[T: Model](
    selection: PageRequest, items: Sequence[T], caller: CallerContext,
    label: str, parent: str, secret: str,
) -> CollectionPage[T]:
    if not isinstance(caller.subject, SubjectIdentity) or not caller.subject.subject.strip():
        raise HTTPException(403, detail="Forbidden", headers=_NO_STORE)
    key = derive_secret(secret, "rest-collection-pages-v1").encode() if secret.strip() else _LOCAL_KEY
    projection = [item.model_dump(mode="json", by_alias=True) for item in items]
    digest = hashlib.sha256(_canonical(projection)).hexdigest()
    scope = (1, caller.model_dump(mode="json"), label, parent, selection.size, digest)

    def cursor_at(index: int) -> str:
        return hmac.new(key, _canonical((*scope, index)), hashlib.sha256).hexdigest()

    start = 0
    if selection.cursor is not None:
        for index in range(selection.size, len(items), selection.size):
            if hmac.compare_digest(cursor_at(index), selection.cursor):
                start = index
                break
        else:
            _invalid_cursor()
    end = start + selection.size
    more = end < len(items)
    return CollectionPage(
        items=items[start:end],
        page=PageInfo(next_cursor=cursor_at(end) if more else None, has_more=more),
    )


class Pagination:
    def __init__(
        self, request: Request, response: Response,
        factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    ) -> None:
        self.request = request
        self.response = response
        self.factories = factories

    def select[T: Model](
        self, items: Sequence[T], label: str, parent: str, caller: CallerContext | Literal["admin"],
    ) -> Complete | CollectionPage[T]:
        selection = read_page_request(self.request)
        if isinstance(selection, Complete):
            return selection
        self.response.headers.update(_NO_STORE)
        return collection_page(
            selection, items, self._admin_caller() if caller == "admin" else caller, label, parent,
            self.factories.settings.connector_security.approval_state_key,
        )

    def _admin_caller(self) -> CallerContext:
        try:
            return get_caller_context(self.request)
        except HTTPException:
            raise HTTPException(403, detail="Forbidden", headers=_NO_STORE) from None


Paging = Annotated[Pagination, Depends(Pagination)]
