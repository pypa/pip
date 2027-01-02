from __future__ import annotations

import re
import urllib.parse

from pip._internal.models.direct_url import ArchiveInfo, DirectUrl, DirInfo, VcsInfo
from pip._internal.models.link import Link
from pip._internal.utils.urls import path_to_url
from pip._internal.vcs import vcs

# Whitespace and control characters are not allowed in a URL, and emitting them
# in a requirement string would break the one-requirement-per-line format.
_UNSAFE_CHARS_RE = re.compile(r"[\s\x00-\x1f\x7f-\x9f]")


def _quote_unsafe_chars(value: str) -> str:
    """Percent-encode characters that could break a requirements file line."""
    return _UNSAFE_CHARS_RE.sub(
        lambda match: urllib.parse.quote(match.group(), safe=""), value
    )


def direct_url_as_pep440_direct_reference(direct_url: DirectUrl, name: str) -> str:
    """Convert a DirectUrl to a pip requirement string."""
    direct_url.validate()  # if invalid, this is a pip bug
    requirement = name + " @ "
    fragments = []
    if direct_url.vcs_info:
        requirement += (
            f"{_quote_unsafe_chars(direct_url.vcs_info.vcs)}"
            f"+{_quote_unsafe_chars(direct_url.url)}"
            f"@{_quote_unsafe_chars(direct_url.vcs_info.commit_id)}"
        )
    elif direct_url.archive_info:
        requirement += _quote_unsafe_chars(direct_url.url)
        if direct_url.archive_info.hashes:
            hash_algorithm, hash_value = next(
                iter(direct_url.archive_info.hashes.items())
            )
            fragments.append(
                f"{_quote_unsafe_chars(hash_algorithm)}"
                f"={_quote_unsafe_chars(hash_value)}"
            )
    else:
        assert direct_url.dir_info
        requirement += _quote_unsafe_chars(direct_url.url)
    if direct_url.subdirectory:
        fragments.append("subdirectory=" + _quote_unsafe_chars(direct_url.subdirectory))
    if fragments:
        requirement += "#" + "&".join(fragments)
    return requirement


def direct_url_for_editable(source_dir: str) -> DirectUrl:
    return DirectUrl(
        url=path_to_url(source_dir),
        dir_info=DirInfo(editable=True),
    )


def direct_url_from_link(
    link: Link, source_dir: str | None = None, link_is_in_wheel_cache: bool = False
) -> DirectUrl:
    if link.is_vcs:
        vcs_backend = vcs.get_backend_for_scheme(link.scheme)
        assert vcs_backend
        url, requested_revision, _ = vcs_backend.get_url_rev_and_auth(
            link.url_without_fragment
        )
        # For VCS links, we need to find out and add commit_id.
        if link_is_in_wheel_cache:
            # If the requested VCS link corresponds to a cached
            # wheel, it means the requested revision was an
            # immutable commit hash, otherwise it would not have
            # been cached. In that case we don't have a source_dir
            # with the VCS checkout.
            assert requested_revision
            commit_id = requested_revision
        else:
            # If the wheel was not in cache, it means we have
            # had to checkout from VCS to build and we have a source_dir
            # which we can inspect to find out the commit id.
            assert source_dir
            commit_id = vcs_backend.get_revision(source_dir)
        return DirectUrl(
            url=url,
            vcs_info=VcsInfo(
                vcs=vcs_backend.name,
                commit_id=commit_id,
                requested_revision=requested_revision,
            ),
            subdirectory=link.subdirectory_fragment,
        )
    elif link.is_existing_dir():
        return DirectUrl(
            url=link.url_without_fragment,
            dir_info=DirInfo(),
            subdirectory=link.subdirectory_fragment,
        )
    else:
        if link.hash_name:
            assert link.hash
            hashes = {link.hash_name: link.hash}
        else:
            hashes = None
        return DirectUrl(
            url=link.url_without_fragment,
            archive_info=ArchiveInfo(hashes=hashes),
            subdirectory=link.subdirectory_fragment,
        )
