import dataclasses
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import shapely.geometry as sg
from kipy.board_types import (
    BoardArc,
    BoardBezier,
    BoardCircle,
    BoardPolygon,
    BoardRectangle,
    BoardSegment,
    BoardShape,
    BoardText,
    BoardTextBox,
    Field,
)
from kipy.geometry import Box2, Vector2
from kipy.proto.board.board_types_pb2 import BoardGraphicShape
from kipy.proto.board.board_types_pb2 import BoardLayer as BL
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment

import kitfg.generate_kipart_input as gki
import kitfg.kitfg as kf
from pydantic import ValidationError

from kitfg.config import Annotation, Config, ConfigError, load_config, parse_config
from kitfg.pin_rules import (
    BUILTIN_PIN_RULES,
    BoardSide,
    ExclusionArea,
    Fiducial,
    Frame,
    FrameHole,
    PinRule,
    PinRules,
    PinRulesError,
    PinSide,
    PinType,
    PowerRole,
    UnitMap,
    UnitSpec,
    load_pin_rules,
)

ROOT = "root"
SHEET_UUID = "00000000-0000-0000-0000-0000000000aa"


def make_footprint(reference: str, sheet_uuid: str = ROOT) -> SimpleNamespace:
    sheet_path = None if sheet_uuid == ROOT else SimpleNamespace(path=[sheet_uuid])
    return SimpleNamespace(
        reference_field=SimpleNamespace(text=SimpleNamespace(value=reference)),
        definition=SimpleNamespace(id=SimpleNamespace(library="Lib", name="TestPoint")),
        sheet_path=sheet_path,
    )


def make_pad(net_name: str, x_mm: float, pad_name: str = "1") -> SimpleNamespace:
    """Stand-in for both the kipy pad and the PinInfo extracted from it."""
    return SimpleNamespace(
        pad_name=pad_name,
        net_name=net_name,
        position_mm=(x_mm, 2.0 * x_mm),
        pad_type="THT",
    )


FAKE_EDGE = sg.LinearRing([(0, 0), (10, 0), (10, 5), (0, 5)])


@pytest.fixture
def fake_board(monkeypatch: pytest.MonkeyPatch):
    """Patch the kitfg board accessors to serve the given (reference, net) pads."""

    def install(
        pads: list[tuple[str, ...]],
        footprint=make_footprint,
        grid_origin: tuple[float, float] = (0.0, 0.0),
        silkscreen: Sequence[BoardShape | BoardText] = (),
        edge: sg.LinearRing | None = FAKE_EDGE,
        markers: Sequence[tuple[str, tuple[float, float]]] = (),
    ) -> None:
        """Each pad is (reference, net, *extra); `footprint(reference, *extra)` makes its footprint.

        `silkscreen` is what the board's silkscreen collection returns, and
        `edge` what kf.get_edge returns (Y negated, like breakneck); None
        makes it fail like a board without a usable outline. Each marker is a
        TestFixture_ footprint's (name, board position in mm).
        """
        pairs = [
            (make_pad(net, float(i)), footprint(ref, *extra))
            for i, (ref, net, *extra) in enumerate(pads)
        ]
        monkeypatch.setattr(kf, "get_all_testable_pads_with_footprints", lambda board, selection=None: pairs)
        monkeypatch.setattr(kf, "extract_pad_info", lambda pad, footprint: pad)
        def get_edge(board) -> sg.LinearRing:
            if edge is None:
                raise AssertionError("no closed board outline")
            return edge

        monkeypatch.setattr(kf, "get_edge", get_edge)
        monkeypatch.setattr(kf, "get_grid_origin_mm", lambda board: grid_origin)
        monkeypatch.setattr(kf, "get_silkscreen_items", lambda board: list(silkscreen))
        annotations = [
            SimpleNamespace(
                definition=SimpleNamespace(id=SimpleNamespace(name=name)),
                position=Vector2.from_xy_mm(*position),
            )
            for name, position in markers
        ]
        monkeypatch.setattr(kf, "get_annotation_footprints", lambda board: annotations)

    return install


# Shuffled so the expected order cannot come from input order.
NUMBERING_PADS = [
    ("TP10", "SIG_A"),
    ("TP5", "GND"),
    ("TP2", "+5V"),
    ("TP96", "SIG_B"),
    ("TP3", "+3V3"),
    ("TP1", "GND"),
    ("TP4", "+5V"),
    ("TP9", "SIG_C"),
]


def read_csv_rows(path: Path) -> list[list[str]]:
    lines = path.read_text().splitlines()
    return [[cell.strip() for cell in line.split(",")] for line in lines[2:]]


def read_footprint_pads(path: Path) -> list[tuple[int, float, float]]:
    pattern = r"\(pad \"(\d+)\" thru_hole circle \(at (\S+) (\S+)\)"
    return [
        (int(number), float(x), float(y))
        for number, x, y in re.findall(pattern, path.read_text())
    ]


@pytest.mark.parametrize(
    ("smaller", "larger"),
    [("TP9:A", "TP10:A"), ("TP10:A", "TP96:A"), ("TP9:Z", "TP10:A"), ("C2:X", "TP1:X")],
)
def test_natural_sort_key_orders_reference_numbers(smaller: str, larger: str) -> None:
    assert gki.natural_sort_key(smaller) < gki.natural_sort_key(larger)


def test_pin_numbering_puts_rails_first_signals_in_order_ground_last(
    fake_board,
) -> None:
    fake_board(NUMBERING_PADS)

    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)

    assert [(p.pin_number, p.pin_name) for p in pins] == [
        (1, "TP3:+3V3"),
        (2, "TP2:+5V"),
        (3, "TP4:+5V"),
        (4, "TP9:SIG_C"),
        (5, "TP10:SIG_A"),
        (6, "TP96:SIG_B"),
        (7, "TP1:GND"),
        (8, "TP5:GND"),
    ]


def test_clustered_csv_shows_first_pin_of_each_power_net(fake_board, tmp_path) -> None:
    fake_board(NUMBERING_PADS)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    csv_path = tmp_path / "dut.csv"

    gki.write_kipart_csv(pins, "DUT", csv_path, BUILTIN_PIN_RULES, cluster_power=True)

    assert [(row[1], row[2], row[5]) for row in read_csv_rows(csv_path)] == [
        ("+3V3", "1", ""),
        ("+5V", "2", ""),
        ("+5V", "3", "Y"),
        ("TP9:SIG_C", "4", ""),
        ("TP10:SIG_A", "5", ""),
        ("TP96:SIG_B", "6", ""),
        ("GND", "7", ""),
        ("GND", "8", "Y"),
    ]


def test_clustered_csv_groups_each_ground_net_and_shows_its_first_pin(
    fake_board, tmp_path
) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP4", "GND"), ("TP1", "AGND"), ("TP5", "SIG"), ("TP2", "GND"), ("TP3", "AGND")],
        BUILTIN_PIN_RULES,
        cluster_power=True,
    )

    assert [(row[1], row[2], row[3], row[5]) for row in rows] == [
        ("TP5:SIG", "1", "left", ""),
        ("AGND", "2", "bottom", ""),
        ("AGND", "3", "bottom", "Y"),
        ("GND", "4", "bottom", ""),
        ("GND", "5", "bottom", "Y"),
    ]


def test_unclustered_csv_keeps_ref_net_names_and_hides_nothing(
    fake_board, tmp_path
) -> None:
    fake_board(NUMBERING_PADS)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    csv_path = tmp_path / "dut.csv"

    gki.write_kipart_csv(pins, "DUT", csv_path, BUILTIN_PIN_RULES, cluster_power=False)

    rows = read_csv_rows(csv_path)
    assert [row[1] for row in rows] == [p.pin_name for p in pins]
    assert all(row[5] == "" for row in rows)


def test_single_unit_csv_puts_every_pin_left_in_one_unit_in_row_order(fake_board, tmp_path) -> None:
    fake_board([
        ("TP1", "SIG_A"),
        ("TP2", "GND", SHEET_UUID),
        ("TP3", "+5V"),
        ("TP4", "SIG_B", SHEET_UUID),
    ])
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    multi_path = tmp_path / "multi.csv"
    single_path = tmp_path / "single.csv"

    gki.write_kipart_csv(pins, "DUT", multi_path, BUILTIN_PIN_RULES)
    gki.write_kipart_csv(pins, "DUT", single_path, BUILTIN_PIN_RULES, single_unit=True)

    multi_rows = read_csv_rows(multi_path)
    single_rows = read_csv_rows(single_path)
    assert len({row[0] for row in multi_rows}) == 2
    assert [row[0] for row in single_rows] == ["DUT"] * len(pins)
    assert [row[3] for row in single_rows] == ["left"] * len(pins)
    assert {row[3] for row in multi_rows} == {"left", "top", "bottom"}
    assert [row[1:3] + row[4:] for row in single_rows] == [
        row[1:3] + row[4:] for row in multi_rows
    ]


def test_footprint_is_marked_through_hole(fake_board, tmp_path) -> None:
    fake_board(NUMBERING_PADS)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    footprint_path = tmp_path / "dut.kicad_mod"

    gki.write_kicad_footprint(pins, "DUT", footprint_path, board=None)

    assert "\t(attr through_hole)\n" in footprint_path.read_text()


def test_csv_pins_and_footprint_pads_come_from_one_pin_list(
    fake_board, tmp_path
) -> None:
    fake_board(NUMBERING_PADS)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    csv_path = tmp_path / "dut.csv"
    footprint_path = tmp_path / "dut.kicad_mod"

    gki.write_kipart_csv(pins, "DUT", csv_path, BUILTIN_PIN_RULES, cluster_power=True)
    gki.write_kicad_footprint(pins, "DUT", footprint_path, board=None)

    csv_numbers = [int(row[2]) for row in read_csv_rows(csv_path)]
    pads = read_footprint_pads(footprint_path)
    assert [number for number, _, _ in pads] == csv_numbers
    assert {number: (x, y) for number, x, y in pads} == {
        p.pin_number: p.position for p in pins
    }


def read_footprint_outline(path: Path) -> list[tuple[float, float]]:
    pattern = r'\(fp_line \(start (\S+) (\S+)\).*\(layer "F\.Fab"\)'
    return [(float(x), float(y)) for x, y in re.findall(pattern, path.read_text())]


def test_footprint_is_placed_relative_to_the_board_grid_origin(
    fake_board, tmp_path
) -> None:
    fake_board(NUMBERING_PADS, grid_origin=(3.0, 4.0))
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    footprint_path = tmp_path / "dut.kicad_mod"

    gki.write_kicad_footprint(pins, "DUT", footprint_path, board=None)

    pads = read_footprint_pads(footprint_path)
    assert {number: (x, y) for number, x, y in pads} == {
        p.pin_number: (p.position[0] - 3.0, p.position[1] - 4.0) for p in pins
    }
    assert read_footprint_outline(footprint_path) == [
        (-3.0, -4.0),
        (7.0, -4.0),
        (7.0, -9.0),
        (-3.0, -9.0),
    ]


def test_grid_origin_is_read_from_the_board_in_mm() -> None:
    requested = []

    class Board:
        def get_origin(self, origin_type):
            requested.append(origin_type)
            return SimpleNamespace(x=3_000_000, y=-4_500_000)

    assert kf.get_grid_origin_mm(Board()) == (3.0, -4.5)
    assert requested == [kf.BoardOriginType.BOT_GRID]


PICO_RAIL_RULES = PinRules((PinRule(r"^PICO_3V3$", PinType.POWER_IN, PowerRole.RAIL),))


def write_csv_rows(
    fake_board,
    tmp_path: Path,
    pads: list[tuple[str, ...]],
    rules: PinRules,
    **options: bool,
) -> list[list[str]]:
    fake_board(pads)
    pins, _, _ = gki.extract_pcb_pins(None, rules)
    csv_path = tmp_path / "dut.csv"
    gki.write_kipart_csv(pins, "DUT", csv_path, rules, **options)
    return read_csv_rows(csv_path)


def test_custom_rail_rule_numbers_pins_first_and_places_them_on_top(
    fake_board, tmp_path
) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP1", "SIG_A"), ("TP5", "PICO_3V3"), ("TP2", "SIG_B"), ("TP3", "PICO_3V3")],
        PICO_RAIL_RULES,
    )

    assert [(row[1], row[2], row[3], row[4]) for row in rows] == [
        ("TP3:PICO_3V3", "1", "top", "power_in"),
        ("TP5:PICO_3V3", "2", "top", "power_in"),
        ("TP1:SIG_A", "3", "left", "passive"),
        ("TP2:SIG_B", "4", "left", "passive"),
    ]


def test_custom_rules_replace_builtins_so_unmatched_nets_are_passive_left(
    fake_board, tmp_path
) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP4", ""), ("TP3", "GND"), ("TP2", "+5V"), ("TP1", "UART_TX")],
        PICO_RAIL_RULES,
        cluster_power=True,
    )

    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == [
        ("TP1:UART_TX", "1", "left", "passive", ""),
        ("TP2:+5V", "2", "left", "passive", ""),
        ("TP3:GND", "3", "left", "passive", ""),
        ("TP4:1", "4", "left", "passive", ""),
    ]


def test_custom_ground_rule_drives_clustering(fake_board, tmp_path) -> None:
    rules = PinRules((PinRule(r"^VSS$", PinType.POWER_IN, PowerRole.GROUND),))

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP1", "VSS"), ("TP2", "GND"), ("TP3", "VSS"), ("TP4", "GND")],
        rules,
        cluster_power=True,
    )

    assert [(row[1], row[2], row[3], row[5]) for row in rows] == [
        ("TP2:GND", "1", "left", ""),
        ("TP4:GND", "2", "left", ""),
        ("VSS", "3", "bottom", ""),
        ("VSS", "4", "bottom", "Y"),
    ]


def test_kicad_unconnected_net_keeps_its_name_and_is_passive_left(
    fake_board, tmp_path
) -> None:
    rules = PinRules((PinRule(r"3V3", PinType.POWER_IN, PowerRole.RAIL),))

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("J1", "unconnected-(J1-3V3-Pad1)"), ("J1", "3V3")],
        rules,
        cluster_power=True,
    )

    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == [
        ("3V3", "1", "top", "power_in", ""),
        ("J1:unconnected-(J1-3V3-Pad1)", "2", "left", "passive", ""),
    ]


POWER_OUT_RAIL_RULES = PinRules((PinRule(r"^\+12V$", PinType.POWER_OUT, PowerRole.RAIL),))


def test_clustered_power_out_rail_is_named_by_net_and_never_hidden(
    fake_board, tmp_path
) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP1", "SIG"), ("J5", "+12V"), ("J3", "+12V")],
        POWER_OUT_RAIL_RULES,
        cluster_power=True,
    )

    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == [
        ("+12V", "1", "top", "power_out", ""),
        ("+12V", "2", "top", "power_out", ""),
        ("TP1:SIG", "3", "left", "passive", ""),
    ]


def test_unclustered_power_out_rail_keeps_ref_net_names(fake_board, tmp_path) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("J5", "+12V"), ("J3", "+12V")],
        POWER_OUT_RAIL_RULES,
        cluster_power=False,
    )

    assert [(row[1], row[5]) for row in rows] == [("J3:+12V", ""), ("J5:+12V", "")]


@pytest.mark.parametrize("pin_type", [PinType.POWER_OUT, PinType.PASSIVE])
def test_clustered_ground_not_typed_power_in_is_named_by_net_and_never_hidden(
    fake_board, tmp_path, pin_type: PinType
) -> None:
    rules = PinRules((PinRule(r"^GND$", pin_type, PowerRole.GROUND),))

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP2", "GND"), ("TP1", "GND")],
        rules,
        cluster_power=True,
    )

    assert [(row[1], row[3], row[4], row[5]) for row in rows] == [
        ("GND", "bottom", str(pin_type), ""),
        ("GND", "bottom", str(pin_type), ""),
    ]


def test_clustered_power_in_without_power_role_keeps_ref_net_names(
    fake_board, tmp_path
) -> None:
    rules = PinRules((PinRule(r"^VBUS$", PinType.POWER_IN),))

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP2", "VBUS"), ("TP1", "VBUS")],
        rules,
        cluster_power=True,
    )

    assert [(row[1], row[3], row[4], row[5]) for row in rows] == [
        ("TP1:VBUS", "left", "power_in", ""),
        ("TP2:VBUS", "left", "power_in", ""),
    ]


def test_single_unit_puts_custom_rail_left(fake_board, tmp_path) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP1", "SIG_A"), ("TP2", "PICO_3V3")],
        PICO_RAIL_RULES,
        single_unit=True,
    )

    assert [(row[1], row[2], row[3], row[4]) for row in rows] == [
        ("TP2:PICO_3V3", "1", "left", "power_in"),
        ("TP1:SIG_A", "2", "left", "passive"),
    ]


RIGHT_SIDE_RULES = dataclasses.replace(BUILTIN_PIN_RULES, pin_side=PinSide.RIGHT)


def test_pin_side_puts_every_pin_on_that_side_and_changes_nothing_else(
    fake_board, tmp_path
) -> None:
    pads = [("TP1", "SIG_A"), ("TP2", "GND"), ("TP3", "+5V"), ("TP4", "+5V")]
    derived = write_csv_rows(
        fake_board, tmp_path, pads, BUILTIN_PIN_RULES, cluster_power=True
    )
    right = write_csv_rows(
        fake_board, tmp_path, pads, RIGHT_SIDE_RULES, cluster_power=True
    )

    assert [(row[1], row[3], row[5]) for row in derived] == [
        ("+5V", "top", ""),
        ("+5V", "top", "Y"),
        ("TP1:SIG_A", "left", ""),
        ("GND", "bottom", ""),
    ]
    assert [row[3] for row in right] == ["right"] * len(pads)
    assert [row[:3] + row[4:] for row in right] == [
        row[:3] + row[4:] for row in derived
    ]


def test_pin_side_leaves_pin_numbers_and_footprint_unchanged(
    fake_board, tmp_path
) -> None:
    fake_board(NUMBERING_PADS)
    outputs = []
    for rules in (BUILTIN_PIN_RULES, RIGHT_SIDE_RULES):
        pins, _, _ = gki.extract_pcb_pins(None, rules)
        footprint_file = tmp_path / "dut.kicad_mod"
        gki.write_kicad_footprint(pins, "DUT", footprint_file, board=None)
        outputs.append((
            [(p.pin_number, p.pad_name, p.pin_name, p.net_name) for p in pins],
            footprint_file.read_text(),
        ))

    assert outputs[0] == outputs[1]


def test_single_unit_ignores_pin_side(fake_board, tmp_path) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP1", "SIG_A"), ("TP2", "GND"), ("TP3", "+5V")],
        RIGHT_SIDE_RULES,
        single_unit=True,
    )

    assert [row[3] for row in rows] == ["left"] * 3


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("TP1", "No Net", "3", 0), "TP1:3"),
        (("TP1", "", "3", 0), "TP1:3"),
        (("TP1", "", "", 7), "TP1:Pin_7"),
        (("", "SIG", "1", 4), "Unknown_4:SIG"),
        (("TP1", "My Net", "1", 0), "TP1:My_Net"),
    ],
)
def test_create_pin_name_fallbacks(args: tuple[str, str, str, int], expected: str) -> None:
    assert gki.create_pin_name(*args) == expected


def test_build_uuid_mappings_names_root_and_sheet_units() -> None:
    pairs = [
        (make_pad("A", 0.0), make_footprint("TP1")),
        (make_pad("B", 1.0), make_footprint("TP2", SHEET_UUID)),
    ]

    _, _, sheet_mapping, sheet_uuid_mapping = gki.build_uuid_mappings(pairs)

    assert sheet_mapping[ROOT] == "Unit-root"
    assert sheet_uuid_mapping[ROOT] == "root"
    assert sheet_mapping[str([SHEET_UUID])] == "Unit-01"


class FakeKiCad:
    """Stand-in for kipy.KiCad that records each connection attempt."""

    connections: ClassVar[list[str]] = []
    timeouts_ms: ClassVar[list[int | None]] = []

    def __init__(self, timeout_ms: int | None = None) -> None:
        FakeKiCad.connections.append("KiCad")
        FakeKiCad.timeouts_ms.append(timeout_ms)

    board: ClassVar[object] = object()

    def get_board(self) -> object:
        return FakeKiCad.board


@pytest.fixture
def run_main(monkeypatch: pytest.MonkeyPatch):
    """Run gki.main() with the given command-line arguments and a fake KiCad."""
    FakeKiCad.connections = []
    FakeKiCad.timeouts_ms = []
    FakeKiCad.board = object()
    monkeypatch.setattr(gki, "kipy", SimpleNamespace(KiCad=FakeKiCad))

    def run(*args: str) -> int:
        monkeypatch.setattr("sys.argv", ["generate-kipart-input", *args])
        return gki.main()

    return run


CUSTOM_RULES_TOML = r"""
[[rule]]
pattern = '^PICO_3V3$'
type = "power_in"
power = "rail"

[[rule]]
pattern = '^P\d+r\d+$'
type = "bidirectional"
"""

MAIN_PADS = [
    ("TP1", "/Pico/p1r00"),
    ("TP5", "PICO_3V3"),
    ("TP2", "SIG_A"),
    ("TP3", "PICO_3V3"),
    ("TP4", "GND"),
]


@pytest.mark.parametrize(
    "content",
    [None, "", "[[rules]]\npattern = 'x'\ntype = 'input'\n", "[[rule]]\npattern = 'x'\ntype = 'pwr'\n"],
    ids=["missing file", "empty file", "misspelled key", "unknown type"],
)
def test_main_rejects_bad_rules_file_before_contacting_kicad(
    run_main, tmp_path, capsys, content: str | None
) -> None:
    rules_path = tmp_path / "rules.toml"
    if content is not None:
        rules_path.write_text(content)
    with pytest.raises(PinRulesError) as loader_error:
        load_pin_rules(rules_path)

    status = run_main(str(tmp_path / "dut"), "--pin-rules", str(rules_path))

    assert status == 1
    assert capsys.readouterr().out == f"Error: {loader_error.value}\n"
    assert FakeKiCad.connections == []
    assert list(tmp_path.iterdir()) == ([rules_path] if content is not None else [])


def test_main_classifies_numbers_and_clusters_by_rules_file(
    run_main, fake_board, tmp_path
) -> None:
    fake_board(MAIN_PADS)
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text(CUSTOM_RULES_TOML)

    status = run_main(
        str(tmp_path / "dut"), "--symbol-name", "DUT", "--pin-rules", str(rules_path), "--cluster-power"
    )

    assert status == 0
    rows = read_csv_rows(tmp_path / "dut.csv")
    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == [
        ("PICO_3V3", "1", "top", "power_in", ""),
        ("PICO_3V3", "2", "top", "power_in", "Y"),
        ("TP1:/Pico/p1r00", "3", "left", "bidirectional", ""),
        ("TP2:SIG_A", "4", "left", "passive", ""),
        ("TP4:GND", "5", "left", "passive", ""),
    ]
    pads = read_footprint_pads(tmp_path / "dut.kicad_mod")
    assert [number for number, _, _ in pads] == [1, 2, 3, 4, 5]


def test_main_names_every_power_pin_by_net_but_hides_only_power_in_repeats(
    run_main, fake_board, tmp_path
) -> None:
    fake_board([*MAIN_PADS, ("J5", "+12V"), ("J3", "+12V")])
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text(
        CUSTOM_RULES_TOML + "\n[[rule]]\npattern = '^\\+12V$'\ntype = 'power_out'\npower = 'rail'\n"
    )

    status = run_main(
        str(tmp_path / "dut"), "--symbol-name", "DUT", "--pin-rules", str(rules_path), "--cluster-power"
    )

    assert status == 0
    rows = read_csv_rows(tmp_path / "dut.csv")
    assert [(row[1], row[4], row[5]) for row in rows if row[3] == "top"] == [
        ("+12V", "power_out", ""),
        ("+12V", "power_out", ""),
        ("PICO_3V3", "power_in", ""),
        ("PICO_3V3", "power_in", "Y"),
    ]


def test_main_uses_builtin_rules_without_pin_rules(run_main, fake_board, tmp_path) -> None:
    fake_board([*MAIN_PADS, ("TP6", "+5V"), ("TP7", "/USB_D+"), ("TP8", "UART_TX")])

    status = run_main(str(tmp_path / "dut"), "--symbol-name", "DUT")

    assert status == 0
    rows = read_csv_rows(tmp_path / "dut.csv")
    assert [(row[1], row[3], row[4]) for row in rows] == [
        ("TP6:+5V", "top", "power_in"),
        ("TP1:/Pico/p1r00", "left", "passive"),
        ("TP2:SIG_A", "left", "passive"),
        ("TP3:PICO_3V3", "left", "passive"),
        ("TP5:PICO_3V3", "left", "passive"),
        ("TP7:/USB_D+", "left", "passive"),
        ("TP8:UART_TX", "left", "passive"),
        ("TP4:GND", "bottom", "power_in"),
    ]


def test_help_lists_pin_rules_option(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["generate-kipart-input", "--help"])

    with pytest.raises(SystemExit):
        gki.parse_args()

    assert "--pin-rules FILE" in capsys.readouterr().out


ADC1_SHEET = "/ADC/ADS1115 1/"
ADC2_SHEET = "/ADC/ADS1115 2/"
CTRL_SHEET = "/Control Header/"
BOARD_FILENAME = "board.kicad_pcb"


class FakeKiid:
    """Stand-in for a kipy KIID: `.value` is the UUID, str() is protobuf text."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __str__(self) -> str:
        return f'value: "{self.value}"'


def footprint_path(reference: str, sheet_name: str) -> str:
    """Symbol path of a footprint: a UUID per sheet name, then one for the footprint."""
    return f"/{sheet_name.encode().hex()}/{reference}" if sheet_name else ""


def make_sheet_footprint(reference: str, sheet_name: str) -> SimpleNamespace:
    footprint = make_footprint(reference)
    path = footprint_path(reference, sheet_name)
    if path:
        footprint.sheet_path = SimpleNamespace(
            path=[FakeKiid(part) for part in path.strip("/").split("/")]
        )
    return footprint


def write_board_file(path: Path, footprints: dict[str, str]) -> None:
    """Write a .kicad_pcb holding each footprint's path and sheet name."""
    blocks = "".join(
        '\t(footprint "Lib:TestPoint"\n'
        f'\t\t(property "Reference" "{reference}")\n'
        f'\t\t(path "{footprint_path(reference, sheet_name)}")\n'
        f'\t\t(sheetname "{sheet_name}")\n'
        "\t)\n"
        for reference, sheet_name in footprints.items()
        if sheet_name
    )
    path.write_text(f"(kicad_pcb\n\t(version 20250000)\n{blocks})\n", encoding="utf-8")


@pytest.fixture
def sheet_board(fake_board, tmp_path: Path):
    """Serve (reference, net, sheet name) pads from a board saved in tmp_path."""

    def install(
        pads: list[tuple[str, str, str]],
        unsaved: tuple[str, ...] = (),
        saved: bool = True,
    ) -> SimpleNamespace:
        fake_board(pads, footprint=make_sheet_footprint)
        if saved:
            footprints = {ref: sheet for ref, _, sheet in pads if ref not in unsaved}
            write_board_file(tmp_path / BOARD_FILENAME, footprints)
        return SimpleNamespace(
            document=SimpleNamespace(
                project=SimpleNamespace(path=str(tmp_path)),
                board_filename=BOARD_FILENAME,
            )
        )

    return install


def with_units(*units: tuple[str, ...], power_unit: str | None = None) -> PinRules:
    """Built-in pin rules plus units given as (name, *sheet patterns)."""
    specs = tuple(
        UnitSpec(name, tuple(re.compile(sheet, re.IGNORECASE) for sheet in sheets))
        for name, *sheets in units
    )
    return PinRules(BUILTIN_PIN_RULES.rules, UnitMap(specs, power_unit))


CTRL_ADC_RULES = with_units(("CTRL", "^/Control Header/"), ("ADC", "^/ADC/"))
POWER_CTRL_ADC_RULES = with_units(
    ("POWER",), ("CTRL", "^/Control Header/"), ("ADC", "^/ADC/"), power_unit="POWER"
)

# ADC pins get lower pin numbers than CTRL's, though CTRL's table comes first.
SHEET_PADS = [
    ("J1", "SDA", CTRL_SHEET),
    ("H2", "/ADC/AIN1", ADC2_SHEET),
    ("H1", "/ADC/AIN0", ADC1_SHEET),
    ("J1", "SCL", CTRL_SHEET),
]

POWER_SHEET_PADS = [
    ("H1", "+5V", ADC1_SHEET),
    ("H1", "GND", ADC1_SHEET),
    ("H1", "/ADC/AIN0", ADC1_SHEET),
    ("J1", "GND", CTRL_SHEET),
    ("J1", "+5V", CTRL_SHEET),
    ("J1", "SDA", CTRL_SHEET),
]


def unit_csv_rows(
    board: object, tmp_path: Path, rules: PinRules, **options: bool
) -> list[list[str]]:
    pins, _, _ = gki.extract_pcb_pins(board, rules)
    csv_path = tmp_path / "dut.csv"
    gki.write_kipart_csv(pins, "DUT", csv_path, rules, **options)
    return read_csv_rows(csv_path)


def test_configured_units_take_pins_by_sheet_and_rows_follow_table_order(
    sheet_board, tmp_path
) -> None:
    board = sheet_board(SHEET_PADS)

    rows = unit_csv_rows(board, tmp_path, CTRL_ADC_RULES)

    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("CTRL", "J1:SCL", "3"),
        ("CTRL", "J1:SDA", "4"),
        ("ADC", "H1:/ADC/AIN0", "1"),
        ("ADC", "H2:/ADC/AIN1", "2"),
    ]


def test_power_unit_takes_power_pins_from_every_sheet_and_clusters_them(
    sheet_board, tmp_path
) -> None:
    board = sheet_board(POWER_SHEET_PADS)

    rows = unit_csv_rows(board, tmp_path, POWER_CTRL_ADC_RULES, cluster_power=True)

    assert [(row[0], row[1], row[2], row[3], row[5]) for row in rows] == [
        ("POWER", "+5V", "1", "top", ""),
        ("POWER", "+5V", "2", "top", "Y"),
        ("POWER", "GND", "5", "bottom", ""),
        ("POWER", "GND", "6", "bottom", "Y"),
        ("CTRL", "J1:SDA", "4", "left", ""),
        ("ADC", "H1:/ADC/AIN0", "3", "left", ""),
    ]


def test_without_power_unit_power_pins_stay_on_their_sheets_unit(
    sheet_board, tmp_path
) -> None:
    board = sheet_board(POWER_SHEET_PADS)

    rows = unit_csv_rows(board, tmp_path, CTRL_ADC_RULES, cluster_power=True)

    # The first row of a clustered net is its visible pin, whichever unit it is in.
    assert [(row[0], row[1], row[2], row[5]) for row in rows] == [
        ("CTRL", "+5V", "2", ""),
        ("CTRL", "J1:SDA", "4", ""),
        ("CTRL", "GND", "6", ""),
        ("ADC", "+5V", "1", "Y"),
        ("ADC", "H1:/ADC/AIN0", "3", ""),
        ("ADC", "GND", "5", "Y"),
    ]


def test_unit_config_leaves_pin_numbers_and_footprint_unchanged(
    sheet_board, tmp_path
) -> None:
    board = sheet_board(POWER_SHEET_PADS + SHEET_PADS)
    outputs = []
    for rules in (BUILTIN_PIN_RULES, POWER_CTRL_ADC_RULES):
        pins, _, _ = gki.extract_pcb_pins(board, rules)
        footprint_file = tmp_path / "dut.kicad_mod"
        gki.write_kicad_footprint(pins, "DUT", footprint_file, board=None)
        outputs.append((
            [(p.pin_number, p.pad_name, p.pin_name, p.net_name) for p in pins],
            footprint_file.read_text(),
        ))

    assert outputs[0] == outputs[1]


def test_unmatched_sheets_are_all_reported_in_one_error(sheet_board) -> None:
    board = sheet_board([
        *SHEET_PADS,
        ("U7", "SIG_X", "/New Sheet/"),
        ("U7", "SIG_Y", "/New Sheet/"),
        ("U3", "SIG_Z", "/Another Sheet/"),
        ("H9", "SIG_W", ""),
    ])

    with pytest.raises(gki.UnitAssignmentError) as error:
        gki.extract_pcb_pins(board, CTRL_ADC_RULES)

    lines = str(error.value).splitlines()
    assert lines[1:] == [
        "  (no sheet): 1 pin, e.g. H9",
        "  '/Another Sheet/': 1 pin, e.g. U3",
        "  '/New Sheet/': 2 pins, e.g. U7",
    ]


def test_power_unit_pins_need_no_sheet_match(sheet_board, tmp_path) -> None:
    board = sheet_board([*SHEET_PADS, ("U7", "GND", "/Board Power/")])

    rows = unit_csv_rows(board, tmp_path, POWER_CTRL_ADC_RULES)

    assert ("POWER", "U7:GND") in [(row[0], row[1]) for row in rows]


def test_units_that_get_no_pins_are_all_reported_in_table_order(sheet_board) -> None:
    board = sheet_board([("J1", "SDA", CTRL_SHEET)])

    with pytest.raises(gki.UnitAssignmentError) as error:
        gki.extract_pcb_pins(board, POWER_CTRL_ADC_RULES)

    assert str(error.value) == (
        "these [[unit]] tables in the pin rules get no pins: 'POWER', 'ADC'"
    )


def test_unit_whose_sheet_holds_only_power_pins_gets_no_pins(sheet_board) -> None:
    board = sheet_board([
        ("H1", "+5V", ADC1_SHEET),
        ("H1", "GND", ADC1_SHEET),
        ("J1", "SDA", CTRL_SHEET),
    ])

    with pytest.raises(gki.UnitAssignmentError, match="get no pins: 'ADC'$"):
        gki.extract_pcb_pins(board, POWER_CTRL_ADC_RULES)


def test_power_unit_without_power_pins_gets_no_pins(sheet_board) -> None:
    board = sheet_board(SHEET_PADS)

    with pytest.raises(gki.UnitAssignmentError, match="get no pins: 'POWER'$"):
        gki.extract_pcb_pins(board, POWER_CTRL_ADC_RULES)


def test_unmatched_sheet_error_wins_over_unit_without_pins(sheet_board) -> None:
    board = sheet_board([("J1", "SDA", CTRL_SHEET), ("U7", "SIG_X", "/New Sheet/")])

    with pytest.raises(gki.UnitAssignmentError) as error:
        gki.extract_pcb_pins(board, CTRL_ADC_RULES)

    assert str(error.value).startswith("no [[unit]] table in the pin rules matches")
    assert "get no pins" not in str(error.value)


UNIT_RULES_TOML = r"""
power_unit = "POWER"

[[rule]]
pattern = '^\+\d+V$'
type = "power_in"
power = "rail"

[[rule]]
pattern = '^GND$'
type = "power_in"
power = "ground"

[[unit]]
name = "POWER"

[[unit]]
name = "CTRL"
sheets = ['^/Control Header/']

[[unit]]
name = "ADC"
sheets = ['^/ADC/']
"""

USB_UNIT_TOML = """
[[unit]]
name = "USB"
sheets = ['^/USB/']
"""


@pytest.fixture
def unit_rules_file(tmp_path: Path) -> Path:
    path = tmp_path / "rules.toml"
    path.write_text(UNIT_RULES_TOML)
    return path


@pytest.fixture
def empty_unit_rules_file(tmp_path: Path) -> Path:
    """The unit rules plus a USB unit that no sheet of the test boards matches."""
    path = tmp_path / "empty-unit-rules.toml"
    path.write_text(UNIT_RULES_TOML + USB_UNIT_TOML)
    return path


def run_with_units(run_main, tmp_path: Path, rules_path: Path, *args: str) -> int:
    return run_main(
        str(tmp_path / "dut"),
        "--symbol-name",
        "DUT",
        "--pin-rules",
        str(rules_path),
        *args,
    )


def assert_no_output_files(tmp_path: Path) -> None:
    assert not (tmp_path / "dut.csv").exists()
    assert not (tmp_path / "dut.kicad_mod").exists()


def test_main_assigns_units_from_rules_file(
    run_main, sheet_board, unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board(POWER_SHEET_PADS + SHEET_PADS)

    status = run_with_units(run_main, tmp_path, unit_rules_file, "--cluster-power")

    assert status == 0
    rows = read_csv_rows(tmp_path / "dut.csv")
    assert [row[0] for row in rows] == ["POWER"] * 4 + ["CTRL"] * 3 + ["ADC"] * 3
    assert "  Units: ['POWER', 'CTRL', 'ADC']\n" in capsys.readouterr().out
    pads = read_footprint_pads(tmp_path / "dut.kicad_mod")
    assert [number for number, _, _ in pads] == list(range(1, 11))


def test_main_prints_sheet_to_unit_mapping(
    run_main, sheet_board, unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board(POWER_SHEET_PADS + SHEET_PADS)

    status = run_with_units(run_main, tmp_path, unit_rules_file, "--print-pins")

    assert status == 0
    out = capsys.readouterr().out
    mapping = out.split("Sheet to Unit mapping:\n", 1)[1].splitlines()
    assert mapping == [
        "  POWER: (power pins)",
        f"  CTRL: {CTRL_SHEET}",
        f"  ADC: {ADC1_SHEET}",
        f"  ADC: {ADC2_SHEET}",
    ]
    assert_no_output_files(tmp_path)


def test_main_rejects_pins_on_unmatched_sheet_before_writing(
    run_main, sheet_board, unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board([*SHEET_PADS, ("U7", "SIG_X", "/New Sheet/")])

    status = run_with_units(run_main, tmp_path, unit_rules_file)

    assert status == 1
    out = capsys.readouterr().out
    assert "Error: " in out
    assert "'/New Sheet/': 1 pin, e.g. U7" in out
    assert_no_output_files(tmp_path)


def test_main_rejects_unit_without_pins_before_writing(
    run_main, sheet_board, empty_unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board(POWER_SHEET_PADS + SHEET_PADS)

    status = run_with_units(run_main, tmp_path, empty_unit_rules_file)

    assert status == 1
    assert (
        "Error: these [[unit]] tables in the pin rules get no pins: 'USB'"
        in capsys.readouterr().out
    )
    assert_no_output_files(tmp_path)


def test_main_rejects_units_when_no_pad_is_selected(
    run_main, sheet_board, unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board([])

    status = run_with_units(run_main, tmp_path, unit_rules_file)

    assert status == 1
    assert (
        "Error: these [[unit]] tables in the pin rules get no pins: "
        "'POWER', 'CTRL', 'ADC'" in capsys.readouterr().out
    )
    assert_no_output_files(tmp_path)


def test_single_unit_ignores_unit_without_pins(
    run_main, sheet_board, empty_unit_rules_file, tmp_path
) -> None:
    FakeKiCad.board = sheet_board(POWER_SHEET_PADS + SHEET_PADS)

    status = run_with_units(run_main, tmp_path, empty_unit_rules_file, "--single-unit")

    assert status == 0
    assert [row[0] for row in read_csv_rows(tmp_path / "dut.csv")] == ["DUT"] * 10


def test_main_asks_to_save_board_when_footprint_is_not_in_board_file(
    run_main, sheet_board, unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board(SHEET_PADS, unsaved=("H2",))

    status = run_with_units(run_main, tmp_path, unit_rules_file)

    assert status == 1
    out = capsys.readouterr().out
    assert (
        f"Error: {tmp_path / BOARD_FILENAME}: footprint H2 is not in the saved board"
        in out
    )
    assert "save the board in KiCad" in out
    assert_no_output_files(tmp_path)


def test_main_reports_missing_board_file(
    run_main, sheet_board, unit_rules_file, tmp_path, capsys
) -> None:
    FakeKiCad.board = sheet_board(SHEET_PADS, saved=False)

    status = run_with_units(run_main, tmp_path, unit_rules_file)

    assert status == 1
    assert (
        f"Error: {tmp_path / BOARD_FILENAME}: cannot read board file"
        in capsys.readouterr().out
    )
    assert_no_output_files(tmp_path)


def test_single_unit_overrides_unit_config_without_reading_board_file(
    run_main, sheet_board, unit_rules_file, tmp_path
) -> None:
    FakeKiCad.board = sheet_board(
        [*SHEET_PADS, ("U7", "SIG_X", "/New Sheet/")], saved=False
    )

    status = run_with_units(run_main, tmp_path, unit_rules_file, "--single-unit")

    assert status == 0
    rows = read_csv_rows(tmp_path / "dut.csv")
    assert [row[0] for row in rows] == ["DUT"] * 5
    assert [row[2] for row in rows] == ["1", "2", "3", "4", "5"]


def test_main_waits_long_enough_for_large_boards(run_main, fake_board, tmp_path) -> None:
    fake_board(MAIN_PADS)
    # Without --symbol-name, main reads the project name and then reconnects.
    FakeKiCad.board = SimpleNamespace(get_project=lambda: SimpleNamespace(name="DUT"))

    status = run_main(str(tmp_path / "dut"))

    assert status == 0
    assert FakeKiCad.timeouts_ms == [kf.KICAD_TIMEOUT_MS] * 2


def test_main_puts_every_pin_on_pin_side_from_rules_file(
    run_main, sheet_board, unit_rules_file, tmp_path
) -> None:
    FakeKiCad.board = sheet_board(POWER_SHEET_PADS + SHEET_PADS)
    assert run_with_units(run_main, tmp_path, unit_rules_file, "--cluster-power") == 0
    derived = read_csv_rows(tmp_path / "dut.csv")
    derived_footprint = (tmp_path / "dut.kicad_mod").read_text()
    right_path = tmp_path / "right-rules.toml"
    right_path.write_text('pin_side = "right"\n' + UNIT_RULES_TOML)

    status = run_with_units(run_main, tmp_path, right_path, "--cluster-power")

    assert status == 0
    rows = read_csv_rows(tmp_path / "dut.csv")
    assert {row[3] for row in derived} == {"top", "bottom", "left"}
    assert [row[3] for row in rows] == ["right"] * 10
    assert [row[:3] + row[4:] for row in rows] == [
        row[:3] + row[4:] for row in derived
    ]
    assert (tmp_path / "dut.kicad_mod").read_text() == derived_footprint


def test_main_single_unit_ignores_pin_side_from_rules_file(
    run_main, fake_board, tmp_path
) -> None:
    fake_board(MAIN_PADS)
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text('pin_side = "right"\n' + CUSTOM_RULES_TOML)

    status = run_main(
        str(tmp_path / "dut"), "--pin-rules", str(rules_path), "--single-unit"
    )

    assert status == 0
    assert [row[3] for row in read_csv_rows(tmp_path / "dut.csv")] == ["left"] * 5


# --- Silkscreen copied into the footprint ---

SExpr = str | list["SExpr"]

SEXPR_TOKEN = re.compile(r'\(|\)|"(?:\\.|[^"\\])*"|[^\s()]+')
SEXPR_ESCAPES = {"n": "\n", '"': '"', "\\": "\\"}


def parse_sexpr(text: str) -> SExpr:
    """Parse KiCad s-expression text; quoted strings come back unescaped."""
    stack: list[list[SExpr]] = [[]]
    for token in SEXPR_TOKEN.findall(text):
        if token == "(":
            stack.append([])
        elif token == ")":
            done = stack.pop()
            stack[-1].append(done)
        elif token.startswith('"'):
            stack[-1].append(
                re.sub(r"\\(.)", lambda m: SEXPR_ESCAPES[m.group(1)], token[1:-1])
            )
        else:
            stack[-1].append(token)
    (root,) = stack[0]
    return root


def children(node: SExpr, head: str) -> list[list[SExpr]]:
    assert isinstance(node, list)
    return [child for child in node if isinstance(child, list) and child[0] == head]


def child(node: SExpr, head: str) -> list[SExpr]:
    (found,) = children(node, head)
    return found


def point(node: SExpr, head: str) -> tuple[float, float]:
    _, x, y = child(node, head)[:3]
    assert isinstance(x, str) and isinstance(y, str)
    return (float(x), float(y))


def layer(node: SExpr) -> list[SExpr]:
    return child(node, "layer")[1:]


def stroke_width(node: SExpr) -> float:
    (_, width) = child(child(node, "stroke"), "width")
    assert isinstance(width, str)
    return float(width)


def fill(node: SExpr) -> str:
    (_, value) = child(node, "fill")
    assert isinstance(value, str)
    return value


def nm(x_mm: float, y_mm: float) -> Vector2:
    return Vector2.from_xy_mm(x_mm, y_mm)


def with_stroke(shape, layer_id: int, width_mm: float, filled: bool = False):
    shape.layer = layer_id
    shape.attributes.stroke.width = round(width_mm * 1e6)
    shape.attributes.fill.filled = filled
    return shape


def segment(layer_id, start, end, width_mm=0.12) -> BoardSegment:
    shape = BoardSegment()
    shape.start, shape.end = nm(*start), nm(*end)
    return with_stroke(shape, layer_id, width_mm)


def circle(layer_id, center, radius_mm, width_mm=0.12, filled=False) -> BoardCircle:
    shape = BoardCircle()
    shape.center = nm(*center)
    shape.radius_point = nm(center[0] + radius_mm, center[1])
    return with_stroke(shape, layer_id, width_mm, filled)


def arc(layer_id, start, mid, end, width_mm=0.12) -> BoardArc:
    shape = BoardArc()
    shape.start, shape.mid, shape.end = nm(*start), nm(*mid), nm(*end)
    return with_stroke(shape, layer_id, width_mm)


def rectangle(layer_id, top_left, bottom_right, width_mm=0.12, filled=False):
    shape = BoardRectangle()
    shape.top_left, shape.bottom_right = nm(*top_left), nm(*bottom_right)
    return with_stroke(shape, layer_id, width_mm, filled)


def bezier(layer_id, start, control1, control2, end, width_mm=0.12) -> BoardBezier:
    shape = BoardBezier()
    shape.start, shape.control1 = nm(*start), nm(*control1)
    shape.control2, shape.end = nm(*control2), nm(*end)
    return with_stroke(shape, layer_id, width_mm)


def polygon(layer_id, points, width_mm=0.0, filled=True) -> BoardPolygon:
    """Each of `points` is an (x, y) vertex or a (start, mid, end) arc vertex."""
    proto = BoardGraphicShape()
    outline = proto.shape.polygon.polygons.add().outline
    for vertex in points:
        if isinstance(vertex[0], tuple):
            arc_node = outline.nodes.add().arc
            for part, xy_mm in zip((arc_node.start, arc_node.mid, arc_node.end), vertex):
                part.CopyFrom(nm(*xy_mm).proto)
        else:
            outline.nodes.add().point.CopyFrom(nm(*vertex).proto)
    outline.closed = True
    return with_stroke(BoardPolygon(proto=proto), layer_id, width_mm, filled)


def text(layer_id, value, position, size=(1.0, 1.0), thickness_mm=0.15) -> BoardText:
    item = BoardText()
    item.layer = layer_id
    item.value = value
    item.position = nm(*position)
    item.attributes.size = nm(*size)
    item.attributes.stroke_width = round(thickness_mm * 1e6)
    item.attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER
    item.attributes.vertical_alignment = VerticalAlignment.VA_CENTER
    item.attributes.keep_upright = True
    return item


def write_with_silkscreen(
    fake_board,
    tmp_path: Path,
    items: Sequence[BoardShape | BoardText],
    pads=(("TP1", "SIG_A"),),
    grid_origin=(0.0, 0.0),
    board=None,
    edge=None,
    **kwargs,
) -> SExpr:
    """Write a footprint; without `edge` the board has no outline to filter by."""
    fake_board(list(pads), grid_origin=grid_origin, silkscreen=items, edge=edge)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    path = tmp_path / "dut.kicad_mod"
    gki.write_kicad_footprint(pins, "DUT", path, board, **kwargs)
    return parse_sexpr(path.read_text())


def silk(footprint: SExpr, head: str) -> list[list[SExpr]]:
    return [
        item for item in children(footprint, head) if layer(item)[0].endswith(".SilkS")
    ]


def test_silkscreen_line_moves_by_the_grid_origin_and_keeps_its_width(
    fake_board, tmp_path
) -> None:
    line = segment(BL.BL_F_SilkS, (10.0, 20.0), (15.5, 20.0), width_mm=0.15)

    footprint = write_with_silkscreen(fake_board, tmp_path, [line], grid_origin=(3.0, 4.0))

    (written,) = silk(footprint, "fp_line")
    assert point(written, "start") == (7.0, 16.0)
    assert point(written, "end") == (12.5, 16.0)
    assert layer(written) == ["F.SilkS"]
    assert stroke_width(written) == 0.15


def test_back_silkscreen_stays_on_the_back_unmirrored(fake_board, tmp_path) -> None:
    line = segment(BL.BL_B_SilkS, (1.0, 2.0), (4.0, -3.0))

    footprint = write_with_silkscreen(fake_board, tmp_path, [line])

    (written,) = silk(footprint, "fp_line")
    assert layer(written) == ["B.SilkS"]
    assert (point(written, "start"), point(written, "end")) == ((1.0, 2.0), (4.0, -3.0))


def test_polygons_keep_their_points_and_fill(fake_board, tmp_path) -> None:
    points = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0)]
    items = [
        polygon(BL.BL_F_SilkS, points, filled=True),
        polygon(BL.BL_F_SilkS, points, width_mm=0.1, filled=False),
    ]

    footprint = write_with_silkscreen(fake_board, tmp_path, items, grid_origin=(1.0, 0.0))

    filled, unfilled = silk(footprint, "fp_poly")
    assert [fill(filled), fill(unfilled)] == ["yes", "no"]
    xys = [tuple(float(v) for v in xy[1:]) for xy in children(child(filled, "pts"), "xy")]
    assert xys == [(-1.0, 0.0), (1.0, 0.0), (1.0, 1.0)]
    assert stroke_width(unfilled) == 0.1


# A polygon with a rounded right side: two corners, an arc vertex, a corner.
ARC_POLYGON_POINTS = [(0.0, 0.0), ((2.0, 0.0), (3.0, 1.0), (2.0, 2.0)), (0.0, 2.0)]


def test_polygon_arc_vertices_keep_start_mid_and_end(fake_board, tmp_path) -> None:
    item = polygon(BL.BL_F_SilkS, ARC_POLYGON_POINTS)

    footprint = write_with_silkscreen(fake_board, tmp_path, [item], grid_origin=(1.0, 0.5))

    (written,) = silk(footprint, "fp_poly")
    pts = child(written, "pts")
    assert [entry[0] for entry in pts[1:]] == ["xy", "arc", "xy"]
    written_arc = child(pts, "arc")
    assert [point(written_arc, head) for head in ("start", "mid", "end")] == [
        (1.0, -0.5),
        (2.0, 0.5),
        (1.0, 1.5),
    ]


def test_rectangle_keeps_its_corners_and_fill(fake_board, tmp_path) -> None:
    item = rectangle(BL.BL_B_SilkS, (1.0, 2.0), (5.0, 7.0), filled=True)

    footprint = write_with_silkscreen(fake_board, tmp_path, [item])

    (written,) = silk(footprint, "fp_rect")
    assert (point(written, "start"), point(written, "end")) == ((1.0, 2.0), (5.0, 7.0))
    assert fill(written) == "yes"
    assert layer(written) == ["B.SilkS"]


def test_arcs_circles_and_curves_keep_their_geometry(fake_board, tmp_path) -> None:
    items = [
        arc(BL.BL_F_SilkS, (0.0, 0.0), (1.0, 1.0), (2.0, 0.0)),
        circle(BL.BL_F_SilkS, (5.0, 5.0), 1.5, filled=True),
        bezier(BL.BL_B_SilkS, (0.0, 0.0), (1.0, 1.0), (2.0, 1.0), (3.0, 0.0)),
    ]

    footprint = write_with_silkscreen(fake_board, tmp_path, items, grid_origin=(1.0, 1.0))

    (written_arc,) = silk(footprint, "fp_arc")
    assert [point(written_arc, key) for key in ("start", "mid", "end")] == [
        (-1.0, -1.0),
        (0.0, 0.0),
        (1.0, -1.0),
    ]
    (written_circle,) = silk(footprint, "fp_circle")
    assert point(written_circle, "center") == (4.0, 4.0)
    assert point(written_circle, "end") == (5.5, 4.0)
    assert fill(written_circle) == "yes"
    (curve,) = silk(footprint, "fp_curve")
    xys = [tuple(float(v) for v in xy[1:]) for xy in children(child(curve, "pts"), "xy")]
    assert xys == [(-1.0, -1.0), (0.0, 0.0), (1.0, 0.0), (2.0, -1.0)]
    assert layer(curve) == ["B.SilkS"]


def knockout_text() -> BoardText:
    item = text(BL.BL_B_SilkS, "HALMET", (20.0, 30.0), size=(2.0, 2.5), thickness_mm=0.5)
    item.proto.knockout = True
    attributes = item.attributes
    attributes.font_name = "IBM Plex Sans Medm"
    attributes.bold = True
    attributes.italic = True
    attributes.mirrored = True
    attributes.angle = 90.0
    attributes.horizontal_alignment = HorizontalAlignment.HA_LEFT
    attributes.vertical_alignment = VerticalAlignment.VA_BOTTOM
    attributes.keep_upright = False
    return item


def test_knockout_text_keeps_its_effects(fake_board, tmp_path) -> None:
    footprint = write_with_silkscreen(
        fake_board, tmp_path, [knockout_text()], grid_origin=(10.0, 10.0)
    )

    (written,) = silk(footprint, "fp_text")
    assert written[1:3] == ["user", "HALMET"]
    assert child(written, "at")[1:] == ["10", "20", "90"]
    assert layer(written) == ["B.SilkS", "knockout"]
    assert children(written, "unlocked") == [["unlocked", "yes"]]
    effects = child(written, "effects")
    font = child(effects, "font")
    assert child(font, "face") == ["face", "IBM Plex Sans Medm"]
    # KiCad writes the height first.
    assert child(font, "size") == ["size", "2.5", "2"]
    assert child(font, "thickness") == ["thickness", "0.5"]
    assert child(font, "bold") == ["bold", "yes"]
    assert child(font, "italic") == ["italic", "yes"]
    assert child(effects, "justify") == ["justify", "left", "bottom", "mirror"]


def test_plain_text_gets_kicads_default_effects(fake_board, tmp_path) -> None:
    footprint = write_with_silkscreen(
        fake_board, tmp_path, [text(BL.BL_F_SilkS, "J1", (1.0, 2.0))]
    )

    (written,) = silk(footprint, "fp_text")
    assert layer(written) == ["F.SilkS"]
    assert children(written, "unlocked") == []
    effects = child(written, "effects")
    assert children(effects, "justify") == []
    font = child(effects, "font")
    assert [entry[0] for entry in font[1:]] == ["size", "thickness"]


def test_text_with_quotes_newlines_and_parentheses_survives(fake_board, tmp_path) -> None:
    value = 'IN "A" (5V)\\n2nd line\\\\'.replace("\\n", "\n").replace("\\\\", "\\")

    footprint = write_with_silkscreen(
        fake_board, tmp_path, [text(BL.BL_F_SilkS, value, (0.0, 0.0))]
    )

    (written,) = silk(footprint, "fp_text")
    assert written[2] == value


def test_silkscreen_dot_and_pad_at_one_board_point_coincide(fake_board, tmp_path) -> None:
    # make_pad puts the first pad at (0, 0) and the second at (1, 2).
    dot = circle(BL.BL_F_SilkS, (1.0, 2.0), 0.25, filled=True)

    footprint = write_with_silkscreen(
        fake_board,
        tmp_path,
        [dot],
        pads=(("TP1", "SIG_A"), ("TP2", "SIG_B")),
        grid_origin=(30.0, -40.0),
    )

    pads = {tuple(entry[1:2]): point(entry, "at") for entry in children(footprint, "pad")}
    (written,) = silk(footprint, "fp_circle")
    assert point(written, "center") == pads[("2",)] == (-29.0, 42.0)


class SilkBoard:
    """Stand-in for a kipy Board serving silkscreen items, boxes and variables."""

    def __init__(
        self,
        shapes: Sequence[BoardShape] = (),
        texts: Sequence[BoardText | BoardTextBox] = (),
        footprints: Sequence[SimpleNamespace] = (),
        boxes: dict[str, Box2] | None = None,
        variables: dict[str, str] | None = None,
    ) -> None:
        self.shapes = list(shapes)
        self.texts = list(texts)
        self.footprints = list(footprints)
        self.boxes = boxes or {}
        self.variables = variables or {}
        self.box_requests: list[int] = []

    def get_shapes(self):
        return self.shapes

    def get_text(self):
        return self.texts

    def get_footprints(self):
        return self.footprints

    def get_item_bounding_box(self, items):
        if not isinstance(items, list):
            self.box_requests.append(1)
            return self.boxes.get(items.id.value)
        self.box_requests.append(len(items))
        return [self.boxes[item.id.value] for item in items if item.id.value in self.boxes]

    def expand_text_variables(self, values: list[str]) -> list[str]:
        def expand(value: str) -> str:
            for name, replacement in self.variables.items():
                value = value.replace(f"${{{name}}}", replacement)
            return value

        return [expand(value) for value in values]


def field(layer_id, value, position, visible=True, name="User") -> Field:
    item = Field()
    item.proto.name = name
    item.text = text(layer_id, value, position)
    item.visible = visible
    return item


def silk_footprint(reference: str, shapes=(), texts=()) -> SimpleNamespace:
    return SimpleNamespace(
        definition=SimpleNamespace(shapes=list(shapes)),
        texts_and_fields=list(texts),
        reference_field=field(BL.BL_F_Fab, reference, (0.0, 0.0), name="Reference"),
    )


def texts_of(items) -> list[str]:
    return [item.value for item in items if isinstance(item, BoardText)]


def test_reference_variable_becomes_the_footprints_reference() -> None:
    board = SilkBoard(
        footprints=[
            silk_footprint(
                "R5", texts=[text(BL.BL_F_SilkS, "${REFERENCE}", (1.0, 1.0))]
            )
        ]
    )

    assert texts_of(kf.get_silkscreen_items(board)) == ["R5"]


def test_other_variables_are_expanded_by_the_board() -> None:
    board = SilkBoard(
        texts=[
            text(BL.BL_F_SilkS, "v${REVISION}", (0.0, 0.0)),
            text(BL.BL_B_SilkS, "plain", (0.0, 0.0)),
        ],
        footprints=[
            silk_footprint(
                "U1", texts=[text(BL.BL_B_SilkS, "${REFERENCE} ${REVISION}", (0.0, 0.0))]
            )
        ],
        variables={"REVISION": "2.0.0"},
    )

    assert sorted(texts_of(kf.get_silkscreen_items(board))) == [
        "U1 2.0.0",
        "plain",
        "v2.0.0",
    ]


def test_only_silkscreen_items_are_collected() -> None:
    kept = [
        segment(BL.BL_F_SilkS, (0.0, 0.0), (1.0, 0.0)),
        segment(BL.BL_B_SilkS, (0.0, 0.0), (1.0, 0.0)),
    ]
    board = SilkBoard(
        shapes=[
            kept[0],
            segment(BL.BL_F_Cu, (0.0, 0.0), (1.0, 0.0)),
            segment(BL.BL_Edge_Cuts, (0.0, 0.0), (1.0, 0.0)),
        ],
        texts=[text(BL.BL_F_Fab, "fab", (0.0, 0.0)), text(BL.BL_F_SilkS, "silk", (0.0, 0.0))],
        footprints=[
            silk_footprint(
                "U1",
                shapes=[kept[1], segment(BL.BL_F_Fab, (0.0, 0.0), (1.0, 0.0))],
                texts=[
                    field(BL.BL_F_Fab, "U1", (0.0, 0.0), name="Reference"),
                    text(BL.BL_B_Cu, "copper", (0.0, 0.0)),
                ],
            )
        ],
    )

    items = kf.get_silkscreen_items(board)

    assert [item for item in items if isinstance(item, BoardShape)] == kept
    assert texts_of(items) == ["silk"]


def test_hidden_fields_are_skipped_and_visible_ones_copied() -> None:
    board = SilkBoard(
        footprints=[
            silk_footprint(
                "C3",
                texts=[
                    field(BL.BL_F_SilkS, "C3", (0.0, 0.0), visible=True, name="Reference"),
                    field(BL.BL_F_SilkS, "100n", (0.0, 1.0), visible=False, name="Value"),
                ],
            )
        ]
    )

    assert texts_of(kf.get_silkscreen_items(board)) == ["C3"]


def text_box(layer_id, value) -> BoardTextBox:
    item = BoardTextBox()
    item.layer = layer_id
    item.value = value
    return item


def test_text_boxes_are_skipped_and_counted(capsys) -> None:
    board = SilkBoard(
        texts=[text(BL.BL_F_SilkS, "kept", (0.0, 0.0)), text_box(BL.BL_F_SilkS, "board box")],
        footprints=[
            silk_footprint("U1", texts=[text_box(BL.BL_F_SilkS, "footprint box")])
        ],
    )

    items = kf.get_silkscreen_items(board)

    assert items == [board.texts[0]]
    assert "Silkscreen: 2 text boxes not copied" in capsys.readouterr().out


def with_id(item, item_id: str):
    item.proto.id.value = item_id
    return item


def box_mm(x_mm: float, y_mm: float, w_mm: float, h_mm: float) -> Box2:
    return Box2.from_xywh(
        round(x_mm * 1e6), round(y_mm * 1e6), round(w_mm * 1e6), round(h_mm * 1e6)
    )


# An exclusion area from (-10, -10) to (10, 10) around a grid origin at (100, 50).
EXCLUSION = ExclusionArea(position=(0.0, 0.0), size=(20.0, 20.0))
EXCLUSION_ORIGIN = (100.0, 50.0)


def exclusion_board() -> tuple[SilkBoard, list[BoardShape | BoardText]]:
    inside = with_id(segment(BL.BL_F_SilkS, (95.0, 45.0), (96.0, 45.0)), "inside")
    crossing = with_id(text(BL.BL_B_SilkS, "J2", (110.0, 50.0)), "crossing")
    outside = with_id(segment(BL.BL_F_SilkS, (120.0, 50.0), (121.0, 50.0)), "outside")
    corner = with_id(segment(BL.BL_B_SilkS, (89.0, 39.0), (89.5, 39.5)), "corner")
    boxes = {
        "inside": box_mm(95.0, 45.0, 1.0, 0.1),
        "crossing": box_mm(109.0, 49.0, 2.0, 1.0),
        "outside": box_mm(120.0, 50.0, 1.0, 0.1),
        "corner": box_mm(89.0, 39.0, 0.5, 0.5),
    }
    return SilkBoard(boxes=boxes), [inside, crossing, outside, corner]


def test_exclusion_drops_items_inside_or_crossing_and_counts_them() -> None:
    board, items = exclusion_board()

    selection = kf.select_silkscreen_items(
        board, items, None, (EXCLUSION,), EXCLUSION_ORIGIN
    )

    assert [item.id.value for item in selection.items] == ["outside", "corner"]
    assert selection.excluded == {BL.BL_F_SilkS: 1, BL.BL_B_SilkS: 1}
    assert selection.off_board == {}
    assert board.box_requests == [len(items)]


def test_no_outline_and_no_exclusion_keep_everything_without_asking_for_boxes() -> None:
    board, items = exclusion_board()

    selection = kf.select_silkscreen_items(board, items, None, (), EXCLUSION_ORIGIN)

    assert selection.items == items
    assert selection.excluded == {} and selection.off_board == {}
    assert board.box_requests == []


def test_items_without_a_box_are_kept_and_the_rest_still_line_up() -> None:
    board, items = exclusion_board()
    del board.boxes["inside"]

    selection = kf.select_silkscreen_items(
        board, items, None, (EXCLUSION,), EXCLUSION_ORIGIN
    )

    assert [item.id.value for item in selection.items] == ["inside", "outside", "corner"]


def test_footprint_writer_reports_items_dropped_per_layer(
    fake_board, tmp_path, capsys
) -> None:
    board, items = exclusion_board()

    footprint = write_with_silkscreen(
        fake_board,
        tmp_path,
        items,
        grid_origin=EXCLUSION_ORIGIN,
        board=board,
        exclusions=(EXCLUSION,),
    )

    out = capsys.readouterr().out
    assert "Silkscreen: 2 items copied" in out
    assert "dropped by exclusion areas: F.SilkS 1, B.SilkS 1" in out
    assert "no usable board outline" in out
    assert len(silk(footprint, "fp_line")) == 2
    assert silk(footprint, "fp_text") == []


def test_main_passes_silkscreen_exclusions_from_rules_file(
    run_main, fake_board, tmp_path, capsys
) -> None:
    board, items = exclusion_board()
    FakeKiCad.board = board
    fake_board(MAIN_PADS, grid_origin=EXCLUSION_ORIGIN, silkscreen=items, edge=None)
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text(
        CUSTOM_RULES_TOML
        + "\n[[silkscreen.exclude]]\nposition = [0.0, 0.0]\nsize = [20.0, 20.0]\n"
    )

    status = run_main(
        str(tmp_path / "dut"), "--symbol-name", "DUT", "--pin-rules", str(rules_path)
    )

    assert status == 0
    assert "dropped by exclusion areas: F.SilkS 1, B.SilkS 1" in capsys.readouterr().out
    footprint = parse_sexpr((tmp_path / "dut.kicad_mod").read_text())
    assert len(silk(footprint, "fp_line")) == 2
    assert silk(footprint, "fp_text") == []


# A board from (100, 10) to (140, 40) in board coordinates (y down); kf.get_edge
# returns it with Y negated, plus the float noise arc endpoints carry.
BOARD_EDGE = sg.LinearRing(
    [(100.0, -10.0), (140.0000004, -10.0), (140.0, -40.0000003), (100.0, -40.0)]
)


def outline_board() -> tuple[SilkBoard, list[BoardShape | BoardText]]:
    inside = with_id(segment(BL.BL_F_SilkS, (110.0, 20.0), (111.0, 20.0)), "inside")
    straddling = with_id(text(BL.BL_B_SilkS, "J1", (140.0, 25.0)), "straddling")
    far = with_id(segment(BL.BL_F_SilkS, (-100.0, -60.0), (-90.0, -60.0)), "far")
    mirrored = with_id(segment(BL.BL_B_SilkS, (110.0, -20.0), (111.0, -20.0)), "mirrored")
    boxes = {
        "inside": box_mm(110.0, 20.0, 1.0, 0.1),
        "straddling": box_mm(139.0, 24.5, 2.0, 1.0),
        "far": box_mm(-100.0, -60.0, 10.0, 0.1),
        # Where "inside" would be if Y were taken with the wrong sign.
        "mirrored": box_mm(110.0, -20.0, 1.0, 0.1),
    }
    return SilkBoard(boxes=boxes), [inside, straddling, far, mirrored]


SILK_OUTLINE_LINES = 2 * 4
"""Lines a four-cornered board outline adds, on F.SilkS and B.SilkS together."""


def test_silkscreen_off_the_board_is_dropped_and_straddling_items_kept() -> None:
    board, items = outline_board()

    selection = kf.select_silkscreen_items(
        board, items, kf.board_outline_polygon(BOARD_EDGE), (), (120.0, 25.0)
    )

    assert [item.id.value for item in selection.items] == ["inside", "straddling"]
    assert selection.off_board == {BL.BL_F_SilkS: 1, BL.BL_B_SilkS: 1}
    assert selection.excluded == {}


def test_off_board_items_are_not_also_counted_as_excluded() -> None:
    board, items = outline_board()
    everything = ExclusionArea(position=(0.0, 0.0), size=(1000.0, 1000.0))

    selection = kf.select_silkscreen_items(
        board, items, kf.board_outline_polygon(BOARD_EDGE), (everything,), (0.0, 0.0)
    )

    assert selection.items == []
    assert selection.off_board == {BL.BL_F_SilkS: 1, BL.BL_B_SilkS: 1}
    assert selection.excluded == {BL.BL_F_SilkS: 1, BL.BL_B_SilkS: 1}


def test_outline_polygon_snaps_float_noise() -> None:
    polygon = kf.board_outline_polygon(BOARD_EDGE)

    assert polygon is not None
    assert polygon.bounds == (100.0, 10.0, 140.0, 40.0)


def test_writer_drops_and_reports_off_board_silkscreen(fake_board, tmp_path, capsys) -> None:
    board, items = outline_board()

    footprint = write_with_silkscreen(
        fake_board, tmp_path, items, grid_origin=(120.0, 25.0), board=board, edge=BOARD_EDGE
    )

    out = capsys.readouterr().out
    assert "Silkscreen: 2 items copied; dropped off the board: F.SilkS 1, B.SilkS 1" in out
    assert "no usable board outline" not in out
    assert len(silk(footprint, "fp_line")) == 1 + SILK_OUTLINE_LINES
    assert len(silk(footprint, "fp_text")) == 1


def test_without_an_outline_nothing_is_dropped_and_a_warning_is_printed(
    fake_board, tmp_path, capsys
) -> None:
    board, items = outline_board()

    footprint = write_with_silkscreen(fake_board, tmp_path, items, board=board, edge=None)

    out = capsys.readouterr().out
    assert "Warning: no usable board outline; copying silkscreen on and off the board" in out
    assert "Silkscreen: 4 items copied" in out
    assert "dropped off the board" not in out
    assert len(silk(footprint, "fp_line")) == 3
    assert board.box_requests == []


def outline_segments(footprint, layer_name: str) -> set[frozenset[tuple[float, float]]]:
    return {
        frozenset((point(line, "start"), point(line, "end")))
        for line in children(footprint, "fp_line")
        if layer(line) == [layer_name]
    }


def test_board_outline_is_drawn_on_fab_and_both_silkscreens(fake_board, tmp_path) -> None:
    footprint = write_with_silkscreen(
        fake_board, tmp_path, [], grid_origin=(120.0, 25.0), edge=BOARD_EDGE
    )

    corners = [(-20.0, -15.0), (20.0, -15.0), (20.0, 15.0), (-20.0, 15.0)]
    expected = {frozenset((corners[i], corners[(i + 1) % 4])) for i in range(4)}
    for layer_name in ("F.Fab", "F.SilkS", "B.SilkS"):
        assert outline_segments(footprint, layer_name) == expected, layer_name
    assert {stroke_width(line) for line in silk(footprint, "fp_line")} == {0.15}


def test_framed_footprint_keeps_the_board_outline_off_the_silkscreen(
    fake_board, tmp_path
) -> None:
    fake_board([("TP1", "SIG_A")], edge=BOARD_EDGE)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    path = tmp_path / "JIG.kicad_mod"

    gki.write_kicad_footprint(pins, "JIG", path, board=None, frame=JIG_FRAME)

    footprint = parse_sexpr(path.read_text())
    assert len(outline_segments(footprint, "F.Fab")) == 4
    assert silk(footprint, "fp_line") == []


# A ring crossing itself, Y negated like kf.get_edge returns it.
BOW_TIE_EDGE = sg.LinearRing([(100.0, -10.0), (140.0, -40.0), (140.0, -10.0), (100.0, -40.0)])


def test_self_crossing_outline_gives_no_polygon() -> None:
    assert kf.board_outline_polygon(BOW_TIE_EDGE) is None


def test_unusable_outline_is_still_drawn_but_drops_nothing(
    fake_board, tmp_path, capsys
) -> None:
    board, items = outline_board()

    footprint = write_with_silkscreen(
        fake_board, tmp_path, items, board=board, edge=BOW_TIE_EDGE
    )

    out = capsys.readouterr().out
    fab_lines = [line for line in children(footprint, "fp_line") if layer(line) == ["F.Fab"]]
    assert len(fab_lines) == 4
    assert "Warning: no usable board outline; copying silkscreen on and off the board" in out
    assert "dropped off the board" not in out
    assert len(silk(footprint, "fp_line")) == 3 + SILK_OUTLINE_LINES
    assert board.box_requests == []


KICAD_CLI = shutil.which("kicad-cli") or "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"


@pytest.mark.skipif(not Path(KICAD_CLI).exists(), reason="kicad-cli not installed")
def test_kicad_upgrade_round_trip_keeps_every_silkscreen_item(fake_board, tmp_path) -> None:
    items = [
        segment(BL.BL_F_SilkS, (0.0, 0.0), (1.0, 0.0)),
        arc(BL.BL_F_SilkS, (0.0, 0.0), (1.0, 1.0), (2.0, 0.0)),
        circle(BL.BL_B_SilkS, (5.0, 5.0), 1.0, filled=True),
        rectangle(BL.BL_B_SilkS, (1.0, 1.0), (3.0, 2.0)),
        polygon(BL.BL_F_SilkS, [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0)]),
        polygon(BL.BL_B_SilkS, ARC_POLYGON_POINTS),
        bezier(BL.BL_F_SilkS, (0.0, 0.0), (1.0, 1.0), (2.0, 1.0), (3.0, 0.0)),
        knockout_text(),
        text(BL.BL_F_SilkS, 'quoted "x" (y)', (1.0, 2.0)),
    ]
    fake_board([("TP1", "SIG_A")], silkscreen=items, edge=None)
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    library = tmp_path / "in.pretty"
    gki.write_kicad_footprint(
        pins, "DUT", library / "DUT.kicad_mod", board=None, frame=JIG_FRAME
    )
    upgraded = tmp_path / "out.pretty"

    subprocess.run(
        [KICAD_CLI, "fp", "upgrade", "--force", "-o", str(upgraded), str(library)],
        check=True,
        capture_output=True,
    )

    original = parse_sexpr((library / "DUT.kicad_mod").read_text())
    after = parse_sexpr((upgraded / "DUT.kicad_mod").read_text())
    for head in ("fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "fp_curve", "fp_text"):
        assert len(silk(after, head)) == len(silk(original, head)) > 0, head
    knockout = next(t for t in silk(after, "fp_text") if t[2] == "HALMET")
    assert layer(knockout) == ["B.SilkS", "knockout"]
    font = child(child(knockout, "effects"), "font")
    assert child(font, "face") == ["face", "IBM Plex Sans Medm"]
    assert child(child(knockout, "effects"), "justify") == ["justify", "left", "bottom", "mirror"]
    assert [fill(item) for item in silk(after, "fp_circle")] == ["yes"]
    (arc_poly,) = [item for item in silk(after, "fp_poly") if layer(item) == ["B.SilkS"]]
    after_arc = child(child(arc_poly, "pts"), "arc")
    assert [point(after_arc, head) for head in ("start", "mid", "end")] == [
        (2.0, 0.0),
        (3.0, 1.0),
        (2.0, 2.0),
    ]
    assert sorted(entry[1] for entry in children(after, "pad")) == ["", "", "", "1"]
    assert sorted(edge_cuts(after)) == sorted(edge_cuts(original))
    assert len(edge_cuts(after)) == 8


# --- Jig frame written into the footprint ---

JIG_FRAME = Frame(
    size=(260.0, 200.0),
    corner_radius=3.0,
    holes=(FrameHole(3.2, (-125.0, -95.0)), FrameHole(1.152, (115.0, 95.0))),
    fiducials=(Fiducial(1.0, 2.0, BoardSide.FRONT, (-110.0, -95.0)),),
)


def write_with_frame(fake_board, tmp_path: Path, frame: Frame | None) -> SExpr:
    return write_with_silkscreen(
        fake_board, tmp_path, [], pads=(("TP1", "SIG_A"), ("TP2", "SIG_B")), frame=frame
    )


def edge_cuts(footprint: SExpr) -> list[tuple[str, tuple[tuple[float, float], ...]]]:
    """Each Edge.Cuts item as (kind, its points), with start and end in sorted order."""
    found = []
    for head in ("fp_line", "fp_arc"):
        for item in children(footprint, head):
            if layer(item) == ["Edge.Cuts"]:
                keys = ("start", "end") if head == "fp_line" else ("start", "mid", "end")
                points = tuple(point(item, key) for key in keys)
                # KiCad may reverse an item's direction when it saves it.
                start, *mid, end = points
                points = (min(start, end), *mid, max(start, end))
                found.append((head, points))
    return found


def circle_center(a, b, c) -> tuple[float, float]:
    (ax, ay), (bx, by), (cx, cy) = a, b, c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    ux = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
    uy = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
    # The midpoint is written to 1 nm, so the centre comes out within a few nm.
    return (round(ux, 3), round(uy, 3))


def test_frame_outline_is_a_rounded_rectangle_on_edge_cuts(fake_board, tmp_path) -> None:
    footprint = write_with_frame(fake_board, tmp_path, JIG_FRAME)

    cuts = edge_cuts(footprint)
    lines = sorted(points for kind, points in cuts if kind == "fp_line")
    # The HALSER sandwich's 260 x 200 outline, around its centre.
    assert lines == sorted(
        [
            ((-127.0, -100.0), (127.0, -100.0)),
            ((-127.0, 100.0), (127.0, 100.0)),
            ((-130.0, -97.0), (-130.0, 97.0)),
            ((130.0, -97.0), (130.0, 97.0)),
        ]
    )
    arcs = [points for kind, points in cuts if kind == "fp_arc"]
    assert sorted(circle_center(*arc) for arc in arcs) == [
        (-127.0, -97.0),
        (-127.0, 97.0),
        (127.0, -97.0),
        (127.0, 97.0),
    ]
    line_ends = {end for line in lines for end in line}
    arc_ends = {end for start, _, end in arcs} | {start for start, _, _ in arcs}
    assert arc_ends == line_ends


def test_frame_without_corner_radius_is_four_lines(fake_board, tmp_path) -> None:
    footprint = write_with_frame(fake_board, tmp_path, Frame((10.0, 6.0), 0.0, (), ()))

    assert sorted(points for _, points in edge_cuts(footprint)) == sorted(
        [
            ((-5.0, -3.0), (5.0, -3.0)),
            ((-5.0, 3.0), (5.0, 3.0)),
            ((-5.0, -3.0), (-5.0, 3.0)),
            ((5.0, -3.0), (5.0, 3.0)),
        ]
    )


def unnumbered_pads(footprint: SExpr) -> list[list[SExpr]]:
    return [pad for pad in children(footprint, "pad") if pad[1] == ""]


def test_frame_holes_are_unnumbered_npth_pads_with_their_drill(fake_board, tmp_path) -> None:
    holes = tuple(
        FrameHole(3.2, (x, y)) for x, y in ((-125.0, -95.0), (125.0, -95.0), (-125.0, 95.0), (125.0, 95.0))
    )
    footprint = write_with_frame(fake_board, tmp_path, Frame((260.0, 200.0), 3.0, holes, ()))

    pads = unnumbered_pads(footprint)
    assert [pad[2:4] for pad in pads] == [["np_thru_hole", "circle"]] * 4
    assert [point(pad, "at") for pad in pads] == [hole.position for hole in holes]
    assert {tuple(child(pad, "drill")) for pad in pads} == {("drill", "3.2")}
    assert {tuple(child(pad, "size")) for pad in pads} == {("size", "3.2", "3.2")}
    assert [pad[1] for pad in children(footprint, "pad") if pad[1]] == ["1", "2"]


@pytest.mark.parametrize(
    ("side", "layers"),
    [(BoardSide.FRONT, ["F.Cu", "F.Mask"]), (BoardSide.BACK, ["B.Cu", "B.Mask"])],
)
def test_fiducial_is_copper_and_mask_only_with_its_mask_opening(
    fake_board, tmp_path, side: BoardSide, layers: list[str]
) -> None:
    fiducial = Fiducial(1.0, 2.5, side, (-110.0, 95.0))
    footprint = write_with_frame(
        fake_board, tmp_path, Frame((260.0, 200.0), 3.0, (), (fiducial,))
    )

    (pad,) = unnumbered_pads(footprint)
    assert pad[2:4] == ["smd", "circle"]
    assert point(pad, "at") == (-110.0, 95.0)
    assert child(pad, "size") == ["size", "1", "1"]
    assert child(pad, "layers")[1:] == layers
    assert child(pad, "solder_mask_margin") == ["solder_mask_margin", "0.75"]
    assert child(pad, "property") == ["property", "pad_prop_fiducial_glob"]


def test_fiducial_clearance_keeps_copper_out_of_its_mask_opening(fake_board, tmp_path) -> None:
    fiducial = Fiducial(1.0, 2.0, BoardSide.FRONT, (-110.0, 95.0))
    footprint = write_with_frame(
        fake_board, tmp_path, Frame((260.0, 200.0), 3.0, (), (fiducial,))
    )

    (pad,) = unnumbered_pads(footprint)
    # 0.5 mm mask margin plus 0.1 mm keeps a copper pour out of the opening.
    assert child(pad, "clearance") == ["clearance", "0.6"]


def test_without_frame_there_are_no_edge_cuts_and_no_extra_pads(fake_board, tmp_path) -> None:
    footprint = write_with_frame(fake_board, tmp_path, None)

    assert edge_cuts(footprint) == []
    assert unnumbered_pads(footprint) == []
    assert [pad[1] for pad in children(footprint, "pad")] == ["1", "2"]


def test_main_writes_the_frame_from_the_rules_file(run_main, fake_board, tmp_path) -> None:
    fake_board(MAIN_PADS)
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text(
        CUSTOM_RULES_TOML
        + "[frame]\nsize = [260, 200]\ncorner_radius = 3\n"
        + "[[frame.hole]]\ndiameter = 3.2\nposition = [-125, -95]\n"
    )

    assert run_main(str(tmp_path / "dut"), "--pin-rules", str(rules_path)) == 0

    footprint = parse_sexpr((tmp_path / "dut.kicad_mod").read_text())
    assert len(edge_cuts(footprint)) == 8
    assert [point(pad, "at") for pad in unnumbered_pads(footprint)] == [(-125.0, -95.0)]


HALMET_MARKERS = (
    ("TestFixture_AlignmentPin_5.0mm", (111.0, 63.0)),
    ("TestFixture_AlignmentPin_5.0mm", (156.0, 63.0)),
    ("TestFixture_PressurePin_3.0mm", (120.0, 80.0)),
    ("TestFixture_NoPin", (130.0, 90.0)),
    ("TestFixture_AlignmentPin_5.0mm", (111.0, 109.0)),
    ("TestFixture_AlignmentPin_5.0mm", (156.0, 109.0)),
)


REPO = Path(__file__).resolve().parent.parent

SANDWICH_ANNOTATIONS = """
[annotations]
"TestFixture_NoPin" = [{ type = "None" }, { type = "None" }, { type = "None" }]
"TestFixture_P75" = [
    { type = "SimpleHole", diameter_mm = 1.4 },
    { type = "SimpleHole", diameter_mm = 1.4 },
    { type = "None" },
]
"TestFixture_P100" = [
    { type = "CounterboreHole", diameter_mm = 1.7, counterbore_diameter_mm = 3.0, counterbore_depth_mm = 0.5 },
    { type = "SimpleHole", diameter_mm = 2.5 },
    { type = "None" },
]
"TestFixture_AlignmentPin_5.0mm" = [
    { type = "SimpleHole", diameter_mm = 2.7 },
    { type = "SimpleHole", diameter_mm = 2.7 },
    { type = "None" },
]
"TestFixture_PressurePin_3.0mm" = [
    { type = "None" },
    { type = "None" },
    { type = "SimpleHole", diameter_mm = 3.2 },
]
"""


def sandwich_config_text(annotations: str = SANDWICH_ANNOTATIONS, project: str = "") -> str:
    """example_config.toml with its [annotations] replaced; `project` replaces its [project]."""
    head = (REPO / "example_config.toml").read_text().split("[annotations]")[0]
    if project:
        head = project + head[head.index("[plate]"):]
    return head + annotations


def write_sandwich_config(tmp_path: Path, **kwargs) -> Path:
    path = tmp_path / "fixture.toml"
    path.write_text(sandwich_config_text(**kwargs))
    return path


def sandwich_config(tmp_path: Path, **kwargs) -> Config:
    return load_config(str(write_sandwich_config(tmp_path, **kwargs)))


def pin(number: int, position: tuple[float, float], pad_type: str = "THT") -> gki.PinData:
    return gki.PinData(number, "1", f"TP{number}:SIG", "SIG", position, pad_type, ROOT, "", "TestPoint")


def test_without_a_config_only_alignment_pin_markers_get_holes() -> None:
    holes = gki.marker_holes(HALMET_MARKERS, None)

    assert [hole.position for hole in holes] == [
        (111.0, 63.0),
        (156.0, 63.0),
        (111.0, 109.0),
        (156.0, 109.0),
    ]
    assert {hole.diameter for hole in holes} == {2.7}


def test_config_marker_holes_are_plate_a_entries_except_for_pad_markers(tmp_path) -> None:
    markers = [*HALMET_MARKERS, ("TestFixture_P75", (140.0, 70.0))]

    holes = gki.marker_holes(markers, sandwich_config(tmp_path))

    # Pressure pins have no plate A hole; P75 and NoPin size or leave out a pad.
    assert [(hole.marker, hole.diameter) for hole in holes] == [
        ("TestFixture_AlignmentPin_5.0mm", 2.7)
    ] * 4


def test_a_marker_missing_from_the_config_is_an_error(tmp_path) -> None:
    markers = [*HALMET_MARKERS, ("TestFixture_P50", (2.0, 2.0)), ("TestFixture_P60", (3.0, 3.0))]

    with pytest.raises(gki.FixtureConfigError, match="TestFixture_P50, TestFixture_P60"):
        gki.marker_holes(markers, sandwich_config(tmp_path))


def test_a_pogo_marker_without_a_pad_is_an_error(tmp_path) -> None:
    markers = [("TestFixture_P75", (10.0, 10.0)), ("TestFixture_P75", (50.0, 50.0)), ("TestFixture_NoPin", (60.0, 60.0))]

    with pytest.raises(gki.FixtureConfigError, match=r"TestFixture_P75 at \(50.0, 50.0\)"):
        gki.pad_drills([pin(1, (10.0, 10.0))], markers, sandwich_config(tmp_path), 1.0, 2.0)


def test_pad_drills_come_from_the_pogo_marker_or_the_auto_annotation_type(tmp_path) -> None:
    config = sandwich_config(
        tmp_path,
        project='[project]\nname = "DUT"\ntest_point_auto_annotation_type = "TestFixture_P75"\n'
        'tht_pad_auto_annotation_type = "TestFixture_P100"\n\n',
    )
    pins = [pin(1, (10.0, 10.0), "SMD"), pin(2, (20.0, 10.0)), pin(3, (30.0, 10.0)), pin(4, (40.0, 10.0), "SMD")]
    markers = [("TestFixture_P100", (10.5, 10.5)), ("TestFixture_P75", (30.0, 10.9))]

    drills = gki.pad_drills(pins, markers, config, pad_drill=1.0, pad_size=2.0)

    # 1 and 3 by their markers; 2 by the THT auto type and 4 by the test point
    # auto type; a counterbore gives its through hole.
    assert drills == {1: 1.7, 2: 1.7, 3: 1.4, 4: 1.4}


def test_a_nopin_marker_without_a_pad_is_not_an_orphan(tmp_path) -> None:
    markers = [("TestFixture_P75", (10.0, 10.0)), ("TestFixture_NoPin", (60.0, 60.0))]

    assert gki.pad_drills([pin(1, (10.0, 10.0))], markers, sandwich_config(tmp_path), 1.0, 2.0) == {1: 1.4}


def test_without_a_config_every_pad_gets_the_pad_drill() -> None:
    pins = [pin(1, (0.0, 0.0), "SMD"), pin(2, (5.0, 0.0))]

    assert gki.pad_drills(pins, HALMET_MARKERS, None, 1.2, 2.0) == {1: 1.2, 2: 1.2}


@pytest.mark.parametrize(
    ("project", "pad_size", "message"),
    [
        ('[project]\nname = "DUT"\n\n', 2.0, "pin 1 .*no \\[project\\] tht_pad_auto_annotation_type"),
        ('[project]\nname = "DUT"\ntht_pad_auto_annotation_type = "TestFixture_NoPin"\n\n', 2.0, "TestFixture_NoPin has no plate A hole"),
        ('[project]\nname = "DUT"\ntht_pad_auto_annotation_type = "TestFixture_P99"\n\n', 2.0, "no \\[annotations\\] entry 'TestFixture_P99'"),
        ('[project]\nname = "DUT"\ntht_pad_auto_annotation_type = "TestFixture_P75"\n\n', 1.4, "1.4 mm is not smaller than the 1.4 mm pad"),
    ],
    ids=["no auto type", "auto type without plate A hole", "unknown auto type", "drill fills the pad"],
)
def test_pad_drill_errors_name_the_pin(tmp_path, project, pad_size, message) -> None:
    config = sandwich_config(tmp_path, project=project)

    with pytest.raises(gki.FixtureConfigError, match=message):
        gki.pad_drills([pin(1, (0.0, 0.0))], (), config, 1.0, pad_size)


@pytest.mark.parametrize(
    ("annotations", "message"),
    [
        (None, "No such file"),
        ('[annotations]\n"X" = [{ type = "None" }]\n', "annotations"),
        ('[annotations]\n"X" = [{ type = "SimpleHole" }, { type = "None" }, { type = "None" }]\n', "diameter_mm"),
        ('[annotations]\n"X" = [{ type = "SimpleHoles", diameter_mm = 2.7 }, { type = "None" }, { type = "None" }]\n', "X: unknown hole type 'SimpleHoles'"),
        ('[annotations]\n"X" = [{ type = "SimpleHole", diameter_mm = 0 }, { type = "None" }, { type = "None" }]\n', "X: hole diameter must be positive"),
        ('[annotations]\n"X" = [{ diameter_mm = 2.7 }, { type = "None" }, { type = "None" }]\n', "X: hole entry without a type"),
        ('[annotations\n', "fixture.toml"),
        ('[annotations]\n"X" = 5\n', "fixture.toml"),
    ],
    ids=[
        "missing file",
        "two plates short",
        "hole without diameter",
        "misspelled type",
        "zero diameter",
        "entry without type",
        "invalid toml",
        "entry not a list of tables",
    ],
)
def test_unreadable_configs_name_the_file(tmp_path, annotations, message) -> None:
    path = tmp_path / "fixture.toml"
    if annotations is not None:
        path.write_text(sandwich_config_text(annotations))

    with pytest.raises(ConfigError, match=message) as error:
        load_config(str(path))
    assert str(path) in str(error.value)


def test_a_config_without_the_plate_tables_is_an_error(tmp_path) -> None:
    path = tmp_path / "fixture.toml"
    path.write_text('[project]\nname = "DUT"\n' + SANDWICH_ANNOTATIONS)

    with pytest.raises(ConfigError, match="plate"):
        load_config(str(path))


def test_marker_holes_and_drills_are_written_relative_to_the_grid_origin(fake_board, tmp_path) -> None:
    fake_board([("TP1", "SIG_A"), ("TP2", "SIG_B")], grid_origin=(134.0, 86.0))
    pins, _, _ = gki.extract_pcb_pins(None, BUILTIN_PIN_RULES)
    path = tmp_path / "dut.kicad_mod"
    holes = [
        gki.MarkerHole("TestFixture_AlignmentPin_5.0mm", (111.0, 63.0), 2.7),
        gki.MarkerHole("TestFixture_PlateAlignmentPin_5.0mm", (156.0, 109.0), 3.2),
    ]

    gki.write_kicad_footprint(pins, "DUT", path, None, holes=holes, drills={1: 1.4, 2: 1.7})

    footprint = parse_sexpr(path.read_text())
    npth = unnumbered_pads(footprint)
    assert [pad[2:4] for pad in npth] == [["np_thru_hole", "circle"]] * 2
    assert [point(pad, "at") for pad in npth] == [(-23.0, -23.0), (22.0, 23.0)]
    assert [child(pad, "drill") for pad in npth] == [["drill", "2.7"], ["drill", "3.2"]]
    assert [child(pad, "size") for pad in npth] == [["size", "2.7", "2.7"], ["size", "3.2", "3.2"]]
    assert {tuple(child(pad, "layers")) for pad in npth} == {("layers", "*.Cu", "*.Mask")}
    numbered = [pad for pad in children(footprint, "pad") if pad[1]]
    assert [child(pad, "drill") for pad in numbered] == [["drill", "1.4"], ["drill", "1.7"]]


def main_footprint(tmp_path: Path) -> tuple[list[SExpr], list[SExpr]]:
    """The numbered and the unnumbered pads of the footprint main() wrote."""
    pads = children(parse_sexpr((tmp_path / "dut.kicad_mod").read_text()), "pad")
    return [pad for pad in pads if pad[1]], [pad for pad in pads if not pad[1]]


def test_main_without_a_config_uses_pad_drill_and_drills_alignment_pin_markers(
    run_main, fake_board, tmp_path
) -> None:
    fake_board(MAIN_PADS, markers=HALMET_MARKERS)

    assert run_main(str(tmp_path / "dut"), "--pad-drill", "1.2") == 0

    numbered, npth = main_footprint(tmp_path)
    assert {tuple(child(pad, "drill")) for pad in numbered} == {("drill", "1.2")}
    assert [point(pad, "at") for pad in npth] == [
        (111.0, 63.0),
        (156.0, 63.0),
        (111.0, 109.0),
        (156.0, 109.0),
    ]
    assert {tuple(child(pad, "drill")) for pad in npth} == {("drill", "2.7")}


def test_main_with_a_config_drills_pads_from_it_and_keeps_pogo_marker_pads(
    run_main, fake_board, tmp_path
) -> None:
    # make_pad puts pad i at (i, 2i); a P100 marker sits on the third pad.
    fake_board(MAIN_PADS, markers=[*HALMET_MARKERS[:2], ("TestFixture_P100", (2.2, 4.0))])
    config = write_sandwich_config(tmp_path)

    args = (str(tmp_path / "dut"), "--fixture-config", str(config), "--pad-drill", "1.0", "--pad-size", "2.0")
    assert run_main(*args) == 0

    numbered, npth = main_footprint(tmp_path)
    assert len(numbered) == len(MAIN_PADS)
    drills = {point(pad, "at"): child(pad, "drill")[1] for pad in numbered}
    assert drills[(2.0, 4.0)] == "1.7"
    assert {d for at, d in drills.items() if at != (2.0, 4.0)} == {"1.4"}
    assert [child(pad, "drill") for pad in npth] == [["drill", "2.7"]] * 2


def test_main_stops_before_writing_on_a_config_error(run_main, fake_board, tmp_path, capsys) -> None:
    fake_board(MAIN_PADS, markers=[("TestFixture_P50", (1.0, 1.0))])
    config = write_sandwich_config(tmp_path)

    assert run_main(str(tmp_path / "dut"), "--fixture-config", str(config)) == 1

    assert "TestFixture_P50" in capsys.readouterr().out
    assert not (tmp_path / "dut.csv").exists()
    assert not (tmp_path / "dut.kicad_mod").exists()


def test_example_config_loads_through_the_shared_annotation_parser() -> None:
    config = parse_config(str(REPO / "example_config.toml"))

    assert config.annotations["TestFixture_NoPin"] == Annotation(None, None, None)
    assert config.annotations["TestFixture_P75"].A.diameter_mm == 1.4


def test_config_with_the_retired_tester_board_table_still_loads(tmp_path) -> None:
    text = (REPO / "example_config.toml").read_text()
    path = tmp_path / "config.toml"
    path.write_text(text.replace("[annotations]\n", "[tester_board]\noffset_mm = 31.0\n\n[annotations]\n", 1))

    assert parse_config(str(path)) == parse_config(str(REPO / "example_config.toml"))


def test_full_config_rejects_a_misspelled_hole_type(tmp_path) -> None:
    text = (REPO / "example_config.toml").read_text()
    misspelled = text.replace('"TestFixture_NoPin" = [\n    { type = "None" }', '"TestFixture_NoPin" = [\n    { type = "SimpleHoles" }', 1)
    assert misspelled != text
    path = tmp_path / "config.toml"
    path.write_text(misspelled)

    with pytest.raises(ValidationError, match="TestFixture_NoPin: unknown hole type 'SimpleHoles'"):
        parse_config(str(path))
