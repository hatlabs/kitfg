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

## KiCad Symbol Generation

KiTFG also includes a tool to generate multi-unit KiCad symbols from your PCB using [KiPart](https://github.com/xesscorp/KiPart). This creates schematic symbols representing your DUT (Device Under Test) for designing test jig fixture schematics, where a HALSPA tester board connects to the DUT through planned jumper wiring and additional circuitry.

### Prerequisites

- Install KiPart: `pip install kipart`
- Ensure KiCad PCB Editor is open with your target project
- Python scripting API must be enabled in KiCad settings

### Basic Usage

Generate a CSV file suitable for KiPart:

```shell
generate-kipart-input output.csv
```

Copy and customize the generated CSV for your specific needs:

```shell
cp output.csv my_pcb_symbol.csv
# Edit my_pcb_symbol.csv as needed
```

Then use KiPart to create the symbol:

```shell
kipart my_pcb_symbol.csv
```

This will create a `.kicad_sym` file containing a multi-unit symbol for use in test jig fixture schematics.

### Advanced Options

Specify a custom symbol name:

```shell
generate-kipart-input output.csv --symbol-name "MyCustomPCB"
```

Preview the extracted pins without generating a file:

```shell
generate-kipart-input output.csv --print-pins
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
- **Automatic pin classification**: Pins are classified as input, output, bidirectional, or power based on net name patterns
- **Pin positioning**: Power pins on top/bottom, signals on left, with intelligent grouping

### How It Works

The tool extracts all testable pads from your PCB, groups them by hierarchical sheet path, and creates a structured symbol representation. It uses the same pad extraction logic as the test fixture generator, ensuring consistency between your test fixtures and schematic symbols.
