import json
from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from datasheet_parser.extraction import PageText, extract_rated_voltage


def write_datasheet(path: Path, specification: str) -> Path:
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "Motor datasheet")
        document.new_page().insert_text((72, 72), specification)
        document.save(path)
    return path


def test_returns_voltage_and_exact_source_as_json(tmp_path: Path) -> None:
    quote = "Rated voltage: 24 V"
    pdf = write_datasheet(tmp_path / "motor.pdf", quote)

    def fixed_extractor(pages: tuple[PageText, ...]) -> dict[str, object]:
        assert pages == (PageText(1, "Motor datasheet\n"), PageText(2, f"{quote}\n"))
        return {"rated_voltage": 24, "source": {"page": 2, "quote": quote}}

    result = extract_rated_voltage(pdf, fixed_extractor)

    assert json.loads(result.model_dump_json()) == {
        "rated_voltage": 24,
        "source": {"page": 2, "quote": quote},
    }


def test_returns_null_for_a_missing_rating(tmp_path: Path) -> None:
    pdf = write_datasheet(tmp_path / "motor.pdf", "Maximum voltage: 30 V")

    result = extract_rated_voltage(pdf, lambda pages: {"rated_voltage": None})

    assert json.loads(result.model_dump_json()) == {"rated_voltage": None, "source": None}


@pytest.mark.parametrize(
    "page,quote",
    [(1, "Rated voltage: 24 V"), (3, "Rated voltage: 24 V"), (2, "Rated voltage: 48 V")],
    ids=["wrong-page", "page-out-of-range", "quote-not-found"],
)
def test_returns_null_for_an_unmatched_source(tmp_path: Path, page: int, quote: str) -> None:
    pdf = write_datasheet(tmp_path / "motor.pdf", "Rated voltage: 24 V")

    result = extract_rated_voltage(
        pdf,
        lambda pages: {"rated_voltage": 24, "source": {"page": page, "quote": quote}},
    )

    assert result.rated_voltage is None
    assert result.source is None


def test_requires_a_citation_for_a_reported_rating(tmp_path: Path) -> None:
    pdf = write_datasheet(tmp_path / "motor.pdf", "Rated voltage: 24 V")

    with pytest.raises(ValidationError, match="must be provided together"):
        extract_rated_voltage(pdf, lambda pages: {"rated_voltage": 24})
