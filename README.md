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
- `my_pcb.kicad_mod` - Footprint with THT pads (1.0mm drill, 1.6mm copper) at each test point location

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

Name power pins by their net and hide all but the first pin of each power net:

```shell
generate-kipart-input my_pcb --cluster-power
```

KiCad connects hidden `power_in` pins to the global net of the same name, not to the visible pin's wire. A DUT rail named `+5V` would then be joined to the adapter's own `+5V` around any switch or current limiter, with no ERC or DRC error. Use this option only for parts whose rails are meant to join the adapter's same-named nets; leave it off for DUT parts.

Put every pin on the left side of a single unit named after the symbol, instead of one unit per hierarchical sheet, and keep the CSV row order when building the symbol. Use this for DUT parts:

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

### Customizing the Generated CSV

The generated CSV file is typically a starting point that requires manual editing for optimal results. Copy the output file and customize it:

**Common modifications include:**

- **Rename units**: Change auto-generated unit names (e.g., `Unit-0a:07`) to meaningful names like `Power`, `Digital_IO`, `Analog`, `USB_Interface`
- **Merge units**: Combine related pins from different hierarchical sheets into logical functional groups
- **Remove unnecessary pins**: Delete test points, unused pads, or pins not needed in the test fixture schematic
- **Adjust pin sides**: Move pins to appropriate symbol sides (`left`, `right`, `top`, `bottom`) based on signal flow and schematic clarity
- **Refine pin types**: Correct auto-detected types (`input`, `output`, `bidirectional`, `power_in`, `unspecified`) to match actual circuit function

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

- **Multi-unit symbols**: Each hierarchical sheet becomes a symbol unit with UUID-based naming (e.g., `Unit-0a:07`)
- **Smart pin naming**: Uses `REF:NET` format (footprint reference + net name) with spaces replaced by underscores
- **Automatic pin classification**: Pins are classified as input, output, bidirectional, or power from the last segment of the net name (`/Power/EN` is classified as `EN`)
- **Pin positioning**: Voltage rails (`+3V3`, `+5V`) on top, ground nets on the bottom, signals on the left

### Footprint Details

The generated `.kicad_mod` footprint includes:
- **Round THT pads**: 1.0mm drill diameter, 1.6mm copper diameter
- **Exact positioning**: Pads placed at the precise locations of testable pads from your PCB
- **Pin numbering**: Matches the symbol pin numbering for consistency
- **Board outline**: PCB outline from Edge.Cuts layer replicated on F.Fab layer for visual reference

This footprint represents the physical interface points on your DUT for test probe connections, complete with the actual PCB shape for proper placement visualization.

### How It Works

The tool extracts all testable pads from your PCB, groups them by hierarchical sheet path, and creates both a structured symbol representation and a matching physical footprint. It uses the same pad extraction logic as the test fixture generator, ensuring complete consistency between your test fixtures, schematic symbols, and physical footprints.
