def validate(rows):
    import os

    os.environ.setdefault("GX_ANALYTICS_ENABLED", "false")
    import great_expectations as gx
    import pandas as pd

    frame = pd.DataFrame(rows)
    ctx = gx.get_context(mode="ephemeral")
    src = ctx.data_sources.add_pandas(name="seed")
    asset = src.add_dataframe_asset(name="references")
    batch = asset.add_batch_definition_whole_dataframe("all").get_batch(
        batch_parameters={"dataframe": frame}
    )
    checks = [
        gx.expectations.ExpectColumnValuesToBeUnique(column="po"),
        gx.expectations.ExpectColumnValuesToNotBeNull(column="vendor"),
        gx.expectations.ExpectColumnValuesToBeBetween(column="amount", min_value=1),
        gx.expectations.ExpectColumnValuesToMatchRegex(
            column="account", regex=r"^\d{10,18}$"
        ),
        gx.expectations.ExpectColumnValuesToMatchRegex(
            column="number", regex=r"^INV-\d+$"
        ),
    ]
    for check in checks:
        if not batch.validate(check).success:
            raise ValueError(
                "Seed data rejected by Great Expectations: " + type(check).__name__
            )
