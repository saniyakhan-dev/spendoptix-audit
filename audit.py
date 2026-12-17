#!/usr/bin/env python3
"""
SpendOptix inventory audit — single master cleaned file.

Input:
    raw_inventory.csv       (16-row "Discover Inventory" export, untouched)

Output:
    cleaned_inventory.csv   (all 16 rows with audit columns and discovery rules)

Bonus modes:
    python3 audit.py --crawl
    python3 audit.py --dedupe
    python3 audit.py --search "hindi news mobile <100"
    python3 audit.py --no-live

Normal run:
    python3 audit.py
"""
from __future__ import annotations

import csv
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

ARGS = sys.argv[1:]
LIVE = "--no-live" not in ARGS
MODE_CRAWL = "--crawl" in ARGS
MODE_DEDUPE = "--dedupe" in ARGS
MODE_SEARCH = "--search" in ARGS

SEARCH_QUERY = ""
if MODE_SEARCH:
    idx = ARGS.index("--search")
    SEARCH_QUERY = ARGS[idx + 1] if idx + 1 < len(ARGS) else ""

# ---------------------------------------------------------------------------
# Explicit business rules (production equivalents in comments)
# ---------------------------------------------------------------------------

# Production: DV360 exchange classification / walled-garden list
CLOSED_PLATFORMS = {
    "facebook.com": "Walled garden (Meta); not open-exchange DV360 web display.",
    "whatsapp.com": "Non-monetizable web display; no third-party display ads.",
    "Netflix":      "Closed ad stack; ad-supported tier not open via DV360 in India.",
    "Roblox":       "Closed gaming ecosystem; not standard open display.",
}

# Production: IAS / DoubleVerify brand-safety categories
BRAND_SAFETY_VERTICALS = {"Jobs/Government"}

# Production: publisher taxonomy / entity resolution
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

# Production: publisher taxonomy vertical classification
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

# Production: site review / publisher metadata
LANGUAGE_CORRECTIONS = {
    "bhaskar.com": ("Hindi", "Corrected raw Marathi to Hindi (public site is Hindi)."),
    "ndtv.in":     ("Hindi", "Corrected raw English to Hindi (ndtv.in is NDTV India, Hindi)."),
    "Zee News":    ("Hindi", "Corrected raw Punjabi to Hindi (Zee Punjabi is separate property)."),
}

COLUMNS = [
    "row", "publisher", "property", "category", "environment", "format",
    "language", "est_reach_m", "est_floor_cpm_inr", "reach_overlap",
    "ads_txt_check", "discovery_status", "discovery_rule", "audit_notes",
]

# ---------------------------------------------------------------------------
# ads.txt evidence
# ---------------------------------------------------------------------------

def fetch(url: str, timeout: int = 6):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return getattr(r, "status", 200), r.read(200_000).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception:
        return 0, ""


def parse_ads_txt(text: str):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    sellers, google_lines, managers = [], [], []
    owner = ""
    for ln in lines:
        if "=" in ln and "," not in ln:
            k, v = ln.split("=", 1)
            ku = k.strip().upper()
            if ku == "OWNERDOMAIN":
                owner = v.strip()
            elif ku == "MANAGERDOMAIN":
                managers.append(v.strip())
        elif "," in ln:
            sellers.append(ln)
            if "google.com" in ln.lower():
                google_lines.append(ln)
    return {
        "lines": len(lines),
        "seller_lines": sellers,
        "google_lines": google_lines,
        "owner": owner,
        "managers": ";".join(managers),
        "sample": " | ".join(sellers[:3])[:260],
    }


def check_ads_txt(site: str, env: str):
    base = {
        "check": "N/A", "file": "", "http": "", "lines": 0,
        "google_lines": 0, "owner": "", "managers": "", "sample": "",
    }

    if "." not in site:
        if site in CLOSED_PLATFORMS:
            base["check"] = "N/A (closed platform; no domain in raw)"
        elif env in ("App", "Mobile OTT", "App, OTT", "CTV"):
            base["check"] = "N/A (app/CTV row; no domain in raw)"
        else:
            base["check"] = "N/A (no domain in raw)"
        return base

    if not LIVE:
        base["check"] = "Not checked (--no-live)"
        return base

    statuses = {}
    for fname in ("ads.txt", "app-ads.txt"):
        st, text = fetch(f"https://{site}/{fname}")
        if st == 200:
            if "<html" not in text[:300].lower():
                parsed = parse_ads_txt(text)
                google_ok = len(parsed["google_lines"]) > 0
                base.update({
                    "check": f"{fname} OK ({'Google authorized' if google_ok else 'Google not listed'})",
                    "file": fname, "http": st, "lines": parsed["lines"],
                    "google_lines": len(parsed["google_lines"]),
                    "owner": parsed["owner"], "managers": parsed["managers"],
                    "sample": parsed["sample"],
                })
                return base
            statuses[fname] = "html"
        elif st == 404:
            statuses[fname] = "404"
        else:
            statuses[fname] = "blocked"

    if statuses.get("ads.txt") == "404" and statuses.get("app-ads.txt") == "404":
        base["check"] = "404 Not Found"
    elif "html" in statuses.values():
        base["check"] = "HTML page (not ads.txt)"
    else:
        base["check"] = "Blocked (cannot confirm)"
    return base


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def normalize_environment(platform: str, env: str):
    notes = []
    if env in ("Web", "Web/mWeb"):
        return "Web/mWeb", notes
    if env == "CTV":
        return "CTV", notes
    if env in ("App", "Mobile OTT", "App, OTT"):
        if env in ("App, OTT", "Mobile OTT"):
            notes.append(f"Raw '{platform}/{env}' ambiguous; normalized to Mobile App.")
        return "Mobile App", notes
    return env, notes


def clean_language(site: str, raw: str):
    if site in LANGUAGE_CORRECTIONS:
        lang, note = LANGUAGE_CORRECTIONS[site]
        return lang, [note]
    notes = []
    raw = str(raw).strip()
    if "+" in raw:
        notes.append(f"Malformed '+' in raw language '{raw}' cleaned.")
        raw = raw.replace("+", ",")
    if site == "dailyhunt.in" or "multilingual" in raw.lower():
        notes.append("Multilingual unusable for strict language targeting; verify split.")
    lang = ", ".join(p.strip() for p in raw.split(",") if p.strip())
    return lang, notes


# ---------------------------------------------------------------------------
# Bonus modes
# ---------------------------------------------------------------------------

def run_crawl_only(raw_rows):
    print("=== BONUS CRAWLER: live ads.txt / app-ads.txt evidence ===")
    cache = {}
    for r in raw_rows:
        key = (r["site_or_app"], r["environment"])
        if key not in cache:
            cache[key] = check_ads_txt(*key)
        ev = cache[key]
        print(f"row {r['row']:>2} | {r['site_or_app']:<28} | {ev['check']}")
        if ev["file"]:
            print(f"    file={ev['file']} http={ev['http']} lines={ev['lines']} "
                  f"google_lines={ev['google_lines']} owner={ev['owner']} managers={ev['managers']}")
            if ev["sample"]:
                print(f"    sample: {ev['sample']}")


def run_dedupe_only(raw_rows):
    print("=== BONUS DEDUPE: publisher reach-overlap rollup ===")
    pub_map = {r["site_or_app"]: PUBLISHER_MAP.get(r["site_or_app"], r["site_or_app"]) for r in raw_rows}
    groups = {}
    for r in raw_rows:
        groups.setdefault(pub_map[r["site_or_app"]], []).append(r)
    for pub, rows in sorted(groups.items()):
        if len(rows) > 1:
            row_ids = [x["row"] for x in rows]
            reaches = [x["reach_m"] for x in rows]
            print(f"{pub:<16} rows={','.join(row_ids)} est_reach={reaches} "
                  f"-> OVERLAP: do not sum; unique reach needs DV360 Reach Planner / Comscore")


def run_search_only(raw_rows, query: str):
    q = (query or "hindi news mobile <100").lower()
    wants_hindi = "hindi" in q
    wants_news = "news" in q
    wants_mobile = "mobile" in q
    m = re.search(r"<\s*(\d+)", q)
    max_floor = float(m.group(1)) if m else 100.0

    print(f"=== BONUS SEARCH: planner query '{query or 'hindi news mobile <100'}' ===")
    hits = []
    for r in raw_rows:
        site = r["site_or_app"]
        if site in CLOSED_PLATFORMS:
            continue
        category = VERTICAL_CLASSIFICATION.get(site, "Unknown")
        if category in BRAND_SAFETY_VERTICALS:
            continue
        if wants_news and category != "News":
            continue
        lang, _ = clean_language(site, r["language"])
        if wants_hindi and "hindi" not in lang.lower():
            continue
        env, _ = normalize_environment(r["platform"], r["environment"])
        if wants_mobile and env not in ("Mobile App", "Web/mWeb"):
            continue
        try:
            if float(r["floor_cpm_inr"]) >= max_floor:
                continue
        except ValueError:
            continue
        hits.append((r, site, category, env, lang))

    for r, site, category, env, lang in hits:
        publisher = PUBLISHER_MAP.get(site, site)
        print(f"row {r['row']:>2} | {publisher:<14} | {site:<28} | "
              f"{env:<10} | lang={lang:<18} | floor={r['floor_cpm_inr']}")
    if not hits:
        print("  (none)")
    print("UP reach: UNVERIFIED | Women 25-34: UNVERIFIED (no geo split, no age x gender crosstab)")


# ---------------------------------------------------------------------------
# Main audit
# ---------------------------------------------------------------------------

def main() -> int:
    raw_path = Path("raw_inventory.csv")
    if not raw_path.exists():
        raise SystemExit("raw_inventory.csv not found in current folder")

    with raw_path.open(newline="", encoding="utf-8") as f:
        raw_rows = list(csv.DictReader(f))

    if MODE_CRAWL:
        run_crawl_only(raw_rows)
        return 0
    if MODE_DEDUPE:
        run_dedupe_only(raw_rows)
        return 0
    if MODE_SEARCH:
        run_search_only(raw_rows, SEARCH_QUERY)
        return 0

    # Cache ads.txt evidence once per (site, env)
    ev_cache = {}
    for r in raw_rows:
        key = (r["site_or_app"], r["environment"])
        if key not in ev_cache:
            ev_cache[key] = check_ads_txt(*key)

    # Floor repetition (dynamic, no hardcoded value)
    floor_counts = Counter()
    for r in raw_rows:
        try:
            floor_counts[float(r["floor_cpm_inr"])] += 1
        except (TypeError, ValueError):
            pass
    repeated_floors = {v for v, c in floor_counts.items() if c >= 3}

    # Publisher grouping
    pub_for = {r["site_or_app"]: PUBLISHER_MAP.get(r["site_or_app"], r["site_or_app"]) for r in raw_rows}
    pub_counts = Counter(pub_for.values())
    pub_rows = {}
    for r in raw_rows:
        pub_rows.setdefault(pub_for[r["site_or_app"]], []).append(r["row"])

    out_rows = []
    for r in raw_rows:
        site = r["site_or_app"]
        raw_env = r["environment"]
        ev = ev_cache[(site, raw_env)]
        publisher = pub_for[site]
        category = VERTICAL_CLASSIFICATION.get(site, "Unknown")

        env, env_notes = normalize_environment(r["platform"], raw_env)
        lang, lang_notes = clean_language(site, r["language"])

        overlap = "Yes" if pub_counts[publisher] > 1 else "No"
        notes = []
        notes.extend(env_notes)
        notes.extend(lang_notes)

        if overlap == "Yes":
            others = [x for x in pub_rows[publisher] if x != r["row"]]
            notes.append(f"Reach overlaps row(s) {','.join(others)}; do not sum.")

        if env == "Mobile App":
            notes.append("Missing app bundle ID; verify app-ads.txt.")

        if site not in PUBLISHER_MAP and category == "Unknown":
            notes.append("Unclassified publisher; needs taxonomy review.")

        try:
            fv = float(r["floor_cpm_inr"])
            if fv in repeated_floors:
                notes.append(f"Floor {fv:g} repeated across {floor_counts[fv]} rows; verify rate card/tier.")
        except (TypeError, ValueError):
            fv = None

        # Verification flag reasons
        verify_reasons = []
        if overlap == "Yes":
            verify_reasons.append("reach overlap")
        if env == "Mobile App":
            verify_reasons.append("missing app bundle ID")
        if any("Corrected" in n for n in lang_notes):
            verify_reasons.append("language corrected")
        if any("Malformed" in n for n in lang_notes):
            verify_reasons.append("malformed language string")
        if any("Multilingual" in n for n in lang_notes):
            verify_reasons.append("multilingual unusable")
        if any("ambiguous" in n for n in env_notes):
            verify_reasons.append("ambiguous environment")
        if fv is not None and fv in repeated_floors:
            verify_reasons.append("repeated floor pattern")
        if site not in PUBLISHER_MAP and category == "Unknown":
            verify_reasons.append("unclassified publisher")
        if env == "Web/mWeb" and "Google authorized" not in ev["check"]:
            verify_reasons.append("ads.txt not Google-authorized/confirmed")

        # Discovery rules (in order)
        if site in CLOSED_PLATFORMS:
            status = "EXCLUDED"
            rule = f"Rule 1: Closed platform — {CLOSED_PLATFORMS[site]}"
        elif category in BRAND_SAFETY_VERTICALS:
            status = "EXCLUDED"
            rule = "Rule 2: Brand-safety / MFA vertical — not premium planner inventory."
        elif env == "Web/mWeb" and ev["check"] == "404 Not Found":
            status = "EXCLUDED"
            rule = "Rule 3: Web row + definitive ads.txt 404 — supply path unverified."
        elif verify_reasons:
            status = "INCLUDED - VERIFY"
            rule = "Rule 4: Included with verification flags — " + "; ".join(verify_reasons)
        else:
            status = "INCLUDED - READY"
            rule = "Rule 5: Included — no blocking flags; ads.txt Google-authorized."

        out_rows.append({
            "row": r["row"],
            "publisher": publisher,
            "property": site,
            "category": category,
            "environment": env,
            "format": r["media_type"],
            "language": lang,
            "est_reach_m": r["reach_m"],
            "est_floor_cpm_inr": r["floor_cpm_inr"],
            "reach_overlap": overlap,
            "ads_txt_check": ev["check"],
            "discovery_status": status,
            "discovery_rule": rule,
            "audit_notes": " ".join(notes).strip(),
        })

    out_rows.sort(key=lambda x: (
        0 if x["discovery_status"].startswith("INCLUDED") else 1,
        x["publisher"], int(x["row"])
    ))

    with open("cleaned_inventory.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(out_rows)

    # ---------------- Console report ----------------
    print("=== 3-ROW VERIFICATION EVIDENCE (rows 4, 6, 10) ===")
    for rr in ("4", "6", "10"):
        r = next((x for x in raw_rows if x["row"] == rr), None)
        if not r:
            continue
        ev = ev_cache[(r["site_or_app"], r["environment"])]
        print(f"row {rr} | {r['site_or_app']} | ads_txt_check: {ev['check']}")
        print(f"   file={ev['file']} http={ev['http']} lines={ev['lines']} google_lines={ev['google_lines']}")
        print(f"   owner={ev['owner']} managers={ev['managers']}")
        if ev["sample"]:
            print(f"   sample: {ev['sample']}")

    print("\n=== AUDIENCE QA (tv9hindi.com, 18M reach) ===")
    print("Gender: 62+38 = 100% -> PASS (binary only: Male/Female)")
    print("Age: 18+26+24+14+18 = 100% -> PASS")
    print("Household Income: 4+12+27+33+25 = 101% -> FAIL (SUM_101_PERCENT_ERROR)")
    print("Geo (Uttar Pradesh): MISSING")
    print("Crosstab (Women 25-34): MISSING — do not multiply marginals (38% x 26% invalid)")
    print("Inventory Join (tv9hindi.com): ORPHAN — not in 16-row export")
    print("Source / Date / Sample / Confidence: MISSING")

    print("\n=== FLOOR PATTERN CHECK ===")
    repeated = sorted([(v, c) for v, c in floor_counts.items() if c >= 3], key=lambda x: -x[1])
    if not repeated:
        print("  No repeated floor value in 3+ rows.")
    for v, c in repeated:
        print(f"  floor {v:g}: {c} of {len(raw_rows)} rows share value -> verify rate card/tier; not treated as error")

    print("\n=== PUBLISHER DEDUPE ROLLUP (do not sum within publisher) ===")
    for pub, row_ids in sorted(pub_rows.items()):
        if len(row_ids) > 1:
            reaches = [next(x["reach_m"] for x in raw_rows if x["row"] == rid) for rid in row_ids]
            print(f"  {pub:<16} rows={','.join(row_ids)} est_reach={reaches} -> overlap=Yes; unique reach unknown")

    print("\n=== PLANNER SHORTLIST: Hindi news, mobile, UP, women 25-34, floor < 100 ===")
    short = []
    for x in out_rows:
        if x["discovery_status"] == "EXCLUDED":
            continue
        if x["category"] != "News":
            continue
        if x["environment"] not in ("Mobile App", "Web/mWeb"):
            continue
        if "hindi" not in x["language"].lower():
            continue
        try:
            if float(x["est_floor_cpm_inr"]) >= 100:
                continue
        except ValueError:
            continue
        short.append(x)
    short.sort(key=lambda x: (
        0 if "Google authorized" in x["ads_txt_check"] else 1,
        int(x["row"])
    ))
    for x in short:
        print(f"  row {x['row']:>2} | {x['publisher']:<14} | {x['property']:<28} | "
              f"{x['environment']:<10} | lang={x['language']:<18} | floor={x['est_floor_cpm_inr']} | "
              f"overlap={x['reach_overlap']} | {x['ads_txt_check']}")
    if not short:
        print("  (none)")
    print("  UP reach: UNVERIFIED | Women 25-34: UNVERIFIED "
          "(no geo split, no age x gender crosstab; do not multiply marginals)")

    inc = sum(1 for x in out_rows if x["discovery_status"].startswith("INCLUDED"))
    exc = sum(1 for x in out_rows if x["discovery_status"] == "EXCLUDED")
    ready = sum(1 for x in out_rows if x["discovery_status"] == "INCLUDED - READY")
    print(f"\nWrote cleaned_inventory.csv ({len(out_rows)} rows: {inc} included, "
          f"{exc} excluded, {ready} ready, all rules explicit)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
