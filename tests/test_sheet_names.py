from pathlib import Path
from types import SimpleNamespace

import pytest

from kitfg.sheet_names import (
    SheetNamesError,
    board_file_path,
    footprint_path_key,
    read_sheet_names,
)

ROOT_PATH = "/00000000-0000-0000-0000-000000000001"
ADC_PATH = "/aaaaaaaa-0000-0000-0000-000000000000/00000000-0000-0000-0000-000000000002"
NESTED_PATH = (
    "/aaaaaaaa-0000-0000-0000-000000000000"
    "/bbbbbbbb-0000-0000-0000-000000000000"
    "/00000000-0000-0000-0000-000000000003"
)


def footprint_block(
    reference: str, path: str | None, sheetname: str, inner: str = ""
) -> str:
    path_line = f'\t\t(path "{path}")\n' if path is not None else ""
    return (
        '\t(footprint "Lib:Part"\n'
        '\t\t(layer "F.Cu")\n'
        f'\t\t(property "Reference" "{reference}"\n'
        "\t\t\t(at 0 0 0)\n"
        "\t\t)\n"
        f"{path_line}"
        f'\t\t(sheetname "{sheetname}")\n'
        '\t\t(sheetfile "x.kicad_sch")\n'
        f"{inner}"
        '\t\t(pad "1" smd rect\n'
        "\t\t\t(at 0 0)\n"
        '\t\t\t(net "GND")\n'
        "\t\t)\n"
        "\t)\n"
    )


def write_board(tmp_path: Path, *footprints: str) -> Path:
    board = tmp_path / "test.kicad_pcb"
    board.write_text(
        "(kicad_pcb\n"
        "\t(version 20250000)\n"
        '\t(net 1 "GND")\n' + "".join(footprints) + ")\n",
        encoding="utf-8",
    )
    return board


def test_read_sheet_names_maps_paths_to_names(tmp_path: Path) -> None:
    board = write_board(
        tmp_path,
        footprint_block("J1", ROOT_PATH, "/"),
        footprint_block("U1", ADC_PATH, "/ADC/ADS1115 1/"),
        footprint_block("U2", NESTED_PATH, "/Current Sense/INA199 1/"),
        footprint_block("H1", None, ""),
    )

    assert read_sheet_names(board) == {
        ROOT_PATH: "/",
        ADC_PATH: "/ADC/ADS1115 1/",
        NESTED_PATH: "/Current Sense/INA199 1/",
    }


def test_read_sheet_names_unescapes_and_skips_nested_strings(tmp_path: Path) -> None:
    tricky_inner = (
        '\t\t(property "Value" "R (1) \\"x\\" (path \\"/bogus\\")"\n'
        "\t\t\t(at 0 0 0)\n"
        "\t\t)\n"
        '\t\t(fp_text user "(sheetname \\"/Wrong/\\")"\n'
        "\t\t\t(at 0 0 0)\n"
        "\t\t)\n"
    )
    board = write_board(
        tmp_path,
        footprint_block("U1", ADC_PATH, '/Say \\"hi\\" \\\\ (now)/', tricky_inner),
    )

    assert read_sheet_names(board) == {ADC_PATH: '/Say "hi" \\ (now)/'}


def test_read_sheet_names_ignores_whitespace_layout(tmp_path: Path) -> None:
    board = tmp_path / "flat.kicad_pcb"
    board.write_text(
        f'(kicad_pcb (footprint "L:P" (path "{ROOT_PATH}")(sheetname "/")'
        '(pad "1" smd rect (at 0 0))))',
        encoding="utf-8",
    )

    assert read_sheet_names(board) == {ROOT_PATH: "/"}


def test_read_sheet_names_missing_file_names_it(tmp_path: Path) -> None:
    missing = tmp_path / "missing.kicad_pcb"

    with pytest.raises(SheetNamesError, match="missing.kicad_pcb"):
        read_sheet_names(missing)


def test_footprint_path_key_joins_kiid_values() -> None:
    footprint = SimpleNamespace(
        sheet_path=SimpleNamespace(
            path=[SimpleNamespace(value="aaaa"), SimpleNamespace(value="bbbb")]
        )
    )

    assert footprint_path_key(footprint) == "/aaaa/bbbb"


def test_footprint_path_key_empty_path() -> None:
    footprint = SimpleNamespace(sheet_path=SimpleNamespace(path=[]))

    assert footprint_path_key(footprint) == ""


def test_board_file_path_joins_project_dir_and_filename() -> None:
    board = SimpleNamespace(
        document=SimpleNamespace(
            project=SimpleNamespace(path="/projects/HALSPA"),
            board_filename="HALSPA.kicad_pcb",
        )
    )

    assert board_file_path(board) == Path("/projects/HALSPA/HALSPA.kicad_pcb")
