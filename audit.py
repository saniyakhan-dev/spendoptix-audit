
#!/usr/bin/env python3
"""Clean SpendOptix inventory and optionally check website ads.txt files."""

import argparse
import csv
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
RAW_FILE = HERE / "raw_inventory.csv"
CLEAN_FILE = HERE / "cleaned_inventory.csv"
SUPPLY_FILE = HERE / "supply_checks.csv"

# Working publisher groups based on supplied names.
# These are not proof of common legal ownership.
PUBLISHERS = {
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

REQUIRED = {
    "row", "site_or_app", "platform", "environment",
    "media_type", "reach_m", "floor_cpm_inr", "language",
}


def property_name(name, platform):
    """Keep different formats separate under the same publisher."""
    labels = {
        ("JioHotstar", "Mobile OTT"): "JioHotstar - Mobile OTT",
        ("JioHotstar", "CTV"): "JioHotstar - CTV",
        ("Netflix", "CTV"): "Netflix CTV",
        ("Dainik Bhaskar", "App"): "Dainik Bhaskar App",
        ("Zee News", "App"): "Zee News App",
        ("NDTV", "App"): "NDTV App",
        ("Way2News", "App"): "Way2News App",
        ("Roblox", "App"): "Roblox App",
    }
    return labels.get((name, platform), name)


def clean_environment(platform, environment):
    if platform == "Mobile OTT" or environment == "App, OTT":
        return "Mobile OTT"
    if platform == "CTV" or environment == "CTV":
        return "CTV"
    if environment == "Web/mWeb":
        return "Web / mobile web"
    return environment or platform or "Not supplied"


def clean_language(value):
    """Standardise separators only; do not guess or replace languages."""
    languages = []

    for part in value.replace("+", ",").split(","):
        language = part.strip()

        if language and language.casefold() not in {
            x.casefold() for x in languages
        }:
            languages.append(language)

    return ", ".join(languages)


def read_raw():
    if not RAW_FILE.exists():
        raise FileNotFoundError(
            "Keep raw_inventory.csv beside audit.py."
        )

    with RAW_FILE.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        missing = REQUIRED - set(reader.fieldnames or [])

        if missing:
            raise ValueError(
                "Missing columns: " + ", ".join(sorted(missing))
            )

        rows = list(reader)

    if not rows:
        raise ValueError("raw_inventory.csv has no records.")

    for row in rows:
        for field in ("reach_m", "floor_cpm_inr"):
            try:
                if float(row[field]) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(
                    f"Invalid {field} on source row {row['row']}."
                )

    return rows


def clean_rows(raw_rows):
    cleaned = []

    for row in raw_rows:
        name = row["site_or_app"].strip()
        platform = row["platform"].strip()
        publisher = PUBLISHERS.get(name, name)

        cleaned.append({
            "Publisher": publisher,
            "Property": property_name(name, platform),
            "Category": CATEGORIES.get(publisher, "Unclassified"),
            "Environment": clean_environment(
                platform, row["environment"].strip()
            ),
            "Format": row["media_type"].strip(),
            "Language": clean_language(row["language"].strip()),
            "Reported Reach (M)": row["reach_m"].strip(),
            "Reported Floor CPM (INR)": row["floor_cpm_inr"].strip(),
        })

    return cleaned


def write_csv(path, rows, columns):
    # Write mode replaces the old file instead of appending rows.
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def show_publisher_groups(raw_rows):
    groups = defaultdict(list)

    for row in raw_rows:
        name = row["site_or_app"].strip()
        groups[PUBLISHERS.get(name, name)].append(row)

    print("\nMULTI-PROPERTY PUBLISHER GROUPS")

    for publisher, properties in sorted(groups.items()):
        if len(properties) < 2:
            continue

        reaches = [float(row["reach_m"]) for row in properties]
        names = ", ".join(
            row["site_or_app"].strip() for row in properties
        )

        print(f"\n{publisher} ({len(properties)} properties): {names}")
        print(f"  Reported reach figures: {', '.join(map(str, reaches))}M")
        print(f"  Arithmetic sum (not unique reach): {sum(reaches):g}M")
        print("  Publisher-level unique reach: NOT MEASURED")

    print("\nGroups are working name-based classifications, not ownership proof.")
    print("Do not add property reach figures to claim unique publisher reach.")


def check_ads_txt(domain):
    url = f"https://{domain}/ads.txt"
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds")

    request = Request(
        url,
        headers={"User-Agent": "SpendOptixAudit/1.0"}
    )

    try:
        with urlopen(request, timeout=8) as response:
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            text = response.read(500_000).decode(
                "utf-8", errors="replace"
            )

    except HTTPError as error:
        status, content_type, text = error.code, "", ""

    except (URLError, TimeoutError, OSError) as error:
        return [
            domain, url, checked, "",
            f"REQUEST_ERROR: {type(error).__name__}",
            "", 0, ""
        ]

    owner = ""
    sellers = []

    if status != 200:
        result = f"HTTP_{status}"

    elif "html" in content_type.lower() or re.search(
        r"<\s*html\b", text[:1000], re.I
    ):
        result = "HTML_RESPONSE_NOT_ADS_TXT"

    else:
        for line in text.splitlines():
            line = line.strip()

            if not line or line.startswith("#"):
                continue

            if line.upper().startswith("OWNERDOMAIN="):
                owner = line.split("=", 1)[1].strip().lower()

            elif "," in line:
                parts = [part.strip() for part in line.split(",")]

                if len(parts) >= 3 and parts[2].upper() in {
                    "DIRECT", "RESELLER"
                }:
                    sellers.append(
                        f"{parts[0]}, {parts[1]}, {parts[2].upper()}"
                    )

        result = (
            "FILE_FOUND_WITH_SELLERS"
            if sellers else "FILE_FOUND_NO_VALID_SELLERS"
        )

    return [
        domain, url, checked, status, result,
        owner, len(sellers), "; ".join(sellers)
    ]


def run_crawl(raw_rows):
    # Website domains only. App-ads.txt needs a verified developer domain.
    domains = sorted({
        row["site_or_app"].strip().lower()
        for row in raw_rows
        if "." in row["site_or_app"]
        and " " not in row["site_or_app"].strip()
    })

    fields = [
        "domain", "url", "checked_at_utc", "http_status",
        "result", "owner_domain", "seller_count",
        "seller_declarations",
    ]

    results = [
        dict(zip(fields, check_ads_txt(domain)))
        for domain in domains
    ]

    write_csv(SUPPLY_FILE, results, fields)

    for result in results:
        print(
            f"{result['domain']:<24} "
            f"{result['result']:<30} "
            f"sellers={result['seller_count']}"
        )

    print(f"Saved checks to {SUPPLY_FILE.name}")
    print("A seller declaration does not prove an active SpendOptix/DV360 deal.")
    print("App-ads.txt requires the official app developer domain first.")


def main():
    parser = argparse.ArgumentParser(
        description="Clean and audit SpendOptix inventory."
    )
    parser.add_argument(
        "--crawl",
        action="store_true",
        help="also check website ads.txt files"
    )
    args = parser.parse_args()

    raw_rows = read_raw()
    cleaned = clean_rows(raw_rows)
    write_csv(CLEAN_FILE, cleaned, COLUMNS)

    print(f"Read {len(raw_rows)} rows from {RAW_FILE.name}")
    print(
        f"Created {CLEAN_FILE.name}: "
        f"{len(cleaned)} rows, {len(COLUMNS)} columns"
    )
    print("Publisher names repeat on every property row for filtering.")
    print("Reach and CPM are unchanged; language separators are standardised only.")

    show_publisher_groups(raw_rows)

    if args.crawl:
        print("\nWEBSITE ADS.TXT CHECKS (requires internet access)")
        run_crawl(raw_rows)


if __name__ == "__main__":
    try:
        main()
    except (FileNotFoundError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
