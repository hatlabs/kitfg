from typing import List, NamedTuple

import toml
from pydantic import BaseModel, ValidationError, field_validator


class SimpleHole(BaseModel):
    diameter_mm: float


class CounterboreHole(SimpleHole):
    counterbore_diameter_mm: float
    counterbore_depth_mm: float


HoleType = SimpleHole | CounterboreHole | None


class Annotation(NamedTuple):
    A: HoleType
    B: HoleType
    C: HoleType


class AnnotationsError(Exception):
    """An [annotations] table that cannot be read."""


def parse_annotations_table(value: dict) -> dict[str, Annotation]:
    """Each marker's three plate operations; type "None" is no operation.

    Raises ValueError naming the marker for an unknown type or a non-positive
    diameter, since a misspelled type would otherwise drop a hole silently.
    """
    hole_types = {"SimpleHole": SimpleHole, "CounterboreHole": CounterboreHole}

    def _parse_annotation(marker: str, annotation: list[dict]) -> Annotation:
        assert len(annotation) == 3
        holes: list[HoleType] = []
        for hole in annotation:
            type_ = hole.pop("type")
            if type_ == "None":
                holes.append(None)
                continue
            if type_ not in hole_types:
                raise ValueError(f"{marker}: unknown hole type '{type_}'")
            parsed = hole_types[type_](**hole)
            if parsed.diameter_mm <= 0:
                raise ValueError(f"{marker}: hole diameter must be positive")
            holes.append(parsed)
        return Annotation(A=holes[0], B=holes[1], C=holes[2])

    return {key: _parse_annotation(key, val) for key, val in value.items()}


def load_annotations(file_path: str) -> dict[str, Annotation]:
    """Read only the [annotations] table of a fixture config, ignoring its other tables."""
    try:
        data = toml.load(file_path)
    except (OSError, toml.TomlDecodeError) as e:
        raise AnnotationsError(f"{file_path}: {e}") from e
    if "annotations" not in data:
        raise AnnotationsError(f"{file_path}: no [annotations] table")
    try:
        return parse_annotations_table(data["annotations"])
    except ValueError as e:
        if not isinstance(e, ValidationError):
            raise AnnotationsError(f"{file_path}: {e}") from e
        raise AnnotationsError(
            f"{file_path}: each [annotations] entry must be three tables with a type "
            f"and the hole's sizes ({type(e).__name__}: {e})"
        ) from e
    except (AssertionError, KeyError, TypeError, AttributeError) as e:
        raise AnnotationsError(
            f"{file_path}: each [annotations] entry must be three tables with a type "
            f"and the hole's sizes ({type(e).__name__}: {e})"
        ) from e


class Project(BaseModel):
    name: str
    test_point_auto_annotation_type: str | None = None
    tht_pad_auto_annotation_type: str | None = None


class PlateSize(BaseModel):
    width_mm: float
    height_mm: float

    @property
    def w(self):
        return self.width_mm

    @property
    def h(self):
        return self.height_mm


class Plate(BaseModel):
    size: PlateSize
    thicknesses_mm: List[float]


class PCB(BaseModel):
    thickness_mm: float
    top_clearance_mm: float
    bottom_clearance_mm: float


class Location(BaseModel):
    x_mm: float
    y_mm: float

    @property
    def x(self):
        return self.x_mm

    @property
    def y(self):
        return self.y_mm


class PlateAlignmentPins(BaseModel):
    alignment_pin_corner_offset: Location
    pressure_pin_corner_offset: Location
    plate_alignment_pin_type: str
    pressure_pin_type: str
    pressure_pin_screw_hole_diameter_mm: float


class TesterBoard(BaseModel):
    offset_mm: float
    pillar_diameter_mm: float
    pillar_screw_hole_diameter_mm: float
    mount_pillar_type: str
    mount_pillar_locations: List[Location]


class Config(BaseModel):
    project: Project
    plate: Plate
    pcb: PCB
    plate_alignment_pins: PlateAlignmentPins
    tester_board: TesterBoard
    annotations: dict[str, Annotation]

    @field_validator("annotations", mode="before")
    def parse_annotations(cls, value):
        return parse_annotations_table(value)


def parse_config(file_path: str) -> Config:
    data = toml.load(file_path)
    return Config.model_validate(data)
