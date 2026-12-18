import re
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException, Request
from pydantic import Field

from umbod.core.callers import (
    AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity, UnavailableIssuer, UnavailableSubject,
)
from umbod.proxies import Model
from umbod.rest.pagination import Complete, PageRequest, collection_page, read_page_request


class Item(Model):
    name: str = Field(serialization_alias="public_name")
    hidden: int = Field(exclude=True)


def _caller(
    subject: str = "alice", issuer: str = "example",
    authentication: AuthenticationProvenance = AuthenticationProvenance.UPSTREAM_VERIFIED,
) -> CallerContext:
    return CallerContext(
        authentication=authentication,
        subject=SubjectIdentity(subject=subject, issuer=DeclaredIssuer(value=issuer)),
    )


def _request(query: str) -> Request:
    return Request({"type": "http", "query_string": query.encode()})


def _items(names: str, hidden: int = 0) -> list[Item]:
    return [Item(name=name, hidden=hidden) for name in names]


def test_unrelated_parameters_do_not_opt_in() -> None:
    assert isinstance(read_page_request(_request("q=one&q=two")), Complete)


@pytest.mark.parametrize("size", [1, 200])
def test_size_limits_are_inclusive(size: int) -> None:
    assert read_page_request(_request(f"page_size={size}")) == PageRequest(size, None)


@pytest.mark.parametrize("query", [
    "cursor=x", "page_size=", "page_size=0", "page_size=201", "page_size=01", "page_size=-1",
    "page_size=%2B1", "page_size=1.0", "page_size=1e2", "page_size=1%20", "page_size=%D9%A1",
    "page_size=1&page_size=1", "page_size=1&cursor=x&cursor=x", "page_size=1&extra=1",
    pytest.param("page_size=" + "9" * 10000, id="huge"),
])
def test_invalid_query_is_sanitized(query: str) -> None:
    with pytest.raises(HTTPException) as error:
        read_page_request(_request(query))
    assert error.value.status_code == 422
    assert error.value.headers == {"Cache-Control": "no-store"}
    assert error.value.detail == {
        "code": "validation_error", "issues": [{"path": "query", "code": "invalid_pagination"}],
    }


@pytest.mark.parametrize("cursor", ["", "x" * 257, "x=", "x\n", "ñ"])
def test_malformed_cursor_is_sanitized(cursor: str) -> None:
    with pytest.raises(HTTPException) as error:
        read_page_request(_request(urlencode({"page_size": 1, "cursor": cursor})))
    assert error.value.status_code == 422
    assert error.value.headers == {"Cache-Control": "no-store"}
    assert error.value.detail == {
        "code": "validation_error", "issues": [{"path": "query.cursor", "code": "invalid_cursor"}],
    }


@pytest.mark.parametrize("names,lengths", [
    ("", [0]), ("a", [1]), ("ab", [2]), ("abcd", [2, 2]), ("abcde", [2, 2, 1]),
])
def test_pages_cover_the_projection_exactly(names: str, lengths: list[int]) -> None:
    items = _items(names)
    cursor = None
    received: list[Item] = []
    for index, length in enumerate(lengths):
        page = collection_page(PageRequest(2, cursor), items, _caller(), "children", "root", "secret")
        assert len(page.items) == length
        received.extend(page.items)
        cursor = page.page.next_cursor
        assert page.page.has_more == (index < len(lengths) - 1)
        if page.page.has_more:
            assert cursor and re.fullmatch("[0-9a-f]{64}", cursor)
        else:
            assert cursor is None
    assert received == items


@pytest.fixture
def cursor() -> str:
    first = collection_page(PageRequest(2, None), _items("abcd"), _caller(), "children", "root", "secret")
    assert first.page.next_cursor
    return first.page.next_cursor


@pytest.mark.parametrize("caller,label,parent,size,secret", [
    (_caller("bob"), "children", "root", 2, "secret"),
    (_caller(issuer="other"), "children", "root", 2, "secret"),
    (_caller(authentication=AuthenticationProvenance.LOCAL_TEST), "children", "root", 2, "secret"),
    (_caller(), "other", "root", 2, "secret"),
    (_caller(), "children", "other", 2, "secret"),
    (_caller(), "children", "root", 1, "secret"),
    (_caller(), "children", "root", 2, "other"),
])
def test_cursor_is_bound_to_read_scope(
    cursor: str, caller: CallerContext, label: str, parent: str, size: int, secret: str,
) -> None:
    with pytest.raises(HTTPException) as error:
        collection_page(PageRequest(size, cursor), _items("abcd"), caller, label, parent, secret)
    assert error.value.status_code == 422
    assert error.value.detail["issues"] == [{"path": "query.cursor", "code": "invalid_cursor"}]


@pytest.mark.parametrize("names", ["", "ab", "abc", "abcde", "bacd", "xbcd", "abcx"])
def test_visible_change_rejects_continuation(cursor: str, names: str) -> None:
    with pytest.raises(HTTPException) as error:
        collection_page(PageRequest(2, cursor), _items(names), _caller(), "children", "root", "secret")
    assert error.value.status_code == 422
    assert error.value.detail["issues"] == [{"path": "query.cursor", "code": "invalid_cursor"}]


def test_matching_visible_data_allows_replay_after_hidden_changes(cursor: str) -> None:
    for hidden in (1, 2):
        page = collection_page(PageRequest(2, cursor), _items("abcd", hidden), _caller(), "children", "root", "secret")
        assert page.model_dump(mode="json", by_alias=True) == {
            "items": [{"public_name": "c"}, {"public_name": "d"}],
            "page": {"next_cursor": None, "has_more": False},
        }


def test_unavailable_issuer_is_distinct_from_a_declared_issuer() -> None:
    caller = CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(subject="alice", issuer=UnavailableIssuer(kind="unavailable")),
    )
    first = collection_page(PageRequest(1, None), _items("ab"), caller, "groups", "", "")
    with pytest.raises(HTTPException) as error:
        collection_page(PageRequest(1, first.page.next_cursor), _items("ab"), _caller(issuer="unavailable"), "groups", "", "")
    assert error.value.status_code == 422


@pytest.mark.parametrize("caller", [
    _caller("   "),
    CallerContext(authentication=AuthenticationProvenance.LOCAL_TEST, subject=UnavailableSubject(kind="unavailable")),
])
def test_paging_requires_a_stable_subject(caller: CallerContext) -> None:
    with pytest.raises(HTTPException) as error:
        collection_page(PageRequest(1, None), [], caller, "groups", "", "")
    assert error.value.status_code == 403
    assert error.value.headers == {"Cache-Control": "no-store"}
