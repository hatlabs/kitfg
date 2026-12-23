import argparse
import ast
import math
import pathlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple

import kipy
import kipy.board_types as kbt
import shapely.geometry as sg
from kipy.board import Board
from kipy.proto.board.board_types_pb2 import BoardLayer as BL

import kitfg.kicad_mod as km
import kitfg.kitfg as kf
from kitfg.config import Config, ConfigError, load_config
from kitfg.pin_rules import (
    BUILTIN_PIN_RULES,
    NO_NET,
    ExclusionArea,
    Frame,
    PinRules,
    PinRulesError,
    UnitMap,
    load_pin_rules,
)
from kitfg.sheet_names import (
    SheetNamesError,
    board_file_path,
    footprint_path_key,
    read_sheet_names,
)

SIDE_LAYERS = {"front": BL.BL_F_Cu, "back": BL.BL_B_Cu}

NO_SHEET = "(no sheet)"
"""Shown for a footprint that is not from the schematic."""

POWER_PINS = "(power pins)"
"""Shown as the sheet of the power unit, which takes power pins from every sheet."""

LABEL_OFFSET_MM = 3.0
"""Distance of the reference and value labels above and below the origin."""
LABEL_SIZE_MM = (1.0, 1.0)
LABEL_THICKNESS_MM = 0.15
FAB_OUTLINE_WIDTH_MM = 0.1
SILK_OUTLINE_WIDTH_MM = 0.15
ALIGNMENT_PIN_PREFIX = "TestFixture_AlignmentPin_"
DEFAULT_ALIGNMENT_HOLE_MM = 2.7
"""Without a fixture config, an alignment pin marker gets an M2.5 clearance
hole, the screw hole of the PCB-based fixture stack."""


class FixtureConfigError(Exception):
    """A board marker or pad that the fixture config gives no usable hole."""


@dataclass(frozen=True)
class MarkerHole:
    marker: str
    position: tuple[float, float]
    """Board position in mm."""
    diameter: float


def plate_a_hole(config: Config, annotation: str, user: str) -> float | None:
    """The plate A (sandwich board) diameter of an annotation; None for no hole."""
    if annotation not in config.annotations:
        raise FixtureConfigError(f"{user}: no [annotations] entry {annotation!r}")
    hole = config.annotations[annotation].A
    return None if hole is None else hole.diameter_mm


def marker_holes(
    markers: Sequence[tuple[str, tuple[float, float]]],
    config: Config | None,
) -> list[MarkerHole]:
    """The unplated hole each TestFixture_ marker puts in the sandwich board.

    The sandwich board is plate A, so a marker's hole is the plate-A entry of
    its annotation; a counterbore gives its through hole, and no hole type
    gives no hole. Pogo and NoPin markers annotate a pad and drill none of
    their own. Without a config, only alignment pin markers get holes.
    """
    if config is None:
        return [
            MarkerHole(name, position, DEFAULT_ALIGNMENT_HOLE_MM)
            for name, position in markers
            if name.startswith(ALIGNMENT_PIN_PREFIX)
        ]
    missing = sorted({name for name, _ in markers if name not in config.annotations})
    if missing:
        raise FixtureConfigError(
            "markers on the board with no [annotations] entry: " + ", ".join(missing)
        )
    holes = []
    for name, position in markers:
        diameter = plate_a_hole(config, name, f"marker at {position}")
        if diameter is not None and not kf.PAD_ANNOTATION.match(name):
            holes.append(MarkerHole(name, position, diameter))
    return holes


def pad_drills(
    pins: Sequence["PinData"],
    markers: Sequence[tuple[str, tuple[float, float]]],
    config: Config | None,
    pad_drill: float,
    pad_size: float,
) -> dict[int, float]:
    """Each pin's pad drill, by pin number.

    With a config, a pad's drill is the plate-A hole of the pogo marker within
    PAD_MARKER_RADIUS_MM of it, or else of the [project] auto-annotation type
    for its pad kind. Without one, every pad gets pad_drill.
    """
    if config is None:
        return {pin.pin_number: pad_drill for pin in pins}
    pogo_markers = [
        (name, pos)
        for name, pos in markers
        if kf.PAD_ANNOTATION.match(name) and name != kf.NO_PIN
    ]
    unmatched = [
        f"{name} at {pos}"
        for name, pos in pogo_markers
        if not any(math.dist(pin.position, pos) < kf.PAD_MARKER_RADIUS_MM for pin in pins)
    ]
    if unmatched:
        # The plates drill a probe hole at every pogo marker; the sandwich must too.
        raise FixtureConfigError(
            "pogo markers with no selected pad within "
            f"{kf.PAD_MARKER_RADIUS_MM:g} mm: " + ", ".join(unmatched)
        )
    auto_types = {
        "SMD": ("test_point_auto_annotation_type", config.project.test_point_auto_annotation_type),
        "THT": ("tht_pad_auto_annotation_type", config.project.tht_pad_auto_annotation_type),
    }
    drills = {}
    for pin in pins:
        user = f"pin {pin.pin_number} ({pin.pin_name})"
        near = [
            name
            for name, pos in pogo_markers
            if math.dist(pin.position, pos) < kf.PAD_MARKER_RADIUS_MM
        ]
        if near:
            annotation = near[0]
        else:
            key, annotation = auto_types[pin.pad_type]
            if annotation is None:
                raise FixtureConfigError(f"{user}: no pogo marker and no [project] {key}")
        drill = plate_a_hole(config, annotation, user)
        if drill is None:
            raise FixtureConfigError(f"{user}: {annotation} has no plate A hole")
        if drill >= pad_size:
            raise FixtureConfigError(
                f"{user}: {annotation} drill {drill:g} mm is not smaller than "
                f"the {pad_size:g} mm pad (--pad-size)"
            )
        drills[pin.pin_number] = drill
    return drills


class UnitAssignmentError(Exception):
    """Pins cannot be given units from the pin rules file's [[unit]] tables."""


# Pin data structure
@dataclass
class PinData:
    pin_number: int
    pad_name: str
    pin_name: str
    net_name: str
    position: Tuple[float, float]
    pad_type: str
    sheet_path: str
    sheet_uuids: str
    footprint_name: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate KiCad symbol CSV and footprint from open PCB"
    )
    parser.add_argument(
        "output_base",
        type=pathlib.Path,
        help="Base path for output files (will generate .csv and .kicad_mod files)",
    )
    parser.add_argument(
        "--symbol-name",
        type=str,
        help="Name for the generated symbol (defaults to PCB project name)",
    )
    parser.add_argument(
        "--print-pins",
        action="store_true",
        help="Print extracted pins to stdout instead of generating files",
    )
    parser.add_argument(
        "--pad-drill",
        type=float,
        default=1.0,
        help="Pad drill diameter in mm (default: 1.0)",
    )
    parser.add_argument(
        "--pad-size",
        type=float,
        default=1.6,
        help="Pad copper diameter in mm (default: 1.6)",
    )
    parser.add_argument(
        "--cluster-power",
        action="store_true",
        help="Name power pins (GND, +nV, etc.) by net and hide all but the first "
        "power_in pin per net. Hidden power_in pins join the global net of the same name, "
        "so use this only for parts whose rails are meant to join the adapter's "
        "same-named nets; leave it off for DUT parts",
    )
    parser.add_argument(
        "--fixture-config",
        metavar="FILE",
        help="kitfg fixture config TOML, the one the plate generator reads. The "
        "sandwich board is plate A: each pad is drilled at the plate-A hole of its "
        "pogo marker or [project] auto-annotation type, replacing --pad-drill, and "
        "each other TestFixture_ marker gets an unplated hole of its plate-A entry. "
        f"Without it, pads get --pad-drill and TestFixture_AlignmentPin_ markers "
        f"{DEFAULT_ALIGNMENT_HOLE_MM} mm holes",
    )
    parser.add_argument(
        "--single-unit",
        action="store_true",
        help="Put every pin on the left side of one unit named after the "
        "symbol instead of one unit per hierarchical sheet; use with "
        "'kipart -s row' for DUT parts",
    )
    parser.add_argument(
        "--side",
        choices=sorted(SIDE_LAYERS),
        help="Include only plated through-hole pads of footprints placed on "
        "this side (default: both sides)",
    )
    parser.add_argument(
        "--no-test-points",
        action="store_true",
        help="Leave out SMD pads of bottom-side TestPoint_ footprints",
    )
    parser.add_argument(
        "--min-drill",
        type=float,
        default=0.0,
        metavar="MM",
        help="Leave out plated through-hole pads with a drill smaller than this, "
        "in mm; oval drills are compared by their smaller dimension (default: 0)",
    )
    parser.add_argument(
        "--pin-rules",
        type=pathlib.Path,
        metavar="FILE",
        help="TOML file of pin classification rules that replaces the built-in "
        "rules; start from a copy of example_pin_rules.toml",
    )
    return parser.parse_args()


def clean_uuid_string(uuid_str: str) -> str:
    """Clean and normalize a UUID string."""
    cleaned = str(uuid_str).replace("value: ", "").strip().strip('"')
    return " ".join(cleaned.split())


def natural_sort_key(pin_name: str) -> Tuple:
    """
    Generate a sort key for natural sorting of pin names.

    Pin names are in format "REF:NET" where REF is like "TP9", "U12", "C100".
    This function extracts the reference prefix (letters) and number,
    sorting the number numerically so TP9 < TP10 < TP96.
    """
    # Split on first colon to separate reference from net name
    if ":" in pin_name:
        ref_part, net_part = pin_name.split(":", 1)
    else:
        ref_part = pin_name
        net_part = ""

    # Extract letter prefix and numeric suffix from reference
    # e.g., "TP96" -> ("TP", 96), "U12" -> ("U", 12), "C100" -> ("C", 100)
    match = re.match(r"([A-Za-z]+)(\d+)(.*)", ref_part)
    if match:
        prefix = match.group(1)
        number = int(match.group(2))
        suffix = match.group(3)  # Any remaining characters after the number
        return (prefix, number, suffix, net_part)
    else:
        # Fallback: sort as plain string if pattern doesn't match
        return (ref_part, 0, "", net_part)


def extract_sheet_path_key(footprint: Any) -> str:
    """Extract sheet path key from a footprint."""
    if not (
        hasattr(footprint, "sheet_path")
        and footprint.sheet_path
        and hasattr(footprint.sheet_path, "path")
        and footprint.sheet_path.path
    ):
        return "root"

    return str([str(kiid) for kiid in footprint.sheet_path.path])


def extract_uuids_from_sheet_key(sheet_key: str) -> List[str]:
    """Extract and clean UUIDs from a sheet key string."""
    if sheet_key == "root":
        return []

    try:
        uuid_list = ast.literal_eval(sheet_key)
        return [clean_uuid_string(uuid_str) for uuid_str in uuid_list]
    except (ValueError, SyntaxError):
        return []


def build_uuid_mappings(
    pad_footprint_pairs: List[Tuple[Any, Any]],
) -> Tuple[Set[str], Dict[str, int], Dict[str, str], Dict[str, str]]:
    """Build UUID mappings from pad/footprint pairs."""
    unique_sheet_paths = set()
    all_uuids = set()

    # Collect unique sheet paths and UUIDs
    for pad, footprint in pad_footprint_pairs:
        sheet_key = extract_sheet_path_key(footprint)
        unique_sheet_paths.add(sheet_key)

        uuids = extract_uuids_from_sheet_key(sheet_key)
        all_uuids.update(uuids)

    # Create global UUID-to-number mapping
    sorted_uuids = sorted(all_uuids)
    uuid_to_number = {uuid: i + 1 for i, uuid in enumerate(sorted_uuids)}

    # Build sheet-to-unit mappings
    sheet_mapping = {}
    sheet_uuid_mapping = {}

    for sheet_key in sorted(unique_sheet_paths):
        if sheet_key == "root":
            unit_name = "Unit-root"
            sheet_uuid_mapping[sheet_key] = "root"
        else:
            uuids = extract_uuids_from_sheet_key(sheet_key)
            if uuids:
                hex_numbers = [
                    f"{uuid_to_number[uuid]:02x}"
                    for uuid in uuids
                    if uuid in uuid_to_number
                ]
                unit_name = (
                    f"Unit-{':'.join(hex_numbers)}" if hex_numbers else "Unit-unknown"
                )
                sheet_uuid_mapping[sheet_key] = " ".join(uuids)
            else:
                unit_name = "Unit-error"
                sheet_uuid_mapping[sheet_key] = sheet_key

        sheet_mapping[sheet_key] = unit_name

    return unique_sheet_paths, uuid_to_number, sheet_mapping, sheet_uuid_mapping


def get_footprint_reference(footprint: kbt.FootprintInstance) -> str:
    """Extract the reference designator from a footprint."""
    return (
        footprint.reference_field.text.value
        if footprint.reference_field and footprint.reference_field.text
        else ""
    )


def get_footprint_name(footprint: kbt.FootprintInstance) -> str:
    """Extract the footprint name from a footprint."""
    return (
        f"{footprint.definition.id.library}:{footprint.definition.id.name}"
        if footprint.definition
        else "Unknown"
    )


def create_pin_name(
    footprint_ref: str, net_name: str, pad_name: str, pin_number: int
) -> str:
    """Create a pin name in REF:NET format with spaces replaced by underscores."""
    if not footprint_ref:
        footprint_ref = f"Unknown_{pin_number}"

    if not net_name or net_name == NO_NET:
        net_name = pad_name or f"Pin_{pin_number}"

    # Replace spaces with underscores to make pin names KiPart-compatible
    pin_name = f"{footprint_ref}:{net_name}"
    return pin_name.replace(" ", "_")


def configured_units(rules: PinRules, single_unit: bool) -> UnitMap | None:
    return None if single_unit else rules.units


def footprint_sheet_name(
    footprint: Any, sheet_names: dict[str, str], board_file: pathlib.Path
) -> str:
    key = footprint_path_key(footprint)
    if not key:
        return ""
    if key not in sheet_names:
        raise UnitAssignmentError(
            f"{board_file}: footprint {get_footprint_reference(footprint)} is not in "
            "the saved board file; save the board in KiCad and run again"
        )
    return sheet_names[key]


def units_without_pins_error(names: list[str]) -> UnitAssignmentError:
    # KiPart numbers units by first appearance, so an empty unit would renumber
    # every later one.
    quoted = ", ".join(f"'{name}'" for name in names)
    return UnitAssignmentError(
        f"these [[unit]] tables in the pin rules get no pins: {quoted}"
    )


def assign_configured_units(
    pins: list[PinData],
    footprints: list[Any],
    board: Board,
    rules: PinRules,
    units: UnitMap,
) -> dict[str, str]:
    """Set each pin's unit from the unit tables; return the sheet name to unit map."""
    board_file = board_file_path(board)
    sheet_names = read_sheet_names(board_file)
    sheet_units: dict[str, str] = {}
    unmatched: dict[str, tuple[str, int]] = {}

    for pin, footprint in zip(pins, footprints, strict=True):
        sheet_name = footprint_sheet_name(footprint, sheet_names, board_file)
        if (
            units.power_unit is not None
            and rules.classify(pin.net_name).power is not None
        ):
            pin.sheet_path = units.power_unit
            continue
        unit = units.unit_for_sheet(sheet_name)
        if unit is None:
            reference, count = unmatched.get(
                sheet_name, (get_footprint_reference(footprint), 0)
            )
            unmatched[sheet_name] = (reference, count + 1)
            continue
        pin.sheet_path = unit
        sheet_units[sheet_name] = unit

    if unmatched:
        lines = ["no [[unit]] table in the pin rules matches the sheet of these pins:"]
        for sheet_name, (reference, count) in sorted(unmatched.items()):
            shown = f"'{sheet_name}'" if sheet_name else NO_SHEET
            noun = "pin" if count == 1 else "pins"
            lines.append(f"  {shown}: {count} {noun}, e.g. {reference}")
        raise UnitAssignmentError("\n".join(lines))

    used = {pin.sheet_path for pin in pins}
    empty = [name for name in units.names if name not in used]
    if empty:
        raise units_without_pins_error(empty)

    order = {name: index for index, name in enumerate(units.names)}
    mapping: dict[str, str] = {}
    if units.power_unit is not None:
        mapping[POWER_PINS] = units.power_unit
    for sheet_name, unit in sorted(
        sheet_units.items(), key=lambda item: (order[item[1]], item[0])
    ):
        mapping[sheet_name or NO_SHEET] = unit
    return mapping


def extract_pcb_pins(
    board: Board,
    rules: PinRules,
    selection: kf.PadSelection = kf.PadSelection(),
    single_unit: bool = False,
) -> Tuple[List[PinData], Dict[str, str], Dict[str, str]]:
    """Extract pin data from the PCB using the common kitfg functions.

    With configured units, the returned sheet mapping is sheet name to unit
    and the UUID mapping is empty.
    """
    print("Extracting pads with footprint information...")
    pad_footprint_pairs = kf.get_all_testable_pads_with_footprints(board, selection)

    if not pad_footprint_pairs:
        print("No testable pads found")
        units = configured_units(rules, single_unit)
        if units is not None:
            raise units_without_pins_error(list(units.names))
        return [], {}, {}

    print(f"Found {len(pad_footprint_pairs)} testable pads")

    # Build UUID mappings
    unique_sheet_paths, uuid_to_number, sheet_mapping, sheet_uuid_mapping = (
        build_uuid_mappings(pad_footprint_pairs)
    )

    # First pass: collect all pin data without final numbering
    # Use a temporary list of tuples (pin_name, pad_name, net_name, position, pad_type, unit_name, sheet_uuids, footprint_name)
    raw_pins = []
    for pad, footprint in pad_footprint_pairs:
        pad_info = kf.extract_pad_info(pad, footprint)
        footprint_name = get_footprint_name(footprint)
        sheet_key = extract_sheet_path_key(footprint)
        unit_name = sheet_mapping.get(sheet_key, "Unit-unknown")

        footprint_ref = get_footprint_reference(footprint)
        # Create pin_name with placeholder for pin_number (not used in name generation anyway)
        pin_name = create_pin_name(
            footprint_ref, pad_info.net_name, pad_info.pad_name, 0
        )

        raw_pins.append({
            "pin_name": pin_name,
            "pad_name": pad_info.pad_name,
            "net_name": pad_info.net_name,
            "position": pad_info.position_mm,
            "pad_type": pad_info.pad_type,
            "unit_name": unit_name,
            "sheet_uuids": sheet_uuid_mapping.get(sheet_key, ""),
            "footprint_name": footprint_name,
            "footprint": footprint,
        })

    # Sort by pin_name for stable, reproducible numbering
    # Use natural sort so TP9 < TP10 < TP96 (numeric ordering for reference numbers)
    # Also sort by power priority: voltage rails first, regular pins middle, GND last
    # Within each power group, sort by net name to keep same nets together
    # Signal pins use an empty group so they sort by pin_name only
    def sort_key(p):
        classification = rules.classify(p["net_name"])
        net_group = p["net_name"] if classification.power else ""
        return (classification.sort_priority, net_group, natural_sort_key(p["pin_name"]))

    raw_pins.sort(key=sort_key)

    # Second pass: create PinData with sequential numbering based on sorted order
    pins = []
    for i, raw in enumerate(raw_pins, 1):
        pin_data = PinData(
            pin_number=i,
            pad_name=raw["pad_name"] or f"Pad_{i}",
            pin_name=raw["pin_name"],
            net_name=raw["net_name"],
            position=raw["position"],
            pad_type=raw["pad_type"],
            sheet_path=raw["unit_name"],
            sheet_uuids=raw["sheet_uuids"],
            footprint_name=raw["footprint_name"],
        )
        pins.append(pin_data)

    units = configured_units(rules, single_unit)
    if units is None:
        print(
            f"Found {len(sheet_mapping)} units (one per schematic footprint, the rest in Unit-root): "
            f"{list(sheet_mapping.values())}"
        )
        return pins, sheet_mapping, sheet_uuid_mapping

    footprints = [raw["footprint"] for raw in raw_pins]
    return pins, assign_configured_units(pins, footprints, board, rules, units), {}


def write_kipart_csv(
    pins: List[PinData],
    symbol_name: str,
    output_path: pathlib.Path,
    rules: PinRules,
    cluster_power: bool = False,
    single_unit: bool = False,
):
    """Write pin data to a KiPart CSV.

    By default each footprint from the schematic becomes a unit named from its
    sheet path's UUIDs, footprints without a symbol share Unit-root, and pins
    are placed by net type, or all on the rules' pin_side when it is set. With
    units configured in the rules, rows are grouped by unit in table order,
    since kipart numbers units by first appearance. With single_unit, every
    pin goes into one unit named after the symbol, on the left side, whatever
    pin_side says.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    units = configured_units(rules, single_unit)
    if units is not None:
        order = {name: index for index, name in enumerate(units.names)}
        pins = sorted(pins, key=lambda pin: order[pin.sheet_path])

    # Rows follow pin-number order, within each unit when units are configured
    headers = ["Unit", "Name", "Pin", "Side", "Type", "Hidden"]
    rows = []

    seen_clusterable_nets: set[str] = set()

    for pin in pins:
        classification = rules.classify(pin.net_name)
        if single_unit:
            pin_side = "left"
        else:
            pin_side = rules.pin_side or classification.side

        # Determine display name and hidden status
        display_name = pin.pin_name
        hidden = ""

        if cluster_power and classification.power is not None:
            display_name = pin.net_name
            if classification.clusterable:
                if pin.net_name in seen_clusterable_nets:
                    hidden = "Y"
                seen_clusterable_nets.add(pin.net_name)

        # Replace spaces with underscores for KiPart compatibility
        display_name = display_name.replace(" ", "_")

        row = [
            symbol_name if single_unit else pin.sheet_path,
            display_name,
            str(pin.pin_number),
            pin_side,
            str(classification.type),
            hidden,
        ]
        rows.append(row)

    # Calculate column widths for alignment
    all_rows = [headers] + rows
    col_widths = [
        max(len(str(row[i])) for row in all_rows) for i in range(len(headers))
    ]

    with open(output_path, "w", newline="") as csvfile:
        # Write KiPart format with alignment
        csvfile.write(symbol_name + "\n")

        # Write headers
        header_parts = [headers[0]]
        for i in range(1, len(headers)):
            padding = col_widths[i - 1] - len(headers[i - 1]) + 1
            header_parts.append(" " * padding + headers[i])
        csvfile.write(",".join(header_parts) + "\n")

        # Write data rows
        for row in rows:
            data_parts = [str(row[0])]
            for i in range(1, len(row)):
                padding = col_widths[i - 1] - len(str(row[i - 1])) + 1
                data_parts.append(" " * padding + str(row[i]))
            csvfile.write(",".join(data_parts) + "\n")


def layer_counts(counts: Counter[int]) -> str:
    return ", ".join(
        f"{km.LAYER_NAMES[layer]} {counts[layer]}" for layer in kf.SILKSCREEN_LAYERS
    )


def write_kicad_footprint(
    pins: List[PinData],
    symbol_name: str,
    output_path: pathlib.Path,
    board: Board,
    pad_drill: float = 1.0,
    pad_size: float = 1.6,
    exclusions: Sequence[ExclusionArea] = (),
    frame: Frame | None = None,
    holes: Sequence[MarkerHole] = (),
    drills: Mapping[int, float] | None = None,
):
    """Write the footprint: THT pads, the board outline and the silkscreen.

    Everything is placed relative to the board's grid origin, without mirroring.
    Silkscreen items touching an exclusion area are left out. Each marker hole is an
    unplated hole. A frame adds an Edge.Cuts outline, holes and
    fiducials, in footprint coordinates. The board outline goes on F.Fab and, without
    a frame, on both silkscreens: a framed footprint is the jig, not the DUT.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Footprint coordinates are relative to the board's grid origin, so the
    # designer chooses the anchor; an unset grid origin is the page origin.
    origin = kf.get_grid_origin_mm(board)
    origin_x, origin_y = origin
    print(f"  Footprint origin (board grid origin): {origin_x:.2f}, {origin_y:.2f} mm")

    items: list[list[km.SExpr]] = [
        km.node("descr", f"Test fixture footprint for {symbol_name}"),
        km.node("tags", "test fixture dut"),
        km.node("attr", km.Symbol("through_hole")),
        km.node(
            "property",
            "Reference",
            "REF**",
            km.node("at", 0, -LABEL_OFFSET_MM, 0),
            km.node("layer", "F.SilkS"),
            km.font_effects(LABEL_SIZE_MM, LABEL_THICKNESS_MM),
        ),
        km.node(
            "property",
            "Value",
            symbol_name,
            km.node("at", 0, LABEL_OFFSET_MM, 0),
            km.node("layer", "F.Fab"),
            km.font_effects(LABEL_SIZE_MM, LABEL_THICKNESS_MM),
        ),
    ]

    outline_strokes = [("F.Fab", FAB_OUTLINE_WIDTH_MM)]
    if frame is None:
        outline_strokes += [
            (layer, SILK_OUTLINE_WIDTH_MM) for layer in ("F.SilkS", "B.SilkS")
        ]
    outline: sg.Polygon | None = None
    try:
        board_outline = kf.get_edge(board)
    except Exception as e:
        print(f"Warning: Could not extract board outline: {e}")
    else:
        outline = kf.board_outline_polygon(board_outline)
        outline_points = list(board_outline.coords)[:-1]  # drop the closing point
        for i, start_point in enumerate(outline_points):
            end_point = outline_points[(i + 1) % len(outline_points)]
            # breakneck returns Y negated.
            items.extend(
                km.node(
                    "fp_line",
                    km.xy(
                        "start", start_point[0] - origin_x, -start_point[1] - origin_y
                    ),
                    km.xy("end", end_point[0] - origin_x, -end_point[1] - origin_y),
                    km.stroke(width),
                    km.node("layer", layer),
                )
                for layer, width in outline_strokes
            )
    if outline is None:
        print("Warning: no usable board outline; copying silkscreen on and off the board")

    selection = kf.select_silkscreen_items(
        board, kf.get_silkscreen_items(board), outline, exclusions, origin
    )
    silkscreen = selection.items
    report = f"  Silkscreen: {len(silkscreen)} items copied"
    if outline is not None:
        report += f"; dropped off the board: {layer_counts(selection.off_board)}"
    if exclusions:
        report += f"; dropped by exclusion areas: {layer_counts(selection.excluded)}"
    print(report)
    writer = km.SilkscreenWriter(origin)
    for item in silkscreen:
        items.extend(writer.item(item))

    pin_drills = {pin.pin_number: pad_drill for pin in pins} | dict(drills or {})
    drill_counts = Counter(f"{pin_drills[pin.pin_number]:g} mm" for pin in pins)
    print(f"  Pad drills: {', '.join(f'{n} x {k}' for k, n in drill_counts.items()) or 'none'}")
    for pin in pins:
        pos_x, pos_y = pin.position
        items.append(
            km.node(
                "pad",
                str(pin.pin_number),
                km.Symbol("thru_hole"),
                km.Symbol("circle"),
                km.xy("at", pos_x - origin_x, pos_y - origin_y),
                km.node("size", pad_size, pad_size),
                km.node("drill", pin_drills[pin.pin_number]),
                km.node("layers", "*.Cu", "*.Mask"),
            )
        )

    for hole in holes:
        x, y = hole.position
        items.append(km.npth_hole((x - origin_x, y - origin_y), hole.diameter))
    counts = Counter(f"{hole.marker} {hole.diameter:g} mm" for hole in holes)
    print(f"  Marker holes: {', '.join(f'{n} x {k}' for k, n in counts.items()) or 'none'}")

    if frame is not None:
        items.extend(km.frame_items(frame))

    km.write_footprint(output_path, symbol_name, items)


def print_pins(pins: List[PinData]):
    """Print extracted pins to stdout in a readable format."""
    if not pins:
        print("No pins found!")
        return

    print(f"Found {len(pins)} pins:")
    print(
        f"{'Pin#':<4} {'Pad#':<5} {'Net Name':<40} {'Sheet Path':<25} {'Type':<4} {'Position (mm)'}"
    )
    print("-" * 95)

    for pin in pins:
        pos_str = f"({pin.position[0]:.2f}, {pin.position[1]:.2f})"
        sheet_display = str(pin.sheet_path)
        print(
            f"{pin.pin_number:<4} {pin.pad_name:<5} {pin.net_name:<40} {sheet_display:<25} {pin.pad_type:<4} {pos_str}"
        )


def main():
    args = parse_args()

    try:
        rules = load_pin_rules(args.pin_rules) if args.pin_rules else BUILTIN_PIN_RULES
    except PinRulesError as e:
        print(f"Error: {e}")
        return 1
    try:
        config = load_config(args.fixture_config) if args.fixture_config else None
    except ConfigError as e:
        print(f"Error: {e}")
        return 1

    # Get the currently open KiCad board
    try:
        board = kipy.KiCad(timeout_ms=kf.KICAD_TIMEOUT_MS).get_board()
    except Exception as e:
        print(
            "Error: Could not access KiCad board. Make sure KiCad PCB Editor is open."
        )
        print(f"Details: {e}")
        return 1

    # Use PCB project name as default symbol name if not provided
    symbol_name = args.symbol_name
    if not symbol_name:
        try:
            project = board.get_project()
            symbol_name = (
                project.name
                if project and hasattr(project, "name")
                else "Generated_Symbol"
            )
            # get_project() breaks subsequent get_footprints() calls, so get a fresh board connection
            board = kipy.KiCad(timeout_ms=kf.KICAD_TIMEOUT_MS).get_board()
        except Exception:
            symbol_name = "Generated_Symbol"

    print("Extracting pins from PCB...")
    selection = kf.PadSelection(
        side=SIDE_LAYERS[args.side] if args.side else None,
        test_points=not args.no_test_points,
        min_drill_mm=args.min_drill,
    )
    try:
        pins, sheet_mapping, _ = extract_pcb_pins(
            board, rules, selection, args.single_unit
        )
        markers = kf.get_marker_positions_mm(board)
        holes = marker_holes(markers, config)
        drills = pad_drills(pins, markers, config, args.pad_drill, args.pad_size)
    except (UnitAssignmentError, SheetNamesError, FixtureConfigError) as e:
        print(f"Error: {e}")
        return 1

    if args.print_pins:
        print_pins(pins)
        if sheet_mapping:
            print("\nSheet to Unit mapping:")
            for sheet_key, unit_name in sheet_mapping.items():
                print(f"  {unit_name}: {sheet_key}")
    else:
        # Generate output file paths
        # Use parent / (name + suffix) to avoid treating version numbers like .0 as extensions
        csv_path = args.output_base.parent / (args.output_base.name + ".csv")
        footprint_path = args.output_base.parent / (
            args.output_base.name + ".kicad_mod"
        )

        print(f"Generating files for {len(pins)} pins:")
        print(f"  CSV for KiPart: {csv_path}")
        print(f"  Footprint: {footprint_path}")
        print(f"  Symbol name: {symbol_name}")
        if args.single_unit:
            print(f"  Units: ['{symbol_name}']")
        elif (units := configured_units(rules, args.single_unit)) is not None:
            print(f"  Units: {list(units.names)}")
        else:
            print(f"  Units: {list(sheet_mapping.values())}")

        # Write both files
        write_kipart_csv(
            pins,
            symbol_name,
            csv_path,
            rules,
            args.cluster_power,
            args.single_unit,
        )
        write_kicad_footprint(
            pins,
            symbol_name,
            footprint_path,
            board,
            args.pad_drill,
            args.pad_size,
            rules.silkscreen_exclusions,
            rules.frame,
            holes,
            drills,
        )

        print("\nFiles created!")
        print("Next steps:")
        print(f"1. Edit {csv_path} to customize unit names and pin assignments")
        sort_option = " -s row" if args.single_unit else ""
        print(f"2. Generate symbol: kipart {csv_path}{sort_option}")
        print(f"3. Use footprint {footprint_path} in your test jig schematic")

    return 0


if __name__ == "__main__":
    exit(main())
