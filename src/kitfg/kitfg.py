import re
from collections import Counter, defaultdict, namedtuple
from collections.abc import Sequence
from dataclasses import dataclass

import breakneck.conversions as bnc
import build123d as bd
import kipy
import kipy.board
import kipy.board_types as kbt
import shapely
import shapely.geometry as sg
from kipy.geometry import Box2, Vector2
from kipy.proto.board.board_commands_pb2 import BoardOriginType
from kipy.proto.board.board_types_pb2 import BoardLayer as BL
from kipy.proto.board.board_types_pb2 import PadType

import kitfg.config as kfc
from kitfg.pin_rules import NO_NET, ExclusionArea

# kipy's 2 s default is too short for KiCad to list a large board's footprints.
KICAD_TIMEOUT_MS = 30_000

# Pin data structure for symbol generation
PinInfo = namedtuple(
    "PinInfo",
    ["pad_name", "net_name", "clean_net_name", "position_mm", "pad_type", "sheet_path"],
)


PAD_ANNOTATION = re.compile(r"TestFixture_(P\d+|NoPin)$")
"""Markers that annotate the pad under them; other TestFixture_ markers place
fixture features (alignment pins, pressure pins, pillars) and leave pads alone."""


NO_PIN = "TestFixture_NoPin"
PAD_MARKER_RADIUS_MM = 1.0
"""A pad-annotating marker within this distance annotates the pad."""


def annotates_pad(footprint: kbt.FootprintInstance) -> bool:
    return PAD_ANNOTATION.match(footprint.definition.id.name) is not None


def get_annotation_footprints(board: kipy.board.Board) -> list[kbt.FootprintInstance]:
    footprints = board.get_footprints()
    annotations = [
        fp for fp in footprints if fp.definition.id.name.startswith("TestFixture_")
    ]
    return annotations


def get_marker_positions_mm(board: kipy.board.Board) -> list[tuple[str, tuple[float, float]]]:
    """Each TestFixture_ marker's footprint name and board position in mm."""
    return [
        (fp.definition.id.name, (fp.position.x / 1e6, fp.position.y / 1e6))
        for fp in get_annotation_footprints(board)
    ]


def get_test_point_smd_pads(board: kipy.board.Board) -> list[kbt.Pad]:
    """
    Get all test point SMD pads located on the bottom side of the board.
    """

    # First get all footprints with the name starting with "TestPoint_" which
    # are located on the bottom side of the board.
    test_point_footprints = [
        fp
        for fp in board.get_footprints()
        if fp.definition.id.name.startswith("TestPoint_") and fp.layer == BL.BL_B_Cu
    ]

    # Then get all SMD pads from these footprints.
    pads = [
        pad
        for fp in test_point_footprints
        for pad in fp.definition.pads
        if pad.pad_type == PadType.PT_SMD
    ]

    return pads


def get_tht_pads(board: kipy.board.Board) -> list[kbt.Pad]:
    """
    Get all PTH THT pads.
    """

    # Disregard mounting hole pads

    footprints = [
        fp
        for fp in board.get_footprints()
        if not fp.definition.id.name.startswith("MountingHole_")
    ]

    pads: list[kbt.Pad] = []

    for fp in footprints:
        try:
            for pad in fp.definition.pads:
                if pad.pad_type == PadType.PT_PTH:
                    pads.append(pad)
        except ValueError:
            # kicad-python throws a ValueError if the footprint has no pads
            pass

    return pads


def get_unannotated(
    pads: list[kbt.Pad],
    annotation_footprints: list[kbt.FootprintInstance],
    radius_mm=PAD_MARKER_RADIUS_MM,
) -> list[kbt.Pad]:
    """
    Get all pads that don't have a pad-annotating marker within
    a radius of radius mm.
    """
    unannotated_pads: list[kbt.Pad] = []
    annotation_footprints = [fp for fp in annotation_footprints if annotates_pad(fp)]

    for pad in pads:
        pad_pos_nm = pad.position
        for annotation in annotation_footprints:
            annotation_pos_nm = annotation.position
            distance = (annotation_pos_nm - pad_pos_nm).length()
            if distance < radius_mm * 1e6:
                break
        else:
            unannotated_pads.append(pad)

    return unannotated_pads


def extract_pad_info(
    pad: kbt.Pad, footprint: kbt.FootprintInstance | None = None
) -> PinInfo:
    """
    Extract detailed information from a pad object.

    Args:
        pad: A kipy.board_types.Pad object
        footprint: The parent FootprintInstance (optional, for sheet path info)

    Returns:
        PinInfo: Named tuple with pad name, net name, clean net name, position, type, and sheet path
    """
    # Get pad name/number from footprint
    pad_name = pad.number if hasattr(pad, "number") and pad.number else ""

    # Get net name with safe checking
    net_name = NO_NET
    if hasattr(pad, "net") and pad.net:
        if hasattr(pad.net, "name") and pad.net.name:
            net_name = pad.net.name

    # Clean up net name for better readability - remove path prefixes
    clean_net_name = net_name
    if net_name != NO_NET and "/" in net_name:
        clean_net_name = net_name.split("/")[-1]  # Take last part after final slash

    # Determine pad type
    pad_type = (
        "SMD" if hasattr(pad, "pad_type") and pad.pad_type == PadType.PT_SMD else "THT"
    )

    # Get position (convert from nm to mm)
    pos = pad.position
    position_mm = (pos.x / 1e6, pos.y / 1e6)

    # Get sheet path if footprint is provided
    sheet_path = ""
    if footprint and hasattr(footprint, "sheet_path"):
        sheet_path = footprint.sheet_path or ""

    return PinInfo(
        pad_name=pad_name,
        net_name=net_name,
        clean_net_name=clean_net_name,
        position_mm=position_mm,
        pad_type=pad_type,
        sheet_path=sheet_path,
    )


def get_all_testable_pads(board: kipy.board.Board) -> list[kbt.Pad]:
    """
    Get all pads that could be used for testing (test points + unannotated THT pads).
    This combines the logic used by both kitfg and symbol generation.

    Args:
        board: The KiCad board object

    Returns:
        list[kbt.Pad]: All testable pads (unannotated test points and THT pads)
    """
    # Get annotation footprints to filter out already annotated pads
    annotation_footprints = get_annotation_footprints(board)

    # Get test point SMD pads (bottom side)
    test_point_pads = get_test_point_smd_pads(board)
    unannotated_test_pads = get_unannotated(test_point_pads, annotation_footprints)

    # Get THT pads
    tht_pads = get_tht_pads(board)
    unannotated_tht_pads = get_unannotated(tht_pads, annotation_footprints)

    # Combine all pads
    return unannotated_test_pads + unannotated_tht_pads


@dataclass(frozen=True)
class PadSelection:
    """Criteria restricting which pads count as testable.

    side: keep only PTH pads of footprints on this copper layer; None keeps both.
    test_points: include SMD pads of B.Cu TestPoint_ footprints.
    min_drill_mm: drop PTH pads whose smaller drill dimension is below this.
    """

    side: BL.ValueType | None = None
    test_points: bool = True
    min_drill_mm: float = 0.0


def is_selected_pad(
    pad: kbt.Pad, footprint: kbt.FootprintInstance, selection: PadSelection
) -> bool:
    """Decide whether a pad of a non-annotation footprint is testable."""
    if pad.pad_type == PadType.PT_SMD:
        return (
            selection.test_points
            and footprint.definition.id.name.startswith("TestPoint_")
            and footprint.layer == BL.BL_B_Cu
        )

    if pad.pad_type != PadType.PT_PTH:
        return False

    if selection.side is not None and footprint.layer != selection.side:
        return False

    drill = pad.padstack.drill.diameter
    return min(drill.x, drill.y) >= selection.min_drill_mm * 1e6


def get_all_testable_pads_with_footprints(
    board: kipy.board.Board,
    selection: PadSelection = PadSelection(),
) -> list[tuple[kbt.Pad, kbt.FootprintInstance]]:
    """
    Get all pads that could be used for testing along with their parent footprints.
    This enables access to schematic sheet information via footprint.sheet_path.

    Args:
        board: The KiCad board object
        selection: Criteria restricting which pads are included

    Returns:
        list[tuple[kbt.Pad, kbt.FootprintInstance]]: Tuples of (pad, footprint) for all testable pads
    """
    pad_footprint_pairs = []

    # A NoPin marker leaves its pad out; a pogo marker only sizes its pad.
    annotation_footprints = [
        fp for fp in get_annotation_footprints(board) if fp.definition.id.name == NO_PIN
    ]

    # Get all footprints
    all_footprints = board.get_footprints()

    for footprint in all_footprints:
        # Skip TestFixture_ footprints (they're annotations)
        if footprint.definition.id.name.startswith("TestFixture_"):
            continue

        # Skip mounting holes
        if footprint.definition.id.name.startswith("MountingHole_"):
            continue

        # Process pads in this footprint
        try:
            for pad in footprint.definition.pads:
                if is_selected_pad(pad, footprint, selection):
                    # Left out: a NoPin marker within 1 mm.
                    pad_pos_nm = pad.position
                    is_unannotated = True
                    for annotation in annotation_footprints:
                        annotation_pos_nm = annotation.position
                        distance = (annotation_pos_nm - pad_pos_nm).length()
                        if distance < PAD_MARKER_RADIUS_MM * 1e6:
                            is_unannotated = False
                            break

                    if is_unannotated:
                        pad_footprint_pairs.append((pad, footprint))

        except ValueError:
            # kicad-python throws a ValueError if the footprint has no pads
            pass

    return pad_footprint_pairs


def get_edge(board: kipy.board.Board) -> sg.LinearRing:
    edge_shapes = [
        shape for shape in board.get_shapes() if shape.layer == BL.BL_Edge_Cuts
    ]
    edges = bnc.as_polygons(edge_shapes, 1000)

    assert len(edges) == 1
    outline = sg.LinearRing(edges[0].exterior.coords)

    # Transform outline from nm to mm
    outline_mm = shapely.affinity.scale(
        outline, xfact=1.0e-6, yfact=1.0e-6, origin=(0, 0)
    )

    outline_mm = shapely.simplify(outline_mm, 0.01)

    return outline_mm


def get_grid_origin_mm(board: kipy.board.Board) -> tuple[float, float]:
    origin = board.get_origin(BoardOriginType.BOT_GRID)
    return (origin.x / 1e6, origin.y / 1e6)


SILKSCREEN_LAYERS = (BL.BL_F_SilkS, BL.BL_B_SilkS)

REFERENCE_VARIABLE = "${REFERENCE}"
"""Footprint text showing its own footprint's reference."""

SilkscreenItem = kbt.BoardShape | kbt.BoardText


def get_silkscreen_items(board: kipy.board.Board) -> list[SilkscreenItem]:
    """Collect the F.SilkS and B.SilkS shapes and visible text of the board.

    Board items and footprint items both come in board coordinates. Text
    variables are resolved: ${REFERENCE} to the owning footprint's reference,
    the rest by the board.
    """
    shapes: list[SilkscreenItem] = [
        shape for shape in board.get_shapes() if shape.layer in SILKSCREEN_LAYERS
    ]
    texts: list[kbt.BoardText] = []
    text_boxes = 0
    for item in board.get_text():
        if item.layer not in SILKSCREEN_LAYERS:
            continue
        if isinstance(item, kbt.BoardText):
            texts.append(item)
        else:
            text_boxes += 1

    for footprint in board.get_footprints():
        shapes.extend(
            shape
            for shape in footprint.definition.shapes
            if shape.layer in SILKSCREEN_LAYERS
        )
        reference = footprint.reference_field.text.value
        for item in footprint.texts_and_fields:
            if isinstance(item, kbt.Field):
                if not item.visible:
                    continue
                item = item.text
            if item.layer not in SILKSCREEN_LAYERS:
                continue
            if isinstance(item, kbt.BoardTextBox):
                text_boxes += 1
                continue
            item.value = item.value.replace(REFERENCE_VARIABLE, reference)
            texts.append(item)

    if text_boxes:
        print(f"  Silkscreen: {text_boxes} text boxes not copied")

    with_variables = [item for item in texts if "${" in item.value]
    if with_variables:
        expanded = board.expand_text_variables([item.value for item in with_variables])
        for item, value in zip(with_variables, expanded, strict=True):
            item.value = value
    return shapes + texts


def boxes_overlap(
    box: tuple[float, float, float, float], area: ExclusionArea
) -> bool:
    """Whether box (x0, y0, x1, y1) touches the area; all in grid-origin mm."""
    x0, y0, x1, y1 = box
    (cx, cy), (width, height) = area.position, area.size
    return (
        x0 <= cx + width / 2
        and x1 >= cx - width / 2
        and y0 <= cy + height / 2
        and y1 >= cy - height / 2
    )


def get_bounding_boxes(
    board: kipy.board.Board, items: Sequence[SilkscreenItem]
) -> list[Box2 | None]:
    boxes = board.get_item_bounding_box(items)
    if len(boxes) == len(items):
        return list(boxes)
    # kipy drops the items KiCad gives no box, so the list no longer lines up.
    return [board.get_item_bounding_box(item) for item in items]


OUTLINE_SNAP_MM = 0.001
"""Grid the board outline is snapped to; arc endpoints carry float noise."""


def board_outline_polygon(outline: sg.LinearRing) -> sg.Polygon | None:
    """The board area in board mm (y down) from kf.get_edge's Y-negated ring.

    None when the ring gives no valid area.
    """
    try:
        polygon = shapely.set_precision(
            sg.Polygon([(x, -y) for x, y in outline.coords]), OUTLINE_SNAP_MM
        )
    except shapely.errors.GEOSException:
        # GEOS cannot snap some invalid rings, a self-crossing one among them.
        return None
    if not isinstance(polygon, sg.Polygon) or polygon.is_empty or not polygon.is_valid:
        return None
    return polygon


@dataclass(frozen=True)
class SilkscreenSelection:
    """The silkscreen items to copy, and how many each filter dropped per layer."""

    items: list[SilkscreenItem]
    off_board: Counter[BL.ValueType]
    excluded: Counter[BL.ValueType]


def select_silkscreen_items(
    board: kipy.board.Board,
    items: Sequence[SilkscreenItem],
    outline: sg.Polygon | None,
    exclusions: Sequence[ExclusionArea],
    origin_mm: tuple[float, float],
) -> SilkscreenSelection:
    """Drop items off the board, then items touching an exclusion area.

    Both tests use KiCad's bounding box. An item is off the board when its
    box does not touch the outline, so items straddling the edge stay.
    Without an outline nothing is off the board. Items KiCad gives no box
    are kept.
    """
    selection = SilkscreenSelection([], Counter(), Counter())
    if not items or (outline is None and not exclusions):
        selection.items.extend(items)
        return selection

    origin_x, origin_y = origin_mm
    for item, box in zip(items, get_bounding_boxes(board, items), strict=True):
        if box is not None:
            x0, y0 = box.pos.x / 1e6, box.pos.y / 1e6
            x1, y1 = x0 + box.size.x / 1e6, y0 + box.size.y / 1e6
            if outline is not None and not outline.intersects(sg.box(x0, y0, x1, y1)):
                selection.off_board[item.layer] += 1
                continue
            corners = (x0 - origin_x, y0 - origin_y, x1 - origin_x, y1 - origin_y)
            if any(boxes_overlap(corners, area) for area in exclusions):
                selection.excluded[item.layer] += 1
                continue
        selection.items.append(item)
    return selection


def get_annotation_positions(
    annotation_footprints: list[kbt.FootprintInstance],
) -> defaultdict[str, list[Vector2]]:
    """
    Return the positions of the annotation footprints, grouped by annotation type.
    """
    annotation_positions: defaultdict[str, list[Vector2]] = defaultdict(list)

    for annotation in annotation_footprints:
        annotation_type = annotation.definition.id.name
        annotation_positions[annotation_type].append(annotation.position)

    return annotation_positions


def render_plates(
    config: kfc.Config,
    annotation_positions: defaultdict[str, list[Vector2]],
    outline: sg.LinearRing,
) -> list[bd.Compound]:
    plates: list[bd.Compound] = []
    top_planes: list[bd.Plane] = []
    num_plates = 3

    plate_size = config.plate.size
    plate_thicknesses = config.plate.thicknesses_mm
    plate_alignment_pins = config.plate_alignment_pins
    annotations = config.annotations

    centroid = outline.centroid

    for i in range(num_plates):
        plate = bd.Part() + bd.Box(plate_size.w, plate_size.h, plate_thicknesses[i])
        top_plane = bd.Plane(plate.faces().sort_by(bd.Axis.Z)[-1])

        # Fillet corners
        pve = plate.edges().filter_by(bd.Axis.Z).sort_by(bd.Axis.Z)[0:4]
        plate = plate.fillet(3.0, pve)

        plates.append(plate)
        top_planes.append(top_plane)

    # Add alignment pins to the plates

    alignment_pin_locations = bd.Locations(
        bd.Rectangle(
            plate_size.w - 2 * plate_alignment_pins.alignment_pin_corner_offset.x,
            plate_size.h - 2 * plate_alignment_pins.alignment_pin_corner_offset.y,
        ).vertices()
    )

    plate_alignment_pin_annotation = annotations[
        plate_alignment_pins.plate_alignment_pin_type
    ]
    for i, plate in enumerate(plates):
        plates[i] = apply_operation(
            plate,
            top_planes[i].location * alignment_pin_locations,
            plate_alignment_pin_annotation[i],
            plate_thicknesses[i],
        )

    # Add alignment pressure pins
    pressure_pin_locations = bd.Locations(
        bd.Rectangle(
            plate_size.w - 2 * plate_alignment_pins.pressure_pin_corner_offset.x,
            plate_size.h - 2 * plate_alignment_pins.pressure_pin_corner_offset.y,
        ).vertices()
    )

    pressure_pin_annotation = annotations[plate_alignment_pins.pressure_pin_type]
    for i, plate in enumerate(plates):
        plates[i] = apply_operation(
            plate,
            top_planes[i].location * pressure_pin_locations,
            pressure_pin_annotation[i],
            plate_thicknesses[i],
        )

    # Add tester board mounting holes
    tester_board = config.tester_board
    mount_pillar_type = tester_board.mount_pillar_type
    mount_pillar_annotation = annotations[mount_pillar_type]
    mount_pillar_locations = bd.Locations(
        [(loc.x, loc.y) for loc in tester_board.mount_pillar_locations]
    )
    for i, plate in enumerate(plates):
        plates[i] = apply_operation(
            plate,
            top_planes[i].location * mount_pillar_locations,
            mount_pillar_annotation[i],
            plate_thicknesses[i],
        )

    # Process each footprint type
    for name, positions in annotation_positions.items():
        # Collect all location coordinates for this annotation
        def get_location_mm(pos_vector):
            pos = bnc.as_coords2d(pos_vector)
            # Convert pos from nm to mm
            pos = (pos[0] / 1e6, pos[1] / 1e6)
            pos = (pos[0] - centroid.x, pos[1] - centroid.y)
            return pos

        points = bd.Locations([get_location_mm(pos) for pos in positions])

        operations = annotations[name]
        for i, plate in enumerate(plates):
            plates[i] = apply_operation(
                plate,
                top_planes[i].location * points,
                operations[i],
                plate_thicknesses[i],
            )

    # Emboss board outline to the first two plates

    outline = shapely.affinity.translate(outline, xoff=-centroid.x, yoff=-centroid.y)

    outline_buffer_mm = outline.buffer(0.5)
    exterior = zip(*outline_buffer_mm.exterior.coords.xy)
    interiors = [zip(*interior.coords.xy) for interior in outline_buffer_mm.interiors]

    out_polyline = bd.Polyline(list(exterior))
    in_polylines = [bd.Polyline(list(interior)) for interior in interiors]

    face = bd.make_face(out_polyline)  # type: ignore

    for inp in in_polylines:
        face -= bd.make_face(inp)  # type: ignore

    for i, plate in enumerate(plates[:2]):
        top_plane = top_planes[i]
        face_plane = top_plane * face
        plate -= bd.extrude(face_plane, amount=-0.6)  # type: ignore
        plates[i] = plate

    # Emboss project name to all plates

    for i, plate in enumerate(plates):
        top_plane = top_planes[i]
        sketch = (
            top_plane
            * bd.Location((0, plate_size.h / 2 - 10))
            * bd.Text(
                f"{config.project.name} Plate {'ABC'[i]}",
                font_size=10.0,
            )
        )
        plate -= bd.extrude(sketch, amount=-0.6)  # type: ignore
        plates[i] = plate

    return plates


def apply_operation(plate, locations, operation, plate_thickness):
    if operation is None:
        return plate
    if isinstance(operation, kfc.CounterboreHole):
        plate -= locations * bd.CounterBoreHole(
            radius=operation.diameter_mm / 2,
            counter_bore_radius=operation.counterbore_diameter_mm / 2,
            counter_bore_depth=operation.counterbore_depth_mm,
            depth=plate_thickness,
            mode=bd.Mode.SUBTRACT,
        )
    elif isinstance(operation, kfc.SimpleHole):
        plate -= locations * bd.Hole(
            radius=operation.diameter_mm / 2, depth=plate_thickness
        )

    return plate


def render_tester_board_mounts(config: kfc.Config) -> bd.Compound:
    """
    Render the tester board mounts.

    The tester board mounts are cylinders with dimensions specified in the config.
    """

    part = bd.Part()
    part += bd.Cylinder(
        radius=config.tester_board.pillar_diameter_mm / 2,
        height=config.tester_board.offset_mm,
    )
    part -= bd.Cylinder(
        radius=config.tester_board.pillar_screw_hole_diameter_mm / 2,
        height=config.tester_board.offset_mm,
    )

    return part


def render_pressure_pin(
    length_mm: float,
    hole_diam_mm,
    hole_height_mm=10.0,
    base_width_mm=6.0,
    tip_width_mm=3.0,
    chamfer_mm=1.0,
) -> bd.Compound:
    """
    Render a pressure pin with a length of length_mm.
    """

    plane = bd.Plane.XY

    faces = bd.Sketch() + [
        plane * bd.Rectangle(base_width_mm, base_width_mm),
        plane.offset(length_mm) * bd.Rectangle(tip_width_mm, tip_width_mm),
    ]  # type: ignore

    part = bd.Part()
    part += bd.loft(faces)

    part -= bd.Cylinder(
        radius=hole_diam_mm / 2,
        height=hole_height_mm,
    )

    # Chamfer non-parallel edges
    edges = part.edges()
    edges = edges - edges.filter_by(bd.Plane.XY)

    part = bd.chamfer(edges, chamfer_mm)
    return part
