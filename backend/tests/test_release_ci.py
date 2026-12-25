import importlib.util
import json
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

source = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "scripts"
    / "require_release_ci.py"
)
spec = importlib.util.spec_from_file_location("require_release_ci", source)
assert spec is not None
assert spec.loader is not None
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.run = {
            "id": 42,
            "html_url": "ci",
            "head_sha": "abc",
            "head_branch": "master",
            "event": "push",
            "run_number": 1,
            "status": "completed",
            "conclusion": "success",
        }
        self.jobs = {"jobs": [{"name": "Required", "conclusion": "success"}]}

    def test_source_versions_agree(self):
        root = Path(__file__).resolve().parents[2]
        version = json.loads((root / "backend/package.json").read_text())["version"]
        project = tomllib.loads((root / "backend/pyproject.toml").read_text())
        self.assertEqual(project["project"]["version"], version)
        self.assertEqual(
            json.loads((root / "frontend/package.json").read_text())["version"], version
        )
        for folder in ("backend", "frontend"):
            lock = json.loads((root / folder / "package-lock.json").read_text())
            self.assertEqual(lock["version"], version)
            self.assertEqual(lock["packages"][""]["version"], version)
        release.verify_tag("v" + version, "refs/tags/v" + version, version)

    def test_invalid_image_versions(self):
        for version in ("0.0.01", "0.0.1+build", "0.0.1-rc.01", "0.0.1-rc..1"):
            with self.assertRaises(ValueError):
                release.verify_tag("v" + version, "refs/tags/v" + version, version)

    def test_tag(self):
        for version in ("1.0.2", "1.0.2-rc.1"):
            release.verify_tag("v" + version, "refs/tags/v" + version, version)
        for tag, ref in [
            ("1.0.2", "refs/tags/1.0.2"),
            ("v1.0.2", "refs/heads/master"),
            ("v1.0.3", "refs/tags/v1.0.3"),
        ]:
            with self.assertRaises(ValueError):
                release.verify_tag(tag, ref, "1.0.2")

    @patch.object(release.time, "sleep")
    @patch.object(release, "api")
    def test_wait_for_exact_commit(self, api, sleep):
        api.side_effect = [
            {"workflow_runs": [dict(self.run, status="in_progress")]},
            {"workflow_runs": [self.run]},
            self.jobs,
        ]
        release.require_ci("abc")
        sleep.assert_called_once()
        self.assertIn(
            "branch=master&event=push&head_sha=abc", api.call_args_list[0].args[0]
        )

    @patch.object(release, "api")
    def test_reject_untrusted_or_failed_run(self, api):
        for changes in [
            {"head_sha": "other"},
            {"head_branch": "feature"},
            {"event": "pull_request"},
            {"conclusion": "cancelled"},
            {"conclusion": "failure"},
        ]:
            api.return_value = {
                "workflow_runs": [self.run, dict(self.run, run_number=2, **changes)]
            }
            with self.assertRaises(RuntimeError):
                release.require_ci("abc")

    @patch.object(release, "api")
    def test_missing_or_skipped_gate(self, api):
        for jobs in [[], [{"name": "Required", "conclusion": "skipped"}]]:
            api.side_effect = [{"workflow_runs": [self.run]}, {"jobs": jobs}]
            with self.assertRaises(RuntimeError):
                release.require_ci("abc")
