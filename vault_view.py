import pandas as pd
import streamlit as st
from storage import get_conn


@st.cache_data(ttl=300)
def vault_filters():
    conn = get_conn()
    states = [r[0] for r in conn.execute("SELECT DISTINCT state_code FROM businesses WHERE state_code != '' ORDER BY 1")]
    verified = [r[0] for r in conn.execute("SELECT DISTINCT verified FROM businesses WHERE verified != '' ORDER BY 1")]
    raw_tags = [r[0] for r in conn.execute("SELECT DISTINCT industry_tag FROM businesses WHERE industry_tag != ''")]
    p_states = [r[0] for r in conn.execute("SELECT DISTINCT state_code FROM people WHERE state_code != '' ORDER BY 1")]
    conn.close()
    tags = sorted({t.strip() for row in raw_tags for t in row.split(",") if t.strip()})
    return states, verified, tags, p_states


def render_businesses(states, verified, tags):
    a, b, c = st.columns(3)
    state = a.selectbox("State", ["All"] + states, key="b_state")
    industry = b.selectbox("Industry", ["All"] + tags, key="b_ind")
    status = c.selectbox("Status", ["All"] + verified, key="b_status")

    d, e, f, g = st.columns([3, 1, 1, 1])
    text = d.text_input("Search name, website or city", key="b_text")
    need_email = e.checkbox("Has email", key="b_email")
    need_social = f.checkbox("Has socials", key="b_social")
    limit = g.selectbox("Rows", [1000, 5000, 20000, 50000], key="b_limit")

    h, i, j = st.columns([2, 2, 1])
    fresh = h.selectbox("Freshness", ["Any", "Verified in last 30 days", "Verified in last 90 days", "Never verified"], key="b_fresh")
    min_score = i.slider("Minimum confidence score", 0, 100, 0, key="b_score")
    live_only = j.checkbox("Live sites only", key="b_live")

    clauses, params = [], []
    if state != "All":
        clauses.append("state_code = ?")
        params.append(state)
    if industry != "All":
        clauses.append("LOWER(industry_tag) LIKE ?")
        params.append(f"%{industry.lower()}%")
    if status != "All":
        clauses.append("verified = ?")
        params.append(status)
    if text.strip():
        like = f"%{text.strip().lower()}%"
        clauses.append("(LOWER(business_name) LIKE ? OR LOWER(website) LIKE ? OR LOWER(location) LIKE ?)")
        params.extend([like, like, like])
    if need_email:
        clauses.append("email != ''")
    if need_social:
        clauses.append("(linkedin != '' OR facebook != '' OR instagram != '' OR other_socials != '')")
    if fresh == "Verified in last 30 days":
        clauses.append("last_verified >= date('now', '-30 day')")
    elif fresh == "Verified in last 90 days":
        clauses.append("last_verified >= date('now', '-90 day')")
    elif fresh == "Never verified":
        clauses.append("(last_verified IS NULL OR last_verified = '')")
    if min_score > 0:
        clauses.append("COALESCE(accuracy, 0) >= ?")
        params.append(min_score)
    if live_only:
        clauses.append("site_status = 'Live'")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) FROM businesses {where}", params).fetchone()[0]
    df = pd.read_sql_query(
        f"""
        SELECT business_name AS "Business Name", website AS "Website",
               site_status AS "Website Status", phone AS "Company Phone",
               alt_phone AS "Alt Company Phone", phone_sources AS "Phone Sources",
               email AS "Email", email_check AS "Email Check",
               linkedin AS "LinkedIn", facebook AS "Facebook", instagram AS "Instagram",
               other_socials AS "Other Socials", verified AS "Verified",
               accuracy AS "Confidence Score", last_verified AS "Last Verified",
               first_seen AS "First Seen", location AS "Location",
               state_code AS "State", industry_tag AS "Industry"
        FROM businesses {where}
        ORDER BY COALESCE(accuracy, 0) DESC, COALESCE(last_verified, '') DESC
        LIMIT {int(limit)}
        """,
        conn,
        params=params,
    )
    by_state = pd.read_sql_query(
        f"SELECT state_code AS State, COUNT(*) AS Businesses FROM businesses {where} GROUP BY state_code ORDER BY 2 DESC",
        conn,
        params=params,
    )
    conn.close()

    st.write(f"**{total:,}** matching businesses in the vault (showing {len(df):,})")
    st.dataframe(df, use_container_width=True, hide_index=True)
    st.download_button(
        f"⬇️ Download these {len(df):,} rows (CSV)",
        df.to_csv(index=False).encode("utf-8"),
        "vault_businesses.csv",
        "text/csv",
        key="b_dl",
    )
    if st.checkbox("Show counts by state", key="b_chart"):
        st.bar_chart(by_state.set_index("State"))


def render_people(p_states):
    a, b, c, d, e = st.columns([1, 3, 1, 1, 1])
    state = a.selectbox("State", ["All"] + p_states, key="p_state")
    text = b.text_input("Search person, title or business", key="p_text")
    need_email = c.checkbox("Has email", key="p_email")
    need_phone = d.checkbox("Has phone", key="p_phone")
    need_li = e.checkbox("Has LinkedIn", key="p_li")

    f, g = st.columns(2)
    min_conf = f.slider("Minimum confidence", 0, 100, 0, key="p_conf")
    limit = g.selectbox("Rows", [1000, 5000, 20000, 50000], key="p_limit")

    st.markdown("**Find LinkedIn profiles for officials who don't have one**")
    h, i, j = st.columns(3)
    n = h.selectbox("How many to look up", [10, 25, 50, 100], index=1, key="li_n")
    recheck = i.checkbox("Re-check ones already searched", key="li_re")
    go = j.button("Find LinkedIn profiles", key="li_go")
    if go:
        from people_social import lookup_many
        from storage import people_missing_linkedin, save_linkedin_results
        rows = people_missing_linkedin(n, "" if state == "All" else state, recheck)
        if not rows:
            st.info("No officials waiting for a LinkedIn lookup with these settings.")
        else:
            bar = st.progress(0, text="Searching...")
            found, errs = lookup_many(rows, lambda done, tot: bar.progress(done / tot, text=f"Searched {done}/{tot}"))
            bar.empty()
            save_linkedin_results(found)
            hits = sum(1 for v in found.values() if v)
            st.success(f"Searched {len(found)} officials and matched {hits} LinkedIn profiles.")
            for msg in errs[:3]:
                st.warning(msg)

    clauses, params = ["confidence >= ?"], [min_conf]
    if state != "All":
        clauses.append("state_code = ?")
        params.append(state)
    if text.strip():
        like = f"%{text.strip().lower()}%"
        clauses.append("(LOWER(person_name) LIKE ? OR LOWER(title) LIKE ? OR LOWER(business_name) LIKE ?)")
        params.extend([like, like, like])
    if need_email:
        clauses.append("email != ''")
    if need_phone:
        clauses.append("phone != ''")
    if need_li:
        clauses.append("linkedin != ''")
    where = f"WHERE {' AND '.join(clauses)}"

    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) FROM people {where}", params).fetchone()[0]
    df = pd.read_sql_query(
        f"""
        SELECT person_name AS "Person", title AS "Title", business_name AS "Business",
               website AS "Website", email AS "Work Email", phone AS "Official Phone",
               phone_source AS "Official Phone Source", linkedin AS "LinkedIn",
               facebook AS "Facebook", instagram AS "Instagram", confidence AS "Confidence",
               source AS "Source", source_url AS "Source Link", state_code AS "State",
               location AS "Location", updated_at AS "Last Updated"
        FROM people {where}
        ORDER BY confidence DESC, updated_at DESC
        LIMIT {int(limit)}
        """,
        conn,
        params=params,
    )
    conn.close()

    st.write(f"**{total:,}** people / officials match (showing {len(df):,})")
    st.dataframe(df, use_container_width=True, hide_index=True)
    st.download_button(
        f"⬇️ Download these {len(df):,} people (CSV)",
        df.to_csv(index=False).encode("utf-8"),
        "vault_people.csv",
        "text/csv",
        key="p_dl",
    )


def render_cleanup(states, tags):
    st.caption(
        "If a search saved businesses under the wrong industry, clear that tag here. "
        "Rows stay in the vault but stop appearing in that industry's merged results. "
        "Re-run the search afterwards to re-tag the correct ones."
    )
    a, b = st.columns(2)
    tag = a.selectbox("Industry tag to clear", ["Select..."] + tags, key="c_tag")
    state = b.selectbox("State", ["All"] + states, key="c_state")
    drop = st.checkbox("Also delete rows left with no industry tag", key="c_drop")
    ok = st.checkbox("I understand this changes the vault", key="c_ok")
    if st.button("Clear tag", disabled=not (ok and tag != "Select..."), key="c_btn"):
        conn = get_conn()
        sql = "SELECT domain, industry_tag FROM businesses WHERE LOWER(industry_tag) LIKE ?"
        params = [f"%{tag}%"]
        if state != "All":
            sql += " AND state_code = ?"
            params.append(state)
        rows = conn.execute(sql, params).fetchall()
        updates = []
        for dom, tag_str in rows:
            kept = [t for t in (x.strip() for x in tag_str.split(",")) if t and t != tag]
            updates.append((",".join(kept), dom))
        conn.executemany("UPDATE businesses SET industry_tag = ? WHERE domain = ?", updates)
        deleted = 0
        if drop:
            dsql = "DELETE FROM businesses WHERE industry_tag = ''"
            dparams = []
            if state != "All":
                dsql += " AND state_code = ?"
                dparams.append(state)
            deleted = conn.execute(dsql, dparams).rowcount
        conn.commit()
        conn.close()
        vault_filters.clear()
        st.success(f"Cleared the tag on {len(updates):,} rows. Deleted {deleted:,} untagged rows.")


def render_vault_browser():
    with st.expander("📂 Browse Master Vault (all saved data)"):
        states, verified, tags, p_states = vault_filters()
        t1, t2, t3 = st.tabs(["Businesses", "People / Officials", "Fix wrong industry tags"])
        with t1:
            render_businesses(states, verified, tags)
        with t2:
            render_people(p_states)
        with t3:
            render_cleanup(states, tags)
