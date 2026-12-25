import base64
import json

import httpx
import pymupdf
import pytest

from datasheet_parser.engines.vision import OpenRouterVisionEngine, VisionError
from datasheet_parser.budget import VisionBudgetLedger
from datasheet_parser.specs import Page, template


def make_page():
    png = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 16), False).tobytes("png")
    return Page(2, "Rated voltage: 24 V", png, 100, 100,
                {"text_density": 1.0, "image_coverage": 0.0})


def test_openrouter_request_uses_image_and_json_mode(monkeypatch):
    request = {}

    def post(url, headers, json, timeout, follow_redirects):
        request.update({"url": url, "headers": headers, "body": json,
                        "timeout": timeout, "follow_redirects": follow_redirects})
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "model": "google/gemma-4-26b-a4b-it:free",
            "choices": [{"message": {"content": json_dumps({"fields": [{
                "name": "rated_voltage", "value": 24, "unit": "V",
                "quote": "Rated voltage: 24 V", "part": None,
            }]})}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0},
        })

    monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", post)
    engine = OpenRouterVisionEngine(api_key="test-key", model="openrouter/free")
    reply = engine.extract(make_page(), template("motor"), ["rated_voltage"])

    assert reply.items[0].value == 24
    assert reply.model == "google/gemma-4-26b-a4b-it:free"
    assert request["headers"]["Authorization"] == "Bearer test-key"
    assert request["body"]["provider"]["require_parameters"] is True
    assert request["body"]["response_format"] == {"type": "json_object"}
    image = request["body"]["messages"][0]["content"][1]
    assert image["type"] == "image_url"
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_real_png_page_is_sent_as_valid_jpeg_data_url():
    png = make_page().image
    page = Page(2, "Rated voltage: 24 V", png, 100, 100,
                {"text_density": 1.0, "image_coverage": 0.0})
    engine = OpenRouterVisionEngine(api_key="test-key", model="openrouter/free")

    payload = engine._payload(png, page.number, template("motor"), ["rated_voltage"], None)
    data_url = payload["messages"][0]["content"][1]["image_url"]["url"]

    assert data_url.startswith("data:image/jpeg;base64,")
    encoded = data_url.split(",", 1)[1]
    decoded = base64.b64decode(encoded, validate=True)
    assert decoded.startswith(b"\xff\xd8\xff")


def test_openrouter_response_is_cached_for_worker_retry(tmp_path, monkeypatch):
    requests = []

    def post(url, **kwargs):
        requests.append(url)
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "model": "google/gemma-4-26b-a4b-it:free",
            "choices": [{"message": {"content": json_dumps({"fields": [{
                "name": "rated_voltage", "value": 24, "unit": "V",
                "quote": "Rated voltage: 24 V", "part": None,
            }]})}}],
            "usage": {"cost": 0},
        })

    monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", post)
    engine = OpenRouterVisionEngine(api_key="test-key", model="openrouter/free")
    first = engine.extract(make_page(), template("motor"), ["rated_voltage"],
                           cache_dir=tmp_path / "cache")
    second = engine.extract(make_page(), template("motor"), ["rated_voltage"],
                            cache_dir=tmp_path / "cache")

    assert len(requests) == 1
    assert not first.cached
    assert second.cached
    assert second.usage["cost_usd"] == 0


def test_openrouter_http_failure_does_not_include_response_body(monkeypatch):
    def post(url, **kwargs):
        return httpx.Response(429, request=httpx.Request("POST", url), text="private provider payload")

    monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", post)
    engine = OpenRouterVisionEngine(api_key="test-key", model="openrouter/free")

    with pytest.raises(VisionError, match="HTTP 429") as error:
        engine.extract(make_page(), template("motor"), ["rated_voltage"])
    assert "private provider payload" not in str(error.value)
    assert error.value.request_sent


def test_openrouter_http_failure_exposes_only_sanitized_json_diagnostic(monkeypatch):
    def post(url, **kwargs):
        return httpx.Response(400, request=httpx.Request("POST", url), json={
            "error": {
                "code": "unsupported_parameter",
                "param": "max_tokens",
                "message": "Bad parameter; Bearer private-token sk-or-v1-abcdefghijklmnop",
                "private": "full request body must not be logged",
            },
        })

    monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", post)
    engine = OpenRouterVisionEngine(api_key="test-key", model="openrouter/free")

    with pytest.raises(VisionError, match="HTTP 400") as error:
        engine.extract(make_page(), template("motor"), ["rated_voltage"])

    detail = str(error.value)
    assert "unsupported_parameter" in detail
    assert "max_tokens" in detail
    assert "Bearer [redacted]" in detail
    assert "private-token" not in detail
    assert "sk-or-v1-abcdefghijklmnop" not in detail
    assert "full request body" not in detail
    assert error.value.request_sent


def test_paid_model_needs_explicit_budget_and_price_limits(monkeypatch):
    monkeypatch.delenv("SCHEMATICAI_VISION_ALLOW_PAID", raising=False)
    engine = OpenRouterVisionEngine(api_key="test-key", model="google/gemini-3.1-flash-lite")

    with pytest.raises(VisionError, match="Paid vision models are disabled"):
        engine.extract(make_page(), template("motor"), ["rated_voltage"],
                       remaining_budget_usd=0.05)


def test_paid_request_settles_shared_run_ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHEMATICAI_VISION_ALLOW_PAID", "true")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD", "0.005")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION", "0.25")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION", "1.50")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_INPUT_TOKENS_PER_PAGE", "12000")
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_PATH", str(tmp_path / "run.sqlite"))
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_ID", "paid-test")
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_USD", "0.01")

    def post(url, **kwargs):
        assert kwargs["json"]["provider"]["max_price"] == {
            "prompt": 0.25, "completion": 1.5,
        }
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "id": "generation-1", "provider": "Google AI Studio",
            "model": "google/gemini-3.1-flash-lite",
            "choices": [{"message": {"content": json_dumps({"fields": [{
                "name": "rated_voltage", "value": 24, "unit": "V",
                "quote": "Rated voltage: 24 V", "part": None,
            }]})}}],
            "usage": {"prompt_tokens": 4000, "completion_tokens": 100,
                      "cost": 0.00125},
        })

    monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", post)
    engine = OpenRouterVisionEngine(api_key="test-key", model="google/gemini-3.1-flash-lite")
    reply = engine.extract(make_page(), template("motor"), ["rated_voltage"])
    ledger = VisionBudgetLedger(tmp_path / "run.sqlite", "paid-test", 0.01)

    assert reply.usage["cost_usd"] == 0.00125
    assert reply.usage["budget_reservation_usd"] == 0.005
    assert ledger.summary()["settled_usd"] == 0.00125
    assert ledger.summary()["reserved_usd"] == 0


@pytest.mark.parametrize("failure,status,expected_reserved", [
    ("http", 429, 0.0), ("http", 503, 0.005), ("timeout", None, 0.005),
])
def test_paid_failure_releases_known_4xx_and_holds_uncertain_spend(
        monkeypatch, tmp_path, failure, status, expected_reserved):
    monkeypatch.setenv("SCHEMATICAI_VISION_ALLOW_PAID", "true")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD", "0.005")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION", "0.25")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION", "1.50")
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_PATH", str(tmp_path / "run.sqlite"))
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_ID", "uncertain-test")
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_USD", "0.01")
    if failure == "http":
        monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post",
                            lambda url, **kwargs: httpx.Response(
                                status, request=httpx.Request("POST", url), text="untrusted body"))
    else:
        def timeout(url, **kwargs):
            raise httpx.ReadTimeout("not surfaced", request=httpx.Request("POST", url))
        monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", timeout)

    engine = OpenRouterVisionEngine(api_key="test-key", model="google/gemini-3.1-flash-lite")
    with pytest.raises(VisionError):
        engine.extract(make_page(), template("motor"), ["rated_voltage"])
    ledger = VisionBudgetLedger(tmp_path / "run.sqlite", "uncertain-test", 0.01)

    assert ledger.summary()["reserved_usd"] == expected_reserved
    assert ledger.summary()["remaining_usd"] == pytest.approx(0.01 - expected_reserved)


def test_paid_malformed_response_keeps_reported_charge_and_returns_safe_error(
        monkeypatch, tmp_path):
    monkeypatch.setenv("SCHEMATICAI_VISION_ALLOW_PAID", "true")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD", "0.005")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION", "0.25")
    monkeypatch.setenv("SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION", "1.50")
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_PATH", str(tmp_path / "run.sqlite"))
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_ID", "malformed-response")
    monkeypatch.setenv("SCHEMATICAI_RUN_BUDGET_USD", "0.01")

    def post(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "id": "generation-malformed", "model": "google/gemini-3.1-flash-lite",
            "choices": [{"message": {"content": "not valid JSON"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "cost": 0.001},
        })

    monkeypatch.setattr("datasheet_parser.engines.vision.httpx.post", post)
    engine = OpenRouterVisionEngine(api_key="test-key", model="google/gemini-3.1-flash-lite")

    with pytest.raises(VisionError, match="invalid structured extraction") as error:
        engine.extract(make_page(), template("motor"), ["rated_voltage"])

    assert error.value.request_sent
    ledger = VisionBudgetLedger(tmp_path / "run.sqlite", "malformed-response", 0.01)
    assert ledger.summary()["settled_usd"] == 0.001
    assert ledger.summary()["reserved_usd"] == 0


def json_dumps(value):
    return json.dumps(value)
