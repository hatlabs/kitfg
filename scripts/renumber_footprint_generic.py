#!/usr/bin/env python3
"""
Renumber KiCad footprint pads to match pin numbers from a new CSV.

This script maps pin numbers between two CSV files (using pin names as the key)
and updates a footprint file to use the new numbering scheme.

Usage:
    python renumber_footprint_generic.py --old-csv OLD.csv --new-csv NEW.csv \
        --footprint INPUT.kicad_mod --output OUTPUT.kicad_mod

The old CSV represents the current footprint's numbering scheme.
The new CSV represents the desired numbering scheme (matching an updated symbol).
"""

import argparse
import csv
import re
import sys
from pathlib import Path
from dataclasses import dataclass


@dataclass
class PinInfo:
    """Information about a pin"""
    unit: str
    name: str
    pin: str
    side: str
    type: str
    hidden: str


def parse_csv(filepath: Path) -> dict[str, list[PinInfo]]:
    """Parse CSV file and return dict keyed by pin name.

    Returns a dict mapping pin_name -> list of PinInfo (to handle duplicates).
    """
    pins = {}
    with open(filepath, 'r') as f:
        # Skip the first line (board name)
        first_line = f.readline()

        reader = csv.DictReader(f)
        # Clean up header whitespace
        reader.fieldnames = [name.strip() for name in reader.fieldnames]

        for row in reader:
            # Skip empty lines
            if not row.get('Name') or not row.get('Name').strip():
                continue

            name = row['Name'].strip()
            pin_info = PinInfo(
                unit=row['Unit'].strip(),
                name=name,
                pin=row['Pin'].strip(),
                side=row['Side'].strip(),
                type=row['Type'].strip(),
                hidden=row.get('Hidden', '').strip()
            )

            if name not in pins:
                pins[name] = []
            pins[name].append(pin_info)

    return pins


def create_pin_mapping(old_pins: dict[str, list[PinInfo]],
                       new_pins: dict[str, list[PinInfo]]) -> tuple[dict[str, str], set[str], set[str]]:
    """Create mapping from old pin numbers to new pin numbers.

    Returns:
        - mapping: dict of old_pin_number -> new_pin_number
        - removed: set of pin names that exist in old but not in new
        - added: set of pin names that exist in new but not in old
    """
    old_names = set(old_pins.keys())
    new_names = set(new_pins.keys())

    removed = old_names - new_names
    added = new_names - old_names
    common = old_names & new_names

    mapping = {}

    for name in common:
        old_pin_list = old_pins[name]
        new_pin_list = new_pins[name]

        # Match pins by position in the list (both should have same count for common pins)
        for i, old_pin in enumerate(old_pin_list):
            if i < len(new_pin_list):
                new_pin = new_pin_list[i]
                mapping[old_pin.pin] = new_pin.pin

    return mapping, removed, added


def update_footprint(footprint_path: Path, output_path: Path,
                     pin_mapping: dict[str, str]) -> int:
    """Update footprint file with new pin numbers.

    Returns the number of pads updated.
    """
    with open(footprint_path, 'r') as f:
        content = f.read()

    updates = 0

    # Pattern to match pad definitions in KiCad footprint format
    # Example: (pad "123" smd ... or (pad 123 thru_hole ...
    # Note: pad numbers may or may not be quoted
    def replace_pad_number(match):
        nonlocal updates
        prefix = match.group(1)  # '(pad ' or '(pad "'
        old_number = match.group(2)
        suffix = match.group(3)  # closing quote if present, plus space

        if old_number in pin_mapping:
            new_number = pin_mapping[old_number]
            updates += 1
            return f'{prefix}{new_number}{suffix}'
        return match.group(0)

    # Match both quoted and unquoted pad numbers
    pad_pattern = re.compile(r'(\(pad\s+"?)(\d+)("?\s)')
    updated_content = pad_pattern.sub(replace_pad_number, content)

    with open(output_path, 'w') as f:
        f.write(updated_content)

    return updates


def generate_report(old_pins: dict[str, list[PinInfo]],
                    new_pins: dict[str, list[PinInfo]],
                    pin_mapping: dict[str, str],
                    removed: set[str],
                    added: set[str]) -> str:
    """Generate a human-readable change report."""
    lines = ["# Footprint Renumbering Report", ""]

    # Count totals
    old_count = sum(len(v) for v in old_pins.values())
    new_count = sum(len(v) for v in new_pins.values())

    lines.append("## Summary")
    lines.append(f"- **Old CSV pins**: {old_count}")
    lines.append(f"- **New CSV pins**: {new_count}")
    lines.append(f"- **Pin number mappings**: {len(pin_mapping)}")
    lines.append(f"- **Removed pins**: {len(removed)}")
    lines.append(f"- **Added pins**: {len(added)}")
    lines.append("")

    if removed:
        lines.append("## Removed Pins")
        lines.append("These pins exist in the old CSV but not in the new:")
        lines.append("")
        for name in sorted(removed):
            for pin in old_pins[name]:
                lines.append(f"- {name} (pad {pin.pin})")
        lines.append("")

    if added:
        lines.append("## Added Pins")
        lines.append("These pins exist in the new CSV but not in the old:")
        lines.append("(Footprint pads for these won't exist - may need manual addition)")
        lines.append("")
        for name in sorted(added):
            for pin in new_pins[name]:
                lines.append(f"- {name} (pin {pin.pin})")
        lines.append("")

    # Show actual number changes
    changes = [(old, new) for old, new in pin_mapping.items() if old != new]
    if changes:
        lines.append("## Pin Number Changes")
        lines.append("")
        lines.append("| Old Pad # | New Pad # |")
        lines.append("|-----------|-----------|")
        for old, new in sorted(changes, key=lambda x: int(x[0])):
            lines.append(f"| {old} | {new} |")
        lines.append("")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description='Renumber KiCad footprint pads to match a new CSV numbering scheme.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Example:
    python renumber_footprint_generic.py \\
        --old-csv halspa_v0.4.0-a1.csv \\
        --new-csv halspa_v0.4.0.merged.csv \\
        --footprint halspa_v0.4.0.kicad_mod \\
        --output halspa_v0.4.0.renumbered.kicad_mod
        '''
    )

    parser.add_argument('--old-csv', required=True, type=Path,
                        help='CSV file with current/old pin numbering')
    parser.add_argument('--new-csv', required=True, type=Path,
                        help='CSV file with desired/new pin numbering')
    parser.add_argument('--footprint', required=True, type=Path,
                        help='Input KiCad footprint file (.kicad_mod)')
    parser.add_argument('--output', required=True, type=Path,
                        help='Output KiCad footprint file')
    parser.add_argument('--report', type=Path,
                        help='Output report file (default: OUTPUT.report.md)')

    args = parser.parse_args()

    # Validate inputs
    if not args.old_csv.exists():
        print(f"Error: Old CSV file not found: {args.old_csv}", file=sys.stderr)
        sys.exit(1)
    if not args.new_csv.exists():
        print(f"Error: New CSV file not found: {args.new_csv}", file=sys.stderr)
        sys.exit(1)
    if not args.footprint.exists():
        print(f"Error: Footprint file not found: {args.footprint}", file=sys.stderr)
        sys.exit(1)

    report_path = args.report or args.output.with_suffix('.report.md')

    # Parse CSV files
    print(f"Parsing old CSV: {args.old_csv}")
    old_pins = parse_csv(args.old_csv)
    old_count = sum(len(v) for v in old_pins.values())
    print(f"  Found {len(old_pins)} unique pin names, {old_count} total pins")

    print(f"Parsing new CSV: {args.new_csv}")
    new_pins = parse_csv(args.new_csv)
    new_count = sum(len(v) for v in new_pins.values())
    print(f"  Found {len(new_pins)} unique pin names, {new_count} total pins")

    # Create pin mapping
    print("\nCreating pin number mapping...")
    pin_mapping, removed, added = create_pin_mapping(old_pins, new_pins)
    print(f"  Mappings: {len(pin_mapping)}")
    print(f"  Removed pins: {len(removed)}")
    print(f"  Added pins: {len(added)}")

    # Update footprint
    print(f"\nUpdating footprint: {args.footprint} → {args.output}")
    updates = update_footprint(args.footprint, args.output, pin_mapping)
    print(f"  Updated {updates} pad numbers")

    # Generate report
    print(f"\nGenerating report: {report_path}")
    report = generate_report(old_pins, new_pins, pin_mapping, removed, added)
    report_path.write_text(report)

    print(f"\nDone!")
    print(f"  Output footprint: {args.output}")
    print(f"  Report: {report_path}")


if __name__ == "__main__":
    main()
