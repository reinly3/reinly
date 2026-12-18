"""Live events (5.2.12, docs/architecture/09-live-events.md).

State changes write an event to ``outbox_events`` in the same transaction (transactional
outbox). The relay publishes committed events to Redis Streams (``tenant:{id}:feed`` and
``agent:{id}:control``), at least once and in order per stream. The SSE endpoints that read
those streams come with the dashboard (Phase 13) and the SDK control channel (Phase 11).

Events never carry action parameters, commands, SQL, file contents or agent reasoning:
only IDs, types, resource strings and outcomes (09 §5, privacy rule).
"""
