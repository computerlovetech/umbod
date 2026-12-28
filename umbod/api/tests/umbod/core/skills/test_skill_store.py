from asyncio import Event, create_task, gather

import pytest
from pydantic import ValidationError

from tests.support.skills import InMemorySkillStore
from umbod.core.skills import (
    GitSkillSource,
    PublishedSkillSnapshot,
    Skill,
    SkillFile,
    SkillImportConflict,
    SkillImportPreview,
    SkillSnapshotDiff,
    SkillSourceReadFailure,
    SkillSourceSnapshot,
    SkillSync,
)


_SOURCE = GitSkillSource(
    repository_url="https://git.example.test/skills", ref="main", directory="."
)


class SourceReader:
    def __init__(self) -> None:
        self.result: SkillSourceSnapshot | SkillSourceReadFailure = (
            SkillSourceReadFailure.SOURCE_UNAVAILABLE
        )
        self.calls: list[GitSkillSource] = []

    async def read_snapshot(
        self, source: GitSkillSource
    ) -> SkillSourceSnapshot | SkillSourceReadFailure:
        self.calls.append(source)
        return self.result


class HeldSourceReader:
    def __init__(self, snapshot: SkillSourceSnapshot) -> None:
        self.started = Event()
        self.release = Event()
        self._snapshot = snapshot

    async def read_snapshot(self, source: GitSkillSource) -> SkillSourceSnapshot:
        self.started.set()
        await self.release.wait()
        return self._snapshot


@pytest.fixture
def store() -> InMemorySkillStore:
    return InMemorySkillStore()


def _skill(name: str, *files: SkillFile) -> Skill:
    return Skill(
        name=name,
        description="Triage new issues.",
        skill_md=f"---\r\nname: {name}\r\ndescription: Triage new issues.\r\n---\r\n".encode(),
        files=files,
    )


async def _preview(sync: SkillSync, source_id: str = "team") -> SkillImportPreview:
    result = await sync.prepare(source_id, 1)
    assert isinstance(result, SkillImportPreview)
    return result


async def _publish(sync: SkillSync, source_id: str = "team") -> PublishedSkillSnapshot:
    preview = await _preview(sync, source_id)
    result = await sync.approve(source_id, preview.candidate_id)
    assert isinstance(result, PublishedSkillSnapshot)
    return result


@pytest.mark.asyncio
async def test_unconfigured_store_lists_no_skills_and_skips_source_read(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()

    assert (
        await SkillSync(reader, store).prepare("missing", 1)
        is SkillImportConflict.SOURCE_NOT_FOUND
    )
    assert await store.list_skills("missing") == ()
    assert await store.find_skill("missing", "triage") is None
    assert reader.calls == []


@pytest.mark.asyncio
async def test_outdated_configuration_version_skips_source_read(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    await store.configure_source("team", _SOURCE)

    assert (
        await SkillSync(reader, store).prepare("team", 2)
        is SkillImportConflict.STALE_PREVIEW
    )
    assert reader.calls == []


@pytest.mark.asyncio
async def test_approval_publishes_exactly_the_reviewed_snapshot_without_reading_git_again(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    reader.result = SkillSourceSnapshot(
        commit_id="a", skills=(_skill("triage"), _skill("old"))
    )
    await _publish(sync)
    updated = _skill("triage", SkillFile(path="assets/labels.bin", content=b"\x00\xff"))
    added = _skill("add")
    candidate = SkillSourceSnapshot(commit_id="b", skills=(updated, added))
    reader.result = candidate

    preview = await _preview(sync)
    assert preview.commit_id == "b"
    assert preview.skill_count == 2
    assert preview.diff == SkillSnapshotDiff(
        added=("add",), changed=("triage",), removed=("old",)
    )
    assert await store.find_skill("team", "old") == _skill("old")
    reader.result = SkillSourceSnapshot(commit_id="c", skills=())
    published = await sync.approve("team", preview.candidate_id)

    assert published == PublishedSkillSnapshot(
        source_id="team",
        configuration_version=1,
        publication_version=2,
        snapshot=candidate,
    )
    assert reader.calls == [_SOURCE, _SOURCE]
    assert await store.list_skills("team") == (added, updated)
    assert await store.find_skill("team", "old") is None


@pytest.mark.asyncio
async def test_approved_empty_snapshot_records_revision_and_removes_all_skills(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    reader.result = SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"),))
    await _publish(sync)
    reader.result = SkillSourceSnapshot(commit_id="empty", skills=())

    preview = await _preview(sync)
    assert preview.diff.removed == ("triage",)
    assert await store.list_skills("team") == (_skill("triage"),)
    published = await sync.approve("team", preview.candidate_id)

    assert isinstance(published, PublishedSkillSnapshot)
    assert published.snapshot.commit_id == "empty"
    assert await store.list_skills("team") == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", list(SkillSourceReadFailure))
async def test_failed_read_keeps_current_publication_and_pending_candidate(
    store: InMemorySkillStore, failure: SkillSourceReadFailure
) -> None:
    reader = SourceReader()
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    reader.result = SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"),))
    published = await _publish(sync)
    pending = await _preview(sync)
    reader.result = failure
    reader.calls.clear()

    assert await sync.prepare("team", 1) is failure
    assert reader.calls == [_SOURCE]
    state = await store.read_source_state("team")
    assert state is not None and state.published == published
    assert isinstance(
        await sync.approve("team", pending.candidate_id), PublishedSkillSnapshot
    )


@pytest.mark.asyncio
async def test_configuration_change_back_invalidates_completed_and_inflight_previews(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    reader.result = SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"),))
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    published = await _publish(sync)
    pending = await _preview(sync)
    held = HeldSourceReader(reader.result)
    inflight = create_task(SkillSync(held, store).prepare("team", 1))
    await held.started.wait()
    replacement = GitSkillSource(
        repository_url=_SOURCE.repository_url, ref="new", directory="."
    )
    await store.configure_source("team", replacement)
    baseline = await store.configure_source("team", _SOURCE)
    held.release.set()

    assert baseline.configuration_version == 3
    assert (
        await sync.approve("team", pending.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
    assert await inflight is SkillImportConflict.STALE_PREVIEW
    state = await store.read_source_state("team")
    assert state is not None and state.published == published


@pytest.mark.asyncio
async def test_only_the_latest_competing_preview_can_publish(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    sync = SkillSync(reader, store)
    baseline = await store.configure_source("team", _SOURCE)
    reader.result = SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"),))
    first = await _preview(sync)
    reader.result = SkillSourceSnapshot(commit_id="b", skills=(_skill("review"),))
    second = await _preview(sync)
    assert first.candidate_id != second.candidate_id
    assert await store.configure_source("team", _SOURCE) == baseline

    results = await gather(
        sync.approve("team", first.candidate_id),
        sync.approve("team", second.candidate_id),
    )

    assert isinstance(results[1], PublishedSkillSnapshot)
    publications = [
        result for result in results if isinstance(result, PublishedSkillSnapshot)
    ]
    assert len(publications) == 1
    assert publications[0].publication_version == 1
    assert SkillImportConflict.CANDIDATE_NOT_PENDING in results
    assert await store.list_skills("team") == publications[0].snapshot.skills
    assert (
        await sync.approve("team", first.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
    assert (
        await sync.approve("team", second.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )


@pytest.mark.asyncio
async def test_publication_overtakes_inflight_prepare(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    reader.result = SkillSourceSnapshot(commit_id="a", skills=())
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    held = HeldSourceReader(reader.result)
    inflight = create_task(SkillSync(held, store).prepare("team", 1))
    await held.started.wait()
    await _publish(sync)
    held.release.set()

    assert await inflight is SkillImportConflict.STALE_PREVIEW


@pytest.mark.asyncio
async def test_unchanged_files_in_different_order_allow_new_revision(
    store: InMemorySkillStore,
) -> None:
    first = SkillFile(path="a", content=b"a")
    second = SkillFile(path="b", content=b"b")
    reader = SourceReader()
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    reader.result = SkillSourceSnapshot(
        commit_id="a", skills=(_skill("triage", first, second),)
    )
    await _publish(sync)
    reader.result = SkillSourceSnapshot(
        commit_id="b", skills=(_skill("triage", second, first),)
    )

    preview = await _preview(sync)
    assert preview.diff == SkillSnapshotDiff(added=(), changed=(), removed=())
    published = await sync.approve("team", preview.candidate_id)
    assert isinstance(published, PublishedSkillSnapshot)
    assert published.snapshot.commit_id == "b"


def test_snapshot_requires_unique_names() -> None:
    with pytest.raises(ValidationError, match="duplicate skill names"):
        SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"), _skill("triage")))


@pytest.mark.asyncio
async def test_source_configuration_and_approval_preserve_another_sources_state(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    await store.configure_source("other", _SOURCE)
    reader.result = SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"),))
    published = await _publish(sync, "other")
    reader.result = SkillSourceSnapshot(commit_id="b", skills=(_skill("review"),))
    pending = await _preview(sync, "other")

    replacement = GitSkillSource(
        repository_url=_SOURCE.repository_url, ref="new", directory="."
    )
    await store.configure_source("team", replacement)
    preview = await sync.prepare("team", 2)
    assert isinstance(preview, SkillImportPreview)
    await sync.approve("team", preview.candidate_id)

    state = await store.read_source_state("other")
    assert state is not None and state.published == published
    approved = await sync.approve("other", pending.candidate_id)
    assert isinstance(approved, PublishedSkillSnapshot)
    assert approved.source_id == "other"
    assert approved.snapshot.commit_id == "b"


@pytest.mark.asyncio
async def test_store_instances_do_not_share_pending_or_published_state(
    store: InMemorySkillStore,
) -> None:
    reader = SourceReader()
    reader.result = SkillSourceSnapshot(commit_id="a", skills=(_skill("triage"),))
    sync = SkillSync(reader, store)
    await store.configure_source("team", _SOURCE)
    await _publish(sync)
    pending = await _preview(sync)
    other_store: InMemorySkillStore = InMemorySkillStore()

    assert await other_store.list_skills("team") == ()
    assert (
        await SkillSync(reader, other_store).approve("team", pending.candidate_id)
        is SkillImportConflict.CANDIDATE_NOT_PENDING
    )
