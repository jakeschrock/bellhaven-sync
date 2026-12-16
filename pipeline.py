"""
pipeline.py - the daily job. READ-ONLY: it never writes to the CRM.

  1. Scrape the website and read the CRM.
  2. Link each website location to its CRM account(s).
  3. Turn every difference into a "proposal" with its evidence.
  4. Drop proposals a human already approved or rejected (data/decisions.json).
     Changes already made in the CRM don't come back either, because
     proposals are always computed from the CRM's current data.
  5. Save the list to data/proposals.json for the review app.

Run:  ./run.sh pipeline.py
"""
import json
import os
from collections import Counter
from datetime import datetime, timezone

import crm
import scrape
from match import (crm_care_types, digits, find_candidates, has_money, how_it_matches, is_po_box,
                   is_resolved, name_similarity, pick_survivor, street_key)

PARENT_COMPANY = "Bellhaven Senior Living"
# Status to give Bellhaven accounts that vanished from the website (with no new owner found).
GONE_STATUS = "Needs Review"

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
PROPOSALS_FILE = os.path.join(DATA_DIR, "proposals.json")
DECISIONS_FILE = os.path.join(DATA_DIR, "decisions.json")

TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")


def load_decisions():
    if os.path.exists(DECISIONS_FILE):
        with open(DECISIONS_FILE) as f:
            return json.load(f)
    return {}


def add_note(acct, text):
    """Append to the account's existing note instead of overwriting it."""
    text = f"[Website sync {TODAY}] {text}"
    return f"{acct['note']} | {text}" if acct["note"] else text


def new_account_fields(loc, parent_id, note):
    """CRM fields for a brand-new account, taken from the website."""
    return {
        "name": loc["name"], "parent_id": parent_id,
        "billing_street": loc["street"], "billing_city": loc["city"],
        "billing_state": loc["state"], "billing_zip": loc["zip"],
        "care_type": crm_care_types(loc)[0], "phone": loc["phone"],
        "status": "Active", "note": note,
    }


def proposal(pid, ptype, title, evidence, actions=None, expect=None, sop=None, location=None, account=None,
             requires=None):
    return {
        "id": pid, "type": ptype, "title": title, "evidence": evidence, "sop": sop,
        "actions": actions or [],        # the exact API calls Approve will make
        "expect": expect or {},          # CRM values that must still be true when approving
        "flag_only": not actions,        # flags have no write, a human has to look
        "requires": requires or [],      # proposals that must be approved before this one
        "location": location, "account": account,
    }


def account_summary(a):
    return {k: a[k] for k in ("account_id", "name", "parent_name", "billing_street", "billing_city",
                              "billing_state", "billing_zip", "care_type", "status",
                              "lifetime_revenue", "outstanding_ar", "phone")}


def evidence_for(loc, acct, reason, contacts):
    admins = [c["name"] for c in contacts if c["account_id"] == acct["account_id"] and c["is_active"]]
    lines = [
        f"Matched by: {reason}",
        f"Website: {loc['name']} | {loc['street']}, {loc['city']}, {loc['state']} {loc['zip']} | "
        f"{', '.join(loc['care_offerings'])} | {loc['phone']}",
        f"CRM: {acct['name']} | {acct['billing_street']}, {acct['billing_city']}, {acct['billing_state']} "
        f"{acct['billing_zip']} | {acct['care_type']} | {acct['phone']} | parent: {acct['parent_name'] or '(none)'}",
        f"Name similarity: {name_similarity(loc['name'], acct['name'])}",
        f"Phone matches: {'yes' if digits(loc['phone']) == digits(acct['phone']) else 'no'}",
        f"Website administrator '{loc['administrator']}' is a contact on this account: "
        f"{'yes' if loc['administrator'] in admins else 'no'}",
        f"Lifetime revenue ${acct['lifetime_revenue']:,} | Outstanding AR ${acct['outstanding_ar']:,}",
    ]
    return lines


def build_proposals(locations, accounts, contacts, rejected=()):
    by_id = {a["account_id"]: a for a in accounts}
    bellhaven = next(a for a in accounts if not a["parent_id"] and a["name"].startswith(PARENT_COMPANY))
    bh_id = bellhaven["account_id"]
    contact_counts = Counter(c["account_id"] for c in contacts if c["is_active"])

    candidates = {loc["slug"]: find_candidates(loc, accounts) for loc in locations}
    matched_ids = {a["account_id"] for cands in candidates.values() for a, _ in cands}
    # "Acquired companies" = other parents with any account at a website location's address. Resolved accounts
    # (duplicates, change of ownership) count too, or a parent stops looking acquired once its children are resolved.
    acquired = {a["parent_id"] for a in accounts if a["parent_id"] not in ("", bh_id)
                and any(how_it_matches(loc, a) for loc in locations)}

    proposals, location_rows = [], []
    # Old accounts on the SOP "new account" route: the ONLY allowed change is chow_current_account.
    sop_locked = set()

    for loc in locations:
        cands = candidates[loc["slug"]]
        loc_short = {k: loc[k] for k in ("name", "street", "city", "state", "zip", "care_offerings", "url")}

        # ---- No CRM account: create one ----
        if not cands:
            ev = ["No live CRM account found at this address (zip + street, or city + street)."]
            for a in accounts:
                if a["billing_city"].lower() == loc["city"].lower() and a["billing_state"] == loc["state"]:
                    ev.append(f"Same city, NOT matched (different street): {a['name']} at {a['billing_street']}")
                elif name_similarity(a["name"], loc["name"]) >= 0.8:
                    ev.append(f"Similar name elsewhere, NOT matched: {a['name']} in {a['billing_city']}, {a['billing_state']}")
            fields = new_account_fields(loc, bh_id, "Created from Bellhaven website listing")
            proposals.append(proposal(
                f"create:{loc['slug']}", "create_account", f"Create new account: {loc['name']}", ev,
                actions=[{"method": "POST", "body": fields}], location=loc_short))
            location_rows.append({"location": loc["name"], "bucket": "new (no CRM account)", "account_id": ""})
            continue

        # ---- Pick the copy to keep ----
        survivor, ranking = pick_survivor(loc, cands, bh_id, acquired, contact_counts)
        reason = dict((a["account_id"], r) for a, r in cands)[survivor["account_id"]]
        ev = evidence_for(loc, survivor, reason, contacts)
        if len(cands) > 1:
            ev += ["Several CRM copies found. Ranking (best first):"] + ["  " + r for r in ranking]
        sid, s_short = survivor["account_id"], account_summary(survivor)
        bucket = "confident match"
        chow_path = False

        # ---- Wrong parent: apply the required SOP ----
        if survivor["parent_id"] != bh_id:
            bucket = "wrong parent"
            money = survivor["lifetime_revenue"] > 0 and survivor["outstanding_ar"] > 0
            sop_text = (f"Lifetime revenue = ${survivor['lifetime_revenue']:,}, outstanding AR = "
                        f"${survivor['outstanding_ar']:,}. ")
            if money:
                chow_path = True
                sop_locked.add(sid)
                sop_text += ("BOTH are > 0, so per SOP the old account is NOT re-parented and is left as is. "
                             "A new account is created under Bellhaven and the old account's "
                             "chow_current_account is set to the new account's id.")
                fields = new_account_fields(loc, bh_id, f"Created for change of ownership from account {sid}")
                proposals.append(proposal(
                    f"chow:{sid}", "change_of_ownership",
                    f"Change of ownership: new Bellhaven account for {loc['name']} (old: {survivor['name']})",
                    ev, sop=sop_text,
                    actions=[{"method": "POST", "body": fields, "save_id_as": "new_id"},
                             {"method": "PATCH", "account_id": sid, "body": {"chow_current_account": "{new_id}"}}],
                    expect={sid: {"parent_id": survivor["parent_id"], "chow_current_account": ""}},
                    location=loc_short, account=s_short))
            else:
                sop_text += "Not both > 0, so per SOP the existing account is re-parented directly."
                proposals.append(proposal(
                    f"reparent:{sid}", "reparent",
                    f"Move {survivor['name']} from '{survivor['parent_name'] or '(no parent)'}' to Bellhaven",
                    ev, sop=sop_text,
                    actions=[{"method": "PATCH", "account_id": sid, "body": {
                        "parent_id": bh_id,
                        "note": add_note(survivor, f"Re-parented from '{survivor['parent_name'] or 'none'}' "
                                                   f"to Bellhaven (listed on Bellhaven website)")}}],
                    expect={sid: {"parent_id": survivor["parent_id"]}},
                    location=loc_short, account=s_short))

        # ---- Field fixes on the kept account (skipped on the SOP path: old account stays as is) ----
        if not chow_path:
            if survivor["name"] != loc["name"]:
                sim = name_similarity(survivor["name"], loc["name"])
                kind = "Outdated name" if sim < 0.75 else "Name spelling"
                proposals.append(proposal(
                    f"rename:{sid}:{loc['name']}", "rename",
                    f"{kind}: '{survivor['name']}' -> '{loc['name']}'", ev,
                    actions=[{"method": "PATCH", "account_id": sid, "body": {"name": loc["name"]}}],
                    expect={sid: {"name": survivor["name"]}}, location=loc_short, account=s_short))
                if kind == "Outdated name" and bucket == "confident match":
                    bucket = "needs fix (outdated name)"

            fix = {}
            if survivor["billing_zip"].strip()[:5] != loc["zip"]:
                fix["billing_zip"] = loc["zip"]
            if is_po_box(survivor["billing_street"]) or street_key(survivor["billing_street"]) != street_key(loc["street"]):
                fix["billing_street"] = loc["street"]
            if survivor["billing_city"].lower() != loc["city"].lower():
                fix["billing_city"] = loc["city"]
            if fix:
                proposals.append(proposal(
                    f"fix_address:{sid}:{loc['street']} {loc['zip']}", "fix_address",
                    f"Fix address of {survivor['name']}: " + ", ".join(f"{k} -> {v}" for k, v in fix.items()), ev,
                    actions=[{"method": "PATCH", "account_id": sid, "body": fix}],
                    expect={sid: {k: survivor[k] for k in fix}}, location=loc_short, account=s_short))

            site_care = crm_care_types(loc)
            if survivor["care_type"] not in site_care:
                proposals.append(proposal(
                    f"care_type:{sid}:{site_care[0]}", "fix_care_type",
                    f"Care type of {survivor['name']}: '{survivor['care_type']}' -> '{site_care[0]}'",
                    ev + [f"Website offerings in CRM wording: {', '.join(site_care)}"],
                    actions=[{"method": "PATCH", "account_id": sid, "body": {"care_type": site_care[0]}}],
                    expect={sid: {"care_type": survivor["care_type"]}}, location=loc_short, account=s_short))

        # ---- Extra copies: mark as duplicates (or flag if they carry money) ----
        for acct, r in cands:
            if acct["account_id"] == sid:
                continue
            aid = acct["account_id"]
            dup_ev = [f"Same facility as kept account {survivor['name']} ({sid}); matched by {r}",
                      f"This copy: {acct['name']} | {acct['billing_street']}, {acct['billing_city']} "
                      f"{acct['billing_zip']} | parent: {acct['parent_name'] or '(none)'} | "
                      f"revenue ${acct['lifetime_revenue']:,} | AR ${acct['outstanding_ar']:,} | "
                      f"{contact_counts.get(aid, 0)} contact(s) (contacts are not moved)"] + \
                     ["Ranking (best first):"] + ["  " + x for x in ranking]
            if has_money(acct):
                proposals.append(proposal(
                    f"flag_duplicate_with_money:{aid}", "flag", f"FLAG: duplicate {acct['name']} has revenue/AR - "
                    "not auto-proposed, needs a human decision", dup_ev, location=loc_short, account=account_summary(acct)))
            else:
                proposals.append(proposal(
                    f"duplicate:{aid}", "duplicate",
                    f"Mark {acct['name']} ({aid}) as duplicate of {survivor['name']} ({sid}) and set Inactive", dup_ev,
                    actions=[{"method": "PATCH", "account_id": aid, "body": {
                        "duplicate_of_account": sid, "status": "Inactive",
                        "note": add_note(acct, f"Duplicate of {sid} ({survivor['name']})")}}],
                    expect={aid: {"duplicate_of_account": ""}}, location=loc_short, account=account_summary(acct)))
            if bucket == "confident match":
                bucket = "needs fix (duplicates)"

        if bucket == "confident match" and any(p["account"] and p["account"]["account_id"] == sid
                                                and p["type"] != "flag" for p in proposals):
            bucket = "confident match (tidy-up only)"
        location_rows.append({"location": loc["name"], "bucket": bucket, "account_id": sid})

    # ---- Bellhaven accounts that are no longer on the website ----
    for acct in accounts:
        if acct["parent_id"] != bh_id or acct["account_id"] in matched_ids or is_resolved(acct):
            continue
        if acct["status"] == "Inactive":
            continue
        aid = acct["account_id"]
        ev = [f"Under Bellhaven in the CRM but not listed anywhere on the website.",
              f"CRM: {acct['name']} | {acct['billing_street']}, {acct['billing_city']}, {acct['billing_state']} "
              f"{acct['billing_zip']} | revenue ${acct['lifetime_revenue']:,} | AR ${acct['outstanding_ar']:,}"]
        # Is another company's account at the same address? Then it was probably sold to them.
        buyers = [b for b in accounts if b["account_id"] != aid and not is_resolved(b)
                  and b["parent_id"] != bh_id and street_key(b["billing_street"])
                  and street_key(b["billing_street"]) == street_key(acct["billing_street"])
                  and b["billing_zip"] == acct["billing_zip"]]
        if len(buyers) == 1:
            buyer = buyers[0]
            ev.append(f"Another company's account is at the same address: {buyer['name']} ({buyer['account_id']}) "
                      f"under '{buyer['parent_name'] or '(no parent)'}' -> facility likely changed ownership.")
            proposals.append(proposal(
                f"link_sold:{aid}:{buyer['account_id']}", "link_new_owner",
                f"{acct['name']} left Bellhaven: link to new owner's account {buyer['name']}", ev,
                sop="Old account is left exactly as it is: the ONLY change is chow_current_account.",
                actions=[{"method": "PATCH", "account_id": aid,
                          "body": {"chow_current_account": buyer["account_id"]}}],
                expect={aid: {"chow_current_account": ""}}, account=account_summary(acct)))
            sop_locked.add(aid)
        elif GONE_STATUS and acct["status"] != GONE_STATUS:
            proposals.append(proposal(
                f"gone:{aid}", "gone_from_website", f"{acct['name']} is no longer on the website: set {GONE_STATUS}", ev,
                actions=[{"method": "PATCH", "account_id": aid, "body": {
                    "status": GONE_STATUS, "note": add_note(acct, "Not listed on Bellhaven website")}}],
                expect={aid: {"status": acct["status"]}}, account=account_summary(acct)))
        elif not GONE_STATUS:
            proposals.append(proposal(
                f"flag_gone:{aid}", "flag", f"FLAG: {acct['name']} is no longer on the website (status change on hold)",
                ev + ["No write proposed: waiting on a decision about which status to use."],
                account=account_summary(acct)))
        location_rows.append({"location": f"(CRM only) {acct['name']}", "bucket": "gone from website", "account_id": aid})

    # ---- Acquired parent companies with no live facility left under them ----
    # Look at each child as it WILL be once the open (not rejected) proposals are approved.
    status_keys = {"parent_id", "status", "duplicate_of_account", "chow_current_account"}
    pending = [p for p in proposals if p["actions"] and p["id"] not in rejected]
    for parent_id in sorted(acquired):
        parent = by_id[parent_id]
        children = [a for a in accounts if a["parent_id"] == parent_id]
        if parent["status"] == "Inactive" or not children:
            continue
        ev, requires, all_closed = [], [], True
        for child in children:
            future, needed = dict(child), []
            for p in pending:
                for step in p["actions"]:
                    if step.get("account_id") == child["account_id"] and status_keys & step["body"].keys():
                        future.update(step["body"])
                        needed.append(p["id"])
            if future["parent_id"] != parent_id:
                state = "moves to another parent"
            elif future["status"] == "Inactive" or future["duplicate_of_account"]:
                state = "inactive / duplicate"
            elif future["chow_current_account"] and not future["outstanding_ar"]:
                state = "linked to new owner, nothing owed"
            else:
                all_closed = False
                state = ("STILL LIVE: linked to new owner but ${:,} still owed".format(future["outstanding_ar"])
                         if future["chow_current_account"] else "STILL LIVE")
            ev.append(f"Child {child['name']} ({child['account_id']}): {state}")
            requires += needed
        if not all_closed:
            continue
        ev = [f"{parent['name']} is a company whose facilities now appear on Bellhaven's website.",
              ("Once the proposals listed under 'Approve these first' are approved, none of its accounts is live any more:"
               if requires else "None of its accounts is live any more:")] + ev + \
             [f"Parent revenue ${parent['lifetime_revenue']:,} | AR ${parent['outstanding_ar']:,}"]
        pid = f"retire_parent:{parent_id}"
        if has_money(parent):
            proposals.append(proposal(f"flag_{pid}", "flag", f"FLAG: {parent['name']} has no live facilities "
                                      "but carries revenue/AR", ev, account=account_summary(parent)))
            continue
        proposals.append(proposal(
            pid, "retire_parent", f"Set parent company {parent['name']} Inactive: no live facilities left", ev,
            actions=[{"method": "PATCH", "account_id": parent_id, "body": {
                "status": "Inactive",
                "note": add_note(parent, f"All facilities moved to {PARENT_COMPANY} or closed out "
                                         "(inactive, duplicate or linked to new owner)")}}],
            expect={parent_id: {"status": parent["status"]}}, requires=sorted(set(requires)),
            account=account_summary(parent)))

    # Safety net: drop anything else that would touch an SOP-locked old account.
    proposals = [p for p in proposals if p["type"] in ("change_of_ownership", "link_new_owner")
                 or not any(a.get("account_id") in sop_locked for a in p["actions"])]
    return proposals, location_rows


def main():
    print("Scraping website...")
    locations = scrape.scrape_locations()
    print(f"  {len(locations)} locations")
    print("Reading CRM (read-only)...")
    accounts, contacts = crm.get_accounts(), crm.get_contacts()
    print(f"  {len(accounts)} accounts, {len(contacts)} contacts")

    decisions = load_decisions()
    rejected = {pid for pid, d in decisions.items() if d["decision"] == "rejected"}
    proposals, location_rows = build_proposals(locations, accounts, contacts, rejected)

    already_decided = [p for p in proposals if p["id"] in decisions]
    proposals = [p for p in proposals if p["id"] not in decisions]

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(PROPOSALS_FILE, "w") as f:
        json.dump({"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "locations": location_rows, "proposals": proposals}, f, indent=2)

    print("\nLocations by bucket:")
    for bucket, n in Counter(r["bucket"] for r in location_rows).most_common():
        print(f"  {n:3}  {bucket}")
    print("\nOpen proposals by type:")
    for ptype, n in Counter(p["type"] for p in proposals).most_common():
        print(f"  {n:3}  {ptype}")
    print(f"\nSkipped (already approved/rejected): {len(already_decided)}")
    print(f"Saved to {PROPOSALS_FILE}")


if __name__ == "__main__":
    main()
