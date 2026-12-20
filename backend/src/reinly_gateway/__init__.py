"""Reinly execution gateway (Phase 10, ADR-0004, ADR-0005).

A separate process with its own network, database role and secrets. It is the only part of
Reinly that holds credentials and touches protected resources. It executes an action only
with a valid, unused execution token from the control plane, after checking everything
again on its own.
"""
