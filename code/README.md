# Running the campaign agent

[Project overview](../README.md) · [Worked example](../DECISION.md)

Run commands from the repository root with Python 3.11 or newer. The local test environment used Python 3.13. On Windows, use `py` in place of `python` if needed. Install the pinned packages with `python -m pip install -r code/requirements.txt`.

## Inputs

Copy the original challenge `dataset/` directory into the repository root. Keep its CSV headers, campaign briefs, databases and media together. The loader reads `dataset/output.csv` for the output contract. The agent writes its own live `output.csv` one directory higher.

## Offline checks

| Command | What it checks |
| --- | --- |
| `python -B -m unittest discover code/tests -v` | Cutoffs, bounds, prices, malformed responses and retry behavior |
| `python code/main.py --mock --samples` | The 37 worked examples with simulated model responses |
| `python code/main.py --mock` | Samples, 500 scored inputs and deliberate corruptions of copied plans |
| `python code/evaluation/main.py --mock` | Re-evaluation of matching offline artifacts without generating responses |

The mock client runs local fixtures through the response schemas. It exercises planning and evaluation without testing real model judgment. Sample answers are used during evaluation. Look inside `.runs/mock/{samples,scored}/<fingerprint>/` for `plans.csv`, `summary.json`, reports and traces. The mutation results live in `mutations/proof.json` under the scored run.

## Live runs incur API charges

Only use data you have permission to send to OpenAI. The client sends selected campaign records, ad copy and images or sampled frames. Copy `code/config.env.example` to `.env` at the project root only if the file does not exist. Add your key privately. The template selects `gpt-6-luna`. Check account access and any process-level model override before running.

```sh
# Seven worked cases
python code/main.py --live --pilot

# All 500 scored requests
python code/main.py --live
```

Luna uses Flex without Standard fallback. Its local guard defaults to USD 3 and shares `.runs/live/luna.sqlite` across runs. `LUNA_LIMIT_USD` sets the limit and `PLAN_WORKERS` controls concurrency. The guard reserves for each request, reconciles measured usage and retains uncertain charges. It cannot see other account activity. Check provider billing for the actual cost.

## Resume and inspect

Repeat the same command after an interruption. The runner reuses matching completed checkpoints under `.runs/live/`. Changes to Python sources, data, model or selected requests can change the fingerprint. The `--fresh` flag forces regeneration and can incur additional charges.

A complete live scored run that passes mechanical validation replaces these local files. Back up earlier results together before rerunning.

| Path | Contents |
| --- | --- |
| `output.csv` | One plan per request |
| `code/evaluation/traces/` | Per-case evidence and model decisions |
| `code/evaluation/evaluation.md` | Verdicts and disputed claims |
| `code/evaluation/usage_report.md` | Usage, retries and estimated spend |

For a `REVIEW`, compare the disputed sentence with the dated records and media in the trace. Check whether it changes eligibility, funding or the proposed experiment. Correct confirmed defects in the producer and regenerate the affected plans. Preserve the matching reports and traces. The CLI performs no upload.
