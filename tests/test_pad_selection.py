from types import SimpleNamespace

import kipy.board_types as kbt
import pytest
from kipy.geometry import Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer as BL
from kipy.proto.board.board_types_pb2 import PadType

import kitfg.kitfg as kf

NM_PER_MM = 1_000_000


def make_pad(
    number: str,
    pad_type: PadType.ValueType,
    x_mm: float,
    drill_mm: tuple[float, float] = (0.0, 0.0),
) -> kbt.Pad:
    pad = kbt.Pad()
    pad.number = number
    pad.pad_type = pad_type
    pad.position = Vector2.from_xy(int(x_mm * NM_PER_MM), 0)
    pad.padstack.drill.diameter = Vector2.from_xy(
        int(drill_mm[0] * NM_PER_MM), int(drill_mm[1] * NM_PER_MM)
    )
    return pad


def make_footprint(
    name: str,
    layer: BL.ValueType,
    pads: list[kbt.Pad],
    x_mm: float = -100.0,
) -> kbt.FootprintInstance:
    footprint = kbt.FootprintInstance()
    footprint.definition.id.name = name
    footprint.layer = layer
    footprint.position = Vector2.from_xy(int(x_mm * NM_PER_MM), 0)
    for pad in pads:
        footprint.definition.add_item(pad)
    return footprint


def tht(number: str, x_mm: float, drill_mm: float = 1.0) -> kbt.Pad:
    return make_pad(number, PadType.PT_PTH, x_mm, (drill_mm, drill_mm))


def smd(number: str, x_mm: float) -> kbt.Pad:
    return make_pad(number, PadType.PT_SMD, x_mm)


class RaisingDefinition:
    id = SimpleNamespace(name="Logo_Padless")

    @property
    def pads(self) -> list[kbt.Pad]:
        raise ValueError("kipy raises this for some padless footprints")


class PadlessFootprint:
    layer = BL.BL_B_Cu
    definition = RaisingDefinition()


class FakeBoard:
    def __init__(self, footprints: list[object]):
        self._footprints = footprints

    def get_footprints(self) -> list[object]:
        return self._footprints


def selected(board: FakeBoard, **criteria: object) -> set[tuple[str, str]]:
    selection = kf.PadSelection(**criteria)  # type: ignore[arg-type]
    pairs = kf.get_all_testable_pads_with_footprints(board, selection)  # type: ignore[arg-type]
    return {(fp.definition.id.name, pad.number) for pad, fp in pairs}


@pytest.fixture
def mixed_board() -> FakeBoard:
    return FakeBoard(
        [
            make_footprint("Header_Front", BL.BL_F_Cu, [tht("1", 0), tht("2", 10)]),
            make_footprint("Header_Back", BL.BL_B_Cu, [tht("1", 20), tht("2", 30)]),
            make_footprint("TestPoint_Pad_Back", BL.BL_B_Cu, [smd("1", 40)]),
            make_footprint("TestPoint_Pad_Front", BL.BL_F_Cu, [smd("1", 50)]),
            make_footprint("R_0603", BL.BL_B_Cu, [smd("1", 60), smd("2", 62)]),
            make_footprint("MountingHole_3.2mm", BL.BL_F_Cu, [tht("1", 70, 3.2)]),
            make_footprint(
                "TestFixture_NoPin", BL.BL_B_Cu, [], x_mm=30.5
            ),
            PadlessFootprint(),
        ]
    )


def test_defaults_select_tht_pads_and_back_test_points(mixed_board):
    assert selected(mixed_board) == {
        ("Header_Front", "1"),
        ("Header_Front", "2"),
        ("Header_Back", "1"),
        ("TestPoint_Pad_Back", "1"),
    }


def test_back_side_keeps_only_back_tht_pads_and_test_points(mixed_board):
    assert selected(mixed_board, side=BL.BL_B_Cu) == {
        ("Header_Back", "1"),
        ("TestPoint_Pad_Back", "1"),
    }


def test_front_side_keeps_only_front_tht_pads_and_test_points(mixed_board):
    assert selected(mixed_board, side=BL.BL_F_Cu) == {
        ("Header_Front", "1"),
        ("Header_Front", "2"),
        ("TestPoint_Pad_Back", "1"),
    }


def test_test_points_off_drops_smd_pads(mixed_board):
    assert selected(mixed_board, test_points=False) == {
        ("Header_Front", "1"),
        ("Header_Front", "2"),
        ("Header_Back", "1"),
    }


def test_back_side_without_test_points(mixed_board):
    assert selected(mixed_board, side=BL.BL_B_Cu, test_points=False) == {
        ("Header_Back", "1"),
    }


def test_min_drill_compares_smallest_drill_dimension():
    board = FakeBoard(
        [
            make_footprint("ESP32_Module", BL.BL_F_Cu, [tht("41", 0, 0.2)]),
            make_footprint(
                "USB_C",
                BL.BL_F_Cu,
                [
                    tht("A5", 10, 0.45),
                    make_pad("SH", PadType.PT_PTH, 20, (0.7, 1.7)),
                    make_pad("SH2", PadType.PT_PTH, 25, (1.7, 0.4)),
                ],
            ),
            make_footprint("Header", BL.BL_F_Cu, [tht("1", 30, 1.0)]),
            make_footprint("TestPoint_Pad", BL.BL_B_Cu, [smd("1", 40)]),
        ]
    )

    assert selected(board, min_drill_mm=0.5) == {
        ("USB_C", "SH"),
        ("Header", "1"),
        ("TestPoint_Pad", "1"),
    }


def test_drill_equal_to_minimum_is_kept():
    board = FakeBoard([make_footprint("Header", BL.BL_F_Cu, [tht("1", 0, 0.5)])])

    assert selected(board, min_drill_mm=0.5) == {("Header", "1")}


@pytest.mark.parametrize("criteria", [{}, {"min_drill_mm": 0.5}])
def test_non_plated_holes_are_never_selected(criteria):
    board = FakeBoard(
        [
            make_footprint(
                "USB_C",
                BL.BL_F_Cu,
                [make_pad("", PadType.PT_NPTH, 0, (1.0, 1.0)), tht("SH", 10)],
            )
        ]
    )

    assert selected(board, **criteria) == {("USB_C", "SH")}


@pytest.mark.parametrize(
    ("marker", "selected_for_dut", "unannotated_for_plates"),
    [
        ("TestFixture_PressurePin_3.0mm", True, True),
        ("TestFixture_AlignmentPin_5.0mm", True, True),
        ("TestFixture_PlateAlignmentPin_5.0mm", True, True),
        ("TestFixture_TesterBoardMountPillar_10.0mm", True, True),
        ("TestFixture_P75", True, False),
        ("TestFixture_P100", True, False),
        ("TestFixture_NoPin", False, False),
    ],
)
def test_markers_near_a_pad(marker: str, selected_for_dut: bool, unannotated_for_plates: bool):
    """Only NoPin leaves a pad out of the DUT part; pogo markers and NoPin annotate it for the plates."""
    # 0.92 mm apart, as HALMET's GND test point TP6 and its pressure pin marker.
    board = FakeBoard(
        [
            make_footprint("TestPoint_Pad_Back", BL.BL_B_Cu, [smd("1", 0.0)]),
            make_footprint(marker, BL.BL_F_Cu, [], x_mm=0.92),
        ]
    )

    assert (("TestPoint_Pad_Back", "1") in selected(board)) is selected_for_dut
    test_pads = kf.get_test_point_smd_pads(board)  # type: ignore[arg-type]
    unannotated = kf.get_unannotated(test_pads, kf.get_annotation_footprints(board))  # type: ignore[arg-type]
    assert (len(unannotated) == 1) is unannotated_for_plates
