---
id: doc-rb-payments-degraded
title: "Runbook: Payments processor degraded"
kind: runbook
about: [rb-payments-degraded]
---

## When to use

payments-gateway p99 latency above 3s, processor 5xx rate above 2%, or checkout-api reports payment timeouts.

## Steps

1. Disable automatic payment retries in checkout-api (flag: checkout.payments.retry).
2. Confirm idempotency keys are stable for in-flight orders.
3. Switch payments-gateway to the secondary processor if the primary's status page shows an outage.
4. After recovery, run ledger reconciliation against postgres-orders to find duplicates or orphans.
