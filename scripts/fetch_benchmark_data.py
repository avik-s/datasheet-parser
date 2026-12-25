"""Fetch and hash-check the real manufacturer PDFs in the benchmark manifest."""

import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "benchmarks" / "manifest.jsonl"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, destination: Path, expected: str, record_id: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".download")
    request = Request(url, headers={"User-Agent": "datasheet-parser-benchmark/0.3"})
    with urlopen(request, timeout=45) as response, temporary.open("wb") as handle:
        while chunk := response.read(1024 * 1024):
            handle.write(chunk)
    actual = sha256(temporary)
    if actual != expected:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"Downloaded hash differs for {record_id}: {actual}")
    temporary.replace(destination)


def materialize_excerpt(record: dict, destination: Path) -> None:
    source_path = (MANIFEST.parent / record["source_path"]).resolve()
    source_hash = record.get("source_sha256")
    source_pages = record.get("source_page_map")
    if ROOT not in source_path.parents or not source_hash or not source_pages:
        raise ValueError(f"Invalid excerpt metadata: {record['id']}")
    if not source_path.is_file() or sha256(source_path) != source_hash:
        download(record["source_url"], source_path, source_hash, record["id"] + " source")

    try:
        import pymupdf
    except ImportError as error:
        raise RuntimeError("Install the project dependencies to prepare PDF excerpts.") from error
    temporary = destination.with_suffix(destination.suffix + ".download")
    with pymupdf.open(source_path) as source, pymupdf.open() as excerpt:
        for page_number in source_pages:
            if not isinstance(page_number, int) or not 1 <= page_number <= len(source):
                raise ValueError(f"Invalid source page map for {record['id']}")
            excerpt.insert_pdf(source, from_page=page_number - 1, to_page=page_number - 1)
        excerpt.save(temporary, garbage=4, deflate=True)
    actual = sha256(temporary)
    if actual != record["sha256"]:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"Prepared excerpt hash differs for {record['id']}: {actual}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary.replace(destination)


def main() -> None:
    records = [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines()
               if line.strip()]
    for record in records:
        if record.get("synthetic") or not record.get("source_url"):
            continue
        destination = (MANIFEST.parent / record["path"]).resolve()
        if ROOT not in destination.parents:
            raise ValueError(f"Manifest path escapes the repository: {record['id']}")
        expected = record.get("sha256")
        if not expected:
            raise ValueError(f"Real record has no SHA-256: {record['id']}")
        if destination.is_file() and sha256(destination) == expected:
            print(f"verified {record['id']}")
            continue
        if record.get("source_page_map"):
            materialize_excerpt(record, destination)
        else:
            download(record["source_url"], destination, expected, record["id"])
        print(f"downloaded {record['id']}")


if __name__ == "__main__":
    main()
