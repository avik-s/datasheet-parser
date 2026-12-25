"""Exercise a running local Datasheet Parser API. Writes sample exports on success."""

import argparse
import json
import time
from pathlib import Path

import httpx
import pymupdf


def document(text, pages=1, encrypted=False):
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page().insert_text((72, 72), text)
        options = {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "owner_pw": "owner",
                   "user_pw": "user"} if encrypted else {}
        return pdf.tobytes(**options)


def image(text, kind):
    with pymupdf.open(stream=document(text), filetype="pdf") as pdf:
        return pdf[0].get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes(kind)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--output", type=Path, default=Path("output/smoke"))
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=args.url, timeout=30) as client:
        def upload(name, data, template, schema=None):
            form = {"template_name": template}
            if schema:
                form["custom_schema"] = json.dumps(schema)
            response = client.post("/v1/documents", data=form, files={"file": (name, data)})
            response.raise_for_status()
            return response.json()["id"]

        for name, data, status in (
            ("broken.pdf", b"broken", 415),
            ("many.pdf", document("test", 31), 422),
            ("locked.pdf", document("test", encrypted=True), 422),
        ):
            response = client.post("/v1/documents", files={"file": (name, data)})
            assert response.status_code == status, (name, response.status_code)
        ids = [
            upload("motor.pdf", document("Rated voltage: 24 V"), "motor"),
            upload("actuator.png", image("Stroke: 20 mm", "png"), "actuator"),
            upload("sensor.jpg", image("Frequency: 50 Hz", "jpeg"), "sensor"),
            upload("custom.pdf", document("Rated voltage: 12 V"), "motor",
                   {"type": "object", "properties": {"voltage": {"type": "number",
                    "description": "Rated voltage", "x-unit": "V"}}}),
        ]
        deadline = time.monotonic() + args.timeout
        for identifier in ids:
            while time.monotonic() < deadline:
                response = client.get("/v1/documents/" + identifier)
                response.raise_for_status()
                state = response.json()
                if state["status"] == "completed":
                    break
                if state["status"] == "failed":
                    raise RuntimeError(state)
                time.sleep(5)
            else:
                raise TimeoutError(identifier)
        for identifier, field, expected in zip(ids, ("rated_voltage", "stroke", "frequency", "voltage"),
                                                (24, 20, 50, 12)):
            result = client.get("/v1/documents/" + identifier + "/result")
            result.raise_for_status()
            value = result.json()["fields"][field]
            assert value["value"] == expected and value["raw"]["source"], (field, value)
        first = "/v1/documents/" + ids[0]
        correction = {"revision": 1, "values": {"rated_voltage": 25}}
        response = client.put(first + "/corrections", json=correction)
        response.raise_for_status()
        assert response.json()["revision"] == 2
        assert client.put(first + "/corrections", json=correction).status_code == 409
        assert client.put(first + "/corrections", json={"revision": 2,
                          "values": {"rated_voltage": "invalid"}}).status_code == 422
        assert client.get("/v1/documents/" + ids[3] + "/result").json()["revision"] == 1
        assert client.get(first + "/pages/1").status_code == 200
        for fmt in ("json", "csv"):
            response = client.get(first + "/export", params={"format": fmt})
            response.raise_for_status()
            (args.output / ("sample." + fmt)).write_bytes(response.content)
        print("API smoke checks passed:", ", ".join(ids))


if __name__ == "__main__":
    main()
