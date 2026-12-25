"""Run Compose Watch without rerunning migrations for application edits."""

import hashlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def compose_command(root: Path) -> list[str]:
    command = ["docker", "compose", "-f", "compose.yaml"]
    if (root / "compose.override.yaml").is_file():
        command.extend(["-f", "compose.override.yaml"])
    command.extend(["-f", "compose.watch.yaml"])
    return command


def migration_digest(root: Path) -> bytes:
    directory = root / "backend" / "migrations"
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        digest.update(path.relative_to(directory).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.digest()


class DevWatch:
    def __init__(
        self,
        root: Path,
        run_compose: Callable[..., None],
        stop_watcher: Callable[[], None],
        start_watcher: Callable[[], None],
    ) -> None:
        self.root = root
        self.run_compose = run_compose
        self.stop_watcher = stop_watcher
        self.start_watcher = start_watcher
        self.last_migrations = migration_digest(root)

    def refresh_migrations(self) -> bool:
        changed = migration_digest(self.root)
        if changed == self.last_migrations:
            return False

        print("Migration files changed; stopping the application", flush=True)
        self.stop_watcher()
        self.run_compose("stop", "router", "worker")
        while changed != self.last_migrations:
            self.last_migrations = changed
            self.run_compose("build", "migrate", "router", "worker")
            self.run_compose("run", "--rm", "--no-deps", "migrate")
            changed = migration_digest(self.root)
        self.run_compose("up", "-d", "--no-deps", "--wait", "router", "worker")
        print("Migration complete; application restarted", flush=True)
        self.start_watcher()
        return True


def main() -> None:
    compose = compose_command(ROOT)

    def run_compose(*args: str) -> None:
        subprocess.run([*compose, *args], cwd=ROOT, check=True)

    watcher: subprocess.Popen[bytes] | None = None

    def start_watcher() -> None:
        nonlocal watcher
        watcher = subprocess.Popen(
            [*compose, "watch", "--no-up", "router", "worker"],
            cwd=ROOT,
            start_new_session=True,
        )

    def stop_watcher() -> None:
        nonlocal watcher
        if watcher is None:
            return
        try:
            os.killpg(watcher.pid, signal.SIGINT)
            try:
                watcher.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            # The Docker CLI can exit before its Compose plugin child does.
            os.killpg(watcher.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        watcher.wait()
        watcher = None

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        # Run the one-shot migration before starting either application process.
        run_compose("up", "-d", "--wait", "postgres")
        run_compose("build", "migrate", "router", "worker")
        run_compose("run", "--rm", "--no-deps", "migrate")
        run_compose("up", "-d", "--no-deps", "--wait", "router", "worker")
        watch = DevWatch(ROOT, run_compose, stop_watcher, start_watcher)
        start_watcher()
        while True:
            if watcher is not None and watcher.poll() is not None:
                raise RuntimeError("Compose Watch stopped unexpectedly")
            time.sleep(0.5)
            watch.refresh_migrations()
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        print(
            "Compose command failed; router and worker remain stopped if migration failed",
            file=sys.stderr,
        )
        raise SystemExit(exc.returncode) from None
    finally:
        stop_watcher()


if __name__ == "__main__":
    main()
