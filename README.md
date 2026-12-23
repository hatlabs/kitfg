# KiCad Test Fixture Generator

![Example output](https://github.com/hatlabs/kitfg/blob/main/ocp_screenshot.jpg?raw=true)

## Introduction

KiTFG is a Python script that generates bed-of-nails test fixture plates for KiCad projects. It uses the KiCad Python API to extract the board outline and test pin positions from a KiCad PCB file and generates solid modeling STEP files for 3D printing or CNC machining.

## Installation

TODO: Provide a more user-friendly installation process.

- Install [Pixi](https://pixi.sh/latest/).
- Clone this repository
- Run `pixi install` in the repository directory
- Start a new shell in the pixi environment: `pixi shell`
- Install the project in-place: `pip install -e .`
- Add the TestFixture.pretty footprint library to your KiCad, either as a global or project-specific library.

## Usage

Annotate your KiCad project using the footprints from the `TestFixture.pretty` library. Keep the PCB Editor open.
Make sure you have enabled the Python scripting API in th KiCad settings. Then, run the following command:

```shell
kitfg example_config.toml output
```

This will generate STEP files in the `output` directory. You can inspect the generated files in a 3D viewer like FreeCAD or any 3D printing software.

## KiCad Symbol and Footprint Generation

KiTFG includes a tool to generate both multi-unit KiCad symbols and matching footprints from your PCB. This creates the components needed for designing test jig fixture schematics, where a HALSPA tester board connects to the DUT (Device Under Test) through planned jumper wiring and additional circuitry.

### Prerequisites

- Install KiPart: `pip install kipart`
- Ensure KiCad PCB Editor is open with your target project
- Python scripting API must be enabled in KiCad settings

### Basic Usage

Generate both a CSV file for KiPart and a matching footprint:

```shell
generate-kipart-input my_pcb
```

This creates two files:
- `my_pcb.csv` - KiPart-compatible symbol data
- `my_pcb.kicad_mod` - Footprint with THT pads (`--pad-drill` drill, default 1.0 mm, or the fixture config's plate A hole with `--fixture-config`; `--pad-size` copper, default 1.6 mm) at each test point location

### Creating the Complete Workflow

1. **Generate the base files:**
   ```shell
   generate-kipart-input my_dut
   ```

2. **Customize the symbol data:**
   ```shell
   cp my_dut.csv my_dut_customized.csv
   # Edit my_dut_customized.csv as needed
   ```

3. **Generate the symbol:**
   ```shell
   kipart my_dut_customized.csv
   ```

4. **Use in your test jig schematic:**
   - Import the generated `.kicad_sym` file into your symbol library
   - Add the `.kicad_mod` footprint to your footprint library
   - Design your test fixture schematic using both components

### Advanced Options

Specify a custom symbol name:

```shell
generate-kipart-input my_pcb --symbol-name "MyCustomPCB"
```

Name every power pin by its net instead of `REF:NET`, and hide all but the first `power_in` pin of each power net:

```shell
generate-kipart-input my_pcb --cluster-power
```

KiCad connects hidden `power_in` pins to the global net of the same name, not to the visible pin's wire. A DUT rail named `+5V` would then be joined to the adapter's own `+5V` around any switch or current limiter, with no ERC or DRC error. Use this option only for parts whose rails are meant to join the adapter's same-named nets; leave it off for DUT parts.

Every pin whose net has a power role, rail or ground, is named by its net whatever its type, so a rail typed `power_out` shows as `+12V` rather than `J3:+12V`. Only `power_in` pins are hidden, since KiCad joins hidden pins to a same-named global net only for `power_in`; repeated power pins of any other type all stay visible. The [pin classification rules](#pin-classification-rules) therefore decide which pins are hidden and joined to same-named global nets; a broad `power_in` rail rule can hide DUT pins you meant to keep separate. Power rules also set pin numbering, with rails first and grounds last, and the footprint's pad numbers follow the pin numbers. Adding, removing or changing a power rule therefore renumbers the pins and pads of a regenerated part.

Put every pin on the left side of a single unit named after the symbol, instead of one unit per schematic footprint or the rules file's [units](#symbol-units), and keep the CSV row order when building the symbol. The rules file's [`pin_side`](#pin-classification-rules) is ignored too. Use this for DUT parts:

```shell
generate-kipart-input my_pcb --single-unit
kipart my_pcb.csv -s row -o my_pcb.kicad_sym
```

Preview the extracted pins without generating files:

```shell
generate-kipart-input my_pcb --print-pins
```

By default, every plated through-hole pad (except those of `MountingHole_*` footprints) and every SMD pad of a bottom-side `TestPoint_*` footprint becomes a pin. Three options narrow the selection:

- `--side {front,back}`: keep only plated through-hole pads of footprints placed on that side. Bottom-side SMD test points are unaffected; plated through-hole test points are filtered like any other pad, by `--side` and by `--min-drill`.
- `--no-test-points`: leave out the SMD test point pads.
- `--min-drill MM`: leave out plated through-hole pads with a drill smaller than `MM`, such as thermal vias in a module's ground pad or fine-pitch connector pins. Oval drills are compared by their smaller dimension.

For example, to take only the connectors on the bottom side of a board:

```shell
generate-kipart-input my_pcb --side back --no-test-points
```

To skip pads too small for a pogo pin:

```shell
generate-kipart-input my_pcb --min-drill 0.5
```

### Pin Classification Rules

Each pin's KiPart type, and whether its net is a power rail or a ground, comes from an ordered list of rules matched against the net name. Without `--pin-rules`, two built-in power rules are used: nets starting with a ground name such as `GND`, `AGND` or `VSS` become `power_in` grounds, and nets starting with `+` and containing `V`, such as `+3V3` or `+5V_USB`, become `power_in` rails. Every other pin is `passive`. Signal types such as `input`, `output` and `bidirectional` come only from a project's rules file. To write one, copy [`example_pin_rules.toml`](example_pin_rules.toml), which holds the two built-in power rules and commented-out signal rules to adapt, edit the copy and pass it:

```shell
generate-kipart-input my_pcb --pin-rules my_pcb_pin_rules.toml
```

The file replaces the built-in rules entirely; it does not add to them. It holds one or more `[[rule]]` tables:

```toml
[[rule]]
pattern = '^PICO_3V3$'
type = "power_in"
power = "rail"

[[rule]]
pattern = '^P\d+r\d+$'
type = "bidirectional"
```

- `pattern`: a Python regular expression, matched with `re.search`, case-insensitively, against the last `/`-separated segment of the net name (`/Pico/P1r00` is matched as `P1r00`). A plain word matches anywhere in the name; anchor with `^` and `$` to match whole names. Single-quoted TOML strings need no backslash escaping.
- `type`: one of `input`, `output`, `bidirectional`, `tri_state`, `passive`, `free`, `unspecified`, `power_in`, `power_out`, `open_collector`, `open_emitter`, `no_connect`. KiPart's aliases, such as `pwr`, are not accepted.
- `power` (optional): `rail` or `ground`. Rails go on the top side and are numbered first, grounds go on the bottom and are numbered last, and all other pins go on the left and are numbered in between. A top-level `pin_side` overrides these sides; `--single-unit` still puts every pin on the left.

Rules are tried in order and the first match wins, so put specific rules such as `^PICO_3V3_EN$` above broad ones such as `3V3`. A net that matches no rule, an empty net name, a pad with no net and a net KiCad names `unconnected-(…)` for an unused schematic pin each give a `passive` pin on the left with no power role. The rules are not tried for the last three, so a rule such as `3V3` cannot make an unused `3V3` pin a rail. A rule with `type = "power_in"` and no `power` is allowed, but its pins are treated as signals for side, numbering and `--cluster-power`. See the warning under `--cluster-power` above about how power rules change pin numbering and clustering.

To put every pin on one side of its unit, set the optional top-level `pin_side` to `left`, `right`, `top` or `bottom`. It applies with or without [unit tables](#symbol-units) and changes only the side: pin numbers, pad numbers, types, units and `--cluster-power` stay as they are. TOML attaches a key written after a table to that table, so put `pin_side` above the first table; written below one, it is reported as an unknown key of that table. `--single-unit` ignores it.

```toml
pin_side = "right"

[[rule]]
pattern = '^GND'
type = "power_in"
power = "ground"
```

The file is checked before KiCad is contacted. A file that cannot be read, is not valid TOML, has no rules, has a top-level key other than `rule`, `unit`, `power_unit` and `pin_side`, has a `pin_side` other than `left`, `right`, `top` or `bottom`, or has a rule with a missing or unknown key, a non-string value, an invalid pattern, or an unknown `type` or `power` stops the run with an error naming the file and the rule number, and nothing is written.

`scripts/merge_csv_mappings.py` keeps the old CSV's unit, side and type for every pin it matches by name, so after a merge a rule change reaches only the pins that are new in the regenerated CSV. To name units without a merge, define them in the rules file ([Symbol Units](#symbol-units)).

### Symbol Units

Without unit tables, every footprint with testable pads becomes its own unit, named from the UUIDs of its sheet path (`Unit-1c:23`). The rules file can instead say which schematic sheets go into which unit:

```toml
power_unit = "POWER"

[[rule]]
pattern = '^GND'
type = "power_in"
power = "ground"

[[unit]]
name = "POWER"

[[unit]]
name = "CTRL"
sheets = ['^/Control Header/$']

[[unit]]
name = "CSA"
sheets = ['^/Current Sense/']
```

- `name`: the unit name, unique in the file.
- `sheets`: Python regular expressions, matched with `re.search`, case-insensitively, against the sheet of the pad's footprint as KiCad names it: `/` for the root sheet, `/Current Sense/INA199 1/` for a nested sheet. Every sheet name contains `/`, so anchor patterns: `^/$` matches only the root sheet, `^/Current Sense/` covers every instance below that sheet, and `^$` matches footprints that are not from the schematic, shown as `(no sheet)` in errors. A pad goes into the first unit, in file order, with a matching expression.
- `power_unit` (optional): the name of one of the units. Every pin whose rule gives it a power role (`rail` or `ground`) goes there, whatever its sheet, and `--cluster-power` works as before. Only this unit may leave out `sheets`. TOML attaches a key written after a table to that table, so put `power_unit` above the first `[[rule]]`. Without `power_unit`, power pins go into their sheet's unit.

The order of the unit tables sets the unit numbers in the symbol. One sheet goes into one unit; a sheet cannot be split between units. Unit tables change only unit names and order: pin numbers, and so the footprint's pad numbers, are the same with and without them.

kipy does not give sheet names, so they are read from the saved board file, matched to the open board's footprints by their symbol path. Save the board in KiCad before generating. The run stops without writing files when a footprint of the open board is not in the saved file, and when pins lie on a sheet that no unit matches; the error lists each unmatched sheet with a footprint on it, so a new sheet is never put into a unit silently. It also stops when a unit table gets no pins, including a `power_unit` with no power pins, since KiPart would leave that unit out and renumber every unit after it. `--single-unit` ignores the unit tables and does not read the board file.

### Customizing the Generated CSV

The generated CSV file is typically a starting point that requires manual editing for optimal results. Copy the output file and customize it:

**Common modifications include:**

- **Rename units**: Change auto-generated unit names (e.g., `Unit-0a:07`) to meaningful names like `Power`, `Digital_IO`, `Analog`, `USB_Interface`
- **Merge units**: Combine related pins from different hierarchical sheets into logical functional groups
- **Remove unnecessary pins**: Delete test points, unused pads, or pins not needed in the test fixture schematic
- **Adjust pin sides**: Move pins to appropriate symbol sides (`left`, `right`, `top`, `bottom`) based on signal flow and schematic clarity
- **Refine pin types**: Set types such as `input`, `output` and `bidirectional` on the pins generated as `passive` to match actual circuit function; to get the right types on every regeneration, write [pin classification rules](#pin-classification-rules) instead

**Example unit reorganization:**
```csv
Power_Supply,    1, J1:+24V,           top,    power_in
Power_Supply,    2, J1:GND,            bottom, power_in
Digital_Comms,   3, J2:CAN_H,          left,   bidirectional
Digital_Comms,   4, J2:CAN_L,          left,   bidirectional
Analog_Sensors,  5, TP1:Temp_Sense,    right,  input
```

This customization ensures the symbol accurately represents the DUT's functional interfaces for test jig design.

### Output Format

The tool generates a KiPart-compatible CSV with the following initial features:

- **Multi-unit symbols**: Each footprint becomes a symbol unit with UUID-based naming (e.g., `Unit-0a:07`), unless the rules file maps sheets to [named units](#symbol-units)
- **Smart pin naming**: Uses `REF:NET` format (footprint reference + net name) with spaces replaced by underscores; with `--cluster-power`, power pins use the net name alone
- **Rule-based pin classification**: Each pin's type and power role come from the first [pin classification rule](#pin-classification-rules) that matches the last segment of its net name (`/Power/EN` is matched as `EN`); pins matching no rule are `passive`, so without `--pin-rules` every pin that is not a rail or a ground is `passive`
- **Pin positioning**: Power rails on top, grounds on the bottom, other pins on the left. The built-in rules treat nets starting with `+` and containing `V` (`+3V3`, `+5V`) as rails and nets starting with a ground name such as `GND`, `AGND` or `VSS` as grounds

### Footprint Details

The generated `.kicad_mod` footprint includes:
- **Round THT pads**: `--pad-size` copper (default 1.6 mm), drilled at `--pad-drill` (default 1.0 mm) or, with `--fixture-config`, at the plate A hole (see [Sandwich holes from the fixture config](#sandwich-holes-from-the-fixture-config))
- **Exact positioning**: Pads placed at the precise locations of testable pads from your PCB
- **Pin numbering**: Matches the symbol pin numbering for consistency
- **Board outline**: PCB outline from the Edge.Cuts layer on F.Fab, F.SilkS and B.SilkS, so a sandwich adapter shows where the DUT sits. A footprint with a `[frame]` is the jig itself and gets the outline on F.Fab only
- **Silkscreen**: the board's F.SilkS and B.SilkS (board graphics and text, footprint graphics and visible text) on the same layers, so a sandwich adapter shows the DUT's markings. Silkscreen that lies entirely off the board outline is dropped
- **Origin**: every item is placed relative to the board's grid origin, unmirrored, like the pads
- **Fixture holes**: pad drills and unplated marker holes from the fixture config (see [Sandwich holes from the fixture config](#sandwich-holes-from-the-fixture-config))

This footprint represents the physical interface points on your DUT for test probe connections, complete with the actual PCB shape for proper placement visualization.

#### Silkscreen exclusion and jig frame

Two optional tables in the `--pin-rules` file shape the footprint for a sandwich adapter (see the commented examples in [`example_pin_rules.toml`](example_pin_rules.toml)):

- `[[silkscreen.exclude]]` rectangles (`position` is the centre, `size` the width and height, in mm from the grid origin) drop every silkscreen item whose bounding box touches them. The tester board's file uses one to keep only the markings around its edge headers. The run prints how many items each layer lost, both off the board and through exclusion areas.
- `[frame]` adds a jig frame: an Edge.Cuts rounded rectangle (`size`, `corner_radius`) centred on the footprint origin, unplated holes (`[[frame.hole]]`: `diameter`, `position`) and fiducials (`[[frame.fiducial]]`: `copper_diameter`, `mask_diameter`, `side`, `position`). Positions are footprint coordinates. For a footprint placed flipped on the adapter's back at 180°, a footprint point (x, y) lands at (−x, y) on the adapter, and a `back` fiducial ends up on its front copper.

#### Sandwich holes from the fixture config

On a sandwich adapter the adapter board is fixture plate A, so `--fixture-config FILE` takes every hole of the DUT footprint from the plate A (first) entry of an `[annotations]` table in the same config file the plate generator reads:

- Each pad is drilled at the plate A hole of the pogo marker (`TestFixture_P50`, `_P75`, `_P100`) within 1 mm of it, or else of `[project]` `test_point_auto_annotation_type` (SMD test points) or `tht_pad_auto_annotation_type` (plated through-hole pads). This replaces `--pad-drill`. A pad whose annotation gives no plate A hole, a drill that is not smaller than `--pad-size`, or a pogo marker with no selected pad within 1 mm (the plates would drill a probe hole there) stops the run.
- Each other `TestFixture_` marker gets an unplated hole of its plate A entry at the marker's position relative to the grid origin, such as 2.7 mm for an alignment pin's M2.5 screw. `None` gives no hole, as for a pressure pin.

A `CounterboreHole` gives its through hole (`diameter_mm`); any type other than `SimpleHole`, `CounterboreHole` and `None`, a `diameter_mm` that is not positive, or a marker on the board without an entry stops the run before any file is written.

A pad within 1 mm of `TestFixture_NoPin` is left out of the symbol and the footprint. A pad under a pogo marker is a pin like any other.

Without `--fixture-config`, every pad gets `--pad-drill` and each `TestFixture_AlignmentPin_*` marker a 2.7 mm hole. Plate alignment pins are placed from `[plate_alignment_pins]`, not from markers, so they add no holes; on a HALSPA adapter the pillar holes come from the HALSPA footprint's `[frame]`.

### How It Works

The tool extracts all testable pads from your PCB, groups them by hierarchical sheet path, and creates both a structured symbol representation and a matching physical footprint. It uses the same pad extraction logic as the test fixture generator, ensuring complete consistency between your test fixtures, schematic symbols, and physical footprints.

## Starting a HALSPA Sandwich Board

`init-sandwich` creates the `.kicad_pcb` of a HALSPA sandwich project from its schematic. The new board holds two footprints at the grid origin, each linked to its schematic symbol: HALSPA on the back side, rotated 180°, so that it mates with the HALSPA board from below, and the DUT on the front side. It also gets 4 copper layers, A3 paper with the grid origin at the page centre, and one front silkscreen label 95 mm below the origin, built from the two footprint names: `halmet_v2.0.0` and `halspa_v0.5.0` give `HALMET v2.0.0 · HALSPA v0.5.0`.

### Prerequisites

- KiCad installed. The command runs `kicad-cli` to read the schematic, and writes the board with KiCad's bundled Python, which has `pcbnew`. On macOS both are found inside `/Applications/KiCad/KiCad.app`; on Linux `kicad-cli` must be on `PATH` and `/usr/bin/python3` must be able to `import pcbnew`.
- The footprint libraries of both symbols in the project's `fp-lib-table` or in KiCad's global one. `${VAR}` in a library path is taken from the environment, then from KiCad's Configure Paths settings.
- No board yet, or an empty one. A board holding anything KiCad does not write into a new board, such as a footprint, drawing, track, image or custom stackup, is never overwritten.

### Usage

```shell
init-sandwich path/to/MyDUT-HALSPA-sandwich.kicad_pro   # or the directory holding it
```

The HALSPA symbol is the one whose footprint name starts with `halspa`; the DUT is the other symbol with the most pins, so solder jumpers and mounting holes are never picked. The command stops without writing anything when either choice is missing or ambiguous, and lists the components it found.

- `--halspa REF`, `--dut REF`: choose the symbols by reference instead
- `--label TEXT`: replace the silkscreen label
- `--kicad-python PATH`: the Python interpreter that can import `pcbnew`, when KiCad is not at its standard location

Then open the board in KiCad and run Tools → Update PCB from Schematic. It keeps both footprints where they are and adds the nets and the remaining footprints (solder jumpers, mounting holes, logo).
