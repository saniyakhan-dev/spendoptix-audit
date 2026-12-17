#!/usr/bin/env python3
"""
SpendOptix inventory audit.

Input:
    raw_inventory.csv       (16-row "Discover Inventory" export, untouched)

Outputs:
    cleaned_inventory.csv   (planner view, 10 columns, buyable rows)
    excluded_inventory.csv  (quarantined rows + ads.txt evidence + reason)
    audience_checks.csv     (tv9hindi.com math and targeting audit)

Routing rules (in order):
  1. Closed platform class (Meta, WhatsApp, Netflix, Roblox) -> excluded
  2. Brand-safety / MFA vertical (Jobs/Government)          -> excluded
  3. Web row + definitive ads.txt 404                        -> excluded
  4. Unclassified publisher                                  -> planner, tag Verify Publisher
  5. Otherwise                                               -> planner, tag from live evidence

Design notes:
- Raw values are preserved. Est_ prefix on reach/floor marks them as exported
  estimates until confirmed against rate cards, SSPs, or DV360 reach planner.
- 403, timeout, or HTML response is NOT treated as absence. Only a 404 for both
  ads.txt and app-ads.txt excludes a web row.
- Repeated floor values are flagged as a pattern to confirm (rate card tier vs
  placeholder), never treated as an error.
- Semantic knowledge (closed platform, vertical, publisher grouping, language
  corrections) is kept in explicit rule tables because it cannot be derived from
  a raw CSV or from ads.txt alone. Unknown sites are tagged Verify Publisher
  rather than silently classified as normal.

Run:
    python3 audit_inventory.py             # live ads.txt checks
    python3 audit_inventory.py --no-live   # offline, deterministic
"""
from __future__ import annotations

import csv
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

LIVE = "--no-live" not in sys.argv

# ---------------------------------------------------------------------------
# Rule tables (explicit business knowledge)
#
# In production these tables are replaced by:
#   - DV360 exchange classification (walled-garden list) for CLOSED_PLATFORMS
#   - IAS / DoubleVerify brand-safety categories for BRAND_SAFETY_RISK_VERTICALS
#   - publisher taxonomy / entity resolution (Comscore, Similarweb) for PUBLISHER_MAP
#   - publisher taxonomy vertical classification for VERTICAL_CLASSIFICATION
#   - site review / publisher metadata for LANGUAGE_CORRECTIONS
# None of that is available through a free public API, so v1 keeps the knowledge
# explicit and auditable. Adding a new publisher is a one-line change.
# ---------------------------------------------------------------------------

# Production equivalent: DV360 exchange classification / walled-garden list
CLOSED_PLATFORMS = {
    "facebook.com": "Walled garden (Meta); not open-exchange DV360 web display.",
    "whatsapp.com": "Non-monetizable web display; no third-party display ads.",
    "Netflix":      "Closed ad stack; ad-tier not open via DV360 in India.",
    "Roblox":       "Closed gaming ecosystem; not standard open display.",
}

# Production equivalent: IAS / DoubleVerify brand-safety categories
BRAND_SAFETY_RISK_VERTICALS = {"Jobs/Government"}

# Production equivalent: publisher taxonomy / entity resolution
PUBLISHER_MAP = {
    "JioHotstar":                "JioHotstar",
    "bhaskar.com":               "Dainik Bhaskar",
    "Dainik Bhaskar":            "Dainik Bhaskar",
    "Zee News":                  "Zee News",
    "ndtv.com":                  "NDTV",
    "ndtv.in":                   "NDTV",
    "NDTV":                      "NDTV",
    "Way2News":                  "Way2News",
    "Way2News - Short News App": "Way2News",
    "dailyhunt.in":              "Dailyhunt",
}

# Production equivalent: publisher taxonomy vertical classification
VERTICAL_CLASSIFICATION = {
    "JioHotstar":                "OTT",
    "bhaskar.com":               "News",
    "Dainik Bhaskar":            "News",
    "Zee News":                  "News",
    "ndtv.com":                  "News",
    "ndtv.in":                   "News",
    "NDTV":                      "News",
    "Way2News":                  "News",
    "Way2News - Short News App": "News",
    "dailyhunt.in":              "News",
    "facebook.com":              "Social",
    "whatsapp.com":              "Messaging",
    "Netflix":                   "OTT",
    "Roblox":                    "Gaming/UGC",
    "sarkariresult.com":         "Jobs/Government",
}

# Production equivalent: site review / publisher metadata
LANGUAGE_CORRECTIONS = {
    "bhaskar.com": "Hindi",
    "ndtv.in":     "Hindi",
    "Zee News":    "Hindi",
}

PLANNER_COLUMNS = [
    "Publisher", "Property", "Category", "Environment", "Format",
    "Language", "Est_Reach_M", "Est_Floor_CPM_INR", "Reach_Overlap",
    "Verification_Tag",
]
EXCLUDED_COLUMNS = [
    "row", "site_or_app", "platform", "reach_m", "floor_cpm_inr",
    "adstxt_status", "google_authorized", "exclusion_reason",
]
AUDIENCE_COLUMNS = ["Dimension", "Total_Pct", "Audit_Status"]


# ---------------------------------------------------------------------------
# Live ads.txt evidence
# ---------------------------------------------------------------------------

def fetch(url: str, timeout: int = 6):
    """Return (http_status, text). Never raises."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status = getattr(r, "status", 200)
            return status, r.read(200_000).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception:
        return 0, ""


def check_adstxt(domain: str):
    """Return (status, google_authorized).

    Status values:
      OK (ads.txt) / OK (app-ads.txt)   readable seller file present
      NOT_FOUND (404)                   both files definitively 404
      HTML_PAGE                         200 OK but returned an HTML page
      BLOCKED (cannot confirm)          403/5xx/timeout; not a definitive absence
      NO_DOMAIN                         app row with no domain
      NOT_CHECKED                       --no-live
    """
    if not domain or "." not in domain:
        return "NO_DOMAIN", False
    if not LIVE:
        return "NOT_CHECKED", False

    results = {}
    for name in ("ads.txt", "app-ads.txt"):
        status, text = fetch(f"https://{domain}/{name}")
        if status == 200:
            if "<html" not in text[:300].lower():
                return f"OK ({name})", ("google.com" in text.lower())
            results[name] = "html"
        elif status == 404:
            results[name] = "404"
        else:
            results[name] = "blocked"

    if results.get("ads.txt") == "404" and results.get("app-ads.txt") == "404":
        return "NOT_FOUND (404)", False
    if any(v == "html" for v in results.values()):
        return "HTML_PAGE", False
    return "BLOCKED (cannot confirm)", False


# ---------------------------------------------------------------------------
# Routing: planner vs excluded
# ---------------------------------------------------------------------------

def is_known_publisher(site: str, vertical: str) -> bool:
    return (
        site in PUBLISHER_MAP
        or site in VERTICAL_CLASSIFICATION
        or site in CLOSED_PLATFORMS
        or vertical in BRAND_SAFETY_RISK_VERTICALS
    )


def route_row(row, adstxt_status, google_ok):
    """Return (destination, reason, verification_tag)."""
    site = row["site_or_app"]
    vertical = VERTICAL_CLASSIFICATION.get(site, "Unknown")
    env = row["environment"]
    is_web = env in ("Web", "Web/mWeb")

    # Rule 1: closed platform class
    if site in CLOSED_PLATFORMS:
        return "excluded", CLOSED_PLATFORMS[site], ""

    # Rule 2: brand-safety / MFA vertical
    if vertical in BRAND_SAFETY_RISK_VERTICALS:
        return "excluded", (
            "Brand-safety / MFA risk vertical; not premium planner inventory."
        ), ""

    # Rule 3: web row with definitive ads.txt 404
    if is_web and adstxt_status == "NOT_FOUND (404)":
        return "excluded", (
            "No ads.txt / app-ads.txt found (HTTP 404) — supply path unverified; "
            "held from planner discovery until seller path is confirmed."
        ), ""

    # Rule 4: unknown publisher -> planner, visibly flagged for human review
    if not is_known_publisher(site, vertical):
        return "planner", "", "Verify Publisher"

    # Rule 5: known publisher -> planner, tag from evidence
    if site in LANGUAGE_CORRECTIONS:
        tag = "Language Corrected"
    elif site == "dailyhunt.in":
        tag = "Check Language"
    elif vertical == "OTT":
        tag = "Confirm PMP"
    elif env in ("App", "Mobile OTT", "App, OTT"):
        tag = "Pending App ID"
    elif google_ok:
        tag = "DV360 Verified"
    else:
        tag = "Verify Ads.txt / Seller"

    return "planner", "", tag


# ---------------------------------------------------------------------------
# Field cleaning
# ---------------------------------------------------------------------------

def clean_env(env: str) -> str:
    if env in ("App", "App, OTT", "Mobile OTT"):
        return "Mobile App"
    return env


def clean_lang(site: str, raw: str) -> str:
    if site in LANGUAGE_CORRECTIONS:
        return LANGUAGE_CORRECTIONS[site]
    return ", ".join(
        p.strip() for p in str(raw).replace("+", ",").split(",") if p.strip()
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    raw_path = Path("raw_inventory.csv")
    if not raw_path.exists():
        raise SystemExit("raw_inventory.csv not found in current folder")

    with raw_path.open(newline="", encoding="utf-8") as f:
        raw_rows = list(csv.DictReader(f))

    # Live ads.txt evidence for every domain-like site_or_app
    domains = sorted({r["site_or_app"] for r in raw_rows if "." in r["site_or_app"]})
    evidence = {d: check_adstxt(d) for d in domains}

    print("ADS.TXT EVIDENCE")
    for d in domains:
        status, google_ok = evidence[d]
        print(f"  {d:<20} {status:<24} google_authorized={google_ok}")

    planner_rows = []
    excluded_rows = []

    for r in raw_rows:
        site = r["site_or_app"]
        ad_status, google_ok = evidence.get(site, ("NO_DOMAIN", False))
        dest, reason, tag = route_row(r, ad_status, google_ok)

        if dest == "excluded":
            excluded_rows.append({
                "row": r["row"],
                "site_or_app": site,
                "platform": r["platform"],
                "reach_m": r["reach_m"],
                "floor_cpm_inr": r["floor_cpm_inr"],
                "adstxt_status": ad_status,
                "google_authorized": google_ok,
                "exclusion_reason": reason,
            })
            continue

        publisher = PUBLISHER_MAP.get(site, site)
        planner_rows.append({
            "_row": r["row"],
            "Publisher": publisher,
            "Property": site,
            "Category": VERTICAL_CLASSIFICATION.get(site, "Unknown"),
            "Environment": clean_env(r["environment"]),
            "Format": r["media_type"],
            "Language": clean_lang(site, r["language"]),
            "Est_Reach_M": r["reach_m"],
            "Est_Floor_CPM_INR": r["floor_cpm_inr"],
            "Reach_Overlap": "",
            "Verification_Tag": tag,
        })

    # Dynamic reach overlap inside the planner view
    pub_counts = Counter(x["Publisher"] for x in planner_rows)
    for x in planner_rows:
        x["Reach_Overlap"] = "Yes" if pub_counts[x["Publisher"]] > 1 else "No"

    planner_rows.sort(key=lambda x: (x["Category"], x["Publisher"], x["Environment"]))

    with open("cleaned_inventory.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=PLANNER_COLUMNS)
        w.writeheader()
        for row in planner_rows:
            w.writerow({k: row[k] for k in PLANNER_COLUMNS})

    with open("excluded_inventory.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=EXCLUDED_COLUMNS)
        w.writeheader()
        w.writerows(excluded_rows)

    # Audience checks (tv9hindi.com, 18M reach, from the brief)
    tv9_present = any("tv9hindi" in r["site_or_app"].lower() for r in raw_rows)
    audience_rows = [
        {"Dimension": "Gender", "Total_Pct": "100", "Audit_Status": "PASS"},
        {"Dimension": "Age", "Total_Pct": "100", "Audit_Status": "PASS"},
        {"Dimension": "Household Income", "Total_Pct": "101",
         "Audit_Status": "FAIL (Sums to 101%)"},
        {"Dimension": "Geo (Uttar Pradesh)", "Total_Pct": "",
         "Audit_Status": "MISSING (Not in publisher data)"},
        {"Dimension": "Crosstab (Women 25-34)", "Total_Pct": "",
         "Audit_Status": "MISSING (Do not multiply marginals)"},
        {"Dimension": "Inventory Join (tv9hindi.com)", "Total_Pct": "",
         "Audit_Status": "OK" if tv9_present
         else "ORPHAN_RECORD (Not in 16-row inventory export)"},
        {"Dimension": "Source / Date / Sample / Confidence", "Total_Pct": "",
         "Audit_Status": "MISSING (Not provided)"},
        {"Dimension": "Gender Buckets", "Total_Pct": "",
         "Audit_Status": "BINARY_ONLY (No Unknown/Other)"},
    ]
    with open("audience_checks.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=AUDIENCE_COLUMNS)
        w.writeheader()
        w.writerows(audience_rows)

    # Dynamic floor pattern check (no hardcoded value)
    floor_counts = Counter()
    for r in raw_rows:
        try:
            floor_counts[float(r["floor_cpm_inr"])] += 1
        except (TypeError, ValueError):
            pass
    repeated = [(v, c) for v, c in floor_counts.items() if c >= 3]
    print("\nFLOOR PATTERN CHECK")
    if not repeated:
        print("  No repeated floor value found in 3+ rows.")
    else:
        for v, c in sorted(repeated, key=lambda x: -x[1]):
            print(f"  floor {v:g}: {c} rows share this value -> "
                  f"confirm whether rate-card tier or placeholder (not an error)")

    # Planner shortlist preview
    print("\nPLANNER SHORTLIST: Hindi news, mobile, floor < 100")
    for row in planner_rows:
        if row["Category"] != "News":
            continue
        if "hindi" not in row["Language"].lower():
            continue
        if row["Environment"] not in ("Mobile App", "Web/mWeb"):
            continue
        try:
            floor = float(row["Est_Floor_CPM_INR"])
        except ValueError:
            continue
        if floor >= 100:
            continue
        print(f"  row {row['_row']:>2} | {row['Publisher']:<14} | "
              f"{row['Property']:<28} | {row['Environment']:<10} | "
              f"floor {row['Est_Floor_CPM_INR']:<4} | {row['Verification_Tag']}")
    print("  UP reach: UNVERIFIED | Women 25-34: UNVERIFIED "
          "(publisher data has national marginals only)")

    print(f"\nWrote cleaned_inventory.csv ({len(planner_rows)} planner rows)")
    print(f"Wrote excluded_inventory.csv ({len(excluded_rows)} quarantined rows)")
    print(f"Wrote audience_checks.csv ({len(audience_rows)} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
