# Why the agent held $140

[Project overview](README.md) · [Allocation policy](code/policy.py) · [Independent checks](code/evaluation/audit.py)

In `case_643`, the Spanish ad cost **$4.02 per qualifying outcome** against **$8.05** for the English ad. The cheaper ad had verified delivery. The open question was whether the routing audit supported spending the remaining budget.

## What was known on October 24, 2026

The audit covered a fixed cohort of 100 checkouts. Reviewers had found one misroute in 98 reviewed checkouts. Two were unresolved. The request required the worst possible final rate to stay at or below 2%.

| Additional misroutes | Final rate | Meets the limit? |
| ---: | ---: | --- |
| 0 | 1 / 100 = 1% | Yes |
| 1 | 2 / 100 = 2% | Yes |
| 2 | 3 / 100 = 3% | No |

One possible outcome still breached the limit. The request applied the condition to the booking as a whole, so switching back to the English ad would not unlock the budget. The plan allocated **$0** and held **$140**.

## What would change the decision?

Resolve the two checkouts and confirm at most one more misroute in that same cohort. Then recheck the remaining booking conditions. The plan makes no assumption about which outcome is most likely.

To reproduce the reasoning with the challenge data, look up `case_643`, `delivery_2486`, `ad_191` and `secondary-report_2497`. The report was pending at the decision cutoff. Later evidence cannot retroactively authorize that booking.
