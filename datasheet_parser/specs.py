"""Extraction schemas, evidence and engineering unit validation."""

import math
import hashlib
import json
import re
from typing import Any, Literal

from jsonschema import Draft202012Validator, ValidationError
from pydantic import BaseModel, ConfigDict, Field


class Evidence(BaseModel):
    page: int = Field(ge=1)
    quote: str = Field(min_length=1)
    bbox: tuple[float, float, float, float] | None = None
    table_cell: tuple[int, ...] | None = None
    context: str | None = None
    part: str | None = None
    part_verified: bool = Field(default=False, exclude=True)


class Candidate(BaseModel):
    value: float | str | None = None
    unit: str | None = None
    source: Evidence | None = None


class FieldResult(BaseModel):
    value: float | str | None = None
    unit: str | None = None
    raw: Candidate | None = None
    candidate_id: str | None = None
    issues: list[str] = Field(default_factory=list)
    candidates: list[dict] = Field(default_factory=list)


class Page:
    def __init__(self, number: int, text: str, image, width: float,
                 height: float, features: dict[str, float]):
        self.number = number
        self.text = text
        self._image = image
        self.width = width
        self.height = height
        self.features = features
        self.table_cells: dict[tuple[int, int, int], dict] = {}
        self.primary_text: str | None = None
        self.reading_text: str | None = None
        self.native_words = []

    @property
    def image(self) -> bytes:
        if callable(self._image):
            self._image = self._image()
        return self._image


UNITS = {
    "V": ("V", 1), "VDC": ("V", 1), "Vdc": ("V", 1),
    "volt": ("V", 1), "mV": ("V", .001),
    "A": ("A", 1), "mA": ("A", .001), "mAdc": ("A", .001),
    "µA": ("A", 0.000001), "μA": ("A", 0.000001), "uA": ("A", 0.000001),
    "N m": ("N m", 1), "Nm": ("N m", 1), "N·m": ("N m", 1), "Ncm": ("N m", .01),
    "mNm": ("N m", .001), "Nmm": ("N m", .001),
    "gf.cm": ("N m", .0000980665), "gf·cm": ("N m", .0000980665),
    "gfcm": ("N m", .0000980665), "oz-in": ("N m", .00706155183),
    "rpm": ("rpm", 1), "RPM": ("rpm", 1), "r/min": ("rpm", 1), "min-1": ("rpm", 1),
    "N": ("N", 1), "kN": ("N", 1000), "kgf": ("N", 9.80665),
    "lbf": ("N", 4.4482216152605),
    "lb": ("N", 4.4482216152605), "lbs": ("N", 4.4482216152605),
    "mm/s": ("mm/s", 1), "m/s": ("mm/s", 1000),
    "W": ("W", 1), "%": ("%", 1),
    "mm": ("mm", 1), "cm": ("mm", 10), "m": ("mm", 1000),
    "in": ("mm", 25.4), "inch": ("mm", 25.4), "inches": ("mm", 25.4),
    "°C": ("°C", 1), "ºC": ("°C", 1), "℃": ("°C", 1), "\uf0b0C": ("°C", 1),
    "degC": ("°C", 1), "C": ("°C", 1),
    "degrees C": ("°C", 1), "Celsius": ("°C", 1),
    "Hz": ("Hz", 1), "kHz": ("Hz", 1000),
    "Pa": ("Pa", 1), "hPa": ("Pa", 100), "kPa": ("Pa", 1000),
    "MPa": ("Pa", 1000000), "bar": ("Pa", 100000),
    "°F": ("°F", 1), "° F": ("°F", 1), "F": ("°F", 1),
    "degrees F": ("°F", 1),
}

NUMBER = r"[−–—+-]?(?:\d{1,3}(?:[,’'ʼ\u2009\u202f]\d{3})+|\d+)(?:\.\d+)?"


def parse_number(value: str) -> float:
    value = re.sub(r"[,’'ʼ\u2009\u202f]", "", value)
    return float(value.replace("−", "-").replace("–", "-").replace("—", "-"))


def field(label: str, unit: str, required: bool = False) -> dict:
    return {"type": ["number", "null"], "description": label,
            "x-unit": unit, "x-required": required}


COMMON = {
    "rated_voltage": field("Rated voltage", "V"),
    "rated_current": field("Rated current", "A"),
    "length": field("Length", "mm"),
    "width": field("Width", "mm"),
    "height": field("Height", "mm"),
    "temperature_min": field("Operating temperature minimum", "°C"),
    "temperature_max": field("Operating temperature maximum", "°C"),
}
TEMPLATES = {
    "motor": {**COMMON, "rated_torque": field("Rated torque", "N m"),
              "rated_speed": field("Rated speed", "rpm")},
    "actuator": {**COMMON, "force": field("Rated force", "N"),
                 "stroke": field("Stroke", "mm"),
                 "stroke_min": field("Minimum stroke", "mm"),
                 "stroke_max": field("Maximum stroke", "mm")},
    "sensor": {**COMMON, "frequency": field("Frequency", "Hz"),
               "pressure_range_min": field("Pressure range minimum", "Pa"),
               "pressure_range_max": field("Pressure range maximum", "Pa")},
}

LABEL_ALIASES = {
    # PaddleOCR can omit the l in voltage on low resolution scans. Keep the
    # printed OCR spelling in the citation rather than rewriting the evidence.
    "Rated voltage": ("Nominal voltage", "Rated votage"),
    "Rated current": ("Nominal current", "Rated load current", "Rated-load current",
                       "Load current", "Full load current", "Current at nominal dynamic load",
                       "Supply current", "Average supply current", "Quiescent current"),
    "Rated torque": ("Nominal torque", "Rated load torque", "Rated-load torque"),
    "Rated speed": ("Nominal speed", "Rated load speed", "Rated-load speed"),
    "Rated force": ("Rated force capacity", "Rated load force", "Rated-load force",
                    "Push/pull force", "Push/pull max", "Maximum force", "Max force",
                    "Maximum load", "Max load", "Max. load", "Load capacity"),
    "Stroke": ("Stroke length",),
    "Operating temperature minimum": ("Operating temp", "Operation temp",
                                       "Operational temperature", "Operational temp"),
    "Operating temperature maximum": ("Operating temp", "Operation temp",
                                       "Operational temperature", "Operational temp"),
}

# Datasheet tables often use compact headers without the word "rated". Keep
# these aliases table-only so prose such as "output voltage" is not mistaken
# for a component's rated voltage by the inline text matcher.
TABLE_LABEL_ALIASES = {
    "Rated voltage": ("Voltage", "Supply voltage", "Nominal voltage"),
    "Rated current": ("Nominal continuous current", "Rated continuous current",
                       "Continuous rated current", "Current", "Load current", "Full load current", "Current at nominal dynamic load",
                       "Supply current", "Average supply current", "Quiescent current"),
    "Rated torque": ("Nominal continuous torque", "Rated continuous torque",
                     "Continuous rated torque", "Torque"),
    "Rated speed": ("Speed",),
    "Rated force": ("Maximum load", "Max load", "Max. load", "Dynamic load", "Load capacity",
                    "Push/pull force", "Push/pull max"),
    "Length": ("Package length", "Overall length", "Motor length", "Body length", "Retracted length"),
    "Width": ("Package width", "Overall width", "Body width"),
    "Height": ("Package height", "Overall height", "Body height"),
}


def labels_for(label: str) -> tuple[str, ...]:
    return (label, *LABEL_ALIASES.get(label, ()))


def table_labels_for(label: str) -> tuple[str, ...]:
    return (*labels_for(label), *TABLE_LABEL_ALIASES.get(label, ()))


def table_scalar(line: str, label: str, target: str | None):
    """Read a labelled row only when every printed variant has the same value."""
    if not target or target not in UNITS:
        return None
    units = [unit for unit in UNITS if UNITS[unit][0] == UNITS[target][0]]
    unit_pattern = "|".join(re.escape(unit) for unit in sorted(units, key=len, reverse=True))
    labels = "|".join(label_pattern(item) for item in labels_for(label))
    row = " ".join(line.split())
    match = re.fullmatch(r"(?:" + labels + r")(?!\w)[^\d]{0,60}?\s(" + unit_pattern
                         + r")(?:/min-1)?\s+(" + NUMBER + r"(?:\s+" + NUMBER + r")*)", row, re.IGNORECASE)
    if match:
        unit = next((item for item in units if item.lower() == match.group(1).lower()), None)
        values = [parse_number(value) for value in re.findall(NUMBER, match.group(2))]
        if unit and values and len(set(values)) == 1:
            return values[0], unit

    # Some specification rows repeat the unit in each variant cell instead of
    # placing it once in a shared header, for example "Rated voltage (VDC)
    # 12V 12V 12V". Accept this only when every explicit unit and value agrees.
    cells = re.compile(r"(?<!\w)(" + NUMBER + r")\s*(" + unit_pattern + r")(?!\w)", re.IGNORECASE)
    label_match = re.search(r"(?:" + labels + r")(?!\w)", row, re.IGNORECASE)
    if label_match:
        tail = row[label_match.end():]
        values_with_units = cells.findall(tail)
        normalized = []
        for value, printed_unit in values_with_units:
            unit = next((item for item in units if item.lower() == printed_unit.lower()), None)
            if unit is None:
                return None
            normalized.append((parse_number(value), unit))
        all_units = "|".join(re.escape(unit) for unit in sorted(UNITS, key=len, reverse=True))
        any_unit_cell = re.compile(r"(" + NUMBER + r")\s*(" + all_units + r")(?!\w)",
                                   re.IGNORECASE)
        paired = [(match.start(1), match.end(1)) for match in any_unit_cell.finditer(tail)]
        if any(not any(start <= number.start() and number.end() <= end
                       for start, end in paired) for number in re.finditer(NUMBER, tail)):
            return None
        if normalized and len({value for value, _ in normalized}) == 1:
            return normalized[0]
    return None


def table_row_values(line: str, label: str, target: str | None):
    """Read all values from a labelled variant row with a trailing shared unit.

    This preserves alternatives such as ``Package width D 1.9 2.0 2.1 mm``
    for review while leaving scalar selection to the ambiguity validator.
    """
    if not target or target not in UNITS:
        return []
    units = [unit for unit in UNITS if UNITS[unit][0] == UNITS[target][0]]
    unit_pattern = "|".join(re.escape(unit) for unit in sorted(units, key=len, reverse=True))
    labels = "|".join(label_pattern(item) for item in table_labels_for(label))
    row = " ".join((line or "").split())
    label_match = re.match(r"^\s*(?:\d{1,3}\s+)?(?:" + labels + r")(?!\w)(?P<tail>.*)$",
                           row, re.IGNORECASE)
    if not label_match:
        return []
    tail = label_match.group("tail")
    # Variant tables often repeat the unit in each cell, for example
    # ``Stroke Option 10 mm 30mm 50mm 100mm``. Preserve every value so the
    # validator can report the row as ambiguous instead of choosing its first cell.
    unit_cells = list(re.finditer(r"(?<!\w)(" + NUMBER + r")\s*(" + unit_pattern
                                  + r")(?!\w)", tail, re.IGNORECASE))
    if len(unit_cells) >= 2:
        if any(re.search(r"\s*(?:to|~|…|\.{2,}|[–—-])\s*$", tail[current.end():following.start()],
                         re.IGNORECASE)
               for current, following in zip(unit_cells, unit_cells[1:])):
            return []
        paired_numbers = [(match.start(1), match.end(1)) for match in unit_cells]
        all_numbers = [(match.start(), match.end()) for match in re.finditer(NUMBER, tail)]
        if not all(any(start <= left and right <= end for start, end in paired_numbers)
                   for left, right in all_numbers):
            return []
        result = []
        for match in unit_cells:
            unit = next((item for item in units if item.lower() == match.group(2).lower()), None)
            if unit is None:
                return []
            result.append((parse_number(match.group(1)), unit))
        return result
    unit_match = re.search(r"(" + unit_pattern + r")\s*(?:[.)]|[–—-])?\s*$", tail, re.IGNORECASE)
    if not unit_match:
        return []
    unit = next((item for item in units if item.lower() == unit_match.group(1).lower()), None)
    if not unit:
        return []
    numeric_region = tail[:unit_match.start()]
    # Decimal-comma tables use values such as 1,58 and 0,772. Never split
    # these into several values. Reject ambiguous 1,234-style tokens rather
    # than guess whether the comma means a decimal or a thousands separator.
    decimal_number = r"[−–+-]?\d+(?:[.,]\d+)?"
    numbers = list(re.finditer(decimal_number, numeric_region))
    if len(numbers) < 2:
        return []
    prefix = numeric_region[:numbers[0].start()].strip(" :;|/()[]")
    dimension_code = re.fullmatch(r"[A-Z]{1,2}", prefix)
    row_descriptor = re.fullmatch(r"[A-Za-z][A-Za-z /,()'._-]{0,79}", prefix)
    if prefix and not (dimension_code or row_descriptor):
        return []
    residue = numeric_region[numbers[0].start():]
    residue = re.sub(decimal_number, "", residue)
    if re.sub(r"[\s|/;~–—()\[\]+-]", "", residue):
        return []
    values = []
    for match in numbers:
        token = match.group(0).replace("−", "-").replace("–", "-")
        if "," in token:
            whole, fraction = token.lstrip("+-").split(",", 1)
            if len(fraction) == 3 and whole != "0":
                return []
            token = token.replace(",", ".")
        values.append((float(token), unit))
    return values


def explicit_dimensions(text: str):
    """Yield dimensions only when the printed axis order is explicit."""
    axis = r"(?:length|width|height|[LWH])"
    separator = r"\s*[x×]\s*"
    pattern = re.compile(
        r"\b(?P<axes>" + axis + separator + axis + r"(?:" + separator + axis + r")?)"
        r"\s*[:=]\s*(?P<values>" + NUMBER + separator + NUMBER
        + r"(?:" + separator + NUMBER + r")?)\s*(?P<unit>mm|cm|inches|inch|in)\b",
        re.IGNORECASE,
    )
    names = {"l": "length", "w": "width", "h": "height"}
    for match in pattern.finditer(text):
        axes = re.split(separator, match.group("axes"), flags=re.IGNORECASE)
        values = re.split(separator, match.group("values"), flags=re.IGNORECASE)
        resolved = [names.get(axis.lower(), axis.lower()) for axis in axes]
        if len(axes) != len(values) or len(set(resolved)) != len(resolved):
            continue
        for name, value in zip(resolved, values):
            yield match, name, parse_number(value), match.group("unit").lower()


def inline_unit_values(text: str, label: str, target: str | None):
    if not target or target not in UNITS:
        return
    units = [unit for unit in UNITS if UNITS[unit][0] == UNITS[target][0]]
    unit_pattern = "|".join(re.escape(unit) for unit in sorted(units, key=len, reverse=True))
    labels = "|".join(label_pattern(item) for item in labels_for(label))
    pattern = (r"(?<!\w)(?:" + labels + r")\s+(?P<unit>" + unit_pattern + r")\s+"
               r"(?P<value>" + NUMBER + r")(?![\w.,])(?!\s+[−–+-]?\d)")
    # Do not flatten line breaks here. In PDF table reading order, a label and
    # unit can be followed by the next row's ordinal on the next line; treating
    # that ordinal as a value creates plausible but fabricated candidates.
    for line in text.splitlines():
        for match in re.finditer(pattern, line, re.IGNORECASE):
            unit = next((u for u in units if u.lower() == match.group("unit").lower()), None)
            if unit:
                yield match, parse_number(match.group("value")), unit


TEMPERATURE_RANGE = (
    r"(?:(?:operating|operational|operation|working|service|specified|ambient(?:\s+operating)?)\s+"
    r"temperature(?:\s+range)?(?:\s+of)?\s*:?\s*(?:motor\s*)?|"
    r"operating\s+range\s*:?\s*|"
    r"service\s+temperature(?:\s+range)?\s*:?\s*|operates\s+from\s*)"
    r"([−–+-]?\d+(?:\.\d+)?)\s*(?:°C|ºC|℃|\uf0b0C|Celsius)?\s*(?:to|~|…|\s+|[–—-])\s*"
    r"([−–+-]?\d+(?:\.\d+)?)\s*(?:°C|ºC|℃|\uf0b0C|Celsius)"
)

_TEMP_LABEL = (
    r"(?:(?:operating|operational|operation|working|service|specified|ambient(?:\s+operating)?|oper\.)"
    r"\s+(?:temperature|temp\.?)(?:\s+range(?:s|\d+|\(\d+\))?)?|operating\s+range|"
    r"specified\s+range|temperature\s+range)\b"
)
_TEMP_NUMBER = r"[−–—+-]?\d+(?:\.\d+)?"
_LABELED_TEMP_RANGE = re.compile(
    r"\b(?:operating|operational|operation|working|ambient(?:\s+operating)?|oper\.)\s+"
    r"(?:temperature|temp\.?)(?:\s+range)?\s*(?::|=)?\s*(?:of\s+)?"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*(?P<low_degree>[°º]?)\s*"
    r"(?P<low_unit>Celsius|Fahrenheit|[CF])?\s*(?:to|and|~|\.\.\.|…|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*(?P<high_degree>[°º]?)\s*"
    r"(?P<high_unit>Celsius|Fahrenheit|[CF])\b", re.IGNORECASE,
)
# The final Celsius symbol identifies the unit when OCR drops the first degree mark.
OCR_CELSIUS_RANGE = (
    r"(?P<low>" + _TEMP_NUMBER + r")\s*(?:°?℃|°?C)\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°?℃"
)
_OCR_CELSIUS_TEMP = re.compile(
    r"\b(?:operating|operational|ambient operating)\s+(?:temperature|temp\.?)(?:\s+range)?\s*"
    + OCR_CELSIUS_RANGE, re.IGNORECASE,
)
_TEMP_PAIR = re.compile(
    r"(?<!\w)(?P<label>" + _TEMP_LABEL + r")[^\d\n]{0,55}?"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*(?:[°º]\s*C|℃|Celsius)?\s*"
    r"(?:to|and|~|\.{2,3}|…|[–—-]|\s+)\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*(?:[°º]\s*C|℃|Celsius)?", re.IGNORECASE,
)
_TABLE_OPERATING_TEMP = re.compile(
    r"\b(?:operating|operational)\s+temperature(?:\s+range)?\d*\s+"
    r"(?:T\s*op\s+|T[A-Z]?\s+|from\s+)?(?P<low>" + _TEMP_NUMBER + r")\s*"
    r"(?:°\s*C\s*)?(?:to|~|[–—-]|(?=[+−–-]\d))\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*(?:°\s*C|º\s*C|℃|\uf0b0C)", re.IGNORECASE,
)
_OPERATION_RANGE_TEMP = re.compile(
    r"\b(?:specified\s+for\s+)?operation\s+over\s+(?:a\s+)?temperature\s+range\s+of\s+"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_OPERATES_OVER_TEMP = re.compile(
    r"\boperates\b[^.;]{0,100}?\bover\s+(?:a\s+)?(?:temperature\s+range\s+of\s+)?"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C\b(?:\s+temperature\s+range\b)?", re.IGNORECASE,
)
_RATED_TEMP = re.compile(
    r"Operating Ratings(?:\s*\(\d+\))*\s+Specified Temperature Range(?:\(\d+\))?"
    r"(?:\s*,?\s*T\s*MIN\s*(?:to|≤)\s*T\s*MAX)?(?:\s+See\(\d+\))?\s+"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_SPECIFIED_VARIANT_TEMP = re.compile(
    r"Specified Temperature Range(?:\(\d+\))?\s+T\s*MIN\s*≤\s*T\s*A\s*≤\s*T\s*MAX\s+"
    r"[A-Z0-9]+(?:,\s*[A-Z0-9]+)*\s+"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*≤\s*T\s*A\s*≤\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_FEATURE_TEMP = re.compile(
    r"(?:Wide|Operating) temperature range:\s*(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*"
    r"(?:to|~|[–—-])\s*(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_PRINTED_OCR_TEMP = re.compile(
    r"Operating Temperature\s+(?P<low>" + _TEMP_NUMBER + r")\s*qC\s*"
    r"(?:to|~)\s*(?P<high>" + _TEMP_NUMBER + r")\s*qC", re.IGNORECASE,
)
_VARIANT_TEMP = re.compile(
    r"Operating Temperature Range\s+(?:[A-Z][A-Z0-9]+(?:,\s*|\s+))+"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_INPUT_TEMP = re.compile(
    r"Temperature Input Range\s+(?P<low>" + _TEMP_NUMBER + r")\s+"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_COMBINED_TEMP = re.compile(
    r"Operating range:\s*" + NUMBER + r"\s*(?:to|~|[–—-])\s*" + NUMBER
    + r"\s*(?:kPa|Pa|bar),\s*(?P<low>" + _TEMP_NUMBER + r")\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_DUAL_TEMP = re.compile(
    r"(?:operating|operational) temperature\s+" + _TEMP_NUMBER + r"\s*°F\s*to\s*"
    + _TEMP_NUMBER + r"\s*°F\s*\((?P<low>" + _TEMP_NUMBER + r")\s*°C\s*to\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°C\)", re.IGNORECASE,
)
_CONTEXT_TEMP = re.compile(
    r"Operating range.{0,80}?\btemperature\s+(?P<low>" + _TEMP_NUMBER + r")\s*(?:to|~)\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*(?:°C|Celsius)", re.IGNORECASE,
)
_BRACKET_TEMP = re.compile(
    r"Operating temperature\s*[—–-]\s*(?P<low>" + _TEMP_NUMBER + r")\s*\[[^\]]+\]"
    r"\s*[—–-]\s*(?P<high>" + _TEMP_NUMBER + r")\s*\[[^\]]+\]\s*°\s*C", re.IGNORECASE,
)
_BRACKETED_CELSIUS_TEMP = re.compile(
    r"\b(?:working|operating|operational|service)\s+temperature\s*:?\s*"
    + _TEMP_NUMBER + r"\s*[°º]?\s*F\s*\[\s*(?P<low>" + _TEMP_NUMBER + r")\s*[°º]?\s*C\s*\]"
    r"\s*(?:[-–—]?\s*to\s*[-–—]?|[–—-])\s*"
    + _TEMP_NUMBER + r"\s*[°º]?\s*F\s*\[\s*(?P<high>" + _TEMP_NUMBER + r")\s*[°º]?\s*C\s*\]",
    re.IGNORECASE,
)
_REVERSED_TEMP = re.compile(
    r"(?<![\w.])(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C\s+"
    r"(?:operating|operational|working)\s+(?:temperature|temp\.?)(?:\s+range[s]?)?\b",
    re.IGNORECASE,
)
_WRAPPED_TEMP = re.compile(
    r"(?P<label>" + _TEMP_LABEL + r")[ \t]*:?\s*\n[ \t]*"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*°\s*C\s*(?:to|and|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*°\s*C", re.IGNORECASE,
)
_OVERPRINTED_TEMP = re.compile(
    r"\bOperatingOperating\s+TempTemp\s+(?P<low>" + _TEMP_NUMBER + r")\s*qC\s*"
    r"(?:to|~)\s*(?P<high>" + _TEMP_NUMBER + r")\s*qC", re.IGNORECASE,
)
_OPERATION_IN_RANGE = re.compile(
    r"\boperation\s+in\s+temperature[- ]ranges?\s+from\s+"
    r"(?P<low>" + _TEMP_NUMBER + r")\s+(?:up\s+to|to)\s+"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*[°º]\s*C", re.IGNORECASE,
)
_ALTERNATE_TEMP = re.compile(
    r"^.{0,60}?(?:,|/|\bor\b)\s*" + _TEMP_NUMBER + r"\s*[°º]\s*C\s*"
    r"(?:to|~|[–—-])\s*" + _TEMP_NUMBER + r"\s*[°º]\s*C", re.IGNORECASE,
)
_MOTOR_TEMP = re.compile(
    r"\boperating\s+temperature\s+range\s*:?\s*"
    r"(?:[–—-]\s*motor\s*)?"
    r"(?P<low>[−–+-]?\s*\d+(?:\.\d+)?)\s*\.\.\.\s*"
    r"(?P<high>[−–+-]?\s*\d+(?:\.\d+)?)"
    r"(?:\s*\(optional version\s+(?P<alt_low>[−–+-]?\s*\d+)\s*\.\.\.\s*"
    r"(?P<alt_high>[−–+-]?\s*\d+)\))?\s*[°º]\s*C", re.IGNORECASE,
)
_QUALIFIED_TEMP = re.compile(
    r"\boperating\s+temperature\s+range\s*:?\s*"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*[°º]\s*C\s*\(continuous\)\s*"
    r"(?P<alternate>" + _TEMP_NUMBER + r")\s*[°º]\s*C\s*\(intermittent\)",
    re.IGNORECASE,
)
_HUMIDITY_TEMPERATURE_RANGE = re.compile(
    r"\boperating\s+range\s*:\s*" + NUMBER + r"\s*(?:to|~|…|[–—-])\s*"
    + NUMBER + r"\s*%\s*RH\s*,\s*(?P<low>" + NUMBER + r")\s*"
    r"(?:to|~|…|[–—-])\s*(?P<high>" + NUMBER + r")\s*[°º]C\b",
    re.IGNORECASE,
)
_BRACKETED_DUAL_UNIT_TEMPERATURE = re.compile(
    r"\b(?:operating|operational)\s+temperature\s+range\d*\s*"
    r"(?P<low>" + _TEMP_NUMBER + r")\s*\[[^\]]+\]\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + _TEMP_NUMBER + r")\s*\[[^\]]+\]\s*[°º]\s*C\s*"
    r"\[\s*[°º]\s*F\s*\]", re.IGNORECASE,
)


def temperature_pairs(text: str):
    """Find explicit operating ranges in Celsius or Fahrenheit."""
    text = re.sub(r"[^\S\n]+", " ", text)
    flat = " ".join(text.split())
    conditional_load_ranges = (
        re.search(r"\bload\s*(?:<|≤|less than|below)\s*\d", flat, re.IGNORECASE)
        and re.search(r"\bload\s*(?:>|≥|>=|greater than|at least|at or above)\s*\d",
                      flat, re.IGNORECASE)
    )
    if conditional_load_ranges and re.search(
            r"\b(?:operating|operational)\s+temperature\s+range\b", flat, re.IGNORECASE):
        # A family with load-dependent temperature limits has no one range
        # until the user selects a load/configuration.
        return
    bracketed_ranges = list(_BRACKETED_DUAL_UNIT_TEMPERATURE.finditer(flat))
    if bracketed_ranges:
        for match in bracketed_ranges:
            low, high = parse_number(match.group("low")), parse_number(match.group("high"))
            if low <= high:
                yield match, low, high
        return
    sensor_ranges = list(_SENSOR_OPERATING_RANGE.finditer(flat))
    if sensor_ranges:
        for match in sensor_ranges:
            low = parse_number(match.group("temp_low"))
            high = parse_number(match.group("temp_high"))
            if low <= high:
                yield match, low, high
    humidity_ranges = list(_HUMIDITY_TEMPERATURE_RANGE.finditer(flat))
    if humidity_ranges:
        for match in humidity_ranges:
            low, high = parse_number(match.group("low")), parse_number(match.group("high"))
            if low <= high:
                yield match, low, high


    # A table's specified operating range is more precise than a neighboring
    # absolute-maximum range (for example, TMP303 lists both -40..125 °C and
    # -55..130 °C). Prefer the explicitly specified limit when both appear.
    specified = [match for match in _TEMP_PAIR.finditer(flat)
                 if re.search(r"\bspecified\s+(?:operating\s+)?(?:temperature|temp\.?|range)\b",
                              match.group(0), re.IGNORECASE)]
    if specified:
        for match in specified:
            low, high = parse_number(match.group("low")), parse_number(match.group("high"))
            if low <= high:
                yield match, low, high
        return


    for match in _QUALIFIED_TEMP.finditer(flat):
        low = parse_number(match.group("low"))
        for endpoint in ("high", "alternate"):
            high = parse_number(match.group(endpoint))
            if low <= high:
                yield match, low, high
        return
    motor_ranges = list(_MOTOR_TEMP.finditer(flat))
    if motor_ranges:
        for match in motor_ranges:
            pairs = [(match.group("low"), match.group("high"))]
            if match.group("alt_low"):
                pairs.append((match.group("alt_low"), match.group("alt_high")))
            for low, high in pairs:
                low, high = (parse_number("".join(v.split())) for v in (low, high))
                if low <= high:
                    yield match, low, high
        return
    for pattern in (_OPERATION_IN_RANGE, _OVERPRINTED_TEMP, _REVERSED_TEMP, _RATED_TEMP, _SPECIFIED_VARIANT_TEMP, _FEATURE_TEMP, _PRINTED_OCR_TEMP, _OCR_CELSIUS_TEMP,
                    _VARIANT_TEMP, _INPUT_TEMP, _BRACKET_TEMP, _BRACKETED_CELSIUS_TEMP, _COMBINED_TEMP,
                    _DUAL_TEMP, _CONTEXT_TEMP):
        matches = list(pattern.finditer(flat))
        if matches:
            for match in matches:
                low, high = parse_number(match.group("low")), parse_number(match.group("high"))
                if low <= high:
                    yield match, low, high
            return
    if re.search(r"absolute maximum ratings", flat, re.IGNORECASE):
        # An explicitly labelled operating range is distinct from an
        # unqualified absolute temperature limit.
        for match in _TABLE_OPERATING_TEMP.finditer(flat):
            if re.search(r"temperature\s+range\d*\b", match.group(0), re.IGNORECASE):
                low, high = parse_number(match.group("low")), parse_number(match.group("high"))
                if low <= high:
                    yield match, low, high
        return
    found = False
    for match in (*_WRAPPED_TEMP.finditer(text), *_TEMP_PAIR.finditer(text)):
        tail = text[match.end():].split("\n", 1)[0]
        if _ALTERNATE_TEMP.search(tail):
            continue
        label = match.group("label").lower()
        prefix = text[max(0, match.start() - 35):match.start()]
        if re.search(r"(?:storage|non.operating|survival|maximum|absolute|"
                     r"package\s+will\s+withstand)\s*$", prefix, re.IGNORECASE):
            continue
        if label == "temperature range" and prefix.rsplit("\n", 1)[-1].strip(" •*\t"):
            continue
        if label == "temperature range" and re.match(r"\s+of\b", text[match.start() + len(label):], re.IGNORECASE):
            continue
        if not re.search(r"[°º]\s*C|℃|Celsius", match.group(0), re.IGNORECASE):
            continue
        low, high = parse_number(match.group("low")), parse_number(match.group("high"))
        if low <= high:
            found = True
            yield match, low, high
    if not found:
        for pattern in (_TABLE_OPERATING_TEMP, _OPERATION_RANGE_TEMP, _OPERATES_OVER_TEMP):
            matches = list(pattern.finditer(flat))
            if matches:
                for match in matches:
                    low, high = parse_number(match.group("low")), parse_number(match.group("high"))
                    if low <= high:
                        yield match, low, high
                return
    if not found:
        for match in _LABELED_TEMP_RANGE.finditer(flat):
            prefix = flat[max(0, match.start() - 35):match.start()]
            if re.search(r"package\s+will\s+withstand\s*$", prefix, re.IGNORECASE):
                continue
            low_unit = match.group("low_unit")
            high_unit = match.group("high_unit")
            fahrenheit = high_unit.lower() in ("f", "fahrenheit")
            if low_unit and (low_unit.lower() in ("f", "fahrenheit")) != fahrenheit:
                continue
            unit = "°F" if fahrenheit else "°C"
            low = normalize(parse_number(match.group("low")), unit, "°C")
            high = normalize(parse_number(match.group("high")), unit, "°C")
            if low <= high:
                yield match, low, high


_STROKE_RANGE = re.compile(
    r"\bstroke(?:\s+length)?(?:\s+range)?\s*[:=]?\s*"
    r"(?P<low>" + NUMBER + r")\s*(?P<low_unit>mm|cm|m|inches?|[\"″])?\s*"
    r"(?:to|~|…|\.{2,}|[–—-])\s*"
    r"(?P<high>" + NUMBER + r")\s*(?P<high_unit>mm|cm|m|inches?|[\"″])?"
    r"(?=$|[\s),;])", re.IGNORECASE,
)


def stroke_pairs(text: str):
    """Return explicitly printed actuator stroke ranges with their source quote."""
    canonical = {"\"": "in", "″": "in", "inch": "in", "inches": "in"}
    for match in _STROKE_RANGE.finditer(text or ""):
        low_unit = (match.group("low_unit") or "").casefold()
        high_unit = (match.group("high_unit") or "").casefold()
        low_unit = canonical.get(low_unit, low_unit)
        high_unit = canonical.get(high_unit, high_unit)
        unit = low_unit or high_unit
        if not unit or (low_unit and high_unit and low_unit != high_unit):
            continue
        low, high = parse_number(match.group("low")), parse_number(match.group("high"))
        if low <= high:
            yield match, low, high, unit


RATED_VOLTAGE = r"(?:intended\s+for\s+operation\s+at|rated\s+at)\s*(\d+(?:\.\d+)?)\s*(VDC|V)(?!\w)"
INPUT_VOLTAGE = re.compile(
    r"(?:\binput\s+(?P<after>\d+(?:\.\d+)?)\s*volt\s*DC\b|"
    r"\b(?P<before>\d+(?:\.\d+)?)\s*VDC\s+input\b)", re.IGNORECASE,
)
_PRESSURE_PAIR = re.compile(
    r"(?:operating\s+pressure\s+range(?:\s+of)?|"
    r"pressure(?:\s+measuring|\s+measurement)?\s+range(?:\s+of)?|"
    r"pressure\s+sensor\s*[:=]|"
    r"pressure measurements from|operating range:)\s*[:=]?\s*"
    r"(?P<low>" + NUMBER + r")\s*(?:to|~|[–—-])\s*"
    r"(?P<high>" + NUMBER + r")\s*(?P<unit>MPa|kPa|hPa|Pa|bar)\b", re.IGNORECASE,
)
_SENSOR_OPERATING_RANGE = re.compile(
    r"\boperating\s+range\s*(?P<temp_low>" + NUMBER + r")\s*[‐‑‒–—-]\s*"
    r"(?P<temp_high>" + NUMBER + r")\s*[°º]C\s*,\s*"
    r"(?P<pressure_low>" + NUMBER + r")\s*[‐‑‒–—-]\s*"
    r"(?P<pressure_high>" + NUMBER + r")\s*hPa\b", re.IGNORECASE,
)


def pressure_pairs(text: str, allow_operating: bool = False):
    for match in _SENSOR_OPERATING_RANGE.finditer(text):
        low = parse_number(match.group("pressure_low"))
        high = parse_number(match.group("pressure_high"))
        if low <= high:
            yield match, low, high, "hPa"
    for match in _PRESSURE_PAIR.finditer(text):
        if (not allow_operating and match.group(0).lower().startswith("operating range:")
                and not re.search(r"pressure sensor|pressure transducer|barometer", text, re.IGNORECASE)):
            continue
        low, high = parse_number(match.group("low")), parse_number(match.group("high"))
        if low <= high:
            unit = {"mpa": "MPa", "kpa": "kPa", "hpa": "hPa",
                    "pa": "Pa", "bar": "bar"}[match.group("unit").lower()]
            yield match, low, high, unit


_EXPLICIT_ROWS = (
    ("rated_voltage", "V", re.compile(
        r"\brated\s+DC\s+voltage\s+(?P<value>" + NUMBER + r")\s*VDC\b", re.IGNORECASE)),
    ("rated_current", "A", re.compile(
        r"\brated\s+current\s*\(at\s+rated\s+(?:force|load|torque)(?:\s+capacity)?\)\s+"
        r"(?P<value>" + NUMBER + r")\s*amperes?\b", re.IGNORECASE)),
    ("force", "N", re.compile(
        r"\brated\s+force\s+capacity\s+(?P<imperial>" + NUMBER + r")\s*\("
        r"(?P<value>" + NUMBER + r")\)\s*LBS\s*\(N\)", re.IGNORECASE)),
    *((name, "°C", re.compile(
        r"\b" + endpoint + r"\s+(?:ambient\s+)?operating\s+temperature\s+range\s+"
        + NUMBER + r"\s*\((?P<value>" + NUMBER + r")\)\s*[°º]F\s*\(C\)", re.IGNORECASE))
      for name, endpoint in (("temperature_min", "minimum"), ("temperature_max", "maximum"))),
)


def explicit_rows(text):
    for name, unit, pattern in _EXPLICIT_ROWS:
        for match in pattern.finditer(text):
            value = parse_number(match.group("value"))
            if name == "force" and not math.isclose(parse_number(match.group("imperial")) * 4.44822,
                                                     value, rel_tol=.02):
                continue
            yield name, unit, match, value


def label_pattern(label: str) -> str:
    return r"\s+".join(re.escape(word) for word in label.split())


def quote_in_text(quote: str, text: str) -> bool:
    """Allow PDF line wrapping while requiring the same words and punctuation."""
    normalized = " ".join(quote.split())
    return bool(normalized) and normalized in " ".join(text.split())


def template(name: str) -> dict:
    return {"type": "object", "properties": TEMPLATES[name], "additionalProperties": False}


def validate_schema(schema: dict) -> dict:
    Draft202012Validator.check_schema(schema)
    if schema.get("type") != "object" or not isinstance(schema.get("properties"), dict):
        raise ValueError("Schema must be an object with properties.")
    if not 1 <= len(schema["properties"]) <= 50:
        raise ValueError("Schema must contain 1 to 50 fields.")
    for name, prop in schema["properties"].items():
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", name):
            raise ValueError("Invalid field name.")
        if not isinstance(prop, dict) or prop.get("type") not in (
            "number", "string", ["number", "null"], ["string", "null"]
        ) or any(key in prop for key in ("$ref", "oneOf", "anyOf", "allOf")):
            raise ValueError("Fields must be flat numbers or strings.")
        if prop.get("x-unit") and prop["x-unit"] not in UNITS:
            raise ValueError("Unsupported target unit.")
    if any(key in schema for key in ("$ref", "oneOf", "anyOf", "allOf", "patternProperties")):
        raise ValueError("Schema composition is unsupported.")
    return schema


def normalize(value: float | str, unit: str | None, target: str | None) -> float | str:
    if not target:
        return value
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError("Invalid numeric value.")
    if unit not in UNITS or target not in UNITS:
        raise ValueError("Incompatible or missing unit.")
    if UNITS[unit][0] == "°F" and UNITS[target][0] == "°C":
        return (value - 32) * 5 / 9
    if UNITS[unit][0] == "°C" and UNITS[target][0] == "°F":
        return value * 9 / 5 + 32
    if UNITS[unit][0] != UNITS[target][0]:
        raise ValueError("Incompatible or missing unit.")
    return value * UNITS[unit][1] / UNITS[target][1]


def supported(candidate: Candidate, page: Page, label: str) -> bool:
    source = candidate.source
    if source and source.table_cell is not None:
        cell = page.table_cells.get(source.table_cell)
        if (not cell or source.quote != cell["text"] or source.context != cell["header"]
                or source.part != cell.get("part")):
            return False
        if not any(item.lower() in cell["header"].lower() for item in table_labels_for(label)) or not candidate.unit:
            return False
        if not re.search(r"(?<!\w)" + re.escape(candidate.unit) + r"(?!\w)", cell["header"]):
            return False
        try:
            return (cell["number"] if "number" in cell else parse_number(cell["text"])) == candidate.value
        except ValueError:
            return False
    if not source or not quote_in_text(source.quote, page.text):
        return False
    if source.part and not source.part_verified and not quote_in_text(source.part, page.text):
        return False
    quote_lower = source.quote.lower()
    explicit_labels = {"Rated voltage": "rated_voltage", "Rated current": "rated_current",
                       "Rated force": "force", "Operating temperature minimum": "temperature_min",
                       "Operating temperature maximum": "temperature_max"}
    if label in explicit_labels:
        for name, unit, _, value in explicit_rows(source.quote):
            if name == explicit_labels[label] and candidate.unit == unit and candidate.value == value:
                return True
    scalar = table_scalar(source.quote, label, candidate.unit)
    if scalar and scalar == (candidate.value, candidate.unit):
        return True
    if (candidate.value, candidate.unit) in table_row_values(source.quote, label, candidate.unit):
        return True
    dimension = label.lower()
    if dimension in ("length", "width", "height"):
        for _, name, value, unit in explicit_dimensions(source.quote):
            if name == dimension and candidate.value == value and candidate.unit == unit:
                return True
    temperature_range = label.lower() in ("operating temperature minimum", "operating temperature maximum")
    if temperature_range:
        for _, low, high in temperature_pairs(source.quote):
            endpoint = low if label.lower().endswith("minimum") else high
            if candidate.unit == "°C" and candidate.value == endpoint:
                return True
    if label.lower() in ("minimum stroke", "maximum stroke"):
        for _, low, high, unit in stroke_pairs(source.quote):
            endpoint = low if label.lower() == "minimum stroke" else high
            if candidate.unit == unit and candidate.value == endpoint:
                return True
        return False
    matched_label = next((item for item in labels_for(label)
                          if re.search(r"(?<!\w)" + label_pattern(item) + r"(?!\w)", source.quote, re.IGNORECASE)), None)
    voltage_match = re.search(RATED_VOLTAGE, source.quote, re.IGNORECASE) if label == "Rated voltage" else None
    input_match = INPUT_VOLTAGE.search(source.quote) if label == "Rated voltage" else None
    if input_match and candidate.unit in ("V", "VDC"):
        return float(input_match.group("after") or input_match.group("before")) == candidate.value
    if label in ("Pressure range minimum", "Pressure range maximum"):
        allow = bool(re.search(r"pressure sensor|pressure transducer|barometer", page.text, re.IGNORECASE))
        for _, low, high, unit in pressure_pairs(source.quote, allow_operating=allow):
            return candidate.unit == unit and candidate.value == (low if label.endswith("minimum") else high)
    if voltage_match and candidate.unit in ("V", "VDC"):
        return float(voltage_match.group(1)) == candidate.value
    if not matched_label and not (temperature_range and re.search(TEMPERATURE_RANGE, source.quote, re.IGNORECASE)):
        return False
    if candidate.value is None:
        return False
    if isinstance(candidate.value, str):
        return candidate.value in source.quote
    if not candidate.unit:
        return False
    if temperature_range:
        match = re.search(TEMPERATURE_RANGE, source.quote, re.IGNORECASE)
        if match:
            endpoint = 1 if label.lower().endswith("minimum") else 2
            return candidate.unit == "°C" and float(match.group(endpoint).replace("−", "-").replace("–", "-")) == candidate.value
    pattern = r"(?<![\w.,])(" + NUMBER + r")\s*" + re.escape(candidate.unit) + r"(?!\w)"
    if any(parse_number(match.group(1)) == candidate.value
           for match in re.finditer(pattern, source.quote)):
        return True
    # Layout tables can place the unit in the header and the value in a cell.
    tail = source.quote.lower().split((matched_label or label).lower(), 1)[-1]
    numbers = re.findall(r"(?<![\w.,])(" + NUMBER + r")(?![\w.,])", tail)
    unit_present = re.search(r"(?<!\w)" + re.escape(candidate.unit) + r"(?!\w)", tail, re.IGNORECASE)
    return (bool(unit_present) and len(numbers) == 1
            and parse_number(numbers[0]) == candidate.value)


def validate_candidates(schema: dict, candidates: dict[str, list[Candidate]],
                        pages: list[Page], *, prefer_supported: bool = False) -> dict[str, FieldResult]:
    results = {}
    by_number = {page.number: page for page in pages}
    for name, prop in schema["properties"].items():
        valid = []
        issues = []
        seen_candidates = set()
        for candidate in candidates.get(name, []):
            identity = candidate_identity(candidate)
            if identity in seen_candidates:
                continue
            seen_candidates.add(identity)
            source = candidate.source
            if not source or source.page not in by_number or not supported(
                candidate, by_number[source.page], prop.get("description", name.replace("_", " "))
            ):
                issues.append("Evidence does not support the value and label.")
                continue
            try:
                value = normalize(candidate.value, candidate.unit, prop.get("x-unit"))
                Draft202012Validator(prop).validate(value)
                valid.append((value, candidate))
            except (ValueError, ValidationError) as error:
                issues.append(str(error))
        if prefer_supported:
            bound = [(value, candidate) for value, candidate in valid
                     if candidate.source.table_cell is not None
                     and by_number[candidate.source.page].table_cells.get(
                         candidate.source.table_cell, {}).get("variant_bound")]
            if bound:
                valid = bound
            if name in ("rated_voltage", "rated_current", "rated_speed", "rated_torque"):
                explicit = [(value, candidate) for value, candidate in valid
                            if re.search(r"\b(?:(?:rated|nominal)\s+(?:continuous\s+)?|continuous\s+rated\s+)(?:voltage|current|speed|torque)\b",
                                         candidate.source.context or candidate.source.quote, re.I)]
                if explicit:
                    valid = explicit
            # A printed column and its model row identify the value more
            # precisely than an unstructured mention of the same field.
            columns = [(value, candidate) for value, candidate in valid
                       if candidate.source.table_cell is not None
                       and by_number[candidate.source.page].table_cells.get(
                           candidate.source.table_cell, {}).get("column_bound")]
            if columns:
                valid = columns
        if prefer_supported and name in ("temperature_min", "temperature_max"):
            explicit = [(value, candidate) for value, candidate in valid if re.search(
                r"\b(?:operating|operational|operates|operation|specified)\b",
                candidate.source.quote, re.IGNORECASE)]
            if explicit:
                valid = explicit
        distinct = {str(value) for value, _ in valid}
        options = [{"id": candidate_identity(candidate), "value": value,
                    "raw": candidate.model_dump()} for value, candidate in valid]
        if valid and prefer_supported:
            # A rejected proposal cannot overturn a value supported by the document.
            issues.clear()
        if len(distinct) > 1:
            issues.append("Conflicting values or part variants.")
        if valid and len(distinct) == 1:
            value, candidate = valid[0]
            results[name] = FieldResult(value=value, unit=prop.get("x-unit"), raw=candidate,
                                        candidate_id=candidate_identity(candidate),
                                        issues=issues, candidates=options)
        else:
            if prop.get("x-required") or name in schema.get("required", []):
                issues.append("Required field is missing.")
            elif not issues:
                issues.append("No supported evidence found.")
            results[name] = FieldResult(unit=prop.get("x-unit"), issues=issues, candidates=options)
    for low, high in (("temperature_min", "temperature_max"),
                      ("pressure_range_min", "pressure_range_max"),
                      ("stroke_min", "stroke_max")):
        if low in results and high in results:
            a, b = results[low].value, results[high].value
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a > b:
                results[low].issues.append("Minimum exceeds maximum.")
                results[high].issues.append("Minimum exceeds maximum.")
    return results


def candidate_identity(candidate: Candidate) -> str:
    """Return a stable ID for one value and its exact PDF evidence."""
    payload = {
        "value": candidate.value,
        "unit": candidate.unit,
        "source": candidate.source.model_dump() if candidate.source else None,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:20]
