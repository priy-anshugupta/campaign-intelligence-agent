# Campaign Intelligence Agent

**HackerRank Orchestrate · Are the Campaigns Working?**

**Ranked #42 out of 4,448 · Top 1% · 81.5/100**

Which ads should get the next dollar? This Python agent turns campaign briefs, delivery records, creative assets and incomplete outcome reports into a spending plan. Each recommendation names what to fund, how much to hold and what evidence could change the decision.

[Quick start](#quick-start) · [Worked example](DECISION.md) · [Run guide](code/README.md) · [Evaluation](#evaluation)

> **A cheaper ad can still be a bad booking.** In one campaign, the Spanish ad cost $4.02 per outcome against $8.05 for the English ad. Two unresolved checkouts could push the routing error rate to 3%, above a 2% limit. The agent held all $140. [See the three possible outcomes →](DECISION.md)

## Competition results

| AI interview | Output CSV | Code ZIP | Chat transcript | Final score |
| :---: | :---: | :---: | :---: | :---: |
| 27.0 / 30 | 24.8 / 30 | 20.7 / 30 | 9.1 / 10 | **81.5 / 100** |

## How a decision is made

```mermaid
flowchart LR
    A[Campaign request] --> B[Evidence at cutoff]
    B --> C[Creative inspection]
    B --> D[Allocation policy]
    C --> D
    D --> E[Plan writer]
    E --> F[Semantic review]
    F --> G[Mechanical audit]
    H[(Source records)] --> B
    H --> G
    G --> I[CSV and reports]
```

1. **Reconstruct the decision date.** The [source loader](code/sources.py) reads eight SQLite databases, filters records by publication and effective dates, and separates comparison evidence from eligible inventory.
2. **Check what viewers saw.** [Media inspection](code/media.py) uses OpenCV to extract frames from played windows. The agent checks placement requirements against the relevant creative.
3. **Account for every dollar.** The [policy](code/policy.py) computes metrics and applies eligibility rules, shared caps and pending-outcome limits. It keeps completed A/B findings separate from proposed experiments.
4. **Explain and verify.** The [agent](code/agent.py) gives the writer a funding ledger and checks its claims. A separate [auditor](code/evaluation/audit.py) queries original records to verify calculations, evidence references and allocations.

## Quick start

Use Python 3.11+ and the original [HackerRank challenge dataset](https://github.com/interviewstreet/hackerrank-orchestrate-december26). Access to the starter repository may be required. Place `dataset/` beside `code/` after cloning. The dataset, credentials and generated submission artifacts stay local.

```sh
git clone https://github.com/priy-anshugupta/campaign-intelligence-agent.git
cd campaign-intelligence-agent
python -m pip install -r code/requirements.txt

# After adding dataset/ at the repository root
python -B -m unittest discover code/tests
python code/main.py --mock
```

The offline run needs no API key. For a paid pilot, see the [live setup and spending controls](code/README.md#live-runs-incur-api-charges).

## Evaluation

| Check | Result |
| --- | --- |
| Local regression suite | 54 tests passed |
| Offline coverage | 37 worked samples and 500 scored requests |
| Deliberately corrupted plans | 36 of 36 detected |
| Submitted live run | 464 PASS · 36 REVIEW · 0 mechanical failures |

The submitted run used `gpt-6-luna` on Flex. The local usage report recorded 2,920 calls and 15,795,936 tokens. Metered usage cost an estimated **$1.21**. Twenty attempts lacked usage data, so the final bill may differ.

**What a pass means.** The mechanical audit checks the numbers and source links. A separate model pass reviews the explanation and can request one revision. Both passes that generate and review prose use the same model, so they can share a blind spot. Short visual cues can also fall between sampled frames. Review flags identify claims that need examination against the original evidence.
