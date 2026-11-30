"""Regression tests for pip #14339 (oversized wheel metadata safeguard)."""
import io
import zipfile

import pytest

from pip._internal.exceptions import UnsupportedWheel
from pip._internal.utils.wheel import MAX_WHEEL_METADATA_SIZE, read_wheel_metadata_file


def _wheel(metadata: bytes) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("pkg-1.0.dist-info/METADATA", metadata)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def test_oversized_metadata_rejected() -> None:
    zf = _wheel(b"A" * (MAX_WHEEL_METADATA_SIZE + 1))
    with pytest.raises(UnsupportedWheel):
        read_wheel_metadata_file(zf, "pkg-1.0.dist-info/METADATA")


def test_normal_metadata_reads() -> None:
    zf = _wheel(b"Metadata-Version: 2.1\nName: pkg\n")
    assert read_wheel_metadata_file(zf, "pkg-1.0.dist-info/METADATA").startswith(
        b"Metadata-Version"
    )
