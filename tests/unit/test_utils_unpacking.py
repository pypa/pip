from __future__ import annotations

import io
import os
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from _pytest.monkeypatch import MonkeyPatch

from pip._internal.exceptions import InstallationError
from pip._internal.utils.unpacking import (
    _check_link_within_location,
    _get_default_mode_plus_executable,
    is_within_directory,
    unpack_file,
    untar_file,
    unzip_file,
)

from tests.lib import TestData

requires_data_filter = pytest.mark.skipif(
    not hasattr(tarfile, "data_filter"),
    reason="requires tarfile.data_filter (PEP 706)",
)


class TestUnpackArchives:
    """
    test_tar.tgz/test_tar.zip have content as follows engineered to confirm 3
    things:
     1) confirm that reg files, dirs, and symlinks get unpacked
     2) permissions are not preserved (and go by the 022 umask)
     3) reg files with *any* execute perms, get chmod +x

       file.txt         600 regular file
       symlink.txt      777 symlink to file.txt
       script_owner.sh  700 script where owner can execute
       script_group.sh  610 script where group can execute
       script_world.sh  601 script where world can execute
       dir              744 directory
       dir/dirfile      622 regular file
     4) the file contents are extracted correctly (though the content of
        each file isn't currently unique)

    """

    def setup_method(self) -> None:
        self.tempdir = tempfile.mkdtemp()
        self.old_mask = os.umask(0o022)
        self.symlink_expected_mode = None
        self.default_file_mode = self._probe_created_file_mode()
        self.default_dir_mode = self._probe_created_dir_mode()
        self.executable_mode = _get_default_mode_plus_executable()

    def teardown_method(self) -> None:
        os.umask(self.old_mask)
        shutil.rmtree(self.tempdir, ignore_errors=True)

    def mode(self, path: str) -> int:
        return stat.S_IMODE(os.stat(path).st_mode)

    def _probe_created_file_mode(self) -> int:
        path = os.path.join(self.tempdir, "probe_file_mode")
        with open(path, "wb"):
            pass
        mode = self.mode(path)
        os.remove(path)
        return mode

    def _probe_created_dir_mode(self) -> int:
        path = os.path.join(self.tempdir, "probe_dir_mode")
        os.mkdir(path)
        mode = self.mode(path)
        os.rmdir(path)
        return mode

    def confirm_files(self) -> None:
        # expectations based on the unpack logic that writes non-executable
        # files/dirs with local defaults and sets executables to chmod +x.
        # Some environments (e.g. with default ACLs) can alter the effective
        # default mode even with a fixed umask, so probe defaults in tempdir.
        for fname, expected_mode, test, expected_contents in [
            ("file.txt", self.default_file_mode, os.path.isfile, b"file\n"),
            # We don't test the "symlink.txt" contents for now.
            ("symlink.txt", self.default_file_mode, os.path.isfile, None),
            ("script_owner.sh", self.executable_mode, os.path.isfile, b"file\n"),
            ("script_group.sh", self.executable_mode, os.path.isfile, b"file\n"),
            ("script_world.sh", self.executable_mode, os.path.isfile, b"file\n"),
            ("dir", self.default_dir_mode, os.path.isdir, None),
            (
                os.path.join("dir", "dirfile"),
                self.default_file_mode,
                os.path.isfile,
                b"",
            ),
        ]:
            path = os.path.join(self.tempdir, fname)
            if path.endswith("symlink.txt") and sys.platform == "win32":
                # no symlinks created on windows
                continue
            assert test(path), path
            if expected_contents is not None:
                with open(path, mode="rb") as f:
                    contents = f.read()
                assert contents == expected_contents, f"fname: {fname}"
            if sys.platform == "win32":
                # the permissions tests below don't apply in windows
                # because os.chmod() ignores the execute bit
                continue
            mode = self.mode(path)
            assert (
                mode == expected_mode
            ), f"mode: {mode}, expected mode: {expected_mode}"

    def make_zip_file(self, filename: str, file_list: list[str]) -> str:
        """
        Create a zip file for test case
        """
        test_zip = os.path.join(self.tempdir, filename)
        with zipfile.ZipFile(test_zip, "w") as myzip:
            for item in file_list:
                myzip.writestr(item, "file content")
        return test_zip

    def make_tar_file(self, filename: str, file_list: list[str]) -> str:
        """
        Create a tar file for test case
        """
        test_tar = os.path.join(self.tempdir, filename)
        with tarfile.open(test_tar, "w") as mytar:
            for item in file_list:
                file_tarinfo = tarfile.TarInfo(item)
                mytar.addfile(file_tarinfo, io.BytesIO(b"file content"))
        return test_tar

    @pytest.mark.skipif(
        sys.platform == "win32", reason="os.chmod() ignores execute bit on Windows"
    )
    def test_confirm_files_mode_preconditions(self) -> None:
        assert self.executable_mode == 0o755
        assert not (self.default_file_mode & 0o111), (
            f"default_file_mode {self.default_file_mode:#o} has execute bits set; "
            "the permission tests in confirm_files() would be meaningless"
        )

    def test_unpack_tgz(self, data: TestData) -> None:
        """
        Test unpacking a *.tgz, and setting execute permissions
        """
        test_file = data.packages.joinpath("test_tar.tgz")
        untar_file(os.fspath(test_file), self.tempdir)
        self.confirm_files()
        # Check the timestamp of an extracted file
        file_txt_path = os.path.join(self.tempdir, "file.txt")
        mtime = time.gmtime(os.stat(file_txt_path).st_mtime)
        assert mtime[0:6] == (2013, 8, 16, 5, 13, 37), mtime

    def test_unpack_zip(self, data: TestData) -> None:
        """
        Test unpacking a *.zip, and setting execute permissions
        """
        test_file = data.packages.joinpath("test_zip.zip")
        unzip_file(os.fspath(test_file), self.tempdir)
        self.confirm_files()

    def test_unpack_zip_failure(self) -> None:
        """
        Test unpacking a *.zip with file containing .. path
        and expect exception
        """
        files = ["regular_file.txt", os.path.join("..", "outside_file.txt")]
        test_zip = self.make_zip_file("test_zip.zip", files)
        with pytest.raises(InstallationError) as e:
            unzip_file(test_zip, self.tempdir)
        assert "trying to install outside target directory" in str(e.value)

    def test_unpack_zip_success(self) -> None:
        """
        Test unpacking a *.zip with regular files,
        no file will be installed outside target directory after unpack
        so no exception raised
        """
        files = [
            "regular_file1.txt",
            os.path.join("dir", "dir_file1.txt"),
            os.path.join("dir", "..", "dir_file2.txt"),
        ]
        test_zip = self.make_zip_file("test_zip.zip", files)
        unzip_file(test_zip, self.tempdir)

    def test_unpack_tar_failure(self) -> None:
        """
        Test unpacking a *.tar with file containing .. path
        and expect exception
        """
        files = ["regular_file.txt", os.path.join("..", "outside_file.txt")]
        test_tar = self.make_tar_file("test_tar.tar", files)
        with pytest.raises(InstallationError) as e:
            untar_file(test_tar, self.tempdir)

        # The error message comes from tarfile.data_filter when it is available,
        # otherwise from pip's own check.
        if hasattr(tarfile, "data_filter"):
            assert "is outside the destination" in str(e.value)
        else:
            assert "trying to install outside target directory" in str(e.value)

    def test_unpack_tar_success(self) -> None:
        """
        Test unpacking a *.tar with regular files,
        no file will be installed outside target directory after unpack
        so no exception raised
        """
        files = [
            "regular_file1.txt",
            os.path.join("dir", "dir_file1.txt"),
            os.path.join("dir", "..", "dir_file2.txt"),
        ]
        test_tar = self.make_tar_file("test_tar.tar", files)
        untar_file(test_tar, self.tempdir)

    @pytest.mark.skipif(
        not hasattr(tarfile, "data_filter"),
        reason="tarfile filters (PEP-721) not available",
    )
    def test_unpack_tar_filter(self) -> None:
        """
        Test that the tarfile.data_filter is used to disallow dangerous
        behaviour (PEP-721)
        """
        test_tar = os.path.join(self.tempdir, "test_tar_filter.tar")
        with tarfile.open(test_tar, "w") as mytar:
            file_tarinfo = tarfile.TarInfo("bad-link")
            file_tarinfo.type = tarfile.SYMTYPE
            file_tarinfo.linkname = "../../../../pwn"
            mytar.addfile(file_tarinfo, io.BytesIO(b""))
        with pytest.raises(InstallationError) as e:
            untar_file(test_tar, self.tempdir)

        assert "is outside the destination" in str(e.value)

    @pytest.mark.parametrize(
        "input_prefix, unpack_prefix",
        [
            ("", ""),
            ("dir/", ""),  # pip ignores a common leading directory
            ("dir/sub/", "sub/"),  # pip ignores *one* common leading directory
        ],
    )
    def test_unpack_tar_links(self, input_prefix: str, unpack_prefix: str) -> None:
        """
        Test unpacking a *.tar with file containing hard & soft links
        """
        test_tar = os.path.join(self.tempdir, "test_tar_links.tar")
        content = b"file content"
        with tarfile.open(test_tar, "w") as mytar:
            file_tarinfo = tarfile.TarInfo(input_prefix + "regular_file.txt")
            file_tarinfo.size = len(content)
            mytar.addfile(file_tarinfo, io.BytesIO(content))

            hardlink_tarinfo = tarfile.TarInfo(input_prefix + "hardlink.txt")
            hardlink_tarinfo.type = tarfile.LNKTYPE
            hardlink_tarinfo.linkname = input_prefix + "regular_file.txt"
            mytar.addfile(hardlink_tarinfo)

            symlink_tarinfo = tarfile.TarInfo(input_prefix + "symlink.txt")
            symlink_tarinfo.type = tarfile.SYMTYPE
            symlink_tarinfo.linkname = "regular_file.txt"
            mytar.addfile(symlink_tarinfo)

        untar_file(test_tar, self.tempdir)

        unpack_dir = os.path.join(self.tempdir, unpack_prefix)
        with open(os.path.join(unpack_dir, "regular_file.txt"), "rb") as f:
            assert f.read() == content

        with open(os.path.join(unpack_dir, "hardlink.txt"), "rb") as f:
            assert f.read() == content

        with open(os.path.join(unpack_dir, "symlink.txt"), "rb") as f:
            assert f.read() == content

    def test_unpack_normal_tar_link1_no_data_filter(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """
        Test unpacking a normal tar with file containing soft links, but no data_filter
        """
        if hasattr(tarfile, "data_filter"):
            monkeypatch.delattr("tarfile.data_filter")

        tar_filename = "test_tar_links_no_data_filter.tar"
        tar_filepath = os.path.join(self.tempdir, tar_filename)

        extract_path = os.path.join(self.tempdir, "extract_path")

        with tarfile.open(tar_filepath, "w") as tar:
            file_data = io.BytesIO(b"normal\n")
            normal_file_tarinfo = tarfile.TarInfo(name="normal_file")
            normal_file_tarinfo.size = len(file_data.getbuffer())
            tar.addfile(normal_file_tarinfo, fileobj=file_data)

            info = tarfile.TarInfo("normal_symlink")
            info.type = tarfile.SYMTYPE
            info.linkpath = "normal_file"
            tar.addfile(info)

        untar_file(tar_filepath, extract_path)

        assert os.path.islink(os.path.join(extract_path, "normal_symlink"))

        link_path = os.readlink(os.path.join(extract_path, "normal_symlink"))
        assert link_path == "normal_file"

        with open(os.path.join(extract_path, "normal_symlink"), "rb") as f:
            assert f.read() == b"normal\n"

    def test_unpack_normal_tar_link2_no_data_filter(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """
        Test unpacking a normal tar with file containing soft links, but no data_filter
        """
        if hasattr(tarfile, "data_filter"):
            monkeypatch.delattr("tarfile.data_filter")

        tar_filename = "test_tar_links_no_data_filter.tar"
        tar_filepath = os.path.join(self.tempdir, tar_filename)

        extract_path = os.path.join(self.tempdir, "extract_path")

        with tarfile.open(tar_filepath, "w") as tar:
            file_data = io.BytesIO(b"normal\n")
            normal_file_tarinfo = tarfile.TarInfo(name="normal_file")
            normal_file_tarinfo.size = len(file_data.getbuffer())
            tar.addfile(normal_file_tarinfo, fileobj=file_data)

            info = tarfile.TarInfo("sub/normal_symlink")
            info.type = tarfile.SYMTYPE
            info.linkpath = ".." + os.path.sep + "normal_file"
            tar.addfile(info)

        untar_file(tar_filepath, extract_path)

        assert os.path.islink(os.path.join(extract_path, "sub", "normal_symlink"))

        link_path = os.readlink(os.path.join(extract_path, "sub", "normal_symlink"))
        assert link_path == ".." + os.path.sep + "normal_file"

        with open(os.path.join(extract_path, "sub", "normal_symlink"), "rb") as f:
            assert f.read() == b"normal\n"

    def test_unpack_evil_tar_link1_no_data_filter(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """
        Test unpacking a evil tar with file containing soft links, but no data_filter
        """
        if hasattr(tarfile, "data_filter"):
            monkeypatch.delattr("tarfile.data_filter")

        tar_filename = "test_tar_links_no_data_filter.tar"
        tar_filepath = os.path.join(self.tempdir, tar_filename)

        import_filename = "import_file"
        import_filepath = os.path.join(self.tempdir, import_filename)
        open(import_filepath, "w").close()

        extract_path = os.path.join(self.tempdir, "extract_path")

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo("evil_symlink")
            info.type = tarfile.SYMTYPE
            info.linkpath = import_filepath
            tar.addfile(info)

        with pytest.raises(InstallationError) as e:
            untar_file(tar_filepath, extract_path)

        msg = (
            "The tar file ({}) has a file ({}) trying to install outside "
            "target directory ({})"
        )
        assert msg.format(tar_filepath, "evil_symlink", import_filepath) in str(e.value)

        assert not os.path.exists(os.path.join(extract_path, "evil_symlink"))

    def test_unpack_evil_tar_link2_no_data_filter(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """
        Test unpacking a evil tar with file containing soft links, but no data_filter
        """
        if hasattr(tarfile, "data_filter"):
            monkeypatch.delattr("tarfile.data_filter")

        tar_filename = "test_tar_links_no_data_filter.tar"
        tar_filepath = os.path.join(self.tempdir, tar_filename)

        import_filename = "import_file"
        import_filepath = os.path.join(self.tempdir, import_filename)
        open(import_filepath, "w").close()

        extract_path = os.path.join(self.tempdir, "extract_path")

        link_path = ".." + os.sep + import_filename

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo("evil_symlink")
            info.type = tarfile.SYMTYPE
            info.linkpath = link_path
            tar.addfile(info)

        with pytest.raises(InstallationError) as e:
            untar_file(tar_filepath, extract_path)

        msg = (
            "The tar file ({}) has a file ({}) trying to install outside "
            "target directory ({})"
        )
        assert msg.format(tar_filepath, "evil_symlink", link_path) in str(e.value)

        assert not os.path.exists(os.path.join(extract_path, "evil_symlink"))

    def test_unpack_tar_symlink_then_member_no_data_filter(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """Reject a symlink to outside before a member is written through it."""
        if hasattr(tarfile, "data_filter"):
            monkeypatch.delattr("tarfile.data_filter")

        tar_filepath = os.path.join(self.tempdir, "symlink_then_member.tar")
        extract_path = os.path.join(self.tempdir, "extract_path")
        outside_path = os.path.join(self.tempdir, "outside.txt")

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo("outside_link")
            info.type = tarfile.SYMTYPE
            info.linkname = ".."
            tar.addfile(info)

            data = io.BytesIO(b"data\n")
            info = tarfile.TarInfo("outside_link/outside.txt")
            info.size = len(data.getbuffer())
            tar.addfile(info, fileobj=data)

            info = tarfile.TarInfo("..")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)

        with pytest.raises(InstallationError):
            untar_file(tar_filepath, extract_path)

        assert not os.path.exists(outside_path)
        assert not os.path.exists(os.path.join(extract_path, "outside_link"))

    def test_unpack_tar_nested_symlink_traversal_no_data_filter(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """Reject a member that escapes through a chain of in-bounds symlinks."""
        if hasattr(tarfile, "data_filter"):
            monkeypatch.delattr("tarfile.data_filter")

        tar_filepath = os.path.join(self.tempdir, "nested_traversal.tar")
        extract_path = os.path.join(self.tempdir, "extract_path")
        outside_path = os.path.join(self.tempdir, "outside.txt")

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo(".")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)

            info = tarfile.TarInfo("redir")
            info.type = tarfile.SYMTYPE
            info.linkname = "."
            tar.addfile(info)

            info = tarfile.TarInfo("redir/up")
            info.type = tarfile.SYMTYPE
            info.linkname = ".."
            tar.addfile(info)

            data = io.BytesIO(b"data\n")
            info = tarfile.TarInfo("redir/up/outside.txt")
            info.size = len(data.getbuffer())
            tar.addfile(info, fileobj=data)

        with pytest.raises(InstallationError):
            untar_file(tar_filepath, extract_path)

        assert not os.path.exists(outside_path)

    @requires_data_filter
    def test_unpack_tar_hardlink_escape_buggy_data_filter_fallback(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """Reject a hard link escaping via the buggy data_filter fallback."""
        # Pretend to be a Python version whose data_filter wrongly rejects
        # valid links, so pip uses the more lax tar_filter.
        monkeypatch.setattr(sys, "version_info", (3, 10, 12, "final", 0))

        tar_filepath = os.path.join(self.tempdir, "hardlink_escape.tar")
        extract_path = os.path.join(self.tempdir, "extract_path")
        victim_path = os.path.join(self.tempdir, "victim.txt")
        with open(victim_path, "wb") as f:
            f.write(b"victim")

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo("pkg/h")
            info.type = tarfile.LNKTYPE
            # Hard link targets are relative to the archive root.
            info.linkname = "../victim.txt"
            tar.addfile(info)

            data = io.BytesIO(b"attacker content")
            info = tarfile.TarInfo("pkg/h")
            info.size = len(data.getbuffer())
            tar.addfile(info, fileobj=data)

        with pytest.raises(InstallationError):
            untar_file(tar_filepath, extract_path)

        with open(victim_path, "rb") as f:
            assert f.read() == b"victim"

    @requires_data_filter
    def test_unpack_tar_symlink_escape_buggy_data_filter_fallback(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """Reject a symlink escaping via the buggy data_filter fallback."""
        monkeypatch.setattr(sys, "version_info", (3, 10, 12, "final", 0))

        tar_filepath = os.path.join(self.tempdir, "symlink_escape.tar")
        extract_path = os.path.join(self.tempdir, "extract_path")

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo("escape_link")
            info.type = tarfile.SYMTYPE
            info.linkname = ".."
            tar.addfile(info)

        with pytest.raises(InstallationError):
            untar_file(tar_filepath, extract_path)

        assert not os.path.lexists(os.path.join(extract_path, "escape_link"))

    @requires_data_filter
    def test_unpack_tar_links_buggy_data_filter_fallback(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        """Valid links still extract when the buggy data_filter fallback is used."""
        monkeypatch.setattr(sys, "version_info", (3, 10, 12, "final", 0))

        # Simulate the CPython bug: data_filter raises on valid links.
        real_data_filter = tarfile.data_filter

        def buggy_data_filter(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo:
            if member.islnk() or member.issym():
                raise tarfile.LinkOutsideDestinationError(member, path)
            return real_data_filter(member, path)

        monkeypatch.setattr(tarfile, "data_filter", buggy_data_filter)

        tar_filepath = os.path.join(self.tempdir, "valid_links.tar")
        extract_path = os.path.join(self.tempdir, "extract_path")
        content = b"file content"

        with tarfile.open(tar_filepath, "w") as tar:
            info = tarfile.TarInfo("regular_file.txt")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))

            info = tarfile.TarInfo("hardlink.txt")
            info.type = tarfile.LNKTYPE
            info.linkname = "regular_file.txt"
            tar.addfile(info)

            info = tarfile.TarInfo("symlink.txt")
            info.type = tarfile.SYMTYPE
            info.linkname = "regular_file.txt"
            tar.addfile(info)

        untar_file(tar_filepath, extract_path)

        for name in ("regular_file.txt", "hardlink.txt", "symlink.txt"):
            with open(os.path.join(extract_path, name), "rb") as f:
                assert f.read() == content


def test_check_link_within_location(tmp_path: Path) -> None:
    location = str(tmp_path / "extract")
    os.makedirs(location)

    # Hard link targets are relative to the root of the archive.
    member = tarfile.TarInfo("pkg/h")
    member.type = tarfile.LNKTYPE
    member.linkname = "sub/file.txt"
    _check_link_within_location(member, location, "archive.tar")

    member.linkname = "../victim.txt"
    with pytest.raises(InstallationError):
        _check_link_within_location(member, location, "archive.tar")

    # Symbolic link targets are relative to the link's directory.
    member = tarfile.TarInfo("pkg/link")
    member.type = tarfile.SYMTYPE
    member.linkname = "../file.txt"
    _check_link_within_location(member, location, "archive.tar")

    member.linkname = "../../file.txt"
    with pytest.raises(InstallationError):
        _check_link_within_location(member, location, "archive.tar")

    # Regular files are not links and need no check.
    member = tarfile.TarInfo("pkg/file.txt")
    _check_link_within_location(member, location, "archive.tar")


def test_unpack_tar_unicode(tmpdir: Path) -> None:
    test_tar = tmpdir / "test.tar"
    # tarfile tries to decode incoming
    with tarfile.open(test_tar, "w", format=tarfile.PAX_FORMAT, encoding="utf-8") as f:
        metadata = tarfile.TarInfo("dir/åäö_日本語.py")
        f.addfile(metadata, io.BytesIO(b"hello world"))

    output_dir = tmpdir / "output"
    output_dir.mkdir()

    untar_file(os.fspath(test_tar), str(output_dir))

    output_dir_name = str(output_dir)
    contents = os.listdir(output_dir_name)
    assert "åäö_日本語.py" in contents


@pytest.mark.parametrize(
    "args, expected",
    [
        # Test the second containing the first.
        (("parent/sub", "parent/"), False),
        # Test the first not ending in a trailing slash.
        (("parent", "parent/foo"), True),
        # Test target containing `..` but still inside the parent.
        (("parent/", "parent/foo/../bar"), True),
        # Test target within the parent
        (("parent/", "parent/sub"), True),
        # Test target outside parent
        (("parent/", "parent/../sub"), False),
        # Test target sub-string of parent
        (("parent/child", "parent/childfoo"), False),
        # Test target equal to the directory
        (("/srv/env/bin", "/srv/env/bin"), True),
        # Test target within a doubled-slash directory
        (("//srv/env/bin", "//srv/env/bin/pip"), True),
        # Test target outside a doubled-slash directory
        (("//srv/env/bin", "//srv/env/outside"), False),
        # Test target on a different drive
        (("C:\\env\\bin", "D:\\outside"), False),
    ],
)
def test_is_within_directory(args: tuple[str, str], expected: bool) -> None:
    result = is_within_directory(*args)
    assert result == expected


@pytest.mark.parametrize("resolve_symlinks", [False, True])
def test_is_within_root(tmp_path: Path, resolve_symlinks: bool) -> None:
    assert is_within_directory(
        tmp_path.anchor, str(tmp_path), resolve_symlinks=resolve_symlinks
    )
    assert is_within_directory(
        tmp_path.anchor, tmp_path.anchor, resolve_symlinks=resolve_symlinks
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX doubled-slash root")
@pytest.mark.parametrize("resolve_symlinks", [False, True])
def test_is_within_doubled_slash_root(resolve_symlinks: bool) -> None:
    assert is_within_directory("//", "//share/file", resolve_symlinks=resolve_symlinks)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path roots")
@pytest.mark.parametrize(
    "directory, target, expected",
    [
        ("C:\\", "C:\\share\\file", True),
        ("C:\\", "D:\\share\\file", False),
        ("C:\\", "\\\\server\\share\\file", False),
        ("\\\\server\\share\\", "\\\\server\\share\\file", True),
        ("\\\\server\\share\\", "\\\\server\\other\\file", False),
        ("\\\\server\\share\\", "\\\\other\\share\\file", False),
    ],
)
def test_is_within_windows_root(directory: str, target: str, expected: bool) -> None:
    assert is_within_directory(directory, target) == expected


@pytest.mark.parametrize(
    "is_zip, is_tar, unzip, untar, exception",
    [
        # zip file
        (True, False, True, False, False),
        # tar file
        (False, True, False, True, False),
        # neither zip nor tar
        (False, False, False, False, True),
        # ambiguous (both zip and tar)
        (True, True, False, False, True),
    ],
)
@patch("pip._internal.utils.unpacking.tarfile")
@patch("pip._internal.utils.unpacking.zipfile")
@patch("pip._internal.utils.unpacking.untar_file")
@patch("pip._internal.utils.unpacking.unzip_file")
def test_magic_signature_check_logic(
    mock_unzip: MagicMock,
    mock_untar: MagicMock,
    mock_zipfile: MagicMock,
    mock_tarfile: MagicMock,
    is_zip: bool,
    is_tar: bool,
    unzip: bool,
    untar: bool,
    exception: bool,
) -> None:
    """
    Test that pip throws an error if file is identified as both zip and tar
    and all other checks came out undeterministic.
    """
    mock_tarfile.is_tarfile.return_value = is_tar
    mock_zipfile.is_zipfile.return_value = is_zip
    filename = "ambiguous-file.unknown-extension"

    if exception:
        with pytest.raises(InstallationError):
            unpack_file(filename, "any-location", content_type=None)
    else:
        unpack_file(filename, "any-location", content_type=None)

    mock_unzip.assert_called_once() if unzip else mock_unzip.assert_not_called()
    mock_untar.assert_called_once() if untar else mock_untar.assert_not_called()
    mock_tarfile.is_tarfile.assert_called_once()
    mock_zipfile.is_zipfile.assert_called_once()


@pytest.mark.parametrize(
    "filename, content_type, unzip, untar",
    [
        # content_type check
        ("noname", "application/zip", True, False),
        ("noname", "application/x-gzip", False, True),
        # filename check
        ("ok.zip", None, True, False),
        ("ok.tar.gz", None, False, True),
    ],
)
@patch("pip._internal.utils.unpacking.tarfile")
@patch("pip._internal.utils.unpacking.zipfile")
@patch("pip._internal.utils.unpacking.untar_file")
@patch("pip._internal.utils.unpacking.unzip_file")
def test_check_priority(
    mock_unzip: MagicMock,
    mock_untar: MagicMock,
    mock_zipfile: MagicMock,
    mock_tarfile: MagicMock,
    filename: str,
    content_type: str | None,
    unzip: bool,
    untar: bool,
) -> None:
    """
    Test the order of priority of checks to ensure
    we don't use magic signature check unless we have to.
    """
    unpack_file(filename, "any-location", content_type=content_type)
    mock_unzip.assert_called_once() if unzip else mock_unzip.assert_not_called()
    mock_untar.assert_called_once() if untar else mock_untar.assert_not_called()
    mock_zipfile.is_zipfile.assert_not_called()
    mock_tarfile.is_tarfile.assert_not_called()


@pytest.mark.parametrize(
    "filename, expect_unzip",
    [
        ("pkg.zip", True),
        ("pkg.ZIP", True),
        ("pkg-1.0-py3-none-any.whl", True),
        ("pkg.tar.gz", False),
        ("pkg.TAR.GZ", False),
        ("pkg.tgz", False),
        ("pkg.tar", False),
        ("pkg.tar.bz2", False),
        ("pkg.tbz", False),
        ("pkg.tar.xz", False),
        ("pkg.txz", False),
        ("pkg.tlz", False),
        ("pkg.tar.lz", False),
        ("pkg.tar.lzma", False),
    ],
)
@patch("pip._internal.utils.unpacking.tarfile")
@patch("pip._internal.utils.unpacking.zipfile")
@patch("pip._internal.utils.unpacking.untar_file")
@patch("pip._internal.utils.unpacking.unzip_file")
def test_filename_extension_routing(
    mock_unzip: MagicMock,
    mock_untar: MagicMock,
    mock_zipfile: MagicMock,
    mock_tarfile: MagicMock,
    filename: str,
    expect_unzip: bool,
) -> None:
    unpack_file(filename, "any-location", content_type=None)
    (mock_unzip if expect_unzip else mock_untar).assert_called_once()
    (mock_untar if expect_unzip else mock_unzip).assert_not_called()
    mock_zipfile.is_zipfile.assert_not_called()
    mock_tarfile.is_tarfile.assert_not_called()


@pytest.mark.parametrize(
    "content_type, filename, expect_unzip",
    [
        ("application/zip", "pkg.tar.gz", True),
        ("application/x-gzip", "pkg.zip", False),
        ("application/x-gzip", "pkg.whl", False),
        ("application/octet-stream", "pkg.zip", True),
        ("application/octet-stream", "pkg.tar.gz", False),
    ],
)
@patch("pip._internal.utils.unpacking.tarfile")
@patch("pip._internal.utils.unpacking.zipfile")
@patch("pip._internal.utils.unpacking.untar_file")
@patch("pip._internal.utils.unpacking.unzip_file")
def test_content_type_vs_filename_priority(
    mock_unzip: MagicMock,
    mock_untar: MagicMock,
    mock_zipfile: MagicMock,
    mock_tarfile: MagicMock,
    content_type: str,
    filename: str,
    expect_unzip: bool,
) -> None:
    unpack_file(filename, "any-location", content_type=content_type)
    (mock_unzip if expect_unzip else mock_untar).assert_called_once()
    (mock_untar if expect_unzip else mock_unzip).assert_not_called()
    mock_zipfile.is_zipfile.assert_not_called()
    mock_tarfile.is_tarfile.assert_not_called()


@pytest.mark.parametrize("filename, flatten", [("pkg.whl", False), ("pkg.zip", True)])
@patch("pip._internal.utils.unpacking.unzip_file")
def test_flatten_only_for_non_whl(
    mock_unzip: MagicMock, filename: str, flatten: bool
) -> None:
    unpack_file(filename, "any-location", content_type=None)
    assert mock_unzip.call_args.kwargs["flatten"] is flatten


def _write_polyglot(path: Path) -> None:
    """Write a tar.gz with a zip appended; both views contain payload.txt."""
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("pkg/payload.txt")
        info.size = 8
        tar.addfile(info, io.BytesIO(b"from-tar"))
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("pkg/payload.txt", "from-zip")
    path.write_bytes(tar_buf.getvalue() + zip_buf.getvalue())


@pytest.mark.parametrize(
    "filename, content_type, expected",
    [
        ("pkg.tar.gz", None, b"from-tar"),
        ("pkg.tgz", None, b"from-tar"),
        ("pkg.zip", None, b"from-zip"),
        ("pkg.tar.gz", "application/zip", b"from-zip"),
        ("pkg.unknown", "application/x-gzip", b"from-tar"),
    ],
)
def test_polyglot_routing(
    tmp_path: Path, filename: str, content_type: str | None, expected: bytes
) -> None:
    archive = tmp_path / filename
    _write_polyglot(archive)
    out = tmp_path / "out"
    unpack_file(str(archive), str(out), content_type=content_type)
    assert (out / "payload.txt").read_bytes() == expected


def test_polyglot_ambiguous_name_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "pkg.bin"
    _write_polyglot(archive)
    with pytest.raises(InstallationError):
        unpack_file(str(archive), str(tmp_path / "out"))
