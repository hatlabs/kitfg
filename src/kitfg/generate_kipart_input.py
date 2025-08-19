import argparse
import ast
import pathlib
from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple

import kipy
import kipy.board_types as kbt
from kipy.board import Board

import kitfg.kitfg as kf

# Pin classification patterns
POWER_PATTERNS = [
    "+",
    "vcc",
    "vdd",
    "vbat",
    "vin",
    "vbus",
    "v+",
    "power",
    "3v3",
    "3.3v",
    "5v",
    "12v",
    "24v",
    "1.8v",
    "2.5v",
    "1.05v",
    "vref",
    "avcc",
    "dvdd",
    "vana",
    "vdig",
    "vcap",
    "vscap",
]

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
        description="Generate KiCad symbol from open PCB using KiPart"
    )
    parser.add_argument(
        "output", type=pathlib.Path, help="Path to the output CSV file for KiPart"
    )
    parser.add_argument(
        "--symbol-name",
        type=str,
        help="Name for the generated symbol (defaults to PCB project name)",
    )
    parser.add_argument(
        "--print-pins",
        action="store_true",
        help="Print extracted pins to stdout instead of generating CSV",
    )
    return parser.parse_args()


def clean_uuid_string(uuid_str: str) -> str:
    """Clean and normalize a UUID string."""
    cleaned = str(uuid_str).replace("value: ", "").strip().strip('"')
    return " ".join(cleaned.split())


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
        sheet_key: str = extract_sheet_path_key(footprint)
        unique_sheet_paths.add(sheet_key)

        uuids: List[str] = extract_uuids_from_sheet_key(sheet_key)
        all_uuids.update(uuids)

    # Create global UUID-to-number mapping
    sorted_uuids: List[str] = sorted(all_uuids)
    uuid_to_number: Dict[str, int] = {
        uuid: i + 1 for i, uuid in enumerate(sorted_uuids)
    }

    # Build sheet-to-unit mappings
    sheet_mapping: Dict[str, str] = {}
    sheet_uuid_mapping: Dict[str, str] = {}

    for sheet_key in sorted(unique_sheet_paths):
        if sheet_key == "root":
            unit_name = "Unit-root"
            sheet_uuid_mapping[sheet_key] = "root"
        else:
            uuids: List[str] = extract_uuids_from_sheet_key(sheet_key)
            if uuids:
                hex_numbers: List[str] = [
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
    """Create a pin name in REF:NET format."""
    if not footprint_ref:
        footprint_ref = f"Unknown_{pin_number}"

    if not net_name or net_name == "No Net":
        net_name = pad_name or f"Pin_{pin_number}"

    return f"{footprint_ref}:{net_name}"


def extract_pcb_pins(
    board: Board,
) -> Tuple[List[PinData], Dict[str, str], Dict[str, str]]:
    """Extract pin data from the PCB using the common kitfg functions."""
    print("Extracting pads with footprint information...")
    pad_footprint_pairs: List[Tuple[Any, Any]] = (
        kf.get_all_testable_pads_with_footprints(board)
    )

    if not pad_footprint_pairs:
        print("No testable pads found")
        return [], {}, {}

    print(f"Found {len(pad_footprint_pairs)} testable pads")

    # Build UUID mappings
    unique_sheet_paths, uuid_to_number, sheet_mapping, sheet_uuid_mapping = (
        build_uuid_mappings(pad_footprint_pairs)
    )
    print(f"Found {len(sheet_mapping)} unique sheets: {list(sheet_mapping.values())}")

    # Extract pin data
    pins: List[PinData] = []
    for i, (pad, footprint) in enumerate(pad_footprint_pairs, 1):
        pad_info = kf.extract_pad_info(pad, footprint)
        footprint_name: str = get_footprint_name(footprint)
        sheet_key: str = extract_sheet_path_key(footprint)
        unit_name: str = sheet_mapping.get(sheet_key, "Unit-unknown")

        footprint_ref: str = get_footprint_reference(footprint)
        pin_name: str = create_pin_name(
            footprint_ref, pad_info.net_name, pad_info.pad_name, i
        )

        pin_data = PinData(
            pin_number=i,
            pad_name=pad_info.pad_name or f"Pad_{i}",
            pin_name=pin_name,
            net_name=pad_info.net_name,
            position=pad_info.position_mm,
            pad_type=pad_info.pad_type,
            sheet_path=unit_name,
            sheet_uuids=sheet_uuid_mapping.get(sheet_key, ""),
            footprint_name=footprint_name,
        )
        pins.append(pin_data)

    return pins, sheet_mapping, sheet_uuid_mapping


def classify_pin_type(net_name: str) -> str:
    """Determine pin type based on net name patterns."""
    if not net_name:
        return "unspecified"

    net_lower = net_name.lower()

    # Check each pattern type in order of specificity
    if any(pattern in net_lower for pattern in GROUND_PATTERNS):
        return "power_in"  # Ground is considered power input in KiCad

    if any(pattern in net_lower for pattern in POWER_PATTERNS):
        return "power_in"

    if any(pattern in net_lower for pattern in BIDIRECTIONAL_PATTERNS):
        return "bidirectional"

    if any(pattern in net_lower for pattern in OUTPUT_PATTERNS):
        return "output"

    if any(pattern in net_lower for pattern in INPUT_PATTERNS):
        return "input"

    return "unspecified"


def classify_pin_side(net_name: str) -> str:
    """Determine pin side based on net name patterns."""
    if not net_name:
        return "left"

    net_lower = net_name.lower()

    if any(pattern in net_lower for pattern in POWER_PATTERNS):
        return "top"

    if any(pattern in net_lower for pattern in GROUND_PATTERNS):
        return "bottom"

    return "left"


def write_kipart_csv(pins: List[PinData], symbol_name: str, output_path: pathlib.Path):
    """Write pin data to a CSV file suitable for KiPart multi-unit format."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Sort pins by unit name for better organization
    sorted_pins = sorted(pins, key=lambda p: p.sheet_path)

    headers = ["Unit", "Pin", "Ref", "Net", "Name", "Side", "Type", "Footprint"]
    rows = []

    for pin in sorted_pins:
        pin_type = classify_pin_type(pin.net_name)
        pin_side = classify_pin_side(pin.net_name)

        # Extract Ref and Net from the pin name (REF:NET format)
        ref_part, net_part = (
            pin.pin_name.split(":", 1) if ":" in pin.pin_name else (pin.pin_name, "")
        )

        footprint_name = pin.footprint_name

        row = [
            pin.sheet_path,
            str(pin.pin_number),
            ref_part,
            net_part,
            pin.pin_name,
            pin_side,
            pin_type,
            footprint_name,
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
    pins, sheet_mapping, sheet_uuid_mapping = extract_pcb_pins(board)

    if args.print_pins:
        print_pins(pins)
        if sheet_mapping:
            print("\nSheet to Unit mapping:")
            for sheet_key, unit_name in sheet_mapping.items():
                print(f"  {unit_name}: {sheet_key}")
    else:
        print(f"Writing {len(pins)} pins to CSV for KiPart: {args.output}")
        print(f"Symbol name: {symbol_name}")
        print(f"Units: {list(sheet_mapping.values())}")
        write_kipart_csv(pins, symbol_name, args.output)
        print("CSV file created! Use KiPart to generate the symbol:")
        print(f"  kipart {args.output}")

    return 0


if __name__ == "__main__":
    exit(main())
