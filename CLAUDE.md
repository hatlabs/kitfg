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
#   the footprint is anchored at the board's grid origin: set it (Place → Grid Origin,
#   usually the board centre) before generating; the run prints the origin it used
#   --print-pins           print the extracted pins instead of writing files
#   --pad-drill MM         footprint pad drill diameter (default 1.0)
#   --pad-size MM          footprint pad copper diameter (default 1.6)
#   --cluster-power        name power pins by net; hide all but the first power_in pin
#                          of each power net; hidden pins join same-named global
#                          nets, so never use it for DUT parts
#   --single-unit          one unit named after the symbol, every pin on the left;
#                          use for DUT parts, with kipart -s row
#   --side {front,back}    only plated through-hole pads of footprints on that side
#   --no-test-points       leave out SMD pads of bottom-side TestPoint_ footprints
#   --min-drill MM         leave out plated through-hole pads with a smaller drill
#   --pin-rules FILE       TOML pin classification rules replacing the built-ins,
#                          optionally with [[unit]] tables mapping sheets to units
#                          and a pin_side putting every pin on one side;
#                          copy example_pin_rules.toml and edit it; save the board
#                          first, since unit sheet names come from the board file
kipart output/dut.csv -o output/dut.kicad_sym
# For a DUT part generated with --single-unit, keep the CSV row order:
kipart output/dut.csv -s row -o output/dut.kicad_sym

# Start a HALSPA sandwich board: writes <project>.kicad_pcb holding the HALSPA footprint
# (B.Cu, 180°) and the DUT footprint (F.Cu) at the grid origin, linked to their symbols
init-sandwich path/to/sandwich.kicad_pro
#   --halspa REF / --dut REF   override the automatic choice
#   --label TEXT               replace the F.SilkS label
#   --kicad-python PATH        interpreter with pcbnew (default: KiCad's bundled Python)

# Carry hand edits (graphics, pin positions) from an old symbol onto a regenerated one
python scripts/merge_symbol_simple.py old.kicad_sym new.kicad_sym merged.kicad_sym

# init-sandwich needs KiCad installed (kicad-cli and its bundled Python), not a running editor.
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

The codebase is organized into these modules:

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
  - `extract_pcb_pins()`: Collects testable pads via `kitfg.get_all_testable_pads_with_footprints()` and numbers pins in sorted order (rails first, grounds last, then by pin name), taking the power role from the given `PinRules`
  - `build_uuid_mappings()`: Without unit tables, names one unit per schematic footprint from the UUIDs of its sheet path (`Unit-0a:07`); footprints without a symbol share `Unit-root`
  - `assign_configured_units()`: With `[[unit]]` tables (and no `--single-unit`), sets each pin's unit after numbering: power-role pins to `power_unit` when set, others to the first unit matching the footprint's sheet name; unmatched sheets or footprints missing from the saved board raise `UnitAssignmentError`, which `main()` reports before writing files
  - `write_kipart_csv()`: Writes the multi-unit KiPart CSV with type and side from the given `PinRules` (its `pin_side`, when set, for every pin; `--single-unit` always puts pins on the left), optionally naming every power-role pin by its net and hiding repeated `power_in` power pins; with configured units, rows are grouped in unit-table order, because KiPart numbers units by first appearance
  - `write_kicad_footprint()`: Writes THT pads plus the board outline on F.Fab, placed relative to the board's grid origin (Place → Grid Origin; an unset grid origin is the page origin). The CSV and `--print-pins` keep page coordinates

### `pin_rules.py` (Pin Classification Rules)
- `PinRules`: ordered `PinRule`s (regex `pattern`, KiPart `type`, optional `power` role `rail`/`ground`), plus optional `units` and `pin_side` (a `PinSide`, overriding every pin's derived side); `classify()` matches the net's last path segment with case-insensitive `re.search`, first match wins, and falls back to `passive` with no role; empty names, `NO_NET` pads and KiCad `unconnected-(…)` nets skip the rules and get the fallback
- `PinClassification`: derives side, numbering priority and clusterability from the type and power role
- `BUILTIN_PIN_RULES`: the defaults, only a ground-prefix rule and the `^\+.*v` rail rule, so every other net is `passive`; signal types come from a project's rules file. `example_pin_rules.toml` must load to an equal object (tested); its signal rules are commented-out examples
- `load_pin_rules()`: reads and validates a TOML file of `[[rule]]` tables, optional `[[unit]]` tables (`name`, `sheets` regexes) and top-level `power_unit` and `pin_side`, raising `PinRulesError` naming the file and the rule or unit number
- `UnitMap`: the unit tables in file order (`names`) and `unit_for_sheet()`, first match with case-insensitive `re.search` on the sheet name (`/`, `/Current Sense/INA199 1/`); `PinRules.units` is `None` without unit tables
- `generate-kipart-input` passes one rules object (`--pin-rules` or the built-ins) to both `extract_pcb_pins()` and `write_kipart_csv()`

### `sheet_names.py` (Sheet Names from the Board File)
- kipy gives no sheet names (`SheetPath.path_human_readable` is empty), so `read_sheet_names()` scans the saved `.kicad_pcb` for each footprint's `(path …)` and `(sheetname …)`; `footprint_path_key()` builds the same path from a kipy footprint's `sheet_path` KIIDs, and `board_file_path()` finds the file from `board.document` (never `board.get_project()`, which changes the board's document)

### `init_sandwich.py` (Sandwich Board Bootstrap)
- Entry point of `init-sandwich`. Exports the schematic netlist with `kicad-cli sch export netlist` and reads it with its own S-expression tree parser (`parse_netlist()`); pin counts come from each component's `units`/`pins` blocks
- `select_components()`: HALSPA is the component whose footprint name starts with `halspa`, the DUT the other footprinted component with the most pins; ambiguity or absence raises `InitSandwichError` listing the components
- `footprint_path()`: sheet path tstamps plus the component's first `tstamps` entry, the UUID KiCad links multi-unit symbols' footprints to. kicad-cli's schematic-parity DRC matches footprints by reference only, so it cannot confirm this link
- `resolve_library()`: project `fp-lib-table`, then the global one in `kicad_config_dir()`; `${VAR}` from the environment, then `kicad_common.json`, plus `${KIPRJMOD}`
- `init_sandwich()`: refuses a board holding footprints, drawings, tracks or other items (`board_contents()`), builds the spec (`build_spec()`), runs the writer into a temporary directory next to the board and renames the result into place

### `kicad_board_writer.py` (Board Writer, run by KiCad's Python)
- Run as a script with KiCad's bundled Python 3.9; imports nothing from kitfg. Builds the board with pcbnew from the JSON spec: copper layer count, grid origin, footprints (HALSPA flipped with `Flip()` then set to 180°), the label. pcbnew does not wrap `PAGE_INFO`, so the paper size is set by editing the saved empty board's `(paper ...)` line and loading it back. Errors go to stderr prefixed `kicad_board_writer error: `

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