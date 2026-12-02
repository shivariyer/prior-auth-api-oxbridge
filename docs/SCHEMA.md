# Tables

## users

- `id` (`uuid`, primary key) — Account id. Login fails when the email is not in this table.
- `name` (`text`, required) — Display name. Blank is refused. For a member, this is the patient's name. CreateAccount stores it. The account or an admin can change it.
- `email` (`citext`, unique, required) — Login address, stored trimmed and lowercased. Two addresses that differ only by case are the same address.
- `user_type` (`text`, required) — References `permissions`. CreateAccount stores `member`, unless an admin chooses another type. An admin can change it later. A member's account id is the patient id.
- `practice_name` (`text`, nullable) — Officer only. The practice name shown for that officer's requests.
- `timezone` (`text`, nullable) — Officer only. IANA timezone. SubmitRequest and expiry use the requester's current value.
- `token_hash` (`text`, unique, nullable) — Hash of the current bearer token. One session per account.
- `token_expires_at` (`timestamptz`, nullable) — When the current session expires. Twelve hours from login.
- `session_revoked_at` (`timestamptz`, nullable) — Set by logout. A session is usable only while this is null and the token has not expired.
- `disabled_at` (`timestamptz`, nullable) — Set by Disable, which also revokes the current session. Null while the account may log in. Login fails while this is set, and so does any call that presents the account's bearer token. Enable clears it and leaves the revoked session in place. The row stays.
- `created_at` (`timestamptz`, required) — When the account was created.

## permissions

- `user_type` (`text`, primary key) — `member`, `officer`, `reviewer`, or `admin`. One row per type.
- `permissions` (`text[]`, required) — Permission codes for that type. Every user of the type gets this list.

## patient_health_coverage

- `patient_id` (`uuid`, primary key) — The member's account id. References `users`. A coverage row belongs to a member. Removing the row leaves the account. Deleting the account removes this row in the same transaction, and only when that account delete succeeds.
- `health_plan_name` (`text`, required) — Name of the plan on the primary coverage span.
- `health_plan_id` (`text`, unique, required) — Plan member id shown to the office.
- `coverage_start` (`date`, required) — First day the primary span covers.
- `coverage_end` (`date`, required) — Last day the primary span covers. On or after `coverage_start`.
- `coverage_list` (`jsonb`, required) — Extra spans when the primary start and end are not enough. Empty array when there are none. Each object has:
  - `health_plan_name` (`text`) — Name of the plan on this span.
  - `health_plan_id` (`text`) — Plan member id for this span.
  - `coverage_start` (`date`) — First day this span covers.
  - `coverage_end` (`date`) — Last day this span covers. On or after this span's `coverage_start`.

## patients

- `doctor_id` (`uuid`, primary key) — The officer or reviewer. References `users`. The name is that account's `name`. Members and admins have no row.
- `patient_ids` (`uuid[]`, required) — Member account ids. Officer: members this office may submit for. Reviewer: members this reviewer treats and must not review. Saving a list requires a coverage row for each id. A list that already contains a member keeps that id after the coverage row is removed. The next save of that list needs the coverage row back, or that id taken off the list. An account that appears in any list cannot be deleted.

## requests

- `id` (`uuid`, primary key) — Authorization request id. Written only after the filing rules pass.
- `patient_id` (`uuid`, required) — The member's account id. References `users`. The account cannot be deleted while a request names it. Removing the coverage row leaves the request.
- `requester_id` (`uuid`, required) — The officer who submitted. References `users`. Practice name and timezone are read from this account.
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
