import io
import tempfile
from collections.abc import Iterator

import pytest

from pip._vendor.packaging.utils import canonicalize_name
from pip._vendor.packaging.version import Version

from pip._internal.exceptions import InvalidWheel
from pip._internal.network.lazy_wheel import (
    HTTPRangeRequestUnsupported,
    LazyZipOverHTTP,
    dist_from_wheel_url,
)
from pip._internal.network.session import PipSession

from tests.lib import TestData
from tests.lib.server import MockServer, file_response


class _FakeResponse:
    def __init__(self, status_code: int, headers: dict[str, str], body: bytes = b"") -> None:
        self.status_code = status_code
        self.headers = headers
        self.raw = io.BytesIO(body)
        self.reason = "OK" if status_code == 200 else "Partial Content"
        self.url = "https://example.com/pkg-1.0.0-py3-none-any.whl"

    def raise_for_status(self) -> None:
        return None


class _FakeSession:
    def __init__(self, head_resp: _FakeResponse, get_resp: _FakeResponse | None = None) -> None:
        self._head_resp = head_resp
        self._get_resp = get_resp

    def head(self, url: str, headers: object = None) -> _FakeResponse:
        return self._head_resp

    def get(self, url: str, headers: object = None, stream: bool = True) -> _FakeResponse:
        assert self._get_resp is not None
        return self._get_resp

MYPY_0_782_WHL = (
    "https://files.pythonhosted.org/packages/9d/65/"
    "b96e844150ce18b9892b155b780248955ded13a2581d31872e7daa90a503/"
    "mypy-0.782-py3-none-any.whl"
)
MYPY_0_782_REQS = {
    "typed-ast<1.5.0,>=1.4.0",
    "typing-extensions>=3.7.4",
    "mypy-extensions<0.5.0,>=0.4.3",
    'psutil>=4.0; extra == "dmypy"',
}


@pytest.fixture
def session() -> PipSession:
    return PipSession()


@pytest.fixture
def mypy_whl_no_range(mock_server: MockServer, shared_data: TestData) -> Iterator[str]:
    mypy_whl = shared_data.packages / "mypy-0.782-py3-none-any.whl"
    mock_server.set_responses([file_response(mypy_whl)])
    mock_server.start()
    base_address = f"http://{mock_server.host}:{mock_server.port}"
    yield "{}/{}".format(base_address, "mypy-0.782-py3-none-any.whl")
    mock_server.stop()


@pytest.mark.network
def test_dist_from_wheel_url(session: PipSession) -> None:
    """Test if the acquired distribution contain correct information."""
    dist = dist_from_wheel_url(canonicalize_name("mypy"), MYPY_0_782_WHL, session)
    assert dist.canonical_name == "mypy"
    assert dist.version == Version("0.782")
    extras = list(dist.iter_provided_extras())
    assert extras == ["dmypy"]
    assert {str(d) for d in dist.iter_dependencies(extras)} == MYPY_0_782_REQS


def test_dist_from_wheel_url_no_range(
    session: PipSession, mypy_whl_no_range: str
) -> None:
    """Test handling when HTTP range requests are not supported."""
    with pytest.raises(HTTPRangeRequestUnsupported):
        dist_from_wheel_url(canonicalize_name("mypy"), mypy_whl_no_range, session)


@pytest.mark.network
def test_dist_from_wheel_url_not_zip(session: PipSession) -> None:
    """Test handling with the given URL does not point to a ZIP."""
    with pytest.raises(InvalidWheel):
        dist_from_wheel_url(
            canonicalize_name("python"), "https://www.python.org/", session
        )


@pytest.mark.parametrize(
    "content_length",
    [None, "", "invalid", "0", "-5"],
)
def test_lazy_zip_rejects_invalid_content_length(content_length: str | None) -> None:
    headers = {"Accept-Ranges": "bytes"}
    if content_length is not None:
        headers["Content-Length"] = content_length
    session = _FakeSession(_FakeResponse(200, headers))
    with pytest.raises(HTTPRangeRequestUnsupported):
        LazyZipOverHTTP("https://example.com/pkg.whl", session)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "status_code,headers,body",
    [
        (200, {}, b"123456"),
        (206, {}, b"123456"),
        (206, {"Content-Range": "bytes 0-5/20"}, b"123456"),
        (206, {"Content-Range": "bytes 10-15/99"}, b"123456"),
        (206, {"Content-Range": "bytes 10-15/20"}, b"A" * 50),
        (206, {"Content-Range": "bytes 10-15/20"}, b"A" * 3),
    ],
)
def test_lazy_zip_rejects_invalid_range_response(
    status_code: int, headers: dict[str, str], body: bytes
) -> None:
    lz = LazyZipOverHTTP.__new__(LazyZipOverHTTP)
    lz._session = _FakeSession(
        _FakeResponse(200, {}),
        _FakeResponse(status_code, headers, body),
    )  # type: ignore[assignment]
    lz._url = "https://example.com/pkg.whl"
    lz._chunk_size = 1024
    lz._length = 20
    lz._file = tempfile.NamedTemporaryFile()
    lz.truncate(20)
    lz._left = []
    lz._right = []
    try:
        with pytest.raises(HTTPRangeRequestUnsupported):
            lz._download(10, 15)
    finally:
        lz.close()


def test_lazy_zip_accepts_valid_range_response() -> None:
    lz = LazyZipOverHTTP.__new__(LazyZipOverHTTP)
    lz._session = _FakeSession(
        _FakeResponse(200, {}),
        _FakeResponse(206, {"Content-Range": "bytes 10-15/20"}, b"abcdef"),
    )  # type: ignore[assignment]
    lz._url = "https://example.com/pkg.whl"
    lz._chunk_size = 1024
    lz._length = 20
    lz._file = tempfile.NamedTemporaryFile()
    lz.truncate(20)
    lz._left = []
    lz._right = []
    try:
        lz._download(10, 15)
        lz.seek(10)
        assert lz._file.read(6) == b"abcdef"
    finally:
        lz.close()
