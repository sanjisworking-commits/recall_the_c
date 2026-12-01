# M8-Rb — Coverage audit (read-only)

| Item | Value |
|---|---|
| Status | **Prepared. Not run against any shared database.** Checked on 2026-12-01 against a throwaway local Postgres 17 with the migrations applied to `0028` and one row of each shape seeded; the cluster was deleted afterwards. After the relabelling of revision 3 (labels and one column alias only) it was run again the same day on an empty schema at `0028`: every part executes |
| What it is | `M8-Rb-coverage-audit.sql`: eight counting queries inside one `READ ONLY` transaction that ends in `ROLLBACK`. It prints no ids, emails or names |
| Who runs it | the owner. This plan does not ask for production or staging access |
| Why | `M8-Rb-plan.md` R8 would make a recorded, verified payment the source of paid access. Before that can be switched on anywhere, someone has to know how much evidence of payment the database actually holds |

**The audit measures evidence gaps. It cannot certify that `choices` is ready to activate, and no conclusion about any account's access may be drawn from it alone.** Its labels are provisional:

| Label in the output | Means | Does not mean |
|---|---|---|
| candidate coverage record | a captured payment record, not revoked, whose stored interval contains now | "covered". The tier that payment bought is not stored and is not checked; a mandate-authorisation payment is not told apart from a billing-cycle payment |
| no payment record | the evidence is unavailable: a subscription older than the payment-record table, a lost event, a record without an interval | "unpaid" |
| created checkout | a subscription row in status `created` | "unpaid". Whether the provider holds a payment for it is not known from this database |

## Running it

```
psql "$DATABASE_URL" -X -f docs/design/milestones/M8-Rb-coverage-audit.sql
```

- **Run it as a role that is not subject to row-level security.** The three tables have row-level security enabled with no policies, so an ordinary role sees no rows and the audit would report zeros without any error.
- The connection string stays in your environment; it is not pasted into chat, a file or a report.
- Paste the output back as it is: it contains counts, statuses, tiers and timestamps only.

## What each part answers

| Part | Question | Bears on |
|---|---|---|
| A0 | When the first payment record was written, and how many exist | how much history predates the records |
| A1 | Subscriptions by status, tier and whether current | the size of each state in `M8-Rb-decision-table.md` §3 |
| **A2** | **For each live subscription: a candidate coverage record for now / records but no candidate / no record at all** — split by whether the stored period has elapsed and whether the subscription is older than the first record | how far the stored evidence is from R8's determinations; it does not make them |
| A3 | Payment records by payment, refund and dispute state; how many lack an interval, an invoice or a local subscription | which records could serve as coverage as they stand |
| A4 | Current subscriptions whose stored period matches no record exactly | how often today's exact-date match (plan F1) would miss |
| A5 | Created checkouts still current, by age | the size of H3 (plan F4) |
| A6 | Ended subscriptions with a candidate coverage record whose interval is still ahead | the size of R5's case (plan F5) |
| A7, A8 | Provider events by handling state; those left in `processing` or `failed`, by event name | the size of F8; R14 |

## What it cannot show

- Whether a subscription without a record was paid — only the provider can say (plan R9, and a separately approved reconciliation of history).
- The tier a recorded payment bought: the records do not store it (plan F2).
- Anything about authorisation payments versus cycle payments: the records do not distinguish them today.
- Legacy passes and `access_grants`: not part of Playground access and not counted here.

## What happens with the result

It is recorded beside the plan as a measure of the gap. If part A2 shows live subscriptions with no record or no candidate for now, `choices` cannot be activated until each has been resolved with the provider into "covered" or "established absent" (plan §5). **The reverse does not hold: an audit showing a candidate for every subscription certifies nothing** — each candidate still needs its tier and its kind of payment verified by that reconciliation. Any step that writes historical records is a separate decision.
