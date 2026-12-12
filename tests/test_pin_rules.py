import re
from pathlib import Path

import pytest

from kitfg.pin_rules import (
    BUILTIN_PIN_RULES,
    NO_NET,
    PinClassification,
    PinRule,
    PinRules,
    PinRulesError,
    PinSide,
    PinType,
    PowerRole,
    UnitMap,
    UnitSpec,
    load_pin_rules,
)

EXAMPLE_RULES = Path(__file__).parent.parent / "example_pin_rules.toml"

RAIL = PowerRole.RAIL
GROUND = PowerRole.GROUND


@pytest.mark.parametrize(
    ("net_name", "pin_type", "power"),
    [
        ("GND", PinType.POWER_IN, GROUND),
        ("/Power/GND", PinType.POWER_IN, GROUND),
        ("AGND", PinType.POWER_IN, GROUND),
        ("GND_ISO", PinType.POWER_IN, GROUND),
        ("GND_SENSE", PinType.POWER_IN, GROUND),
        ("+3V3", PinType.POWER_IN, RAIL),
        ("+3.3V", PinType.POWER_IN, RAIL),
        ("/Power/+5V_ISO", PinType.POWER_IN, RAIL),
        ("+VBUS", PinType.POWER_IN, RAIL),
        ("+RESERVED", PinType.POWER_IN, RAIL),
        ("+5V_USB", PinType.POWER_IN, RAIL),
        ("+VIN", PinType.POWER_IN, RAIL),
        ("FVSS", PinType.PASSIVE, None),
        ("ENABLE_GND", PinType.PASSIVE, None),
        ("+BATT", PinType.PASSIVE, None),
        ("VIN", PinType.PASSIVE, None),
        ("UART_TX", PinType.PASSIVE, None),
        ("/USB_D+", PinType.PASSIVE, None),
        ("/Sensors/SDA", PinType.PASSIVE, None),
        ("/Power/EN", PinType.PASSIVE, None),
        ("PWM1", PinType.PASSIVE, None),
        ("TX_EN", PinType.PASSIVE, None),
        ("LED_EN", PinType.PASSIVE, None),
        ("INT", PinType.PASSIVE, None),
        ("SIG_A", PinType.PASSIVE, None),
        ("", PinType.PASSIVE, None),
        ("/Power/", PinType.PASSIVE, None),
    ],
)
def test_builtin_rules_classify_net_leaf(
    net_name: str, pin_type: PinType, power: PowerRole | None
) -> None:
    assert BUILTIN_PIN_RULES.classify(net_name) == PinClassification(pin_type, power)


@pytest.mark.parametrize(
    ("classification", "side", "sort_priority", "clusterable"),
    [
        (PinClassification(PinType.POWER_IN, RAIL), "top", 0, True),
        (PinClassification(PinType.BIDIRECTIONAL, None), "left", 1, False),
        (PinClassification(PinType.POWER_IN, GROUND), "bottom", 2, True),
        (PinClassification(PinType.POWER_OUT, RAIL), "top", 0, False),
        (PinClassification(PinType.POWER_IN, None), "left", 1, False),
    ],
)
def test_classification_derives_side_order_and_clustering_from_power_role(
    classification: PinClassification, side: str, sort_priority: int, clusterable: bool
) -> None:
    assert classification.side == side
    assert classification.sort_priority == sort_priority
    assert classification.clusterable == clusterable


def test_first_matching_rule_wins() -> None:
    rules = PinRules(
        (
            PinRule(r"^PICO_3V3_EN$", PinType.INPUT),
            PinRule(r"3V3", PinType.POWER_IN, RAIL),
        )
    )
    assert rules.classify("PICO_3V3_EN") == PinClassification(PinType.INPUT, None)
    assert rules.classify("PICO_3V3") == PinClassification(PinType.POWER_IN, RAIL)


def test_rules_match_case_insensitively_against_leaf_only() -> None:
    rules = PinRules((PinRule(r"^P\d+r\d+$", PinType.BIDIRECTIONAL),))
    assert rules.classify("/Sheet/p1r00") == PinClassification(
        PinType.BIDIRECTIONAL, None
    )
    assert rules.classify("/P1R00/SIG") == PinClassification(PinType.PASSIVE, None)


def test_empty_leaf_skips_rules() -> None:
    rules = PinRules((PinRule(r"^$", PinType.INPUT),))
    assert rules.classify("") == PinClassification(PinType.PASSIVE, None)
    assert rules.classify("/Power/") == PinClassification(PinType.PASSIVE, None)


def test_pad_without_net_skips_rules() -> None:
    rules = PinRules((PinRule(r"net", PinType.INPUT),))
    assert rules.classify(NO_NET) == PinClassification(PinType.PASSIVE, None)


@pytest.mark.parametrize(
    "net_name",
    [
        "unconnected-(J1-3V3-Pad1)",
        "unconnected-(U1-GPIO0{slash}3V3-Pad1)",
        "unconnected-(U1-GPIO0/3V3-Pad1)",
        "/Sheet/unconnected-(U1-GPIO0/3V3-Pad1)",
    ],
)
def test_kicad_unconnected_net_skips_rules(net_name: str) -> None:
    rules = PinRules((PinRule(r"3V3", PinType.POWER_IN, RAIL),))
    assert rules.classify(net_name) == PinClassification(PinType.PASSIVE, None)


def test_net_containing_3v3_still_matches_rules() -> None:
    rules = PinRules((PinRule(r"3V3", PinType.POWER_IN, RAIL),))
    assert rules.classify("J1_3V3") == PinClassification(PinType.POWER_IN, RAIL)


def write_rules(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "rules.toml"
    path.write_text(text)
    return path


def test_load_pin_rules_reads_rules_in_order(tmp_path: Path) -> None:
    path = write_rules(
        tmp_path,
        """
        [[rule]]
        pattern = '^RPI_5V$'
        type = "power_out"
        power = "rail"

        [[rule]]
        pattern = '^P\\d+r\\d+$'
        type = "bidirectional"
        """,
    )
    rules = load_pin_rules(path)
    assert rules == PinRules(
        (
            PinRule(r"^RPI_5V$", PinType.POWER_OUT, RAIL),
            PinRule(r"^P\d+r\d+$", PinType.BIDIRECTIONAL),
        )
    )
    rpi_5v = rules.classify("/Power/RPI_5V")
    assert rpi_5v == PinClassification(PinType.POWER_OUT, RAIL)
    assert not rpi_5v.clusterable


def test_example_rules_file_equals_builtin_rules() -> None:
    assert load_pin_rules(EXAMPLE_RULES) == BUILTIN_PIN_RULES


VALID_RULE = '[[rule]]\npattern = "^GND"\ntype = "power_in"\npower = "ground"\n'


@pytest.mark.parametrize(
    ("text", "rule_number", "problem"),
    [
        ("", None, "no rules"),
        ("rule = []\n", None, "no rules"),
        (
            "[[rules]]\npattern = 'GND'\ntype = 'input'\n",
            None,
            "unknown top-level key 'rules'",
        ),
        ("[rule]\npattern = 'GND'\ntype = 'input'\n", None, "array of tables"),
        ("rule = ['GND']\n", 1, "must be a table"),
        ("[[rule]\npattern = 'GND'\n", None, "invalid TOML"),
        (VALID_RULE + "[[rule]]\ntype = 'input'\n", 2, "missing 'pattern'"),
        (VALID_RULE + "[[rule]]\npattern = 'X'\n", 2, "missing 'type'"),
        (
            VALID_RULE + "[[rule]]\npattern = 'X'\ntype = 'input'\nside = 'top'\n",
            2,
            "unknown key 'side'",
        ),
        ("[[rule]]\npattern = 5\ntype = 'input'\n", 1, "'pattern' must be a string"),
        ("[[rule]]\npattern = 'X'\ntype = 1\n", 1, "'type' must be a string"),
        (
            "[[rule]]\npattern = 'X'\ntype = 'power_in'\npower = true\n",
            1,
            "'power' must be a string",
        ),
        ("[[rule]]\npattern = '(GND'\ntype = 'input'\n", 1, "invalid pattern '(GND'"),
        ("[[rule]]\npattern = 'X'\ntype = 'pwr'\n", 1, "unknown type 'pwr'"),
        (
            "[[rule]]\npattern = 'X'\ntype = 'power_in'\npower = 'vcc'\n",
            1,
            "unknown power 'vcc'",
        ),
    ],
)
def test_load_pin_rules_rejects_invalid_file(
    tmp_path: Path, text: str, rule_number: int | None, problem: str
) -> None:
    path = write_rules(tmp_path, text)
    with pytest.raises(PinRulesError) as excinfo:
        load_pin_rules(path)
    message = str(excinfo.value)
    assert str(path) in message
    assert problem in message
    if rule_number is not None:
        assert f"rule {rule_number}:" in message
    else:
        assert "rule 1:" not in message


def test_load_pin_rules_rejects_non_utf8_file(tmp_path: Path) -> None:
    path = tmp_path / "rules.toml"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(PinRulesError, match="invalid TOML") as excinfo:
        load_pin_rules(path)
    assert str(path) in str(excinfo.value)


@pytest.mark.parametrize("name", ["missing.toml", ""], ids=["missing", "directory"])
def test_load_pin_rules_rejects_unreadable_file(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    with pytest.raises(PinRulesError, match="cannot read") as excinfo:
        load_pin_rules(path)
    assert str(path) in str(excinfo.value)


def sheets(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)


def test_load_pin_rules_reads_units_in_order(tmp_path: Path) -> None:
    path = write_rules(
        tmp_path,
        """
        power_unit = "POWER"

        [[unit]]
        name = "POWER"

        [[unit]]
        name = "CSA"
        sheets = ['^/Current Sense/']

        [[unit]]
        name = "CTRL"
        sheets = ['^/$', '^/Control Header/']
        """
        + VALID_RULE,
    )
    rules = load_pin_rules(path)
    assert rules.units is not None
    assert rules.units == UnitMap(
        (
            UnitSpec("POWER", ()),
            UnitSpec("CSA", sheets("^/Current Sense/")),
            UnitSpec("CTRL", sheets("^/$", "^/Control Header/")),
        ),
        power_unit="POWER",
    )
    assert rules.units.names == ("POWER", "CSA", "CTRL")


def test_load_pin_rules_without_units_gives_no_unit_map(tmp_path: Path) -> None:
    assert load_pin_rules(write_rules(tmp_path, VALID_RULE)).units is None
    assert BUILTIN_PIN_RULES.units is None


def test_load_pin_rules_accepts_units_without_power_unit(tmp_path: Path) -> None:
    path = write_rules(
        tmp_path, VALID_RULE + "[[unit]]\nname = 'ADC'\nsheets = ['^/ADC/']\n"
    )
    assert load_pin_rules(path).units == UnitMap((UnitSpec("ADC", sheets("^/ADC/")),))


UNIT_MAP = UnitMap(
    (
        UnitSpec("POWER", ()),
        UnitSpec("CSA", sheets("^/Current Sense/")),
        UnitSpec("ROOT", sheets("^/$")),
        UnitSpec("ADC", sheets("^/ADC/", "^/Analog/")),
        UnitSpec("ADC_ALL", sheets("ADS1115")),
    ),
    power_unit="POWER",
)


@pytest.mark.parametrize(
    ("sheet_name", "unit"),
    [
        ("/Current Sense/INA199 3/", "CSA"),
        ("/current sense/INA199 1/", "CSA"),
        ("/", "ROOT"),
        ("/Analog/", "ADC"),
        ("/ADC/ADS1115 1/", "ADC"),
        ("/Other/ADS1115 2/", "ADC_ALL"),
        ("/Control Header/", None),
    ],
)
def test_unit_for_sheet_returns_first_matching_unit(
    sheet_name: str, unit: str | None
) -> None:
    assert UNIT_MAP.unit_for_sheet(sheet_name) == unit


UNIT_A = "[[unit]]\nname = 'A'\nsheets = ['^/A/']\n"


@pytest.mark.parametrize(
    ("text", "location", "problem"),
    [
        ("unit = 'A'\n", None, "'unit' must be an array of tables"),
        ("[unit]\nname = 'A'\nsheets = ['^/A/']\n", None, "array of tables"),
        ("unit = ['A']\n", "unit 1", "must be a table"),
        (
            UNIT_A + "[[unit]]\nname = 'B'\nsheet = ['^/B/']\n",
            "unit 2",
            "unknown key 'sheet'",
        ),
        ("[[unit]]\nsheets = ['^/A/']\n", "unit 1", "missing 'name'"),
        (
            "[[unit]]\nname = 1\nsheets = ['^/A/']\n",
            "unit 1",
            "'name' must be a string",
        ),
        (
            "[[unit]]\nname = ''\nsheets = ['^/A/']\n",
            "unit 1",
            "'name' must not be empty",
        ),
        (UNIT_A + UNIT_A, "unit 2", "duplicate name 'A'"),
        (
            "[[unit]]\nname = 'A'\nsheets = '^/A/'\n",
            "unit 1",
            "'sheets' must be a list",
        ),
        ("[[unit]]\nname = 'A'\nsheets = ['^/A/', 3]\n", "unit 1", "sheets entry 2"),
        ("[[unit]]\nname = 'A'\nsheets = ['']\n", "unit 1", "sheets entry 1"),
        (
            "[[unit]]\nname = 'A'\nsheets = ['(A']\n",
            "unit 1",
            "invalid sheet pattern '(A'",
        ),
        ("[[unit]]\nname = 'A'\n", "unit 1", "no sheets"),
        ("[[unit]]\nname = 'A'\nsheets = []\n", "unit 1", "no sheets"),
        (
            "power_unit = 'P'\n" + UNIT_A + "[[unit]]\nname = 'B'\n",
            "unit 2",
            "no sheets",
        ),
        ("power_unit = 1\n" + UNIT_A, "power_unit", "must be a string"),
        ("power_unit = 'P'\n" + UNIT_A, "power_unit", "'P' names no unit"),
        ("power_unit = 'P'\n", "power_unit", "no [[unit]] tables"),
    ],
)
def test_load_pin_rules_rejects_invalid_units(
    tmp_path: Path, text: str, location: str | None, problem: str
) -> None:
    path = write_rules(tmp_path, text + VALID_RULE)
    with pytest.raises(PinRulesError) as excinfo:
        load_pin_rules(path)
    message = str(excinfo.value)
    assert message.startswith(f"{path}: ")
    assert problem in message
    if location is not None:
        assert f": {location}: " in message
    else:
        assert "unit 1:" not in message


@pytest.mark.parametrize("side", ["left", "right", "top", "bottom"])
def test_load_pin_rules_reads_pin_side(tmp_path: Path, side: str) -> None:
    path = write_rules(tmp_path, f"pin_side = '{side}'\n" + UNIT_A + VALID_RULE)
    rules = load_pin_rules(path)
    assert rules.pin_side == PinSide(side)
    assert rules.units == UnitMap((UnitSpec("A", sheets("^/A/")),))


def test_load_pin_rules_without_pin_side_keeps_derived_sides(tmp_path: Path) -> None:
    assert load_pin_rules(write_rules(tmp_path, VALID_RULE)).pin_side is None
    assert BUILTIN_PIN_RULES.pin_side is None


@pytest.mark.parametrize(
    ("text", "location", "problem"),
    [
        (
            "pin_side = 'middle'\n",
            "pin_side",
            "unknown side 'middle'; expected one of left, right, top, bottom",
        ),
        ("pin_side = 'Right'\n", "pin_side", "unknown side 'Right'"),
        ("pin_side = 3\n", "pin_side", "must be a string, not int"),
        # TOML puts a key written after a table into that table.
        (VALID_RULE + "pin_side = 'right'\n", "rule 1", "unknown key 'pin_side'"),
        (UNIT_A + "pin_side = 'right'\n", "unit 1", "unknown key 'pin_side'"),
    ],
)
def test_load_pin_rules_rejects_invalid_pin_side(
    tmp_path: Path, text: str, location: str, problem: str
) -> None:
    path = write_rules(tmp_path, text + VALID_RULE)
    with pytest.raises(PinRulesError) as excinfo:
        load_pin_rules(path)
    message = str(excinfo.value)
    assert message.startswith(f"{path}: {location}: ")
    assert problem in message
