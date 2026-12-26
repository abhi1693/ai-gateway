"""Collect Python from offline smoke containers, including child routers."""

import atexit
from pathlib import Path

import coverage

# Imported as sitecustomize only from the temporary instrumentation mount.
measurement = coverage.Coverage(
    config_file=False,
    data_file="/reports/.coverage",
    data_suffix=True,
    timid=True,
    include=["/smoke/*.py", "/opt/router-smoke/*.py", "/opt/codex/*.py"],
    omit=["/opt/codex/.venv/*", "/opt/codex/migrations/*"],
)


@atexit.register
def finish() -> None:
    measurement.stop()
    measurement.save()
    # The fixture router has a private umask. Expose only this measurement
    # to the CI runner inside its private temporary directory.
    Path(measurement.get_data().data_filename()).chmod(0o644)


measurement.start()
