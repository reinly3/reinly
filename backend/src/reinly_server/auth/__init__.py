"""Authentication (Phase 4): agent API key exchange, agent tokens, dashboard users and sessions.

Who may call what:

* Agents exchange an API key for a short-lived agent token at ``POST /v1/auth/token`` and
  send that token on agent endpoints (``CurrentAgent``).
* Dashboard users log in at ``POST /v1/admin/auth/login`` and send the admin access token on
  admin endpoints (``CurrentAdmin`` / ``require_roles``).

Every check reads the current state from the database (key revoked? agent suspended?
session revoked? user disabled?) so revocation and suspension take effect on the next
request. Any error ends in a refusal.
"""
