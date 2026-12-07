import pytest

import kitfg.generate_kipart_input as gki


@pytest.mark.parametrize(
    ("net_name", "pin_type", "side"),
    [
        ("/USB_D+", "bidirectional", "left"),
        ("USB_D-", "bidirectional", "left"),
        ("/Power/EN", "input", "left"),
        ("/Power/GND", "power_in", "bottom"),
        ("GND", "power_in", "bottom"),
        ("+3V3", "power_in", "top"),
        ("+3.3V", "power_in", "top"),
        ("/Power/+5V_ISO", "power_in", "top"),
        ("/Sensors/SDA", "bidirectional", "left"),
        ("UART_TX", "bidirectional", "left"),
        ("/LED_OUT", "output", "left"),
        ("RESET", "input", "left"),
        ("", "unspecified", "left"),
    ],
)
def test_classifiers_use_net_leaf(net_name: str, pin_type: str, side: str) -> None:
    assert (gki.classify_pin_type(net_name), gki.classify_pin_side(net_name)) == (
        pin_type,
        side,
    )


@pytest.mark.parametrize("net_name", ["FVSS", "ENABLE_GND", "/Power/EN", "/USB_D+"])
def test_non_power_leaf_is_not_power(net_name: str) -> None:
    assert gki.classify_pin_type(net_name) != "power_in"
    assert gki.classify_pin_side(net_name) == "left"
