"""Conservative table extraction from PDF word positions."""

import re

from datasheet_parser.specs import Candidate, Evidence, UNITS, normalize, table_labels_for

MOTOR_HEADER = re.compile(r"\bvalues\s+at\b.*\bnominal\s+voltage\b", re.I)
PART_NUMBER_HEADER = re.compile(r"\b(?:part|model)\s+(?:numbers?|nos?\.?|#)\b", re.I)
PART_NUMBER = re.compile(r"\d{3,12}")


def _part_code(text):
    """Recognize model-like identifiers while ignoring measurement tokens."""
    value = text.strip(" \t,;:()[]{}")
    compact = re.sub(r"\s+", " ", value)
    # Two adjacent uppercase words plus digits can be a printed model such as
    # "SMX 01". A title-case label followed by its value ("Load 2000") is not.
    if " " in compact and not re.fullmatch(r"[A-Z]{2,}\s+\d+[A-Z0-9-]*", compact):
        return None
    if not re.search(r"[A-Za-z]", compact) or not re.search(r"\d", compact):
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:V|VDC|A|mA|N|mm|cm|m|rpm|Hz|kHz|kg|°?C)", compact, re.I):
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:mm|cm|m)\s*/\s*(?:s|min|h)", compact, re.I):
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./_-]{1,39}", compact):
        return None
    letters = re.sub(r"[^A-Za-z]", "", compact)
    digits = re.sub(r"[^0-9]", "", compact)
    if len(letters) < 2 or len(digits) < 1:
        return None
    # Part identifiers tend to contain a separator or start with a short
    # alphabetic product prefix. This rejects common tokens such as IP54.
    compact_numeric_prefix = bool(re.fullmatch(r"\d{3,}[A-Z]{2,}", compact, re.IGNORECASE))
    if not re.search(r"[-_/]", compact) and len(letters) < 3 and not compact_numeric_prefix:
        return None
    return compact


def _motor_column_anchors(row):
    """Read a shared motor prefix and the complete printed suffix per column."""
    line = " ".join(word[4] for word in row)
    if not MOTOR_HEADER.search(line):
        return []
    for index in range(len(row) - 2):
        if not (re.fullmatch(r"\d{3,6}", row[index][4])
                and re.fullmatch(r"[A-Z]", row[index + 1][4])
                and row[index + 1][0] - row[index][2] <= 12):
            continue
        prefix = row[index][4] + row[index + 1][4]
        variants = []
        position = index + 2
        while position < len(row):
            word = row[position]
            if (re.fullmatch(r"\d+[.,]\d+", word[4]) and position + 1 < len(row)
                    and re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", row[position + 1][4])
                    and row[position + 1][0] - word[2] <= 12):
                position += 2
                continue
            match = re.fullmatch(r"(\d{3})([A-Z][A-Z0-9]*)?", word[4])
            if not match:
                break
            suffix = match.group(2) or ""
            end = word
            following = position + 1
            while following < len(row):
                next_word = row[following]
                if (next_word[0] - end[2] > 12
                        or not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", next_word[4])):
                    break
                suffix += next_word[4]
                end = next_word
                following += 1
            if not suffix:
                break
            variants.append((position, word, prefix + match.group(1) + suffix))
            position = following
        return variants
    return []


def _numeric_part_anchors(rows, row_index, line):
    """Find numeric IDs on the heading row or within the next four rows."""
    heading = PART_NUMBER_HEADER.search(line)
    if not heading:
        return []

    row = rows[row_index]
    start = len(line[:heading.end()].split())
    inline = [(row_index, index, word, word[4], False)
              for index, word in enumerate(row)
              if index >= start and PART_NUMBER.fullmatch(word[4])]
    if inline:
        return inline

    heading_y = (row[0][1] + row[0][3]) / 2
    for following_index in range(row_index + 1, min(len(rows), row_index + 5)):
        following = rows[following_index]
        y = (following[0][1] + following[0][3]) / 2
        if y - heading_y > 55:
            break
        numeric = [(following_index, index, word, word[4], False)
                   for index, word in enumerate(following)
                   if PART_NUMBER.fullmatch(word[4])]
        if numeric:
            return numeric
    return []


def _part_anchors(rows):
    anchors = []
    for row_index, row in enumerate(rows):
        line = " ".join(word[4] for word in row)
        # Some motor tables print a shared model prefix followed by a short
        # variant code over each column: "2237 S 006 CXR 012 CXR ...".
        # Retain the column position and assemble only explicitly printed
        # components; a selected full part can then identify its column.
        variants = _motor_column_anchors(row)
        if variants:
            anchors.extend((row_index, position, word, code, True)
                           for position, word, code in variants)
            continue
        for index, word in enumerate(row):
            part = _part_code(word[4])
            if part:
                anchors.append((row_index, index, word, part, False))
            if index + 1 < len(row):
                joined = word[4].strip("-_/ ") + " " + row[index + 1][4].strip("-_/ ")
                part = _part_code(joined)
                if part and re.fullmatch(r"[A-Za-z]{2,}\s+\d+[A-Za-z0-9-]*", joined):
                    anchors.append((row_index, index, word, part, False))
        # Numeric manufacturer part numbers are common in variant tables.
        # Only treat them as identifiers after a nearby explicit part/model
        # heading, then bind them to values by their column positions.
        anchors.extend(_numeric_part_anchors(rows, row_index, line))
    return anchors


def _variant_section_ends(rows, anchors):
    """Find the last contiguous row for each printed motor header once."""
    ends = {}
    for anchor_row in {row for row, _, _, _, variant in anchors if variant}:
        previous_y = (rows[anchor_row][0][1] + rows[anchor_row][0][3]) / 2
        end = anchor_row
        for index in range(anchor_row + 1, len(rows)):
            row = rows[index]
            y = (row[0][1] + row[0][3]) / 2
            line = " ".join(word[4] for word in row)
            if MOTOR_HEADER.search(line):
                break
            if y - previous_y > 45 and (
                y - previous_y > 90 or not re.search(
                    r"\brated\s+values\s+for\s+continuous\s+operation\b", line, re.I
                )
            ):
                break
            end, previous_y = index, y
        ends[anchor_row] = end
    return ends


def _parts_for_cell(rows, anchors, row_index, value_word, value_index, variant_ends=None):
    x = center(value_word)
    y = (value_word[1] + value_word[3]) / 2
    # A model code on the same row is the strongest association. This covers
    # tables whose first column is the model and later columns are its specs.
    same_row = [(x - center(word), part) for r, _, word, part, _ in anchors
                if r == row_index and center(word) < x - 2]
    if same_row:
        nearest = min(gap for gap, _ in same_row)
        return list(dict.fromkeys(part for gap, part in same_row if gap <= nearest + 10))
    # Otherwise bind a part header above the value in the same column. A
    # modest vertical window avoids carrying a title into a separate table.
    nearby = []
    for anchor_row, _, word, part, variant_column in anchors:
        if anchor_row >= row_index:
            continue
        anchor_y = (word[1] + word[3]) / 2
        gap = y - anchor_y
        dx = abs(center(word) - x)
        continuous = True
        if variant_column:
            if variant_ends is not None:
                continuous = row_index <= variant_ends[anchor_row]
            else:
                continuous = _variant_section_ends(rows[:row_index + 1], [
                    (anchor_row, 0, word, part, True)
                ])[anchor_row] >= row_index
        if continuous and 0 <= gap <= (600 if variant_column else 135) and dx <= max(18 if variant_column else 42, value_word[2] - value_word[0] + (8 if variant_column else 25)):
            nearby.append((gap, dx, part))
    if nearby:
        nearest_x = min(dx for _, dx, _ in nearby)
        return list(dict.fromkeys(part for _, dx, part in nearby if dx <= nearest_x + 10))
    return []


def word_rows(words):
    rows = []
    for word in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        center = (word[1] + word[3]) / 2
        if not rows or abs(center - rows[-1][0]) > 3:
            rows.append((center, []))
        rows[-1][1].append(word)
    return [sorted(row, key=lambda w: w[0]) for _, row in rows]


def center(word):
    return (word[0] + word[2]) / 2


def number(text):
    # Reject ranges, tolerances, identifiers and ambiguous thousands separators.
    if re.fullmatch(r"[+-]?\d{1,3}(?:[’'ʼ\u2009\u202f]\d{3})+", text):
        return float(re.sub(r"[’'ʼ\u2009\u202f]", "", text))
    if not (re.fullmatch(r"[+-]?\d+(?:\.\d+|,\d{1,2})?", text)
            or re.fullmatch(r"[+-]?0,\d{3,4}", text)):
        return None
    return float(text.replace(",", "."))


def unit_token(text):
    return text.strip("[]() ")


def table_label_match(name, label, text):
    if (name == "rated_current" and re.search(r"\bno[\s-]*load\b", text, re.IGNORECASE)
            and not re.search(r"\brated[\s-]+load\b", text, re.IGNORECASE)):
        return None
    for alias in table_labels_for(label):
        if (name == "rated_current" and alias == "Current"
                and re.search(r"\b(?:input|output)\s+pin\b", text, re.IGNORECASE)):
            continue
        if (name == "rated_speed" and alias == "Speed"
                and re.search(r"\bno[\s-]*load\b", text, re.IGNORECASE)):
            continue
        if re.search(r"\b" + re.escape(alias) + r"\b", text, re.IGNORECASE):
            return alias
    return None


def scalar_range_follows(row, value_index, unit):
    """Reject a first range endpoint when the row is a variable specification."""
    tail = " ".join(word[4] for word in row[value_index + 1:])
    return bool(re.match(
        r"\s*(?:" + re.escape(unit) + r"\s*)?(?:to|~|…|\.{2,}|[–—-])\s*[+-]?\d",
        tail, re.IGNORECASE,
    ))


def numeric_words(row):
    """Join tightly spaced thousands groups within a printed table cell."""
    values = []
    index = 0
    while index < len(row):
        word = row[index]
        if re.fullmatch(r"[+-]?\d{1,3}", word[4]):
            while index + 1 < len(row):
                following = row[index + 1]
                if not re.fullmatch(r"\d{3}", following[4]) or following[0] - word[2] > 4:
                    break
                word = (word[0], min(word[1], following[1]), following[2],
                        max(word[3], following[3]), word[4] + " " + following[4])
                index += 1
        value = number(word[4].replace(" ", ""))
        if value is not None:
            values.append((index, word, value))
        index += 1
    return values


def numeric_like(text):
    return bool(re.fullmatch(r"[+-]?\d+(?:[.,’'ʼ\u2009\u202f]\d+)*", text))


def _stock_columns(rows):
    """Bind numbered nominal rows to numeric SKUs in the stock table above."""
    specs = {1: ("voltage", "V"), 4: ("speed", "rpm"), 5: ("torque", "mNm"), 6: ("current", "A")}
    result = {}
    for index, heading in enumerate(rows):
        if [w[4].lower() for w in heading[:4]] != ["stock", "program", "part", "numbers"]:
            continue
        parts = []
        for end in range(index + 1, min(index + 13, len(rows))):
            row = rows[end]
            if [w[4].lower() for w in row[:4]] == ["values", "at", "nominal", "voltage"]:
                break
            parts.extend(w for w in row if re.fullmatch(r"\d{6}", w[4]))
        else:
            continue
        if not parts:
            continue
        section = {}
        for offset in range(1, 7):
            row_index = end + offset
            if row_index >= len(rows):
                break
            row = rows[row_index]
            ordinal = str(offset)
            label_at = 1
            if row[0][4] != ordinal:
                # The PDF text layer can join the ordinal and label into one
                # word. Keep the original word positions for the value cells.
                prefix = "nominal" if offset in specs else "no"
                if row[0][4].lower() != ordinal + prefix:
                    break
                label_at = 0
            if offset not in specs:
                if label_at == 0 and (len(row) < 2 or row[1][4].lower() != "load"):
                    break
                continue
            field, unit = specs[offset]
            field_at = label_at + 1
            if len(row) <= field_at or row[field_at][4].lower() != field:
                break
            if label_at and row[label_at][4].lower() != "nominal":
                break
            unit_at = next((i for i, w in enumerate(row[field_at + 1:], field_at + 1)
                            if w[4] == unit), None)
            if unit_at is None:
                break
            cells = [(i + unit_at + 1, w, value) for i, w, value in numeric_words(row[unit_at + 1:])]
            if not cells or len(cells) != len(row) - unit_at - 1:
                break
            section[field] = (row_index, unit, cells)
        if len(section) != len(specs):
            continue
        voltage = section["voltage"][2]
        columns = [[] for _ in voltage]
        for word in parts:
            distances = sorted((abs(word[2] - cell[1][2]), i) for i, cell in enumerate(voltage))
            gap, column = distances[0]
            if gap <= 12 and (len(distances) == 1 or distances[1][0] - gap > 3):
                columns[column].append(word[4])
        if not all(columns) or len({part for col in columns for part in col}) != sum(map(len, columns)):
            continue
        for field, (row_index, unit, cells) in section.items():
            if len(cells) == len(voltage) and all(
                    abs(cell[1][2] - ref[1][2]) <= 7 for cell, ref in zip(cells, voltage)):
                result[row_index] = ("rated_" + field, field, unit, cells, columns)
    return result


def _maxon_winding_columns(page, rows, schema):
    """Extract Maxon DCX values by their printed nominal-voltage winding column."""
    title = re.search(r"\b(DCX\s+\d+\s+[A-Z])\b", (page.text or "")[:600], re.I)
    if not title or "rated_voltage" not in schema["properties"]:
        return {}, []
    family = " ".join(title.group(1).upper().split())
    motor_data = next((index for index, row in enumerate(rows)
                       if re.search(r"\bMotor\s+Data\b", " ".join(word[4] for word in row), re.I)), None)
    if motor_data is None:
        return {}, []

    voltage_row = None
    voltage_unit = None
    voltage_cells = []
    for index in range(motor_data + 1, min(motor_data + 5, len(rows))):
        row = rows[index]
        line = " ".join(word[4] for word in row)
        matched = table_label_match("rated_voltage", schema["properties"]["rated_voltage"].get(
            "description", "Rated voltage"), line)
        if not matched:
            continue
        unit = next(((position, word, unit_token(word[4])) for position, word in enumerate(row)
                     if unit_token(word[4]) in ("V", "VDC")), None)
        if not unit:
            continue
        cells = [(position, word, value) for position, word, value in numeric_words(row)
                 if position > unit[0]]
        if len(cells) < 2 or len({value for _, _, value in cells}) != len(cells):
            continue
        voltage_row, voltage_unit, voltage_cells = index, unit[2], cells
        break
    if voltage_row is None:
        return {}, []

    columns = []
    for _, _, value in voltage_cells:
        rendered = format(value, "g")
        columns.append({
            "part": f"{family} winding {rendered} V",
            "voltage": value,
        })

    results = {"rated_voltage": []}
    for column, ((_, word, value), variant) in enumerate(zip(voltage_cells, columns)):
        key = (-2, voltage_row, column)
        header = f"Nominal voltage {voltage_unit}"
        page.table_cells[key] = {
            "text": word[4], "header": header, "part": variant["part"],
            "number": value, "variant_bound": True, "column_bound": True,
            "winding_selection": True,
        }
        results["rated_voltage"].append(Candidate(
            value=value, unit=voltage_unit,
            source=Evidence(page=page.number, quote=word[4], context=header,
                            part=variant["part"], table_cell=key,
                            bbox=tuple(float(item) for item in word[:4])),
        ))

    voltage_centers = [center(word) for _, word, _ in voltage_cells]
    widest_gap = max((right - left for left, right in zip(voltage_centers, voltage_centers[1:])),
                     default=36.0)
    voltage_top = (rows[voltage_row][0][1] + rows[voltage_row][0][3]) / 2
    supported_fields = (
        ("rated_current", "Rated current"),
        ("rated_torque", "Rated torque"),
        ("rated_speed", "Rated speed"),
    )
    for row_index in range(voltage_row + 1, len(rows)):
        row = rows[row_index]
        if (row[0][1] + row[0][3]) / 2 - voltage_top > 150:
            break
        line = " ".join(word[4] for word in row)
        if not re.search(r"\b(?:nominal|rated)\b", line, re.I):
            continue
        matched_name = next((name for name, label in supported_fields
                             if name in schema["properties"] and
                             table_label_match(name, label, line)), None)
        if not matched_name:
            continue
        target = schema["properties"][matched_name].get("x-unit")
        unit_entry = next(((position, unit_token(word[4])) for position, word in enumerate(row)
                           if unit_token(word[4]) in UNITS), None)
        if not unit_entry:
            continue
        unit_index, unit = unit_entry
        try:
            normalize(1, unit, target)
        except ValueError:
            continue
        cells = [(position, cell, number) for position, cell, number in numeric_words(row)
                 if position > unit_index]
        if len(cells) != len(columns):
            continue
        centers = [center(cell) for _, cell, _ in cells]
        if any(abs(actual - expected) > widest_gap * .48
               for actual, expected in zip(centers, voltage_centers)):
            continue
        label_text = " ".join(word[4] for word in row[:unit_index]
                              if not re.fullmatch(r"\d{1,2}_", word[4]))
        header = f"{label_text} {unit}".strip()
        for column, ((_, cell_word, value), variant) in enumerate(zip(cells, columns)):
            key = (-2, row_index, column)
            page.table_cells[key] = {
                "text": cell_word[4], "header": header, "part": variant["part"],
                "number": value, "variant_bound": True, "column_bound": True,
                "winding_selection": True,
            }
            results.setdefault(matched_name, []).append(Candidate(
                value=value, unit=unit,
                source=Evidence(page=page.number, quote=cell_word[4], context=header,
                                part=variant["part"], table_cell=key,
                                bbox=tuple(float(item) for item in cell_word[:4])),
            ))
    return results, [variant["part"] for variant in columns]


def _maximum_dynamic_load(rows):
    """Find the largest load in an explicitly labelled Dynamic table column."""
    for header_index, row in enumerate(rows):
        heading = " ".join(word[4] for word in row)
        if not re.search(r"\bload\s*\(\s*lbs?\s*\)", heading, re.IGNORECASE):
            continue
        load_unit = "lbs" if re.search(r"\blbs\b", heading, re.IGNORECASE) else "lb"
        for column_index in range(header_index + 1, min(header_index + 4, len(rows))):
            column_row = rows[column_index]
            dynamic = next((word for word in column_row
                            if re.fullmatch(r"dynamic", word[4], re.IGNORECASE)), None)
            static = next((word for word in column_row
                          if re.fullmatch(r"static", word[4], re.IGNORECASE)), None)
            if not dynamic or not static or center(dynamic) >= center(static):
                continue
            divider = (center(dynamic) + center(static)) / 2
            values = []
            for data_index in range(column_index + 1, min(column_index + 30, len(rows))):
                data = rows[data_index]
                numeric = [(word, value) for _, word, value in numeric_words(data)
                           if center(word) < divider]
                if not numeric:
                    break
                word, value = min(numeric, key=lambda item: abs(center(item[0]) - center(dynamic)))
                if abs(center(word) - center(dynamic)) > 32:
                    break
                values.append((value, word, data_index))
            if values:
                value, word, data_index = max(values, key=lambda item: item[0])
                word_index = next(index for index, item in enumerate(rows[data_index])
                                  if item is word)
                return value, load_unit, word, data_index, word_index
    return None


def _part_specific_pressure_ranges(row):
    """Yield pressure endpoints printed beside a model identifier in a table row."""
    units = {unit.casefold(): unit for unit in UNITS if UNITS[unit][0] == "Pa"}
    anchors = [(index, word, part) for index, word in enumerate(row)
               if re.fullmatch(r"\d{3,}[A-Z]{2,}", word[4], re.IGNORECASE)
               and (part := _part_code(word[4]))]
    numbers = numeric_words(row)
    for anchor_index, anchor, part in anchors:
        next_anchor_x = min((center(word) for _, word, _ in anchors
                             if center(word) > center(anchor)), default=float("inf"))
        cells = [(index, word, value) for index, word, value in numbers
                 if center(word) > center(anchor) + 2 and center(word) < next_anchor_x]
        for low_cell, high_cell in zip(cells, cells[1:]):
            low_index, low_word, low = low_cell
            high_index, high_word, high = high_cell
            low_unit = next(((index, units[word[4].casefold()])
                             for index, word in enumerate(row)
                             if low_index < index < high_index
                             and word[4].casefold() in units), None)
            high_unit = next(((index, units[word[4].casefold()])
                              for index, word in enumerate(row)
                              if index > high_index and center(word) < next_anchor_x
                              and word[4].casefold() in units), None)
            if not low_unit or not high_unit:
                continue
            between = " ".join(word[4] for word in row[low_unit[0] + 1:high_index])
            if not re.search(r"\bto\b", between, re.IGNORECASE) or low > high:
                continue
            yield (part, low, low_unit[1], low_word, low_index,
                   high, high_unit[1], high_word, high_index)
            break


def native_table_extract(page, schema):
    rows = word_rows(page.native_words)
    part_anchors = _part_anchors(rows)
    variant_ends = _variant_section_ends(rows, part_anchors)
    found = {}
    maxon_candidates, _ = _maxon_winding_columns(page, rows, schema)
    for name, values in maxon_candidates.items():
        found.setdefault(name, []).extend(values)

    def add(name, value, unit, header, word, row, column, *, column_bound=False,
            document_identity_bindable=False, parts=None):
        quote = word[4]
        box = tuple(float(x) for x in word[:4])
        geometric_parts = parts is None
        if geometric_parts:
            parts = _parts_for_cell(rows, part_anchors, row, word, column, variant_ends) or [None]
        for part_index, part in enumerate(parts):
            key = (-1, row, column, part_index) if len(parts) > 1 else (-1, row, column)
            variant_bound = geometric_parts and any(anchor_part == part and is_variant and anchor_row < row
                                for anchor_row, _, _, anchor_part, is_variant in part_anchors)
            page.table_cells[key] = {"text": quote, "header": header, "part": part,
                                     "number": value, "variant_bound": variant_bound,
                                     "column_bound": column_bound and bool(part),
                                     "document_identity_bindable": document_identity_bindable}
            found.setdefault(name, []).append(Candidate(value=value, unit=unit, source=Evidence(
                page=page.number, quote=quote, context=header, part=part, table_cell=key, bbox=box)))

    if "force" in schema["properties"]:
        maximum_load = _maximum_dynamic_load(rows)
        if maximum_load:
            value, unit, word, row_index, column_index = maximum_load
            add("force", value, unit, "Dynamic Load (lbs)", word,
                row_index, column_index, document_identity_bindable=True)

    if {"pressure_range_min", "pressure_range_max"} <= schema["properties"].keys():
        for row_index, row in enumerate(rows):
            for part, low, low_unit, low_word, low_column, high, high_unit, high_word, high_column in \
                    _part_specific_pressure_ranges(row):
                add("pressure_range_min", low, low_unit,
                    f"Pressure range minimum {low_unit}", low_word, row_index, low_column,
                    parts=[part])
                add("pressure_range_max", high, high_unit,
                    f"Pressure range maximum {high_unit}", high_word, row_index, high_column,
                    parts=[part])

    stock_rows = _stock_columns(rows) if "Stock program" in page.text else {}
    for row_index, row in enumerate(rows):
        if stock := stock_rows.get(row_index):
            name, field, unit, cells, columns = stock
            prop = schema["properties"].get(name, {})
            if prop.get("x-unit") == {"voltage": "V", "speed": "rpm", "torque": "N m", "current": "A"}[field]:
                for (column, word, value), parts in zip(cells, columns):
                    add(name, value, unit, f"Nominal {field} {unit}", word, row_index, column,
                        column_bound=True, parts=parts)
                continue
        line = " ".join(w[4] for w in row)
        for name, prop in schema["properties"].items():
            target = prop.get("x-unit")
            if not target or name in ("temperature_min", "temperature_max", "pressure_range_min", "pressure_range_max"):
                continue
            label = prop.get("description", name.replace("_", " "))
            matched = table_label_match(name, label, line)
            if matched and not re.match(r"(?:\d{1,3}\s+)?" + re.escape(matched) + r"\b",
                                        line, re.IGNORECASE):
                matched = None
            if matched:
                for index, word in enumerate(row):
                    unit = unit_token(word[4])
                    try:
                        normalize(1, unit, target)
                    except ValueError:
                        continue
                    # Adjacent tables can share a horizontal row. Stop at the
                    # next label so its values cannot become variants of this one.
                    following = []
                    for cell in row[index + 1:]:
                        if not numeric_like(cell[4]) and cell[4] not in ("|", "/", "–", "−", "-"):
                            break
                        following.append(cell)
                    values = [(j + index + 1, w, value) for j, w, value in numeric_words(following)]
                    if values:
                        for j, value_word, value in values:
                            if not scalar_range_follows(row, j, unit):
                                add(name, value, unit, matched + " " + unit, value_word, row_index, j)
                    elif not values:
                        # Some tables put the unit after all variant columns.
                        preceding = [(j, word, value) for j, word, value in numeric_words(row[:index])
                                     if not (j == 0 and re.fullmatch(r"\d{1,3}", word[4]))]
                        for j, value_word, value in preceding:
                            if not scalar_range_follows(row, j, unit):
                                add(name, value, unit, matched + " " + unit, value_word, row_index, j)
                    break

        # Multi-line column headers above a units row and one or more data rows.
        units = [(i, w, unit_token(w[4])) for i, w in enumerate(row)
                 if unit_token(w[4]) in UNITS or
                 (i > 0 and i + 1 < len(row) and row[i - 1][4] == "[" and row[i + 1][4] == "]")]
        if len(units) < 2 or row_index < 1 or row_index + 1 >= len(rows):
            continue
        unit_positions = [center(w) for _, w, _ in units]
        positions = list(unit_positions)
        # A neighboring specification may have a label and numbers but no
        # printed unit. It still needs a boundary to keep its header and
        # values out of the adjacent rated column.
        first_values = [center(w) for w in rows[row_index + 1] if numeric_like(w[4])]
        if len(first_values) >= 4:
            for x in first_values:
                if (min(unit_positions) - 10 < x < max(unit_positions) + 100
                        and all(abs(x - p) > 22 for p in positions)):
                    positions.append(x)
        positions.sort()
        all_bounds = [(positions[p] - 35 if p == 0 else (positions[p - 1] + positions[p]) / 2,
                       positions[p] + 35 if p == len(positions) - 1 else (positions[p] + positions[p + 1]) / 2)
                      for p in range(len(positions))]
        bounds = [all_bounds[positions.index(x)] for x in unit_positions]
        data_rows = []
        for data in rows[row_index + 1:row_index + 51]:
            occupied = sum(any(left < center(w) <= right and numeric_like(w[4]) for w in data)
                           for left, right in bounds)
            if occupied < max(2, (len(units) + 1) // 2):
                break
            data_rows.append(data)
        if not data_rows:
            continue
        # Header words belong to the nearest unit column. A text margin
        # crosses adjacent columns in compact motor tables.
        unit_y = (row[0][1] + row[0][3]) / 2
        previous = [line for line in rows[max(0, row_index - 8):row_index]
                    if unit_y - (line[0][1] + line[0][3]) / 2 <= 65]
        groups = []
        for line in previous:
            joined = " ".join(w[4] for w in line)
            if re.search(r"\b(?:no[ -]*load|rated[ -]+load|stall|starting)\b", joined, re.I):
                for i, w in enumerate(line):
                    if re.fullmatch(r"stall|starting", w[4], re.I):
                        groups.append((center(w), w[4].lower()))
                    elif re.fullmatch(r"no|rated", w[4], re.I) and i + 1 < len(line):
                        following = line[i + 1]
                        if re.fullmatch(r"load", following[4], re.I) and following[0] - w[2] < 12:
                            groups.append(((center(w) + center(following)) / 2,
                                           w[4].lower() + " load"))
        for pos, (word_index, word, unit) in enumerate(units):
            left, right = bounds[pos]
            header_left = left - 65 if pos == 0 else left
            header_right = right + 65 if unit_positions[pos] == positions[-1] else right
            header_words = [w[4] for line in [*previous, row] for w in line
                            if header_left < center(w) <= header_right]
            header = " ".join(header_words)
            qualifier = re.search(r"\b(?:no[ -]*load|starting|stall|maximum|momentary)\b", header, re.I)
            group = min(groups, key=lambda item: abs(item[0] - center(word)))[1] if groups else None
            excluded_group = (group in ("no load", "stall", "starting")
                              and not re.search(r"\b(?:rated|nominal|voltage)\b", header, re.I)
                              and (len(groups) > 1 or abs(min(groups, key=lambda item:
                                   abs(item[0] - center(word)))[0] - center(word)) < 45))
            values = [numeric_words([w for w in data
                                     if left < center(w) <= right and numeric_like(w[4])])
                      for data in data_rows]
            # An unparseable cell or multiple values makes the column ambiguous.
            if any(len(cells) != 1 for cells in values):
                continue
            for name, prop in schema["properties"].items():
                if (name in ("rated_current", "rated_speed", "rated_torque")
                        and (qualifier or excluded_group)):
                    continue
                target = prop.get("x-unit")
                if not target:
                    continue
                try:
                    normalize(1, unit, target)
                except ValueError:
                    continue
                label = prop.get("description", name.replace("_", " "))
                matched = table_label_match(name, label, header)
                if not matched and previous:
                    # A single row label can precede a row of repeated units.
                    # Only inherit an explicit label from the immediately
                    # preceding line when it contains no competing labels.
                    preceding = " ".join(w[4] for w in previous[-1])
                    if re.fullmatch(r"(?:Rated|Nominal)\s+(?:voltage|current|speed|torque)", preceding, re.I):
                        matched = table_label_match(name, label, preceding)
                if matched:
                    for offset, cells in enumerate(values, 1):
                        _, value_word, value = cells[0]
                        add(name, value, unit, matched + " " + unit,
                            value_word, row_index + offset, word_index, column_bound=True)
    return found
