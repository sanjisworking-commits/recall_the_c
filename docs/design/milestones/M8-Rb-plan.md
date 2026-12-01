# M8-Rb — Subscription transitions and billing actions · plan for owner review

| Item | Value |
|---|---|
| Status | **Plan for review, revision 3. The plan as a whole is not approved.** Answered by the owner and marked in §7: B1, the provider checks and the outage policy (2026-12-01); **batch Rb-1a approved to start, and the tunnel tool for the provider checks chosen (2026-12-02)**. Everything else — Rb-1b, Rb-2, Rb-3, D5-b, D-G2 and each of M-1 to M-8 and M-10 to M-12 — is not approved and not built |
| Asked for | 2026-12-01: prepare the M8-Rb plan with the corrections of the forwarded review of the decision table; then, the same day, a second forwarded review of this plan at `52a3526`, and a third of revision 2 at `1666551` |
| Standing of the reviews | The three reviews are **recommendations forwarded by the owner, not a recorded owner approval** — including the third review's draft instruction "I approve the provider-independent Rb-1 work". Approval of any rule or batch is recorded only against the owner's direct answer |
| Revision 2 | Applies the second review's six corrections and one wording correction — listed in §0 |
| Revision 3 | Applies the third review's four clarifications and two further points — listed in §0. It reopens none of the owner's three answers |
| Base | M8-Ra head `5385030` (accepted, local, 2026-11-29). Branch `pg-m8rb-transitions`, documents only |
| Reads with | `M8-Rb1a.md` (the one batch built so far), `M8-Rb-decision-table.md` (state by state), `M8-Rb-provider-checklist.md` (what must be observed at the provider first), `M8-Rb-coverage-audit.md` (the read-only audit), `B1-acceptance-review.md`, `ENTITLEMENT_DECISIONS.md` (verbatim approvals) |
| Held | Transition implementation, billing-action changes, merge, deployment, staging writes, payment operations, `choices` activation |

What approval of this plan would authorise is stated per batch in §5. It would not be acceptance of anything built from it.

## 0. What revision 2 changed

| # | Second review | Change |
|---|---|---|
| 1 | Never spend a permanent Free choice silently; race X8 allowed it | R4 gains a rule: a choice is spent only by a request made as a Free-choice confirmation. X8 rewritten: a save that began as paid and would commit as Free is refused, spends nothing and keeps the user's input |
| 2 | Attach coverage to what was purchased; an authentication payment is not a paid period | R8 rewritten: coverage is a record of one payment — its verified subscription and invoice, the tier bought and the interval covered — and the tier of access comes from that record, never from the subscription row |
| 3 | Do not archive a checkout locally when the provider refuses to cancel it | R1 and R2 say so; the instruction is removed from checklist A3 |
| 4 | Stuck-webhook recovery belongs in Rb-1 | New rule R14, in Rb-1, with the duplicate and out-of-order cases the provider warns about |
| 5 | "Unpaid" is not "payment evidence unavailable"; G0's "not locked out" was misleading | R8 distinguishes three determinations — covered, established absent, unavailable. R7, R9, R10 and the audit use them. G0's effect is restated: a payer's laws beyond their Free choices become read-only |
| 6 | The verification contract contradicted R9 | §6 states which billing records a page view may update and which data must never change |
| 7 | Wording: the provider documents a 30-year default, not "never" | F4, R2 and the checklist say "no practical automatic expiry"; checklist A1 reads the stored expiry instead of waiting |

Recommendation changed by these corrections: on outage grace (R10) this plan now recommends G1, not G0.

### Revision 3

| # | Third review | Change |
|---|---|---|
| 1 | Grace outcomes were inconsistent: R3 required coverage "established absent" for Free, while R10 makes Free the result after 72 hours with verification still unavailable | R3 names the exception. R8's table gains the outcome for "unavailable" inside and after the window: **access falls back to Free; the payment status stays "unverified" and is never recorded or shown as unpaid.** R10's window ends early only when a **complete** check — subscription, invoices and payments for the period — resolves coverage; a subscription lookup that merely answers does not end it. A consequence the review did not raise is put to the owner as D-G2: whether a permanent Free choice may be spent while the status is unverified |
| 2 | R14 must guarantee recovery with no further webhook, and never let two workers process the same abandoned event | R14 rewritten: a durable claim with a lease on the event row; reclaim by three triggers that need no delivery; one winner by compare-and-set; what the event row must keep so the work can be redone; the test with a crash and no further delivery, and the two-reclaimer test. New fact F11 |
| 3 | §6 still said every refused billing request changes nothing | §6 separates the rejected operation (never performed) from the verified reconciliation that may run before the refusal (permitted, billing records only) |
| 4 | The audit called rows "covered" without verifying the tier bought or excluding authorisation payments, and called `created` rows "unpaid" | The SQL and its note say "candidate coverage record" and "created checkout"; both state that the audit measures evidence gaps and cannot certify activation readiness. §5's third activation condition no longer rests on the audit |
| 5 | D5-b — an upgrade for which the provider takes no immediate payment — is a new exception to the payment-only rule, not an implementation detail | Taken out of R8 as a rule. It is a separate decision, held until checklist F1 is observed; nothing is built for it and `choices` is not activated with it open |
| 6 | "Refunded or disputed" in the grace exclusions was looser than the stated policy | The exclusion reads "coverage revoked by a full refund or a lost dispute". A partial refund or an open dispute has no effect on eligibility, as it has none on coverage (5-24, interim rule unchanged) |

Batches: Rb-1 is split into **Rb-1a** (provider-independent: event recovery, locking, deterministic safety tests) and **Rb-1b** (the items that wait for a provider observation or were not named in the third review's recommendation).

## 1. What inspection of the code added since the decision table

Read at `5385030`; file and line references are in §8. Each changes a rule below.

| # | Fact | Consequence |
|---|---|---|
| F1 | **A payment record never grants access today.** Paid access comes only from the subscription row's status and its stored `billing_period_end`. The charge table (`subscription_charge`) is consulted only to *end* a period (full refund, lost dispute), and only on an exact match of period dates | "Verified payment coverage as the source of paid access" (D5) is a new resolver, not a tightening of an existing one |
| F2 | **Checkout completion writes no charge record.** Charges are recorded only when the provider's `subscription.charged` event arrives. A charge row stores the payment, the invoice and the invoice's billing dates, **but not the plan or tier that was bought** | Between a verified checkout and that event there is no evidence of payment in the database; and no stored record says what a payment bought |
| F3 | **No grant opens the Playground.** `access_grants` rows of source `admin_grant` and `promotion` affect Constitution learning only; `payment` rows are the legacy pass and set a label. The only override the Playground resolver honours is the **admin role**, applied last. **There is no staging-grant mechanism in the code** | Staging test accounts hold their tier through subscription rows inserted without charges. Under a coverage rule they would all resolve as Free unless a distinct, staging-only source is added (R8) |
| F4 | **An unpaid checkout has no practical automatic expiry.** The application sends no `expire_by`; the provider documents a 30-year default when none is supplied. No cleanup job or abandon action exists | The abandoned-checkout block (H3) lasts for practical purposes indefinitely, not "until the provider expires it" |
| F5 | When the provider reports `cancelled`, the row is archived at once and the account resolves as having no subscription — **Free under `choices`, the Free gate under `monthly` — whatever was paid for** | The contradiction the first review found in D3 is in the code as well as in the table |
| F6 | Under `choices`, a live row whose stored period has elapsed gives **no Playground at all** — not even the Free one — until a webhook or a support action corrects it | H7 is worse under `choices` than the table said |
| F7 | The cancel, plan-change and checkout-completion paths do not take the per-subscription lock that webhooks and the support reconcile take | Each can interleave with a webhook's write (§3) |
| F8 | A webhook event left in `processing` (a crash mid-handling) is acknowledged on every retry and never reprocessed | A lost `charged` event produces exactly the stale period of H7 — and, under a coverage rule, a payer with no evidence of payment (R14) |
| F9 | The billing page offers upgrade and downgrade on a subscription already set to cancel at period end; `ReconciliationBusy` is uncaught in the support reconcile (a 500); the notices `upgrade` and `welcome` exist but nothing triggers them | The first is in R5; the second in R14; the third is left alone |
| F10 | Provider documentation: plan changes are refused for subscriptions paid by UPI or e-mandate; a paused subscription's example shows its cycle dates as null; deliveries "may not always" arrive in order and may repeat | Checklist F2, D2, E5; R14 |
| F11 | **The event row keeps a digest of the delivery, not its content, and the application has no scheduled job.** What a `charged`, refund or dispute event needs in order to be redone — the payment or dispute it names — exists only in the request that delivered it. The row does carry an attempt count and a last-updated time | Recovery that does not depend on a redelivery needs (a) those identifiers kept on the row and (b) something that runs without a delivery (R14) |

## 2. The rules proposed for approval

Each rule shows where it came from and whether it reaches `monthly` users. **"Under `choices`" means behind the existing flag: `monthly` behaviour is byte-for-byte unchanged.** A rule gated by a provider check is not built until that check has a recorded result.

### Access

**R1 — A checkout that was never paid changes nothing.** *(D1.)* A subscription row that has never carried a verified payment grants nothing and removes nothing: the account resolves exactly as it would without that row. **The row itself is kept and stays current** — it is what refuses a second subscription — until the provider reports it cancelled or expired. Nothing is archived locally on the application's own say-so. Under `choices`. Closes H3.

**R2 — Clearing an unpaid checkout.** *(D1.)*
- (a) New checkouts are created with an expiry (`expire_by`), so an abandoned one ends at the provider on its own. Proposed: 24 hours. **Reaches `monthly`** (the create request changes). Gated by checklist A1, A2.
- (b) "Cancel this checkout" on the billing page, beside "Continue checkout" — **built only if the provider accepts cancelling an unpaid subscription (A3)**. If it does not, no button is added and nothing is archived: R1 has already restored the account's access, the checkout stays as it is with "Continue checkout", and (a) ends new ones in time. A checkout created before (a) existed then stays open; the account can continue it but cannot choose the other plan — recorded as a known limit, to be resolved with the provider's support if it occurs. **Reaches `monthly`.**
- (c) **Race rule.** The action takes the per-subscription lock, re-reads the provider, and proceeds only if the subscription is still unpaid. If a payment has arrived it does not cancel: it records the payment and shows the subscription as started. The row is archived only after the provider confirms the cancellation. A payment event that arrives afterwards for the archived row is recorded against that row and honoured as coverage (R8); it can never create or alter a second subscription (B1-B03 already guarantees the second half). Gated by A4, A5.
- (d) Choosing the other plan while a checkout is open is allowed only after the provider has ended that checkout; never by creating a second subscription.

**R3 — Paid → Free: what the account keeps.** *(D2.)* Under `choices`. Paid access ends when coverage is **established absent**, not merely unrecorded (R8). **One exception, stated here so that R3 and R10 agree:** when coverage is *unavailable* and R10's window has run out, or the account was never eligible for it, access falls back to what is described below **while the payment status stays "unverified"** — it is not established absent, it is never stored or worded as unpaid, and every later check can restore paid access at once (R8). In both cases:
- every law the account chose as a Free account (a ledger row) and still has active stays fully usable;
- every other law it had active at that moment becomes **read-only with all its data kept** — Bare Act readable, progress, sections and schedule stored, no Learn and no completion — until the user chooses it;
- **a law the user had removed stays removed.** Nothing re-adds it: not the end of paid access, not the selection screen's defaults, not a month boundary. It can be chosen again like any law — free of charge if it has a ledger row, otherwise spending a choice;
- no ledger row is created, changed or deleted by the transition itself (5-21: nothing is backfilled).

**R4 — Paid → Free: selection.** *(D2.)* Under `choices`. The remaining allowance (3 minus ledger rows) is spent only by the user, one law at a time, on a confirmation that says the choice is permanent; the choice, membership and selection are saved atomically (5-19, as B1 already does for a Free add). No deadline and no automatic selection. An account with no allowance left sees its other laws read-only, with the plans link. An account that was never Free has three choices. On paying again every law is usable at once and the ledger is untouched.

**A permanent choice is never spent silently.** A ledger row is written only by a request that was itself a Free-choice confirmation: the confirmation the user saw named the law and said the choice is permanent, and the request says so. A request made as anything else — a paid add, a section save on a law added while paying — never writes the ledger, **whatever the account has become by the time it commits**. If the account is no longer paid at commit, that request is refused: nothing is added, no choice is spent, and the response returns the user to the confirmation with what they had entered (the law, the sections chosen) kept, saying that the paid plan ended and asking whether to use one of the *n* choices. The reverse is harmless: a Free confirmation that commits after the account has paid again adds the law as a paid add and spends nothing. Closes H2 together with R3.

**R5 — Cancelling stops future billing. It does not end access.** *(D3.)* Two separate facts about an account, never derived from one another:
- *billing*: whether the provider will charge again — changed by Cancel;
- *access*: whether a verified payment covers today — changed only by time, a full refund or a lost dispute (R8).

A cancelled subscription — cancelled at cycle end, immediately, here or at the provider — keeps its paid access until the end of its verified coverage, then R3 applies. The access half is under `choices`. Consequence for the code: an archived row's remaining coverage must still be read (today it is discarded with the row, F5). The billing page says both facts in separate sentences ("No further payments will be taken." / "Your plan stays active until {date}."), and stops offering a plan change on a subscription that is ending (F9). **The wording and the plan-change removal reach `monthly`.**

**R6 — Interrupted subscriptions: pending, halted, paused.** *(D3.)*
- *Access*, under `choices`: paid while a verified payment covers today; Free (R3) once coverage is established absent — instead of the indefinite block (5-20 rows 7–10).
- *Cancel*, **reaches `monthly`**: offered to halted, paused and pending accounts, each only if the provider accepts it in that state (checklist B3–B5), each under R5 — it never shortens access. Under `monthly`, where a pending account's access is by status and not by coverage, a cancellation that would end that access immediately is **not offered**; only a cycle-end cancellation is, if the provider accepts one.
- *Recovery*: a link to a provider-hosted page, only if one exists and its effect has been observed (C4). Otherwise the page says plainly that the payment method is changed through the provider's own message, and offers Cancel. **Paused: no self-service resume**; the page says the subscription is paused and gives the support contact. **Reaches `monthly`** (new panels on the billing page).
- *Labels*, **reaches `monthly`**: "Resume Playground" becomes "Manage subscription" wherever nothing can be resumed; the ended-period title "Your Playground is paused" is reworded so that it no longer collides with the paused state.

**R7 — Pending.** *(5-20 rows 11, 12.)* Under `choices`: covered → the paid tier including adds. **Free only when coverage is established absent** — a successful check with the provider found no captured payment for the period — and subject to the outage policy chosen under R10. **A missing local record alone never makes a pending account Free.** Where coverage is established absent this is stricter than today (a pending account currently keeps its laws on status alone) and needs the owner's explicit confirmation. Gated by C1: which period a pending subscription's dates describe.

### Evidence

**R8 — What counts as paid access.** *(D5.)* Under `choices`.

*The coverage record.* One record per payment, written once and not edited except to mark a refund or a dispute:

| Field | Source | Why |
|---|---|---|
| the payment, and that it was captured | the provider's payment, fetched | a status of `active` is not a payment |
| the subscription and the invoice it paid | the provider's invoice, fetched; the invoice names the subscription | ties the payment to one subscription's billing cycle |
| **the tier bought** | the plan on that invoice at the time of the charge, mapped to a tier and stored **on the record** | the subscription row's tier can change later. **An old Plus payment never becomes Pro coverage because the row now says Pro** |
| **the interval covered** | the invoice's billing start and end | provider cycle dates on the subscription are a schedule, not evidence |
| refund and dispute state | the provider's events and fetches | a full refund or a lost dispute revokes that record's coverage only |

Not coverage: **a payment that is not for an invoice of a billing cycle** — an authorisation or token payment made to set up the mandate, whether or not it is later refunded — and any payment whose invoice, plan or interval could not be verified. Today's charge rows carry the invoice and its dates but not the tier (F2): two additive columns are needed, and rows written before them have no stored tier (see "unavailable" below).

*The tier of access* is the tier on the record that covers now. If two records cover now, the one for the newer subscription governs (5-20 row 15). An upgrade for which the provider takes a payment at once has its own coverage record, and that record raises the tier: the payment-only rule, nothing new. **An upgrade for which the provider takes no payment until the next cycle is not covered by this rule and is not decided here.** Honouring it would be a second exception to "paid access comes only from a verified payment" (the first is R10). It is decision **D5-b** (§7): separate, the owner's, taken only after checklist F1 has shown what the provider actually does. Until then nothing is built for that case, the locked rule ("upgrade takes effect now") stands unchanged under `monthly`, and `choices` is not activated with D5-b open (§5).

*The sources of Playground access*, in order:
1. **Admin role** — unchanged, applied last, wins.
2. **Verified payment coverage** — a coverage record, not revoked, whose interval contains now.
3. **Authorised staging grant** — a new, explicit source: honoured only where the environment is staging (a test asserts it is ignored in production), never created by application code, listed for every account that holds one. Without it every staging test account would become Free the day this rule is switched on (F3). Existing staging subscription rows, grants and roster history are not edited.
4. Otherwise Free.

Existing `access_grants` rows are untouched and keep exactly their present effect (Constitution learning; the legacy label); **this rule gives no existing grant any Playground access it does not have today.**

*Three determinations, never two.* For an account with a subscription row, coverage for "now" is one of:

| Determination | Means | Access |
|---|---|---|
| **Covered** | a coverage record's interval contains now | the paid tier on that record |
| **Established absent** | a **complete** check with the provider shows no captured payment for the period; or the record was revoked by a full refund or a lost dispute; or the last interval ended and a complete check shows nothing after it | Free (R3), or R1 for a row that never had a payment |
| **Unavailable** | there is no local record **and** no successful check: a subscription older than the charge table, a lost event (F8), a record without a stored tier, or the provider could not be reached | **not treated as unpaid.** The reconciliation of R9 tries to turn it into one of the other two. Until it does: inside R10's window, the paid tier last verified; **after the window, or where the account is not eligible for it, the Free fallback of R3 with the status "unverified"** — the notice says the subscription could not be confirmed, never that a payment is missing, and nothing is stored that says unpaid. `choices` is not activated while any live subscription is in this state for a reason other than a current provider outage (§5) |

*A complete check* is one in which the subscription, its invoices for the period and the payments on those invoices were all fetched and verified. A check in which any of them failed, timed out or was not attempted is incomplete: it establishes nothing, and coverage stays unavailable. **The subscription endpoint answering — whatever status it reports — is not a complete check.**

**An empty charge table is not evidence that nobody paid.** No rule in this plan removes access because a local record is missing; the one case in which access is reduced without established absence is the fallback after R10's fixed window, and it is labelled unverified.

The first payment is recorded as a coverage record at checkout completion — from the verified signature, then the fetched payment and its invoice — when, and only when, it is a payment for a billing cycle. Until a first payment is recorded the account is Free with the notice "We're confirming your payment" (note e1 of the 5-20 proposal); R1 applies if none ever arrives.

**R9 — When stored state looks stale.** *(D4.)*
- (a) When a live row's stored period has elapsed, or its coverage is unavailable, the billing page — and, under `choices`, the Playground gate — runs the provider reconciliation before rendering: under the per-subscription lock, at most once per account per few minutes, never blocking the page for longer than a short timeout. **Reaches `monthly`: a page view now calls the provider.**
- (b) **The lookup corrects the stored row; it does not grant access.** Paid access follows only if the same reconciliation finds, verifies and records a coverage record for now (R8). "Provider says `active`" proves nothing by itself: only a complete check (R8) that finds no captured payment for the period makes it established absent, shown as "We're confirming your payment" while a first charge may still be in flight. If the invoice or payment fetch did not complete, coverage is unavailable, not absent.
- (c) A failed or busy lookup changes nothing on the page: the same actions as before, Cancel included, with "We couldn't confirm your subscription just now." The failure itself neither grants nor removes access — see R10.
- (d) A plan change is accepted only when the lookup in the same request succeeded. **Reaches `monthly`.**
- (e) Standing safeguards, pinned by tests: "Subscribe" is never offered or accepted while a live row is current; Cancel is never hidden because of a date; no path creates a second provider subscription for an account.
- (f) What the lookup may write is listed in §6; it never touches learning data, choices, the roster or devices.

**R10 — Outage policy: a separate access-policy exception, the owner's explicit choice.** *(D4.)* **Chosen by the owner on 2026-12-01: G1, 72 hours, fixed.** The choice settles the policy; it does not approve the plan or authorise building it. The question: an account's last verified coverage has ended, the next period's coverage is **unavailable because the check with the provider failed** — not established absent — what does the account get?

| Option | Eligibility | Starts | Ends | Effect on the user |
|---|---|---|---|---|
| G0 — none | — | — | — | At the end of verified coverage the account is treated as Free: **the laws beyond its Free choices become read-only — a paying user loses the use of laws they were using, with their data kept — until a check succeeds.** Every later page view retries (R9) |
| **G1 — 72 hours** *(recommended by the second review and by this plan; chosen)* | all of: the account's coverage for the interval that just ended was verified and not revoked; the row is live and not cancelled; coverage for the new period is unavailable because a check did not complete — any of the subscription, invoice or payment fetches failed or timed out | the end of that verified interval — a fixed moment | **early, only when a complete check (R8) resolves coverage for the period** — to covered (paid access continues on evidence) or to established absent (Free); a subscription lookup that answers while the invoices or payments could not be read does not end it. Otherwise **72 hours after the start, fixed: a retry, a new failure or a page view never moves it** | paid access continues unchanged through a genuine verification outage of up to three days; after that, the Free fallback of R3 with the status unverified, and the notice |
| G2 — 7 days | as G1 | as G1 | as G1 with 7 days | as G1, for a week |

Never eligible under any option: an account whose **complete** check found no payment (established absent); a first payment (R8's notice applies); an account whose coverage for the interval that just ended was **revoked by a full refund or a lost dispute**; a cancelled subscription past its coverage; coverage that is unavailable because history is missing rather than because of an outage (that is resolved by reconciliation before activation, not by grace). **A partial refund or an open dispute changes nothing here**: it does not revoke coverage (5-24, interim rule unchanged), so it neither removes eligibility nor creates it. One window per ended interval: a second outage in the same unverified period does not open another.

*After the window.* If the 72 hours end with coverage still unavailable, the account has the Free fallback of R3 and the status **unverified**. That is not a finding about the payment: nothing records the period as unpaid, the notice reads "We couldn't confirm your subscription", every later page view retries (R9), and a complete check that finds the payment restores the paid tier at once with nothing lost. **Open point for the owner (D-G2):** in that state the user could spend a permanent Free choice on a law that their payment, once confirmed, would have covered anyway. Recommended: the selection stays available — otherwise an account whose check never completes could not use its Free choices at all — but its confirmation says that the subscription could not be confirmed and that a confirmed plan would cover the law without using a choice. The alternative is to withhold selection while the status is unverified.

Why the recommendation moved: revision 1 preferred G0 on the claim that a payer "is not locked out". That was wrong in what matters — their laws are locked. With coverage as the only source of paid access, an outage on the checking side would otherwise take laws away from people whose payment has in fact gone through. A fixed 72 hours bounds the access given without evidence. It remains an exception to R8 and is recorded as one.

### Presentation

**R11 — Notices.** *(D8.)* Derived from account state, not from a `?notice=` parameter; each appears only where its rule applies.

| Notice | Shown when | Where | Model |
|---|---|---|---|
| We're confirming your payment | a row with no coverage record yet (R8), or a check that found the plan active and no captured payment (R9b) | Playground home, billing | `choices`; billing page both |
| Payment problem — we'll retry | pending | Playground home, billing | both (exists today as the pending banner; wording reviewed) |
| Payment retries have stopped | halted | home, Today, Calendar, billing | both (exists; link label per R6) |
| Subscription paused | paused | the same | both (exists) |
| No further payments will be taken — your plan stays active until {date} | cancelled, coverage ahead (R5) | home, Profile card, billing | access sentence `choices`; billing sentence both |
| Your paid plan has ended — choose up to *n* laws to keep learning | paid → Free with allowance left (R4) | Playground home, Manage laws | `choices` |
| Your paid plan ended while this was saving — nothing was added and no choice was used | R4's refused save | the confirmation it returns to | `choices` |
| We couldn't confirm your subscription just now | failed check (R9c); during a grace window if one is chosen | billing; home under `choices` | both |
| This checkout was cancelled / has expired | R2, on the provider's report | billing | both |

Not built: the checkout summary, success and failure pages of the Coverage Pack (D1–D5), which carry price and tax placeholders under the open decision 5-1 — the existing in-page failure text stays; the dormant `upgrade` and `welcome` notices, which no rule here triggers.

**R12 — Browse for a paused account.** *(D9.)* Browse's copy follows the same account reading as the header: under `monthly`, a paused account no longer reads the Free-only line while its header says "Playground subscription paused"; under `choices`, covered → the paid copy, established absent → the Free copy. **Reaches `monthly`** (one line on an accepted M3 page).

**R13 — The synthetic "expired" state.** *(D6.)* The read-only "expired" pages are retired **in the batch that gives real ended subscriptions their own tested pages (Rb-3), not before**. Kept: (a) the resolver's handling of a terminal row that is still current — it must resolve safely, as an ended subscription, with a test; (b) every assertion that an ended account's laws, progress, sections, schedule and ledger rows are preserved, re-pinned onto shapes the service really leaves. Under `monthly` the fixture shape is unreachable by real accounts, so no real user's page changes.

### Delivery of provider events

**R14 — No payment event is lost or applied twice.** *(F8, F11; second and third reviews.)* In Rb-1a, before any rule reads coverage. **Reaches `monthly`**, not visibly.
- *A durable claim.* Handling an event is a claim on its row with a lease: the row's status, attempt count and claim time are committed before any work starts (they are today), and the claim is valid for a bounded time. Nothing about an event in progress is held only in memory.
- *Reclaim that needs no further delivery.* An event whose lease has run out is abandoned work. It is taken up again by any of three triggers, none of which is a redelivery of that event: (1) a **reclaim pass** run as a command, for a scheduled job or an operator — the application has no scheduler of its own (F11), so the schedule is set-up outside the code and is recorded as a deployment requirement; (2) the same pass run once when the application starts; (3) opportunistically, bounded, whenever any provider event is handled. A redelivery that finds a stale claim also takes it over instead of answering "duplicate". Deploying the schedule is not part of this plan (no deployment is); until it exists, triggers 2 and 3 are what runs.
- *One worker per abandoned event.* A reclaim is a single compare-and-set on the row — status still `processing`, claim time still the one read, lease expired → new claim, attempt count plus one — so of two reclaimers exactly one wins and the other does nothing. A handler whose lease was taken over cannot overwrite the new owner's result: every completion is conditional on still holding the claim. The per-subscription lock (B1-B02) is taken as now, so a reclaim and a live event for the same subscription cannot interleave either.
- *What the row must keep.* To redo the work without the delivery, the row keeps the identifiers the delivery carried — the subscription (kept today) and the payment or dispute it names (not kept today; **two additive, nullable columns, applied by hand like every migration and not applied to any shared database under this plan**). No delivery content is stored. An abandoned event reserved before those columns existed has its subscription row reconciled and is then marked as a problem event, visible to support and open to a redelivery, with its payment left to the reconciliation of R9 — it is never marked done.
- *Bounded attempts.* After a fixed number of failed reclaims an event becomes a problem event, visible to support; it is not retried for ever and not silently dropped.
- *Safe repetition.* Processing an event any number of times leaves the same rows: the subscription state is whatever the provider reports now, and a payment yields exactly one record (the table is unique per payment).
- *Order.* The provider says deliveries "may not always" arrive in order and may repeat, and retries for 24 hours. Event names and times never decide state; the provider's current answer does (already so for the subscription row; extended to payments, invoices, refunds and disputes).
- *Busy and failed.* A reconciliation that cannot take the lock answers 503 so the provider retries; in the support action it is a message, not a 500 (F9).
- *Tests*: **a crash after the event is reserved and before anything is written, with no further delivery — the reclaim pass alone completes it**; a crash after the payment record is written and before the event is marked done, likewise; **two reclaim passes at once on one abandoned event — exactly one processes it**; a reclaim racing a redelivery; a handler that finishes after its lease was taken over; the attempt limit; the same event delivered twice, and concurrently; `charged` before `activated`; an old event after a newer one; a refund for an earlier interval during a later one. Each asserts the final rows, on SQLite and on the throwaway Postgres.

## 3. Races and concurrent requests

Race ids are X1–X12 (the checklist's own ids are A–F). Each row becomes at least one test on SQLite and, where the lock or the transaction matters, on the throwaway Postgres used for B1. **Provider-independent** rows can be tested deterministically before any provider observation.

| # | Race | Today | Rule | Needs the provider? |
|---|---|---|---|---|
| X1 | The user cancels an open checkout while paying in another tab | no cancel exists | R2(c): lock, re-read, cancel only if still unpaid; a payment wins | yes (A3–A5) |
| X2 | A payment's event arrives after the checkout row was archived | recorded against the archived row; current row untouched (B1-B03) | honoured as coverage for that payment's interval (R8); never creates or alters another subscription | no |
| X3 | Two "Subscribe" requests at once (double click, two tabs) | one reservation; the second is told `in_progress` or handed the same checkout | unchanged; pinned | no |
| X4 | Checkout completion and the `charged` event land together | completion takes no lock (F7) | completion takes the lock; the payment yields one coverage record whichever arrives first | no |
| X5 | Cancel or plan change interleaves with a webhook's write | neither takes the lock (F7) | both take it and re-read the row inside it | no |
| X6 | Cancel requested just as the provider renews | the cancel applies to whatever cycle the provider is in | the page states the coverage end read **after** the cancel; R5 guarantees a renewed interval, if paid, is honoured | yes (B1, E2) |
| X7 | The user subscribes again while an earlier cancelled subscription still covers today | allowed (the old row is archived) | allowed; the newer subscription's record governs the tier; coverage is never summed or extended | no |
| **X8** | **Paid access ends while an add or a section save is in flight** | — | **The save decides on the entitlement read inside its own transaction. If the account is paid at commit, it is a paid add. If it is not, the request is refused unless it was made as a Free-choice confirmation (R4): nothing is added, no ledger row is written, and the user is returned to the confirmation with their input kept. A choice is never spent by a request the user did not make as a choice** | no |
| X9 | Many page views trigger the lookup of R9 | — | one lookup per account per window; others render from stored state; `ReconciliationBusy` renders the page unchanged, never a 500 | no |
| X10 | A refund or dispute event for an earlier interval arrives during a later paid interval | matched on exact dates of the current period | revokes that record's coverage only (5-20 row 13) | no |
| X11 | An event stuck in `processing` (F8), and no further delivery of it ever arrives | acknowledged for ever, never reprocessed | R14: reclaimed after its lease by the reclaim pass | no |
| X12 | Two workers reclaim the same abandoned event; or a reclaim meets a late redelivery or the original handler finishing | — | R14: one compare-and-set winner; completion conditional on holding the claim | no |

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
| M-9 | Cancel, plan change and checkout completion take the per-subscription lock | X4, X5 | nothing visible; under contention a request may be asked to retry |
| M-10 | Link labels and the ended-period title | R6 | "Manage subscription" where "Resume Playground" led nowhere; a different title on the ended-period page |
| M-11 | Browse line for a paused account | R12 | one line of copy |
| M-12 | The first payment is recorded at checkout completion; coverage records gain the tier bought | R8 | nothing visible. **An additive migration (two columns), applied by hand before the code that reads them** |
| M-13 | Provider events: durable claim and reclaim after a crash without a further delivery, one worker per abandoned event, safe repetition, order-independence | R14 | nothing visible; fewer accounts left with stale state. **An additive migration (two nullable columns on the event table), applied by hand; a scheduled reclaim command is a deployment requirement** |

Not reaching `monthly`: R1, R3, R4, the access halves of R5 and R6, R7, R8's resolver and staging source, R9's gate lookup, R10, R13.

## 5. Batches

Each is its own stacked draft PR and its own approval. B1 needs an acceptance decision before any of them.

| Batch | Contains | Reaches `monthly` | Waits for |
|---|---|---|---|
| **Rb-0 — verification, no source** | run the provider checklist in test mode; the read-only coverage audit, prepared here (`M8-Rb-coverage-audit.md`), run by the owner; both recorded | no | the owner's authorisation of test mode (checklist V0) and of running the audit |
| **Rb-1a — billing safety, provider-independent** | provider-event recovery (R14, M-13); locks on cancel, plan change and checkout completion (M-9; X4, X5); the support reconcile's busy message instead of a 500 (F9); safeguards pinned by tests (R9e; X3); deterministic tests against a mocked client for X2, X11, X12 and R14's cases. **No visible change for any user** | **yes** — M-9 and M-13, neither visible | **approved by the owner on 2026-12-02** ("Approve Rb-1a"), as recommended by the third review. No provider observation. The approval covers M-9 and M-13 only. **Built on `pg-m8rb1a-billing-safety`; record, effects on `monthly` and verification in `M8-Rb1a.md`. Not accepted** |
| **Rb-1b — billing safety, conditional** | the coverage record with the tier bought, written at completion and on `charged` (M-12); lookup before render and its failure handling (M-7, M-8); F9's plan-change removal and wording (M-5, M-6) | **yes** — every item is on the list of §4 | approval of each M- item, and for M-12 checklist E1 (what a charge carries), for M-7 E2, for M-8 F1. M-5 and M-6 need no observation but are visible and were not named in the third review's recommendation: held until named |
| **Rb-2 — interrupted and unpaid states** | checkout expiry and, if supported, cancel (M-1, M-2); Cancel for interrupted states (M-3); panels, labels, Browse (M-4, M-10, M-11) | **yes** | checklist A1–A6, B1–B6, C1–C5, D1–D3 |
| **Rb-3 — transitions under `choices`** | the coverage resolver and staging source (R8); R1, R5–R7 access; paid → Free (R3, R4); the outage policy chosen (R10); notices (R11); the gate lookup; retire the expired presentation (R13); the four `test_known_defect_*` tests reversed | no | Rb-1a and Rb-1b; D-G2; **D5-b decided**; held for review |

**What does not wait for the provider.** Corrections to this plan; the audit's preparation; and Rb-1a. Its deterministic tests cover X2, X3, X4, X5, X11, X12 and R14's cases against a mocked client. The tests for X7, X8, X9 and X10 exercise source that belongs to Rb-1b and Rb-3 and are written with those batches. **Rb-1a is implementation; the owner approved its start on 2026-12-02.** That approval approves nothing in Rb-1b, Rb-2 or Rb-3, and is not acceptance of what is built. Provider-dependent actions (R2's cancel, R6's cancel and recovery, D5-b) wait for their own observations.

**The coverage audit and activation.** `M8-Rb-coverage-audit.md` counts, for every live subscription, whether the database holds a **candidate coverage record** for now, records but no candidate, or no record at all — and says in its first lines that no record means evidence unavailable, not unpaid. Its labels are provisional: a candidate has not had its tier bought verified and may be an authorisation payment. **The audit measures evidence gaps. It cannot certify that `choices` is ready to activate.** This plan does not ask for production access; the owner runs it. Conditions before `choices` could be activated anywhere, in addition to 5-6b, 5-13, H2, H3 and D5-b:
1. R14 is deployed with its reclaim schedule, so no further evidence is being lost;
2. every live subscription's coverage has been turned from unavailable into covered or established absent by reconciliation with the provider — a separate, explicitly approved step if it writes historical records;
3. that reconciliation's own record — each live subscription's determination under R8, with the tier and interval verified — shows none unavailable for a reason other than a current outage. The audit, re-run, can show that gaps remain; it cannot show that none do.

## 6. Verification

- **Tests first for the defects**: each `test_known_defect_h*` is reversed in the batch that fixes it, never deleted.
- **What may and may not change — the contract.**

  | Request | May write | Must be identical before and after |
  |---|---|---|
  | A refused learning or roster request (Learn, completion, add, remove, selection) | nothing | every row of the account |
  | A refused billing action (plan change, cancel, cancel checkout, subscribe) | **the rejected operation is not performed**: no plan change, cancellation or new subscription is requested at the provider or stored. If the request ran the verified reconciliation before refusing — R9(d) requires it for a plan change, R2(c) for cancelling a checkout — the billing-record updates of the row below are permitted, and only those | **learning progress and revision progress, sections selected, overlay items, roster periods and items, the choice ledger, devices, device sessions and replacements**; and, of the billing records, everything the rejected operation itself would have changed (the plan, the cancel flag and the scheduled change as the user requested them) |
  | A page view that does **not** trigger R9 | nothing | every row of the account |
  | A page view that triggers R9, or a provider event | **billing records only**: the subscription row (status, provider ids, cycle dates, cancel flag, metadata, and the archiving of a row the provider reports ended); coverage records (a verified payment inserted; refund and dispute fields); the event log and the lookup's own bookkeeping (attempt time, outcome); the audit log | **learning progress and revision progress, sections selected, overlay items, roster periods and items, the choice ledger, devices, device sessions and replacements** |
  | R4's confirmed selection | the ledger row, the membership and the selection, atomically | everything else |

  Each is checked by a full dump of the account's rows before and after, compared table by table against this contract — not by row counts.
- **Races** (§3): deterministic interleavings on SQLite; the lock and transaction cases on a throwaway local Postgres.
- **Provider**: a mocked client for logic; recorded test-mode observations (checklist) for behaviour. A rule whose check is NOT RUN is not built.
- **Read-back**: the M8 read-back of 13 subscription states × both models × 13 pages, extended with cancelled-with-coverage, unconfirmed first payment, the three coverage determinations, paid → Free at k = 0…3 including a previously removed law, and the lookup outcomes. Under `monthly`, every row must be byte-identical to the accepted M8-Ra head except the changes listed in §4, each named.
- **Billing matrix**: regenerated; every action added or removed must appear in §4.
- **Date independence**: the full suite at simulated dates (`m8/tools/fakedate_plugin.py`), since these rules are all about time; R10's window is tested for the fixed expiry that retries cannot move.
- Full suite locally and one executed CI run per batch, on exact commits.

Carried as NOT RUN unless separately run: live-mode provider behaviour; hosted comparison (staging blocked, A5); browser zoom; accessibility scan; screen reader; Playwright-gated tests; UPI and e-mandate flows.

## 7. Decisions asked of the owner

"Review 1" and "Review 2" are the forwarded recommendations of 2026-12-01; "Plan" is this document's. None is an approval. The third review's points are in §0 and in the rows it added (D5-b, Rb-1a).

| # | Decision | Review 1 | Review 2 | Plan |
|---|---|---|---|---|
| B1 | Local acceptance of B1 | — | accept as carried, with its original failing tests, later fixes and blockers retained | option A — **accepted (local) as carried by the owner, 2026-12-01** |
| V0 | Provider checks in test mode | — | authorise, against a disposable database and a temporary HTTPS webhook endpoint; credentials through the environment, not chat | **authorised by the owner, 2026-12-01**, as described in checklist V0 |
| D1 | Unpaid checkout leaves the account as it was (R1); expiry and cancel (R2) | agree; cancel only if supported; handle the payment race | no local archiving when the provider refuses | R1, R2 |
| D2 | Paid → Free (R3, R4) | agree; removed laws do not return | never spend a choice silently | R3, R4 |
| D3 | Cancel stops billing, coverage ends access (R5); interrupted states (R6) | correct the contradiction; verify recovery and cancellation | — | R5, R6 |
| D3-m | Under `monthly`, Cancel for a pending account | — | — | only a cycle-end cancel, only if the provider accepts one; otherwise not offered |
| D4 | Lookup before render; safeguards (R9) | agree; a lookup is not proof of payment | state what the lookup may write | R9, §6 |
| **D-G** | **Outage policy (R10)** | decide explicitly | prefer 72 hours for previously verified payers during a genuine verification outage, fixed expiry | G1 — **decided by the owner, 2026-12-01: "72 hours, fixed"** |
| D5 | Paid access from verified coverage; admin role and a staging-only grant preserved (R8) | agree | attach coverage to what was bought; an authentication payment is not a paid period; unavailable is not unpaid | R8 |
| **D5-b** | An upgrade inside a paid interval for which the provider takes no payment at once | — | — | **held: a separate decision after checklist F1.** It would be a second exception to the payment-only rule (third review). Not part of any approval of this plan; nothing is built for it; an activation condition |
| **D-G2** | After the 72 hours, with the status unverified: may a permanent Free choice be spent? (R10) | — | — | yes, with the confirmation saying the subscription could not be confirmed; alternative: withhold selection. Open |
| **Rb-1a** | Start the provider-independent part of Rb-1 (M-9, M-13 and the deterministic tests) | — | — | **approved by the owner, 2026-12-02: "Approve Rb-1a"** — the answer to the question put directly: event recovery without a further delivery, with a migration file written and applied to no shared database; the lock on cancel, plan change and checkout completion; a message instead of a 500 from a busy support reconcile; deterministic tests against a mocked provider; its own stacked draft branch, a full local suite and one CI run. Rb-1b, Rb-2, Rb-3 and D5-b stay held. No merge, deployment, shared-database migration or `choices` activation |
| D6 | Retire the synthetic expired presentation with Rb-3 (R13) | agree | — | R13 |
| D7 | Transitions under `choices`; each `monthly`-reaching change approved by name | agree | keep approval pending the corrected plan and the relevant observations | §4: M-1 … M-13, pending |
| D8, D9 | Notices (R11); Browse wording (R12) | include in the plan | — | R11, R12 |
| D10 | Pending without coverage (R7) | — | Free when coverage is established as absent, subject to the outage policy — not because a local record is missing | R7 |
| D11 | Provider-event recovery in Rb-1 (R14) | — | include it | R14 |

Routed elsewhere, not decided here: 5-24 (partial refunds, open disputes — interim rule unchanged); 5-13 (rollback window); 5-6b (activation blocker); 5-1 (prices); 5-7 (Max); F10's UPI finding (recorded when observed).

## 8. Sources in the code (at `5385030`)

`entitlements/service.py` 105–160 (resolution order), 210–263 (`choices` overlay: only "no row" is Free), 274–283 and 338 (charge effect only ends a period), 386–390 (`_paid_period_over`); `subscriptions/charge_sync.py` 51–89 (the only writer of charges: payment, invoice, invoice dates; no plan or tier); `subscriptions/charge_repository.py` 281–298 (exact-period match); `alembic/versions/20260916_0020_subscription_charge.py` (the table); `subscriptions/service.py` 91–148 (create, complete — no lock, no charge), 150–165 (cancel: `active` only, no lock), 284–306 (existing rows), 347–381 (no `expire_by`), 419–420 (terminal row archived); `subscriptions/webhooks.py` 130–172, 219–318 (reservation and duplicates; every supported event does a provider GET and persists; other events ignored); `subscriptions/models.py` 32–34 (`processing` acknowledged); `subscriptions/routes.py` 96–178 and `subscription_manage.html` (no provider call on the page; actions per status); `admin/store.py` 63–80 and `web/entitlements.py` 108–111 (grants reach Constitution learning only); `playground/roster/postgres.py` 243–288, 446–485, 581–626 (carry-forward skips removed laws; re-add of a chosen law is free; removal keeps the ledger); `playground/view.py` 1832–1931 (banners).

## 9. Risks

1. **R8 switched on over missing history** would treat payers as unpaid. Answered by the three determinations, the audit and the activation conditions of §5; R8 is behind the flag.
2. **Staging**: without the staging source, R8 makes every staging test account Free and the tier evidence of M1–M8 unreproducible there.
3. **A lookup on page view** (M-7) makes a page depend on the provider's availability. Bounded by the timeout, the rate limit and "failure changes nothing".
4. **Grace is access without evidence.** G1 is the one exception to R8 that has been chosen; its fixed expiry and narrow eligibility are tested, and every use is logged. D5-b would be a second and is held. The fallback after the window is the reverse risk — access reduced without evidence of non-payment — and is why that state is labelled unverified and retried on every view.
5. **Cancel for interrupted states** may be refused by the provider in some of them; each is built only after its check, and the page must not promise what the provider refuses.
6. **Additive migrations** (M-12, M-13) must be applied by hand before the code that reads them; nothing applies migrations on deploy. **A reclaim pass that nothing schedules** recovers events only at start-up and when another event arrives: the schedule is a deployment requirement of M-13.
7. **The two clocks**: coverage is in billing intervals, the `monthly` roster in calendar months. Nothing here merges them; copy must not imply it.
8. Work on Rb-3 changes eighteen expired-cohort test modules; R13 keeps their preservation assertions and re-pins them rather than deleting them.
