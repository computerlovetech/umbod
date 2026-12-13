from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve().relative_to(ROOT).as_posix()
MODE = re.compile(
    r"(?<![A-Za-z])(?:flat|gateway|FLAT|GATEWAY)(?![A-Za-z])|(?:Flat|Gateway)(?![a-z])"
)
EXPOSURE = re.compile(
    r"exposure|codemode|deployment_modes|connector_?tool|gateway[_ ]tools?|"
    r"gateway[_ ]provider|gatewayruntime|(?:flat|gateway)[_ -]mode",
    re.IGNORECASE,
)


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if result.returncode and not (args[0] == "grep" and result.returncode == 1):
        result.check_returncode()
    return result.stdout.decode(errors="replace")


def matching_paths() -> list[str]:
    paths: set[str] = set()
    files = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for filename in files.split("\0"):
        if not MODE.search(filename) or not (ROOT / filename).exists():
            continue
        path = Path(filename)
        for part in (path, *path.parents):
            if MODE.search(part.name):
                paths.add(part.as_posix())
    return sorted(paths)


def matching_lines() -> dict[str, list[str]]:
    matches: dict[str, list[str]] = {}
    output = git("grep", "--untracked", "-InziE", "flat|gateway", "--", ".", f":(exclude){SCRIPT}")
    for record in output.split("\n"):
        if not record:
            continue
        filename, number, line = record.split("\0", 2)
        if MODE.search(line):
            matches.setdefault(filename, []).append(f"{filename}:{number}: {line.strip()}")
    return matches


def main() -> None:
    paths = matching_paths()
    likely: list[str] = []
    review: list[str] = []
    for lines in matching_lines().values():
        group = likely if any(EXPOSURE.search(line) for line in lines) else review
        group.extend(lines)

    sys.stdout.write("Flat → Direct, Gateway → Deferred, Codemode unchanged\n")
    for title, entries in (
        ("Directory and file names", paths),
        ("Lines in files with exposure clues", likely),
        ("Other matches: review for unrelated uses", review),
    ):
        sys.stdout.write(f"\n{title} ({len(entries)})\n")
        sys.stdout.writelines(f"{entry}\n" for entry in entries)


if __name__ == "__main__":
    main()
