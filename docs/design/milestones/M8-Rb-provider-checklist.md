# M8-Rb — Provider test-mode verification checklist

| Item | Value |
|---|---|
| Status | **Authorised by the owner on 2026-12-01 (V0). Not yet executed. Provider behaviour: NOT RUN.** On 2026-12-02 the owner chose the tunnel for step S4: "Install cloudflared" — installed with Homebrew, run as a temporary quick tunnel (no account, random address) only while the checks run, then stopped. The run still waits for the owner's test key, webhook secret and plans (S1, S2, S5) |
| Purpose | Every M8-Rb rule that depends on what Razorpay does is listed here with the observation that would confirm it. A rule is built only after its checks have a recorded result |
| Reads with | `M8-Rb-plan.md` (the rules R1–R14 and the batches), `M8-Rb-decision-table.md` |
| Revised | 2026-12-01, after the second forwarded review: A1 and A3 corrected; V0 states the recommended set-up; E5 extended |
| Documentation read | Razorpay's public documentation, read on 2026-12-01: subscription states; create, cancel, pause, resume and update subscription APIs; subscription webhooks; testing subscriptions. Summarised below as "the documentation says". **A statement in the documentation is not an observation**: each needs the test beside it |
| Needs from the owner | Authorisation to run these in the provider's **test mode** (V0 below). Nothing here touches live mode, production data or real money |

## V0. What must be authorised first

| # | Question for the owner | Why |
|---|---|---|
| V0-1 | May test-mode payments and test charges be made for these checks? | The standing instruction is "do not simulate payments or modify entitlements just to reach prototype states". Test-mode charges are simulated payments. They are needed here to observe the provider, not to reach a screen; that difference needs your explicit yes |
| V0-2 | Where do the test-mode webhooks land? | Polling the provider cannot verify how the application handles deliveries, so the checks need the provider to deliver to a running application. Staging is blocked (A5). **Recommended by the second review: a local application on a disposable database, reached through a temporary HTTPS endpoint that exists only for the test and is removed afterwards.** That endpoint is outward-facing for its lifetime; it receives test-mode events only and holds no real account |
| V0-3 | Who holds the test-mode key and webhook secret, and how are they supplied? | Through the environment of the local run, by you — never in chat, files, reports or logs |
| V0-4 | Is pause / resume enabled on the account? | The documentation says it must be switched on by the provider's support. If it is off, a paused subscription cannot occur and R6's paused rows are moot |

**Owner's answer, 2026-12-01.** Asked directly whether the checklist may be run in the provider's test mode — a local application on a disposable database, reached through a temporary HTTPS webhook endpoint removed afterwards, with the test key and webhook secret supplied through the environment and never in chat — the owner answered: "Authorise as described". That answers V0-1, V0-2 and V0-3. V0-4 (whether pause is enabled) is found out by check D1. Nothing here authorises live mode, staging, production, or any change to a real subscription.

### Set-up before the first check

| Step | Who | What |
|---|---|---|
| S1 | owner | In the provider's dashboard, switched to **Test mode**: a test API key; two test plans (monthly, Plus and Pro amounts) or permission for them to be created through the API with the test key |
| S2 | owner | Set in the environment of the local run, by name only: `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_PLAN_ID_PLUS`, `RAZORPAY_PLAN_ID_PRO`, `RAZORPAY_WEBHOOK_SECRET`. The values are never typed into chat or written to a file in the repository. A key that does not begin with the provider's test prefix (`rzp_test_`) is refused before anything runs. **How (prepared 2026-12-02):** the owner writes the five `NAME=value` lines to a file of their own outside every checkout, `~/.config/recallc/provider-test.env`, readable by them only (`chmod 600`). The launcher loads it into the server's environment and prints nothing from it; it refuses a file other users can read, a missing name (naming it), and a key that is not a test key. The checkout's own `.env` is never read for this run |
| S3 | Claude | A disposable local Postgres with the migrations applied; the application started against it under `monthly`, then `choices`; one fake signed-in test account. **Prepared 2026-12-02:** the launcher and its server live outside the repository (with the other local launchers), as preview entries `provider-checks-monthly` and `provider-checks-choices` on port 8940. Its wiring was checked in-process on a throwaway Postgres at migration `0029` with placeholder values and **no provider key**: Postgres pool and repositories, the event processor, sign-in, the billing page with its subscribe form, the Playground, and the webhook endpoint refusing an unsigned delivery (400). No provider request was made |
| S4 | owner and Claude | A temporary HTTPS address for the local application. **The owner chose "Install cloudflared" on 2026-12-02; it is installed (2026.10.0) and has not been run.** It is started as a quick tunnel only while the checks run and stopped afterwards; the address it prints is what the owner enters in S5 |
| S5 | owner | In the test dashboard, a webhook pointing at that address's `/api/billing/subscriptions/webhook/razorpay` path with the secret of S2, subscribed to the subscription, refund and dispute events |
| S6 | owner (or signed in by the owner in the browser pane) | The dashboard-only actions the provider's test guide requires: "Charge this now" as success or failure, issue invoice, refund a test payment, pause |
| S7 | Claude | Every API call, every fetch, the application's handling and the record of each check; afterwards the endpoint is closed, the database deleted, and the webhook of S5 is reported for the owner to remove |

## How each result is recorded

Date; "Test mode"; the request (method and path, never the key); the fields of interest in the response — `status`, `current_start`, `current_end`, `charge_at`, `ended_at`, `has_scheduled_changes`, `paid_count`, `remaining_count`; the webhook event names received, in order, with their times. Subscription, payment and customer ids truncated to their last four characters. No key, secret, signature, card number, email address or phone number. A check is **PASS**, **DIFFERS** (with what was seen) or **NOT RUN** (with why).

## A. Checkout that is never paid (rules R1, R2 — decision D1)

| # | What to find out | The documentation says | Test | Rule it gates |
|---|---|---|---|---|
| A1 | What expiry does an unpaid `created` subscription carry when the application creates it? | `expire_by`: "Unix timestamp that indicates till when the customer can make the authorisation payment." If it is omitted the documented default is **30 years**. The application does not send it (`CreateSubscriptionRequest`: plan, count, quantity, notify, notes) | Create a subscription as the application does and **read the expiry the provider stored on it**. Waiting a day cannot prove a 30-year default and is not the test | R1. If confirmed, an abandoned checkout has **no practical automatic expiry** today — not "until the provider expires it", as the decision table first said |
| A2 | Does sending `expire_by` make it expire, with which status and event? | The `expired` state "cannot be used again" | Create with `expire_by` a few minutes ahead; fetch after it passes; note the event | R2 (an expiry on new checkouts) |
| A3 | Can a `created` subscription be cancelled? | The cancel errors say a subscription must be "in the active or authenticated state to cancel", and that a cycle-end cancel fails when "no billing cycle is going on". Whether an immediate cancel of a `created` subscription is accepted is **not stated** | `POST …/cancel` with `cancel_at_cycle_end` false on a `created` subscription | R2 "Cancel this checkout". **If refused, the action is not built and nothing is archived locally**: the checkout stays as it is, R1 has already restored the account's access, and the row keeps refusing a second subscription |
| A4 | **Payment during cancellation.** With checkout open, cancel through the API, then complete payment in the open checkout | not stated | As described; record whether the payment is refused, captured, or captured and refunded, and the events | R2's race rule: paid coverage is never lost and no second subscription is created |
| A5 | **Cancellation after payment.** Complete payment, then send the cancel the user had already requested | "Once cancelled, a Subscription cannot be restarted" | As described; record the status, `ended_at`, and whether the payment stands | R2: the application must re-read the provider before cancelling and refuse if a payment exists |
| A6 | How long does a subscription stay `authenticated` with an immediate start, and can it be cancelled there? | With an immediate start it "stays in `created` until the first charge, then moves to `active`"; `authenticated` belongs to a future start or trial. Cancel is allowed in `authenticated` | Observe the states through one normal test payment | R1(c): whether `authenticated` can occur at all for the application's plans |

## B. Cancellation (rules R5, R6 — decision D3)

| # | What to find out | The documentation says | Test | Rule it gates |
|---|---|---|---|---|
| B1 | Cycle-end cancel of an `active` subscription: what the subscription reports until the cycle ends, and at the end | `cancel_at_cycle_end` true "cancels the subscription at the end of the current billing cycle"; "the status changes only at the end" | Cancel at cycle end; fetch; use "Charge this now" / wait to pass the cycle end; note the final status and event | R5: the application's existing Cancel — confirm nothing changes |
| B2 | **Immediate cancel of an `active` subscription with paid time left**: status, `current_end`, `ended_at` | `false` (the default) "cancels the subscription immediately" | Cancel immediately a few minutes into a paid cycle; fetch | R5: access continues to the verified paid-through date although the provider says `cancelled`. Confirms what must be read from the charge record, not from the subscription |
| B3 | Is cancel accepted in `pending`? Immediate and cycle-end | not stated | Fail one test charge ("Charge as Failure"); cancel each way | R6: Cancel for a pending account |
| B4 | Is cancel accepted in `halted`? | not stated | Fail four test charges; cancel | R6: Cancel for a halted account |
| B5 | Is cancel accepted in `paused`? | not stated | Pause (if enabled); cancel | R6 |
| B6 | A second cancel, or a cancel while another operation runs | "Request failed because another subscription operation is in progress."; "Subscription is not cancellable in cancelled status." | Cancel twice in quick succession | R5: the refusal is shown as "already cancelled", not as an error |

## C. Failed payments and recovery (rule R6 — decision D3)

| # | What to find out | The documentation says | Test | Rule it gates |
|---|---|---|---|---|
| C1 | **In `pending`, which period do `current_start` / `current_end` describe — the last paid cycle or the new unpaid one?** | not stated | Fail a test charge at renewal; fetch | R6, R8: whether a pending account "with its period open" has in fact paid for that period. This decides rows 11 and 12 of the 5-20 table |
| C2 | Retry schedule; when `pending` becomes `halted` | "after all retries are exhausted"; in test mode four consecutive failures; `subscription.pending` fires again on each failed retry | Count the failures and events to `halted` | R6 copy; notices (R11) |
| C3 | In `halted`: the dates reported; whether invoices keep being issued | invoices "continue to be generated", "no auto-charge is attempted"; missed charges are not re-attempted — "Only future payments are charged automatically." | Fetch a halted subscription across a cycle boundary | R6: what "paid-through" means for a halted account |
| C4 | **How does a customer recover a `pending` or `halted` subscription, and is there a link the application can show?** | the customer "changes card details and a charge succeeds", or a charge on an older invoice succeeds; in `pending` the customer is emailed a prompt to change the card. `short_url` is described only as the "URL that can be used to make the authorisation payment" | On a halted test subscription: open `short_url`; look for a hosted card-change page; attempt the charge; note the events (`subscription.activated`, `subscription.charged`) | R6 recovery. **If no hosted page exists, the application offers no recovery action** and says so |
| C5 | After recovery, which cycle is the subscription in and what was charged | not stated | Continue C4 | R8: coverage after recovery |

## D. Pause and resume (rule R6 — decision D3)

| # | What to find out | The documentation says | Test | Rule it gates |
|---|---|---|---|---|
| D1 | Is the feature enabled (V0-4)? Who can pause | only `active` can be paused, through the dashboard or the API; "pause is not allowed, feature is not enabled." | Attempt a pause in test mode | whether paused rows exist at all |
| D2 | **What dates does a paused subscription report?** | the example response shows `current_start`, `current_end` and `charge_at` as **null** | Pause; fetch | R6, R8. The application stores what the provider reports; if these are null, the stored period is erased on pause and "paid-through" can only come from the charge record |
| D3 | Resume: resulting state and cycle | resumes to `active`; "This subscription cannot be resumed at this time." when the mandate is no longer valid | Resume; fetch | R6: no self-service resume is planned; this confirms what support would see |

## E. Evidence of payment (rules R8, R9 — decisions D4, D5)

| # | What to find out | The documentation says | Test | Rule it gates |
|---|---|---|---|---|
| E1 | What `subscription.charged` carries: the payment, its amount, its invoice, and the cycle it pays for | the payload contains the subscription and the payment; the payment has an `invoice_id` | Record one charged event; fetch the payment and the invoice | R8: which fields make a charge "verified coverage" for which dates |
| E2 | **At renewal, in what order do the cycle dates advance and the charge succeed?** Can a subscription be `active` with a `current_end` in the past, and for how long | not stated | "Charge this now" as success and as failure; fetch immediately before and after | R9: whether "stored period elapsed, row `active`" is a normal short window at every renewal or always a missed event |
| E3 | Full refund of a subscription payment: events and what links it to the subscription | not read | Refund a test payment in full; note events | R8: revocation of that payment's coverage only |
| E4 | Partial refund; dispute opened, won, lost | not read | As available in test mode | 5-24 (outside M8-Rb; recorded if seen) |
| E5 | Event order, duplicates, late events, retries after a 503 or a slow answer | deliveries may repeat ("expected behaviour"), each carrying a unique event id header; "you may not always receive the webhooks in order"; failed deliveries are retried with backoff for 24 hours, after which the webhook is disabled; no answer within 5 seconds counts as a failure | Answer one delivery with 503 and one slowly; note the redeliveries and their ids; compare event times with fetch results | R14, R9: recovery, safe repetition and order-independence rely on this |

## F. Plan changes (rule R9(c) — decision D4)

| # | What to find out | The documentation says | Test | Rule it gates |
|---|---|---|---|---|
| F1 | Upgrade now, downgrade at cycle end: status, dates, `has_scheduled_changes`, what is charged | `schedule_change_at` `now` or `cycle_end`; updates are allowed only in `authenticated` or `active` | Update a freshly authenticated test subscription each way; **record whether an upgrade takes a payment at once, and if so its invoice and interval, or none until the next cycle** | unchanged behaviour; confirms the locked rule. **Decision D5-b (plan §7) is taken only after this observation** |
| F2 | **Subscriptions paid by UPI or e-mandate cannot be updated** | "subscriptions cannot be updated when payment mode is UPI"; the same for emandate | Check which payment methods checkout offers for the application's plans; attempt an update on a UPI-authorised test subscription if one can be made | A finding outside the four priorities: if checkout offers UPI, the application's "Change plan" fails for those subscribers. Recorded for decision |
| F3 | Test-mode limit | "You cannot test the update subscription feature if any test charges" were made beyond the authorisation payment; test card tokens are valid for 3 days | plan the order of checks accordingly | — |

## What these checks cannot show

Live-mode behaviour where it differs from test mode; real bank and card-network failures; real retry timing (test mode compresses it to one day per retry); UPI and e-mandate flows unless test mode offers them; disputes, unless the test dashboard can raise them. Each stays **NOT RUN** and is named as such in the record of whatever is built.
