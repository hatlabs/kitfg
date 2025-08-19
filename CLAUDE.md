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

# KiCad symbol generation
generate-kicad-symbol output/symbol.kicad_sym --symbol-name "MyPCB" --library-name "MyLibrary"

# Both tools require:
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

The codebase is organized into five main modules:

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

### `generate_kicad_symbol.py` (Symbol Generation)
- Extracts PCB data for KiCad symbol generation
- Key functions (skeleton implementation):
  - `extract_pcb_data()`: Extracts footprints, nets, connectors from PCB
  - `generate_symbol_data()`: Creates symbol data structure with pins and graphics
  - `write_kicad_symbol()`: Outputs .kicad_sym file format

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