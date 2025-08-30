#!/usr/bin/env python3
"""
Simple KiCad symbol merger: take graphics (rectangles, texts) and pin positions
from an old symbol and apply them to a new symbol, while keeping pin numbers from new.

Usage: python merge_symbol_simple.py old_file.kicad_sym new_file.kicad_sym [output_file.kicad_sym]
"""

import re
import sys
from pathlib import Path


def extract_symbols(content):
    """Extract all (symbol "NAME" ...) blocks from the file content."""
    symbols = {}

    # Find symbol blocks by looking for unit_name patterns
    pos = 0
    while True:
        # Find next symbol with unit_name
        pattern = r'\(symbol\s+"([^"]+)"[^(]*\(unit_name\s+"?([^")\s]+)"?'
        match = re.search(pattern, content[pos:])
        if not match:
            break

        symbol_name = match.group(1)
        unit_name = match.group(2)
        start_pos = pos + content[pos:].find('(symbol "' + symbol_name + '"')

        # Count parentheses to find the end of this symbol block
        depth = 0
        current_pos = start_pos
        in_string = False
        escape = False

        while current_pos < len(content):
            char = content[current_pos]

            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
            else:
                if char == '"':
                    in_string = True
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        # Found the end of this symbol
                        symbol_block = content[start_pos : current_pos + 1]
                        symbols[unit_name] = {
                            "full_block": symbol_block,
                            "symbol_name": symbol_name,
                            "start_pos": start_pos,
                            "end_pos": current_pos + 1,
                        }
                        break
            current_pos += 1

        pos = current_pos + 1

    return symbols


def extract_graphics_and_pins(symbol_block):
    """Extract rectangles, texts, and pin info from a symbol block."""
    graphics = {
        "rectangles": [],
        "texts": [],
        "pins": {},  # pin_name -> [pin_data1, pin_data2, ...] (list for duplicates)
    }

    # Extract rectangles using simple parentheses counting
    pos = 0
    while True:
        rect_start = symbol_block.find("(rectangle", pos)
        if rect_start == -1:
            break

        # Find the matching closing paren for this rectangle
        depth = 0
        current_pos = rect_start
        in_string = False
        escape = False

        while current_pos < len(symbol_block):
            char = symbol_block[current_pos]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
            else:
                if char == '"':
                    in_string = True
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        rect_text = symbol_block[rect_start : current_pos + 1]
                        graphics["rectangles"].append(rect_text)
                        break
            current_pos += 1

        pos = current_pos + 1

    # Extract text elements
    pos = 0
    while True:
        text_start = symbol_block.find("(text", pos)
        if text_start == -1:
            break

        # Find the matching closing paren
        depth = 0
        current_pos = text_start
        in_string = False
        escape = False

        while current_pos < len(symbol_block):
            char = symbol_block[current_pos]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
            else:
                if char == '"':
                    in_string = True
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        text_text = symbol_block[text_start : current_pos + 1]
                        graphics["texts"].append(text_text)
                        break
            current_pos += 1

        pos = current_pos + 1

    # Extract pins - store as list to handle duplicates
    pos = 0
    while True:
        pin_start = symbol_block.find("(pin", pos)
        if pin_start == -1:
            break

        # Find the matching closing paren
        depth = 0
        current_pos = pin_start
        in_string = False
        escape = False

        while current_pos < len(symbol_block):
            char = symbol_block[current_pos]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
            else:
                if char == '"':
                    in_string = True
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        pin_text = symbol_block[pin_start : current_pos + 1]
                        # Extract pin name
                        name_match = re.search(r'\(name\s+"([^"]*)"', pin_text)
                        if name_match:
                            pin_name = name_match.group(1)
                            # Store pins by name (allowing duplicates)
                            if pin_name not in graphics["pins"]:
                                graphics["pins"][pin_name] = []
                            graphics["pins"][pin_name].append(pin_text)
                        break
            current_pos += 1

        pos = current_pos + 1

    return graphics


def replace_graphics_in_symbol(new_symbol_block, old_graphics):
    """Replace graphics in new symbol block with those from old, keep pin numbers from new."""
    result = new_symbol_block

    # Replace rectangles - remove all existing and add old ones
    if old_graphics["rectangles"]:
        # Remove existing rectangles
        pos = 0
        while True:
            rect_start = result.find("(rectangle", pos)
            if rect_start == -1:
                break

            # Find matching closing paren
            depth = 0
            current_pos = rect_start
            in_string = False
            escape = False

            while current_pos < len(result):
                char = result[current_pos]
                if in_string:
                    if escape:
                        escape = False
                    elif char == "\\":
                        escape = True
                    elif char == '"':
                        in_string = False
                else:
                    if char == '"':
                        in_string = True
                    elif char == "(":
                        depth += 1
                    elif char == ")":
                        depth -= 1
                        if depth == 0:
                            # Remove this rectangle
                            result = result[:rect_start] + result[current_pos + 1 :]
                            pos = rect_start
                            break
                current_pos += 1
            else:
                break

        # Insert old rectangles after unit_name
        unit_pos = result.find("(unit_name")
        if unit_pos != -1:
            end_pos = result.find("\n", unit_pos)
            if end_pos != -1:
                for rect in old_graphics["rectangles"]:
                    # Clean up formatting
                    rect_lines = rect.split("\n")
                    formatted_rect = "\n      " + "\n\t\t\t\t".join(
                        line.strip() for line in rect_lines if line.strip()
                    )
                    result = result[:end_pos] + formatted_rect + result[end_pos:]
                    end_pos = result.find("\n", end_pos + len(formatted_rect))

    # Replace texts - similar approach
    if old_graphics["texts"]:
        # Remove existing text elements
        pos = 0
        while True:
            text_start = result.find("(text", pos)
            if text_start == -1:
                break

            # Find matching closing paren
            depth = 0
            current_pos = text_start
            in_string = False
            escape = False

            while current_pos < len(result):
                char = result[current_pos]
                if in_string:
                    if escape:
                        escape = False
                    elif char == "\\":
                        escape = True
                    elif char == '"':
                        in_string = False
                else:
                    if char == '"':
                        in_string = True
                    elif char == "(":
                        depth += 1
                    elif char == ")":
                        depth -= 1
                        if depth == 0:
                            # Remove this text
                            result = result[:text_start] + result[current_pos + 1 :]
                            pos = text_start
                            break
                current_pos += 1
            else:
                break

        # Insert old texts after rectangles or unit_name
        insertion_point = -1
        for rect in old_graphics["rectangles"]:
            pos = result.find(rect.split("\n")[0])  # Find first line of rectangle
            if pos != -1:
                insertion_point = result.find("\n", pos + len(rect))
                break

        if insertion_point == -1:
            unit_pos = result.find("(unit_name")
            if unit_pos != -1:
                insertion_point = result.find("\n", unit_pos)

        if insertion_point != -1:
            for text in old_graphics["texts"]:
                # Clean up formatting
                text_lines = text.split("\n")
                formatted_text = "\n      " + "\n\t\t\t\t".join(
                    line.strip() for line in text_lines if line.strip()
                )
                result = (
                    result[:insertion_point] + formatted_text + result[insertion_point:]
                )
                insertion_point = result.find(
                    "\n", insertion_point + len(formatted_text)
                )

    # Update pin positions while keeping new pin numbers
    if old_graphics["pins"]:
        # Create a mapping from new pins to old pins
        new_pins_data = []  # List of (new_pin_text, pin_name, pin_number, start_pos, end_pos)

        # First pass: collect all new pins with their positions in the text
        pos = 0
        while True:
            pin_start = result.find("(pin", pos)
            if pin_start == -1:
                break

            # Find matching closing paren
            depth = 0
            current_pos = pin_start
            in_string = False
            escape = False

            while current_pos < len(result):
                char = result[current_pos]
                if in_string:
                    if escape:
                        escape = False
                    elif char == "\\":
                        escape = True
                    elif char == '"':
                        in_string = False
                else:
                    if char == '"':
                        in_string = True
                    elif char == "(":
                        depth += 1
                    elif char == ")":
                        depth -= 1
                        if depth == 0:
                            new_pin = result[pin_start : current_pos + 1]

                            # Get pin name from new pin
                            name_match = re.search(r'\(name\s+"([^"]*)"', new_pin)
                            number_match = re.search(r'\(number\s+"([^"]*)"', new_pin)

                            if name_match and number_match:
                                pin_name = name_match.group(1)
                                pin_number = number_match.group(1)
                                new_pins_data.append(
                                    (
                                        new_pin,
                                        pin_name,
                                        pin_number,
                                        pin_start,
                                        current_pos + 1,
                                    )
                                )

                            pos = current_pos + 1
                            break
                current_pos += 1
            else:
                break

        # Now process pins and apply updates in reverse order to preserve positions
        for new_pin, pin_name, pin_number, start_pos, end_pos in reversed(
            new_pins_data
        ):
            if pin_name in old_graphics["pins"]:
                old_pins_with_name = old_graphics["pins"][pin_name]

                if len(old_pins_with_name) == 1:
                    # Simple case: only one pin with this name in old file
                    old_pin = old_pins_with_name[0]
                    updated_pin = update_pin_position(new_pin, old_pin)
                    result = result[:start_pos] + updated_pin + result[end_pos:]

                elif len(old_pins_with_name) > 1:
                    # Multiple pins with same name: match by relative position
                    # Get Y positions of pins with this name in both old and new
                    old_y_positions = []
                    for old_pin in old_pins_with_name:
                        y_match = re.search(r"\(at\s+[^\s]+\s+([^\s]+)", old_pin)
                        if y_match:
                            old_y_positions.append((float(y_match.group(1)), old_pin))

                    new_pins_with_name = [p for p in new_pins_data if p[1] == pin_name]
                    new_y_positions = []
                    for np, _, _, _, _ in new_pins_with_name:
                        y_match = re.search(r"\(at\s+[^\s]+\s+([^\s]+)", np)
                        if y_match:
                            new_y_positions.append(float(y_match.group(1)))

                    # Sort both by Y position
                    old_y_positions.sort()
                    new_y_positions.sort()

                    # Find current pin's Y position
                    current_y_match = re.search(r"\(at\s+[^\s]+\s+([^\s]+)", new_pin)
                    if current_y_match:
                        current_y = float(current_y_match.group(1))
                        # Find index in sorted new Y positions
                        try:
                            y_index = new_y_positions.index(current_y)
                            if y_index < len(old_y_positions):
                                # Use corresponding old pin
                                old_pin = old_y_positions[y_index][1]
                                updated_pin = update_pin_position(new_pin, old_pin)
                                result = (
                                    result[:start_pos] + updated_pin + result[end_pos:]
                                )
                        except ValueError:
                            # Y position not found, skip this pin
                            pass

    return result


def update_pin_position(new_pin, old_pin):
    """Update new pin with position and length from old pin."""
    # Extract position and length from old pin
    old_at_match = re.search(r"\(at\s+[^)]+\)", old_pin)
    old_length_match = re.search(r"\(length\s+[^)]+\)", old_pin)

    # Update new pin with old position
    updated_pin = new_pin
    if old_at_match:
        updated_pin = re.sub(r"\(at\s+[^)]+\)", old_at_match.group(0), updated_pin)
    if old_length_match:
        updated_pin = re.sub(
            r"\(length\s+[^)]+\)", old_length_match.group(0), updated_pin
        )

    return updated_pin


def main():
    if len(sys.argv) < 3:
        print(
            "Usage: python merge_symbol_simple.py old_file.kicad_sym new_file.kicad_sym [output_file.kicad_sym]"
        )
        sys.exit(1)

    old_file = Path(sys.argv[1])
    new_file = Path(sys.argv[2])
    output_file = (
        Path(sys.argv[3])
        if len(sys.argv) > 3
        else new_file.with_suffix(".merged.kicad_sym")
    )

    # Read files
    old_content = old_file.read_text(encoding="utf-8")
    new_content = new_file.read_text(encoding="utf-8")

    # Extract symbols
    print("Extracting symbols from old file...")
    old_symbols = extract_symbols(old_content)
    print(f"Found {len(old_symbols)} old units: {list(old_symbols.keys())}")

    print("Extracting symbols from new file...")
    new_symbols = extract_symbols(new_content)
    print(f"Found {len(new_symbols)} new units: {list(new_symbols.keys())}")

    # Process each new symbol
    result_content = new_content
    offset = 0

    for unit_name, new_symbol_data in new_symbols.items():
        if unit_name in old_symbols:
            print(f"Merging unit: {unit_name}")

            # Extract graphics from old symbol
            old_graphics = extract_graphics_and_pins(
                old_symbols[unit_name]["full_block"]
            )
            print(
                f"  Found {len(old_graphics['rectangles'])} rectangles, {len(old_graphics['texts'])} texts, {len(old_graphics['pins'])} pin names"
            )

            # Replace graphics in new symbol
            new_block = replace_graphics_in_symbol(
                new_symbol_data["full_block"], old_graphics
            )

            # Replace in result content
            start_pos = new_symbol_data["start_pos"] + offset
            end_pos = new_symbol_data["end_pos"] + offset

            result_content = (
                result_content[:start_pos] + new_block + result_content[end_pos:]
            )
            offset += len(new_block) - (end_pos - start_pos)
        else:
            print(f"Keeping unit unchanged: {unit_name}")

    # Write result
    output_file.write_text(result_content, encoding="utf-8")
    print(f"Merged result written to: {output_file}")


if __name__ == "__main__":
    main()
