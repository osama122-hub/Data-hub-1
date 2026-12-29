import re
import time
from datetime import datetime
from bs4 import BeautifulSoup
from checks import name_tokens, digits10
from discovery import get_key
from people_social import search_results
from storage import get_conn, add_missing_columns
from verifier import HEADERS, RAW_SOCIAL_RE, classify, verify_social, fetch_page


def city_of(loc):
    parts = [p.strip() for p in str(loc).split(",") if p.strip()]
    if parts and parts[-1].lower() in ("united states", "usa", "us"):
        parts = parts[:-1]
    if len(parts) >= 3:
        return parts[-2]
    return parts[0] if len(parts) == 2 else ""


def accept(kind, url, text, name, city, phone):
    core = name_tokens(name)
    if not core:
        return False
    toks = {t for t in re.split(r"[^a-z]+", text.lower()) if len(t) >= 3}
    slug = re.sub(r"[^a-z]", "", url.lower().split(".com/")[-1])
    slug_hits = {t for t in core if t in slug}
    cov = len((core & toks) | slug_hits) / len(core)
    phone_ok = bool(phone) and digits10(phone) in re.sub(r"\D", "", text)
    city_ok = bool(city) and city.lower() in text.lower()
    if len(core) == 1 and not (phone_ok or slug_hits):
        return False
    if phone_ok and cov > 0:
        return True
    return cov >= 0.6 and city_ok


def find_company_socials(name, city, state, phone, key):
    q = f'"{name[:60]}" {city} {state} (site:facebook.com OR site:instagram.com OR site:linkedin.com/company)'
    results = search_results(q, key)
    if not results:
        raise RuntimeError("empty search response (likely rate-limited)")
    found = {"li": "", "fb": "", "ig": ""}
    for url, text in results:
        kind = classify(url)
        if kind not in found or found[kind]:
            continue
        v = verify_social(url, kind)
        if v and accept(kind, v, text, name, city, phone):
            found[kind] = v
    return found


def ready_conn():
    conn = get_conn()
    add_missing_columns(conn, "businesses", [("social_checked", "TEXT")])
    conn.commit()
    return conn


def missing_rows(limit):
    conn = ready_conn()
    rows = conn.execute(
        """
        SELECT domain, business_name, phone, location, state_code
        FROM businesses
        WHERE COALESCE(linkedin, '') = '' AND COALESCE(facebook, '') = ''
          AND COALESCE(instagram, '') = '' AND COALESCE(other_socials, '') = ''
          AND (social_checked IS NULL OR social_checked < date('now', '-60 day'))
          AND (COALESCE(website, '') = '' OR COALESCE(last_verified, '') != '')
        ORDER BY (COALESCE(site_status, '') = 'Unreachable') ASC, COALESCE(accuracy, 0) DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    conn.close()
    return rows


def save_found(domain, found):
    has = 1 if any(found.values()) else 0
    conn = ready_conn()
    conn.execute(
        """
        UPDATE businesses SET
            facebook = CASE WHEN COALESCE(facebook, '') = '' THEN ? ELSE facebook END,
            instagram = CASE WHEN COALESCE(instagram, '') = '' THEN ? ELSE instagram END,
            linkedin = CASE WHEN COALESCE(linkedin, '') = '' THEN ? ELSE linkedin END,
            verified = CASE
                WHEN ? = 1 AND COALESCE(verified, '') IN ('', 'Contact Only', 'Not Scanned', 'Phone Only')
                THEN CASE WHEN COALESCE(email, '') != '' THEN 'Full Verified' ELSE 'Socials Found' END
                ELSE verified END,
            accuracy = MIN(100, COALESCE(accuracy, 0) + CASE WHEN ? = 1 THEN 5 ELSE 0 END),
            social_checked = ?
        WHERE domain = ?
        """,
        (found["fb"], found["ig"], found["li"], has, has, datetime.utcnow().strftime("%Y-%m-%d"), domain),
    )
    conn.commit()
    conn.close()


def backfill(limit=25, cb=None):
    key = get_key()
    rows = missing_rows(limit)
    stats = {"checked": 0, "found": 0, "errors": []}
    fails = 0
    for i, (domain, name, phone, loc, st_code) in enumerate(rows, 1):
        try:
            found = find_company_socials(name or "", city_of(loc), st_code or "", phone or "", key)
            fails = 0
        except Exception as e:
            stats["errors"].append(f"{type(e).__name__}: {e}")
            fails += 1
            if fails >= 5:
                break
            continue
        save_found(domain, found)
        stats["checked"] += 1
        stats["found"] += 1 if any(found.values()) else 0
        time.sleep(0.3 if key else 1.5)
        if cb:
            cb(i, len(rows))
    stats["errors"] = list(dict.fromkeys(stats["errors"]))
    return stats


def diagnose(url):
    url = url.strip()
    if not url.startswith("http"):
        url = "https://" + url
    try:
        r = fetch_page(url, timeout=10)
    except Exception as e:
        return {"Result": f"Could not connect: {type(e).__name__}: {e}"}
    html = r.text
    low = html.lower()
    soup = BeautifulSoup(html, "html.parser")
    anchors = [a["href"] for a in soup.find_all("a", href=True)]
    raw = list(dict.fromkeys(RAW_SOCIAL_RE.findall(html)))
    text_len = len(soup.get_text(" ", strip=True))
    accepted, rejected = [], []
    for u in list(dict.fromkeys(anchors + [x.replace("\\/", "/") for x in raw])):
        kind = classify(u)
        if not kind:
            continue
        v = verify_social(u, kind)
        (accepted if v else rejected).append(v or u)
    builder = next((n for n, k in (
        ("Wix", "wix.com"), ("Squarespace", "squarespace"), ("WordPress", "wp-content"),
        ("Shopify", "cdn.shopify"), ("Weebly", "weebly"), ("GoDaddy", "godaddy"), ("Webflow", "webflow"),
    ) if k in low), "Unknown")
    return {
        "HTTP status": r.status_code,
        "Final URL": r.url,
        "Page size (bytes)": len(html),
        "Visible text characters": text_len,
        "Links on page": len(anchors),
        "Social URLs in raw code": len(raw),
        "Accepted social profiles": accepted,
        "Social links rejected (share/login/post links)": rejected,
        "Site builder guess": builder,
        "Looks JavaScript-rendered": text_len < 500 and len(anchors) < 10,
        "Bot-block hint": r.status_code in (401, 403, 429, 503) or "captcha" in low[:6000] or "cf-chl" in low,
    }
