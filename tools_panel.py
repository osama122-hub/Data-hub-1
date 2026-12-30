import time
import pandas as pd
import streamlit as st
from storage import get_conn, add_missing_columns, stale_businesses, save_businesses, save_people
from verifier import enrich_batch
from social_finder import diagnose, backfill

HAS_SOC = "(COALESCE(linkedin,'') != '' OR COALESCE(facebook,'') != '' OR COALESCE(instagram,'') != '' OR COALESCE(other_socials,'') != '')"
HAS_SITE = "COALESCE(website,'') != ''"
SCANNED = "COALESCE(last_verified,'') != ''"


def ready_conn():
    conn = get_conn()
    add_missing_columns(conn, "businesses", [("social_checked", "TEXT"), ("render_checked", "TEXT")])
    conn.commit()
    return conn


def coverage():
    conn = ready_conn()

    def q(where):
        return conn.execute(f"SELECT COUNT(*) FROM businesses WHERE {where}").fetchone()[0]

    out = {
        "total": q("1=1"),
        "with_social": q(HAS_SOC),
        "no_site": q(f"NOT {HAS_SOC} AND NOT {HAS_SITE}"),
        "never": q(f"NOT {HAS_SOC} AND {HAS_SITE} AND NOT {SCANNED}"),
        "unreach": q(f"NOT {HAS_SOC} AND {HAS_SITE} AND {SCANNED} AND site_status = 'Unreachable'"),
        "blocked": q(f"NOT {HAS_SOC} AND {HAS_SITE} AND {SCANNED} AND site_status = 'Blocked'"),
        "live_none": q(f"NOT {HAS_SOC} AND {HAS_SITE} AND {SCANNED} AND COALESCE(site_status,'') NOT IN ('Unreachable','Blocked')"),
        "searched": q("social_checked IS NOT NULL"),
        "rendered": q("render_checked IS NOT NULL"),
    }
    conn.close()
    return out


ADVICE = {
    "never": "Most businesses simply haven't been scanned yet. Use 'Scan backlog now' below, or run the harvester.",
    "unreach": "Many websites fail to load. The business-name search is the best fix for these.",
    "blocked": "Many websites block the scanner. The browser pass in the harvester handles these.",
    "live_none": "Sites load but show no profile links in their code. The browser pass and the business-name search both help here.",
    "no_site": "Most records have no website. The business-name search is the only way to find their profiles.",
}


def render_coverage():
    c = coverage()
    total = max(c["total"], 1)
    st.metric("Businesses with at least one social profile", f"{c['with_social']:,} of {c['total']:,}", f"{100 * c['with_social'] / total:.1f}%")
    rows = [
        ("Have a social profile", c["with_social"], "Done"),
        ("Never scanned (backlog)", c["never"], "Scan backlog now / harvester"),
        ("Website unreachable", c["unreach"], "Business-name search"),
        ("Website blocks the scanner", c["blocked"], "Browser pass"),
        ("Scanned, site loads, none found", c["live_none"], "Browser pass + business-name search"),
        ("No website on record", c["no_site"], "Business-name search"),
    ]
    st.dataframe(
        pd.DataFrame([(a, f"{b:,}", f"{100 * b / total:.1f}%", d) for a, b, d in rows], columns=["Bucket", "Businesses", "Share", "What fixes it"]),
        use_container_width=True,
        hide_index=True,
    )
    gaps = {k: c[k] for k in ADVICE}
    biggest = max(gaps, key=gaps.get)
    if gaps[biggest] > 0:
        st.info(f"Biggest gap: {ADVICE[biggest]}")
    st.caption(f"Business-name searches done so far: {c['searched']:,} | Browser-rendered checks done so far: {c['rendered']:,}")


def render_backlog():
    st.caption(
        "Scans the oldest-verified and never-scanned websites in your vault, saving each batch. "
        "Scans run in this app are lost when the app redeploys. The harvester's results are the permanent ones."
    )
    a, b = st.columns(2)
    minutes = a.selectbox("Scan for (minutes)", [3, 5, 10, 20], index=1, key="bl_min")
    if b.button("Scan backlog now", key="bl_btn"):
        start = time.time()
        deadline = start + minutes * 60
        done = socials = 0
        bar = st.progress(0, text="Scanning...")
        while time.time() < deadline:
            rows = stale_businesses(200)
            if not rows:
                break
            enriched = enrich_batch(rows)
            save_businesses(enriched)
            save_people(enriched)
            done += len(enriched)
            socials += sum(1 for r in enriched if r.get("LinkedIn") or r.get("Facebook") or r.get("Instagram") or r.get("Other Socials"))
            bar.progress(min((time.time() - start) / (minutes * 60), 1.0), text=f"Scanned {done:,} websites | {socials:,} with socials")
        bar.empty()
        st.success(f"Scanned {done:,} websites and found social profiles on {socials:,}.")


def render_tools():
    with st.expander("🛠 Tools: coverage report · scan backlog · test a website · find missing profiles"):
        t0, t1, t2, t3 = st.tabs(["Coverage report", "Scan backlog now", "Test one website", "Find missing company social profiles"])
        with t0:
            render_coverage()
        with t1:
            render_backlog()
        with t2:
            st.caption("Paste any business website to see exactly what the scanner finds on it.")
            url = st.text_input("Website to test", placeholder="example.com", key="dx_url")
            if st.button("Test website", key="dx_btn") and url.strip():
                st.json(diagnose(url))
        with t3:
            st.caption(
                "Searches by business name and city for Facebook, Instagram and LinkedIn pages. "
                "A page is accepted only if the name matches and the city or phone number also matches. "
                "Each lookup uses 1 Serper credit, or the free fallback search if no key is set."
            )
            n = st.selectbox("How many businesses", [10, 25, 50, 100, 250], index=1, key="sf_n")
            if st.button("Find missing profiles", key="sf_btn"):
                bar = st.progress(0, text="Searching...")
                stats = backfill(n, lambda d, t: bar.progress(d / t, text=f"Searched {d}/{t}"))
                bar.empty()
                st.success(f"Checked {stats['checked']} businesses and found profiles for {stats['found']}.")
                for e in stats["errors"][:3]:
                    st.warning(e)
