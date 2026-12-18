# SpendOptix — Inventory Audit

A data-quality and product-readiness audit of 16 advertising inventory records, approached from a media planner's perspective.

## Audit coverage

- Publisher and property name standardisation.
- Publisher grouping and potential reach overlap.
- Language, category and inventory classification checks.
- Reach and floor CPM validation flags.
- Public ads.txt supply checks for selected properties.
- TV9 Hindi audience split validation.
- Inventory assessment against a Hindi mobile news campaign brief.

## Repository contents

| File | Description |
|---|---|
| `raw_inventory.csv` | Original inventory dataset (16 records). |
| `cleaned_inventory.csv` | Standardised inventory with reported values preserved. |
| `audit.py` | Python code for data cleaning, validation and supply checks. |
| `supply_checks.csv` | Results from selected public supply checks. |

## Key approach

All 16 records are retained for traceability. Related properties are grouped under common publisher names without combining their reported reach. Missing information and uncertain classifications are flagged rather than filled with assumptions.

## Limitations

Public ads.txt declarations do not confirm active SpendOptix/DV360 deals. Publisher grouping does not establish deduplicated reach. Reported reach, CPM and audience figures require further validation before campaign activation.
