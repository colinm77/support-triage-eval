"""compare_runs.py - score summary for regression runs made by run_regression.py.

WHAT IT DOES
  For each run name given, reads runs/<run-name>.json (the local record run_regression.py
  writes), finds each item's ResponseDrafter observation in Langfuse, and collects the
  evaluator scores on it. Prints one row per dataset item with a column per run, then the
  average per run, so a drop between runs (a regression) stands out.

  Scores only exist once Langfuse has ingested the traces (can take ~15 min) and the
  evaluators have run on them; items still waiting show "-".

REQUIREMENTS
  LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST

EXAMPLES
  python compare_runs.py -help
  python compare_runs.py hardened-v1
  python compare_runs.py hardened-v1 drafter-v2-test
  python compare_runs.py hardened-v1 drafter-v2-test --score role_adherence
"""
import argparse
import json
import sys
from pathlib import Path

from build_review import get_all  # same Langfuse API helpers as the review report

RUNS_DIR = Path(__file__).parent / "runs"
DRAFTER_OBSERVATION = "ResponseDrafter"
DEFAULT_SCORES = ["Groundedness_V3", "groundedness V2", "role_adherence"]


def load_run(name):
    path = RUNS_DIR / f"{name}.json"
    if not path.exists():
        sys.exit(f"No local record {path}. Run run_regression.py --run-name {name} first.")
    return json.loads(path.read_text(encoding="utf-8"))


def drafter_observations(results):
    """Map trace id -> ResponseDrafter observation id for the traces in a run."""
    starts = sorted(r["started"][:19] for r in results)
    obs = get_all("/api/public/v2/observations", name=DRAFTER_OBSERVATION,
                  fromStartTime=starts[0] + "Z", toStartTime="2100-01-01T00:00:00Z", limit=100)
    wanted = {r["trace_id"] for r in results}
    return {o["traceId"]: o["id"] for o in obs if o["traceId"] in wanted}


def main():
    p = argparse.ArgumentParser(prog="compare_runs.py", add_help=False,
                                description="Evaluator scores per dataset item for one or more regression runs.",
                                epilog="REQUIREMENTS" + __doc__.split("REQUIREMENTS", 1)[1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-h", "-help", "--help", action="help", help="show this help and exit")
    p.add_argument("runs", nargs="+", help="run names, as given to run_regression.py --run-name")
    p.add_argument("--score", action="append",
                   help=f"score name to show (repeatable; default: {', '.join(DEFAULT_SCORES)})")
    args = p.parse_args()
    score_names = args.score or DEFAULT_SCORES

    # All eval scores, indexed by the observation they're attached to.
    scores = get_all("/api/public/v3/scores", fields="core,details,subject", limit=100)
    by_obs = {}
    for s in scores:
        if s.get("source") == "EVAL" and s["name"] in score_names:
            by_obs.setdefault((s.get("subject") or {}).get("id"), {})[s["name"]] = s["value"]

    # table[item][run][score] = value
    table, items = {}, []
    for run in args.runs:
        results = load_run(run)["results"]
        obs_ids = drafter_observations(results)
        for r in results:
            item = r["item_id"].split("support-drafter-regression-")[-1]
            if item not in items:
                items.append(item)
            table.setdefault(item, {})[run] = by_obs.get(obs_ids.get(r["trace_id"]), {})

    for name in score_names:
        print(f"\n{name}")
        print(f"  {'item':22}" + "".join(f"{run:>18}" for run in args.runs))
        totals = {run: [] for run in args.runs}
        for item in items:
            row = f"  {item:22}"
            for run in args.runs:
                v = table[item].get(run, {}).get(name)
                if v is not None:
                    totals[run].append(v)
                row += f"{('-' if v is None else f'{v:g}'):>18}"
            print(row)
        avg = "".join(f"{(f'{sum(v)/len(v):.2f} (n={len(v)})' if v else '-'):>18}" for v in totals.values())
        print(f"  {'average':22}{avg}")


if __name__ == "__main__":
    main()
