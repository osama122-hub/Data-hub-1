import os
import traceback
import pandas as pd
import streamlit as st

os.environ.setdefault("DUCKDB_MEM", "500MB")
st.set_page_config(page_title="US Business & Social Intelligence Portal", layout="wide")

COLS = [
    "Business Name", "Website", "Website Status", "Phone", "Alt Phone", "Phone Sources",
    "Email", "Email Check", "LinkedIn", "Facebook", "Instagram", "Other Socials",
    "Verified", "Confidence Score", "Last Verified", "Key Contact", "Key Contact Email",
    "Official Phone", "Official Phone Source", "Key Contact LinkedIn", "Key Contact Facebook",
    "Key Contact Instagram", "Location",
]
CONTACT_KEYS = ["Key Contact Email", "Key Contact LinkedIn", "Key Contact Facebook", "Key Contact Instagram", "Official Phone", "Official Phone Source"]
RENAME = {"Phone": "Company Phone", "Alt Phone": "Alt Company Phone"}


@st.cache_data(ttl=21600, max_entries=5, show_spinner=False)
def cached_discovery(industry, location, deep):
    from discovery import run_full_discovery
    return run_full_discovery(industry, location, deep_places=deep)


def make_df(records):
    df = pd.DataFrame(records).reindex(columns=COLS)
    score = pd.to_numeric(df["Confidence Score"], errors="coerce")
    df = df.fillna("")
    df["Confidence Score"] = score
    return df.rename(columns=RENAME)


try:
    from verifier import enrich_batch
    from checks import prep_unscanned, to_dial
    from storage import save_businesses, save_people, query_vault, vault_stats, people_stats, biz_key, key_contacts
    from industries import INDUSTRY_TAXONOMY
    from states import STATE_HUBS
    from vault_view import render_vault_browser

    total_vault, social_vault, email_vault = vault_stats()
    people_total, people_email = people_stats()

    st.title("🔎 US Business & Social Intelligence Portal")
    st.caption("All 50 U.S. States & Cities • All Business Categories • Contacts, Officials & Social Profiles")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Master Lead Vault (Saved Businesses)", f"{total_vault:,}")
    m2.metric("Businesses With Social Profiles", f"{social_vault:,}")
    m3.metric("Businesses With Emails", f"{email_vault:,}")
    m4.metric("Owners / Officials Stored", f"{people_total:,}")

    st.divider()

    render_vault_browser()

    preset_cats = ["Custom Keyword..."] + [c.title() for c in INDUSTRY_TAXONOMY.keys()]
    state_presets = ["Custom City or State..."] + [s.title() for s in STATE_HUBS.keys()]

    p1, p2 = st.columns(2)
    with p1:
        selected_cat = st.selectbox("Quick Select U.S. Industry Category", preset_cats)
    with p2:
        selected_state = st.selectbox("Quick Select U.S. State (or enter a city below)", state_presets)

    c1, c2, c3, c4 = st.columns([2.2, 2.0, 1.3, 1.2])
    with c1:
        default_ind = "" if selected_cat == "Custom Keyword..." else selected_cat
        industry = st.text_input("Industry or Specific Keyword", value=default_ind, placeholder="e.g. Plumbing, Home Care, Dental, HVAC")
    with c2:
        default_loc = "" if selected_state == "Custom City or State..." else selected_state
        location = st.text_input("US State or City", value=default_loc, placeholder="e.g. Texas, FL, Austin, TX")
    with c3:
        scan_limit = st.selectbox("Deep Website Scan Cap", [250, 500, 1000, 2500], index=0)
    with c4:
        st.write("")
        st.write("")
        run = st.button("Search & Extract", type="primary", use_container_width=True)

    opt1, opt2, opt3, opt4, opt5 = st.columns([1, 1, 1, 1, 1.4])
    with opt1:
        deep_maps = st.checkbox("Deep Google Maps Pagination", value=False)
    with opt2:
        only_verified = st.checkbox("Only Leads with Email or Socials", value=False)
    with opt3:
        include_vault = st.checkbox("Merge Leads from Master Vault", value=True)
    with opt4:
        hide_dead = st.checkbox("Hide unreachable websites", value=True)
    with opt5:
        min_score = st.slider("Minimum Confidence Score", 0, 100, 0)

    if run:
        if not industry or not location:
            st.warning("Please select or enter both an industry and a U.S. state or city.")
        else:
            with st.spinner("Searching Overture Maps, Google, NPI and web sources..."):
                cands, state_code, q_count, errs = cached_discovery(industry, location, deep_maps)

            all_sites = [c for c in cands if c.get("Website")]
            with_sites = all_sites[:scan_limit]
            rest = all_sites[scan_limit:]
            no_sites = [c for c in cands if not c.get("Website")]

            enriched = []
            if with_sites:
                bar = st.progress(0, text=f"Found {len(cands):,} businesses. Scanning {len(with_sites):,} websites...")
                enriched = enrich_batch(with_sites, lambda d, t: bar.progress(d / t, text=f"Scanned {d}/{t} websites..."))
                bar.empty()

            for ns in no_sites + rest:
                prep_unscanned(ns)

            final_records = enriched + no_sites + rest
            save_businesses(final_records, state_code=state_code, industry_tag=industry)
            save_people(final_records, state_code=state_code)

            if include_vault:
                loc_key = location.strip().lower()
                is_state = loc_key in STATE_HUBS or len(loc_key) == 2
                city = "" if is_state else location.split(",")[0].strip()
                vault_rows = query_vault(industry_tag=industry, state_code=state_code, location_text=location, city=city)
                seen_sites = {r["Website"] for r in final_records if r.get("Website")}
                seen_keys = {(r.get("Business Name", "").lower(), r.get("Phone", "")) for r in final_records}
                for vr in vault_rows:
                    site = vr.get("Website")
                    key = (vr.get("Business Name", "").lower(), vr.get("Phone", ""))
                    if site:
                        if site in seen_sites:
                            continue
                        seen_sites.add(site)
                    elif key in seen_keys:
                        continue
                    seen_keys.add(key)
                    final_records.append(vr)

            contacts = key_contacts([biz_key(r) for r in final_records])
            for r in final_records:
                c = contacts.get(biz_key(r))
                r["Key Contact"] = f"{c[0]} - {c[1]}" if c else ""
                for k, v in zip(CONTACT_KEYS, c[2:] if c else [""] * len(CONTACT_KEYS)):
                    r[k] = v

            st.session_state["results"] = {
                "records": final_records,
                "industry": industry,
                "location": location,
                "errs": errs,
            }

    res = st.session_state.get("results")
    if res:
        df = make_df(res["records"])
        if only_verified:
            df = df[df["Verified"].isin(["Full Verified", "Email Found", "Socials Found"])]
        if hide_dead:
            df = df[df["Website Status"] != "Unreachable"]
        if min_score > 0:
            df = df[df["Confidence Score"].fillna(0) >= min_score]
        df["_s"] = (df["Key Contact"] != "").astype(int) * 2 + (df["Email"] != "").astype(int)
        df = df.sort_values(["Confidence Score", "_s"], ascending=False, na_position="last", kind="stable").drop(columns="_s")

        if df.empty:
            st.error("No businesses found. Check the warnings below or try a broader keyword.")
        else:
            n_email = int((df["Email"] != "").sum())
            n_social = int(((df["LinkedIn"] != "") | (df["Facebook"] != "") | (df["Instagram"] != "") | (df["Other Socials"] != "")).sum())
            n_phone = int((df["Company Phone"] != "").sum())
            n_conf = int((df["Phone Sources"].astype(str).str.contains(r"\+", regex=True)).sum())
            n_people = int((df["Key Contact"] != "").sum())
            n_opn = int((df["Official Phone"] != "").sum())
            st.success(
                f"Found {len(df):,} businesses for '{res['industry']}' in {res['location']} | "
                f"{n_phone:,} company phones ({n_conf:,} confirmed by 2+ sources) | {n_email:,} emails | "
                f"{n_social:,} with socials | {n_people:,} named officials ({n_opn:,} with a phone)"
            )
            st.dataframe(df, use_container_width=True, hide_index=True)

            out = df.copy()
            out["Company Phone (Dial)"] = out["Company Phone"].map(to_dial)
            out["Official Phone (Dial)"] = out["Official Phone"].map(to_dial)
            safe = "".join(ch if ch.isalnum() else "_" for ch in f"{res['industry']}_{res['location']}").lower()
            st.download_button(
                f"⬇️ Download All {len(out):,} Leads (CSV)",
                out.to_csv(index=False).encode("utf-8"),
                f"{safe}_leads.csv",
                "text/csv",
            )

        if res.get("errs"):
            with st.expander("Discovery warnings"):
                for e in res["errs"]:
                    st.write(e)

except Exception as err:
    st.error(f"Diagnostic Alert ({type(err).__name__}): {err}")
    st.code(traceback.format_exc(), language="python")
