from collections.abc import Callable
from typing import Any

import pytest

from tests.lib import PipTestEnvironment, TestPipResult

PipRunner = Callable[..., TestPipResult]


@pytest.fixture
def pip_no_truststore(script: PipTestEnvironment) -> PipRunner:
    def pip(*args: str, **kwargs: Any) -> TestPipResult:
        return script.pip(*args, "--use-deprecated=legacy-certs", **kwargs)

    return pip


@pytest.mark.network
@pytest.mark.parametrize(
    "package",
    [
        "INITools",
        "https://github.com/pypa/pip-test-package/archive/refs/heads/master.zip",
    ],
    ids=["PyPI", "GitHub"],
)
def test_no_truststore_can_install(
    script: PipTestEnvironment,
    pip_no_truststore: PipRunner,
    package: str,
) -> None:
    result = pip_no_truststore("install", package)
    assert "Successfully installed" in result.stdout


@pytest.mark.network
@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--use-deprecated=legacy-mixed-certs"],
    ],
    ids=["system-default", "legacy-mixed"],
)
def test_certificate_modes_can_install(
    script: PipTestEnvironment, flags: list[str]
) -> None:
    result = script.pip("install", "INITools", *flags)
    assert "Successfully installed" in result.stdout
