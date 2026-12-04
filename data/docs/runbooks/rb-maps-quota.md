---
id: doc-rb-maps-quota
title: "Runbook: Maps API quota exhausted"
kind: runbook
about: [rb-maps-quota]
---

## When to use

maps-proxy returns 429s, or driver-dispatch assignment rate drops sharply while orders keep coming in.

## Steps

1. Verify the geocode cache flag is on in maps-proxy.
2. Switch driver-dispatch to straight-line batching mode.
3. Ask the vendor for an emergency quota increase (contact in the Wheels vault).
4. Throttle eta-predictor's route refreshes to every 5 minutes.
