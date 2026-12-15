from __future__ import annotations

import json
from importlib.resources import files

from pip import __version__


def test_vendored_sbom_identifies_pip() -> None:
    path = files("pip._vendor").joinpath("bom.cdx.json")
    sbom = json.loads(path.read_text(encoding="utf-8"))
    root = sbom["metadata"]["component"]
    (listed_root,) = (c for c in sbom["components"] if c["bom-ref"] == root["bom-ref"])

    for component in (root, listed_root):
        assert component["version"] == __version__
        assert component["purl"] == f"pkg:pypi/pip@{__version__}"
        assert component["bom-ref"] == component["purl"]
    assert any(
        dep["ref"] == root["bom-ref"] and dep.get("dependsOn")
        for dep in sbom["dependencies"]
    )
