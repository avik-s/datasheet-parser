"""Local routing behavior for PDFs with mixed text and scans."""
from pathlib import Path

import pymupdf

from datasheet_parser.pipeline import Pipeline
from datasheet_parser.specs import Page, template


def make_page(number, text, density, coverage):
    return Page(number, text, b"", 100, 100, {
        "text_density": density, "image_coverage": coverage, "drawing_density": 0,
        "line_count": 1, "page_area": 10000, "scan_contrast": .5,
    })


def make_document(tmp_path, pages=1):
    path = tmp_path / "unused.pdf"
    with pymupdf.open() as document:
        for _ in range(pages):
            document.new_page()
        document.save(path)
    return path


def test_ocr_failure_is_visible_with_sparse_native_footer(monkeypatch, tmp_path):
    page = make_page(1, "Page 1", .2, .8)
    monkeypatch.setattr("datasheet_parser.pipeline.read_pages", lambda path, **kwargs: [page])
    pipeline = Pipeline()
    def fail(*args):
        raise RuntimeError("OCR unavailable")
    monkeypatch.setattr(pipeline.ocr, "extract", fail)
    monkeypatch.setattr(pipeline.layout, "extract", lambda *args: ({}, page))
    result = pipeline.run(make_document(tmp_path), template("motor"))
    assert any(warning["route"] == "ocr" and "OCR unavailable" in warning["error"]
               for warning in result["warnings"])
    assert result["fields"]["rated_voltage"]["value"] is None


def test_required_field_on_later_page_is_merged(monkeypatch, tmp_path):
    pages = [make_page(1, "Page 1", 2, 0),
             make_page(2, "Rated voltage: 24 V", 2, 0)]
    monkeypatch.setattr("datasheet_parser.pipeline.read_pages", lambda path, **kwargs: pages)
    pipeline = Pipeline()
    monkeypatch.setattr(pipeline.layout, "extract", lambda path, page, schema: ({}, page))
    monkeypatch.setattr(pipeline.ocr, "extract", lambda page, schema: ({}, page))
    schema = template("motor")
    schema["required"] = ["rated_voltage"]
    result = pipeline.run(make_document(tmp_path, 2), schema)
    assert result["fields"]["rated_voltage"]["value"] == 24
    assert result["fields"]["rated_voltage"]["raw"]["source"]["page"] == 2


def test_corrupted_pdf_text_uses_ocr(monkeypatch, tmp_path):
    text = "DŝŶŝĂƚƵƌĞ ƉŽƐŝƚŝŽŶ ĐŽŶƚƌŽů ĂŶĚ ĨĞĞĚďĂĐŬ " * 5
    page = make_page(1, text, 13, .2)
    monkeypatch.setattr("datasheet_parser.pipeline.read_pages", lambda path, **kwargs: [page])
    pipeline = Pipeline()
    clean = make_page(1, "Rated voltage: 24 V", 13, .2)
    from datasheet_parser.engines.extractors import match_fields
    monkeypatch.setattr(pipeline.ocr, "extract", lambda page, schema:
                        (match_fields(clean.text, 1, schema), clean))
    result = pipeline.run(make_document(tmp_path), template("motor"))
    assert result["attempts"][0]["route"] == "ocr"
    assert result["fields"]["rated_voltage"]["value"] == 24


def test_ocr_temperature_join_requires_unambiguous_nearby_range():
    from datasheet_parser.engines.extractors import join_ocr_temperature_lines
    label = ("Ambient Operating Temp. Range", (10, 10, 100, 20))
    value = ("-20℃to +60℃", (10, 22, 70, 32))
    joined = join_ocr_temperature_lines([label, ("unrelated", (150, 21, 200, 30)), value])
    assert joined == [("Ambient Operating Temp. Range -20℃to +60℃", (10, 10, 100, 32))]
    assert not join_ocr_temperature_lines([label, ("-20℃to +60℃", (10, 80, 70, 90))])
    assert not join_ocr_temperature_lines([label, value, ("-10℃to +50℃", (15, 22, 70, 32))])


def test_scanned_temperature_range_keeps_ocr_evidence():
    from datasheet_parser.engines.extractors import join_ocr_temperature_lines, match_fields
    from datasheet_parser.specs import validate_candidates

    label = ("Ambient Operating Temp. Range", (87, 998, 453, 1026))
    value = ("-20cto+60℃", (85, 1026, 213, 1048))
    [(quote, bbox)] = join_ocr_temperature_lines([label, value])
    page = make_page(2, quote, 0, 1)
    schema = template("motor")
    fields = validate_candidates(schema, match_fields(quote, 2, schema), [page])

    assert bbox == (85, 998, 453, 1048)
    assert fields["temperature_min"].value == -20
    assert fields["temperature_max"].value == 60
    assert fields["temperature_min"].raw.source.quote.endswith(value[0])
    assert not join_ocr_temperature_lines([label, ("-20cto+60F", value[1])])


def test_unparsed_ocr_label_fallback_requires_nearby_unit_and_number():
    from datasheet_parser.engines.extractors import OCREngine

    schema = template("motor")
    assert not OCREngine._has_unparsed_label(
        "PUSH/PULL STROKE Typical ones\nCurrent sensor installation guide", {}, schema)
    assert OCREngine._has_unparsed_label("Rated voltage V 3 4.5 6", {}, schema)
    assert OCREngine._has_unparsed_label("Operating temperature\n°C\n-40 85", {}, schema)
