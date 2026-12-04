---
id: doc-rb-kafka-lag
title: "Runbook: Kafka consumer lag"
kind: runbook
about: [rb-kafka-lag]
---

## When to use

Consumer lag on order-placed or order-ready grows for more than 5 minutes. Usually visible as orders stuck in "preparing" (oven-scheduler), unassigned drivers (driver-dispatch) or missing status pushes (notifications-svc).

## Steps

1. Check for rebalance loops in the consumer group logs; repeated "member joined" means heartbeats are timing out.
2. Roll back any recent kafka-events broker or client config change.
3. Scale the lagging consumer group, but never beyond the partition count.
4. If oven-scheduler is behind, also run "Oven schedule backlog" so the kitchen drains in promise order.
