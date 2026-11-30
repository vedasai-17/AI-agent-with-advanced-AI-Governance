"""Compare embedded PDF text with the same reader plus Tesseract fallback."""

import io
import json
from collections import Counter
from pathlib import Path

from pypdf import PdfReader

from ap.documents import parse, read_pages


def evaluate(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    baseline, ocr = Counter(), Counter()
    scores = {"legible": 0, "unreadable_totals_withheld": 0, "scans": 0}
    for item in manifest:
        data = (folder / item["file"]).read_bytes()
        extracted, _ = parse(read_pages(data))
        scores["scans"] += item["scan"]
        if not item["legible"]:
            scores["unreadable_totals_withheld"] += "amount" not in extracted
            continue
        scores["legible"] += 1
        pages = PdfReader(io.BytesIO(data)).pages if data.startswith(b"%PDF-") else []
        embedded, _ = parse([page.extract_text() or "" for page in pages])
        for field, target in item["fields"].items():
            baseline[field] += embedded.get(field) == target
            ocr[field] += extracted.get(field) == target
    return {
        "documents": len(manifest),
        **scores,
        "unreadable": len(manifest) - scores["legible"],
        "exact_matches": {
            "pdf_text_only": dict(baseline),
            "pdf_text_plus_ocr": dict(ocr),
        },
    }


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    result = evaluate(root / "examples/heldout")
    report = json.dumps(result, indent=2) + "\n"
    (root / "evaluation/phase3.json").write_text(report, encoding="utf-8")
    print(report)
