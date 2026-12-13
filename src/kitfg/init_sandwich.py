"""Create a HALSPA sandwich's .kicad_pcb holding its two main footprints.

The schematic is read through `kicad-cli sch export netlist`; the board is
written by `kicad_board_writer.py`, run with KiCad's bundled Python, because
pcbnew is not importable from kitfg's environment.
"""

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


def _display_value(value: str) -> str:
    return value.replace("_v", " v")


def label_text(dut: Component, halspa: Component) -> str:
    return f"{_display_value(dut.value)} · {_display_value(halspa.value)}"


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
            "in the environment or in KiCad's kicad_common.json"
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


def export_netlist(kicad_cli: Path, schematic: Path) -> str:
    """The schematic's netlist in kicadsexpr format, as `kicad-cli` exports it."""
    with tempfile.TemporaryDirectory(prefix="kitfg-netlist-") as tmp:
        out = Path(tmp) / "netlist.net"
        result = subprocess.run(
            [str(kicad_cli), "sch", "export", "netlist", "-o", str(out), str(schematic)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not out.is_file():
            # kicad-cli prints Fontconfig warnings on stderr; keep only the tail.
            detail = "\n".join((result.stderr + result.stdout).strip().splitlines()[-5:])
            raise InitSandwichError(f"kicad-cli failed to export the netlist of {schematic}: {detail}")
        return out.read_text(encoding="utf-8")
