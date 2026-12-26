"""The local Watch workflow runs migrations only for migration edits."""

import importlib.util
import runpy
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev-watch.py"


class DevWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        migrations = self.root / "backend" / "migrations"
        migrations.mkdir(parents=True)
        (migrations / "001.py").write_text("revision = '001'\n")
        spec = importlib.util.spec_from_file_location("dev_watch", SCRIPT)
        assert spec is not None
        assert spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.run_compose = Mock()
        self.stop_watcher = Mock()
        self.start_watcher = Mock()
        self.watch = self.module.DevWatch(
            self.root, self.run_compose, self.stop_watcher, self.start_watcher
        )

    def test_nonmigration_edit_does_not_run_migrations(self) -> None:
        (self.root / "backend" / "gateway.py").write_text("changed\n")

        self.assertFalse(self.watch.refresh_migrations())
        self.run_compose.assert_not_called()
        self.stop_watcher.assert_not_called()

    def test_local_compose_override_is_optional(self) -> None:
        command = self.module.compose_command(self.root)
        self.assertNotIn("compose.override.yaml", command)

        (self.root / "compose.override.yaml").write_text("services: {}\n")
        command = self.module.compose_command(self.root)
        self.assertEqual(
            command[-6:],
            [
                "-f",
                "compose.yaml",
                "-f",
                "compose.override.yaml",
                "-f",
                "compose.watch.yaml",
            ],
        )

    def test_migration_edit_stops_app_before_migrating_and_restarts_it(self) -> None:
        (self.root / "backend" / "migrations" / "001.py").write_text(
            "revision = '002'\n"
        )
        calls = []
        self.stop_watcher.side_effect = lambda: calls.append("stop watcher")
        self.run_compose.side_effect = lambda *args: calls.append(args)
        self.start_watcher.side_effect = lambda: calls.append("start watcher")

        self.assertTrue(self.watch.refresh_migrations())
        self.assertEqual(
            calls,
            [
                "stop watcher",
                ("stop", "router", "worker"),
                ("build", "migrate", "router", "worker"),
                ("run", "--rm", "--no-deps", "migrate"),
                ("up", "-d", "--no-deps", "--wait", "router", "worker"),
                "start watcher",
            ],
        )
        self.assertFalse(self.watch.refresh_migrations())

    def test_failed_migration_does_not_restart_app(self) -> None:
        (self.root / "backend" / "migrations" / "002.py").write_text(
            "revision = '002'\n"
        )
        self.run_compose.side_effect = [None, None, RuntimeError("migration failed")]

        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            self.watch.refresh_migrations()

        self.assertEqual(self.run_compose.call_count, 3)
        self.start_watcher.assert_not_called()

    def test_bootstrap_migrates_before_starting_app_and_stops_watcher(self) -> None:
        watcher = Mock(pid=1234)
        watcher.poll.return_value = None
        with (
            patch.object(self.module, "ROOT", self.root),
            patch.object(self.module.subprocess, "run") as run,
            patch.object(self.module.subprocess, "Popen", return_value=watcher),
            patch.object(
                self.module.time, "sleep", side_effect=[None, KeyboardInterrupt]
            ),
            patch.object(self.module.signal, "signal"),
            patch.object(self.module.os, "killpg") as killpg,
        ):
            self.module.main()

        commands = [call.args[0][-1] for call in run.call_args_list]
        self.assertEqual(commands, ["postgres", "worker", "migrate", "worker"])
        self.assertEqual(
            run.call_args_list[2].args[0][-4:], ["run", "--rm", "--no-deps", "migrate"]
        )
        self.assertEqual(killpg.call_count, 2)

    def test_migration_digest_ignores_compiled_files(self) -> None:
        cache = self.root / "backend" / "migrations" / "__pycache__"
        cache.mkdir()
        (cache / "migration.pyc").write_bytes(b"bytecode")
        (cache.parent / "migration.pyc").write_bytes(b"stale")
        self.assertFalse(self.watch.refresh_migrations())
        self.run_compose.assert_not_called()

    def test_watch_exit_is_reported_and_disappearing_process_reaped(self) -> None:
        watcher = Mock(pid=1234)
        watcher.poll.return_value = 1
        with (
            patch("subprocess.run"),
            patch("subprocess.Popen", return_value=watcher),
            patch("signal.signal"),
            patch("os.killpg", side_effect=ProcessLookupError),
            self.assertRaisesRegex(RuntimeError, "Compose Watch stopped"),
        ):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        watcher.wait.assert_called_once_with()

    def test_unresponsive_watcher_is_killed_before_shutdown(self) -> None:
        watcher = Mock(pid=1234)
        watcher.poll.return_value = None
        watcher.wait.side_effect = [subprocess.TimeoutExpired("watch", 1), 0]
        with (
            patch.object(self.module, "ROOT", self.root),
            patch("subprocess.run"),
            patch("subprocess.Popen", return_value=watcher),
            patch("time.sleep", side_effect=KeyboardInterrupt),
            patch("signal.signal"),
            patch("os.killpg") as killpg,
        ):
            self.module.main()
        self.assertEqual(
            killpg.call_args_list,
            [call(1234, signal.SIGINT), call(1234, signal.SIGKILL)],
        )
        self.assertEqual(watcher.wait.call_args_list, [call(timeout=1), call()])

    def test_bootstrap_failure_never_starts_app(self) -> None:
        failure = subprocess.CalledProcessError(1, ["docker", "compose", "run"])
        with (
            patch.object(self.module, "ROOT", self.root),
            patch.object(
                self.module.subprocess, "run", side_effect=[None, None, failure]
            ) as run,
            patch.object(self.module.subprocess, "Popen") as popen,
            patch.object(self.module.signal, "signal"),
            self.assertRaises(SystemExit) as exit_result,
        ):
            self.module.main()

        self.assertEqual(exit_result.exception.code, 1)
        self.assertEqual(run.call_count, 3)
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
