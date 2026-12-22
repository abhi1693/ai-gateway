"""Only release a tagged commit that passed the master push workflow."""

import json
import os
import re
import subprocess
import time
from pathlib import Path


def api(path):
    repo = os.environ["GITHUB_REPOSITORY"]
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/{path}"]))


def verify_tag(tag, ref, version):
    if not re.fullmatch(
        r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
        tag,
    ):
        raise ValueError("Expected a v-prefixed semantic version")
    for part in tag.partition("-")[2].split("."):
        if part.isdigit() and len(part) > 1 and part.startswith("0"):
            raise ValueError("Invalid numeric prerelease component")
    if tag != f"v{version}" or ref != f"refs/tags/{tag}":
        raise ValueError("Release tag, ref and backend/package.json must agree")


def require_ci(sha):
    query = f"actions/workflows/ci.yml/runs?branch=master&event=push&head_sha={sha}"
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        runs = api(query)["workflow_runs"]
        if not runs:
            raise RuntimeError("No master push CI run for the release commit")
        run = max(runs, key=lambda item: item["run_number"])
        if (run["head_sha"], run["head_branch"], run["event"]) != (
            sha,
            "master",
            "push",
        ):
            raise RuntimeError("Unexpected CI source")
        print(run["html_url"], run["status"], flush=True)
        if run["status"] != "completed":
            time.sleep(30)
            continue
        if run["conclusion"] != "success":
            raise RuntimeError("Master CI did not succeed")
        jobs = api(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        if not any(
            j["name"] == "Required" and j["conclusion"] == "success" for j in jobs
        ):
            raise RuntimeError("Missing successful Required gate")
        return
    raise TimeoutError("Master CI did not complete within one hour")


if __name__ == "__main__":
    version = json.loads(Path("backend/package.json").read_text())["version"]
    verify_tag(os.environ["RELEASE_TAG"], os.environ["GITHUB_REF"], version)
    sha = os.environ["GITHUB_SHA"]
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != sha:
        raise RuntimeError("Checkout differs from release commit")
    require_ci(sha)
