"""Create a HALSPA sandwich's .kicad_pcb holding its two main footprints.

The schematic is read through `kicad-cli sch export netlist`; the board is
written by `kicad_board_writer.py`, run with KiCad's bundled Python, because
pcbnew is not importable from kitfg's environment.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Union

# Unlike sheet_names.py, bare atoms are kept: the netlist is read as a tree.
_TOKEN = re.compile(
    r'\(\s*([^\s()"]*)|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+)', re.DOTALL
)
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_VARIABLE = re.compile(r"\$\{([^}]*)\}")
_VERSIONED_NAME = re.compile(r"(.+)_v(\d.*)")

HALSPA_PREFIX = "halspa"

COPPER_LAYERS = 4
PAPER = "A3"
A3_CENTRE_MM = (210.0, 148.5)
"""The grid origin and both footprints go to the centre of the A3 page."""

LABEL_OFFSET_MM = (0.0, 95.0)
"""The frame strip's row of holes and fiducials, below the origin."""
LABEL_SIZE_MM = 2.0
LABEL_THICKNESS_MM = 0.4

Node = list[Union[str, "Node"]]


KICAD_CLI_CANDIDATES = (Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"),)
KICAD_PYTHON_CANDIDATES = (
    Path(
        "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework"
        "/Versions/Current/bin/python3"
    ),
    Path("/usr/bin/python3"),
)
WRITER = Path(__file__).with_name("kicad_board_writer.py")
WRITER_ERROR_PREFIX = "kicad_board_writer error: "

_EMPTY_BOARD_ITEMS = frozenset(
    {
        "version",
        "generator",
        "generator_version",
        "general",
        "paper",
        "layers",
        "setup",
        "net",
        "embedded_fonts",
        "embedded_files",
    }
)
"""Top-level items KiCad writes into a new board; any other item is work on the board."""


class InitSandwichError(Exception):
    """The sandwich board cannot be created; nothing was written."""


@dataclass(frozen=True)
class Component:
    ref: str
    value: str
    footprint: str
    sheet_names: str
    sheet_tstamps: str
    sheetfile: str
    tstamps: tuple[str, ...]
    pin_count: int

    def describe(self) -> str:
        return f"{self.ref} ({self.footprint or 'no footprint'})"


def _parse(text: str) -> Node:
    root: Node = []
    stack: list[Node] = [root]
    for match in _TOKEN.finditer(text):
        head, close, string, atom = match.groups()
        if close is not None:
            if len(stack) == 1:
                raise InitSandwichError("malformed netlist: unbalanced ')'")
            stack.pop()
        elif head is not None:
            node: Node = [head]
            stack[-1].append(node)
            stack.append(node)
        elif string is not None:
            stack[-1].append(_ESCAPE.sub(r"\1", string))
        else:
            stack[-1].append(atom)
    if len(stack) != 1:
        raise InitSandwichError("malformed netlist: unclosed '('")
    return root


def _children(node: Node, head: str) -> list[Node]:
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == head]


def _child(node: Node, head: str) -> Node | None:
    found = _children(node, head)
    return found[0] if found else None


def _strings(node: Node | None) -> list[str]:
    if node is None:
        return []
    return [c for c in node[1:] if isinstance(c, str)]


def _string(node: Node, head: str) -> str:
    values = _strings(_child(node, head))
    return values[0] if values else ""


def _property(comp: Node, name: str) -> str:
    for prop in _children(comp, "property"):
        if _string(prop, "name") == name:
            return _string(prop, "value")
    return ""


def _pin_count(comp: Node) -> int:
    numbers = {
        _string(pin, "num")
        for units in _children(comp, "units")
        for unit in _children(units, "unit")
        for pins in _children(unit, "pins")
        for pin in _children(pins, "pin")
    }
    return len(numbers)


def parse_netlist(text: str) -> list[Component]:
    """Read the components of a kicadsexpr netlist (`kicad-cli sch export netlist`)."""
    roots = _children([""] + _parse(text), "export")
    section = _child(roots[0], "components") if roots else None
    comps = _children(section, "comp") if section is not None else []
    if not comps:
        raise InitSandwichError("netlist holds no components")

    result = []
    for comp in comps:
        sheetpath = _child(comp, "sheetpath")
        result.append(
            Component(
                ref=_string(comp, "ref"),
                value=_string(comp, "value"),
                footprint=_string(comp, "footprint"),
                sheet_names=_string(sheetpath, "names") if sheetpath else "/",
                sheet_tstamps=_string(sheetpath, "tstamps") if sheetpath else "/",
                sheetfile=_property(comp, "Sheetfile"),
                tstamps=tuple(_strings(_child(comp, "tstamps"))),
                pin_count=_pin_count(comp),
            )
        )
    return result


def footprint_path(comp: Component) -> str:
    """The symbol path KiCad links a footprint to: the sheet path and the first unit's UUID."""
    if not comp.tstamps:
        raise InitSandwichError(f"{comp.ref} has no symbol UUID in the netlist")
    return comp.sheet_tstamps.rstrip("/") + "/" + comp.tstamps[0]


def _footprint_name(comp: Component) -> str:
    return comp.footprint.split(":", 1)[-1]


def _listing(comps: list[Component]) -> str:
    return ", ".join(c.describe() for c in comps) or "none"


def _by_ref(comps: list[Component], ref: str, option: str) -> Component:
    for comp in comps:
        if comp.ref == ref:
            return comp
    raise InitSandwichError(
        f"{option} {ref}: no such component; components found: {_listing(comps)}"
    )


def select_components(
    comps: list[Component], halspa_ref: str | None = None, dut_ref: str | None = None
) -> tuple[Component, Component]:
    """Pick the HALSPA and DUT components, returned in that order."""
    halspa_like = [
        c for c in comps if _footprint_name(c).lower().startswith(HALSPA_PREFIX)
    ]

    if halspa_ref is not None:
        halspa = _by_ref(comps, halspa_ref, "--halspa")
    elif len(halspa_like) == 1:
        halspa = halspa_like[0]
    elif not halspa_like:
        raise InitSandwichError(
            f"no component has a footprint named {HALSPA_PREFIX}*; "
            f"components found: {_listing(comps)}"
        )
    else:
        raise InitSandwichError(
            f"several HALSPA components: {_listing(halspa_like)}; choose one with --halspa"
        )

    if dut_ref is not None:
        dut = _by_ref(comps, dut_ref, "--dut")
    else:
        candidates = [
            c
            for c in comps
            if c.footprint and c is not halspa and c not in halspa_like
        ]
        if not candidates:
            raise InitSandwichError(
                f"no DUT candidate besides {halspa.ref}; components found: {_listing(comps)}"
            )
        most = max(c.pin_count for c in candidates)
        top = [c for c in candidates if c.pin_count == most]
        if len(top) > 1:
            raise InitSandwichError(
                f"several DUT candidates with {most} pins: {_listing(top)}; "
                "choose one with --dut"
            )
        dut = top[0]

    if dut.ref == halspa.ref:
        raise InitSandwichError(f"{dut.ref} cannot be both the HALSPA and the DUT")
    return halspa, dut


def _display_name(comp: Component) -> str:
    """`halser_v1.0.1` as `HALSER v1.0.1`; a name without a version is kept as it is."""
    name = _footprint_name(comp)
    match = _VERSIONED_NAME.fullmatch(name)
    return f"{match[1].upper()} v{match[2]}" if match else name


def label_text(dut: Component, halspa: Component) -> str:
    """The default label, from the footprints, which the board's geometry fits."""
    return f"{_display_name(dut)} · {_display_name(halspa)}"


def parse_lib_table(text: str) -> dict[str, str]:
    """Map each library name in an fp-lib-table to its URI."""
    try:
        tree = _parse(text)
    except InitSandwichError as e:
        raise InitSandwichError(f"malformed fp-lib-table: {e}") from e
    libs: dict[str, str] = {}
    for table in tree:
        if isinstance(table, list):
            for lib in _children(table, "lib"):
                libs.setdefault(_string(lib, "name"), _string(lib, "uri"))
    return libs


def kicad_config_dir(env: Mapping[str, str] | None = None) -> Path:
    """KiCad's per-version config directory, the newest version present."""
    env = os.environ if env is None else env
    if "KICAD_CONFIG_HOME" in env:
        root = Path(env["KICAD_CONFIG_HOME"])
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Preferences" / "kicad"
    else:
        root = Path(env.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kicad"

    def version(path: Path) -> tuple[int, ...]:
        return tuple(int(part) for part in path.name.split("."))

    versions = [
        p for p in root.glob("*") if p.is_dir() and re.fullmatch(r"\d+(\.\d+)*", p.name)
    ]
    if not versions:
        raise InitSandwichError(f"no KiCad configuration found in {root}")
    return max(versions, key=version)


def _kicad_common_vars(config_dir: Path) -> dict[str, str]:
    path = config_dir / "kicad_common.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise InitSandwichError(f"{path}: cannot read: {e}") from e
    variables = ((data.get("environment") or {}).get("vars")) or {}
    return {str(k): str(v) for k, v in variables.items()}


def resolve_library(
    name: str,
    project_dir: Path,
    config_dir: Path,
    env: Mapping[str, str] | None = None,
) -> Path:
    """The directory of footprint library `name`, from the project's table, then the global one."""
    env = os.environ if env is None else env
    tables = [project_dir / "fp-lib-table", config_dir / "fp-lib-table"]
    uri = None
    for table in tables:
        if table.is_file():
            libs = parse_lib_table(table.read_text(encoding="utf-8"))
            if name in libs:
                uri = libs[name]
                break
    if uri is None:
        searched = ", ".join(str(t) for t in tables)
        raise InitSandwichError(f"footprint library {name} not found in {searched}")

    variables = {**_kicad_common_vars(config_dir), **env, "KIPRJMOD": str(project_dir)}
    unset = [v for v in _VARIABLE.findall(uri) if v not in variables]
    if unset:
        raise InitSandwichError(
            f"footprint library {name} ({uri}): variable {', '.join(unset)} is not set "
            "in the environment or in KiCad's kicad_common.json; KiCad's built-in path "
            "variables, such as KICAD10_3RD_PARTY, must be exported in the environment"
        )
    path = Path(_VARIABLE.sub(lambda m: variables[m.group(1)], uri))
    if not path.is_dir():
        raise InitSandwichError(f"footprint library {name}: {path} is not a directory")
    return path


def _footprint_spec(
    comp: Component,
    project_dir: Path,
    config_dir: Path,
    env: Mapping[str, str] | None,
    back: bool,
) -> dict[str, Any]:
    library, sep, name = comp.footprint.partition(":")
    if not sep or not library or not name:
        raise InitSandwichError(
            f"{comp.ref}: footprint {comp.footprint!r} has no library nickname"
        )
    library_dir = resolve_library(library, project_dir, config_dir, env)
    if not (library_dir / f"{name}.kicad_mod").is_file():
        raise InitSandwichError(
            f"{comp.ref}: {library_dir / (name + '.kicad_mod')} does not exist"
        )
    return {
        "ref": comp.ref,
        "value": comp.value,
        "library": library,
        "library_dir": str(library_dir),
        "name": name,
        "path": footprint_path(comp),
        "sheetname": comp.sheet_names,
        "sheetfile": comp.sheetfile,
        "back": back,
        "orientation_deg": 180.0 if back else 0.0,
    }


def build_spec(
    halspa: Component,
    dut: Component,
    project_dir: Path,
    config_dir: Path,
    env: Mapping[str, str] | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """The placement spec the board writer reads, as JSON-ready data."""
    return {
        "copper_layers": COPPER_LAYERS,
        "paper": PAPER,
        "origin_mm": list(A3_CENTRE_MM),
        "footprints": [
            _footprint_spec(halspa, project_dir, config_dir, env, back=True),
            _footprint_spec(dut, project_dir, config_dir, env, back=False),
        ],
        "label": {
            "text": label if label is not None else label_text(dut, halspa),
            "offset_mm": list(LABEL_OFFSET_MM),
            "size_mm": LABEL_SIZE_MM,
            "thickness_mm": LABEL_THICKNESS_MM,
        },
    }


def find_tool(
    override: str | None,
    on_path: str | None,
    candidates: Sequence[Path],
    what: str,
    option: str | None,
) -> Path:
    """An executable: the override, else `on_path` from PATH, else the first existing candidate."""
    if override is not None:
        path = Path(override)
        if not (path.is_file() and os.access(path, os.X_OK)):
            raise InitSandwichError(f"{option} {override}: not an executable file")
        return path
    tried = []
    if on_path is not None:
        found = shutil.which(on_path)
        if found:
            return Path(found)
        tried.append(f"{on_path} on PATH")
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        tried.append(str(candidate))
    hint = f"; give its path with {option}" if option else ""
    raise InitSandwichError(f"{what} not found; tried {', '.join(tried)}{hint}")


def _temporary_directory(prefix: str, parent: Path | None) -> tempfile.TemporaryDirectory[str]:
    try:
        return tempfile.TemporaryDirectory(prefix=prefix, dir=parent)
    except OSError as e:
        raise InitSandwichError(f"cannot create a temporary directory: {e}") from e


def export_netlist(kicad_cli: Path, schematic: Path) -> str:
    """The schematic's netlist in kicadsexpr format, as `kicad-cli` exports it."""
    with _temporary_directory("kitfg-netlist-", None) as tmp:
        out = Path(tmp) / "netlist.net"
        try:
            result = subprocess.run(
                [str(kicad_cli), "sch", "export", "netlist", "-o", str(out), str(schematic)],
                capture_output=True,
                text=True,
            )
        except OSError as e:
            raise InitSandwichError(f"cannot run kicad-cli ({kicad_cli}): {e}") from e
        if result.returncode != 0 or not out.is_file():
            # kicad-cli prints Fontconfig warnings on stderr; keep only the tail.
            detail = "\n".join((result.stderr + result.stdout).strip().splitlines()[-5:])
            raise InitSandwichError(f"kicad-cli failed to export the netlist of {schematic}: {detail}")
        return out.read_text(encoding="utf-8")


def board_contents(board: Path) -> dict[str, int]:
    """Count the board's top-level items that a new board does not have, and a stackup."""
    if not board.exists():
        return {}
    try:
        text = board.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise InitSandwichError(f"{board}: cannot read board file: {e}") from e
    counts: dict[str, int] = {}
    depth = 0
    top = ""
    for match in _TOKEN.finditer(text):
        head, close = match.group(1), match.group(2)
        if close is not None:
            depth -= 1
        elif head is not None:
            depth += 1
            if depth == 2:
                top = head
                kind = None if head in _EMPTY_BOARD_ITEMS else head
            else:
                kind = "stackup" if depth == 3 and top == "setup" and head == "stackup" else None
            if kind is not None:
                counts[kind] = counts.get(kind, 0) + 1
    return counts


def _describe_contents(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {kind}" for kind, n in counts.items())


def _project_file(project: Path) -> Path:
    if project.is_dir():
        found = sorted(project.glob("*.kicad_pro"))
        if len(found) != 1:
            raise InitSandwichError(
                f"{project}: expected one .kicad_pro file, found {len(found)} .kicad_pro files"
            )
        return found[0]
    if project.suffix != ".kicad_pro" or not project.is_file():
        raise InitSandwichError(f"{project}: not a .kicad_pro file or a directory holding one")
    return project


def _run_writer(python: Path, spec: dict[str, Any], board: Path) -> None:
    # Written next to the target so the final rename stays on one file system.
    with _temporary_directory(".kitfg-init-sandwich-", board.parent) as tmp:
        spec_file = Path(tmp) / "spec.json"
        spec_file.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        out = Path(tmp) / board.name
        try:
            result = subprocess.run(
                [str(python), str(WRITER), str(spec_file), str(out)],
                capture_output=True,
                text=True,
            )
        except OSError as e:
            raise InitSandwichError(f"cannot run KiCad's Python ({python}): {e}") from e
        if result.returncode != 0:
            # pcbnew prints wx assertions and debug lines when imported headless.
            lines = (result.stderr + result.stdout).strip().splitlines()
            errors = [
                line.removeprefix(WRITER_ERROR_PREFIX)
                for line in lines
                if line.startswith(WRITER_ERROR_PREFIX)
            ]
            detail = "; ".join(errors) or "\n".join(lines[-5:])
            raise InitSandwichError(f"board writer ({python}) failed: {detail}")
        if not out.is_file():
            raise InitSandwichError(f"board writer ({python}) wrote no board")
        os.replace(out, board)


def init_sandwich(
    project: Path,
    halspa: str | None = None,
    dut: str | None = None,
    label: str | None = None,
    kicad_python: str | None = None,
    kicad_cli: Path | None = None,
    config_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Write the sandwich board of `project` and return its path."""
    project_file = _project_file(project)
    project_dir = project_file.parent
    schematic = project_file.with_suffix(".kicad_sch")
    board = project_file.with_suffix(".kicad_pcb")
    if not schematic.is_file():
        raise InitSandwichError(f"{schematic}: schematic not found")

    contents = board_contents(board)
    if contents:
        raise InitSandwichError(
            f"{board} already holds {_describe_contents(contents)}; nothing written"
        )

    python = find_tool(
        kicad_python, None, KICAD_PYTHON_CANDIDATES, "KiCad's Python", "--kicad-python"
    )
    cli = kicad_cli or find_tool(None, "kicad-cli", KICAD_CLI_CANDIDATES, "kicad-cli", None)
    halspa_comp, dut_comp = select_components(
        parse_netlist(export_netlist(cli, schematic)), halspa, dut
    )
    spec = build_spec(
        halspa_comp,
        dut_comp,
        project_dir,
        config_dir or kicad_config_dir(env),
        env,
        label,
    )
    _run_writer(python, spec, board)
    return board


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create a HALSPA sandwich board holding the HALSPA footprint "
        "(back side, 180°) and the DUT footprint (front side) at the grid origin, "
        "linked to their schematic symbols. Run Update PCB from Schematic afterwards."
    )
    parser.add_argument(
        "project",
        type=Path,
        help="the sandwich's .kicad_pro, or a directory holding exactly one",
    )
    parser.add_argument("--halspa", metavar="REF", help="reference of the HALSPA symbol")
    parser.add_argument("--dut", metavar="REF", help="reference of the DUT symbol")
    parser.add_argument("--label", help="silkscreen label text replacing the default")
    parser.add_argument(
        "--kicad-python",
        metavar="PATH",
        help="Python interpreter that can import pcbnew (default: KiCad's bundled one)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        board = init_sandwich(
            args.project,
            halspa=args.halspa,
            dut=args.dut,
            label=args.label,
            kicad_python=args.kicad_python,
        )
    except InitSandwichError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"Wrote {board}")
    print("Next: open it in KiCad and run Update PCB from Schematic to add nets and the other footprints.")
    return 0
