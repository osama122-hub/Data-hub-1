import asyncio
import re
from datetime import datetime
from bs4 import BeautifulSoup
from storage import get_conn, add_missing_columns
from checks import GENERIC, has_mx
from verifier import RAW_SOCIAL_RE, EMAIL_RE, BAD_EMAIL, collect_social, ld_org_info, best_social, host_of

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def ready_conn():
    conn = get_conn()
    add_missing_columns(conn, "businesses", [("render_checked", "TEXT")])
    conn.commit()
    return conn


def candidates(limit):
    conn = ready_conn()
    rows = conn.execute(
        """
        SELECT domain, business_name, website FROM businesses
        WHERE COALESCE(website, '') != '' AND COALESCE(last_verified, '') != ''
          AND COALESCE(site_status, '') IN ('Live', 'Blocked')
          AND COALESCE(linkedin, '') = '' AND COALESCE(facebook, '') = ''
          AND COALESCE(instagram, '') = '' AND COALESCE(other_socials, '') = ''
          AND (render_checked IS NULL OR render_checked < date('now', '-60 day'))
        ORDER BY (COALESCE(site_status, '') = 'Live') DESC, COALESCE(accuracy, 0) DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    conn.close()
    return rows


async def fetch_all(urls, conc=6):
    from playwright.async_api import async_playwright

    out = {}

    async def block(route):
        if route.request.resource_type in ("image", "font", "media"):
            await route.abort()
        else:
            await route.continue_()

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        sem = asyncio.Semaphore(conc)

        async def one(u):
            async with sem:
                ctx = await browser.new_context(user_agent=UA, ignore_https_errors=True)
                page = await ctx.new_page()
                await page.route("**/*", block)
                try:
                    await page.goto(u, wait_until="domcontentloaded", timeout=15000)
                    await page.wait_for_timeout(2500)
                    out[u] = await page.content()
                except Exception:
                    out[u] = ""
                finally:
                    await ctx.close()

        await asyncio.gather(*(one(u) for u in urls))
        await browser.close()
    return out


def parse(html, name, url):
    soup = BeautifulSoup(html, "html.parser")
    cands = {k: [] for k in ("li", "fb", "ig", "x", "yt", "tt")}
    _, _, sames = ld_org_info(soup)
    for v in sames:
        collect_social(v, cands)
    for lk in soup.find_all("link", href=True):
        collect_social(lk["href"], cands)
    for a in soup.find_all("a", href=True):
        collect_social(a["href"].strip(), cands)
    for m in list(dict.fromkeys(RAW_SOCIAL_RE.findall(html)))[:60]:
        collect_social(m.replace("\\/", "/").rstrip(".,;)\"'\\"), cands)
    dom = host_of(url)
    core = re.sub(r"[^a-z0-9]", "", dom.split(".")[0])
    toks = [t for t in re.split(r"[^a-z]+", name.lower()) if len(t) >= 4 and t not in GENERIC]
    others = [x for x in (best_social(cands[k], core, toks) for k in ("x", "yt", "tt")) if x]
    emails = sorted(
        {e.lower() for e in EMAIL_RE.findall(html) if not any(b in e.lower() for b in BAD_EMAIL)},
        key=lambda e: (0 if e.endswith(dom) else 1, e),
    )
    email = ""
    for e in emails[:3]:
        if has_mx(e.split("@")[-1]) is not False:
            email = e
            break
    return {
        "li": best_social(cands["li"], core, toks),
        "fb": best_social(cands["fb"], core, toks),
        "ig": best_social(cands["ig"], core, toks),
        "other": ", ".join(others),
        "email": email,
    }


def apply(domain, found):
    has = 1 if any(found[k] for k in ("li", "fb", "ig", "other")) else 0
    conn = ready_conn()
    conn.execute(
        """
        UPDATE businesses SET
            facebook = CASE WHEN COALESCE(facebook, '') = '' THEN ? ELSE facebook END,
            instagram = CASE WHEN COALESCE(instagram, '') = '' THEN ? ELSE instagram END,
            linkedin = CASE WHEN COALESCE(linkedin, '') = '' THEN ? ELSE linkedin END,
            other_socials = CASE WHEN COALESCE(other_socials, '') = '' THEN ? ELSE other_socials END,
            email = CASE WHEN COALESCE(email, '') = '' THEN ? ELSE email END,
            verified = CASE
                WHEN ? = 1 AND COALESCE(verified, '') IN ('', 'Contact Only', 'Not Scanned', 'Phone Only')
                THEN CASE WHEN COALESCE(email, '') != '' THEN 'Full Verified' ELSE 'Socials Found' END
                ELSE verified END,
            accuracy = MIN(100, COALESCE(accuracy, 0) + CASE WHEN ? = 1 THEN 5 ELSE 0 END),
            render_checked = ?
        WHERE domain = ?
        """,
        (found["fb"], found["ig"], found["li"], found["other"], found["email"], has, has, datetime.utcnow().strftime("%Y-%m-%d"), domain),
    )
    conn.commit()
    conn.close()


def render_backfill(limit=60):
    rows = candidates(limit)
    if not rows:
        return {"checked": 0, "found": 0}
    pages = asyncio.run(fetch_all([r[2] for r in rows]))
    checked = found = 0
    for domain, name, url in rows:
        html = pages.get(url, "")
        if not html:
            apply(domain, {"li": "", "fb": "", "ig": "", "other": "", "email": ""})
            continue
        res = parse(html, name or "", url)
        apply(domain, res)
        checked += 1
        found += 1 if any(res[k] for k in ("li", "fb", "ig", "other")) else 0
    return {"checked": checked, "found": found}
