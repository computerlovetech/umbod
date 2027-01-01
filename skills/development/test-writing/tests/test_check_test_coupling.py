import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_test_coupling.py"


class CouplingReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def source(self, name: str, content: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(content).strip(), encoding="utf-8")
        return path

    def scan(self, *paths: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, SCRIPT, *paths], check=False, capture_output=True, text=True, timeout=10
        )

    def assert_report(self, paths: list[Path], files: int, *expected: str) -> None:
        result = self.scan(*paths)
        self.assertEqual(result.returncode, 0, result.stderr)
        *lines, summary = result.stdout.splitlines()
        self.assertEqual(summary, f"Scanned {files} files; {len(expected)} findings")
        self.assertEqual(len(lines), len(expected))
        for line, location in zip(lines, expected, strict=True):
            self.assertTrue(line.startswith(location + " "), line)
            self.assertTrue(line[len(location):].strip())

    def test_scans_each_python_file_once_without_running_or_entering_helpers(self) -> None:
        last = self.source("z.py", "def test_sync() -> None: assert m.call_count == 2")
        first = self.source("a/cases.py", """
            raise RuntimeError('must not execute')
            def helper() -> None: assert m.call_count == 2
            async def test_async() -> None:
                def test_nested() -> None: assert m.call_count == 2
                m.side_effect = [1, 2]
            class TestCases:
                async def test_async(self) -> None: assert m.await_count == 3
                def test_sync(self) -> None: assert m.call_count == 2; m.side_effect = (1, 2)
        """)
        self.source("a/ignored.txt", "not python!")
        self.assert_report(
            [last, self.root, first.parent], 2,
            f"{first}:5: TC01", f"{first}:7: TC03", f"{first}:8: TC01",
            f"{first}:8: TC03", f"{last}:1: TC03",
        )

    def test_scripted_responses_require_multiple_literal_entries(self) -> None:
        path = self.source("cases.py", """
            def test_lookup() -> None:
                m.side_effect = [1, 2]
                Mock(side_effect=(1, 2, 3))
                Mock(side_effect=[1])
                m.side_effect = by_input
        """)
        self.assert_report([path], 1, f"{path}:2: TC01", f"{path}:3: TC01")

    def test_ordered_histories_in_either_direction_and_ordered_helpers(self) -> None:
        path = self.source("cases.py", """
            def test_dispatch() -> None:
                assert m.mock_calls == [call()]
                assert (call(),) == m.call_args_list
                assert m.await_args_list == [call(x) for x in items]
                m.assert_has_calls(calls)
                m.assert_has_awaits(calls, any_order=False)
                assert m.mock_calls == []
                m.assert_has_calls(calls, False)
                m.assert_has_calls(calls, True)
                m.assert_has_awaits(calls, True)
                m.assert_has_calls(calls, any_order=True)
                m.assert_has_awaits(calls, any_order=True)
                assert m.mock_calls == expected
                assert m.mock_calls != []
        """)
        self.assert_report([path], 1, *(f"{path}:{line}: TC02" for line in range(2, 9)))

    def test_only_exact_integer_counts_above_one(self) -> None:
        path = self.source("cases.py", """
            def test_reads() -> None:
                assert m.call_count == 2
                assert 3 == m.await_count
                assert m.call_count == 1
                assert m.await_count == 0
                assert m.call_count <= 3
                assert m.call_count == 2.0
                assert m.call_count == 2 == n
        """)
        self.assert_report([path], 1, f"{path}:2: TC03", f"{path}:3: TC03")

    def test_exact_wording_requires_raises_binding_in_same_test(self) -> None:
        path = self.source("cases.py", """
            def test_error() -> None:
                with pytest.raises(ValueError) as error: reject()
                assert str(error.value) == 'invalid'
                assert 'invalid' == str(error.value)
                assert str(error.value) == expected
                assert error.value.code == 'invalid'
            def test_other() -> None:
                assert str(error.value) == 'invalid'
        """)
        self.assert_report([path], 1, f"{path}:3: TC04", f"{path}:4: TC04")

    def test_invalid_inputs_report_the_offending_path(self) -> None:
        bad_bytes = self.root / "encoding.py"
        bad_bytes.write_bytes(b"\xff")
        for path in (self.root / "missing.py", self.source("notes.txt", ""),
                     self.source("broken.py", "def ("), bad_bytes):
            with self.subTest(path=path):
                result = self.scan(path)
                self.assertEqual(result.returncode, 2)
                self.assertIn(str(path), result.stderr)

    def test_missing_arguments_report_usage_error(self) -> None:
        result = self.scan()
        self.assertEqual(result.returncode, 2)
        self.assertTrue(result.stderr.strip())
