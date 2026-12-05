# Tables

## users

- `id` (`uuid`, primary key) — Account id. Login fails when the email is not in this table.
- `name` (`text`, required) — Display name. Blank is refused. For a member, this is the patient's name. CreateAccount stores it. The account or an admin can change it.
- `email` (`citext`, unique, required) — Login address, stored trimmed and lowercased. Two addresses that differ only by case are the same address.
- `user_type` (`text`, required) — References `permissions`. CreateAccount stores `member`, unless an admin chooses another type. An admin can change it later. A member's account id is the patient id.
- `practice_name` (`text`, nullable) — Officer only. Copied onto `requests.practice_name` at submission.
- `timezone` (`text`, nullable) — Officer only. IANA timezone. SubmitRequest, edit, resubmit, and expiry use the requester's current value.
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

- `coverage_id` (`uuid`, primary key) — The plan row. [DeleteCoverage](API.md#deletecoverage) and [UpdateCoverage](API.md#updatecoverage) name this id. Deleting a row or narrowing `[coverage_start, coverage_end]` is refused (`coverage_in_use`) while any `pending` request references it. Removing a row that is only referenced by decided, expired, or withdrawn requests leaves those requests untouched. Deleting the account removes every plan row for that member in the same transaction, and only when that account delete succeeds.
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
- `patient_id` (`uuid`, required) — The member's account id. Validated against `users` (`member`) on submission and resubmission. The account cannot be deleted while referenced by any `pending`, `approved`, `denied`, or `partial` request; it may be deleted if referenced only by `expired` or `withdrawn` requests.
- `requester_id` (`uuid`, required) — The officer who submitted. Validated against `users` (`officer`) on submission and resubmission. Timezone is read from this account. Same conditional delete rule as `patient_id`.
- `practice_name` (`text`, required) — Practice name pinned from the submitting officer at filing time. Blank is refused. Keeps office visibility attached to the submitting practice even if the officer later moves or is deleted.
- `procedures` (`jsonb`, required) — One object per procedure:
  - `line_number` (`int`) — Starts at 1. Unique inside the array.
  - `code` (`text`) — CPT or HCPCS code, stored uppercased.
  - `code_system` (`text`) — `cpt` or `hcpcs`.
  - `units` (`int`) — Whole number from 1 through 30.
  - `decision` (`text`) — `pending`, `approved`, or `denied`.
  - `denial_reason` (`text`, nullable) — Required when `decision` is `denied`.
- `diagnosis` (`text`, required) — ICD-10 code.
- `date_of_service` (`date`, required) — Planned date of the procedures.
- `coverage_id` (`uuid`, required) — The active coverage row for `patient_id` covering `date_of_service`. Validated by triggers on submission, edit, and resubmission. Protected from deletion or date-range narrowing while the request is `pending`. Left untouched if that coverage row is later deleted after the request is decided, expired, or withdrawn.
- `coverage_note` (`text`, nullable) — Set when a non-primary plan was automatically selected. Null when the primary plan was stored or a plan was chosen explicitly.
- `requester_notes` (`text`, nullable) — Clinical note from the office. Hidden from members.
- `approval_status` (`text`, required) — `pending`, `approved`, `denied`, `partial`, `expired`, or `withdrawn`.
- `assigned_to` (`uuid`, nullable) — Reviewer who currently holds the request. Null until pickup or reassign. Preserved if an admin withdraws an assigned request; cleared to null on resubmit. The account cannot be deleted while `assigned_to` a `pending` request.
- `assigned_at` (`timestamptz`, nullable) — When the current assignment was made. Set and cleared together with `assigned_to`.
- `last_reviewed_by` (`uuid`, nullable) — Reviewer who decided. Required when status is `approved`, `denied`, or `partial`; null for `pending`, `expired`, and `withdrawn`. The account may be deleted after deciding; actor identity stays snapshotted in `request_workflows`.
- `last_reviewed_at` (`timestamptz`, nullable) — When that decision was recorded. Set and cleared together with `last_reviewed_by`.
- `version` (`integer`, required) — Starts at 1 on submission and increments by 1 on every update. Used for optimistic locking and snapshot ordering.
- `idempotency_key` (`text`, nullable) — Partner retry key. Stored only when the request is created. Unique per requester. Replays compare against the `version = 1` (`submitted`) snapshot in `request_workflows`.
- `created_at` (`timestamptz`, required) — When the request was accepted. Immutable.
- `updated_at` (`timestamptz`, required) — When the row last changed.

## request_workflows

Append-only snapshot log. Every insert or update to `requests` inserts one immutable row here in the same transaction. Updates, deletes, and truncates are refused by database triggers, database role grants (`SELECT, INSERT` only for `milo_svc`), and Gaia.

- `snapshot_id` (`uuid`, primary key) — Unique identifier for this snapshot row.
- `request_id` (`uuid`, required) — The request. References `requests (id) ON DELETE RESTRICT`.
- `version` (`integer`, required) — Matches `requests.version` after this change. Unique per `request_id`. Version 1 is always `submitted`.
- `action` (`text`, required) — `submitted`, `edited`, `picked_up`, `reassigned`, `decided`, `withdrawn`, `resubmitted`, or `expired`.
- `actor_kind` (`text`, required) — `user` or `system`. `system` is used only for `expired`.
- `changed_by` (`uuid`, nullable) — Account id of who took the action. Null if and only if `actor_kind` is `system`.
- `changed_by_name` (`text`, nullable) — Snapshotted `users.name` of the actor at the time of the action, so audit history survives account deletion. Null if and only if `actor_kind` is `system`.
- `changed_by_email` (`text`, nullable) — Snapshotted `users.email` of the actor at the time of the action. Null if and only if `actor_kind` is `system`.
- `changed_at` (`timestamptz`, required) — When the action happened. Non-decreasing across versions of a request.
- `request_record` (`jsonb`, required) — Full JSON snapshot of the updated `requests` row at this `version`.
- `editor_notes` (`text`, nullable) — Optional note written by an officer or admin on `edit`, `withdraw`, `resubmit`, or `reassign`. Blank is refused; at most 2,000 characters. Hidden from members.
