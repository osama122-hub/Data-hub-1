import random
from states import STATE_HUBS
from industries import INDUSTRY_TAXONOMY
from discovery import run_full_discovery
from verifier import enrich_batch
from checks import prep_unscanned
from storage import save_businesses, save_people, stale_businesses, vault_stats, people_stats


def harvest_cycle(batches=2):
    all_states = list(STATE_HUBS.keys())
    all_industries = list(INDUSTRY_TAXONOMY.keys())

    for i in range(batches):
        state = random.choice(all_states).title()
        industry = random.choice(all_industries).title()
        print(f"[Batch {i + 1}/{batches}] Harvesting {industry} in {state}...")

        cands, state_code, _, errs = run_full_discovery(industry, state, deep_places=False)
        for e in errs:
            print(f"  warning: {e}")
        with_sites = [c for c in cands if c.get("Website")][:400]
        no_sites = [c for c in cands if not c.get("Website")]

        enriched = enrich_batch(with_sites) if with_sites else []
        for ns in no_sites:
            prep_unscanned(ns)

        records = enriched + no_sites
        saved = save_businesses(records, state_code=state_code, industry_tag=industry)
        people = save_people(records, state_code=state_code)
        print(f"  saved {saved} businesses and {people} people")


def refresh_stale(n=600):
    rows = stale_businesses(n)
    if not rows:
        print("Nothing to refresh.")
        return
    print(f"Re-verifying the {len(rows)} oldest-verified businesses...")
    enriched = enrich_batch(rows)
    save_businesses(enriched)
    save_people(enriched)
    live = sum(1 for r in enriched if r.get("Website Status") == "Live")
    dead = sum(1 for r in enriched if r.get("Website Status") == "Unreachable")
    print(f"  live: {live} | unreachable: {dead} | blocked/other: {len(enriched) - live - dead}")


if __name__ == "__main__":
    harvest_cycle(batches=2)
    refresh_stale(600)
    total, socials, emails = vault_stats()
    p_total, _ = people_stats()
    print(f"Vault -> Businesses: {total:,} | Socials: {socials:,} | Emails: {emails:,} | People: {p_total:,}")
