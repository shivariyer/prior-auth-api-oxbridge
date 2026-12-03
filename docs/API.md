# APIs

JSON over HTTP. Times are RFC 3339 UTC. Dates are `YYYY-MM-DD`. Ids are UUID strings. A caller sends `Authorization: Bearer <token>` except where a call is marked unauthenticated.

Errors share one body. `issues` lists every problem, not the first one.

```json
{
  "error": {
    "code": "submission_invalid",
    "message": "The submission was rejected. Fix the issues listed and resubmit.",
    "issues": [
      {
        "field": "procedures[0].units",
        "code": "units_too_high",
        "message": "Procedure 99213 lists 40 units. Enter 30 or fewer. More than 30 is treated as a typo and is not accepted."
      }
    ]
  }
}
```

| HTTP | When |
| --- | --- |
| 400 | Malformed JSON, unknown action, or a field that fails basic shape |
| 401 | Missing, unknown, or revoked session |
| 403 | The session is valid and the permission forbids the action |
| 404 | The id is unknown, or the caller is not allowed to know it exists |
| 409 | Conflict: already assigned, already decided, or an idempotency key reused with a different body |
| 422 | The body is well-formed and the domain refused it |

Column definitions are in [SCHEMA.md](SCHEMA.md).

## Milo

Prior authorization. Base URL `http://milo.localhost`. Every call requires a bearer token. Milo resolves that token with Apollo. The caller's user type, name, practice name, timezone, and patient list come from the session. A member's patient id is that account's user id. A client-supplied user id is ignored.

- [SubmitRequest](#submitrequest)
- [ViewRequest](#viewrequest)
- [UpdateRequest](#updaterequest)

### SubmitRequest

`POST /v1/authorizations`

Permission: `submit_request`.

Arguments:

- `Idempotency-Key` (header, optional) — scoped to the caller. Stored only when a request is created. A failed call is not remembered: repeating it runs the rules again. After a 201, the same key and the same body return that request. The same key with a different body returns 409 `idempotency_conflict`.
- `patient_id` (`uuid`, required) — the member this request is for. This is that member's account id.
- `diagnosis` (`text`, required) — an ICD-10 code, for example `M54.5`.
- `date_of_service` (`date`, required) — the planned date of the procedures.
- `requester_notes` (`text`, optional) — clinical note from the office. At most 10,000 characters.
- `procedures` (array, required) — 1 to 20 procedures. Each object has:
  - `code` (`text`, required) — CPT is five digits. HCPCS is one letter A–V plus four digits.
  - `code_system` (`text`, required) — `cpt` or `hcpcs`.
  - `units` (`int`, required) — a whole number from 1 through 30.

On success the request is `pending`, every procedure decision is `pending`, and nobody is assigned. A filing failure writes nothing.

Returns:

- **201** — the officer projection. A retry with the same idempotency key and the same body returns this same body.
  - `id` (`uuid`)
  - `date_of_service` (`date`)
  - `diagnosis` (`text`)
  - `approval_status` (`text`) — `pending`
  - `procedures` (array) — `line_number`, `code`, `code_system`, `units`, `decision` (`pending`)
  - `patient_id` (`uuid`) — the member's account id.
  - `health_plan_id` (`text`, nullable) — the member's primary plan id when that plan contains the date of service. Null when it does not, or when the member has no plan.
  - `patient_name` (`text`) — the member's account name.
  - `practice_name` (`text`) — the requester's practice name.
  - `requester_notes` (`text`, nullable)
  - `created_at` (`timestamptz`)
- **422** `submission_invalid` — `error.code`, `error.message`, and `error.issues`. Each issue has `field`, `code`, and `message`. Every applicable code is included:
  - `patient_not_linked` — the patient is not on this office's list.
  - `coverage_inactive` — the member has no plan whose start and end contain the date of service.
  - `date_of_service_in_the_past` — the date is before today in the officer's timezone.
  - `date_of_service_too_far` — the date is more than 365 days after today in that timezone.
  - `diagnosis_invalid` — the value is not an ICD-10 shape, for example `M54.5`.
  - `procedures_required` — the list is empty or missing.
  - `too_many_procedures` — more than 20 lines.
  - `procedure_code_invalid` — CPT is not five digits, or HCPCS is not one letter A–V plus four digits.
  - `procedure_code_system_invalid` — `code_system` is not `cpt` or `hcpcs`.
  - `units_invalid` — units are missing, not a whole number, or less than 1.
  - `units_too_high` — units are greater than 30.
  - `requester_notes_too_long` — notes are longer than 10,000 characters.
- **409** `idempotency_conflict` — `error.code`, `error.message`. The idempotency key was already stored for a different body.
- **401** — `error.code` `session_invalid`, `error.message`.
- **403** — `error.code`, `error.message`. The caller lacks `submit_request`.

Example call:

```http
POST /v1/authorizations HTTP/1.1
Host: milo.localhost
Authorization: Bearer example-officer-token
Content-Type: application/json
Idempotency-Key: 8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d

{
  "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
  "diagnosis": "M54.5",
  "date_of_service": "2026-12-01",
  "requester_notes": "Low back pain, conservative care completed.",
  "procedures": [
    { "code": "99213", "code_system": "cpt", "units": 1 },
    { "code": "72148", "code_system": "cpt", "units": 1 }
  ]
}
```

Example return:

```http
HTTP/1.1 201 Created
Content-Type: application/json

{
  "id": "9c0d1e2f-3333-4444-8555-666677778888",
  "date_of_service": "2026-12-01",
  "diagnosis": "M54.5",
  "approval_status": "pending",
  "procedures": [
    { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending" },
    { "line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "pending" }
  ],
  "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
  "health_plan_id": "OXB-1001",
  "patient_name": "Alex Rivera",
  "practice_name": "Maine Orthopedics",
  "requester_notes": "Low back pain, conservative care completed.",
  "created_at": "2026-11-25T18:00:00Z"
}
```

### ViewRequest

`GET /v1/authorizations/{id}`

`GET /v1/authorizations`

Arguments:

- `id` (path, optional) — when present, return that one request. When absent, return a list.
- `approval_status` (query, optional) — `pending`, `approved`, `denied`, `partial`, or `expired`.
- `patient_id` (query, optional) — a member may only pass their own account id.
- `practice_name` (query, optional) — an officer may only pass their own. The filter matches the requester's practice name.
- `queue` (query, optional) — `unassigned`.
- `assigned_to` (query, optional) — `me`. Reviewer only.
- `limit` (query, optional) — default 50, maximum 200.
- `offset` (query, optional) — default 0.

A filter that would show more than the caller's scope is ignored. Order is `created_at` ascending, then `id`. A request the caller must not see is 404.

Who is in the result:

- `view_own_requests` — requests whose patient id is the caller's account id.
- `view_practice_requests` — requests whose requester's practice name is the caller's.
- `view_queue` and `view_assigned` — pending unassigned requests whose patient is not on this reviewer's list, requests assigned to this reviewer, and requests this reviewer decided.
- `view_all` — every request. 404 only when the id does not exist.

Returns:

- **200** — one request when `id` is set. `{ "requests": [ ... ] }` when it is not. The list omits `events`. While a request is `pending` or `expired`, every procedure `decision` is `pending` and `denial_reason` is absent.
  - **Member** — `id` (`uuid`), `date_of_service` (`date`), `diagnosis` (`text`), `approval_status` (`text`), `procedures` (array of `line_number`, `code`, `code_system`, `units`, `decision`).
  - **Officer** — the member fields, plus `patient_id` (`uuid`, the member's account id), `health_plan_id` (`text`, nullable; the primary plan id when that plan contains the date of service, otherwise null), `patient_name` (`text`, that member's account name), `practice_name` (`text`, the requester's practice name), `requester_notes` (`text`, nullable), `created_at` (`timestamptz`).
  - **Reviewer** — the officer fields, plus `assigned_to` (`uuid`, nullable), `assigned_date` (`timestamptz`, nullable), `last_reviewed_by` (`uuid`, nullable), `last_reviewed_at` (`timestamptz`, nullable), and `denial_reason` (`text`, nullable) on each procedure.
  - **Caller with `view_audit`** — the reviewer fields, and on a single request only, `events` (array), oldest first. Each event has `action` (`text`: `submitted`, `picked_up`, `reassigned`, `decided`, or `expired`), `actor_kind` (`text`: `user` or `system`), `actor_user_id` (`uuid`, nullable; null on the system `expired` step), `at` (`timestamptz`), `assigned_to` (`uuid`, nullable), `outcome` (`text`, nullable; set on `decided`), and on `decided` a `procedures` array of `line_number`, `decision`, and `denial_reason` when the caller also holds `view_denial_reason`. A caller without `view_audit` gets the same request with `events` absent. That is not a 403.
- **401** — `error.code` `session_invalid`, `error.message`.
- **403** — `error.code`, `error.message`. The caller has none of the view permissions.
- **404** — `error.code`, `error.message`. The id is unknown, or the caller is not allowed to know it exists.

Example call. This caller holds `view_audit`, so the single request includes `events`.

```http
GET /v1/authorizations/9c0d1e2f-3333-4444-8555-666677778888 HTTP/1.1
Host: milo.localhost
Authorization: Bearer example-admin-token
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "id": "9c0d1e2f-3333-4444-8555-666677778888",
  "date_of_service": "2026-12-01",
  "diagnosis": "M54.5",
  "approval_status": "partial",
  "procedures": [
    { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "approved", "denial_reason": null },
    { "line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "denied", "denial_reason": "Imaging is not indicated for this diagnosis." }
  ],
  "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
  "health_plan_id": "OXB-1001",
  "patient_name": "Alex Rivera",
  "practice_name": "Maine Orthopedics",
  "requester_notes": "Low back pain, conservative care completed.",
  "created_at": "2026-11-25T18:00:00Z",
  "assigned_to": "2b3c4d5e-6666-4777-8888-999900001111",
  "assigned_date": "2026-11-25T18:10:00Z",
  "last_reviewed_by": "2b3c4d5e-6666-4777-8888-999900001111",
  "last_reviewed_at": "2026-11-25T18:20:00Z",
  "events": [
    {
      "action": "submitted",
      "actor_kind": "user",
      "actor_user_id": "1a2b3c4d-5555-4666-8777-888899990000",
      "at": "2026-11-25T18:00:00Z",
      "assigned_to": null,
      "outcome": null
    },
    {
      "action": "picked_up",
      "actor_kind": "user",
      "actor_user_id": "2b3c4d5e-6666-4777-8888-999900001111",
      "at": "2026-11-25T18:10:00Z",
      "assigned_to": "2b3c4d5e-6666-4777-8888-999900001111",
      "outcome": null
    },
    {
      "action": "decided",
      "actor_kind": "user",
      "actor_user_id": "2b3c4d5e-6666-4777-8888-999900001111",
      "at": "2026-11-25T18:20:00Z",
      "assigned_to": "2b3c4d5e-6666-4777-8888-999900001111",
      "outcome": "partial",
      "procedures": [
        { "line_number": 1, "decision": "approved" },
        { "line_number": 2, "decision": "denied", "denial_reason": "Imaging is not indicated for this diagnosis." }
      ]
    }
  ]
}
```

### UpdateRequest

`POST /v1/authorizations/{id}/actions`

Arguments:

- `id` (path, required) — the request to update.
- `action` (`text`, required) — `pick_up`, `reassign`, or `decide`. A body with a `status` field and no `action` is 400 `invalid_action`. There is no action that sets `expired`. Milo does that itself when the date of service passes.
- `assigned_to` (`uuid`, required for `reassign`) — the reviewer who should hold the request.
- `procedures` (array, required for `decide`) — every procedure on the request, exactly once. Each object has:
  - `line_number` (`int`, required)
  - `decision` (`text`, required) — `approved` or `denied`.
  - `denial_reason` (`text`, required when `decision` is `denied`) — non-blank, at most 2,000 characters. Absent when `decision` is `approved`.

**Pick up.** Permission `pick_up_request`. The request is `pending` and unassigned. The caller is a reviewer, and the patient is not on the caller's list. Two reviewers cannot both win.

```json
{ "action": "pick_up" }
```

**Reassign.** Permission `reassign_request`. The request is `pending`. The target is a reviewer who does not treat this patient. The previous assignee stays in the workflow history.

```json
{ "action": "reassign", "assigned_to": "..." }
```

**Decide.** Permission `decide_request`. The caller is the assigned reviewer. The request is `pending`. On success the request becomes `approved` when every line is approved, `denied` when every line is denied, and `partial` when the lines are mixed. `last_reviewed_by` is the assigned reviewer.

```json
{
  "action": "decide",
  "procedures": [
    { "line_number": 1, "decision": "approved" },
    { "line_number": 2, "decision": "denied", "denial_reason": "Imaging is not indicated for this diagnosis." }
  ]
}
```

Returns:

- **200** — the reviewer and admin projection from [ViewRequest](#viewrequest): `id`, `date_of_service`, `diagnosis`, `approval_status`, `procedures` (`line_number`, `code`, `code_system`, `units`, `decision`, `denial_reason`), `patient_id`, `health_plan_id`, `patient_name`, `practice_name`, `requester_notes`, `created_at`, `assigned_to`, `assigned_date`, `last_reviewed_by`, `last_reviewed_at`. `patient_name` and `practice_name` are read from the member and requester accounts. After `pick_up` or `reassign`, `approval_status` is still `pending` and `assigned_to` is the new reviewer. After `decide`, `approval_status` is `approved`, `denied`, or `partial`, and `last_reviewed_by` is set.
- **400** `invalid_action` — `error.code`, `error.message`. The body has no `action`, or `action` is not one of the three values.
- **403** `treating_conflict` — `error.code`, `error.message`. The caller or the reassign target treats this patient.
- **403** — `error.code`, `error.message`. `decide` when the caller is not the assigned reviewer, or the caller lacks the permission for the action.
- **404** — `error.code`, `error.message`. The request is not visible to the caller.
- **404** `unknown_reviewer` — `error.code`, `error.message`. `assigned_to` is not a reviewer.
- **409** `already_assigned` — `error.code`, `error.message`. `pick_up` lost the race.
- **409** `not_pending` — `error.code`, `error.message`. The request is expired or already decided.
- **422** `decision_invalid` — `error.code`, `error.message`, and `error.issues` (`field`, `code`, `message`) for each missing line, extra line, missing reason, or reason on an approval.
- **401** — `error.code` `session_invalid`, `error.message`.

Example call. The same request as [ViewRequest](#viewrequest), decided by the assigned reviewer.

```http
POST /v1/authorizations/9c0d1e2f-3333-4444-8555-666677778888/actions HTTP/1.1
Host: milo.localhost
Authorization: Bearer example-reviewer-token
Content-Type: application/json

{
  "action": "decide",
  "procedures": [
    { "line_number": 1, "decision": "approved" },
    { "line_number": 2, "decision": "denied", "denial_reason": "Imaging is not indicated for this diagnosis." }
  ]
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "id": "9c0d1e2f-3333-4444-8555-666677778888",
  "date_of_service": "2026-12-01",
  "diagnosis": "M54.5",
  "approval_status": "partial",
  "procedures": [
    { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "approved", "denial_reason": null },
    { "line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "denied", "denial_reason": "Imaging is not indicated for this diagnosis." }
  ],
  "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
  "health_plan_id": "OXB-1001",
  "patient_name": "Alex Rivera",
  "practice_name": "Maine Orthopedics",
  "requester_notes": "Low back pain, conservative care completed.",
  "created_at": "2026-11-25T18:00:00Z",
  "assigned_to": "2b3c4d5e-6666-4777-8888-999900001111",
  "assigned_date": "2026-11-25T18:10:00Z",
  "last_reviewed_by": "2b3c4d5e-6666-4777-8888-999900001111",
  "last_reviewed_at": "2026-11-25T18:20:00Z"
}
```

## Propylon

The UI. Base URL `http://propylon.localhost`.

Propylon exposes no API. The browser sends it an `HttpOnly` session cookie. Propylon keeps the bearer token for that cookie and calls Apollo and Milo.

## Apollo

Identity. Base URL `http://apollo.localhost`.

- [CreateAccount](#createaccount)
- [UpdateAccount](#updateaccount)
- [DeleteAccount](#deleteaccount)
- [SetCoverage](#setcoverage)
- [UpdateCoverage](#updatecoverage)
- [DeleteCoverage](#deletecoverage)
- [DisableAccount](#disableaccount)
- [EnableAccount](#enableaccount)
- [Login](#login)
- [Logout](#logout)
- [GetPermissions](#getpermissions)
- [SetPermissions](#setpermissions)
- [SetTypePermissions](#settypepermissions)
- [Resolve session](#resolve-session)

### CreateAccount

`POST /v1/accounts`

Creates an enabled account. The stored name is trimmed and cannot be blank. The stored email is trimmed and lowercased. The stored user type is `member`, unless an admin sends another type. An officer also needs a practice name and a timezone. Any other type leaves those null. No coverage row is written. The new account id is the patient id a later [SetCoverage](#setcoverage) call uses when the account is a member. A member can log in, with the member permission list, before any coverage row exists.

No `Authorization` header means the caller is registering themselves. An admin's bearer token creates the account in the body and leaves the admin's session as it is. A missing, unknown, revoked, or expired token is **401** `session_invalid` and creates nothing. A disabled admin is **403** `account_disabled`. Any other signed-in caller is **403** `permission_denied`, and the email is not looked up.

`users.email` is unique. `Ada@example.com` and `ada@example.com` are the same address.

Arguments:

- `name` (`text`, required) — display name. Blank after trimming is refused.
- `email` (`text`, required) — the address that will be allowed to log in.
- `user_type` (`text`) — an admin may send this. Omitted means `member`. Blank is refused. A caller who is registering themselves cannot send it. The type has to be a row in `permissions`.
- `practice_name` (`text`) — required when an admin sets `user_type` to `officer`. Must not be sent for another type.
- `timezone` (`text`) — required when an admin sets `user_type` to `officer`. An IANA timezone. Must not be sent for another type.

Returns:

- **201** — `user_id` (`uuid`), `name` (`text`), `email` (`text`, trimmed and lowercased), `user_type` (`text`).
- **400** `invalid_name` — `error.code`, `error.message`.
- **400** `invalid_email` — `error.code`, `error.message`.
- **400** `invalid_user_type` — `error.code`, `error.message`. Unknown type, or a blank type.
- **400** `invalid_practice` — `error.code`, `error.message`. An officer account is missing a practice name.
- **400** `invalid_timezone` — `error.code`, `error.message`. An officer account is missing a timezone, or the timezone is not an IANA name.
- **400** `invalid_account` — `error.code`, `error.message`. The body is not an object, it has an unexpected field, or a practice name or a timezone was sent for a type other than officer.
- **401** `session_invalid` — `error.code`, `error.message`. A token was sent and cannot be used.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **403** `permission_denied` — `error.code`, `error.message`. The caller is signed in and is not an admin.
- **409** `email_already_registered` — `error.code`, `error.message`.

Example call:

```http
POST /v1/accounts HTTP/1.1
Host: apollo.localhost
Content-Type: application/json

{ "name": "Ada Lovelace", "email": "ada@example.com" }
```

Example return:

```http
HTTP/1.1 201 Created
Content-Type: application/json

{
  "user_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
  "name": "Ada Lovelace",
  "email": "ada@example.com",
  "user_type": "member"
}
```

An admin sends the same body with `Authorization: Bearer <admin token>`. To create a reviewer, the admin adds `"user_type": "reviewer"`.

### UpdateAccount

`PATCH /v1/accounts/{user_id}`

The caller is that account, or an admin. Changes the display name, the email, or both. The session stays. A rename writes `users.name` only. Saving the account's own email, after trim and lowercase, changes nothing. A body with neither `name` nor `email` changes nothing either: the account is not written, and the response is the stored name and email. Another account's email is **409** `email_already_registered`. `Ada@example.com` and `ada@example.com` are the same address.

A caller who is neither this account nor an admin is **403** `permission_denied`, and the target is not read. An admin naming an unknown id gets **404** `unknown_user`.

Arguments:

- `user_id` (path, required) — the account to change.
- `name` (`text`) — display name. Blank after trimming is refused. Omitted leaves the stored name.
- `email` (`text`) — login address. The same shape rules as [CreateAccount](#createaccount). Omitted leaves the stored email.

Returns:

- **200** — `user_id` (`uuid`), `name` (`text`), `email` (`text`).
- **400** `invalid_name` — `error.code`, `error.message`.
- **400** `invalid_email` — `error.code`, `error.message`.
- **400** `invalid_account` — `error.code`, `error.message`. The body is not an object, or it has an unexpected field.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **403** `permission_denied` — `error.code`, `error.message`. The caller is neither this account nor an admin.
- **404** `unknown_user` — `error.code`, `error.message`.
- **409** `email_already_registered` — `error.code`, `error.message`.

Example call:

```http
PATCH /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444 HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-session-token
Content-Type: application/json

{ "name": "Ada Byron" }
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "user_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
  "name": "Ada Byron",
  "email": "ada@example.com"
}
```

### DeleteAccount

`DELETE /v1/accounts/{user_id}`

Requires an admin's bearer token. The path may name the caller's own account. Deletes that account. Every coverage row for the account is deleted in the same transaction, before the account. Those coverage deletes are kept only when the account delete commits. An officer or reviewer whose patient list is empty loses that `patients` row in the same transaction.

The account stays, and so does every coverage row, when a request names the account, a workflow row names it, its own patient list is non-empty, or its id is on an officer or reviewer list. A request names the account as `patient_id`, `requester_id`, or `last_reviewed_by`. Apollo does not read `requests`. The database refuses the account delete, and the transaction rolls the coverage deletes back with it.

Arguments:

- `user_id` (path, required) — the account to delete.

Returns:

- **204** — empty body.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller is not an admin.
- **404** — `error.code`, `error.message`. Unknown `user_id`.
- **409** `account_in_use` — `error.code`, `error.message`. A request or a workflow row names the account, its own patient list is non-empty, or its id is on an officer or reviewer list. Nothing is deleted, including coverage.

Example call:

```http
DELETE /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444 HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
```

Example return:

```http
HTTP/1.1 204 No Content
```

### SetCoverage

`PUT /v1/accounts/{user_id}/coverage`

The caller is that member, or an admin. Writes one plan for that member. The path id is the patient id. The body has no patient id and no coverage id. The plan is identified by `health_plan_id`. The first call for that plan id inserts the row and returns **201**. A later call replaces that same row and returns **200**. Other plans for the member stay. Both return the stored plan.

The plan name, plan id, start, and end are required. `coverage_end` is on or after `coverage_start`. A missing or null end, an end before the start, or a blank name, plan id, or rules text is **400** `invalid_coverage`. A plan id already stored on another row is **409** `plan_id_already_registered`. Saving this row's own plan id is the update.

`is_primary` may be sent. `true` makes this plan the primary and clears the previous primary in the same write. Omitted or `false` leaves the current primary in place, except when this insert is the member's only plan: that row is stored as primary.

A caller who is neither this account nor an admin is **403** `permission_denied`, and the target is not read. The account itself is refused the same way when it is not a member. An admin naming an unknown id gets **404** `unknown_user`. An admin naming an account that is not a member gets **409** `coverage_member`.

Arguments:

- `user_id` (path, required) — the member whose plan this is.
- `health_plan_name` (`text`, required) — trimmed and non-empty.
- `health_plan_id` (`text`, required) — trimmed and non-empty. Unique across coverage rows.
- `coverage_start` (`date`, required) — `YYYY-MM-DD`.
- `coverage_end` (`date`, required) — `YYYY-MM-DD`, on or after `coverage_start`.
- `coverage_rules` (`text`, optional) — rules, scope, and restrictions. Omitted or null stores null. Blank is refused.
- `is_primary` (`boolean`, optional) — `true` makes this plan the primary. Omitted means the same as `false`, except for the member's only plan.

Returns:

- **201** — the row was inserted. `coverage_id` (`uuid`), `patient_id` (`uuid`), `health_plan_name` (`text`), `health_plan_id` (`text`), `coverage_start` (`date`), `coverage_end` (`date`), `coverage_rules` (`text`, nullable), `is_primary` (`boolean`).
- **200** — the existing row for that plan id was replaced. The same body as **201**.
- **400** `invalid_coverage` — `error.code`, `error.message`.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **403** `permission_denied` — `error.code`, `error.message`. The caller is neither this member nor an admin.
- **404** `unknown_user` — `error.code`, `error.message`.
- **409** `coverage_member` — `error.code`, `error.message`. The account is not a member.
- **409** `plan_id_already_registered` — `error.code`, `error.message`.

Example call:

```http
PUT /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444/coverage HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-session-token
Content-Type: application/json

{
  "health_plan_name": "Oxbridge PPO",
  "health_plan_id": "OXB-1005",
  "coverage_start": "2026-01-01",
  "coverage_end": "2028-12-31",
  "coverage_rules": "Office visits and imaging require prior authorization.",
  "is_primary": true
}
```

Example return:

```http
HTTP/1.1 201 Created
Content-Type: application/json

{
  "coverage_id": "a11ce000-1111-4222-8333-444455556601",
  "patient_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
  "health_plan_name": "Oxbridge PPO",
  "health_plan_id": "OXB-1005",
  "coverage_start": "2026-01-01",
  "coverage_end": "2028-12-31",
  "coverage_rules": "Office visits and imaging require prior authorization.",
  "is_primary": true
}
```

### UpdateCoverage

`PATCH /v1/accounts/{user_id}/coverage/{coverage_id}`

The caller is that member, or an admin. Changes one existing plan. The call does not insert a row. Only the fields present in the body are written. A field that is omitted stays as stored. A body with none of the coverage fields writes nothing and returns the stored row.

`is_primary` true makes this plan the primary and clears the previous primary in the same write. The plan's `coverage_end`, after any end date in this body, must be today or later in UTC. An earlier end is **409** `coverage_ended`, and the current primary stays. Sending `false` for the member's only plan does not stick: that row stays primary. Sending `false` for the primary while another plan exists is **409** `primary_coverage`.

A missing or null end, an end before the start, or a blank name, plan id, or rules text is **400** `invalid_coverage`. The start and end are checked together with the stored value of whichever date was omitted. A plan id already stored on another row is **409** `plan_id_already_registered`. Saving this row's own plan id changes nothing.

A caller who is neither this account nor an admin is **403** `permission_denied`, and the target is not read. The account itself is refused the same way when it is not a member. An admin naming an unknown account gets **404** `unknown_user`. A coverage id that is not one of that member's rows is **404** `coverage_not_found`.

Arguments:

- `user_id` (path, required) — the member who owns the plan.
- `coverage_id` (path, required) — the plan row to change.
- `health_plan_name` (`text`) — trimmed and non-empty.
- `health_plan_id` (`text`) — trimmed and non-empty. Unique across coverage rows.
- `coverage_start` (`date`) — `YYYY-MM-DD`.
- `coverage_end` (`date`) — `YYYY-MM-DD`, on or after the start.
- `coverage_rules` (`text`, nullable) — rules, scope, and restrictions. Null clears them. Blank is refused.
- `is_primary` (`boolean`) — `true` makes this plan the primary.

Returns:

- **200** — the stored row. `coverage_id` (`uuid`), `patient_id` (`uuid`), `health_plan_name` (`text`), `health_plan_id` (`text`), `coverage_start` (`date`), `coverage_end` (`date`), `coverage_rules` (`text`, nullable), `is_primary` (`boolean`).
- **400** `invalid_coverage` — `error.code`, `error.message`.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **403** `permission_denied` — `error.code`, `error.message`. The caller is neither this member nor an admin.
- **404** `unknown_user` — `error.code`, `error.message`.
- **404** `coverage_not_found` — `error.code`, `error.message`.
- **409** `coverage_member` — `error.code`, `error.message`. The account is not a member.
- **409** `plan_id_already_registered` — `error.code`, `error.message`.
- **409** `coverage_ended` — `error.code`, `error.message`. `is_primary` is true, this plan is not the primary, and its end date is before today in UTC.
- **409** `primary_coverage` — `error.code`, `error.message`. This plan is primary, another plan exists, and the body sets `is_primary` to `false`.

Example call. This makes an existing plan the primary and leaves its dates and rules as stored.

```http
PATCH /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444/coverage/a11ce000-1111-4222-8333-444455556601 HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-session-token
Content-Type: application/json

{ "is_primary": true }
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "coverage_id": "a11ce000-1111-4222-8333-444455556601",
  "patient_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
  "health_plan_name": "Oxbridge PPO",
  "health_plan_id": "OXB-1005",
  "coverage_start": "2026-01-01",
  "coverage_end": "2028-12-31",
  "coverage_rules": "Office visits and imaging require prior authorization.",
  "is_primary": true
}
```

### DeleteCoverage

`DELETE /v1/accounts/{user_id}/coverage/{coverage_id}`

The caller is that member, or an admin. Deletes that one plan and leaves the account and the member's other plans. A request that names the member stays. An officer or reviewer list that contains the member keeps that id. The next save of such a list needs at least one coverage row for that member, or that id taken off the list.

Deleting the primary plan while another plan exists is **409** `primary_coverage`. The caller first marks another plan as primary with [UpdateCoverage](#updatecoverage), then deletes this one. Deleting the member's only plan leaves the member with no coverage. Deleting a plan that is not primary leaves the current primary in place.

A caller who is neither this account nor an admin is **403** `permission_denied`, and the target is not read. The account itself is refused the same way when it is not a member. An admin naming an unknown account gets **404** `unknown_user`. A coverage id that is not one of that member's rows is **404** `coverage_not_found`.

Arguments:

- `user_id` (path, required) — the member who owns the plan.
- `coverage_id` (path, required) — the plan row to remove.

Returns:

- **204** — empty body.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **403** `permission_denied` — `error.code`, `error.message`. The caller is neither this account nor an admin.
- **404** `unknown_user` — `error.code`, `error.message`.
- **404** `coverage_not_found` — `error.code`, `error.message`.
- **409** `primary_coverage` — `error.code`, `error.message`. This plan is primary and another plan exists.

Example call:

```http
DELETE /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444/coverage/a11ce000-1111-4222-8333-444455556601 HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-session-token
```

Example return:

```http
HTTP/1.1 204 No Content
```

### DisableAccount

`POST /v1/accounts/{user_id}/disable`

Requires an admin's bearer token. The path may name the caller's own account. Sets `disabled_at` and revokes the current session. The `users` row stays. Login fails, and any Apollo call that presents that account's bearer token fails, until an admin enables the account. A disabled account is enabled by a different admin, because its own session is no longer usable. Disabling an account that is already disabled leaves the row as it is.

Arguments:

- `user_id` (path, required) — the account to disable.

Returns:

- **204** — empty body.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller is not an admin.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **404** — `error.code`, `error.message`. Unknown `user_id`.

Example call:

```http
POST /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444/disable HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
```

Example return:

```http
HTTP/1.1 204 No Content
```

### EnableAccount

`POST /v1/accounts/{user_id}/enable`

Requires an admin's bearer token. Clears `disabled_at`. The account can log in again. This call does not issue a session, and the session revoked by Disable stays revoked. Enabling an account that is already enabled leaves the row as it is.

Arguments:

- `user_id` (path, required) — the account to enable.

Returns:

- **204** — empty body.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller is not an admin.
- **403** `account_disabled` — `error.code`, `error.message`. The caller's own account is disabled.
- **404** — `error.code`, `error.message`. Unknown `user_id`.

Example call:

```http
POST /v1/accounts/5e6f7081-9999-4aaa-8bbb-222233334444/enable HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
```

Example return:

```http
HTTP/1.1 204 No Content
```

### Login

`POST /v1/sessions`

Unauthenticated. Succeeds when the email matches an enabled user. A new account is a member. Fails when the email is unknown. A disabled account fails and does not replace the session. A new login replaces the previous token, so an account has one session. The token lasts 12 hours. The database stores only its hash.

Arguments:

- `email` (`text`, required) — must already be in `users`.

Returns:

- **200** — `token` (`text`), `user_id` (`uuid`), `user_type` (`text`), `permissions` (`text[]`), `expires_at` (`timestamptz`). A member's `permissions` is the member list.
- **401** `unknown_email` — `error.code`, `error.message`.
- **403** `account_disabled` — `error.code`, `error.message`. The account is disabled.

Example call. This account was just created, so it is a member.

```http
POST /v1/sessions HTTP/1.1
Host: apollo.localhost
Content-Type: application/json

{ "email": "ada@example.com" }
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "token": "example-session-token",
  "user_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
  "user_type": "member",
  "permissions": ["view_own_requests"],
  "expires_at": "2026-11-26T06:00:00Z"
}
```

### Logout

`DELETE /v1/sessions/current`

Requires the bearer token. Sets `session_revoked_at` on that user.

Arguments:

- None. The bearer token identifies the session.

Returns:

- **204** — empty body.
- **401** `session_invalid` — `error.code`, `error.message`.

Example call:

```http
DELETE /v1/sessions/current HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-session-token
```

Example return:

```http
HTTP/1.1 204 No Content
```

### GetPermissions

`GET /v1/users/{user_id}/permissions`

The caller is that user, or holds `manage_permissions`.

Arguments:

- `user_id` (path, required) — the account to read.

Returns:

- **200** — `user_id` (`uuid`), `name` (`text`), `email` (`text`), `user_type` (`text`), `permissions` (`text[]`), `practice_name` (`text`, nullable), `timezone` (`text`, nullable), `patient_ids` (`uuid[]`). For a member, `user_id` is the patient id. `patient_ids` lists member account ids.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller is neither this user nor a holder of `manage_permissions`.
- **404** — `error.code`, `error.message`. Unknown `user_id`.

Example call:

```http
GET /v1/users/1a2b3c4d-5555-4666-8777-888899990000/permissions HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "user_id": "1a2b3c4d-5555-4666-8777-888899990000",
  "name": "Maine Orthopedics",
  "email": "office-maine@example.com",
  "user_type": "officer",
  "permissions": ["submit_request", "view_practice_requests", "view_clinical_note"],
  "practice_name": "Maine Orthopedics",
  "timezone": "America/New_York",
  "patient_ids": [
    "6b9f1c2a-1111-4222-8333-444455556666",
    "7c0e2d3b-2222-4333-8444-555566667777"
  ]
}
```

### SetPermissions

`PUT /v1/users/{user_id}/permissions`

Permission: `manage_permissions`. Sets this user's type and the links that type requires. The permission list itself comes from the `permissions` row for the type, not from this body. Name and email are changed with [UpdateAccount](#updateaccount), not here. A member has no practice name, timezone, or patient list: the member's account id is the patient id. A member who has a coverage row stays a member. Each patient id is a member account that already has at least one coverage row.

Arguments:

- `user_id` (path, required) — the account to update.
- `user_type` (`text`, required) — `member`, `officer`, `reviewer`, or `admin`.
- `practice_name` (`text`, required for `officer`) — must not be sent for the other types.
- `timezone` (`text`, required for `officer`) — an IANA timezone. Must not be sent for the other types.
- `patient_ids` (`uuid[]`, required for `officer` and `reviewer`) — member account ids. For an officer, members this office may submit for. For a reviewer, members they treat. Empty when a reviewer treats nobody. Must not be sent for `member` or `admin`. Each id already has at least one coverage row.

Returns:

- **200** — the [GetPermissions](#getpermissions) body: `user_id`, `name`, `email`, `user_type`, `permissions`, `practice_name`, `timezone`, `patient_ids`.
- **400** `invalid_permissions` — `error.code`, `error.message`. Unknown type, or the links do not match the type.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller lacks `manage_permissions`.
- **404** — `error.code`, `error.message`. Unknown user, or a patient id that does not exist.
- **409** `account_in_use` — `error.code`, `error.message`. This member has a coverage row, so the type stays `member`. A patient id with no coverage row also leaves the list unsaved.

Example call:

```http
PUT /v1/users/1a2b3c4d-5555-4666-8777-888899990000/permissions HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
Content-Type: application/json

{
  "user_type": "officer",
  "practice_name": "Maine Orthopedics",
  "timezone": "America/New_York",
  "patient_ids": [
    "6b9f1c2a-1111-4222-8333-444455556666",
    "7c0e2d3b-2222-4333-8444-555566667777"
  ]
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "user_id": "1a2b3c4d-5555-4666-8777-888899990000",
  "name": "Maine Orthopedics",
  "email": "office-maine@example.com",
  "user_type": "officer",
  "permissions": ["submit_request", "view_practice_requests", "view_clinical_note"],
  "practice_name": "Maine Orthopedics",
  "timezone": "America/New_York",
  "patient_ids": [
    "6b9f1c2a-1111-4222-8333-444455556666",
    "7c0e2d3b-2222-4333-8444-555566667777"
  ]
}
```

### SetTypePermissions

`PUT /v1/user-types/{user_type}/permissions`

Permission: `manage_permissions`. Replaces the shared permission list for that type. Every user of the type sees the new list on the next request.

Arguments:

- `user_type` (path, required) — `member`, `officer`, `reviewer`, or `admin`.
- `permissions` (`text[]`, required) — the permission codes that replace the current list.

Returns:

- **200** — `user_type` (`text`), `permissions` (`text[]`).
- **400** `invalid_permissions` — `error.code`, `error.message`. Unknown type or unknown permission code.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller lacks `manage_permissions`.

Example call:

```http
PUT /v1/user-types/officer/permissions HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
Content-Type: application/json

{
  "permissions": ["submit_request", "view_practice_requests", "view_clinical_note"]
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "user_type": "officer",
  "permissions": ["submit_request", "view_practice_requests", "view_clinical_note"]
}
```

### Resolve session

`GET /v1/sessions/current`

Internal. Propylon and Milo call it with the end-user bearer token. A disabled account is `403` `account_disabled`, including when Disable has also revoked the session.

Arguments:

- None. The bearer token identifies the session.

Returns:

- **200** — the [GetPermissions](#getpermissions) body: `user_id`, `name`, `email`, `user_type`, `permissions`, `practice_name`, `timezone`, `patient_ids`.
- **401** `session_invalid` — `error.code`, `error.message`. The token is unknown or past `token_expires_at`, or it is revoked and the account can log in.
- **403** `account_disabled` — `error.code`, `error.message`. The account is disabled. Disable's revocation uses this code until the account is enabled.

Example call:

```http
GET /v1/sessions/current HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-officer-token
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "user_id": "1a2b3c4d-5555-4666-8777-888899990000",
  "name": "Maine Orthopedics",
  "email": "office-maine@example.com",
  "user_type": "officer",
  "permissions": ["submit_request", "view_practice_requests", "view_clinical_note"],
  "practice_name": "Maine Orthopedics",
  "timezone": "America/New_York",
  "patient_ids": [
    "6b9f1c2a-1111-4222-8333-444455556666",
    "7c0e2d3b-2222-4333-8444-555566667777"
  ]
}
```

## Gaia

Storage. Base URL `http://gaia:8080`, reachable only inside the cluster. No ingress.

Caller headers: `Authorization: Bearer <service-token>` and `X-Actor-Service: apollo` or `X-Actor-Service: milo`. The token selects the database role. `DeleteRows` removes a `patients`, `users`, or `patient_health_coverage` row for Apollo. Requests and workflow rows cannot be deleted. Filter values are query parameters, never concatenated into SQL text.

Filter operators: `eq`, `neq`, `lt`, `lte`, `gt`, `gte`, `in`, `is_null`, `is_not_null`.

- [SelectRows](#selectrows)
- [InsertRows](#insertrows)
- [UpdateRows](#updaterows)
- [DeleteRows](#deleterows)
- [ExecuteTransaction](#executetransaction)

Refusals, 400 `gaia_rejected` unless noted:

- Unknown table, column, or operator.
- A write to a column marked append-only.
- `request_workflows.steps` replaced by an array that does not start with the previous steps — 409 `constraint_violation`.
- `require_count` not met — 409, and a transaction rolls back.
- A database constraint failure — 409 `constraint_violation`, with the constraint name and no row contents.
- Service token missing or not matching `X-Actor-Service` — 401.

### SelectRows

`POST /v1/rows/select`

Arguments:

- `table` (`text`, required) — an allowlisted table name.
- `columns` (`text[]`, required) — columns to return. Each must be allowlisted for the caller's role.
- `filters` (array, optional) — each object has `column` (`text`), `op` (`text`), and `value` (omitted for `is_null` and `is_not_null`).
- `order_by` (array, optional) — each object has `column` (`text`) and `dir` (`text`, `asc` or `desc`).
- `limit` (`int`, required) — at most 500.
- `offset` (`int`, optional) — default 0.

Returns:

- **200** — `rows` (array). Each object has only the requested columns, in the requested order, after `offset`, at most `limit` rows.
- **400** `gaia_rejected` — `error.code`, `error.message`. Unknown table, column, or operator.
- **401** — `error.code`, `error.message`. The service token is missing or does not match `X-Actor-Service`.

Example call:

```http
POST /v1/rows/select HTTP/1.1
Host: gaia:8080
Authorization: Bearer example-milo-service-token
Content-Type: application/json
X-Actor-Service: milo

{
  "table": "requests",
  "columns": ["id", "approval_status", "patient_id"],
  "filters": [{ "column": "approval_status", "op": "eq", "value": "pending" }],
  "order_by": [{ "column": "created_at", "dir": "asc" }],
  "limit": 50,
  "offset": 0
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "rows": [
    {
      "id": "9c0d1e2f-3333-4444-8555-666677778888",
      "approval_status": "pending",
      "patient_id": "6b9f1c2a-1111-4222-8333-444455556666"
    }
  ]
}
```

### InsertRows

`POST /v1/rows/insert`

Arguments:

- `table` (`text`, required) — an allowlisted table name.
- `rows` (array, required) — objects whose keys are allowlisted columns.

Column defaults and database constraints apply.

Returns:

- **200** — `rows` (array). Each object is an inserted row, including database defaults.
- **400** `gaia_rejected` — `error.code`, `error.message`. Unknown table or column, or a write to an append-only column.
- **401** — `error.code`, `error.message`. The service token is missing or does not match `X-Actor-Service`.
- **409** `constraint_violation` — `error.code`, `error.message`, `error.constraint` (the constraint name). No row contents.

Example call:

```http
POST /v1/rows/insert HTTP/1.1
Host: gaia:8080
Authorization: Bearer example-milo-service-token
Content-Type: application/json
X-Actor-Service: milo

{
  "table": "requests",
  "rows": [
    {
      "id": "9c0d1e2f-3333-4444-8555-666677778888",
      "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
      "requester_id": "1a2b3c4d-5555-4666-8777-888899990000",
      "procedures": [
        { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": null },
        { "line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": null }
      ],
      "diagnosis": "M54.5",
      "date_of_service": "2026-12-01",
      "requester_notes": "Low back pain, conservative care completed.",
      "approval_status": "pending",
      "idempotency_key": "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d"
    }
  ]
}
```

Example return. `created_at` and `updated_at` are database defaults.

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "rows": [
    {
      "id": "9c0d1e2f-3333-4444-8555-666677778888",
      "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
      "requester_id": "1a2b3c4d-5555-4666-8777-888899990000",
      "procedures": [
        { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": null },
        { "line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": null }
      ],
      "diagnosis": "M54.5",
      "date_of_service": "2026-12-01",
      "requester_notes": "Low back pain, conservative care completed.",
      "approval_status": "pending",
      "last_reviewed_by": null,
      "last_reviewed_at": null,
      "idempotency_key": "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d",
      "created_at": "2026-11-25T18:00:00Z",
      "updated_at": "2026-11-25T18:00:00Z"
    }
  ]
}
```

### UpdateRows

`POST /v1/rows/update`

Arguments:

- `table` (`text`, required) — an allowlisted table name.
- `filters` (array, required) — same shape as [SelectRows](#selectrows) filters. They choose the rows to update.
- `set` (object, required) — column names and new values. Cannot name a primary key or a column absent from the allowlist.
- `require_count` (`int`, optional) — when present, the number of updated rows must equal it. A mismatch updates nothing and returns 409 `row_count_mismatch`. Pickup uses `require_count: 1`.

Without `require_count`, the matched rows are updated and the count is returned.

Returns:

- **200** — `count` (`int`), the number of rows updated.
- **400** `gaia_rejected` — `error.code`, `error.message`. Unknown table or column, a primary key in `set`, or a write to an append-only column.
- **401** — `error.code`, `error.message`. The service token is missing or does not match `X-Actor-Service`.
- **409** `row_count_mismatch` — `error.code`, `error.message`. `require_count` was set and the matched count differed. Nothing was updated.
- **409** `constraint_violation` — `error.code`, `error.message`, `error.constraint`. Includes a `request_workflows.steps` array that does not start with the previous steps. Nothing was updated.

Example call. Pickup wins only when the request is still unassigned.

```http
POST /v1/rows/update HTTP/1.1
Host: gaia:8080
Authorization: Bearer example-milo-service-token
Content-Type: application/json
X-Actor-Service: milo

{
  "table": "request_workflows",
  "filters": [
    { "column": "request_id", "op": "eq", "value": "9c0d1e2f-3333-4444-8555-666677778888" },
    { "column": "assigned_to", "op": "is_null" }
  ],
  "set": {
    "assigned_to": "2b3c4d5e-6666-4777-8888-999900001111",
    "assigned_date": "2026-11-25T18:10:00Z"
  },
  "require_count": 1
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{ "count": 1 }
```

### DeleteRows

`POST /v1/rows/delete`

Apollo only. Deletes `patients`, `users`, or `patient_health_coverage` rows chosen by filters. A request, a workflow row, or a permission list cannot be deleted. Only an admin may delete a `users` row; Apollo checks the session before it calls this. A `users` row that a request or a workflow row names, whose own patient list is non-empty, or whose id is on another patient list, is refused by the database. [DeleteAccount](#deleteaccount) deletes every coverage row for the account and then the account in one transaction, so a refused account delete leaves every coverage row.

Arguments:

- `table` (`text`, required) — `patients`, `users`, or `patient_health_coverage`.
- `filters` (array, required) — same shape as [SelectRows](#selectrows) filters. At least one filter is required.
- `require_count` (`int`, optional) — when present, the number of deleted rows must equal it. A mismatch deletes nothing and returns 409 `row_count_mismatch`.

Returns:

- **200** — `count` (`int`), the number of rows deleted.
- **400** `gaia_rejected` — `error.code`, `error.message`. Unknown table or column, or a table this service may not delete.
- **401** — `error.code`, `error.message`. The service token is missing or does not match `X-Actor-Service`.
- **409** `row_count_mismatch` — `error.code`, `error.message`. `require_count` was set and the matched count differed. Nothing was deleted.
- **409** `constraint_violation` — `error.code`, `error.message`, `error.constraint`. Nothing was deleted.

Example call. Removing the Hawaii patient list.

```http
POST /v1/rows/delete HTTP/1.1
Host: gaia:8080
Authorization: Bearer example-apollo-service-token
Content-Type: application/json
X-Actor-Service: apollo

{
  "table": "patients",
  "filters": [
    { "column": "doctor_id", "op": "eq", "value": "8d7c6b5a-4444-4555-8666-777788889999" }
  ],
  "require_count": 1
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{ "count": 1 }
```

### ExecuteTransaction

`POST /v1/transactions`

Arguments:

- `operations` (array, required) — each object has `op` (`text`, required: `select`, `insert`, `update`, or `delete`) and the arguments of that operation. The operations run in order in one database transaction. A constraint failure or a `require_count` mismatch rolls the whole transaction back. The response is the per-operation results in order.

[SubmitRequest](#submitrequest), a `decide` [UpdateRequest](#updaterequest), [SetPermissions](#setpermissions), [DeleteAccount](#deleteaccount), and expiry use this call. [DeleteAccount](#deleteaccount) deletes every coverage row for the account, then an empty patient list, then the account. A refused account delete rolls the coverage deletes back.

Returns:

- **200** — `results` (array), one entry per operation, in order. A `select` entry is `{ "rows": [ ... ] }`. An `insert` entry is `{ "rows": [ ... ] }`. An `update` entry is `{ "count": n }`.
- **400** `gaia_rejected` — `error.code`, `error.message`. The same refusals as the single-operation calls. Nothing is committed.
- **401** — `error.code`, `error.message`. The service token is missing or does not match `X-Actor-Service`.
- **409** `row_count_mismatch` or `constraint_violation` — `error.code`, `error.message`, and `error.constraint` when a constraint failed. The whole transaction is rolled back.

Example call. [SubmitRequest](#submitrequest) writes the request and its first workflow step together.

```http
POST /v1/transactions HTTP/1.1
Host: gaia:8080
Authorization: Bearer example-milo-service-token
Content-Type: application/json
X-Actor-Service: milo

{
  "operations": [
    {
      "op": "insert",
      "table": "requests",
      "rows": [
        {
          "id": "9c0d1e2f-3333-4444-8555-666677778888",
          "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
          "requester_id": "1a2b3c4d-5555-4666-8777-888899990000",
          "procedures": [
            { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": null }
          ],
          "diagnosis": "M54.5",
          "date_of_service": "2026-12-01",
          "approval_status": "pending",
          "idempotency_key": "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d"
        }
      ]
    },
    {
      "op": "insert",
      "table": "request_workflows",
      "rows": [
        {
          "request_id": "9c0d1e2f-3333-4444-8555-666677778888",
          "steps": [
            {
              "action": "submitted",
              "actor_kind": "user",
              "actor_user_id": "1a2b3c4d-5555-4666-8777-888899990000",
              "at": "2026-11-25T18:00:00Z",
              "assigned_to": null,
              "outcome": null
            }
          ]
        }
      ]
    }
  ]
}
```

Example return:

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "results": [
    {
      "rows": [
        {
          "id": "9c0d1e2f-3333-4444-8555-666677778888",
          "patient_id": "6b9f1c2a-1111-4222-8333-444455556666",
          "requester_id": "1a2b3c4d-5555-4666-8777-888899990000",
          "procedures": [
            { "line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": null }
          ],
          "diagnosis": "M54.5",
          "date_of_service": "2026-12-01",
          "requester_notes": null,
          "approval_status": "pending",
          "last_reviewed_by": null,
          "last_reviewed_at": null,
          "idempotency_key": "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d",
          "created_at": "2026-11-25T18:00:00Z",
          "updated_at": "2026-11-25T18:00:00Z"
        }
      ]
    },
    {
      "rows": [
        {
          "request_id": "9c0d1e2f-3333-4444-8555-666677778888",
          "assigned_to": null,
          "assigned_date": null,
          "outcome": null,
          "reviewer_notes": null,
          "steps": [
            {
              "action": "submitted",
              "actor_kind": "user",
              "actor_user_id": "1a2b3c4d-5555-4666-8777-888899990000",
              "at": "2026-11-25T18:00:00Z",
              "assigned_to": null,
              "outcome": null
            }
          ]
        }
      ]
    }
  ]
}
```
