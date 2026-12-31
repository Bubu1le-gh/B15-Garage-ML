# Data dictionary

Times are ISO 8601 on the simulated clock. Money is in EUR.

## Tracking columns, on each of the nine objects

| Column | Meaning |
| --- | --- |
| `recorded_at` | When the row was written |
| `record_type` | observed, sourced_claim, assumption, simulation or approved_fact |
| `origin` | Program, person or source that produced it |
| `version` | Current version of the row |
| `decision_owner` | Who answers for it |

## The nine objects

| Table | One row is | Main columns |
| --- | --- | --- |
| `system_asset` | A piece of software or equipment | `kind`, `firmware_version`, `calibration_due`, `certificate_due`, `remote_control_allowed` (always 0 for workshop machines) |
| `service` | Something people use | `asset_id`, `depends_on` |
| `endpoint` | The address we check | `service_id`, `path` |
| `health_check` | One check at one time | `status`, `latency_ms`, `error_rate`, `cost_eur` (model only), `alert_id` (filled by the detector) |
| `log_excerpt` | One log line, cannot be edited | `service_id`, `level`, `message` |
| `incident` | One problem, from one or more alerts | The nine contract fields below, `fault_class`, `status`, `handled_by` (A to D) |
| `runbook` | One version of a procedure | `runbook_id`, `runbook_version`, `approved` |
| `permission` | What a role may do | `role`, `action`, `allowed` (yes, with_approval, no) |
| `change_record` | One change, cannot be edited | `actor`, `action`, `approval_token`, `state_before`, `state_after`, `undo_with` |

## The nine contract fields, in `incident`

| Field | Values |
| --- | --- |
| `incident_id` | Free text, unique |
| `affected_service` | A `service_id` |
| `asset_id` | An `asset_id` |
| `alert_id` | First alert; the others are in `incident_alert` |
| `severity` | low, medium, high, critical |
| `runbook_version` | `RUNBOOK_ID@VERSION` |
| `proposed_action` | rollback_connector, queue_bookings, escalate, none |
| `approval_token` | Given by the gateway, works once. The `approval` table keeps only its hash |
| `restore_test_result` | not_run, passed, failed |

## Support tables

`ticket` (staff messages), `incident_alert` (alerts of one incident), `booking_queue` (bookings
waiting for the ERP), `booking_attempt` (every booking asked for, with a customer reference: it gives the list of refused customers to call back), `sandbox_state` (current state).
`approval` (one yes from a person, for one action, once), `audit_log` (every tool call, sealed line by line), `model_call`
(tokens, seconds and cost of each call to the language model).
The ERP itself is a second file, `erp.db`, with one table: `booking`.

## The answers, outside the database

| File | Columns |
| --- | --- |
| `truth.csv` | `fault_id`, `fault_class`, `service`, `asset_id`, `severity`, `expected_action`, `start`, `end`, `period` |
| `truth_items.csv` | `item_type`, `item_id`, `fault_id`: which checks, logs and tickets belong to which fault |

## Files a person edits

| File | Loaded into | Columns |
| --- | --- | --- |
| `assets.csv` | `system_asset` | As in the table, plus `owner`, stored as `decision_owner` |
| `permissions.csv` | `permission` | One row per action, one column per role: yes, with_approval or no |
| `runbooks/RB-0x.md` | `runbook` | Header: `id`, `version`, `title`, `action`, `approved`, `approved_by` |
