import re
import sqlite3
from datetime import datetime
from urllib.parse import urlparse

DB_PATH = "leads_vault.db"

BIZ_COLS = [
    "domain", "business_name", "website", "email", "phone", "alt_phone", "phone_sources",
    "linkedin", "facebook", "instagram", "other_socials", "verified", "location",
    "state_code", "industry_tag", "updated_at", "first_seen", "last_verified",
    "site_status", "accuracy", "email_check",
]
SCAN_FIELDS = ["email", "phone", "linkedin", "facebook", "instagram", "other_socials"]
WHOLESALE = ["alt_phone", "phone_sources", "email_check", "accuracy"]


def build_upsert():
    sets = [
        "business_name = COALESCE(NULLIF(excluded.business_name, ''), businesses.business_name)",
        "website = COALESCE(NULLIF(excluded.website, ''), businesses.website)",
        "verified = CASE WHEN excluded.verified IN ('', 'Not Scanned') THEN COALESCE(businesses.verified, excluded.verified) ELSE excluded.verified END",
        "state_code = COALESCE(NULLIF(excluded.state_code, ''), businesses.state_code)",
        "industry_tag = CASE WHEN instr(businesses.industry_tag, excluded.industry_tag) > 0 THEN businesses.industry_tag ELSE trim(businesses.industry_tag || ',' || excluded.industry_tag, ',') END",
        "first_seen = COALESCE(businesses.first_seen, excluded.first_seen)",
        "last_verified = COALESCE(NULLIF(excluded.last_verified, ''), businesses.last_verified)",
        "site_status = COALESCE(NULLIF(excluded.site_status, ''), businesses.site_status)",
        "updated_at = excluded.updated_at",
    ]
    for f in SCAN_FIELDS:
        sets.append(
            f"{f} = CASE WHEN excluded.last_verified != '' "
            f"THEN COALESCE(NULLIF(excluded.{f}, ''), businesses.{f}) "
            f"ELSE COALESCE(NULLIF(businesses.{f}, ''), excluded.{f}) END"
        )
    for f in WHOLESALE:
        sets.append(
            f"{f} = CASE WHEN excluded.last_verified != '' THEN excluded.{f} "
            f"ELSE COALESCE(businesses.{f}, excluded.{f}) END"
        )
    marks = ", ".join("?" * len(BIZ_COLS))
    return (
        f"INSERT INTO businesses ({', '.join(BIZ_COLS)}) VALUES ({marks}) "
        f"ON CONFLICT(domain) DO UPDATE SET {', '.join(sets)}"
    )


UPSERT = build_upsert()

PEOPLE_UPSERT = """
    INSERT INTO people (
        pkey, biz_key, business_name, website, person_name, title, email, email_status,
        linkedin, facebook, instagram, phone, phone_source, source, source_url,
        confidence, state_code, location, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(pkey) DO UPDATE SET
        title = COALESCE(NULLIF(excluded.title, ''), people.title),
        email = COALESCE(NULLIF(excluded.email, ''), people.email),
        email_status = COALESCE(NULLIF(excluded.email_status, ''), people.email_status),
        linkedin = COALESCE(NULLIF(excluded.linkedin, ''), people.linkedin),
        facebook = COALESCE(NULLIF(excluded.facebook, ''), people.facebook),
        instagram = COALESCE(NULLIF(excluded.instagram, ''), people.instagram),
        phone = CASE WHEN COALESCE(people.phone, '') = '' THEN excluded.phone ELSE people.phone END,
        phone_source = CASE WHEN COALESCE(people.phone, '') = '' THEN excluded.phone_source ELSE people.phone_source END,
        source_url = COALESCE(NULLIF(excluded.source_url, ''), people.source_url),
        confidence = MIN(100, MAX(people.confidence, excluded.confidence)
            + CASE WHEN instr(people.source, excluded.source) > 0 THEN 0 ELSE 10 END),
        source = CASE
            WHEN instr(people.source, excluded.source) > 0 THEN people.source
            ELSE people.source || ' + ' || excluded.source
        END,
        updated_at = excluded.updated_at
"""


def add_missing_columns(conn, table, cols):
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    for name, typ in cols:
        if name not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS businesses (
            domain TEXT PRIMARY KEY,
            business_name TEXT,
            website TEXT,
            email TEXT,
            phone TEXT,
            linkedin TEXT,
            facebook TEXT,
            instagram TEXT,
            other_socials TEXT,
            verified TEXT,
            location TEXT,
            state_code TEXT,
            industry_tag TEXT,
            updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS people (
            pkey TEXT PRIMARY KEY,
            biz_key TEXT,
            business_name TEXT,
            website TEXT,
            person_name TEXT,
            title TEXT,
            email TEXT,
            email_status TEXT,
            linkedin TEXT,
            phone TEXT,
            source TEXT,
            source_url TEXT,
            confidence INTEGER,
            state_code TEXT,
            location TEXT,
            updated_at TEXT
        )
    """)
    add_missing_columns(conn, "businesses", [
        ("alt_phone", "TEXT"), ("phone_sources", "TEXT"), ("first_seen", "TEXT"),
        ("last_verified", "TEXT"), ("site_status", "TEXT"), ("accuracy", "INTEGER"),
        ("email_check", "TEXT"),
    ])
    add_missing_columns(conn, "people", [
        ("facebook", "TEXT"), ("instagram", "TEXT"), ("phone_source", "TEXT"),
        ("li_checked", "INTEGER DEFAULT 0"),
    ])
    conn.execute("CREATE INDEX IF NOT EXISTS idx_state ON businesses(state_code)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_people_state ON people(state_code)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_people_biz ON people(biz_key)")
    conn.commit()
    return conn


def root_domain(url):
    try:
        netloc = urlparse(str(url)).netloc.lower().strip()
        return netloc[4:] if netloc.startswith("www.") else netloc
    except Exception:
        return ""


def biz_key(r):
    dom = root_domain(r.get("Website", ""))
    if dom:
        return dom
    nk = re.sub(r"[^a-z0-9]", "", str(r.get("Business Name", "")).lower())
    return f"npi_{nk}_{str(r.get('Location', ''))[:40]}"


def save_businesses(records, state_code="", industry_tag=""):
    if not records:
        return 0
    now = datetime.utcnow().isoformat()
    today = now[:10]
    tag = industry_tag.lower().strip()
    rows = []
    for r in records:
        score = r.get("Confidence Score")
        rows.append((
            biz_key(r), r.get("Business Name", ""), r.get("Website", ""), r.get("Email", ""),
            r.get("Phone", ""), r.get("Alt Phone", ""), r.get("Phone Sources", ""),
            r.get("LinkedIn", ""), r.get("Facebook", ""), r.get("Instagram", ""),
            r.get("Other Socials", ""), r.get("Verified", ""), r.get("Location", ""),
            r.get("_state") or state_code, tag, now, today,
            r.get("Last Verified", ""), r.get("Website Status", ""),
            int(score) if str(score).isdigit() else None, r.get("Email Check", ""),
        ))
    conn = get_conn()
    conn.executemany(UPSERT, rows)
    conn.commit()
    conn.close()
    return len(rows)


def vault_lookup(keys):
    cols = [
        "business_name", "website", "email", "phone", "alt_phone", "phone_sources",
        "linkedin", "facebook", "instagram", "other_socials", "verified", "location",
        "site_status", "last_verified", "accuracy", "email_check",
    ]
    names = [
        "Business Name", "Website", "Email", "Phone", "Alt Phone", "Phone Sources",
        "LinkedIn", "Facebook", "Instagram", "Other Socials", "Verified", "Location",
        "Website Status", "Last Verified", "Confidence Score", "Email Check",
    ]
    out = {}
    keys = list(dict.fromkeys(keys))
    conn = get_conn()
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        marks = ",".join("?" * len(chunk))
        cur = conn.execute(f"SELECT domain, {', '.join(cols)} FROM businesses WHERE domain IN ({marks})", chunk)
        for row in cur:
            out[row[0]] = dict(zip(names, [x if x is not None else "" for x in row[1:]]))
    conn.close()
    return out


def stale_businesses(limit=600):
    conn = get_conn()
    rows = conn.execute(
        """
        SELECT business_name, website, email, phone, phone_sources, linkedin, facebook,
               instagram, other_socials, location, state_code
        FROM businesses
        WHERE website IS NOT NULL AND website != ''
        ORDER BY COALESCE(last_verified, '') ASC, updated_at ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    conn.close()
    keys = ["Business Name", "Website", "Email", "Phone", "Phone Sources", "LinkedIn", "Facebook", "Instagram", "Other Socials", "Location", "_state"]
    return [dict(zip(keys, [x or "" for x in row])) for row in rows]


def save_people(records, state_code=""):
    now = datetime.utcnow().isoformat()
    rows = []
    for r in records:
        people = r.get("_people") or []
        if not people:
            continue
        key = biz_key(r)
        st_code = r.get("_state") or state_code
        for p in people:
            name = str(p.get("name", "")).strip()
            nk = re.sub(r"[^a-z]", "", name.lower())
            if not nk:
                continue
            email = str(p.get("email", "")).lower().strip()
            phone = p.get("phone", "")
            rows.append((
                f"{key}|{nk}", key, r.get("Business Name", ""), r.get("Website", ""),
                name, p.get("title", ""), email, "Found on site" if email else "",
                p.get("linkedin", ""), p.get("facebook", ""), p.get("instagram", ""),
                phone, (p.get("phone_source") or p.get("source", "")) if phone else "",
                p.get("source", ""), p.get("source_url", ""), int(p.get("confidence", 50)),
                st_code, r.get("Location", ""), now,
            ))
    if not rows:
        return 0
    conn = get_conn()
    conn.executemany(PEOPLE_UPSERT, rows)
    conn.commit()
    conn.close()
    return len(rows)


def key_contacts(keys):
    out = {}
    keys = list(dict.fromkeys(keys))
    conn = get_conn()
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        marks = ",".join("?" * len(chunk))
        cur = conn.execute(
            f"""
            SELECT biz_key, person_name, title, email, linkedin, facebook, instagram, phone, phone_source
            FROM people WHERE biz_key IN ({marks}) ORDER BY confidence DESC
            """,
            chunk,
        )
        for row in cur:
            out.setdefault(row[0], tuple(x or "" for x in row[1:]))
    conn.close()
    return out


def people_missing_linkedin(limit=50, state="", recheck=False):
    clauses, params = ["(linkedin IS NULL OR linkedin = '')"], []
    if not recheck:
        clauses.append("COALESCE(li_checked, 0) = 0")
    if state:
        clauses.append("state_code = ?")
        params.append(state)
    params.append(int(limit))
    conn = get_conn()
    rows = conn.execute(
        f"SELECT pkey, person_name, business_name, location FROM people WHERE {' AND '.join(clauses)} ORDER BY confidence DESC LIMIT ?",
        params,
    ).fetchall()
    conn.close()
    return [{"pkey": a, "person_name": b or "", "business_name": c or "", "location": d or ""} for a, b, c, d in rows]


def save_linkedin_results(found):
    now = datetime.utcnow().isoformat()
    conn = get_conn()
    for pkey, url in found.items():
        if url:
            conn.execute(
                "UPDATE people SET linkedin = ?, li_checked = 1, confidence = MIN(100, confidence + 10), "
                "source = source || ' + LinkedIn search', updated_at = ? WHERE pkey = ?",
                (url, now, pkey),
            )
        else:
            conn.execute("UPDATE people SET li_checked = 1 WHERE pkey = ?", (pkey,))
    conn.commit()
    conn.close()


def query_vault(industry_tag="", state_code="", location_text="", city=""):
    conn = get_conn()
    clauses, params = [], []
    if industry_tag:
        clauses.append("LOWER(industry_tag) LIKE ?")
        params.append(f"%{industry_tag.lower().strip()}%")
    if state_code:
        clauses.append("UPPER(state_code) = ?")
        params.append(state_code.upper())
    if city:
        clauses.append("LOWER(location) LIKE ?")
        params.append(f"%{city.lower().strip()}%")
    elif location_text and not state_code:
        clauses.append("LOWER(location) LIKE ?")
        params.append(f"%{location_text.lower().strip()}%")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cur = conn.execute(f"""
        SELECT business_name, website, email, phone, alt_phone, phone_sources, linkedin,
               facebook, instagram, other_socials, verified, location, site_status,
               last_verified, accuracy, email_check
        FROM businesses
        {where_sql}
        ORDER BY COALESCE(accuracy, 0) DESC
        LIMIT 50000
    """, params)
    rows = cur.fetchall()
    conn.close()
    cols = [
        "Business Name", "Website", "Email", "Phone", "Alt Phone", "Phone Sources", "LinkedIn",
        "Facebook", "Instagram", "Other Socials", "Verified", "Location", "Website Status",
        "Last Verified", "Confidence Score", "Email Check",
    ]
    return [dict(zip(cols, [x if x is not None else "" for x in row])) for row in rows]


def vault_stats():
    conn = get_conn()
    total = conn.execute("SELECT COUNT(*) FROM businesses").fetchone()[0]
    social = conn.execute("SELECT COUNT(*) FROM businesses WHERE linkedin != '' OR facebook != '' OR instagram != '' OR other_socials != ''").fetchone()[0]
    email = conn.execute("SELECT COUNT(*) FROM businesses WHERE email != ''").fetchone()[0]
    conn.close()
    return total, social, email


def people_stats():
    conn = get_conn()
    total = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    with_email = conn.execute("SELECT COUNT(*) FROM people WHERE email != ''").fetchone()[0]
    conn.close()
    return total, with_email
