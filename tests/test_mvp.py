from pathlib import Path
from uuid import uuid4

import pymupdf
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from datasheet_parser import api, storage
from datasheet_parser.engines.extractors import match_fields
from datasheet_parser.engines.pages import read_pages
from datasheet_parser.pipeline import Pipeline
from datasheet_parser.specs import Candidate, Evidence, normalize, template, validate_candidates, validate_schema


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "motor.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "Rated voltage: 24 V\nRated speed: 1200 rpm")
        document.save(path)
    return path


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "test.db"),
                           connect_args={"check_same_thread": False})
    storage.Base.metadata.create_all(engine)
    session = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(storage, "Session", session)
    monkeypatch.setattr(api, "Session", session)
    monkeypatch.setattr(storage, "DATA", tmp_path)
    monkeypatch.setattr(api, "DATA", tmp_path)
    monkeypatch.setattr(api, "initialize", lambda: None)
    with TestClient(api.app) as test_client:
        yield test_client
    engine.dispose()


def test_text_pipeline_and_evidence(pdf):
    result = Pipeline().run(pdf, template("motor"), fixed="text")
    assert result["fields"]["rated_voltage"]["value"] == 24
    assert result["fields"]["rated_speed"]["value"] == 1200
    assert result["fields"]["rated_voltage"]["raw"]["source"]["page"] == 1
    assert result["fields"]["rated_torque"]["value"] is None
    assert result["attempts"][0]["route"] == "text"


def test_pipeline_caps_a_long_datasheet_during_page_loading(tmp_path):
    path = tmp_path / "long-datasheet.pdf"
    with pymupdf.open() as document:
        for number in range(35):
            document.new_page().insert_text((72, 72), f"Datasheet page {number + 1}")
        document.save(path)

    pages = read_pages(path, lazy_images=True, max_pages=2)
    result = Pipeline().run(path, template("motor"), fixed="text", max_pages=2)

    assert len(pages) == 2
    assert result["pages"] == 35
    assert result["pages_processed"] == 2
    assert result["source_pages"] == 35
    assert result["pages_truncated"] is True


def test_upload_survives_broker_failure_and_is_recoverable(client, pdf, monkeypatch):
    from datasheet_parser import tasks
    def fail_enqueue(job_id):
        raise ConnectionError("broker unavailable")
    monkeypatch.setattr(tasks, "enqueue", fail_enqueue)
    response = client.post("/v1/documents", files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")})
    assert response.status_code == 202
    job_id = response.json()["id"]
    assert job_id in storage.recover()
    assert storage.claim(job_id, "first")
    assert not storage.claim(job_id, "duplicate")


def test_upload_persists_execution_mode_and_defaults_to_local(client, pdf, monkeypatch):
    monkeypatch.setattr(api, "enqueue_after_commit", lambda job_id: None)
    balanced = client.post(
        "/v1/documents",
        data={"template_name": "motor", "execution_mode": "balanced"},
        files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")},
    )
    local = client.post(
        "/v1/documents",
        data={"template_name": "motor"},
        files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")},
    )
    invalid = client.post(
        "/v1/documents",
        data={"template_name": "motor", "execution_mode": "unbounded"},
        files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")},
    )

    assert balanced.status_code == 202
    assert balanced.json()["schema"]["x-execution-mode"] == "balanced"
    assert local.status_code == 202
    assert local.json()["schema"]["x-execution-mode"] == "minimum_cost"
    assert invalid.status_code == 422


def test_expired_worker_lease_requeues_and_manual_retry_dispatches(client, pdf, monkeypatch):
    from datetime import timedelta
    from datasheet_parser import tasks
    submitted = []
    monkeypatch.setattr(tasks, "enqueue", submitted.append)
    response = client.post("/v1/documents", files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")})
    job_id = response.json()["id"]
    assert submitted == [job_id]
    assert storage.claim(job_id, "old-worker")
    with storage.Session.begin() as session:
        job = session.get(storage.Job, job_id)
        job.lease_until = storage.now() - timedelta(seconds=1)
    assert job_id in storage.recover()
    assert storage.claim(job_id, "new-worker")
    assert not storage.finish(job_id, "old-worker", {})
    storage.fail(job_id, "new-worker", "retry")
    with storage.Session.begin() as session:
        session.get(storage.Job, job_id).status = "failed"
    response = client.post(f"/v1/documents/{job_id}/retry")
    assert response.status_code == 202
    assert submitted == [job_id, job_id]


def test_reject_wrong_value_and_conflicting_variants(pdf):
    pages = read_pages(pdf)
    wrong = Candidate(value=48, unit="V", source=Evidence(page=1, quote="Rated voltage: 24 V"))
    result = validate_candidates(template("motor"), {"rated_voltage": [wrong]}, pages)
    assert result["rated_voltage"].value is None
    assert result["rated_voltage"].issues
    pages[0].text += "\nRated voltage: 48 V"
    candidates = match_fields(pages[0].text, 1, template("motor"))
    result = validate_candidates(template("motor"), candidates, pages)
    assert result["rated_voltage"].value is None
    assert "Conflicting values or part variants." in result["rated_voltage"].issues


def test_units_and_schema():
    assert normalize(1200, "mV", "V") == pytest.approx(1.2)
    assert normalize(32, "Ncm", "N m") == pytest.approx(.32)
    assert normalize(4000, "min-1", "rpm") == 4000
    with pytest.raises(ValueError):
        normalize(1, "A", "V")
    with pytest.raises(ValueError):
        validate_schema({"type": "object", "properties": {"x": {"type": "array"}}})
    assert validate_schema(template("sensor"))


def test_upload_job_recovery_and_corrections(client, pdf):
    response = client.post("/v1/documents", files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")})
    assert response.status_code == 202
    job_id = response.json()["id"]
    assert client.get(f"/v1/documents/{job_id}/result").status_code == 409
    token = str(uuid4())
    assert storage.claim(job_id, token)
    assert not storage.claim(job_id, str(uuid4()))
    result = Pipeline().run(storage.document_path(job_id), template("motor"), fixed="text")
    assert storage.finish(job_id, token, result)
    assert not storage.finish(job_id, token, result)
    assert client.get(f"/v1/documents/{job_id}/pages/1").status_code == 200
    correction = {"revision": 1, "values": {"rated_voltage": 25}}
    response = client.put(f"/v1/documents/{job_id}/corrections", json=correction)
    assert response.status_code == 200
    assert response.json()["revision"] == 2
    assert response.json()["fields"]["rated_voltage"]["reviewed"]
    history = client.get(f"/v1/documents/{job_id}/revisions").json()
    assert [entry["revision"] for entry in history] == [2, 1]
    original = client.get(f"/v1/documents/{job_id}/revisions/1").json()
    assert original["fields"]["rated_voltage"]["raw"]["source"]["quote"] == "Rated voltage: 24 V"
    assert client.get(f"/v1/documents/{job_id}/revisions/99").status_code == 404
    assert client.put(f"/v1/documents/{job_id}/corrections", json=correction).status_code == 409
    assert "rated_voltage,25" in client.get(f"/v1/documents/{job_id}/export?format=csv").text


def test_upload_persists_requested_part_and_correction_candidate_identity(client, pdf):
    response = client.post("/v1/documents", files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")},
                           data={"selected_part": "SL250"})
    assert response.status_code == 202
    job_id = response.json()["id"]
    assert response.json()["selected_part"] == "SL250"
    assert response.json()["schema"]["x-requested-part"] == "SL250"

    token = str(uuid4())
    assert storage.claim(job_id, token)
    result = Pipeline().run(storage.document_path(job_id), template("motor"), fixed="text")
    assert storage.finish(job_id, token, result)
    option = result["fields"]["rated_voltage"]["candidates"][0]
    response = client.put(f"/v1/documents/{job_id}/corrections", json={
        "revision": 1,
        "values": {"rated_voltage": 24},
        "candidate_ids": {"rated_voltage": option["id"]},
    })
    assert response.status_code == 200
    field = response.json()["fields"]["rated_voltage"]
    assert field["candidate_id"] == option["id"]
    assert field["raw"]["source"]["quote"] == "Rated voltage: 24 V"


def test_variant_tables_do_not_auto_accept_unbound_cells():
    from datasheet_parser.part_binding import detect_parts
    from datasheet_parser.engines.native_tables import _part_code
    from datasheet_parser.engines.extractors import match_fields
    from datasheet_parser.part_binding import bind_candidates, has_unbound_variant_candidates
    from datasheet_parser.specs import Page, table_row_values

    assert "L12" in detect_parts("Miniature Linear Motion Series L12")
    assert _part_code("14mm/s") is None
    values = table_row_values("Stroke Option 10 mm 30mm 50mm 100mm", "Stroke", "mm")
    assert values == [(10.0, "mm"), (30.0, "mm"), (50.0, "mm"), (100.0, "mm")]

    page = Page(1, "L12\nStroke Option 10 mm 30mm 50mm 100mm", b"", 600, 800, {})
    candidates = match_fields(page.text, 1, template("actuator"))
    assert has_unbound_variant_candidates(candidates)
    result = validate_candidates(template("actuator"), candidates, [page])
    selected = bind_candidates(candidates, ["L12"], "L12", [page])
    selected_result = validate_candidates(template("actuator"), selected, [page])

    assert result["stroke"].value is None
    assert selected_result["stroke"].value is None


def test_part_selection_requeues_job_and_creates_a_new_revision(client, pdf, monkeypatch):
    queued = []
    monkeypatch.setattr(api, "enqueue_after_commit", queued.append)
    upload = client.post("/v1/documents", files={"file": ("motor.pdf", pdf.read_bytes(), "application/pdf")})
    job_id = upload.json()["id"]
    queued.clear()
    token = str(uuid4())
    assert storage.claim(job_id, token)
    result = Pipeline().run(storage.document_path(job_id), template("motor"), fixed="text")
    assert storage.finish(job_id, token, result)

    response = client.put(f"/v1/documents/{job_id}/part", json={"selected_part": "SL250"})
    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    assert response.json()["selected_part"] == "SL250"
    assert queued == [job_id]
    retry_token = str(uuid4())
    assert storage.claim(job_id, retry_token)
    result["requested_part"] = "SL250"
    assert storage.finish(job_id, retry_token, result)
    latest = client.get(f"/v1/documents/{job_id}/result").json()
    assert latest["revision"] == 2
    assert latest["requested_part"] == "SL250"


def test_image_and_invalid_upload(client, pdf):
    with pymupdf.open(pdf) as document:
        image = document[0].get_pixmap().tobytes("png")
    response = client.post("/v1/documents", files={"file": ("scan.png", image, "image/png")})
    assert response.status_code == 202
    assert len(read_pages(storage.document_path(response.json()["id"]))) == 1
    response = client.post("/v1/documents", files={"file": ("bad.pdf", b"bad", "application/pdf")})
    assert response.status_code == 415


def test_retry_limit(client, pdf):
    job_id = client.post("/v1/documents", files={"file": ("motor.pdf", pdf.read_bytes())}).json()["id"]
    for _ in range(3):
        token = str(uuid4())
        assert storage.claim(job_id, token)
        storage.fail(job_id, token, "timeout")
    assert client.get(f"/v1/documents/{job_id}").json()["status"] == "failed"
    assert not storage.claim(job_id, str(uuid4()))
    assert client.post(f"/v1/documents/{job_id}/retry").status_code == 202
    assert client.get(f"/v1/documents/{job_id}").json()["attempts"] == 0
    assert client.post(f"/v1/documents/{job_id}/retry").status_code == 409
    assert storage.claim(job_id, str(uuid4()))


def test_batch_export_uses_latest_revision_and_escapes_cells(client, pdf):
    ids = [client.post("/v1/documents", files={"file": ("=motor.pdf", pdf.read_bytes())}).json()["id"]
           for _ in range(2)]
    token = str(uuid4())
    assert storage.claim(ids[0], token)
    result = Pipeline().run(storage.document_path(ids[0]), template("motor"), fixed="text")
    assert storage.finish(ids[0], token, result)
    assert client.put(f"/v1/documents/{ids[0]}/corrections",
                      json={"revision": 1, "values": {"rated_voltage": 25}}).status_code == 200
    response = client.get("/v1/batch/export", params=[("ids", i) for i in ids])
    assert response.status_code == 200
    assert "'=motor.pdf" in response.text
    assert f"{ids[0]},'=motor.pdf,completed,2,,rated_voltage,25" in response.text
    assert f"{ids[1]},'=motor.pdf,queued" in response.text


def test_temperature_range_and_table_header():
    from datasheet_parser.specs import Page
    text = "Operating Temperature -10°C to +50°C"
    page = Page(1, text, b"", 1, 1, {})
    candidates = match_fields(text, 1, template("sensor"))
    fields = validate_candidates(template("sensor"), candidates, [page])
    assert fields["temperature_min"].value == -10
    assert fields["temperature_max"].value == 50
    page.text += "\nRated voltage (V)\n24"
    candidate = Candidate(value=24, unit="V", source=Evidence(page=1, quote="Rated voltage (V)\n24"))
    fields = validate_candidates(template("motor"), {"rated_voltage": [candidate]}, [page])
    assert fields["rated_voltage"].value == 24


def test_worker_attempt_logs_omit_extracted_values_and_quotes():
    from datasheet_parser.tasks import safe_attempt_summary

    attempts = [{"page": 1, "route": "vision", "seconds": .1,
                 "model": "test-model", "values": {"rated_voltage": 24},
                 "usage": {"cost_usd": .001, "generation_id": "private-id"},
                 "validation_issues": {"rated_voltage": ["bad"]}}]

    summary = safe_attempt_summary(attempts)

    assert summary == [{"page": 1, "route": "vision", "seconds": .1,
                        "model": "test-model", "usage": {"cost_usd": .001}}]


def test_fallback_preserves_conflicting_values(pdf):
    import pymupdf
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "Rated voltage: 24 V\nRated voltage: 48 V")
        document.save(pdf.parent / "conflict.pdf")
    result = Pipeline().run(pdf.parent / "conflict.pdf", template("motor"), fixed="text")
    field = result["fields"]["rated_voltage"]
    assert field["value"] is None
    assert "Conflicting values or part variants." in field["issues"]


def test_printed_nominal_voltage_across_line_break():
    from datasheet_parser.specs import Page
    page = Page(1, "The motors are intended for\noperation at 12 V.", b"", 1, 1, {})
    from datasheet_parser.engines.extractors import text_extract
    candidates = text_extract(page, template("motor"))
    assert validate_candidates(template("motor"), candidates, [page])["rated_voltage"].value == 12


def test_ocr_voltage_label_retains_original_evidence():
    from datasheet_parser.specs import Page
    page = Page(1, "1.1.Rated votage:\n1.2 VDC", b"", 1, 1, {})
    candidates = match_fields(page.text, 1, template("motor"))
    field = validate_candidates(template("motor"), candidates, [page])["rated_voltage"]
    assert field.value == 1.2
    assert field.raw.source.quote == "Rated votage:\n1.2 VDC"


def test_vision_quote_accepts_pdf_line_wrapping():
    from datasheet_parser.specs import Page
    page = Page(1, "The motors are intended for\noperation at 12 V.", b"", 1, 1, {})
    candidate = Candidate(value=12, unit="V", source=Evidence(
        page=1, quote="The motors are intended for operation at 12 V"))
    assert validate_candidates(template("motor"), {"rated_voltage": [candidate]}, [page])["rated_voltage"].value == 12


def test_alternate_scan_ocr_keeps_temperature_sign_conflict_for_review():
    from datasheet_parser.engines.extractors import merge_alternate_ocr_candidates
    from datasheet_parser.specs import Page

    positive = Candidate(value=40, unit="°C", source=Evidence(
        page=1, quote="Operating Temperature Ta 40 to +125 °C"))
    negative = Candidate(value=-40, unit="°C", source=Evidence(
        page=1, quote="Operating Temperature Ta —40 to +125 °C"))
    candidates = merge_alternate_ocr_candidates(
        {"temperature_min": [positive]}, {"temperature_min": [negative]})
    page = Page(1, positive.source.quote + "\n" + negative.source.quote, b"", 1, 1, {})

    result = validate_candidates(template("sensor"), candidates, [page], prefer_supported=True)

    assert result["temperature_min"].value is None
    assert len(result["temperature_min"].candidates) == 2


def test_alternate_scan_ocr_preserves_conflicting_temperature_signs():
    from datasheet_parser.engines.extractors import merge_alternate_ocr_candidates
    from datasheet_parser.specs import Page

    positive = Candidate(value=40, unit="°C", source=Evidence(
        page=1, quote="Operating Temperature Ta 40 to +125 °C"))
    negative = Candidate(value=-40, unit="°C", source=Evidence(
        page=1, quote="Operating Temperature Ta —40 to +125 °C"))
    candidates = merge_alternate_ocr_candidates(
        {"temperature_min": [positive]}, {"temperature_min": [negative]})
    page = Page(1, positive.source.quote + "\n" + negative.source.quote, b"", 1, 1, {})

    result = validate_candidates(template("sensor"), candidates, [page], prefer_supported=True)

    assert result["temperature_min"].value is None
    assert len(result["temperature_min"].candidates) == 2
    assert result["temperature_max"].value is None


def test_valid_evidence_survives_an_unsupported_alternative():
    from datasheet_parser.specs import Page

    page = Page(1, "Rated voltage: 24 V", b"", 1, 1, {})
    good = Candidate(value=24, unit="V", source=Evidence(page=1, quote="Rated voltage: 24 V"))
    unsupported = Candidate(value=48, unit="V", source=Evidence(page=1, quote="Rated voltage: 48 V"))
    schema = template("motor")
    field = validate_candidates(schema, {"rated_voltage": [good, unsupported]}, [page],
                                prefer_supported=True)["rated_voltage"]
    assert field.value == 24 and not field.issues

    page.text += "\nRated voltage: 48 V"
    field = validate_candidates(schema, {"rated_voltage": [good, unsupported]}, [page],
                                prefer_supported=True)["rated_voltage"]
    assert field.value is None
    assert "Conflicting values or part variants." in field.issues






def test_table_cell_requires_matching_header_and_unit():
    from datasheet_parser.specs import Page
    page = Page(2, "", b"", 1, 1, {})
    page.table_cells[(0, 1, 1)] = {"text": "24000", "header": "Rated voltage mV", "part": "ABC123"}
    candidate = Candidate(value=24000, unit="mV", source=Evidence(
        page=2, quote="24000", context="Rated voltage mV", table_cell=(0, 1, 1), part="ABC123"))
    fields = validate_candidates(template("motor"), {"rated_voltage": [candidate]}, [page])
    assert fields["rated_voltage"].value == 24
    candidate.unit = "V"
    assert validate_candidates(template("motor"), {"rated_voltage": [candidate]}, [page])["rated_voltage"].value is None


def test_vision_variant_proposal_requires_matching_local_part_cell():
    from datasheet_parser.pipeline import restrict_variant_vision_candidates
    from datasheet_parser.engines.vision import VisionItem

    schema = template("motor")
    model_candidate = VisionItem("rated_voltage", 24, "V", "Rated voltage: 24 V", "M24").candidate(1)
    wrong_value = VisionItem("rated_voltage", 48, "V", "Rated voltage: 48 V", "M24").candidate(1)
    other_part = Candidate(value=24, unit="V", source=Evidence(
        page=1, quote="24", context="Rated voltage V", table_cell=(0, 1, 1), part="M48"))
    selected_part = Candidate(value=24, unit="V", source=Evidence(
        page=1, quote="24", context="Rated voltage V", table_cell=(0, 1, 2), part="M24"))

    matching = restrict_variant_vision_candidates(
        {"rated_voltage": [model_candidate]}, {"rated_voltage": [selected_part]}, schema, "M24")
    wrong = restrict_variant_vision_candidates(
        {"rated_voltage": [wrong_value]}, {"rated_voltage": [selected_part]}, schema, "M24")
    wrong_part = restrict_variant_vision_candidates(
        {"rated_voltage": [model_candidate]}, {"rated_voltage": [other_part]}, schema, "M24")

    assert matching["rated_voltage"] == [selected_part]
    assert wrong == {}
    assert wrong_part == {}


def test_vision_variant_restriction_reconciles_numeric_string_with_local_candidate():
    from datasheet_parser.pipeline import restrict_variant_vision_candidates
    from datasheet_parser.engines.vision import VisionItem

    schema = template("sensor")
    proposal = VisionItem("temperature_min", "-40", " °C ",
                          "Operating Temperature -40 to +125", "MPX5700").candidate(1)
    local = Candidate(value=-40, unit="°C", source=Evidence(
        page=1, quote="Operating Temperature Ta —40 to +125 °C", part="MPX5700"))

    restricted = restrict_variant_vision_candidates(
        {"temperature_min": [proposal]}, {"temperature_min": [local]}, schema, "MPX5700")

    assert restricted["temperature_min"] == [local]




def test_grouped_numbers_and_celsius_ranges():
    from datasheet_parser.specs import Page
    page = Page(1, "Rated speed 11,600 rpm\nOperating temperature -20 ~ 70 Celsius", b"", 1, 1, {})
    fields = validate_candidates(template("motor"), match_fields(page.text, 1, template("motor")), [page])
    assert fields["rated_speed"].value == 11600
    assert fields["temperature_min"].value == -20
    assert fields["temperature_max"].value == 70
    assert normalize(25, "Celsius", "°C") == 25





def test_pipeline_accepts_supported_vision_result_without_network(pdf, monkeypatch):
    from datasheet_parser.engines.vision import VisionItem, VisionReply

    pipeline = Pipeline()

    class LocalVision:
        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            item = VisionItem("rated_voltage", 24, "V", "Rated voltage: 24 V", None)
            return VisionReply([item], {"cost_usd": 0.0}, "mock-vision", .01, False)

    pipeline.vision = LocalVision()
    result = pipeline.run(pdf, template("motor"), fixed="vision")
    assert result["fields"]["rated_voltage"]["value"] == 24
    assert result["routing"]["vision_requests"] == 1
    assert result["attempts"][0]["route"] == "vision"


def test_pipeline_does_not_count_cached_vision_reply_as_provider_request(pdf):
    from datasheet_parser.engines.vision import VisionItem, VisionReply

    class CachedVision:
        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            item = VisionItem("rated_voltage", 24, "V", "Rated voltage: 24 V", None)
            return VisionReply([item], {"cost_usd": 0.0}, "mock-vision", 0.0, True)

    pipeline = Pipeline()
    pipeline.vision = CachedVision()
    result = pipeline.run(pdf, template("motor"), fixed="vision")

    assert result["routing"]["vision_requests"] == 0
    assert result["routing"]["vision_cache_hits"] == 1


def test_pipeline_counts_provider_request_that_returns_an_error(pdf):
    from datasheet_parser.engines.vision import VisionError

    class FailingVision:
        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            raise VisionError("OpenRouter vision request returned HTTP 429.", request_sent=True)

    pipeline = Pipeline()
    pipeline.vision = FailingVision()
    result = pipeline.run(pdf, template("motor"), fixed="vision")

    assert result["routing"]["vision_requests"] == 1
    assert "HTTP 429" in result["warnings"][0]["error"]


def test_balanced_vision_failure_preserves_local_value(tmp_path):
    from datasheet_parser.engines.vision import VisionError

    path = tmp_path / "local-value-and-missing-field.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 50), "Rated voltage: 24 V")
        page.insert_text((40, 70), "Rated torque")
        doc.save(path)

    class FailingVision:
        calls = 0

        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            self.calls += 1
            raise VisionError("OpenRouter vision request returned HTTP 503.", request_sent=True)

    pipeline = Pipeline()
    vision = FailingVision()
    pipeline.vision = vision
    result = pipeline.run(path, template("motor"), mode="balanced")

    assert vision.calls == 1
    assert result["routing"]["vision_requests"] == 1
    assert result["fields"]["rated_voltage"]["value"] == 24
    assert any("HTTP 503" in warning["error"] for warning in result["warnings"])


@pytest.mark.parametrize("fixed,mode", [("vision", "minimum_cost"), (None, "balanced")])
def test_image_only_scan_reaches_vision_after_ocr_failure(tmp_path, fixed, mode):
    from datasheet_parser.engines.vision import VisionItem, VisionReply

    searchable = tmp_path / "searchable.pdf"
    with pymupdf.open() as source:
        source.new_page().insert_text((72, 72), "Rated voltage: 24 V")
        searchable.write_bytes(source.tobytes())
    with pymupdf.open(searchable) as source:
        scan_png = source[0].get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
    scan_path = tmp_path / "scan.pdf"
    with pymupdf.open() as scan:
        page = scan.new_page()
        page.insert_image(page.rect, stream=scan_png)
        scan.save(scan_path)

    pipeline = Pipeline()

    def fail_ocr(page, schema, corrupted=None, force_paddle=False):
        raise RuntimeError("OCR model unavailable")

    class LocalVision:
        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            item = VisionItem("rated_voltage", 24, "V", "Rated voltage: 24 V", None)
            return VisionReply([item], {"cost_usd": 0.0}, "mock-vision", .01, False)

    pipeline.ocr.extract = fail_ocr
    pipeline.vision = LocalVision()
    result = pipeline.run(scan_path, template("motor"), fixed=fixed, mode=mode)

    assert result["routing"]["vision_requests"] == 1
    assert result["fields"]["rated_voltage"]["value"] is None
    assert result["routing"]["vision_suggestions"][0]["value"] == 24
    assert any(warning["route"] == "ocr" for warning in result["warnings"])


def test_balanced_vision_keeps_rendered_scan_after_ocr_returns_empty(tmp_path):
    from datasheet_parser.engines.vision import OpenRouterVisionEngine, VisionReply
    from datasheet_parser.specs import Page

    searchable = tmp_path / "searchable.pdf"
    with pymupdf.open() as source:
        page = source.new_page()
        page.insert_text((72, 72), "Unrecognized scan text")
        searchable.write_bytes(source.tobytes())
    with pymupdf.open(searchable) as source:
        scan_png = source[0].get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
    scan_path = tmp_path / "scan.pdf"
    with pymupdf.open() as scan:
        page = scan.new_page()
        page.insert_image(page.rect, stream=scan_png)
        scan.save(scan_path)

    pipeline = Pipeline()

    def empty_ocr(page, schema, corrupted=None, force_paddle=False):
        return {}, Page(page.number, "unrecognized scan text", page.image,
                        page.width, page.height, page.features)

    class LocalVision:
        calls = 0

        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            self.calls += 1
            payload = OpenRouterVisionEngine(api_key="test-key", model="openrouter/free")._payload(
                page.image, page.number, schema, field_names, selected_part,
            )
            assert payload["messages"][0]["content"][1]["image_url"]["url"].startswith(
                "data:image/jpeg;base64,"
            )
            return VisionReply([], {"cost_usd": 0.0}, "mock-vision", .01, False)

    pipeline.ocr.extract = empty_ocr
    vision = LocalVision()
    pipeline.vision = vision
    result = pipeline.run(scan_path, template("sensor"), selected_part="MPX5700", mode="balanced")

    assert vision.calls == 1
    assert result["routing"]["vision_requests"] == 1
    assert not any(warning["route"] == "vision" for warning in result["warnings"])


def test_pipeline_rejects_unknown_route(pdf):
    with pytest.raises(ValueError, match="Unknown route"):
        Pipeline().run(pdf, template("motor"), fixed="unknown")


def test_sparse_overlay_on_scan_routes_to_ocr():
    from datasheet_parser.pipeline import deterministic_route

    features = {"text_density": .2, "image_coverage": .8, "drawing_density": 0}
    assert deterministic_route(features) == "ocr"
    assert deterministic_route({**features, "text_density": 8}) == "text"


def test_empty_vector_drawing_does_not_route_to_ocr():
    from datasheet_parser.pipeline import deterministic_route, likely_corrupted_text

    features = {"text_density": 0, "image_coverage": 0, "drawing_density": 1}
    assert deterministic_route(features) == "layout"
    assert likely_corrupted_text("S p e e d    C e r r u t n    R e t a d    R e t a d")
    assert not likely_corrupted_text("D R E A M F U S I O N T E C H N O L O G I E S")
    assert not likely_corrupted_text("X X X X X X\nX X X X X X")


def test_ocr_text_avoids_paddle_even_for_corrupt_native_fonts(monkeypatch):
    import csv
    import io
    import pymupdf
    from datasheet_parser.engines.extractors import OCREngine
    from datasheet_parser.specs import Page

    document = pymupdf.open()
    image = document.new_page(width=100, height=100).get_pixmap(alpha=False).tobytes("png")
    columns = ("level", "page_num", "block_num", "par_num", "line_num", "word_num",
               "left", "top", "width", "height", "conf", "text")
    rows = [
        ("5", "1", "1", "1", "1", "1", "5", "5", "30", "12", "96", "Rated"),
        ("5", "1", "1", "1", "1", "2", "38", "5", "40", "12", "96", "voltage:"),
        ("5", "1", "1", "1", "1", "3", "80", "5", "15", "12", "96", "24"),
        ("5", "1", "1", "1", "1", "4", "98", "5", "10", "12", "96", "V"),
    ]
    output = io.StringIO()
    writer = csv.writer(output, delimiter="\t")
    writer.writerow(columns)
    writer.writerows(rows)
    completed = __import__("subprocess").CompletedProcess([], 0, output.getvalue().encode(), b"")
    monkeypatch.setattr("datasheet_parser.engines.extractors.shutil.which", lambda _: "/fake/tesseract")
    monkeypatch.setattr("datasheet_parser.engines.extractors.subprocess.run", lambda *a, **kw: completed)
    engine = OCREngine()
    monkeypatch.setattr(engine, "_paddle", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("Paddle should not load after a parseable fast OCR pass")))
    page = Page(1, "corrupt native text", image, 100, 100, {})
    page.primary_text = "S p e e d    R e t a d"
    candidates, extracted = engine.extract(page, template("motor"), corrupted=True)
    assert candidates["rated_voltage"][0].value == 24
    assert extracted.text == "Rated voltage: 24 V"


def test_clear_text_avoids_unnecessary_layout(pdf, monkeypatch):
    from datasheet_parser.specs import Page
    page = Page(1, "Rated voltage: 24 V", b"", 100, 100,
                {"text_density": 1, "image_coverage": 0, "drawing_density": 0,
                 "line_count": 1, "page_area": 10000, "scan_contrast": 0})
    monkeypatch.setattr("datasheet_parser.pipeline.read_pages", lambda path, **kwargs: [page])
    pipeline = Pipeline()
    def unexpected(*args):
        raise AssertionError("Unnecessary engine invoked")
    monkeypatch.setattr(pipeline.layout, "extract", unexpected)
    monkeypatch.setattr(pipeline.ocr, "extract", unexpected)
    result = pipeline.run(pdf, template("motor"))
    assert result["fields"]["rated_voltage"]["value"] == 24
    assert [attempt["route"] for attempt in result["attempts"]] == ["text"]


def test_scan_page_identity_is_detected_before_selected_part_filtering(pdf, monkeypatch):
    from datasheet_parser.engines.vision import VisionItem, VisionReply
    from datasheet_parser.specs import Page

    text = ("MPX5700 SERIES\nMPX5700D\n"
            "Operating Temperature Ta 40 to +125 °C\n"
            "Operating Temperature Ta —40 to +125 °C")
    features = {"text_density": 0.0, "image_coverage": 1.0,
                "drawing_density": 0.0, "line_count": 0.0,
                "page_area": 10000.0, "scan_contrast": 0.2}
    page = Page(1, "", b"scan image", 100, 100, features)
    monkeypatch.setattr("datasheet_parser.pipeline.read_pages", lambda *args, **kwargs: [page])

    pipeline = Pipeline()

    def extract_ocr(_, schema):
        return match_fields(text, 1, schema), Page(1, text, b"scan image", 100, 100, features)

    monkeypatch.setattr(pipeline.ocr, "extract", extract_ocr)

    class LocalVision:
        def extract(self, page, schema, field_names, selected_part=None, cache_dir=None,
                    timeout_seconds=None, remaining_budget_usd=None):
            items = [
                VisionItem("temperature_min", -40, "°C",
                           "Operating Temperature Ta —40 to +125 °C", "MPX5700"),
                VisionItem("temperature_max", 125, "°C",
                           "Operating Temperature Ta —40 to +125 °C", "MPX5700"),
            ]
            return VisionReply(items, {"cost_usd": 0.0}, "mock-vision", .01, False)

    pipeline.vision = LocalVision()
    result = pipeline.run(pdf, template("sensor"), selected_part="MPX5700", mode="balanced")

    assert result["detected_parts"] == ["MPX5700", "MPX5700D"]
    assert result["fields"]["temperature_min"]["value"] == -40
    assert result["fields"]["temperature_max"]["value"] == 125
    assert result["routing"]["vision_requests"] == 1


def test_sensor_operating_range_keeps_temperature_and_pressure_ranges_together():
    from datasheet_parser.specs import Page
    page = Page(2, "BMP390\nOperating range\n-40 ‒ +85 °C, 300‒1250 hPa", b"", 100, 100, {})
    candidates = match_fields(page.text, page.number, template("sensor"))
    fields = validate_candidates(template("sensor"), candidates, [page])

    assert fields["temperature_min"].value == -40
    assert fields["temperature_max"].value == 85
    assert fields["pressure_range_min"].value == 30_000
    assert fields["pressure_range_max"].value == 125_000
    assert fields["pressure_range_min"].raw.source.page == 2
