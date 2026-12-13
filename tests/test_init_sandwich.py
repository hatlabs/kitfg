import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kitfg import init_sandwich as init_sandwich_module

from kitfg.init_sandwich import (
    KICAD_PYTHON_CANDIDATES,
    Component,
    InitSandwichError,
    board_contents,
    build_spec,
    export_netlist,
    find_tool,
    footprint_path,
    init_sandwich,
    kicad_config_dir,
    label_text,
    main,
    parse_lib_table,
    parse_netlist,
    resolve_library,
    select_components,
)

HALSPA_UUIDS = ("8ee4f746-a5f6-4e89-8847-b5de0c5506d5", "81b7c5e1-0000-0000-0000-000000000000")
HALMET_UUID = "6c31e06d-b7a5-43fc-9eb0-8eb8b61e7c1d"
SUB_SHEET = "/d960c678-4545-4adf-aaf0-aa443ca4a437/"


def comp_block(
    ref: str,
    value: str,
    footprint: str | None,
    tstamps: tuple[str, ...],
    pins: int,
    sheet_names: str = "/",
    sheet_tstamps: str = "/",
    sheetfile: str = "sandwich.kicad_sch",
) -> str:
    footprint_line = f'\t\t\t(footprint "{footprint}")\n' if footprint else ""
    pin_lines = "".join(f'\t\t\t\t\t\t(pin\n\t\t\t\t\t\t\t(num "{n}")\n\t\t\t\t\t\t)\n' for n in range(1, pins + 1))
    units = (
        "\t\t\t(units\n"
        "\t\t\t\t(unit\n"
        '\t\t\t\t\t(name "A")\n'
        f"\t\t\t\t\t(pins\n{pin_lines}\t\t\t\t\t)\n"
        "\t\t\t\t)\n"
        "\t\t\t)\n"
        if pins
        else ""
    )
    quoted = " ".join(f'"{t}"' for t in tstamps)
    return (
        "\t\t(comp\n"
        f'\t\t\t(ref "{ref}")\n'
        f'\t\t\t(value "{value}")\n'
        f"{footprint_line}"
        "\t\t\t(fields\n"
        f'\t\t\t\t(field\n\t\t\t\t\t(name "Footprint") "{footprint or ""}")\n'
        "\t\t\t)\n"
        '\t\t\t(property\n\t\t\t\t(name "Sheetname")\n\t\t\t\t(value "sandwich")\n\t\t\t)\n'
        f'\t\t\t(property\n\t\t\t\t(name "Sheetfile")\n\t\t\t\t(value "{sheetfile}")\n\t\t\t)\n'
        "\t\t\t(sheetpath\n"
        f'\t\t\t\t(names "{sheet_names}")\n'
        f'\t\t\t\t(tstamps "{sheet_tstamps}")\n'
        "\t\t\t)\n"
        f"\t\t\t(tstamps {quoted}\n\t\t\t)\n"
        f"{units}"
        "\t\t)\n"
    )


def netlist(*comps: str) -> str:
    return (
        "(export\n"
        '\t(version "E")\n'
        "\t(design\n"
        '\t\t(source "sandwich.kicad_sch")\n'
        '\t\t(sheet\n\t\t\t(number "1")\n\t\t\t(name "/")\n\t\t\t(tstamps "/")\n\t\t)\n'
        "\t)\n"
        "\t(components\n" + "".join(comps) + "\t)\n"
        "\t(libparts\n"
        "\t\t(libpart\n"
        '\t\t\t(lib "HL_Board")\n'
        '\t\t\t(part "HALMET_v2.0.0")\n'
        '\t\t\t(pins\n\t\t\t\t(pin\n\t\t\t\t\t(num "1")\n\t\t\t\t\t(name "A")\n\t\t\t\t)\n\t\t\t)\n'
        "\t\t)\n"
        "\t)\n"
        "\t(nets\n"
        '\t\t(net\n\t\t\t(code "1")\n\t\t\t(name "GND")\n'
        '\t\t\t(node\n\t\t\t\t(ref "U1")\n\t\t\t\t(pin "1")\n\t\t\t)\n'
        "\t\t)\n"
        "\t)\n"
        ")\n"
    )


HALSPA = comp_block("U1", "HALSPA_v0.5.0", "HL_Board:halspa_v0.5.0", HALSPA_UUIDS, 300)
HALMET = comp_block("U2", "HALMET_v2.0.0", "HL_Board:halmet_v2.0.0", (HALMET_UUID,), 109)


def components(*comps: str) -> list[Component]:
    return parse_netlist(netlist(*comps))


def by_ref(comps: list[Component], ref: str) -> Component:
    return next(c for c in comps if c.ref == ref)


# --- netlist reading ---


def test_parse_netlist_reads_component_fields() -> None:
    comps = components(HALSPA, HALMET)

    assert [c.ref for c in comps] == ["U1", "U2"]
    halspa = comps[0]
    assert halspa.value == "HALSPA_v0.5.0"
    assert halspa.footprint == "HL_Board:halspa_v0.5.0"
    assert halspa.tstamps == HALSPA_UUIDS
    assert halspa.sheet_names == "/"
    assert halspa.sheet_tstamps == "/"
    assert halspa.sheetfile == "sandwich.kicad_sch"
    assert halspa.pin_count == 300
    assert comps[1].pin_count == 109


def test_parse_netlist_counts_each_pin_number_once_across_units() -> None:
    block = HALMET.replace(
        "\t\t\t)\n\t\t)\n",
        '\t\t\t\t(unit\n\t\t\t\t\t(name "B")\n\t\t\t\t\t(pins\n'
        '\t\t\t\t\t\t(pin\n\t\t\t\t\t\t\t(num "1")\n\t\t\t\t\t\t)\n'
        '\t\t\t\t\t\t(pin\n\t\t\t\t\t\t\t(num "200")\n\t\t\t\t\t\t)\n'
        "\t\t\t\t\t)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n",
    )

    (comp,) = components(block)

    assert comp.pin_count == 110


def test_parse_netlist_reads_component_without_footprint_or_pins() -> None:
    (comp,) = components(comp_block("H1", "MountingHole", None, ("aaaa",), 0))

    assert comp.footprint == ""
    assert comp.pin_count == 0


def test_parse_netlist_unescapes_strings() -> None:
    (comp,) = components(comp_block("U2", 'A \\"B\\"', "L:f", ("aaaa",), 1))

    assert comp.value == 'A "B"'


def test_parse_netlist_rejects_text_without_components() -> None:
    with pytest.raises(InitSandwichError, match="no components"):
        parse_netlist('(export\n\t(version "E")\n)\n')


def test_parse_netlist_rejects_unbalanced_text() -> None:
    with pytest.raises(InitSandwichError, match="malformed"):
        parse_netlist(netlist(HALSPA)[:-3])


# --- symbol path ---


def test_footprint_path_joins_root_sheet_and_first_unit_uuid() -> None:
    (comp,) = components(HALSPA)

    assert footprint_path(comp) == f"/{HALSPA_UUIDS[0]}"


def test_footprint_path_on_sub_sheet_has_single_slashes() -> None:
    (comp,) = components(
        comp_block("U2", "X", "L:f", (HALMET_UUID,), 1, "/ADC/", SUB_SHEET)
    )

    assert footprint_path(comp) == f"{SUB_SHEET}{HALMET_UUID}"


# --- selection ---


def test_select_picks_halspa_by_footprint_name_and_dut_by_pin_count() -> None:
    halspa, dut = select_components(components(HALSPA, HALMET))

    assert (halspa.ref, dut.ref) == ("U1", "U2")


def test_select_ignores_jumpers_and_mounting_holes() -> None:
    jumpers = [
        comp_block(f"JP{n}", "SolderJumper", "Jumper:SolderJumper", (f"j{n}",), 2)
        for n in range(1, 54)
    ]
    holes = [
        comp_block(f"H{n}", "MountingHole", "MountingHole:MountingHole_3.2mm", (f"h{n}",), 0)
        for n in range(1, 4)
    ]

    halspa, dut = select_components(components(*jumpers, HALSPA, *holes, HALMET))

    assert (halspa.ref, dut.ref) == ("U1", "U2")


def test_select_matches_halspa_prefix_case_insensitively() -> None:
    upper = comp_block("U7", "HALSPA", "Lib:HALSPA_v1", ("a",), 10)

    halspa, _ = select_components(components(upper, HALMET))

    assert halspa.ref == "U7"


def test_select_overrides_take_named_references() -> None:
    other = comp_block("U3", "Other", "L:other", ("c",), 500)
    alt_halspa = comp_block("U4", "Alt", "L:not_matching", ("d",), 5)

    halspa, dut = select_components(
        components(HALSPA, HALMET, other, alt_halspa), halspa_ref="U4", dut_ref="U2"
    )

    assert (halspa.ref, dut.ref) == ("U4", "U2")


def test_select_halspa_override_leaves_prefix_matches_out_of_dut_choice() -> None:
    alt_halspa = comp_block("U4", "Alt", "L:not_matching", ("d",), 5)

    halspa, dut = select_components(components(HALSPA, HALMET, alt_halspa), halspa_ref="U4")

    assert (halspa.ref, dut.ref) == ("U4", "U2")


def test_select_override_with_unknown_reference_names_components() -> None:
    with pytest.raises(InitSandwichError, match=r"--dut U9.*U1.*U2"):
        select_components(components(HALSPA, HALMET), dut_ref="U9")


def test_select_rejects_same_component_for_both() -> None:
    with pytest.raises(InitSandwichError, match="both"):
        select_components(components(HALSPA, HALMET), dut_ref="U1")


def test_select_without_halspa_names_components_found() -> None:
    with pytest.raises(InitSandwichError, match=r"no component.*halspa.*U2 \(L:f\)"):
        select_components(components(comp_block("U2", "X", "L:f", ("a",), 3)))


def test_select_with_two_halspa_names_both() -> None:
    second = comp_block("U5", "HALSPA_v0.4.0", "HL_Board:halspa_v0.4.0", ("e",), 300)

    with pytest.raises(InitSandwichError, match=r"U1.*U5.*--halspa"):
        select_components(components(HALSPA, second, HALMET))


def test_select_with_pin_count_tie_names_tied_components() -> None:
    twin = comp_block("U3", "Twin", "L:twin", ("f",), 109)

    with pytest.raises(InitSandwichError, match=r"U2.*U3.*--dut"):
        select_components(components(HALSPA, HALMET, twin))


def test_select_without_dut_candidate_reports_it() -> None:
    with pytest.raises(InitSandwichError, match="no DUT"):
        select_components(components(HALSPA))


def test_select_skips_components_without_footprint_for_dut() -> None:
    no_fp = comp_block("U9", "Big", None, ("g",), 999)

    _, dut = select_components(components(HALSPA, HALMET, no_fp))

    assert dut.ref == "U2"


# --- label ---


def test_label_text_puts_dut_first_and_spaces_versions() -> None:
    halspa, dut = select_components(components(HALSPA, HALMET))

    assert label_text(dut, halspa) == "HALMET v2.0.0 · HALSPA v0.5.0"


def test_label_text_keeps_footprint_name_without_version_marker() -> None:
    halspa, dut = select_components(
        components(HALSPA, comp_block("U2", "Other", "L:MyBoard", ("a",), 5))
    )

    assert label_text(dut, halspa) == "MyBoard · HALSPA v0.5.0"


def test_label_text_follows_footprint_when_value_lags() -> None:
    halser = comp_block("U2", "HALSER_v1.0.0", "HL_Board:halser_v1.0.1", ("a",), 40)
    old_halspa = comp_block("U1", "HALSPA_v0.4.0", "HL_Board:halspa_v0.5.0", ("b",), 300)
    halspa, dut = select_components(components(old_halspa, halser))

    assert label_text(dut, halspa) == "HALSER v1.0.1 · HALSPA v0.5.0"


# --- library resolution ---

GLOBAL_TABLE = (
    "(fp_lib_table\n"
    "\t(version 7)\n"
    '\t(lib (name "HL_Board") (type "KiCad") (uri "${HL_KICAD_DIR}/HL_Board.pretty") (options "") (descr ""))\n'
    '\t(lib (name "Jumper") (type "KiCad") (uri "${KICAD10_FOOTPRINT_DIR}/Jumper.pretty") (options "") (descr ""))\n'
    ")\n"
)


def make_library(root: Path, name: str, *footprints: str) -> Path:
    lib = root / f"{name}.pretty"
    lib.mkdir(parents=True)
    for fp in footprints:
        (lib / f"{fp}.kicad_mod").write_text("(footprint)\n", encoding="utf-8")
    return lib


def test_parse_lib_table_maps_names_to_uris() -> None:
    assert parse_lib_table(GLOBAL_TABLE) == {
        "HL_Board": "${HL_KICAD_DIR}/HL_Board.pretty",
        "Jumper": "${KICAD10_FOOTPRINT_DIR}/Jumper.pretty",
    }


def test_resolve_library_expands_variable_from_kicad_common(tmp_path: Path) -> None:
    lib = make_library(tmp_path / "kicad", "HL_Board", "halspa_v0.5.0")
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")
    (config / "kicad_common.json").write_text(
        json.dumps({"environment": {"vars": {"HL_KICAD_DIR": str(tmp_path / "kicad")}}}),
        encoding="utf-8",
    )
    project = tmp_path / "project"
    project.mkdir()

    assert resolve_library("HL_Board", project, config, env={}) == lib


def test_resolve_library_environment_wins_over_kicad_common(tmp_path: Path) -> None:
    lib = make_library(tmp_path / "env", "HL_Board")
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")
    (config / "kicad_common.json").write_text(
        json.dumps({"environment": {"vars": {"HL_KICAD_DIR": "/nonexistent"}}}),
        encoding="utf-8",
    )

    assert (
        resolve_library("HL_Board", tmp_path, config, env={"HL_KICAD_DIR": str(tmp_path / "env")})
        == lib
    )


def test_resolve_library_project_table_wins_and_expands_kiprjmod(tmp_path: Path) -> None:
    project = tmp_path / "project"
    lib = make_library(project / "libs", "HL_Board")
    (project / "fp-lib-table").write_text(
        '(fp_lib_table\n\t(lib (name "HL_Board") (type "KiCad") (uri "${KIPRJMOD}/libs/HL_Board.pretty") (options "") (descr ""))\n)\n',
        encoding="utf-8",
    )
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")

    assert resolve_library("HL_Board", project, config, env={"HL_KICAD_DIR": "/elsewhere"}) == lib


def test_resolve_library_unknown_name_lists_tables_searched(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")

    with pytest.raises(InitSandwichError, match=r"Missing.*project.*fp-lib-table.*config/fp-lib-table"):
        resolve_library("Missing", tmp_path / "project", config, env={})


def test_resolve_library_unset_variable_names_it(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")

    with pytest.raises(InitSandwichError, match=r"HL_Board.*HL_KICAD_DIR"):
        resolve_library("HL_Board", tmp_path, config, env={})


def test_resolve_library_unset_variable_says_to_export_builtin_ones(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")

    with pytest.raises(InitSandwichError, match=r"KICAD10_FOOTPRINT_DIR.*built-in.*export"):
        resolve_library("Jumper", tmp_path, config, env={})


def test_resolve_library_missing_directory_is_an_error(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")

    with pytest.raises(InitSandwichError, match=r"HL_Board.*not a directory"):
        resolve_library("HL_Board", tmp_path, config, env={"HL_KICAD_DIR": str(tmp_path / "none")})


def test_kicad_config_dir_picks_newest_version_numerically(tmp_path: Path) -> None:
    for name in ("9.0", "10.0", "colors"):
        (tmp_path / name).mkdir()

    assert kicad_config_dir({"KICAD_CONFIG_HOME": str(tmp_path)}) == tmp_path / "10.0"


def test_kicad_config_dir_without_version_folder_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "colors").mkdir()

    with pytest.raises(InitSandwichError, match="no KiCad configuration"):
        kicad_config_dir({"KICAD_CONFIG_HOME": str(tmp_path)})


# --- spec ---


def library_config(tmp_path: Path) -> Path:
    make_library(tmp_path / "kicad", "HL_Board", "halspa_v0.5.0", "halmet_v2.0.0")
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(GLOBAL_TABLE, encoding="utf-8")
    return config


def test_build_spec_places_halspa_back_and_dut_front(tmp_path: Path) -> None:
    config = library_config(tmp_path)
    env = {"HL_KICAD_DIR": str(tmp_path / "kicad")}
    halspa, dut = select_components(components(HALSPA, HALMET))

    spec = build_spec(halspa, dut, tmp_path, config, env=env)

    lib = str(tmp_path / "kicad" / "HL_Board.pretty")
    assert spec["copper_layers"] == 4
    assert spec["paper"] == "A3"
    assert spec["origin_mm"] == [210.0, 148.5]
    assert spec["footprints"] == [
        {
            "ref": "U1",
            "value": "HALSPA_v0.5.0",
            "library": "HL_Board",
            "library_dir": lib,
            "name": "halspa_v0.5.0",
            "path": f"/{HALSPA_UUIDS[0]}",
            "sheetname": "/",
            "sheetfile": "sandwich.kicad_sch",
            "back": True,
            "orientation_deg": 180.0,
        },
        {
            "ref": "U2",
            "value": "HALMET_v2.0.0",
            "library": "HL_Board",
            "library_dir": lib,
            "name": "halmet_v2.0.0",
            "path": f"/{HALMET_UUID}",
            "sheetname": "/",
            "sheetfile": "sandwich.kicad_sch",
            "back": False,
            "orientation_deg": 0.0,
        },
    ]
    assert spec["label"] == {
        "text": "HALMET v2.0.0 · HALSPA v0.5.0",
        "offset_mm": [0.0, 95.0],
        "size_mm": 2.0,
        "thickness_mm": 0.4,
    }


def test_build_spec_label_override_replaces_text(tmp_path: Path) -> None:
    config = library_config(tmp_path)
    halspa, dut = select_components(components(HALSPA, HALMET))

    spec = build_spec(
        halspa, dut, tmp_path, config, env={"HL_KICAD_DIR": str(tmp_path / "kicad")}, label="Custom"
    )

    assert spec["label"]["text"] == "Custom"


def test_build_spec_missing_footprint_file_is_an_error(tmp_path: Path) -> None:
    config = library_config(tmp_path)
    other = comp_block("U2", "X", "HL_Board:nonexistent", ("a",), 5)
    halspa, dut = select_components(components(HALSPA, other))

    with pytest.raises(InitSandwichError, match=r"nonexistent\.kicad_mod"):
        build_spec(halspa, dut, tmp_path, config, env={"HL_KICAD_DIR": str(tmp_path / "kicad")})


def test_build_spec_footprint_without_library_nickname_is_an_error(tmp_path: Path) -> None:
    config = library_config(tmp_path)
    other = comp_block("U2", "X", "bare_name", ("a",), 5)
    halspa, dut = select_components(components(HALSPA, other))

    with pytest.raises(InitSandwichError, match=r"U2.*bare_name"):
        build_spec(halspa, dut, tmp_path, config, env={"HL_KICAD_DIR": str(tmp_path / "kicad")})


# --- tools ---


def fake_tool(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_find_tool_prefers_override(tmp_path: Path) -> None:
    tool = fake_tool(tmp_path / "py", "")

    assert find_tool(str(tool), "python3-nowhere", [], "KiCad's Python", "--kicad-python") == tool


def test_find_tool_missing_override_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(InitSandwichError, match=r"--kicad-python.*nope"):
        find_tool(str(tmp_path / "nope"), None, [], "KiCad's Python", "--kicad-python")


def test_find_tool_falls_back_to_first_existing_candidate(tmp_path: Path) -> None:
    tool = fake_tool(tmp_path / "kicad-cli", "")

    found = find_tool(None, "kitfg-no-such-tool", [tmp_path / "absent", tool], "kicad-cli", None)

    assert found == tool


def test_find_tool_lists_paths_tried_and_override_hint(tmp_path: Path) -> None:
    with pytest.raises(InitSandwichError, match=r"KiCad's Python.*absent.*--kicad-python"):
        find_tool(None, None, [tmp_path / "absent"], "KiCad's Python", "--kicad-python")


def test_export_netlist_returns_kicad_cli_output(tmp_path: Path) -> None:
    cli = fake_tool(
        tmp_path / "kicad-cli",
        '[ "$1 $2 $3 $4" = "sch export netlist -o" ] || exit 9\n'
        'printf \'%s\' "(export (components (comp (ref \\"U1\\"))))" > "$5"\n',
    )

    text = export_netlist(cli, tmp_path / "x.kicad_sch")

    assert text == '(export (components (comp (ref "U1"))))'


def test_export_netlist_failure_passes_error_through(tmp_path: Path) -> None:
    cli = fake_tool(tmp_path / "kicad-cli", "echo 'Failed to load schematic' >&2\nexit 1\n")

    with pytest.raises(InitSandwichError, match="Failed to load schematic"):
        export_netlist(cli, tmp_path / "x.kicad_sch")


def no_shebang_tool(path: Path) -> Path:
    path.write_text("echo hello\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_export_netlist_unrunnable_cli_is_an_error(tmp_path: Path) -> None:
    cli = no_shebang_tool(tmp_path / "kicad-cli")

    with pytest.raises(InitSandwichError, match=r"kicad-cli"):
        export_netlist(cli, tmp_path / "x.kicad_sch")


# --- existing board ---

EMPTY_BOARD = (
    "(kicad_pcb\n"
    "\t(version 20260206)\n"
    '\t(generator "pcbnew")\n'
    '\t(paper "A4")\n'
    '\t(layers\n\t\t(0 "F.Cu" signal)\n\t\t(2 "B.Cu" signal)\n\t)\n'
    "\t(setup\n\t\t(pad_to_mask_clearance 0)\n\t)\n"
    '\t(net 0 "")\n'
    "\t(embedded_fonts no)\n"
    ")\n"
)

FOOTPRINT = (
    '\t(footprint "Lib:Part"\n'
    '\t\t(layer "F.Cu")\n'
    '\t\t(fp_line\n\t\t\t(start 0 0)\n\t\t\t(end 1 1)\n\t\t)\n'
    '\t\t(fp_text user "x"\n\t\t\t(at 0 0)\n\t\t)\n'
    "\t)\n"
)
GR_LINE = '\t(gr_line\n\t\t(start 0 0)\n\t\t(end 10 0)\n\t\t(layer "Edge.Cuts")\n\t)\n'
GR_TEXT = '\t(gr_text "Title"\n\t\t(at 0 0 0)\n\t\t(layer "F.SilkS")\n\t)\n'
SEGMENT = '\t(segment\n\t\t(start 0 0)\n\t\t(end 1 0)\n\t\t(width 0.2)\n\t)\n'


def board_with(*items: str) -> str:
    return EMPTY_BOARD.replace("\t(embedded_fonts no)\n", "".join(items) + "\t(embedded_fonts no)\n")


def test_board_contents_of_missing_file_is_empty(tmp_path: Path) -> None:
    assert board_contents(tmp_path / "none.kicad_pcb") == {}


def test_board_contents_of_empty_board_is_empty(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text(EMPTY_BOARD, encoding="utf-8")

    assert board_contents(board) == {}


def test_board_contents_counts_footprints_drawings_and_tracks(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text(board_with(FOOTPRINT, FOOTPRINT, GR_LINE, GR_TEXT, SEGMENT), encoding="utf-8")

    assert board_contents(board) == {"footprint": 2, "gr_line": 1, "gr_text": 1, "segment": 1}


def test_board_contents_of_board_as_kicad_writes_it_is_empty(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text(
        EMPTY_BOARD.replace(
            '\t(paper "A4")\n',
            '\t(generator_version "10.0")\n\t(general\n\t\t(thickness 1.6)\n\t)\n'
            '\t(paper "A4")\n',
        ).replace("\t(embedded_fonts no)\n", "\t(embedded_fonts no)\n\t(embedded_files)\n"),
        encoding="utf-8",
    )

    assert board_contents(board) == {}


@pytest.mark.parametrize(
    "item",
    [
        '\t(target plus\n\t\t(at 0 0)\n\t\t(size 5)\n\t)\n',
        '\t(image\n\t\t(at 0 0)\n\t\t(layer "F.SilkS")\n\t)\n',
        '\t(table\n\t\t(column_count 2)\n\t)\n',
        '\t(zone\n\t\t(net 0)\n\t\t(layer "F.Cu")\n\t)\n',
        '\t(via\n\t\t(at 0 0)\n\t\t(size 0.6)\n\t)\n',
        '\t(arc\n\t\t(start 0 0)\n\t\t(mid 1 1)\n\t\t(end 2 0)\n\t)\n',
        '\t(group ""\n\t\t(members "a")\n\t)\n',
        '\t(dimension\n\t\t(type aligned)\n\t)\n',
        '\t(title_block\n\t\t(title "x")\n\t)\n',
        '\t(property "REV" "1")\n',
    ],
    ids=["target", "image", "table", "zone", "via", "arc", "group", "dimension", "title_block", "property"],
)
def test_init_sandwich_refuses_board_with_any_other_item(tmp_path: Path, item: str) -> None:
    project = sandwich_project(tmp_path)
    board = project / "sandwich.kicad_pcb"
    board.write_text(board_with(item), encoding="utf-8")
    head = item.split("(", 1)[1].split()[0]

    with pytest.raises(InitSandwichError, match=rf"1 {head}\b"):
        run_init(tmp_path, project)

    assert board.read_text(encoding="utf-8") == board_with(item)


def test_init_sandwich_refuses_board_with_stackup(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    board = project / "sandwich.kicad_pcb"
    board.write_text(
        EMPTY_BOARD.replace(
            "\t(setup\n",
            '\t(setup\n\t\t(stackup\n\t\t\t(layer "F.SilkS"\n\t\t\t\t(type "Top Silk Screen")\n\t\t\t)\n\t\t)\n',
        ),
        encoding="utf-8",
    )

    with pytest.raises(InitSandwichError, match="stackup"):
        run_init(tmp_path, project)


def test_init_sandwich_refuses_board_with_work_on_it(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    board = project / "sandwich.kicad_pcb"
    board.write_text(board_with(FOOTPRINT, GR_LINE), encoding="utf-8")
    before = board.read_text(encoding="utf-8")

    with pytest.raises(InitSandwichError, match=r"1 footprint.*1 gr_line"):
        run_init(tmp_path, project)

    assert board.read_text(encoding="utf-8") == before


# --- whole command, with stand-in tools ---


def sandwich_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "sandwich.kicad_pro").write_text("{}\n", encoding="utf-8")
    (project / "sandwich.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    (tmp_path / "netlist.net").write_text(netlist(HALSPA, HALMET), encoding="utf-8")
    library_config(tmp_path)
    return project


def stand_in_cli(tmp_path: Path) -> Path:
    return fake_tool(tmp_path / "kicad-cli", f'cp "{tmp_path / "netlist.net"}" "$5"\n')


def stand_in_python(tmp_path: Path, body: str) -> Path:
    # Called as: python WRITER SPEC OUT
    return fake_tool(tmp_path / "python3", body)


def run_init(tmp_path: Path, project: Path, python: Path | None = None, **options: str) -> Path:
    python = python or stand_in_python(tmp_path, 'cp "$2" "$3"\n')
    return init_sandwich(
        project,
        kicad_python=str(python),
        kicad_cli=stand_in_cli(tmp_path),
        config_dir=tmp_path / "config",
        env={"HL_KICAD_DIR": str(tmp_path / "kicad")},
        **options,
    )


def test_init_sandwich_writes_board_next_to_project(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)

    board = run_init(tmp_path, project / "sandwich.kicad_pro", label="Custom")

    assert board == project / "sandwich.kicad_pcb"
    spec = json.loads(board.read_text(encoding="utf-8"))  # the stand-in writer copies the spec
    assert [f["ref"] for f in spec["footprints"]] == ["U1", "U2"]
    assert spec["label"]["text"] == "Custom"
    assert sorted(p.name for p in project.iterdir()) == [
        "sandwich.kicad_pcb",
        "sandwich.kicad_pro",
        "sandwich.kicad_sch",
    ]


def test_init_sandwich_accepts_directory_and_empty_board(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    (project / "sandwich.kicad_pcb").write_text(EMPTY_BOARD, encoding="utf-8")

    board = run_init(tmp_path, project, dut="U2", halspa="U1")

    assert json.loads(board.read_text(encoding="utf-8"))["copper_layers"] == 4


def test_init_sandwich_directory_needs_exactly_one_project(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    (project / "other.kicad_pro").write_text("{}\n", encoding="utf-8")

    with pytest.raises(InitSandwichError, match=r"2 \.kicad_pro files"):
        run_init(tmp_path, project)


def test_init_sandwich_needs_schematic(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    (project / "sandwich.kicad_sch").unlink()

    with pytest.raises(InitSandwichError, match=r"sandwich\.kicad_sch"):
        run_init(tmp_path, project)


def test_init_sandwich_failing_writer_leaves_no_board(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    python = stand_in_python(
        tmp_path,
        'echo "wx noise" >&2\necho "kicad_board_writer error: RuntimeError: boom" >&2\n'
        'echo partial > "$3"\nexit 1\n',
    )

    with pytest.raises(InitSandwichError, match="RuntimeError: boom") as err:
        run_init(tmp_path, project, python=python)

    assert "wx noise" not in str(err.value)
    assert sorted(p.name for p in project.iterdir()) == ["sandwich.kicad_pro", "sandwich.kicad_sch"]


def test_init_sandwich_writer_without_output_is_an_error(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)

    with pytest.raises(InitSandwichError, match="no board"):
        run_init(tmp_path, project, python=stand_in_python(tmp_path, "exit 0\n"))

    assert not (project / "sandwich.kicad_pcb").exists()


def test_init_sandwich_unrunnable_python_is_an_error(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)

    with pytest.raises(InitSandwichError, match="no-shebang"):
        run_init(tmp_path, project, python=no_shebang_tool(tmp_path / "no-shebang"))

    assert not (project / "sandwich.kicad_pcb").exists()


def test_init_sandwich_read_only_project_is_an_error(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)
    project.chmod(0o555)
    try:
        with pytest.raises(InitSandwichError, match="temporary directory"):
            run_init(tmp_path, project)
    finally:
        project.chmod(0o755)


def test_init_sandwich_without_kicad_python_names_override(tmp_path: Path) -> None:
    project = sandwich_project(tmp_path)

    with pytest.raises(InitSandwichError, match="--kicad-python"):
        run_init(tmp_path, project, python=tmp_path / "no-python")


def test_main_reports_error_and_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(tmp_path / "missing.kicad_pro")]) == 1

    assert "missing.kicad_pro" in capsys.readouterr().err


def test_main_passes_options_and_reports_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    received: dict[str, Any] = {}

    def fake_init_sandwich(
        project: Path, *, halspa: str, dut: str, label: str, kicad_python: str
    ) -> Path:
        received.update(
            project=project, halspa=halspa, dut=dut, label=label, kicad_python=kicad_python
        )
        return tmp_path / "s.kicad_pcb"

    monkeypatch.setattr(init_sandwich_module, "init_sandwich", fake_init_sandwich)

    code = main(
        ["proj", "--halspa", "U1", "--dut", "U2", "--label", "L", "--kicad-python", "/py"]
    )

    assert code == 0
    assert received == {
        "project": Path("proj"),
        "halspa": "U1",
        "dut": "U2",
        "label": "L",
        "kicad_python": "/py",
    }
    assert f"Wrote {tmp_path / 's.kicad_pcb'}" in capsys.readouterr().out


# --- integration with KiCad's Python ---

REPO = Path(__file__).resolve().parent.parent
WRITER = REPO / "src" / "kitfg" / "kicad_board_writer.py"

INSPECT = """
import json, sys, pcbnew
b = pcbnew.LoadBoard(sys.argv[1])
out = {"copper_layers": b.GetCopperLayerCount(),
       "origin": [pcbnew.ToMM(b.GetDesignSettings().GetGridOrigin().x),
                  pcbnew.ToMM(b.GetDesignSettings().GetGridOrigin().y)],
       "footprints": [], "texts": []}
for f in b.GetFootprints():
    p = f.GetPosition()
    out["footprints"].append({"ref": f.GetReference(), "value": f.GetValue(),
        "fpid": f.GetFPIDAsString(), "layer": pcbnew.LayerName(f.GetLayer()),
        "orientation": f.GetOrientationDegrees(), "at": [pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)],
        "path": f.GetPath().AsString(), "sheetname": f.GetSheetname(),
        "sheetfile": f.GetSheetfile()})
for d in b.GetDrawings():
    if d.GetClass() == "PCB_TEXT":
        p = d.GetPosition()
        out["texts"].append({"text": d.GetText(), "layer": pcbnew.LayerName(d.GetLayer()),
            "at": [pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)], "size": pcbnew.ToMM(d.GetTextHeight())})
print("INSPECT" + json.dumps(out))
"""


def kicad_python() -> Path | None:
    """The first candidate interpreter that can import pcbnew."""
    for candidate in KICAD_PYTHON_CANDIDATES:
        try:
            result = subprocess.run(
                [str(candidate), "-c", "import pcbnew"], capture_output=True
            )
        except OSError:
            continue
        if result.returncode == 0:
            return candidate
    return None


@pytest.mark.skipif(kicad_python() is None, reason="KiCad's Python is not installed")
def test_writer_places_footprints_with_kicad_python(tmp_path: Path) -> None:
    python = kicad_python()
    assert python is not None
    config = tmp_path / "config"
    config.mkdir()
    (config / "fp-lib-table").write_text(
        '(fp_lib_table\n\t(lib (name "TestFixture") (type "KiCad") '
        f'(uri "{REPO / "TestFixture.pretty"}") (options "") (descr ""))\n)\n',
        encoding="utf-8",
    )
    comps = components(
        comp_block("U1", "HALSPA_v0.5.0", "TestFixture:TestFixture_P100", HALSPA_UUIDS, 300,
                   sheetfile="s.kicad_sch"),
        comp_block("U2", "HALMET_v2.0.0", "TestFixture:TestFixture_P75", (HALMET_UUID,), 109,
                   "/ADC/", SUB_SHEET, "s.kicad_sch"),
    )
    spec = build_spec(by_ref(comps, "U1"), by_ref(comps, "U2"), tmp_path, config, env={})
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps(spec), encoding="utf-8")
    board = tmp_path / "b.kicad_pcb"

    subprocess.run([str(python), str(WRITER), str(spec_file), str(board)], check=True, capture_output=True)
    (tmp_path / "inspect.py").write_text(INSPECT, encoding="utf-8")
    result = subprocess.run(
        [str(python), str(tmp_path / "inspect.py"), str(board)], check=True, capture_output=True, text=True
    )
    found = json.loads(result.stdout.split("INSPECT", 1)[1])

    assert '(paper "A3")' in board.read_text(encoding="utf-8")
    assert found["copper_layers"] == 4
    assert found["origin"] == [210.0, 148.5]
    assert sorted(found["footprints"], key=lambda f: f["ref"]) == [
        {"ref": "U1", "value": "HALSPA_v0.5.0", "fpid": "TestFixture:TestFixture_P100",
         "layer": "B.Cu", "orientation": 180.0, "at": [210.0, 148.5],
         "path": f"/{HALSPA_UUIDS[0]}", "sheetname": "/", "sheetfile": "s.kicad_sch"},
        {"ref": "U2", "value": "HALMET_v2.0.0", "fpid": "TestFixture:TestFixture_P75",
         "layer": "F.Cu", "orientation": 0.0, "at": [210.0, 148.5],
         "path": f"{SUB_SHEET}{HALMET_UUID}", "sheetname": "/ADC/", "sheetfile": "s.kicad_sch"},
    ]
    assert found["texts"] == [
        {"text": "TestFixture_P75 · TestFixture_P100", "layer": "F.Silkscreen", "at": [210.0, 243.5], "size": 2.0}
    ]
