"""
review_app.py - a small local web page for approving or rejecting proposals.

  ./run.sh review_app.py          PRACTICE (default): Approve shows what WOULD be sent; nothing goes to the CRM.
                                  Reject/Reopen are saved to data/practice_decisions.json only.
  ./run.sh review_app.py --live   LIVE: Approve writes to the CRM. Reject/Reopen are saved to data/decisions.json.

Reject and Reopen never call the CRM, never take a snapshot and never touch the write log.

Then open http://127.0.0.1:5057  (not 5000: macOS AirPlay Receiver often uses that port)

In LIVE mode, before the first write of the session, every CRM account is saved
to snapshots/accounts_<time>.json. Every API write is logged to data/write_log.jsonl.
"""
import json
import os
import sys
from datetime import datetime, timezone

from flask import Flask, redirect, render_template_string, request, url_for

import crm
from pipeline import DATA_DIR, DECISIONS_FILE, PROPOSALS_FILE, load_decisions

LIVE = "--live" in sys.argv
PORT = 5057
WRITE_LOG = os.path.join(DATA_DIR, "write_log.jsonl")
SNAPSHOT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshots")
# Practice mode keeps its own decisions, so rehearsing never changes the real queue (the pipeline ignores this file).
PRACTICE_DECISIONS_FILE = os.path.join(DATA_DIR, "practice_decisions.json")
MY_DECISIONS_FILE = DECISIONS_FILE if LIVE else PRACTICE_DECISIONS_FILE

app = Flask(__name__)
state = {"snapshot_file": None, "message": None}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_proposals():
    with open(PROPOSALS_FILE) as f:
        return json.load(f)


def read_json(path):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def my_decisions():
    """The decisions file this mode is allowed to change."""
    return read_json(MY_DECISIONS_FILE)


def all_decisions():
    """Real decisions, plus practice ones when in practice mode."""
    merged = load_decisions()
    if not LIVE:
        merged.update(my_decisions())
    return merged


def save_decisions(decisions):
    with open(MY_DECISIONS_FILE, "w") as f:
        json.dump(decisions, f, indent=2)


def save_decision(pid, decision, title, detail=""):
    decisions = my_decisions()
    decisions[pid] = {"decision": decision, "at": now(), "title": title, "detail": detail}
    save_decisions(decisions)


def log_write(pid, method, account_id, body, status, reply):
    with open(WRITE_LOG, "a") as f:
        f.write(json.dumps({"time": now(), "proposal_id": pid, "method": method, "account_id": account_id,
                            "sent": body, "status": status, "reply": reply}) + "\n")


def take_snapshot_once():
    """Before the first real write of this session, save every account exactly as the API returns it."""
    if state["snapshot_file"]:
        return
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    path = os.path.join(SNAPSHOT_DIR, f"accounts_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    with open(path, "w") as f:
        json.dump(crm.get_accounts(), f, indent=2)
    state["snapshot_file"] = path


def stale_fields(p):
    """Check the CRM still looks the way it did when the proposal was made."""
    problems = []
    for account_id, fields in p["expect"].items():
        live = crm.get_account(account_id)
        for field, expected in fields.items():
            if live.get(field) != expected:
                problems.append(f"{account_id}.{field} is now '{live.get(field)}' (expected '{expected}')")
    return problems


def apply(p):
    """Run the proposal's API calls in order. Returns (ok, message)."""
    saved = {}
    for step in p["actions"]:
        body = {k: (saved.get(v[1:-1], v) if isinstance(v, str) and v.startswith("{") else v)
                for k, v in step["body"].items()}  # fills in e.g. {new_id} from an earlier step
        if step["method"] == "POST":
            status, reply = crm.create_account(body)
        else:
            status, reply = crm.update_account(step["account_id"], body)
        log_write(p["id"], step["method"], step.get("account_id", ""), body, status, reply)
        if status >= 300:
            return False, f"API returned {status}: {reply}"
        if step.get("save_id_as"):
            data = reply if isinstance(reply, dict) else {}  # guard: a non-JSON reply must not crash after a create
            new_id = data.get("account_id") or data.get("id") or (data.get("data") or {}).get("account_id")
            if not new_id:
                return False, f"Created, but could not find the new account id in the reply: {reply}"
            saved[step["save_id_as"]] = new_id
    return True, "Written to CRM. " + (f"New account id: {saved.get('new_id')}" if saved else "")


@app.route("/")
def index():
    data = load_proposals()
    decisions = all_decisions()
    open_items = [p for p in data["proposals"] if p["id"] not in decisions]
    mine = my_decisions()
    decided = [{"id": pid, **d, "can_reopen": d["decision"] == "rejected" and pid in mine}
               for pid, d in sorted(decisions.items(), key=lambda kv: kv[1]["at"], reverse=True)]
    message, state["message"] = state["message"], None
    return render_template_string(PAGE, data=data, proposals=open_items, live=LIVE, message=message,
                                  decided=decided, crm_link=crm.browser_url)


@app.route("/decide", methods=["POST"])
def decide():
    # Buttons must stay enabled: browsers don't send the value of a disabled button.
    pid, action = request.form.get("id"), request.form.get("action")
    p = next((x for x in load_proposals()["proposals"] if x["id"] == pid), None)
    if p is None or action not in ("approve", "reject"):
        state["message"] = ("err", f"Nothing done: the form arrived without a valid proposal/action "
                                   f"(id={pid!r}, action={action!r}).")
        return redirect(url_for("index"))

    if action == "reject":
        # Rejecting is local only: no CRM call, no snapshot, no write log.
        save_decision(pid, "rejected", p["title"])
        state["message"] = ("ok", f"Rejected{'' if LIVE else ' (practice file only)'}: {p['title']}")
    elif not LIVE:
        state["message"] = ("ok", f"PRACTICE - approve of '{p['title']}' was NOT sent or saved. "
                                  f"Would send: {json.dumps(p['actions'], indent=1)}")
    elif load_decisions().get(pid):
        state["message"] = ("err", "Already decided.")
    elif [x for x in p.get("requires", []) if load_decisions().get(x, {}).get("decision") != "approved"]:
        state["message"] = ("err", "Not written: approve these first: " + ", ".join(
            x for x in p["requires"] if load_decisions().get(x, {}).get("decision") != "approved"))
    else:
        take_snapshot_once()
        problems = stale_fields(p)
        if problems:
            state["message"] = ("err", "Not written: the CRM changed since the pipeline ran. Re-run the "
                                       "pipeline. " + "; ".join(problems))
        else:
            ok, msg = apply(p)
            if ok:
                save_decision(pid, "approved", p["title"], msg)
            elif any(json.loads(l)["proposal_id"] == pid and json.loads(l)["status"] < 300
                     for l in open(WRITE_LOG)):
                # Part of a multi-step change landed: record it so a re-run won't repeat the first step.
                save_decision(pid, "approved_partial", p["title"], msg)
            state["message"] = ("ok" if ok else "err", msg)
    return redirect(url_for("index"))


@app.route("/reopen", methods=["POST"])
def reopen():
    """Undo a rejection. Local only: no CRM call, no snapshot, no write log."""
    pid = request.form.get("id")
    decisions = my_decisions()
    if decisions.get(pid, {}).get("decision") != "rejected":
        state["message"] = ("err", "Nothing done: only rejected items in this mode's decisions file can be reopened.")
        return redirect(url_for("index"))
    title = decisions.pop(pid).get("title", pid)
    save_decisions(decisions)
    if any(p["id"] == pid for p in load_proposals()["proposals"]):
        state["message"] = ("ok", f"Reopened, back in the queue: {title}")
    else:
        state["message"] = ("ok", f"Reopened: {title}. Run the pipeline to bring it back (if it still applies).")
    return redirect(url_for("index"))


@app.route("/account/<account_id>")
def account(account_id):
    """Live view of one account, straight from the CRM (read-only)."""
    return render_template_string(ACCOUNT_PAGE, a=crm.get_account(account_id), crm_link=crm.browser_url)


PAGE = """
<!doctype html><title>Bellhaven sync review</title>
<style>
 body{font-family:-apple-system,sans-serif;max-width:1000px;margin:20px auto;padding:0 16px;color:#222}
 .mode{padding:10px;border-radius:6px;font-weight:bold;color:#fff;background:{{'#b42318' if live else '#2f6f4f'}}}
 .card{border:1px solid #ddd;border-radius:8px;padding:14px;margin:14px 0}
 .type{font-size:12px;background:#eef;padding:2px 8px;border-radius:10px}
 .flag{border-color:#e0a800;background:#fffbea}
 .sop{background:#fff3e0;border-left:4px solid #e67e22;padding:8px;margin:8px 0}
 pre{background:#f6f6f6;padding:8px;font-size:12px;white-space:pre-wrap}
 .ok{background:#e6f4ea;padding:10px}.err{background:#fdecea;padding:10px}
 button{padding:6px 16px;margin-right:6px;cursor:pointer}
 ul{margin:4px 0;font-size:13px}
</style>
<div class="mode">{{ 'LIVE MODE - Approve writes to the CRM' if live else 'PRACTICE MODE - nothing goes to the CRM; rejections are saved to a practice file only' }}</div>
<h2>Bellhaven website &harr; CRM review</h2>
<p>Pipeline run: {{data.generated_at}} &middot; {{proposals|length}} open items &middot; {{decided|length}} already decided (see bottom)</p>
{% if message %}<pre class="{{message[0]}}">{{message[1]}}</pre>{% endif %}
<details><summary>All {{data.locations|length}} locations and how they were classified</summary>
<table>{% for r in data.locations %}<tr><td>{{r.location}}</td><td>{{r.bucket}}</td>
<td>{% if r.account_id %}<a href="{{crm_link(r.account_id)}}" target="_blank">{{r.account_id}}</a>{% endif %}</td></tr>{% endfor %}</table>
</details>
{% for p in proposals %}
<div class="card {{'flag' if p.flag_only}}">
 <span class="type">{{p.type}}</span> <b>{{p.title}}</b>
 {% if p.account %}<div>Account {{p.account.account_id}}: <a href="{{crm_link(p.account.account_id)}}" target="_blank"><b>open in CRM</b></a>
  &middot; <a href="/account/{{p.account.account_id}}" target="_blank">live view</a></div>{% endif %}
 {% if p.location %}<div>Website: <a href="{{p.location.url}}" target="_blank">{{p.location.url}}</a></div>{% endif %}
 {% if p.sop %}<div class="sop"><b>Billing SOP:</b> {{p.sop}}</div>{% endif %}
 {% if p.requires %}<div class="sop"><b>Approve these first:</b> {{ p.requires|join(', ') }}</div>{% endif %}
 <b>Evidence</b><ul>{% for e in p.evidence %}<li>{{e}}</li>{% endfor %}</ul>
 {% if p.actions %}<b>What Approve will send</b><pre>{% for a in p.actions %}{{a.method}} /accounts/{{a.account_id or ''}}  {{a.body|tojson}}
{% endfor %}</pre>
 <form method="post" action="/decide" onsubmit="if (this.dataset.sent) return false; this.dataset.sent = 1;">
  <input type="hidden" name="id" value="{{p.id}}">
  <button name="action" value="approve">Approve</button><button name="action" value="reject">Reject</button>
 </form>{% else %}<p><i>Flag only - no write. A human needs to look at this.</i></p>{% endif %}
</div>
{% endfor %}
<h3 id="decided">Decided ({{decided|length}})</h3>
<table>{% for d in decided %}<tr>
 <td><b>{{d.decision}}</b></td><td>{{d.title or d.id}}</td><td>{{d.at}}</td>
 <td>{% if d.can_reopen %}<form method="post" action="/reopen" onsubmit="if (this.dataset.sent) return false; this.dataset.sent = 1;">
  <input type="hidden" name="id" value="{{d.id}}"><button>Reopen</button></form>
 {% elif d.decision == 'rejected' %}<i>live decision (reopen in live mode)</i>
 {% else %}<i>written to CRM</i>{% endif %}</td></tr>{% endfor %}</table>
"""

ACCOUNT_PAGE = """
<!doctype html><title>{{a.name}}</title>
<style>body{font-family:-apple-system,sans-serif;max-width:800px;margin:20px auto}td{padding:4px 12px;border-bottom:1px solid #eee}</style>
<p><a href="/">&larr; back to review</a> &middot; <a href="{{crm_link(a.account_id)}}">open in CRM</a></p>
<h2>{{a.name}}</h2><p>Live from the CRM API (read-only)</p>
<table>{% for k, v in a.items() %}<tr><td><b>{{k}}</b></td><td>{{v}}</td></tr>{% endfor %}</table>
"""

if __name__ == "__main__":
    print("Mode:", "LIVE - approvals write to the CRM" if LIVE else "DRY RUN - nothing is written")
    print(f"Open http://127.0.0.1:{PORT}")
    app.run(port=PORT, debug=False)
