"""Write KiCad footprint (.kicad_mod) s-expressions.

Silkscreen items are copied from kipy board items, so the footprint keeps
text effects, knockout and fill, which KicadModTree's legacy format cannot
express.
"""

import math
import pathlib
from collections.abc import Sequence

import kipy.board_types as kbt
from kipy.geometry import PolyLine, Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer as BL
from kipy.proto.common.types.enums_pb2 import (
    HorizontalAlignment,
    StrokeLineStyle,
    VerticalAlignment,
)

from kitfg.pin_rules import BoardSide, Frame

FORMAT_VERSION = 20241229
"""KiCad 9.0's footprint format, the oldest KiCad kitfg's kipy calls work with."""

GENERATOR = "kitfg"

MM_DECIMALS = 6
"""KiCad's file precision: 1 nm."""

NM_PER_MM = 1e6


class Symbol(str):
    """A bare s-expression token, written without quotes."""


SExpr = Symbol | str | float | list["SExpr"]

LAYER_NAMES: dict[int, str] = {
    BL.BL_F_SilkS: "F.SilkS",
    BL.BL_B_SilkS: "B.SilkS",
}

STROKE_TYPES: dict[int, str] = {
    StrokeLineStyle.SLS_DEFAULT: "default",
    StrokeLineStyle.SLS_SOLID: "solid",
    StrokeLineStyle.SLS_DASH: "dash",
    StrokeLineStyle.SLS_DOT: "dot",
    StrokeLineStyle.SLS_DASHDOT: "dash_dot",
    StrokeLineStyle.SLS_DASHDOTDOT: "dash_dot_dot",
}

# KiCad leaves centred text out of justify.
HORIZONTAL_JUSTIFY: dict[int, str] = {
    HorizontalAlignment.HA_LEFT: "left",
    HorizontalAlignment.HA_RIGHT: "right",
}
VERTICAL_JUSTIFY: dict[int, str] = {
    VerticalAlignment.VA_TOP: "top",
    VerticalAlignment.VA_BOTTOM: "bottom",
}

STRING_ESCAPES = str.maketrans({"\\": "\\\\", '"': '\\"', "\n": "\\n"})


def node(head: str, *args: SExpr) -> list[SExpr]:
    return [Symbol(head), *args]


def yes(flag: bool) -> Symbol:
    return Symbol("yes" if flag else "no")


def format_number(value: float) -> str:
    text = f"{value:.{MM_DECIMALS}f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def format_sexpr(expr: SExpr) -> str:
    if isinstance(expr, Symbol):
        return expr
    if isinstance(expr, str):
        return f'"{expr.translate(STRING_ESCAPES)}"'
    if isinstance(expr, list):
        return "(" + " ".join(format_sexpr(item) for item in expr) + ")"
    return format_number(expr)


def write_footprint(
    path: pathlib.Path, name: str, items: Sequence[list[SExpr]]
) -> None:
    """Write a footprint holding `items`, one per line, after the header."""
    header = [
        node("version", Symbol(str(FORMAT_VERSION))),
        node("generator", GENERATOR),
        node("layer", "F.Cu"),
    ]
    lines = [f"(footprint {format_sexpr(name)}"]
    lines += [f"\t{format_sexpr(item)}" for item in (*header, *items)]
    lines.append(")")
    path.write_text("\n".join(lines) + "\n")


def xy(head: str, x: float, y: float) -> list[SExpr]:
    return node(head, x, y)


def font_effects(size_mm: tuple[float, float], thickness_mm: float) -> list[SExpr]:
    width, height = size_mm
    # KiCad writes the height first.
    return node(
        "effects",
        node("font", node("size", height, width), node("thickness", thickness_mm)),
    )


def stroke(width_mm: float, style: str = "solid") -> list[SExpr]:
    return node("stroke", node("width", width_mm), node("type", Symbol(style)))


EDGE_CUTS_WIDTH_MM = 0.05
"""KiCad's default board edge line width."""

FIDUCIAL_LAYERS = {
    BoardSide.FRONT: ("F.Cu", "F.Mask"),
    BoardSide.BACK: ("B.Cu", "B.Mask"),
}

FIDUCIAL_CLEARANCE_BEYOND_MASK_MM = 0.1
"""Keeps a copper pour outside the fiducial's mask opening, as KiCad's stock
fiducials do; without it the pour fills into the opening and DRC reports a
solder mask bridge."""

# Each corner as the signs of its x and y.
CORNERS = ((-1, -1), (1, -1), (1, 1), (-1, 1))


def npth_hole(position: tuple[float, float], diameter: float) -> list[SExpr]:
    """An unnumbered unplated round hole."""
    return node(
        "pad",
        "",
        Symbol("np_thru_hole"),
        Symbol("circle"),
        xy("at", *position),
        node("size", diameter, diameter),
        node("drill", diameter),
        node("layers", "*.Cu", "*.Mask"),
    )


def frame_items(frame: Frame) -> list[list[SExpr]]:
    """The frame's Edge.Cuts outline, holes and fiducials, centred on the origin."""
    half_width, half_height = frame.size[0] / 2, frame.size[1] / 2
    radius = frame.corner_radius
    inner_x, inner_y = half_width - radius, half_height - radius
    edge = node("layer", "Edge.Cuts")
    line = stroke(EDGE_CUTS_WIDTH_MM)

    sides = (
        ((-inner_x, -half_height), (inner_x, -half_height)),
        ((half_width, -inner_y), (half_width, inner_y)),
        ((inner_x, half_height), (-inner_x, half_height)),
        ((-half_width, inner_y), (-half_width, -inner_y)),
    )
    items = [
        node("fp_line", xy("start", *start), xy("end", *end), line, edge)
        for start, end in sides
        if start != end
    ]
    if radius > 0:
        diagonal = radius * math.cos(math.pi / 4)
        for sx, sy in CORNERS:
            cx, cy = sx * inner_x, sy * inner_y
            items.append(
                node(
                    "fp_arc",
                    xy("start", sx * half_width, cy),
                    xy("mid", cx + sx * diagonal, cy + sy * diagonal),
                    xy("end", cx, sy * half_height),
                    line,
                    edge,
                )
            )

    items.extend(npth_hole(hole.position, hole.diameter) for hole in frame.holes)
    for fiducial in frame.fiducials:
        copper = fiducial.copper_diameter
        mask_margin = (fiducial.mask_diameter - copper) / 2
        items.append(
            node(
                "pad",
                "",
                Symbol("smd"),
                Symbol("circle"),
                xy("at", *fiducial.position),
                node("size", copper, copper),
                node("property", Symbol("pad_prop_fiducial_glob")),
                node("layers", *FIDUCIAL_LAYERS[fiducial.side]),
                node("solder_mask_margin", mask_margin),
                node("clearance", mask_margin + FIDUCIAL_CLEARANCE_BEYOND_MASK_MM),
            )
        )
    return items


class SilkscreenWriter:
    """Turn kipy silkscreen items into footprint items, relative to an origin."""

    def __init__(self, origin_mm: tuple[float, float]) -> None:
        self.origin_x, self.origin_y = origin_mm

    def point(self, head: str, vector: Vector2) -> list[SExpr]:
        return xy(
            head,
            vector.x / NM_PER_MM - self.origin_x,
            vector.y / NM_PER_MM - self.origin_y,
        )

    def item(self, item: kbt.BoardShape | kbt.BoardText) -> list[list[SExpr]]:
        if isinstance(item, kbt.BoardText):
            return [self.text(item)]
        return self.shape(item)

    def shape(self, shape: kbt.BoardShape) -> list[list[SExpr]]:
        attributes = shape.attributes
        line = stroke(
            attributes.stroke.width / NM_PER_MM,
            STROKE_TYPES.get(attributes.stroke.style, "solid"),
        )
        layer = node("layer", LAYER_NAMES[shape.layer])
        filled = node("fill", yes(attributes.fill.filled))
        if isinstance(shape, kbt.BoardSegment):
            return [
                node(
                    "fp_line",
                    self.point("start", shape.start),
                    self.point("end", shape.end),
                    line,
                    layer,
                )
            ]
        if isinstance(shape, kbt.BoardArc):
            return [
                node(
                    "fp_arc",
                    self.point("start", shape.start),
                    self.point("mid", shape.mid),
                    self.point("end", shape.end),
                    line,
                    layer,
                )
            ]
        if isinstance(shape, kbt.BoardCircle):
            return [
                node(
                    "fp_circle",
                    self.point("center", shape.center),
                    self.point("end", shape.radius_point),
                    line,
                    filled,
                    layer,
                )
            ]
        if isinstance(shape, kbt.BoardRectangle):
            return [
                node(
                    "fp_rect",
                    self.point("start", shape.top_left),
                    self.point("end", shape.bottom_right),
                    line,
                    filled,
                    layer,
                )
            ]
        if isinstance(shape, kbt.BoardPolygon):
            # A board file cannot hold polygon holes, so shapes read from one have none.
            return [
                node("fp_poly", self.polyline(polygon.outline), line, filled, layer)
                for polygon in shape.polygons
            ]
        if isinstance(shape, kbt.BoardBezier):
            points = [
                self.point("xy", vector)
                for vector in (shape.start, shape.control1, shape.control2, shape.end)
            ]
            return [node("fp_curve", node("pts", *points), line, layer)]
        raise TypeError(f"unsupported silkscreen shape {type(shape).__name__}")

    def polyline(self, outline: PolyLine) -> list[SExpr]:
        points: list[SExpr] = []
        for vertex in outline.nodes:
            if vertex.has_arc:
                points.append(
                    node(
                        "arc",
                        self.point("start", vertex.arc.start),
                        self.point("mid", vertex.arc.mid),
                        self.point("end", vertex.arc.end),
                    )
                )
            else:
                points.append(self.point("xy", vertex.point))
        return node("pts", *points)

    def text(self, item: kbt.BoardText) -> list[SExpr]:
        attributes = item.attributes
        position = item.position
        at = node(
            "at",
            position.x / NM_PER_MM - self.origin_x,
            position.y / NM_PER_MM - self.origin_y,
            attributes.angle,
        )
        layer = node("layer", LAYER_NAMES[item.layer])
        if item.proto.knockout:
            layer.append(Symbol("knockout"))

        font = node("font")
        if attributes.font_name:
            font.append(node("face", attributes.font_name))
        size = attributes.size
        font.append(node("size", size.y / NM_PER_MM, size.x / NM_PER_MM))
        font.append(node("thickness", attributes.stroke_width / NM_PER_MM))
        if attributes.bold:
            font.append(node("bold", yes(True)))
        if attributes.italic:
            font.append(node("italic", yes(True)))
        effects = node("effects", font)
        justify = [
            Symbol(token)
            for token in (
                HORIZONTAL_JUSTIFY.get(attributes.horizontal_alignment),
                VERTICAL_JUSTIFY.get(attributes.vertical_alignment),
                "mirror" if attributes.mirrored else None,
            )
            if token is not None
        ]
        if justify:
            effects.append(node("justify", *justify))

        result = node("fp_text", Symbol("user"), item.value, at)
        if not attributes.keep_upright:
            result.append(node("unlocked", yes(True)))
        result += [layer, effects]
        return result
