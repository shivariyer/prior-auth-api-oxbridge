-- Schema and constraints for the prior authorization database.
-- Run once, as the database owner, while connected to database prior_auth.
-- PostgreSQL 16. Seed data is a later step, gated by seed.enabled.
--
-- Roles are NOLOGIN. The chart creates login users that inherit them.
--   apollo_svc writes users, permissions, patients, and coverage.
--   milo_svc writes requests and request_workflows, and reads coverage,
--   patients, and the non-secret columns of users.
--
-- Filing rules that depend on "today" or on a panel that can change stay in
-- Milo: the date window, active coverage, and which patients an office may
-- submit. This file rejects stored states that cannot be true: a decided
-- request with no reviewer, a line that disagrees with the request status, a
-- denial with no reason, and an audit trail that was shortened or deleted.
--
-- A future role is a new permissions row. Only member, officer, and admin have
-- required profile fields. Other roles, including a later auditor, carry none
-- of those links.

-- Stop if this session is pointed at some other database. The objects below
-- belong only in prior_auth.
DO $$
BEGIN
  IF current_database() <> 'prior_auth' THEN
    RAISE EXCEPTION 'refusing to migrate database %', current_database();
  END IF;
END $$;

-- citext makes email uniqueness ignore case. A later check also forces the
-- stored text to be trimmed and lowercase, so the row has one canonical form.
CREATE EXTENSION IF NOT EXISTS citext;

CREATE SCHEMA app;

-- Unqualified names resolve to app, then public, which is where citext lives.
ALTER DATABASE prior_auth SET search_path TO app, public;

-- ---------------------------------------------------------------------------
-- Check helpers.
--
-- A CHECK constraint can only look at the row being written, and it cannot
-- contain a subquery. Anything richer is a function called from the CHECK.
-- The functions are plpgsql so PostgreSQL does not inline them: inlining a
-- SQL function that reads pg_timezone_names would put a subquery inside the
-- CHECK, which is illegal. search_path is pinned so a caller cannot shadow
-- pg_catalog or app and change what the check means.
--
-- Helpers return null or false on bad input. They do not raise. The CHECK or
-- trigger that called them raises, and that error carries the constraint name
-- Gaia reports. A cast error would hide that name.
-- ---------------------------------------------------------------------------

-- True only for a name in pg_timezone_names, such as America/New_York.
-- Abbreviations like EST are rejected. STABLE because the timezone list can
-- change when PostgreSQL is upgraded; the value is not a pure function of the
-- argument.
CREATE FUNCTION app.is_iana_timezone(tz text) RETURNS boolean
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog
AS $$
BEGIN
  RETURN EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = tz);
END;
$$;

-- Workflow steps keep ids in JSON, so they arrive as text. Null means the
-- string was missing or not a UUID.
CREATE FUNCTION app.uuid_or_null(value text) RETURNS uuid
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
BEGIN
  IF value IS NULL OR value !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
    RETURN NULL;
  END IF;
  RETURN value::uuid;
END;
$$;

-- Same idea for the timestamp stored on a step. Invalid text becomes null
-- instead of aborting the statement with a cast error.
CREATE FUNCTION app.timestamptz_or_null(value text) RETURNS timestamptz
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
BEGIN
  IF value IS NULL OR btrim(value) = '' THEN
    RETURN NULL;
  END IF;
  RETURN value::timestamptz;
EXCEPTION
  WHEN others THEN
    RETURN NULL;
END;
$$;

-- Coverage spans store dates as JSON strings. The shape check rejects
-- anything that is not YYYY-MM-DD, including an impossible calendar day.
CREATE FUNCTION app.date_or_null(value text) RETURNS date
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
BEGIN
  IF value IS NULL OR value !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN
    RETURN NULL;
  END IF;
  RETURN value::date;
EXCEPTION
  WHEN others THEN
    RETURN NULL;
END;
$$;

-- The permission vocabulary is closed. A new role is a new row that reuses
-- these codes; inventing a code would be a code change, because Milo and
-- Apollo have to understand it. Duplicates and null elements are rejected.
-- An empty array is allowed: a role may be granted nothing yet.
CREATE FUNCTION app.permissions_known(perms text[]) RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
  n int;
  distinct_n int;
BEGIN
  IF perms IS NULL OR array_position(perms, NULL) IS NOT NULL THEN
    RETURN false;
  END IF;
  SELECT count(*), count(DISTINCT p) INTO n, distinct_n FROM unnest(perms) AS p;
  IF n <> distinct_n THEN
    RETURN false;
  END IF;
  RETURN perms <@ ARRAY[
    'view_own_requests',
    'submit_request',
    'view_practice_requests',
    'view_queue',
    'pick_up_request',
    'decide_request',
    'view_assigned',
    'reassign_request',
    'view_all',
    'view_clinical_note',
    'view_denial_reason',
    'view_audit',
    'manage_permissions'
  ]::text[];
END;
$$;

-- A member with coverage has exactly one primary plan. A sole row is made
-- primary here, so an insert does not have to remember the flag. PostgreSQL
-- cannot defer a partial unique index, so this deferred trigger is the check
-- that lets one transaction clear the old primary and set the new one.
CREATE FUNCTION app.enforce_one_primary_coverage() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
DECLARE
  member_id uuid;
  plan_count integer;
  primary_count integer;
BEGIN
  member_id := COALESCE(NEW.patient_id, OLD.patient_id);
  SELECT count(*), count(*) FILTER (WHERE is_primary)
    INTO plan_count, primary_count
  FROM app.patient_health_coverage
  WHERE patient_id = member_id;
  IF plan_count = 1 AND primary_count = 0 THEN
    -- A delete cannot name the plan that should take over, so it does not
    -- promote the row that remains. An insert or update of the only plan does.
    IF TG_OP = 'DELETE' THEN
      RAISE EXCEPTION 'a member has one primary plan'
        USING ERRCODE = '23514', CONSTRAINT = 'coverage_one_primary';
    END IF;
    UPDATE app.patient_health_coverage
      SET is_primary = true
      WHERE patient_id = member_id;
    RETURN NULL;
  END IF;
  IF plan_count > 1 AND primary_count <> 1 THEN
    RAISE EXCEPTION 'a member has one primary plan'
      USING ERRCODE = '23514', CONSTRAINT = 'coverage_one_primary';
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.patient_id IS DISTINCT FROM NEW.patient_id THEN
    SELECT count(*), count(*) FILTER (WHERE is_primary)
      INTO plan_count, primary_count
    FROM app.patient_health_coverage
    WHERE patient_id = OLD.patient_id;
    IF plan_count = 1 AND primary_count = 0 THEN
      UPDATE app.patient_health_coverage
        SET is_primary = true
        WHERE patient_id = OLD.patient_id;
    ELSIF plan_count > 1 AND primary_count <> 1 THEN
      RAISE EXCEPTION 'a member has one primary plan'
        USING ERRCODE = '23514', CONSTRAINT = 'coverage_one_primary';
    END IF;
  END IF;
  RETURN NULL;
END;
$$;

-- Shape of the procedures array, independent of the request status.
-- Keeping this separate from the status check means a missing denial reason
-- and a line that disagrees with the status fail under different constraint
-- names. One to twenty lines. Line numbers are exactly 1..n with no gaps or
-- duplicates. CPT is five digits. HCPCS is one letter A-V and four digits.
-- Units are a whole number from 1 through 30; a longer digit string is
-- rejected before the cast. A denied line has a non-blank reason of at most
-- 2,000 characters. Any other decision has a JSON null reason.
CREATE FUNCTION app.procedure_lines_well_formed(procedures jsonb) RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
  n int;
  i int;
  elem jsonb;
  keys text[];
  line_no int;
  seen int[] := ARRAY[]::int[];
  sorted int[];
  expected int[];
  code text;
  code_system text;
  units_text text;
  decision text;
  reason text;
BEGIN
  IF jsonb_typeof(procedures) IS DISTINCT FROM 'array' THEN
    RETURN false;
  END IF;
  n := jsonb_array_length(procedures);
  IF n < 1 OR n > 20 THEN
    RETURN false;
  END IF;

  FOR i IN 0 .. n - 1 LOOP
    elem := procedures -> i;
    IF jsonb_typeof(elem) IS DISTINCT FROM 'object' THEN
      RETURN false;
    END IF;
    SELECT coalesce(array_agg(k ORDER BY k), '{}') INTO keys
    FROM jsonb_object_keys(elem) AS k;
    IF keys <> ARRAY['code', 'code_system', 'decision', 'denial_reason', 'line_number', 'units'] THEN
      RETURN false;
    END IF;

    IF jsonb_typeof(elem -> 'line_number') IS DISTINCT FROM 'number' THEN
      RETURN false;
    END IF;
    IF (elem ->> 'line_number') !~ '^[0-9]+$' OR char_length(elem ->> 'line_number') > 2 THEN
      RETURN false;
    END IF;
    line_no := (elem ->> 'line_number')::int;
    IF line_no < 1 OR line_no > n OR line_no = ANY (seen) THEN
      RETURN false;
    END IF;
    seen := seen || line_no;

    IF jsonb_typeof(elem -> 'code') IS DISTINCT FROM 'string'
       OR jsonb_typeof(elem -> 'code_system') IS DISTINCT FROM 'string' THEN
      RETURN false;
    END IF;
    code := elem ->> 'code';
    code_system := elem ->> 'code_system';
    IF code_system = 'cpt' THEN
      IF code !~ '^[0-9]{5}$' THEN
        RETURN false;
      END IF;
    ELSIF code_system = 'hcpcs' THEN
      IF code !~ '^[A-V][0-9]{4}$' THEN
        RETURN false;
      END IF;
    ELSE
      RETURN false;
    END IF;

    IF jsonb_typeof(elem -> 'units') IS DISTINCT FROM 'number' THEN
      RETURN false;
    END IF;
    units_text := elem ->> 'units';
    -- Two digits is enough for 1..30, and it avoids casting a huge number.
    IF units_text !~ '^[0-9]+$' OR char_length(units_text) > 2 THEN
      RETURN false;
    END IF;
    IF units_text::int < 1 OR units_text::int > 30 THEN
      RETURN false;
    END IF;

    IF jsonb_typeof(elem -> 'decision') IS DISTINCT FROM 'string' THEN
      RETURN false;
    END IF;
    decision := elem ->> 'decision';
    IF decision NOT IN ('pending', 'approved', 'denied') THEN
      RETURN false;
    END IF;

    IF decision = 'denied' THEN
      IF jsonb_typeof(elem -> 'denial_reason') IS DISTINCT FROM 'string' THEN
        RETURN false;
      END IF;
      reason := elem ->> 'denial_reason';
      IF reason IS NULL OR btrim(reason) = '' OR char_length(reason) > 2000 THEN
        RETURN false;
      END IF;
    ELSIF jsonb_typeof(elem -> 'denial_reason') IS DISTINCT FROM 'null' THEN
      RETURN false;
    END IF;
  END LOOP;

  -- The per-line checks already reject a number outside 1..n and a duplicate.
  -- Comparing the sets makes that rule visible in one place: the numbers are exactly 1..n.
  SELECT coalesce(array_agg(s ORDER BY s), '{}') INTO sorted FROM unnest(seen) AS s;
  SELECT coalesce(array_agg(g ORDER BY g), '{}') INTO expected FROM generate_series(1, n) AS g;
  RETURN sorted = expected;
END;
$$;

-- The request status is derived from the lines, so the stored status has to
-- agree with them. pending and expired: every line is still pending.
-- approved and denied: every line has that decision. partial: at least one
-- approved line and one denied line, and nothing still pending. This does not
-- re-check codes or reasons; the shape function does that.
CREATE FUNCTION app.procedure_lines_match_status(procedures jsonb, approval_status text) RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
  elem jsonb;
  decision text;
  n int := 0;
  approved_count int := 0;
  denied_count int := 0;
  pending_count int := 0;
BEGIN
  IF jsonb_typeof(procedures) IS DISTINCT FROM 'array' THEN
    RETURN false;
  END IF;
  FOR elem IN SELECT value FROM jsonb_array_elements(procedures) AS t(value) LOOP
    n := n + 1;
    decision := elem ->> 'decision';
    IF decision = 'approved' THEN
      approved_count := approved_count + 1;
    ELSIF decision = 'denied' THEN
      denied_count := denied_count + 1;
    ELSIF decision = 'pending' THEN
      pending_count := pending_count + 1;
    ELSE
      RETURN false;
    END IF;
  END LOOP;
  IF n < 1 THEN
    RETURN false;
  END IF;
  IF approval_status IN ('pending', 'expired') THEN
    RETURN pending_count = n;
  ELSIF approval_status = 'approved' THEN
    RETURN approved_count = n;
  ELSIF approval_status = 'denied' THEN
    RETURN denied_count = n;
  ELSIF approval_status = 'partial' THEN
    RETURN pending_count = 0 AND approved_count > 0 AND denied_count > 0;
  END IF;
  RETURN false;
END;
$$;

-- Shape of one request's audit trail. This cannot see other tables, so it
-- does not check that the submitter is the requester or that the decided
-- step names last_reviewed_by. The deferred trigger does that.
-- The first step is submitted, and submitted does not appear again. Times do
-- not go backwards. At most one decided step and one expired step: a decision
-- is final, and expiry happens once. expired is the only system step, and its
-- actor is null. pickup and reassign name the reviewer in assigned_to.
-- decided carries the outcome and does not also carry assigned_to; the
-- current assignee lives on the workflow row.
CREATE FUNCTION app.steps_valid(steps jsonb) RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
SET search_path = app, pg_catalog
AS $$
DECLARE
  n int;
  i int;
  elem jsonb;
  keys text[];
  action text;
  actor_kind text;
  at_time timestamptz;
  previous_at timestamptz;
  decided_count int := 0;
  expired_count int := 0;
BEGIN
  IF jsonb_typeof(steps) IS DISTINCT FROM 'array' THEN
    RETURN false;
  END IF;
  n := jsonb_array_length(steps);
  IF n < 1 THEN
    RETURN false;
  END IF;

  FOR i IN 0 .. n - 1 LOOP
    elem := steps -> i;
    IF jsonb_typeof(elem) IS DISTINCT FROM 'object' THEN
      RETURN false;
    END IF;
    SELECT coalesce(array_agg(k ORDER BY k), '{}') INTO keys
    FROM jsonb_object_keys(elem) AS k;
    IF keys <> ARRAY['action', 'actor_kind', 'actor_user_id', 'assigned_to', 'at', 'outcome'] THEN
      RETURN false;
    END IF;

    action := elem ->> 'action';
    actor_kind := elem ->> 'actor_kind';
    IF action NOT IN ('submitted', 'picked_up', 'reassigned', 'decided', 'expired')
       OR actor_kind NOT IN ('user', 'system') THEN
      RETURN false;
    END IF;
    -- History starts at submission. A second submitted step would mean the
    -- request was filed twice into the same trail.
    IF i = 0 THEN
      IF action <> 'submitted' THEN
        RETURN false;
      END IF;
    ELSIF action = 'submitted' THEN
      RETURN false;
    END IF;

    IF jsonb_typeof(elem -> 'at') IS DISTINCT FROM 'string' THEN
      RETURN false;
    END IF;
    at_time := app.timestamptz_or_null(elem ->> 'at');
    -- Equal timestamps are allowed: two steps can be written in one commit.
    IF at_time IS NULL OR (previous_at IS NOT NULL AND at_time < previous_at) THEN
      RETURN false;
    END IF;
    previous_at := at_time;

    IF action = 'expired' THEN
      expired_count := expired_count + 1;
      IF actor_kind <> 'system'
         OR jsonb_typeof(elem -> 'actor_user_id') IS DISTINCT FROM 'null'
         OR jsonb_typeof(elem -> 'assigned_to') IS DISTINCT FROM 'null'
         OR jsonb_typeof(elem -> 'outcome') IS DISTINCT FROM 'null' THEN
        RETURN false;
      END IF;
    ELSE
      IF actor_kind <> 'user' OR app.uuid_or_null(elem ->> 'actor_user_id') IS NULL THEN
        RETURN false;
      END IF;
      IF action IN ('picked_up', 'reassigned') THEN
        IF app.uuid_or_null(elem ->> 'assigned_to') IS NULL THEN
          RETURN false;
        END IF;
        IF jsonb_typeof(elem -> 'outcome') IS DISTINCT FROM 'null' THEN
          RETURN false;
        END IF;
      ELSIF action = 'decided' THEN
        decided_count := decided_count + 1;
        IF jsonb_typeof(elem -> 'assigned_to') IS DISTINCT FROM 'null' THEN
          RETURN false;
        END IF;
        IF (elem ->> 'outcome') NOT IN ('approved', 'denied', 'partial') THEN
          RETURN false;
        END IF;
      ELSE
        -- submitted
        IF jsonb_typeof(elem -> 'assigned_to') IS DISTINCT FROM 'null'
           OR jsonb_typeof(elem -> 'outcome') IS DISTINCT FROM 'null' THEN
          RETURN false;
        END IF;
      END IF;
    END IF;
  END LOOP;

  RETURN decided_count <= 1 AND expired_count <= 1;
END;
$$;

-- created_at is when the row was accepted, so an update cannot move it.
-- On requests, the same trigger stamps updated_at. clock_timestamp() is the
-- wall clock, not the transaction start, so two updates in one transaction
-- do not share a timestamp. ERRCODE 23514 makes this a check_violation, and
-- CONSTRAINT is the name Gaia returns to the caller.
CREATE FUNCTION app.reject_created_at_change() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
BEGIN
  IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'created_at is immutable'
      USING ERRCODE = '23514', CONSTRAINT = TG_TABLE_NAME || '_created_at_immutable';
  END IF;
  -- users has no updated_at. Only the request row records its last change.
  IF TG_TABLE_NAME = 'requests' THEN
    NEW.updated_at := clock_timestamp();
  END IF;
  RETURN NEW;
END;
$$;

-- Requests and their workflow rows are the audit record. DELETE is refused
-- even for the table owner. TRUNCATE does not fire DELETE triggers, so both
-- statements have their own trigger calling this function.
CREATE FUNCTION app.reject_audit_delete() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION '% rows cannot be deleted', TG_TABLE_NAME
    USING ERRCODE = '23514', CONSTRAINT = TG_TABLE_NAME || '_no_delete';
END;
$$;

-- steps may grow and may stay the same. It may not shrink, and no existing
-- element may change. jsonb comparison ignores key order, so rewriting the
-- same object with its keys in a different order is not a change. An update
-- that only sets assigned_to, and passes the old steps through, is allowed.
CREATE FUNCTION app.steps_append_only() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
DECLARE
  old_n int;
  i int;
BEGIN
  IF jsonb_typeof(OLD.steps) IS DISTINCT FROM 'array'
     OR jsonb_typeof(NEW.steps) IS DISTINCT FROM 'array'
     OR jsonb_array_length(NEW.steps) < jsonb_array_length(OLD.steps) THEN
    RAISE EXCEPTION 'request_workflows.steps cannot be shortened'
      USING ERRCODE = '23514', CONSTRAINT = 'request_workflows_steps_append_only';
  END IF;
  old_n := jsonb_array_length(OLD.steps);
  FOR i IN 0 .. old_n - 1 LOOP
    IF (NEW.steps -> i) IS DISTINCT FROM (OLD.steps -> i) THEN
      RAISE EXCEPTION 'request_workflows.steps prefix cannot change'
        USING ERRCODE = '23514', CONSTRAINT = 'request_workflows_steps_append_only';
    END IF;
  END LOOP;
  RETURN NEW;
END;
$$;

-- Facts that span requests and request_workflows. The trigger is deferred to
-- commit, so a transaction can insert the request and then the workflow row.
-- An immediate check would reject the request insert for having no workflow yet.
-- The same function runs after either table changes.
--
-- What it requires at commit:
--   both rows exist
--   the requester is an officer, and a reviewer id really is a reviewer
--   outcome is null while pending or expired, and otherwise equals the status
--   the first step was submitted by that requester
--   a decided status has one decided step naming last_reviewed_by and that status
--   an expired status has the system expired step, and no other status does
--   assigned_to and assigned_date match the latest pickup or reassign step
-- The reassign actor may be an admin. Only assigned_to has to be a reviewer.
CREATE FUNCTION app.enforce_request_consistency() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
DECLARE
  req_id uuid;
  req_status text;
  req_requester uuid;
  req_reviewer uuid;
  wf_outcome text;
  wf_assigned_to uuid;
  wf_assigned_date timestamptz;
  wf_steps jsonb;
  step jsonb;
  decided jsonb;
  expired jsonb;
  actor uuid;
  assignee uuid;
  last_assignee uuid;
  last_assigned_at timestamptz;
BEGIN
  -- The trigger is on both tables. The request id is the primary key on one
  -- and the foreign key on the other.
  IF TG_TABLE_NAME = 'requests' THEN
    req_id := NEW.id;
  ELSE
    req_id := NEW.request_id;
  END IF;

  SELECT r.approval_status, r.requester_id, r.last_reviewed_by
    INTO req_status, req_requester, req_reviewer
  FROM app.requests AS r
  WHERE r.id = req_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'workflow row has no request'
      USING ERRCODE = '23514', CONSTRAINT = 'requests_workflow_required';
  END IF;

  SELECT w.outcome, w.assigned_to, w.assigned_date, w.steps
    INTO wf_outcome, wf_assigned_to, wf_assigned_date, wf_steps
  FROM app.request_workflows AS w
  WHERE w.request_id = req_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'a request requires its workflow row in the same transaction'
      USING ERRCODE = '23514', CONSTRAINT = 'requests_workflow_required';
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM app.users AS u
    WHERE u.id = req_requester AND u.user_type = 'officer'
  ) THEN
    RAISE EXCEPTION 'requester must be an officer'
      USING ERRCODE = '23514', CONSTRAINT = 'requests_requester_is_officer';
  END IF;

  IF req_reviewer IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM app.users AS u
    WHERE u.id = req_reviewer AND u.user_type = 'reviewer'
  ) THEN
    RAISE EXCEPTION 'deciding reviewer must be a reviewer'
      USING ERRCODE = '23514', CONSTRAINT = 'requests_reviewer_is_reviewer';
  END IF;

  IF wf_assigned_to IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM app.users AS u
    WHERE u.id = wf_assigned_to AND u.user_type = 'reviewer'
  ) THEN
    RAISE EXCEPTION 'assignee must be a reviewer'
      USING ERRCODE = '23514', CONSTRAINT = 'workflow_assignee_is_reviewer';
  END IF;

  IF req_status IN ('pending', 'expired') THEN
    IF wf_outcome IS NOT NULL THEN
      RAISE EXCEPTION 'outcome is set only when the request is decided'
        USING ERRCODE = '23514', CONSTRAINT = 'workflow_outcome_matches_status';
    END IF;
  ELSIF wf_outcome IS DISTINCT FROM req_status THEN
    RAISE EXCEPTION 'outcome must match approval_status'
      USING ERRCODE = '23514', CONSTRAINT = 'workflow_outcome_matches_status';
  END IF;

  IF (wf_steps -> 0 ->> 'action') IS DISTINCT FROM 'submitted'
     OR app.uuid_or_null(wf_steps -> 0 ->> 'actor_user_id') IS DISTINCT FROM req_requester THEN
    RAISE EXCEPTION 'the first step must be submitted by the requester'
      USING ERRCODE = '23514', CONSTRAINT = 'workflow_submitted_by_requester';
  END IF;

  decided := NULL;
  expired := NULL;
  last_assignee := NULL;
  last_assigned_at := NULL;
  FOR step IN SELECT value FROM jsonb_array_elements(wf_steps) AS t(value) LOOP
    IF step ->> 'action' = 'decided' AND decided IS NULL THEN
      decided := step;
    ELSIF step ->> 'action' = 'expired' AND expired IS NULL THEN
      expired := step;
    END IF;
    IF step ->> 'actor_user_id' IS NOT NULL THEN
      actor := app.uuid_or_null(step ->> 'actor_user_id');
      IF NOT EXISTS (SELECT 1 FROM app.users AS u WHERE u.id = actor) THEN
        RAISE EXCEPTION 'step actor must be an account'
          USING ERRCODE = '23514', CONSTRAINT = 'workflow_step_actor_exists';
      END IF;
    END IF;
    -- Later assignment steps replace earlier ones. The row's assigned_to has
    -- to match whatever this walk saw last.
    IF step ->> 'action' IN ('picked_up', 'reassigned') THEN
      assignee := app.uuid_or_null(step ->> 'assigned_to');
      IF NOT EXISTS (
        SELECT 1 FROM app.users AS u
        WHERE u.id = assignee AND u.user_type = 'reviewer'
      ) THEN
        RAISE EXCEPTION 'pickup and reassign name a reviewer'
          USING ERRCODE = '23514', CONSTRAINT = 'workflow_step_assignee_is_reviewer';
      END IF;
      last_assignee := assignee;
      last_assigned_at := app.timestamptz_or_null(step ->> 'at');
    END IF;
  END LOOP;

  IF req_status IN ('approved', 'denied', 'partial') THEN
    IF decided IS NULL
       OR app.uuid_or_null(decided ->> 'actor_user_id') IS DISTINCT FROM req_reviewer
       OR (decided ->> 'outcome') IS DISTINCT FROM req_status THEN
      RAISE EXCEPTION 'decided step must name the reviewer and the status'
        USING ERRCODE = '23514', CONSTRAINT = 'requests_decided_step_matches_reviewer';
    END IF;
  ELSIF decided IS NOT NULL THEN
    RAISE EXCEPTION 'a pending or expired request has no decided step'
      USING ERRCODE = '23514', CONSTRAINT = 'requests_decided_step_matches_reviewer';
  END IF;

  IF req_status = 'expired' THEN
    IF expired IS NULL THEN
      RAISE EXCEPTION 'an expired request needs an expired step'
        USING ERRCODE = '23514', CONSTRAINT = 'requests_expired_step';
    END IF;
  ELSIF expired IS NOT NULL THEN
    RAISE EXCEPTION 'only an expired request has an expired step'
      USING ERRCODE = '23514', CONSTRAINT = 'requests_expired_step';
  END IF;

  IF wf_assigned_to IS DISTINCT FROM last_assignee
     OR wf_assigned_date IS DISTINCT FROM last_assigned_at THEN
    RAISE EXCEPTION 'assignment must match the latest pickup or reassign step'
      USING ERRCODE = '23514', CONSTRAINT = 'workflow_assignment_matches_steps';
  END IF;

  RETURN NULL;
END;
$$;

-- The patients table means two different things, chosen by the account's role.
-- For an officer the ids are the members that office may submit. For a
-- reviewer they are the members that reviewer treats and must not decide.
-- Members and admins have no row. Every id has to be a real member, once.
-- The account name is read from users, so the list does not copy it.
--
-- The trigger is attached to both tables and deferred. Inserting the account
-- and the list in one transaction is allowed, and changing its role is
-- checked against the list at commit. No list row is a success for a member
-- or admin. RETURN NULL is how an AFTER trigger says the row passed.
CREATE FUNCTION app.enforce_patients() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
DECLARE
  row_patients uuid[];
  account_type text;
BEGIN
  -- From the users side, an account with no list row has nothing to check.
  IF TG_TABLE_NAME = 'users' THEN
    SELECT p.patient_ids
      INTO row_patients
    FROM app.patients AS p
    WHERE p.doctor_id = NEW.id;
    IF NOT FOUND THEN
      RETURN NULL;
    END IF;
    account_type := NEW.user_type;
  ELSE
    row_patients := NEW.patient_ids;
    SELECT u.user_type INTO account_type
    FROM app.users AS u
    WHERE u.id = NEW.doctor_id;
  END IF;

  IF account_type NOT IN ('officer', 'reviewer') THEN
    RAISE EXCEPTION 'the patients table is only for officers and reviewers'
      USING ERRCODE = '23514', CONSTRAINT = 'patients_user_type';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(row_patients) AS pid WHERE pid IS NULL)
     OR (
       SELECT count(*) FROM unnest(row_patients) AS pid
     ) IS DISTINCT FROM (
       SELECT count(DISTINCT pid) FROM unnest(row_patients) AS pid
     ) THEN
    RAISE EXCEPTION 'patient_ids must be unique and not null'
      USING ERRCODE = '23514', CONSTRAINT = 'patients_patient_ids';
  END IF;
  IF EXISTS (
    SELECT 1
    FROM unnest(row_patients) AS pid
    WHERE NOT EXISTS (
      SELECT 1 FROM app.users AS member
      WHERE member.id = pid AND member.user_type = 'member'
    )
  ) THEN
    RAISE EXCEPTION 'patient_ids must be member accounts'
      USING ERRCODE = '23514', CONSTRAINT = 'patients_are_members';
  END IF;
  RETURN NULL;
END;
$$;

-- A coverage row's patient_id is the member's account id. The row stays only while
-- that account is a member, so changing the type is refused while it exists.
CREATE FUNCTION app.enforce_coverage() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
DECLARE
  account_id uuid;
  account_type text;
BEGIN
  IF TG_TABLE_NAME = 'patient_health_coverage' THEN
    account_id := NEW.patient_id;
  ELSE
    account_id := NEW.id;
    IF NOT EXISTS (
      SELECT 1 FROM app.patient_health_coverage AS c WHERE c.patient_id = account_id
    ) THEN
      RETURN NULL;
    END IF;
  END IF;
  SELECT u.user_type INTO account_type
  FROM app.users AS u
  WHERE u.id = account_id;
  IF account_type IS DISTINCT FROM 'member' THEN
    RAISE EXCEPTION 'coverage belongs to a member account'
      USING ERRCODE = '23514', CONSTRAINT = 'coverage_member';
  END IF;
  RETURN NULL;
END;
$$;

-- ---------------------------------------------------------------------------
-- Tables. Order follows foreign keys: permissions, then accounts, then the
-- coverage row keyed by a member's account id, then the list that points at
-- both, then requests, then the one workflow row that points at a request.
-- ---------------------------------------------------------------------------

-- One row per role. Every account of that role gets this list. The role name
-- is not limited to the original four, so a later auditor is an insert.
CREATE TABLE app.permissions (
  user_type text PRIMARY KEY,
  permissions text[] NOT NULL,
  CONSTRAINT permissions_user_type_present CHECK (char_length(btrim(user_type)) > 0),
  CONSTRAINT permissions_codes CHECK (app.permissions_known(permissions))
);

-- An account is an email, a display name, and a user type. The type is
-- member unless an admin chooses another one. A member's account id is the
-- patient id. practice_name and timezone belong to an officer and are read
-- from this row for filing and expiry. The token columns are the one
-- session: a new login replaces the hash. Milo is not granted those three
-- columns.
CREATE TABLE app.users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  email public.citext NOT NULL,
  user_type text NOT NULL REFERENCES app.permissions (user_type),
  practice_name text,
  timezone text,
  token_hash text,
  token_expires_at timestamptz,
  session_revoked_at timestamptz,
  -- Disable sets this and revokes the session. Enable clears it and leaves
  -- that revoked session in place. Null while the account may log in.
  disabled_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT users_email_unique UNIQUE (email),
  -- citext would already treat Ada@ and ada@ as the same address. This also
  -- rejects a stored value that still has capitals or surrounding spaces.
  CONSTRAINT users_email_canonical CHECK (
    char_length(btrim(email::text)) > 0
    AND email::text = lower(btrim(email::text))
  ),
  CONSTRAINT users_token_hash_unique UNIQUE (token_hash),
  CONSTRAINT users_name_present CHECK (char_length(btrim(name)) > 0),
  CONSTRAINT users_user_type_present CHECK (char_length(btrim(user_type)) > 0),
  -- Logout sets session_revoked_at and leaves the hash in place until the next
  -- login replaces it, so revocation is not tied to the hash being null.
  CONSTRAINT users_session_pair CHECK ((token_hash IS NULL) = (token_expires_at IS NULL)),
  -- Officer is exactly the role with both a practice name and a timezone, and
  -- admin is the role that must already have a display name. A member has no
  -- extra columns: the account id is the patient id. Any other role, including
  -- a future auditor, carries none of those links.
  CONSTRAINT users_type_fields CHECK (
    ((user_type = 'officer') = (practice_name IS NOT NULL))
    AND ((user_type = 'officer') = (timezone IS NOT NULL))
    AND (user_type IS DISTINCT FROM 'admin' OR name IS NOT NULL)
    AND (practice_name IS NULL OR char_length(btrim(practice_name)) > 0)
  ),
  CONSTRAINT users_timezone_iana CHECK (timezone IS NULL OR app.is_iana_timezone(timezone))
);

-- One row per health plan. patient_id is the member's account id. A member
-- may have several plans, and exactly one of them is primary while any row
-- exists. coverage_rules is free text. Whether a span covers a date of
-- service is Milo's filing rule. Removing one row leaves the account, the
-- other plans, and any request that names the member. Deleting the account
-- removes every plan row in the same transaction, and only when that account
-- delete succeeds. The member's name stays on users.
CREATE TABLE app.patient_health_coverage (
  coverage_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id uuid NOT NULL REFERENCES app.users (id) ON DELETE RESTRICT,
  health_plan_name text NOT NULL,
  health_plan_id text NOT NULL,
  coverage_start date NOT NULL,
  coverage_end date NOT NULL,
  coverage_rules text,
  is_primary boolean NOT NULL DEFAULT false,
  CONSTRAINT patient_health_coverage_plan_id_unique UNIQUE (health_plan_id),
  CONSTRAINT coverage_names_present CHECK (
    char_length(btrim(health_plan_name)) > 0
    AND char_length(btrim(health_plan_id)) > 0
  ),
  CONSTRAINT coverage_dates CHECK (coverage_end >= coverage_start),
  CONSTRAINT coverage_rules_present CHECK (
    coverage_rules IS NULL OR char_length(btrim(coverage_rules)) > 0
  )
);

-- At most one primary per member between statements. The deferred trigger
-- above is what accepts a transaction that moves the flag.
CREATE UNIQUE INDEX patient_health_coverage_one_primary
  ON app.patient_health_coverage (patient_id)
  WHERE is_primary;

-- doctor_id is the officer or the reviewer, not a clinical title. The meaning
-- of patient_ids depends on that account's role and is enforced by the trigger,
-- because a CHECK cannot look at users. An empty array is a reviewer who
-- treats nobody.
CREATE TABLE app.patients (
  doctor_id uuid PRIMARY KEY REFERENCES app.users (id) ON DELETE RESTRICT,
  patient_ids uuid[] NOT NULL
);

-- Written only after Milo's filing rules pass. Practice name and timezone are
-- read from the requester's account. idempotency_key is unique per requester;
-- several nulls are allowed, because PostgreSQL treats nulls as distinct in a
-- unique constraint. A request with no key is a normal submission from the UI.
CREATE TABLE app.requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id uuid NOT NULL REFERENCES app.users (id) ON DELETE RESTRICT,
  requester_id uuid NOT NULL REFERENCES app.users (id) ON DELETE RESTRICT,
  procedures jsonb NOT NULL,
  diagnosis text NOT NULL,
  date_of_service date NOT NULL,
  -- The plan chosen at filing. Null when no single plan covered the date, or
  -- when more than one non-primary plan did. Removing the coverage row clears
  -- this and leaves the request.
  coverage_id uuid REFERENCES app.patient_health_coverage (coverage_id) ON DELETE SET NULL,
  coverage_note text,
  requester_notes text,
  approval_status text NOT NULL,
  last_reviewed_by uuid REFERENCES app.users (id) ON DELETE RESTRICT,
  last_reviewed_at timestamptz,
  idempotency_key text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  -- Format only. M54 and M54.5 both match. A real code catalog is out of scope.
  CONSTRAINT requests_diagnosis_format CHECK (
    diagnosis ~ '^[A-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$'
  ),
  CONSTRAINT requests_notes_length CHECK (
    requester_notes IS NULL OR char_length(requester_notes) <= 10000
  ),
  CONSTRAINT requests_status_known CHECK (
    approval_status IN ('pending', 'approved', 'denied', 'partial', 'expired')
  ),
  -- The audit bug this exists to make impossible: approved, denied, or partial
  -- with nobody recorded. pending and expired have no reviewer. The deferred
  -- trigger then requires the decided step to name this same person.
  CONSTRAINT requests_reviewer_required CHECK (
    (
      approval_status IN ('pending', 'expired')
      AND last_reviewed_by IS NULL
      AND last_reviewed_at IS NULL
    )
    OR (
      approval_status IN ('approved', 'denied', 'partial')
      AND last_reviewed_by IS NOT NULL
      AND last_reviewed_at IS NOT NULL
    )
  ),
  CONSTRAINT requests_procedure_lines_well_formed CHECK (app.procedure_lines_well_formed(procedures)),
  CONSTRAINT requests_procedure_lines_match_status CHECK (
    app.procedure_lines_match_status(procedures, approval_status)
  ),
  CONSTRAINT requests_idempotency_key_unique UNIQUE (requester_id, idempotency_key)
);

-- One row per request, written in the same transaction. assigned_to is who
-- holds it now. steps is the whole history, so a reassignment does not erase
-- the earlier reviewer. outcome stays null for pending and expired; expiry is
-- not a clinical decision.
CREATE TABLE app.request_workflows (
  request_id uuid PRIMARY KEY REFERENCES app.requests (id) ON DELETE RESTRICT,
  assigned_to uuid REFERENCES app.users (id) ON DELETE RESTRICT,
  assigned_date timestamptz,
  outcome text,
  reviewer_notes text,
  steps jsonb NOT NULL,
  -- The two assignment columns move together. Which reviewer, and whether that
  -- agrees with the steps, is the deferred trigger's job.
  CONSTRAINT workflow_assignment_pair CHECK (
    (assigned_to IS NULL AND assigned_date IS NULL)
    OR (assigned_to IS NOT NULL AND assigned_date IS NOT NULL)
  ),
  CONSTRAINT workflow_outcome_known CHECK (
    outcome IS NULL OR outcome IN ('approved', 'denied', 'partial')
  ),
  CONSTRAINT workflow_steps_valid CHECK (app.steps_valid(steps))
);

-- Reads the design actually does: a member's requests, the expiry scan of
-- pending rows, a reviewer's current assignments, and "is this member on
-- this list?". Practice name and timezone are read from the requester.
CREATE INDEX requests_patient_id_idx ON app.requests (patient_id);
CREATE INDEX requests_pending_by_service_date
  ON app.requests (date_of_service)
  WHERE approval_status = 'pending';
CREATE INDEX request_workflows_assigned_to_idx
  ON app.request_workflows (assigned_to)
  WHERE assigned_to IS NOT NULL;
CREATE INDEX patients_patient_ids_idx ON app.patients USING gin (patient_ids);

-- ---------------------------------------------------------------------------
-- Triggers. BEFORE triggers reject the write immediately. The CONSTRAINT
-- triggers are deferred to commit so the two rows of a request, or an account
-- and its patient list, can be written as separate statements.
-- ---------------------------------------------------------------------------

CREATE TRIGGER users_created_at_immutable
BEFORE UPDATE ON app.users
FOR EACH ROW
EXECUTE FUNCTION app.reject_created_at_change();

CREATE TRIGGER requests_touch_updated_at
BEFORE UPDATE ON app.requests
FOR EACH ROW
EXECUTE FUNCTION app.reject_created_at_change();

CREATE TRIGGER requests_no_delete
BEFORE DELETE ON app.requests
FOR EACH ROW
EXECUTE FUNCTION app.reject_audit_delete();

CREATE TRIGGER requests_no_truncate
BEFORE TRUNCATE ON app.requests
FOR EACH STATEMENT
EXECUTE FUNCTION app.reject_audit_delete();

CREATE TRIGGER request_workflows_no_delete
BEFORE DELETE ON app.request_workflows
FOR EACH ROW
EXECUTE FUNCTION app.reject_audit_delete();

CREATE TRIGGER request_workflows_no_truncate
BEFORE TRUNCATE ON app.request_workflows
FOR EACH STATEMENT
EXECUTE FUNCTION app.reject_audit_delete();

CREATE TRIGGER request_workflows_steps_append_only
BEFORE UPDATE ON app.request_workflows
FOR EACH ROW
EXECUTE FUNCTION app.steps_append_only();

CREATE CONSTRAINT TRIGGER requests_consistency
AFTER INSERT OR UPDATE ON app.requests
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_request_consistency();

CREATE CONSTRAINT TRIGGER request_workflows_consistency
AFTER INSERT OR UPDATE ON app.request_workflows
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_request_consistency();

CREATE CONSTRAINT TRIGGER patients_consistency
AFTER INSERT OR UPDATE ON app.patients
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_patients();

CREATE CONSTRAINT TRIGGER users_patients_consistency
AFTER INSERT OR UPDATE ON app.users
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_patients();

CREATE CONSTRAINT TRIGGER coverage_member
AFTER INSERT OR UPDATE ON app.patient_health_coverage
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_coverage();

CREATE CONSTRAINT TRIGGER coverage_one_primary
AFTER INSERT OR UPDATE OR DELETE ON app.patient_health_coverage
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_one_primary_coverage();

CREATE CONSTRAINT TRIGGER users_coverage_member
AFTER INSERT OR UPDATE ON app.users
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW
EXECUTE FUNCTION app.enforce_coverage();

-- A member who is still on an officer or reviewer list cannot be deleted.
-- patient_ids has no foreign key, so the check lives here. Coverage can be
-- removed while the list still contains the id.
CREATE FUNCTION app.reject_listed_user_delete() RETURNS trigger
LANGUAGE plpgsql
SET search_path = app, pg_catalog
AS $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM app.patients AS p
    WHERE OLD.id = ANY (p.patient_ids)
  ) THEN
    RAISE EXCEPTION 'this account is on a patient list'
      USING ERRCODE = '23514', CONSTRAINT = 'users_on_patient_list';
  END IF;
  RETURN OLD;
END;
$$;

CREATE TRIGGER users_on_patient_list
BEFORE DELETE ON app.users
FOR EACH ROW
EXECUTE FUNCTION app.reject_listed_user_delete();

-- ---------------------------------------------------------------------------
-- Service roles. NOLOGIN: the chart creates password users that inherit these.
-- Gaia sets the role from the service credential. A transaction uses one role
-- for every statement, so Apollo's writes and Milo's writes never share one.
-- ---------------------------------------------------------------------------

CREATE ROLE apollo_svc NOLOGIN;
CREATE ROLE milo_svc NOLOGIN;

ALTER ROLE apollo_svc SET search_path TO app, public;
ALTER ROLE milo_svc SET search_path TO app, public;

-- PUBLIC can see citext in the public schema. It cannot see or call anything in app.
REVOKE ALL ON SCHEMA app FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO apollo_svc, milo_svc;

REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA app TO apollo_svc, milo_svc;

GRANT SELECT, INSERT, UPDATE ON
  app.users,
  app.permissions,
  app.patients
TO apollo_svc;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.patient_health_coverage TO apollo_svc;
-- Changing an officer or reviewer into another role has to remove the list
-- row. An account that has left is deleted by Apollo, after that list is gone.
-- Requests and workflow rows stay undeletable for these roles and for the owner.
GRANT DELETE ON app.patients, app.users TO apollo_svc;

GRANT SELECT, INSERT, UPDATE ON app.requests, app.request_workflows TO milo_svc;
GRANT SELECT ON app.patient_health_coverage, app.patients TO milo_svc;
-- Who the caller is. token_hash, token_expires_at, and session_revoked_at are
-- left out on purpose, so a bug in Milo cannot select the session secret.
GRANT SELECT (
  id,
  name,
  email,
  user_type,
  practice_name,
  timezone,
  created_at
) ON app.users TO milo_svc;
