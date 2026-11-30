"""Make two actual gateway calls and require a grounded extraction and nonempty summary."""

import os
from ap.documents import parse
from ap.models import explain, extract


def main():
    if not all(
        os.getenv(k)
        for k in ("LITELLM_URL", "PRESIDIO_ANALYZER", "PRESIDIO_ANONYMIZER")
    ):
        raise SystemExit(
            "Enable the models profile before the live provider smoke test"
        )
    import uuid

    run = uuid.uuid4().hex
    f, e = parse(
        [
            "Vendor ID: V-101\nInvoice no: INV-1000\nInvoice date: 2026-04-15\nPurchase order: PO-1000\nCurrency: INR\nService amount: 18400\nTotal due: 18400\nBeneficiary account: 990011220011"
        ]
    )
    first = extract(f, e, run)
    summary, second = explain(
        [{"code": "AMOUNT", "passed": True, "level": "hold"}], run
    )
    if (
        f.get("ambiguous")
        or not summary.strip()
        or first["provider"] != "OpenAI"
        or second["provider"] != "Groq"
    ):
        raise SystemExit("Hosted smoke test failed")
    print("Gateway smoke passed for OpenAI extraction and Groq summary. Run " + run)


if __name__ == "__main__":
    main()
