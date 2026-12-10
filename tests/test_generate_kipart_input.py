import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import shapely.geometry as sg

import kitfg.generate_kipart_input as gki
import kitfg.kitfg as kf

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
    ("net_name", "pin_type", "side"),
    [
        ("/USB_D+", "bidirectional", "left"),
        ("USB_D-", "bidirectional", "left"),
        ("/Power/EN", "input", "left"),
        ("/Power/GND", "power_in", "bottom"),
        ("GND", "power_in", "bottom"),
        ("+3V3", "power_in", "top"),
        ("+3.3V", "power_in", "top"),
        ("/Power/+5V_ISO", "power_in", "top"),
        ("/Sensors/SDA", "bidirectional", "left"),
        ("UART_TX", "bidirectional", "left"),
        ("/LED_OUT", "output", "left"),
        ("RESET", "input", "left"),
        ("", "unspecified", "left"),
    ],
)
def test_classifiers_use_net_leaf(net_name: str, pin_type: str, side: str) -> None:
    assert (gki.classify_pin_type(net_name), gki.classify_pin_side(net_name)) == (
        pin_type,
        side,
    )


@pytest.mark.parametrize("net_name", ["FVSS", "ENABLE_GND", "/Power/EN", "/USB_D+"])
def test_non_power_leaf_is_not_power(net_name: str) -> None:
    assert gki.classify_pin_type(net_name) != "power_in"
    assert gki.classify_pin_side(net_name) == "left"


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

    pins, _, _ = gki.extract_pcb_pins(board=None)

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
    pins, _, _ = gki.extract_pcb_pins(board=None)
    csv_path = tmp_path / "dut.csv"

    gki.write_kipart_csv(pins, "DUT", csv_path, cluster_power=True)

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


def test_unclustered_csv_keeps_ref_net_names_and_hides_nothing(
    fake_board, tmp_path
) -> None:
    fake_board(NUMBERING_PADS)
    pins, _, _ = gki.extract_pcb_pins(board=None)
    csv_path = tmp_path / "dut.csv"

    gki.write_kipart_csv(pins, "DUT", csv_path, cluster_power=False)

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
    pins, _, _ = gki.extract_pcb_pins(board=None)
    multi_path = tmp_path / "multi.csv"
    single_path = tmp_path / "single.csv"

    gki.write_kipart_csv(pins, "DUT", multi_path)
    gki.write_kipart_csv(pins, "DUT", single_path, single_unit=True)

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
    pins, _, _ = gki.extract_pcb_pins(board=None)
    csv_path = tmp_path / "dut.csv"
    footprint_path = tmp_path / "dut.kicad_mod"

    gki.write_kipart_csv(pins, "DUT", csv_path, cluster_power=True)
    gki.write_kicad_footprint(pins, "DUT", footprint_path, board=None)

    csv_numbers = [int(row[2]) for row in read_csv_rows(csv_path)]
    pads = read_footprint_pads(footprint_path)
    assert [number for number, _, _ in pads] == csv_numbers
    assert {number: (x, y) for number, x, y in pads} == {
        p.pin_number: p.position for p in pins
    }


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
