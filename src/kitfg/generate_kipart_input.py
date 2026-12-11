import argparse
import ast
import pathlib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple

import kipy
import kipy.board_types as kbt
from KicadModTree import *
from kipy.board import Board
from kipy.proto.board.board_types_pb2 import BoardLayer as BL

import kitfg.kitfg as kf

SIDE_LAYERS = {"front": BL.BL_F_Cu, "back": BL.BL_B_Cu}

# Pin classification patterns
GROUND_PATTERNS = [
    "gnd",
    "ground",
    "vss",
    "agnd",
    "dgnd",
    "pgnd",
    "sgnd",
    "earth",
    "chassis",
    "shield",
]

INPUT_PATTERNS = [
    "rx",
    "input",
    "in",
    "clk",
    "clock",
    "reset",
    "en",
    "enable",
    "cs",
    "ce",
    "sel",
    "detect",
    "sense",
    "id.",
    "boot",
]

OUTPUT_PATTERNS = ["tx", "out", "output", "dout", "led", "pwm", "fb", "feedback"]

BIDIRECTIONAL_PATTERNS = [
    "sda",
    "scl",
    "i2c",
    "spi",
    "data",
    "d+",
    "d-",
    "dp",
    "dn",
    "gpio",
    "io",
    "usb",
    "can",
    "uart",
    "serial",
    "miso",
    "mosi",
    "sck",
    "ss",
    "int",
    "interrupt",
]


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
        "pin per net. Hidden power_in pins join the global net of the same name, "
        "so use this only for parts whose rails are meant to join the adapter's "
        "same-named nets; leave it off for DUT parts",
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

    if not net_name or net_name == "No Net":
        net_name = pad_name or f"Pin_{pin_number}"

    # Replace spaces with underscores to make pin names KiPart-compatible
    pin_name = f"{footprint_ref}:{net_name}"
    return pin_name.replace(" ", "_")


def extract_pcb_pins(
    board: Board,
    selection: kf.PadSelection = kf.PadSelection(),
) -> Tuple[List[PinData], Dict[str, str], Dict[str, str]]:
    """Extract pin data from the PCB using the common kitfg functions."""
    print("Extracting pads with footprint information...")
    pad_footprint_pairs = kf.get_all_testable_pads_with_footprints(board, selection)

    if not pad_footprint_pairs:
        print("No testable pads found")
        return [], {}, {}

    print(f"Found {len(pad_footprint_pairs)} testable pads")

    # Build UUID mappings
    unique_sheet_paths, uuid_to_number, sheet_mapping, sheet_uuid_mapping = (
        build_uuid_mappings(pad_footprint_pairs)
    )
    print(f"Found {len(sheet_mapping)} unique sheets: {list(sheet_mapping.values())}")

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
        })

    # Sort by pin_name for stable, reproducible numbering
    # Use natural sort so TP9 < TP10 < TP96 (numeric ordering for reference numbers)
    # Also sort by power priority: voltage rails first, regular pins middle, GND last
    # Within each power group, sort by net name to keep same nets together
    # For regular pins (priority 1), use empty string so they sort by pin_name only
    def sort_key(p):
        priority = get_power_sort_priority(p["net_name"])
        # Group by net name only for power pins (priority 0 or 2)
        net_group = p["net_name"] if priority != 1 else ""
        return (priority, net_group, natural_sort_key(p["pin_name"]))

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

    return pins, sheet_mapping, sheet_uuid_mapping


def classify_pin_type(net_name: str) -> str:
    """Determine pin type from the leaf of the net name."""
    if not net_name:
        return "unspecified"

    if is_ground_net(net_name) or is_voltage_rail(net_name):
        return "power_in"  # Ground is considered power input in KiCad

    leaf = get_net_leaf_name(net_name).lower()

    if any(pattern in leaf for pattern in BIDIRECTIONAL_PATTERNS):
        return "bidirectional"

    if any(pattern in leaf for pattern in OUTPUT_PATTERNS):
        return "output"

    if any(pattern in leaf for pattern in INPUT_PATTERNS):
        return "input"

    return "unspecified"


def classify_pin_side(net_name: str) -> str:
    """Determine pin side: voltage rails on top, ground at the bottom."""
    if not net_name:
        return "left"

    if is_voltage_rail(net_name):
        return "top"

    if is_ground_net(net_name):
        return "bottom"

    return "left"


def get_net_leaf_name(net_name: str) -> str:
    """Extract the leaf name from a hierarchical net path.

    For '/Power/Buck/GND' returns 'GND'.
    For 'GND' returns 'GND'.
    """
    if "/" in net_name:
        return net_name.rsplit("/", 1)[-1]
    return net_name


def is_ground_net(net_name: str) -> bool:
    """Check if net is a ground net.

    Matches leaf names starting with: GND, VSS, AGND, etc.
    Does NOT match: FVSS, ENABLE_GND (pattern not at start of leaf name).
    """
    leaf = get_net_leaf_name(net_name).lower()

    # Match if leaf starts with any ground pattern
    return any(leaf.startswith(pattern) for pattern in GROUND_PATTERNS)


def is_voltage_rail(net_name: str) -> bool:
    """Check if net is a voltage rail.

    Matches: +3V3, +5V, +12V, +1V8, etc.
    """
    leaf = get_net_leaf_name(net_name)
    return leaf.startswith("+") and "v" in leaf.lower()


def is_clusterable_power_net(net_name: str) -> bool:
    """Check if a net is a power/ground net that should be clustered.

    Matches:
    - GND, AGND, DGND, etc. (ground patterns) - strict matching
    - +3V3, +5V, +12V, +1V8, etc. (voltage rails starting with +)
    """
    if not net_name:
        return False

    return is_ground_net(net_name) or is_voltage_rail(net_name)


def get_power_sort_priority(net_name: str) -> int:
    """Get sort priority for power nets.

    Returns:
    - 0: Voltage rails (+nV patterns) - sorted first
    - 1: Regular pins - sorted in middle
    - 2: Ground nets - sorted last
    """
    if not net_name:
        return 1

    # Voltage rails go first
    if is_voltage_rail(net_name):
        return 0

    # GND nets go last
    if is_ground_net(net_name):
        return 2

    # Everything else in the middle
    return 1


def write_kipart_csv(
    pins: List[PinData],
    symbol_name: str,
    output_path: pathlib.Path,
    cluster_power: bool = False,
    single_unit: bool = False,
):
    """Write pin data to a KiPart CSV.

    By default each hierarchical sheet becomes a unit and pins are placed by
    net type. With single_unit, every pin goes into one unit named after the
    symbol, on the left side.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Keep pins in their existing order (sorted by pin_name for stable numbering)
    headers = ["Unit", "Name", "Pin", "Side", "Type", "Hidden"]
    rows = []

    # Track seen power nets for clustering (key: net_name, value: True if first seen)
    seen_power_nets: Dict[str, bool] = {}

    for pin in pins:
        pin_type = classify_pin_type(pin.net_name)
        pin_side = "left" if single_unit else classify_pin_side(pin.net_name)

        # Determine display name and hidden status
        display_name = pin.pin_name
        hidden = ""

        if cluster_power and is_clusterable_power_net(pin.net_name):
            # Use just the net name (without REF: prefix)
            display_name = pin.net_name

            # Check if this is the first pin for this power net
            if pin.net_name not in seen_power_nets:
                seen_power_nets[pin.net_name] = True
                hidden = ""  # First pin is visible
            else:
                hidden = "Y"  # Subsequent pins are hidden

        # Replace spaces with underscores for KiPart compatibility
        display_name = display_name.replace(" ", "_")

        row = [
            symbol_name if single_unit else pin.sheet_path,
            display_name,
            str(pin.pin_number),
            pin_side,
            pin_type,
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


def write_kicad_footprint(
    pins: List[PinData],
    symbol_name: str,
    output_path: pathlib.Path,
    board: Board,
    pad_drill: float = 1.0,
    pad_size: float = 1.6,
):
    """Write footprint data to a .kicad_mod file using KicadModTree."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Create footprint
    footprint = Footprint(symbol_name)
    footprint.setDescription(f"Test fixture footprint for {symbol_name}")
    footprint.setTags("test fixture dut")

    # Extract board outline from Edge.Cuts layer
    try:
        board_outline = kf.get_edge(board)

        # Convert shapely LinearRing to KicadModTree polygons
        coords = list(board_outline.coords)

        # Add board outline to F.Fab layer as line segments
        if len(coords) > 2:
            # Create line segments from outline coordinates
            outline_points = coords[:-1]  # Remove duplicate last point
            for i in range(len(outline_points)):
                start_point = outline_points[i]
                end_point = outline_points[(i + 1) % len(outline_points)]
                # Invert Y coordinates for KiCad coordinate system
                footprint.append(
                    Line(
                        start=[start_point[0], -start_point[1]],
                        end=[end_point[0], -end_point[1]],
                        layer="F.Fab",
                        width=0.1,
                    )
                )
    except Exception as e:
        print(f"Warning: Could not extract board outline: {e}")

    # Add reference and value text
    footprint.append(Text(type="reference", text="REF**", at=[0, -3], layer="F.SilkS"))
    footprint.append(Text(type="value", text=symbol_name, at=[0, 3], layer="F.Fab"))

    for pin in pins:
        # Convert position from mm to KiCad units and create pad
        pos_x, pos_y = pin.position

        pad = Pad(
            number=pin.pin_number,
            type=Pad.TYPE_THT,
            shape=Pad.SHAPE_CIRCLE,
            at=[pos_x, pos_y],
            size=[pad_size, pad_size],
            drill=pad_drill,
            layers=Pad.LAYERS_THT,
        )

        footprint.append(pad)

    # Write to file
    file_handler = KicadFileHandler(footprint)
    with open(output_path, "w") as f:
        f.write(file_handler.serialize())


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

    # Get the currently open KiCad board
    try:
        board = kipy.KiCad().get_board()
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
            board = kipy.KiCad().get_board()
        except Exception:
            symbol_name = "Generated_Symbol"

    print("Extracting pins from PCB...")
    selection = kf.PadSelection(
        side=SIDE_LAYERS[args.side] if args.side else None,
        test_points=not args.no_test_points,
        min_drill_mm=args.min_drill,
    )
    pins, sheet_mapping, sheet_uuid_mapping = extract_pcb_pins(board, selection)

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
        else:
            print(f"  Units: {list(sheet_mapping.values())}")

        # Write both files
        write_kipart_csv(
            pins, symbol_name, csv_path, args.cluster_power, args.single_unit
        )
        write_kicad_footprint(
            pins, symbol_name, footprint_path, board, args.pad_drill, args.pad_size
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
