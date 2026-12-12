"""Sheet names of a board's footprints, read from the saved .kicad_pcb file.

kipy gives each footprint's symbol path as UUIDs only; the board file also
records the sheet name KiCad shows for it.
"""

import re
from pathlib import Path
from typing import Any

# Bare atoms are not matched: only list heads, list ends and quoted strings
# matter for finding a footprint's path and sheetname.
_TOKEN = re.compile(r'\(\s*([^\s()"]*)|(\))|"((?:[^"\\]|\\.)*)"', re.DOTALL)
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)

_FOOTPRINT_DEPTH = 2
_FIELD_DEPTH = 3
_FIELDS = ("path", "sheetname")


class SheetNamesError(Exception):
    """The board file could not be read."""


def board_file_path(board: Any) -> Path:
    document = board.document
    return Path(document.project.path) / document.board_filename


def footprint_path_key(footprint: Any) -> str:
    sheet_path = footprint.sheet_path
    kiids = sheet_path.path if sheet_path is not None else []
    if not kiids:
        return ""
    return "/" + "/".join(kiid.value for kiid in kiids)


def read_sheet_names(board_file: Path) -> dict[str, str]:
    """Map each footprint's symbol path, as written in the file, to its sheet name."""
    try:
        text = board_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SheetNamesError(f"{board_file}: cannot read board file: {e}") from e

    names: dict[str, str] = {}
    depth = 0
    in_footprint = False
    fields: dict[str, str] = {}
    wanted: str | None = None

    for match in _TOKEN.finditer(text):
        head, close, string = match.groups()
        if string is not None:
            if wanted is not None:
                fields[wanted] = _ESCAPE.sub(r"\1", string)
                wanted = None
        elif close is not None:
            wanted = None
            if in_footprint and depth == _FOOTPRINT_DEPTH:
                in_footprint = False
                path = fields.get("path")
                if path and "sheetname" in fields:
                    names[path] = fields["sheetname"]
            depth -= 1
        else:
            depth += 1
            wanted = None
            if depth == _FOOTPRINT_DEPTH and head == "footprint":
                in_footprint = True
                fields = {}
            elif in_footprint and depth == _FIELD_DEPTH and head in _FIELDS:
                wanted = head

    return names
