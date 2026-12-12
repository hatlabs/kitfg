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
    PinType,
    PowerRole,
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

    def install(pads: list[tuple[str, ...]]) -> None:
        """Each pad is (reference, net) or (reference, net, sheet UUID)."""
        pairs = [
            (make_pad(net, float(i)), make_footprint(ref, *sheet))
            for i, (ref, net, *sheet) in enumerate(pads)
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


def test_power_out_rail_is_not_clustered(fake_board, tmp_path) -> None:
    rules = PinRules((PinRule(r"^RPI_5V$", PinType.POWER_OUT, PowerRole.RAIL),))

    rows = write_csv_rows(
        fake_board,
        tmp_path,
        [("TP1", "SIG"), ("TP3", "RPI_5V"), ("TP2", "RPI_5V")],
        rules,
        cluster_power=True,
    )

    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == [
        ("TP2:RPI_5V", "1", "top", "power_out", ""),
        ("TP3:RPI_5V", "2", "top", "power_out", ""),
        ("TP1:SIG", "3", "left", "passive", ""),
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

    def __init__(self) -> None:
        FakeKiCad.connections.append("KiCad")

    def get_board(self) -> object:
        return object()


@pytest.fixture
def run_main(monkeypatch: pytest.MonkeyPatch):
    """Run gki.main() with the given command-line arguments and a fake KiCad."""
    FakeKiCad.connections = []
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
