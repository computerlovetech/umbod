from pathlib import Path

import pytest

from scripts.check_test_boundaries import violations


@pytest.mark.parametrize(('source', 'line', 'name'), [
    ('from package import _hidden', 1, '_hidden'),
    ('from ..support import (\n    public,\n    _setup as build,\n)', 3, '_setup'),
    ('import package._internal.api as api', 1, '_internal'),
    ('from ._support.builders import build', 1, '_support'),
    ('import package.api as service\nservice._call()', 2, '_call'),
    ('import package.api as service\nservice._save = fail', 2, '_save'),
    ('from package import api as _api\n_api.module._call()', 2, '_call'),
    ('patch.setattr(service, "_save", fail)', 1, '_save'),
    ('from unittest.mock import patch as replace\nreplace.object(service, "_save")', 2, '_save'),
    ('mock.patch("package._hidden.call")', 1, '_hidden'),
    ('session._client.transport', 1, '_client'),
    ('client._session', 1, '_session'),
    ('other._handler(key)', 1, '_handler'),
    ('super()._append(descriptor, addition)', 1, '_append'),
    ('super(Override, self)._private()', 1, '_private'),
    ('session.feed_run("await Connector._handler(snapshot, key)()")', 1, '_handler'),
    ('code = "await connector._handler(key)()"\nsession.feed_run(code)', 1, '_handler'),
    ('session.feed_run("from sdk import _snapshot")', 1, '_snapshot'),
    ('code: str = "await connector._handler(key)()"\nsession.feed_run(code)', 1, '_handler'),
    ('import sdk as api\nasync def invoke():\n    api._call()', 3, '_call'),
    ('import sdk as api\ndef invoke(api=api._client_factory()): pass', 2, '_client_factory'),
])
def test_reports_private_dependency_at_source(tmp_path: Path, source: str, line: int, name: str) -> None:
    path = Path('umbod/api/tests/support/builders.py')
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(source)
    assert list(violations(tmp_path)) == [f'{path}:{line}: use a public test boundary instead of {name}']


def test_public_aliases_local_state_and_adversarial_writes_pass(tmp_path: Path) -> None:
    path = tmp_path / 'packages/umbod-sdk/tests/test_connector.py'
    path.parent.mkdir(parents=True)
    path.write_text('''
from sdk import public as _public

class Adapter(_public):
    def __init__(self) -> None:
        super().__init__()

def _local(self):
    self._session = _public.__name__
    return {"_private": self._session, "source": "connector._handler(key)"}

def test_shadow_handler_is_ignored():
    session.feed_run("connector._handler = substitute")
    session.feed_run("connector.manifest()")
''')
    assert not list(violations(tmp_path))


def test_imports_and_guest_literals_do_not_leak_between_test_functions(tmp_path: Path) -> None:
    path = tmp_path / 'umbod/api/tests/test_example.py'
    path.parent.mkdir(parents=True)
    path.write_text('''
import sdk as client
code = "connector.manifest()"


def first():
    import sdk as adapter
    code = "connector._handler(key)"

async def second(client):
    adapter = LocalAdapter()
    session.feed_run(code)
    return adapter._calls, client._calls
''')
    assert not list(violations(tmp_path))


def test_scans_untracked_test_support_but_not_artifacts_or_connector_implementations(tmp_path: Path) -> None:
    included = {
        'umbod/api/live_runtime_tests/conftest.py', 'packages/umbod-sdk/tests/fixtures/guest.py',
        'connectors/slack_channel/test_connector.py', 'connectors/demo/tests/support.py',
    }
    for path in included | {'connectors/demo/connector.py', 'umbod/api/tests/.venv/test_lib.py',
                            'packages/umbod-sdk/tests/generated/test_generated.py'}:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text('import _private')
    assert {error.split(':')[0] for error in violations(tmp_path)} == included
