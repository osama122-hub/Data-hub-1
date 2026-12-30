import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import unquote, urljoin, urlparse
import requests
import urllib3
from bs4 import BeautifulSoup
from people import extract_people, social_slug_ok
from checks import clean_phone, has_mx, name_check, score_business, GENERIC

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?([2-9][0-9]{2})\)?[-.\s]?([2-9][0-9]{2})[-.\s]?([0-9]{4})\b")
RAW_SOCIAL_RE = re.compile(r"https?:\\?/\\?/(?:[a-z0-9-]+\.)?(?:facebook|instagram|linkedin|twitter|x|youtube|tiktok)\.com\\?/[A-Za-z0-9_.\-/%@\\]+", re.I)

BAD_EMAIL = (
    "sentry", "example", "wixpress", "squarespace", "shopify", "wordpress", "wpengine",
    "godaddy", "bluehost", "hostgator", "john@doe", "jane@doe", "test@", "noreply",
    "no-reply", "domain.com", "email.com", "yourdomain", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
)
BAD_SOCIAL = ("/sharer", "/share", "/intent/", "/login", "/signup", "/policies", "/help", "/watch?", "/hashtag/", "share.php", "/plugins/", "/dialog/")
BAD_FIRST = {
    "tr", "plugins", "sharer", "share", "dialog", "login", "groups", "events", "hashtag", "watch",
    "reel", "reels", "explore", "p", "policies", "help", "privacy", "about", "business", "legal",
    "ads", "intent", "i", "home", "search", "public", "stories", "tv", "video",
    "videos", "photo", "photos", "permalink.php", "story.php", "sharer.php", "accounts",
    "v2.0", "v3.0", "v18.0", "embed", "tag", "feed", "web", "recover", "r.php",
    "facebook", "instagram", "twitter", "linkedin", "youtube", "meta", "wix", "wixcom", "squarespace", "godaddy", "weebly", "shopify", "wordpress", "webflow", "elementor", "hostgator", "bluehost", "google", "apple",
}
BLOCK_CODES = (401, 403, 405, 429, 503)


def fetch_page(url, timeout=7):
    try:
        return requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
    except requests.exceptions.SSLError:
        return requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True, verify=False)
    except requests.exceptions.ConnectionError:
        if url.startswith("https://"):
            return requests.get("http://" + url[8:], headers=HEADERS, timeout=timeout, allow_redirects=True)
        raise


def verify_phone(raw):
    return clean_phone(raw)


def text_phones(text):
    found = set()
    for m in PHONE_RE.finditer(text):
        if "fax" in text[max(0, m.start() - 14):m.start()].lower():
            continue
        p = clean_phone(m.group(0))
        if p:
            found.add(p)
    return found


def ld_org_info(soup):
    phones, names, sames = [], [], []

    def walk(o):
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            t = o.get("@type")
            if "Person" not in (t if isinstance(t, list) else [t]):
                if o.get("telephone"):
                    phones.append(str(o["telephone"]))
                if isinstance(o.get("name"), str):
                    names.append(o["name"])
                s = o.get("sameAs")
                for v in (s if isinstance(s, list) else [s]):
                    if isinstance(v, str):
                        sames.append(v)
            for v in o.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(sc.string or sc.get_text() or ""))
        except Exception:
            continue
    return phones, names, sames


def host_of(u):
    h = urlparse(u if "//" in u else "https://" + u).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def is_dom(h, d):
    return h == d or h.endswith("." + d)


def classify(url):
    h = host_of(url)
    if is_dom(h, "linkedin.com"):
        return "li"
    if is_dom(h, "facebook.com") or h in ("fb.com", "fb.me"):
        return "fb"
    if is_dom(h, "instagram.com") or h == "instagr.am":
        return "ig"
    if h in ("x.com", "twitter.com"):
        return "x"
    if is_dom(h, "youtube.com"):
        return "yt"
    if is_dom(h, "tiktok.com"):
        return "tt"
    return ""


def verify_social(href, kind):
    low = href.lower().strip()
    if any(x in low for x in BAD_SOCIAL):
        return ""
    if kind == "fb" and "profile.php" in low:
        m = re.search(r"[?&]id=(\d+)", href)
        return f"https://www.facebook.com/profile.php?id={m.group(1)}" if m else ""
    clean = href.split("?")[0].split("#")[0].replace("\\/", "/").rstrip("/")
    if clean.startswith("//"):
        clean = "https:" + clean
    parsed = urlparse(clean if "//" in clean else "https://" + clean)
    segs = [s for s in parsed.path.split("/") if s]
    if not segs:
        return ""
    first = segs[0].lower()
    if kind == "li":
        return clean if first in ("company", "school") and len(segs) > 1 else ""
    if kind in ("fb", "ig", "x"):
        return clean if first not in BAD_FIRST and len(first) > 1 else ""
    if kind == "yt":
        return clean if (first.startswith("@") or first in ("c", "channel", "user")) else ""
    if kind == "tt":
        return clean if first.startswith("@") else ""
    return ""


def collect_social(url, cands):
    kind = classify(url)
    if not kind:
        return
    v = verify_social(url, kind)
    if v and v.lower() not in {x.lower() for x in cands[kind]}:
        cands[kind].append(v)


def slug_of(url):
    return re.sub(r"[^a-z0-9]", "", urlparse(url).path.lower())


def social_score(u, core, toks):
    s = slug_of(u)
    pts = 2 if (len(core) >= 4 and (core in s or (len(s) >= 4 and s in core))) else 0
    return pts + sum(1 for t in toks if t in s)


def best_social(urls, core, toks):
    if not urls:
        return ""
    return sorted(urls, key=lambda u: -social_score(u, core, toks))[0]


def person_key(p):
    return re.sub(r"[^a-z]", "", p["name"].lower())


def merge_person(old, new):
    for f in ("email", "linkedin", "facebook", "instagram", "phone", "phone_source"):
        old[f] = old.get(f) or new.get(f, "")
    if new["source"] not in old["source"]:
        old["source"] += " + " + new["source"]
        old["confidence"] = min(100, max(old["confidence"], new["confidence"]) + 10)


def enrich_single(biz):
    u = biz.get("Website", "")
    name = biz.get("Business Name", "")
    cand = {}

    def add(raw, src, w):
        p = clean_phone(raw)
        if p:
            c = cand.setdefault(p, [0, set()])
            c[0] += w
            c[1].add(src)

    srcs = [s for s in str(biz.get("Phone Sources", "") or "").split(" + ") if s and s != "Website"]
    for i, raw in enumerate(str(biz.get("Phone", "") or "").split(", ")):
        if i == 0:
            for s in (srcs or ["Listing"]):
                add(raw, s, 3)
        else:
            add(raw, "Listing", 3)
    add(biz.get("_npi_phone", ""), "NPI Registry", 3)

    em = {e for e in str(biz.get("Email", "")).split(", ") if e}
    cands = {"li": [], "fb": [], "ig": [], "x": [], "yt": [], "tt": []}
    for k in ("LinkedIn", "Facebook", "Instagram", "Other Socials"):
        for v in str(biz.get(k) or "").split(", "):
            if v:
                collect_social(v, cands)
    people_map = {}
    for p in biz.get("_people") or []:
        if person_key(p):
            people_map[person_key(p)] = p
    reached, home_code, site_names = False, None, []
    dom = host_of(u) if u else ""

    if u:
        pages = [
            u, urljoin(u, "/about"), urljoin(u, "/about-us"),
            urljoin(u, "/team"), urljoin(u, "/contact"), urljoin(u, "/contact-us"),
        ]
        for idx, pg in enumerate(pages):
            try:
                r = fetch_page(pg)
                if idx == 0:
                    home_code = r.status_code
                if r.status_code != 200 or "text/html" not in r.headers.get("Content-Type", ""):
                    continue
                reached = True
                ht = r.text[:600000]
                sp = BeautifulSoup(ht, "html.parser")
                ld_phones, ld_names, sames = ld_org_info(sp)
                for raw in ld_phones:
                    add(raw, "Website", 3)
                for v in sames:
                    collect_social(v, cands)
                if idx == 0:
                    site_names.extend(ld_names[:5])
                    if sp.title and sp.title.string:
                        site_names.append(sp.title.string)
                    og = sp.find("meta", property="og:site_name")
                    if og and og.get("content"):
                        site_names.append(og["content"])
                for lk in sp.find_all("link", href=True):
                    collect_social(lk["href"], cands)
                for a in sp.find_all("a", href=True):
                    hr = a["href"].strip()
                    lw = hr.lower()
                    if lw.startswith("mailto:"):
                        e = lw.replace("mailto:", "").split("?")[0].strip()
                        if EMAIL_RE.fullmatch(e) and not any(b in e for b in BAD_EMAIL):
                            em.add(e)
                    elif lw.startswith("tel:"):
                        add(hr, "Website", 2)
                    else:
                        collect_social(hr, cands)
                for m in list(dict.fromkeys(RAW_SOCIAL_RE.findall(ht)))[:60]:
                    collect_social(m.replace("\\/", "/").rstrip(".,;)\"'\\"), cands)
                for enc in re.findall(r"href=(https?%3A%2F%2F[^&\"'\s]+)", ht)[:10]:
                    collect_social(unquote(enc), cands)
                for handle in re.findall(r"screen_name=([A-Za-z0-9_]{2,15})", ht)[:2]:
                    collect_social("https://twitter.com/" + handle, cands)
                for e in EMAIL_RE.findall(ht):
                    if not any(b in e.lower() for b in BAD_EMAIL):
                        em.add(e.lower())
                for p in text_phones(sp.get_text(" ")[:200000]):
                    add(p, "Website", 1)
                for person in extract_people(sp, pg):
                    k = person_key(person)
                    if not k:
                        continue
                    if k in people_map:
                        merge_person(people_map[k], person)
                    else:
                        people_map[k] = person
                has_soc = any(cands[k] for k in ("li", "fb", "ig"))
                if em and has_soc and cand and (people_map or idx >= 3):
                    break
            except Exception:
                continue
        if reached:
            biz["Website Status"] = "Live"
        elif home_code in BLOCK_CODES:
            biz["Website Status"] = "Blocked"
        else:
            biz["Website Status"] = "Unreachable"
    else:
        biz["Website Status"] = ""

    core = re.sub(r"[^a-z0-9]", "", dom.split(".")[0]) if dom else ""
    toks = [t for t in re.split(r"[^a-z]+", name.lower()) if len(t) >= 4 and t not in GENERIC]
    people_names = [p["name"] for p in people_map.values()]
    for key in ("fb", "ig", "x"):
        cands[key] = [
            x for x in cands[key]
            if social_score(x, core, toks) > 0 or not any(social_slug_ok(n, x.lower()) for n in people_names)
        ]
    sc = {
        "LinkedIn": best_social(cands["li"], core, toks),
        "Facebook": best_social(cands["fb"], core, toks),
        "Instagram": best_social(cands["ig"], core, toks),
    }
    others = [x for x in (best_social(cands[k], core, toks) for k in ("x", "yt", "tt")) if x]
    sc["Other Socials"] = ", ".join(others)

    person_phones = {p.get("phone") for p in people_map.values() if p.get("phone")}
    for num in list(cand):
        if cand[num][1] == {"Website"} and num in person_phones:
            del cand[num]
    ranked = sorted(cand.items(), key=lambda kv: (-len(kv[1][1]), -kv[1][0]))
    biz["Phone"] = ranked[0][0] if ranked else ""
    biz["Phone Sources"] = " + ".join(sorted(ranked[0][1][1])) if ranked else ""
    biz["Alt Phone"] = ranked[1][0] if len(ranked) > 1 and ranked[1][1][0] >= 2 else ""

    emails = sorted(em, key=lambda e: (0 if dom and e.endswith(dom) else 1, e))
    good = []
    for e in emails[:4]:
        ok = has_mx(e.split("@")[-1])
        if ok is not False:
            good.append((e, ok))
    biz["Email"] = ", ".join(e for e, _ in good[:2])
    biz["Email Check"] = ("MX OK" if good[0][1] else "Unchecked") if good else ""
    biz["Name Check"] = name_check(name, site_names, dom) if reached else "Unknown"

    biz.update(sc)
    biz["Last Verified"] = datetime.utcnow().strftime("%Y-%m-%d")
    biz["_people"] = sorted(people_map.values(), key=lambda x: -x["confidence"])[:8]
    has_social = bool(sc["LinkedIn"] or sc["Facebook"] or sc["Instagram"] or sc["Other Socials"])
    if biz["Email"] and has_social:
        biz["Verified"] = "Full Verified"
    elif biz["Email"]:
        biz["Verified"] = "Email Found"
    elif has_social:
        biz["Verified"] = "Socials Found"
    else:
        biz["Verified"] = "Contact Only"
    biz["Confidence Score"] = score_business(biz)
    return biz


def safe_enrich(biz):
    try:
        return enrich_single(biz)
    except Exception:
        for k in ("Email", "LinkedIn", "Facebook", "Instagram", "Other Socials"):
            biz.setdefault(k, "")
        biz["Verified"] = "Contact Only"
        biz["Last Verified"] = datetime.utcnow().strftime("%Y-%m-%d")
        return biz


def enrich_batch(cands, cb=None, workers=60):
    out, tot = [], len(cands)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(safe_enrich, c) for c in cands]
        for i, f in enumerate(as_completed(futs), 1):
            out.append(f.result())
            if cb:
                cb(i, tot)
    return out
