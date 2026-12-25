"""Vision extraction through the OpenRouter chat completions API."""

import base64
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pymupdf

from datasheet_parser.budget import configured_ledger
from datasheet_parser.specs import Candidate, Evidence, Page

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
PROMPT_VERSION = "e2e-v1"
DEFAULT_MODEL = "google/gemma-4-26b-a4b-it:free"


class VisionError(RuntimeError):
    """A safe, user-readable failure from a vision request."""

    def __init__(self, message: str, *, request_sent: bool = False):
        super().__init__(message)
        self.request_sent = request_sent


@dataclass
class VisionItem:
    name: str
    value: float | str | None
    unit: str | None
    quote: str | None
    part: str | None

    def candidate(self, page: int) -> Candidate:
        source = Evidence(page=page, quote=self.quote, part=self.part) if self.quote else None
        return Candidate(value=self.value, unit=self.unit, source=source)

    def as_dict(self, page: int) -> dict:
        return {
            "field": self.name,
            "value": self.value,
            "unit": self.unit,
            "quote": self.quote,
            "part": self.part,
            "page": page,
        }


@dataclass
class VisionReply:
    items: list[VisionItem]
    usage: dict[str, Any]
    model: str
    seconds: float
    cached: bool


class OpenRouterVisionEngine:
    """Extract page candidates while keeping the provider request bounded."""

    def __init__(self, api_key: str | None = None, model: str | None = None,
                 timeout_seconds: float | None = None):
        self.api_key = api_key if api_key is not None else os.getenv("OPENROUTER_API_KEY", "")
        self.model = model or os.getenv("SCHEMATICAI_VISION_MODEL", DEFAULT_MODEL)
        self.endpoint = os.getenv("SCHEMATICAI_OPENROUTER_URL", OPENROUTER_URL)
        self.timeout_seconds = timeout_seconds or float(
            os.getenv("SCHEMATICAI_VISION_TIMEOUT_SECONDS", "25"))

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def extract(self, page: Page, schema: dict, field_names: list[str],
                selected_part: str | None = None, cache_dir: Path | None = None,
                timeout_seconds: float | None = None,
                remaining_budget_usd: float | None = None) -> VisionReply:
        if not self.api_key:
            raise VisionError("OpenRouter vision is enabled, but OPENROUTER_API_KEY is not configured.")
        if not field_names:
            return VisionReply([], {}, self.model, 0.0, False)

        image = page.image
        request_payload = self._payload(image, page.number, schema, field_names, selected_part)
        cache_path = self._cache_path(cache_dir, image, request_payload)
        if cache_path and cache_path.exists():
            try:
                saved = json.loads(cache_path.read_text(encoding="utf-8"))
                items = [VisionItem(**item) for item in saved["items"]]
                return VisionReply(items, saved.get("usage", {}), saved["model"], 0.0, True)
            except (OSError, ValueError, KeyError, TypeError):
                cache_path.unlink(missing_ok=True)

        budget_estimate, budget_reservation = self._paid_request_estimate(remaining_budget_usd)
        request_payload["provider"] = self._provider_preferences()
        ledger = configured_ledger() if budget_estimate is not None else None
        reservation_id = ledger.reserve(budget_reservation) if ledger else None

        started = time.perf_counter()
        try:
            response = httpx.post(
                self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key}",
                         "Content-Type": "application/json"},
                json=request_payload,
                timeout=timeout_seconds or self.timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException as error:
            if ledger and reservation_id:
                ledger.mark_uncertain(reservation_id)
            raise VisionError("OpenRouter vision request timed out.", request_sent=True) from error
        except httpx.HTTPError as error:
            if ledger and reservation_id:
                ledger.mark_uncertain(reservation_id)
            raise VisionError("OpenRouter vision request could not connect.", request_sent=True) from error

        if response.status_code >= 400:
            if ledger and reservation_id:
                if response.status_code < 500:
                    ledger.release(reservation_id)
                else:
                    ledger.mark_uncertain(reservation_id)
            detail = self._safe_http_error_detail(response)
            suffix = f": {detail}" if detail else ""
            raise VisionError(f"OpenRouter vision request returned HTTP {response.status_code}{suffix}.",
                              request_sent=True)
        try:
            payload = response.json()
            raw_usage = payload.get("usage") or {}
            cost_usd = self._cost(raw_usage)
            if ledger and reservation_id:
                if cost_usd is None:
                    ledger.mark_uncertain(reservation_id)
                else:
                    ledger.settle(reservation_id, cost_usd, payload.get("id"))
            raw_content = payload["choices"][0]["message"]["content"]
            if isinstance(raw_content, list):
                raw_content = "".join(part.get("text", "") for part in raw_content
                                      if isinstance(part, dict))
            parsed = json.loads(raw_content) if isinstance(raw_content, str) else raw_content
            if not isinstance(parsed, dict) or not isinstance(parsed.get("fields"), list):
                raise ValueError("Missing fields array.")
            items = self._items(parsed["fields"], set(field_names))
        except (ValueError, KeyError, TypeError, IndexError) as error:
            if ledger and reservation_id:
                ledger.mark_uncertain(reservation_id)
            raise VisionError("OpenRouter returned invalid structured extraction data.",
                              request_sent=True) from error

        elapsed = time.perf_counter() - started
        usage = {
            "input_tokens": raw_usage.get("prompt_tokens"),
            "output_tokens": raw_usage.get("completion_tokens"),
            "cost_usd": cost_usd,
            "provider": payload.get("provider"),
            "generation_id": payload.get("id"),
        }
        if usage["cost_usd"] is None and (self.model.endswith(":free") or self.model == "openrouter/free"):
            usage["cost_usd"] = 0.0
        if budget_estimate is not None:
            usage["budget_estimate_usd"] = budget_estimate
            usage["budget_reservation_usd"] = budget_reservation
        reply = VisionReply(items, usage, payload.get("model") or self.model,
                            elapsed, False)
        if cache_path:
            self._save_cache(cache_path, reply)
        return reply

    @staticmethod
    def _safe_http_error_detail(response: httpx.Response) -> str | None:
        """Return a short structured provider error without echoing raw bodies."""
        try:
            payload = response.json()
        except (ValueError, TypeError):
            return None
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            return None

        fragments = []
        for key in ("code", "param", "message"):
            value = error.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                fragments.append(f"{key}={str(value).strip()}")
        if not fragments:
            return None
        detail = "; ".join(fragments)
        detail = re.sub(r"(?i)\bbearer\s+[^\s,;]+", "Bearer [redacted]", detail)
        detail = re.sub(r"(?i)\bsk-(?:or-v1-)?[A-Za-z0-9_-]{12,}\b", "[redacted key]", detail)
        detail = re.sub(r"[\r\n\t]+", " ", detail)
        return detail[:240]

    def _provider_preferences(self) -> dict:
        preferences = {"require_parameters": True}
        pinned_provider = os.getenv("SCHEMATICAI_VISION_PROVIDER")
        if pinned_provider:
            preferences["only"] = [pinned_provider]
        if self.model == "openrouter/free":
            return preferences
        if not self.model.endswith(":free"):
            prompt_price = self._positive_setting("SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION")
            completion_price = self._positive_setting("SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION")
            preferences["max_price"] = {"prompt": prompt_price, "completion": completion_price}
        return preferences

    def _paid_request_estimate(self, remaining_budget_usd: float | None) -> tuple[float, float] | tuple[None, None]:
        if self.model.endswith(":free") or self.model == "openrouter/free":
            return None, None
        if os.getenv("SCHEMATICAI_VISION_ALLOW_PAID", "").lower() != "true":
            raise VisionError("Paid vision models are disabled. Set a per-document budget to enable one.")
        budget = self._positive_setting("SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD")
        prompt_price = self._positive_setting("SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION")
        completion_price = self._positive_setting("SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION")
        try:
            input_tokens = int(os.getenv("SCHEMATICAI_VISION_MAX_INPUT_TOKENS_PER_PAGE", "12000"))
        except ValueError as error:
            raise VisionError("The per-page input token limit must be a positive integer.") from error
        if not 1 <= input_tokens <= 12000:
            raise VisionError("The per-page input token limit must be between 1 and 12000.")
        estimate = (input_tokens * prompt_price + 1200 * completion_price) / 1_000_000
        available = budget if remaining_budget_usd is None else min(budget, remaining_budget_usd)
        if estimate > available:
            raise VisionError("The remaining OpenRouter budget is too small for another vision request.")
        # Reserve the whole remaining per-document allowance before sending a
        # paid request. A successful response settles to provider-reported cost;
        # a timeout keeps the full reservation because its charge is unknown.
        return estimate, available

    @staticmethod
    def _positive_setting(name: str) -> float:
        try:
            value = float(os.getenv(name, "0"))
        except ValueError:
            value = 0.0
        if not value > 0:
            raise VisionError(f"{name} must be greater than zero for paid vision requests.")
        return value

    def _payload(self, image: bytes, page_number: int, schema: dict, field_names: list[str],
                 selected_part: str | None) -> dict:
        fields = []
        for name in field_names:
            prop = schema["properties"][name]
            fields.append({"name": name, "description": prop.get("description", name),
                           "unit": prop.get("x-unit")})
        part = selected_part or "Use the part identified on this page."
        prompt = (
            "Read only the requested engineering specifications from this datasheet page. "
            "Return each value exactly as printed, its printed unit, the product part number "
            "when visible, and a short verbatim quote from this page that includes the field "
            "label and value. Leave value and quote null when the page does not support them. "
            "Do not calculate, infer, convert units, or use information outside this page. "
            "Return only a JSON object with a fields array. Each array item must have name, "
            "value, unit, quote, and part keys. Use null for missing values. "
            f"Requested part: {part}. Page number: {page_number}. "
            f"Fields: {json.dumps(fields)}"
        )
        # JPEG is the most consistently accepted inline image format across
        # OpenRouter providers and keeps scanned page payloads smaller.
        image_bytes = pymupdf.Pixmap(image).tobytes("jpeg", jpg_quality=95)
        mime_type = "image/jpeg"
        data_url = f"data:{mime_type};base64," + base64.b64encode(image_bytes).decode("ascii")
        return {
            "model": self.model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]}],
            "response_format": {"type": "json_object"},
            "max_tokens": 1200,
            "stream": False,
        }

    @staticmethod
    def _items(raw_items: list, allowed_fields: set[str]) -> list[VisionItem]:
        items = []
        seen = set()
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise ValueError("A field result was not an object.")
            name = raw.get("name")
            if not isinstance(name, str) or name not in allowed_fields or name in seen:
                continue
            seen.add(name)
            value = raw.get("value")
            if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
                raise ValueError("A field value had an unsupported type.")
            if isinstance(value, float) and (value != value or abs(value) == float("inf")):
                raise ValueError("A field value was not finite.")
            quote = raw.get("quote")
            part = raw.get("part")
            unit = raw.get("unit")
            if quote is not None and not isinstance(quote, str):
                raise ValueError("A source quote had an unsupported type.")
            if part is not None and not isinstance(part, str):
                raise ValueError("A part number had an unsupported type.")
            if unit is not None and not isinstance(unit, str):
                raise ValueError("A unit had an unsupported type.")
            if quote and len(quote) > 600:
                quote = quote[:600]
            items.append(VisionItem(name, value, unit, quote, part))
        return items

    @staticmethod
    def _cost(usage: dict) -> float | None:
        value = usage.get("cost", usage.get("total_cost"))
        if value is None:
            return None
        try:
            cost = float(value)
        except (TypeError, ValueError):
            return None
        return cost if cost >= 0 else None

    @staticmethod
    def _cache_path(cache_dir: Path | None, image: bytes, payload: dict) -> Path | None:
        if cache_dir is None:
            return None
        cache_key = {key: value for key, value in payload.items() if key != "messages"}
        cache_key["prompt"] = payload["messages"][0]["content"][0]["text"]
        cache_key["provider"] = os.getenv("SCHEMATICAI_VISION_PROVIDER")
        cache_key["image"] = hashlib.sha256(image).hexdigest()
        digest = hashlib.sha256(json.dumps(cache_key, sort_keys=True).encode()).hexdigest()
        return cache_dir / f"{digest}.json"

    @staticmethod
    def _save_cache(path: Path, reply: VisionReply) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        contents = json.dumps({"items": [item.__dict__ for item in reply.items],
                               "usage": reply.usage, "model": reply.model})
        temporary = path.with_suffix(".tmp")
        temporary.write_text(contents, encoding="utf-8")
        temporary.replace(path)
