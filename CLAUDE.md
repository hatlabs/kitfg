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
#   the footprint carries the board's F.SilkS and B.SilkS that touch the board
#   outline (off-board artwork is dropped); [silkscreen] exclusion
#   rectangles in the --pin-rules file leave items out, and [frame] adds a jig
#   outline, holes and fiducials (see example_pin_rules.toml); run the result through
#   kicad-cli fp upgrade before committing it to a library
#   --print-pins           print the extracted pins instead of writing files
#   --fixture-config FILE  kitfg fixture config (the plate generator's); the sandwich
#                          is plate A: each pad is drilled at the plate-A hole of its
#                          pogo marker or [project] auto-annotation type (replacing
#                          --pad-drill), each other TestFixture_ marker gets an
#                          unplated hole of its plate-A entry; without it pads get
#                          --pad-drill and AlignmentPin markers 2.7 mm holes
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
#                          a pin_side putting every pin on one side, and the
#                          footprint's [silkscreen] exclusions and [frame];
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
- Key types: `Project`, `Plate`, `PCB`, `PlateAlignmentPins`, `Annotation`
- Supports `SimpleHole` and `CounterboreHole` operations
- `parse_annotations_table()` rejects any hole type but `SimpleHole`, `CounterboreHole` and `None`, a hole without a type and non-positive diameters; `load_config()` wraps `parse_config()` and raises `ConfigError` naming the file; `generate-kipart-input --fixture-config` uses it

### `kitfg.py` (Core Logic)
- Main processing functions for KiCad data extraction and 3D model generation
- Key functions:
  - `get_annotation_footprints()`: Extracts TestFixture_ footprints
  - `get_test_point_smd_pads()` / `get_tht_pads()`: Finds test points and through-hole pads
  - `get_unannotated()`: Identifies pads without annotations for auto-annotation
  - `render_plates()`: Generates 3D plate models with holes and embossing
  - `render_pressure_pin()`: Creates the pressure pin model

### `generate_kipart_input.py` (DUT Symbol and Footprint Generation)
- Entry point of `generate-kipart-input`: turns the open board into a KiPart CSV and a matching `.kicad_mod` footprint for a test-jig DUT part
- Key functions:
  - `extract_pcb_pins()`: Collects testable pads via `kitfg.get_all_testable_pads_with_footprints()` (a pad within 1 mm of `TestFixture_NoPin` is left out; pogo markers leave pads in) and numbers pins in sorted order (rails first, grounds last, then by pin name), taking the power role from the given `PinRules`
  - `build_uuid_mappings()`: Without unit tables, names one unit per schematic footprint from the UUIDs of its sheet path (`Unit-0a:07`); footprints without a symbol share `Unit-root`
  - `assign_configured_units()`: With `[[unit]]` tables (and no `--single-unit`), sets each pin's unit after numbering: power-role pins to `power_unit` when set, others to the first unit matching the footprint's sheet name; unmatched sheets or footprints missing from the saved board raise `UnitAssignmentError`, which `main()` reports before writing files
  - `write_kipart_csv()`: Writes the multi-unit KiPart CSV with type and side from the given `PinRules` (its `pin_side`, when set, for every pin; `--single-unit` always puts pins on the left), optionally naming every power-role pin by its net and hiding repeated `power_in` power pins; with configured units, rows are grouped in unit-table order, because KiPart numbers units by first appearance
  - `write_kicad_footprint()`: Writes THT pads, the board outline on F.Fab (and on F.SilkS and B.SilkS unless a `[frame]` marks the footprint as the jig) and the board's silkscreen, all placed relative to the board's grid origin (Place → Grid Origin; an unset grid origin is the page origin) with no mirroring, so every item keeps its source layer and lines up with the pads. Silkscreen items whose KiCad bounding box misses the board outline or touches a `[silkscreen]` exclusion area are left out, and the run prints each count per layer (there is no item listing). A `[frame]` adds `kicad_mod.frame_items()`: an Edge.Cuts rounded rectangle centred on the footprint origin (four lines, four arcs; a zero radius gives four lines), unnumbered NPTH pads for the holes and unnumbered SMD pads for the fiducials on that side's copper and mask, with the mask opening as `solder_mask_margin`. With a fixture config, `pad_drills()` gives each pad the plate-A hole of its pogo marker (`kitfg.PAD_ANNOTATION` within `PAD_MARKER_RADIUS_MM`) or `[project]` auto-annotation type and rejects a pogo marker with no pad, and `marker_holes()` gives every other marker its plate-A hole; both run in `main()` before any file is written, and marker holes become unnumbered NPTH pads through `kicad_mod.npth_hole()`, shared with the frame holes. The CSV and `--print-pins` keep page coordinates

### `kicad_mod.py` (Footprint File Writer)
- Writes the `.kicad_mod` itself as KiCad 9 format (`FORMAT_VERSION` 20241229) through a small s-expression writer: `Symbol` is a bare token, any other `str` is quoted and escaped. KicadModTree is not used, since its legacy `(module …)` output has no fill, text effects or knockout, and its strings are not escaped
- `SilkscreenWriter` turns kipy board items into footprint items: segments, arcs, circles, rectangles, polygons (arcs in outlines kept) and Beziers with stroke width, stroke type, fill and layer; text as `fp_text user` with font face, size (height first, as KiCad writes it), thickness, bold, italic, justification, mirror, angle, knockout and keep-upright (`unlocked`). Not copied: text boxes (counted and reported), rectangle corner radii, text underline and line spacing, which kipy 0.4.0 does not expose or kitfg does not need
- Check a change to the writer with `kicad-cli fp upgrade`: the round-trip test does this when kicad-cli is installed

### Silkscreen collection (`kitfg.py`)
- `get_silkscreen_items()`: F.SilkS and B.SilkS shapes and text from the board and from every footprint (graphics, free text and fields whose `Field.visible` is set). kipy gives footprint items in board coordinates. `${REFERENCE}` becomes the owning footprint's reference; other `${…}` variables go to `Board.expand_text_variables` in one call
- `select_silkscreen_items()`: drops items whose KiCad bounding box misses the board outline (off-board artwork such as logos parked beside the board is not DUT silkscreen; items straddling the edge stay), then items touching an exclusion area, counting each per layer. `board_outline_polygon()` turns `get_edge()`'s Y-negated ring into board coordinates snapped to 1 µm, since arc endpoints carry float noise; without a usable outline nothing is dropped as off-board and the writer prints a warning. One `Board.get_item_bounding_box` call serves both filters (about 0.3 s for 1700 items), falling back to one call per item when kipy's list skips items without a box; such items are kept

### `pin_rules.py` (Pin Classification Rules)
- `PinRules`: ordered `PinRule`s (regex `pattern`, KiPart `type`, optional `power` role `rail`/`ground`), plus optional `units` and `pin_side` (a `PinSide`, overriding every pin's derived side); `classify()` matches the net's last path segment with case-insensitive `re.search`, first match wins, and falls back to `passive` with no role; empty names, `NO_NET` pads and KiCad `unconnected-(…)` nets skip the rules and get the fallback
- `PinClassification`: derives side, numbering priority and clusterability from the type and power role
- `BUILTIN_PIN_RULES`: the defaults, only a ground-prefix rule and the `^\+.*v` rail rule, so every other net is `passive`; signal types come from a project's rules file. `example_pin_rules.toml` must load to an equal object (tested); its signal rules are commented-out examples
- `load_pin_rules()`: reads and validates a TOML file of `[[rule]]` tables, optional `[[unit]]` tables (`name`, `sheets` regexes) and top-level `power_unit` and `pin_side`, raising `PinRulesError` naming the file and the rule or unit number
- `[silkscreen]` and `[frame]` (both optional, so `example_pin_rules.toml` keeps them commented out; a test loads them uncommented) become `PinRules.silkscreen_exclusions` (`ExclusionArea`s: centre `position` and `size` in mm from the grid origin, board axes) and `PinRules.frame` (`Frame`: outline `size` and `corner_radius`, `FrameHole`s and `Fiducial`s in footprint coordinates); the loader rejects non-positive sizes and diameters, a corner radius over half the shorter side and a mask opening smaller than its copper, naming the table, entry number and key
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
- Annotation mappings (footprint types → hole operations per plate)

## Key Concepts

- **Annotations**: TestFixture_ footprints that define hole types for each plate
- **Auto-annotation**: Automatic detection and annotation of unannotated test points and THT pads
- **Multi-plate system**: Three-plate fixture with different hole operations per plate
- **Coordinate transformation**: Converts from KiCad nanometer coordinates to millimeter STEP models
- **Board outline embossing**: Creates recessed areas in plates A and B for PCB positioning