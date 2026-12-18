
#!/usr/bin/env python3
"""Create a clean planner-facing inventory CSV."""

import csv
from pathlib import Path

# Keep both CSV files in the same folder as this script.
BASE_DIR = Path(__file__).resolve().parent
INPUT_FILE = BASE_DIR / "raw_inventory.csv"
OUTPUT_FILE = BASE_DIR / "cleaned_inventory.csv"

REQUIRED_COLUMNS = {
    "row", "site_or_app", "platform", "environment",
    "media_type", "reach_m", "floor_cpm_inr", "language",
}

# Working publisher groups. Ownership will be verified separately.
PUBLISHER_GROUPS = {
    "JioHotstar": "JioHotstar",
    "facebook.com": "Facebook",
    "whatsapp.com": "WhatsApp",
    "Netflix": "Netflix",
    "bhaskar.com": "Dainik Bhaskar",
    "Dainik Bhaskar": "Dainik Bhaskar",
    "Zee News": "Zee News",
    "ndtv.com": "NDTV",
    "ndtv.in": "NDTV",
    "NDTV": "NDTV",
    "Way2News": "Way2News",
    "Way2News - Short News App": "Way2News",
    "dailyhunt.in": "Dailyhunt",
    "Roblox": "Roblox",
    "sarkariresult.com": "Sarkari Result",
}

CATEGORIES = {
    "JioHotstar": "OTT / Streaming",
    "Facebook": "Social",
    "WhatsApp": "Messaging",
    "Netflix": "OTT / Streaming",
    "Dainik Bhaskar": "News",
    "Zee News": "News",
    "NDTV": "News",
    "Way2News": "News",
    "Dailyhunt": "News / Aggregation",
    "Roblox": "Gaming / UGC",
    "Sarkari Result": "Jobs / Information",
}

COLUMNS = [
    "Publisher",
    "Property",
    "Category",
    "Environment",
    "Format",
    "Language",
    "Reported Reach (M)",
    "Reported Floor CPM (INR)",
]


def clean_environment(platform, environment):
    """Standardise the supplied environment without guessing."""
    if platform == "Mobile OTT" or environment == "App, OTT":
        return "Mobile OTT"
    if platform == "CTV" or environment == "CTV":
        return "CTV"
    if environment == "Web/mWeb":
        return "Web / mobile web"
    if environment == "App":
        return "App"
    return environment or platform or "Not supplied"


def clean_language(language):
    """Standardise separators without changing the supplied languages."""
    parts = language.replace("+", ",").split(",")
    cleaned = []

    for part in parts:
        name = part.strip()
        if name and name.casefold() not in {
            value.casefold() for value in cleaned
        }:
            cleaned.append(name)

    return ", ".join(cleaned)


def property_name(name, platform):
    """Give each property a clear name under its publisher."""
    labels = {
        ("JioHotstar", "Mobile OTT"): "JioHotstar - Mobile OTT",
        ("JioHotstar", "CTV"): "JioHotstar - CTV",
        ("Dainik Bhaskar", "App"): "Dainik Bhaskar App",
        ("Zee News", "App"): "Zee News App",
        ("NDTV", "App"): "NDTV App",
        ("Way2News", "App"): "Way2News App",
        ("Netflix", "CTV"): "Netflix CTV",
        ("Roblox", "App"): "Roblox App",
    }

    return labels.get((name, platform), name)


def main():
    if not INPUT_FILE.exists():
        raise FileNotFoundError(
            "raw_inventory.csv must be in the same folder as audit.py"
        )

    with INPUT_FILE.open(
        "r", newline="", encoding="utf-8-sig"
    ) as file:
        reader = csv.DictReader(file)

        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(
                f"Missing columns: {', '.join(sorted(missing))}"
            )

        raw_rows = list(reader)

    cleaned_rows = []

    for row in raw_rows:
        source_name = row["site_or_app"].strip()
        platform = row["platform"].strip()

        publisher = PUBLISHER_GROUPS.get(source_name, source_name)

        cleaned_rows.append({
            "Publisher": publisher,
            "Property": property_name(source_name, platform),
            "Category": CATEGORIES.get(publisher, "Unclassified"),
            "Environment": clean_environment(
                platform, row["environment"].strip()
            ),
            "Format": row["media_type"].strip(),
            "Language": clean_language(row["language"].strip()),
            "Reported Reach (M)": row["reach_m"].strip(),
            "Reported Floor CPM (INR)": row["floor_cpm_inr"].strip(),
        })

    # Replace the previous CSV instead of appending duplicate rows.
    with OUTPUT_FILE.open(
        "w", newline="", encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(cleaned_rows)

    print(f"Read {len(raw_rows)} rows from raw_inventory.csv")
    print(
        f"Created cleaned_inventory.csv "
        f"with {len(cleaned_rows)} rows and {len(COLUMNS)} columns"
    )
    print("Publisher names are repeated for easy filtering.")
    print("Reach and CPM values are unchanged.")
    print("Language separators have been standardised.")


if __name__ == "__main__":
    main()
