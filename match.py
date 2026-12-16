"""
match.py - rules for cleaning up addresses/names and linking website locations to CRM accounts.

No AI, no hard-coded locations: everything is plain rules.
"""
import re
from difflib import SequenceMatcher

# ---------- Cleanup rules ----------

# Spelled-out words -> standard abbreviation, so "West Main Street" == "W Main St".
ABBREVIATIONS = {
    "street": "st", "avenue": "ave", "road": "rd", "drive": "dr", "lane": "ln",
    "boulevard": "blvd", "court": "ct", "place": "pl", "parkway": "pkwy",
    "highway": "hwy", "pk": "pike", "pke": "pike", "circle": "cir", "terrace": "ter",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
}
# Words that describe the TYPE of street or a direction. Ignored when comparing
# streets, so "4850 Northwest Sylvania" still matches "4850 NW Sylvania Ave".
STREET_FILLER = {"st", "ave", "rd", "dr", "ln", "blvd", "ct", "pl", "pkwy", "hwy", "pike",
                 "cir", "ter", "way", "n", "s", "e", "w", "nw", "ne", "sw", "se"}

# Website care wording -> CRM care_type wording.
CARE_TYPE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}


def clean_words(text):
    """Lowercase, drop punctuation, and abbreviate standard words."""
    words = re.sub(r"[^a-z0-9& ]", " ", (text or "").lower()).split()
    return [ABBREVIATIONS.get(w, w) for w in words]


def street_key(street):
    """House number + the street's real name, e.g. '4850 NW Sylvania Ave' -> '4850 sylvania'."""
    words = clean_words(street)
    if not words or not words[0].isdigit():
        return ""  # no house number (e.g. a PO Box) -> no usable street
    return " ".join([words[0]] + [w for w in words[1:] if w not in STREET_FILLER])


def is_po_box(street):
    return bool(re.match(r"\s*p\.?\s*o\.?\s*box", (street or "").lower())) or not (street or "").strip()


def digits(phone):
    return re.sub(r"\D", "", phone or "")


def name_similarity(a, b):
    """0.0 (nothing alike) to 1.0 (identical) after cleanup."""
    return round(SequenceMatcher(None, " ".join(clean_words(a)), " ".join(clean_words(b))).ratio(), 2)


def crm_care_types(location):
    """The website's care offerings, translated to CRM wording."""
    return [CARE_TYPE_MAP.get(c.lower(), c) for c in location["care_offerings"]]


# ---------- Matching ----------

def how_it_matches(location, account):
    """
    Returns a short reason if this CRM account is the same facility as the website location, else None.
      1. Same zip + same street                        -> "address"
      2. Fallback: same city/state + same street,
         but the zip differs (typo in CRM)              -> "address_zip_differs"
      3. Fallback: CRM has no street (PO Box / blank),
         same city/state/zip, and the name or phone agrees -> "po_box_fallback"
    """
    same_state = account["billing_state"].upper() == location["state"].upper()
    same_city = account["billing_city"].strip().lower() == location["city"].lower()
    same_zip = account["billing_zip"].strip()[:5] == location["zip"]
    loc_key, acct_key = street_key(location["street"]), street_key(account["billing_street"])

    if same_zip and same_state and loc_key and loc_key == acct_key:
        return "address"
    if same_city and same_state and loc_key and loc_key == acct_key:
        return "address_zip_differs"
    if is_po_box(account["billing_street"]) and same_city and same_state and same_zip:
        if name_similarity(location["name"], account["name"]) >= 0.85 or \
                (digits(location["phone"]) and digits(location["phone"]) == digits(account["phone"])):
            return "po_box_fallback"
    return None


def is_resolved(account):
    """Accounts already retired by an earlier approved change are never matched again."""
    return bool(account["duplicate_of_account"] or account["chow_current_account"])


def find_candidates(location, accounts):
    """Every live CRM account that looks like the same facility, with the reason."""
    found = []
    for acct in accounts:
        if not acct["parent_id"] and "(Parent Account)" in acct["name"]:
            continue  # parent companies have no address
        if is_resolved(acct):
            continue
        reason = how_it_matches(location, acct)
        if reason:
            found.append((acct, reason))
    return found


# ---------- Picking which copy to keep when there are duplicates ----------

def has_money(acct):
    return acct["lifetime_revenue"] > 0 or acct["outstanding_ar"] > 0


def pick_survivor(location, candidates, bellhaven_id, acquired_parent_ids, contact_counts):
    """
    Rank the copies and keep the best one. In order:
      1. has revenue, an unpaid balance or contacts
      2. already under the Bellhaven parent
      3. its street is written exactly like the website's
      4. it sits under a company Bellhaven acquired
      5. oldest account (the API has no created date, so lowest account ID as a stable tie-break)
    Returns (survivor_account, list_of_reasons_for_the_review_app).
    """
    def score(item):
        acct, _ = item
        return (
            has_money(acct) or contact_counts.get(acct["account_id"], 0) > 0,
            acct["parent_id"] == bellhaven_id,
            # written exactly like the website (only case/spacing ignored)
            " ".join(acct["billing_street"].lower().split()) == " ".join(location["street"].lower().split()),
            acct["parent_id"] in acquired_parent_ids,
        )
    # Highest score wins; ties go to the lowest account ID.
    ranked = sorted(candidates, key=lambda item: item[0]["account_id"])
    ranked = sorted(ranked, key=score, reverse=True)
    labels = ["has revenue/AR/contacts", "under Bellhaven", "exact street", "under acquired company"]
    reasons = []
    for acct, _ in ranked:
        hits = [label for label, ok in zip(labels, score((acct, None))) if ok]
        reasons.append(f"{acct['name']} ({acct['account_id']}): " + (", ".join(hits) or "no tie-break signals"))
    return ranked[0][0], reasons
