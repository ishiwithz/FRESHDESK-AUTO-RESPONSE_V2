"""Find guide PDFs in the module folders and derive module code, country and name from them."""

import re
from dataclasses import dataclass
from pathlib import Path

REMOVED_FOLDER = "_removed"
_VARIANT_SUFFIX = " - "


class DuplicateGuideError(ValueError):
    """Two guides share a file name, so `source_id` would not identify one guide."""


@dataclass(frozen=True)
class GuideFile:
    path: Path
    source_id: str
    module_code: str
    country: str | None
    module_name: str
    folder: str


def _pdfs_in(folder: Path) -> list[Path]:
    return [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"]


def list_guide_paths(guides_dir: Path) -> list[Path]:
    """PDFs directly in `guides_dir` and in its first-level folders, sorted by path."""
    paths = _pdfs_in(guides_dir)
    for sub in guides_dir.iterdir():
        if sub.is_dir() and sub.name != REMOVED_FOLDER and not sub.name.startswith("."):
            paths.extend(_pdfs_in(sub))
    return sorted(paths)


def module_name_for(folder: str, country: str | None) -> str:
    """The folder name; a country variant drops its trailing ` - <country>` part."""
    if country is None:
        return folder
    return folder.split(_VARIANT_SUFFIX, 1)[0]


def parse_guide_file(path: Path, guides_dir: Path, pattern: re.Pattern[str]) -> GuideFile | None:
    match = pattern.search(path.stem)
    if match is None:
        return None
    code = match.group("module").upper()
    country = match.groupdict().get("country")
    folder = "" if path.parent == guides_dir else path.parent.name
    name = module_name_for(folder, country) if folder else code
    return GuideFile(path, path.name, code, country, name, folder)


def discover_guides(
    guides_dir: Path, pattern: re.Pattern[str]
) -> tuple[list[GuideFile], list[Path]]:
    """Return (guides, unmatched paths); raise when two guides share a file name."""
    guides: list[GuideFile] = []
    unmatched: list[Path] = []
    seen: dict[str, Path] = {}
    for path in list_guide_paths(guides_dir):
        guide = parse_guide_file(path, guides_dir, pattern)
        if guide is None:
            unmatched.append(path)
            continue
        if guide.source_id in seen:
            raise DuplicateGuideError(
                f"two guides share the file name {guide.source_id!r}: {seen[guide.source_id]} "
                f"and {path}"
            )
        seen[guide.source_id] = path
        guides.append(guide)
    return guides, unmatched
