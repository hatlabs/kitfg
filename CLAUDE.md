# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

KiTFG (KiCad Test Fixture Generator) is a Python tool that generates bed-of-nails test fixture plates for KiCad projects. It extracts board outlines and test pin positions from KiCad PCB files and generates STEP files for 3D printing or CNC machining.

## Development Environment

This project uses Pixi for dependency management and environment setup:

```bash
# Setup environment
pixi install
pixi shell
pip install -e .
```

## Key Commands

### Running the Tools
```bash
# Test fixture generation
kitfg example_config.toml output

# DUT symbol input and footprint generation (writes output/dut.csv and output/dut.kicad_mod)
generate-kipart-input output/dut --symbol-name "MyPCB"
#   --print-pins           print the extracted pins instead of writing files
#   --pad-drill MM         footprint pad drill diameter (default 1.0)
#   --pad-size MM          footprint pad copper diameter (default 1.6)
#   --cluster-power        hide all but the first pin of each power net; hidden pins
#                          join same-named global nets, so never use it for DUT parts
#   --single-unit          one unit named after the symbol, every pin on the left;
#                          use for DUT parts, with kipart -s row
kipart output/dut.csv -o output/dut.kicad_sym
# For a DUT part generated with --single-unit, keep the CSV row order:
kipart output/dut.csv -s row -o output/dut.kicad_sym

# Carry hand edits (graphics, pin positions) from an old symbol onto a regenerated one
python scripts/merge_symbol_simple.py old.kicad_sym new.kicad_sym merged.kicad_sym

# kitfg and generate-kipart-input require:
# - KiCad PCB Editor to be open with the target project
# - Python scripting API enabled in KiCad settings
# - TestFixture.pretty footprint library added to KiCad (for kitfg only)
```

### Development
```bash
# Install in development mode
pip install -e .

# The project uses standard Python tooling but check pyproject.toml for specific requirements
```

## Architecture

The codebase is organized into four main modules:

### `cli.py` (Entry Point)
- Command-line interface handling
- Orchestrates the entire workflow from config parsing to STEP file generation
- Key workflow: parse config → extract board data → render plates → export files

### `config.py` (Configuration Management)
- Pydantic models for type-safe configuration parsing
- Handles TOML config files with complex nested structures
- Key types: `Project`, `Plate`, `PCB`, `PlateAlignmentPins`, `TesterBoard`, `Annotation`
- Supports `SimpleHole` and `CounterboreHole` operations

### `kitfg.py` (Core Logic)
- Main processing functions for KiCad data extraction and 3D model generation
- Key functions:
  - `get_annotation_footprints()`: Extracts TestFixture_ footprints
  - `get_test_point_smd_pads()` / `get_tht_pads()`: Finds test points and through-hole pads
  - `get_unannotated()`: Identifies pads without annotations for auto-annotation
  - `render_plates()`: Generates 3D plate models with holes and embossing
  - `render_pressure_pin()` / `render_tester_board_mounts()`: Creates fixture components

### `generate_kipart_input.py` (DUT Symbol and Footprint Generation)
- Entry point of `generate-kipart-input`: turns the open board into a KiPart CSV and a matching `.kicad_mod` footprint for a test-jig DUT part
- Key functions:
  - `extract_pcb_pins()`: Collects testable pads via `kitfg.get_all_testable_pads_with_footprints()` and numbers pins in sorted order (voltage rails first, GND last, then by pin name)
  - `build_uuid_mappings()`: Maps hierarchical sheet paths to symbol unit names (`Unit-root`, `Unit-0a:07`)
  - `classify_pin_type()` / `classify_pin_side()`: Derive KiPart pin type and side from the net name
  - `write_kipart_csv()`: Writes the multi-unit KiPart CSV, optionally clustering power pins
  - `write_kicad_footprint()`: Writes THT pads at the pad positions plus the board outline on F.Fab

### `scripts/merge_symbol_simple.py` (Symbol Merge)
- Standalone script, not part of the package
- Copies rectangles, texts and pin positions from an old multi-unit symbol onto a regenerated one, matching units by unit name and pins by name, while keeping the new pin numbers

### Dependencies
- **KiCad Integration**: Uses `kipy` (kicad-python) for KiCad API access
- **3D Modeling**: Uses `build123d` for solid modeling and STEP export
- **Geometry**: Uses `shapely` for 2D geometric operations and `breakneck.conversions` for coordinate transforms

## Configuration Structure

The TOML configuration defines:
- Project metadata and auto-annotation settings
- Plate dimensions and thicknesses (typically 3 plates: A, B, C)
- PCB parameters (thickness, clearances)
- Alignment pin and pressure pin specifications
- Tester board mount locations
- Annotation mappings (footprint types → hole operations per plate)

## Key Concepts

- **Annotations**: TestFixture_ footprints that define hole types for each plate
- **Auto-annotation**: Automatic detection and annotation of unannotated test points and THT pads
- **Multi-plate system**: Three-plate fixture with different hole operations per plate
- **Coordinate transformation**: Converts from KiCad nanometer coordinates to millimeter STEP models
- **Board outline embossing**: Creates recessed areas in plates A and B for PCB positioning