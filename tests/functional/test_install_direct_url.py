from pathlib import Path

import pytest

from tests.lib import (
    PipTestEnvironment,
    TestData,
    create_basic_wheel_for_package,
    create_test_package,
)
from tests.lib.server import MockServer, file_response


def test_install_find_links_no_direct_url(script: PipTestEnvironment) -> None:
    result = script.pip_install_local("simple")
    assert not result.get_created_direct_url("simple")


def test_install_vcs_non_editable_direct_url(script: PipTestEnvironment) -> None:
    pkg_path = create_test_package(script.scratch_path, name="testpkg")
    url = pkg_path.as_uri()
    args = ["install", "--no-build-isolation", f"git+{url}#egg=testpkg"]
    result = script.pip(*args)
    direct_url = result.get_created_direct_url("testpkg")
    assert direct_url
    assert direct_url.url == url
    assert direct_url.vcs_info
    assert direct_url.vcs_info.vcs == "git"


def test_install_archive_direct_url(script: PipTestEnvironment, data: TestData) -> None:
    req = "simple @ " + data.packages.joinpath("simple-2.0.tar.gz").as_uri()
    assert req.startswith("simple @ file://")
    result = script.pip("install", "--no-build-isolation", req)
    assert result.get_created_direct_url("simple")


@pytest.mark.network
def test_install_vcs_constraint_direct_url(script: PipTestEnvironment) -> None:
    constraints_file = script.scratch_path / "constraints.txt"
    constraints_file.write_text(
        "git+https://github.com/pypa/pip-test-package"
        "@5547fa909e83df8bd743d3978d6667497983a4b7"
        "#egg=pip-test-package"
    )
    result = script.pip("install", "pip-test-package", "-c", constraints_file)
    assert result.get_created_direct_url("pip_test_package")


def test_install_vcs_constraint_direct_file_url(script: PipTestEnvironment) -> None:
    pkg_path = create_test_package(script.scratch_path, name="testpkg")
    url = pkg_path.as_uri()
    constraints_file = script.scratch_path / "constraints.txt"
    constraints_file.write_text(f"git+{url}#egg=testpkg")
    result = script.pip(
        "install", "--no-build-isolation", "testpkg", "-c", constraints_file
    )
    assert result.get_created_direct_url("testpkg")


def test_install_direct_url_redacts_credentials(
    script: PipTestEnvironment, mock_server: MockServer
) -> None:
    parent_wheel = create_basic_wheel_for_package(
        script, "parent", "1.0", depends=["child"]
    )
    child_wheel = create_basic_wheel_for_package(script, "child", "1.0")
    mock_server.set_responses([file_response(parent_wheel)])
    mock_server.start()
    try:
        url = (
            f"http://user:secret@{mock_server.host}:{mock_server.port}/"
            f"{parent_wheel.name}"
        )
        result = script.pip(
            "install",
            "--dry-run",
            "--ignore-installed",
            "--no-index",
            "--find-links",
            child_wheel.parent,
            f"parent @ {url}",
        )
    finally:
        mock_server.stop()
    assert "Processing" in result.stdout
    assert f"user:****@{mock_server.host}:{mock_server.port}" in result.stdout
    for output in (result.stdout, result.stderr):
        assert "secret" not in output


def test_install_direct_url_redacts_credentials_in_error(
    script: PipTestEnvironment, mock_server: MockServer, tmp_path: Path
) -> None:
    bad_wheel = create_basic_wheel_for_package(
        script,
        "bad",
        "1.0",
        extra_files={"bad-1.0.data/unknown/evil.txt": "x"},
    )
    mock_server.set_responses([file_response(bad_wheel)])
    mock_server.start()
    try:
        base_url = f"http://user:secret@{mock_server.host}:{mock_server.port}"
        url = f"{base_url}/{bad_wheel.name}"
        result = script.pip(
            "install",
            "--no-deps",
            "--target",
            tmp_path / "target",
            f"bad @ {url}",
            expect_error=True,
        )
    finally:
        mock_server.stop()
    assert (
        f"For req: bad @ http://user:****@{mock_server.host}:{mock_server.port}"
        in result.stderr
    )
    for output in (result.stdout, result.stderr):
        assert "secret" not in output


def test_install_remote_requirements_file_redacts_credentials(
    script: PipTestEnvironment, mock_server: MockServer
) -> None:
    child_wheel = create_basic_wheel_for_package(script, "child", "1.0")
    requirements = script.scratch_path / "reqs.txt"
    requirements.write_text("child==1.0\n", encoding="utf-8")
    mock_server.set_responses([file_response(requirements)])
    mock_server.start()
    try:
        host_port = f"{mock_server.host}:{mock_server.port}"
        req_file_url = f"http://user:secret@{host_port}/reqs.txt"
        result = script.pip(
            "install",
            "--dry-run",
            "--ignore-installed",
            "--no-index",
            "--find-links",
            child_wheel.parent,
            "-r",
            req_file_url,
        )
    finally:
        mock_server.stop()
    assert f"(from -r http://user:****@{host_port}/reqs.txt (line 1))" in result.stdout
    for output in (result.stdout, result.stderr):
        assert "secret" not in output
