from __future__ import annotations

import logging
import os
import ssl
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from optparse import Values
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse
from urllib.request import getproxies

import pytest

from pip._vendor import requests
from pip._vendor.requests.utils import select_proxy
from pip._vendor.urllib3.connection import DummyConnection
from pip._vendor.urllib3.connectionpool import HTTPSConnectionPool

from pip import __version__
from pip._internal.cli import index_command
from pip._internal.cli.index_command import SessionCommandMixin
from pip._internal.commands import create_command
from pip._internal.exceptions import (
    CommandError,
    ConnectionFailedError,
    ConnectionTimeoutError,
    DiagnosticPipError,
    ProxyConnectionError,
    SSLMissingError,
    SSLVerificationError,
)
from pip._internal.models.link import Link
from pip._internal.network.cache import SafeFileCache
from pip._internal.network.session import (
    CacheControlAdapter,
    HTTPAdapter,
    PipSession,
    user_agent,
)
from pip._internal.utils.misc import CI_ENVIRONMENT_VARIABLES
from pip._internal.utils.urls import path_to_url

from tests.lib.output import render_to_text
from tests.lib.server import make_mock_server, server_running, text_html_response


def render_diagnostic_error(error: DiagnosticPipError) -> tuple[str, str | None]:
    message = render_to_text(error.message).rstrip()
    if error.context is None:
        return (message, None)
    return (message, render_to_text(error.context).rstrip())


@dataclass(frozen=True)
class Address:
    host: str
    port: int

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"


class InstantCloseHTTPHandler(BaseHTTPRequestHandler):
    def handle(self) -> None:
        self.connection.close()


class DelayedHTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        time.sleep(1)
        self.send_response(200)
        self.end_headers()


@pytest.fixture(scope="module")
def instant_close_server() -> Iterator[Address]:
    with HTTPServer(("127.0.0.1", 0), InstantCloseHTTPHandler) as server:
        with server_running(server):
            yield Address("127.0.0.1", server.server_port)


@pytest.fixture(scope="module")
def delayed_server() -> Iterator[Address]:
    with HTTPServer(("127.0.0.1", 0), DelayedHTTPHandler) as server:
        with server_running(server):
            yield Address("127.0.0.1", server.server_port)


@pytest.fixture(scope="module")
def self_signed_server(cert_factory: Callable[[], str]) -> Iterator[Address]:
    """HTTPS server that uses a self-signed certificate to provoke TLS errors."""
    cert_path = cert_factory()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, cert_path)

    server = make_mock_server(ssl_context=ctx)
    with server_running(server):
        yield Address(server.host, server.port)


def get_user_agent() -> str:
    # These tests are testing the computation of the user agent, so we want to
    # avoid reusing cached values.
    user_agent.cache_clear()
    return PipSession().headers["User-Agent"]


def test_user_agent() -> None:
    user_agent = get_user_agent()

    assert user_agent.startswith(f"pip/{__version__}")


def test_accept_encoding_is_fixed() -> None:
    # Pinned so it doesn't vary with zstd availability, which would break cache
    # reuse across interpreters (pypa/pip#13979).
    assert PipSession().headers["Accept-Encoding"] == "gzip, deflate"


@pytest.mark.parametrize(
    "name, expected_like_ci",
    [
        ("BUILD_BUILDID", True),
        ("BUILD_ID", True),
        ("CI", True),
        ("PIP_IS_CI", True),
        # Test a prefix substring of one of the variable names we use.
        ("BUILD", False),
    ],
)
def test_user_agent__ci(
    monkeypatch: pytest.MonkeyPatch, name: str, expected_like_ci: bool
) -> None:
    # Delete the variable names we use to check for CI to prevent the
    # detection from always returning True in case the tests are being run
    # under actual CI.  It is okay to depend on CI_ENVIRONMENT_VARIABLES
    # here (part of the code under test) because this setup step can only
    # prevent false test failures.  It can't cause a false test passage.
    for ci_name in CI_ENVIRONMENT_VARIABLES:
        monkeypatch.delenv(ci_name, raising=False)

    # Confirm the baseline before setting the environment variable.
    user_agent = get_user_agent()
    assert '"ci":null' in user_agent
    assert '"ci":true' not in user_agent

    monkeypatch.setenv(name, "true")
    user_agent = get_user_agent()
    assert ('"ci":true' in user_agent) == expected_like_ci
    assert ('"ci":null' in user_agent) == (not expected_like_ci)


def test_user_agent_user_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PIP_USER_AGENT_USER_DATA", "some_string")
    assert "some_string" in get_user_agent()


class TestPipSession:
    def test_cache_defaults_off(self) -> None:
        session = PipSession()

        assert not hasattr(session.adapters["http://"], "cache")
        assert not hasattr(session.adapters["https://"], "cache")

    def test_cache_is_enabled(self, tmpdir: Path) -> None:
        cache_directory = os.fspath(tmpdir.joinpath("test-cache"))
        session = PipSession(cache=cache_directory)

        assert hasattr(session.adapters["https://"], "cache")

        assert session.adapters["https://"].cache.directory == cache_directory

    def test_http_cache_is_not_enabled(self, tmpdir: Path) -> None:
        session = PipSession(cache=os.fspath(tmpdir.joinpath("test-cache")))

        assert not hasattr(session.adapters["http://"], "cache")

    def test_trusted_hosts_adapter(self, tmpdir: Path) -> None:
        session = PipSession(
            cache=os.fspath(tmpdir.joinpath("test-cache")),
            trusted_hosts=["example.com"],
        )

        assert "https://example.com/" in session.adapters
        # Check that the "port wildcard" is present.
        assert "https://example.com:" in session.adapters
        # Check that the cache is enabled.
        assert hasattr(session.adapters["http://example.com/"], "cache")
        assert hasattr(session.adapters["https://example.com/"], "cache")

    def test_add_trusted_host(self) -> None:
        # Leave a gap to test how the ordering is affected.
        trusted_hosts = ["host1", "host3"]
        session = PipSession(trusted_hosts=trusted_hosts)
        trusted_host_adapter = session._trusted_host_adapter
        prefix2 = "https://host2/"
        prefix3 = "https://host3/"
        prefix3_wildcard = "https://host3:"

        prefix2_http = "http://host2/"
        prefix3_http = "http://host3/"
        prefix3_wildcard_http = "http://host3:"

        # Confirm some initial conditions as a baseline.
        assert session.pip_trusted_origins == [("host1", None), ("host3", None)]
        assert session.adapters[prefix3] is trusted_host_adapter
        assert session.adapters[prefix3_wildcard] is trusted_host_adapter

        assert session.adapters[prefix3_http] is trusted_host_adapter
        assert session.adapters[prefix3_wildcard_http] is trusted_host_adapter

        assert prefix2 not in session.adapters
        assert prefix2_http not in session.adapters

        # Test adding a new host.
        session.add_trusted_host("host2")
        assert session.pip_trusted_origins == [
            ("host1", None),
            ("host3", None),
            ("host2", None),
        ]
        # Check that prefix3 is still present.
        assert session.adapters[prefix3] is trusted_host_adapter
        assert session.adapters[prefix2] is trusted_host_adapter
        assert session.adapters[prefix2_http] is trusted_host_adapter

        # Test that adding the same host doesn't create a duplicate.
        session.add_trusted_host("host3")
        assert session.pip_trusted_origins == [
            ("host1", None),
            ("host3", None),
            ("host2", None),
        ], f"actual: {session.pip_trusted_origins}"

        session.add_trusted_host("host4:8080")
        prefix4 = "https://host4:8080/"
        prefix4_http = "http://host4:8080/"
        assert session.pip_trusted_origins == [
            ("host1", None),
            ("host3", None),
            ("host2", None),
            ("host4", 8080),
        ]
        assert session.adapters[prefix4] is trusted_host_adapter
        assert session.adapters[prefix4_http] is trusted_host_adapter

    def test_add_trusted_host__logging(self, caplog: pytest.LogCaptureFixture) -> None:
        """
        Test logging when add_trusted_host() is called.
        """
        trusted_hosts = ["host0", "host1"]
        session = PipSession(trusted_hosts=trusted_hosts)
        with caplog.at_level(logging.INFO):
            # Test adding an existing host.
            session.add_trusted_host("host1", source="somewhere")
            session.add_trusted_host("host2")
            # Test calling add_trusted_host() on the same host twice.
            session.add_trusted_host("host2")

        actual = [(r.levelname, r.message) for r in caplog.records]
        # Observe that "host0" isn't included in the logs.
        expected = [
            ("INFO", "adding trusted host: 'host1' (from somewhere)"),
            ("INFO", "adding trusted host: 'host2'"),
            ("INFO", "adding trusted host: 'host2'"),
        ]
        assert actual == expected

    def test_iter_secure_origins(self) -> None:
        trusted_hosts = ["host1", "host2", "host3:8080"]
        session = PipSession(trusted_hosts=trusted_hosts)

        actual = list(session.iter_secure_origins())
        assert len(actual) == 9
        # Spot-check that SECURE_ORIGINS is included.
        assert actual[0] == ("https", "*", "*")
        assert actual[-3:] == [
            ("*", "host1", "*"),
            ("*", "host2", "*"),
            ("*", "host3", 8080),
        ]

    def test_iter_secure_origins__trusted_hosts_empty(self) -> None:
        """
        Test iter_secure_origins() after passing trusted_hosts=[].
        """
        session = PipSession(trusted_hosts=[])

        actual = list(session.iter_secure_origins())
        assert len(actual) == 6
        # Spot-check that SECURE_ORIGINS is included.
        assert actual[0] == ("https", "*", "*")

    @pytest.mark.parametrize(
        "location, trusted, expected",
        [
            ("http://pypi.org/something", [], False),
            ("https://pypi.org/something", [], True),
            ("git+http://pypi.org/something", [], False),
            ("git+https://pypi.org/something", [], True),
            ("git+ssh://git@pypi.org/something", [], True),
            ("http://localhost", [], True),
            ("http://127.0.0.1", [], True),
            ("http://example.com/something/", [], False),
            ("http://example.com/something/", ["example.com"], True),
            # Try changing the case.
            ("http://eXample.com/something/", ["example.cOm"], True),
            # Test hosts with port.
            ("http://example.com:8080/something/", ["example.com"], True),
            # Test a trusted_host with a port.
            ("http://example.com:8080/something/", ["example.com:8080"], True),
            ("http://example.com/something/", ["example.com:8080"], False),
            ("http://example.com:8888/something/", ["example.com:8080"], False),
        ],
    )
    def test_is_secure_origin(
        self,
        caplog: pytest.LogCaptureFixture,
        location: str,
        trusted: list[str],
        expected: bool,
    ) -> None:
        class MockLogger:
            def __init__(self) -> None:
                self.called = False

            def warning(self, *args: Any, **kwargs: Any) -> None:
                self.called = True

        session = PipSession(trusted_hosts=trusted)
        actual = session.is_secure_origin(Link(location))
        assert actual == expected

        log_records = [(r.levelname, r.message) for r in caplog.records]
        if expected:
            assert not log_records
            return

        assert len(log_records) == 1
        actual_level, actual_message = log_records[0]
        assert actual_level == "WARNING"
        assert "is not a trusted or secure host" in actual_message


class TestSessionProxy:
    @staticmethod
    def _build_session(
        monkeypatch: pytest.MonkeyPatch, args: list[str]
    ) -> tuple[Values, PipSession]:
        # Option parsing also reads PIP_* env vars; clear the proxy ones so an
        # ambient (e.g. corporate) proxy config can't perturb these assertions.
        monkeypatch.delenv("PIP_PROXY", raising=False)
        monkeypatch.delenv("PIP_NO_PROXY_ENV", raising=False)
        command = create_command("download")
        options, _ = command.parse_args(args)
        session = cast(SessionCommandMixin, command)._build_session(options)
        return options, session

    @staticmethod
    def _resolved_proxy(session: PipSession, url: str) -> str | None:
        # Pick the proxy for a URL the way Session.request() does, no network.
        settings = session.merge_environment_settings(url, {}, None, None, None)
        return select_proxy(url, settings["proxies"])

    @pytest.mark.network
    def test_proxy(self, proxy: str | None) -> None:
        session = PipSession(trusted_hosts=[])

        if not proxy:
            # if user didn't pass --proxy then try to get it from the system.
            env_proxy = getproxies().get("http", None)
            proxy = urlparse(env_proxy).netloc if env_proxy else None

        if proxy:
            # set proxy scheme to session.proxies
            session.proxies = {
                "http": f"{proxy}",
                "https": f"{proxy}",
                "ftp": f"{proxy}",
            }

        connection_error = None
        try:
            session.request("GET", "https://pypi.org", timeout=1)
        except requests.exceptions.ConnectionError as e:
            connection_error = e

        assert connection_error is None, (
            f"Invalid proxy {proxy} or session.proxies: "
            f"{session.proxies} is not correctly passed to session.request."
        )

    def test_no_proxy_env_ignores_environment_proxies(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9999")
        monkeypatch.setenv("https_proxy", "http://127.0.0.1:9999")

        options, session = self._build_session(
            monkeypatch, ["--no-proxy-env", "example"]
        )

        assert options.no_proxy_env is True
        assert session.trust_env is False
        # Propagated so isolated build subprocesses also bypass env proxies.
        assert session.pip_no_proxy_env is True
        for url in ("http://example.com", "https://example.com"):
            assert self._resolved_proxy(session, url) is None

    def test_no_proxy_env_keeps_command_line_proxy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9999")
        monkeypatch.setenv("https_proxy", "http://127.0.0.1:9999")

        _, session = self._build_session(
            monkeypatch,
            ["--proxy", "http://proxy.example:8080", "--no-proxy-env", "example"],
        )

        assert session.trust_env is False
        assert session.pip_proxy == "http://proxy.example:8080"
        for url in ("http://example.com", "https://example.com"):
            assert self._resolved_proxy(session, url) == "http://proxy.example:8080"

    def test_environment_trusted_without_no_proxy_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        options, session = self._build_session(monkeypatch, ["example"])

        assert options.no_proxy_env is False
        assert session.trust_env is True
        assert session.pip_no_proxy_env is False

    def test_empty_proxy_bypasses_environment_proxies(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9999")
        monkeypatch.setenv("https_proxy", "http://127.0.0.1:9999")

        options, session = self._build_session(monkeypatch, ["--proxy", "", "example"])

        assert options.proxy == ""
        assert session.trust_env is False
        # "" (not None) so it is forwarded to build subprocesses.
        assert session.pip_proxy == ""
        for url in ("http://example.com", "https://example.com"):
            assert self._resolved_proxy(session, url) is None

    def test_unset_proxy_is_distinct_from_empty(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Unset must stay distinct from --proxy "": the env proxy is still used.
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9999")

        options, session = self._build_session(monkeypatch, ["example"])

        assert options.proxy is None
        assert session.trust_env is True
        assert self._resolved_proxy(session, "http://example.com") is not None


class TestRedirectScheme:
    @staticmethod
    def _make_redirect_response(location: str) -> requests.Response:
        resp = requests.Response()
        resp.status_code = 302
        resp.headers["Location"] = location
        resp.url = "https://example.com/simple/foo/"
        request = requests.PreparedRequest()
        request.prepare(method="GET", url=resp.url, headers={})
        resp.request = request
        return resp

    def test_get_redirect_target_refuses_file_scheme(
        self, tmpdir: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        # A remote server must not be able to redirect pip into the file:// adapter
        # and have it read a local file.
        secret = tmpdir.joinpath("secret.txt")
        secret.write_text("s3cr3t", encoding="utf-8")
        resp = self._make_redirect_response(path_to_url(str(secret)))

        session = PipSession()
        with caplog.at_level(logging.WARNING):
            assert session.get_redirect_target(resp) is None
        assert "non-http(s) location is not allowed" in caplog.text

        # Following the redirect the way requests does must not read the file.
        followed = list(session.resolve_redirects(resp, resp.request))
        assert followed == []

    @pytest.mark.parametrize(
        "location",
        [
            "https://other.example.com/elsewhere/",
            "http://other.example.com/elsewhere/",
            "/relative/path/",
        ],
    )
    def test_get_redirect_target_allows_http_schemes(self, location: str) -> None:
        resp = self._make_redirect_response(location)
        assert PipSession().get_redirect_target(resp) == location


class TestSSLContextAdapterMixinProxy:
    """Regression tests for https://github.com/pypa/pip/issues/13465

    When connecting through an HTTPS proxy, urllib3's ``ProxyManager`` opens
    a TLS connection to the proxy itself using ``proxy_ssl_context``, which
    is separate from the ``ssl_context`` used for the tunnelled connection to
    the destination host. Only setting ``ssl_context`` leaves the proxy leg
    verified with a plain, default SSL context (i.e. not truststore's system
    trust store), which can cause spurious certificate verification errors.
    """

    def test_https_proxy_uses_same_ssl_context_for_both_legs(self) -> None:
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        session = PipSession(ssl_context=ssl_context)

        adapter = session.adapters["https://"]
        assert isinstance(adapter, HTTPAdapter)
        proxy_manager = adapter.proxy_manager_for("https://proxy.example:443")

        assert proxy_manager.proxy_ssl_context is ssl_context
        assert proxy_manager.connection_pool_kw["ssl_context"] is ssl_context

    def test_no_ssl_context_leaves_proxy_ssl_context_unset(self) -> None:
        session = PipSession()

        adapter = session.adapters["https://"]
        assert isinstance(adapter, HTTPAdapter)
        proxy_manager = adapter.proxy_manager_for("https://proxy.example:443")

        assert proxy_manager.proxy_ssl_context is None


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
@pytest.mark.parametrize(
    "ca_source",
    ["cli", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"],
)
def test_https_proxy_uses_custom_ca_bundle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cert_factory: Callable[[], str],
    cached: bool,
    ca_source: str,
) -> None:
    for name in ("PIP_CERT", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)

    proxy_cert = cert_factory()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(proxy_cert)
    server = make_mock_server(ssl_context=context)
    server.mock.return_value = text_html_response("proxy response")

    args = ["--retries", "0"]
    if ca_source == "cli":
        args.extend(["--cert", proxy_cert])
    else:
        monkeypatch.setenv(ca_source, proxy_cert)
    args.extend(
        ["--cache-dir", str(tmp_path / "cache")] if cached else ["--no-cache-dir"]
    )
    _, session = TestSessionProxy._build_session(monkeypatch, [*args, "example"])
    session.proxies = {"https": f"https://{server.host}:{server.port}"}

    with session, server_running(server):
        with pytest.raises((SSLVerificationError, ConnectionFailedError)):
            session.get("https://origin.example/", timeout=5)

    environ, _ = server.mock.call_args.args
    assert environ["REQUEST_METHOD"] == "CONNECT"


class TestConnectionErrors:
    @pytest.fixture
    def session(self) -> Iterator[PipSession]:
        with PipSession() as session:
            yield session

    @pytest.mark.network
    def test_non_existent_domain(self, session: PipSession) -> None:
        url = "https://404.example.invalid/"
        with pytest.raises(ConnectionFailedError) as e:
            session.get(url)
        message, _ = render_diagnostic_error(e.value)
        assert (
            message == f"Failed to connect to 404.example.invalid while fetching {url}"
        )

    @pytest.mark.skipif(
        sys.platform != "linux", reason="Only Linux raises the needed urllib3 error"
    )
    def test_connection_closed_by_peer(
        self, session: PipSession, instant_close_server: Address
    ) -> None:
        with pytest.raises(ConnectionFailedError) as e:
            session.get(instant_close_server.url)
        message, context = render_diagnostic_error(e.value)
        assert message == (
            f"Failed to connect to {instant_close_server.host} "
            f"while fetching {instant_close_server.url}"
        )
        assert context == "the connection was closed without a reply from the server."

    def test_timeout(self, session: PipSession, delayed_server: Address) -> None:
        url = delayed_server.url
        with pytest.raises(ConnectionTimeoutError) as e:
            session.get(url, timeout=0.2)
        message, context = render_diagnostic_error(e.value)
        assert message == f"Unable to fetch {url}"
        assert context is not None
        assert context.startswith(
            f"{delayed_server.host} didn't respond within 0.2 seconds"
        )

    def test_self_signed_ssl(
        self, session: PipSession, self_signed_server: Address
    ) -> None:
        """A self-signed certificate should produce a TLS verification diagnostic."""
        url = f"https://{self_signed_server.host}:{self_signed_server.port}/"
        with pytest.raises(SSLVerificationError) as e:
            session.get(url)
        message, _ = render_diagnostic_error(e.value)
        expected_host = self_signed_server.host
        assert message == (
            f"Failed to establish a secure connection to {expected_host} while "
            f"fetching {url}"
        )

    def test_missing_python_ssl_support(
        self, monkeypatch: pytest.MonkeyPatch, session: PipSession
    ) -> None:
        # This is unfortunate, but there is no good way of mocking a missing
        # ssl module without reloading import trickery (which is worse).
        monkeypatch.setattr(HTTPSConnectionPool, "ConnectionCls", DummyConnection)
        url = "https://user:password@example.com/"
        with pytest.raises(SSLMissingError) as e:
            session.get(url)
        message, context = render_diagnostic_error(e.value)
        assert message == (
            "Failed to establish a secure connection for "
            "https://user:****@example.com/"
        )
        assert "password" not in message
        assert context == "The 'ssl' module is unavailable but required for HTTPS URLs"

    def test_uses_failed_request_url(
        self, monkeypatch: pytest.MonkeyPatch, session: PipSession
    ) -> None:
        """Redirect failures should report the final URL that actually failed."""
        failed_request = requests.Request("GET", "https://example.com/final").prepare()

        def request(
            self: requests.Session,
            method: str,
            url: str,
            *args: object,
            **kwargs: object,
        ) -> None:
            raise requests.ConnectionError(
                ConnectionError("Network Error"), request=failed_request
            )

        monkeypatch.setattr(requests.Session, "request", request)

        with pytest.raises(ConnectionFailedError) as e:
            session.get("https://example.com/start")

        message, _ = render_diagnostic_error(e.value)
        assert message == (
            "Failed to connect to example.com while fetching "
            "https://example.com/final"
        )

    @pytest.mark.network
    def test_broken_proxy(self, session: PipSession) -> None:
        url = "https://pypi.org/"
        proxy = "https://404.example.invalid"
        session.proxies = {"https": proxy}
        with pytest.raises(ProxyConnectionError) as e:
            session.get(url)
        message, _ = render_diagnostic_error(e.value)
        assert message == f"Failed to connect to proxy {proxy}:443 while fetching {url}"


@pytest.mark.parametrize("cached", [False, True])
def test_system_only_does_not_add_default_bundle(tmp_path: Path, cached: bool) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with PipSession(
        ssl_context=context,
        system_certs_only=True,
        cache=str(tmp_path) if cached else None,
    ) as session:
        adapter = session.get_adapter("https://example.invalid/")
        request = requests.Request("GET", "https://example.invalid/").prepare()
        conn = adapter.get_connection_with_tls_context(request, True)
        adapter.cert_verify(conn, request.url, True, None)
        assert conn.cert_reqs == "CERT_REQUIRED"
        assert conn.ca_certs is None
        assert conn.ca_cert_dir is None
        assert context.verify_mode == ssl.CERT_REQUIRED


def test_system_only_custom_bundle_has_separate_context(
    tmp_path: Path,
) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with PipSession(ssl_context=context, system_certs_only=True) as session:
        adapter = session.get_adapter("https://example.invalid/")
        request = requests.Request("GET", "https://example.invalid/").prepare()
        _, attrs = adapter.build_connection_pool_key_attributes(
            request, str(tmp_path / "custom.pem")
        )
        assert attrs["ssl_context"] is None


@pytest.mark.parametrize(
    "flags, system_only, legacy_mode, cache_name",
    [
        ([], True, None, "http-v2-system-certs-only"),
        (["--use-feature=truststore-only"], True, None, "http-v2-system-certs-only"),
        (
            ["--use-deprecated=legacy-mixed-certs"],
            False,
            "legacy-mixed-certs",
            "http-v2",
        ),
        (["--use-deprecated=legacy-certs"], False, "legacy-certs", "http-v2"),
    ],
    ids=["default", "explicit-system", "mixed", "certifi-only"],
)
def test_certificate_mode_is_forwarded_to_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    flags: list[str],
    system_only: bool,
    legacy_mode: str | None,
    cache_name: str,
) -> None:
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.delenv("PIP_USE_FEATURE", raising=False)
    monkeypatch.delenv("PIP_USE_DEPRECATED", raising=False)
    _, session = TestSessionProxy._build_session(
        monkeypatch, [*flags, "--cache-dir", str(tmp_path), "example"]
    )
    with session:
        assert session.pip_system_certs_only is system_only
        assert session.pip_legacy_certs_mode == legacy_mode
        adapter = session.get_adapter("https://example.invalid/")
        assert isinstance(adapter, CacheControlAdapter)
        assert isinstance(adapter.cache, SafeFileCache)
        assert Path(adapter.cache.directory) == tmp_path / cache_name


@pytest.mark.parametrize(
    "flags",
    [
        ["--use-feature=truststore-only", "--use-deprecated=legacy-certs"],
        ["--use-feature=truststore-only", "--use-deprecated=legacy-mixed-certs"],
        ["--use-deprecated=legacy-certs", "--use-deprecated=legacy-mixed-certs"],
    ],
)
def test_conflicting_certificate_modes(
    monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.delenv("PIP_USE_FEATURE", raising=False)
    monkeypatch.delenv("PIP_USE_DEPRECATED", raising=False)
    with pytest.raises(CommandError, match="conflicts with"):
        TestSessionProxy._build_session(monkeypatch, [*flags, "example"])


def test_default_falls_back_only_if_truststore_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.delenv("PIP_USE_FEATURE", raising=False)
    monkeypatch.delenv("PIP_USE_DEPRECATED", raising=False)

    def unavailable(*, strict: bool = True) -> None:
        if strict:
            raise CommandError("requires a supported system trust store")

    monkeypatch.setattr(index_command, "_create_system_only_ssl_context", unavailable)
    _, session = TestSessionProxy._build_session(monkeypatch, ["example"])
    with session:
        assert not session.pip_system_certs_only
        assert session.pip_legacy_certs_mode == "legacy-certs"
    with pytest.raises(CommandError, match="requires a supported system trust store"):
        TestSessionProxy._build_session(
            monkeypatch, ["--use-feature=truststore-only", "example"]
        )


@pytest.mark.parametrize("cached", [False, True], ids=["direct", "cached"])
def test_system_only_tls_policy_over_loopback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cert_factory: Callable[[], str],
    cached: bool,
) -> None:
    # A local certificate stands in for a root trusted only by the bundle.
    # No actual OS trust store is modified.
    server_cert = cert_factory()
    monkeypatch.setattr(requests.adapters, "DEFAULT_CA_BUNDLE_PATH", server_cert)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(server_cert)
    server = make_mock_server(ssl_context=server_context)
    server.mock.return_value = text_html_response("TLS verified")
    url = f"https://localhost:{server.port}/"
    cache = str(tmp_path / "cache") if cached else None

    with server_running(server):
        # The old adapter behavior trusts its bundled CA.
        with PipSession() as session:
            session.trust_env = False
            assert session.get(url, timeout=5).status_code == 200

        # A context without any trusted CA must fail closed.
        empty_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with PipSession(
            ssl_context=empty_context, system_certs_only=True, cache=cache
        ) as session:
            session.trust_env = False
            with pytest.raises(SSLVerificationError):
                session.get(url, timeout=5)

            # An explicitly selected bundle still works, but must not modify
            # the default system-only context or make subsequent TLS trust it.
            assert session.get(url, verify=server_cert, timeout=5).status_code == 200
            with pytest.raises(SSLVerificationError):
                session.get(url + "?default-trust", timeout=5)

        # Simulate a system store that includes this certificate.
        trusted_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        trusted_context.load_verify_locations(server_cert)
        with PipSession(ssl_context=trusted_context, system_certs_only=True) as session:
            session.trust_env = False
            assert session.get(url, timeout=5).status_code == 200


def test_native_system_only_does_not_trust_simulated_bundle(
    monkeypatch: pytest.MonkeyPatch, cert_factory: Callable[[], str]
) -> None:
    from pip._internal.cli.index_command import _create_system_only_ssl_context

    server_cert = cert_factory()
    monkeypatch.setattr(requests.adapters, "DEFAULT_CA_BUNDLE_PATH", server_cert)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(server_cert)
    server = make_mock_server(ssl_context=server_context)
    server.mock.return_value = text_html_response("TLS verified")

    # This exercises the platform-native truststore rather than a plain
    # SSLContext. A freshly generated certificate must not be trusted.
    with (
        server_running(server),
        PipSession(
            ssl_context=_create_system_only_ssl_context(), system_certs_only=True
        ) as session,
    ):
        session.trust_env = False
        with pytest.raises(SSLVerificationError):
            session.get(f"https://localhost:{server.port}/", timeout=5)
