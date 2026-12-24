"""Exercise process-wide GC changes in a disposable interpreter."""

import os
import subprocess
import sys
from pathlib import Path


def test_only_router_freezes_imports_and_new_cycles_are_collectible():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import asyncio
import gc
import runpy
import sys
import weakref
from unittest.mock import patch

import gateway

def start(mode):
    with (
        patch.object(sys, "argv", ["gateway.py", mode]),
        patch("api.console.configure"),
        patch.object(asyncio, "run", side_effect=lambda coroutine: coroutine.close()),
    ):
        runpy.run_path("gateway.py", run_name="__main__")

assert gc.get_freeze_count() == 0
start("device-login")
assert gc.get_freeze_count() == 0
start("router")
assert gc.get_freeze_count() > 0
assert gc.isenabled()

class Request:
    pass

request = Request()
request.self = request
ref = weakref.ref(request)
del request
gc.collect()
assert ref() is None
""",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        check=True,
        timeout=30,
    )
