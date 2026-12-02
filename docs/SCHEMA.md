# Tables

## users

- `id` (`uuid`, primary key) — Account id. Login fails when the email is not in this table.
- `name` (`text`, nullable) — Display name. Null until an admin sets it.
- `email` (`citext`, unique, required) — Login address, stored trimmed and lowercased.
- `user_type` (`text`, nullable) — `member`, `officer`, `reviewer`, or `admin`. Null until an admin sets it.
- `patient_id` (`uuid`, nullable) — Member only. The patient this account sees. References `patient_health_coverage`.
- `practice_name` (`text`, nullable) — Officer only. The practice name copied onto requests at submit time.
- `timezone` (`text`, nullable) — Officer only. IANA timezone used for the date-of-service window.
- `token_hash` (`text`, unique, nullable) — Hash of the current bearer token. One session per account.
- `token_expires_at` (`timestamptz`, nullable) — When the current session expires. Twelve hours from login.
- `session_revoked_at` (`timestamptz`, nullable) — Set by logout. A session is usable only while this is null and the token has not expired.
- `disabled_at` (`timestamptz`, nullable) — Set by Disable, which also revokes the current session. Null while the account may log in. Login fails while this is set, and so does any call that presents the account's bearer token. Enable clears it and leaves the revoked session in place. The row stays.
- `created_at` (`timestamptz`, required) — When the account was created.

## permissions

- `user_type` (`text`, primary key) — `member`, `officer`, `reviewer`, or `admin`. One row per type.
- `permissions` (`text[]`, required) — Permission codes for that type. Every user of the type gets this list.

## patient_health_coverage

- `patient_id` (`uuid`, primary key) — Patient id.
- `patient_name` (`text`, required) — Patient's name.
- `health_plan_name` (`text`, required) — Name of the plan on the primary coverage span.
- `health_plan_id` (`text`, unique, required) — Plan member id shown to the office.
- `coverage_start` (`date`, required) — First day the primary span covers.
- `coverage_end` (`date`, nullable) — Last day the primary span covers. Null means open-ended.
- `coverage_list` (`jsonb`, required) — Extra spans when the primary start and end are not enough. Empty array when there are none. Each object has:
  - `health_plan_name` (`text`) — Name of the plan on this span.
  - `health_plan_id` (`text`) — Plan member id for this span.
  - `coverage_start` (`date`) — First day this span covers.
  - `coverage_end` (`date`, nullable) — Last day this span covers. Null means open-ended.

## patients

- `doctor_id` (`uuid`, primary key) — The officer or reviewer. References `users`. Members and admins have no row.
- `doctor_name` (`text`, required) — Copied from `users.name`.
- `patient_ids` (`uuid[]`, required) — Officer: patients this office may submit for. Reviewer: patients this reviewer treats and must not review.

## requests

- `id` (`uuid`, primary key) — Authorization request id. Written only after the filing rules pass.
- `patient_id` (`uuid`, required) — The patient. References `patient_health_coverage`.
- `requester_id` (`uuid`, required) — The officer who submitted. References `users`.
- `practice_name` (`text`, required) — Copied from the officer at submit time.
- `timezone` (`text`, required) — Copied from the officer. Expiry compares the date of service with today in this timezone.
- `procedures` (`jsonb`, required) — One object per procedure:
  - `line_number` (`int`) — Starts at 1. Unique inside the array.
  - `code` (`text`) — CPT or HCPCS code, stored uppercased.
  - `code_system` (`text`) — `cpt` or `hcpcs`.
  - `units` (`int`) — Whole number from 1 through 30.
  - `decision` (`text`) — `pending`, `approved`, or `denied`.
  - `denial_reason` (`text`, nullable) — Required when `decision` is `denied`.
- `diagnosis` (`text`, required) — ICD-10 code.
- `date_of_service` (`date`, required) — Planned date of the procedures.
- `requester_notes` (`text`, nullable) — Clinical note from the office. Hidden from members.
- `approval_status` (`text`, required) — `pending`, `approved`, `denied`, `partial`, or `expired`.
- `last_reviewed_by` (`uuid`, nullable) — Reviewer who decided. Required when status is `approved`, `denied`, or `partial`. References `users`.
- `last_reviewed_at` (`timestamptz`, nullable) — When that decision was recorded. Set and cleared together with `last_reviewed_by`.
- `idempotency_key` (`text`, nullable) — Partner retry key. Stored only when the request is created. Unique per requester.
- `created_at` (`timestamptz`, required) — When the request was accepted.
- `updated_at` (`timestamptz`, required) — When the row last changed.

## request_workflows

- `request_id` (`uuid`, primary key) — The request. One workflow row, written in the same transaction. References `requests`.
- `assigned_to` (`uuid`, nullable) — Reviewer who currently holds the request. Null until pickup or reassign. References `users`.
- `assigned_date` (`timestamptz`, nullable) — When the current assignment was made. Set and cleared together with `assigned_to`.
- `outcome` (`text`, nullable) — `approved`, `denied`, or `partial` once decided. Null before that. Matches `requests.approval_status`.
- `reviewer_notes` (`text`, nullable) — Optional note from the reviewer. Per-procedure denial reasons stay on `requests.procedures`.
- `steps` (`jsonb`, required) — Append-only history, so a reassignment does not erase the earlier reviewer. Each object has:
  - `action` (`text`) — `submitted`, `picked_up`, `reassigned`, `decided`, or `expired`.
  - `actor_kind` (`text`) — `user` or `system`.
  - `actor_user_id` (`uuid`, nullable) — Who took the step. Null for the system expiry step.
  - `at` (`timestamptz`) — When the step happened.
  - `assigned_to` (`uuid`, nullable) — Reviewer named by a pickup or reassign step.
  - `outcome` (`text`, nullable) — Decision recorded by a `decided` step.
