-- Behavioural checks for schema.sql (run after applying it to a scratch database).
-- Each block raises an exception if the design does not behave as documented.
-- Run: psql -v ON_ERROR_STOP=1 -f schema.sql -f schema_checks.sql

\set ON_ERROR_STOP 1
SET client_min_messages = warning;

-- ---------------------------------------------------------------- fixtures
INSERT INTO reinly.tenants (id, name) VALUES ('ten_01JFAKETENANT0000000000000', 'Test tenant');
INSERT INTO reinly.users (id, tenant_id, email, display_name, role)
  VALUES ('usr_01JFAKEADMN000000000000000', 'ten_01JFAKETENANT0000000000000', 'admin@example.com', 'Admin', 'superadmin');
INSERT INTO reinly.agents (id, tenant_id, name, owner_user_id, root_id)
  VALUES ('agt_01JFAKEAGENT00000000000000', 'ten_01JFAKETENANT0000000000000', 'coder', 'usr_01JFAKEADMN000000000000000', 'agt_01JFAKEAGENT00000000000000');
INSERT INTO reinly.policy_set_versions (id, tenant_id, version, document_version_ids)
  VALUES ('psv_01JFAKEPSV0000000000000000', 'ten_01JFAKETENANT0000000000000', 1, '{}');
INSERT INTO reinly.risk_config_versions (id, tenant_id, version, content)
  VALUES ('rcv_01JFAKERCV0000000000000000', 'ten_01JFAKETENANT0000000000000', 1, '{}');
INSERT INTO reinly.actions (id, tenant_id, agent_id, type, resource, enforcement_mode, action_hash, canonical_action)
  VALUES ('act_01JFAKEACT0000000000000000', 'ten_01JFAKETENANT0000000000000', 'agt_01JFAKEAGENT00000000000000',
          'file_read', 'file:workspace:src/app.py', 'gateway',
          'sha256:559e57782fb1b' || repeat('0', 51), '{}');

-- ---------------------------------------------------------------- 1. child agent depth / root rules
DO $$ BEGIN
  INSERT INTO reinly.agents (id, tenant_id, name, owner_user_id, root_id, depth)
    VALUES ('agt_01JFAKEBAD0000000000000000', 'ten_01JFAKETENANT0000000000000', 'bad', 'usr_01JFAKEADMN000000000000000', 'agt_01JFAKEAGENT00000000000000', 0);
  RAISE EXCEPTION 'CHECK FAILED: root agent with root_id <> id was accepted';
EXCEPTION WHEN check_violation THEN NULL; END $$;

-- ---------------------------------------------------------------- 2. legal and illegal status transitions
UPDATE reinly.actions SET status = 'evaluating' WHERE id = 'act_01JFAKEACT0000000000000000';
DO $$ BEGIN
  UPDATE reinly.actions SET status = 'executing' WHERE id = 'act_01JFAKEACT0000000000000000';
  RAISE EXCEPTION 'CHECK FAILED: evaluating -> executing was accepted';
EXCEPTION WHEN check_violation THEN NULL; END $$;
DO $$ BEGIN
  UPDATE reinly.actions SET action_hash = 'sha256:' || repeat('f', 64) WHERE id = 'act_01JFAKEACT0000000000000000';
  RAISE EXCEPTION 'CHECK FAILED: action_hash change was accepted';
EXCEPTION WHEN check_violation THEN NULL; END $$;
DO $$ BEGIN
  UPDATE reinly.actions SET status = 'blocked' WHERE id = 'act_01JFAKEACT0000000000000000';  -- terminal without completed_at
  RAISE EXCEPTION 'CHECK FAILED: terminal status without completed_at was accepted';
EXCEPTION WHEN check_violation THEN NULL; END $$;
UPDATE reinly.actions SET status = 'approved' WHERE id = 'act_01JFAKEACT0000000000000000';
UPDATE reinly.actions SET status = 'executing' WHERE id = 'act_01JFAKEACT0000000000000000';
UPDATE reinly.actions SET status = 'succeeded', completed_at = now() WHERE id = 'act_01JFAKEACT0000000000000000';

-- ---------------------------------------------------------------- 3. decision consistency
DO $$ BEGIN
  INSERT INTO reinly.decisions (id, tenant_id, action_id, outcome, category, risk_score, risk_explanation, matched_rules,
                                policy_set_version_id, risk_config_version_id, evaluation_ms)
    VALUES ('dec_01JFAKEDEC0000000000000000', 'ten_01JFAKETENANT0000000000000', 'act_01JFAKEACT0000000000000000',
            'deny', 'LOW', 5, '{}', '[]', 'psv_01JFAKEPSV0000000000000000', 'rcv_01JFAKERCV0000000000000000', 1.0);
  RAISE EXCEPTION 'CHECK FAILED: deny with category LOW accepted';
EXCEPTION WHEN check_violation THEN NULL; END $$;
INSERT INTO reinly.decisions (id, tenant_id, action_id, outcome, category, risk_score, risk_explanation, matched_rules,
                              policy_set_version_id, risk_config_version_id, evaluation_ms)
  VALUES ('dec_01JFAKEDEC0000000000000000', 'ten_01JFAKETENANT0000000000000', 'act_01JFAKEACT0000000000000000',
          'allow', 'LOW', 5, '{}', '[]', 'psv_01JFAKEPSV0000000000000000', 'rcv_01JFAKERCV0000000000000000', 1.0);

-- ---------------------------------------------------------------- 4. audit log is append-only
INSERT INTO reinly.audit_chain_heads (tenant_id) VALUES ('ten_01JFAKETENANT0000000000000');
INSERT INTO reinly.audit_log (tenant_id, occurred_at, event_type, actor_type, actor_id, subject_type, subject_id, data)
  VALUES ('ten_01JFAKETENANT0000000000000', '2027-01-15T10:00:00Z', 'action.proposed', 'agent',
          'agt_01JFAKEAGENT00000000000000', 'action', 'act_01JFAKEACT0000000000000000', '{"type":"file_read"}');

DO $$ BEGIN
  UPDATE reinly.audit_log SET data = '{"type":"tampered"}';
  RAISE EXCEPTION 'CHECK FAILED: audit data modification accepted';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;

-- sealing (one-time) is allowed
UPDATE reinly.audit_log SET chain_index = 1, prev_hash = '\x00', hash = '\x01', sealed_at = now();

DO $$ BEGIN
  UPDATE reinly.audit_log SET hash = '\x02', prev_hash = '\x00', chain_index = 1, sealed_at = now();
  RAISE EXCEPTION 'CHECK FAILED: re-sealing a sealed row accepted';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
DO $$ BEGIN
  DELETE FROM reinly.audit_log;
  RAISE EXCEPTION 'CHECK FAILED: audit delete accepted';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
DO $$ BEGIN
  TRUNCATE reinly.audit_log;
  RAISE EXCEPTION 'CHECK FAILED: audit truncate accepted';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;

-- ---------------------------------------------------------------- 5. role privileges
SET ROLE reinly_app;
DO $$ BEGIN
  PERFORM 1 FROM gateway.credentials;
  RAISE EXCEPTION 'CHECK FAILED: reinly_app can read gateway.credentials';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
DO $$ BEGIN
  UPDATE reinly.audit_log SET sealed_at = now() WHERE false;
  RAISE EXCEPTION 'CHECK FAILED: reinly_app has UPDATE on audit_log';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
INSERT INTO reinly.audit_log (tenant_id, event_type, actor_type, actor_id, subject_type, subject_id)
  VALUES ('ten_01JFAKETENANT0000000000000', 'agent.registered', 'user', 'usr_01JFAKEADMN000000000000000', 'agent', 'agt_01JFAKEAGENT00000000000000');
RESET ROLE;

SET ROLE reinly_sealer;
DO $$ BEGIN
  UPDATE reinly.audit_log SET data = '{}' WHERE false;
  RAISE EXCEPTION 'CHECK FAILED: reinly_sealer can update audit data column';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
RESET ROLE;

SET ROLE reinly_gateway;
DO $$ BEGIN
  UPDATE reinly.actions SET status = 'failed' WHERE false;
  RAISE EXCEPTION 'CHECK FAILED: gateway can update actions directly';
EXCEPTION WHEN insufficient_privilege THEN NULL; END $$;
INSERT INTO gateway.consumed_tokens (jti, action_id) VALUES ('jti-test-1', 'act_01JFAKEACT0000000000000000');
DO $$ BEGIN
  INSERT INTO gateway.consumed_tokens (jti, action_id) VALUES ('jti-test-1', 'act_01JFAKEACT0000000000000000');
  RAISE EXCEPTION 'CHECK FAILED: token consumed twice';
EXCEPTION WHEN unique_violation THEN NULL; END $$;
RESET ROLE;

SELECT 'schema checks passed' AS result;
