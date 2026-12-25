from datasheet_parser.benchmark import aggregate_runs, percentile, score_fields
from datasheet_parser.specs import template


def test_score_fields_counts_wrong_and_absent_values_and_citations():
    schema = template("motor")
    ground_truth = {
        "rated_voltage": {"value": 24, "unit": "V", "page": 1,
                          "quote": "Rated voltage: 24 V"},
        "rated_current": {"value": 2, "unit": "A", "page": 1,
                          "quote": "Rated current: 2 A"},
        "rated_torque": {"value": None},
    }
    predictions = {
        "rated_voltage": {"value": 24, "raw": {"source": {
            "page": 1, "quote": "Rated voltage: 24 V"}}},
        "rated_current": {"value": 3, "raw": {"source": {
            "page": 2, "quote": "Rated current: 3 A"}}},
        "rated_torque": {"value": 0.5, "raw": {"source": {
            "page": 1, "quote": "Rated torque: 0.5 Nm"}}},
    }

    scores = score_fields(schema, ground_truth, predictions)
    assert scores["true_positive"] == 1
    assert scores["false_positive"] == 2
    assert scores["false_negative"] == 1
    assert scores["citation_accuracy"] == 1 / 3
    assert scores["field_f1"] == 0.4


def test_percentile_uses_nearest_rank():
    assert percentile([4, 1, 3, 2], 50) == 2
    assert percentile([4, 1, 3, 2], 95) == 4
    assert percentile([], 95) is None


def test_citation_requires_matching_value_page_quote_and_part():
    schema = template("motor")
    expected = {"rated_voltage": {"value": 24, "unit": "V", "page": 1,
                                  "quote": "Rated voltage: 24 V", "part": "M24"}}
    predictions = {"rated_voltage": {"value": 24, "raw": {"source": {
        "page": 1, "quote": "Rated voltage: 24 V", "part": "M48"}}}}

    scores = score_fields(schema, expected, predictions)

    assert scores["citation_accuracy"] == 0
    assert scores["wrong_part_accepts"] == 1
    assert scores["unscored_fields"] == len(schema["properties"]) - 1
    assert scores["true_positive"] == 0
    assert scores["false_positive"] == 1
    assert scores["false_negative"] == 1


def test_correct_value_with_missing_part_is_not_a_verified_true_positive():
    schema = template("motor")
    expected = {"rated_voltage": {"value": 24, "unit": "V", "page": 1,
                                  "quote": "Rated voltage: 24 V", "part": "M24"}}
    predictions = {"rated_voltage": {"value": 24, "raw": {"source": {
        "page": 1, "quote": "24", "context": "Rated voltage V"}}}}

    scores = score_fields(schema, expected, predictions)

    assert scores["numeric_true_positive"] == 1
    assert scores["true_positive"] == 0
    assert scores["missing_part_accepts"] == 1
    assert scores["unverified_accepts"] == 1


def test_table_cell_quote_and_context_can_jointly_support_annotation():
    schema = template("motor")
    expected = {"rated_voltage": {"value": 24, "unit": "V", "page": 1,
                                  "quote": "Rated voltage: 24 V", "part": "M24"}}
    predictions = {"rated_voltage": {"value": 24, "raw": {"source": {
        "page": 1, "quote": "24", "context": "Rated voltage V", "part": "M24",
        "table_cell": [-2, 3, 1]}}}}

    scores = score_fields(schema, expected, predictions)

    assert scores["true_positive"] == 1
    assert scores["citation_accuracy"] == 1


def test_scoring_distinguishes_abstention_from_false_fill():
    schema = template("motor")
    expected = {"rated_voltage": {"value": 24, "unit": "V", "page": 1,
                                  "quote": "Rated voltage: 24 V"}}
    scores = score_fields(schema, expected, {})

    assert scores["field_recall"] == 0
    assert scores["abstained_present"] == 1
    assert scores["false_fills"] == 0


def test_aggregate_reports_live_and_cached_vision_attempts():
    run = score_fields(template("motor"), {}, {})
    run.update({"vision_requests": 2, "vision_cache_hits": 3,
                "vision_cost_usd": 0.004, "seconds": 1.0, "failed": False})

    summary = aggregate_runs([run])

    assert summary["vision_requests"] == 2
    assert summary["vision_cache_hits"] == 3
    assert summary["vision_attempts"] == 5
    assert summary["live_vision_cost_usd"] == 0.004
