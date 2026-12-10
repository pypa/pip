import collections
import hashlib

import pytest

from tests.lib import (
    PipTestEnvironment,
    create_basic_sdist_for_package,
    create_basic_wheel_for_package,
)

_FindLinks = collections.namedtuple(
    "_FindLinks",
    "index_html sdist_hash wheel_hash",
)


def _create_find_links(script: PipTestEnvironment) -> _FindLinks:
    sdist_path = create_basic_sdist_for_package(script, "base", "0.1.0")
    wheel_path = create_basic_wheel_for_package(script, "base", "0.1.0")

    sdist_hash = hashlib.sha256(sdist_path.read_bytes()).hexdigest()
    wheel_hash = hashlib.sha256(wheel_path.read_bytes()).hexdigest()

    index_html = script.scratch_path / "index.html"
    index_html.write_text(f"""
        <!DOCTYPE html>
        <a href="{sdist_path.as_uri()}#sha256={sdist_hash}">{sdist_path.stem}</a>
        <a href="{wheel_path.as_uri()}#sha256={wheel_hash}">{wheel_path.stem}</a>
        """.strip())

    return _FindLinks(index_html, sdist_hash, wheel_hash)


@pytest.mark.parametrize(
    "use_constraints_file", [False, True], ids=["requirements", "constraints"]
)
def test_no_require_hashes_prefers_user_hash(
    script: PipTestEnvironment, use_constraints_file: bool
) -> None:
    wheel_path = create_basic_wheel_for_package(
        script, "base", "0.1.0", depends=["child"]
    )
    child_path = create_basic_wheel_for_package(script, "child", "0.1.0")
    wheel_hash = hashlib.sha256(wheel_path.read_bytes()).hexdigest()
    child_hash = hashlib.sha256(child_path.read_bytes()).hexdigest()
    wrong_hash = "0" * 64

    index_html = script.scratch_path / "index.html"
    index_html.write_text(
        f'<a href="{wheel_path.as_uri()}#sha256={wheel_hash}">base</a>\n'
        f'<a href="{child_path.as_uri()}#sha256={wrong_hash}">child</a>\n'
    )
    requirements_txt = script.scratch_path / "requirements.txt"
    hashes_txt = requirements_txt
    if use_constraints_file:
        requirements_txt.write_text("base\n")
        hashes_txt = script.scratch_path / "constraints.txt"
    hashes_txt.write_text(f"base==0.1.0 --hash=sha256:{wrong_hash}\n")

    args = (
        "--no-cache-dir",
        "--no-require-hashes",
        *(("--constraint", hashes_txt) if use_constraints_file else ()),
        "--requirement",
        requirements_txt,
    )
    result = script.pip_install_local(*args, find_links=index_html, expect_error=True)

    assert "THESE PACKAGES DO NOT MATCH THE HASHES" in result.stderr
    assert f"Expected sha256 {wrong_hash}" in result.stderr
    assert f"Got        {wheel_hash}" in result.stderr
    result.assert_not_installed("base")
    result.assert_not_installed("child")

    # Requirements without supplied hashes still use index hashes.
    hashes_txt.write_text(f"base==0.1.0 --hash=sha256:{wheel_hash}\n")
    result = script.pip_install_local(*args, find_links=index_html, expect_error=True)

    assert "THESE PACKAGES DO NOT MATCH THE HASHES" in result.stderr
    assert f"Expected sha256 {wrong_hash}" in result.stderr
    assert f"Got        {child_hash}" in result.stderr
    result.assert_not_installed("base")
    result.assert_not_installed("child")

    # A matching supplied hash must also allow a mismatching index hash.
    index_html.write_text(
        f'<a href="{wheel_path.as_uri()}#sha256={wrong_hash}">base</a>\n'
        f'<a href="{child_path.as_uri()}#sha256={child_hash}">child</a>\n'
    )
    result = script.pip_install_local(*args, find_links=index_html)

    result.assert_installed("base", editable=False)
    result.assert_installed("child", editable=False)


@pytest.mark.parametrize(
    "requirements_template, message",
    [
        (
            """
            base==0.1.0 --hash=sha256:{sdist_hash} --hash=sha256:{wheel_hash}
            base==0.1.0 --hash=sha256:{sdist_hash} --hash=sha256:{wheel_hash}
            """,
            "Checked 2 links for project {name!r} against 2 hashes "
            "(2 matches, 0 no digest): discarding no candidates",
        ),
        (
            # Different hash lists: every line's group must match (#14486).
            """
            base==0.1.0 --hash=sha256:{sdist_hash} --hash=sha256:{wheel_hash}
            base==0.1.0 --hash=sha256:{sdist_hash}
            """,
            "Checked 2 links for project {name!r} against 3 hashes "
            "(1 matches, 0 no digest): discarding 1 non-matches",
        ),
    ],
    ids=["identical", "intersect"],
)
def test_new_resolver_hash_intersect(
    script: PipTestEnvironment, requirements_template: str, message: str
) -> None:
    find_links = _create_find_links(script)

    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(
        requirements_template.format(
            sdist_hash=find_links.sdist_hash,
            wheel_hash=find_links.wheel_hash,
        ),
    )

    result = script.pip(
        "install",
        "--no-build-isolation",
        "--no-cache-dir",
        "--no-deps",
        "--no-index",
        "--find-links",
        find_links.index_html,
        "-vv",
        "--requirement",
        requirements_txt,
    )

    assert message.format(name="base") in result.stdout, str(result)


def test_new_resolver_hash_intersect_from_constraint(
    script: PipTestEnvironment,
) -> None:
    find_links = _create_find_links(script)
    sdist_hash = find_links.sdist_hash

    constraints_txt = script.scratch_path / "constraints.txt"
    constraints_txt.write_text(f"base==0.1.0 --hash=sha256:{sdist_hash}")
    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(
        f"""
        base==0.1.0 --hash=sha256:{sdist_hash} --hash=sha256:{find_links.wheel_hash}
        """,
    )

    result = script.pip(
        "install",
        "--no-build-isolation",
        "--no-cache-dir",
        "--no-deps",
        "--no-index",
        "--find-links",
        find_links.index_html,
        "-vv",
        "--constraint",
        constraints_txt,
        "--requirement",
        requirements_txt,
    )

    message = (
        "Checked 2 links for project {name!r} against 3 hashes "
        "(1 matches, 0 no digest): discarding 1 non-matches"
    ).format(name="base")
    assert message in result.stdout, str(result)


@pytest.mark.parametrize(
    "requirements_template, constraints_template",
    [
        (
            """
            base==0.1.0 --hash=sha256:{sdist_hash}
            base==0.1.0 --hash=sha256:{wheel_hash}
            """,
            "",
        ),
        (
            "base==0.1.0 --hash=sha256:{sdist_hash}",
            "base==0.1.0 --hash=sha256:{wheel_hash}",
        ),
    ],
    ids=["both-requirements", "one-each"],
)
def test_new_resolver_hash_intersect_empty(
    script: PipTestEnvironment,
    requirements_template: str,
    constraints_template: str,
) -> None:
    find_links = _create_find_links(script)

    constraints_txt = script.scratch_path / "constraints.txt"
    constraints_txt.write_text(
        constraints_template.format(
            sdist_hash=find_links.sdist_hash,
            wheel_hash=find_links.wheel_hash,
        ),
    )

    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(
        requirements_template.format(
            sdist_hash=find_links.sdist_hash,
            wheel_hash=find_links.wheel_hash,
        ),
    )

    result = script.pip(
        "install",
        "--no-build-isolation",
        "--no-cache-dir",
        "--no-deps",
        "--no-index",
        "--find-links",
        find_links.index_html,
        "--constraint",
        constraints_txt,
        "--requirement",
        requirements_txt,
        expect_error=True,
    )

    assert (
        "THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE."
    ) in result.stderr, str(result)


def test_new_resolver_hash_intersect_empty_from_constraint(
    script: PipTestEnvironment,
) -> None:
    find_links = _create_find_links(script)

    constraints_txt = script.scratch_path / "constraints.txt"
    constraints_txt.write_text(
        f"""
        base==0.1.0 --hash=sha256:{find_links.sdist_hash}
        base==0.1.0 --hash=sha256:{find_links.wheel_hash}
        """,
    )

    result = script.pip(
        "install",
        "--no-cache-dir",
        "--no-deps",
        "--no-index",
        "--find-links",
        find_links.index_html,
        "--constraint",
        constraints_txt,
        "base==0.1.0",
        expect_error=True,
    )

    message = "THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE."
    assert message in result.stderr, str(result)


@pytest.mark.parametrize("constrain_by_hash", [False, True])
def test_new_resolver_hash_requirement_and_url_constraint_can_succeed(
    script: PipTestEnvironment,
    constrain_by_hash: bool,
) -> None:
    wheel_path = create_basic_wheel_for_package(script, "base", "0.1.0")

    wheel_hash = hashlib.sha256(wheel_path.read_bytes()).hexdigest()

    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(
        f"""
        base==0.1.0 --hash=sha256:{wheel_hash}
        """,
    )

    constraints_txt = script.scratch_path / "constraints.txt"
    constraint_text = f"base @ {wheel_path.as_uri()}\n"
    if constrain_by_hash:
        constraint_text += f"base==0.1.0 --hash=sha256:{wheel_hash}\n"
    constraints_txt.write_text(constraint_text)

    script.pip(
        "install",
        "--no-cache-dir",
        "--no-index",
        "--constraint",
        constraints_txt,
        "--requirement",
        requirements_txt,
    )

    script.assert_installed(base="0.1.0")


@pytest.mark.parametrize("constrain_by_hash", [False, True])
def test_new_resolver_hash_requirement_and_url_constraint_can_fail(
    script: PipTestEnvironment,
    constrain_by_hash: bool,
) -> None:
    wheel_path = create_basic_wheel_for_package(script, "base", "0.1.0")
    other_path = create_basic_wheel_for_package(script, "other", "0.1.0")

    other_hash = hashlib.sha256(other_path.read_bytes()).hexdigest()

    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(
        f"""
        base==0.1.0 --hash=sha256:{other_hash}
        """,
    )

    constraints_txt = script.scratch_path / "constraints.txt"
    constraint_text = f"base @ {wheel_path.as_uri()}\n"
    if constrain_by_hash:
        constraint_text += f"base==0.1.0 --hash=sha256:{other_hash}\n"
    constraints_txt.write_text(constraint_text)

    result = script.pip(
        "install",
        "--no-cache-dir",
        "--no-index",
        "--constraint",
        constraints_txt,
        "--requirement",
        requirements_txt,
        expect_error=True,
    )

    assert (
        "THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE."
    ) in result.stderr, str(result)

    script.assert_not_installed("base", "other")


def test_new_resolver_unpinned_requirement_with_pinned_hash_constraint(
    script: PipTestEnvironment,
) -> None:
    """Regression test for https://github.com/pypa/pip/issues/9243.

    An unpinned requirement combined with a constraints file that supplies both an
    ``==`` pin and ``--hash`` for that distribution used to fail with ``HashUnpinned``:

    > In --require-hashes mode, all requirements must have their versions pinned with ==

    This was because "is_pinned" could not be true for the unpinned requirement, even
    though the constraint did have a pin that was being enforced.
    """
    find_links = _create_find_links(script)

    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text("base\n")

    constraints_txt = script.scratch_path / "constraints.txt"
    constraints_txt.write_text(f"base==0.1.0 --hash=sha256:{find_links.wheel_hash}\n")

    script.pip(
        "install",
        "--no-cache-dir",
        "--no-deps",
        "--no-index",
        "--find-links",
        find_links.index_html,
        "--constraint",
        constraints_txt,
        "--requirement",
        requirements_txt,
    )

    script.assert_installed(base="0.1.0")


def test_new_resolver_hash_with_extras(script: PipTestEnvironment) -> None:
    parent_with_extra_path = create_basic_wheel_for_package(
        script, "parent_with_extra", "0.1.0", depends=["child[extra]"]
    )
    parent_with_extra_hash = hashlib.sha256(
        parent_with_extra_path.read_bytes()
    ).hexdigest()

    parent_without_extra_path = create_basic_wheel_for_package(
        script, "parent_without_extra", "0.1.0", depends=["child"]
    )
    parent_without_extra_hash = hashlib.sha256(
        parent_without_extra_path.read_bytes()
    ).hexdigest()

    child_path = create_basic_wheel_for_package(
        script, "child", "0.1.0", extras={"extra": ["extra"]}
    )
    child_hash = hashlib.sha256(child_path.read_bytes()).hexdigest()

    # Newer release
    create_basic_wheel_for_package(
        script, "child", "0.2.0", extras={"extra": ["extra"]}
    )

    extra_path = create_basic_wheel_for_package(script, "extra", "0.1.0")
    extra_hash = hashlib.sha256(extra_path.read_bytes()).hexdigest()

    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(
        f"""
        child[extra]==0.1.0 --hash=sha256:{child_hash}
        parent_with_extra==0.1.0 --hash=sha256:{parent_with_extra_hash}
        parent_without_extra==0.1.0 --hash=sha256:{parent_without_extra_hash}
        extra==0.1.0 --hash=sha256:{extra_hash}
        """,
    )

    script.pip(
        "install",
        "--no-cache-dir",
        "--no-index",
        "--find-links",
        script.scratch_path,
        "--requirement",
        requirements_txt,
    )

    script.assert_installed(
        parent_with_extra="0.1.0",
        parent_without_extra="0.1.0",
        child="0.1.0",
        extra="0.1.0",
    )


def _multi_line_hashes(script: PipTestEnvironment) -> dict[str, str]:
    """Right/wrong sha256/sha384/sha512 digests for the find-links wheel."""
    find_links = _create_find_links(script)
    wheel = find_links.index_html.parent / "base-0.1.0-py3-none-any.whl"
    # create_basic_wheel_for_package puts wheels in scratch; locate via glob.
    wheels = sorted(script.scratch_path.glob("base-0.1.0*.whl"))
    assert wheels, list(script.scratch_path.iterdir())
    data = wheels[0].read_bytes()
    return {
        "find_links": find_links,  # type: ignore[dict-item]
        "r256": hashlib.sha256(data).hexdigest(),
        "r384": hashlib.sha384(data).hexdigest(),
        "r512": hashlib.sha512(data).hexdigest(),
        "w256": "0" * 64,
        "w384": "0" * 96,
    }


def _run_multi_line_hash_case(
    script: PipTestEnvironment,
    hashes: dict[str, str],
    requirements: str,
    constraints: str,
    expect_error: bool,
) -> None:
    find_links = hashes["find_links"]  # type: ignore[assignment]
    requirements_txt = script.scratch_path / "requirements.txt"
    requirements_txt.write_text(requirements)
    constraints_txt = script.scratch_path / "constraints.txt"
    constraints_txt.write_text(constraints)
    result = script.pip(
        "install",
        "--no-cache-dir",
        "--no-deps",
        "--no-index",
        "--find-links",
        find_links.index_html,
        "--constraint",
        constraints_txt,
        "--requirement",
        requirements_txt,
        expect_error=expect_error,
    )
    if expect_error:
        assert "DO NOT MATCH THE HASHES" in result.stderr, str(result)
        script.assert_not_installed("base")
    else:
        script.assert_installed(base="0.1.0")


@pytest.mark.parametrize(
    "requirements_template,constraints_template,expect_error",
    [
        # B1/B2: order independence for requirement lines.
        (
            "base==0.1.0 --hash=sha256:{r256}\nbase==0.1.0 --hash=sha256:{w256}\n",
            "",
            True,
        ),
        (
            "base==0.1.0 --hash=sha256:{w256}\nbase==0.1.0 --hash=sha256:{r256}\n",
            "",
            True,
        ),
        # B3: different algorithms across requirement lines.
        (
            "base==0.1.0 --hash=sha256:{r256}\nbase==0.1.0 --hash=sha384:{w384}\n",
            "",
            True,
        ),
        # B4: constraint hash enforced alongside requirement hash.
        (
            "base==0.1.0 --hash=sha256:{r256}\n",
            "base==0.1.0 --hash=sha256:{w256}\n",
            True,
        ),
        # A1: constraint lines with different (right) algorithms install.
        (
            "base\n",
            "base==0.1.0 --hash=sha256:{r256}\nbase==0.1.0 --hash=sha384:{r384}\n",
            False,
        ),
        # A2/A3: one wrong group refuses even if another group matches.
        (
            "base\n",
            "base==0.1.0 --hash=sha256:{w256}\n"
            "base==0.1.0 --hash=sha384:{w384}\n"
            "base==0.1.0 --hash=sha512:{r512}\n",
            True,
        ),
        (
            "base\n",
            "base==0.1.0 --hash=sha256:{r256}\n"
            "base==0.1.0 --hash=sha384:{w384}\n"
            "base==0.1.0 --hash=sha512:{r512}\n",
            True,
        ),
        # Requirement lines with different right algorithms install.
        (
            "base==0.1.0 --hash=sha256:{r256}\nbase==0.1.0 --hash=sha384:{r384}\n",
            "",
            False,
        ),
    ],
    ids=[
        "B1-req-right-then-wrong",
        "B2-req-wrong-then-right",
        "B3-req-right256-wrong384",
        "B4-req-right-constraint-wrong",
        "A1-constraint-right256-right384",
        "A2-constraint-wrong-wrong-right512",
        "A3-constraint-right-wrong384-right512",
        "req-right256-right384",
    ],
)
def test_new_resolver_multi_line_hashes_14486(
    script: PipTestEnvironment,
    requirements_template: str,
    constraints_template: str,
    expect_error: bool,
) -> None:
    """Every line's hash group must match; within a line hashes are alternatives.

    Regression tests for https://github.com/pypa/pip/issues/14486.
    """
    hashes = _multi_line_hashes(script)
    _run_multi_line_hash_case(
        script,
        hashes,
        requirements_template.format(**hashes),
        constraints_template.format(**hashes),
        expect_error=expect_error,
    )
