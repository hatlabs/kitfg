#!/usr/bin/env python3
"""
Merge CSV mappings: apply unit names, pin sides, and types from an old CSV to a new CSV.

This script:
1. Reads the old CSV to extract mappings: pin_name -> (unit, side, type)
2. Applies these mappings to the new CSV (matching by pin name)
3. Keeps pin numbers from the new CSV
4. Outputs an updated CSV and a report of changes

Usage: python merge_csv_mappings.py old_file.csv new_file.csv [output_file.csv]
"""

import csv
import sys
from pathlib import Path


def read_csv_pins(filepath):
    """Read CSV and return list of pin dicts and symbol name."""
    with open(filepath, "r") as f:
        lines = f.readlines()

    symbol_name = lines[0].strip()

    pins = []
    reader = csv.DictReader(lines[1:], skipinitialspace=True)
    for row in reader:
        pins.append(
            {
                "unit": row["Unit"].strip(),
                "name": row["Name"].strip(),
                "pin": row["Pin"].strip(),
                "side": row["Side"].strip(),
                "type": row["Type"].strip(),
                "hidden": row.get("Hidden", "").strip(),
            }
        )

    return symbol_name, pins


def build_mapping(pins):
    """Build a mapping from pin name to (unit, side, type)."""
    mapping = {}
    for pin in pins:
        name = pin["name"]
        if name not in mapping:
            mapping[name] = {
                "unit": pin["unit"],
                "side": pin["side"],
                "type": pin["type"],
            }
    return mapping


def merge_csvs(old_pins, new_pins):
    """Apply mappings from old pins to new pins."""
    mapping = build_mapping(old_pins)

    merged_pins = []
    matched = []
    unmatched = []
    new_only = []

    for pin in new_pins:
        name = pin["name"]
        if name in mapping:
            merged_pin = {
                "unit": mapping[name]["unit"],
                "name": pin["name"],
                "pin": pin["pin"],  # Keep new pin number
                "side": mapping[name]["side"],
                "type": mapping[name]["type"],
                "hidden": pin["hidden"],
            }
            merged_pins.append(merged_pin)
            matched.append(name)
        else:
            # Keep new pin as-is
            merged_pins.append(pin)
            new_only.append(name)

    # Find pins only in old (removed)
    old_names = set(p["name"] for p in old_pins)
    new_names = set(p["name"] for p in new_pins)
    removed = old_names - new_names

    return merged_pins, matched, new_only, removed


def write_csv(filepath, symbol_name, pins):
    """Write merged CSV file."""
    with open(filepath, "w", newline="") as f:
        f.write(f"{symbol_name}\n")
        writer = csv.DictWriter(
            f,
            fieldnames=["Unit", "Name", "Pin", "Side", "Type", "Hidden"],
            extrasaction="ignore",
        )
        writer.writeheader()
        for pin in pins:
            writer.writerow(
                {
                    "Unit": pin["unit"],
                    "Name": pin["name"],
                    "Pin": pin["pin"],
                    "Side": pin["side"],
                    "Type": pin["type"],
                    "Hidden": pin["hidden"],
                }
            )


def generate_report(old_pins, new_pins, matched, new_only, removed):
    """Generate a report of changes."""
    report = []
    report.append("=" * 60)
    report.append("CSV MERGE REPORT")
    report.append("=" * 60)
    report.append("")

    report.append(f"Old CSV pins: {len(old_pins)}")
    report.append(f"New CSV pins: {len(new_pins)}")
    report.append(f"Matched (mappings applied): {len(set(matched))}")
    report.append(f"New pins (kept as-is): {len(new_only)}")
    report.append(f"Removed pins: {len(removed)}")
    report.append("")

    # Build mapping for reporting
    old_mapping = build_mapping(old_pins)

    if new_only:
        report.append("-" * 60)
        report.append("NEW PINS (not in old CSV, kept with auto-generated values):")
        report.append("-" * 60)
        for name in sorted(set(new_only)):
            report.append(f"  + {name}")
        report.append("")

    if removed:
        report.append("-" * 60)
        report.append("REMOVED PINS (in old CSV but not in new):")
        report.append("-" * 60)
        # Group by unit
        removed_by_unit = {}
        for name in removed:
            unit = old_mapping[name]["unit"]
            if unit not in removed_by_unit:
                removed_by_unit[unit] = []
            removed_by_unit[unit].append(name)

        for unit in sorted(removed_by_unit.keys()):
            report.append(f"  [{unit}]")
            for name in sorted(removed_by_unit[unit]):
                report.append(f"    - {name}")
        report.append("")

    # List units in merged output
    merged_units = set()
    for pin in new_pins:
        name = pin["name"]
        if name in old_mapping:
            merged_units.add(old_mapping[name]["unit"])
        else:
            merged_units.add(pin["unit"])

    report.append("-" * 60)
    report.append(f"UNITS IN MERGED OUTPUT ({len(merged_units)}):")
    report.append("-" * 60)
    for unit in sorted(merged_units):
        report.append(f"  {unit}")

    return "\n".join(report)


def main():
    if len(sys.argv) < 3:
        print(
            "Usage: python merge_csv_mappings.py old_file.csv new_file.csv [output_file.csv]"
        )
        sys.exit(1)

    old_file = Path(sys.argv[1])
    new_file = Path(sys.argv[2])
    output_file = (
        Path(sys.argv[3]) if len(sys.argv) > 3 else new_file.with_suffix(".merged.csv")
    )

    print(f"Reading old CSV: {old_file}")
    old_symbol_name, old_pins = read_csv_pins(old_file)
    print(f"  Symbol: {old_symbol_name}, Pins: {len(old_pins)}")

    print(f"Reading new CSV: {new_file}")
    new_symbol_name, new_pins = read_csv_pins(new_file)
    print(f"  Symbol: {new_symbol_name}, Pins: {len(new_pins)}")

    print("Merging...")
    merged_pins, matched, new_only, removed = merge_csvs(old_pins, new_pins)

    # Use the new symbol name (or could use old, depending on preference)
    print(f"Writing merged CSV: {output_file}")
    write_csv(output_file, new_symbol_name, merged_pins)

    # Generate and print report
    report = generate_report(old_pins, new_pins, matched, new_only, removed)
    print("")
    print(report)

    # Also write report to file
    report_file = output_file.with_suffix(".report.txt")
    report_file.write_text(report)
    print(f"\nReport written to: {report_file}")


if __name__ == "__main__":
    main()
