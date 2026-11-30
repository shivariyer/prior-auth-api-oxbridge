-- Sample rows from the fixture in db/tests/constraints.sql, plus the pending
-- request that test commits first. Run once, as the database owner, against
-- an empty prior_auth database:
--
--   docker exec -i prior-auth-postgres-1 psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 < db/seed/sample.sql

BEGIN;

INSERT INTO app.permissions (user_type, permissions) VALUES
  ('member', ARRAY['view_own_requests']),
  ('officer', ARRAY['submit_request', 'view_practice_requests', 'view_clinical_note']),
  ('reviewer', ARRAY['view_queue', 'pick_up_request', 'decide_request', 'view_assigned', 'view_clinical_note', 'view_denial_reason']),
  ('admin', ARRAY['reassign_request', 'view_all', 'view_clinical_note', 'view_denial_reason', 'view_audit', 'manage_permissions']);

INSERT INTO app.patient_health_coverage (
  patient_id, patient_name, health_plan_name, health_plan_id, coverage_start, coverage_end
) VALUES
  ('6b9f1c2a-1111-4222-8333-444455556666', 'Alex Rivera', 'Oxbridge PPO', 'OXB-1001', '2020-01-01', NULL),
  ('7c0e2d3b-2222-4333-8444-555566667777', 'Blake Chen', 'Oxbridge PPO', 'OXB-1002', '2020-01-01', NULL);

INSERT INTO app.users (id, name, email, user_type, patient_id, practice_name, timezone) VALUES
  ('4d5e6f70-8888-4999-8aaa-111122223333', 'Operations Admin', 'admin@example.com', 'admin', NULL, NULL, NULL),
  ('1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', 'officer', NULL, 'Maine Orthopedics', 'America/New_York'),
  ('8d7c6b5a-4444-4555-8666-777788889999', 'Hawaii Clinic', 'office-hawaii@example.com', 'officer', NULL, 'Hawaii Clinic', 'Pacific/Honolulu'),
  ('2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', 'reviewer', NULL, NULL, NULL),
  ('3c4d5e6f-7777-4888-8999-000011112222', 'Physician Reviewer', 'reviewer-physician@example.com', 'reviewer', NULL, NULL, NULL),
  ('55555555-5555-4555-8555-555555555555', NULL, 'member@example.com', 'member', '6b9f1c2a-1111-4222-8333-444455556666', NULL, NULL);

INSERT INTO app.patients (doctor_id, doctor_name, patient_ids) VALUES
  ('1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', ARRAY['6b9f1c2a-1111-4222-8333-444455556666', '7c0e2d3b-2222-4333-8444-555566667777']::uuid[]),
  ('8d7c6b5a-4444-4555-8666-777788889999', 'Hawaii Clinic', ARRAY[]::uuid[]),
  ('2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', ARRAY[]::uuid[]),
  ('3c4d5e6f-7777-4888-8999-000011112222', 'Physician Reviewer', ARRAY['7c0e2d3b-2222-4333-8444-555566667777']::uuid[]);

INSERT INTO app.requests (
  id, patient_id, requester_id, practice_name, timezone, procedures, diagnosis,
  date_of_service, requester_notes, approval_status, idempotency_key
) VALUES (
  '9c0d1e2f-3333-4444-8555-666677778888',
  '6b9f1c2a-1111-4222-8333-444455556666',
  '1a2b3c4d-5555-4666-8777-888899990000',
  'Maine Orthopedics', 'America/New_York',
  '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null},
    {"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
  'M54.5', '2026-12-01', 'Low back pain, conservative care completed.', 'pending',
  '8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d'
);

INSERT INTO app.request_workflows (request_id, steps) VALUES (
  '9c0d1e2f-3333-4444-8555-666677778888',
  '[{"action":"submitted","actor_kind":"user","actor_user_id":"1a2b3c4d-5555-4666-8777-888899990000","at":"2026-11-25T18:00:00Z","assigned_to":null,"outcome":null}]'::jsonb
);

COMMIT;
