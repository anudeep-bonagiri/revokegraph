---
id: doc-rb-oven-backlog
title: "Runbook: Oven schedule backlog"
kind: runbook
about: [rb-oven-backlog]
---

## When to use

oven-scheduler's queue of unscheduled orders exceeds 2x the store's oven capacity, or promised ready times are being missed by more than 10 minutes.

## Steps

1. Switch oven-scheduler to promise-order mode (oldest promise first).
2. Pause inventory-svc sync jobs that compete for the make-line display API.
3. Ask stores to enable manual make-line mode if the backlog does not shrink within 10 minutes.
4. Notify Wheels so driver-dispatch expects a burst of ready orders.
