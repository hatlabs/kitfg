"""Per-board generator config: pin classification rules, silkscreen exclusion, frame.

The pin rules map a net name to a KiPart pin type and power role.
"""

import enum
import pathlib
import re
import tomllib
from dataclasses import dataclass, field
from typing import TypeVar, cast


class PinType(enum.StrEnum):
    """KiPart 2.8.0's canonical pin types; its aliases are deliberately not accepted."""

    INPUT = "input"
    OUTPUT = "output"
    BIDIRECTIONAL = "bidirectional"
    TRI_STATE = "tri_state"
    PASSIVE = "passive"
    FREE = "free"
    UNSPECIFIED = "unspecified"
    POWER_IN = "power_in"
    POWER_OUT = "power_out"
    OPEN_COLLECTOR = "open_collector"
    OPEN_EMITTER = "open_emitter"
    NO_CONNECT = "no_connect"


class PowerRole(enum.StrEnum):
    RAIL = "rail"
    GROUND = "ground"


class PinSide(enum.StrEnum):
    """KiPart 2.8.0's canonical pin sides; its aliases are deliberately not accepted."""

    LEFT = "left"
    RIGHT = "right"
    TOP = "top"
    BOTTOM = "bottom"


SIGNAL_SIDE = PinSide.LEFT
POWER_SIDES = {PowerRole.RAIL: PinSide.TOP, PowerRole.GROUND: PinSide.BOTTOM}

# Pin numbering order: rails first, then signals, grounds last.
SORT_PRIORITIES: dict[PowerRole | None, int] = {
    PowerRole.RAIL: 0,
    None: 1,
    PowerRole.GROUND: 2,
}


@dataclass(frozen=True)
class PinClassification:
    type: PinType
    power: PowerRole | None = None

    @property
    def side(self) -> str:
        return SIGNAL_SIDE if self.power is None else POWER_SIDES[self.power]

    @property
    def sort_priority(self) -> int:
        return SORT_PRIORITIES[self.power]

    @property
    def clusterable(self) -> bool:
        # KiCad joins hidden pins to a same-named global net only for power_in.
        return self.power is not None and self.type is PinType.POWER_IN


FALLBACK = PinClassification(PinType.PASSIVE)

NO_NET = "No Net"
"""Net name kitfg gives a pad that has no net."""

UNCONNECTED_NET_PREFIX = "unconnected-("
"""Prefix of the net KiCad gives an unused schematic pin: unconnected-(J1-3V3-Pad1)."""


@dataclass(frozen=True)
class PinRule:
    """Classify nets whose leaf name matches `pattern` (re.search, case-insensitive)."""

    pattern: str
    type: PinType
    power: PowerRole | None = None
    regex: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "regex", re.compile(self.pattern, re.IGNORECASE))


@dataclass(frozen=True)
class UnitSpec:
    """A symbol unit taking pins from sheets matching `sheets` (re.search, any case)."""

    name: str
    sheets: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class UnitMap:
    """Units in table order; the first unit with a matching sheet regex wins."""

    units: tuple[UnitSpec, ...]
    power_unit: str | None = None

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(unit.name for unit in self.units)

    def unit_for_sheet(self, sheet_name: str) -> str | None:
        for unit in self.units:
            if any(regex.search(sheet_name) for regex in unit.sheets):
                return unit.name
        return None


Point = tuple[float, float]
"""x, y in mm."""


class BoardSide(enum.StrEnum):
    FRONT = "front"
    BACK = "back"


@dataclass(frozen=True)
class ExclusionArea:
    """A rectangle, centred on `position` (mm from the grid origin, board axes)."""

    position: Point
    size: Point


@dataclass(frozen=True)
class FrameHole:
    """An unplated hole at `position` in footprint coordinates."""

    diameter: float
    position: Point


@dataclass(frozen=True)
class Fiducial:
    """A copper dot with a mask opening on one side, at `position`."""

    copper_diameter: float
    mask_diameter: float
    side: BoardSide
    position: Point


@dataclass(frozen=True)
class Frame:
    """A rounded-rectangle board outline centred on the footprint origin, with holes."""

    size: Point
    corner_radius: float
    holes: tuple[FrameHole, ...]
    fiducials: tuple[Fiducial, ...]


@dataclass(frozen=True)
class PinRules:
    """Ordered rules; the first rule matching a net's leaf name classifies it.

    pin_side, when set, puts every pin on that side instead of the side its
    classification gives. silkscreen_exclusions and frame shape the footprint.
    """

    rules: tuple[PinRule, ...]
    units: UnitMap | None = None
    pin_side: PinSide | None = None
    silkscreen_exclusions: tuple[ExclusionArea, ...] = ()
    frame: Frame | None = None

    def classify(self, net_name: str) -> PinClassification:
        leaf = get_net_leaf_name(net_name)
        if not leaf or net_name == NO_NET or is_unconnected_net(net_name):
            return FALLBACK
        for rule in self.rules:
            if rule.regex.search(leaf):
                return PinClassification(rule.type, rule.power)
        return FALLBACK


def is_unconnected_net(net_name: str) -> bool:
    # Checked on the full name: a pin name inside the parentheses may hold a "/".
    return net_name.startswith(UNCONNECTED_NET_PREFIX) or (
        f"/{UNCONNECTED_NET_PREFIX}" in net_name
    )


def get_net_leaf_name(net_name: str) -> str:
    """Extract the leaf name from a hierarchical net path.

    For '/Power/Buck/GND' returns 'GND'.
    For 'GND' returns 'GND'.
    """
    if "/" in net_name:
        return net_name.rsplit("/", 1)[-1]
    return net_name


BUILTIN_PIN_RULES = PinRules(
    (
        PinRule(
            r"^(?:gnd|ground|vss|agnd|dgnd|pgnd|sgnd|earth|chassis|shield)",
            PinType.POWER_IN,
            PowerRole.GROUND,
        ),
        PinRule(r"^\+.*v", PinType.POWER_IN, PowerRole.RAIL),
    )
)


class PinRulesError(Exception):
    """A pin rules file cannot be read or is invalid."""


RULE_KEY = "rule"
REQUIRED_RULE_KEYS = ("pattern", "type")
RULE_KEYS = (*REQUIRED_RULE_KEYS, "power")
UNIT_KEY = "unit"
POWER_UNIT_KEY = "power_unit"
PIN_SIDE_KEY = "pin_side"
SILKSCREEN_KEY = "silkscreen"
FRAME_KEY = "frame"
TOP_LEVEL_KEYS = (
    RULE_KEY,
    UNIT_KEY,
    POWER_UNIT_KEY,
    PIN_SIDE_KEY,
    SILKSCREEN_KEY,
    FRAME_KEY,
)
UNIT_KEYS = ("name", "sheets")
EXCLUDE_KEY = "exclude"
SILKSCREEN_KEYS = (EXCLUDE_KEY,)
EXCLUDE_KEYS = ("position", "size")
HOLE_KEY = "hole"
FIDUCIAL_KEY = "fiducial"
FRAME_KEYS = ("size", "corner_radius", HOLE_KEY, FIDUCIAL_KEY)
HOLE_KEYS = ("diameter", "position")
FIDUCIAL_KEYS = ("copper_diameter", "mask_diameter", "side", "position")


def load_pin_rules(path: pathlib.Path) -> PinRules:
    """Read and validate a TOML file of [[rule]] tables and the optional ones.

    The optional tables are [[unit]], [silkscreen] and [frame].
    """
    try:
        data = path.read_bytes()
    except OSError as e:
        raise PinRulesError(f"{path}: cannot read file: {e.strerror}") from e
    try:
        document = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise PinRulesError(f"{path}: invalid TOML: {e}") from e

    for key in document:
        if key not in TOP_LEVEL_KEYS:
            raise PinRulesError(
                f"{path}: unknown top-level key '{key}'; "
                f"expected {', '.join(TOP_LEVEL_KEYS)}"
            )
    tables: object = document.get(RULE_KEY, [])
    if not isinstance(tables, list):
        raise PinRulesError(
            f"{path}: '{RULE_KEY}' must be an array of tables, written [[{RULE_KEY}]]"
        )
    if not tables:
        raise PinRulesError(f"{path}: no rules; add at least one [[{RULE_KEY}]] table")

    rules: list[PinRule] = []
    for number, table in enumerate(cast(list[object], tables), 1):
        try:
            rules.append(parse_rule(table))
        except ValueError as e:
            raise PinRulesError(f"{path}: rule {number}: {e}") from e
    try:
        exclusions = load_silkscreen_exclusions(document)
        frame = load_frame(document)
    except ValueError as e:
        raise PinRulesError(f"{path}: {e}") from e
    return PinRules(
        tuple(rules),
        load_units(path, document),
        load_pin_side(path, document),
        exclusions,
        frame,
    )


def load_silkscreen_exclusions(document: dict[str, object]) -> tuple[ExclusionArea, ...]:
    if SILKSCREEN_KEY not in document:
        return ()
    table = parse_table(document[SILKSCREEN_KEY], SILKSCREEN_KEYS, SILKSCREEN_KEY)
    areas: list[ExclusionArea] = []
    for number, item in enumerate(table_array(table, EXCLUDE_KEY, SILKSCREEN_KEY), 1):
        location = f"{SILKSCREEN_KEY}: {EXCLUDE_KEY} {number}"
        entry = parse_table(item, EXCLUDE_KEYS, location)
        areas.append(
            ExclusionArea(
                parse_point(entry, "position", location),
                parse_size(entry, "size", location),
            )
        )
    return tuple(areas)


def load_frame(document: dict[str, object]) -> Frame | None:
    if FRAME_KEY not in document:
        return None
    table = parse_table(document[FRAME_KEY], FRAME_KEYS, FRAME_KEY)
    size = parse_size(table, "size", FRAME_KEY)
    corner_radius = parse_number(table, "corner_radius", FRAME_KEY)
    if corner_radius < 0:
        raise ValueError(f"{FRAME_KEY}: 'corner_radius' must not be negative")
    half_short_side = min(size) / 2
    if corner_radius > half_short_side:
        raise ValueError(
            f"{FRAME_KEY}: 'corner_radius' {corner_radius:g} is more than half "
            f"the shorter side ({half_short_side:g})"
        )

    holes: list[FrameHole] = []
    for number, item in enumerate(table_array(table, HOLE_KEY, FRAME_KEY), 1):
        location = f"{FRAME_KEY}: {HOLE_KEY} {number}"
        entry = parse_table(item, HOLE_KEYS, location)
        holes.append(
            FrameHole(
                parse_positive(entry, "diameter", location),
                parse_point(entry, "position", location),
            )
        )

    fiducials: list[Fiducial] = []
    for number, item in enumerate(table_array(table, FIDUCIAL_KEY, FRAME_KEY), 1):
        location = f"{FRAME_KEY}: {FIDUCIAL_KEY} {number}"
        entry = parse_table(item, FIDUCIAL_KEYS, location)
        copper = parse_positive(entry, "copper_diameter", location)
        mask = parse_positive(entry, "mask_diameter", location)
        if mask < copper:
            raise ValueError(
                f"{location}: 'mask_diameter' {mask:g} is smaller than "
                f"'copper_diameter' {copper:g}"
            )
        side = require(entry, "side", location)
        if not isinstance(side, str):
            raise ValueError(f"{location}: 'side' must be a string")
        try:
            board_side = parse_enum(BoardSide, side, "side")
        except ValueError as e:
            raise ValueError(f"{location}: {e}") from None
        fiducials.append(
            Fiducial(copper, mask, board_side, parse_point(entry, "position", location))
        )
    return Frame(size, corner_radius, tuple(holes), tuple(fiducials))


def parse_table(
    item: object, keys: tuple[str, ...], location: str
) -> dict[str, object]:
    if not isinstance(item, dict):
        raise ValueError(f"{location}: must be a table")
    table = cast(dict[str, object], item)  # TOML table keys are always strings
    for key in table:
        if key not in keys:
            raise ValueError(
                f"{location}: unknown key '{key}'; expected {', '.join(keys)}"
            )
    return table


def table_array(table: dict[str, object], key: str, location: str) -> list[object]:
    items = table.get(key, [])
    if not isinstance(items, list):
        raise ValueError(
            f"{location}: '{key}' must be an array of tables, written "
            f"[[{location}.{key}]]"
        )
    return cast(list[object], items)


def require(table: dict[str, object], key: str, location: str) -> object:
    if key not in table:
        raise ValueError(f"{location}: missing '{key}'")
    return table[key]


def is_number(value: object) -> bool:
    # TOML booleans are Python bools, which are ints.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_number(table: dict[str, object], key: str, location: str) -> float:
    value = require(table, key, location)
    if not is_number(value):
        raise ValueError(f"{location}: '{key}' must be a number")
    return float(cast(float, value))


def parse_positive(table: dict[str, object], key: str, location: str) -> float:
    value = parse_number(table, key, location)
    if value <= 0:
        raise ValueError(f"{location}: '{key}' must be positive, not {value:g}")
    return value


def parse_point(table: dict[str, object], key: str, location: str) -> Point:
    value = require(table, key, location)
    if not isinstance(value, list):
        raise ValueError(f"{location}: '{key}' must be [x, y] in mm")
    items = cast(list[object], value)
    if len(items) != 2 or not all(is_number(v) for v in items):
        raise ValueError(f"{location}: '{key}' must be [x, y] in mm")
    x, y = cast(list[float], items)
    return (float(x), float(y))


def parse_size(table: dict[str, object], key: str, location: str) -> Point:
    width, height = parse_point(table, key, location)
    if width <= 0 or height <= 0:
        raise ValueError(
            f"{location}: '{key}' must be [width, height] with both positive"
        )
    return (width, height)


def load_pin_side(path: pathlib.Path, document: dict[str, object]) -> PinSide | None:
    value = document.get(PIN_SIDE_KEY)
    if value is None:
        return None
    if not isinstance(value, str):
        raise PinRulesError(
            f"{path}: {PIN_SIDE_KEY}: must be a string, not {type(value).__name__}"
        )
    try:
        return parse_enum(PinSide, value, "side")
    except ValueError as e:
        raise PinRulesError(f"{path}: {PIN_SIDE_KEY}: {e}") from e


def load_units(path: pathlib.Path, document: dict[str, object]) -> UnitMap | None:
    power_unit = document.get(POWER_UNIT_KEY)
    if power_unit is not None and not isinstance(power_unit, str):
        raise PinRulesError(
            f"{path}: {POWER_UNIT_KEY}: must be a string, "
            f"not {type(power_unit).__name__}"
        )
    tables: object = document.get(UNIT_KEY, [])
    if not isinstance(tables, list):
        raise PinRulesError(
            f"{path}: '{UNIT_KEY}' must be an array of tables, written [[{UNIT_KEY}]]"
        )
    if not tables:
        if power_unit is not None:
            raise PinRulesError(
                f"{path}: {POWER_UNIT_KEY}: given but there are no [[{UNIT_KEY}]] tables"
            )
        return None

    units: list[UnitSpec] = []
    for number, table in enumerate(cast(list[object], tables), 1):
        try:
            unit = parse_unit(table, power_unit)
            if unit.name in (seen.name for seen in units):
                raise ValueError(f"duplicate name '{unit.name}'")
        except ValueError as e:
            raise PinRulesError(f"{path}: unit {number}: {e}") from e
        units.append(unit)
    unit_map = UnitMap(tuple(units), power_unit)
    if power_unit is not None and power_unit not in unit_map.names:
        raise PinRulesError(
            f"{path}: {POWER_UNIT_KEY}: '{power_unit}' names no unit; "
            f"expected one of {', '.join(unit_map.names)}"
        )
    return unit_map


def parse_unit(item: object, power_unit: str | None) -> UnitSpec:
    if not isinstance(item, dict):
        raise ValueError("must be a table")
    table = cast(dict[str, object], item)  # TOML table keys are always strings
    for key in table:
        if key not in UNIT_KEYS:
            raise ValueError(f"unknown key '{key}'; expected {', '.join(UNIT_KEYS)}")
    if "name" not in table:
        raise ValueError("missing 'name'")
    name = table["name"]
    if not isinstance(name, str):
        raise ValueError(f"'name' must be a string, not {type(name).__name__}")
    if not name:
        raise ValueError("'name' must not be empty")

    patterns: object = table.get("sheets", [])
    if not isinstance(patterns, list):
        raise ValueError(
            f"'sheets' must be a list of strings, not {type(patterns).__name__}"
        )
    regexes: list[re.Pattern[str]] = []
    for number, pattern in enumerate(cast(list[object], patterns), 1):
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"sheets entry {number} must be a non-empty string")
        try:
            regexes.append(re.compile(pattern, re.IGNORECASE))
        except re.error as e:
            raise ValueError(f"invalid sheet pattern '{pattern}': {e}") from e
    # Only the power unit can get pins without a sheet match.
    if not regexes and name != power_unit:
        raise ValueError(f"no sheets; only {POWER_UNIT_KEY} may omit 'sheets'")
    return UnitSpec(name, tuple(regexes))


def parse_rule(item: object) -> PinRule:
    if not isinstance(item, dict):
        raise ValueError("must be a table")
    table = cast(dict[str, object], item)  # TOML table keys are always strings
    for key in table:
        if key not in RULE_KEYS:
            raise ValueError(f"unknown key '{key}'; expected {', '.join(RULE_KEYS)}")
    for key in REQUIRED_RULE_KEYS:
        if key not in table:
            raise ValueError(f"missing '{key}'")
    values: dict[str, str] = {}
    for key, value in table.items():
        if not isinstance(value, str):
            raise ValueError(f"'{key}' must be a string, not {type(value).__name__}")
        values[key] = value

    pattern = values["pattern"]
    pin_type = parse_enum(PinType, values["type"], "type")
    power = (
        parse_enum(PowerRole, values["power"], "power") if "power" in values else None
    )
    try:
        return PinRule(pattern, pin_type, power)
    except re.error as e:
        raise ValueError(f"invalid pattern '{pattern}': {e}") from e


E = TypeVar("E", bound=enum.StrEnum)


def parse_enum(enum_type: type[E], value: str, key: str) -> E:
    try:
        return enum_type(value)
    except ValueError:
        choices = ", ".join(member.value for member in enum_type)
        raise ValueError(
            f"unknown {key} '{value}'; expected one of {choices}"
        ) from None
