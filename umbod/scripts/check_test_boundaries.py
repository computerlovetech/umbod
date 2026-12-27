from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOTS = ('umbod/api/tests', 'umbod/api/live_runtime_tests', 'packages/umbod-sdk/tests', 'connectors')
IGNORED = {'__pycache__', 'venv', 'env', 'build', 'dist', 'generated', 'node_modules', 'site-packages'}


def test_sources(root: Path) -> Iterator[Path]:
    for directory in ROOTS:
        for folder, dirs, files in (root / directory).walk():
            dirs[:] = [name for name in dirs if not name.startswith('.') and name not in IGNORED]
            for name in files:
                if not name.endswith('.py'):
                    continue
                if directory != 'connectors' or (
                    {'tests', 'support', 'fixtures'} & set(folder.relative_to(root).parts)
                    or name.startswith(('test_', 'support_')) or name.endswith(('_test.py', '_support.py'))
                    or name in {'conftest.py', 'support.py'}
                ):
                    yield folder / name


def private(name: str) -> bool:
    return name.startswith('_') and not name.startswith('__') and name != '_'


class BoundaryCheck(ast.NodeVisitor):
    def __init__(self) -> None:
        self.imports: dict[str, str] = {}
        self.sources: dict[str, ast.expr] = {}
        self.errors: set[tuple[int, str]] = set()

    def check_path(self, line: int, path: str) -> None:
        for part in path.split('.'):
            if private(part):
                self.errors.add((line, part))

    def visit_Import(self, node: ast.Import | ast.ImportFrom) -> None:
        if isinstance(node, ast.ImportFrom) and node.module:
            self.check_path(node.lineno, node.module)
        for alias in node.names:
            self.check_path(alias.lineno, alias.name)
            self.imports[alias.asname or alias.name.split('.')[0]] = alias.name

    visit_ImportFrom = visit_Import

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if private(node.attr):
            root = node.value
            while isinstance(root, ast.Attribute):
                root = root.value
            instance_read = isinstance(node.ctx, ast.Load) and node.attr in {'_client', '_session', '_handler'}
            base_access = (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == 'super'
            )
            named_access = isinstance(root, ast.Name) and (
                root.id in self.imports or (instance_read and root.id not in {'self', 'cls'})
            )
            if base_access or named_access:
                self.errors.add((node.end_lineno or node.lineno, node.attr))
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        local = BoundaryCheck()
        local.imports = self.imports.copy()
        local.sources = self.sources.copy()
        args = node.args
        for parameter in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if parameter:
                local.imports.pop(parameter.arg, None)
                local.sources.pop(parameter.arg, None)
        for child in ast.iter_child_nodes(node):
            visitor = local if isinstance(child, ast.stmt) else self
            visitor.visit(child)
        self.errors.update(local.errors)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and node.value is not None:
                self.sources[target.id] = node.value
        self.generic_visit(node)

    visit_AnnAssign = visit_Assign

    def check_guest(self, source: ast.expr) -> None:
        if isinstance(source, ast.Name):
            source = self.sources.get(source.id, source)
        if isinstance(source, ast.Constant) and isinstance(source.value, str):
            code = source.value
        elif isinstance(source, ast.JoinedStr):
            code = ''.join(part.value if isinstance(part, ast.Constant) else 'value' for part in source.values)
        else:
            return
        try:
            module = ast.parse(code)
        except SyntaxError:
            return
        guest = BoundaryCheck()
        guest.visit(module)
        for _, name in guest.errors:
            self.errors.add((source.lineno, name))

    def visit_Call(self, node: ast.Call) -> None:
        if node.args:
            function = node.func
            if isinstance(function, ast.Attribute) and function.attr == 'feed_run':
                self.check_guest(node.args[0])
            elif self.is_patch(function):
                self.check_target(node.args[0])
            elif isinstance(function, ast.Attribute) and (
                function.attr in {'setattr', 'delattr'}
                or (function.attr == 'object' and self.is_patch(function.value))
            ):
                target = node.args[0]
                if not isinstance(target, ast.Constant) and len(node.args) > 1:
                    target = node.args[1]
                self.check_target(target)
        self.generic_visit(node)

    def is_patch(self, function: ast.expr) -> bool:
        if isinstance(function, ast.Name):
            return self.imports.get(function.id, function.id) == 'patch'
        return isinstance(function, ast.Attribute) and function.attr == 'patch'

    def check_target(self, target: ast.expr) -> None:
        if isinstance(target, ast.Constant) and isinstance(target.value, str):
            self.check_path(target.lineno, target.value)


def violations(root: Path) -> Iterator[str]:
    for path in test_sources(root):
        check = BoundaryCheck()
        check.visit(ast.parse(path.read_bytes(), filename=str(path)))
        for line, name in sorted(check.errors):
            yield f'{path.relative_to(root)}:{line}: use a public test boundary instead of {name}'


if __name__ == '__main__':
    findings = sorted(violations(Path(__file__).resolve().parents[2]))
    if findings:
        sys.exit('\n'.join(findings))
