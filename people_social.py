import re
import time
import requests
from ddgs import DDGS
from discovery import get_key, WEB_URL

GENERIC = {"care", "home", "health", "services", "service", "medical", "center", "centre", "inc", "llc", "the", "and", "group", "clinic", "agency", "senior", "living"}


def tokens(s):
    return {t for t in re.split(r"[^a-z]+", s.lower()) if len(t) >= 3}


def slug_matches(name, url):
    parts = [re.sub(r"[^a-z]", "", t.lower()) for t in name.split() if t.strip()]
    if len(parts) < 2:
        return False
    first, last = parts[0], parts[-1]
    slug = re.sub(r"[^a-z]", "", url.lower().split("/in/")[-1])
    return len(last) >= 3 and last in slug and first[:3] in slug


def search_results(query, key):
    if key:
        hdrs = {"X-API-KEY": key, "Content-Type": "application/json"}
        r = requests.post(WEB_URL, headers=hdrs, json={"q": query, "gl": "us", "num": 10}, timeout=10)
        if r.status_code != 200:
            raise RuntimeError(f"Serper HTTP {r.status_code}")
        return [(x.get("link", ""), f"{x.get('title', '')} {x.get('snippet', '')}") for x in r.json().get("organic", [])]
    with DDGS() as d:
        return [(x.get("href", ""), f"{x.get('title', '')} {x.get('body', '')}") for x in d.text(query, region="us-en", max_results=10)]


def find_linkedin(name, org, place, key):
    parts = name.split()
    short = f"{parts[0]} {parts[-1]}" if len(parts) >= 2 else name
    query = f'"{short}" {org} {place} site:linkedin.com/in'
    org_t = tokens(org) - GENERIC
    place_t = tokens(place)
    for url, text in search_results(query, key):
        if "linkedin.com/in/" not in url.lower() or not slug_matches(short, url):
            continue
        t = tokens(text)
        if (org_t & t) or (place_t & t):
            return url.split("?")[0].rstrip("/")
    return ""


def lookup_many(rows, cb=None):
    key = get_key()
    found, errs = {}, []
    for i, r in enumerate(rows, 1):
        try:
            found[r["pkey"]] = find_linkedin(r["person_name"], r["business_name"], r["location"], key)
        except Exception as e:
            errs.append(f"{type(e).__name__}: {e}")
            if len(errs) >= 5:
                break
        time.sleep(0.3 if key else 1.5)
        if cb:
            cb(i, len(rows))
    return found, list(dict.fromkeys(errs))
