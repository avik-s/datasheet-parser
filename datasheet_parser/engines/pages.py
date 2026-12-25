"""Read documents into uniformly oriented, renderable pages."""

from pathlib import Path
from statistics import pstdev
from functools import partial

import pymupdf

from datasheet_parser.specs import Page


def render_scale(page, has_scan: bool) -> float:
    longest = max(page.rect.width, page.rect.height)
    # Scans can have very small PDF point dimensions.
    return min(min(3.0, 1600 / longest) if has_scan else 2.0, 2200 / longest)


def render_page(path: Path, index: int, has_scan: bool) -> bytes:
    with pymupdf.open(path) as document:
        page = document[index]
        scale = render_scale(page, has_scan)
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")


def read_pages(path: Path, *, lazy_images: bool = False,
               max_pages: int = 30) -> list[Page]:
    if max_pages < 1:
        raise ValueError("Page limit must be positive.")
    with pymupdf.open(path) as document:
        if not (document.is_pdf or document.metadata.get("format") == "Image"):
            raise ValueError("Expected a PDF or image.")
        if len(document) < 1:
            raise ValueError("Documents must contain at least one page.")
        pages = []
        for index in range(min(len(document), max_pages)):
            number = index + 1
            page = document[index]
            textpage = page.get_textpage(flags=pymupdf.TEXTFLAGS_TEXT) if lazy_images else None
            sorted_text = page.get_text("text", sort=True, textpage=textpage)
            reading_text = page.get_text("text", sort=False, textpage=textpage)
            rotated = False
            if lazy_images and sorted_text.strip():
                directions = {}
                for block in page.get_text("dict", textpage=textpage)["blocks"]:
                    for line in block.get("lines", []):
                        direction = tuple(line["dir"])
                        directions[direction] = directions.get(direction, 0) + sum(
                            len(span["text"]) for span in line["spans"])
                rotated = sum(count for (dx, dy), count in directions.items() if abs(dy) > .5) > sum(directions.values()) / 2
                if rotated:
                    sorted_text = reading_text
            # The PDF reading order can preserve sentences split by column sorting.
            text = sorted_text if " ".join(sorted_text.split()) == " ".join(reading_text.split()) else (
                sorted_text + "\n" + reading_text)
            area = max(page.rect.get_area(), 1)
            text_density = len(sorted_text.strip()) / area * 1000
            # Pages with enough native text always take the text route. Avoid
            # enumerating image and drawing geometry for those common pages.
            if lazy_images and text_density >= .5:
                image_area, drawings = 0.0, 0
            else:
                image_area = sum(pymupdf.Rect(image["bbox"]).get_area()
                                 for image in page.get_image_info())
                drawings = len(page.get_drawings())
            has_scan = bool(not sorted_text.strip() and image_area)
            image = partial(render_page, path, number - 1, has_scan)
            if not lazy_images:
                image = image()
            contrast = 0.0
            if not lazy_images or has_scan:
                gray = page.get_pixmap(matrix=pymupdf.Matrix(.2, .2), colorspace=pymupdf.csGRAY, alpha=False)
                contrast = pstdev(gray.samples) / 127.5 if gray.samples else 0.0
            features = {
                "text_density": text_density,
                "image_coverage": min(image_area / area, 1),
                "drawing_density": drawings / area * 1000,
                "line_count": float(len(sorted_text.splitlines())),
                "page_area": area,
                "scan_contrast": contrast,
            }
            result = Page(number, text, image, page.rect.width, page.rect.height, features)
            result.primary_text = sorted_text
            result.reading_text = reading_text
            result.rotated_text = rotated
            if lazy_images and not rotated:
                result.native_words = page.get_text("words", sort=True, textpage=textpage)
            pages.append(result)
        return pages


def preview(path: Path, number: int) -> bytes:
    with pymupdf.open(path) as document:
        if not 1 <= number <= len(document):
            raise IndexError("Page does not exist.")
        page = document[number - 1]
        scale = render_scale(page, bool(not page.get_text().strip() and page.get_images()))
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")
