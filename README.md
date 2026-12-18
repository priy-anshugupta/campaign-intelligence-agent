<h1 align="center"><img src="campaign.svg" width="100%" alt="Campaign Intelligence Agent — HackerRank Orchestrate · #42 of 4,448 · Top 1% · 81.5/100"></h1>

<p align="center"><strong>Which ads should get the next dollar, and when should the budget stay put?</strong></p>
<p align="center">
  <a href="#quick-start">Quick start</a> &nbsp; · &nbsp;
  <a href="DECISION.md">Worked example</a> &nbsp; · &nbsp;
  <a href="#architecture">Architecture</a> &nbsp; · &nbsp;
  <a href="#results">Results</a> &nbsp; · &nbsp;
  <a href="code/README.md">Run guide</a>
</p>

This Python agent gives campaign managers a spending plan for each market, the records behind each decision and the conditions for releasing any money held back. It uses only evidence available at the request’s `as_of` cutoff.

## Why the cheaper ad didn’t get the $140

In [case 643](DECISION.md), the Spanish ad delivered a qualifying outcome for **$4.02**. The English ad cost **$8.05**. The Spanish ad looked like the winner until the agent checked the routing audit.

| What the audit showed | What it meant for the booking |
| --- | --- |
| 1 misroute in 98 reviewed checkouts | 2 of the original 100 were still unresolved. |
| 2% maximum error rate | Only one more misroute could fit under the cap. |
| 3% worst case | The booking required the whole cohort to pass even in the worst case. |

**Decision · $0 booked, $140 held.** The agent would reconsider once the audit established that at most one of the two remaining checkouts was misrouted. [Follow the calculation →](DECISION.md)

## Architecture

```mermaid
flowchart TD
    A[Campaign brief and dated records] --> B[Evidence available at cutoff]
    B --> C[Inspect images and video frames]
    B --> D[Compute metrics and enforce caps]
    C --> D
    D --> E[Write plan and review claims]
    A --> F[Recalculate from source records]
    E --> F
    F --> G[Allocation CSV, traces and reports]
```

| Stage | Responsibility | Source |
| --- | --- | --- |
| Evidence | Query eight SQLite databases and enforce publication and effective dates. | [Sources](code/sources.py) |
| Creative review | Use OpenCV to sample the video windows viewers actually saw. Check the placement terms. | [Media](code/media.py) |
| Allocation | Apply shared caps and quality limits. Separate completed A/B findings from proposed tests. | [Policy](code/policy.py) |
| Writing | Give the model a funding ledger and verify claims against the resulting decisions. | [Agent](code/agent.py) · [Claims](code/claims.py) |
| Evaluation | Recalculate metrics, check eligibility and reconcile allocations against original records. | [Auditor](code/evaluation/audit.py) |

## Quick start

Use **Python 3.11+**. The offline run requires the original [HackerRank dataset](https://github.com/interviewstreet/hackerrank-orchestrate-december26) and **no API key**. Access to the starter repository may be restricted.

```sh
git clone https://github.com/priy-anshugupta/campaign-intelligence-agent.git
cd campaign-intelligence-agent
python -m pip install -r code/requirements.txt
```

Place `dataset/` alongside `code/`, then run the tests and simulated pipeline.

```sh
python -B -m unittest discover code/tests
python code/main.py --mock
```

Inspect `.runs/mock/` for plans, traces and reports. For a paid pilot, follow the [live setup and spending controls](code/README.md#live-runs-incur-api-charges). Credentials, data and generated outputs stay outside Git.

## Results

**HackerRank Orchestrate · Are the Campaigns Working?**

Ranked **42nd of 4,448** participants, in the **top 1%**.

| AI interview | Output CSV | Code ZIP | Chat transcript | Final score |
| :---: | :---: | :---: | :---: | :---: |
| 27.0 / 30 | 24.8 / 30 | 20.7 / 30 | 9.1 / 10 | **81.5 / 100** |

### Internal evaluation

| Check | Result |
| --- | --- |
| Submitted live run | **500 plans** · 464 PASS · 36 REVIEW · 0 mechanical failures |
| Regression suite | 54 tests passed |
| Offline coverage | 37 worked samples and 500 scored requests |
| [Deliberately corrupted plans](code/evaluation/mutations.py) | 36 of 36 detected |

**Where judgment still matters.** The writer and semantic reviewer use the same model and can repeat the same mistake. Frame sampling can also miss a brief visual cue. A REVIEW flag calls for checking the disputed claim against the records or replaying the relevant footage.

<details>
<summary><strong>Model usage and cost</strong></summary>

The submitted run used `gpt-6-luna` on Flex. The usage report recorded 2,920 calls and 15,795,936 tokens. Estimated metered cost was **$1.21**. Twenty attempts lacked usage data, so the final bill may differ.

</details>
