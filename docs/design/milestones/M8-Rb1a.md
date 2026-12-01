# M8-Rb batch Rb-1a — Billing safety, provider-independent · record

| Item | Value |
|---|---|
| Status | **Built. Not accepted.** Verification is in §6; the review for local acceptance is §9 and no acceptance is recorded |
| Authority | The owner's direct answer of 2026-12-02, "Approve Rb-1a", to the question put with plan revision 3 (`M8-Rb-plan.md` §5, §7). The approval covers **M-9 and M-13 only**. It is an approval to build, not an acceptance of what was built |
| Branch / PR | `pg-m8rb1a-billing-safety` (worktree `pg-m8rb1a`), cut from the documents branch `pg-m8rb-transitions` at `1f10fbd`, itself cut from the accepted M8-Ra head `5385030`; draft PR against `pg-m8ra-edge-states` |
| Candidate | source `fa5b058`; tests `d4fc43b` (commits, in order: `88d8599` source, `7e7491a` tests, `e0f1970` source, `b9b0a17` tests, `fa5b058` source, `d4fc43b` tests). PR #249 |
| Flags | `PLAYGROUND_TIER_MODEL` `monthly` (default). Nothing in this batch reads the flag |
| Provider | **mocked in every test. Provider behaviour: NOT RUN.** No item here depends on a provider observation |
| Held | Rb-1b, Rb-2, Rb-3, D5-b, D-G2; merge, deployment, every shared-database migration, `choices` activation |

## 1. What was approved and what was built

| Approved (plan §5, batch Rb-1a) | Built | Where |
|---|---|---|
| Provider-event recovery without a further delivery (R14, M-13) | yes — §2 | `subscriptions/webhooks.py`, `webhook_repository.py`, `webhook_postgres.py`, `charge_sync.py`, `reclaim.py`, `webhook_routes.py`, `web/app.py`, `scripts/reclaim_webhook_events.py`, migration `20261202_0029` |
| The per-subscription lock on cancel, plan change and checkout completion (M-9; X4, X5) | yes — §3 | `subscriptions/service.py`, `subscriptions/routes.py` |
| A message instead of a 500 from a busy support reconcile (F9) | yes | `admin/routes.py` |
| Safeguards pinned by tests (R9e; X2, X3) | yes — tests only, no source | `tests/test_billing_safety_rb1a.py` |
| Deterministic tests against a mocked provider | yes — §5 | the same module; `tests/test_subscription_billing_postgres.py` |

Not in this batch, and not touched: the billing page and its template, every Playground view, `entitlements/`, the roster, devices, the coverage record and the tier bought (M-12), the lookup before render (M-7, M-8), the plan-change removal and wording (M-5, M-6), checkout expiry and cancel (M-1, M-2), and everything under `choices`.

## 2. Event recovery (R14)

**Before.** An event was reserved as `processing` and then handled. If the process died in between, the row stayed `processing` for ever; every redelivery was answered "duplicate" and acknowledged, so the provider stopped retrying and the event's work was never done (plan F8).

**Now.**

| Part | How |
|---|---|
| Durable claim with a lease | The claim is the row itself: status `processing`, its attempt count, and the time it was claimed (`updated_at`). It is valid for **5 minutes** (`EVENT_CLAIM_LEASE`); a handler's own work is bounded far below that. Nothing about an event in progress is held only in memory |
| Reclaim needs no delivery | `WebhookProcessor.reclaim_abandoned` lists events whose claim is older than the lease and redoes each from what its row kept. Three triggers, none of them a redelivery of that event: (1) the command `scripts/reclaim_webhook_events.py`; (2) one pass when the hosted application starts, on a worker thread, never delaying or failing start-up; (3) a pass of at most 2 events after any authentic delivery has been answered — after the response, so the provider's acknowledgement is never delayed; hosted on a worker thread, locally on the event loop. A redelivery that meets an expired claim also takes it over, with the delivery in hand |
| One worker per abandoned event | Taking an event over is one compare-and-set on the row: still `processing`, still at the attempt the worker read → attempt + 1 and a new claim time. Of two workers that read the same row exactly one wins; the other does nothing. The per-subscription lock (B1-B02) is taken as on the live path |
| Outcomes need the claim | Every outcome the processor writes — processed, ignored, unmatched, failed — is conditional on the row still being `processing` at the writer's attempt. A handler whose event was taken over cannot overwrite the new owner's outcome; its delivery is answered 503, not acknowledged |
| What the row keeps | Two new nullable columns: the payment and the dispute the delivery named. **Identifiers only; the delivery's content is still not stored.** A `charged` event is redone by fetching that payment and its invoice from the provider; a refund by fetching the payment; a dispute by fetching the dispute |
| An event with no stored identifier | (reserved before the columns existed) Its subscription row is reconciled from the provider; the event is then marked `failed` with `replay_no_reference` — a problem event, visible to support and open to a redelivery. **It is never marked done** |
| A reclaim that cannot finish | A reclaim has no delivery to fall back on. If the provider cannot be reached, a write fails, something unexpected is raised, or the subscription is being reconciled at that moment, **the event is not marked `failed`**: it stays `processing` with the reason recorded on the row and its lease restarted, and a later pass tries again — no sooner than one lease later |
| Bounded attempts | An event may be claimed 5 times in all (`EVENT_MAX_ATTEMPTS`), the first delivery included — so at most 4 reclaim attempts. The next reclaim marks it `failed` / `abandoned`, a problem event visible to support and still open to a redelivery, and stops retrying it |
| Bounds | 20 events per start-up pass, 2 after a delivery, 50 per command run (`--limit`) |

**The schema is optional at run time.** Nothing applies migrations on deploy. `PostgresWebhookEventRepository` asks once per process whether the two columns exist — through `to_regclass`, which resolves the table as its own statements do —; without them the application reserves and processes events exactly as before and keeps no identifiers, so an abandoned `charged`, refund or dispute event becomes a problem event instead of being redone. Tested on a real Postgres with the columns dropped.

**Three faults found and fixed while building (2026-12-02), none of which ran outside the local tests.**

*Nested connection checkout.* The first version asked that schema question while already holding a pooled connection. On a pool of two — one connection holding the per-subscription lock, one for the event row — that was a third checkout: the handler timed out and the event failed. `test_b02_webhook_and_admin_reconcile_finish_with_a_two_connection_pool` (B1) caught it on the throwaway Postgres. The column list is now resolved before any connection is taken; a second Postgres test pins the delivery and reclaim paths on a two-connection pool.

*A reclaim that failed once was given up.* As first committed (`88d8599`), a reclaim that met a provider outage marked the event `failed`, exactly as a live delivery does. For a live delivery that is right — the provider delivers again. For a reclaim it defeated the purpose: nothing but a redelivery retries a `failed` event, and an event old enough to need reclaiming may have none left. It also contradicted R14's own wording ("after a fixed number of failed reclaims"). Found by re-reading the code against the plan before the first push; corrected in `e0f1970` (the row *A reclaim that cannot finish* above), with three tests. The live path is unchanged.

*The after-delivery pass on the local store.* As pushed at `b9b0a17`, the pass that follows a delivery ran on a worker thread whatever the store. Hosted, that is intended: each repository call takes its own pooled connection, and a slow provider must not hold up other requests. Locally the store is SQLite — one connection shared by the whole process — and a second thread on it could interleave with a request's own writes. Found on review; corrected in `fa5b058`: with a Postgres pool the pass runs on a worker thread, without one it runs on the event loop like every other handler. Two tests pin which thread it runs on in each case. Hosted behaviour did not change.

## 3. Locks (M-9)

`cancel_at_cycle_end`, `change_plan` and `complete_checkout` now take the same per-subscription lock as provider events and the support reconcile, **re-read the row inside it, and decide on that row**:

- Cancel and plan change apply their checks (status `active`; not already on that plan; still the account's current subscription) to the row as it is once the lock is held. If a provider event changed it while the request waited, the request sees that; if the checks no longer pass, **nothing is asked of the provider**.
- Checkout completion builds its write on the re-read row, so a `charged` or `activated` event that landed first keeps what it wrote. A verified payment is still recorded on its own row if that row was archived meanwhile.
- If the lock cannot be had within its bounded wait (10 s), the request is refused **and not performed**: the cancel and plan-change forms return to the billing page with the existing message "Could not complete the payment-provider request. Nothing else changed." Checkout completion answers 503 `provider`, the answer it already gives when the provider cannot be reached; the checkout page then shows its existing line "Checkout could not be verified. Nothing further was charged." and enables the Pay button again — it does not retry by itself (§7 D7). No new wording anywhere.
- The support reconcile, which already took the lock, now shows "This subscription is being reconciled right now. Local state was not changed. Try again in a moment." instead of an unhandled error, and writes no audit row for an action it did not take.

## 4. Effects on `monthly` users, each recorded

Nothing in this batch is behind the flag: all of it runs for today's users. **No page, link, form, label or price changes** — §6 row R.

| # | Effect | When a user could notice |
|---|---|---|
| E1 | Cancel, plan change and checkout completion wait up to 10 s for the per-subscription lock | only if a provider event for the same subscription is being handled at that moment: the action completes after it, on the updated row |
| E2 | …and are refused if the lock stays busy for 10 s — which needs a provider event's handler to hold it that long, i.e. the provider answering slower than 10 s (its requests time out at 20 s) | cancel and plan change: the existing "payment-provider request" message; nothing is cancelled or changed, and trying again works. **Checkout completion:** the checkout page's existing line "Checkout could not be verified. Nothing further was charged." although the payment went through; the subscription is still activated by the provider event that held the lock, so the billing page is right on the next view. Before this batch the same slow provider would have made the completion's own request slow or fail in the same way |
| E3 | Cancel and plan change are refused when a provider event changed the subscription while the request waited (no longer `active`, already on that plan, or ended) | the user gets the existing state message instead of a request sent to the provider on stale information |
| E4 | A redelivery that meets a claim older than 5 minutes is processed; before, it was acknowledged without work | nothing visible; an account whose renewal event was lost mid-handling is corrected by the provider's own retry |
| E5 | Abandoned events are redone without a delivery: at start-up, after other deliveries, by the command | nothing visible; a stored period that was stale because its event was lost is corrected. **This makes provider requests (subscription, payment, invoice, dispute fetches) that no delivery asked for** — at most four rounds per abandoned event, each at least five minutes after the last |
| E6 | **First run after a deployment:** events left `processing` by earlier crashes — however old — are taken up, at most 20 at start-up and 2 per later delivery. Their subscription rows are reconciled to the provider's current state; those naming a payment the row did not keep become problem events | accounts whose state had been stale since a lost event are corrected. The audit's parts A7 and A8 (`M8-Rb-coverage-audit.md`) count these events beforehand |
| E7 | A handler that lost its claim answers 503 instead of 200 | nothing; the provider retries and receives "duplicate" |
| E8 | The event table gains two nullable columns (migration `0029`) | nothing; applied by hand, and the application runs without it |
| E9 | Support: a busy reconcile is a message, not an error page | support staff only |

## 5. Tests

**New: `tests/test_billing_safety_rb1a.py` — 58 tests, all against a mocked provider.** A "crash" is an exception no handler in the application catches, raised inside a provider call or just before the event's outcome is written: whatever had not been written stays unwritten.

| Group | Pins |
|---|---|
| Recovery | a crash before any write, and a crash after the payment record and before the outcome, **each completed by the reclaim pass alone with no further delivery**; the lease measured from the claim and unmoved by repeated passes; a fresh claim acknowledged and left alone; a redelivery taking over an expired claim; refund and dispute events redone from their identifiers; an event with no stored payment reconciled and never marked done; the attempt limit; **a provider failure during reclaim retried by a later pass, failed reclaims bounded and ending as a problem event, an unexpected error put off rather than lost**; a busy subscription put off, not failed; events that need no provider closed without calling it; the pass bounded and oldest first |
| One worker | the compare-and-set; **two reclaim passes at once — one reconciliation, one payment record**; a handler that outlives its lease cannot overwrite the new owner and is not acknowledged; an outcome written only while the claim is held; identifiers kept across a failed-then-retried event |
| What is stored | the event row's exact column set; no card number, e-mail, phone or secret in it; an existing SQLite database gains the columns and keeps its rows; migration `0029` additive, nullable, reversible |
| Triggers | a reclaim after an authentic delivery and none after a forged one; the command's wiring, its one line of counts, its non-zero exit when billing is not configured; a failing pass never propagates; the hosted start-up pass, and start-up unaffected when it fails or there is no pool; **the after-delivery pass on the handlers' own thread for the local store and on a worker thread when hosted** |
| Locks | cancel and plan change decide on the row as it is inside the lock; what a concurrent event wrote is kept; nothing asked of the provider for a subscription archived meanwhile; each action refused when the lock is busy **with every row of every table identical before and after**; completion and the `charged` event in both orders leave the same rows and one payment record; the HTTP outcomes; the support reconcile's message with no audit row |
| Safeguards | "Subscribe" refused for every live status × both plans, and when the stored period has long elapsed; a second Subscribe during an open checkout never creates a second subscription; a payment event for an archived checkout recorded against that row only |

**Mutation check (2026-12-02, on the committed tree `d4fc43b`).** Twenty-two safeguards were each removed in turn and the module run: the claim-conditional outcome; the compare-and-set; the re-read inside the lock for cancel, plan change and completion; takeover of an expired claim; the lease; the attempt limit; busy, provider failure and write failure each treated as final instead of put off; a put-off event marked `failed`; the busy lock uncaught in the cancel route, the completion route and the support reconcile; no reclaim after a delivery; a reclaim after a forged delivery; no identifiers stored; a reference-less event marked done; no start-up pass; the after-delivery pass always on a worker thread, and always on the event loop. **Each of the twenty-two was caught by a named test**, and each file was restored after its run (`git status` clean afterwards).

**Postgres (`tests/test_subscription_billing_postgres.py`, integration marker, local only): 8 new tests** — the columns of `0029`; the compare-and-set and the claim-conditional outcome; recovery by the reclaim pass alone, with the charge; two reclaim passes at once from two threads; **a database without `0029`**; the three billing actions on a pool of one connection; refusal while another session holds the advisory lock; delivery and reclaim on a pool of two. (The message of commit `7e7491a` says nine; eight is the count.)

**Re-pinned, by script, none weakened.** Fifteen modules pin the migration head. Each pin moves from `20261103_0028` to `20261202_0029` with a dated comment; the two that also asserted the head's parent (`test_playground_m10.py`, `test_playground_m11.py`) now assert both links of the chain (`0029` → `0028` → `0027`); `test_free_law_choices.py` keeps every assertion about the ledger revision and adds the new link. Modules: `test_devices_m4a`, `test_free_law_choices`, `test_migrations`, `test_playground_m6`, `m7`, `m8`, `m9`, `m10`, `m11`, `r4`, `r5`, `r6`, `test_playground_stage2_observability`, `test_roster_m5a`, `test_roster_m5b`. No other existing assertion changed.

## 6. Verification

| # | Check | Commit | Date | Result |
|---|---|---|---|---|
| L | Full suite, local (`-m "not integration"`), clean checkout of the commit, run twice | `d4fc43b` | 2026-12-02 | **4482 passed, 165 skipped, 22 deselected, 0 failed** both times (507 s, 510 s) |
| C | CI run 46742593121 (`workflow_dispatch`, so the unit step executed) | `d4fc43b` | 2026-12-02 (2026-12-01 UTC) | **4482 passed, 165 skipped, 22 deselected, 0 failed** (937 s) — the same counts as L |
| P | Postgres integration modules on a throwaway local Postgres 17.11, migrations applied to `0029`, run from a clean checkout of the commit | `d4fc43b` | 2026-12-02 | **21 passed** — the 13 of B1 and the 8 new |
| R | Page read-back (`m8/tools/readback_m8.py` with its saves spaced a second apart — §6.1; both tier models): 364 rows — 362 page rows and 2 device-log rows — the page rows compared one by one with the accepted M8-Ra head `5385030` read the same way (`m8/tools/diff_readback_m8.py`); evidence in `proto-comparison-2026-10-19/m8rb1a/` | `d4fc43b` | 2026-12-02 | **362 identical, 0 changed, 0 in one only** |
| M | Mutation check of the new module | `d4fc43b` | 2026-12-02 | 22 of 22 removed safeguards caught |

**How the counts follow from the accepted M8-Ra head.** CI at `0f36525` (run 46151181640, 2026-11-28): 4425 passed, 164 skipped, 14 deselected. Since then: 58 new tests, all passing; 8 new Postgres tests, deselected by the marker; and one existing test that passed then and skips today — `tests/test_calendar_family.py::test_f11_overdue_legend_matches_the_month_grid` skips itself on the 1st and 2nd of a month ("needs a past day in the current month"), and both runs fell on such a day (the 2nd locally, the 1st in UTC). 4425 + 58 − 1 = 4482; 164 + 1 = 165; 14 + 8 = 22 — which accounts for every count. The second local run listed its skips by reason: 155 need Playwright, which is not installed (the Playwright-gated screen tests, NOT RUN as before); 9 need corpus files that are not in the repository; 1 is that Calendar test. (An earlier CI run on `b9b0a17`, 46740667154, was cancelled by the push of the two later commits and gave no result.)

### 6.1 The read-back is not the same on every run — found here, not caused here

Two full runs of the unspaced tool at `d4fc43b` each reported two rows against the accepted head whose body differed while no recorded field did: the Playground home and Manage laws of one `monthly` state, a different state in each run. Investigated before being set aside:

- read on their own, those pages matched the accepted head six times out of six, in both checkouts;
- rendered with the tool's saves inside one second and with them a second apart, **the accepted head `5385030` and this batch gave the same two pairs of hashes**, and the second pair is exactly what the odd runs recorded;
- the difference is the order of the two law cards on those pages, nothing else: the time a law was added is stored to the second, and the order depends on whether two such times are equal.

So it is the tool's speed, on any commit: its saves usually fall within one second and sometimes straddle two. Row R therefore compares both checkouts with the saves spaced (`m8rb1a/tools/readback_spaced.py`, which runs the unmodified tool) — the order real accounts have, since nobody adds two laws within a second. The two unspaced results are kept in the evidence folder with the full account. **Nothing in this batch touches those pages**, and the comparison with the accepted head is clean.

Carried, with why it still applies: the accepted M8-S and M8-Ra evidence (captures, probes, read-back) — row R shows every recorded page identical to the accepted head, and this batch changes no template, stylesheet or view.

**NOT RUN**

| Check | Why |
|---|---|
| Provider behaviour of any kind | authorised in test mode, not yet executed (waits for the owner's test key, webhook secret and plans); nothing in this batch depends on it |
| What the provider does with a 503 from a handler that lost its claim, and its real retry timing | provider checklist E5 |
| Hosted or staging comparison; the migration on any shared database; the reclaim command against a hosted database | not authorised; staging blocked (A5) |
| Postgres under CI | CI has no Postgres service; rows P are local |
| Browser zoom, accessibility scan, screen reader, Playwright-gated tests | no page changed; carried as NOT RUN from M8-Ra |
| Load: many abandoned events, many workers | bounded by design (limits in §2); not measured |

## 7. Differences from the plan's wording, and limits

| # | Plan (R14) | Built | Why |
|---|---|---|---|
| D1 | "the same pass run once when the application starts" | hosted (Postgres pool) only | local SQLite is one process on one shared connection; a background pass there would race the developer's own requests for no benefit. The command and the after-delivery pass run on both |
| D2 | recovery "by a scheduled job" | **the schedule itself is not set up** — no deployment is authorised. Until it is, recovery happens at start-up and after the next authentic delivery of any event | a quiet period with no deliveries and no restart leaves an abandoned event waiting; the command closes that gap once scheduled |
| D3 | — | an event marked `failed` **on the live path** is retried only by the provider's redelivery, as before; the reclaim pass does not take `failed` events | R14 is about work abandoned mid-handling. A live `failed` event was answered 503, so the provider retries it (documented: for 24 hours), and it is visible to support. A reclaim's own failures are not marked `failed` (§2) |
| D4 | "a payment yields exactly one coverage record" | one *charge* record, as today's table defines it — unique per payment | the coverage record with the tier bought is M-12 (Rb-1b), not built |
| D5 | — | the replay of a `charged` event reads the payment from the provider rather than from the delivery, so its recorded status is the payment's current one | provider truth; whether the two can differ is provider checklist E1 |
| D6 | — | `_resubscribe` (re-reading a terminal row that is still current before a new subscription) is not put under the lock | the shape is the synthetic one of H1; left for R13 / Rb-3 |
| O1 | — | **Observation, not changed:** provider deliveries are handled on the application's event loop — the delivery's own provider requests run there, as before this batch. Only the new reclaim passes run off it when hosted | pre-existing; moving delivery handling off the loop is a hardening matter, not R14 |
| O2 | — | **Observation, not changed:** the order of two laws on the Playground home and Manage laws depends on whether they were added in the same second (§6.1) | pre-existing; no real account is affected, the read-back tool is. Making the order explicit, or spacing the tool's saves for good, is for the programme to decide |
| O3 | — | **Observation, not changed:** `test_f11_overdue_legend_matches_the_month_grid` does not run on the 1st and 2nd of a month (§6). It is a skip, not a failure, and it is the suite's own; but on those days the Calendar's overdue legend is unverified | pre-existing (M6); a member of the date-dependence family corrected in M8-S, which looked for failures, not skips |
| D7 | — | when checkout completion is refused because the lock stayed busy, the checkout page shows "Checkout could not be verified" and does not retry; the subscription is activated by the provider event all the same | making the page wait or retry is a page change, outside this batch. Recorded for Rb-1b / Rb-2, where the billing page's unconfirmed states are designed (R11: "We're confirming your payment") |

## 8. Before any deployment (none is asked for)

1. Run the coverage audit's parts A7 and A8 to see how many events are waiting (E6).
2. Apply migration `0029` by hand. The application works without it, but keeps no identifiers until it is applied and the process restarted.
3. Schedule `scripts/reclaim_webhook_events.py` (D2).
4. Expect E6 on the first start.

## 9. Review for local acceptance

Prepared for the owner; **no acceptance is recorded**.

- The approved scope is complete: M-9, M-13, the support message, the pinned safeguards, the deterministic tests.
- Open against it: D1–D7 and the observations O1–O3 of §7; the NOT RUN rows of §6; the schedule (D2) and the migration, which are deployment matters.
- Not changed by acceptance: Rb-1b, Rb-2, Rb-3, D5-b and D-G2 stay held; the plan as a whole stays unapproved; the activation blockers H2, H3, 5-6b, 5-13 stand.

## 10. Owner sign-off

None recorded. Sign-off is recorded only against the owner's direct answer.
