from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from importlib.metadata import entry_points
from pathlib import Path

from pip._internal.exceptions import InstallationError
from pip._internal.models.plugin import LoadedPlugin, plugin_from_module

logger = logging.getLogger(__name__)
_loaded_plugins: list[LoadedPlugin] = []


def load_plugins() -> None:
    _loaded_plugins.clear()
    for entrypoint in entry_points(group="pip.plugins"):
        try:
            module = entrypoint.load()
        except ModuleNotFoundError:
            logger.warning("Tried to load plugin %s but failed", entrypoint.name)
            continue
        plugin = plugin_from_module(entrypoint.name, module)
        if plugin is not None:
            _loaded_plugins.append(plugin)


@contextlib.contextmanager
def _handle_plugin_error(plugin_name: str) -> Iterator[None]:
    try:
        yield
    except Exception as e:
        raise InstallationError(f"Plugin {plugin_name}: {e}") from e


def plugin_pre_download_hook(url: str, filename: str, digest: str | None) -> None:
    for plugin in _loaded_plugins:
        with _handle_plugin_error(plugin.name):
            plugin.pre_download(url=url, filename=filename, digest=digest)


def plugin_pre_extract_hook(dist: Path) -> None:
    for plugin in _loaded_plugins:
        with _handle_plugin_error(plugin.name):
            plugin.pre_extract(dist)
