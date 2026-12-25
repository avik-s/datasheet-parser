"""Extract a cited rated voltage from a PDF with selectable text."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, PositiveInt, model_validator


@dataclass(frozen=True)
class PageText:
    number: int
    text: str


class SourceCitation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    page: PositiveInt = Field(description="One-based page number")
    quote: str = Field(pattern=r"\S", description="Exact text from the cited page")


class RatedVoltageResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    rated_voltage: FiniteFloat | None = Field(description="Rated voltage in volts")
    source: SourceCitation | None = None

    @model_validator(mode="after")
    def check_source(self) -> Self:
        if (self.rated_voltage is None) != (self.source is None):
            raise ValueError("A rated voltage and its source must be provided together.")
        return self


PageExtractor = Callable[[tuple[PageText, ...]], dict[str, object]]


def extract_rated_voltage(pdf_path: str | Path, extractor: PageExtractor) -> RatedVoltageResult:
    """Read a text PDF and validate the candidate returned by the supplied extractor.

    An unmatched quote yields a missing result. A malformed response raises a
    validation error so the caller can distinguish it from an unsupported field.
    """
    with pymupdf.open(pdf_path) as document:
        if not document.is_pdf:
            raise ValueError("Expected a PDF document.")
        pages = tuple(
            PageText(number=number, text=page.get_text("text"))
            for number, page in enumerate(document, start=1)
        )

    if not any(page.text.strip() for page in pages):
        raise ValueError("The PDF has no selectable text.")

    result = RatedVoltageResult.model_validate(extractor(pages))
    source = result.source
    if source is None:
        return result

    if source.page > len(pages) or source.quote not in pages[source.page - 1].text:
        return RatedVoltageResult(rated_voltage=None)
    return result
