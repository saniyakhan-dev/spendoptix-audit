#!/usr/bin/env python3
"""
SpendOptix inventory audit — minimal single script.

Reads:  raw_inventory.csv
Writes: cleaned_inventory.csv
Also prints planner shortlist and audience QA checks.

Rules:
- Preserve raw values; add flags instead of overwriting uncertain data.
- Every numeric field is EXPORT_ONLY_UNVERIFIED.
- Repeated floors are treated as context-aware patterns, not errors.
- Walled-garden / non-monetizable inventory is blocked from default planner discovery.
"""
import csv
from collections import Counter
from pathlib import Path

# ---------- reference mappings ----------
PLATFORM_NORM = {
    "Mobile OTT": "Mobile",
    "App": "App",
    "Web": "Web/mWeb",
    "CTV": "CTV",
}

LANG_CODES = {
    "Hindi": "hi", "English": "en", "Marathi": "mr",
    "Punjabi": "pa", "Telugu": "te", "Tamil": "ta",
}

# site_or_app -> (canonical_publisher, duplicate_group, vertical, supply_flag, supply_note)
PUBLISHERS = {
    "JioHotstar": ("JioHotstar", "JH", "OTT", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "facebook.com": ("Meta (Facebook)", "META_FB", "Social", "WALLED_GARDEN_OR_OWN_PLATFORM", "Meta inventory is sold via Meta's own ads system; not open DV360 web display."),
    "whatsapp.com": ("Meta (WhatsApp)", "META_WA", "Messaging", "NON_MONETIZABLE_ENVIRONMENT", "WhatsApp web does not sell third-party display ads."),
    "Netflix": ("Netflix", "NFLX", "OTT", "WALLED_GARDEN_OR_OWN_PLATFORM", "Netflix ad tier uses its own/partner platform."),
    "bhaskar.com": ("Dainik Bhaskar", "DB", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "Dainik Bhaskar": ("Dainik Bhaskar", "DB", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "Zee News": ("Zee News", "ZEE", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "ndtv.com": ("NDTV", "NDTV", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "ndtv.in": ("NDTV", "NDTV", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "NDTV": ("NDTV", "NDTV", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "Way2News": ("Way2News", "W2N", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "Way2News - Short News App": ("Way2News", "W2N", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "dailyhunt.in": ("Dailyhunt", "DH", "News", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json before activation."),
    "Roblox": ("Roblox", "ROBLOX", "Gaming/UGC", "WALLED_GARDEN_OR_OWN_PLATFORM", "Gaming/UGC usually sold via rewarded or immersive formats."),
    "sarkariresult.com": ("Sarkari Result", "SR", "Jobs/Government", "MFA_OR_BRAND_SAFETY_REVIEW", "Jobs aggregator; brand-safety review recommended."),
}

LANGUAGE_SUSPECTS = {
    "facebook.com": "English-only label is incomplete for India; needs confirmation.",
    "bhaskar.com": "bhaskar.com public site is Hindi, not Marathi.",
    "Zee News": "Zee News is Hindi; Punjabi is Zee Punjabi (different property).",
    "ndtv.in": "ndtv.in (NDTV India) is Hindi, not English.",
    "dailyhunt.in": "Multilingual is not a usable targeting code.",
}

BLOCKED = "BLOCKED_FROM_DEFAULT_DISCOVERY"
NEEDS = "NEEDS_VERIFICATION"
CANDIDATE = "VERIFIED_CANDIDATE"

WALLED_GROUPS = {"META_FB", "META_WA", "NFLX", "ROBLOX"}

# ---------- helpers ----------
def parse_languages(raw_label: str):
    raw = str(raw_label).strip()
    malformed = "+" in raw
    parts = [p.strip() for p in raw.replace("+", ",").split(",") if p.strip()]
    if any(p.lower() == "multilingual" for p in parts):
        return ["multiple_unverified"], True, False
    codes = []
    for p in parts:
        if p in LANG_CODES:
            codes.append(LANG_CODES[p])
        else:
            malformed = True
    return codes, malformed, len(codes) > 1

def is_mobile_capable(platform_norm: str) -> bool:
    return platform_norm in {"App", "Mobile", "Web/mWeb"}

# ---------- main audit ----------
def audit(raw_rows):
    floor_counts = Counter()
    dup_counts = Counter()
    parsed = []

    for r in raw_rows:
        name = r["site_or_app"]
        pub = PUBLISHERS.get(name, (name, name, "Unknown", "SUPPLY_PATH_UNVERIFIED", "Verify ads.txt/sellers.json/app-ads.txt before activation."))
        canonical, dup_group, vertical, supply_flag, supply_note = pub

        try:
            floor_val = float(r["floor_cpm_inr"])
        except ValueError:
            floor_val = None

        try:
            reach_val = float(r["reach_m"])
        except ValueError:
            reach_val = None

        if floor_val is not None:
            floor_counts[floor_val] += 1
        dup_counts[dup_group] += 1

        parsed.append({
            **r,
            "canonical_publisher": canonical,
            "duplicate_group": dup_group,
            "vertical": vertical,
            "supply_trust_flag": supply_flag,
            "supply_trust_note": supply_note,
            "floor_num": floor_val,
            "reach_num": reach_val,
            "platform_norm": PLATFORM_NORM.get(r["platform"], r["platform"]),
        })

    out = []
    for r in parsed:
        name = r["site_or_app"]
        platform_norm = r["platform_norm"]
        vertical = r["vertical"]
        dup_group = r["duplicate_group"]

        # language
        iso, malformed, multi = parse_languages(r["language"])
        lang_flags = []
        if malformed:
            lang_flags.append("LANGUAGE_FORMAT_NON_STANDARD")
        if multi:
            lang_flags.append("MULTIPLE_LANGUAGES_CLAIMED")
        note = LANGUAGE_SUSPECTS.get(name, "")
        if note:
            lang_flags.append("LANGUAGE_LABEL_NEEDS_CONFIRMATION")

        # taxonomy
        tax_flags = []
        if r["platform"] == "Mobile OTT" or "," in str(r["environment"]):
            tax_flags.append("ENVIRONMENT_TAXONOMY_AMBIGUITY")
        if r["platform"] in ("App", "Mobile OTT"):
            tax_flags.append("MISSING_BUNDLE_ID")
        if platform_norm == "Web/mWeb":
            tax_flags.append("PLATFORM_WEB_MWEB_AMBIGUITY")

        # floor
        fv = r["floor_num"]
        if fv is None:
            floor_flags = ["MISSING_FLOOR"]
            floor_sev = "HIGH"
        else:
            same_cat = sum(
                1 for x in parsed
                if x["floor_num"] == fv and x["vertical"] == vertical and x["platform_norm"] == platform_norm
            )
            distinct_verticals = len({x["vertical"] for x in parsed if x["floor_num"] == fv})
            floor_flags = []
            if same_cat >= 2:
                floor_flags.append("REPEATED_WITHIN_CATEGORY")
            if floor_counts[fv] >= 3 and distinct_verticals >= 3:
                floor_flags.append("REPEATED_ACROSS_UNRELATED_VERTICALS")
            if not floor_flags:
                floor_flags.append("NO_REPEAT_PATTERN_DETECTED")
            if "REPEATED_ACROSS_UNRELATED_VERTICALS" in floor_flags:
                floor_sev = "MEDIUM"
            elif "REPEATED_WITHIN_CATEGORY" in floor_flags:
                floor_sev = "LOW"
            else:
                floor_sev = "INFO"

        # reach
        rv = r["reach_num"]
        if rv is None:
            reach_flags = ["MISSING_REACH"]
            reach_sev = "HIGH"
        else:
            reach_flags = []
            if dup_group and dup_counts[dup_group] > 1:
                reach_flags.append("REACH_OVERLAP_SAME_PUBLISHER_GROUP")
            if dup_group in WALLED_GROUPS:
                reach_flags.append("BRAND_LEVEL_REACH_LIKELY")
            if "." in str(r["reach_m"]):
                reach_flags.append("DECIMAL_PRECISION_PRESENT")
            if not reach_flags:
                reach_flags.append("NO_REACH_ANOMALY_DETECTED")
            if "REACH_OVERLAP_SAME_PUBLISHER_GROUP" in reach_flags:
                reach_sev = "HIGH"
            elif "BRAND_LEVEL_REACH_LIKELY" in reach_flags:
                reach_sev = "MEDIUM"
            else:
                reach_sev = "INFO"

        # planner status
        supply_flag = r["supply_trust_flag"]
        if supply_flag in {
            "NON_MONETIZABLE_ENVIRONMENT",
            "WALLED_GARDEN_OR_OWN_PLATFORM",
            "MFA_OR_BRAND_SAFETY_REVIEW",
        }:
            status = BLOCKED
            label = "Not standard curated inventory — confirm supply path before activation."
        elif (
            floor_sev == "MEDIUM"
            or reach_sev == "HIGH"
            or "LANGUAGE_LABEL_NEEDS_CONFIRMATION" in lang_flags
            or "LANGUAGE_FORMAT_NON_STANDARD" in lang_flags
            or "ENVIRONMENT_TAXONOMY_AMBIGUITY" in tax_flags
        ):
            status = NEEDS
            label = "Available for review — confirm flagged items before activation."
        else:
            status = CANDIDATE
            label = "Available — still verify rate card and ads.txt."

        out.append({
            "inventory_id": f"INV_{r['row']}",
            "row": r["row"],
            "raw_site_or_app": name,
            "raw_platform": r["platform"],
            "raw_environment": r["environment"],
            "raw_media_type": r["media_type"],
            "raw_reach_m": r["reach_m"],
            "raw_floor_cpm_inr": r["floor_cpm_inr"],
            "raw_language": r["language"],

            "canonical_publisher": r["canonical_publisher"],
            "duplicate_group": dup_group,
            "vertical": vertical,
            "platform_norm": platform_norm,
            "environment_norm": str(r["environment"]).replace("App, OTT", "App/OTT (ambiguous)"),
            "media_type_norm": r["media_type"],
            "domain_or_bundle_id": "MISSING_BUNDLE_ID" if r["platform"] in ("App", "Mobile OTT") else name,

            "reach_m": r["reach_m"],
            "reach_verification_status": "EXPORT_ONLY_UNVERIFIED",
            "reach_qa_flags": "|".join(reach_flags),
            "reach_severity": reach_sev,

            "floor_cpm_inr": r["floor_cpm_inr"],
            "floor_verification_status": "EXPORT_ONLY_UNVERIFIED",
            "floor_qa_flags": "|".join(floor_flags),
            "floor_severity": floor_sev,

            "primary_language_iso": iso[0] if iso else "unknown",
            "languages_iso": ";".join(iso) if iso else "unknown",
            "language_verification_status": "EXPORT_ONLY_UNVERIFIED",
            "language_qa_flags": "|".join(lang_flags) if lang_flags else "NO_LANGUAGE_ANOMALY_DETECTED",
            "language_note": note,

            "supply_trust_flag": supply_flag,
            "supply_trust_note": r["supply_trust_note"],
            "taxonomy_qa_flags": "|".join(tax_flags) if tax_flags else "NONE",

            "planner_ready_status": status,
            "planner_facing_label": label,
        })

    return out

def audience_checks(raw_rows):
    print("\nAUDIENCE QA (tv9hindi.com, 18M reach)")
    print("  Gender: 62 + 38 =", 62 + 38, "%")
    print("  Age: 18+26+24+14+18 =", 18 + 26 + 24 + 14 + 18, "%")
    print("  Household income: 4+12+27+33+25 =", 4 + 12 + 27 + 33 + 25, "%  -> SUM_101_PERCENT_ERROR")
    present = any("tv9hindi" in r["site_or_app"].lower() for r in raw_rows)
    print("  Join key tv9hindi.com present in inventory:", present,
          "-> ORPHAN_RECORD" if not present else "-> OK")
    print("  Missing: state/UP split (MISSING_GEO_SPLIT), age x gender crosstab (MISSING_CROSSTAB), source/date/sample/confidence (MISSING_METADATA)")
    print("  Gender buckets only Male/Female -> NO_OTHER_GENDER_OPTION")

def planner_shortlist(cleaned):
    is_news = lambda r: r["vertical"].strip().lower() == "news"
    is_hindi = lambda r: "hi" in r["languages_iso"].split(";") or "hindi" in r["language_note"].lower()
    is_mobile = lambda r: is_mobile_capable(r["platform_norm"])
    is_cheap = lambda r: float(r["floor_cpm_inr"]) < 100 if r["floor_cpm_inr"] else False

    short = [
        r for r in cleaned
        if is_news(r) and is_hindi(r) and is_mobile(r) and is_cheap(r)
        and r["planner_ready_status"] != BLOCKED
    ]
    short.sort(key=lambda r: (
        0 if r["planner_ready_status"] == CANDIDATE else 1,
        float(r["floor_cpm_inr"]) if r["floor_cpm_inr"] else 9999
    ))
    print("\nPLANNER QUERY: Hindi news, mobile, UP, women 25-34, floor < 100")
    for r in short:
        print(f"  row {r['row']:>2} | {r['canonical_publisher']:<16} | {r['platform_norm']:<8} | floor ₹{r['floor_cpm_inr']:<4} | {r['planner_ready_status']}")
    if not short:
        print("  (none)")
    print("  UP reach: UNVERIFIED | Women 25-34 crosstab: UNVERIFIED")

def main():
    raw_path = Path("raw_inventory.csv")
    out_path = Path("cleaned_inventory.csv")
    if not raw_path.exists():
        raise SystemExit("raw_inventory.csv not found in current folder")
    with raw_path.open(newline="", encoding="utf-8") as f:
        raw_rows = list(csv.DictReader(f))

    cleaned = audit(raw_rows)
    fieldnames = list(cleaned[0].keys())
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(cleaned)

    print(f"Wrote {out_path} ({len(cleaned)} rows from {len(raw_rows)} raw rows)")
    audience_checks(raw_rows)
    planner_shortlist(cleaned)

    counts = Counter(r["planner_ready_status"] for r in cleaned)
    print("\nStatus:", f"{BLOCKED}={counts.get(BLOCKED,0)}", f"{NEEDS}={counts.get(NEEDS,0)}", f"{CANDIDATE}={counts.get(CANDIDATE,0)}")

if __name__ == "__main__":
    main()
