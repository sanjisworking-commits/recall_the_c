# M8-Rb — Subscription transitions and billing actions · plan for owner review

| Item | Value |
|---|---|
| Status | **Plan for review. Nothing in it is approved and nothing in it is built.** |
| Asked for | 2026-12-01: prepare the M8-Rb plan with the corrections of the forwarded review of the decision table |
| Standing of that review | The review's dispositions (D1–D7) are **recommendations forwarded by the owner, not a recorded owner approval**. They are shown as such in §2; approval of any rule is recorded only against the owner's direct answer |
| Base | M8-Ra head `5385030` (accepted, local, 2026-11-29). Branch `pg-m8rb-transitions`, documents only |
| Reads with | `M8-Rb-decision-table.md` (state by state; amended with this plan), `M8-Rb-provider-checklist.md` (what must be observed at the provider first), `B1-acceptance-review.md` (the foundation this builds on), `ENTITLEMENT_DECISIONS.md` (verbatim approvals) |
| Held | Transition implementation, billing-action changes, merge, deployment, staging writes, payment operations, `choices` activation |

What approval of this plan would authorise is stated per batch in §5. It would not be acceptance of anything built from it.

## 1. What inspection of the code added since the decision table

Read at `5385030`; file and line references are in §8. Each changes a rule below.

| # | Fact | Consequence |
|---|---|---|
| F1 | **A payment record never grants access today.** Paid access comes only from the subscription row's status and its stored `billing_period_end`. The charge table (`subscription_charge`) is consulted only to *end* a period (full refund, lost dispute), and only on an exact match of period dates | "Verified payment coverage as the source of paid access" (D5) is a new resolver, not a tightening of an existing one |
| F2 | **Checkout completion writes no charge record.** Charges are recorded only when the provider's `subscription.charged` event arrives | Between a verified checkout and that event there is no evidence of payment in the database. A coverage rule needs the first payment recorded at completion, or every new subscriber starts as "confirming your payment" |
| F3 | **No grant opens the Playground.** `access_grants` rows of source `admin_grant` and `promotion` affect Constitution learning only; `payment` rows are the legacy pass and set a label. The only override the Playground resolver honours is the **admin role**, applied last. **There is no staging-grant mechanism in the code** | Staging test accounts hold their tier through subscription rows inserted without charges. Under a coverage rule they would all resolve as Free unless a distinct, staging-only source is added (R8) |
| F4 | **An unpaid checkout never expires.** The application sends no `expire_by`; the provider's documentation says none is then set. No cleanup job or abandon action exists; the provider's `expired` event is ignored | The abandoned-checkout block (H3) is indefinite, not "until the provider expires it". The decision table's wording is corrected |
| F5 | When the provider reports `cancelled`, the row is archived at once and the account resolves as having no subscription — **Free under `choices`, the Free gate under `monthly` — whatever was paid for** | The contradiction the review found in D3 is in the code as well as in the table |
| F6 | Under `choices`, a live row whose stored period has elapsed gives **no Playground at all** — not even the Free one — until a webhook or a support action corrects it | H7 is worse under `choices` than the table said |
| F7 | The cancel, plan-change and checkout-completion paths do not take the per-subscription lock that webhooks and the support reconcile take | Each can interleave with a webhook's write (§3) |
| F8 | A webhook event left in `processing` (a crash mid-handling) is acknowledged on every retry and never reprocessed | A lost `charged` event produces exactly the stale period of H7 |
| F9 | The billing page offers upgrade and downgrade on a subscription already set to cancel at period end; `ReconciliationBusy` is uncaught in the support reconcile (a 500); the notices `upgrade` and `welcome` exist but nothing triggers them | Recorded; the first is included in R5, the others routed in §7 |
| F10 | Provider documentation: plan changes are refused for subscriptions paid by UPI or e-mandate; a paused subscription's example shows its cycle dates as null | Checklist F2 and D2; both could invalidate assumptions the application makes today |

## 2. The rules proposed for approval

Each rule shows where it came from, the forwarded review's recommendation, and whether it reaches `monthly` users. **"Under `choices`" means behind the existing flag: `monthly` behaviour is byte-for-byte unchanged.** A rule gated by a provider check is not built until that check has a recorded result.

### Access

**R1 — A checkout that was never paid changes nothing.** *(D1; review: agree.)* A subscription row that has never carried a verified payment grants nothing and removes nothing: the account resolves exactly as it would without that row. Under `choices`. Closes H3.

**R2 — Clearing an unpaid checkout.** *(D1; review: cancel only after confirming provider support; handle a payment arriving during cancellation.)*
- (a) New checkouts are created with an expiry (`expire_by`), so an abandoned one ends at the provider on its own. Proposed: 24 hours. **Reaches `monthly`** (the create request changes). Gated by checklist A1, A2.
- (b) "Cancel this checkout" on the billing page, beside "Continue checkout" — **built only if the provider accepts cancelling an unpaid subscription (A3)**. If it does not, (a) and R1 are the whole remedy and no button is added. **Reaches `monthly`.**
- (c) **Race rule.** The action takes the per-subscription lock, re-reads the provider, and proceeds only if the subscription is still unpaid. If a payment has arrived it does not cancel: it records the payment and shows the subscription as started. The row is archived only after the provider confirms the cancellation. A payment event that arrives afterwards for the archived row is recorded against that row and honoured as coverage (R8); it can never create or alter a second subscription (B1-B03 already guarantees the second half). Gated by A4, A5.
- (d) Choosing the other plan while a checkout is open is allowed only through (b) or after (a); never by creating a second subscription.

**R3 — Paid → Free: what the account keeps.** *(D2; review: agree; removed laws must not automatically return.)* Under `choices`. When paid access ends:
- every law the account chose as a Free account (a ledger row) and still has active stays fully usable;
- every other law it had active at that moment becomes **read-only with all its data kept** — Bare Act readable, progress, sections and schedule stored, no Learn and no completion — until the user chooses it;
- **a law the user had removed stays removed.** Nothing re-adds it: not the end of paid access, not the selection screen's defaults, not a month boundary. It can be chosen again like any law — free of charge if it has a ledger row, otherwise spending a choice;
- no ledger row is created, changed or deleted by the transition itself (5-21: nothing is backfilled).

**R4 — Paid → Free: selection.** *(D2.)* Under `choices`. The remaining allowance (3 minus ledger rows) is spent only by the user, one law at a time, on a confirmation that says the choice is permanent; the choice, membership and selection are saved atomically (5-19, as B1 already does for a Free add). No deadline and no automatic selection. An account with no allowance left sees its other laws read-only, with the plans link. An account that was never Free has three choices. On paying again every law is usable at once and the ledger is untouched. Closes H2 together with R3.

**R5 — Cancelling stops future billing. It does not end access.** *(D3; review: correct the contradiction.)* Two separate facts about an account, never derived from one another:
- *billing*: whether the provider will charge again — changed by Cancel;
- *access*: whether a verified payment covers today — changed only by time, a full refund or a lost dispute (R8).

A cancelled subscription — cancelled at cycle end, immediately, here or at the provider — keeps its paid access until the end of its verified paid-through period, then R3 applies. The access half is under `choices`. Consequence for the code: an archived row's remaining coverage must still be read (today it is discarded with the row, F5). The billing page says both facts in separate sentences ("No further payments will be taken." / "Your plan stays active until {date}."), and stops offering a plan change on a subscription that is ending (F9). **The wording and the plan-change removal reach `monthly`.**

**R6 — Interrupted subscriptions: pending, halted, paused.** *(D3; review: recovery and cancellation need provider verification.)*
- *Access*, under `choices`: paid while a verified payment covers today, then Free (R3) — instead of the indefinite block (5-20 rows 7–10).
- *Cancel*, **reaches `monthly`**: offered to halted, paused and pending accounts, each only if the provider accepts it in that state (checklist B3–B5), each under R5 — it never shortens access. Under `monthly`, where a pending account's access is by status and not by coverage, a cancellation that would end that access immediately is **not offered**; only a cycle-end cancellation is, if the provider accepts one.
- *Recovery*: a link to a provider-hosted page, only if one exists and its effect has been observed (C4). Otherwise the page says plainly that the payment method is changed through the provider's own message, and offers Cancel. **Paused: no self-service resume**; the page says the subscription is paused and gives the support contact. **Reaches `monthly`** (new panels on the billing page).
- *Labels*, **reaches `monthly`**: "Resume Playground" becomes "Manage subscription" wherever nothing can be resumed; the ended-period title "Your Playground is paused" is reworded so that it no longer collides with the paused state.

**R7 — Pending.** *(5-20 rows 11, 12 — not covered by the review.)* Under `choices`: covered → the paid tier including adds; not covered → Free. **The second half is stricter than today** (a pending account currently keeps its laws on status alone) and needs the owner's explicit confirmation. Gated by C1: which period a pending subscription's dates describe.

### Evidence

**R8 — What counts as paid access.** *(D5; review: verified payment coverage for purchased access; preserve separately authorised admin and staging grants; provider dates alone create nothing.)* Under `choices`. In order:
1. **Admin role** — unchanged, applied last, wins.
2. **Verified payment coverage** — a captured payment, not fully refunded and not lost in dispute, recorded against one of the account's subscription rows, whose paid period contains now. The tier is that row's tier; if two rows cover, the newer one governs (5-20 row 15).
3. **Authorised staging grant** — a new, explicit source: honoured only where the environment is staging (a test asserts it is ignored in production), never created by application code, and listed for every account that holds one. Without it every staging test account would become Free the day this rule is switched on (F3). Existing staging subscription rows, grants and roster history are not edited.
4. Otherwise Free.

Stored provider dates (`billing_period_start` / `_end`) and a provider status of `active` are a **schedule**, never an entitlement. Existing `access_grants` rows are untouched and keep exactly their present effect (Constitution learning; the legacy label); **this rule gives no existing grant any Playground access it does not have today.**

Two things this rule needs that do not exist (F1, F2): the first payment recorded as a charge at checkout completion — from the verified signature and a fetch of that payment showing it captured — and coverage read without the exact-dates match. Until a first payment is recorded the account is Free with the notice "We're confirming your payment" (note e1 of the 5-20 proposal).

**R9 — When stored state looks stale.** *(D4; review: agree with reconciliation and duplicate safeguards; a successful lookup is not proof of payment.)*
- (a) When a live row's stored period has elapsed, the billing page — and, under `choices`, the Playground gate — runs the existing provider reconciliation before rendering: under the per-subscription lock, at most once per account per few minutes, never blocking the page for longer than a short timeout. **Reaches `monthly`: a page view now calls the provider.**
- (b) **The lookup corrects the stored row; it does not grant access.** Paid access follows only if the same reconciliation finds and records a captured payment for the new period (R8). "Provider says `active`" with no captured payment is shown as "We're confirming your payment", not as a plan.
- (c) A failed or busy lookup changes nothing on the page: the same actions as before, Cancel included, with "We couldn't confirm your subscription just now." No access is granted or removed by the failure itself — see R10.
- (d) A plan change is accepted only when the lookup in the same request succeeded. **Reaches `monthly`.**
- (e) Standing safeguards, pinned by tests: "Subscribe" is never offered or accepted while a live row is current; Cancel is never hidden because of a date; no path creates a second provider subscription for an account.

**R10 — Outage grace: a separate decision, not part of this plan unless chosen.** *(D4; review: do not implicitly approve seven days; specify start, expiry and eligibility.)* The question: when a paid period has just ended, the next payment cannot be confirmed **because the lookup failed** (not because it succeeded and found none), what does the account get?

| Option | Eligibility | Starts | Ends | Effect on the user |
|---|---|---|---|---|
| **G0 — none** *(recommended for the first release)* | — | — | — | At the end of verified coverage the account is Free (R3) with "We couldn't confirm your subscription just now"; every later page view retries (R9). A payer is not locked out — they have the Free Playground — and is restored by the first lookup that succeeds |
| G1 — short | the account's coverage for the period that just ended was verified; the row is live; the last lookup failed with a transport error or timeout | the end of that verified coverage | the first successful lookup, or 72 hours after the start, whichever is first | paid access continues unchanged through a provider outage of up to three days |
| G2 — as first proposed | as G1 | as G1 | as G1 with 7 days | as G1, for a week |

Never eligible under any option: an account whose lookup **succeeded** and reported no payment; a first payment (R8's notice applies); a refunded or disputed period; a cancelled subscription past its paid-through date. G0 is recommended because R9 already repairs the common cause (a missed event while the provider is reachable), and a grace window is access granted without evidence — the thing R8 exists to end. It can be added later with real outage data.

### Presentation

**R11 — Notices.** *(D8.)* Derived from account state, not from a `?notice=` parameter; each appears only where its rule applies.

| Notice | Shown when | Where | Model |
|---|---|---|---|
| We're confirming your payment | a row with no recorded payment yet (R8), or a lookup that found the plan active and no captured payment (R9b) | Playground home, billing | `choices`; billing page both |
| Payment problem — we'll retry | pending | Playground home, billing | both (exists today as the pending banner; wording reviewed) |
| Payment retries have stopped | halted | home, Today, Calendar, billing | both (exists; link label per R6) |
| Subscription paused | paused | the same | both (exists) |
| No further payments will be taken — your plan stays active until {date} | cancelled, coverage ahead (R5) | home, Profile card, billing | access sentence `choices`; billing sentence both |
| Your paid plan has ended — choose up to *n* laws to keep learning | paid → Free with allowance left (R4) | Playground home, Manage laws | `choices` |
| We couldn't confirm your subscription just now | failed lookup (R9c) | billing; home under `choices` | both |
| This checkout was cancelled / has expired | R2 | billing | both |

Not built: a grace notice (R10 is G0 unless decided otherwise); the checkout summary, success and failure pages of the Coverage Pack (D1–D5), which carry price and tax placeholders under the open decision 5-1 — the existing in-page failure text stays; the dormant `upgrade` and `welcome` notices, which no rule here triggers.

**R12 — Browse for a paused account.** *(D9.)* Browse's copy follows the same account reading as the header: under `monthly`, a paused account no longer reads the Free-only line while its header says "Playground subscription paused"; under `choices`, covered → the paid copy, not covered → the Free copy. **Reaches `monthly`** (one line on an accepted M3 page).

**R13 — The synthetic "expired" state.** *(D6; review: retire the presentation when real coverage replaces it; keep defensive handling and data-preservation tests.)* The read-only "expired" pages are retired **in the batch that gives real ended subscriptions their own tested pages (Rb-3), not before**. Kept: (a) the resolver's handling of a terminal row that is still current — it must resolve safely, as an ended subscription, with a test; (b) every assertion that an ended account's laws, progress, sections, schedule and ledger rows are preserved, re-pinned onto shapes the service really leaves. Under `monthly` the fixture shape is unreachable by real accounts, so no real user's page changes.

## 3. Races and concurrent requests

Race ids are X1–X11 (the checklist's own ids are A–F). Each row becomes at least one test on SQLite and, where the lock or the transaction matters, on the throwaway Postgres used for B1.

| # | Race | Today | Rule |
|---|---|---|---|
| X1 | The user cancels an open checkout while paying in another tab | no cancel exists | R2(c): lock, re-read, cancel only if still unpaid; a payment wins |
| X2 | A payment's event arrives after the checkout row was archived | recorded against the archived row; current row untouched (B1-B03) | honoured as coverage for that payment's period (R8); never creates or alters another subscription |
| X3 | Two "Subscribe" requests at once (double click, two tabs) | one reservation; the second is told `in_progress` or handed the same checkout | unchanged; pinned |
| X4 | Checkout completion and the `charged` event land together | completion takes no lock (F7) | completion takes the lock; the payment is recorded once (the charge table is unique per payment) whichever arrives first |
| X5 | Cancel or plan change interleaves with a webhook's write | neither takes the lock (F7) | both take it and re-read the row inside it |
| X6 | Cancel requested just as the provider renews | the cancel applies to whatever cycle the provider is in | the page states the paid-through date read **after** the cancel; R5 guarantees the renewed period, if charged, is honoured |
| X7 | The user subscribes again while an earlier cancelled subscription still covers today | allowed (the old row is archived) | allowed; the newer row governs the tier; coverage is never summed or extended |
| X8 | Paid access ends while a selection (R4) or an add is being saved | — | the save decides on the entitlement read inside its own transaction; a request that began as paid and commits as Free spends a choice or is refused, never neither |
| X9 | Many page views trigger the lookup of R9 | — | one lookup per account per window; others render from stored state; `ReconciliationBusy` renders the page unchanged, never a 500 |
| X10 | A refund or dispute event for an earlier period arrives during a later paid period | matched on exact dates of the current period | revokes that payment's coverage only (5-20 row 13) |
| X11 | An event stuck in `processing` (F8) | acknowledged forever, never reprocessed | out of M8-Rb's rules but it causes R9's cases: reclaim after a timeout, or route to the hardening programme — §7 |

## 4. Every change that reaches `monthly` users

Listed so that each can be approved or held on its own. Everything not on this list is behind the `choices` flag or is tests and records.

| # | Change | Rule | What a `monthly` user would notice |
|---|---|---|---|
| M-1 | New checkouts carry an expiry | R2(a) | an abandoned checkout stops being offered as "Continue checkout" after the expiry; they can subscribe afresh |
| M-2 | "Cancel this checkout" (only if the provider supports it) | R2(b) | a new button; the other plan becomes choosable without waiting |
| M-3 | Cancel for halted, paused and pending subscriptions (each only if the provider supports it; never one that shortens `monthly` access) | R6 | a new button where today there is none |
| M-4 | Billing page panels for halted, paused, pending and unconfirmed states; recovery link only if verified | R6 | an explanation and an action instead of an empty page |
| M-5 | No plan change offered on a subscription set to cancel | R5 | the upgrade / downgrade buttons disappear once cancellation is scheduled |
| M-6 | Billing wording separates "no further payments" from "active until {date}" | R5 | clearer text; no change of dates |
| M-7 | A page view may call the provider when the stored period has elapsed | R9(a) | a correct page instead of a contradictory one; at worst a short delay |
| M-8 | A plan change needs a successful lookup in the same request | R9(d) | a plan change is refused with a message while the provider cannot be reached |
| M-9 | Cancel, plan change and checkout completion take the per-subscription lock | §3 X4, X5 | nothing visible; under contention a request may be asked to retry |
| M-10 | Link labels and the ended-period title | R6 | "Manage subscription" where "Resume Playground" led nowhere; a different title on the ended-period page |
| M-11 | Browse line for a paused account | R12 | one line of copy |
| M-12 | The first payment is recorded as a charge at checkout completion | R8 | nothing visible (a new row in an existing table) |

Not reaching `monthly`: R1, R3, R4, the access halves of R5 and R6, R7, R8's resolver and staging source, R9's gate lookup, R13.

## 5. Batches

Each is its own stacked draft PR and its own approval. None begins before the provider checks that gate it are recorded and B1 has an acceptance decision.

| Batch | Contains | Reaches `monthly` | Gated by |
|---|---|---|---|
| **Rb-0 — verification, no source** | run the provider checklist in test mode; write the read-only coverage audit (below) for the owner to run; record both | no | checklist V0; the owner's authorisation |
| **Rb-1 — billing safety** | locks (M-9); safeguards pinned (R9e); lookup before render and its failure handling (M-7, M-8); first payment recorded at completion (M-12); F9's plan-change removal and wording (M-5, M-6) | **yes** — every item is on the list of §4 | checklist E1, E2, E5, F1; approval of each M- item |
| **Rb-2 — interrupted and unpaid states** | checkout expiry and, if supported, cancel (M-1, M-2); Cancel for interrupted states (M-3); panels, labels, Browse (M-4, M-10, M-11) | **yes** | checklist A1–A6, B1–B6, C1–C5, D1–D3 |
| **Rb-3 — transitions under `choices`** | coverage resolver and staging source (R8); R1, R5–R7 access; paid → Free (R3, R4); notices (R11); the gate lookup; retire the expired presentation (R13); the four `test_known_defect_*` tests reversed | no | Rb-1; D-G below; R10's choice |

**The coverage audit (Rb-0).** Before R8 can be switched on anywhere, someone must know how many current subscribers have no recorded captured payment for their current period — subscriptions that predate the charge table (September 2026), or whose event was lost (F8). A read-only query is prepared for the owner to run against production; this plan does not ask for production access. Its result decides whether activation needs a backfill, which would be a separate, explicitly approved step.

## 6. Verification

- **Tests first for the defects**: each `test_known_defect_h*` is reversed in the batch that fixes it, never deleted.
- **Stored-value comparison** (as M8-Ra): every refused request, every lookup failure and every page view is checked against a full dump of the account's rows before and after — progress, selections, roster periods and items, ledger, devices, subscription rows, charges.
- **Races** (§3): deterministic interleavings on SQLite; the lock and transaction cases on a throwaway local Postgres.
- **Provider**: a mocked client for logic; recorded test-mode observations (checklist) for behaviour. A rule whose check is NOT RUN is not built.
- **Read-back**: the M8 read-back of 13 subscription states × both models × 13 pages, extended with cancelled-with-coverage, unconfirmed-first-payment, paid → Free at k = 0…3, and the lookup outcomes. Under `monthly`, every row must be byte-identical to the accepted M8-Ra head except the changes listed in §4, each named.
- **Billing matrix**: regenerated; every action added or removed must appear in §4.
- **Date independence**: the full suite at simulated dates (`m8/tools/fakedate_plugin.py`), since these rules are all about time.
- Full suite locally and one executed CI run per batch, on exact commits.

Carried as NOT RUN unless separately run: live-mode provider behaviour; hosted comparison (staging blocked, A5); browser zoom; accessibility scan; screen reader; Playwright-gated tests; UPI and e-mandate flows.

## 7. Decisions asked of the owner

"Review" is the forwarded recommendation of 2026-12-01; "Plan" is this document's. Neither is an approval.

| # | Decision | Review | Plan |
|---|---|---|---|
| D1 | Unpaid checkout leaves the account as it was (R1); expiry and cancel (R2) | agree; cancel only if supported; handle the payment race | as R1, R2 — and note F4: without the expiry the block is indefinite |
| D2 | Paid → Free (R3, R4) | agree; removed laws do not return | as R3, R4 |
| D3 | Cancel stops billing, coverage ends access (R5); interrupted states (R6) | correct the contradiction; verify recovery and cancellation | as R5, R6 |
| D3-m | Under `monthly`, may Cancel be offered to a pending account at all, given its access there is by status? | — | only a cycle-end cancel, only if the provider accepts one; otherwise not offered |
| D4 | Lookup before render; safeguards (R9) | agree; a lookup is not proof of payment | as R9 |
| **D-G** | **Outage grace (R10): G0, G1 (72 hours) or G2 (7 days)** | decide explicitly; do not approve seven days by implication | G0 for the first release |
| D5 | Paid access from verified coverage; admin role and a staging-only grant preserved (R8) | agree | as R8 — and note F3: the staging source does not exist yet and must be built with it |
| D5-a | Record the first payment at checkout completion | — | yes; without it R8 cannot work (F2) |
| D6 | Retire the synthetic expired presentation with Rb-3, keeping defensive handling and preservation tests (R13) | agree | as R13 |
| D7 | Transitions under `choices`; each `monthly`-reaching change approved by name | agree | the list is §4: approve or hold M-1 … M-12 |
| D8 | Notices (R11) | include in the plan | as R11; checkout outcome pages deferred to 5-1 |
| D9 | Browse wording (R12) | include in the plan | as R12 |
| D10 | Pending without coverage becomes Free under `choices` (R7) — stricter than today | — | yes, subject to checklist C1 |
| V0 | Authorise the provider checks in test mode, and say where webhooks land | — | needed before any of Rb-1 – Rb-3 |

Routed elsewhere, not decided here: 5-24 (partial refunds, open disputes — interim rule unchanged); 5-13 (rollback window); 5-6b (activation blocker); 5-1 (prices); 5-7 (Max); F8's stuck-event handling and the uncaught `ReconciliationBusy` (hardening programme, unless the owner wants them in Rb-1); F10's UPI finding (recorded when observed).

## 8. Sources in the code (at `5385030`)

`entitlements/service.py` 105–160 (resolution order), 210–263 (`choices` overlay: only "no row" is Free), 274–283 and 338 (charge effect only ends a period), 386–390 (`_paid_period_over`); `subscriptions/charge_sync.py` (the only writer of charges); `subscriptions/charge_repository.py` 281–298 (exact-period match); `subscriptions/service.py` 91–148 (create, complete — no lock, no charge), 150–165 (cancel: `active` only, no lock), 284–306 (existing rows), 347–381 (no `expire_by`), 419–420 (terminal row archived); `subscriptions/webhooks.py` 219–318 (every supported event does a provider GET and persists; other events ignored); `subscriptions/models.py` 32–34 (`processing` acknowledged); `subscriptions/routes.py` 96–178 and `subscription_manage.html` (no provider call on the page; actions per status); `admin/store.py` 63–80 and `web/entitlements.py` 108–111 (grants reach Constitution learning only); `playground/roster/postgres.py` 243–288, 446–485, 581–626 (carry-forward skips removed laws; re-add of a chosen law is free; removal keeps the ledger); `playground/view.py` 1832–1931 (banners).

## 9. Risks

1. **R8 switched on without the audit** would turn paying subscribers without a recorded charge into Free accounts. The audit and D5-a come first; R8 is behind the flag.
2. **Staging**: without the staging source, R8 makes every staging test account Free and the tier evidence of M1–M8 unreproducible there.
3. **A lookup on page view** (M-7) makes a page depend on the provider's availability. Bounded by the timeout, the rate limit and "failure changes nothing".
4. **Cancel for interrupted states** may be refused by the provider in some of them; each is built only after its check, and the page must not promise what the provider refuses.
5. **The two clocks**: coverage is in billing periods, the `monthly` roster in calendar months. Nothing here merges them; copy must not imply it.
6. Work on Rb-3 changes eighteen expired-cohort test modules; R13 keeps their preservation assertions and re-pins them rather than deleting them.
