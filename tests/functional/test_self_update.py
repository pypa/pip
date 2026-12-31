# Check that pip can update itself correctly

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest


def test_self_update_editable(script: Any, pip_src: Any, common_wheels: Path) -> None:
    # Test that if we have an environment with pip installed in non-editable
    # mode, that pip can safely update itself to an editable install.
    # See https://github.com/pypa/pip/issues/12666 for details.

    # Install flit-core (build backend) since we use --no-build-isolation
    script.pip("install", "--no-index", "-f", common_wheels, "flit-core")

    # Step 1. Install pip as non-editable. This is expected to succeed as
    # the existing pip in the environment is installed in editable mode, so
    # it only places a .pth file in the environment.
    proc = script.pip("install", "--no-build-isolation", pip_src)
    assert proc.returncode == 0
    # Step 2. Using the pip we just installed, install pip *again*, but
    # in editable mode. This could fail, as we'll need to uninstall the running
    # pip in order to install the new copy, and uninstalling pip while it's
    # running could fail. This test is specifically to ensure that doesn't
    # happen...
    proc = script.pip("install", "--no-build-isolation", "-e", pip_src)
    assert proc.returncode == 0


@pytest.mark.parametrize("direct", [False, True])
def test_version_check_from_archive(
    pip_src: Path, tmp_path: Path, direct: bool
) -> None:
    archive = tmp_path / "pip.zip"
    source = pip_src / "src"
    with ZipFile(archive, "w") as bundle:
        for path in (source / "pip").rglob("*"):
            if path.is_file():
                bundle.write(path, path.relative_to(source))
        bundle.writestr(
            "__main__.py",
            'import runpy\nrunpy.run_module("pip", run_name="__main__")\n',
        )
        bundle.writestr("pip-1.0.dist-info/METADATA", "Name: pip\nVersion: 1.0\n")
        bundle.writestr("pip-1.0.dist-info/INSTALLER", "apt\n")

    index = tmp_path / "simple"
    project = index / "pip"
    project.mkdir(parents=True)
    (project / "index.html").write_text(
        '<a href="pip-999.0-py3-none-any.whl">pip</a>', encoding="utf-8"
    )
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("PIP_")
    }
    env.update(
        PIP_CONFIG_FILE=os.devnull,
        PYTHONPATH=str(archive),
        _PIP_USE_IMPORTLIB_METADATA="1",
    )
    entry_point = [str(archive)] if direct else ["-m", "pip"]

    result = subprocess.run(
        [
            sys.executable,
            *entry_point,
            "--no-cache-dir",
            "index",
            "versions",
            "pip",
            "--index-url",
            index.as_uri(),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    output = result.stdout + result.stderr
    assert ("A new release of pip is available" in output) is direct
    assert "install --upgrade pip" not in output
