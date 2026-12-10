from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import TYPE_CHECKING, BinaryIO, NoReturn

from pip._internal.exceptions import HashMismatch, HashMissing, InstallationError
from pip._internal.utils.misc import read_chunks

if TYPE_CHECKING:
    from collections.abc import Mapping
    from hashlib import _Hash

# The recommended hash algo of the moment. Change this whenever the state of
# the art changes; it won't hurt backward compatibility.
FAVORITE_HASH = "sha256"


# Names of hashlib algorithms allowed by the --hash option and ``pip hash``
# Currently, those are the ones at least as collision-resistant as sha256.
STRONG_HASHES = ["sha256", "sha384", "sha512"]


class Hashes:
    """A wrapper that builds multiple hashes at once and checks them against
    known-good values

    """

    def __init__(
        self,
        hashes: dict[str, list[str]] | None = None,
        *,
        extra_groups: Iterable[dict[str, list[str]]] | None = None,
    ) -> None:
        """
        :param hashes: A dict of algorithm names pointing to lists of allowed
            hex digests
        :param extra_groups: Additional hash groups that must each match.
            Each group is a dict like ``hashes``; hashes within a group are
            alternatives (any one match suffices), but every group must
            match. Used when several requirement lines give hashes for the
            same project (issue #14486): every line's group must match.
        """
        allowed = {}
        if hashes is not None:
            for alg, keys in hashes.items():
                # Make sure values are always sorted (to ease equality checks)
                allowed[alg] = [k.lower() for k in sorted(keys)]
        self._allowed = allowed
        self._extra_groups: tuple[dict[str, list[str]], ...] = ()
        if extra_groups:
            norm: list[dict[str, list[str]]] = []
            for group in extra_groups:
                if not group:
                    continue
                norm.append(
                    {
                        alg: [k.lower() for k in sorted(keys)]
                        for alg, keys in group.items()
                    }
                )
            self._extra_groups = tuple(norm)

    @property
    def _groups(self) -> tuple[dict[str, list[str]], ...]:
        groups: list[dict[str, list[str]]] = []
        if self._allowed:
            groups.append(self._allowed)
        groups.extend(self._extra_groups)
        return tuple(groups)

    @property
    def allowed(self) -> dict[str, list[str]]:
        """Union of all groups, for display / legacy callers."""
        union: dict[str, list[str]] = {}
        for group in self._groups:
            for alg, digests in group.items():
                union.setdefault(alg, [])
                for d in digests:
                    if d not in union[alg]:
                        union[alg].append(d)
        for alg in union:
            union[alg].sort()
        return union

    def __and__(self, other: Hashes) -> Hashes:
        if not isinstance(other, Hashes):
            return NotImplemented

        # If either of the Hashes object is entirely empty (i.e. no hash
        # specified at all), all hashes from the other object are allowed.
        if not other:
            return self
        if not self:
            return other

        # Otherwise only hashes that present in both objects are allowed.
        # Groups are preserved separately (see issue #14486): intersecting
        # two single-line Hashes unions their digests per algorithm, which
        # is used for finder filtering. The grouped form is built by
        # ``merge_groups`` at combination sites so every line must match.
        new = {}
        for alg, values in other._allowed.items():
            if alg not in self._allowed:
                continue
            new[alg] = [v for v in values if v in self._allowed[alg]]
        return Hashes(new)

    @property
    def digest_count(self) -> int:
        return sum(len(d) for g in self._groups for d in g.values())

    @property
    def has_groups(self) -> bool:
        return len(self._groups) > 1

    def is_hash_allowed(self, hash_name: str, hex_digest: str) -> bool:
        """Return whether the given hex digest is allowed by any group."""
        hex_digest = hex_digest.lower()
        return any(
            hex_digest in group.get(hash_name, []) for group in self._groups
        )

    def check_against_chunks(self, chunks: Iterable[bytes]) -> None:
        """Check good hashes against ones built from iterable of chunks of
        data.

        Raise HashMismatch if none match.

        """
        gots = {}
        for group in self._groups:
            for hash_name in group.keys():
                if hash_name in gots:
                    continue
                try:
                    gots[hash_name] = hashlib.new(hash_name)
                except (ValueError, TypeError):
                    raise InstallationError(f"Unknown hash name: {hash_name}")

        for chunk in chunks:
            for hash in gots.values():
                hash.update(chunk)

        # Every group must match (any digest within a group suffices).
        # Single-group Hashes keep historic any-algorithm semantics.
        for group in self._groups:
            if any(
                gots[hash_name].hexdigest() in digests
                for hash_name, digests in group.items()
            ):
                continue
            if len(self._groups) > 1:
                self._raise_merged(gots, group)
            self._raise(gots)
        return

    def _raise(self, gots: dict[str, _Hash]) -> NoReturn:
        raise HashMismatch(self._allowed, gots)

    def _raise_merged(
        self, gots: dict[str, _Hash], group: dict[str, list[str]]
    ) -> NoReturn:
        # Report the failing group, plus its algorithms' gots.
        raise HashMismatch(group, {k: gots[k] for k in group if k in gots})

    def check_against_file(self, file: BinaryIO) -> None:
        """Check good hashes against a file-like object

        Raise HashMismatch if none match.

        """
        return self.check_against_chunks(read_chunks(file))

    def check_against_path(self, path: str) -> None:
        with open(path, "rb") as file:
            return self.check_against_file(file)

    def has_one_of(self, hashes: Mapping[str, str]) -> bool:
        """Return whether every group has one of the given hashes.

        For single-group Hashes this is historic any-match. For grouped
        Hashes every group must have a match among ``hashes``.
        """
        groups = self._groups
        if not groups:
            return False
        for group in groups:
            if not any(
                digest in group.get(hash_name, [])
                for hash_name, digest in hashes.items()
            ):
                return False
        return True

    def __bool__(self) -> bool:
        """Return whether I know any known-good hashes."""
        return bool(self._allowed) or bool(self._extra_groups)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Hashes):
            return NotImplemented
        return self._allowed == other._allowed and self._extra_groups == other._extra_groups

    def __hash__(self) -> int:
        return hash(
            ",".join(
                sorted(
                    ":".join((alg, digest))
                    for group in self._groups
                    for alg, digest_list in group.items()
                    for digest in digest_list
                )
            )
        )


def merge_hash_groups(
    groups: Iterable[Mapping[str, Iterable[str]]],
) -> Hashes:
    """Build grouped Hashes where every non-empty group must match.

    Empty groups are dropped. Identical groups are deduplicated.
    """
    norm: list[dict[str, list[str]]] = []
    seen: set[tuple[tuple[str, tuple[str, ...]], ...]] = set()
    for group in groups:
        if not group:
            continue
        g = {
            alg: sorted({d.lower() for d in digests}) for alg, digests in group.items()
        }
        if not any(g.values()):
            continue
        key = tuple(sorted((a, tuple(v)) for a, v in g.items()))
        if key in seen:
            continue
        seen.add(key)
        norm.append(g)
    if not norm:
        return Hashes()
    first, rest = norm[0], norm[1:]
    return Hashes(first, extra_groups=rest)


def union_hash_options(
    *options: Mapping[str, Iterable[str]],
) -> dict[str, list[str]]:
    """Union per-algorithm digests across hash_options dicts."""
    union: dict[str, list[str]] = {}
    for opts in options:
        for alg, digests in opts.items():
            cur = union.setdefault(alg, [])
            for d in digests:
                if d.lower() not in cur:
                    cur.append(d.lower())
    for alg in union:
        union[alg].sort()
    return union


def intersect_hash_options_per_line(
    groups: Iterable[Mapping[str, Iterable[str]]],
) -> dict[str, list[str]]:
    """Per-algorithm intersection keeping single-line algorithms.

    For each algorithm, if multiple lines declare it, keep digests present
    in every declaring line; if only one line declares it, keep that
    line's digests. Empty list values are dropped. This is the union form
    used for the template pin shim (issue #14486 A1).
    """
    group_list = [g for g in groups if g]
    if not group_list:
        return {}
    algs: set[str] = set()
    for g in group_list:
        algs.update(g.keys())
    result: dict[str, list[str]] = {}
    for alg in sorted(algs):
        declaring = [
            {d.lower() for d in g[alg]} for g in group_list if alg in g and g[alg]
        ]
        if not declaring:
            continue
        inter = set.intersection(*declaring) if len(declaring) > 1 else declaring[0]
        if inter:
            result[alg] = sorted(inter)
    return result



class MissingHashes(Hashes):
    """A workalike for Hashes used when we're missing a hash for a requirement

    It computes the actual hash of the requirement and raises a HashMissing
    exception showing it to the user.

    """

    def __init__(self) -> None:
        """Don't offer the ``hashes`` kwarg."""
        # Pass our favorite hash in to generate a "gotten hash". With the
        # empty list, it will never match, so an error will always raise.
        super().__init__(hashes={FAVORITE_HASH: []})

    def _raise(self, gots: dict[str, _Hash]) -> NoReturn:
        raise HashMissing(gots[FAVORITE_HASH].hexdigest())
