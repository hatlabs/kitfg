import dataclasses
import re
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import shapely.geometry as sg

import kitfg.generate_kipart_input as gki
import kitfg.kitfg as kf
from kitfg.pin_rules import (
    BUILTIN_PIN_RULES,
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


@pytest.fixture
def fake_board(monkeypatch: pytest.MonkeyPatch):
    """Patch the kitfg board accessors to serve the given (reference, net) pads."""

    def install(pads: list[tuple[str, ...]], footprint=make_footprint) -> None:
        """Each pad is (reference, net, *extra); `footprint(reference, *extra)` makes its footprint."""
        pairs = [
            (make_pad(net, float(i)), footprint(ref, *extra))
            for i, (ref, net, *extra) in enumerate(pads)
        ]
        monkeypatch.setattr(kf, "get_all_testable_pads_with_footprints", lambda board, selection=None: pairs)
        monkeypatch.setattr(kf, "extract_pad_info", lambda pad, footprint: pad)
        monkeypatch.setattr(
            kf, "get_edge", lambda board: sg.LinearRing([(0, 0), (10, 0), (10, 5), (0, 5)])
        )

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
    pattern = r"\(pad (\d+) thru_hole circle \(at (\S+) (\S+)\)"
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
        ("+12V", "2", "top", "passive", ""),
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


@pytest.mark.parametrize("single_unit", [False, True])
@pytest.mark.parametrize("cluster_power", [False, True])
@pytest.mark.parametrize("pin_type", [PinType.POWER_OUT, PinType.OUTPUT])
def test_only_the_first_pin_of_a_net_keeps_a_driving_type(
    fake_board, tmp_path, pin_type: PinType, cluster_power: bool, single_unit: bool
) -> None:
    rules = PinRules(
        (
            PinRule(r"^\+12V$", pin_type, PowerRole.RAIL),
            PinRule(r"^OUT$", pin_type),
        )
    )

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("J3", "+12V"), ("J5", "+12V"), ("J4", "+12V"), ("U1", "OUT"), ("U2", "OUT")],
        rules,
        cluster_power=cluster_power,
        single_unit=single_unit,
    )

    assert [(row[2], row[4]) for row in rows] == [
        ("1", str(pin_type)),
        ("2", "passive"),
        ("3", "passive"),
        ("4", str(pin_type)),
        ("5", "passive"),
    ]


def test_each_net_keeps_its_own_driving_pin(fake_board, tmp_path) -> None:
    rules = PinRules((PinRule(r"^\+", PinType.POWER_OUT, PowerRole.RAIL),))

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("J3", "+12V"), ("J4", "+5V"), ("J5", "+12V"), ("J6", "+5V")],
        rules,
    )

    assert [(row[1], row[4]) for row in rows] == [
        ("J3:+12V", "power_out"),
        ("J5:+12V", "passive"),
        ("J4:+5V", "power_out"),
        ("J6:+5V", "passive"),
    ]


def test_repeated_input_pins_keep_their_type(fake_board, tmp_path) -> None:
    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("J3", "+5V"), ("J4", "+5V")],
        BUILTIN_PIN_RULES,
    )

    assert [row[4] for row in rows] == ["power_in", "power_in"]


@pytest.mark.parametrize("pin_type", [PinType.BIDIRECTIONAL, PinType.PASSIVE])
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
        ("+12V", "passive", ""),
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


def test_a_driving_net_in_several_units_keeps_its_type_in_the_first_unit_only(
    sheet_board, tmp_path
) -> None:
    board = sheet_board(POWER_SHEET_PADS)
    rules = dataclasses.replace(
        CTRL_ADC_RULES,
        rules=(
            PinRule(r"^\+5V$", PinType.POWER_OUT, PowerRole.RAIL),
            *CTRL_ADC_RULES.rules,
        ),
    )

    rows = unit_csv_rows(board, tmp_path, rules)

    # CTRL's table comes first, so its pin drives the net though ADC's has the lower number.
    assert [(row[0], row[1], row[2], row[4]) for row in rows if "+5V" in row[1]] == [
        ("CTRL", "J1:+5V", "2", "power_out"),
        ("ADC", "H1:+5V", "1", "passive"),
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
