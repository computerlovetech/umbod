from __future__ import annotations

import argparse
import ast
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

ADVICE = {
    "TC01": "Consider an input-driven fake instead of scripted responses.",
    "TC02": "Check outcomes unless the contract requires specific interactions or their absence.",
    "TC03": "Verify resulting state unless the exact count matters.",
    "TC04": "Check the error type or code unless wording is contractual.",
}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
HISTORIES = {"mock_calls", "call_args_list", "await_args_list"}
COUNTS = {"call_count", "await_count"}


def discover(roots: list[Path]) -> set[Path]:
    pending = roots.copy()
    directories: set[Path] = set()
    files: set[Path] = set()
    while pending:
        path = pending.pop()
        mode = path.stat().st_mode
        resolved = path.resolve(strict=True)
        if stat.S_ISDIR(mode):
            if resolved not in directories:
                directories.add(resolved)
                pending.extend(child for child in resolved.iterdir()
                               if child.suffix == ".py" or stat.S_ISDIR(child.lstat().st_mode))
        elif stat.S_ISREG(mode) and path.suffix == ".py":
            files.add(resolved)
        else:
            raise ValueError(f"{path}: expected a Python file or directory")
    return files


def test_nodes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (*FUNCTIONS, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def exception_names(nodes: list[ast.AST]) -> set[str]:
    return {
        item.optional_vars.id
        for node in nodes
        if isinstance(node, ast.With)
        for item in node.items
        if isinstance(item.optional_vars, ast.Name)
        and isinstance(call := item.context_expr, ast.Call)
        and isinstance(call.func, ast.Attribute) and call.func.attr == "raises"
        and isinstance(call.func.value, ast.Name) and call.func.value.id == "pytest"
    }


def exception_text(node: ast.expr, names: set[str]) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name) and node.func.id == "str"
        and len(node.args) == 1 and not node.keywords
        and isinstance(value := node.args[0], ast.Attribute) and value.attr == "value"
        and isinstance(value.value, ast.Name) and value.value.id in names
    )


def comparison_rules(test: ast.expr, names: set[str]) -> Iterator[str]:
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return
    left, right = test.left, test.comparators[0]
    for actual, expected in ((left, right), (right, left)):
        if isinstance(actual, ast.Attribute):
            if actual.attr in HISTORIES and isinstance(expected, (ast.List, ast.Tuple, ast.ListComp)):
                yield "TC02"
            if (
                actual.attr in COUNTS
                and isinstance(expected, ast.Constant)
                and isinstance(expected.value, int)
                and expected.value > 1
            ):
                yield "TC03"
        if isinstance(expected, ast.Constant) and isinstance(expected.value, str) and exception_text(actual, names):
            yield "TC04"


def scripted(value: ast.expr | None) -> bool:
    return isinstance(value, (ast.List, ast.Tuple)) and len(value.elts) >= 2


def call_rules(call: ast.Call) -> Iterator[str]:
    if any(key.arg == "side_effect" and scripted(key.value) for key in call.keywords):
        yield "TC01"
    if isinstance(call.func, ast.Attribute) and call.func.attr in {"assert_has_calls", "assert_has_awaits"}:
        any_order = next(
            (key.value for key in call.keywords if key.arg == "any_order"),
            call.args[1] if len(call.args) == 2 else None,
        )
        if not isinstance(any_order, ast.Constant) or any_order.value is not True:
            yield "TC02"


def findings(body: list[ast.stmt]) -> Iterator[tuple[int, str]]:
    nodes = list(test_nodes(body))
    names = exception_names(nodes)
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and scripted(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Attribute) and target.attr == "side_effect" for target in targets):
                yield node.lineno, "TC01"
        elif isinstance(node, ast.Call):
            for rule in call_rules(node):
                yield node.lineno, rule
        elif isinstance(node, ast.Assert):
            for rule in comparison_rules(node.test, names):
                yield node.test.lineno, rule


def scan(path: Path) -> Iterator[tuple[int, str]]:
    try:
        module = ast.parse(path.read_bytes(), filename=str(path))
    except (SyntaxError, ValueError, RecursionError) as error:
        raise ValueError(f"{path}: {error}") from error
    classes = [node for node in module.body if isinstance(node, ast.ClassDef)]
    for scope in [module, *classes]:
        for node in scope.body:
            if isinstance(node, FUNCTIONS) and node.name.startswith("test_"):
                yield from findings(node.body)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", metavar="PATH", type=Path, nargs="+")
    args = parser.parse_args()
    count = 0
    try:
        paths = discover(args.paths)
        for path in sorted(paths, key=str):
            for line, rule in sorted(scan(path)):
                sys.stdout.write(f"{path}:{line}: {rule} {ADVICE[rule]}\n")
                count += 1
    except (OSError, ValueError) as error:
        parser.error(str(error))
    sys.stdout.write(f"Scanned {len(paths)} files; {count} findings\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
