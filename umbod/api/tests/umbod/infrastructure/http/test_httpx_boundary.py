import ast
from pathlib import Path


def _imports_legacy_http_stack(statement: ast.AST) -> bool:
    legacy_modules = {"httpx", "httpcore"}
    if isinstance(statement, ast.Import):
        return any(alias.name.split(".", 1)[0] in legacy_modules for alias in statement.names)
    if isinstance(statement, ast.ImportFrom) and statement.level == 0 and statement.module:
        return statement.module.split(".", 1)[0] in legacy_modules
    return False


def test_production_does_not_import_legacy_http_stack() -> None:
    source_root = Path(__file__).parents[4] / "src"
    violations = [
        f"{path.relative_to(source_root)}:{statement.lineno}"
        for path in sorted(source_root.rglob("*.py"))
        if "http" in (source := path.read_text(encoding="utf-8")) or not source.isascii()
        for statement in ast.walk(ast.parse(source, filename=str(path)))
        if isinstance(statement, (ast.Import, ast.ImportFrom)) and _imports_legacy_http_stack(statement)
    ]
    assert not violations, "Legacy HTTP imports: " + ", ".join(violations)
