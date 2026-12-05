-- Design section 7. Run once, as the database owner, against an empty
-- prior_auth database. No requests are seeded. The last query prints
-- patient D, who is covered and on nobody's list.
--
--   docker exec -i prior-auth-postgres-1 psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 < db/seed/sample.sql

BEGIN;

INSERT INTO app.permissions (user_type, permissions) VALUES
  ('member', ARRAY['view_own_requests']),
  ('officer', ARRAY['submit_request', 'edit_request', 'withdraw_request', 'resubmit_request', 'view_practice_requests', 'view_clinical_note']),
  ('reviewer', ARRAY['view_queue', 'pick_up_request', 'decide_request', 'view_assigned', 'view_clinical_note', 'view_denial_reason']),
  ('admin', ARRAY['edit_request', 'withdraw_request', 'resubmit_request', 'reassign_request', 'view_all', 'view_clinical_note', 'view_denial_reason', 'view_audit', 'manage_permissions']);

INSERT INTO app.users (id, name, email, user_type, practice_name, timezone) VALUES
  ('4d5e6f70-8888-4999-8aaa-111122223333', 'Operations Admin', 'admin@example.com', 'admin', NULL, NULL),
  ('6b9f1c2a-1111-4222-8333-444455556666', 'Alex Rivera', 'member@example.com', 'member', NULL, NULL),
  ('7c0e2d3b-2222-4333-8444-555566667777', 'Blake Chen', 'blake@example.com', 'member', NULL, NULL),
  ('8d1f3e4c-3333-4444-8555-666677778888', 'Casey Nguyen', 'casey@example.com', 'member', NULL, NULL),
  ('9e2a4f5d-4444-4555-8666-777788889999', 'Dana Ortiz', 'dana@example.com', 'member', NULL, NULL),
  ('1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', 'officer', 'Maine Orthopedics', 'America/New_York'),
  ('8d7c6b5a-4444-4555-8666-777788889999', 'Hawaii Clinic', 'office-hawaii@example.com', 'officer', 'Hawaii Clinic', 'Pacific/Honolulu'),
  ('2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', 'reviewer', NULL, NULL),
  ('3c4d5e6f-7777-4888-8999-000011112222', 'Physician Reviewer', 'reviewer-physician@example.com', 'reviewer', NULL, NULL);

INSERT INTO app.patient_health_coverage (
  coverage_id, patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end, is_primary
) VALUES
  ('a11ce001-1111-4222-8333-444455556601', '6b9f1c2a-1111-4222-8333-444455556666', 'Oxbridge PPO', 'OXB-1001', '2020-01-01', '2028-12-31', true),
  ('a11ce002-2222-4333-8444-555566667702', '7c0e2d3b-2222-4333-8444-555566667777', 'Oxbridge PPO', 'OXB-1002', '2020-01-01', '2028-12-31', true),
  ('a11ce003-3333-4444-8555-666677778803', '8d1f3e4c-3333-4444-8555-666677778888', 'Oxbridge PPO', 'OXB-1003', '2020-01-01', '2024-12-31', true),
  ('a11ce004-4444-4555-8666-777788889904', '9e2a4f5d-4444-4555-8666-777788889999', 'Oxbridge PPO', 'OXB-1004', '2020-01-01', '2028-12-31', true);

INSERT INTO app.patients (doctor_id, patient_ids) VALUES
  ('1a2b3c4d-5555-4666-8777-888899990000', ARRAY['6b9f1c2a-1111-4222-8333-444455556666', '7c0e2d3b-2222-4333-8444-555566667777']::uuid[]),
  ('8d7c6b5a-4444-4555-8666-777788889999', ARRAY['8d1f3e4c-3333-4444-8555-666677778888']::uuid[]),
  ('2b3c4d5e-6666-4777-8888-999900001111', ARRAY[]::uuid[]),
  ('3c4d5e6f-7777-4888-8999-000011112222', ARRAY['7c0e2d3b-2222-4333-8444-555566667777']::uuid[]);

COMMIT;

SELECT id AS patient_d
FROM app.users
WHERE email = 'dana@example.com';
