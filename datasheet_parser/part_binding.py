"""Part identity helpers shared by extraction, review and local baselines."""

import re


_PART_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{2,}[A-Za-z0-9]*(?:[-_/][A-Za-z0-9]+)+|"
    r"[A-Za-z]{2,}[A-Za-z0-9]*)(?![A-Za-z0-9])"
)
_UNIT_SUFFIX = re.compile(r"(?:VDC|V|mA|A|mNm|Ncm|Nm|N|mm|cm|rpm|Hz|kHz|kg|°C|H2O)$", re.I)
_NOT_PART_PREFIXES = {"IP", "UL", "EN", "IEC", "ISO", "ROHS", "AWG", "DIN", "NEMA",
                      "AC", "DC", "RMS", "LOAD", "FORCE", "STROKE", "SPEED", "VOLTAGE",
                      "CURRENT", "SPECIFICATIONS", "DIMENSIONS", "CONNECTORS", "COMPONENTS",
                      "DESCRIPTIONS", "FIGURE", "TABLE", "PAGE", "SECTION", "REVISION",
                      "TYPE", "PROTECTION", "SPECIFICATION", "RATIO", "GEAR", "LENGTH", "WIDTH",
                      "HEIGHT", "TEMPERATURE", "FREQUENCY", "DUTY", "PART", "CODE", "INPUT",
                      "OUTPUT", "MODEL", "VERSION", "STROKES", "CHANNELS", "CONNECTOR",
                      "CABLE", "CURRENT", "TORQUE", "MOTOR", "PHASE", "DESIGN", "DATA", "GCM",
                      "IN", "RANGE", "RATED", "OPERATING", "SPECIFICATION", "SPECIFICATIONS",
                      "PRESSURE", "SUPPLY", "TABLE", "SECTION"}


def normalize_part(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", value or "", flags=re.I).lower()


def part_appears(text: str, part: str | None) -> bool:
    """Check a complete part/family token sequence, allowing printed separators."""
    wanted = normalize_part(part)
    tokens = re.findall(r"[A-Za-z0-9]+", text or "")
    if not wanted:
        return False
    for start in range(len(tokens)):
        combined = ""
        for token in tokens[start:start + len(wanted) + 1]:
            combined += normalize_part(token)
            if combined == wanted:
                return True
            if len(combined) >= len(wanted):
                break
    return False


def detect_parts(text: str) -> list[str]:
    """Find product-like identifiers in PDF text, excluding common quantities."""
    found = {}
    lines = (text or "").splitlines()
    for index, line in enumerate(lines):
        # Many sensor/actuator documents identify a whole product family by
        # an uppercase acronym followed by "Series" or "Family", with no
        # digits in the family name (for example, "HSC Series").
        for match in re.finditer(r"\b([A-Z]{2,12})\s+(Series|Family)\b", line):
            prefix = match.group(1).upper()
            if prefix not in _NOT_PART_PREFIXES:
                value = match.group(0).strip()
                found.setdefault(normalize_part(value), value)
        matches = list(_PART_TOKEN.finditer(line))
        for match in matches:
            value = match.group(0).strip("-_/ ")
            letters = re.sub(r"[^A-Za-z]", "", value)
            digits = re.sub(r"[^0-9]", "", value)
            if len(letters) < 2 or not digits:
                continue
            if len(letters) < 3 and not re.search(r"[-_/]", value):
                continue
            prefix = re.split(r"[-_/\d]", value, maxsplit=1)[0].upper()
            if prefix in _NOT_PART_PREFIXES:
                continue
            if _UNIT_SUFFIX.search(value):
                continue
            key = normalize_part(value)
            found.setdefault(key, value)
        # Datasheets often split a part such as "SMX 01" into two PDF words.
        for match in re.finditer(r"\b([A-Za-z]{3,})\s+([0-9][A-Za-z0-9-]*)\b", line):
            if (match.group(1).upper() in _NOT_PART_PREFIXES or
                    not match.group(1).isupper()):
                continue
            value = match.group(1) + " " + match.group(2)
            found.setdefault(normalize_part(value), value)
        if re.search(r"\b(?:part|model)\s+(?:numbers?|nos?\.?|#)\b", line, re.I):
            for following in lines[index + 1:index + 7]:
                numeric = re.findall(r"(?<!\w)\d{3,12}(?!\w)", following)
                if numeric:
                    for value in numeric:
                        found.setdefault(normalize_part(value), value)
    return list(found.values())


def document_identity_parts(page_texts: list[str]) -> list[str]:
    """Use the opening title area to identify the product documented by a PDF."""
    if not page_texts:
        return []
    return detect_parts((page_texts[0] or "")[:2500])


def bind_candidates(candidates: dict, document_parts: list[str], selected_part: str | None = None,
                   pages: list | None = None) -> dict:
    """Attach a document-level part only when it is uniquely supported.

    Table candidates can carry a stronger row or column association already.
    A requested part filters candidates; it never creates evidence by itself.
    """
    unique = {normalize_part(part): part for part in document_parts if normalize_part(part)}
    requested = normalize_part(selected_part)
    page_text = {}
    if pages:
        for page in pages:
            text = getattr(page, "text", "") or getattr(page, "primary_text", "") or ""
            page_text[getattr(page, "number", 0)] = text
    requested_in_document = bool(selected_part and any(
        part_appears(text, selected_part) for text in page_text.values()))
    bound = {}
    for name, values in candidates.items():
        accepted = []
        for candidate in values:
            source = candidate.source
            if not source:
                continue
            part = source.part
            if not part:
                quote_parts = detect_parts(source.quote)
                if requested:
                    part = next((value for value in quote_parts
                                 if normalize_part(value) == requested), None)
                    if (not part and requested_in_document and not quote_parts
                            and normalize_part(unique.get(requested)) == requested):
                        part = unique[requested]
                    if (not part and requested_in_document and not quote_parts
                            and source.table_cell is None
                            and part_appears(page_text.get(source.page, ""), selected_part)):
                        # Unbound prose/range evidence on the same cited page
                        # can apply to a selected product family. Variant table
                        # cells are excluded because their column association
                        # must come from the table geometry.
                        part = selected_part
                elif len(quote_parts) == 1:
                    part = quote_parts[0]
                if not part and len(unique) == 1:
                    part = next(iter(unique.values()))
                if part:
                    source.part = part
                    cell = source.table_cell
                    if cell is not None:
                        # Native table cells retain the part used by the
                        # evidence validator; synchronize that source of truth.
                        for page in pages or []:
                            if cell in page.table_cells:
                                page.table_cells[cell]["part"] = part
            if requested and normalize_part(part) != requested:
                continue
            accepted.append(candidate)
        if accepted:
            bound[name] = accepted
    return bound
