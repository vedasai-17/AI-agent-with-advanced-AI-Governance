"""Validate complete reference batches before any database write."""

import hashlib
import json
import os


def validate(rows, vendors):
    os.environ.setdefault("GX_ANALYTICS_ENABLED", "false")
    import great_expectations as gx
    import pandas as pd
    from great_expectations.data_context.types.base import ProgressBarsConfig

    if not rows or not vendors:
        raise ValueError("Reference batches must be nonempty")
    required = {
        "po",
        "vendor",
        "amount",
        "account",
        "number",
        "receipt",
        "kind",
        "date",
    }
    if any(not isinstance(row, dict) or not required <= row.keys() for row in rows):
        raise ValueError("Reference batch is missing required columns")
    if any(type(row["amount"]) is not int for row in rows):
        raise ValueError("Reference amounts must use integer paise")
    if any(not isinstance(v, (list, tuple)) or len(v) != 3 for v in vendors):
        raise ValueError("Vendor batch requires id, name and beneficiary")
    ctx = gx.get_context(mode="ephemeral")
    ctx.variables.progress_bars = ProgressBarsConfig(globally=False)
    source = ctx.data_sources.add_pandas(name="references")
    completed = 0

    def check(name, frame, expectations):
        nonlocal completed
        asset = source.add_dataframe_asset(name=name)
        batch = asset.add_batch_definition_whole_dataframe("all").get_batch(
            batch_parameters={"dataframe": frame}
        )
        for expectation in expectations:
            if not batch.validate(expectation).success:
                raise ValueError(
                    f"{name} rejected by Great Expectations: {type(expectation).__name__}"
                )
            completed += 1

    exp = gx.expectations
    vendor_frame = pd.DataFrame(vendors, columns=["id", "name", "beneficiary"])
    check(
        "vendors",
        vendor_frame,
        [
            exp.ExpectColumnValuesToBeUnique(column="id"),
            exp.ExpectColumnValuesToNotBeNull(column="id"),
            exp.ExpectColumnValuesToMatchRegex(column="id", regex=r"^V-\d+$"),
            exp.ExpectColumnValuesToNotBeNull(column="name"),
            exp.ExpectColumnValuesToMatchRegex(column="name", regex=r"\S"),
            exp.ExpectColumnValuesToNotBeNull(column="beneficiary"),
            exp.ExpectColumnValuesToMatchRegex(
                column="beneficiary", regex=r"^\d{10,18}$"
            ),
        ],
    )
    frame = pd.DataFrame(rows)
    check(
        "orders",
        frame,
        [
            exp.ExpectColumnValuesToBeUnique(column="po"),
            exp.ExpectCompoundColumnsToBeUnique(column_list=["vendor", "number"]),
            exp.ExpectColumnValuesToBeInSet(
                column="vendor", value_set=list(vendor_frame["id"])
            ),
            exp.ExpectColumnValuesToBeBetween(
                column="amount", min_value=1, max_value=2_147_483_647
            ),
            *[
                exp.ExpectColumnValuesToNotBeNull(column=column)
                for column in sorted(required)
            ],
            exp.ExpectColumnValuesToMatchRegex(column="po", regex=r"^PO-\d+$"),
            exp.ExpectColumnValuesToMatchRegex(column="number", regex=r"^INV-\d+$"),
            exp.ExpectColumnValuesToMatchRegex(column="receipt", regex=r"^SR-\d+$"),
            exp.ExpectColumnValuesToMatchRegex(
                column="date", regex=r"^\d{4}-\d{2}-\d{2}$"
            ),
            exp.ExpectColumnValuesToMatchRegex(column="account", regex=r"^\d{10,18}$"),
        ],
    )
    beneficiaries = {v[0]: v[2] for v in vendors}
    if any(row["account"] != beneficiaries[row["vendor"]] for row in rows):
        raise ValueError("Reference beneficiary differs from the approved vendor batch")
    digest = hashlib.sha256(
        json.dumps({"vendors": vendors, "orders": rows}, sort_keys=True).encode()
    ).hexdigest()
    return {
        "engine": "Great Expectations",
        "version": gx.__version__,
        "checks_passed": completed,
        "vendors": len(vendors),
        "orders": len(rows),
        "batch_sha256": digest,
    }
