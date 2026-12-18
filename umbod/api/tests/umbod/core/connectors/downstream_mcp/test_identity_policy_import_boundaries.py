import subprocess
import sys


def test_personal_identity_policy_import_does_not_initialize_configuration_or_frameworks() -> None:
    result = subprocess.run(
        [sys.executable, "-c", (
            "import sys; "
            "from umbod.core.connectors.downstream_mcp.personal.connections.principal import canonical_principal; "
            "prefixes = ('fastapi', 'fastmcp', 'mcp', 'umbod.config', 'umbod.rest', 'umbod.mcp', 'aiosqlite'); "
            "loaded = [name for name in sys.modules "
            "if name.startswith('umbod.infrastructure') "
            "or any(name == prefix or name.startswith(prefix + '.') for prefix in prefixes)]; "
            "sys.exit(', '.join(loaded) if loaded else 0)"
        )],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
