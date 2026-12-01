# AI Support Triage: Evaluating and Hardening a Response Drafter

A five-agent customer-support pipeline built in **LangFlow** and traced in **Langfuse**. I measured how often its Response Drafter made things up, fixed it with a strict role contract, and built a regression setup that re-tests any prompt change with one command.

**Full write-up:** [read the write-up](https://colinm77.github.io/support-triage-eval/docs/write-up.html), which covers the problem, approach, evaluation results and lessons.

![The pipeline in LangFlow](docs/images/langflow-pipeline.png)

## Results

On 8 test tickets (4 detailed, 4 vague and high-risk), scored 0 to 1 by my own review:

| Measure | Baseline prompt | Hardened prompt |
|---|---|---|
| Groundedness | 0.25 | 1.00 |
| Role adherence | 0.31 | 1.00 |

Every baseline reply overstepped: promised refunds, claimed engineers were "already working on a fix", guessed at causes, or invented menu steps. The hardened Drafter states only facts from the ticket, asks clarifying questions when details are missing, and routes refunds to a billing specialist. Replies to detailed tickets stayed specific.

The LLM judges were the weak link. They were lenient on the baseline, so I revised the groundedness judge until it matched my reviews on 8 of 8 hardened drafts. The [before/after report](https://colinm77.github.io/support-triage-eval/docs/review.html) shows every draft with its judge and human scores.

## How it works

| Agent | Job |
|---|---|
| Classifier | Sorts the ticket: billing, bug, account access, feature request, how-to or other |
| Sentiment Urgency | Judges tone and business impact |
| **ResponseDrafter** | Writes a draft reply for a human agent to review (the agent under test) |
| QA Checker | Flags claims in the draft that the ticket doesn't support |
| Confidence Scorer | Rates how safe the draft is to send |

Langfuse records every step. Two LLM-as-a-judge evaluators (groundedness and role adherence) score only the ResponseDrafter observation, and I scored each draft by hand to calibrate them.

## Repository

| Path | Contents |
|---|---|
| `docs/` | Write-up, before/after report (`review.html`) and screenshots |
| `flows/` | LangFlow exports: `support-pipeline-baseline.json` (weak prompt) and `support-pipeline-v2.json` (live prompt) |
| `prompts/` | The hardened v1 and live v2 Drafter prompts |
| `eval/` | Regression scripts, the 8-ticket dataset export, `review.csv` and the recorded runs |

## Running the regression

Requires LangFlow running locally, a Langfuse project and Python 3. The scripts use only the standard library.

1. Import `flows/support-pipeline-v2.json` into LangFlow and add your OpenAI key to the five Agent nodes.
2. Set environment variables: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` and `LANGFLOW_API_KEY`.
3. From `eval/`:

```
python create_dataset.py                                   # load the 8 tickets into Langfuse
python run_regression.py --run-name my-run --flow-id <your flow id>
python run_regression.py --run-name try-prompt --flow-id <your flow id> --drafter-prompt ../prompts/drafter_v1_hardened.txt
python compare_runs.py hardened-v1 drafter-v2-test my-run   # scores per ticket, side by side
python build_review.py                                     # rebuild review.csv and docs/review.html
```

`run_regression.py -help` lists all options. Runs appear in Langfuse as dataset experiments; set the evaluators to score new ResponseDrafter observations so their scores show up there.
