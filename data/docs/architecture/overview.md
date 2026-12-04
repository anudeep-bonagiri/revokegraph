---
id: doc-arch-overview
title: "Orbital Pizza architecture overview"
kind: architecture
about: []
---

## Order lifecycle

A customer builds a cart on storefront-web, which reads menu-catalog and authenticates with auth-svc. checkout-api turns the cart into an order, asks promo-engine for discounts, reserves stock with inventory-svc, and charges the card through payments-gateway. The order is written to postgres-orders and an order-placed event goes onto kafka-events.

## Kitchen and delivery

oven-scheduler consumes order-placed and assigns an oven slot. When the pizza is ready it emits order-ready, which driver-dispatch consumes to pick a driver, using maps-proxy for routing and eta-predictor for delivery estimates. notifications-svc listens to every lifecycle event and messages the customer.

## Known weak spots

Synchronous chains through postgres-orders make checkout fragile under load. Kafka consumers that do slow work inside the poll loop are prone to rebalance storms. Several flows (charge-then-confirm, order lifecycle) are hand-rolled sagas that would benefit from durable workflow execution.
