import textwrap
from pathlib import Path
from typing import Any

import pytest

from pip._internal.utils.compat import tomllib
from pip._internal.utils.urls import path_to_url

from ..lib import PipTestEnvironment, TestData


def test_lock_wheel_from_findlinks(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path
) -> None:
    """Test locking a simple wheel package, to the default pylock.toml."""
    result = script.pip(
        "lock",
        "simplewheel==2.0",
        "--no-index",
        "--find-links",
        str(shared_data.root / "packages/"),
        expect_stderr=True,  # for the experimental warning
    )
    result.did_create(Path("scratch") / "pylock.toml")
    pylock = tomllib.loads(script.scratch_path.joinpath("pylock.toml").read_text())
    assert pylock == {
        "created-by": "pip",
        "lock-version": "1.0",
        "packages": [
            {
                "name": "simplewheel",
                "version": "2.0",
                "wheels": [
                    {
                        "name": "simplewheel-2.0-1-py2.py3-none-any.whl",
                        "url": path_to_url(
                            str(
                                shared_data.root
                                / "packages"
                                / "simplewheel-2.0-1-py2.py3-none-any.whl"
                            )
                        ),
                        "hashes": {
                            "sha256": (
                                "71e1ca6b16ae3382a698c284013f6650"
                                "4f2581099b2ce4801f60e9536236ceee"
                            )
                        },
                    }
                ],
            },
        ],
    }


def test_lock_sdist_from_findlinks(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    """Test locking a simple wheel package, to the default pylock.toml."""
    result = script.pip(
        "lock",
        "--no-build-isolation",
        "simple==2.0",
        "--no-binary=simple",
        "--quiet",
        "--output=-",
        "--no-index",
        "--find-links",
        str(shared_data.root / "packages/"),
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(result.stdout)
    assert pylock["packages"] == [
        {
            "name": "simple",
            "sdist": {
                "hashes": {
                    "sha256": (
                        "3a084929238d13bcd3bb928af04f3bac"
                        "7ca2357d419e29f01459dc848e2d69a4"
                    ),
                },
                "name": "simple-2.0.tar.gz",
                "url": path_to_url(
                    str(shared_data.root / "packages" / "simple-2.0.tar.gz")
                ),
            },
            "version": "2.0",
        },
    ]


def test_lock_local_directory(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path
) -> None:
    project_path = tmp_path / "pkga"
    project_path.mkdir()
    project_path.joinpath("pyproject.toml").write_text(textwrap.dedent("""\
            [project]
            name = "pkga"
            version = "1.0"
            """))
    result = script.pip(
        "lock",
        ".",
        "--quiet",
        "--output=-",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        "--find-links",
        str(shared_data.root / "packages/"),
        cwd=project_path,
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(result.stdout)
    assert pylock["packages"] == [
        {
            "name": "pkga",
            "directory": {"path": "."},
        },
    ]


def test_lock_local_editable_with_dep(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path
) -> None:
    project_path = tmp_path / "pkga"
    project_path.mkdir()
    project_path.joinpath("pyproject.toml").write_text(textwrap.dedent("""\
            [project]
            name = "pkga"
            version = "1.0"
            dependencies = ["simplewheel==2.0"]
            """))
    result = script.pip(
        "lock",
        "-e",
        ".",
        "--quiet",
        "--output=-",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        "--find-links",
        str(shared_data.root / "packages/"),
        cwd=project_path,
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(result.stdout)
    assert pylock["packages"] == [
        {
            "name": "pkga",
            "directory": {"editable": True, "path": "."},
        },
        {
            "name": "simplewheel",
            "version": "2.0",
            "wheels": [
                {
                    "name": "simplewheel-2.0-1-py2.py3-none-any.whl",
                    "url": path_to_url(
                        str(
                            shared_data.root
                            / "packages"
                            / "simplewheel-2.0-1-py2.py3-none-any.whl"
                        )
                    ),
                    "hashes": {
                        "sha256": (
                            "71e1ca6b16ae3382a698c284013f6650"
                            "4f2581099b2ce4801f60e9536236ceee"
                        )
                    },
                }
            ],
        },
    ]


@pytest.mark.network
def test_lock_vcs(script: PipTestEnvironment, shared_data: TestData) -> None:
    result = script.pip(
        "lock",
        "git+https://github.com/pypa/pip-test-package@0.1.2",
        "--quiet",
        "--output=-",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(result.stdout)
    assert pylock["packages"] == [
        {
            "name": "pip-test-package",
            "vcs": {
                "type": "git",
                "url": "https://github.com/pypa/pip-test-package",
                "requested-revision": "0.1.2",
                "commit-id": "f1c1020ebac81f9aeb5c766ff7a772f709e696ee",
            },
        },
    ]


@pytest.mark.network
def test_lock_archive(script: PipTestEnvironment, shared_data: TestData) -> None:
    result = script.pip(
        "lock",
        "https://github.com/pypa/pip-test-package/tarball/0.1.2",
        "--quiet",
        "--output=-",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(result.stdout)
    assert pylock["packages"] == [
        {
            "name": "pip-test-package",
            "archive": {
                "url": "https://github.com/pypa/pip-test-package/tarball/0.1.2",
                "hashes": {
                    "sha256": (
                        "1b176298e5ecd007da367bfda91aad3c"
                        "4a6534227faceda087b00e5b14d596bf"
                    ),
                },
            },
        },
    ]


def test_lock_roundtrip(script: PipTestEnvironment, data: TestData) -> None:
    pylock_path = data.lockfiles.joinpath("pylock.toml")
    pylock_result_path = pylock_path.parent / "pylock.result.toml"
    script.pip(
        "lock",
        "--quiet",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        "-r",
        pylock_path,
        "--output",
        pylock_result_path,
        expect_stderr=True,  # for the experimental warning
    )

    def simplify_path_and_url(d: dict[str, Any]) -> None:
        """Keep last part of path/url as filename key"""
        if path := d.get("path"):
            d["filename"] = path.rpartition("/")[-1]
            del d["path"]
        if url := d.get("url"):
            d["filename"] = url.rpartition("/")[-1]
            del d["url"]

    def simplify_paths_and_urls(d: dict[str, Any]) -> None:
        for p in d["packages"]:
            if "archive" in p:
                simplify_path_and_url(p["archive"])
            elif "sdist" in p:
                simplify_path_and_url(p["sdist"])
            elif "wheels" in p:
                for wheel in p["wheels"]:
                    simplify_path_and_url(wheel)

    pylock = tomllib.loads(pylock_path.read_text(encoding="utf-8"))
    simplify_paths_and_urls(pylock)
    pylock_result = tomllib.loads(pylock_result_path.read_text(encoding="utf-8"))
    simplify_paths_and_urls(pylock_result)
    assert pylock_result == pylock


def test_lock_only_deps(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path
) -> None:
    project_path = tmp_path / "pkga"
    project_path.mkdir()
    project_path.joinpath("pyproject.toml").write_text(textwrap.dedent("""\
            [project]
            name = "pkga"
            version = "1.0"
            dependencies = [
              "simple==3.0",
            ]
            """))
    result = script.pip(
        "lock",
        ".",
        "--quiet",
        "--output=-",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        "--only-deps",
        "--find-links",
        str(shared_data.root / "packages/"),
        cwd=project_path,
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(result.stdout)
    assert len(pylock["packages"]) == 1
    assert pylock["packages"][0]["name"] == "simple"


@pytest.mark.parametrize("editable", [False, True])
def test_lock_local_sibling_directory(
    script: PipTestEnvironment,
    shared_data: TestData,
    tmp_path: Path,
    editable: bool,
) -> None:
    sibling_path = tmp_path / "sibling-pkg"
    sibling_path.mkdir()
    sibling_path.joinpath("pyproject.toml").write_text(
        textwrap.dedent("""\
            [project]
            name = "sibling-pkg"
            version = "1.0"
            """)
    )
    app_path = tmp_path / "app"
    app_path.mkdir()

    lock_args = ["-e", "../sibling-pkg"] if editable else ["../sibling-pkg"]
    script.pip(
        "lock",
        *lock_args,
        "--quiet",
        "--output",
        "pylock.toml",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        "--find-links",
        str(shared_data.root / "packages/"),
        cwd=app_path,
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(app_path.joinpath("pylock.toml").read_text(encoding="utf-8"))
    expected_dir: dict[str, Any] = {"path": "../sibling-pkg"}
    if editable:
        expected_dir["editable"] = True
    assert pylock["packages"] == [
        {
            "name": "sibling-pkg",
            "directory": expected_dir,
        },
    ]

    # Verify the generated relative path installs cleanly via pip install -r.
    script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "--dry-run",
        "-r",
        "pylock.toml",
        cwd=app_path,
        allow_stderr_warning=True,
    )


def test_lock_local_directory_output_in_subdir(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path
) -> None:
    app_path = tmp_path / "app"
    app_path.mkdir()
    app_path.joinpath("pyproject.toml").write_text(
        textwrap.dedent("""\
            [project]
            name = "my-app"
            version = "1.0"
            """)
    )
    locks_dir = app_path / "locks"
    locks_dir.mkdir()

    script.pip(
        "lock",
        ".",
        "--quiet",
        "--output",
        "locks/pylock.toml",
        "--no-build-isolation",  # to use the pre-installed setuptools
        "--no-index",
        "--find-links",
        str(shared_data.root / "packages/"),
        cwd=app_path,
        expect_stderr=True,  # for the experimental warning
    )
    pylock = tomllib.loads(
        locks_dir.joinpath("pylock.toml").read_text(encoding="utf-8")
    )
    assert pylock["packages"] == [
        {
            "name": "my-app",
            "directory": {"path": ".."},
        },
    ]

    # Verify the generated parent-relative path installs cleanly via pip install -r.
    script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "--dry-run",
        "-r",
        "locks/pylock.toml",
        cwd=app_path,
        allow_stderr_warning=True,
    )
