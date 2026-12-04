# M8-Rb batch Rb-1a — Billing safety, provider-independent · record

| Item | Value |
|---|---|
| Status | **Built. Not accepted.** Verification is in §6; the review for local acceptance is §9 and no acceptance is recorded. A defect found on review on 2026-12-04 is corrected and the candidate changed with it — §6.3. A further gap, found by an independent read, is corrected at the owner's direction and the candidate changed again — §6.4 |
| Authority | The owner's direct answer of 2026-12-02, "Approve Rb-1a", to the question put with plan revision 3 (`M8-Rb-plan.md` §5, §7). The approval covers **M-9 and M-13 only**. It is an approval to build, not an acceptance of what was built |
| Branch / PR | `pg-m8rb1a-billing-safety` (worktree `pg-m8rb1a`), cut from the documents branch `pg-m8rb-transitions` at `1f10fbd`, itself cut from the accepted M8-Ra head `5385030`; draft PR against `pg-m8ra-edge-states` |
| Candidate | source `fa5b058`; tests `d4fc43b` (commits, in order: `88d8599` source, `7e7491a` tests, `e0f1970` source, `b9b0a17` tests, `fa5b058` source, `d4fc43b` tests). PR #249 |
| Candidate from 2026-12-04 | source `a03b257` (on top of `689bc21` and `fa5b058`); tests `bc9ccff`; tooling `1235344` — the code and tests at the head of `pg-m8rb1a-determinism`, draft PR #250 against this batch's branch. PR #249 itself is still at `3a33d8b` — §6.3, §6.4. (As §6.3 was written the candidate was source `689bc21`, tests `092358e`.) |
| Flags | `PLAYGROUND_TIER_MODEL` `monthly` (default). Nothing in this batch reads the flag |
| Provider | **mocked in every test. Provider behaviour: NOT RUN.** No item here depends on a provider observation |
| Held | Rb-1b, Rb-2, Rb-3, D5-b, D-G2; merge, deployment, every shared-database migration, `choices` activation |
| Follow-up | 2026-12-02, branch `pg-m8rb1a-determinism` (from `3a33d8b`): observations O2 and O3 corrected in tests and tooling only — §6.2. 2026-12-04, the same branch, after review: the lease race corrected in the source, two test exceptions removed, the read-back given a reference instant; published as draft PR #250 — §6.3. Later that day, at the owner's direction: a claimer is given the attempt its own statement wrote — §6.4. Not accepted |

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
| One worker per abandoned event | Taking an event over is one compare-and-set on the row: still `processing`, still at the attempt the worker read, **and its claim still older than the lease** (the last added on 2026-12-04, below) → attempt + 1 and a new claim time. Of two workers that read the same row exactly one wins; the other does nothing. The per-subscription lock (B1-B02) is taken as on the live path |
| Outcomes need the claim | Every outcome the processor writes — processed, ignored, unmatched, failed — is conditional on the row still being `processing` at the writer's attempt — **the attempt its own claiming statement wrote** (the fifth fault, below). A handler whose event was taken over cannot overwrite the new owner's outcome; its delivery is answered 503, not acknowledged |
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

**A fourth, found on review (2026-12-04) and fixed in `689bc21`; it had not run outside the local tests either.**

*A claim renewed after a scan could still be taken over.* The takeover checked the status and the attempt the caller had read. A reclaim that puts an event off keeps both and restarts the lease (the row *A reclaim that cannot finish*), so a pass that had listed the event before the put-off could take it straight after: a retry with no lease in between, against that row's own rule. It needs a holder still at work after its lease has run out — its work is bounded far below the lease, so a stalled process, not ordinary slowness — and it was found by reading, not seen. The lease is now part of the compare-and-set in both stores (`updated_at <= limit` on Postgres; `julianday(updated_at) <= julianday(limit)` on SQLite, where the stamps are ISO text), and `claim_stale` takes the limit as a required argument. The holder had finished by the time of the second takeover, so the two never worked on the event together, and outcomes were written only under the claim throughout. Tests and evidence: §6.3, `proto-comparison-2026-10-19/m8rb1a/lease-recheck/`.

**A fifth, found by an independent read of the takeover code (2026-12-04) and fixed in `a03b257` at the owner's direction; found by reading, not seen to happen.**

*A claimer learnt which attempt it held from a second read of the row.* In the SQLite store the three claiming statements — the first reservation, the retry of a `failed` event, the takeover — wrote the claim, committed, and then read the row back; in both stores `fill_references`, the statement after a redelivery's claim, returned the row as it was by then. A worker held up for longer than the lease between its claiming statement and that read, while another worker took the event, was told it held the other's attempt — and its outcome was then accepted for an event it no longer held, against the row *Outcomes need the claim*. It needs a process stalled for a whole lease between two adjacent statements; it was found by reading and reproduced with a hook, not seen. Each claim now hands back what its own statement wrote: the SQLite statements end in `RETURNING` and the row is not read again; `fill_references` returns the event it was given with the two identifiers as the row holds them, and nothing else of the row. On Postgres the claims already returned what they wrote; only `fill_references` changed there. The statements' conditions are unchanged, so who gets an event is as it was. **The local store now needs SQLite 3.35 or later** (`RETURNING`); the hosted application keeps events in Postgres. Tests and evidence: §6.4, `proto-comparison-2026-10-19/m8rb1a/claim-readback/`.

*A note of 2026-12-04 on "outside the local tests", above.* Those words were written before the hosting integration's preview environments were noticed (§6.3): every pushed commit of this batch's branches has been built into one, and what such an environment is connected to is not known here. What the words can be relied on for is this: each fault was found by a test or by reading, and none was observed in a running system.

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

**New: `tests/test_billing_safety_rb1a.py` — 58 tests (67 cases from 2026-12-04, §6.3; 76 from §6.4), all against a mocked provider.** A "crash" is an exception no handler in the application catches, raised inside a provider call or just before the event's outcome is written: whatever had not been written stays unwritten.

| Group | Pins |
|---|---|
| Recovery | a crash before any write, and a crash after the payment record and before the outcome, **each completed by the reclaim pass alone with no further delivery**; the lease measured from the claim and unmoved by repeated passes; a fresh claim acknowledged and left alone; a redelivery taking over an expired claim; refund and dispute events redone from their identifiers; an event with no stored payment reconciled and never marked done; the attempt limit; **a provider failure during reclaim retried by a later pass, failed reclaims bounded and ending as a problem event, an unexpected error put off rather than lost**; a busy subscription put off, not failed; events that need no provider closed without calling it; the pass bounded and oldest first |
| One worker | the compare-and-set; **two reclaim passes at once — one reconciliation, one payment record**; a handler that outlives its lease cannot overwrite the new owner and is not acknowledged; an outcome written only while the claim is held; identifiers kept across a failed-then-retried event |
| What is stored | the event row's exact column set; no card number, e-mail, phone or secret in it; an existing SQLite database gains the columns and keeps its rows; migration `0029` additive, nullable, reversible |
| Triggers | a reclaim after an authentic delivery and none after a forged one; the command's wiring, its one line of counts, its non-zero exit when billing is not configured; a failing pass never propagates; the hosted start-up pass, and start-up unaffected when it fails or there is no pool; **the after-delivery pass on the handlers' own thread for the local store and on a worker thread when hosted** |
| Locks | cancel and plan change decide on the row as it is inside the lock; what a concurrent event wrote is kept; nothing asked of the provider for a subscription archived meanwhile; each action refused when the lock is busy **with every row of every table identical before and after**; completion and the `charged` event in both orders leave the same rows and one payment record; the HTTP outcomes; the support reconcile's message with no audit row |
| Safeguards | "Subscribe" refused for every live status × both plans, and when the stored period has long elapsed; a second Subscribe during an open checkout never creates a second subscription; a payment event for an archived checkout recorded against that row only |

**Mutation check (2026-12-02, on the committed tree `d4fc43b`).** Twenty-two safeguards were each removed in turn and the module run: the claim-conditional outcome; the compare-and-set; the re-read inside the lock for cancel, plan change and completion; takeover of an expired claim; the lease; the attempt limit; busy, provider failure and write failure each treated as final instead of put off; a put-off event marked `failed`; the busy lock uncaught in the cancel route, the completion route and the support reconcile; no reclaim after a delivery; a reclaim after a forged delivery; no identifiers stored; a reference-less event marked done; no start-up pass; the after-delivery pass always on a worker thread, and always on the event loop. **Each of the twenty-two was caught by a named test**, and each file was restored after its run (`git status` clean afterwards).

**Postgres (`tests/test_subscription_billing_postgres.py`, integration marker, local only): 8 new tests (11 from 2026-12-04, §6.3; 14 tests, 17 cases, from §6.4)** — the columns of `0029`; the compare-and-set and the claim-conditional outcome; recovery by the reclaim pass alone, with the charge; two reclaim passes at once from two threads; **a database without `0029`**; the three billing actions on a pool of one connection; refusal while another session holds the advisory lock; delivery and reclaim on a pool of two. (The message of commit `7e7491a` says nine; eight is the count.)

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

### 6.2 Follow-up of 2026-12-02 — observations O2 and O3 corrected, in tests and tooling only

Made on branch `pg-m8rb1a-determinism`, cut from this branch at `3a33d8b`: `025dac3` (tests), `ffe83ad` and `23c48f5` (tooling under `docs/`). **No file under `src/` differs from `3a33d8b`.** These commits are not part of the candidate verified above at `d4fc43b`, and §6 and §6.1 are kept as written. Nothing in this section is an acceptance. Commands, files and the full account: `proto-comparison-2026-10-19/m8rb1a/determinism/README.md`.

| # | Check | Commit | Date | Result |
|---|---|---|---|---|
| L2 | Full suite, local (`-m "not integration"`), tracked files as committed, run twice | `23c48f5` | 2026-12-02 | **4483 passed, 164 skipped, 22 deselected, 0 failed** both times (795 s beside the read-back runs, 821 s beside row S; alone the suite takes about 510 s) |
| T | `test_f11_overdue_legend_matches_the_month_grid` at simulated dates (`m8/tools/sweep_test_dates.py`) | `23c48f5` | 2026-12-02 | **passed at each of 487 consecutive dates** (2026-12-01 to 2028-03-31), at 64 month-edge moments at night and at 8 moments under `TZ=UTC`; skipped at none. As it was at `3a33d8b`: skipped at 32 of the 487 — every 1st and 2nd |
| TM | Mutation check of that test | `23c48f5` | 2026-12-02 | 5 of 5 removed safeguards caught, on a simulated 1st and on a 16th. The test as it was caught none on the 1st and 3 of 5 on the 16th |
| R2 | Page read-back with `readback_m8.py --tick-saves`, six runs | `23c48f5` | 2026-12-02 | **one result: six byte-identical files**, with the same 364 rows as the spaced wrapper of §6.1 — in 22 s instead of 181 s. Ten runs on the real clock gave five different results |
| R3 | The accepted M8-Ra head `5385030` against this branch, both read with `--tick-saves` | `5385030`, `23c48f5` | 2026-12-02 | **362 identical, 0 changed, 0 in one only** — row R again |
| S | Full suite with every stamp of the two Playground stores one second later than the last (`determinism/tools/playground_tick_plugin.py`) | `23c48f5` | 2026-12-02 | 4483 passed, 164 skipped, 22 deselected, 0 failed, as row L2: **no test depends on two saves sharing a second** |

**How the counts follow from row L.** The Calendar test that skipped on the 2nd now passes: 4482 + 1 = 4483 passed, 165 − 1 = 164 skipped, 22 deselected as before. The 164: 155 need Playwright, 9 need corpus files that are not present.

**O3 — what was wrong, what changed.** The test seeds a review missed two days ago and reads the current month's Calendar; on the 1st and 2nd that day is on the previous month's page, and the test skipped itself. It now reads the month page that holds the day (`/calendar?year=&month=`), and the default page from the 3rd on, as before. Rewriting it showed that **two of its checks had never depended on an overdue item, on any date**: the week check and the phone check were satisfied by the legends, which are on every page. They now read the missed day's own column in the week that holds it — the week before today's on a Sunday or Monday — and its own cell in the phone grid. No assertion was removed. No other `pytest.skip` in the suite reads a date: the 68 that remain depend on data and corpus files or on the Postgres test URL.

**O2 — what was wrong, what changed.** Confirmed by stamping one store at a time: the roster lists laws by the second each was added, tie broken by law id, and the tool's saves usually share a second and sometimes straddle two. `readback_m8.py --tick-saves` stamps every save one second after the one before — only the stamp functions of the two Playground stores are replaced — so the order is the order of the saves on every run. Without the option the tool is as it was, row for row. The tool also records how its saves were stamped, the diff says when two read-backs were not made the same way, and the tool file can read an older checkout whose own copy has no such option (how row R3 read `5385030`). The variation is wider than §6.1 recorded: it reaches `choices` states and read-only homes too — 34 rows could flip, the home of 22 state × model combinations and the Manage laws of 12.

**The application's ordering is not changed. An opinion, since one was asked for.** For the roster nothing is left to make explicit: `ORDER BY created_at ASC, law_id ASC` (and `chosen_at ASC, law_id ASC` for the Free ledger) is a total order, so two laws with one stored add-time are listed by law id, the same on every render. The unstable part was the tool. Two things for the programme to decide, neither touched:

1. *Real accounts do hold laws with one stored add-time.* Confirming a carry-forward writes every kept law's row with a single stamp (`roster/repository.py`, `_write_rollover_decision`). Checked directly on the local store, through the roster service: three laws added in the order 7, 2, 5 and carried forward together come back for the next month with one stamp, in the order 2, 5, 7 (the page itself was not rendered for this). So O2's "no real account is affected" is true of the read-back's variation, not of shared add-times as such: after a carry-forward the cards are in law-id order, not in the order the laws were added. Whether that is the wanted order is a product question; if it is not, the change belongs in the application, and the page read-back would show it.
2. *The overlay store's lists have no tie-break* (`playground/repository.py`, `ORDER BY added_at ASC`, twice; the same in `playground/postgres.py`). No page was seen to depend on it — in every state probed the home's order followed the roster store alone — and two overlay rows with one `added_at` need two adds within one second. But Postgres promises no order among ties; `, law_id ASC` there would make those lists total. A hardening note, not a defect observed.

**Found while doing this, not changed** (README §3 beside the evidence).

- *N1 — a read-back is tied to the day, and the half of the day, it is made in.* The pages carry dates; the tool's "today" is the UTC date and the Playground's is the Asia/Kolkata date, so before 05:30 IST the seeded scenario is a different one. The read-backs of row R were made before 05:30 IST; the same source read at 09:17 IST differs from them in 96 body hashes, and the time of day accounts for all of it (read again with the clock shifted to 01:30 IST: 362 identical). **Row R is unaffected** — both its sides were read in one sitting — but both sides of any comparison must be. *(2026-12-04: corrected in the tool — `--as-of`, §6.3.)*
- *N2 — a date-conditional `or`* in `test_halted_calendar_screen9.py` and `test_expired_calendar_screen9.py` (`…canonical_month_uses_live_state`): on a month's last day the check that a scheduled chip is drawn cannot fail. Tried without committing: with the `or …` removed both tests pass at five month ends and three other dates; the chip's link is already checked on that day, its class is not. *(2026-12-04: removed, §6.3.)*
- *N3 — three Playwright-gated capture tests* guard three assertions with a date-conditional block; they do not run here.

**Not run for this follow-up:** CI (the branch is not pushed); the Postgres integration modules; the Playwright-gated tests.

### 6.3 Review of 2026-12-04 — a lease race corrected, two test exceptions removed, the read-back given a reference instant

A forwarded review of 2026-12-04 asked for four things, in this order. All are on `pg-m8rb1a-determinism`, the branch of §6.2, now published as **draft PR #250** against this batch's branch; PR #249 is still at `3a33d8b`. **`689bc21` changes `src/`: the candidate is no longer the one verified in §6.** §6, §6.1 and §6.2 are kept as written. Nothing in this section is an acceptance.

| Commit | Kind | What |
|---|---|---|
| `689bc21` | source | the takeover of an abandoned event rechecks its lease in the same statement (§2, the fourth fault) |
| `7397375`, `092358e` | tests | that sequence, as two real reclaim passes and at the store, in both databases; the redelivery path; the second commit corrects one of these tests after the mutation check (row M2) |
| `7c98dcc` | tests | the scheduled-chip check of the two desktop Calendar tests loses its month-end exception (N2 of §6.2) |
| `1235344` | tooling | `readback_m8.py --as-of`: a reference instant shared by the tool's states and the application's clock; dates in the application's time zone; the settings recorded (N1 of §6.2) |

| # | Check | Commit | Date | Result |
|---|---|---|---|---|
| L3 | Full suite, local (`-m "not integration"`), tracked files as committed | `1235344`, `092358e` | 2026-12-04 | **4492 passed, 164 skipped, 25 deselected, 0 failed** each time — twice at `1235344` (504 s, 496 s) and once at `092358e` (503 s), which differs from it in one test (`lease-recheck/full-suite.txt`) |
| C2 | CI, `workflow_dispatch` (so the unit step executed) | `1235344`, `092358e` | 2026-12-04 | run 47280235680 on `1235344`: **success — 4492 passed, 164 skipped, 25 deselected, 0 failed** (1431 s), the same counts as row L3. `092358e` differs from that commit in one test; the run on the pushed head, which carries this record, is in the checks of PR #250 |
| P2 | Postgres integration modules on a throwaway local Postgres 17.11, migrations at `0029` | `092358e` | 2026-12-04 | **24 passed** — the 21 of row P and 3 new (`lease-recheck/postgres-run.txt`) |
| M2 | Mutation check of the lease recheck (`lease-recheck/tools/mutate_lease_recheck.py`) | `092358e` | 2026-12-04 | **6 of 6 caught**, in both stores (`lease-recheck/mutation-check.txt`). The first run, at `1235344`, caught 5: with SQLite's time comparison replaced by a text comparison every test still passed. The test that should have caught it was corrected in `092358e`; the 6 of 6 is the run on that commit |
| T2 | The two desktop Calendar tests at simulated month ends | `7c98dcc` | 2026-12-04 | passed at the last day of each of 16 months at 10:00 and 23:50 IST, at 4 other dates and at 4 moments under `TZ=UTC` (`determinism/date-sweep/screen9-month-ends*.json`) |
| R4 | Page read-back, the accepted M8-Ra head `5385030` against this branch, both `--as-of 2026-12-04T12:00:00+05:30 --tick-saves` | `5385030`, `1235344` | 2026-12-04 | **362 identical, 0 changed, 0 in one only** — row R again; six runs of this branch's side are byte-identical |
| R5 | The read-back's clock (`determinism/readback-clock/`) | `1235344` | 2026-12-04 | the read-back committed on the 2nd is reproduced on the 4th (`--as-of` its moment: 362 identical); a run as of 23:59:58 reads the same pages as one at 09:17 that day; a process started in UTC gives the identical file |

**How the counts follow from row L2.** Nine new cases in `test_billing_safety_rb1a.py`, all passing: 4483 + 9 = 4492. Three new Postgres tests, deselected by the marker: 22 + 3 = 25. Skipped as before: 164 — 155 need Playwright, 9 need corpus files.

**1. The lease race — source.** Described in §2 (the fourth fault). The regression test runs the exact sequence with two real reclaim passes: the holder is slow and its claim runs out, a second pass lists the event, the holder puts it off, the second pass tries to take what it listed. On the source before the change the second pass takes the event (`examined 1, deferred 1`); now it ends `examined 1, lost 1` and calls the provider not at all — on one SQLite file with two connections and on Postgres with two pooled connections. The same sequence is pinned at the store in both databases, and for the other caller of the takeover, a redelivery. The three existing tests that called the takeover now age the claim and pass the limit, and re-age it before each further condition, so that the attempt and the status are each still shown to stop a takeover on their own. No schema change; no other behaviour changes. An independent automated read of the takeover code — given the code and its rules, not the conclusion — reported nothing against the corrected takeover and two further things, each reproduced here and **neither changed**. *A claimer learns which attempt it holds from a second read of the row*: a worker held up for a whole lease between its claiming statement and that read, while another takes the event, is told it holds the other's attempt, and its outcome is then accepted (the SQLite store; on Postgres only through `fill_references` on a redelivery). *A duplicate delivery leaves the local SQLite connection inside an open write transaction.* Both are older than this correction; the first would change `src/` again and is for the owner to direct. `lease-recheck/README.md` has the sequences, the proposed corrections and that read's unverified doubts. *(Later on 2026-12-04 the owner directed the first to be corrected: §6.4. The second is unchanged.)*

**2. The two Calendar assertions — tests.** `assert any("is-scheduled" …) or scheduled.month != day.month` in `test_halted_calendar_screen9.py` and `test_expired_calendar_screen9.py`: since 2026-11-28 both tests read the following month's page when the chip falls there, so the second half only kept the check from failing on a month's last day. Removed (row T2).

**3. The read-back's clock — tooling.** `--tick-saves` (§6.2) fixed the order of the saves; the read-back was still tied to the moment it was made, and "read both sides in one sitting" can itself cross a date boundary. `--as-of <instant>` is an explicit reference instant: the clock the application reads stands still at it for the whole run, and the states' dates are counted from it. With or without it the states' dates are now the application's (Asia/Kolkata) dates, not UTC dates — which removes the 00:00–05:30 IST edge of N1 — the process runs in that zone whatever the machine's, and `readback.json` records the clock, which the diff tool compares. From 05:30 to midnight IST nothing changes: the read-back of the 2nd is reproduced row for row.

Two things follow that are not changes:

- *Evidence made before 05:30 IST with the old tool* — row R's two read-backs — is not reproduced by the new one, by design: its states were dated from the UTC day. Read as of 02:30 IST that day, 70 of 362 rows differ from it (billing, Calendar, Today, home, Profile). Row R's comparison stands; row R4 repeats it with the corrected tool.
- *The Devices page prints its dates in UTC.* With the states dated the application's way, two instants on one Asia/Kolkata day read the same pages except Devices (26 rows): it prints "Last seen" and "Registered" as stored, in UTC, without saying so — at 01:30 IST on 2 December, "Last seen 01 Dec 2026 20:00 · Registered 01 Dec 2026". A page, read correctly; **found, not changed**, for the programme.

**4. Publication and CI.** The branch is pushed and is draft PR #250; row C2 is the CI run on the candidate. Nothing is merged; PR #249's branch was not written to.

**A preview deployment was made by the hosting integration, not by this work.** Opening PR #250 made the hosting project build its automatic preview environment for the branch — PR #249 carries the same hosting check — and a push to the branch can be expected to rebuild it. Nothing here ran a deploy command, opened the preview or used it. **Which database and which provider keys that environment is given is not known here, and its isolation has not been verified.** It matters to this batch in particular: the start-up reclaim pass of §2 runs wherever the application starts with a Postgres pool (E6, §8). For the owner to check; §8's "none is asked for" is about deliberate deployment and does not describe these previews.

**What this does not cover, as the review said.** The date sweep of §6.2 (487 dates) is of the one Calendar test, not of the suite. CI has no Postgres service: row P2 is local. Provider behaviour remains NOT RUN.

**Left as separate product findings, by agreement with the review:** the order of carried-forward laws and the overlay lists' missing tie-break (§6.2). The application's ordering is not changed to suit the evidence tool.

### 6.4 The claim read-back corrected — 2026-12-04, at the owner's direction

§6.3 reported a gap found by an independent read and left it for the owner to direct. Asked the same day whether to correct it on this branch, the owner answered "Yes, fix C1" (C1 is its name in `lease-recheck/README.md`). This section is that correction, on `pg-m8rb1a-determinism` (draft PR #250). **`a03b257` changes `src/` again: the candidate is no longer the one verified in §6.3.** §6.3 is kept as written. Nothing in this section is an acceptance.

| Commit | Kind | What |
|---|---|---|
| `a03b257` | source | each claim hands back the row its own statement wrote; `fill_references` returns the caller's event with the two identifiers only (§2, the fifth fault) |
| `bc9ccff` | tests | a worker held up after its claim while another takes the event: at the store and through the processor, for every way of claiming, in both databases |

| # | Check | Commit | Date | Result |
|---|---|---|---|---|
| B | The new tests on the source before the change | `fd35e87` | 2026-12-04 | SQLite: **all 9 new cases fail** — the held-up worker is told the other's attempt, a delivery is answered 200 and owned, a reclaim pass ends `completed 1`. Postgres: the 3 `fill_references` cases fail; the 3 that pin the claiming statements pass, as they should (`claim-readback/before-the-change.txt`) |
| L4 | Full suite, local (`-m "not integration"`), tracked files as committed | `bc9ccff` | 2026-12-04 | **4501 passed, 164 skipped, 31 deselected, 0 failed** (623 s) (`claim-readback/full-suite.txt`) |
| C3 | CI | `fd35e87`; the head | 2026-12-04 | the run that was still in progress as §6.3 was written, 47284039335 on `fd35e87`: **success — 4492 passed, 164 skipped, 25 deselected** (1455 s). The pull-request run on the pushed head, which carries this record and executes the unit step, is in the checks of PR #250 |
| P3 | Postgres integration modules on a throwaway local Postgres 17.11, migrations at `0029` | `bc9ccff` | 2026-12-04 | **30 passed** — the 24 of row P2 and 6 new cases (`claim-readback/postgres-run.txt`) |
| M3 | Mutation check of this correction (`claim-readback/tools/mutate_claim_readback.py`) | `bc9ccff` | 2026-12-04 | **10 of 10 caught** on the first run, in both stores: a second read put back at each of the four places in SQLite and the four in Postgres, and `fill_references` made to hand back the delivery's identifiers instead of the row's (`claim-readback/mutation-check.txt`) |
| M4 | Mutation check of the lease recheck, again | `bc9ccff` | 2026-12-04 | **6 of 6 caught**, as in row M2 |
| S | The new tests repeated in one process | `bc9ccff` | 2026-12-04 | the 9 SQLite cases 40 times each (360 passed), the 6 Postgres cases 25 times each (150 passed) |
| R6 | Page read-back at this candidate, `--as-of 2026-12-04T12:00:00+05:30 --tick-saves`, against the read-back of row R4 | `bc9ccff` | 2026-12-04 | **362 identical, 0 changed, 0 in one only** — all 364 rows equal in every recorded field; the two files differ in the recorded commit only; two runs of this side are byte-identical (`claim-readback/readback-diff-1235344-vs-bc9ccff.json`). The correction changes no page |

**How the counts follow from row L3.** Nine new cases in `test_billing_safety_rb1a.py`, all passing: 4492 + 9 = 4501. Six new Postgres cases, deselected by the marker: 25 + 6 = 31. Skipped as before: 164 — 155 need Playwright, 9 need corpus files.

**What was wrong, and what changed.** Described in §2 (the fifth fault); `claim-readback/README.md` has the sequence step by step. The statements' conditions are unchanged; what changed is what each hands its caller. A worker that lost its event while it was held up is refused the outcome like any handler that outlived its lease — a delivery is answered 503 and not acknowledged, a reclaim pass counts the event as lost — and the worker that holds the event is no longer refused when it finishes.

**How the tests hold a worker up.** Without threads or sleeps: the worker has its own connection (SQLite) or pool (Postgres), which runs "what happens meanwhile" as soon as the worker's claim is committed — the claim is made as old as the lease, and another worker lists the event and takes it, as a reclaim pass does. Each test checks that this did happen. On Postgres the three claiming statements were already right; their three cases pass before the change and are there so that they stay right (row M3 shows they would catch the loss).

**What it needs.** `RETURNING` came with SQLite 3.35 (March 2021); until now, by a search of the source, the newest SQLite feature in use was the upsert of 3.24. Only the local store is concerned. An older SQLite fails every claim test outright, so a passing CI run shows the runner has it.

**Found, not changed.** *The duplicate delivery and the local store's open transaction* (§6.3, point 1) is in the same function and is not touched: it was not what the owner directed. *The SQLite `mark_event_status` still reads the row back after its write*, for its return value; nothing is decided from it — the processor uses it for one log line, whose attempt figure can be another worker's if the event is claimed again in between. The independent read's unverified doubts are as they were.

**Publication.** One push, to the branch of PR #250. The hosting integration can be expected to rebuild its preview environment for it (§6.3); nothing here ran a deploy command, opened the preview or used it, and its isolation is still not verified here. Nothing is merged; PR #249's branch was not written to.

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
| O2 | — | **Observation, not changed:** the order of two laws on the Playground home and Manage laws depends on whether they were added in the same second (§6.1) | pre-existing; no real account is affected, the read-back tool is. Making the order explicit, or spacing the tool's saves for good, is for the programme to decide. **2026-12-02:** the tool can now stamp its saves a second apart (`--tick-saves`, §6.2); the application is unchanged, and "no real account is affected" is qualified there — carried-forward laws share one stamp |
| O3 | — | **Observation, not changed:** `test_f11_overdue_legend_matches_the_month_grid` does not run on the 1st and 2nd of a month (§6). It is a skip, not a failure, and it is the suite's own; but on those days the Calendar's overdue legend is unverified | pre-existing (M6); a member of the date-dependence family corrected in M8-S, which looked for failures, not skips. **2026-12-02:** corrected on the follow-up branch (§6.2); the test runs on every date |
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
- O2 and O3 have a follow-up on `pg-m8rb1a-determinism` (§6.2): tests and tooling only, waiting for review like the rest.
- From 2026-12-04 the candidate is the head of that branch (draft PR #250): it carries the lease recheck (§2 / §6.3) and the claim read-back correction (§2 / §6.4), each of which changes `src/`. A review for local acceptance has to be of that candidate, with rows L4, C3, P3, M3, M4 and R6 of §6.4 and rows T2 and R5 of §6.3; rows L3, C2, P2, M2 and R4 describe the candidate before §6.4, and rows L, C, P, R and M the one before that. Open against it besides: the second finding of the independent read — a duplicate delivery and the local store's open transaction — not changed (§6.3, point 1); and the local store's new need for SQLite 3.35 or later (§6.4).
- Not changed by acceptance: Rb-1b, Rb-2, Rb-3, D5-b and D-G2 stay held; the plan as a whole stays unapproved; the activation blockers H2, H3, 5-6b, 5-13 stand.

## 10. Owner sign-off

None recorded. Sign-off is recorded only against the owner's direct answer.
