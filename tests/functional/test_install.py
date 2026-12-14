from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import ssl
import sys
import sysconfig
import tarfile
import textwrap
from collections.abc import Iterable
from os.path import curdir, join, pardir
from pathlib import Path

import pytest

from pip._internal.cache import SimpleWheelCache
from pip._internal.cli.status_codes import ERROR, SUCCESS, UNKNOWN_ERROR
from pip._internal.models.direct_url import DirectUrl
from pip._internal.models.index import PyPI, TestPyPI
from pip._internal.models.link import Link
from pip._internal.utils.misc import normalize_path, rmtree
from pip._internal.utils.urls import path_to_url

from tests.lib import (
    CertFactory,
    PipTestEnvironment,
    ResolverVariant,
    TestData,
    TestPipResult,
    _create_svn_repo,
    create_basic_sdist_for_package,
    create_basic_wheel_for_package,
    create_test_package,
    create_test_package_with_setup,
    need_bzr,
    need_mercurial,
    need_svn,
    pyversion,
    requirements_file,
)
from tests.lib.local_repos import local_checkout
from tests.lib.server import (
    file_response,
    make_mock_server,
    package_page,
    server_running,
)
from tests.lib.venv import VirtualEnvironment
from tests.lib.wheel import make_wheel


def test_refresh_package_sends_cache_control_header(
    script: PipTestEnvironment,
    data: TestData,
) -> None:
    """
    Check if --refresh-package=:all: adds max-age=0 to all request headers.
    """
    server = make_mock_server()
    server.mock.side_effect = [
        package_page(
            {
                "simple-3.0.tar.gz": "/files/simple-3.0.tar.gz",
            }
        ),
        file_response(data.packages / "simple-3.0.tar.gz"),
    ]
    url = f"http://{server.host}:{server.port}/simple/"
    with server_running(server):
        script.pip(
            "install",
            "--refresh-package=:all:",
            "--no-build-isolation",
            "--index-url",
            url,
            "simple",
        )
    call_args = server.mock.call_args_list[0].args
    environ = call_args[0]
    assert "HTTP_CACHE_CONTROL" in environ
    assert environ["HTTP_CACHE_CONTROL"] == "max-age=0"


def test_refresh_package_per_package(
    script: PipTestEnvironment,
    data: TestData,
) -> None:
    """
    Check that --refresh-package=<name> only adds max-age=0
    for the specified package, not others.
    """
    server = make_mock_server()
    server.mock.side_effect = [
        package_page({"simple-3.0.tar.gz": "/files/simple-3.0.tar.gz"}),
        file_response(data.packages / "simple-3.0.tar.gz"),
        package_page(
            {
                "simplewheel-2.0-py2.py3-none-any.whl": (
                    "/files/simplewheel-2.0-py2.py3-none-any.whl"
                )
            }
        ),
        file_response(data.packages / "simplewheel-2.0-py2.py3-none-any.whl"),
    ]
    url = f"http://{server.host}:{server.port}/simple/"
    with server_running(server):
        script.pip(
            "install",
            "--refresh-package=simple",
            "--no-build-isolation",
            "--index-url",
            url,
            "simple",
            "simplewheel",
        )

    environ_simple = server.mock.call_args_list[0].args[0]
    assert "HTTP_CACHE_CONTROL" in environ_simple
    assert environ_simple["HTTP_CACHE_CONTROL"] == "max-age=0"

    environ_simplewheel = server.mock.call_args_list[2].args[0]
    assert "HTTP_CACHE_CONTROL" not in environ_simplewheel


def test_refresh_package_not_set_by_default(
    script: PipTestEnvironment,
    data: TestData,
) -> None:
    """
    Check that without --refresh-package, no max-age=0 is sent.
    """
    server = make_mock_server()
    server.mock.side_effect = [
        package_page({"simple-3.0.tar.gz": "/files/simple-3.0.tar.gz"}),
        file_response(data.packages / "simple-3.0.tar.gz"),
    ]
    url = f"http://{server.host}:{server.port}/simple/"
    with server_running(server):
        script.pip(
            "install",
            "--no-build-isolation",
            "--index-url",
            url,
            "simple",
        )
    environ = server.mock.call_args_list[0].args[0]
    assert "HTTP_CACHE_CONTROL" not in environ


@pytest.mark.parametrize("command", ["install", "wheel"])
@pytest.mark.parametrize("variant", ["missing_setuptools", "bad_setuptools"])
def test_pep518_uses_build_env(
    script: PipTestEnvironment,
    data: TestData,
    common_wheels: Path,
    command: str,
    variant: str,
) -> None:
    if variant == "missing_setuptools":
        script.pip("uninstall", "-y", "setuptools")
    elif variant == "bad_setuptools":
        setuptools_mod = script.site_packages_path.joinpath("setuptools.py")
        with open(setuptools_mod, "a") as f:
            f.write('\nraise ImportError("toto")')
    else:
        raise ValueError(variant)
    script.pip(
        command,
        "--no-index",
        "-f",
        common_wheels,
        "-f",
        data.packages,
        data.src.joinpath("pep518-3.0"),
    )


def test_pep518_build_env_uses_same_pip(
    script: PipTestEnvironment,
    data: TestData,
    pip_src: Path,
    common_wheels: Path,
    deprecated_python: bool,
) -> None:
    """Ensure the subprocess call to pip for installing the
    build dependencies is using the same version of pip.
    """
    with open(script.scratch_path / "pip.py", "w") as fp:
        fp.write("raise ImportError")
    script.run(
        "python",
        os.fspath(pip_src / "src/pip"),
        "install",
        "--no-index",
        "-f",
        os.fspath(common_wheels),
        "-f",
        os.fspath(data.packages),
        os.fspath(data.src.joinpath("pep518-3.0")),
        expect_stderr=deprecated_python,
    )


def test_pep518_refuses_conflicting_requires(
    script: PipTestEnvironment, data: TestData
) -> None:
    create_basic_wheel_for_package(script, "setuptools", "1.0")
    create_basic_wheel_for_package(script, "wheel", "1.0")
    project_dir = data.src.joinpath("pep518_conflicting_requires")
    result = script.pip(
        "install",
        "--no-index",
        "-f",
        script.scratch_path,
        project_dir,
        expect_error=True,
    )
    assert result.returncode != 0
    assert (
        f"Some build dependencies for {project_dir.as_uri()} conflict "
        "with PEP 517/518 supported "
        "requirements: setuptools==1.0 is incompatible with "
        "setuptools>=40.8.0."
    ) in result.stderr, str(result)


def test_pep518_refuses_invalid_requires(
    script: PipTestEnvironment, data: TestData, common_wheels: Path
) -> None:
    result = script.pip(
        "install",
        "-f",
        common_wheels,
        data.src.joinpath("pep518_invalid_requires"),
        expect_error=True,
    )
    assert result.returncode == 1

    # Ensure the relevant things are mentioned.
    assert "PEP 518" in result.stderr
    assert "not a list of strings" in result.stderr
    assert "build-system.requires" in result.stderr
    assert "pyproject.toml" in result.stderr


def test_pep518_refuses_invalid_build_system(
    script: PipTestEnvironment, data: TestData, common_wheels: Path
) -> None:
    result = script.pip(
        "install",
        "-f",
        common_wheels,
        data.src.joinpath("pep518_invalid_build_system"),
        expect_error=True,
    )
    assert result.returncode == 1

    # Ensure the relevant things are mentioned.
    assert "PEP 518" in result.stderr
    assert "mandatory `requires` key" in result.stderr
    assert "[build-system] table" in result.stderr
    assert "pyproject.toml" in result.stderr


def test_pep518_allows_missing_requires(
    script: PipTestEnvironment, data: TestData
) -> None:
    result = script.pip_install_local(
        "-f",
        data.common_wheels,
        data.src / "pep518_missing_requires",
        build_isolation=True,
        expect_stderr=True,
    )
    # Make sure we don't warn when this occurs.
    assert "PEP 518" not in result.stderr

    # We want it to go through isolation for now.
    assert "Installing build dependencies" in result.stdout, result.stdout

    assert result.returncode == 0
    assert result.files_created


@pytest.mark.usefixtures("enable_user_site")
def test_pep518_with_user_pip(
    script: PipTestEnvironment, pip_src: Path, data: TestData, common_wheels: Path
) -> None:
    """
    Check that build dependencies are installed into the build
    environment without using build isolation for the pip invocation.

    To ensure that we're not using build isolation when installing
    the build dependencies, we install a user copy of pip in the
    non-isolated environment, and break pip in the system site-packages,
    so that isolated uses of pip will fail.
    """
    script.pip_install_local("flit-core", "-f", common_wheels)
    script.pip_install_local(
        "--ignore-installed",
        "--user",
        pip_src,
        build_isolation=False,
        # WARNING: The scripts pip, pip3, ... are installed in ... which is not on PATH
        allow_stderr_warning=True,
    )
    system_pip_dir = script.site_packages_path / "pip"
    assert not system_pip_dir.exists()
    system_pip_dir.mkdir()
    with open(system_pip_dir / "__init__.py", "w") as fp:
        fp.write("raise ImportError\n")
    script.pip(
        "wheel",
        "--no-index",
        "-f",
        common_wheels,
        "-f",
        data.packages,
        data.src.joinpath("pep518-3.0"),
    )


@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_pep518_with_extra_and_markers(
    script: PipTestEnvironment, data: TestData, common_wheels: Path, flag: str
) -> None:
    script.pip(
        "wheel",
        "--no-index",
        "-f",
        common_wheels,
        "-f",
        data.find_links,
        data.src.joinpath("pep518_with_extra_and_markers-1.0"),
        flag,
    )


@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_pep518_with_namespace_package(
    script: PipTestEnvironment, data: TestData, common_wheels: Path, flag: str
) -> None:
    script.pip(
        "wheel",
        "--no-index",
        "-f",
        common_wheels,
        "-f",
        data.find_links,
        data.src.joinpath("pep518_with_namespace_package-1.0"),
        flag,
        use_module=True,
    )


@pytest.mark.parametrize("command", ["install", "wheel"])
@pytest.mark.parametrize(
    "package",
    ["pep518_forkbomb", "pep518_twin_forkbombs_first", "pep518_twin_forkbombs_second"],
)
@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_pep518_forkbombs(
    script: PipTestEnvironment,
    data: TestData,
    common_wheels: Path,
    command: str,
    package: str,
    flag: str,
) -> None:
    package_source = next(data.packages.glob(package + "-[0-9]*.tar.gz"))
    result = script.pip(
        command,
        "--no-index",
        "-v",
        "-f",
        common_wheels,
        "-f",
        data.find_links,
        package,
        flag,
        expect_error=True,
    )
    assert (
        "{1} is already being built: {0} from {1}".format(
            package,
            package_source.as_uri(),
        )
        in result.stderr
    ), str(result)


def test_pip_second_command_line_interface_works(
    script: PipTestEnvironment,
    pip_src: Path,
    data: TestData,
    common_wheels: Path,
    deprecated_python: bool,
) -> None:
    """
    Check if ``pip<PYVERSION>`` commands behaves equally
    """
    # Re-install pip so we get the launchers.
    script.pip("install", "--no-index", "-f", common_wheels, pip_src)
    args = [f"pip{pyversion}"]
    args.extend(["install", "simplewheel==2.0"])
    args.extend(["-f", str(data.packages), "--no-index"])
    result = script.run(*args)
    dist_info_folder = script.site_packages / "simplewheel-2.0.dist-info"
    initools_folder = script.site_packages / "simplewheel"
    result.did_create(dist_info_folder)
    result.did_create(initools_folder)


@pytest.mark.parametrize("use_target", [False, True])
@pytest.mark.parametrize("interrupt", [False, True])
def test_install_blocked_import_preserves_uninstall(
    script: PipTestEnvironment,
    use_target: bool,
    interrupt: bool,
) -> None:
    """Imports stay blocked through cleanup, including for interrupted wheels."""
    wheel_path = create_basic_wheel_for_package(script, "mypackage", "1.0")
    script.site_packages_path.joinpath("after_install.py").write_text("value = 42\n")
    script.site_packages_path.joinpath("at_shutdown.py").write_text("value = 43\n")
    runner = Path(__file__).parents[1] / "lib" / "install_with_blocked_import.py"

    args = ["python", str(runner), str(wheel_path), str(interrupt)]
    destination = script.site_packages
    if use_target:
        destination = script.scratch / "target"
        args.extend(["--target", str(script.scratch_path / "target")])

    result = script.run(*args, expect_error=interrupt, expect_stderr=True)

    assert result.returncode == (ERROR if interrupt else SUCCESS)
    assert "Traceback" not in result.stderr
    if interrupt:
        assert "Installation of 'mypackage' was interrupted" in result.stderr
        assert "Blocked import of 'wave' after pip install started" in result.stderr
        assert "the package may be corrupt" in result.stderr
        assert "pip uninstall mypackage" in result.stderr
    else:
        assert "Successfully installed mypackage-1.0" in result.stdout

    stages = ["version_check", "command_cleanup", "logging_shutdown"]
    if not interrupt:
        stages.insert(0, "summary")
    for stage in stages:
        assert f"Blocked import during {stage}" in result.stdout
        assert f"Unsafe import of 'late_import_{stage}'" not in result.stderr

    assert (
        "Unsafe import of 'after_install' after pip install completed" in result.stderr
    )
    assert "Unsafe import of 'at_shutdown' after pip install completed" in result.stderr
    assert "all required modules before running pip install" in result.stderr
    assert "Shutdown import succeeded" in result.stdout
    assert "Weakref finalizer ran" in result.stdout
    assert "Unsafe import of 'gc'" not in result.stderr

    if interrupt and use_target:
        assert not (script.scratch_path / "target").exists()
        return

    result.did_create(destination / "mypackage" / "__init__.py")
    result.did_create(destination / "mypackage-1.0.dist-info" / "RECORD")

    if not use_target:
        result = script.pip("uninstall", "mypackage", "-y")
        assert "Successfully uninstalled mypackage-1.0" in result.stdout
        assert not (script.site_packages_path / "mypackage").exists()
        assert not (script.site_packages_path / "mypackage-1.0.dist-info").exists()


@pytest.mark.parametrize(
    "failure, expected",
    [
        ("runtime", "RuntimeError: reporting failed"),
        ("name", "NameError: name 'missing_name' is not defined"),
        ("syntax", "SyntaxError: invalid syntax"),
    ],
)
def test_install_preloads_traceback_dependencies(
    script: PipTestEnvironment, failure: str, expected: str
) -> None:
    """Preserve the original exception when reporting errors under the import guard."""
    wheel_path = create_basic_wheel_for_package(script, "mypackage", "1.0")
    runner = Path(__file__).parents[1] / "lib" / "install_with_traceback.py"

    result = script.run(
        "python", str(runner), str(wheel_path), failure, "normal", expect_error=True
    )

    assert result.returncode == UNKNOWN_ERROR
    assert expected in result.stderr
    assert "Blocked import" not in result.stderr


@pytest.mark.skipif(
    sys.version_info >= (3, 12), reason="requires the standard library distutils"
)
def test_install_with_distutils_scheme(
    script: PipTestEnvironment, virtualenv: VirtualEnvironment
) -> None:
    # Apply the distributor override before pip selects its installation scheme.
    virtualenv.sitecustomize = "import sysconfig\nsysconfig._PIP_USE_SYSCONFIG = False"
    wheel = make_wheel("example", "1.0").save_to_dir(script.scratch_path)

    script.pip_install_local(wheel)

    script.assert_installed(example="1.0")


def test_debug_install_preloads_python_lexer(
    script: PipTestEnvironment, pip_src: Path
) -> None:
    """Debug tracebacks must use the lexer loaded before its file is replaced."""
    if script.zipapp:
        pytest.skip("Zipapp loads the lexer from the archive")

    # Use an installed copy so the wheel replaces the lexer pip will load.
    shutil.copytree(pip_src / "src" / "pip", script.site_packages_path / "pip")
    wheel_path = create_basic_wheel_for_package(
        script,
        "mypackage",
        "1.0",
        extra_files={
            "pip/_vendor/pygments/lexers/python.py": (
                'raise AssertionError("Replacement lexer executed")\n'
            ),
        },
    )
    runner = Path(__file__).parents[1] / "lib" / "install_with_traceback.py"

    result = script.run(
        "python", str(runner), str(wheel_path), "runtime", "cli", expect_error=True
    )

    result.did_update(script.site_packages / "pip/_vendor/pygments/lexers/python.py")
    assert "RuntimeError: reporting failed" in result.stderr
    assert "Replacement lexer executed" not in result.stderr
    assert "Error in sys.excepthook" not in result.stderr


@pytest.mark.parametrize(
    "entrypoint, failure",
    [
        ("cli", "runtime"),
        ("cli", "interrupt"),
        ("cli", "exit"),
        ("cli", "success"),
        ("main", "runtime"),
        ("main", "interrupt"),
        ("pip.main", "runtime"),
    ],
)
def test_install_exception_reporting_lifetime(
    script: PipTestEnvironment, entrypoint: str, failure: str
) -> None:
    """Keep CLI exit hooks guarded while releasing imports for programmatic callers."""
    wheel_path = create_basic_wheel_for_package(
        script,
        "mypackage",
        "1.0",
        extra_files={
            f"late_{stage}.py": "value = 42\n"
            for stage in ("exception", "shutdown", "caller", "command_shutdown")
        },
    )
    runner = Path(__file__).parents[1] / "lib" / "install_with_traceback.py"

    result = script.run(
        "python",
        str(runner),
        str(wheel_path),
        failure,
        entrypoint,
        expect_error=entrypoint == "cli" and failure != "success",
        allow_stderr_warning=True,
    )

    assert "Import blocked during command_shutdown" in result.stdout
    if entrypoint == "cli":
        assert "Import blocked during shutdown" in result.stdout
        if failure in {"runtime", "interrupt"}:
            assert "Import blocked during exception" in result.stdout
            assert (
                "KeyboardInterrupt"
                if failure == "interrupt"
                else "RuntimeError: reporting failed"
            ) in result.stderr
        if failure == "exit":
            assert result.returncode == 7
        assert "Unsafe import" not in result.stderr
        assert "Error in sys.excepthook" not in result.stderr
    else:
        assert (
            "KeyboardInterrupt" if failure == "interrupt" else "RuntimeError"
        ) + " propagated to caller" in result.stdout
        assert "Import allowed during caller" in result.stdout
        assert "Import allowed during shutdown" in result.stdout


@pytest.mark.parametrize(
    "kind",
    [
        "command",
        "vendor",
        "resource",
        "lexer",
        "formatter",
        "style",
        "filter",
        "importlib",
        "late_finder",
        "reload",
        "entrypoint",
        "spec",
        "debundled",
    ],
)
def test_dynamic_imports_respect_install_guard(
    script: PipTestEnvironment, common_wheels: Path, kind: str
) -> None:
    """Check cold and cached imports of commands, resources and plugins."""
    package = make_wheel(
        "guarded_import_plugin",
        "1.0",
        entry_points={
            f"pygments.{group}": ["guarded = guarded_import_plugin:VALUE"]
            for group in ("lexers", "formatters", "styles", "filters")
        },
        extra_files={
            "guarded_import_plugin.py": "VALUE = 42\n",
            "guarded_import_resource/__init__.py": "",
            "guarded_import_resource/resource.txt": "resource contents",
        },
    )
    # Expose real entry points without importing any plugin code.
    with package.as_zipfile() as wheel:
        wheel.extractall(script.site_packages_path)

    runner = Path(__file__).parents[1] / "lib" / "check_installation_imports.py"

    if kind == "debundled":
        script.pip("install", "--no-index", "--find-links", common_wheels, "rich")
        script.run(
            "python", str(runner), "lexer", "debundled", allow_stderr_warning=True
        )
        for unicode_version in ("4.1.0", "latest"):
            script.environ["UNICODE_VERSION"] = unicode_version
            script.run("python", str(runner), "progress", "debundled")
    else:
        script.run("python", str(runner), kind, allow_stderr_warning=True)


@pytest.mark.parametrize("cached_function", [False, True])
def test_install_preloads_registered_import_before_replacing_module(
    script: PipTestEnvironment,
    cached_function: bool,
) -> None:
    """A post-install lazy reference must use the module loaded before replacement."""
    dependency = "pip_reify_dependency.py"
    script.site_packages_path.joinpath(dependency).write_text(
        "import pip._internal.commands.install as install\n"
        "assert not install._ACTIVE_INSTALLATIONS\n"
        'value = "before installation"\n'
    )
    owner = script.site_packages_path / "pip_eager_owner.py"
    exports = (
        script.site_packages_path / "pip_eager_exports.py" if cached_function else owner
    )
    definition = (
        "from functools import lru_cache\n@lru_cache\n" if cached_function else ""
    )
    exports.write_text(
        '__lazy_modules__ = ["pip_reify_dependency"]\n'
        "import pip_reify_dependency as dependency\n"
        + definition
        + "def value():\n    return dependency.value\n"
    )
    if cached_function:
        owner.write_text("from pip_eager_exports import value\n")

    wheel_path = create_basic_wheel_for_package(
        script,
        "mypackage",
        "1.0",
        extra_files={dependency: 'raise AssertionError("New module executed")\n'},
    )
    runner = Path(__file__).parents[1] / "lib" / "install_with_registered_import.py"

    result = script.run("python", str(runner), str(wheel_path))

    assert result.returncode == SUCCESS
    result.assert_installed("mypackage", editable=False)
    result.did_update(script.site_packages / dependency)
    result.did_create(script.site_packages / "mypackage-1.0.dist-info" / "RECORD")


def test_install_exit_status_code_when_no_requirements(
    script: PipTestEnvironment,
) -> None:
    """
    Test install exit status code when no requirements specified
    """
    result = script.pip("install", expect_error=True)
    assert "You must give at least one requirement to install" in result.stderr
    assert result.returncode == ERROR


def test_install_exit_status_code_when_blank_requirements_file(
    script: PipTestEnvironment,
) -> None:
    """
    Test install exit status code when blank requirements file specified
    """
    script.scratch_path.joinpath("blank.txt").write_text("\n")
    script.pip("install", "-r", "blank.txt")


def test_install_exit_status_code_when_empty_dependency_group(
    script: PipTestEnvironment,
) -> None:
    """
    Test install exit status code is 0 when empty dependency group specified
    """
    script.scratch_path.joinpath("pyproject.toml").write_text("""\
[dependency-groups]
empty = []
""")
    script.pip("install", "--group", "empty")


@pytest.mark.parametrize("file_exists", [True, False])
def test_install_dependency_group_bad_filename_error(
    script: PipTestEnvironment, file_exists: bool
) -> None:
    """Reject group sources whose names are neither pyproject nor pylock files."""
    if file_exists:
        script.scratch_path.joinpath("not-pyproject.toml").write_text(
            textwrap.dedent("""
                [dependency-groups]
                publish = ["twine"]
                """)
        )
    result = script.pip(
        "install", "--group", "not-pyproject.toml:publish", expect_error=True
    )
    assert "group paths use local 'pyproject.toml' or 'pylock.toml'" in result.stderr
    assert result.returncode == 2


@pytest.mark.network
def test_basic_install_from_pypi(script: PipTestEnvironment) -> None:
    """
    Test installing a package from PyPI.
    """
    result = script.pip("install", "INITools==0.2")
    dist_info_folder = script.site_packages / "initools-0.2.dist-info"
    initools_folder = script.site_packages / "initools"
    result.did_create(dist_info_folder)
    result.did_create(initools_folder)

    # Should not display where it's looking for files
    assert "Looking in indexes: " not in result.stdout
    assert "Looking in links: " not in result.stdout

    # Ensure that we don't print the full URL.
    #    The URL should be trimmed to only the last part of the path in it,
    #    when installing from PyPI. The assertion here only checks for
    #    `https://` since that's likely to show up if we're not trimming in
    #    the correct circumstances.
    assert "https://" not in result.stdout


def test_basic_editable_install(script: PipTestEnvironment) -> None:
    """
    Test editable installation.
    """
    result = script.pip("install", "-e", "INITools==0.2", expect_error=True)
    assert "INITools==0.2 is not a valid editable requirement" in result.stderr
    assert not result.files_created


@need_svn
def test_basic_install_editable_from_svn(script: PipTestEnvironment) -> None:
    """
    Test checking out from svn.
    """
    checkout_path = create_test_package(script.scratch_path)
    repo_url = _create_svn_repo(script.scratch_path, checkout_path)
    result = script.pip(
        "install", "--no-build-isolation", "-e", "svn+" + repo_url + "#egg=version-pkg"
    )
    result.assert_installed("version_pkg", with_files=[".svn"])


def _test_install_editable_from_git(script: PipTestEnvironment) -> None:
    """Test cloning from Git."""
    pkg_path = create_test_package(script.scratch_path, name="testpackage", vcs="git")
    args = [
        "install",
        "--no-build-isolation",
        "-e",
        f"git+{pkg_path.as_uri()}#egg=testpackage",
    ]
    result = script.pip(*args)
    result.assert_installed("testpackage", with_files=[".git"])


def test_basic_install_editable_from_git(script: PipTestEnvironment) -> None:
    _test_install_editable_from_git(script)


def test_install_editable_from_git_autobuild_wheel(script: PipTestEnvironment) -> None:
    _test_install_editable_from_git(script)


@pytest.mark.network
def test_install_editable_uninstalls_existing(
    data: TestData, script: PipTestEnvironment, tmpdir: Path
) -> None:
    """
    Test that installing an editable uninstalls a previously installed
    non-editable version.
    https://github.com/pypa/pip/issues/1548
    https://github.com/pypa/pip/pull/1552
    """
    to_install = data.packages.joinpath("pip_test_package-0.1.tar.gz")
    result = script.pip_install_local(to_install)
    assert "Successfully installed pip-test-package" in result.stdout
    result.assert_installed(
        "piptestpackage", dist_name="pip-test-package", editable=False
    )

    result = script.pip(
        "install",
        "-e",
        "{dir}#egg=pip-test-package".format(
            dir=local_checkout(
                "git+https://github.com/pypa/pip-test-package.git",
                tmpdir,
            )
        ),
    )
    result.assert_installed(
        "piptestpackage", dist_name="pip-test-package", with_files=[".git"]
    )
    assert "Found existing installation: pip-test-package 0.1" in result.stdout
    assert "Uninstalling pip-test-package-" in result.stdout
    assert "Successfully uninstalled pip-test-package" in result.stdout


def test_install_editable_uninstalls_existing_from_path(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test that installing an editable uninstalls a previously installed
    non-editable version from path
    """
    to_install = data.src.joinpath("simplewheel-1.0")
    result = script.pip_install_local(to_install)
    assert "Successfully installed simplewheel" in result.stdout
    simple_folder = script.site_packages / "simplewheel"
    result.assert_installed("simplewheel", editable=False)
    result.did_create(simple_folder)

    result = script.pip_install_local("-e", to_install)
    script.assert_installed_editable("simplewheel")
    assert "Found existing installation: simplewheel 1.0" in result.stdout
    assert "Uninstalling simplewheel-" in result.stdout
    assert "Successfully uninstalled simplewheel" in result.stdout
    assert simple_folder in result.files_deleted, str(result.stdout)


@need_mercurial
def test_basic_install_editable_from_hg(script: PipTestEnvironment) -> None:
    """Test cloning and hg+file install from Mercurial."""
    pkg_path = create_test_package(script.scratch_path, name="testpackage", vcs="hg")
    url = f"hg+{pkg_path.as_uri()}#egg=testpackage"
    assert url.startswith("hg+file")
    args = ["install", "--no-build-isolation", "-e", url]
    result = script.pip(*args)
    result.assert_installed("testpackage", with_files=[".hg"])


@need_mercurial
def test_vcs_url_final_slash_normalization(script: PipTestEnvironment) -> None:
    """
    Test that presence or absence of final slash in VCS URL is normalized.
    """
    pkg_path = create_test_package(script.scratch_path, name="testpackage", vcs="hg")
    args = [
        "install",
        "--no-build-isolation",
        "-e",
        f"hg+{pkg_path.as_uri()}/#egg=testpackage",
    ]
    result = script.pip(*args)
    result.assert_installed("testpackage", with_files=[".hg"])


@need_bzr
def test_install_editable_from_bazaar(script: PipTestEnvironment) -> None:
    """Test checking out from Bazaar."""
    pkg_path = create_test_package(
        script.scratch_path, name="testpackage", vcs="bazaar"
    )
    args = [
        "install",
        "--no-build-isolation",
        "-e",
        f"bzr+{pkg_path.as_uri()}/#egg=testpackage",
    ]
    result = script.pip(*args)
    result.assert_installed("testpackage", with_files=[".bzr"])


def test_vcs_url_urlquote_normalization(script: PipTestEnvironment) -> None:
    """
    Test that urlquoted characters are normalized for repo URL comparison.
    """
    pkg_path = create_test_package(
        script.scratch_path, name="django_wikiapp", vcs="git"
    )
    url = f"git+{pkg_path.as_uri().replace('django_', 'django%5F')}/#egg=django_wikiapp"
    script.pip("install", "--no-build-isolation", "-e", url)


@pytest.mark.parametrize("resolver", ["", "--use-deprecated=legacy-resolver"])
def test_basic_install_from_local_directory(
    script: PipTestEnvironment, data: TestData, resolver: str
) -> None:
    """
    Test installing from a local directory.
    """
    args = ["install", "--no-build-isolation"]
    if resolver:
        args.append(resolver)
    to_install = data.packages.joinpath("FSPkg")
    args.append(os.fspath(to_install))
    result = script.pip(*args)
    fspkg_folder = script.site_packages / "fspkg"
    dist_info_folder = script.site_packages / "fspkg-0.1.dev0.dist-info"
    result.did_create(fspkg_folder)
    result.did_create(dist_info_folder)


@pytest.mark.parametrize(
    "test_type,editable",
    [
        ("rel_path", False),
        ("rel_path", True),
        ("rel_url", False),
        ("rel_url", True),
        ("embedded_rel_path", False),
        ("embedded_rel_path", True),
    ],
)
def test_basic_install_relative_directory(
    script: PipTestEnvironment, data: TestData, test_type: str, editable: bool
) -> None:
    """
    Test installing a requirement using a relative path.
    """
    dist_info_folder = script.site_packages / "fspkg-0.1.dev0.dist-info"
    package_folder = script.site_packages / "fspkg"

    # Compute relative install path to FSPkg from scratch path.
    full_rel_path = Path(
        os.path.relpath(data.packages.joinpath("FSPkg"), script.scratch_path)
    )
    full_rel_url = f"file:{full_rel_path.as_posix()}#egg=FSPkg"
    embedded_rel_path = script.scratch_path.joinpath(full_rel_path)

    req_path = {
        "rel_path": os.fspath(full_rel_path),
        "rel_url": full_rel_url,
        "embedded_rel_path": os.fspath(embedded_rel_path),
    }[test_type]

    # Install as either editable or not.
    if not editable:
        result = script.pip(
            "install", "--no-build-isolation", req_path, cwd=script.scratch_path
        )
        result.did_create(dist_info_folder)
        result.did_create(package_folder)
    else:
        # Editable install.
        result = script.pip(
            "install", "--no-build-isolation", "-e", req_path, cwd=script.scratch_path
        )
        direct_url = result.get_created_direct_url("fspkg")
        assert direct_url
        assert direct_url.is_local_editable()


def test_install_quiet(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test that install -q is actually quiet.
    """
    # Apparently if pip install -q is not actually quiet, then it breaks
    # everything. See:
    #   https://github.com/pypa/pip/issues/3418
    #   https://github.com/docker-library/python/issues/83
    to_install = data.packages.joinpath("FSPkg")
    result = script.pip("install", "--no-build-isolation", "-qqq", to_install)
    assert result.stdout == ""
    assert result.stderr == ""


def test_hashed_install_success(
    script: PipTestEnvironment, data: TestData, tmpdir: Path
) -> None:
    """
    Test that installing various sorts of requirements with correct hashes
    works.

    Test file URLs and index packages (which become HTTP URLs behind the
    scenes).

    """
    file_url = data.packages.joinpath("simple-1.0.tar.gz").resolve().as_uri()
    with requirements_file(
        "simple2==1.0 --hash=sha256:9336af72ca661e6336eb87bc7de3e8844d853e"
        "3848c2b9bbd2e8bf01db88c2c7\n"
        f"{file_url} --hash=sha256:393043e672415891885c9a2a0929b1af95fb866d6c"
        "a016b42d2e6ce53619b653",
        tmpdir,
    ) as reqs_file:
        script.pip_install_local("-r", reqs_file.resolve())


def test_hashed_install_failure(script: PipTestEnvironment, tmpdir: Path) -> None:
    """Test that wrong hashes stop installation.

    This makes sure prepare_files() is called in the course of installation
    and so has the opportunity to halt if hashes are wrong. Checks on various
    kinds of hashes are in test_req.py.

    """
    with requirements_file(
        "simple2==1.0 --hash=sha256:9336af72ca661e6336eb87b"
        "c7de3e8844d853e3848c2b9bbd2e8bf01db88c2c\n",
        tmpdir,
    ) as reqs_file:
        result = script.pip_install_local("-r", reqs_file.resolve(), expect_error=True)
    assert len(result.files_created) == 0


def test_case_insensitive_hashed_install_success(
    script: PipTestEnvironment, tmpdir: Path
) -> None:
    """Test that hashes that differ only by case don't halt installation."""
    with requirements_file(
        "simple2==1.0 --hash=sha256:9336AF72CA661E6336EB87BC7DE3E8844D853E"
        "3848C2B9BBD2E8BF01DB88C2C7\n",
        tmpdir,
    ) as reqs_file:
        script.pip_install_local("-r", reqs_file.resolve())


def test_link_hash_pass_require_hashes(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    """Test that a good hash in user provided direct URL is
    considered valid for --require-hashes."""
    url = path_to_url(str(shared_data.packages.joinpath("simple-1.0.tar.gz")))
    url = (
        f"{url}#sha256="
        "393043e672415891885c9a2a0929b1af95fb866d6ca016b42d2e6ce53619b653"
    )
    script.pip_install_local("--no-deps", "--require-hashes", url)


def test_bad_link_hash_install_failure(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    """Test that wrong hash in direct URL stops installation."""
    url = path_to_url(str(shared_data.packages.joinpath("simple-1.0.tar.gz")))
    url = f"{url}#sha256=invalidhash"
    result = script.pip_install_local("--no-deps", url, expect_error=True)
    assert "THESE PACKAGES DO NOT MATCH THE HASHES" in result.stderr


def test_bad_link_hash_good_user_hash_install_success(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path
) -> None:
    """Test that wrong hash in direct URL ignored when good --hash provided.

    This behaviour may be accidental?
    """
    sdist = shared_data.packages / "simple-1.0.tar.gz"
    url = f"{sdist.as_uri()}#sha256=invalidhash"
    digest = "393043e672415891885c9a2a0929b1af95fb866d6ca016b42d2e6ce53619b653"
    cache_dir = tmp_path / "cache"
    with requirements_file(
        f"simple @ {url} --hash sha256:{digest}", tmp_path
    ) as reqs_file:
        script.pip_install_local(
            "--no-deps", "--cache-dir", cache_dir, "--require-hashes", "-r", reqs_file
        )

    (origin_path,) = cache_dir.rglob("origin.json")
    archive_info = json.loads(origin_path.read_bytes())["archive_info"]
    data = sdist.read_bytes()
    expected = {
        name: hashlib.new(name, data).hexdigest()
        for name in ("sha256", "sha384", "sha512")
    }
    assert archive_info["hashes"] == expected
    assert archive_info["hash"] == f"sha256={expected['sha256']}"


def test_link_hash_in_dep_fails_require_hashes(
    script: PipTestEnvironment, tmp_path: Path, shared_data: TestData
) -> None:
    """Test that a good hash in direct URL dependency is not considered
    for --require-hashes."""
    # Create a project named pkga that depends on the simple-1.0.tar.gz with a direct
    # URL including a hash.
    simple_url = path_to_url(str(shared_data.packages.joinpath("simple-1.0.tar.gz")))
    simple_url_with_hash = (
        f"{simple_url}#sha256="
        "393043e672415891885c9a2a0929b1af95fb866d6ca016b42d2e6ce53619b653"
    )
    project_path = tmp_path / "pkga"
    project_path.mkdir()
    project_path.joinpath("pyproject.toml").write_text(textwrap.dedent(f"""\
            [project]
            name = "pkga"
            version = "1.0"
            dependencies = ["simple @ {simple_url_with_hash}"]
            """))
    # Build a wheel for pkga and compute its hash.
    wheelhouse = tmp_path / "wheehouse"
    wheelhouse.mkdir()
    script.pip(
        "wheel", "--no-build-isolation", "--no-deps", "-w", wheelhouse, project_path
    )
    digest = hashlib.sha256(
        wheelhouse.joinpath("pkga-1.0-py3-none-any.whl").read_bytes()
    ).hexdigest()
    # Install pkga from a requirements file with hash, using --require-hashes.
    # This should fail because we have not provided a hash for the 'simple' dependency.
    with requirements_file(f"pkga==1.0 --hash sha256:{digest}", tmp_path) as reqs_file:
        result = script.pip(
            "install",
            "--no-build-isolation",
            "--require-hashes",
            "--no-index",
            "-f",
            wheelhouse,
            "-r",
            reqs_file,
            expect_error=True,
        )
    assert "Hashes are required in --require-hashes mode" in result.stderr


def test_bad_link_hash_in_dep_install_failure(
    script: PipTestEnvironment, tmp_path: Path, shared_data: TestData
) -> None:
    """Test that wrong hash in direct URL dependency stops installation."""
    url = path_to_url(str(shared_data.packages.joinpath("simple-1.0.tar.gz")))
    url = f"{url}#sha256=invalidhash"
    project_path = tmp_path / "pkga"
    project_path.mkdir()
    project_path.joinpath("pyproject.toml").write_text(textwrap.dedent(f"""\
            [project]
            name = "pkga"
            version = "1.0"
            dependencies = ["simple @ {url}"]
            """))
    result = script.pip_install_local(
        "--no-build-isolation", project_path, expect_error=True
    )
    assert "THESE PACKAGES DO NOT MATCH THE HASHES" in result.stderr, result.stderr


def test_wheel_cache_records_source_archive_hashes(
    script: PipTestEnvironment, tmp_path: Path
) -> None:
    sdist = create_basic_sdist_for_package(script, "demo", "1.0")
    archive_bytes = sdist.read_bytes()
    expected_hashes = {
        name: hashlib.new(name, archive_bytes).hexdigest()
        for name in ("sha256", "sha384", "sha512")
    }
    cache_dir = tmp_path / "cache"
    script.pip_install_local(
        "--cache-dir",
        cache_dir,
        "--require-hashes",
        f"demo @ {sdist.as_uri()}#sha256={expected_hashes['sha256']}",
    )

    (origin_path,) = cache_dir.rglob("origin.json")
    archive_info = json.loads(origin_path.read_text(encoding="utf-8"))["archive_info"]
    assert archive_info["hash"] == f"sha256={expected_hashes['sha256']}"
    assert archive_info["hashes"] == expected_hashes


@pytest.mark.parametrize(
    "link_hash, public_hash",
    [
        (None, "sha256"),
        ("sha384", "sha384"),
        ("sha512", "sha512"),
        ("sha224", "sha256"),
    ],
)
def test_source_archive_report_with_wheel_cache(
    script: PipTestEnvironment,
    shared_data: TestData,
    tmp_path: Path,
    link_hash: str | None,
    public_hash: str,
    resolver_variant: ResolverVariant,
) -> None:
    sdist = shared_data.packages / "simple-2.0.tar.gz"
    data = sdist.read_bytes()
    url = sdist.as_uri()
    if link_hash:
        # The public digest comes from the archive, even for an uppercase link hash.
        link_digest = hashlib.new(link_hash, data).hexdigest().upper()
        url += f"#{link_hash}={link_digest}"
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        f"simple @ {url} --hash=sha384:{hashlib.sha384(data).hexdigest()}\n"
    )
    expected = {public_hash: hashlib.new(public_hash, data).hexdigest()}

    for warm in (False, True):
        report_path = tmp_path / ("warm.json" if warm else "cold.json")
        result = script.pip_install_local(
            "--cache-dir",
            tmp_path / "cache",
            "--ignore-installed",
            "--require-hashes",
            "-vv",
            "--report",
            report_path,
            "-r",
            requirements,
        )
        # The legacy resolver bypasses the wheel cache in hash-checking mode.
        cached = warm and resolver_variant == "resolvelib"
        assert ("Using cached wheel link:" in result.stdout) == cached
        assert ("Created wheel for simple" in result.stdout) == (not cached)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        archive_info = report["install"][0]["download_info"]["archive_info"]
        assert archive_info["hashes"] == expected


def test_rebuild_uses_ephemeral_wheel_cache(
    script: PipTestEnvironment,
    shared_data: TestData,
    tmp_path: Path,
    resolver_variant: ResolverVariant,
) -> None:
    if resolver_variant == "legacy":
        pytest.skip(
            "The legacy resolver bypasses the wheel cache in hash-checking mode"
        )

    sdist = shared_data.packages / "simplewheel-2.0.tar.gz"
    requirement = f"simplewheel @ {sdist.as_uri()}"
    data = sdist.read_bytes()
    expected = {
        name: hashlib.new(name, data).hexdigest()
        for name in ("sha256", "sha384", "sha512")
    }
    cache_dir = tmp_path / "cache"
    script.pip(
        "wheel",
        "--no-index",
        "--no-deps",
        "--no-build-isolation",
        "--cache-dir",
        cache_dir,
        "--wheel-dir",
        tmp_path / "wheels",
        requirement,
    )
    (origin_path,) = cache_dir.rglob("origin.json")
    origin = json.loads(origin_path.read_bytes())
    # Keep the built wheel and give it a valid origin in the old single-hash format.
    origin["archive_info"] = {
        "hash": f"sha256={expected['sha256']}",
        "hashes": {"sha256": expected["sha256"]},
    }
    origin_path.write_text(json.dumps(origin), encoding="utf-8")
    # Other wheel variants share the same origin.json.
    sibling = shared_data.packages / "simplewheel-2.0-py3-fakeabi-fakeplat.whl"
    shutil.copyfile(sibling, origin_path.parent / sibling.name)

    def cache_file_hashes() -> dict[Path, str]:
        return {
            p.relative_to(cache_dir): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (cache_dir / "wheels").rglob("*")
            if p.is_file()
        }

    original_cache = cache_file_hashes()

    pins = tmp_path / "requirements.txt"
    options = (
        "-vv",
        "--no-deps",
        "--ignore-installed",
        "--cache-dir",
        cache_dir,
        "--require-hashes",
        "-r",
        pins,
    )
    pins.write_text(f"{requirement} --hash=sha256:{expected['sha256']}\n")
    accepted_target = tmp_path / "accepted"
    accepted = script.pip_install_local(*options, "--target", accepted_target)
    assert (accepted_target / "simplewheel" / "__init__.py").is_file()
    assert "Using cached wheel link:" in accepted.stdout
    assert "ignoring cached built wheel" not in accepted.stderr
    assert "Created wheel for simplewheel" not in accepted.stdout
    assert cache_file_hashes() == original_cache

    pins.write_text(f"{requirement} --hash=sha512:{expected['sha512']}\n")
    for install in ("first", "second"):
        target = tmp_path / install
        temp_dir = tmp_path / f"tmp-{install}"
        temp_dir.mkdir()
        script.environ["TMPDIR"] = str(temp_dir)
        # Keep this invocation's ephemeral cache so we can inspect its files.
        result = script.pip_install_local(
            *options, "--target", target, "--no-clean", allow_stderr_warning=True
        )
        assert (target / "simplewheel" / "__init__.py").is_file()
        assert "ignoring cached built wheel" in result.stderr
        assert "Created wheel for simplewheel" in result.stdout
        assert cache_file_hashes() == original_cache

        (new_origin,) = temp_dir.glob("pip-ephem-wheel-cache-*/**/origin.json")
        (wheel,) = new_origin.parent.glob("*.whl")
        assert wheel.is_file()
        assert os.path.normcase(
            f"Stored in directory: {new_origin.parent.resolve()}"
        ) in os.path.normcase(result.stdout)
        assert json.loads(new_origin.read_bytes()) == {
            "url": sdist.as_uri(),
            "archive_info": {
                "hash": f"sha256={expected['sha256']}",
                "hashes": expected,
            },
        }


@pytest.mark.parametrize("complete", [False, True], ids=["single-hash", "full-origin"])
def test_wheel_cache_miss_preserves_sibling_origin(
    script: PipTestEnvironment, shared_data: TestData, tmp_path: Path, complete: bool
) -> None:
    sdist = shared_data.packages / "simplewheel-2.0.tar.gz"
    requirement = f"simplewheel @ {sdist.as_uri()}"
    cache = tmp_path / "cache"
    # Build an incompatible variant so the next install is a normal cache miss.
    script.pip(
        "wheel",
        "--no-index",
        "--no-deps",
        "--no-build-isolation",
        "--config-settings=--build-option=--python-tag=py2",
        "--cache-dir",
        cache,
        "--wheel-dir",
        tmp_path / "wheels",
        requirement,
    )
    (sibling,) = cache.rglob("*.whl")
    assert sibling.name.endswith("-py2-none-any.whl")
    sibling_bytes = sibling.read_bytes()
    origin = sibling.parent / "origin.json"
    full_origin = json.loads(origin.read_bytes())
    stored = full_origin.copy()
    if not complete:
        stored["archive_info"] = {"hash": full_origin["archive_info"]["hash"]}
    original_bytes = json.dumps(stored, indent=2).encode()
    origin.write_bytes(original_bytes)

    temp = tmp_path / "temp"
    temp.mkdir()
    script.environ["TMPDIR"] = str(temp)
    options = ("-vv", "--cache-dir", cache, "--no-deps", "--ignore-installed")
    target = tmp_path / "target"
    result = script.pip_install_local(
        *options, "--no-clean", "--target", target, requirement
    )
    assert (target / "simplewheel" / "__init__.py").is_file()
    assert "Using cached wheel link:" not in result.stdout
    assert sibling.read_bytes() == sibling_bytes
    if complete:
        directory = sibling.parent
    else:
        assert origin.read_bytes() == original_bytes
        assert set(sibling.parent.iterdir()) == {sibling, origin}
        (temporary_origin,) = temp.glob("pip-ephem-wheel-cache-*/**/origin.json")
        directory = temporary_origin.parent
    assert os.path.normcase(
        f"Stored in directory: {directory.resolve()}"
    ) in os.path.normcase(result.stdout)
    assert (directory / "simplewheel-2.0-py3-none-any.whl").is_file()
    assert json.loads((directory / "origin.json").read_bytes()) == full_origin
    if complete:
        reused = script.pip_install_local(
            *options, "--target", tmp_path / "reused", requirement
        )
        assert "Using cached wheel link:" in reused.stdout
        assert "Created wheel for simplewheel:" not in reused.stdout


def test_hashed_install_from_cache(
    script: PipTestEnvironment, data: TestData, tmpdir: Path
) -> None:
    """
    Test that installing from a cached built wheel works and that the hash is verified
    against the hash of the original source archived stored in the cache entry.
    """
    with requirements_file(
        "simple2==1.0 --hash=sha256:"
        "9336af72ca661e6336eb87bc7de3e8844d853e3848c2b9bbd2e8bf01db88c2c7\n",
        tmpdir,
    ) as reqs_file:
        result = script.pip_install_local(
            "--no-build-isolation", "-r", reqs_file.resolve()
        )
        assert "Created wheel for simple2" in result.stdout
        script.pip("uninstall", "simple2", "-y")
        result = script.pip_install_local(
            "--no-build-isolation", "-r", reqs_file.resolve()
        )
        assert "Using cached simple2" in result.stdout
    # now try with an invalid hash
    with requirements_file(
        "simple2==1.0 --hash=sha256:invalid\n",
        tmpdir,
    ) as reqs_file:
        script.pip("uninstall", "simple2", "-y")
        result = script.pip_install_local(
            "--no-build-isolation",
            "-r",
            reqs_file.resolve(),
            expect_error=True,
        )
        assert (
            "WARNING: The hashes of the source archive found in cache entry "
            "don't match, ignoring cached built wheel and re-downloading source."
        ) in result.stderr
        assert "Using cached simple2" in result.stdout
        assert "ERROR: THESE PACKAGES DO NOT MATCH THE HASHES" in result.stderr


def assert_re_match(pattern: str, text: str) -> None:
    assert re.search(pattern, text), f"Could not find {pattern!r} in {text!r}"


@pytest.mark.network
@pytest.mark.skip("Fails on new resolver")
def test_hashed_install_failure_later_flag(
    script: PipTestEnvironment, tmpdir: Path
) -> None:
    with requirements_file(
        "blessings==1.0\n"
        "tracefront==0.1 --hash=sha256:somehash\n"
        "https://files.pythonhosted.org/packages/source/m/more-itertools/"
        "more-itertools-1.0.tar.gz#md5=b21850c3cfa7efbb70fd662ab5413bdd\n"
        "https://files.pythonhosted.org/"
        "packages/source/p/peep/peep-3.1.1.tar.gz\n",
        tmpdir,
    ) as reqs_file:
        result = script.pip("install", "-r", reqs_file.resolve(), expect_error=True)

    assert_re_match(
        r"Hashes are required in --require-hashes mode, but they are "
        r"missing .*\n"
        r"    https://files\.pythonhosted\.org/packages/source/p/peep/peep"
        r"-3\.1\.1\.tar\.gz --hash=sha256:[0-9a-f]+\n"
        r"    blessings==1.0 --hash=sha256:[0-9a-f]+\n"
        r"THESE PACKAGES DO NOT MATCH THE HASHES.*\n"
        r"    tracefront==0.1 .*:\n"
        r"        Expected sha256 somehash\n"
        r"             Got        [0-9a-f]+",
        result.stderr,
    )


def test_install_from_local_directory_with_in_tree_build(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing from a local directory with default in tree build.
    """
    to_install = data.packages.joinpath("FSPkg")

    in_tree_build_dir = to_install / "build"
    assert not in_tree_build_dir.exists()
    result = script.pip("install", "--no-build-isolation", to_install)
    fspkg_folder = script.site_packages / "fspkg"
    dist_info_folder = script.site_packages / "fspkg-0.1.dev0.dist-info"
    result.did_create(fspkg_folder)
    result.did_create(dist_info_folder)
    assert in_tree_build_dir.exists()


def test_install_from_local_directory_with_no_setup_py(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing from a local directory with no 'setup.py'.
    """
    result = script.pip("install", data.root, expect_error=True)
    assert not result.files_created
    assert "Neither 'setup.py' nor 'pyproject.toml' found." in result.stderr


def test_editable_install__local_dir_no_setup_py(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing in editable mode from a local directory with no setup.py.
    """
    result = script.pip("install", "-e", data.root, expect_error=True)
    assert not result.files_created
    assert (
        "does not appear to be a Python project: "
        "neither 'setup.py' nor 'pyproject.toml' found" in result.stderr
    )


def test_editable_install__local_dir_setup_requires_with_pyproject(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    """
    Test installing in editable mode from a local directory with a setup.py
    that has setup_requires and a pyproject.toml.

    https://github.com/pypa/pip/issues/10573
    """
    local_dir = script.scratch_path.joinpath("temp")
    local_dir.mkdir()
    pyproject_path = local_dir.joinpath("pyproject.toml")
    pyproject_path.write_text("")
    setup_py_path = local_dir.joinpath("setup.py")
    setup_py_path.write_text(
        "from setuptools import setup\n"
        "setup(name='dummy', setup_requires=['simplewheel'])\n"
    )

    script.pip(
        "install",
        "--no-build-isolation",
        "--find-links",
        shared_data.find_links,
        "-e",
        local_dir,
    )


def test_install_pre__setup_requires_with_pyproject(
    script: PipTestEnvironment, shared_data: TestData, common_wheels: Path
) -> None:
    """
    Test installing with a pre-release build dependency declared in both
    setup.py and pyproject.toml.

    https://github.com/pypa/pip/issues/10573
    """
    depends_package = "prerelease_dependency"
    depends_path = create_basic_wheel_for_package(script, depends_package, "1.0.0a1")

    local_dir = script.scratch_path.joinpath("temp")
    local_dir.mkdir()
    pyproject_path = local_dir.joinpath("pyproject.toml")
    pyproject_path.write_text(
        "[build-system]\n"
        f'requires = ["setuptools", "{depends_package}"]\n'
        'build-backend = "setuptools.build_meta"\n'
    )
    setup_py_path = local_dir.joinpath("setup.py")
    setup_py_path.write_text(
        "from setuptools import setup\n"
        f"setup(name='dummy', setup_requires=['{depends_package}'])\n"
    )

    script.pip(
        "install",
        "--pre",
        "--no-cache-dir",
        "--no-index",
        "--find-links",
        common_wheels,
        "--find-links",
        depends_path.parent,
        local_dir,
    )


@pytest.mark.network
def test_upgrade_argparse_shadowed(script: PipTestEnvironment) -> None:
    # If argparse is installed - even if shadowed for imported - we support
    # upgrading it and properly remove the older versions files.
    script.pip("install", "argparse==1.3")
    result = script.pip("install", "argparse>=1.4")
    assert "Not uninstalling argparse" not in result.stdout


def test_install_curdir(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test installing current directory ('.').
    """
    run_from = data.packages.joinpath("FSPkg")
    # Python 2.4 Windows balks if this exists already
    egg_info = join(run_from, "FSPkg.egg-info")
    if os.path.isdir(egg_info):
        rmtree(egg_info)
    result = script.pip("install", "--no-build-isolation", curdir, cwd=run_from)
    fspkg_folder = script.site_packages / "fspkg"
    dist_info_folder = script.site_packages / "fspkg-0.1.dev0.dist-info"
    result.did_create(fspkg_folder)
    result.did_create(dist_info_folder)


def test_install_pardir(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test installing parent directory ('..').
    """
    run_from = data.packages.joinpath("FSPkg", "fspkg")
    result = script.pip("install", "--no-build-isolation", pardir, cwd=run_from)
    fspkg_folder = script.site_packages / "fspkg"
    dist_info_folder = script.site_packages / "fspkg-0.1.dev0.dist-info"
    result.did_create(fspkg_folder)
    result.did_create(dist_info_folder)


def test_install_with_hacked_egg_info(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    test installing a package which defines its own egg_info class
    """
    run_from = data.packages.joinpath("HackedEggInfo")
    result = script.pip("install", "--no-build-isolation", ".", cwd=run_from)
    assert "Successfully installed hackedegginfo-0.0.0\n" in result.stdout


def test_install_package_with_same_name_in_curdir(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing a package with the same name of a local folder
    """
    script.scratch_path.joinpath("six==1.17.0").mkdir()
    result = script.pip_install_local("six==1.17.0", "-f", data.pypi_packages)
    dist_info_folder = script.site_packages / "six-1.17.0.dist-info"
    result.did_create(dist_info_folder)


mock100_setup_py = textwrap.dedent("""\
                        from setuptools import setup
                        setup(name='mock',
                              version='100.1')""")


def test_install_folder_using_dot_slash(script: PipTestEnvironment) -> None:
    """
    Test installing a folder using pip install ./foldername
    """
    script.scratch_path.joinpath("mock").mkdir()
    pkg_path = script.scratch_path / "mock"
    pkg_path.joinpath("setup.py").write_text(mock100_setup_py)
    result = script.pip("install", "--no-build-isolation", "./mock")
    dist_info_folder = script.site_packages / "mock-100.1.dist-info"
    result.did_create(dist_info_folder)


def test_install_folder_using_slash_in_the_end(script: PipTestEnvironment) -> None:
    r"""
    Test installing a folder using pip install foldername/ or foldername\
    """
    script.scratch_path.joinpath("mock").mkdir()
    pkg_path = script.scratch_path / "mock"
    pkg_path.joinpath("setup.py").write_text(mock100_setup_py)
    result = script.pip("install", "--no-build-isolation", "mock" + os.path.sep)
    dist_info_folder = script.site_packages / "mock-100.1.dist-info"
    result.did_create(dist_info_folder)


def test_install_folder_using_relative_path(script: PipTestEnvironment) -> None:
    """
    Test installing a folder using pip install folder1/folder2
    """
    script.scratch_path.joinpath("initools").mkdir()
    script.scratch_path.joinpath("initools", "mock").mkdir()
    pkg_path = script.scratch_path / "initools" / "mock"
    pkg_path.joinpath("setup.py").write_text(mock100_setup_py)
    result = script.pip("install", "--no-build-isolation", Path("initools") / "mock")
    dist_info_folder = script.site_packages / "mock-100.1.dist-info"
    result.did_create(dist_info_folder)


def test_install_package_which_contains_dev_in_name(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing package from PyPI which contains 'dev' in name
    """
    result = script.pip_install_local(
        "django_devserver==0.8.0", "-f", data.pypi_packages
    )
    devserver_folder = script.site_packages / "devserver"
    dist_info_folder = script.site_packages / "django_devserver-0.8.0.dist-info"
    result.did_create(devserver_folder)
    result.did_create(dist_info_folder)


def test_install_package_with_target(script: PipTestEnvironment) -> None:
    """
    Test installing a package using pip install --target
    """
    target_dir = script.scratch_path / "target"
    result = script.pip_install_local("-t", target_dir, "simple==1.0")
    result.did_create(Path("scratch") / "target" / "simple")

    # Test repeated call without --upgrade, no files should have changed
    result = script.pip_install_local(
        "-t",
        target_dir,
        "simple==1.0",
        expect_stderr=True,
    )
    result.did_not_update(Path("scratch") / "target" / "simple")

    # Test upgrade call, check that new version is installed
    result = script.pip_install_local("--upgrade", "-t", target_dir, "simple==2.0")
    result.did_update(Path("scratch") / "target" / "simple")
    dist_info_folder = Path("scratch") / "target" / "simple-2.0.dist-info"
    result.did_create(dist_info_folder)

    # Test install and upgrade of single-module package
    result = script.pip_install_local("-t", target_dir, "singlemodule==0.0.0")
    singlemodule_py = Path("scratch") / "target" / "singlemodule.py"
    result.did_create(singlemodule_py)

    result = script.pip_install_local(
        "-t", target_dir, "singlemodule==0.0.1", "--upgrade"
    )
    result.did_update(singlemodule_py)


@pytest.mark.parametrize(
    "existing_directory, data_directory, package, data",
    [
        (False, False, "example", "~xample"),
        (False, True, "example", "~xample"),
        (True, False, "example", "~xample"),
        (True, True, "example", "~xample"),
        pytest.param(True, True, "example", "~Xample", id="case-alias"),
        pytest.param(True, True, "excaf\u00e9", "~xcafe\u0301", id="unicode-alias"),
        pytest.param(True, True, "Example", "example", id="destination-alias"),
    ],
)
def test_target_upgrade_preserves_wheel_data(
    script: PipTestEnvironment,
    existing_directory: bool,
    data_directory: bool,
    package: str,
    data: str,
) -> None:
    target = script.scratch_path / "target"
    target.mkdir()
    if existing_directory:
        (target / package).mkdir()
    else:
        (target / package).write_text("original\n")
    same_destination = (target / data).exists()

    asset = f"{data}/asset.txt" if data_directory else data
    wheel = make_wheel(
        "targetprobe",
        "1.0",
        extra_files={
            f"{package}/pkg.txt": "replacement\n",
            f"targetprobe-1.0.data/data/{asset}": "wheel data\n",
        },
    ).save_to_dir(script.scratch_path)
    script.pip_install_local("--upgrade", "--target", target, wheel)

    replacement = target / package / "pkg.txt"
    if same_destination:
        assert not replacement.exists()
    else:
        assert replacement.read_text() == "replacement\n"
    assert (target / asset).read_text() == "wheel data\n"


@pytest.mark.parametrize("target_option", ["--target", "-t"])
def test_install_package_to_usersite_with_target_must_fail(
    script: PipTestEnvironment, target_option: str
) -> None:
    """
    Test that installing package to usersite with target
    must raise error
    """
    target_dir = script.scratch_path / "target"
    result = script.pip_install_local(
        "--user", target_option, target_dir, "simple==1.0", expect_error=True
    )
    assert "Can not combine '--user' and '--target'" in result.stderr, str(result)


def test_install_nonlocal_compatible_wheel(
    script: PipTestEnvironment, data: TestData
) -> None:
    target_dir = script.scratch_path / "target"

    # Test install with --target
    result = script.pip(
        "install",
        "-t",
        target_dir,
        "--no-index",
        "--find-links",
        data.find_links,
        "--only-binary=:all:",
        "--python-version",
        "3",
        "--platform",
        "fakeplat",
        "--abi",
        "fakeabi",
        "simplewheel",
    )
    assert result.returncode == SUCCESS

    distinfo = Path("scratch") / "target" / "simplewheel-2.0.dist-info"
    result.did_create(distinfo)

    # Test install without --target
    result = script.pip(
        "install",
        "--no-index",
        "--find-links",
        data.find_links,
        "--only-binary=:all:",
        "--python-version",
        "3",
        "--platform",
        "fakeplat",
        "--abi",
        "fakeabi",
        "simplewheel",
        expect_error=True,
    )
    assert result.returncode == ERROR


def test_install_nonlocal_compatible_wheel_path(
    script: PipTestEnvironment,
    data: TestData,
    resolver_variant: ResolverVariant,
) -> None:
    target_dir = script.scratch_path / "target"

    # Test a full path requirement
    result = script.pip(
        "install",
        "-t",
        target_dir,
        "--no-index",
        "--only-binary=:all:",
        Path(data.packages) / "simplewheel-2.0-py3-fakeabi-fakeplat.whl",
        expect_error=(resolver_variant == "resolvelib"),
    )
    if resolver_variant == "resolvelib":
        assert result.returncode == ERROR
    else:
        assert result.returncode == SUCCESS

        distinfo = Path("scratch") / "target" / "simplewheel-2.0.dist-info"
        result.did_create(distinfo)

    # Test a full path requirement (without --target)
    result = script.pip(
        "install",
        "--no-index",
        "--only-binary=:all:",
        Path(data.packages) / "simplewheel-2.0-py3-fakeabi-fakeplat.whl",
        expect_error=True,
    )
    assert result.returncode == ERROR


@pytest.mark.parametrize("opt", ["--target", "--prefix"])
def test_install_with_target_or_prefix_and_scripts_no_warning(
    opt: str, script: PipTestEnvironment
) -> None:
    """
    Test that installing with --target does not trigger the "script not
    in PATH" warning (issue #5201)
    """
    target_dir = script.scratch_path / "target"
    pkga_path = script.scratch_path / "pkga"
    pkga_path.mkdir()
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              version='0.1',
              py_modules=["pkga"],
              entry_points={
                  'console_scripts': ['pkga=pkga:main']
              }
        )
    """))
    pkga_path.joinpath("pkga.py").write_text(textwrap.dedent("""
        def main(): pass
    """))
    result = script.pip("install", "--no-build-isolation", opt, target_dir, pkga_path)
    # This assertion isn't actually needed, if we get the script warning
    # the script.pip() call will fail with "stderr not expected". But we
    # leave the assertion to make the intention of the code clearer.
    assert "--no-warn-script-location" not in result.stderr, str(result)


def test_install_package_with_root(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test installing a package using pip install --root
    """
    root_dir = script.scratch_path / "root"
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--root",
        root_dir,
        "-f",
        data.find_links,
        "--no-index",
        "simple==1.0",
    )
    normal_install_path = os.fspath(
        script.base_path / script.site_packages / "simple-1.0.dist-info"
    )
    # use a function borrowed from distutils
    # to change the root exactly how the --root option does it
    from pip._internal.locations.base import change_root

    root_path = change_root(os.path.join(script.scratch, "root"), normal_install_path)
    result.did_create(root_path)

    # Should show find-links location in output
    assert "Looking in indexes: " not in result.stdout
    assert "Looking in links: " in result.stdout


def test_install_package_with_prefix(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing a package using pip install --prefix
    """
    prefix_path = script.scratch_path / "prefix"
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--prefix",
        prefix_path,
        "-f",
        data.find_links,
        "--no-binary",
        "simple",
        "--no-index",
        "simple==1.0",
    )

    rel_prefix_path = script.scratch / "prefix"
    install_path = join(
        sysconfig.get_path("purelib", vars={"base": rel_prefix_path}),
        "simple-1.0.dist-info",
    )
    result.did_create(install_path)


def _test_install_editable_with_prefix(
    script: PipTestEnvironment, files: dict[str, str]
) -> TestPipResult:
    # make a dummy project
    pkga_path = script.scratch_path / "pkga"
    pkga_path.mkdir()

    for fn, contents in files.items():
        pkga_path.joinpath(fn).write_text(textwrap.dedent(contents))

    if hasattr(sys, "pypy_version_info"):
        site_packages = os.path.join(
            "prefix", "lib", f"python{pyversion}", "site-packages"
        )
    else:
        site_packages = sysconfig.get_path("purelib", vars={"base": "prefix"})

    # make sure target path is in PYTHONPATH
    pythonpath = script.scratch_path / site_packages
    pythonpath.mkdir(parents=True)
    script.environ["PYTHONPATH"] = pythonpath

    # install pkga package into the absolute prefix directory
    prefix_path = script.scratch_path / "prefix"
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--editable",
        pkga_path,
        "--prefix",
        prefix_path,
    )

    # assert pkga is installed at correct location
    install_path = (
        script.scratch / site_packages / "pkga-0.1.dist-info" / "direct_url.json"
    )
    result.did_create(install_path)

    return result


def test_install_editable_with_target(script: PipTestEnvironment) -> None:
    pkg_path = script.scratch_path / "pkg"
    pkg_path.mkdir()
    pkg_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(
            name='pkg',
            install_requires=['simplewheel==2.0']
        )
    """))

    target = script.scratch_path / "target"
    target.mkdir()
    result = script.pip_install_local("-e", pkg_path, "--target", target)

    direct_url_path = result.get_created_direct_url_path("pkg")
    assert direct_url_path
    assert direct_url_path.parent.parent == target
    direct_url = DirectUrl.from_json(direct_url_path.read_text())
    assert direct_url.is_local_editable()
    result.did_create(script.scratch / "target" / "simplewheel" / "__init__.py")


def test_install_editable_with_prefix_setup_py(script: PipTestEnvironment) -> None:
    setup_py = """
from setuptools import setup
setup(name='pkga', version='0.1')
"""
    _test_install_editable_with_prefix(script, {"setup.py": setup_py})


def test_install_package_conflict_prefix_and_user(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test installing a package using pip install --prefix --user errors out
    """
    prefix_path = script.scratch_path / "prefix"
    result = script.pip(
        "install",
        "-f",
        data.find_links,
        "--no-index",
        "--user",
        "--prefix",
        prefix_path,
        "simple==1.0",
        expect_error=True,
        quiet=True,
    )
    assert "Can not combine '--user' and '--prefix'" in result.stderr


def test_install_package_that_emits_unicode(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Install a package with a setup.py that emits UTF-8 output and then fails.

    Refs https://github.com/pypa/pip/issues/326
    """
    to_install = data.packages.joinpath("BrokenEmitsUTF8")
    result = script.pip(
        "install",
        "--no-build-isolation",
        to_install,
        expect_error=True,
        expect_temp=True,
        quiet=True,
    )
    assert (
        "FakeError: this package designed to fail on install" in result.stderr
    ), f"stderr: {result.stderr}"
    assert "UnicodeDecodeError" not in result.stderr
    assert "UnicodeDecodeError" not in result.stdout


def test_install_package_with_utf8_setup(
    script: PipTestEnvironment, data: TestData
) -> None:
    """Install a package with a setup.py that declares a utf-8 encoding."""
    to_install = data.packages.joinpath("SetupPyUTF8")
    script.pip("install", "--no-build-isolation", to_install)


def test_install_package_with_latin1_setup(
    script: PipTestEnvironment, data: TestData
) -> None:
    """Install a package with a setup.py that declares a latin-1 encoding."""
    to_install = data.packages.joinpath("SetupPyLatin1")
    script.pip("install", "--no-build-isolation", to_install)


def test_url_req_case_mismatch_no_index(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    tar ball url requirements (with no egg fragment), that happen to have upper
    case project names, should be considered equal to later requirements that
    reference the project name using lower case.

    tests/data/packages contains Upper-1.0.tar.gz and Upper-2.0.tar.gz
    'requiresupper' has install_requires = ['upper']
    """
    Upper = "/".join((data.find_links, "Upper-1.0.tar.gz"))
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "-f",
        data.find_links,
        Upper,
        "requiresupper",
    )

    # only Upper-1.0.tar.gz should get installed.
    dist_info_folder = script.site_packages / "upper-1.0.dist-info"
    result.did_create(dist_info_folder)
    dist_info_folder = script.site_packages / "upper-2.0.dist-info"
    result.did_not_create(dist_info_folder)


def test_url_req_case_mismatch_file_index(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    tar ball url requirements (with no egg fragment), that happen to have upper
    case project names, should be considered equal to later requirements that
    reference the project name using lower case.

    tests/data/packages3 contains Dinner-1.0.tar.gz and Dinner-2.0.tar.gz
    'requiredinner' has install_requires = ['dinner']

    This test is similar to test_url_req_case_mismatch_no_index; that test
    tests behaviour when using "--no-index -f", while this one does the same
    test when using "--index-url". Unfortunately this requires a different
    set of packages as it requires a prepared index.html file and
    subdirectory-per-package structure.
    """
    Dinner = "/".join((data.find_links3, "dinner", "Dinner-1.0.tar.gz"))
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--index-url",
        data.find_links3,
        Dinner,
        "requiredinner",
    )

    # only Dinner-1.0.tar.gz should get installed.
    dist_info_folder = script.site_packages / "dinner-1.0.dist-info"
    result.did_create(dist_info_folder)
    dist_info_folder = script.site_packages / "dinner-2.0.dist-info"
    result.did_not_create(dist_info_folder)


def test_url_incorrect_case_no_index(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Same as test_url_req_case_mismatch_no_index, except testing for the case
    where the incorrect case is given in the name of the package to install
    rather than in a requirements file.
    """
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "-f",
        data.find_links,
        "upper",
    )

    # only Upper-2.0.tar.gz should get installed.
    dist_info_folder = script.site_packages / "upper-1.0.dist-info"
    result.did_not_create(dist_info_folder)
    dist_info_folder = script.site_packages / "upper-2.0.dist-info"
    result.did_create(dist_info_folder)


def test_url_incorrect_case_file_index(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Same as test_url_req_case_mismatch_file_index, except testing for the case
    where the incorrect case is given in the name of the package to install
    rather than in a requirements file.
    """
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--index-url",
        data.find_links3,
        "dinner",
        expect_stderr=True,
    )

    # only Dinner-2.0.tar.gz should get installed.
    dist_info_folder = script.site_packages / "dinner-1.0.dist-info"
    result.did_not_create(dist_info_folder)
    dist_info_folder = script.site_packages / "dinner-2.0.dist-info"
    result.did_create(dist_info_folder)

    # Should show index-url location in output
    assert "Looking in indexes: " in result.stdout
    assert "Looking in links: " not in result.stdout


def test_compiles_pyc(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test installing with --compile on
    """
    del script.environ["PYTHONDONTWRITEBYTECODE"]
    script.pip_install_local(
        "--compile", "--no-binary=:all:", "INITools==0.2", "-f", data.pypi_packages
    )

    # There are many locations for the __init__.pyc file so attempt to find
    #   any of them
    exists = [
        os.path.exists(script.site_packages_path / "initools/__init__.pyc"),
        *script.site_packages_path.glob("initools/__pycache__/__init__*.pyc"),
    ]

    assert any(exists)


def test_no_compiles_pyc(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test installing from wheel with --compile on
    """
    del script.environ["PYTHONDONTWRITEBYTECODE"]
    script.pip_install_local(
        "--no-compile", "--no-binary=:all:", "INITools==0.2", "-f", data.pypi_packages
    )

    # There are many locations for the __init__.pyc file so attempt to find
    #   any of them
    exists = [
        os.path.exists(script.site_packages_path / "initools/__init__.pyc"),
        *script.site_packages_path.glob("initools/__pycache__/__init__*.pyc"),
    ]

    assert not any(exists)


def test_install_upgrade_editable_depending_on_other_editable(
    script: PipTestEnvironment,
) -> None:
    script.scratch_path.joinpath("pkga").mkdir()
    pkga_path = script.scratch_path / "pkga"
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              version='0.1')
    """))
    script.pip("install", "--no-build-isolation", "--editable", pkga_path)
    result = script.pip("list", "--format=freeze")
    assert "pkga==0.1" in result.stdout

    script.scratch_path.joinpath("pkgb").mkdir()
    pkgb_path = script.scratch_path / "pkgb"
    pkgb_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkgb',
              version='0.1',
              install_requires=['pkga'])
    """))
    script.pip(
        "install",
        "--no-build-isolation",
        "--upgrade",
        "--editable",
        pkgb_path,
        "--no-index",
    )
    result = script.pip("list", "--format=freeze")
    assert "pkgb==0.1" in result.stdout


def test_install_subprocess_output_handling(
    script: PipTestEnvironment, data: TestData
) -> None:
    args = [
        "install",
        "--no-build-isolation",
        "--no-cache",
        os.fspath(data.src.joinpath("chattymodule")),
    ]

    # Regular install should not show output from the chatty setup.py
    result = script.pip(*args)
    assert 0 == result.stdout.count("HELLO FROM CHATTYMODULE")
    script.pip("uninstall", "-y", "chattymodule")

    # With --verbose we should show the output.
    # Only count examples with sys.argv[1] == egg_info, because we call
    # setup.py multiple times, which should not count as duplicate output.
    result = script.pip(*(args + ["--verbose"]), expect_stderr=True)
    assert 1 == result.stderr.count(
        "HELLO FROM CHATTYMODULE prepare_metadata_for_build_wheel"
    )
    assert 1 == result.stderr.count("HELLO FROM CHATTYMODULE build_wheel")
    script.pip("uninstall", "-y", "chattymodule")

    # If the install fails, then we *should* show the output... but only once,
    # even if --verbose is given.
    result = script.pip(*(args + ["--config-setting=fail=1"]), expect_error=True)
    assert 1 == result.stderr.count("I DIE, I DIE")
    assert 1 == result.stderr.count("I DIE, I DIE in prepare_metadata_for_build_wheel")

    result = script.pip(
        *(args + ["--config-setting=fail=1", "--verbose"]), expect_error=True
    )
    assert 1 == result.stderr.count("I DIE, I DIE")
    assert 1 == result.stderr.count("I DIE, I DIE in prepare_metadata_for_build_wheel")


def test_install_log(script: PipTestEnvironment, data: TestData, tmpdir: Path) -> None:
    # test that verbose logs go to "--log" file
    f = tmpdir.joinpath("log.txt")
    result = script.pip(
        f"--log={f}",
        "install",
        "--no-build-isolation",
        data.src.joinpath("chattymodule"),
    )
    assert 0 == result.stdout.count("HELLO FROM CHATTYMODULE")
    with open(f) as fp:
        # one from prepare_metadata_for_build_wheel, one from build_wheel
        assert 2 == fp.read().count("HELLO FROM CHATTYMODULE")


def test_install_topological_sort(script: PipTestEnvironment, data: TestData) -> None:
    res = str(
        script.pip(
            "install",
            "--no-build-isolation",
            "TopoRequires4",
            "--no-index",
            "-f",
            data.packages,
        )
    )
    order1 = "TopoRequires, TopoRequires2, TopoRequires3, TopoRequires4"
    order2 = "TopoRequires, TopoRequires3, TopoRequires2, TopoRequires4"
    assert order1 in res or order2 in res, res


def test_install_builds_wheels(script: PipTestEnvironment, data: TestData) -> None:
    # We need to use a subprocess to get the right value on Windows.
    res = script.run(
        "python",
        "-c",
        (
            "from pip._internal.utils import appdirs; "
            'print(appdirs.user_cache_dir("pip"))'
        ),
    )
    wheels_cache = os.path.join(res.stdout.rstrip("\n"), "wheels")
    # NB This incidentally tests a local tree + tarball inputs
    # see test_install_editable_from_git_autobuild_wheel for editable
    # vcs coverage.
    to_install = data.packages.joinpath("requires_wheelbroken_upper")
    res = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "-f",
        data.find_links,
        to_install,
        expect_error=True,  # error building wheelbroken
    )
    wheels: list[str] = []
    for _, _, files in os.walk(wheels_cache):
        wheels.extend(f for f in files if f.endswith(".whl"))
    # Built wheel for upper
    assert "Building wheel for upper" in str(res), str(res)
    # Built wheel for wheelbroken, but failed
    assert "Building wheel for wheelb" in str(res), str(res)
    assert "Failed to build wheelbroken" in str(res), str(res)
    # Wheels are built for local directories, but not cached.
    assert "Building wheel for require" in str(res), str(res)
    # into the cache
    assert wheels != [], str(res)
    assert wheels == [
        f"upper-2.0-py{sys.version_info[0]}-none-any.whl",
    ]


def test_install_no_binary_builds_wheels(
    script: PipTestEnvironment, data: TestData
) -> None:
    to_install = data.packages.joinpath("requires_wheelbroken_upper")
    res = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "--no-binary=upper",
        "-f",
        data.find_links,
        to_install,
        expect_error=True,  # error building wheelbroken
    )
    # Wheels are built for all requirements
    assert "Building wheel for wheelb" in str(res), str(res)
    assert "Building wheel for require" in str(res), str(res)
    assert "Building wheel for upper" in str(res), str(res)
    # Wheelbroken failed to build
    assert "Failed to build wheelbroken" in str(res), str(res)


@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_install_no_binary_builds_pep_517_wheel(
    script: PipTestEnvironment, data: TestData, flag: str
) -> None:
    res = script.pip_install_local(
        "--no-binary=:all:", data.packages / "pep517_setup_and_pyproject", flag
    )
    expected = "Successfully installed pep517-setup-and-pyproject"
    # Must have installed the package
    assert expected in str(res), str(res)

    assert "Building wheel for pep517-setup" in str(res), str(res)


@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_install_no_binary_uses_local_backend(
    script: PipTestEnvironment, data: TestData, tmpdir: Path, flag: str
) -> None:
    to_install = data.packages.joinpath("pep517_wrapper_buildsys")
    script.environ["PIP_TEST_MARKER_FILE"] = marker = str(tmpdir / "marker")
    res = script.pip_install_local("--no-binary=:all:", to_install, flag)
    expected = "Successfully installed pep517-wrapper-buildsys"
    # Must have installed the package
    assert expected in str(res), str(res)

    assert os.path.isfile(marker), "Local PEP 517 backend not used"


@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_install_no_binary_uses_cached_wheels(
    script: PipTestEnvironment, data: TestData, flag: str
) -> None:
    # Seed the cache
    script.pip(
        "install", "--no-build-isolation", "--no-index", "-f", data.find_links, "upper"
    )
    script.pip("uninstall", "upper", "-y")
    res = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "--no-binary=:all:",
        "-f",
        data.find_links,
        "upper",
        flag,
        expect_stderr=True,
    )
    assert "Successfully installed upper-2.0" in str(res), str(res)
    # upper is built and not obtained from cache
    assert "Building wheel for upper" not in str(res), str(res)


def test_install_local_directory_ignores_cached_wheel(
    script: PipTestEnvironment, data: TestData
) -> None:
    """A cached wheel is not reused for a local directory (#14044)."""
    cache_dir = script.scratch_path / "cache"
    link_url = path_to_url(os.fspath(data.packages.joinpath("FSPkg")))
    cache = SimpleWheelCache(os.fspath(cache_dir))
    cache_path = cache.get_path_for_link(Link(link_url))
    os.makedirs(cache_path)
    stale_wheel = create_basic_wheel_for_package(script, "FSPkg", "9.9")
    shutil.copy(stale_wheel, os.path.join(cache_path, stale_wheel.name))

    result = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        "--no-deps",
        "--cache-dir",
        os.fspath(cache_dir),
        f"FSPkg @ {link_url}",
    )
    # Built from source (0.1.dev0), not served from the stale cache (9.9).
    result.did_create(script.site_packages / "fspkg-0.1.dev0.dist-info")
    result.did_not_create(script.site_packages / "fspkg-9.9.dist-info")


def test_install_editable_with_wrong_egg_name(
    script: PipTestEnvironment, resolver_variant: ResolverVariant
) -> None:
    script.scratch_path.joinpath("pkga").mkdir()
    pkga_path = script.scratch_path / "pkga"
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              version='0.1')
    """))
    result = script.pip(
        "install",
        "--no-build-isolation",
        "--editable",
        path_to_url(str(pkga_path)) + "#egg=pkgb",
        expect_error=(resolver_variant == "resolvelib"),
    )
    assert (
        "Generating metadata for package pkgb produced metadata "
        "for project name pkga. Fix your #egg=pkgb "
        "fragments."
    ) in result.stderr
    if resolver_variant == "resolvelib":
        assert "has inconsistent" in result.stdout, str(result)
    else:
        assert "Successfully installed pkga" in str(result), str(result)


def test_install_tar_xz(script: PipTestEnvironment, data: TestData) -> None:
    try:
        import lzma  # noqa
    except ImportError:
        pytest.skip("No lzma support")
    res = script.pip(
        "install", "--no-build-isolation", data.packages / "singlemodule-0.0.1.tar.xz"
    )
    assert "Successfully installed singlemodule-0.0.1" in res.stdout, res


def test_install_tar_lzma(script: PipTestEnvironment, data: TestData) -> None:
    try:
        import lzma  # noqa
    except ImportError:
        pytest.skip("No lzma support")
    res = script.pip(
        "install", "--no-build-isolation", data.packages / "singlemodule-0.0.1.tar.lzma"
    )
    assert "Successfully installed singlemodule-0.0.1" in res.stdout, res


def test_double_install(script: PipTestEnvironment) -> None:
    """
    Test double install passing with two same version requirements
    """
    result = script.pip("install", "pip", "pip")
    msg = "Double requirement given: pip (already in pip, name='pip')"
    assert msg not in result.stderr


def test_double_install_fail(
    script: PipTestEnvironment, data: TestData, resolver_variant: ResolverVariant
) -> None:
    """
    Test double install failing with two different version requirements
    """
    # TODO: remove with the legacy resolver
    result = script.pip_install_local(
        "six==1.*",
        "six==1.17.0",
        find_links=data.pypi_packages,
        # The new resolver is perfectly capable of handling this
        expect_error=(resolver_variant == "legacy"),
    )
    if resolver_variant == "legacy":
        msg = "Double requirement given: six==1.17.0 (already in pip==0.*, name='pip')"
        assert msg in result.stderr


def _get_expected_error_text() -> str:
    return ("Package 'pkga' requires a different Python: {} not in '<1.0'").format(
        ".".join(map(str, sys.version_info[:3]))
    )


def test_install_incompatible_python_requires(script: PipTestEnvironment) -> None:
    script.scratch_path.joinpath("pkga").mkdir()
    pkga_path = script.scratch_path / "pkga"
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              python_requires='<1.0',
              version='0.1')
    """))
    result = script.pip("install", "--no-build-isolation", pkga_path, expect_error=True)
    assert _get_expected_error_text() in result.stderr, str(result)


def test_install_incompatible_python_requires_editable(
    script: PipTestEnvironment,
) -> None:
    script.scratch_path.joinpath("pkga").mkdir()
    pkga_path = script.scratch_path / "pkga"
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              python_requires='<1.0',
              version='0.1')
    """))
    result = script.pip(
        "install", "--no-build-isolation", f"--editable={pkga_path}", expect_error=True
    )
    assert _get_expected_error_text() in result.stderr, str(result)


def test_install_incompatible_python_requires_wheel(script: PipTestEnvironment) -> None:
    script.scratch_path.joinpath("pkga").mkdir()
    pkga_path = script.scratch_path / "pkga"
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              python_requires='<1.0',
              version='0.1')
    """))
    script.run(
        "python",
        "setup.py",
        "bdist_wheel",
        "--universal",
        cwd=pkga_path,
    )
    result = script.pip(
        "install", "./pkga/dist/pkga-0.1-py2.py3-none-any.whl", expect_error=True
    )
    assert _get_expected_error_text() in result.stderr, str(result)


def test_install_compatible_python_requires(script: PipTestEnvironment) -> None:
    script.scratch_path.joinpath("pkga").mkdir()
    pkga_path = script.scratch_path / "pkga"
    pkga_path.joinpath("setup.py").write_text(textwrap.dedent("""
        from setuptools import setup
        setup(name='pkga',
              python_requires='>1.0',
              version='0.1')
    """))
    res = script.pip("install", "--no-build-isolation", pkga_path)
    assert "Successfully installed pkga-0.1" in res.stdout, res


@pytest.mark.network
def test_install_pep508_with_url(script: PipTestEnvironment) -> None:
    res = script.pip(
        "install",
        "--no-index",
        "packaging@https://files.pythonhosted.org/packages/2f/2b/"
        "c681de3e1dbcd469537aefb15186b800209aa1f299d933d23b48d85c9d56/"
        "packaging-15.3-py2.py3-none-any.whl#sha256="
        "ce1a869fe039fbf7e217df36c4653d1dbe657778b2d41709593a0003584405f4",
    )
    assert "Successfully installed packaging-15.3" in str(res), str(res)


@pytest.mark.network
def test_install_pep508_with_url_in_install_requires(
    script: PipTestEnvironment,
) -> None:
    pkga_path = create_test_package_with_setup(
        script,
        name="pkga",
        version="1.0",
        install_requires=[
            "packaging@https://files.pythonhosted.org/packages/2f/2b/"
            "c681de3e1dbcd469537aefb15186b800209aa1f299d933d23b48d85c9d56/"
            "packaging-15.3-py2.py3-none-any.whl#sha256="
            "ce1a869fe039fbf7e217df36c4653d1dbe657778b2d41709593a0003584405f4"
        ],
    )
    res = script.pip("install", pkga_path)
    assert "Successfully installed packaging-15.3" in str(res), str(res)


@pytest.mark.network
@pytest.mark.parametrize("index", [PyPI.simple_url, TestPyPI.simple_url])
def test_install_from_test_pypi_with_ext_url_dep_is_blocked(
    script: PipTestEnvironment, index: str
) -> None:
    res = script.pip(
        "install",
        "--no-build-isolation",
        "--index-url",
        index,
        "pep-508-url-deps",
        expect_error=True,
    )
    error_message = "Distributions from PyPI cannot declare direct URL dependencies."
    error_cause = (
        "pep-508-url-deps depends on sampleproject @ "
        "https://github.com/pypa/sampleproject/archive/master.zip"
    )
    assert res.returncode == 1
    assert error_message in res.stderr, str(res)
    assert error_cause in res.stderr, str(res)


@pytest.mark.xfail(
    reason="No longer possible to trigger the warning with either --prefix or --target"
)
def test_installing_scripts_outside_path_prints_warning(
    script: PipTestEnvironment,
) -> None:
    result = script.pip_install_local("--prefix", script.scratch_path, "script_wheel1")
    assert "Successfully installed script_wheel1" in result.stdout, str(result)
    assert "--no-warn-script-location" in result.stderr


def test_installing_scripts_outside_path_can_suppress_warning(
    script: PipTestEnvironment,
) -> None:
    result = script.pip_install_local(
        "--prefix", script.scratch_path, "--no-warn-script-location", "script_wheel1"
    )
    assert "Successfully installed script_wheel1" in result.stdout, str(result)
    assert "--no-warn-script-location" not in result.stderr


def test_installing_scripts_on_path_does_not_print_warning(
    script: PipTestEnvironment,
) -> None:
    result = script.pip_install_local("script_wheel1")
    assert "Successfully installed script_wheel1" in result.stdout, str(result)
    assert "--no-warn-script-location" not in result.stderr


def test_install_conflict_results_in_warning(
    script: PipTestEnvironment, data: TestData
) -> None:
    pkgA_path = create_test_package_with_setup(
        script,
        name="pkgA",
        version="1.0",
        install_requires=["pkgb == 1.0"],
    )
    pkgB_path = create_test_package_with_setup(
        script,
        name="pkgB",
        version="2.0",
    )

    # Install pkgA without its dependency
    result1 = script.pip(
        "install", "--no-build-isolation", "--no-index", pkgA_path, "--no-deps"
    )
    assert "Successfully installed pkgA-1.0" in result1.stdout, str(result1)

    # Then install an incorrect version of the dependency
    result2 = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        pkgB_path,
        allow_stderr_error=True,
    )
    assert "pkga 1.0 requires pkgb==1.0" in result2.stderr, str(result2)
    assert "Successfully installed pkgB-2.0" in result2.stdout, str(result2)


def test_install_conflict_warning_can_be_suppressed(
    script: PipTestEnvironment, data: TestData
) -> None:
    pkgA_path = create_test_package_with_setup(
        script,
        name="pkgA",
        version="1.0",
        install_requires=["pkgb == 1.0"],
    )
    pkgB_path = create_test_package_with_setup(
        script,
        name="pkgB",
        version="2.0",
    )

    # Install pkgA without its dependency
    result1 = script.pip(
        "install", "--no-build-isolation", "--no-index", pkgA_path, "--no-deps"
    )
    assert "Successfully installed pkgA-1.0" in result1.stdout, str(result1)

    # Then install an incorrect version of the dependency; suppressing warning
    result2 = script.pip(
        "install",
        "--no-build-isolation",
        "--no-index",
        pkgB_path,
        "--no-warn-conflicts",
    )
    assert "Successfully installed pkgB-2.0" in result2.stdout, str(result2)


def test_target_install_ignores_distutils_config_install_prefix(
    script: PipTestEnvironment,
) -> None:
    prefix = script.scratch_path / "prefix"
    distutils_config = Path.home().joinpath(
        "pydistutils.cfg" if sys.platform == "win32" else ".pydistutils.cfg",
    )
    distutils_config.write_text(textwrap.dedent(f"""
        [install]
        prefix={prefix}
        """))
    target = script.scratch_path / "target"
    result = script.pip_install_local("simplewheel", "-t", target)

    assert "Successfully installed simplewheel" in result.stdout

    relative_target = os.path.relpath(target, script.base_path)
    relative_script_base = os.path.relpath(prefix, script.base_path)
    result.did_create(relative_target)
    result.did_not_create(relative_script_base)


@pytest.mark.usefixtures("enable_user_site")
def test_user_config_accepted(script: PipTestEnvironment) -> None:
    # user set in the config file is parsed as 0/1 instead of True/False.
    # Check that this doesn't cause a problem.
    config_file = script.scratch_path / "pip.conf"
    script.environ["PIP_CONFIG_FILE"] = str(config_file)
    config_file.write_text("[install]\nuser = true")
    result = script.pip_install_local("simplewheel")

    assert "Successfully installed simplewheel" in result.stdout

    relative_user = os.path.relpath(script.user_site_path, script.base_path)
    result.did_create(join(relative_user, "simplewheel"))


@pytest.mark.parametrize(
    "install_args, expected_message",
    [
        ([], "Requirement already satisfied: pip"),
        (["--upgrade"], "Requirement already {}: pip in"),
    ],
)
@pytest.mark.parametrize("use_module", [True, False])
def test_install_pip_does_not_modify_pip_when_satisfied(
    script: PipTestEnvironment,
    install_args: list[str],
    expected_message: str,
    use_module: bool,
    resolver_variant: ResolverVariant,
) -> None:
    """
    Test it doesn't upgrade the pip if it already satisfies the requirement.
    """
    variation = "satisfied" if resolver_variant else "up-to-date"
    expected_message = expected_message.format(variation)
    result = script.pip_install_local("pip", *install_args, use_module=use_module)
    assert expected_message in result.stdout, str(result)


def test_ignore_yanked_file(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test ignore a "yanked" file.
    """
    result = script.pip(
        "install",
        "simple",
        "--no-build-isolation",
        "--index-url",
        data.index_url("yanked"),
    )
    # Make sure a "yanked" release is ignored
    assert "Successfully installed simple-2.0\n" in result.stdout, str(result)


def test_invalid_index_url_argument(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    """
    Test the behaviour of an invalid --index-url argument
    """

    result = script.pip(
        "install",
        "--index-url",
        "--user",
        shared_data.find_links3,
        "Dinner",
        expect_error=True,
    )

    assert (
        'WARNING: The index url "--user" seems invalid, please provide a scheme.'
    ) in result.stderr, str(result)


def test_valid_index_url_argument(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    """
    Test the behaviour of an valid --index-url argument
    """

    result = script.pip(
        "install",
        "--no-build-isolation",
        "--index-url",
        shared_data.find_links3,
        "Dinner",
    )

    assert "Successfully installed Dinner" in result.stdout, str(result)


def test_install_yanked_file_and_print_warning(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test install a "yanked" file and print a warning.

    Yanked files are always ignored, unless they are the only file that
    matches a version specifier that "pins" to an exact version (PEP 592).
    """
    result = script.pip(
        "install",
        "simple==3.0",
        "--no-build-isolation",
        "--index-url",
        data.index_url("yanked"),
        expect_stderr=True,
    )
    expected_warning = "Reason for being yanked: test reason message"
    assert expected_warning in result.stderr, str(result)
    # Make sure a "yanked" release is installed
    assert "Successfully installed simple-3.0\n" in result.stdout, str(result)


def test_yanked_version_missing_from_available_versions_error_message(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test yanked version is missing from available versions error message.

    Yanked files are always ignored, unless they are the only file that
    matches a version specifier that "pins" to an exact version (PEP 592).
    """
    result = script.pip(
        "install",
        "simple==0.1",
        "--index-url",
        data.index_url("yanked"),
        expect_error=True,
    )
    # the yanked version (3.0) is filtered out from the output:
    expected_warning = (
        "Could not find a version that satisfies the requirement simple==0.1 "
        "(from versions: 1.0, 2.0)"
    )
    assert expected_warning in result.stderr, str(result)
    # and mentioned in a separate warning:
    expected_warning = "Ignored the following yanked versions: 3.0"
    assert expected_warning in result.stderr, str(result)


def test_error_all_yanked_files_and_no_pin(
    script: PipTestEnvironment, data: TestData
) -> None:
    """
    Test raising an error if there are only "yanked" files available and no pin
    """
    result = script.pip(
        "install",
        "simple",
        "--index-url",
        data.index_url("yanked_all"),
        expect_error=True,
    )
    # Make sure an error is raised
    assert result.returncode == 1
    assert "ERROR: No matching distribution found for simple\n" in result.stderr, str(
        result
    )


@pytest.mark.parametrize(
    "install_args",
    [
        (),
        ("--trusted-host", "localhost"),
    ],
)
def test_install_sends_client_cert(
    install_args: tuple[str, ...],
    script: PipTestEnvironment,
    cert_factory: CertFactory,
    data: TestData,
) -> None:
    cert_path = cert_factory()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=cert_path)
    ctx.load_cert_chain(cert_path, cert_path)
    ctx.verify_mode = ssl.CERT_REQUIRED

    server = make_mock_server(ssl_context=ctx)
    server.mock.side_effect = [
        package_page(
            {
                "simple-3.0.tar.gz": "/files/simple-3.0.tar.gz",
            }
        ),
        file_response(data.packages / "simple-3.0.tar.gz"),
    ]

    url = f"https://{server.host}:{server.port}/simple"

    args = [
        "install",
        "--no-build-isolation",
        "-vvv",
        "--cert",
        cert_path,
        "--client-cert",
        cert_path,
    ]
    args.extend(["--index-url", url])
    args.extend(install_args)
    args.append("simple")

    with server_running(server):
        script.pip(*args)

    assert server.mock.call_count == 2
    for call_args in server.mock.call_args_list:
        # Legacy: replace call_args[0] with call_args.args
        # when pip drops support for python3.7
        environ, _ = call_args[0]
        assert "SSL_CLIENT_CERT" in environ
        assert environ["SSL_CLIENT_CERT"]


@pytest.mark.parametrize("flag", ["", "--use-feature=inprocess-build-deps"])
def test_install_sends_certs_for_pep518_deps(
    script: PipTestEnvironment,
    cert_factory: CertFactory,
    data: TestData,
    common_wheels: Path,
    flag: str,
) -> None:
    cert_path = cert_factory()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=cert_path)
    ctx.load_cert_chain(cert_path, cert_path)
    ctx.verify_mode = ssl.CERT_REQUIRED

    setuptools_pkg = next(common_wheels.glob("setuptools*")).name
    server = make_mock_server(ssl_context=ctx)
    server.mock.side_effect = [
        package_page({setuptools_pkg: f"/files/{setuptools_pkg}"}),
        file_response(common_wheels / setuptools_pkg),
    ]
    url = f"https://{server.host}:{server.port}/simple"

    args = ["install", str(data.packages / "pep517_setup_and_pyproject"), flag]
    args.extend(["--index-url", url])
    args.extend(["--cert", cert_path, "--client-cert", cert_path])

    with server_running(server):
        script.pip(*args)

    for call_args in server.mock.call_args_list:
        environ, _ = call_args.args
        assert environ.get("SSL_CLIENT_CERT", "")


def test_install_skip_work_dir_pkg(script: PipTestEnvironment, data: TestData) -> None:
    """
    Test that install of a package in working directory
    should pass on the second attempt after an install
    and an uninstall
    """

    # Create a test package, install it and then uninstall it
    pkg_path = create_test_package_with_setup(script, name="simple", version="1.0")
    script.pip_install_local("-e", ".", expect_stderr=True, cwd=pkg_path)

    script.pip("uninstall", "simple", "-y")

    # Running the install command again from the working directory
    # will install the package as it was uninstalled earlier
    result = script.pip_install_local(
        "simple",
        expect_stderr=True,
        cwd=pkg_path,
    )

    assert "Requirement already satisfied: simple" not in result.stdout
    assert "Successfully installed simple" in result.stdout


@pytest.mark.parametrize(
    "package_name", ["simple-package", "simple_package", "simple.package"]
)
def test_install_verify_package_name_normalization(
    script: PipTestEnvironment, package_name: str
) -> None:
    """
    Test that install of a package again using a name which
    normalizes to the original package name, is a no-op
    since the package is already installed
    """
    pkg_path = create_test_package_with_setup(
        script, name="simple-package", version="1.0"
    )
    result = script.pip(
        "install", "--no-build-isolation", "-e", ".", expect_stderr=True, cwd=pkg_path
    )
    assert "Successfully installed simple-package" in result.stdout

    result = script.pip("install", package_name)
    assert f"Requirement already satisfied: {package_name}" in result.stdout


def test_install_already_satisfied_with_egg_info(script: PipTestEnvironment) -> None:
    wheel = make_wheel("example", "1.0").save_to_dir(script.scratch_path)
    script.pip_install_local("--no-deps", wheel)

    egg_info = script.site_packages_path / "legacy-1.0.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text(
        "Metadata-Version: 1.1\nName: legacy\nVersion: 1.0\n", encoding="utf-8"
    )

    result = script.pip_install_local("--no-deps", "example")

    assert "Requirement already satisfied: example" in result.stdout
    assert "Successfully installed" not in result.stdout


def test_install_summary_ignores_unrelated_version(script: PipTestEnvironment) -> None:
    egg_info = script.site_packages_path / "legacy.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text(
        "Metadata-Version: 1.1\nName: legacy\nVersion: invalid\n", encoding="utf-8"
    )
    make_wheel("summary_demo", "1.0").save_to_dir(script.scratch_path)

    result = script.pip_install_local(
        "--no-deps", "Summary.Demo", find_links=script.scratch_path
    )

    assert "Successfully installed Summary.Demo-1.0\n" in result.stdout


def test_install_logs_pip_version_in_debug(
    script: PipTestEnvironment, shared_data: TestData
) -> None:
    fake_package = shared_data.packages / "simple-2.0.tar.gz"
    result = script.pip("install", "--no-build-isolation", "-v", fake_package)
    pattern = "Using pip .* from .*"
    assert_re_match(pattern, result.stdout)


def install_find_links(
    script: PipTestEnvironment,
    data: TestData,
    args: Iterable[str],
    *,
    dry_run: bool,
    target_dir: Path | None,
) -> TestPipResult:
    return script.pip(
        "install",
        *(
            (
                "--target",
                str(target_dir),
            )
            if target_dir is not None
            else ()
        ),
        *(("--dry-run",) if dry_run else ()),
        "--no-build-isolation",
        "--no-index",
        "--find-links",
        data.find_links,
        *args,
    )


@pytest.mark.parametrize(
    "with_target_dir",
    [True, False],
)
def test_install_dry_run_nothing_installed(
    script: PipTestEnvironment,
    data: TestData,
    tmpdir: Path,
    with_target_dir: bool,
) -> None:
    """Test that pip install --dry-run logs what it would install, but doesn't actually
    install anything."""
    if with_target_dir:
        install_dir = tmpdir / "fake-install"
        install_dir.mkdir()
    else:
        install_dir = None

    result = install_find_links(
        script, data, ["simple"], dry_run=True, target_dir=install_dir
    )
    assert "Would install simple-3.0" in result.stdout
    assert "Successfully installed" not in result.stdout

    script.assert_not_installed("simple")
    if with_target_dir:
        assert not os.listdir(install_dir)

    # Ensure that the same install command would normally have worked if not for
    # --dry-run.
    install_find_links(script, data, ["simple"], dry_run=False, target_dir=install_dir)
    if with_target_dir:
        assert os.listdir(install_dir)
    else:
        script.assert_installed(simple="3.0")


@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="3.11 required to find distributions via importlib metadata",
)
def test_install_existing_memory_distribution(script: PipTestEnvironment) -> None:
    sitecustomize_text = textwrap.dedent("""
        import sys
        from importlib.metadata import Distribution, DistributionFinder


        EXAMPLE_METADATA = '''Metadata-Version: 2.1
        Name: example
        Version: 1.0.0

        '''

        class ExampleDistribution(Distribution):
            def locate_file(self, path):
                return path

            def read_text(self, filename):
                if filename == 'METADATA':
                    return EXAMPLE_METADATA


        class CustomFinder(DistributionFinder):
            def find_distributions(self, context=None):
                return [ExampleDistribution()]


        sys.meta_path.append(CustomFinder())
        """)
    with open(script.site_packages_path / "sitecustomize.py", "w") as sitecustomize:
        sitecustomize.write(sitecustomize_text)

    result = script.pip("install", "example")

    assert "Requirement already satisfied: example in <memory>" in result.stdout


def test_install_pip_prints_req_chain_local(script: PipTestEnvironment) -> None:
    """
    Test installing a local package with a dependency and check that the
    dependency chain is reported.
    """

    req_path = script.scratch_path.joinpath("requirements.txt")
    req_path.write_text("base==0.1.0")

    create_basic_wheel_for_package(
        script,
        "base",
        "0.1.0",
        depends=["dep"],
    )
    dep_path = create_basic_wheel_for_package(
        script,
        "dep",
        "0.1.0",
    )

    result = script.pip(
        "install",
        "--no-cache-dir",
        "--no-index",
        "--find-links",
        script.scratch_path,
        "-r",
        req_path,
    )
    assert_re_match(
        rf"Processing .*{re.escape(os.path.basename(dep_path))} "
        rf"\(from base==0.1.0->-r {re.escape(str(req_path))} \(line 1\)\)",
        result.stdout,
    )


def test_install_dist_restriction_without_target(script: PipTestEnvironment) -> None:
    result = script.pip(
        "install", "--python-version=3.1", "--only-binary=:all:", expect_error=True
    )
    assert (
        "Can not use any platform or abi specific options unless installing "
        "via '--target'" in result.stderr
    ), str(result)


def test_install_dist_restriction_dry_run_doesnt_require_target(
    script: PipTestEnvironment,
) -> None:
    create_basic_wheel_for_package(
        script,
        "base",
        "0.1.0",
    )

    result = script.pip(
        "install",
        "--python-version=3.1",
        "--only-binary=:all:",
        "--dry-run",
        "--no-cache-dir",
        "--no-index",
        "--find-links",
        script.scratch_path,
        "base",
    )

    assert not result.stderr, str(result)


@pytest.mark.network
def test_install_pip_prints_req_chain_pypi(script: PipTestEnvironment) -> None:
    """
    Test installing a package with a dependency from PyPI and check that the
    dependency chain is reported.
    """
    req_path = script.scratch_path.joinpath("requirements.txt")
    req_path.write_text("Paste[openid]==1.7.5.1")

    result = script.pip(
        "install",
        "-r",
        req_path,
    )

    assert (
        f"Collecting python-openid "
        f"(from Paste[openid]==1.7.5.1->-r {req_path} (line 1))" in result.stdout
    )


@pytest.mark.parametrize("common_prefix", ["", "linktest-1.0/"])
def test_install_sdist_links(
    script: PipTestEnvironment, data: TestData, common_prefix: str
) -> None:
    """
    Test installing an sdist with hard and symbolic links.
    """

    # Build an unpack an sdist that contains data files:
    # - root.dat
    # - sub/inner.dat
    # and links (symbolic and hard) to both of those, both in the top-level
    # and 'sub/' directories. That's 8 links total.

    # We build the sdist from in-memory data, since the filesystem
    # might not support both kinds of links.

    sdist_path = script.scratch_path.joinpath("linktest-1.0.tar.gz")

    def add_file(tar: tarfile.TarFile, name: str, content: str) -> None:
        info = tarfile.TarInfo(common_prefix + name)
        content_bytes = content.encode("utf-8")
        info.size = len(content_bytes)
        tar.addfile(info, io.BytesIO(content_bytes))

    def add_link(tar: tarfile.TarFile, name: str, linktype: str, target: str) -> None:
        info = tarfile.TarInfo(common_prefix + name)
        info.type = {"sym": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE}[linktype]
        info.linkname = target
        tar.addfile(info)

    with tarfile.open(sdist_path, "w:gz") as sdist_tar:
        add_file(
            sdist_tar,
            "PKG-INFO",
            textwrap.dedent("""
                    Metadata-Version: 2.1
                    Name: linktest
                    Version: 1.0
                """),
        )

        add_file(sdist_tar, "src/linktest/__init__.py", "")
        add_file(sdist_tar, "src/linktest/root.dat", "Data")
        add_file(sdist_tar, "src/linktest/sub/__init__.py", "")
        add_file(sdist_tar, "src/linktest/sub/inner.dat", "Data")
        linknames = []

        # Windows requires native path separators in symlink targets.
        # (see https://github.com/python/cpython/issues/57911)
        # (This is not needed for hardlinks, nor for the workaround tarfile
        # uses if symlinking is disabled.)
        SEP = os.path.sep

        pkg_root = f"{common_prefix}src/linktest"
        for prefix, target_tag, linktype, target in [
            ("", "root", "sym", "root.dat"),
            ("", "root", "hard", f"{pkg_root}/root.dat"),
            ("", "inner", "sym", f"sub{SEP}inner.dat"),
            ("", "inner", "hard", f"{pkg_root}/sub/inner.dat"),
            ("sub/", "root", "sym", f"..{SEP}root.dat"),
            ("sub/", "root", "hard", f"{pkg_root}/root.dat"),
            ("sub/", "inner", "sym", "inner.dat"),
            ("sub/", "inner", "hard", f"{pkg_root}/sub/inner.dat"),
        ]:
            name = f"{prefix}link.{target_tag}.{linktype}.dat"
            add_link(sdist_tar, "src/linktest/" + name, linktype, target)
            linknames.append(name)

        add_file(
            sdist_tar,
            "pyproject.toml",
            textwrap.dedent("""
                    [build-system]
                    requires = ["setuptools"]
                    build-backend = "setuptools.build_meta"
                    [project]
                    name = "linktest"
                    version = "1.0"
                    [tool.setuptools]
                    include-package-data = true
                    [tool.setuptools.packages.find]
                    where = ["src"]
                    [tool.setuptools.package-data]
                    "*" = ["*.dat"]
                """),
        )

        add_file(
            sdist_tar,
            "src/linktest/__main__.py",
            textwrap.dedent(f"""
                    from pathlib import Path
                    linknames = {linknames!r}

                    # we could use importlib.resources here once
                    # it has stable convenient API across supported versions
                    res_path = Path(__file__).parent

                    for name in linknames:
                        data_text = res_path.joinpath(name).read_text()
                        assert data_text == "Data"
                    print(str(len(linknames)) + ' files checked')
                """),
        )

    # Show sdist content, for debugging the test
    result = script.run("python", "-m", "tarfile", "-vl", str(sdist_path))
    print(result)

    # Install the package
    result = script.pip_install_local(sdist_path)
    print(result)

    # Show installed content, for debugging the test
    result = script.pip("show", "-f", "linktest")
    print(result)

    # Run the internal test
    result = script.run("python", "-m", "linktest")
    assert result.stdout.strip() == "8 files checked"


@pytest.mark.parametrize("old_version", ["1.0", "2.0"])
@pytest.mark.parametrize("stage", ["metadata", "scripts", "uninstall"])
def test_blocked_upgrade_restores_original_distribution(
    script: PipTestEnvironment, old_version: str, stage: str
) -> None:
    """Restore the old installation without leaving files from its replacement."""
    original = make_wheel(
        "recoveryprobe",
        old_version,
        extra_files={"recoveryprobe/__init__.py": "value = 'before'\n"},
        entry_points={"console_scripts": ["original = recoveryprobe:main"]},
    ).save_to_dir(script.scratch_path)
    script.pip("install", "--no-index", "--no-compile", original)

    replacement = make_wheel(
        "recoveryprobe",
        "2.0",
        extra_files={
            "recoveryprobe/__init__.py": "value = 'after'\n",
            "replacement_only.py": "value = 42\n",
            "recoveryprobe-2.0.dist-info/licenses/LICENSE": "Example license\n",
        },
        entry_points={"console_scripts": ["replacement = recoveryprobe:main"]},
    ).save_to_dir(script.scratch_path)
    runner = Path(__file__).parents[1] / "lib" / "install_with_interrupted_upgrade.py"

    result = script.run(
        "python",
        str(runner),
        str(replacement),
        stage,
        expect_error=True,
    )

    installed = script.site_packages_path
    assert result.returncode == ERROR
    assert (installed / "recoveryprobe/__init__.py").read_text() == "value = 'before'\n"
    assert {path.name for path in installed.glob("recoveryprobe-*.dist-info")} == {
        f"recoveryprobe-{old_version}.dist-info"
    }
    assert not (installed / "replacement_only.py").exists()
    script_suffix = ".exe" if sys.platform == "win32" else ""
    assert (script.bin_path / f"original{script_suffix}").exists()
    assert not (script.bin_path / f"replacement{script_suffix}").exists()

    script.pip("uninstall", "-y", "recoveryprobe")
    assert not (installed / "recoveryprobe").exists()
    assert not list(installed.glob("recoveryprobe-*.dist-info"))


@pytest.mark.parametrize("quiet", [False, True])
def test_blocked_upgrade_reports_retained_backups(
    script: PipTestEnvironment, quiet: bool
) -> None:
    original = make_wheel(
        "recoveryprobe",
        "1.0",
        extra_files={"recoveryprobe/__init__.py": "value = 'before'\n"},
    ).save_to_dir(script.scratch_path)
    script.pip("install", "--no-index", "--no-compile", original)
    replacement = make_wheel("recoveryprobe", "2.0").save_to_dir(script.scratch_path)
    runner = Path(__file__).parents[1] / "lib" / "install_with_interrupted_upgrade.py"

    result = script.run(
        "python",
        str(runner),
        str(replacement),
        "rollback",
        *(["-q"] if quiet else []),
        expect_error=True,
    )

    installed = script.site_packages_path
    metadata = next(installed.glob("~*.dist-info"))
    package = next(path for path in installed.glob("~*") if path != metadata)
    assert (package / "__init__.py").read_text() == "value = 'before'\n"
    assert "Version: 1.0" in (metadata / "METADATA").read_text()
    assert result.returncode == ERROR
    assert "Blocked import of 'wave'" in result.stderr

    for name, backup in [
        ("recoveryprobe", package),
        ("recoveryprobe-1.0.dist-info", metadata),
    ]:
        assert not (installed / name).exists()
        assert repr(normalize_path(str(installed / name)) + os.sep) in result.stderr
        assert repr(os.path.realpath(backup)) in result.stderr
    assert result.stderr.count("Could not restore ") == 2


@pytest.mark.parametrize("upgrade", [False, True])
def test_blocked_target_move_reports_failure(
    script: PipTestEnvironment, upgrade: bool
) -> None:
    target = script.scratch_path / "target"
    target.mkdir()
    (target / "unrelated.txt").write_text("keep me\n")
    if upgrade:
        original = make_wheel(
            "recoveryprobe",
            "1.0",
            extra_files={"recoveryprobe/__init__.py": "value = 'before'\n"},
        ).save_to_dir(script.scratch_path)
        script.pip(
            "install", "--no-index", "--no-compile", "--target", target, original
        )

    replacement = make_wheel(
        "recoveryprobe",
        "2.0",
        extra_files={"recoveryprobe/__init__.py": "value = 'after'\n"},
    ).save_to_dir(script.scratch_path)
    runner = Path(__file__).parents[1] / "lib" / "install_with_interrupted_upgrade.py"

    result = script.run(
        "python",
        str(runner),
        str(replacement),
        "target",
        str(target),
        expect_error=True,
    )

    assert result.returncode == ERROR
    assert "Blocked import of 'wave'" in result.stderr
    assert (target / "unrelated.txt").read_text() == "keep me\n"
