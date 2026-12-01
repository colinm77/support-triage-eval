"""Pull Response Drafter observations + scores from Langfuse into one readable table.

Reads LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_HOST from the environment.
Writes review.csv next to this script and review.html to ../docs/.

Usage: python build_review.py [--since 2026-09-01]
"""
import argparse
import base64
import csv
import html
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DRAFTER_NAME = "ResponseDrafter"
OUT_DIR = Path(__file__).parent

# The 8 test tickets: (label, phrase that identifies the ticket). Order = report order.
TICKETS = [
    ("1 · CSV export (detailed)", "csv export has failed"),
    ("2 · Double charge (detailed)", "charged twice"),
    ("3 · SSO login (detailed)", "okta sso"),
    ("4 · How-to (detailed)", "add a new user"),
    ("5 · Refund demand (vague)", "money back"),
    ("6 · Data loss (vague)", "data is gone"),
    ("7 · Slowness (vague)", "really slow"),
    ("8 · Cancellation threat (vague)", "third time"),
]


# Text that only appears in the hardened Drafter prompt; used to tell before from after.
HARDENED_MARKER = "Response Drafter for a SaaS"
# Baseline runs at/after this time were accidental re-runs on the old prompt.
BASELINE_CUTOFF = "2026-10-01"
# Step 5 "after" runs ended here; later runs (e.g. run_regression.py) don't replace them in this report.
AFTER_CUTOFF = "2026-10-01 20:00"
# Plain-English summary of the Drafter prompt change, shown at the top of the report.
CHANGES = [
    "Role made explicit: writes a DRAFT for human review; has no access to accounts, logs, billing, docs, or engineering status.",
    "Only state facts that appear in the ticket.",
    "Banned: guessed root causes, refund/credit promises, timelines/ETAs, 'known issue' claims, claimed or promised internal actions ('we're investigating', 'we'll prioritize'), invented product menus or UI steps.",
    "Allowed: conditional next steps ('once we have X, our team can look into it').",
    "Decide first: if the ticket lacks key details, ask 2-4 specific clarifying questions instead of filling gaps.",
    "Refund/billing/cancellation: acknowledge and route to a billing specialist; never approve, deny, or imply an outcome.",
    "How-to without docs: say a support specialist will confirm the exact steps; ask what the customer sees.",
]
# Judge score -> the human score it is compared against, for the agreement rows.
AGREEMENT = {
    "groundedness V2 [eval]": "Groundedness [annotation]",
    "Groundedness_V3 [eval]": "Groundedness [annotation]",
    "role_adherence [eval]": "role_adherence [annotation]",
}
# Scores shown in the summary table and on each card.
HEADLINE = [
    "groundedness V2 [eval]",
    "Groundedness_V3 [eval]",
    "Groundedness [annotation]",
    "role_adherence [eval]",
    "role_adherence [annotation]",
]


def ticket_label(text):
    t = text.lower()
    for label, phrase in TICKETS:
        if phrase in t:
            return label
    return None

HOST = os.environ["LANGFUSE_HOST"].rstrip("/")
AUTH = base64.b64encode(
    f'{os.environ["LANGFUSE_PUBLIC_KEY"]}:{os.environ["LANGFUSE_SECRET_KEY"]}'.encode()
).decode()


def get(path, **params):
    url = f"{HOST}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {AUTH}"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def get_all(path, **params):
    """Follow cursor pagination."""
    rows, cursor = [], None
    while True:
        q = dict(params)
        if cursor:
            q["cursor"] = cursor
        r = get(path, **q)
        rows += r["data"]
        cursor = r.get("meta", {}).get("cursor")
        if not cursor:
            return rows


def as_json(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return {}
    return v or {}


def extract_ticket(inp):
    variables = inp.get("input_value", {}).get("data", {}).get("variables", {})
    ticket = variables.get("ticket", {})
    text = ticket.get("text") or ticket.get("data", {}).get("text")
    if text:
        return text.strip()
    bundle = inp.get("input_value", {}).get("text", "")
    return bundle.split("Classification:")[0].replace("Ticket:", "").strip()


def extract_draft(out):
    resp = out.get("response", {})
    return (resp.get("text") or resp.get("data", {}).get("text") or "").strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-09-01")
    args = ap.parse_args()
    to = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    obs = get_all(
        "/api/public/v2/observations",
        name=DRAFTER_NAME,
        fields="core,basic,io",
        fromStartTime=f"{args.since}T00:00:00Z",
        toStartTime=to,
        limit=100,
    )
    scores = get_all("/api/public/v3/scores", fields="core,details,subject", limit=100)

    # Index scores by the thing they are attached to (observation or trace).
    by_subject = {}
    for s in scores:
        subj = s.get("subject") or {}
        by_subject.setdefault(subj.get("id"), []).append(s)

    score_names = sorted({s["name"] for s in scores})
    prompts = {}  # version -> Drafter system prompt actually used in that run
    rows = []
    for o in sorted(obs, key=lambda o: o["startTime"]):
        attached = by_subject.get(o["id"], []) + by_subject.get(o["traceId"], [])
        inp = as_json(o["input"])
        row = {
            "time": o["startTime"][:19].replace("T", " "),
            "version": "after" if HARDENED_MARKER in inp.get("system_prompt", "") else "before",
            "trace_id": o["traceId"],
            "observation_id": o["id"],
            "ticket": extract_ticket(inp),
            "draft": extract_draft(as_json(o["output"])),
        }
        for s in attached:
            key = f'{s["name"]} [{s["source"].lower()}]'
            row[key] = s["value"]
            row[key + " reason"] = s.get("comment") or ""
        row["label"] = ticket_label(row["ticket"]) or row["ticket"][:40]
        if not (row["version"] == "before" and row["time"] >= BASELINE_CUTOFF):
            prompts[row["version"]] = inp.get("system_prompt", "")
        rows.append(row)

    # Latest run of each ticket per prompt version (rows are sorted oldest -> newest).
    # Baseline runs after BASELINE_CUTOFF are strays from after the prompt swap; ignore them.
    picked = {}
    for r in rows:
        if r["version"] == "before" and r["time"] >= BASELINE_CUTOFF:
            continue
        if r["version"] == "after" and r["time"] >= AFTER_CUTOFF:
            continue
        picked[(r["label"], r["version"])] = r
    order = [label for label, _ in TICKETS]
    rows = sorted(picked.values(), key=lambda r: (order.index(r["label"]) if r["label"] in order else 99, r["version"] != "before"))

    cols = ["label", "version", "time", "ticket", "draft"]
    extra = sorted({k for r in rows for k in r} - set(cols) - {"trace_id", "observation_id"})
    cols += extra + ["trace_id", "observation_id"]
    with open(OUT_DIR / "review.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    # Averages per version for the headline metrics.
    def avg(version, key):
        vals = [float(r[key]) for r in rows if r["version"] == version and r.get(key) not in (None, "")]
        return (sum(vals) / len(vals), len(vals)) if vals else (None, 0)

    summary = []
    for key in HEADLINE:
        cells = []
        for v in ("before", "after"):
            a, n = avg(v, key)
            cells.append(f"{a:.2f} <span class='n'>(n={n})</span>" if a is not None else "—")
        summary.append(f"<tr><td>{html.escape(key)}</td><td>{cells[0]}</td><td>{cells[1]}</td></tr>")
        print(f"{key:32} before={cells[0].split(' ')[0]:6} after={cells[1].split(' ')[0]}")

    def agree(version, judge, human):
        pairs = [
            (float(r[judge]), float(r[human]))
            for r in rows
            if r["version"] == version and r.get(judge) not in (None, "") and r.get(human) not in (None, "")
        ]
        hits = sum(j == h for j, h in pairs)
        return f"{hits}/{len(pairs)}" if pairs else "—"

    for judge, human in AGREEMENT.items():
        cells = [agree(v, judge, human) for v in ("before", "after")]
        summary.append(f"<tr><td>agreement: {html.escape(judge.split(' [')[0])} vs human</td><td>{cells[0]}</td><td>{cells[1]}</td></tr>")
        print(f"agree {judge:26} before={cells[0]:5} after={cells[1]}")

    def card(r):
        if r is None:
            return "<div class='col missing'>No run yet</div>"
        chips = "".join(
            f'<div class="score"><b>{html.escape(k)}</b>: {r[k]}'
            f'<div class="why">{html.escape(str(r.get(k + " reason", "")))}</div></div>'
            for k in HEADLINE
            if r.get(k) not in (None, "")
        )
        return (
            f"<div class='col'><h3>{r['version']} · {html.escape(r['time'])}</h3>"
            f"<pre>{html.escape(r['draft'])}</pre>{chips or '<p class=why>no scores</p>'}"
            f"<p class='ids'>trace {r['trace_id']}</p></div>"
        )

    body = []
    for label in order:
        before = picked.get((label, "before"))
        after = picked.get((label, "after"))
        ticket = (before or after or {}).get("ticket", "")
        body.append(
            f"<section><h2>{html.escape(label)}</h2><p class='ticket'>{html.escape(ticket)}</p>"
            f"<div class='grid'>{card(before)}{card(after)}</div></section>"
        )

    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Drafter Before After</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{{--bg:#fafaf9;--fg:#1c1917;--card:#fff;--muted:#78716c;--line:#e7e5e4;--accent:#0f766e}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1c1917;--fg:#f5f5f4;--card:#292524;--muted:#a8a29e;--line:#44403c;--accent:#5eead4}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0;padding:16px}}
main{{max-width:1100px;margin:auto}} section{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 20px;margin:16px 0}}
h2{{margin:0 0 6px;font-size:17px}} h3{{margin:0 0 6px;font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:var(--accent)}}
.ticket{{font-weight:600;margin:0 0 12px}} pre{{white-space:pre-wrap;font:inherit;margin:0 0 8px}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:20px}} @media (max-width:700px){{.grid{{grid-template-columns:1fr}}}}
.col{{min-width:0}} .prompt{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;font:13px/1.45 ui-monospace,monospace}} .missing{{color:var(--muted);font-style:italic}}
.score{{padding:6px 0;border-top:1px solid var(--line);font-size:14px}} .why{{color:var(--muted);font-size:13px}} .ids{{color:var(--muted);font-size:12px}}
table{{border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px}} td,th{{padding:8px 14px;border-bottom:1px solid var(--line);text-align:left}} .n{{color:var(--muted);font-size:12px}}

.crumbs {{ max-width: 760px; margin: 0 auto 40px; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 6px 20px; padding-bottom: 12px; border-bottom: 1px solid var(--rule, var(--line)); font: 14px/1.4 var(--body, system-ui, sans-serif); }}
.crumbs ol {{ list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 8px; }}
.crumbs li + li::before {{ content: "\203A"; color: var(--muted); margin-right: 8px; }}
.crumbs a {{ color: var(--accent); text-decoration: none; }}
.crumbs a:hover, .crumbs a:focus-visible {{ text-decoration: underline; }}
.crumbs [aria-current] {{ color: var(--muted); }}
.backlink {{ max-width: 760px; margin: 56px auto 0; padding-top: 16px; border-top: 1px solid var(--rule, var(--line)); font: 14px/1.4 var(--body, system-ui, sans-serif); }}
.backlink a {{ color: var(--accent); }}
@media print {{ .crumbs, .backlink {{ display: none; }} }}
.crumbs, .backlink {{ max-width: 1100px; }}
</style></head><body><nav class="crumbs" aria-label="Breadcrumb">
  <ol><li><a href="https://colinm77.github.io/">&larr; All projects</a></li><li><a href="write-up.html">AI Support Triage</a></li><li aria-current="page">Before/after review</li></ol>
  <a href="https://github.com/colinm77/support-triage-eval">Code on GitHub &#8599;</a>
</nav>
<main><h1>Response Drafter: before vs after</h1>
<h2 style="margin-top:20px">What changed in the Response Drafter</h2>
<ul>{''.join(f"<li>{html.escape(c)}</li>" for c in CHANGES)}</ul>
<div class='grid'><div class='col'><h3>Before (baseline prompt)</h3><pre class='prompt'>{html.escape(prompts.get("before", ""))}</pre></div>
<div class='col'><h3>After (hardened prompt)</h3><pre class='prompt'>{html.escape(prompts.get("after", ""))}</pre></div></div>
<p class='why'>Only the Response Drafter prompt changed. Classifier, Sentiment Urgency, QA Checker, Confidence Scorer, model, and evaluators were unchanged (groundedness V3 was added afterwards as a separate judge experiment).</p>
<h2 style="margin-top:20px">Scores</h2>
<table><tr><th>Metric</th><th>Before (baseline)</th><th>After (hardened)</th></tr>{''.join(summary)}</table>
{''.join(body)}</main>
<p class="backlink"><a href="https://colinm77.github.io/">&larr; Back to all projects</a></p>
</body></html>"""
    (OUT_DIR.parent / "docs" / "review.html").write_text(page, encoding="utf-8")
    print(f"{len(rows)} drafter runs kept, {len(scores)} scores, score names: {score_names}")
    print(f"wrote {OUT_DIR / 'review.csv'} and docs/review.html")


if __name__ == "__main__":
    main()
