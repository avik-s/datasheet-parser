"""Regression tests for native PDF tables and lazy rendering."""
import pymupdf
import pytest

from datasheet_parser.engines.pages import read_pages
from datasheet_parser.engines.extractors import text_extract
from datasheet_parser.engines.native_tables import _part_code, number, numeric_words, table_label_match
from datasheet_parser.pipeline import Pipeline
from datasheet_parser.part_binding import bind_candidates, document_identity_parts, part_appears
from datasheet_parser.specs import Candidate, Evidence, Page, template, temperature_pairs, validate_candidates


def test_compact_motor_columns_keep_rated_torque_and_exclude_starting(tmp_path):
    path = tmp_path / "compact-motor.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=600)
        for x, label, unit, value in (
            (110, "Voltage", "V", "12"),
            (160, "No-load Current", "A", "0.06"),
            (245, "Rated Current", "A", "0.23"),
            (320, "Rated Speed", "rpm", "100"),
            (395, "Rated Torque", "mNm", "11.8"),
            (470, "Max. Momentary Torque", "", "0.7"),
        ):
            page.insert_text((x - 28, 50), label, fontsize=7)
            if unit:
                page.insert_text((x, 70), unit, fontsize=8)
            page.insert_text((x, 90), value, fontsize=8)
        page.insert_text((12, 90), "ABC-123", fontsize=8)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("motor"))
    assert {c.value for c in candidates["rated_current"] if c.source.table_cell} == {0.23}
    assert {c.value for c in candidates["rated_torque"] if c.source.table_cell} == {11.8}


def test_searchable_pdf_does_not_render_or_use_ocr(tmp_path, monkeypatch):
    path = tmp_path / "searchable.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 40), "Rated voltage: 24 V")
        doc.save(path)
    monkeypatch.setattr("datasheet_parser.engines.pages.render_page",
                        lambda *args: (_ for _ in ()).throw(AssertionError("rendered")))
    pipeline = Pipeline()
    monkeypatch.setattr(pipeline.ocr, "extract",
                        lambda *args: (_ for _ in ()).throw(AssertionError("OCR")))
    result = pipeline.run(path, template("motor"))
    assert result["fields"]["rated_voltage"]["value"] == 24
    assert [a["route"] for a in result["attempts"]] == ["text"]


def test_column_header_links_to_value_and_unit(tmp_path):
    path = tmp_path / "table.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, top, bottom, unit, value in (
            (80, "Rated", "Voltage", "V", "24"),
            (200, "No Load", "Speed", "rpm", "9000"),
            (320, "Rated", "Torque", "mNm", "291"),
        ):
            for y, text in ((40, top), (55, bottom), (75, f"[{unit}]"), (95, value)):
                page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("motor"))
    assert any(c.value == 291 and c.unit == "mNm" and c.source.bbox
               for c in candidates.get("rated_torque", []))
    assert not candidates.get("rated_speed")


def test_compact_datasheet_table_headers_map_to_schema_fields(tmp_path):
    path = tmp_path / "compact-table.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, label, unit, value in (
            (80, "Voltage", "V", "24"),
            (210, "Maximum load", "N", "6000"),
            (360, "Load current", "A", "5"),
        ):
            page.insert_text((x, 40), label, fontsize=10)
            page.insert_text((x, 60), f"[{unit}]", fontsize=10)
            page.insert_text((x, 80), value, fontsize=10)
        doc.save(path)

    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("actuator"))
    assert any(c.value == 24 and c.unit == "V" and c.source.table_cell
               for c in candidates.get("rated_voltage", []))
    assert any(c.value == 6000 and c.unit == "N" and c.source.table_cell
               for c in candidates.get("force", []))
    assert any(c.value == 5 and c.unit == "A" and c.source.table_cell
               for c in candidates.get("rated_current", []))


def test_stall_current_is_not_selected_as_rated_current(tmp_path):
    path = tmp_path / "motor-groups.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((260, 40), "RATED LOAD", fontsize=10)
        page.insert_text((480, 40), "Stall", fontsize=10)
        for x, label, unit, value in (
            (80, "Voltage", "V", "6"),
            (260, "Current", "A", "0.45"),
            (480, "Current", "A", "2.3"),
        ):
            for y, text in ((60, label), (80, unit), (100, value)):
                page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("motor"))
    assert [c.value for c in candidates.get("rated_current", [])] == [0.45]


def test_dynamic_load_column_selects_largest_published_force(tmp_path):
    path = tmp_path / "dynamic-load.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=600)
        for x, y, text in (
            (50, 30, "Rated Load Configurations"),
            (50, 50, "Load"), (85, 50, "(lbs)"),
            (50, 70, "Dynamic"), (130, 70, "Static"),
            (50, 90, "1000"), (130, 90, "2000"),
            (50, 110, "2000"), (130, 110, "4000"),
        ):
            page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("actuator"))
    selected = bind_candidates(candidates, ["PA-03"], "PA-03", [page])
    result = validate_candidates(template("actuator"), selected, [page])

    assert result["force"].value == pytest.approx(2000 * 4.4482216152605)
    assert result["force"].raw.source.quote == "2000"
    assert result["force"].raw.source.context == "Dynamic Load (lbs)"
    assert result["force"].raw.source.part == "PA-03"


def test_part_bound_pressure_range_accepts_different_metric_prefixes(tmp_path):
    path = tmp_path / "pressure-range-by-part.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=500)
        for x, y, text in ((60, 50, "001GA"), (150, 50, "0"),
                           (165, 50, "kPa"), (200, 50, "to"),
                           (225, 50, "1"), (240, 50, "MPa")):
            page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("sensor"))
    selected = bind_candidates(candidates, ["HSC Series"], "001GA", [page])
    result = validate_candidates(template("sensor"), selected, [page])

    assert result["pressure_range_min"].value == 0
    assert result["pressure_range_min"].raw.source.part == "001GA"
    assert result["pressure_range_max"].value == 1_000_000
    assert result["pressure_range_max"].raw.unit == "MPa"


def test_grouped_no_load_speed_is_not_selected_as_rated_speed(tmp_path):
    path = tmp_path / "speed-groups.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((120, 40), "No Load", fontsize=10)
        page.insert_text((270, 40), "RATED LOAD", fontsize=10)
        page.insert_text((460, 40), "Stall", fontsize=10)
        for x, label, unit, value in (
            (80, "Voltage", "V", "6"),
            (160, "Speed", "RPM", "5800"),
            (300, "Speed", "RPM", "4800"),
            (470, "Current", "A", "2.3"),
        ):
            for y, text in ((60, label), (80, unit), (100, value)):
                page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("motor"))
    assert [c.value for c in candidates.get("rated_speed", [])] == [4800]


def test_selected_series_identity_binds_unlabelled_temperature_range():
    text = "HSC Series\nOperating temperature range: -20°C to 85°C"
    page = Page(6, text, b"", 600, 800, {})
    candidate = Candidate(value=-20, unit="°C", source=Evidence(
        page=6, quote="Operating temperature range: -20°C to 85°C"))
    parts = document_identity_parts([text])
    bound = bind_candidates({"temperature_min": [candidate]}, parts, "HSC Series", [page])
    assert parts == ["HSC Series"]
    assert bound["temperature_min"][0].source.part == "HSC Series"


def test_selected_document_part_binds_range_on_a_page_without_repeated_identity():
    identity_page = Page(1, "PA-03 linear actuator", b"", 600, 800, {})
    source_page = Page(4, 'Stroke 1.0" to 40.0"', b"", 600, 800, {})
    candidate = Candidate(value=1.0, unit="in", source=Evidence(
        page=4, quote='Stroke 1.0" to 40.0"'))
    parts = document_identity_parts([identity_page.text, source_page.text])
    bound = bind_candidates({"stroke_min": [candidate]}, parts, "PA-03", [source_page])

    assert parts == ["PA-03"]
    assert bound["stroke_min"][0].source.part == "PA-03"
    validated = validate_candidates(template("actuator"), bound, [source_page])
    assert validated["stroke_min"].value == pytest.approx(25.4)


def test_selected_sku_can_bind_family_level_specification_on_another_page():
    identity_page = Page(1, "HSC Series pressure sensors", b"", 600, 800, {})
    source_page = Page(6, "HSC Series Operating temperature range -20°C to 85°C",
                       b"", 600, 800, {})
    part_page = Page(10, "Selected pressure code 001GA", b"", 600, 800, {})
    candidate = Candidate(value=-20, unit="°C", source=Evidence(
        page=6, quote="Operating temperature range -20°C to 85°C"))
    bound = bind_candidates({"temperature_min": [candidate]}, ["HSC Series"], "001GA",
                            [source_page], document_pages=[identity_page, source_page, part_page])
    validated = validate_candidates(template("sensor"), bound, [source_page])

    assert bound["temperature_min"][0].source.part == "001GA"
    assert validated["temperature_min"].value == -20


def test_unit_like_inh2o_is_not_detected_as_a_product_part():
    from datasheet_parser.part_binding import detect_parts

    assert "inH2O" not in detect_parts("Pressure range: 20 inH2O")


def test_part_matching_allows_formatting_differences():
    assert part_appears("RD-398C", "RD398C")


def test_table_anchor_rejects_a_field_label_followed_by_a_measurement():
    assert _part_code("Load 2000") is None
    assert _part_code("SMX 01") == "SMX 01"


def test_output_pin_current_is_not_a_component_rated_current():
    assert table_label_match("rated_current", "Rated current", "Current Output pin (OUT)") is None
    assert table_label_match("rated_current", "Rated current", "Quiescent Current") == "Quiescent current"


def test_actuator_push_pull_force_converts_kgf_to_newtons():
    text = "SMX 01; push/pull force 45 kgf (100 lb)"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("actuator"), text_extract(page, template("actuator")),
                                 [page], prefer_supported=True)
    assert result["force"].value == 441.29925


def test_service_temperature_range_is_extracted_and_cited():
    text = "Service temperature: 5-40 ℃"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("actuator"), text_extract(page, template("actuator")),
                                 [page], prefer_supported=True)
    assert result["temperature_min"].value == 5
    assert result["temperature_max"].value == 40


@pytest.mark.parametrize("text", [
    "Working temperature: -13F [-25C] to +149F [+65C]",
    "Working temperature: -13°F [-25°C] -to- +149°F [+65°C]",
])
def test_bracketed_celsius_working_temperature(text):
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("actuator"), text_extract(page, template("actuator")),
                                 [page], prefer_supported=True)
    assert result["temperature_min"].value == -25
    assert result["temperature_max"].value == 65


def test_variant_rows_keep_min_typical_max_candidates_without_guessing():
    text = "Package width D 1.9 2.0 2.1 mm -"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("sensor"), text_extract(page, template("sensor")),
                                 [page], prefer_supported=True)
    assert result["width"].value is None
    assert [option["value"] for option in result["width"].candidates] == [1.9, 2.0, 2.1]


def test_explicit_dimension_axes_are_required_and_follow_printed_order():
    schema = template("sensor")
    text = "Body width x length x height: 1.5 x 2.0 x 0.8 mm"
    page = Page(1, text, b"", 600, 800, {})
    fields = validate_candidates(schema, text_extract(page, schema), [page], prefer_supported=True)
    assert fields["width"].value == 1.5
    assert fields["length"].value == 2.0
    assert fields["height"].value == 0.8
    ambiguous = Page(1, "Package body size 1.5 x 2.0 x 0.8 mm", b"", 600, 800, {})
    assert not any(text_extract(ambiguous, schema).get(name) for name in ("length", "width", "height"))
    cable = Page(1, "Cable width x length: 1 x 2 mm", b"", 600, 800, {})
    assert not any(text_extract(cable, schema).get(name) for name in ("length", "width"))


def test_variant_row_does_not_read_condition_voltage_as_rated_current():
    page = Page(1, "Rated current (at 5 V) 10 15 20 mA", b"", 600, 800, {})
    candidates = text_extract(page, template("sensor"))
    assert not candidates.get("rated_current")


def test_current_row_keeps_minimum_and_maximum_candidates_without_guessing():
    text = "Quiescent Current IQ Serial Bus Inactive 50 75 µA"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("sensor"), text_extract(page, template("sensor")),
                                 [page], prefer_supported=True)
    assert result["rated_current"].value is None
    assert [option["value"] for option in result["rated_current"].candidates] == pytest.approx(
        [0.00005, 0.000075])
    assert len(result["rated_current"].candidates) == 2


def test_decimal_comma_values_are_not_split_into_separate_candidates():
    text = "Rated current IN 1,58 0,772 A"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["rated_current"].value is None
    assert [option["value"] for option in result["rated_current"].candidates] == [1.58, 0.772]


def test_package_survival_range_is_not_device_operating_range():
    text = "Package will withstand ambient temperature range of –40°C to 150°C"
    assert not list(temperature_pairs(text))


def test_temperature_range_wrapping_and_exclusions():
    assert [(a, b) for _, a, b in temperature_pairs("Ambient Operating Temp. Range\n-20°C to +60°C")] == [(-20, 60)]
    assert [(a, b) for _, a, b in temperature_pairs("Working temperature: -30°C and +40°C")] == [(-30, 40)]
    assert not list(temperature_pairs("Storage temperature: -40°C to +85°C"))
    assert not list(temperature_pairs("Absolute maximum temperature range: -40°C to +85°C"))
    assert not list(temperature_pairs("Recommended normal temperature and humidity range of 5 °C to 60 °C"))


def test_specified_temperature_limit_precedes_absolute_maximum_range():
    text = ("Absolute Maximum Ratings: Operating Range –55 130 °C\n"
            "Recommended Operating Conditions: TA Specified temperature –40 125 °C")
    assert [(a, b) for _, a, b in temperature_pairs(text)] == [(-40, 125)]
    text = "Temperature Range Specified Range –40 125 °C; Operating Range –55 130 °C"
    assert [(a, b) for _, a, b in temperature_pairs(text)] == [(-40, 125)]


def test_optional_temperature_version_does_not_silently_choose_upper_limit():
    text = "Operating temperature range: – motor -30 ... +85 (optional version -30 ... +125) °C"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["temperature_min"].value == -30
    assert result["temperature_max"].value is None


def test_join_spaced_thousands_only_when_adjacent():
    words = [(0, 0, 10, 10, "24"), (12, 0, 27, 10, "820"),
             (45, 0, 60, 10, "900")]
    assert [v for _, _, v in numeric_words(words)] == [24820, 900]


def test_table_decimal_precision_and_ambiguous_comma():
    assert number("0.222") == 0.222
    assert number("0.0008") == 0.0008
    assert number("1,234") is None


def test_numbered_row_index_is_not_a_measurement(tmp_path):
    path = tmp_path / "numbered-row.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 50), "6 Nominal current", fontsize=10)
        page.insert_text((200, 50), "A", fontsize=10)
        page.insert_text((240, 50), "0.447 0.327 0.222", fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("motor"))
    assert {c.value for c in candidates.get("rated_current", [])} == {0.447, 0.327, 0.222}


def test_split_model_header_binds_rated_values_to_requested_variant(tmp_path):
    path = tmp_path / "split-variant.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 40), "Values at nominal voltage", fontsize=10)
        page.insert_text((200, 40), "2237 S", fontsize=10)
        page.insert_text((300, 40), "006 CXR", fontsize=10)
        page.insert_text((400, 40), "012 CXR", fontsize=10)
        page.insert_text((30, 80), "Rated current", fontsize=10)
        page.insert_text((300, 80), "1.91", fontsize=10)
        page.insert_text((400, 80), "0.924", fontsize=10)
        page.insert_text((500, 80), "A", fontsize=10)
        doc.save(path)
    result = Pipeline().run(path, template("motor"), selected_part="2237S012CXR")
    field = result["fields"]["rated_current"]
    assert field["value"] == 0.924
    assert field["raw"]["source"]["part"] == "2237S012CXR"


def test_multiple_table_variants_do_not_select_first_row(tmp_path):
    path = tmp_path / "variants.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, label, unit, values in (
            (100, "Rated voltage", "[V]", ("12", "24")),
            (220, "Rated torque", "[mNm]", ("28", "26")),
        ):
            for y, text in ((40, label), (60, unit), (80, values[0]), (95, values[1])):
                page.insert_text((x, y), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["rated_voltage"].value is None
    assert result["rated_torque"].value is None


def test_selected_part_keeps_its_column_evidence_and_stable_candidate_id(tmp_path):
    path = tmp_path / "part-columns.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, part, value in ((80, "ABC-12", "24"), (220, "XYZ-24", "24")):
            page.insert_text((x, 40), part, fontsize=10)
            page.insert_text((x, 55), "Rated voltage", fontsize=10)
            page.insert_text((x, 70), "V", fontsize=10)
            page.insert_text((x, 85), value, fontsize=10)
        doc.save(path)

    result = Pipeline().run(path, template("motor"), selected_part="XYZ-24")
    field = result["fields"]["rated_voltage"]
    assert field["value"] == 24
    assert not result["variant_selection_unverified"]
    assert field["raw"]["source"]["part"] == "XYZ-24"
    assert field["candidate_id"] == field["candidates"][0]["id"]
    assert field["candidates"][0]["raw"]["source"]["table_cell"] is not None

    unselected = Pipeline().run(path, template("motor"))
    assert unselected["requires_part_selection"]
    assert unselected["fields"]["rated_voltage"]["value"] is None
    assert "Select a part to resolve multiple product variants." in unselected["fields"]["rated_voltage"]["issues"]


def test_selected_part_keeps_warning_for_unbound_variant_row(tmp_path):
    path = tmp_path / "unbound-variant-row.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 40), "L12")
        page.insert_text((30, 60), "Stroke Option 10 mm 30 mm 50 mm 100 mm")
        doc.save(path)

    result = Pipeline().run(path, template("actuator"), selected_part="L12")

    assert result["fields"]["stroke"]["value"] is None
    assert result["variant_selection_unverified"]


def test_requested_part_must_be_present_in_document(tmp_path):
    path = tmp_path / "wrong-part.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 40), "SL250")
        page.insert_text((30, 60), "Rated voltage: 24 V")
        doc.save(path)

    result = Pipeline().run(path, template("motor"), selected_part="SL999")
    assert result["fields"]["rated_voltage"]["value"] is None
    assert result["fields"]["rated_voltage"]["candidates"] == []


def test_numeric_part_numbers_bind_to_variant_columns(tmp_path):
    path = tmp_path / "numeric-parts.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 40), "Part Numbers")
        page.insert_text((80, 55), "362790")
        page.insert_text((220, 55), "370445")
        page.insert_text((40, 70), "Nominal voltage")
        page.insert_text((80, 85), "V")
        page.insert_text((80, 100), "3")
        page.insert_text((220, 85), "V")
        page.insert_text((220, 100), "6")
        doc.save(path)

    result = Pipeline().run(path, template("motor"), selected_part="370445")
    field = result["fields"]["rated_voltage"]
    assert field["value"] == 6
    assert field["raw"]["source"]["part"] == "370445"


def test_adjacent_tables_do_not_mix_row_values(tmp_path):
    path = tmp_path / "adjacent.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for x, text in ((30, "Nominal voltage"), (130, "V"), (160, "24"),
                        (280, "Pole pairs"), (380, "4")):
            page.insert_text((x, 60), text, fontsize=10)
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["rated_voltage"].value == 24
    assert all(c["value"] != 4 for c in result["rated_voltage"].candidates)


def test_qualified_temperature_limits_remain_conflicting():
    text = "Operating temperature range -40 ~ 125 °C (continuous) 150 °C (intermittent)"
    page = Page(1, text, b"", 600, 800, {})
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["temperature_min"].value == -40
    assert result["temperature_max"].value is None


def test_maxon_dcx6m_winding_selection_binds_exact_real_table_cells():
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "benchmarks/datasets/source/maxon-dcx6m.pdf"
    if not path.is_file():
        pytest.skip("Real-data fixture is populated by scripts/fetch_benchmark_data.py")

    pipeline = Pipeline()
    unselected = pipeline.run(path, template("motor"))
    assert unselected["requires_part_selection"]
    assert unselected["fields"]["rated_current"]["value"] is None
    assert "DCX 6 M winding 1.5 V" in unselected["detected_parts"]

    expected = {
        "DCX 6 M winding 1.5 V": {"rated_voltage": 1.5, "rated_current": 0.425,
                                   "rated_torque": 0.000309, "rated_speed": 4950},
        "DCX 6 M winding 6 V": {"rated_voltage": 6, "rated_current": 0.111,
                                "rated_torque": 0.000325, "rated_speed": 5690},
    }
    for winding, values in expected.items():
        result = pipeline.run(path, template("motor"), selected_part=winding)
        assert not result["requires_part_selection"]
        assert not result["variant_selection_unverified"]
        for name, value in values.items():
            field = result["fields"][name]
            assert field["value"] == pytest.approx(value)
            assert field["raw"]["source"]["part"] == winding
            assert field["raw"]["source"]["table_cell"] is not None


def test_cable_length_is_not_motor_length():
    page = Page(1, "Connection\nStandard cable\nSingle wires, material PTFE\nLength: 80 mm ±3 mm",
                b"", 600, 800, {})
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["length"].value is None


def test_scalar_stroke_does_not_take_the_first_endpoint_of_a_range():
    page = Page(1, "Stroke 100 mm...900 mm", b"", 600, 800, {})
    candidates = text_extract(page, template("actuator"))
    assert not candidates.get("stroke")


def test_native_table_does_not_take_first_stroke_range_endpoint(tmp_path):
    path = tmp_path / "stroke-range.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 50), "Stroke 100 mm...900 mm")
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    result = validate_candidates(template("actuator"), text_extract(page, template("actuator")),
                                 [page], prefer_supported=True)
    assert result["stroke"].value is None


def test_stroke_footnote_marker_is_not_a_spec_value():
    from datasheet_parser.specs import table_scalar

    assert table_scalar("Stroke length8 mm 100 to 500", "Stroke", "mm") is None


def test_sensor_frequency_ignores_serial_bus_clock():
    page = Page(1, "Serial bus active, SCL frequency = 400 kHz", b"", 600, 800, {})
    candidates = text_extract(page, template("sensor"))
    assert not candidates.get("frequency")


def test_sensor_frequency_ignores_multiline_native_bus_clock(tmp_path):
    path = tmp_path / "multiline-bus-clock.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 45), "Serial bus active, SCL")
        page.insert_text((40, 58), "10")
        page.insert_text((40, 71), "frequency = 400 kHz")
        doc.save(path)
    page = read_pages(path, lazy_images=True)[0]
    candidates = text_extract(page, template("sensor"))
    assert not candidates.get("frequency")


def test_sensor_frequency_accepts_output_rate():
    page = Page(1, "Maximum output frequency: 160 Hz", b"", 600, 800, {})
    candidates = text_extract(page, template("sensor"))
    assert [candidate.value for candidate in candidates.get("frequency", [])] == [160]


def test_sorted_pdf_text_cannot_detach_cable_dimension():
    page = Page(1, "Length: 80 mm", b"", 600, 800, {})
    page.primary_text = "Length: 80 mm"
    page.reading_text = "Connection\nStandard cable\nSingle wires, material PTFE\nLength: 80 mm"
    page.native_words = [(10, 10, 40, 20, "Length:"), (45, 10, 58, 20, "80"),
                         (63, 10, 77, 20, "mm")]
    result = validate_candidates(template("motor"), text_extract(page, template("motor")),
                                 [page], prefer_supported=True)
    assert result["length"].value is None


def test_decimal_variant_header_does_not_hide_later_model_columns(tmp_path):
    path = tmp_path / "decimal-header.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 40), "Values at nominal voltage")
        for x, text in ((200, "1218 V"), (280, "003 SXR"), (350, "4,5 SXR"), (420, "006 SXR")):
            page.insert_text((x, 40), text, fontsize=10)
        for x, text in ((30, "Rated current"), (280, "0.8"), (350, "0.626"),
                        (420, "0.438"), (490, "A")):
            page.insert_text((x, 56), text, fontsize=10)
        doc.save(path)
    field = Pipeline().run(path, template("motor"), selected_part="1218V006SXR")["fields"]["rated_current"]
    assert field["value"] == 0.438
    assert field["raw"]["source"]["part"] == "1218V006SXR"


def test_inline_numeric_part_headers_do_not_turn_spec_values_into_parts(tmp_path):
    from datasheet_parser.engines.native_tables import _part_anchors, word_rows

    path = tmp_path / "continuous-ratings.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        for y, label, values in (
            (40, "1 Part number", ("773352", "773353")),
            (56, "3 Nominal voltage V", ("12", "24")),
            (72, "4 No load current A", ("1.46", "1.08")),
            (88, "6 Nominal speed rpm", ("3000", "3000")),
            (104, "7 Nominal continuous torque Nm", ("0.5", "0.5")),
            (120, "8 Nominal continuous current A", ("22.5", "10.5")),
        ):
            page.insert_text((30, y), label, fontsize=8)
            for x, value in zip((250, 300), values):
                page.insert_text((x, y), value, fontsize=8)
        rows = word_rows(page.get_text("words"))
        assert {a[3] for a in _part_anchors(rows) if a[3].isdigit()} == {"773352", "773353"}
        doc.save(path)
    fields = Pipeline().run(path, template("motor"), selected_part="773353")["fields"]
    assert fields["rated_current"]["value"] == 10.5
    assert fields["rated_torque"]["value"] == 0.5
    raw = fields["rated_current"]["raw"]


@pytest.mark.parametrize("joined", [False, True])
def test_stock_skus_bind_to_right_aligned_values(tmp_path, joined):
    path = tmp_path / "stock-parts.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()

        def put(x, y, text):
            page.insert_text((x, y), text, fontsize=9)

        def right(x, y, text):
            put(x - pymupdf.get_text_length(text, fontsize=9), y, text)

        put(40, 40, "Stock program Part Numbers")
        put(40, 65, "With cover")
        put(40, 75, "Without cover")
        for x, y, part in ((300, 65, "350001"), (360, 65, "350003"),
                           (330, 75, "350002"), (390, 75, "350004")):
            right(x, y, part)
        put(40, 95, "Values at nominal voltage")
        for i, (label, values) in enumerate((
            ("Nominal voltage V", ("12", "24", "36", "48")),
            ("No load speed rpm", ("4900", "5200", "6100", "6300")),
            ("No load current A", ("0.2", "0.3", "0.4", "0.5")),
            ("Nominal speed rpm", ("3000", "4500", "3700", "3800")),
            ("Nominal torque mNm", ("89.9", "130", "94.5", "100")),
            ("Nominal current A", ("1.61", "2.41", "2", "3")),
        ), 1):
            y = 95 + i * 10
            put(40, y, f"{i}{'' if joined else ' '}{label}")
            for x, value in zip((308, 338, 368, 398), values):
                right(x, y, value)
        doc.save(path)

    pipeline = Pipeline()
    for part, expected in (("350001", (12, 3000, .0899, 1.61)), ("350002", (24, 4500, .13, 2.41))):
        fields = pipeline.run(path, template("motor"), selected_part=part)["fields"]
        for field, value in zip(("voltage", "speed", "torque", "current"), expected):
            output = fields["rated_" + field]
            assert output["value"] == pytest.approx(value)
            assert output["raw"]["source"]["part"] == part
