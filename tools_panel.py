import streamlit as st
from social_finder import diagnose, backfill


def render_tools():
    with st.expander("🛠 Tools: test a website · find missing company social profiles"):
        t1, t2 = st.tabs(["Test one website", "Find missing company social profiles"])
        with t1:
            st.caption("Paste any business website to see exactly what the scanner finds on it.")
            url = st.text_input("Website to test", placeholder="example.com", key="dx_url")
            if st.button("Test website", key="dx_btn") and url.strip():
                st.json(diagnose(url))
        with t2:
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
