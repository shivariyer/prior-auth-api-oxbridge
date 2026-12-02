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
  - `health_plan_id` (`text`)
  - `patient_name` (`text`) — the member's account name.
  - `practice_name` (`text`) — the requester's practice name.
  - `requester_notes` (`text`, nullable)
  - `created_at` (`timestamptz`)
- **422** `submission_invalid` — `error.code`, `error.message`, and `error.issues`. Each issue has `field`, `code`, and `message`. Every applicable code is included:
  - `patient_not_linked` — the patient is not on this office's list.
  - `coverage_inactive` — coverage does not cover the date of service.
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
  - **Officer** — the member fields, plus `patient_id` (`uuid`, the member's account id), `health_plan_id` (`text`), `patient_name` (`text`, that member's account name), `practice_name` (`text`, the requester's practice name), `requester_notes` (`text`, nullable), `created_at` (`timestamptz`).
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
- [DeleteAccount](#deleteaccount)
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

Unauthenticated. Creates an enabled user with no user type and no patient list. Email is trimmed and lowercased.

Arguments:

- `email` (`text`, required) — the address that will be allowed to log in.

Returns:

- **201** — `user_id` (`uuid`), `email` (`text`, trimmed and lowercased).
- **400** `invalid_email` — `error.code`, `error.message`.
- **409** `email_already_registered` — `error.code`, `error.message`.

Example call:

```http
POST /v1/accounts HTTP/1.1
Host: apollo.localhost
Content-Type: application/json

{ "email": "ada@example.com" }
```

Example return:

```http
HTTP/1.1 201 Created
Content-Type: application/json

{
  "user_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
  "email": "ada@example.com"
}
```

### DeleteAccount

`DELETE /v1/accounts/{user_id}`

Requires an admin's bearer token. The path may name the caller's own account. Deletes that account. An officer or reviewer whose patient list is empty loses that `patients` row in the same transaction. An account named by a request or a workflow row stays. An account whose patient list is non-empty stays too, and so does that list. A member who still has a coverage row stays, because that row references the account.

Arguments:

- `user_id` (path, required) — the account to delete.

Returns:

- **204** — empty body.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller is not an admin.
- **404** — `error.code`, `error.message`. Unknown `user_id`.
- **409** `account_in_use` — `error.code`, `error.message`. The account is named by a request or a workflow row, its patient list is non-empty, or the member still has a coverage row. Nothing is deleted.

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

Unauthenticated. Succeeds when the email matches an enabled user, including a user with no user type. Fails when the email is unknown. A disabled account fails and does not replace the session. A new login replaces the previous token, so an account has one session. The token lasts 12 hours. The database stores only its hash.

Arguments:

- `email` (`text`, required) — must already be in `users`.

`user_type` is null, and `permissions` is empty, until an admin sets the type.

Returns:

- **200** — `token` (`text`), `user_id` (`uuid`), `user_type` (`text`, nullable), `permissions` (`text[]`), `expires_at` (`timestamptz`).
- **401** `unknown_email` — `error.code`, `error.message`.
- **403** `account_disabled` — `error.code`, `error.message`. The account is disabled.

Example call. This account has no user type yet.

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
  "user_type": null,
  "permissions": [],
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

- **200** — `user_id` (`uuid`), `name` (`text`, nullable), `email` (`text`), `user_type` (`text`, nullable), `permissions` (`text[]`), `practice_name` (`text`, nullable), `timezone` (`text`, nullable), `patient_ids` (`uuid[]`). For a member, `user_id` is the patient id. `patient_ids` lists member account ids.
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

Permission: `manage_permissions`. Sets this user's type and the links that type requires. The permission list itself comes from the `permissions` row for the type, not from this body. A member has no practice name, timezone, or patient list: the member's account id is the patient id. A member who has a coverage row stays a member.

Arguments:

- `user_id` (path, required) — the account to update.
- `user_type` (`text`, required) — `member`, `officer`, `reviewer`, or `admin`.
- `name` (`text`, required for `admin`, optional otherwise) — display name.
- `practice_name` (`text`, required for `officer`) — must not be sent for the other types.
- `timezone` (`text`, required for `officer`) — an IANA timezone. Must not be sent for the other types.
- `patient_ids` (`uuid[]`, required for `officer` and `reviewer`) — member account ids. For an officer, members this office may submit for. For a reviewer, members they treat. Empty when a reviewer treats nobody. Must not be sent for `member` or `admin`.

Returns:

- **200** — the [GetPermissions](#getpermissions) body: `user_id`, `name`, `email`, `user_type`, `permissions`, `practice_name`, `timezone`, `patient_ids`.
- **400** `invalid_permissions` — `error.code`, `error.message`. Unknown type, or the links do not match the type.
- **401** `session_invalid` — `error.code`, `error.message`.
- **403** — `error.code`, `error.message`. The caller lacks `manage_permissions`.
- **404** — `error.code`, `error.message`. Unknown user, or a patient id that does not exist.
- **409** `account_in_use` — `error.code`, `error.message`. This member has a coverage row, so the type stays `member`.

Example call:

```http
PUT /v1/users/1a2b3c4d-5555-4666-8777-888899990000/permissions HTTP/1.1
Host: apollo.localhost
Authorization: Bearer example-admin-token
Content-Type: application/json

{
  "user_type": "officer",
  "name": "Maine Orthopedics",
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

Caller headers: `Authorization: Bearer <service-token>` and `X-Actor-Service: apollo` or `X-Actor-Service: milo`. The token selects the database role. `DeleteRows` removes a `patients` or `users` row for Apollo. No other table can be deleted. Filter values are query parameters, never concatenated into SQL text.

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

Apollo only. Deletes `patients` or `users` rows chosen by filters. A request, workflow row, permission list, or coverage row cannot be deleted. Only an admin may delete a `users` row; Apollo checks the session before it calls this. A `users` row that still has a patient list, a coverage row, or that a request or workflow row names, is refused by the database.

Arguments:

- `table` (`text`, required) — `patients` or `users`.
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

[SubmitRequest](#submitrequest), a `decide` [UpdateRequest](#updaterequest), [SetPermissions](#setpermissions), [DeleteAccount](#deleteaccount), and expiry use this call.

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
