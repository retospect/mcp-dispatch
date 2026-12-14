"""A candidate and its installed payload must agree with the source inventory."""

import hashlib
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from mcp_dispatch.standard._artifact import installed, verify

ROOTS = frozenset({"src/pkg"})
META = "demo-1.0.0.dist-info"
PAYLOAD = {
    "pkg/__init__.py": b"raise AssertionError('do not import')\n",
    "pkg/api.py": b"def read(): pass\n",
    "pkg/py.typed": b"",
    "pkg/agent_instructions/probe.md": b"An installed guide\n",
}
FILES = {"src/" + path: data for path, data in PAYLOAD.items()}
MEMBERS = {
    **PAYLOAD,
    f"{META}/RECORD": b"manifest",
    f"{META}/METADATA": b"Name: demo\nVersion: 1.0.0\n",
    f"{META}/entry_points.txt": b"[console_scripts]\ndemo = pkg.api:read\n",
}


def wheel(directory: Path, members: dict[str, bytes]) -> Path:
    path = directory / "demo-1.0.0-py3-none-any.whl"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.mkdir("pkg/")
        for name, value in members.items():
            archive.writestr(name, value)
    return path


def site(directory: Path, members: dict[str, bytes]) -> Path:
    root = directory / "site"
    for name, value in members.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    return root


def test_the_artifact_maps_every_owned_file_and_generated_resource(
    tmp_path: Path,
) -> None:
    """An additional import root has the same checks as src without importing it."""
    extra = {"other/__init__.py": b"pass", "other/skills/start.md": b"\x00guide"}
    files = {**FILES, **{"lib/" + k: v for k, v in extra.items()}, "README.md": b"x"}
    generated = {"pkg/rules.json": b'{"revision":7}'}
    members = {**MEMBERS, **generated, **extra}
    path = wheel(tmp_path, members)
    result = verify(files, ROOTS | {"lib/other"}, path, generated=generated)
    assert result.breaches == ()
    assert result.digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result.modules == {
        "pkg/__init__.py": "src/pkg/__init__.py",
        "pkg/api.py": "src/pkg/api.py",
        "other/__init__.py": "lib/other/__init__.py",
    }
    assert result.resources == {
        "pkg/py.typed": "src/pkg/py.typed",
        "pkg/agent_instructions/probe.md": "src/pkg/agent_instructions/probe.md",
        "other/skills/start.md": "lib/other/skills/start.md",
        "pkg/rules.json": "pkg/rules.json",
    }
    with pytest.raises(TypeError):
        result.modules["pkg/api.py"] = "elsewhere"
    with pytest.raises(TypeError):
        result.resources["pkg/py.typed"] = "elsewhere"
    assert installed(result, site(tmp_path, members)) == ()


@pytest.mark.parametrize("name", ["pkg/api.py", "pkg/agent_instructions/probe.md"])
@pytest.mark.parametrize("reason", ["missing", "different"])
def test_a_missing_or_changed_payload_names_its_origin(
    tmp_path: Path, name: str, reason: str
) -> None:
    """A missing guide fails independently of any tests in the package."""
    members = MEMBERS.copy()
    if reason == "missing":
        del members[name]
    else:
        members[name] += b"changed"
    result = verify(FILES, ROOTS, wheel(tmp_path, members))
    (issue,) = result.breaches
    assert (issue.check, issue.file) == ("form.layout", "src/" + name)
    assert name in issue.text


@pytest.mark.parametrize(
    "name",
    ["pkg/extra.py", "pkg/x.sql", "elsewhere.py", "a.pth", "pkg/rules.json"],
)
def test_no_undeclared_outputs_are_trusted(tmp_path: Path, name: str) -> None:
    """Every output except distribution metadata needs a verified origin."""
    result = verify(FILES, ROOTS, wheel(tmp_path, {**MEMBERS, name: b"extra"}))
    assert [(b.check, b.file) for b in result.breaches] == [("form.layout", name)]


@pytest.mark.parametrize(
    "name",
    ["../out", "/out", "pkg//x", "pkg/./x", "C:/x", "pkg\\out", f"{META}/../../out"],
)
def test_archive_paths_do_not_escape_or_normalize(tmp_path: Path, name: str) -> None:
    """Never extract a wheel to check it, even for metadata paths."""
    result = verify(FILES, ROOTS, wheel(tmp_path, {**MEMBERS, name: b"x"}))
    assert result.breaches and not (tmp_path / "out").exists()


def test_a_duplicate_or_symlink_member_prevents_verification(tmp_path: Path) -> None:
    """Matching bytes cannot excuse a duplicate or an unsupported file type."""
    path = wheel(tmp_path, MEMBERS)
    with ZipFile(path, "a") as archive:
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("pkg/api.py", PAYLOAD["pkg/api.py"])
        link = ZipInfo("pkg/secret")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "../../secret")
    assert {b.file for b in verify(FILES, ROOTS, path).breaches} == {
        "pkg/api.py",
        "pkg/secret",
    }


def test_overlaps_and_duplicate_imports_have_no_single_origin(tmp_path: Path) -> None:
    """Two roots, a module and package, or a generator cannot claim the same name."""
    path = wheel(tmp_path, MEMBERS)
    assert verify(FILES, ROOTS | {"other/pkg"}, path).breaches
    assert verify(FILES, ROOTS | {"src/pkg/agent_instructions"}, path).breaches
    assert verify(FILES, ROOTS, path, generated={"pkg/py.typed": b""}).breaches
    members = {**MEMBERS, "pkg/api/__init__.py": b""}
    files = {**FILES, "src/pkg/api/__init__.py": b""}
    assert verify(files, ROOTS, wheel(tmp_path, members)).breaches


def test_an_unowned_source_cannot_be_disguised_as_generated_data(
    tmp_path: Path,
) -> None:
    """Generated resources cannot bypass source ownership and coverage."""
    extra = {"pkg/extra.py": b"pass"}
    result = verify(
        FILES, ROOTS, wheel(tmp_path, {**MEMBERS, **extra}), generated=extra
    )
    assert result.breaches


def test_a_generated_file_needs_the_expected_bytes(tmp_path: Path) -> None:
    """The declared rule catalogue must be shipped without substitution."""
    generated = {"pkg/rules.json": b"approved"}
    for content in [MEMBERS, {**MEMBERS, "pkg/rules.json": b"other"}]:
        result = verify(FILES, ROOTS, wheel(tmp_path, content), generated=generated)
        assert [b.file for b in result.breaches] == ["pkg/rules.json"]


def test_installed_checks_use_the_original_bytes_and_cover_extra_files(
    tmp_path: Path,
) -> None:
    """A swapped wheel or modified installation cannot inherit a good comparison."""
    path = wheel(tmp_path, MEMBERS)
    original = verify(FILES, ROOTS, path)
    members = {**MEMBERS, "pkg/api.py": b"replacement"}
    wheel(tmp_path, members)
    root = site(tmp_path, members)
    (root / "pkg/py.typed").unlink()
    (root / "pkg/new.py").write_bytes(b"pass")
    (root / META / "entry_points.txt").write_bytes(b"different")
    assert {issue.file for issue in installed(original, root)} == {
        "pkg/api.py",
        "pkg/py.typed",
        "pkg/new.py",
        f"{META}/entry_points.txt",
    }


def test_installer_metadata_other_packages_and_caches_are_independent(
    tmp_path: Path,
) -> None:
    """An installer updates RECORD and may write caches and dependency files."""
    result = verify(FILES, ROOTS, wheel(tmp_path, MEMBERS))
    root = site(
        tmp_path,
        {
            **MEMBERS,
            f"{META}/RECORD": b"installed",
            f"{META}/INSTALLER": b"test",
            "dependency/other.py": b"pass",
            "pkg/__pycache__/api.cpython-313.pyc": b"cache",
        },
    )
    assert installed(result, root) == ()


def test_matching_bytes_through_an_installed_link_are_not_artifact_evidence(
    tmp_path: Path,
) -> None:
    """Check all the path components, including package resource directories."""
    result = verify(FILES, ROOTS, wheel(tmp_path, MEMBERS))
    root = site(tmp_path, MEMBERS)
    directory = root / "pkg/agent_instructions"
    directory.rename(tmp_path / "elsewhere")
    directory.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    file = root / "pkg/api.py"
    file.rename(tmp_path / "api.py")
    file.symlink_to(tmp_path / "api.py")
    assert {"pkg/api.py", "pkg/agent_instructions/probe.md"} <= {
        issue.file for issue in installed(result, root)
    }


def test_a_malformed_wheel_is_a_located_failure(tmp_path: Path) -> None:
    """Bad input bytes cannot masquerade as an empty package."""
    path = tmp_path / "broken.whl"
    path.write_bytes(b"broken")
    (issue,) = verify(FILES, ROOTS, path).breaches
    assert (issue.file, issue.check) == ("broken.whl", "form.layout")


def test_a_missing_package_or_invalid_site_cannot_verify(tmp_path: Path) -> None:
    """An absent directory must yield an actionable finding for the caller."""
    result = verify(FILES, ROOTS, wheel(tmp_path, MEMBERS))
    assert set(PAYLOAD) <= {issue.file for issue in installed(result, tmp_path)}
    assert installed(result, tmp_path / "absent")[0].check == "form.layout"


def test_distribution_metadata_cannot_conceal_an_unowned_module(tmp_path: Path) -> None:
    """Source files need an owner even if the build emits them near METADATA."""
    name = f"{META}/unowned.py"
    result = verify(FILES, ROOTS, wheel(tmp_path, {**MEMBERS, name: b"pass"}))
    assert [b.file for b in result.breaches] == [name]
    assert installed(result, tmp_path) == result.breaches


def test_a_second_distribution_is_ambiguous(tmp_path: Path) -> None:
    """A package cannot be verified against two distributions' metadata."""
    members = {**MEMBERS, "other-1.0.dist-info/METADATA": b"Name: other"}
    assert verify(FILES, ROOTS, wheel(tmp_path, members)).breaches


def test_the_snapshot_and_roots_must_describe_importable_packages(
    tmp_path: Path,
) -> None:
    """Reject missing initializers, malformed source paths and ambiguous roots."""
    path = wheel(tmp_path, MEMBERS)
    for roots in (frozenset(), frozenset({"src/../pkg"}), frozenset({"src/absent"})):
        assert verify(FILES, roots, path).breaches
    assert verify({**FILES, "src/pkg/../else.py": b""}, ROOTS, path).breaches
