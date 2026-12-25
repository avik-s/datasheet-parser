"""Create the separate image-only scan fixture from a public scan source."""

import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
SOURCE_URL = "https://d26lpennugtm8s.cloudfront.net/stores/198/075/rte/Sensor_MPX5700.pdf"
SOURCE_SHA256 = "3572ca80df254f28eafd198a52a46e34561db8098e6ad5ae050e81a86557486b"
FIXTURE_SHA256 = "5a2be3a7f6d4dd0e0d8682df2b72276c0982a6c677ac0426dfe9baf9f6125de9"
SOURCE_PATH = ROOT / "benchmarks/datasets/scan/mpx5700-scan-source.pdf"
FIXTURE_PATH = ROOT / "benchmarks/datasets/scan/mpx5700-page-2-image-only.pdf"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_source() -> None:
    if SOURCE_PATH.is_file() and sha256(SOURCE_PATH) == SOURCE_SHA256:
        return
    SOURCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = SOURCE_PATH.with_suffix(".download")
    request = Request(SOURCE_URL, headers={"User-Agent": "datasheet-parser-e2e-fixture/0.3"})
    with urlopen(request, timeout=45) as response, temporary.open("wb") as handle:
        while chunk := response.read(1024 * 1024):
            handle.write(chunk)
    if sha256(temporary) != SOURCE_SHA256:
        temporary.unlink(missing_ok=True)
        raise ValueError("The scan source hash changed; review the fixture annotation before use.")
    temporary.replace(SOURCE_PATH)


def main() -> None:
    try:
        import pymupdf
    except ImportError as error:
        raise SystemExit("Install the project dependencies to prepare the scan fixture.") from error
    ensure_source()
    temporary = FIXTURE_PATH.with_suffix(".download.pdf")
    with pymupdf.open(SOURCE_PATH) as source:
        if len(source) < 2:
            raise ValueError("The scan source no longer contains the annotated second page.")
        page = source[1]
        raster = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
        with pymupdf.open() as fixture:
            page_out = fixture.new_page(width=page.rect.width, height=page.rect.height)
            page_out.insert_image(page_out.rect, stream=raster.tobytes("png"))
            fixture.set_metadata({"title": "MPX5700 scan fixture",
                                  "author": "datasheet-parser e2e test fixture",
                                  "subject": "One-page image-only raster derivative",
                                  "keywords": "scan fixture", "creator": "PyMuPDF",
                                  "producer": "PyMuPDF", "creationDate": "D:20261224000000Z",
                                  "modDate": "D:20261224000000Z", "trapped": "False"})
            fixture.save(temporary, garbage=4, deflate=True, no_new_id=True)
    actual = sha256(temporary)
    if actual != FIXTURE_SHA256:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"Generated scan hash changed ({actual}); review it before use.")
    FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary.replace(FIXTURE_PATH)
    with pymupdf.open(FIXTURE_PATH) as fixture:
        if fixture[0].get_text().strip() or len(fixture[0].get_images(full=True)) != 1:
            raise ValueError("The scan fixture must contain one image and no embedded text.")
    print(json.dumps({"fixture": str(FIXTURE_PATH), "sha256": actual,
                      "pages": 1, "embedded_text": False, "images": 1}, indent=2))


if __name__ == "__main__":
    main()
