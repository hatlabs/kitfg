import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "merge_symbol_simple.py"


def load_script():
    spec = importlib.util.spec_from_file_location("merge_symbol_simple", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge = load_script()


def parse_sexpr(text):
    """Parse KiCad s-expression text into nested lists of string atoms."""
    stack = [[]]
    i = 0
    while i < len(text):
        char = text[i]
        if char == "(":
            stack.append([])
            i += 1
        elif char == ")":
            node = stack.pop()
            stack[-1].append(node)
            i += 1
        elif char.isspace():
            i += 1
        elif char == '"':
            end = i + 1
            while text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            stack[-1].append(text[i + 1 : end])
            i = end + 1
        else:
            end = i
            while end < len(text) and not text[end].isspace() and text[end] not in "()":
                end += 1
            stack[-1].append(text[i:end])
            i = end
    assert len(stack) == 1, "unbalanced parentheses"
    return stack[0]


def walk(node, parent=None):
    yield node, parent
    for child in node[1:]:
        if isinstance(child, list):
            yield from walk(child, node)


def unit_symbols(tree):
    return {
        child[1]: node
        for node, _ in walk(tree[0])
        if node[0] == "symbol"
        for child in node[1:]
        if isinstance(child, list) and child[0] == "unit_name"
    }


def pin_positions(unit, name):
    return [
        tuple(next(c for c in node if isinstance(c, list) and c[0] == "at")[1:])
        for node in unit[1:]
        if isinstance(node, list)
        and node[0] == "pin"
        and any(isinstance(c, list) and c[0] == "name" and c[1] == name for c in node)
    ]


def pin_position_by_number(unit, number):
    for node in unit[1:]:
        if (
            isinstance(node, list)
            and node[0] == "pin"
            and any(isinstance(c, list) and c[0] == "number" and c[1] == number for c in node)
        ):
            return tuple(next(c for c in node if isinstance(c, list) and c[0] == "at")[1:])
    raise AssertionError(f"pin {number} not found")


def pin(name, number, x, y, angle, hidden=False):
    hide = "\n        (hide yes)" if hidden else ""
    return f"""
      (pin power_in line
        (at {x} {y} {angle})
        (length 5.08){hide}
        (name "{name}"
          (effects
            (font
              (size 1.27 1.27))))
        (number "{number}"
          (effects
            (font
              (size 1.27 1.27)))))"""


def rectangle(x1, y1, x2, y2):
    return f"""
      (rectangle
        (start {x1} {y1})
        (end {x2} {y2})
        (stroke
          (width 0.254)
          (type solid))
        (fill
          (type background)))"""


def text(label, x, y):
    return f"""
      (text "{label}"
        (at {x} {y} 0)
        (effects
          (font
            (size 1.27 1.27))))"""


def library(units):
    body = "".join(
        f"""
    (symbol "DUT_{i}_1"
      (unit_name {name}){content})"""
        for i, (name, content) in enumerate(units, start=1)
    )
    return f"""(kicad_symbol_lib
  (version 20241209)
  (generator "kicad_symbol_editor")
  (symbol "DUT"
    (property "Reference" "U"
      (at 0 0 0)
      (effects
        (font
          (size 1.27 1.27)))){body}))
"""


def run_merge(tmp_path, monkeypatch, old, new):
    old_file = tmp_path / "old.kicad_sym"
    new_file = tmp_path / "new.kicad_sym"
    out_file = tmp_path / "out.kicad_sym"
    old_file.write_text(old)
    new_file.write_text(new)
    monkeypatch.setattr(
        sys, "argv", ["merge_symbol_simple.py", str(old_file), str(new_file), str(out_file)]
    )
    merge.main()
    return parse_sexpr(out_file.read_text())


def test_graphics_stay_direct_children_of_unit(tmp_path, monkeypatch):
    old = library(
        [
            (
                "A",
                rectangle(-10.16, -6.35, 10.16, 6.35)
                + rectangle(-20.32, -12.7, 20.32, 12.7)
                + text("Power", 0, 8.89)
                + pin("SIG1", "1", -15.24, 0, 0),
            )
        ]
    )
    new = library(
        [("A", rectangle(-7.62, -2.54, 7.62, 2.54) + pin("SIG1", "1", -12.7, 0, 0))]
    )

    tree = run_merge(tmp_path, monkeypatch, old, new)

    unit = unit_symbols(tree)["A"]
    for node, parent in walk(tree[0]):
        if node[0] in ("rectangle", "text"):
            assert parent is unit, f"{node[0]} nested inside {parent[0]}"
    kinds = [c[0] for c in unit[1:] if isinstance(c, list)]
    assert kinds.count("rectangle") == 2
    assert kinds.count("text") == 1


def test_duplicate_name_pins_keep_distinct_positions(tmp_path, monkeypatch):
    old = library(
        [
            (
                "A",
                rectangle(-10.16, -6.35, 10.16, 6.35)
                + pin("GND", "1", -5.08, -15.24, 90)
                + pin("GND", "2", 0, -15.24, 90)
                + pin("GND", "3", 5.08, -15.24, 90),
            )
        ]
    )
    new = library(
        [
            (
                "A",
                rectangle(-10.16, -6.35, 10.16, 6.35)
                + pin("GND", "1", -2.54, -11.43, 90)
                + pin("GND", "2", 0, -11.43, 90)
                + pin("GND", "3", 2.54, -11.43, 90),
            )
        ]
    )

    tree = run_merge(tmp_path, monkeypatch, old, new)

    positions = pin_positions(unit_symbols(tree)["A"], "GND")
    assert sorted(positions) == sorted(
        [("-5.08", "-15.24", "90"), ("0", "-15.24", "90"), ("5.08", "-15.24", "90")]
    )


def test_symbol_without_units_exits_nonzero(tmp_path, monkeypatch, capsys):
    single = """(kicad_symbol_lib
  (symbol "DUT"
    (symbol "DUT_1_1"
      (rectangle
        (start -7.62 -2.54)
        (end 7.62 2.54))
      (pin bidirectional line
        (at -12.7 0 0)
        (length 5.08)
        (name "SIG1")
        (number "1")))))
"""
    with pytest.raises(SystemExit) as excinfo:
        run_merge(tmp_path, monkeypatch, single, single)

    assert excinfo.value.code not in (0, None)
    assert "unit_name" in capsys.readouterr().err
    assert not (tmp_path / "out.kicad_sym").exists()


def test_visible_power_pin_keeps_its_moved_position(tmp_path, monkeypatch):
    old = library(
        [
            (
                "A",
                rectangle(-10.16, -6.35, 10.16, 6.35)
                + pin("GND", "1", 7.62, -12.7, 90)
                + pin("GND", "2", 0, -12.7, 90, hidden=True)
                + pin("GND", "3", 2.54, -12.7, 90, hidden=True),
            )
        ]
    )
    new = library(
        [
            (
                "A",
                rectangle(-10.16, -6.35, 10.16, 6.35)
                + pin("GND", "1", -2.54, -11.43, 90)
                + pin("GND", "2", 0, -11.43, 90, hidden=True)
                + pin("GND", "3", 2.54, -11.43, 90, hidden=True),
            )
        ]
    )

    tree = run_merge(tmp_path, monkeypatch, old, new)

    assert pin_position_by_number(unit_symbols(tree)["A"], "1") == ("7.62", "-12.7", "90")
