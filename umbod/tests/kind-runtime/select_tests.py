import argparse
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest


SUITE = Path("live_runtime_tests")


class StageCollector:
    def __init__(self) -> None:
        self.stages: list[str] = []

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        from live_runtime_tests.conftest import RUNTIME_STAGES

        markers = {mark.name for item in session.items for mark in item.iter_markers()}
        self.stages = [
            marker.removeprefix("live_")
            for marker in RUNTIME_STAGES
            if marker in markers
        ]


def collection_target(parser: argparse.ArgumentParser, args: argparse.Namespace) -> str:
    if args.feature is None and args.test is None:
        if args.stage is None:
            parser.error("provide --feature, --test or --stage")
        return str(SUITE)

    selector = args.feature if args.feature is not None else args.test
    relative, separator, node = selector.partition("::")
    if args.feature is not None:
        relative = relative.rstrip("/")
    path = SUITE / relative
    if (
        Path(relative).is_absolute()
        or any(part in {"", ".", ".."} for part in relative.split("/"))
        or not path.resolve().is_relative_to(SUITE.resolve())
    ):
        parser.error("expected a relative path inside live_runtime_tests")
    if args.feature is not None:
        if separator or not path.is_dir():
            parser.error("--feature requires a directory")
    elif path.suffix != ".py" or not path.is_file():
        parser.error("--test requires a .py file")
    elif separator and not all(node.split("::")):
        parser.error("empty pytest node")
    return f"{SUITE}/{selector}"


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--feature")
    target.add_argument("--test")
    parser.add_argument("--stage")
    args = parser.parse_args()
    selection = collection_target(parser, args)
    collector = StageCollector()
    with redirect_stdout(sys.stderr):
        result = pytest.main(
            ["--collect-only", "-qqq", "-n", "0", selection], plugins=[collector]
        )
    if result != pytest.ExitCode.OK:
        parser.error("could not collect matching live runtime tests")
    stages = [
        stage for stage in collector.stages if args.stage is None or stage == args.stage
    ]
    if not stages:
        parser.error("no matching live runtime stage")
    sys.stdout.writelines(f"{stage}\n" for stage in stages)


if __name__ == "__main__":
    main()
