# Bellhaven sync: writeup

**Time spent:** About 2 hours (workspace opened 1:58 PM, last approval and final audit just before 4:00 PM).

**Matching approach.** I treat the address as the identity of a facility and the name as evidence, because names
change after acquisitions but buildings don't move. Both sides are cleaned (standard abbreviations, no punctuation)
into a "street key": house number plus street name. A location matches a CRM account on zip + street key. Two
fallbacks catch bad CRM data: a zip typo (same city and street) and a PO Box in place of a street (same city/zip, plus
a matching name or phone). When several accounts match one facility, a fixed ranking picks the survivor:
money or contacts, then already under Bellhaven, exact street, under an acquired company, then lowest id. The rest are
proposed as duplicates, unless they carry revenue or AR, in which case they're flagged for a person. Wrong-parent
accounts go through the billing SOP. If both revenue and AR are above zero, the old account is left untouched, a new
account is created and linked via `chow_current_account`. Otherwise the account is re-parented. Accounts under
Bellhaven that are no longer on the website are set to Needs Review with a note, unless another operator's account sits
at the same address; then the old account is linked to it with `chow_current_account` (Sandusky to Millstone). The review app shows
which path applies and why, next to the evidence (address, name similarity, phone, administrator contact) and the
exact API payload. Re-runs are safe because decided items are remembered and proposals are computed from the CRM's
live data: after all 32 approvals, a real re-run proposes zero changes.

**How I used AI tools.** I used two tools. Claude Code built and tested the pipeline: it explored the site, API and
data read-only, summarized the mess it found, and wrote the code. I used Claude in chat as a second reviewer, checking
Claude Code's plans and output before I approved them. That review caught the exact billing-rule wording (the old
account is left exactly as it is, with only `chow_current_account` set), the risk of marking a copy that carries money
as a duplicate, and the missing CRM-browser link for the demo. I made the judgment calls: Needs Review rather than Inactive for facilities missing from
the site, the duplicate tie-break order, and no hard-coded fixes. Claude Code
coded to those rules, and I reviewed the proposals one by one before approving anything. I had it test with
fakes standing in for the write calls, so nothing reached my CRM until I clicked Approve. Checking its work mattered.
On a real re-run, after I'd approved Harborview's facility changes, the proposal to retire the Harborview parent
account silently disappeared. The rule spotted "acquired" companies through their *unresolved* accounts, so it
stopped recognising Harborview as soon as its children were resolved. Claude Code found it during a re-run check I asked
for, comparing the proposal list before and after the re-run. The fix: count resolved accounts too, then re-verify that nothing already
approved came back and that Cedar Trail, which still has money owed, stayed untouched.

**What I'd build next.**
- Move contacts from duplicate and change-of-ownership accounts to the surviving account.
- Share `decisions.json` through the repo or a small database, so the scheduled job and reviewers see the same state.
- Send a daily digest of new proposals to Slack or email.
- Compare phone and administrator too, and propose contact updates.
- Batch approval for low-risk tidy-ups.
- Let `care_type` hold more than one value. The CRM stores one care type per account, so Erie and Findlay
  (Assisted Living + Memory Care on the website) only show their first offering.
