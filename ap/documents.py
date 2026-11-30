"""Read untrusted files in the OCR service. Return bounded text pages only."""

import io
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
from PIL import Image
from pypdf import PdfReader

LIMIT_BYTES = 8 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 20_000_000


def ocr(path):
    if not shutil.which("tesseract"):
        import tesserocr

        language_dir = os.environ.get(
            "TESSDATA_PREFIX", str(Path(__file__).resolve().parents[1] / ".local")
        )
        with tesserocr.PyTessBaseAPI(path=language_dir, lang="eng", psm=6) as reader:
            with Image.open(path) as image:
                reader.SetImage(image)
                return reader.GetUTF8Text()[:18000]
    p = subprocess.run(
        ["tesseract", str(path), "stdout", "--psm", "6"],
        capture_output=True,
        timeout=30,
        check=True,
    )
    return p.stdout.decode("utf-8", errors="replace")[:18000]


def read_pages(data):
    if len(data) > LIMIT_BYTES:
        raise ValueError("File exceeds 8 MiB")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        if data.startswith(b"%PDF-"):
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted or not 1 <= len(reader.pages) <= 6:
                raise ValueError("Upload an unencrypted PDF of 1 to 6 pages")
            src = root / "invoice.pdf"
            src.write_bytes(data)
            pages = []
            for i, page in enumerate(reader.pages, 1):
                txt = page.extract_text() or ""
                has_field_labels = re.search(
                    r"^\s*(?:" + "|".join(LABELS.values()) + r")\s*[:|]",
                    txt,
                    re.I | re.M,
                )
                if len(txt.strip()) < 30 or (not has_field_labels and len(page.images)):
                    prefix = root / f"page{i}"
                    subprocess.run(
                        [
                            "pdftoppm",
                            "-f",
                            str(i),
                            "-l",
                            str(i),
                            "-scale-to",
                            "2000",
                            "-singlefile",
                            "-png",
                            str(src),
                            str(prefix),
                        ],
                        timeout=30,
                        capture_output=True,
                        check=True,
                    )
                    txt = ocr(prefix.with_suffix(".png"))
                pages.append(txt[:18000])
            return pages
        with Image.open(io.BytesIO(data)) as im:
            if (
                im.format not in ("PNG", "JPEG")
                or im.width * im.height > Image.MAX_IMAGE_PIXELS
            ):
                raise ValueError("Unsupported image")
            src = root / "invoice.png"
            im.convert("L").save(src)
        return [ocr(src)]


def pages_for(data):
    from .runtime import require

    require("read_document")
    endpoint = os.getenv("OCR_URL")
    if endpoint:
        r = httpx.post(endpoint + "/read", content=data, timeout=210)
        r.raise_for_status()
        return r.json()["pages"]
    return read_pages(data)


LABELS = {
    "vendor": "Vendor ID|Supplier ID",
    "number": "Invoice no|Invoice number|Bill number",
    "date": "Invoice date|Bill date",
    "po": "Order reference|Purchase order|PO reference",
    "currency": "Currency",
    "amount": "Total due|Invoice total|Amount due",
    "line_amount": "Service amount|Line amount|Item amount",
    "account": "Beneficiary account|Account number",
}
FORMATS = {
    "vendor": r"V-[0-9]{3}",
    "number": r"INV-[0-9]{4,8}",
    "po": r"PO-[0-9]{4,8}",
    "date": r"\d{4}-\d{2}-\d{2}",
    "currency": r"[A-Z]{3}",
    "account": r"[0-9]{10,18}",
}
MONEY = re.compile(r"(?:\d{1,9}|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?")


def normalize(key, value):
    value = value.strip().upper()
    if key in ("amount", "line_amount"):
        if not MONEY.fullmatch(value):
            return None
        amount = Decimal(value.replace(",", ""))
        return int(amount * 100) if 0 < amount < 1_000_000_000 else None
    if not re.fullmatch(FORMATS[key], value):
        return None
    if key == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            return None
    return value


def parse(pages):
    fields, evidence = {}, {}
    ambiguous = False
    items = []
    for key, labels in LABELS.items():
        values = []
        for page, txt in enumerate(pages, 1):
            for match in re.finditer(
                r"^\s*(?:" + labels + r")\s*[:|]\s*([^\n\r]+)", txt, re.I | re.M
            ):
                raw = match[1].strip()
                value = normalize(key, raw)
                if value is None:
                    ambiguous = True
                    if key == "account":
                        fields["beneficiary_conflict"] = True
                    continue
                values.append(value)
                snippet = "[masked]" if key == "account" else raw
                evidence.setdefault(key, []).append({"page": page, "text": snippet})
                if key == "line_amount":
                    description = re.search(
                        r"^(?:Item description|Service description)\s*:\s*([^\r\n]{1,120})",
                        txt,
                        re.I | re.M,
                    )
                    items.append(
                        {
                            "description": description[1].strip()
                            if description
                            else "Service line",
                            "amount": value,
                            "page": page,
                        }
                    )
        if values:
            if key == "line_amount":
                fields[key] = sum(values)
            elif len(set(values)) == 1:
                fields[key] = values[0]
            else:
                ambiguous = True
                if key == "account":
                    fields["beneficiary_conflict"] = True
    fields["ambiguous"] = ambiguous
    fields["items"] = items
    return fields, evidence
