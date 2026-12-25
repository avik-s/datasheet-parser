import pytest

from datasheet_parser.engines.extractors import match_fields
from datasheet_parser.specs import Page, template, validate_candidates


def values(text, kind="motor"):
    schema = template(kind)
    page = Page(1, text, b"", 100, 100, {})
    fields = validate_candidates(schema, match_fields(text, 1, schema), [page])
    return {name: field.value for name, field in fields.items()}


def test_operating_ranges_and_storage_are_distinguished():
    fields = values("Ambient temperature -20 °C...80 °C\nStorage temperature -40 °C...100 °C")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-20, 80)
    fields = values("Absolute Maximum Ratings\nOperating Temperature -55 to +150 °C")
    assert fields["temperature_min"] is None


def test_table_units_and_conflicting_variants():
    fields = values("Rated torque Nenndrehmoment TN/MN Ncm 1.0 1.0\n"
                    "Rated speed Nenndrehzahl nN rpm/min-1 4000 4000\n"
                    "Rated voltage Nennspannung U/V V 12 24")
    assert fields["rated_torque"] == .01
    assert fields["rated_speed"] == 4000
    assert fields["rated_voltage"] is None


def test_operating_table_symbols_and_explicit_operation_sentence():
    fields = values("Operating Temperature Range Top -40 +85 °C\nStorage Temperature Range -40 to +125 °C")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-40, 85)
    fields = values("The device is specified for operation over a temperature range of -40°C to 125°C.")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-40, 125)
    fields = values("Operating temperature °C -20 to 50")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-20, 50)
    fields = values("Absolute Maximum Ratings\nOperating Temperature Range Top -40 +85 °C")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-40, 85)
    fields = values("The sensor operates in a package over -55°C to 130°C.")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-55, 130)
    fields = values("The sensor operates from -40°C to 125°C.")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-40, 125)


def test_prefers_explicit_operating_range_over_ambiguous_temperature():
    schema = template("sensor")
    pages = [Page(1, "Operating temperature range of -40°C to 150°C", b"", 1, 1, {}),
             Page(2, "Temperature range 0 to 40 °C", b"", 1, 1, {})]
    candidates = {}
    for page in pages:
        for name, found in match_fields(page.text, page.number, schema).items():
            candidates.setdefault(name, []).extend(found)
    fields = validate_candidates(schema, candidates, pages, prefer_supported=True)
    assert fields["temperature_min"].raw.source.page == 1


def test_ocr_celsius_symbol_temperature_range():
    from datasheet_parser.engines.extractors import match_fields
    from datasheet_parser.specs import Page, template, validate_candidates
    text = "Operating Temperature\n-10°℃to +50℃"
    page = Page(1, text, b"", 1, 1, {})
    schema = template("actuator")
    result = validate_candidates(schema, match_fields(text, 1, schema), [page])
    assert result["temperature_min"].value == -10
    assert result["temperature_max"].value == 50
    assert result["temperature_min"].raw.source.quote in " ".join(text.split())


def test_repeated_unit_table_values_require_agreement():
    fields = values("Rated Voltage (VDC) 12V 12V 12V 12V")
    assert fields["rated_voltage"] == 12
    fields = values("Rated Voltage (VDC) 12V 24V")
    assert fields["rated_voltage"] is None


def test_abbreviated_and_fahrenheit_operating_ranges():
    fields = values("Operation Temp: -20~75°C")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-20, 75)
    fields = values("Operating Temperature: 14° - 104° F")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-10, 40)
    fields = values("Operating Temperature of -20° to +100° C")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-20, 100)
    fields = values("Absolute Maximum Ratings\nOperating Temperature of -40° to +125° C")
    assert (fields["temperature_min"], fields["temperature_max"]) == (None, None)


def test_rated_speed_prose_accepts_of_and_grouped_number():
    fields = values("This motor has a rated speed of 3,000 RPM.")
    assert fields["rated_speed"] == 3000
    fields = values("The no-load speed is 3,000 RPM.")
    assert fields["rated_speed"] is None


def test_imperial_force_and_length_units_normalize():
    fields = values("Rated force 4.5 lbf\nStroke 1.06 in", "actuator")
    assert fields["force"] == pytest.approx(4.5 * 4.4482216152605)
    assert fields["stroke"] == pytest.approx(1.06 * 25.4)
    fields = values("Rated force 45 kgf", "actuator")
    assert fields["force"] == pytest.approx(45 * 9.80665)


@pytest.mark.parametrize(("source", "low", "high"), [
    ('Stroke 1.0" to 40.0"', 25.4, 1016),
    ("Stroke 20~1000mm", 20, 1000),
])
def test_actuator_stroke_ranges_preserve_both_endpoints(source, low, high):
    fields = values(source, "actuator")
    assert fields["stroke"] is None
    assert fields["stroke_min"] == pytest.approx(low)
    assert fields["stroke_max"] == pytest.approx(high)


def test_additional_real_datasheet_range_shapes():
    fields = values("Operational temperature −40...+85 °C", "sensor")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-40, 85)

    fields = values("Operating range: 0 … 100 %RH, −40…125 °C", "sensor")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-40, 125)

    fields = values("Operating temperature range4 -20 [-4] – 85 [185] ºC [ºF]", "sensor")
    assert (fields["temperature_min"], fields["temperature_max"]) == (-20, 85)

    fields = values("High-performance MEMS pressure sensor: 260-1260 hPa", "sensor")
    assert (fields["pressure_range_min"], fields["pressure_range_max"]) == (26000, 126000)

    fields = values("Max. load 1,000N (push/pull)\nStroke 20~1000mm", "actuator")
    assert fields["force"] == 1000
    assert (fields["stroke_min"], fields["stroke_max"]) == (20, 1000)
    fields = values("Max. load\n4,500N (push) ; 2,500N (pull)", "actuator")
    assert fields["force"] == 4500

    fields = values(
        "Operational temperature range +5°C~+45°C (Load < 500N); "
        "-25°C~+65°C (Load ≥ 500N). Operational temperature range "
        "+5°C~+45°C at full performance.", "sensor")
    assert fields["temperature_min"] is None
    assert fields["temperature_max"] is None


def test_microamp_units_normalize_to_amperes():
    from datasheet_parser.specs import normalize

    assert normalize(1.2, "µA", "A") == pytest.approx(1.2e-6)
    assert normalize(1.2, "μA", "A") == pytest.approx(1.2e-6)
    assert normalize(1.2, "uA", "A") == pytest.approx(1.2e-6)


def test_honeywell_ordinal_degree_celsius_normalizes():
    from datasheet_parser.specs import normalize

    assert normalize(-20, "ºC", "°C") == -20
    assert normalize(5, "℃", "°C") == 5


def test_inline_matcher_does_not_take_next_table_rows_number_as_value():
    from datasheet_parser.engines.extractors import match_fields
    from datasheet_parser.specs import template

    text = ("Nominal voltage\nV\n2 No load speed\nrpm\n5\n"
            "Nominal current\nA\n6 Stall torque\nmNm\n7")
    found = match_fields(text, 1, template("motor"))
    assert not any(found.get(name) for name in
                   ("rated_voltage", "rated_current", "rated_speed", "rated_torque"))


def test_rated_load_aliases_and_curly_apostrophe_thousands():
    fields = values("Rated-load speed RPM 6’000\n"
                    "Rated load current A 1.25\n"
                    "Rated load torque mNm 20.5")
    assert fields["rated_speed"] == 6000
    assert fields["rated_current"] == 1.25
    assert fields["rated_torque"] == pytest.approx(.0205)
