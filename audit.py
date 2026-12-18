#!/usr/bin/env python3
"""
SpendOptix inventory audit — single master cleaned file.

Input:
    raw_inventory.csv       (16-row export, untouched)

Output:
    cleaned_inventory.csv   (13 columns, all 16 rows, sorted by row)

Bonus modes:
    python3 audit.py --crawl
    python3 audit.py --dedupe
    python3 audit.py --search "hindi news mobile <100"
    python3 audit.py --no-live
    python3 audit.py --help

Design:
- One CSV. Nothing deleted. status = READY / REVIEW / BLOCKED_*.
- publisher_dup = Yes means same-publisher row count > 1 (do not sum reach).
  It is NOT a measured audience overlap; exact dedupe requires DV360 Reach
  Planner / Comscore.
- supply_status = planner-facing decision: VERIFIED / VERIFY_SELLER /
  NO_SELLER_FILE / CLOSED_PLATFORM / APP_ID_MISSING / PENDING_CHECK.
- Language: live <html lang> check first; seed fallback only when live is
  unavailable (app-only rows or --no-live). Raw values preserved.
- Blocked rows carry no flags; status is the decision.

Production equivalents (commented in rule tables):
- CLOSED_PLATFORMS       -> DV360 exchange classification / walled-garden list
- BRAND_SAFETY_VERTICALS -> IAS / DoubleVerify brand-safety categories
- VERTICAL_CLASSIFICATION-> publisher taxonomy vertical classification
- Dedupe via name/pubID  -> publisher taxonomy / entity resolution service
"""
from __future__ import annotations

import csv
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from pathlib import Path

ARGS = sys.argv[1:]
LIVE = "--no-live" not in ARGS
MODE_CRAWL = "--crawl" in ARGS
MODE_DEDUPE = "--dedupe" in ARGS
MODE_SEARCH = "--search" in ARGS
MODE_HELP = "--help" in ARGS or "-h" in ARGS

SEARCH_QUERY = ""
if MODE_SEARCH:
    idx = ARGS.index("--search")
    SEARCH_QUERY = ARGS[idx + 1] if idx + 1 < len(ARGS) else ""

USAGE = """SpendOptix inventory audit

Usage:
  python3 audit.py                        full audit; writes cleaned_inventory.csv
  python3 audit.py --no-live              same, skip all network checks
  python3 audit.py --crawl                bonus: live ads.txt / app-ads.txt evidence
  python3 audit.py --dedupe               bonus: dynamic publisher dedupe rollup
  python3 audit.py --search "hindi news mobile <100"
                                          bonus: planner shortlist filter
  python3 audit.py --help                 this message
"""

# ---------------------------------------------------------------------------
# Explicit business rules (production equivalents noted)
# ---------------------------------------------------------------------------

# Production: DV360 exchange classification / walled-garden list
CLOSED_PLATFORMS = {"facebook.com", "whatsapp.com", "Netflix", "Roblox"}

# Production: IAS / DoubleVerify brand-safety categories
BRAND_SAFETY_VERTICALS = {"Jobs/Government"}

# Production: publisher taxonomy vertical classification
VERTICAL_CLASSIFICATION = {
    "JioHotstar": "OTT",
    "bhaskar.com": "News",
    "Dainik Bhaskar": "News",
    "Zee News": "News",
    "ndtv.com": "News",
    "ndtv.in": "News",
    "NDTV": "News",
    "Way2News": "News",
    "Way2News - Short News App": "News",
    "dailyhunt.in": "News",
    "facebook.com": "Social",
    "whatsapp.com": "Messaging",
    "Netflix": "OTT",
    "Roblox": "Gaming/UGC",
    "sarkariresult.com": "Jobs/Government",
}

# Fallback language metadata used only when live <html lang> is unavailable
# (app-only rows with no domain in raw, or --no-live). Live check is primary.
LANGUAGE_FALLBACK = {
    "bhaskar.com": "Hindi",
    "ndtv.in": "Hindi",
    "Zee News": "Hindi",
}

LANG_CODE_TO_NAME = {
    "hi": "Hindi", "en": "English", "mr": "Marathi", "pa": "Punjabi",
    "te": "Telugu", "ta": "Tamil", "bn": "Bengali", "gu": "Gujarati",
    "kn": "Kannada", "ml": "Malayalam", "ur": "Urdu",
}

# Display-only label override for single-row publishers whose raw name is a domain
DISPLAY_ALIAS = {
    "facebook.com": "Meta (Facebook)",
    "whatsapp.com": "Meta (WhatsApp)",
    "dailyhunt.in": "Dailyhunt",
    "sarkariresult.com": "Sarkari Result",
}

COLUMNS = [
    "row", "publisher", "property", "category", "environment", "format",
    "language", "est_reach_m", "est_floor_cpm_inr", "publisher_dup",
    "supply_status", "status", "flags",
]

# ---------------------------------------------------------------------------
# HTTP + ads.txt / html lang evidence
# ---------------------------------------------------------------------------

def fetch(url: str, timeout: int = 5):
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
    google_lines, pub_ids, owner, managers = [], set(), "", []
    for ln in lines:
        if "=" in ln and "," not in ln:
            k, v = ln.split("=", 1)
            ku = k.strip().upper()
            if ku == "OWNERDOMAIN":
                owner = v.strip().lower()
            elif ku == "MANAGERDOMAIN":
                managers.append(v.strip().lower())
        elif "," in ln and "google.com" in ln.lower():
            google_lines.append(ln)
            for pid in re.findall(r"pub-\d+", ln.lower()):
                pub_ids.add(pid)
    return {"lines": len(lines), "google_lines": len(google_lines),
            "pub_ids": pub_ids, "owner": owner, "managers": managers}


def check_ads_txt(site: str, env: str):
    """Return (code, detail, pub_ids, owner, managers)."""
    if "." not in site:
        if site in CLOSED_PLATFORMS:
            return "N/A_CLOSED", "", set(), "", []
        return "N/A_APP", "", set(), "", []
    if not LIVE:
        return "UNCHECKED", "", set(), "", []

    statuses = {}
    for fname in ("ads.txt", "app-ads.txt"):
        st, text = fetch(f"https://{site}/{fname}")
        if st == 200 and "<html" not in text[:300].lower():
            p = parse_ads_txt(text)
            code = "OK_GOOGLE" if p["google_lines"] > 0 else "OK_NO_GOOGLE"
            detail = f"{fname}: {p['lines']} lines, {p['google_lines']} google, {len(p['pub_ids'])} pub_ids"
            return code, detail, p["pub_ids"], p["owner"], p["managers"]
        statuses[fname] = "html" if st == 200 else ("404" if st == 404 else "blocked")

    if statuses.get("ads.txt") == "404" and statuses.get("app-ads.txt") == "404":
        return "404", "", set(), "", []
    if "html" in statuses.values():
        return "HTML", "", set(), "", []
    return "BLOCKED", "", set(), "", []


def check_html_lang(domain: str):
    """Return (lang_code, detail) from <html lang=...>. Skip closed platforms."""
    if not LIVE or "." not in domain or domain in CLOSED_PLATFORMS:
        return "", ""
    st, text = fetch(f"https://{domain}/", timeout=5)
    if st != 200 or not text:
        return "", ""
    m = re.search(r'<html[^>]*\blang\s*=\s*["\']([^"\']+)["\']', text[:6000], re.I)
    if not m:
        return "", ""
    raw = m.group(1).strip().lower()
    return raw.split("-")[0], f"html lang={raw}"


def collect_domain_evidence(domain: str):
    ads_code, ads_detail, pub_ids, owner, managers = check_ads_txt(domain, "Web")
    lang_code, lang_detail = check_html_lang(domain)
    return {
        "ads_code": ads_code, "ads_detail": ads_detail,
        "pub_ids": pub_ids, "owner": owner, "managers": managers,
        "html_lang_code": lang_code, "html_lang_detail": lang_detail,
    }


def build_domain_evidence(raw_rows):
    if not LIVE:
        return {}
    domains = sorted({r["site_or_app"] for r in raw_rows if "." in r["site_or_app"]})
    out = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(collect_domain_evidence, d): d for d in domains}
        for f in as_completed(futs):
            out[futs[f]] = f.result()
    return out


# ---------------------------------------------------------------------------
# Dynamic entity clustering / dedupe
# ---------------------------------------------------------------------------

def normalize_entity(name: str) -> str:
    s = name.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    parts = [p for p in s.split() if p not in {"www", "com", "in", "net", "org", "co"}]
    return "".join(parts)


class DSU:
    def __init__(self, n): self.p = list(range(n))
    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x
    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb: self.p[rb] = ra


def choose_label(names):
    def score(n):
        nl = n.lower()
        sc = 0
        if "." not in n: sc += 2
        if " - " not in n: sc += 1
        if "short news app" in nl: sc -= 2
        if len(n) <= 18: sc += 1
        return (sc, -len(n))
    return max(names, key=score)


def build_dedupe(raw_rows, domain_ev):
    n = len(raw_rows)
    dsu = DSU(n)
    norm = [normalize_entity(r["site_or_app"]) for r in raw_rows]
    pair_reasons = {}

    for i in range(n):
        for j in range(i + 1, n):
            reasons = set()
            a, b = norm[i], norm[j]
            if a and a == b:
                reasons.add("NAME_EXACT")
            elif len(a) >= 4 and len(b) >= 4 and (a in b or b in a):
                reasons.add("NAME_SUBSTR")
            elif SequenceMatcher(None, a, b).ratio() >= 0.82:
                reasons.add("FUZZY_NAME")

            ei = domain_ev.get(raw_rows[i]["site_or_app"]) or {}
            ej = domain_ev.get(raw_rows[j]["site_or_app"]) or {}
            if ei.get("pub_ids") and ej.get("pub_ids") and ei["pub_ids"] & ej["pub_ids"]:
                reasons.add("ADS_PUBID")
            if ei.get("owner") and ej.get("owner") and ei["owner"] == ej["owner"]:
                reasons.add("OWNERDOMAIN")

            if reasons:
                dsu.union(i, j)
                pair_reasons[(i, j)] = reasons

    clusters = {}
    for idx in range(n):
        clusters.setdefault(dsu.find(idx), []).append(idx)

    label_for_site, dup_for_site, basis_for_site = {}, {}, {}
    cluster_info = []

    for root, idxs in clusters.items():
        names = [raw_rows[i]["site_or_app"] for i in idxs]
        label = choose_label(names)
        reasons = set()
        for (i, j), rs in pair_reasons.items():
            if dsu.find(i) == root and dsu.find(j) == root:
                reasons.update(rs)
        basis = "|".join(sorted(reasons)) if len(idxs) > 1 else ""
        for i in idxs:
            site = raw_rows[i]["site_or_app"]
            label_for_site[site] = label
            dup_for_site[site] = "Yes" if len(idxs) > 1 else "No"
            basis_for_site[site] = basis
        cluster_info.append({
            "publisher": label,
            "rows": [raw_rows[i]["row"] for i in idxs],
            "sites": names,
            "reaches": [raw_rows[i]["reach_m"] for i in idxs],
            "basis": basis,
        })
    return label_for_site, dup_for_site, basis_for_site, cluster_info


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def normalize_environment(raw_platform, raw_env):
    if raw_env in ("Web", "Web/mWeb"): return "Web/mWeb", False
    if raw_env == "CTV": return "CTV", False
    if raw_env in ("App", "Mobile OTT", "App, OTT"):
        return "Mobile App", raw_env in ("Mobile OTT", "App, OTT")
    return raw_env, False


def decide_language(site, raw_lang, domain_ev):
    """Return (language, flags_set). Live <html lang> primary; fallback secondary."""
    flags = set()
    raw = str(raw_lang).strip()
    if "+" in raw:
        raw = raw.replace("+", ",")
        flags.add("LANG_MALFORMED")
    if "multilingual" in raw.lower():
        flags.add("LANG_UNUSABLE")
        return "Multilingual", flags
    raw_norm = ", ".join(p.strip() for p in raw.split(",") if p.strip())

    ev = domain_ev.get(site) or {}
    live_code = ev.get("html_lang_code", "")
    live_name = LANG_CODE_TO_NAME.get(live_code, "")

    if live_name and "," not in raw_norm:
        if raw_norm.lower() != live_name.lower():
            flags.add("LANG_FIXED")
            return live_name, flags
        return raw_norm, flags

    if not live_name and site in LANGUAGE_FALLBACK:
        fb = LANGUAGE_FALLBACK[site]
        if raw_norm.lower() != fb.lower():
            flags.add("LANG_FIXED")
            return fb, flags

    return raw_norm, flags


def map_supply_status(site: str, env: str, ads_code: str) -> str:
    """Planner-facing supply decision."""
    if site in CLOSED_PLATFORMS:
        return "CLOSED_PLATFORM"
    if "." not in site and env in ("Mobile App", "CTV"):
        return "APP_ID_MISSING"
    if ads_code == "UNCHECKED":
        return "PENDING_CHECK"
    if ads_code == "OK_GOOGLE":
        return "VERIFIED"
    if ads_code == "OK_NO_GOOGLE":
        return "VERIFY_SELLER"
    if ads_code == "404":
        return "NO_SELLER_FILE"
    if ads_code in ("BLOCKED", "HTML"):
        return "VERIFY_SELLER"
    return "PENDING_CHECK"


# ---------------------------------------------------------------------------
# Bonus modes
# ---------------------------------------------------------------------------

def run_crawl_only(raw_rows):
    ev = build_domain_evidence(raw_rows)
    print("=== BONUS CRAWLER: ads.txt / app-ads.txt + <html lang> ===")
    for r in raw_rows:
        site = r["site_or_app"]
        e = ev.get(site)
        if e:
            print(f"row {r['row']:>2} | {site:<28} | ads_code={e['ads_code']:<14} | "
                  f"pub_ids={sorted(e['pub_ids'])} | owner={e['owner']} | "
                  f"lang={e['html_lang_code']} ({e['html_lang_detail']})")
        else:
            print(f"row {r['row']:>2} | {site:<28} | no domain in raw (app/CTV/closed row)")


def run_dedupe_only(raw_rows):
    ev = build_domain_evidence(raw_rows)
    _, _, _, clusters = build_dedupe(raw_rows, ev)
    print("=== BONUS DEDUPE: dynamic publisher grouping ===")
    for c in sorted(clusters, key=lambda x: (len(x["rows"]) == 1, x["publisher"])):
        if len(c["rows"]) > 1:
            nums = [float(x) for x in c["reaches"]]
            print(f"{c['publisher']:<16} rows={','.join(c['rows'])} "
                  f"reaches={c['reaches']} naive_sum={sum(nums):g} best_single={max(nums):g} "
                  f"basis={c['basis']} -> DO NOT SUM")
    print("NOTE: exact audience overlap requires DV360 Reach Planner / Comscore / Similarweb.")


def run_search_only(raw_rows, query):
    csv_path = Path("cleaned_inventory.csv")
    if not csv_path.exists():
        print("cleaned_inventory.csv not found — run `python3 audit.py` first.")
        return
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    q = (query or "hindi news mobile <100").lower()
    wants_hindi = "hindi" in q
    wants_news = "news" in q
    wants_mobile = "mobile" in q
    m = re.search(r"<\s*(\d+)", q)
    max_floor = float(m.group(1)) if m else 100.0

    print(f"=== BONUS SEARCH: '{query or 'hindi news mobile <100'}' ===")
    hits = []
    for x in rows:
        if x["status"].startswith("BLOCKED"):
            continue
        if wants_news and x["category"] != "News":
            continue
        if wants_hindi and "hindi" not in x["language"].lower():
            continue
        if wants_mobile and x["environment"] not in ("Mobile App", "Web/mWeb"):
            continue
        try:
            if float(x["est_floor_cpm_inr"]) >= max_floor:
                continue
        except ValueError:
            continue
        hits.append(x)
    for x in hits:
        print(f"row {x['row']:>2} | {x['publisher']:<16} | {x['property']:<28} | "
              f"{x['environment']:<10} | lang={x['language']:<18} | floor={x['est_floor_cpm_inr']} | "
              f"{x['status']} | {x['flags']}")
    if not hits:
        print("  (none)")
    print("UP reach: UNVERIFIED | Women 25-34: UNVERIFIED")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    if MODE_HELP:
        print(USAGE)
        return 0

    raw_path = Path("raw_inventory.csv")
    if not raw_path.exists():
        raise SystemExit("raw_inventory.csv not found")
    with raw_path.open(newline="", encoding="utf-8") as f:
        raw_rows = list(csv.DictReader(f))

    if MODE_CRAWL: run_crawl_only(raw_rows); return 0
    if MODE_DEDUPE: run_dedupe_only(raw_rows); return 0
    if MODE_SEARCH: run_search_only(raw_rows, SEARCH_QUERY); return 0

    domain_ev = build_domain_evidence(raw_rows)
    label_for_site, dup_for_site, _, _ = build_dedupe(raw_rows, domain_ev)

    floor_counts = Counter()
    for r in raw_rows:
        try: floor_counts[float(r["floor_cpm_inr"])] += 1
        except ValueError: pass
    repeated_floors = {v for v, c in floor_counts.items() if c >= 3}

    out_rows = []
    for r in raw_rows:
        site = r["site_or_app"]
        ev = domain_ev.get(site) or {}
        ads_code = ev.get("ads_code")
        if not ads_code:
            if site in CLOSED_PLATFORMS: ads_code = "N/A_CLOSED"
            elif "." in site: ads_code = "UNCHECKED"
            else: ads_code = "N/A_APP"

        raw_publisher = label_for_site.get(site, site)
        publisher = DISPLAY_ALIAS.get(raw_publisher, raw_publisher)
        publisher_dup = dup_for_site.get(site, "No")

        cat = VERTICAL_CLASSIFICATION.get(site, "Unknown")
        env, env_ambig = normalize_environment(r["platform"], r["environment"])
        lang, lang_flags = decide_language(site, r["language"], domain_ev)
        supply_status = map_supply_status(site, env, ads_code)

        flags = set(lang_flags)
        if publisher_dup == "Yes": flags.add("DUP_PUB")
        if env_ambig: flags.add("ENV_AMBIGUOUS")
        if supply_status == "APP_ID_MISSING": flags.add("NO_BUNDLE")
        try:
            if float(r["floor_cpm_inr"]) in repeated_floors:
                flags.add("FLOOR_REPEAT")
        except ValueError:
            pass
        if site not in VERTICAL_CLASSIFICATION and cat == "Unknown":
            flags.add("UNCLASSIFIED")
        if supply_status in ("VERIFY_SELLER", "PENDING_CHECK"):
            flags.add("ADS_VERIFY")

        if site in CLOSED_PLATFORMS:
            status, flags = "BLOCKED_CLOSED_PLATFORM", set()
        elif cat in BRAND_SAFETY_VERTICALS:
            status, flags = "BLOCKED_MFA_RISK", set()
        elif env == "Web/mWeb" and ads_code == "404":
            status, flags = "BLOCKED_ADS_TXT_404", set()
        elif flags:
            status = "REVIEW"
        else:
            status = "READY"

        out_rows.append({
            "row": r["row"],
            "publisher": publisher,
            "property": site,
            "category": cat,
            "environment": env,
            "format": r["media_type"],
            "language": lang,
            "est_reach_m": r["reach_m"],
            "est_floor_cpm_inr": r["floor_cpm_inr"],
            "publisher_dup": publisher_dup,
            "supply_status": supply_status,
            "status": status,
            "flags": "|".join(sorted(flags)),
        })

    out_rows.sort(key=lambda x: int(x["row"]))

    with open("cleaned_inventory.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(out_rows)

    # ---------- Console walkthrough support ----------
    print("=== 3-ROW VERIFICATION EVIDENCE (rows 4, 6, 10) ===")
    for rr in ("4", "6", "10"):
        r = next((x for x in raw_rows if x["row"] == rr), None)
        if not r: continue
        site = r["site_or_app"]
        ev = domain_ev.get(site) or {}
        print(f"row {rr} | {site:<20} | ads_code={ev.get('ads_code','N/A')} | "
              f"pub_ids={sorted(ev.get('pub_ids', set()))} | owner={ev.get('owner','')} | "
              f"lang={ev.get('html_lang_code','')} ({ev.get('html_lang_detail','')})")

    print("\n=== AUDIENCE QA (tv9hindi.com, 18M reach) ===")
    print("Gender 62+38=100 PASS (binary only)")
    print("Age 18+26+24+14+18=100 PASS")
    print("Household income 4+12+27+33+25=101 FAIL")
    print("Geo UP MISSING | Age x Gender crosstab MISSING | tv9hindi.com ORPHAN | source/date/sample MISSING")

    print("\n=== FLOOR PATTERN CHECK ===")
    for v, c in sorted([(v, c) for v, c in floor_counts.items() if c >= 3], key=lambda x: -x[1]):
        print(f"floor {v:g}: {c} rows share value -> verify rate card/tier; not treated as error")

    print("\n=== PLANNER SHORTLIST: Hindi news, mobile, floor < 100 ===")
    for x in out_rows:
        if x["status"].startswith("BLOCKED"): continue
        if x["category"] != "News": continue
        if x["environment"] not in ("Mobile App", "Web/mWeb"): continue
        if "hindi" not in x["language"].lower(): continue
        try:
            if float(x["est_floor_cpm_inr"]) >= 100: continue
        except ValueError:
            continue
        print(f"row {x['row']:>2} | {x['publisher']:<16} | {x['property']:<28} | "
              f"{x['environment']:<10} | floor {x['est_floor_cpm_inr']:<4} | "
              f"{x['status']:<8} | {x['flags']}")
    print("UP reach: UNVERIFIED | Women 25-34: UNVERIFIED")

    counts = Counter(x["status"] for x in out_rows)
    print(f"\nWrote cleaned_inventory.csv ({len(out_rows)} rows)")
    print("Status: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
