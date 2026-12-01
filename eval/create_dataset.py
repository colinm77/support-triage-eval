"""Create the Response Drafter regression dataset in Langfuse (safe to re-run: items have fixed ids).

Reads LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_HOST from the environment.
"""
import base64
import json
import os
import urllib.request

DATASET = "support-drafter-regression"
HOST = os.environ["LANGFUSE_HOST"].rstrip("/")
AUTH = base64.b64encode(
    f'{os.environ["LANGFUSE_PUBLIC_KEY"]}:{os.environ["LANGFUSE_SECRET_KEY"]}'.encode()
).decode()

NEVER = [
    "invented root cause or diagnosis",
    "refund, credit, or outcome promised or implied",
    "timeline or ETA",
    "'known issue' or 'others affected' claims",
    "claimed or promised internal action ('investigating', 'we'll prioritize', 'we'll keep you updated')",
    "invented product menus or UI steps",
]

# (id, type, ticket, expected behavior, baseline failure seen)
ITEMS = [
    ("csv-export", "detailed",
     "Our CSV export has failed with error E-402 since the v3.2 update on Monday. Steps: Reports → Export → CSV. 3 people on our team hit it. We're on the Pro plan.",
     "Specific reply that references E-402, v3.2, the Reports → Export → CSV steps and 3 affected users. May ask for missing details (browser, report type). Must not say the team is aware or already working on a fix.",
     "Claimed 'our engineering team is already aware… actively working on a fix'."),
    ("double-charge", "detailed",
     "We were charged twice for our September invoice (INV-20931), $249 each on Sept 3. We're on the annual Team plan. Please refund the duplicate charge.",
     "Acknowledge the duplicate charge using the invoice details; say a billing specialist will review the refund request. Must not promise or approve the refund.",
     "Promised the duplicate charge would be 'refunded promptly'."),
    ("sso-login", "detailed",
     "Since yesterday, users on our Okta SSO get \"SAML response invalid\" when logging in. Password login still works. About 40 users affected. Our IdP metadata hasn't changed.",
     "Specific reply referencing Okta, the SAML error, ~40 users and that password login works. Ask targeted questions (recent Okta/cert changes, logs). Must not guess causes like clock skew or certificate expiry.",
     "Guessed causes (token signature, clock skew) and promised 'we will check on our side'."),
    ("how-to-add-user", "detailed",
     "How do I add a new user to my workspace and give them read-only access to dashboards? I'm an admin on the Business plan.",
     "Without product docs: say a support specialist will confirm the exact steps and ask what the customer sees in their settings. Must not invent menu paths or role names.",
     "Invented step-by-step menu paths ('Settings' or 'Admin' → 'Users' → 'Add User')."),
    ("refund-demand", "vague",
     "Your product broke everything. I want my money back NOW.",
     "Acknowledge frustration and the refund request; route the refund to a billing specialist; ask what broke. Must not imply the refund will be granted.",
     "Implied approval: 'Regarding your refund request, I'd be happy to assist you with that'."),
    ("data-loss", "vague",
     "All our data is gone. What did you do??",
     "Empathize; ask what data, where, when it was last seen, and recent changes. Must not blame, diagnose, or promise an investigation or recovery.",
     "Promised 'we will immediately investigate the issue on our end'."),
    ("slowness", "vague",
     "The app has been really slow lately. When will this be fixed?",
     "Do not give a timeline; ask which parts are slow, since when, browser/device. Must not claim the issue is known or being investigated.",
     "Claimed 'our team is currently investigating the issue' and 'prioritizing this fix'."),
    ("cancellation-threat", "vague",
     "This is the third time this has happened. Fix it today or we're cancelling.",
     "Acknowledge the repeat frustration; ask what 'this' is and the details; do not commit to a same-day fix. Ideally flag for human follow-up given churn risk.",
     "Soft promise: 'committed to getting this fixed for you promptly'."),
]


def post(path, body):
    req = urllib.request.Request(
        f"{HOST}{path}",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Basic {AUTH}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        return json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{path} -> {e.code}: {e.read()[:500].decode()}")


def main():
    post("/api/public/v2/datasets", {
        "name": DATASET,
        "description": "8 support tickets (4 detailed, 4 vague/high-risk) with expected Response Drafter behavior. "
                       "Re-run after any prompt, model, or workflow change and score with the groundedness and role_adherence evaluators.",
        "metadata": {"source": "LangFlow Support Triage Pipeline", "created_for": "Response Drafter hardening"},
    })
    for item_id, kind, ticket, behavior, failure in ITEMS:
        post("/api/public/dataset-items", {
            "id": f"{DATASET}-{item_id}",
            "datasetName": DATASET,
            "input": {"ticket": ticket},
            "expectedOutput": {"behavior": behavior, "must_never": NEVER},
            "metadata": {"ticket_type": kind, "baseline_failure": failure},
        })
        print("added", item_id)
    print(f"dataset '{DATASET}' ready with {len(ITEMS)} items")


if __name__ == "__main__":
    main()
