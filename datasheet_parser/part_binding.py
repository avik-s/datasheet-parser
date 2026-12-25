"""Part identity helpers shared by extraction, review and local baselines."""

import re


_PART_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{2,}[A-Za-z0-9]*(?:[-_/][A-Za-z0-9]+)+|"
    r"[A-Za-z]{2,}[A-Za-z0-9]*|[LPST]\d{2,}(?:[-_/][A-Za-z0-9]+)*)(?![A-Za-z0-9])"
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
            short_family_model = bool(re.fullmatch(r"(?:L|P|S|T)\d{2,}[A-Za-z0-9-]*", value, re.I))
            if (len(letters) < 2 and not short_family_model) or not digits:
                continue
            if len(letters) < 3 and not re.search(r"[-_/]", value) and not short_family_model:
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
                   pages: list | None = None, document_pages: list | None = None) -> dict:
    """Attach a document-level part only when it is uniquely supported.

    Table candidates can carry a stronger row or column association already.
    A requested part filters candidates; it never creates evidence by itself.
    """
    unique = {normalize_part(part): part for part in document_parts if normalize_part(part)}
    requested = normalize_part(selected_part)
    page_text = {}
    identity_pages = document_pages if document_pages is not None else pages
    if identity_pages:
        for page in identity_pages:
            text = getattr(page, "text", "") or getattr(page, "primary_text", "") or ""
            page_text[getattr(page, "number", 0)] = text
    requested_in_document = bool(selected_part and any(
        part_appears(text, selected_part) for text in page_text.values()))
    bound = {}
    for name, values in candidates.items():
        ambiguous_quotes = _unbound_variant_quotes(values)
        accepted = []
        for candidate in values:
            source = candidate.source
            if not source:
                continue
            if selected_part and source.quote in ambiguous_quotes:
                continue
            part = source.part
            if source.table_cell is not None and not part and requested:
                cell = next((page.table_cells.get(source.table_cell) for page in pages or []
                             if source.table_cell in page.table_cells), None)
                if (cell and not cell.get("variant_bound")
                        and cell.get("document_identity_bindable")
                        and normalize_part(unique.get(requested)) == requested):
                    # A non-variant cell can inherit the document's unique
                    # selected identity. Variant-bound cells still need their
                    # own printed row/column association.
                    part = unique[requested]
                    source.part = part
                    cell["part"] = part
            if part and source.table_cell is None:
                if part_appears(source.quote, part):
                    source.part_verified = True
                elif (requested and normalize_part(part) == requested
                      and (requested_in_document or normalize_part(unique.get(requested)) == requested)):
                    # A vision proposal can echo the requested part even when
                    # the value is cited on another page. Verify that identity
                    # against this document before allowing it through.
                    source.part_verified = True
                elif not requested and normalize_part(part) in unique:
                    source.part_verified = True
            if not part:
                quote_parts = detect_parts(source.quote)
                if requested:
                    part = next((value for value in quote_parts
                                 if normalize_part(value) == requested), None)
                    if (not part and not quote_parts
                            and source.table_cell is None
                            and normalize_part(unique.get(requested)) == requested):
                        # The document-level identity is extracted from its
                        # opening page, while a specification may be on a later
                        # page that never repeats the model number. A requested
                        # part that exactly matches that unique identity can
                        # bind unlabelled prose and ranges across those pages.
                        part = unique[requested]
                    if (not part and requested_in_document and not quote_parts
                            and source.table_cell is None
                            and part_appears(page_text.get(source.page, ""), selected_part)):
                        # Unbound prose/range evidence on the same cited page
                        # can apply to a selected product family. Variant table
                        # cells are excluded because their column association
                        # must come from the table geometry.
                        part = selected_part
                    if (not part and requested_in_document and not quote_parts
                            and source.table_cell is None and len(unique) == 1
                            and part_appears(page_text.get(source.page, ""),
                                             next(iter(unique.values())))):
                        # Family-level prose can apply to a selected SKU that
                        # is named on another page of the same datasheet. The
                        # unique document family must also be present on the
                        # cited page, which excludes unrelated product tables.
                        part = selected_part
                elif len(quote_parts) == 1:
                    part = quote_parts[0]
                if not part and len(unique) == 1 and source.table_cell is None:
                    part = next(iter(unique.values()))
                if part:
                    source.part = part
                    source.part_verified = True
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


def _unbound_variant_quotes(values: list) -> set[str]:
    """Find table-like quotes that contain multiple values without column identity."""
    grouped = {}
    for candidate in values:
        source = candidate.source
        if not source or source.part or not source.quote:
            continue
        grouped.setdefault(source.quote, set()).add(candidate.value)
    return {quote for quote, variants in grouped.items() if len(variants) > 1}


def has_unbound_variant_candidates(candidates: dict) -> bool:
    return any(_unbound_variant_quotes(values) for values in candidates.values())
