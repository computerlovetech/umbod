from hashlib import sha256

import pytest

from tests.umbod.mcp.sdk_draft_support import SUBMISSION_FIXTURE, draft_harness, tool_payload
from umbod.mcp.sdk_draft_names import CREATE_DRAFT, LIST_DRAFTS, READ_DRAFT, SAVE_REVISION, VALIDATE_REVISION

pytestmark = pytest.mark.asyncio

_ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><circle r="4"/></svg>'
_FILES = {"local_data.py": "name = 'private-helper'\r\n", "notes.json": "æ\r\nprivate-asset\n", "icon.svg": _ICON}
_PRIVATE = ("private-entry", "private-helper", "private-asset", *_FILES)


async def test_shared_edit_drops_extras_but_historical_validation_still_imports_them(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = "import local_data\r\nlabel = 'private-entry'\r\n" + SUBMISSION_FIXTURE.read_text(encoding="utf-8")
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as creator, harness.connect("other_subject") as editor:
        await harness.set_enabled(True)
        created = await creator.call_tool(CREATE_DRAFT, {"source": entry, "files": _FILES})
        receipt = tool_payload(created)
        draft = {"draft_id": receipt["draft_id"]}
        listed = await editor.call_tool(LIST_DRAFTS, {})
        [metadata] = tool_payload(listed)["drafts"]
        read = await editor.call_tool(READ_DRAFT, draft)
        assert tool_payload(read) == {**metadata, "source": entry, "files": _FILES}
        edit = {**draft, "expected_revision_id": receipt["revision_id"], "source": entry}
        saved = await editor.call_tool(SAVE_REVISION, edit)
        current = tool_payload(saved)
        assert current["source_sha256"] == sha256(entry.encode()).hexdigest() != receipt["source_sha256"]
        stale = await creator.call_tool(SAVE_REVISION, {**edit, "files": _FILES}, raise_on_error=False)
        assert stale.is_error
        historical = await editor.call_tool(VALIDATE_REVISION, {**draft, "revision_id": receipt["revision_id"]})
        assert tool_payload(historical)["status"] == "valid"
        head = tool_payload(await creator.call_tool(READ_DRAFT, draft))
        assert head["head_revision_id"] == current["revision_id"]
        assert head["validation"] is None
        assert "files" not in head
        missing = await creator.call_tool(VALIDATE_REVISION, {**draft, "revision_id": current["revision_id"]})
        assert tool_payload(missing)["status"] == "invalid"
        assert tool_payload(missing)["diagnostics"]
        public = repr((created, listed, read.meta, saved, stale, historical, missing, harness.logs.invocation_records()))
        for marker in _PRIVATE:
            assert marker not in public


async def test_save_replaces_files_even_with_invalid_syntax_and_empty_map_removes_them(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        first = tool_payload(await client.call_tool(CREATE_DRAFT, {"source": "a", "files": _FILES}))
        draft = {"draft_id": first["draft_id"]}
        replacement = {"broken.py": "def private_marker(:\r\n"}
        edit = {**draft, "expected_revision_id": first["revision_id"], "source": "import broken", "files": replacement}
        second = tool_payload(await client.call_tool(SAVE_REVISION, edit))
        assert tool_payload(await client.call_tool(READ_DRAFT, draft))["files"] == replacement
        result = await client.call_tool(VALIDATE_REVISION, {**draft, "revision_id": second["revision_id"]})
        assert tool_payload(result)["status"] == "invalid"
        assert "private_marker" not in repr(result)
        await client.call_tool(SAVE_REVISION, {**edit, "expected_revision_id": second["revision_id"], "files": {}})
        assert "files" not in tool_payload(await client.call_tool(READ_DRAFT, draft))


async def test_invalid_files_never_write_or_echo_arguments(monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        first = tool_payload(await client.call_tool(CREATE_DRAFT, {"source": "é", "files": {"notes.json": "é" * 32767}}))
        edit = {"draft_id": first["draft_id"], "expected_revision_id": first["revision_id"]}
        before = await harness.authoring_state()
        invalid = (
            None, ["private-entry"], {"notes.json": None}, {"notes.json": 1}, {"notes.json": "private-asset\0"},
            {"icon.svg": _ICON.replace("<circle", '<circle onload="private-asset()"')}, {"Icon.svg": _ICON},
            {"../notes.json": "private-asset"}, {"local_data.py": "", "Local_Data.py": ""},
            {"notes.json": "é" * 32767 + "x"}, {f"file{i}.txt": "" for i in range(16)},
        )
        for name, fields in ((CREATE_DRAFT, {}), (SAVE_REVISION, edit)):
            for index, files in enumerate(invalid):
                with subtests.test(tool=name, case=index):
                    result = await client.call_tool(name, {**fields, "source": "é", "files": files}, raise_on_error=False)
                    assert result.is_error
                    for marker in _PRIVATE:
                        assert marker not in repr(result)
                    assert await harness.authoring_state() == before


async def test_member_cannot_read_or_overwrite_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as creator, harness.connect("member") as member:
        await harness.set_enabled(True)
        receipt = tool_payload(await creator.call_tool(CREATE_DRAFT, {"source": "private-entry", "files": _FILES}))
        draft = {"draft_id": receipt["draft_id"]}
        edit = {**draft, "expected_revision_id": receipt["revision_id"], "source": "new", "files": {}}
        for name, fields in ((READ_DRAFT, draft), (LIST_DRAFTS, {}), (SAVE_REVISION, edit)):
            denied = await member.call_tool(name, fields, raise_on_error=False)
            assert denied.is_error
            for marker in _PRIVATE:
                assert marker not in repr(denied)
        assert tool_payload(await creator.call_tool(READ_DRAFT, draft))["files"] == _FILES
