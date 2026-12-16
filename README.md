# Bellhaven website ↔ CRM sync

Keeps the CRM in step with the facilities Bellhaven Senior Living lists on its website.
A read-only pipeline proposes changes. A human approves or rejects each one in a local review app.
Only approved changes are written back through the CRM API.

```
website ──scrape.py──┐
                     ├─ match.py ─ pipeline.py ─► data/proposals.json ─► review_app.py ──Approve──► CRM API
CRM (GET) ──crm.py───┘                              (read-only)            (human)          (write)
```

## Run it

```bash
./setup.sh                      # once per machine: Python environment + libraries
cp .env.example .env            # then replace your_token_here with your API token
./run.sh pipeline.py            # read-only: scrape, match, write data/proposals.json
./run.sh review_app.py          # PRACTICE mode review app  → http://127.0.0.1:5057
./run.sh review_app.py --live   # LIVE: Approve writes to the CRM
```

Without the helper scripts: `pip install -r requirements.txt`, then `python pipeline.py` / `python review_app.py`.

| File | What it does |
|---|---|
| `scrape.py` | Walks the community directory (following "Next") plus homepage links, and reads each community page |
| `crm.py` | The only code that calls the API. GETs for reading; POST/PATCH used only by the review app |
| `match.py` | Address/name cleanup, matching rules, choosing the surviving copy among duplicates |
| `pipeline.py` | Turns matches into proposals with evidence, applies the billing SOP, skips decided items |
| `review_app.py` | Flask page: evidence, exact API payload, Approve/Reject, a Decided list with Reopen for rejections, link to each account in the CRM browser, live account view |
| `data/decisions.json` | Every live approve/reject. Re-runs skip these |
| `data/practice_decisions.json` | Practice-mode rejections only. The pipeline ignores it (git-ignored) |
| `data/write_log.jsonl` | Every API write: time, proposal id, what was sent, the API's reply |
| `snapshots/` | Full copy of all accounts, taken before the first live write of each session (git-ignored) |

## Matching approach (rules only, no AI)

1. **Cleanup.** Lowercase, strip punctuation, standard abbreviations (Avenue→ave, Northwest→nw, Pk→pike).
   A *street key* = house number + street name without type/direction words, so
   `4850 NW Sylvania Ave` and `4850 Northwest Sylvania` both become `4850 sylvania`.
2. **Match a website location to CRM accounts**, strongest first:
   - same zip + same street key
   - *fallback:* same city/state + street key but a different zip (catches zip typos)
   - *fallback:* CRM street is a PO Box/blank, same city/state/zip, and the name (≥0.85 similar) or phone agrees
3. **Several copies of one facility?** Keep the best by: has revenue/AR/contacts → already under Bellhaven →
   street written exactly as on the website → under an acquired company → lowest account id (the API has no
   created date). The other copies get `duplicate_of_account` + Inactive. A copy that carries revenue or AR
   is **flagged** instead of being marked as a duplicate.
4. **Classify and propose:**

| Situation | Proposal |
|---|---|
| Confident match | nothing, or separate tidy-ups (name spelling, zip/street fix, care type) |
| Name changed (low similarity) | rename to the website name |
| Under the wrong parent / no parent | **Billing SOP**: lifetime revenue > 0 **and** AR > 0 → leave the old account exactly as is, create a new account under Bellhaven, set the old account's `chow_current_account`. Otherwise re-parent directly |
| No CRM account | create under Bellhaven |
| Under Bellhaven but gone from the website | another company's account at the same address → set `chow_current_account` to it (only change). Otherwise status `Needs Review` + note |

**Acquired parent with nothing left:** if every child of an acquired parent will be inactive, a duplicate, moved,
or linked to a new owner with no unpaid balance, propose setting the parent Inactive. The app only allows this
after the child proposals are approved.

"Acquired companies" are worked out from the data: any other parent with an account at a website location's address,
including accounts already resolved (duplicates, change of ownership).
Care offerings are compared through a wording map (e.g. "Memory Support" = "Memory Care"), so wording alone never creates a proposal.

## Safety and re-runs

- The pipeline only reads. Writes happen only from the review app in `--live` mode, one Approve click at a time.
- Re-runs are safe in two ways. Decided proposal ids are skipped (`data/decisions.json`). Proposals are also computed from the CRM's current data, so a change that's already applied doesn't come back. Tested: applying every proposal to an in-memory copy of the CRM and re-running gives 0 proposals.
- **Undoing a rejection:** the Decided section at the bottom of the page lists approved and rejected items. Rejected items have
  a **Reopen** button that removes the rejection from the decisions file. The item goes straight back in the queue, or comes
  back on the next pipeline run if it still applies. Approved items can't be reopened, because they're already in the CRM.
  Reject and Reopen never call the CRM, take a snapshot or touch the write log.
- **Practice vs live:** practice mode (no `--live`) never sends anything to the CRM. Its Reject/Reopen clicks go to
  `data/practice_decisions.json`, so rehearsing never changes the real queue.
- Before writing, the app re-reads each account and refuses if it changed since the pipeline ran.
- Accounts on the SOP "new account" route are locked: nothing but `chow_current_account` can be proposed for them.

## Daily run

`.github/workflows/daily-sync.yml` runs the pipeline at 6am Eastern (needs a `BELLHAVEN_API_TOKEN` repo secret; not enabled).
Cron alternative on a Mac:

```
0 6 * * * cd "$HOME/Projects/bellhaven-sync" && ./run.sh pipeline.py >> "$HOME/Library/Logs/bellhaven-sync.log" 2>&1
```
