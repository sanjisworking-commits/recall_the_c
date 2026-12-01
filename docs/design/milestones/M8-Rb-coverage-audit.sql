-- M8-Rb coverage audit. READ ONLY. Counts only: no ids, no emails, no names.
-- Purpose: how much evidence of payment the database holds for its subscriptions.
-- It MEASURES EVIDENCE GAPS. It cannot certify that anything is ready to activate.
-- Labels are provisional:
--   "candidate coverage record" = a captured payment record whose stored interval
--     contains now. NOT verified here: the tier that payment bought (not stored),
--     or that it was a billing-cycle payment and not a mandate authorisation.
--   "no payment record" = EVIDENCE UNAVAILABLE. It does NOT mean unpaid.
--   "created checkout" = a subscription row in status created. Whether a payment
--     exists for it at the provider is not known from this database.
-- Run by the owner; the whole file runs inside one read-only transaction.
--   psql "$DATABASE_URL" -X -f M8-Rb-coverage-audit.sql
BEGIN TRANSACTION READ ONLY;

\echo 'A0. When was this run, and since when do payment records exist'
SELECT now() AS run_at,
       (SELECT min(created_at) FROM subscription_charge) AS first_payment_record,
       (SELECT count(*) FROM subscription_charge)        AS payment_records;

\echo 'A1. Subscription rows by status, tier and whether current'
SELECT is_current, status, tier, count(*) AS subscriptions
FROM user_subscription
GROUP BY 1, 2, 3
ORDER BY 1 DESC, 2, 3;

\echo 'A2. Live current subscriptions: candidate coverage records for now (provisional)'
WITH live AS (
    SELECT id, status, tier, billing_period_end, created_at
    FROM user_subscription
    WHERE is_current
      AND status IN ('authenticated', 'active', 'pending', 'halted', 'paused')
), per_sub AS (
    SELECT user_subscription_id,
           count(*) AS records,
           count(*) FILTER (
               WHERE payment_status = 'captured'
                 AND access_effect = 'none'
                 AND billing_period_start <= now()
                 AND billing_period_end > now()
           ) AS candidates_now
    FROM subscription_charge
    WHERE user_subscription_id IS NOT NULL
    GROUP BY 1
)
SELECT live.status,
       live.tier,
       CASE
           WHEN coalesce(per_sub.candidates_now, 0) > 0 THEN '1 candidate coverage record for now'
           WHEN coalesce(per_sub.records, 0) > 0        THEN '2 has payment records, no candidate for now'
           ELSE '3 no payment record (evidence unavailable, NOT unpaid)'
       END AS record_says,
       (live.billing_period_end IS NOT NULL AND live.billing_period_end <= now()) AS stored_period_elapsed,
       (live.created_at < (SELECT min(created_at) FROM subscription_charge))       AS older_than_first_record,
       count(*) AS subscriptions
FROM live
LEFT JOIN per_sub ON per_sub.user_subscription_id = live.id
GROUP BY 1, 2, 3, 4, 5
ORDER BY 1, 2, 3, 4, 5;

\echo 'A3. Payment records by state'
SELECT payment_status,
       refund_status,
       dispute_status,
       access_effect,
       (billing_period_start IS NULL OR billing_period_end IS NULL) AS without_interval,
       (provider_invoice_id IS NULL)                                AS without_invoice,
       (user_subscription_id IS NULL)                               AS without_local_subscription,
       count(*) AS records
FROM subscription_charge
GROUP BY 1, 2, 3, 4, 5, 6, 7
ORDER BY 8 DESC;

\echo 'A4. Current subscriptions whose stored period matches no payment record exactly'
SELECT s.status, s.tier, count(*) AS subscriptions
FROM user_subscription s
WHERE s.is_current
  AND s.status IN ('active', 'pending', 'halted', 'paused')
  AND NOT EXISTS (
      SELECT 1 FROM subscription_charge c
      WHERE c.user_subscription_id = s.id
        AND c.billing_period_start = s.billing_period_start
        AND c.billing_period_end = s.billing_period_end
  )
GROUP BY 1, 2
ORDER BY 1, 2;

\echo 'A5. Created checkouts still current, by age'
SELECT CASE
           WHEN created_at > now() - interval '1 hour'  THEN '1 under 1 hour'
           WHEN created_at > now() - interval '1 day'   THEN '2 under 1 day'
           WHEN created_at > now() - interval '7 days'  THEN '3 under 7 days'
           ELSE '4 older than 7 days'
       END AS age,
       (provider_subscription_id IS NULL) AS without_provider_id,
       count(*) AS checkouts
FROM user_subscription
WHERE is_current AND status = 'created'
GROUP BY 1, 2
ORDER BY 1, 2;

\echo 'A6. Ended subscriptions with a candidate coverage record whose interval is still ahead'
SELECT s.status, s.tier, count(DISTINCT s.id) AS subscriptions
FROM user_subscription s
JOIN subscription_charge c ON c.user_subscription_id = s.id
WHERE s.status IN ('cancelled', 'completed', 'expired')
  AND c.payment_status = 'captured'
  AND c.access_effect = 'none'
  AND c.billing_period_end > now()
GROUP BY 1, 2
ORDER BY 1, 2;

\echo 'A7. Provider events by handling state; the ones left in processing'
SELECT processing_status,
       count(*)                                                      AS events,
       count(*) FILTER (WHERE received_at < now() - interval '10 minutes') AS older_than_10_minutes,
       min(received_at)                                              AS oldest,
       max(received_at)                                              AS newest
FROM subscription_webhook_event
GROUP BY 1
ORDER BY 1;

\echo 'A8. Events left in processing or failed, by event name'
SELECT processing_status, event_name, count(*) AS events
FROM subscription_webhook_event
WHERE processing_status IN ('processing', 'failed')
GROUP BY 1, 2
ORDER BY 1, 3 DESC;

ROLLBACK;
