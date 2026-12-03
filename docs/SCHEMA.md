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

- `user_type` (`text`, primary key) — `member`, `officer`, `reviewer`, or `admin`. One row per type. These four are fixed. A new type, with its own list, is a later schema change.
- `permissions` (`text[]`, required) — Permission codes for that type. Every user of the type gets this list. Apollo does not change it.

## patient_health_coverage

A member has one row per health plan. One of those rows is the primary plan. The sole row for a member is primary.

- `coverage_id` (`uuid`, primary key) — The plan row. [DeleteCoverage](API.md#deletecoverage) and [UpdateCoverage](API.md#updatecoverage) name this id. Removing the row leaves the account. Deleting the account removes every plan row for that member in the same transaction, and only when that account delete succeeds.
- `patient_id` (`uuid`, required) — The member's account id. References `users`. A coverage row belongs to a member.
- `health_plan_name` (`text`, required) — Name of the plan. Blank is refused.
- `health_plan_id` (`text`, unique, required) — Plan member id shown to the office. Blank is refused. Unique across coverage rows.
- `coverage_start` (`date`, required) — First day this plan covers.
- `coverage_end` (`date`, required) — Last day this plan covers. On or after `coverage_start`.
- `coverage_rules` (`text`, nullable) — Rules, scope, and restrictions for this plan. Blank is refused. Null when the plan has none.
- `is_primary` (`boolean`, required) — Exactly one row for a member is primary while any row exists. The sole row is primary.

## patients

- `doctor_id` (`uuid`, primary key) — The officer or reviewer. References `users`. The name is that account's `name`. Members and admins have no row.
- `patient_ids` (`uuid[]`, required) — Member account ids. Officer: members this office may submit for. Reviewer: members this reviewer treats and must not review. Each id is a member account. Coverage is not required. An account that appears in any list cannot be deleted.

## requests

- `id` (`uuid`, primary key) — Authorization request id. Written only after the filing rules pass.
- `patient_id` (`uuid`, required) — The member's account id. References `users`. The account cannot be deleted while a request names it. Removing a coverage row leaves the request.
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
- `coverage_id` (`uuid`, nullable) — The coverage row chosen at filing. The primary plan when that plan contains the date of service. Otherwise the one non-primary plan that contains the date. Null when no plan contains the date, or when more than one non-primary plan does. References `patient_health_coverage`. Removing that coverage row sets this to null and leaves the request.
- `coverage_note` (`text`, nullable) — Why a non-primary plan was used, or that the office must choose among several. Null when the primary plan was stored, or when no plan contained the date.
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
