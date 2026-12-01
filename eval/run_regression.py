"""run_regression.py - run the Langfuse regression dataset through the LangFlow pipeline.

WHAT IT DOES
  1. Reads every item of the Langfuse dataset (default: support-drafter-regression).
     Each item's input is {"ticket": "..."}.
  2. Sends each ticket to the LangFlow "Support Triage Pipeline" through LangFlow's API,
     in its own session, so the full 5-agent pipeline runs exactly as in the Playground.
     Optional "tweaks" override the Response Drafter's prompt for this run only,
     so you can test a new prompt without editing the flow.
  3. Finds the Langfuse trace that the run produced and links it to the dataset item as
     part of a named DATASET RUN (Langfuse: Datasets > <dataset> > Runs).
  4. Saves a local record of the run (ticket, draft, trace id) to runs/<run-name>.json.

  Your Langfuse evaluators (groundedness, role_adherence) score the new ResponseDrafter
  observations as usual; their scores then show up on the dataset run, and runs with
  different names can be compared side by side in Langfuse.

REQUIREMENTS (environment variables)
  LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST   Langfuse project keys
  LANGFLOW_API_KEY                                          LangFlow > Settings > LangFlow API Keys

EXAMPLES
  python run_regression.py -help
  python run_regression.py --run-name hardened-v1
  python run_regression.py --run-name drafter-v2-test --drafter-prompt new_prompt.txt
  python run_regression.py --run-name quick-check --items refund-demand,how-to-add-user
  python run_regression.py --run-name try-it --dry-run      (runs LangFlow, links nothing)
"""
import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DATASET = "support-drafter-regression"
DEFAULT_FLOW_ID = "8a4c5e02-4b3b-4f6c-b911-9a7cd51fbb1c"  # Support Triage Pipeline
DEFAULT_LANGFLOW_URL = "http://localhost:7860"
DRAFTER_NAMES = {"ResponseDrafter", "Response Drafter"}  # display name of the Drafter node in LangFlow
DRAFTER_OBSERVATION = "ResponseDrafter"  # its observation name in Langfuse
RUNS_DIR = Path(__file__).parent / "runs"


# ---------------------------------------------------------------- HTTP helpers

def http(method, url, headers, body=None, timeout=300):
    """Send a JSON request and return the parsed JSON response (exit with a clear error on failure)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        sys.exit(f"{method} {url} failed: HTTP {e.code} {e.read()[:400].decode(errors='replace')}")
    except urllib.error.URLError as e:
        sys.exit(f"{method} {url} failed: {e.reason} (is the service running?)")


def need_env(name):
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Missing environment variable {name}. See: python run_regression.py -help")
    return value


class Langfuse:
    """Minimal Langfuse public-API client (basic auth with the project key pair)."""

    def __init__(self):
        self.host = need_env("LANGFUSE_HOST").rstrip("/")
        token = base64.b64encode(
            f'{need_env("LANGFUSE_PUBLIC_KEY")}:{need_env("LANGFUSE_SECRET_KEY")}'.encode()).decode()
        self.headers = {"Authorization": f"Basic {token}"}

    def get(self, path, **params):
        return http("GET", f"{self.host}{path}?{urllib.parse.urlencode(params)}", self.headers)

    def post(self, path, body):
        return http("POST", f"{self.host}{path}", self.headers, body)

    def dataset_items(self, dataset):
        items, page = [], 1
        while True:
            r = self.get("/api/public/dataset-items", datasetName=dataset, limit=50, page=page)
            items += [i for i in r["data"] if i.get("status", "ACTIVE") == "ACTIVE"]
            if page >= r.get("meta", {}).get("totalPages", 1):
                return items
            page += 1

    def find_drafter_trace(self, ticket, since_iso, until_iso):
        """Fallback when LangFlow doesn't report the trace id: match the ResponseDrafter
        observation whose input contains this ticket, inside the run's time window."""
        r = self.get("/api/public/v2/observations", name=DRAFTER_OBSERVATION, fields="core,basic,io",
                     fromStartTime=since_iso, toStartTime=until_iso, limit=100)
        needle = ticket.strip()[:60]
        for o in r.get("data", []):
            if needle and needle in str(o.get("input")):
                return o["traceId"]
        return None


class LangFlow:
    """Minimal LangFlow API client (x-api-key auth)."""

    def __init__(self, url):
        self.url = url.rstrip("/")
        self.headers = {"x-api-key": need_env("LANGFLOW_API_KEY")}

    def drafter_node_id(self, flow_id):
        """Find the Response Drafter component id, needed to send prompt tweaks to it."""
        flow = http("GET", f"{self.url}/api/v1/flows/{flow_id}", self.headers)
        for node in flow["data"]["nodes"]:
            if node["data"]["node"].get("display_name") in DRAFTER_NAMES:
                return node["id"]
        sys.exit(f"No node named {sorted(DRAFTER_NAMES)} in flow {flow_id}")

    def run(self, flow_id, ticket, session_id, tweaks):
        body = {"input_value": ticket, "input_type": "chat", "output_type": "chat",
                "session_id": session_id}
        if tweaks:
            body["tweaks"] = tweaks
        return http("POST", f"{self.url}/api/v1/run/{flow_id}?stream=false", self.headers, body)


# ---------------------------------------------------------------- response parsing

def chat_text(run_response):
    """The text the flow sent to Chat Output (our Final Report: draft + QA + confidence)."""
    try:
        out = run_response["outputs"][0]["outputs"][0]
        return (out.get("results", {}).get("message", {}).get("text")
                or out.get("outputs", {}).get("message", {}).get("message") or "")
    except (KeyError, IndexError):
        return ""


def draft_from_report(report):
    """Pull the 'Draft Reply' section out of the Final Report text."""
    m = re.search(r"##\s*Draft Reply\s*(.*?)(?:\n##\s|\Z)", report, re.S)
    return (m.group(1) if m else report).strip()


def trace_id_from(run_response):
    """LangFlow stamps messages with the Langfuse trace id; find it anywhere in the response."""
    m = re.search(r'"langfuse_trace_id":\s*"([0-9a-f]{32})"', json.dumps(run_response))
    return m.group(1) if m else None


# ---------------------------------------------------------------- main

def parse_args():
    p = argparse.ArgumentParser(
        prog="run_regression.py",
        description="Run the Langfuse regression dataset through the LangFlow pipeline and "
                    "record it as a named dataset run in Langfuse.",
        epilog="REQUIREMENTS" + __doc__.split("REQUIREMENTS", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    p.add_argument("-h", "-help", "--help", action="help", help="show this help and exit")
    p.add_argument("--run-name", default=None,
                   help="name of the dataset run in Langfuse, e.g. hardened-v1 "
                        "(default: run-YYYYMMDD-HHMM). Reuse a name to add to that run.")
    p.add_argument("--description", default="", help="optional note saved on the dataset run")
    p.add_argument("--dataset", default=DEFAULT_DATASET, help=f"Langfuse dataset (default: {DEFAULT_DATASET})")
    p.add_argument("--flow-id", default=DEFAULT_FLOW_ID, help="LangFlow flow id (default: Support Triage Pipeline)")
    p.add_argument("--langflow-url", default=DEFAULT_LANGFLOW_URL, help=f"default: {DEFAULT_LANGFLOW_URL}")
    p.add_argument("--drafter-prompt", metavar="FILE",
                   help="text file with Response Drafter instructions to use for THIS run only "
                        "(sent as a LangFlow tweak; the saved flow is not changed)")
    p.add_argument("--items", help="comma-separated item ids to run, e.g. refund-demand,data-loss "
                                   "(default: all). Ids may omit the dataset-name prefix.")
    p.add_argument("--limit", type=int, help="run only the first N items")
    p.add_argument("--dry-run", action="store_true",
                   help="run the tickets through LangFlow but do not create the Langfuse dataset run")
    p.add_argument("--wait-minutes", type=float, default=20,
                   help="if LangFlow doesn't report a trace id, how long to wait for the trace to "
                        "appear in Langfuse before giving up on linking it (default: 20)")
    return p.parse_args()


def main():
    args = parse_args()
    run_name = args.run_name or datetime.now().strftime("run-%Y%m%d-%H%M")
    lf, flow = Langfuse(), LangFlow(args.langflow_url)

    # 1. Dataset items to run.
    items = lf.dataset_items(args.dataset)
    if args.items:
        wanted = {w.strip() for w in args.items.split(",")}
        items = [i for i in items if i["id"] in wanted or i["id"].removeprefix(f"{args.dataset}-") in wanted]
    if args.limit:
        items = items[: args.limit]
    if not items:
        sys.exit("No dataset items matched.")

    # 2. Optional prompt override for the Response Drafter (this run only).
    tweaks = None
    if args.drafter_prompt:
        prompt = Path(args.drafter_prompt).read_text(encoding="utf-8")
        tweaks = {flow.drafter_node_id(args.flow_id): {"system_prompt": prompt}}

    print(f'Dataset run "{run_name}" - {len(items)} items'
          f'{" (prompt override: " + args.drafter_prompt + ")" if tweaks else ""}'
          f'{" [dry run]" if args.dry_run else ""}')

    results, unlinked = [], []
    for item in items:
        short_id = item["id"].removeprefix(f"{args.dataset}-")
        ticket = item["input"]["ticket"] if isinstance(item["input"], dict) else str(item["input"])
        started = datetime.now(timezone.utc)
        t0 = time.time()
        response = flow.run(args.flow_id, ticket, session_id=f"{run_name}-{short_id}", tweaks=tweaks)
        report = chat_text(response)
        result = {
            "item_id": item["id"], "ticket": ticket, "draft": draft_from_report(report),
            "final_report": report, "trace_id": trace_id_from(response),
            "started": started.isoformat(), "seconds": round(time.time() - t0, 1),
        }
        results.append(result)
        print(f"  {short_id:22} ran in {result['seconds']:5}s  trace {result['trace_id'] or '(pending)'}")
        if not result["trace_id"]:
            unlinked.append(result)

    # 3. Fallback: look up traces LangFlow didn't report (Langfuse can take minutes to ingest).
    deadline = time.time() + args.wait_minutes * 60
    while unlinked and time.time() < deadline:
        print(f"  waiting for {len(unlinked)} trace(s) to appear in Langfuse...")
        time.sleep(60)
        until = (datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for r in list(unlinked):
            tid = lf.find_drafter_trace(r["ticket"], r["started"][:19] + "Z", until)
            if tid:
                r["trace_id"] = tid
                unlinked.remove(r)
                print(f"  found trace for {r['item_id']}: {tid}")

    # 4. Link each trace to its dataset item as part of the named dataset run.
    if not args.dry_run:
        for r in results:
            if not r["trace_id"]:
                continue
            lf.post("/api/public/dataset-run-items", {
                "runName": run_name,
                "runDescription": args.description or None,
                "datasetItemId": r["item_id"],
                "traceId": r["trace_id"],
                "metadata": {"drafter_prompt_override": args.drafter_prompt},
            })

    # 5. Local record of the run.
    RUNS_DIR.mkdir(exist_ok=True)
    out_file = RUNS_DIR / f"{run_name}.json"
    out_file.write_text(json.dumps({"run_name": run_name, "dataset": args.dataset,
                                    "drafter_prompt_override": args.drafter_prompt,
                                    "dry_run": args.dry_run, "results": results}, indent=2),
                        encoding="utf-8")

    linked = sum(1 for r in results if r["trace_id"])
    print(f"Done: {len(results)} ran, {linked} linked{' (dry run: nothing linked)' if args.dry_run else ''}.")
    if unlinked:
        print(f"  Not linked (trace never appeared): {', '.join(r['item_id'] for r in unlinked)}")
    print(f"  Local record: {out_file}")
    if not args.dry_run:
        print(f"  In Langfuse: Datasets > {args.dataset} > Runs > {run_name}. "
              "Evaluator scores appear once the evaluators have run on the new traces.")


if __name__ == "__main__":
    main()
