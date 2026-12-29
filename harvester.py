import random
import time
from states import STATE_HUBS
from industries import INDUSTRY_TAXONOMY
from discovery import run_full_discovery
from verifier import enrich_batch
from checks import prep_unscanned
from storage import save_businesses, save_people, stale_businesses, vault_stats, people_stats
from social_finder import backfill


def harvest_cycle(batches=1):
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


def refresh_stale(minutes=20, chunk=500):
    deadline = time.time() + minutes * 60
    total = live = dead = socials = 0
    while time.time() < deadline:
        rows = stale_businesses(chunk)
        if not rows:
            print("Nothing left to refresh.")
            break
        enriched = enrich_batch(rows)
        save_businesses(enriched)
        save_people(enriched)
        total += len(enriched)
        live += sum(1 for r in enriched if r.get("Website Status") == "Live")
        dead += sum(1 for r in enriched if r.get("Website Status") == "Unreachable")
        socials += sum(1 for r in enriched if r.get("LinkedIn") or r.get("Facebook") or r.get("Instagram") or r.get("Other Socials"))
        print(f"  refreshed {total} so far | live {live} | unreachable {dead} | with socials {socials}")
    print(f"Backlog pass done: {total} businesses re-verified.")


def social_pass(minutes=12, chunk=40):
    deadline = time.time() + minutes * 60
    checked = found = 0
    while time.time() < deadline:
        s = backfill(chunk)
        checked += s["checked"]
        found += s["found"]
        for e in s["errors"]:
            print(f"  social search warning: {e}")
        if not s["checked"]:
            break
    print(f"Social search pass: checked {checked} businesses, found profiles for {found}.")


if __name__ == "__main__":
    harvest_cycle(batches=1)
    refresh_stale(minutes=20)
    social_pass(minutes=12)
    total, socials, emails = vault_stats()
    p_total, _ = people_stats()
    print(f"Vault -> Businesses: {total:,} | Socials: {socials:,} | Emails: {emails:,} | People: {p_total:,}")
