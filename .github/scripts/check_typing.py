"""Reject new strict mypy diagnostics while the runtime is migrated module by module."""

import json
import shutil
import subprocess
import sys
import tarfile
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

BACKEND = Path(__file__).resolve().parents[2] / "backend"


def diagnostics(root: Path) -> Counter[tuple[str, str, str, str]]:
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "-O", "json", "runtime"],
        cwd=root,
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode not in (0, 1) or result.stderr:
        raise SystemExit(result.stderr or result.stdout or "mypy failed")

    # Line numbers move when code is added. Match the actual source text and
    # preserve multiplicity so a second identical mistake still fails CI.
    sources: dict[str, list[str]] = {}
    errors: Counter[tuple[str, str, str, str]] = Counter()
    for line in result.stdout.splitlines():
        item = json.loads(line)
        if item["severity"] != "error":
            continue
        path = item["file"]
        if path not in sources:
            sources[path] = (root / path).read_text().splitlines()
        source = sources[path][item["line"] - 1].strip()
        errors[path, item["code"], item["message"], source] += 1
    if result.returncode and not errors:
        raise SystemExit("mypy failed without reporting diagnostics")
    return errors


def main(revision: str) -> int:
    with TemporaryDirectory() as directory:
        base = Path(directory) / "backend"
        # Use the same checker, settings and dependencies for both revisions.
        archive = base.parent / "runtime.tar"
        subprocess.run(
            ["git", "archive", "-o", str(archive), revision, "backend/runtime"],
            cwd=BACKEND.parent,
            check=True,
        )
        with tarfile.open(archive) as tree:
            tree.extractall(base.parent, filter="data")
        shutil.copy(BACKEND / "pyproject.toml", base)
        previous = diagnostics(base)
    current = diagnostics(BACKEND)
    added = current - previous
    print(f"Strict mypy: {previous.total()} -> {current.total()} ({added.total()} new)")
    for path, code, message, source in sorted(added):
        print(f"backend/{path}: {message} [{code}]\n    {source}")
    return int(bool(added))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
