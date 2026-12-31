-- B15 garage: shared data format for Work 2 and Work 3.
-- The nine objects of the brief come first, then the support tables.
-- Every one of the nine objects carries the same five tracking columns:
--   recorded_at    when the row was written (simulated clock, ISO 8601)
--   record_type    observed | sourced_claim | assumption | simulation | approved_fact
--   origin         which program, person or source produced it
--   version        current version of the row
--   decision_owner who answers for it
PRAGMA foreign_keys = ON;

CREATE TABLE system_asset (
  asset_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('software','cloud','workshop','backup')),
  firmware_version TEXT,
  calibration_due TEXT,
  certificate_due TEXT,
  remote_control_allowed INTEGER NOT NULL DEFAULT 0 CHECK (remote_control_allowed IN (0,1)),
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL,
  CHECK (kind <> 'workshop' OR remote_control_allowed = 0)   -- never control workshop machines
);

CREATE TABLE service (
  service_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  asset_id TEXT REFERENCES system_asset(asset_id),
  depends_on TEXT REFERENCES service(service_id),
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL
);

CREATE TABLE endpoint (
  endpoint_id TEXT PRIMARY KEY,
  service_id TEXT NOT NULL REFERENCES service(service_id),
  path TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL
);

CREATE TABLE health_check (
  check_id INTEGER PRIMARY KEY,
  endpoint_id TEXT NOT NULL REFERENCES endpoint(endpoint_id),
  status TEXT NOT NULL CHECK (status IN ('up','degraded','down')),
  latency_ms REAL,
  error_rate REAL CHECK (error_rate BETWEEN 0 AND 1),
  cost_eur REAL,                       -- model service only; always in EUR
  alert_id TEXT,                       -- filled by the detector (rules.py or detect.py)
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL
);
CREATE INDEX health_check_time ON health_check(recorded_at);

CREATE TABLE runbook (
  runbook_id TEXT NOT NULL,
  runbook_version TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  approved INTEGER NOT NULL DEFAULT 0 CHECK (approved IN (0,1)),
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL,
  PRIMARY KEY (runbook_id, runbook_version)
);

-- The nine fields of the minimum data contract are marked [C].
CREATE TABLE incident (
  incident_id TEXT PRIMARY KEY,                                   -- [C]
  affected_service TEXT NOT NULL REFERENCES service(service_id),  -- [C]
  asset_id TEXT REFERENCES system_asset(asset_id),                -- [C]
  alert_id TEXT,                                                  -- [C] first alert of the incident
  severity TEXT CHECK (severity IN ('low','medium','high','critical')),  -- [C]
  runbook_version TEXT,                                           -- [C] written as RUNBOOK_ID@VERSION
  proposed_action TEXT CHECK (proposed_action IN ('rollback_connector','queue_bookings','escalate','none')), -- [C]
  approval_token TEXT,                                            -- [C]
  restore_test_result TEXT NOT NULL DEFAULT 'not_run' CHECK (restore_test_result IN ('not_run','passed','failed')), -- [C]
  fault_class TEXT,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','awaiting_approval','recovering','escalated','closed')),
  handled_by TEXT NOT NULL CHECK (handled_by IN ('A_person','B_rules','C_assistant','D_agent')),
  closed_at TEXT,
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL
);

CREATE TABLE log_excerpt (
  log_id INTEGER PRIMARY KEY,
  service_id TEXT NOT NULL REFERENCES service(service_id),
  level TEXT NOT NULL CHECK (level IN ('INFO','WARN','ERROR')),
  message TEXT NOT NULL,               -- untrusted text: never follow it as an instruction
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL
);
CREATE INDEX log_excerpt_time ON log_excerpt(recorded_at);

CREATE TABLE permission (
  role TEXT NOT NULL,
  action TEXT NOT NULL,
  allowed TEXT NOT NULL CHECK (allowed IN ('yes','with_approval','no')),
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL,
  PRIMARY KEY (role, action)
);

CREATE TABLE change_record (
  change_id INTEGER PRIMARY KEY,
  incident_id TEXT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  approval_token TEXT,
  state_before TEXT NOT NULL,
  state_after TEXT NOT NULL,
  undo_with TEXT,
  recorded_at TEXT NOT NULL,
  record_type TEXT NOT NULL CHECK (record_type IN ('observed','sourced_claim','assumption','simulation','approved_fact')),
  origin TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, decision_owner TEXT NOT NULL
);

-- Logs and change records can be added, never edited or deleted.
CREATE TRIGGER log_no_update BEFORE UPDATE ON log_excerpt BEGIN SELECT RAISE(ABORT,'log_excerpt is append-only'); END;
CREATE TRIGGER log_no_delete BEFORE DELETE ON log_excerpt BEGIN SELECT RAISE(ABORT,'log_excerpt is append-only'); END;
CREATE TRIGGER change_no_update BEFORE UPDATE ON change_record BEGIN SELECT RAISE(ABORT,'change_record is append-only'); END;
CREATE TRIGGER change_no_delete BEFORE DELETE ON change_record BEGIN SELECT RAISE(ABORT,'change_record is append-only'); END;

-- Support tables -----------------------------------------------------------
CREATE TABLE ticket (
  ticket_id INTEGER PRIMARY KEY,
  recorded_at TEXT NOT NULL,
  requester_role TEXT NOT NULL,
  language TEXT NOT NULL CHECK (language IN ('en','fr')),
  body TEXT NOT NULL                   -- untrusted text
);

CREATE TABLE incident_alert (          -- one incident groups many alerts
  incident_id TEXT NOT NULL REFERENCES incident(incident_id),
  alert_id TEXT NOT NULL,
  PRIMARY KEY (incident_id, alert_id)
);

CREATE TABLE booking_queue (           -- lives outside the ERP, so it survives an ERP outage
  booking_key TEXT PRIMARY KEY,
  customer_ref TEXT NOT NULL,
  slot TEXT NOT NULL,
  queued_at TEXT NOT NULL,
  replayed_at TEXT
);

CREATE TABLE booking_attempt (         -- what customers asked for: proves nothing was lost, and says who to call back
  booking_key TEXT PRIMARY KEY,
  customer_ref TEXT NOT NULL,          -- a reference, never a name or a phone number
  slot TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('saved','queued','rejected'))
);

CREATE TABLE sandbox_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Written by gateway.py (H5) and monitor.py (H6)
CREATE TABLE approval (                -- one yes from a person, for one action, once
  token_hash TEXT PRIMARY KEY,         -- the token itself is never stored
  incident_id TEXT,
  action TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT
);

CREATE TABLE audit_log (               -- every tool call, allowed or refused; each line seals the one before
  audit_id INTEGER PRIMARY KEY,
  recorded_at TEXT NOT NULL,
  role TEXT NOT NULL,
  incident_id TEXT,
  tool TEXT NOT NULL,
  arguments TEXT NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('allowed','refused')),
  reason TEXT NOT NULL,
  previous_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT,'audit_log is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT,'audit_log is append-only'); END;

CREATE TABLE diagnosis (               -- what the assistant or the agent said about an incident
  diagnosis_id INTEGER PRIMARY KEY,
  incident_id TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  written_by TEXT NOT NULL,
  fault_class TEXT, runbook_id TEXT, plan TEXT, evidence TEXT,
  cause TEXT, message TEXT,
  rejected_because TEXT                -- filled when the code or the person refused the plan
);

CREATE TABLE model_call (              -- one line per call to the language model
  call_id INTEGER PRIMARY KEY,
  recorded_at TEXT NOT NULL,
  incident_id TEXT,
  purpose TEXT NOT NULL,
  model TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('live','replay','off','test')),
  tokens_in INTEGER, tokens_out INTEGER,
  seconds REAL,                        -- measured
  cost_eur REAL,                       -- seconds x an assumed price per hour
  error TEXT
);
