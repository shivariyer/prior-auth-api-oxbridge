-- Proves the schema constraints and the service-role grants.
-- Disposable database: successful cases are committed. Expected failures roll back.

CREATE TEMP TABLE constraint_test_failures (
  label text PRIMARY KEY,
  detail text NOT NULL
);

GRANT ALL ON constraint_test_failures TO apollo_svc, milo_svc;

CREATE FUNCTION pg_temp.assert_ok(label text, stmts text[]) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  stmt text;
  state text;
  cname text;
  msg text;
BEGIN
  FOREACH stmt IN ARRAY stmts LOOP
    EXECUTE stmt;
  END LOOP;
  EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
EXCEPTION
  WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS state = RETURNED_SQLSTATE, cname = CONSTRAINT_NAME, msg = MESSAGE_TEXT;
    INSERT INTO constraint_test_failures VALUES (label, state || ' ' || coalesce(cname, '') || ' ' || msg);
    RAISE NOTICE 'FAIL %: % % %', label, state, cname, msg;
END;
$$;

CREATE FUNCTION pg_temp.assert_fails(
  label text,
  stmts text[],
  expected_state text,
  expected_constraint text
) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  stmt text;
  state text;
  cname text;
  msg text;
BEGIN
  BEGIN
    FOREACH stmt IN ARRAY stmts LOOP
      EXECUTE stmt;
    END LOOP;
    EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
    RAISE EXCEPTION 'expected a failure';
  EXCEPTION
    WHEN OTHERS THEN
      GET STACKED DIAGNOSTICS state = RETURNED_SQLSTATE, cname = CONSTRAINT_NAME, msg = MESSAGE_TEXT;
      IF msg = 'expected a failure' THEN
        INSERT INTO constraint_test_failures VALUES (label, 'committed a row that should have been rejected');
        RAISE NOTICE 'FAIL %: committed', label;
      ELSIF state IS DISTINCT FROM expected_state
         OR (expected_constraint IS NOT NULL AND cname IS DISTINCT FROM expected_constraint) THEN
        INSERT INTO constraint_test_failures VALUES (
          label,
          format('expected %s/%s but got %s/%s (%s)', expected_state, expected_constraint, state, cname, msg)
        );
        RAISE NOTICE 'FAIL %: expected %/% got %/% (%)', label, expected_state, expected_constraint, state, cname, msg;
      END IF;
  END;
END;
$$;

GRANT EXECUTE ON FUNCTION pg_temp.assert_ok(text, text[]) TO apollo_svc, milo_svc;
GRANT EXECUTE ON FUNCTION pg_temp.assert_fails(text, text[], text, text) TO apollo_svc, milo_svc;

INSERT INTO app.permissions (user_type, permissions) VALUES
  ('member', ARRAY['view_own_requests']),
  ('officer', ARRAY['submit_request', 'edit_request', 'withdraw_request', 'resubmit_request', 'view_practice_requests', 'view_clinical_note']),
  ('reviewer', ARRAY['view_queue', 'pick_up_request', 'decide_request', 'view_assigned', 'view_clinical_note', 'view_denial_reason']),
  ('admin', ARRAY['edit_request', 'withdraw_request', 'resubmit_request', 'reassign_request', 'view_all', 'view_clinical_note', 'view_denial_reason', 'view_audit', 'manage_permissions']);

INSERT INTO app.users (id, name, email, user_type, practice_name, timezone) VALUES
  ('4d5e6f70-8888-4999-8aaa-111122223333', 'Operations Admin', 'admin@example.com', 'admin', NULL, NULL),
  ('6b9f1c2a-1111-4222-8333-444455556666', 'Alex Rivera', 'member@example.com', 'member', NULL, NULL),
  ('7c0e2d3b-2222-4333-8444-555566667777', 'Blake Chen', 'blake@example.com', 'member', NULL, NULL),
  ('1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', 'officer', 'Maine Orthopedics', 'America/New_York'),
  ('8d7c6b5a-4444-4555-8666-777788889999', 'Hawaii Clinic', 'office-hawaii@example.com', 'officer', 'Hawaii Clinic', 'Pacific/Honolulu'),
  ('2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', 'reviewer', NULL, NULL),
  ('3c4d5e6f-7777-4888-8999-000011112222', 'Physician Reviewer', 'reviewer-physician@example.com', 'reviewer', NULL, NULL);

INSERT INTO app.patient_health_coverage (
  coverage_id, patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end, is_primary
) VALUES
  ('a11ce001-1111-4222-8333-444455556601', '6b9f1c2a-1111-4222-8333-444455556666', 'Oxbridge PPO', 'OXB-1001', '2020-01-01', '2028-12-31', true),
  ('a11ce002-2222-4333-8444-555566667702', '7c0e2d3b-2222-4333-8444-555566667777', 'Oxbridge PPO', 'OXB-1002', '2020-01-01', '2028-12-31', true);

INSERT INTO app.patients (doctor_id, patient_ids) VALUES
  ('1a2b3c4d-5555-4666-8777-888899990000', ARRAY['6b9f1c2a-1111-4222-8333-444455556666', '7c0e2d3b-2222-4333-8444-555566667777']::uuid[]),
  ('8d7c6b5a-4444-4555-8666-777788889999', ARRAY[]::uuid[]),
  ('2b3c4d5e-6666-4777-8888-999900001111', ARRAY[]::uuid[]),
  ('3c4d5e6f-7777-4888-8999-000011112222', ARRAY['7c0e2d3b-2222-4333-8444-555566667777']::uuid[]);

SELECT pg_temp.assert_ok('pending request and its submitted snapshot commit together', ARRAY[
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, requester_notes, approval_status, version, idempotency_key
    ) VALUES (
      '9c0d1e2f-3333-4444-8555-666677778888',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null},
        {"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601',
      'Low back pain, conservative care completed.', 'pending', 1,
      '8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d'
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      '9c0d1e2f-3333-4444-8555-666677778888', 1, 'submitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
      '{"id":"9c0d1e2f-3333-4444-8555-666677778888","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":"Low back pain, conservative care completed.","approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null},{"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_ok('two requests without an idempotency key are both stored', ARRAY[
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2', 1, 'submitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$,
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":30,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-02', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3', 1, 'submitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-02","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":30,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_fails(
  'the same idempotency key cannot file a second request for one officer',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version, idempotency_key
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-03', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1, '8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d'
    )$$],
  '23505',
  'requests_idempotency_key_unique'
);

SELECT pg_temp.assert_ok('another officer may reuse an idempotency key', ARRAY[
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version, idempotency_key
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa5',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '8d7c6b5a-4444-4555-8666-777788889999',
      'Hawaii Clinic',
      '[{"line_number":1,"code":"A0428","code_system":"hcpcs","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1, '8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d'
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa5', 1, 'submitted', 'user',
      '8d7c6b5a-4444-4555-8666-777788889999', 'Hawaii Clinic', 'office-hawaii@example.com', '2026-11-25T18:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa5","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"8d7c6b5a-4444-4555-8666-777788889999","practice_name":"Hawaii Clinic","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"A0428","code_system":"hcpcs","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_fails(
  'approved, denied, or partial requires the reviewer and the timestamp',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"approved","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'approved', 1
    )$$],
  '23514',
  'requests_reviewer_required'
);

SELECT pg_temp.assert_fails(
  'every line has to agree with the request status',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, last_reviewed_by, last_reviewed_at, version
    ) VALUES (
      'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'approved',
      '2b3c4d5e-6666-4777-8888-999900001111', '2026-11-25T18:20:00Z', 1
    )$$],
  '23514',
  'requests_procedure_lines_match_status'
);

SELECT pg_temp.assert_fails(
  'a denied line requires a reason',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, last_reviewed_by, last_reviewed_at, version
    ) VALUES (
      'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb3',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"denied","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'denied',
      '2b3c4d5e-6666-4777-8888-999900001111', '2026-11-25T18:20:00Z', 1
    )$$],
  '23514',
  'requests_procedure_lines_well_formed'
);

SELECT pg_temp.assert_fails(
  'units above 30 are not stored',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb4',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":31,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
    )$$],
  '23514',
  'requests_procedure_lines_well_formed'
);

SELECT pg_temp.assert_fails(
  'a request cannot commit without its snapshot row',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb5',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
    )$$],
  '23514',
  'requests_workflow_required'
);

SELECT pg_temp.assert_fails(
  'the requester is an officer',
  ARRAY[
    $$INSERT INTO app.requests (
        id, patient_id, requester_id, practice_name, procedures, diagnosis,
        date_of_service, coverage_id, approval_status, version
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb6',
        '6b9f1c2a-1111-4222-8333-444455556666',
        '2b3c4d5e-6666-4777-8888-999900001111',
        'Maine Orthopedics',
        '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
        'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
      )$$,
    $$INSERT INTO app.request_workflows (
        request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb6', 1, 'submitted', 'user',
        '2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', '2026-11-25T18:00:00Z',
        '{"id":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb6","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"2b3c4d5e-6666-4777-8888-999900001111","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
      )$$
  ],
  '23514',
  'requests_requester_is_officer'
);

SELECT pg_temp.assert_fails(
  'a pending request requires active coverage for the date of service',
  ARRAY[
    $$INSERT INTO app.requests (
        id, patient_id, requester_id, practice_name, procedures, diagnosis,
        date_of_service, coverage_id, approval_status, version
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb10',
        '6b9f1c2a-1111-4222-8333-444455556666',
        '1a2b3c4d-5555-4666-8777-888899990000',
        'Maine Orthopedics',
        '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
        'M54.5', '2030-01-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
      )$$,
    $$INSERT INTO app.request_workflows (
        request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb10', 1, 'submitted', 'user',
        '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
        '{"id":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb10","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2030-01-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
      )$$
  ],
  '23514',
  'requests_active_coverage'
);

SELECT pg_temp.assert_ok('pickup updates requests and inserts a snapshot', ARRAY[
  $$UPDATE app.requests
      SET assigned_to = '2b3c4d5e-6666-4777-8888-999900001111',
          assigned_at = '2026-11-25T18:10:00Z',
          version = 2
    WHERE id = '9c0d1e2f-3333-4444-8555-666677778888'$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      '9c0d1e2f-3333-4444-8555-666677778888', 2, 'picked_up', 'user',
      '2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', '2026-11-25T18:10:00Z',
      '{"id":"9c0d1e2f-3333-4444-8555-666677778888","version":2,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":"Low back pain, conservative care completed.","approval_status":"pending","assigned_to":"2b3c4d5e-6666-4777-8888-999900001111","assigned_at":"2026-11-25T18:10:00Z","last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null},{"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_fails(
  'snapshot request_record must match requests row',
  ARRAY[
    $$UPDATE app.requests SET version = 3, diagnosis = 'M54.2' WHERE id = '9c0d1e2f-3333-4444-8555-666677778888'$$,
    $$INSERT INTO app.request_workflows (
        request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
      ) VALUES (
        '9c0d1e2f-3333-4444-8555-666677778888', 3, 'edited', 'user',
        '4d5e6f70-8888-4999-8aaa-111122223333', 'Operations Admin', 'admin@example.com', '2026-11-25T18:15:00Z',
        '{"id":"9c0d1e2f-3333-4444-8555-666677778888","version":3,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":"Low back pain, conservative care completed.","approval_status":"pending","assigned_to":"2b3c4d5e-6666-4777-8888-999900001111","assigned_at":"2026-11-25T18:10:00Z","last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null},{"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
      )$$
  ],
  '23514',
  'workflow_snapshot_matches_request'
);

SELECT pg_temp.assert_fails(
  'request version must increment by 1',
  ARRAY[$$UPDATE app.requests SET version = 4 WHERE id = '9c0d1e2f-3333-4444-8555-666677778888'$$],
  '23514',
  'requests_version_monotonic'
);

SELECT pg_temp.assert_ok('a partial decision records the reviewer on the row and the decided snapshot', ARRAY[
  $$UPDATE app.requests
      SET approval_status = 'partial',
          procedures = '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"approved","denial_reason":null},{"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"denied","denial_reason":"Imaging is not indicated for this diagnosis."}]'::jsonb,
          last_reviewed_by = '2b3c4d5e-6666-4777-8888-999900001111',
          last_reviewed_at = '2026-11-25T18:20:00Z',
          version = 3
    WHERE id = '9c0d1e2f-3333-4444-8555-666677778888'$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      '9c0d1e2f-3333-4444-8555-666677778888', 3, 'decided', 'user',
      '2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', '2026-11-25T18:20:00Z',
      '{"id":"9c0d1e2f-3333-4444-8555-666677778888","version":3,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":"Low back pain, conservative care completed.","approval_status":"partial","assigned_to":"2b3c4d5e-6666-4777-8888-999900001111","assigned_at":"2026-11-25T18:10:00Z","last_reviewed_by":"2b3c4d5e-6666-4777-8888-999900001111","last_reviewed_at":"2026-11-25T18:20:00Z","procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"approved","denial_reason":null},{"line_number":2,"code":"72148","code_system":"cpt","units":1,"decision":"denied","denial_reason":"Imaging is not indicated for this diagnosis."}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_fails(
  'a decided request cannot be modified',
  ARRAY[$$UPDATE app.requests SET diagnosis = 'M54.2', version = 4 WHERE id = '9c0d1e2f-3333-4444-8555-666677778888'$$],
  '23514',
  'requests_terminal_immutable'
);

SELECT pg_temp.assert_fails(
  'the decided snapshot names the same reviewer as the request',
  ARRAY[
    $$INSERT INTO app.requests (
        id, patient_id, requester_id, practice_name, procedures, diagnosis,
        date_of_service, coverage_id, approval_status, last_reviewed_by, last_reviewed_at, version
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb7',
        '6b9f1c2a-1111-4222-8333-444455556666',
        '1a2b3c4d-5555-4666-8777-888899990000',
        'Maine Orthopedics',
        '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"approved","denial_reason":null}]'::jsonb,
        'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'approved',
        '2b3c4d5e-6666-4777-8888-999900001111', '2026-11-25T18:20:00Z', 2
      )$$,
    $$INSERT INTO app.request_workflows (
        request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb7', 1, 'submitted', 'user',
        '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
        '{"id":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb7","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
      ),
      (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb7', 2, 'decided', 'user',
        '3c4d5e6f-7777-4888-8999-000011112222', 'Physician Reviewer', 'reviewer-physician@example.com', '2026-11-25T18:20:00Z',
        '{"id":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb7","version":2,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"approved","assigned_to":null,"assigned_at":null,"last_reviewed_by":"2b3c4d5e-6666-4777-8888-999900001111","last_reviewed_at":"2026-11-25T18:20:00Z","procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"approved","denial_reason":null}]}'::jsonb
      )$$
  ],
  '23514',
  'requests_decided_step_matches_reviewer'
);

SELECT pg_temp.assert_ok('expiry keeps the lines pending and inserts a system snapshot', ARRAY[
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa7',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-11-01', 'a11ce001-1111-4222-8333-444455556601', 'expired', 2
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa7', 1, 'submitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-10-01T18:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa7","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-11-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    ),
    (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa7', 2, 'expired', 'system',
      NULL, NULL, NULL, '2026-11-02T04:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa7","version":2,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-11-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"expired","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_fails(
  'an expired request needs the system snapshot',
  ARRAY[
    $$INSERT INTO app.requests (
        id, patient_id, requester_id, practice_name, procedures, diagnosis,
        date_of_service, coverage_id, approval_status, version
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb8',
        '6b9f1c2a-1111-4222-8333-444455556666',
        '1a2b3c4d-5555-4666-8777-888899990000',
        'Maine Orthopedics',
        '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
        'M54.5', '2026-11-01', 'a11ce001-1111-4222-8333-444455556601', 'expired', 1
      )$$,
    $$INSERT INTO app.request_workflows (
        request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
      ) VALUES (
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb8', 1, 'submitted', 'user',
        '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-10-01T18:00:00Z',
        '{"id":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb8","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-11-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"expired","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
      )$$
  ],
  '23514',
  'requests_expired_step'
);

SELECT pg_temp.assert_fails(
  'workflow snapshots cannot be updated',
  ARRAY[$$UPDATE app.request_workflows SET editor_notes = 'tampered' WHERE request_id = '9c0d1e2f-3333-4444-8555-666677778888'$$],
  '23514',
  'request_workflows_no_update'
);

SELECT pg_temp.assert_fails(
  'authorization requests cannot be deleted',
  ARRAY[$$DELETE FROM app.requests WHERE id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3'$$],
  '23514',
  'requests_no_delete'
);

SELECT pg_temp.assert_fails(
  'workflow rows cannot be deleted',
  ARRAY[$$DELETE FROM app.request_workflows WHERE request_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3'$$],
  '23514',
  'request_workflows_no_delete'
);

SELECT pg_temp.assert_ok('a pending request can be withdrawn and resubmitted', ARRAY[
  $$UPDATE app.requests
      SET approval_status = 'withdrawn',
          version = 2
    WHERE id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2'$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, editor_notes, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2', 2, 'withdrawn', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-26T10:00:00Z', 'Patient rescheduled.',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2","version":2,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"withdrawn","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$,
  $$UPDATE app.requests
      SET approval_status = 'pending',
          date_of_service = '2026-12-15',
          version = 3
    WHERE id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2'$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2', 3, 'resubmitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-27T10:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2","version":3,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-15","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

SELECT pg_temp.assert_fails(
  'an account email is stored trimmed and lowercased',
  ARRAY[$$INSERT INTO app.users (name, email, user_type) VALUES ('Ada Lovelace', ' Ada@Example.com ', 'member')$$],
  '23514',
  'users_email_canonical'
);

SELECT pg_temp.assert_fails(
  'email identifies one account',
  ARRAY[$$INSERT INTO app.users (name, email, user_type) VALUES ('Duplicate', 'admin@example.com', 'admin')$$],
  '23505',
  'users_email_unique'
);

SELECT pg_temp.assert_fails(
  'only an officer has a practice and a timezone',
  ARRAY[$$INSERT INTO app.users (name, email, user_type, practice_name) VALUES ('Mixed', 'mixed@example.com', 'member', 'Some Practice')$$],
  '23514',
  'users_type_fields'
);

SELECT pg_temp.assert_fails(
  'an officer timezone is an IANA name',
  ARRAY[$$INSERT INTO app.users (email, user_type, name, practice_name, timezone)
    VALUES ('bad-zone@example.com', 'officer', 'Bad Zone', 'Bad Zone', 'Not/AZone')$$],
  '23514',
  'users_timezone_iana'
);

SELECT pg_temp.assert_fails(
  'a session token and its expiry are stored together',
  ARRAY[$$UPDATE app.users SET token_hash = 'abc' WHERE email = 'admin@example.com'$$],
  '23514',
  'users_session_pair'
);

SELECT pg_temp.assert_fails(
  'members and admins have no patient list',
  ARRAY[$$INSERT INTO app.patients (doctor_id, patient_ids)
    VALUES ('4d5e6f70-8888-4999-8aaa-111122223333', ARRAY[]::uuid[])$$],
  '23514',
  'patients_user_type'
);

SELECT pg_temp.assert_fails(
  'every patient on a list is a member',
  ARRAY[$$UPDATE app.patients
      SET patient_ids = ARRAY['00000000-0000-4000-8000-000000000099']::uuid[]
    WHERE doctor_id = '2b3c4d5e-6666-4777-8888-999900001111'$$],
  '23514',
  'patients_are_members'
);

SELECT pg_temp.assert_ok('a member without coverage can be on a list', ARRAY[
  $$INSERT INTO app.users (id, name, email, user_type)
    VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa46', 'Listed Member', 'listed@example.com', 'member')$$,
  $$UPDATE app.patients
      SET patient_ids = ARRAY['aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa46']::uuid[]
    WHERE doctor_id = '2b3c4d5e-6666-4777-8888-999900001111'$$
]);

SELECT pg_temp.assert_fails(
  'coverage end is required',
  ARRAY[
    $$INSERT INTO app.users (id, name, email, user_type)
      VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa41', 'End Required', 'end-required@example.com', 'member')$$,
    $$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa41', 'Oxbridge PPO', 'OXB-1041', '2020-01-01', NULL
    )$$
  ],
  '23502',
  NULL
);

SELECT pg_temp.assert_fails(
  'coverage cannot end before it starts',
  ARRAY[
    $$INSERT INTO app.users (id, name, email, user_type)
      VALUES ('9e2a4f5d-4444-4555-8666-777788889999', 'Dana Ortiz', 'dana@example.com', 'member')$$,
    $$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end
    ) VALUES (
      '9e2a4f5d-4444-4555-8666-777788889999', 'Oxbridge PPO', 'OXB-1999', '2026-02-01', '2026-01-01'
    )$$
  ],
  '23514',
  'coverage_dates'
);

SELECT pg_temp.assert_fails(
  'coverage belongs to a member',
  ARRAY[$$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end
    ) VALUES (
      '1a2b3c4d-5555-4666-8777-888899990000', 'Oxbridge PPO', 'OXB-9001', '2020-01-01', '2028-12-31'
    )$$],
  '23514',
  'coverage_member'
);

SELECT pg_temp.assert_fails(
  'coverage cannot be deleted while referenced by a pending request',
  ARRAY[$$DELETE FROM app.patient_health_coverage WHERE coverage_id = 'a11ce001-1111-4222-8333-444455556601'$$],
  '23514',
  'coverage_in_use'
);

SELECT pg_temp.assert_fails(
  'coverage dates cannot be narrowed to uncover a pending request',
  ARRAY[$$UPDATE app.patient_health_coverage SET coverage_end = '2026-11-01' WHERE coverage_id = 'a11ce001-1111-4222-8333-444455556601'$$],
  '23514',
  'coverage_in_use'
);

SELECT pg_temp.assert_ok('coverage can be removed when referenced only by withdrawn or decided requests', ARRAY[
  $$INSERT INTO app.users (id, name, email, user_type)
    VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa43', 'Request Member', 'request-member@example.com', 'member')$$,
  $$INSERT INTO app.patient_health_coverage (
      coverage_id, patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end
    ) VALUES (
      'a11ce043-1111-4222-8333-444455556643', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa43', 'Oxbridge PPO', 'OXB-1043', '2020-01-01', '2028-12-31'
    )$$,
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44',
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa43',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-01', 'a11ce043-1111-4222-8333-444455556643', 'withdrawn', 2
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44', 1, 'submitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44","version":1,"patient_id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa43","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce043-1111-4222-8333-444455556643","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    ),
    (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44', 2, 'withdrawn', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T19:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44","version":2,"patient_id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa43","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-01","coverage_id":"a11ce043-1111-4222-8333-444455556643","coverage_note":null,"requester_notes":null,"approval_status":"withdrawn","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$,
  $$DELETE FROM app.patient_health_coverage WHERE coverage_id = 'a11ce043-1111-4222-8333-444455556643'$$
]);

SELECT pg_temp.assert_ok('an account referenced only by a withdrawn request can be deleted', ARRAY[
  $$DELETE FROM app.users WHERE id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa43'$$
]);

SELECT pg_temp.assert_fails(
  'an account named by a pending or decided request stays',
  ARRAY[$$DELETE FROM app.users WHERE id = '6b9f1c2a-1111-4222-8333-444455556666'$$],
  '23514',
  'users_on_patient_list'
);

SELECT pg_temp.assert_fails(
  'an account on a patient list stays',
  ARRAY[$$DELETE FROM app.users WHERE id = '7c0e2d3b-2222-4333-8444-555566667777'$$],
  '23514',
  'users_on_patient_list'
);

SELECT pg_temp.assert_fails(
  'an account in an active request stays even when not on a patient list',
  ARRAY[$$DELETE FROM app.users WHERE id = '1a2b3c4d-5555-4666-8777-888899990000'$$],
  '23514',
  'users_in_active_request'
);

SELECT pg_temp.assert_fails(
  'a member with coverage stays a member',
  ARRAY[$$UPDATE app.users
      SET user_type = 'officer', practice_name = 'Alex Practice', timezone = 'America/New_York'
    WHERE id = '6b9f1c2a-1111-4222-8333-444455556666'$$],
  '23514',
  'coverage_member'
);

SELECT pg_temp.assert_fails(
  'diagnosis is an ICD-10 shape',
  ARRAY[$$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb9',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'low back pain', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
    )$$],
  '23514',
  'requests_diagnosis_format'
);

SELECT pg_temp.assert_ok('a later role is a permissions row, not a schema change', ARRAY[
  $$INSERT INTO app.permissions (user_type, permissions)
    VALUES ('auditor', ARRAY['view_all', 'view_clinical_note', 'view_denial_reason', 'view_audit'])$$,
  $$INSERT INTO app.users (email, user_type, name) VALUES ('auditor@example.com', 'auditor', 'Auditor')$$
]);

SELECT pg_temp.assert_fails(
  'unknown permission codes are rejected',
  ARRAY[$$UPDATE app.permissions SET permissions = ARRAY['submit_request', 'invented'] WHERE user_type = 'officer'$$],
  '23514',
  'permissions_codes'
);

SET ROLE milo_svc;

SELECT pg_temp.assert_fails(
  'milo cannot read session secrets',
  ARRAY[$$SELECT token_hash FROM app.users$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_ok('milo can read an account name', ARRAY[
  $$SELECT name FROM app.users WHERE email = 'office-maine@example.com'$$
]);

SELECT pg_temp.assert_fails(
  'milo cannot create accounts',
  ARRAY[$$INSERT INTO app.users (email) VALUES ('milo-made@example.com')$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_fails(
  'milo cannot delete an account',
  ARRAY[$$DELETE FROM app.users WHERE email = 'office-maine@example.com'$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_fails(
  'milo cannot delete coverage',
  ARRAY[$$DELETE FROM app.patient_health_coverage WHERE patient_id = '6b9f1c2a-1111-4222-8333-444455556666'$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_fails(
  'milo cannot delete a request',
  ARRAY[$$DELETE FROM app.requests WHERE id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2'$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_fails(
  'milo cannot update a workflow snapshot',
  ARRAY[$$UPDATE app.request_workflows SET editor_notes = 'x' WHERE request_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2'$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_ok('milo can store a request and snapshot', ARRAY[
  $$INSERT INTO app.requests (
      id, patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status, version
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa8',
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics',
      '[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]'::jsonb,
      'M54.5', '2026-12-04', 'a11ce001-1111-4222-8333-444455556601', 'pending', 1
    )$$,
  $$INSERT INTO app.request_workflows (
      request_id, version, action, actor_kind, changed_by, changed_by_name, changed_by_email, changed_at, request_record
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa8', 1, 'submitted', 'user',
      '1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', '2026-11-25T18:00:00Z',
      '{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa8","version":1,"patient_id":"6b9f1c2a-1111-4222-8333-444455556666","requester_id":"1a2b3c4d-5555-4666-8777-888899990000","practice_name":"Maine Orthopedics","diagnosis":"M54.5","date_of_service":"2026-12-04","coverage_id":"a11ce001-1111-4222-8333-444455556601","coverage_note":null,"requester_notes":null,"approval_status":"pending","assigned_to":null,"assigned_at":null,"last_reviewed_by":null,"last_reviewed_at":null,"procedures":[{"line_number":1,"code":"99213","code_system":"cpt","units":1,"decision":"pending","denial_reason":null}]}'::jsonb
    )$$
]);

RESET ROLE;
SET ROLE apollo_svc;

SELECT pg_temp.assert_fails(
  'apollo cannot store authorization requests',
  ARRAY[$$INSERT INTO app.requests (
      patient_id, requester_id, practice_name, procedures, diagnosis,
      date_of_service, coverage_id, approval_status
    ) VALUES (
      '6b9f1c2a-1111-4222-8333-444455556666',
      '1a2b3c4d-5555-4666-8777-888899990000',
      'Maine Orthopedics', '[]'::jsonb, 'M54.5', '2026-12-01', 'a11ce001-1111-4222-8333-444455556601', 'pending'
    )$$],
  '42501',
  NULL
);

SELECT pg_temp.assert_fails(
  'a name cannot be blank',
  ARRAY[$$INSERT INTO app.users (name, email, user_type) VALUES ('  ', 'blank-name@example.com', 'member')$$],
  '23514',
  'users_name_present'
);

SELECT pg_temp.assert_fails(
  'a user type cannot be blank',
  ARRAY[$$INSERT INTO app.users (name, email, user_type) VALUES ('No Type', 'no-type@example.com', '   ')$$],
  '23514',
  'users_user_type_present'
);

SELECT pg_temp.assert_ok('apollo can create an account', ARRAY[
  $$INSERT INTO app.users (name, email, user_type) VALUES ('Ada Lovelace', 'ada@example.com', 'member')$$
]);

SELECT pg_temp.assert_ok('apollo can delete an account that has left', ARRAY[
  $$DELETE FROM app.users WHERE email = 'ada@example.com'$$
]);

SELECT pg_temp.assert_ok('apollo can remove a treating list when a role changes', ARRAY[
  $$DELETE FROM app.patients WHERE doctor_id = '8d7c6b5a-4444-4555-8666-777788889999'$$
]);

SELECT pg_temp.assert_ok('apollo can record coverage', ARRAY[
  $$INSERT INTO app.users (id, name, email, user_type)
    VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa42', 'Covered Member', 'covered@example.com', 'member')$$,
  $$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa42', 'Oxbridge PPO', 'OXB-1042', '2020-01-01', '2028-12-31'
    )$$
]);

SELECT pg_temp.assert_ok('apollo can remove coverage and the account', ARRAY[
  $$DELETE FROM app.patient_health_coverage WHERE patient_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa42'$$,
  $$DELETE FROM app.users WHERE id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa42'$$
]);

SELECT pg_temp.assert_fails(
  'blank coverage rules are refused',
  ARRAY[
    $$INSERT INTO app.users (id, name, email, user_type)
      VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44', 'Rules Member', 'rules@example.com', 'member')$$,
    $$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end, coverage_rules
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa44', 'Oxbridge PPO', 'OXB-1044', '2020-01-01', '2028-12-31', '   '
    )$$
  ],
  '23514',
  'coverage_rules_present'
);

SELECT pg_temp.assert_ok('the only plan becomes primary', ARRAY[
  $$INSERT INTO app.users (id, name, email, user_type)
    VALUES ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa45', 'Primary Member', 'primary@example.com', 'member')$$,
  $$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end, is_primary
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa45', 'Oxbridge PPO', 'OXB-1045', '2020-01-01', '2028-12-31', false
    )$$
]);

SELECT pg_temp.assert_ok('the only plan is primary after the write', ARRAY[
  $q$DO $$
    BEGIN
      IF NOT EXISTS (
        SELECT 1 FROM app.patient_health_coverage
        WHERE health_plan_id = 'OXB-1045' AND is_primary
      ) THEN
        RAISE EXCEPTION 'the only plan was not primary';
      END IF;
    END
    $$;$q$
]);

SELECT pg_temp.assert_ok('a member can have two plans and one primary', ARRAY[
  $$INSERT INTO app.patient_health_coverage (
      patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end, is_primary
    ) VALUES (
      'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa45', 'Oxbridge HMO', 'OXB-1046', '2020-01-01', '2028-12-31', false
    )$$
]);

SELECT pg_temp.assert_fails(
  'two primary plans are refused',
  ARRAY[$$UPDATE app.patient_health_coverage SET is_primary = true WHERE health_plan_id = 'OXB-1046'$$],
  '23505',
  'patient_health_coverage_one_primary'
);

SELECT pg_temp.assert_fails(
  'deleting the primary leaves the member without one',
  ARRAY[$$DELETE FROM app.patient_health_coverage WHERE health_plan_id = 'OXB-1045'$$],
  '23514',
  'coverage_one_primary'
);

SELECT pg_temp.assert_ok('a non-primary plan can be removed', ARRAY[
  $$DELETE FROM app.patient_health_coverage WHERE health_plan_id = 'OXB-1046'$$
]);

RESET ROLE;

DO $$
DECLARE
  n int;
  msg text;
BEGIN
  SELECT count(*) INTO n FROM constraint_test_failures;
  IF n <> 0 THEN
    SELECT string_agg(label || ': ' || detail, E'\n' ORDER BY label)
      INTO msg
    FROM constraint_test_failures;
    RAISE EXCEPTION E'% constraint test(s) failed\n%', n, msg;
  END IF;
  RAISE NOTICE 'all constraint tests passed';
END $$;
