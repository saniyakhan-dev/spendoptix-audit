
#!/usr/bin/env python3
"""Clean SpendOptix inventory and optionally crawl website ads.txt files."""

import argparse
import csv
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE_DIR = Path(__file__).resolve().parent
RAW_FILE = BASE_DIR / "raw_inventory.csv"
CLEAN_FILE = BASE_DIR / "cleaned_inventory.csv"
SUPPLY_FILE = BASE_DIR / "supply_checks.csv"

# Working publisher groups based on supplied property names.
# These are candidate groups, not proof of common legal ownership.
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

CLEAN_COLUMNS = [
    "S.No.",
    "Publisher",
    "Property",
    "Category",
    "Environment",
    "Format",
    "Language",
    "Reported Reach (M)",
    "Reported Floor CPM (INR)",
]

# One summary row per website, not one row per seller declaration.
SUPPLY_COLUMNS = [
    "Publisher",
    "Source Row(s)",
    "Domain",
    "ads.txt URL",
    "Checked At (UTC)",
    "HTTP Status",
    "File Result",
    "OWNERDOMAIN",
    "MANAGERDOMAIN",
    "Seller Declarations",
    "Unique Seller Records",
    "Unique DIRECT Records",
    "Unique RESELLER Records",
    "Unique Seller Domains",
    "Sample Google Seller IDs",
    "Malformed Lines",
]

REQUIRED_COLUMNS = {
    "row",
    "site_or_app",
    "platform",
    "environment",
    "media_type",
    "reach_m",
    "floor_cpm_inr",
    "language",
}


def property_name(name, platform):
    """Keep distinct properties under the same publisher."""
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
    """Standardise the supplied environment without guessing."""
    if platform == "Mobile OTT" or environment == "App, OTT":
        return "Mobile OTT"
    if platform == "CTV" or environment == "CTV":
        return "CTV"
    if environment == "Web/mWeb":
        return "Web / mobile web"
    return environment or platform or "Not supplied"


def clean_language(value):
    """Standardise separators without changing supplied languages."""
    languages = []

    for part in value.replace("+", ",").split(","):
        language = part.strip()

        if language and language.casefold() not in {
            item.casefold() for item in languages
        }:
            languages.append(language)

    return ", ".join(languages)


def read_raw():
    """Read and validate the original inventory CSV."""
    if not RAW_FILE.exists():
        raise FileNotFoundError(
            "Keep raw_inventory.csv in the same folder as audit.py."
        )

    with RAW_FILE.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])

        if missing:
            raise ValueError(
                "Missing input columns: "
                + ", ".join(sorted(missing))
            )

        rows = list(reader)

    if not rows:
        raise ValueError("raw_inventory.csv contains no records.")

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
    """Create the planner-facing inventory."""
    cleaned = []

    for row in raw_rows:
        source_name = row["site_or_app"].strip()
        platform = row["platform"].strip()
        publisher = PUBLISHERS.get(source_name, source_name)

        cleaned.append({
            "S.No.": row["row"].strip(),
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

    return cleaned


def write_csv(path, rows, columns):
    """Write a CSV, replacing any previous output."""
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def show_publisher_groups(raw_rows):
    """Show candidate groups and warn against adding their reach."""
    groups = defaultdict(list)

    for row in raw_rows:
        name = row["site_or_app"].strip()
        publisher = PUBLISHERS.get(name, name)
        groups[publisher].append(row)

    print("\nMULTI-PROPERTY PUBLISHER GROUPS")

    for publisher, properties in sorted(groups.items()):
        if len(properties) < 2:
            continue

        reaches = [float(row["reach_m"]) for row in properties]
        names = ", ".join(
            row["site_or_app"].strip() for row in properties
        )

        print(f"\n{publisher} ({len(properties)} properties): {names}")
        print(f"  Reported property reach: {', '.join(map(str, reaches))}M")
        print(f"  Arithmetic sum (NOT unique reach): {sum(reaches):g}M")
        print("  Publisher-level unique reach: NOT MEASURED")

    print(
        "\nPublisher groups are working name-based classifications, "
        "not proof of common ownership."
    )
    print("Do not add property reach figures to claim unique publisher reach.")


def parse_ads_txt(text):
    """Extract ownership fields and seller declarations."""
    owner_domain = ""
    manager_domains = []
    sellers = []
    malformed = 0

    for original_line in text.splitlines():
        line = original_line.split("#", 1)[0].strip()

        if not line:
            continue

        if re.match(
            r"^(OWNERDOMAIN|MANAGERDOMAIN|INVENTORYPARTNERDOMAIN)\s*=",
            line,
            re.IGNORECASE,
        ):
            key, value = line.split("=", 1)
            key = key.strip().upper()
            value = value.strip().lower()

            if key == "OWNERDOMAIN":
                owner_domain = value
            elif key == "MANAGERDOMAIN":
                if value not in manager_domains:
                    manager_domains.append(value)

            continue

        parts = [part.strip() for part in line.split(",")]

        if len(parts) < 3 or parts[2].upper() not in {
            "DIRECT", "RESELLER"
        }:
            malformed += 1
            continue

        sellers.append({
            "seller_domain": parts[0].lower(),
            "seller_id": parts[1],
            "relationship": parts[2].upper(),
            "certification_id": parts[3] if len(parts) > 3 else "",
        })

    return owner_domain, manager_domains, sellers, malformed


def check_ads_txt(domain, source_rows, publisher, timeout):
    """Fetch ads.txt and return one compact summary for the website."""
    url = f"https://{domain}/ads.txt"
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    request = Request(
        url,
        headers={"User-Agent": "SpendOptixInventoryAudit/1.0"},
    )

    try:
        with urlopen(request, timeout=timeout) as response:
            status = response.status
            final_url = response.geturl()
            content_type = response.headers.get("Content-Type", "")
            text = response.read(500_000).decode(
                "utf-8", errors="replace"
            )

    except HTTPError as error:
        status = error.code
        final_url = error.geturl()
        content_type = ""
        text = ""

    except (URLError, TimeoutError, OSError) as error:
        return {
            "Publisher": publisher,
            "Source Row(s)": source_rows,
            "Domain": domain,
            "ads.txt URL": url,
            "Checked At (UTC)": checked_at,
            "HTTP Status": "",
            "File Result": f"REQUEST_ERROR: {type(error).__name__}",
            "OWNERDOMAIN": "",
            "MANAGERDOMAIN": "",
            "Seller Declarations": "",
            "Unique Seller Records": "",
            "Unique DIRECT Records": "",
            "Unique RESELLER Records": "",
            "Unique Seller Domains": "",
            "Sample Google Seller IDs": "",
            "Malformed Lines": "",
        }

    if status != 200:
        result = f"HTTP_{status}"
        owner_domain, manager_domains, sellers, malformed = "", [], [], 0

    elif "html" in content_type.lower() or re.search(
        r"<\s*html\b", text[:1000], re.IGNORECASE
    ):
        result = "HTML_RESPONSE_NOT_ADS_TXT"
        owner_domain, manager_domains, sellers, malformed = "", [], [], 0

    else:
        owner_domain, manager_domains, sellers, malformed = parse_ads_txt(text)
        result = (
            "FILE_FOUND_WITH_SELLERS"
            if sellers
            else "FILE_FOUND_NO_VALID_SELLERS"
        )

    # Remove exact duplicate seller records for the summary counts.
    unique_sellers = list({
        (
            seller["seller_domain"],
            seller["seller_id"],
            seller["relationship"],
            seller["certification_id"],
        ): seller
        for seller in sellers
    }.values())

    direct_count = sum(
        seller["relationship"] == "DIRECT"
        for seller in unique_sellers
    )
    reseller_count = sum(
        seller["relationship"] == "RESELLER"
        for seller in unique_sellers
    )

    seller_domains = sorted({
        seller["seller_domain"]
        for seller in unique_sellers
        if seller["seller_domain"]
    })

    google_ids = []
    for seller in unique_sellers:
        if (
            seller["seller_domain"] == "google.com"
            and seller["seller_id"]
            and seller["seller_id"] not in google_ids
        ):
            google_ids.append(seller["seller_id"])

    return {
        "Publisher": publisher,
        "Source Row(s)": source_rows,
        "Domain": domain,
        "ads.txt URL": final_url,
        "Checked At (UTC)": checked_at,
        "HTTP Status": status,
        "File Result": result,
        "OWNERDOMAIN": owner_domain,
        "MANAGERDOMAIN": "; ".join(manager_domains),
        "Seller Declarations": len(sellers),
        "Unique Seller Records": len(unique_sellers),
        "Unique DIRECT Records": direct_count,
        "Unique RESELLER Records": reseller_count,
        "Unique Seller Domains": len(seller_domains),
        "Sample Google Seller IDs": "; ".join(google_ids[:5]),
        "Malformed Lines": malformed,
    }


def run_crawl(raw_rows, timeout):
    """Check website ads.txt files and save one row per domain."""
    sites = defaultdict(list)

    for row in raw_rows:
        domain = row["site_or_app"].strip().lower()

        if "." in domain and " " not in domain and "/" not in domain:
            sites[domain].append(row)

    results = []
    print("\nWEBSITE ADS.TXT CHECKS")

    for domain in sorted(sites):
        rows = sites[domain]

        publisher_names = {
            PUBLISHERS.get(
                row["site_or_app"].strip(),
                row["site_or_app"].strip(),
            )
            for row in rows
        }

        publisher = ", ".join(sorted(publisher_names))
        source_rows = ", ".join(row["row"] for row in rows)

        summary = check_ads_txt(
            domain, source_rows, publisher, timeout
        )
        results.append(summary)

        print(
            f"{domain:<24} "
            f"{summary['File Result']:<32} "
            f"Seller records: {summary['Unique Seller Records']}"
        )

    write_csv(SUPPLY_FILE, results, SUPPLY_COLUMNS)

    print(f"\nSaved compact evidence to {SUPPLY_FILE.name}")
    print(f"Summary contains {len(results)} website rows.")
    print(
        "Seller counts are based on declarations in ads.txt; "
        "they do not prove an active SpendOptix/DV360 deal."
    )
    print("This crawl checks website ads.txt only.")
    print(
        "For apps/CTV, first confirm the official app developer "
        "domain, then check app-ads.txt."
    )
    print(
        "Google seller IDs are included as samples for "
        "targeted sellers.json cross-checks."
    )


def main():
    parser = argparse.ArgumentParser(
        description="Clean SpendOptix inventory and check supply files."
    )

    parser.add_argument(
        "--crawl",
        action="store_true",
        help="also fetch website ads.txt files",
    )

    parser.add_argument(
        "--timeout",
        type=int,
        default=10,
        help="network timeout in seconds (default: 10)",
    )

    args = parser.parse_args()

    raw_rows = read_raw()
    cleaned = clean_rows(raw_rows)

    write_csv(CLEAN_FILE, cleaned, CLEAN_COLUMNS)

    print(f"Read {len(raw_rows)} rows from {RAW_FILE.name}")
    print(
        f"Created {CLEAN_FILE.name}: "
        f"{len(cleaned)} rows, {len(CLEAN_COLUMNS)} columns"
    )
    print("S.No. follows the original source row number.")
    print("Publisher names repeat on every property row for filtering.")
    print("Reach and CPM are unchanged.")
    print("Only language separators are standardised.")

    show_publisher_groups(raw_rows)

    if args.crawl:
        run_crawl(raw_rows, args.timeout)


if __name__ == "__main__":
    try:
        main()
    except (FileNotFoundError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
