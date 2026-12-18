import ast
import subprocess
import sys
from pathlib import Path

import pytest


def test_filesystem_core_contains_no_backend_configuration_or_adapter_package() -> None:
    root = Path(__file__).parents[4] / "src" / "umbod" / "core" / "filesystem"

    assert not (root / "adapters").exists()
    assert not (root / "config.py").exists()


def test_filesystem_core_does_not_import_host_filesystem_or_infrastructure() -> None:
    root = Path(__file__).parents[4] / "src" / "umbod" / "core" / "filesystem"
    forbidden = (
        "os", "fcntl", "tempfile", "pathlib", "sqlite3", "aiosqlite", "sqlalchemy",
        "fastapi", "starlette", "mcp", "jwt", "aiobotocore", "botocore", "boto3", "umbod.infrastructure", "umbod.config",
        "umbod.rest", "umbod.mcp",
    )
    violations: list[str] = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            modules: list[str] = []
            if isinstance(node, ast.ImportFrom):
                modules.append(node.module or "")
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            for module in modules:
                if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden):
                    violations.append(f"{path}:{node.lineno}:{module}")

    assert violations == []


@pytest.mark.parametrize(
    "modules",
    [
        (
            "umbod.core.filesystem",
            "umbod.core.filesystem.models",
            "umbod.core.filesystem.ports",
            "umbod.core.filesystem.errors",
            "umbod.core.filesystem.namespace",
            "umbod.core.filesystem.service",
            "umbod.core.filesystem.authorization",
            "umbod.core.filesystem.authorization.models",
            "umbod.core.filesystem.authorization.ports",
            "umbod.core.filesystem.authorization.errors",
            "umbod.core.filesystem.authorization.service",
            "umbod.core.filesystem.authorization.resolver",
            "umbod.core.filesystem.browsing",
            "umbod.core.filesystem.browsing.models",
            "umbod.core.filesystem.browsing.ports",
            "umbod.core.filesystem.browsing.service",
            "umbod.core.filesystem.transactions",
            "umbod.core.filesystem.creation",
            "umbod.core.filesystem.creation.ports",
            "umbod.core.filesystem.creation.service",
            "umbod.core.filesystem.namespaces",
            "umbod.core.filesystem.namespaces.models",
            "umbod.core.filesystem.namespaces.ports",
            "umbod.core.filesystem.namespaces.service",
        ),
        (
            "umbod.core.filesystem.stores",
            "umbod.core.filesystem.stores.schema",
            "umbod.core.filesystem.stores.namespace",
            "umbod.core.filesystem.stores.access_control",
            "umbod.core.filesystem.stores.session",
            "umbod.core.filesystem.stores.transactions",
            "umbod.core.filesystem.stores.uploads",
        ),
        (
            "umbod.core.filesystem.uploads",
            "umbod.core.filesystem.uploads.models",
            "umbod.core.filesystem.uploads.ports",
            "umbod.core.filesystem.uploads.service",
            "umbod.core.filesystem.uploads.errors",
        ),
    ],
    ids=["core", "stores", "uploads"],
)
def test_importing_filesystem_core_does_not_load_infrastructure(modules: tuple[str, ...]) -> None:
    program = """
import importlib
import sys

for module in sys.argv[1:]:
    importlib.import_module(module)
    loaded = [name for name in sys.modules if name.startswith('umbod.infrastructure')]
    if loaded:
        raise SystemExit(f"{module} loaded {loaded}")
"""
    result = subprocess.run([sys.executable, "-c", program, *modules], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr


def test_importing_infrastructure_composition_does_not_load_concrete_filesystem_drivers() -> None:
    program = (
        "import sys, umbod.infrastructure; "
        "forbidden = {'umbod.infrastructure.filesystem.inmemory', "
        "'umbod.infrastructure.filesystem.local_content', "
        "'umbod.infrastructure.filesystem.s3_content', 'aiobotocore', 'botocore'}; "
        "loaded = forbidden.intersection(sys.modules); "
        "raise SystemExit(','.join(sorted(loaded)) if loaded else 0)"
    )
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
