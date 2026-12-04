---
id: doc-rb-pg-failover
title: "Runbook: Postgres primary failover"
kind: runbook
about: [rb-pg-failover]
---

## When to use

postgres-orders primary is unhealthy: connection saturation above 95%, replication lag on the primary's health check, or the primary is unreachable. Expect checkout-api, payments-gateway and auth-svc errors.

## Steps

1. Page Platform on-call and announce in #team-platform.
2. Confirm the replica is caught up (replication lag under 1s).
3. Promote the replica with the failover script; DNS for orders-primary flips within 30s.
4. Restart checkout-api pods to drop stale connections if errors persist.
5. Verify the payments ledger has no gaps for the failover window.
