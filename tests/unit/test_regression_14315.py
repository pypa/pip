"""Regression tests for pip #14315 (fragment-only hash parsing)."""
from pip._internal.models.link import Link, LinkHash

H = "a" * 64


def test_query_string_hash_ignored() -> None:
    assert not Link(f"https://example.com/pkg.whl?token=x&sha256={H}").has_hash


def test_fragment_hash_still_parsed() -> None:
    link = Link(f"https://example.com/pkg.whl#sha256={H}")
    assert link.has_hash
    assert link.hash == H


def test_fragment_subdirectory_hash_still_parsed() -> None:
    link = Link(f"https://example.com/pkg.whl#subdirectory=setup&sha256={H}")
    assert link.has_hash
    assert link.hash == H


def test_find_hash_url_fragment_query_only() -> None:
    assert LinkHash.find_hash_url_fragment(f"https://e.com/p?x=1&sha256={H}") is None
