---
id: doc-rb-redis-eviction
title: "Runbook: Redis eviction storm"
kind: runbook
about: [rb-redis-eviction]
---

## When to use

redis-sessions evicted_keys rate spikes, customers report surprise logouts, or promo-engine rate limits behave oddly.

## Steps

1. Check memory usage and the top key prefixes.
2. Scale redis-sessions up one node size.
3. Move anonymous sessions to the short-TTL logical database.
4. Confirm auth-svc session validation success rate returns above 99.5%.
