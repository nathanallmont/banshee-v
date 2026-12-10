"""Release checks (docs/requirements/release.md AC4, AC5)."""

from pathlib import Path

import pytest
from release_check import NotReleasableError, check, main, notes_for

CHANGELOG = """# Changelog

## Unreleased

- Coming soon.

## 0.2.0 (2026-12-11)

- Releases on GitHub.

- Built by CI.

## 0.1.0 (2026-12-09)

- First release.
"""


def _repo(tmp_path: Path, version: str = "0.2.0", changelog: str = CHANGELOG) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "banshee-v"\nversion = "{version}"\n', encoding="utf-8"
    )
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return tmp_path


def test_notes_are_the_versions_section_only() -> None:
    assert notes_for(CHANGELOG, "0.2.0") == "- Releases on GitHub.\n\n- Built by CI."
    assert notes_for(CHANGELOG, "0.1.0") == "- First release."


def test_a_version_with_no_section_is_refused() -> None:
    with pytest.raises(NotReleasableError, match="no section"):
        notes_for(CHANGELOG, "0.3.0")


def test_a_version_is_not_matched_by_its_prefix() -> None:
    with pytest.raises(NotReleasableError, match="no section"):
        notes_for(CHANGELOG, "0.2")


def test_an_empty_section_is_refused() -> None:
    with pytest.raises(NotReleasableError, match="empty"):
        notes_for("## 0.2.0 (2026-12-11)\n\n## 0.1.0\n- x\n", "0.2.0")


def test_a_matching_tag_gives_the_notes(tmp_path: Path) -> None:
    assert check("v0.2.0", _repo(tmp_path)) == "- Releases on GitHub.\n\n- Built by CI."


def test_a_tag_that_differs_from_the_version_is_refused(tmp_path: Path) -> None:
    with pytest.raises(NotReleasableError, match=r"0\.1\.0"):
        check("v0.2.0", _repo(tmp_path, version="0.1.0"))


@pytest.mark.parametrize("tag", ["0.2.0", "v0.2", "v0.2.0-rc1", "release-0.2.0"])
def test_a_tag_not_shaped_like_a_version_is_refused(tmp_path: Path, tag: str) -> None:
    with pytest.raises(NotReleasableError, match=r"vX\.Y\.Z"):
        check(tag, _repo(tmp_path))


def test_main_writes_the_notes(tmp_path: Path) -> None:
    notes = tmp_path / "notes.md"
    assert main(["v0.2.0", str(notes)], root=_repo(tmp_path)) == 0
    assert notes.read_text(encoding="utf-8") == "- Releases on GitHub.\n\n- Built by CI.\n"


def test_main_refuses_without_writing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    notes = tmp_path / "notes.md"
    assert main(["v0.3.0", str(notes)], root=_repo(tmp_path, version="0.3.0")) == 1
    assert not notes.exists()
    assert "no section" in capsys.readouterr().err


def test_this_repository_is_consistent() -> None:
    """The real pyproject version has its changelog section (or is the next release)."""
    root = Path(__file__).resolve().parents[1]
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    version = text.split('version = "', 1)[1].split('"', 1)[0]
    assert check(f"v{version}", root)
