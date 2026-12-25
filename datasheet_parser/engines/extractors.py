"""Local extraction adapters for text, tables and OCR."""

import csv
import io
import re
import shutil
import subprocess
from pathlib import Path


from datasheet_parser.specs import (
    Candidate, Evidence, INPUT_VOLTAGE, NUMBER, OCR_CELSIUS_RANGE, Page, RATED_VOLTAGE,
    TEMPERATURE_RANGE, UNITS,
    explicit_dimensions, explicit_rows, inline_unit_values, label_pattern, labels_for, normalize, parse_number, pressure_pairs,
    stroke_pairs, table_row_values, table_scalar, temperature_pairs,
)


def printed_unit(text: str, target: str) -> str | None:
    for unit in sorted(UNITS, key=len, reverse=True):
        if not re.search(r"(?<!\w)" + re.escape(unit) + r"(?!\w)", text):
            continue
        try:
            normalize(1, unit, target)
            return unit
        except ValueError:
            pass
    return None


def part_label(text: str) -> str | None:
    text = text.strip()
    if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_-]{2,39}", text)
            and re.search(r"\d", text) and re.search(r"[A-Za-z]", text)):
        return text
    return None


def component_dimension(text: str, position: int) -> bool:
    """Reject an unqualified dimension belonging to a nearby accessory."""
    prefix = text[max(0, position - 180):position]
    owners = list(re.finditer(r"\b(cable|wire|wires|lead|shaft|connector|motor|overall)\b",
                              prefix, re.IGNORECASE))
    return bool(owners and owners[-1].group(1).lower() not in ("motor", "overall"))


def scalar_range_follows(text: str, end: int, unit: str) -> bool:
    """Do not turn the lower endpoint of a printed range into a scalar."""
    suffix = text[end:end + 80].split("\n", 1)[0]
    return bool(re.match(
        r"\s*(?:to|~|…|\.{2,}|[–—-])\s*" + NUMBER + r"\s*" + re.escape(unit) + r"(?!\w)",
        suffix, re.IGNORECASE,
    ))


def bus_clock_frequency(text: str, start: int, end: int) -> bool:
    """Reject interface clock rates when a sensor frequency is requested."""
    # PDF text extraction can interleave table values and headings between the
    # ``SCL`` label and its frequency row. Keep enough surrounding text to
    # preserve that relationship after whitespace normalization.
    context = " ".join(text[max(0, start - 300):min(len(text), end + 100)].split())
    return bool(re.search(
        r"\b(?:serial\s+bus\s+(?:active|inactive)|i2c|smbus|bus\s+clock)\b"
        r".{0,240}\b(?:scl|sda)\b.{0,180}\bfrequency\b|"
        r"\b(?:scl|sda)\b.{0,180}\bfrequency\b|"
        r"\b(?:serial\s+bus|i2c|smbus|bus\s+clock)\b.{0,240}\bfrequency\b|"
        r"\bfrequency\b.{0,80}\b(?:scl|sda|i2c|smbus)\b",
        context, re.IGNORECASE,
    ))


def match_fields(text: str, number: int, schema: dict) -> dict[str, list[Candidate]]:
    found = {}
    for match, name, value, unit in explicit_dimensions(text):
        if name in schema["properties"] and not component_dimension(text, match.start()):
            found.setdefault(name, []).append(Candidate(value=value, unit=unit,
                source=Evidence(page=number, quote=match.group(0))))
    for name, unit, match, value in explicit_rows(text):
        if name in schema["properties"]:
            if name == "stroke" and list(stroke_pairs(match.group(0))):
                continue
            if name not in ("temperature_min", "temperature_max") and scalar_range_follows(
                    text, match.end(), unit):
                continue
            found.setdefault(name, []).append(Candidate(value=value, unit=unit,
                source=Evidence(page=number, quote=match.group(0))))
    for name, prop in schema["properties"].items():
        label = prop.get("description", name.replace("_", " "))
        labels = "|".join(label_pattern(item) for item in labels_for(label))
        line_offset = 0
        for line_with_ending in text.splitlines(keepends=True):
            line = line_with_ending.rstrip("\r\n")
            line_start = line_offset
            line_offset += len(line_with_ending)
            if not re.match(r"(?:" + labels + r")(?!\w)", line.lstrip(), re.IGNORECASE):
                continue
            scalar = (None if name in ("temperature_min", "temperature_max")
                      else table_scalar(line, label, prop.get("x-unit")))
            if name == "stroke" and list(stroke_pairs(line)):
                scalar = None
            if scalar:
                value, unit = scalar
                if name == "frequency" and bus_clock_frequency(
                        text, line_start, line_start + len(line)):
                    continue
                found.setdefault(name, []).append(Candidate(value=value, unit=unit,
                    source=Evidence(page=number, quote=line.strip())))
        if name not in ("temperature_min", "temperature_max", "pressure_range_min", "pressure_range_max"):
            for line in text.splitlines():
                if name == "stroke" and list(stroke_pairs(line)):
                    continue
                if (name == "force" and re.search(r"\bpush\b", line, re.IGNORECASE)
                        and re.search(r"\bpull\b", line, re.IGNORECASE)):
                    continue
                for value, unit in table_row_values(line, label, prop.get("x-unit")):
                    found.setdefault(name, []).append(Candidate(
                        value=value, unit=unit, source=Evidence(page=number, quote=line.strip())))
        for match, value, unit in (() if name in ("length", "width", "height") else
                                   inline_unit_values(text, label, prop.get("x-unit"))):
            line_start = text.rfind("\n", 0, match.start()) + 1
            line_end = text.find("\n", match.end())
            line = text[line_start:] if line_end < 0 else text[line_start:line_end]
            if name == "stroke" and list(stroke_pairs(line)):
                continue
            if len(table_row_values(line, label, prop.get("x-unit"))) > 1:
                continue
            if name not in ("temperature_min", "temperature_max", "pressure_range_min",
                            "pressure_range_max") and scalar_range_follows(
                    match.string, match.end(), unit):
                continue
            if name == "frequency" and bus_clock_frequency(match.string, match.start(), match.end()):
                continue
            found.setdefault(name, []).append(Candidate(value=value, unit=unit,
                source=Evidence(page=number, quote=match.group(0))))
        if name in ("temperature_min", "temperature_max"):
            for match, low, high in temperature_pairs(text):
                found.setdefault(name, []).append(Candidate(
                    value=low if name == "temperature_min" else high, unit="°C",
                    source=Evidence(page=number, quote=match.group(0).strip()),
                ))
            # This fallback consumes only the "operates from" alternative.
            # Match that prefix first instead of evaluating all temperature
            # alternatives throughout every page and discarding the rest.
            operates_from = (r"\boperates\s+from\s*"
                             r"([−–+-]?\d+(?:\.\d+)?)\s*(?:°C|ºC|℃|Celsius)?\s*"
                             r"(?:to|~|…|\s+|[–—-])\s*"
                             r"([−–+-]?\d+(?:\.\d+)?)\s*(?:°C|ºC|℃|Celsius)")
            for match in re.finditer(operates_from, text, re.IGNORECASE):
                if name in found and any(c.source.quote == match.group(0).strip() for c in found[name]):
                    continue
                value = match.group(1 if name == "temperature_min" else 2)
                found.setdefault(name, []).append(Candidate(
                    value=float(value.replace("−", "-").replace("–", "-")), unit="°C",
                    source=Evidence(page=number, quote=match.group(0)),
                ))
            if name in found:
                continue
        if name in ("pressure_range_min", "pressure_range_max"):
            for match, low, high, unit in pressure_pairs(text):
                found.setdefault(name, []).append(Candidate(
                    value=low if name.endswith("min") else high, unit=unit,
                    source=Evidence(page=number, quote=match.group(0).strip()),
                ))
        if name in ("stroke_min", "stroke_max"):
            for match, low, high, unit in stroke_pairs(text):
                found.setdefault(name, []).append(Candidate(
                    value=low if name == "stroke_min" else high, unit=unit,
                    source=Evidence(page=number, quote=match.group(0).strip()),
                ))
        if name == "rated_voltage":
            for match in INPUT_VOLTAGE.finditer(text):
                found.setdefault(name, []).append(Candidate(
                    value=float(match.group("after") or match.group("before")), unit="V",
                    source=Evidence(page=number, quote=match.group(0)),
                ))
            for match in re.finditer(RATED_VOLTAGE, text, re.IGNORECASE):
                found.setdefault(name, []).append(Candidate(
                    value=float(match.group(1)), unit=match.group(2).upper(),
                    source=Evidence(page=number, quote=match.group(0)),
                ))
        if prop.get("type") in ("string", ["string", "null"]):
            for match in re.finditer(re.escape(label) + r"\s*[:=]\s*([^\n]+)", text, re.IGNORECASE):
                found.setdefault(name, []).append(Candidate(
                    value=match.group(1).strip(),
                    source=Evidence(page=number, quote=match.group(0)),
                ))
            continue
        labels = "(?:" + "|".join(label_pattern(item) for item in labels_for(label)) + ")"
        pattern = (r"(?<!\w)" + labels + r"(?:\s*[:=]\s*|\s+(?:of|at)\s+|\s+)(" + NUMBER + r")\s*"
                   r"(gf\.cm|gf·cm|gfcm|oz-in|N·m|N m|mNm|Nmm|Ncm|Nm|mV|VDC|V|mA|A|rpm|r/min|min-1|kN|kgf|lbf|lbs|lb|N|mm|cm|m|°C|degC|Celsius|kHz|Hz|kPa|Pa|bar)(?!\w)")
        for match in re.finditer(pattern, text, re.IGNORECASE):
            line_start = text.rfind("\n", 0, match.start()) + 1
            line_end = text.find("\n", match.end())
            line = text[line_start:] if line_end < 0 else text[line_start:line_end]
            if name == "stroke" and list(stroke_pairs(line)):
                continue
            row_values = table_row_values(line, label, prop.get("x-unit"))
            if len(row_values) > 1:
                if (name != "force" or not re.search(r"\bpush\b", line, re.IGNORECASE)
                        or not re.search(r"\bpull\b", line, re.IGNORECASE)):
                    continue
                maximum = max(normalize(value, unit, prop.get("x-unit"))
                              for value, unit in row_values)
                if normalize(parse_number(match.group(1)), match.group(2),
                             prop.get("x-unit")) != maximum:
                    continue
                found.setdefault(name, []).append(Candidate(
                    value=parse_number(match.group(1)), unit=match.group(2),
                    source=Evidence(page=number, quote=line.strip()),
                ))
                continue
            if name not in ("temperature_min", "temperature_max", "pressure_range_min",
                            "pressure_range_max") and scalar_range_follows(
                    text, match.end(), match.group(2)):
                continue
            if name == "frequency" and bus_clock_frequency(text, match.start(), match.end()):
                continue
            if name in ("length", "width", "height"):
                prefix = text[text.rfind("\n", 0, match.start()) + 1:match.start()]
                if not re.fullmatch(r"[ \t•*]*(?:(?:overall|motor)\s+){0,2}", prefix, re.IGNORECASE):
                    continue
                if not prefix.strip() and component_dimension(text, match.start()):
                    continue
            if name == "rated_voltage":
                prefix = text[max(0, match.start() - 45):match.start()]
                if re.search(r"(?:example|e\.g\.)\s*[:(]?\s*$", prefix, re.IGNORECASE):
                    continue
            unit = match.group(2)
            if unit in ("v", "a", "n"):
                unit = unit.upper()
            found.setdefault(name, []).append(Candidate(
                value=parse_number(match.group(1)), unit=unit,
                source=Evidence(page=number, quote=match.group(0)),
            ))
    return found


def text_extract(page: Page, schema: dict) -> dict[str, list[Candidate]]:
    primary = page.primary_text if page.primary_text is not None else page.text
    if getattr(page, "rotated_text", False):
        # The PDF reading order preserves prose but its table coordinates are
        # rotated. Avoid interpreting table cells as horizontal rows.
        subset = {k: v for k, v in schema["properties"].items()
                  if k in ("temperature_min", "temperature_max")}
        return match_fields(primary, page.number, {"properties": subset})
    candidates = match_fields(primary, page.number, schema)
    if page.reading_text is not None and page.reading_text != primary:
        for name, values in match_fields(page.reading_text, page.number, schema).items():
            candidates.setdefault(name, values)
        # Sorted PDF text can separate a dimension from its component label.
        for name in ("length", "width", "height"):
            if name not in candidates:
                continue
            kept = []
            for candidate in candidates[name]:
                quote = candidate.source.quote if candidate.source else ""
                matches = list(re.finditer(re.escape(quote), page.reading_text, re.IGNORECASE)) if quote else []
                if matches and all(component_dimension(page.reading_text, m.start()) for m in matches):
                    continue
                kept.append(candidate)
            candidates[name] = kept
    if page.native_words:
        from datasheet_parser.engines.native_tables import native_table_extract, word_rows
        native_rows = word_rows(page.native_words)
        for name, values in native_table_extract(page, schema).items():
            if name == "frequency":
                filtered = []
                for candidate in values:
                    source = candidate.source
                    row_index = (source.table_cell[1] if source and source.table_cell
                                 and len(source.table_cell) > 1 else None)
                    if row_index is None or not 0 <= row_index < len(native_rows):
                        filtered.append(candidate)
                        continue
                    row_start = max(0, row_index - 2)
                    row_end = min(len(native_rows), row_index + 2)
                    context = " ".join(
                        " ".join(word[4] for word in row)
                        for row in native_rows[row_start:row_end]
                    )
                    quote = source.quote if source else ""
                    positions = list(re.finditer(re.escape(quote), context, re.IGNORECASE)) if quote else []
                    if positions and any(bus_clock_frequency(context, match.start(), match.end())
                                         for match in positions):
                        continue
                    filtered.append(candidate)
                values = filtered
            if name in ("length", "width", "height") and page.reading_text:
                filtered = []
                for candidate in values:
                    quote = candidate.source.quote if candidate.source else ""
                    pattern = (r"\b" + name + r"\s*[:=]?\s*" + re.escape(quote)
                               + r"\s*" + re.escape(candidate.unit or "") + r"\b")
                    matches = list(re.finditer(pattern, page.reading_text, re.IGNORECASE))
                    if matches and all(component_dimension(page.reading_text, m.start()) for m in matches):
                        continue
                    filtered.append(candidate)
                values = filtered
            candidates.setdefault(name, []).extend(values)
    first_line = next((line.strip() for line in primary.splitlines() if line.strip()), "")
    heading = first_line.split()
    part = part_label(heading[0]) if heading else None
    if part and not any(part_label(word) for word in heading[1:]):
        for values in candidates.values():
            for candidate in values:
                if candidate.source and re.search(r"(?<!\w)" + re.escape(part) + r"(?!\w)", candidate.source.quote):
                    candidate.source.part = part
    return candidates


def join_ocr_temperature_lines(spans):
    """Join a nearby operating-temperature label and range using OCR coordinates."""
    labels = [(text, box) for text, box in spans if re.fullmatch(
        r"\s*(?:ambient\s+)?operating\s+(?:temperature|temp\.?)(?:\s+range)?\s*",
        text, re.IGNORECASE)]
    ranges = [(text, box) for text, box in spans
              if re.fullmatch(OCR_CELSIUS_RANGE, text.strip(), re.IGNORECASE)]
    joined = []
    for label, a in labels:
        options = []
        for value, b in ranges:
            height = max(a[3] - a[1], b[3] - b[1], 1)
            gap = b[1] - a[3]
            overlap = min(a[2], b[2]) - max(a[0], b[0])
            if 0 <= gap <= height * 1.5 and overlap > 0:
                options.append((gap, value, b))
        if len(options) != 1:
            continue
        _, value, b = options[0]
        joined.append((label.strip() + " " + value.strip(),
                       (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))))
    return joined


class OCREngine:
    def __init__(self):
        self.engine = None
        self.tesseract = shutil.which("tesseract")

    def extract(self, page: Page, schema: dict, *, corrupted: bool | None = None,
                force_paddle: bool = False) -> tuple[dict, Page]:
        """Extract OCR candidates while accepting the legacy corruption hint."""
        image_bytes = page.image
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n") and len(image_bytes) >= 24:
            image_width = int.from_bytes(image_bytes[16:20], "big")
            image_height = int.from_bytes(image_bytes[20:24], "big")
        else:
            from PIL import Image
            from io import BytesIO
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
            image_width, image_height = image.size
        fast_candidates = {}
        fast_page = None
        fast_text = ""
        if self.tesseract and not force_paddle:
            try:
                result = subprocess.run(
                    [self.tesseract, "stdin", "stdout", "-l", "eng", "tsv", "--psm", "6"],
                    input=image_bytes, capture_output=True, check=True, timeout=60,
                )
                groups = {}
                for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8")), delimiter="\t"):
                    if row["level"] != "5" or not row["text"].strip():
                        continue
                    key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
                    left, top = int(row["left"]), int(row["top"])
                    right, bottom = left + int(row["width"]), top + int(row["height"])
                    line = groups.setdefault(key, {"words": [], "box": [left, top, right, bottom]})
                    line["words"].append(row["text"])
                    line["box"] = [min(line["box"][0], left), min(line["box"][1], top),
                                   max(line["box"][2], right), max(line["box"][3], bottom)]
                spans = []
                scale_x, scale_y = page.width / image_width, page.height / image_height
                lines = []
                for line in groups.values():
                    text = " ".join(line["words"])
                    x0, y0, x1, y1 = line["box"]
                    box = (x0 * scale_x, y0 * scale_y, x1 * scale_x, y1 * scale_y)
                    lines.append(text)
                    spans.append((text, box))
                fast_text = "\n".join(lines)
                fast_page = Page(page.number, fast_text, image_bytes,
                                 page.width, page.height, page.features)
                fast_candidates = match_fields(fast_text, page.number, schema)
                for values in fast_candidates.values():
                    for candidate in values:
                        if candidate.source:
                            candidate.source.bbox = next((box for line, box in spans
                                                          if candidate.source.quote in line), None)
                if page.features.get("image_coverage", 0) >= .1:
                    try:
                        alternate = subprocess.run(
                            [self.tesseract, "stdin", "stdout", "-l", "eng", "--psm", "11"],
                            input=image_bytes, capture_output=True, check=True, timeout=60,
                        )
                        alternate_text = alternate.stdout.decode("utf-8").strip()
                        if alternate_text:
                            alternate_candidates = match_fields(alternate_text, page.number, schema)
                            fast_candidates = merge_alternate_ocr_candidates(
                                fast_candidates, alternate_candidates)
                            fast_text = fast_text + "\n" + alternate_text
                            fast_page = Page(page.number, fast_text, image_bytes,
                                             page.width, page.height, page.features)
                    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
                        pass
            except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
                fast_candidates, fast_page, fast_text = {}, None, ""

        missing_labeled_fields = self._has_unparsed_label(fast_text, fast_candidates, schema)
        if (not force_paddle and fast_page is not None and fast_text.strip()
                and not missing_labeled_fields):
            return fast_candidates, fast_page

        paddle_candidates, paddle_page = self._paddle(page, schema, image_bytes)
        for name, candidates in paddle_candidates.items():
            if not fast_candidates.get(name):
                fast_candidates[name] = candidates
        combined = fast_text + ("\n" if fast_text and paddle_page.text else "") + paddle_page.text
        enriched = Page(page.number, combined, image_bytes, page.width, page.height, page.features)
        return fast_candidates, enriched


    @staticmethod
    def _has_unparsed_label(text: str, candidates: dict, schema: dict) -> bool:
        if not text.strip():
            return True
        lines = text.splitlines()
        for name, prop in schema["properties"].items():
            if candidates.get(name):
                continue
            labels = labels_for(prop.get("description", name.replace("_", " ")))
            if name in ("temperature_min", "temperature_max"):
                labels = (*labels, "Operating temperature", "Operational temperature",
                          "Operation temperature", "Working temperature")
            label_pattern_any = re.compile(
                r"(?<!\w)(?:" + "|".join(label_pattern(label) for label in labels) + r")(?!\w)",
                re.IGNORECASE,
            )
            target = prop.get("x-unit")
            units = []
            for unit in UNITS:
                try:
                    normalize(1, unit, target)
                    units.append(unit)
                except (ValueError, TypeError):
                    pass
            unit_pattern = "|".join(re.escape(unit) for unit in sorted(units, key=len, reverse=True))
            unit_regex = re.compile(r"(?<!\w)(?:" + unit_pattern + r")(?!\w)", re.IGNORECASE)
            for index, line in enumerate(lines):
                label_match = label_pattern_any.search(line)
                if not label_match:
                    continue
                context = [line[label_match.end():]]
                for following in lines[index + 1:index + 3]:
                    # A numbered specification row is a boundary. Do not join
                    # its index to the preceding row's label and unit.
                    if re.match(r"^\s*\d{1,3}\s+[A-Za-z]", following):
                        break
                    if not following.strip():
                        break
                    context.append(following)
                nearby = " ".join(context)
                if unit_regex.search(nearby) and re.search(NUMBER, nearby):
                    return True
        return False

    def _paddle(self, page: Page, schema: dict, image_bytes: bytes):
        if self.engine is None:
            from paddleocr import PaddleOCR
            self.engine = PaddleOCR(ocr_version="PP-OCRv5", engine="transformers",
                                   device="cpu", use_doc_orientation_classify=True,
                                   use_doc_unwarping=False, use_textline_orientation=True)
        from PIL import Image
        from io import BytesIO
        import numpy as np
        image = Image.open(BytesIO(image_bytes)).convert("RGB")
        lines = []
        spans = []
        for result in self.engine.predict(np.asarray(image)):
            texts = result["rec_texts"]
            polygons = result.get("rec_polys", [])
            angle = (result.get("doc_preprocessor_res") or {}).get("angle", 0)
            lines.extend(texts)
            if not angle:
                for text, polygon in zip(texts, polygons):
                    xs, ys = zip(*polygon)
                    spans.append((text, (float(min(xs)) * page.width / image.width,
                                         float(min(ys)) * page.height / image.height,
                                         float(max(xs)) * page.width / image.width,
                                         float(max(ys)) * page.height / image.height)))
        reconstructed = join_ocr_temperature_lines(spans)
        lines.extend(text for text, _ in reconstructed)
        spans.extend(reconstructed)
        text = "\n".join(lines)
        enriched = Page(page.number, text, image_bytes, page.width, page.height, page.features)
        candidates = match_fields(text, page.number, schema)
        for values in candidates.values():
            for candidate in values:
                if candidate.source:
                    candidate.source.bbox = next((box for line, box in spans
                                                  if candidate.source.quote in line), None)
        return candidates, enriched


def merge_alternate_ocr_candidates(primary: dict, alternate: dict) -> dict:
    """Keep sign conflicts for review and use the second pass to fill OCR gaps."""
    merged = {name: list(values) for name, values in primary.items()}
    for name, values in alternate.items():
        if name in ("temperature_min", "temperature_max"):
            for candidate in values:
                duplicate = any(existing.value == candidate.value and existing.unit == candidate.unit
                                for existing in merged.get(name, []))
                if not duplicate:
                    merged.setdefault(name, []).append(candidate)
        elif not merged.get(name):
            merged[name] = list(values)
    return merged


class DoclingEngine:
    def __init__(self):
        self.converter = None

    def extract(self, path: Path, page: Page, schema: dict) -> tuple[dict, Page]:
        if self.converter is None:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption
            options = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
            self.converter = DocumentConverter(format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=options)
            })
        document = self.converter.convert(path, page_range=(page.number, page.number)).document
        enriched = Page(page.number, page.text, page.image, page.width, page.height, page.features)
        candidates = {}
        for table_index, table in enumerate(document.tables):
            cells = table.data.table_cells
            headers = [cell for cell in cells if cell.column_header]
            for header_cell in headers:
                header = header_cell.text.strip()
                for name, prop in schema["properties"].items():
                    label = prop.get("description", name.replace("_", " "))
                    unit = prop.get("x-unit")
                    if not unit or not any(item.lower() in header.lower() for item in labels_for(label)):
                        continue
                    actual_unit = printed_unit(header, unit)
                    if not actual_unit:
                        continue
                    for cell in cells:
                        if (cell.column_header or cell.start_col_offset_idx != header_cell.start_col_offset_idx
                                or cell.start_row_offset_idx < header_cell.end_row_offset_idx):
                            continue
                        value = cell.text.strip()
                        if not re.fullmatch(r"[−–+-]?\d+(?:\.\d+)?", value):
                            continue
                        key = (table_index, cell.start_row_offset_idx, cell.start_col_offset_idx)
                        row_label = next((c.text for c in cells if c.start_row_offset_idx == cell.start_row_offset_idx
                                          and c.start_col_offset_idx == 0), "")
                        part = part_label(row_label)
                        enriched.table_cells[key] = {"text": value, "header": header, "part": part}
                        candidates.setdefault(name, []).append(Candidate(
                            value=float(value.replace("−", "-").replace("–", "-")), unit=actual_unit,
                            source=Evidence(page=page.number, quote=value, context=header, table_cell=key, part=part),
                        ))
            # Some specification tables put labels and units in the first columns.
            for label_cell in cells:
                if label_cell.column_header:
                    continue
                row = [cell for cell in cells if cell.start_row_offset_idx == label_cell.start_row_offset_idx]
                for name, prop in schema["properties"].items():
                    label = prop.get("description", name.replace("_", " "))
                    unit = prop.get("x-unit")
                    if not unit or not any(item.lower() in label_cell.text.lower() for item in labels_for(label)):
                        continue
                    unit_cell = next((c for c in row if c.text.strip() in UNITS
                                      and printed_unit(c.text.strip(), unit)), None)
                    context = label_cell.text.strip() + (" " + unit_cell.text.strip() if unit_cell else "")
                    actual_unit = printed_unit(context, unit)
                    if not actual_unit:
                        continue
                    for cell in row:
                        if cell is label_cell or cell is unit_cell:
                            continue
                        value = cell.text.strip()
                        if not re.fullmatch(r"[−–+-]?\d+(?:\.\d+)?", value):
                            continue
                        key = (table_index, cell.start_row_offset_idx, cell.start_col_offset_idx)
                        column_label = next((c.text for c in headers
                                             if c.start_col_offset_idx == cell.start_col_offset_idx), "")
                        part = part_label(column_label)
                        enriched.table_cells[key] = {"text": value, "header": context, "part": part}
                        candidates.setdefault(name, []).append(Candidate(
                            value=float(value.replace("−", "-").replace("–", "-")), unit=actual_unit,
                            source=Evidence(page=page.number, quote=value, context=context, table_cell=key, part=part),
                        ))
        for name, values in text_extract(page, schema).items():
            candidates.setdefault(name, []).extend(values)
        return candidates, enriched
