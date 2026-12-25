"""Small deterministic OpenRouter-compatible server for end-to-end tests."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


FIELDS = [
    {"name": "pressure_range_min", "value": 0, "unit": "kPa",
     "quote": "0 to 700 kPa", "part": "MPX5700"},
    {"name": "pressure_range_max", "value": 700, "unit": "kPa",
     "quote": "0 to 700 kPa", "part": "MPX5700"},
    {"name": "temperature_min", "value": -40, "unit": "°C",
     "quote": "Operating Temperature Ta —40 to +125 °C", "part": "MPX5700"},
    {"name": "temperature_max", "value": 125, "unit": "°C",
     "quote": "Operating Temperature Ta —40 to +125 °C", "part": "MPX5700"},
]


class Handler(BaseHTTPRequestHandler):
    requests = 0

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", "0"))
        print(f"request path={self.path} bytes={content_length}", flush=True)
        if self.path != "/api/v1/chat/completions":
            self.send_error(404)
            return
        self.rfile.read(content_length)
        type(self).requests += 1
        response = {
            "id": f"e2e-stub-{type(self).requests}",
            "model": "openrouter/free",
            "provider": "e2e-stub",
            "usage": {"prompt_tokens": 500, "completion_tokens": 120, "cost": 0.0},
            "choices": [{"message": {"content": json.dumps({"fields": FIELDS})}}],
        }
        data = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
