"""
crm.py - the ONLY file that talks to the CRM API.

Reading (GET) is used by the pipeline. Writing (POST/PATCH) is only ever
called by the review app, after a human clicks Approve.
"""
import os

import requests

BASE_URL = "https://analyst-assessment-production.up.railway.app/api/v1"
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))


def load_token():
    """Read the API token from the environment, or from the .env file (never committed)."""
    if os.environ.get("BELLHAVEN_API_TOKEN"):
        return os.environ["BELLHAVEN_API_TOKEN"]
    with open(os.path.join(PROJECT_DIR, ".env")) as f:
        for line in f:
            if line.startswith("BELLHAVEN_API_TOKEN="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError("No BELLHAVEN_API_TOKEN found in environment or .env file")


def browser_url(account_id):
    """Link to the account's page in the CRM's web browser. The token is filled in at runtime from .env."""
    return f"{BASE_URL.replace('/api/v1', '')}/crm/{load_token()}/accounts/{account_id}"


def _headers():
    return {"Authorization": "Bearer " + load_token()}


# ---------- Reading ----------

def _get_all(path):
    """Fetch every page of a list endpoint and return all rows."""
    rows, page = [], 1
    while True:
        resp = requests.get(BASE_URL + path, headers=_headers(),
                            params={"page": page, "page_size": 100}, timeout=30)
        resp.raise_for_status()
        body = resp.json()
        rows += body["data"]
        if not body["data"] or len(rows) >= body["total"]:
            return rows
        page += 1


def get_accounts():
    return _get_all("/accounts")


def get_contacts():
    return _get_all("/contacts")


def get_account(account_id):
    resp = requests.get(f"{BASE_URL}/accounts/{account_id}", headers=_headers(), timeout=30)
    resp.raise_for_status()
    return resp.json()


# ---------- Writing (review app only, after Approve) ----------

def create_account(fields):
    resp = requests.post(f"{BASE_URL}/accounts", headers=_headers(), json=fields, timeout=30)
    return resp.status_code, _json_or_text(resp)


def update_account(account_id, fields):
    resp = requests.patch(f"{BASE_URL}/accounts/{account_id}", headers=_headers(), json=fields, timeout=30)
    return resp.status_code, _json_or_text(resp)


def _json_or_text(resp):
    try:
        return resp.json()
    except ValueError:
        return resp.text
