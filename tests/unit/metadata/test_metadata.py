import logging
import os
from pathlib import Path
from typing import cast
from unittest import mock

import pytest

from pip._vendor.packaging.utils import NormalizedName, canonicalize_name

import pip._internal.metadata.base as metadata_base
from pip._internal.metadata import (
    BaseDistribution,
    get_directory_distribution,
    get_environment,
    get_wheel_distribution,
)
from pip._internal.metadata.base import FilesystemWheel
from pip._internal.models.direct_url import DIRECT_URL_METADATA_NAME

from tests.lib.wheel import make_wheel


@mock.patch.object(BaseDistribution, "read_text", side_effect=FileNotFoundError)
def test_dist_get_direct_url_no_metadata(mock_read_text: mock.Mock) -> None:
    class FakeDistribution(BaseDistribution):
        pass

    dist = FakeDistribution()  # type: ignore
    assert dist.direct_url is None
    mock_read_text.assert_called_once_with(DIRECT_URL_METADATA_NAME)


@mock.patch.object(BaseDistribution, "read_text", return_value="{}")
def test_dist_get_direct_url_invalid_json(
    mock_read_text: mock.Mock, caplog: pytest.LogCaptureFixture
) -> None:
    class FakeDistribution(BaseDistribution):
        canonical_name = cast(NormalizedName, "whatever")  # Needed for error logging.

    dist = FakeDistribution()  # type: ignore
    with caplog.at_level(logging.WARNING):
        assert dist.direct_url is None

    mock_read_text.assert_called_once_with(DIRECT_URL_METADATA_NAME)
    assert (
        caplog.records[-1]
        .getMessage()
        .startswith(
            "Error parsing direct_url.json for whatever:",
        )
    )


def test_metadata_reads_egg_info_requires_txt(tmp_path: Path) -> None:
    """Check Requires-Dist is obtained from requires.txt if absent in PKG-INFO."""
    egg_info_path = tmp_path / "whatever.egg-info"
    egg_info_path.mkdir()
    dist = get_directory_distribution(str(egg_info_path))
    assert dist.installed_with_setuptools_egg_info
    pkg_info_path = egg_info_path / "PKG-INFO"
    pkg_info_path.write_text("Name: whatever\n")
    egg_info_path.joinpath("requires.txt").write_text("pkga\npkgb\n")
    assert dist.metadata.get_all("Requires-Dist") == ["pkga", "pkgb"]


def test_metadata_pkg_info_requires_priority(tmp_path: Path) -> None:
    """Check Requires-Dist in PKG-INFO has priority over requires.txt."""
    egg_info_path = tmp_path / "whatever.egg-info"
    egg_info_path.mkdir()
    dist = get_directory_distribution(str(egg_info_path))
    assert dist.installed_with_setuptools_egg_info
    pkg_info_path = egg_info_path / "PKG-INFO"
    pkg_info_path.write_text(
        "Name: whatever\nRequires-Dist: pkgc\nRequires-Dist: pkgd\n"
    )
    egg_info_path.joinpath("requires.txt").write_text("pkga\npkgb\n")
    assert dist.metadata.get_all("Requires-Dist") == ["pkgc", "pkgd"]


@mock.patch.object(
    BaseDistribution,
    "read_text",
    return_value='{"url": "https://e.c/p.tgz", "archive_info": {}}',
)
def test_dist_get_direct_url_valid_metadata(mock_read_text: mock.Mock) -> None:
    class FakeDistribution(BaseDistribution):
        pass

    dist = FakeDistribution()  # type: ignore
    direct_url = dist.direct_url
    assert direct_url is not None
    mock_read_text.assert_called_once_with(DIRECT_URL_METADATA_NAME)
    assert direct_url.url == "https://e.c/p.tgz"
    assert direct_url.archive_info


def test_metadata_dict(tmp_path: Path) -> None:
    """Basic test of BaseDistribution metadata_dict.

    More tests are available in the original pkg_metadata project where this
    function comes from, and which we may vendor in the future.
    """
    wheel_path = make_wheel(name="pkga", version="1.0.1").save_to_dir(tmp_path)
    wheel = FilesystemWheel(wheel_path)
    dist = get_wheel_distribution(wheel, canonicalize_name("pkga"))
    metadata_dict = dist.metadata_dict
    assert metadata_dict["name"] == "pkga"
    assert metadata_dict["version"] == "1.0.1"


def test_no_dist_found_in_wheel(tmp_path: Path) -> None:
    location = os.fspath(tmp_path.joinpath("pkg-1-py3-none-any.whl"))
    make_wheel(name="pkg", version="1").save_to(location)
    assert get_environment([location]).get_distribution("pkg") is None


def test_dist_found_in_directory_named_whl(tmp_path: Path) -> None:
    dir_path = tmp_path.joinpath("pkg-1-py3-none-any.whl")
    info_path = dir_path.joinpath("pkg-1.dist-info")
    info_path.mkdir(parents=True)
    info_path.joinpath("METADATA").write_text("Name: pkg")
    location = os.fspath(dir_path)
    dist = get_environment([location]).get_distribution("pkg")
    assert dist is not None
    assert dist.location is not None
    assert Path(dist.location) == Path(location)


def test_dist_found_in_zip(tmp_path: Path) -> None:
    location = os.fspath(tmp_path.joinpath("pkg.zip"))
    make_wheel(name="pkg", version="1").save_to(location)
    dist = get_environment([location]).get_distribution("pkg")
    assert dist is not None
    assert dist.location is not None
    assert Path(dist.location) == Path(location)


@pytest.mark.parametrize("trailing_slash", [False, True])
def test_trailing_slash_directory_metadata(
    tmp_path: Path, trailing_slash: bool
) -> None:
    # Tests issue fixed by https://github.com/pypa/pip/pull/2530
    egg_info = tmp_path / "foo.egg-info"
    egg_info.mkdir()
    (egg_info / "PKG-INFO").write_text("Metadata-Version: 1.0\nName: foo\n")
    path = str(egg_info) + (os.sep if trailing_slash else "")
    dist = get_directory_distribution(path)
    assert dist.raw_name == dist.canonical_name == "foo"
    assert dist.location == str(tmp_path)


def test_iter_all_distributions_warns_on_incomplete_removal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    valid_info = tmp_path / "valid-1.0.dist-info"
    valid_info.mkdir()
    valid_info.joinpath("METADATA").write_text("Metadata-Version: 1.0\nName: valid\n")

    leftover_info = tmp_path / "~eftover-1.0.dist-info"
    leftover_info.mkdir()
    leftover_info.joinpath("METADATA").write_text(
        "Metadata-Version: 1.0\nName: leftover\n"
    )

    env = get_environment([os.fspath(tmp_path)])
    with caplog.at_level(logging.WARNING):
        dists = list(env.iter_all_distributions())

    assert [dist.canonical_name for dist in dists] == ["valid"]
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert message.startswith(
        "Ignoring incompletely removed distribution ~eftover-1.0.dist-info ("
    )
    assert "previous incomplete installation, and can be deleted" in message


def _make_installed_dist(location: Path, name: str = "pkg") -> BaseDistribution:
    info = location / f"{name}-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
    )
    dist = get_environment([os.fspath(location)]).get_distribution(name)
    assert dist is not None
    return dist


def test_in_usersite_respects_directory_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_dir = tmp_path / "site-packages"
    nested_dir = user_dir / "nested"
    sibling_dir = tmp_path / "site-packages-other"

    dist_in_root = _make_installed_dist(user_dir)
    dist_in_nested = _make_installed_dist(nested_dir)
    dist_in_sibling = _make_installed_dist(sibling_dir)

    monkeypatch.setattr(metadata_base, "user_site", os.fspath(user_dir))

    assert dist_in_root.in_usersite is True
    assert dist_in_nested.in_usersite is True
    assert dist_in_sibling.in_usersite is False


def test_in_site_packages_respects_directory_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site_dir = tmp_path / "site-packages"
    nested_dir = site_dir / "nested"
    sibling_dir = tmp_path / "site-packages-other"

    dist_in_root = _make_installed_dist(site_dir)
    dist_in_nested = _make_installed_dist(nested_dir)
    dist_in_sibling = _make_installed_dist(sibling_dir)

    monkeypatch.setattr(metadata_base, "site_packages", os.fspath(site_dir))

    assert dist_in_root.in_site_packages is True
    assert dist_in_nested.in_site_packages is True
    assert dist_in_sibling.in_site_packages is False
