import subprocess
import sys

import pytest


@pytest.mark.parametrize("first_module", ["umbod.config.app", "umbod.infrastructure.persistence.postgresql.config"])
def test_configuration_imports_only_infrastructure_declarations(first_module: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
from importlib import import_module
import sys

import_module({first_module!r})
from umbod.config import AppConfig, OperatorSettings, PostgreSQLConnectorStoreConfig
from umbod.config.app import PostgreSQLConnectorStoreConfig as AssembledConfig
from umbod.infrastructure.persistence.postgresql.config import PostgreSQLConnectorStoreConfig as OwnedConfig

assert AppConfig().connector_store.type == 'inmemory'
assert OperatorSettings.model_fields['connector_store_postgresql_schema'].default == 'public'
assert PostgreSQLConnectorStoreConfig is AssembledConfig is OwnedConfig

configuration_modules = {{
    'umbod.infrastructure.filesystem.content_settings',
    'umbod.infrastructure.filesystem.s3_validation',
    'umbod.infrastructure.metrics.collector.config',
    'umbod.infrastructure.persistence.settings',
    'umbod.infrastructure.persistence.postgresql.config',
    'umbod.infrastructure.telemetry.sqlite.config',
}}
loaded_runtime_modules = {{
    name for name, module in sys.modules.items()
    if name.startswith('umbod.infrastructure.') and not hasattr(module, '__path__')
}} - configuration_modules
assert not loaded_runtime_modules, loaded_runtime_modules
assert not {{'psycopg', 'psycopg_pool', 'aiosqlite', 'boto3', 'botocore'}} & sys.modules.keys()
""",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
