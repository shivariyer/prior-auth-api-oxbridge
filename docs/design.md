# Prior authorization system — design

This document is the design for the Oxbridge utilization-management prior authorization system. It is the source of truth for the build. No application code is implied to exist yet.

Words in bold on first use in a section are defined in [GLOSSARY.md](../GLOSSARY.md). "Authorization" alone is ambiguous in this system, because it also means access control. This document says **authorization request** for the clinical workflow and **permission** for access control. Apollo covers login and permissions. Acropolis covers the clinical workflow.

## 1. What we are building

A provider office asks the plan, before the procedure happens, whether specific planned procedures will be covered for a member. Reviewers decide each procedure. Members, offices, reviewers, and operations admins see different slices of the same request. Every step is reconstructable later: who did what, and when.

Four application services run as containers on a local [kind](https://kind.sigs.k8s.io/) cluster, installed with Helm, with images built by the local Docker engine:

| Service | Name | Responsibility |
| --- | --- | --- |
| Prior authorization | Acropolis | Accept submissions, run the queue, record decisions, redact by permission, write the audit trail. |
| UI | Propylon | Browser screens for the four groups. A client of Apollo and Acropolis. |
| Identity | Apollo | Create an account, log in, log out, read and replace permissions. |
| Storage | Gaia | The only service that talks to PostgreSQL. |

PostgreSQL is infrastructure inside the cluster, not a fifth application.

Partners call Acropolis directly. Propylon is another client of that same API. Field hiding is done in Acropolis, so a partner cannot see clinical notes or denial reasons by skipping Propylon.

### In scope

- Submit an authorization request and get every filing error back in one response.
- Queue, exclusive pickup, admin reassignment, and a single final decision covering every procedure line.
- Role-specific reads.
- Email login, sessions, and a permissions table.
- An append-only audit trail that makes an approval with no reviewer impossible.
- Local deployment via kind and Helm.

### Out of scope

- Retroactive review of procedures that already happened, and appeals.
- Passwords, MFA, SSO, and API keys. Email-only login is an explicit exercise shortcut and is not a production authenticator.
- AWS deployment. Containers and configuration stay portable; this design stops at local kind.
- Screens or APIs to edit members, practices, coverage, or treating relationships. That data is seeded.
- Notifications when a decision is made, and reviewer workload dashboards. Assignment and audit data are shaped so those can be added later without a schema break.
- A fifth role for auditors. Permissions are data, so a later auditor account is a grant, not a code change.

## 2. Calls made where the sources disagree

The challenge README, the utilization-management note, and the service sketch we agreed on do not line up. These are the calls.

1. **Login exists.** The tech lead said to fake a token and skip sign-up. We are building Apollo, the identity service that was asked for. An account is an email address. Login fails when that email is absent. There is no password. A seeded operations admin is the first account that can grant permissions.
2. **A UI exists.** The tech lead said screens were unnecessary. We are building Propylon. Partners still integrate from the Acropolis HTTP API alone.
3. **Deploy locally, not to AWS.** The tech lead said the service should be runnable on AWS and did not need to be deployed. We deploy to kind on the local Docker engine. Nothing in the design is AWS-specific.
4. **`denied` is the clinical status. `rejected` is a failed submission.** The sketch listed status values approved / pending / rejected / expired. A reviewer denial and a filing failure are different events. Offices already cannot tell those apart, which is the complaint we have to fix. Clinical status uses `denied`. A submission that breaks a filing rule is a **submission rejection**: it does not create an authorization request and it does not use those statuses. The response lists every problem to fix.
5. **`partial` is a real status.** Reviewers approve or deny each procedure, and a request can mix both. Forcing that into approved or denied would lie. Request status is derived from the lines: all approved → `approved`, all denied → `denied`, mixed → `partial`.
6. **`expired` means the date of service passed with no decision.** Nothing in the requirements defines it. A pending request expires when the practice-local calendar date moves past the date of service. Retro review is out of scope, so an expired request cannot be decided. An approved, denied, or partial request stays in that status; expiry does not rewrite a decision. Acropolis performs expiry. Clients cannot set it.
7. **`UpdateAuthStatus` is a command, not a status write.** A free-form "set status to approved" is how last year's audit bug happened. The operation accepts an action: `pick_up`, `reassign`, or `decide`. A body that contains a raw status is refused.
8. **Three tables cannot hold this.** Accounts, permissions, and authorization status are necessary and not sufficient. Procedure lines, coverage, practice links, treating relationships, failed submissions, and audit events each need a home. Section 6 lists them.
9. **Gaia is not an open SQL connection.** `SelectRows` and `UpdateRows` stay, and the interface adds `InsertRows` and `ExecuteTransaction`. There is no delete. A decision and its audit event commit in one transaction. Database constraints reject an approved, denied, or partial request that has no deciding reviewer.
10. **One account has one role.** The token carries one role, matching the tech lead's note. A physician who also submits requests for a practice needs a second email. A treating relationship is separate: it is a fact about a reviewer and a member, and it blocks that reviewer even though they have only the reviewer role.
11. **Office visibility is the whole practice.** "Offices see the requests they submitted" is read as the practice, not the individual staff account. Staff share the work.
12. **Support is an operations-admin permission.** There is no support role. Admins can read submission attempts and the audit trail, which is what the desk needs when an office says a submission did not go through.
13. **More than 30 units is refused.** The note says it is almost always a typo. The submission is rejected with a message that names the procedure and tells the office to enter 30 or fewer. Thirty is accepted. There is no override.
14. **Code checks are format checks.** CPT, HCPCS, and ICD-10 are validated by shape. A well-formed code is accepted even if it is not a real billed code. A code catalog is not part of this design.
15. **Denial reasons and clinical notes stay inside the plan, with one exception.** Members never receive clinical notes or denial reasons. Offices never receive denial reasons. Offices do receive the clinical note they wrote, and they receive each procedure's approved or denied outcome. Reviewers and operations admins receive notes and reasons.
16. **The date window uses the practice timezone.** Offices run from Maine to Hawaii. "Already happened" and "more than a year out" are computed in the practice's IANA timezone. The date of service may be today. Yesterday is rejected. A date 365 days out is accepted. A date 366 days out is rejected.

## 3. High-level design

### 3.1 Runtime context

```mermaid
flowchart LR
  browser[Browser]
  partner[Partner system]
  propylon[Propylon]
  apollo[Apollo]
  acropolis[Acropolis]
  gaia[Gaia]
  pg[(PostgreSQL)]

  browser --> propylon
  partner --> apollo
  partner --> acropolis
  propylon --> apollo
  propylon --> acropolis
  acropolis --> apollo
  acropolis --> gaia
  apollo --> gaia
  gaia --> pg
```

The browser talks only to Propylon. Propylon holds the session and calls Apollo and Acropolis. Partner systems call those two APIs themselves. Acropolis asks Apollo who the caller is on every request, then asks Gaia to read and write. Gaia is the only process with a database connection.

```mermaid
sequenceDiagram
  participant Office as Office or partner
  participant Acropolis
  participant Apollo
  participant Gaia

  Office->>Acropolis: StartAuth
  Acropolis->>Apollo: Resolve session
  Apollo-->>Acropolis: Account, role, permissions, practice
  Acropolis->>Gaia: Read member, link, coverage, practice timezone
  alt Filing rules fail
    Acropolis->>Gaia: Transaction: insert submission rejection and audit
    Acropolis-->>Office: 422 with every issue
  else Filing rules pass
    Acropolis->>Gaia: Transaction: insert request, lines, submission, audit
    Acropolis-->>Office: 201 pending request
  end
```

```mermaid
sequenceDiagram
  participant Reviewer
  participant Acropolis
  participant Gaia

  Reviewer->>Acropolis: UpdateAuthStatus pick_up
  Acropolis->>Gaia: Transaction: assign only if still unassigned
  Reviewer->>Acropolis: UpdateAuthStatus decide
  Acropolis->>Gaia: Transaction: write every line, derive status, insert audit
  Note over Gaia: Constraint refuses a decided status with no reviewer
```

### 3.2 Module responsibilities

**Acropolis** is the deep module. Callers learn a short list of operations. Behind them sit filing rules, the queue, treating-relationship exclusions, per-line decisions, status derivation, redaction, idempotency, and the audit trail.

**Apollo** answers "who is this session, and what may they do?" It does not know what an authorization request is. Other services forward the caller's bearer token to Apollo. They do not trust a user id sent by the client.

**Gaia** is the only SQL speaker. Its interface is four operations: select, insert, update, and a transaction of those. It hides SQL, the allowlist, database roles, and transactions. It does not know filing rules or permissions. That ignorance is safe only because of the walls in section 3.4.

**Propylon** renders one screen set per role and displays the filing errors the API returns. It does not decide status, hide fields on its own, or talk to Gaia or PostgreSQL.

### 3.3 Deployment

One Helm chart, `deploy/helm/prior-auth`, installs into namespace `prior-auth` on a kind cluster whose nodes are local Docker containers.

Workloads:

| Workload | Kind | Exposed outside the namespace |
| --- | --- | --- |
| `propylon` | Deployment | Yes, through the ingress |
| `apollo` | Deployment | Yes, through the ingress |
| `acropolis` | Deployment | Yes, through the ingress |
| `gaia` | Deployment | No |
| `postgres` | StatefulSet, one replica, persistent volume | No |
| `migrate` | Helm hook Job | No |

Images are built by local Docker and loaded into kind (`kind load docker-image`). Pods use `imagePullPolicy: IfNotPresent` so kind uses the loaded images.

Ingress is ingress-nginx, published on the kind node with host port 80 mapped to the ingress. Hosts:

- `http://propylon.localhost` → Propylon
- `http://apollo.localhost` → Apollo
- `http://acropolis.localhost` → Acropolis

The chart and the namespace stay `prior-auth`. That name is the release, not a service. The four Deployments use the service names above.

Gaia and PostgreSQL have ClusterIP services and no ingress rules. A NetworkPolicy allows Gaia ingress only from Apollo, Acropolis, and the migrate job. PostgreSQL ingress is allowed only from Gaia and the migrate job.

The chart creates the database Secret. Configuration is environment variables: database coordinates for Gaia, the Apollo base URL for the other services, public origins, and session lifetime. Probes are `GET /healthz` on each application. A probe checks that the process is up. It does not call the other services, so one outage does not restart the rest.

Schema changes run in the migrate job as the database owner, before the application pods serve traffic. Seed data runs in that same job when `seed.enabled` is true.

PostgreSQL persistence uses a PersistentVolumeClaim. The kind cluster setup includes a local-path storage class so the volume has somewhere to land. Restarting a pod keeps the data. Recreating the cluster does not.

### 3.4 Trust boundaries

- The end-user credential is an opaque bearer token. Gaia never sees it.
- Acropolis and Propylon resolve the token by calling Apollo. Permissions are read from the database on that call, so a `SetPermissions` change applies on the next request without waiting for the session to end.
- Gaia accepts a service credential, one per calling service. The credential selects a PostgreSQL role:
  - `apollo_svc` may write accounts, sessions, permissions, and identity audit, and may read reference data.
  - `acropolis_svc` may write authorization requests, procedure lines, submission attempts, and audit events, and may read reference data.
  - The owner role, used only by the migrate job, creates objects and loads seed data.
- A transaction uses one role for every statement in it. Apollo writes and Acropolis writes never share a transaction. No workflow needs them to.
- Gaia refuses any table or column outside the allowlist, any operator outside the allowed set, and any update or delete against an append-only table.
- Application code enforces who may do what. Database constraints enforce the facts that must survive a bug in that code: a decided request has a reviewer and a timestamp, every line agrees with the request status, a denied line has a reason, audit rows are never updated or deleted.

### 3.5 Request path in one paragraph

The caller presents a bearer token. Acropolis resolves it with Apollo. If the session is missing or revoked, the answer is 401. If the permission is missing, the answer is 403. If the caller asks for a specific request they are not allowed to see, the answer is 404, so existence does not leak. Acropolis then reads or writes through Gaia and returns the projection that permission allows.

## 4. Low-level design — shared rules

### 4.1 HTTP

JSON over HTTP. Times are RFC 3339 UTC (`timestamptz`). Dates are `YYYY-MM-DD`. Ids are UUID strings. Operation names below are the vocabulary from the service sketch; the path is the contract partners will code against.

Errors share one body:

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

`issues` is present when there is something for the caller to fix, and it contains every problem found, not the first one. `field` is a JSON path into the request body when the problem is a field, and is omitted for conflicts such as "already assigned."

| HTTP | When |
| --- | --- |
| 400 | Malformed JSON, unknown action, or a field that fails basic shape before domain rules run |
| 401 | Missing, unknown, or revoked session |
| 403 | Session is valid and the permission or treating relationship forbids the action |
| 404 | The id is unknown, or the caller is not allowed to know it exists |
| 409 | Conflict: already assigned, already decided, idempotency key reused with a different body, email already registered |
| 422 | Well-formed, and the domain refused it. Filing errors and incomplete decisions |
| 201 / 200 / 204 | Success, as specified per operation |

### 4.2 Permissions

The role on the account selects the default grant at `SetPermissions` time. The permissions table is what requests check. Defaults:

| Permission | Member | Provider office | Reviewer | Operations admin |
| --- | --- | --- | --- | --- |
| `view_own_requests` | yes | | | |
| `submit_request` | | yes | | |
| `view_practice_requests` | | yes | | |
| `view_own_submissions` | | yes | | |
| `view_queue` | | | yes | |
| `pick_up_request` | | | yes | |
| `decide_request` | | | yes | |
| `view_assigned` | | | yes | |
| `reassign_request` | | | | yes |
| `view_all` | | | | yes |
| `view_clinical_note` | | yes | yes | yes |
| `view_denial_reason` | | | yes | yes |
| `view_audit` | | | | yes |
| `view_submission_attempts` | | | | yes |
| `manage_permissions` | | | | yes |

`view_clinical_note` for a provider office returns the note on that office's own requests, which they wrote. It does not reveal notes on other practices' requests, because those requests are already filtered out.

A future auditor is an account whose grants are `view_all`, `view_clinical_note`, `view_denial_reason`, `view_audit`, and `view_submission_attempts`, with no `reassign_request` and no `manage_permissions`.

### 4.3 Projections

Reads return one of these shapes. The server picks the shape from permissions. Clients cannot request the richer shape.

**Member**

`id`, `date_of_service`, `diagnosis_code`, `status`, `procedures[]` of `line_number`, `code`, `code_system`, `units`, `decision`.

**Provider office**

The member shape, plus `member_id`, `member_number`, `member_name`, `practice_id`, `clinical_note`, `submitted_at`.

**Reviewer and operations admin**

The office shape, plus `assigned_reviewer_id`, `assigned_at`, `decided_by_reviewer_id`, `decided_at`, and `denial_reason` on each line.

While a request is pending or expired, every line's `decision` is `pending` and `denial_reason` is absent.

## 5. Low-level design — APIs

### 5.1 Apollo

Base URL `http://apollo.localhost`.

#### CreateAccount

`POST /v1/accounts`

```json
{ "email": "ada@example.com" }
```

Creates an account with no role, no links, and no permissions. Email is trimmed and lowercased. The call is unauthenticated, so a person can register before an admin grants access.

- 201 `{ "user_id", "email" }`
- 400 `invalid_email`
- 409 `email_already_registered`

#### Login

`POST /v1/sessions`

```json
{ "email": "ada@example.com" }
```

Succeeds when the email matches an account, including an account with no permissions. Fails when the email is unknown.

- 200 `{ "token", "user_id", "role", "permissions", "expires_at" }`
- 401 `unknown_email`

The token is an opaque random value. The database stores only its hash. Lifetime is 12 hours from login. The response `role` is the account's role or `null`. `permissions` is the current unrevoked set, and may be empty.

#### Logout

`DELETE /v1/sessions/current` with `Authorization: Bearer <token>`.

Revokes that session.

- 204
- 401 `session_invalid`

#### GetPermissions

`GET /v1/users/{user_id}/permissions`

The caller is the account itself, or holds `manage_permissions`.

- 200 `{ "user_id", "email", "role", "permissions", "member_id", "practice_id", "reviewer_id" }`
- 401 / 403 / 404 as in the shared rules

#### SetPermissions

`PUT /v1/users/{user_id}/permissions`

Caller holds `manage_permissions`. Replaces the role, the directory links, and the current permission set.

```json
{
  "role": "provider_office",
  "practice_id": "2d1f0a2e-6b1e-4c3a-9f0a-1b2c3d4e5f60",
  "permissions": ["submit_request", "view_practice_requests", "view_own_submissions", "view_clinical_note"]
}
```

If `permissions` is omitted, the default set for `role` is stored. If it is present, that list is stored as given, so an admin can grant a narrower or wider set than the default.

Link rules:

| Role | Required link | Other links |
| --- | --- | --- |
| `member` | `member_id` of an existing member | absent |
| `provider_office` | `practice_id` of an existing practice | absent |
| `reviewer` | `reviewer_id` of an existing reviewer | absent |
| `ops_admin` | none | absent |

- 200 the GetPermissions body
- 400 `invalid_permissions` when the role is unknown, a link does not match the table above, or a permission code is unknown
- 404 `unknown_user` or a link id that does not exist

#### Resolve session (internal)

`GET /v1/sessions/current` with the end-user bearer token.

Used by Propylon and by Acropolis. Returns the same account block as GetPermissions for the session's account. 401 if the token is unknown, revoked, or past `expires_at`.

#### Apollo side effects

Each of these writes a row in `identity_audit_events` in the same transaction as the change: account created, login succeeded, login failed, logout, permissions replaced. Login-failed records the normalized email and the reason `unknown_email`.

### 5.2 Acropolis

Base URL `http://acropolis.localhost`. Every operation requires a bearer token.

The caller's practice, member, and reviewer ids come from the resolved session. Clients do not send a practice id on submit, and a client-supplied user id is ignored.

#### StartAuth

`POST /v1/authorizations`

Permission: `submit_request`.

Header `Idempotency-Key` is optional and recommended for partners. The key is scoped to the calling account. A retry with the same key and the same body returns the original status and body, whether that was 201 or 422. The same key with a different body returns 409 `idempotency_conflict`.

```json
{
  "member_id": "6b9f1c2a-1111-4222-8333-444455556666",
  "diagnosis_code": "M54.5",
  "date_of_service": "2026-12-01",
  "clinical_note": "Low back pain, conservative care completed.",
  "procedures": [
    { "code": "99213", "code_system": "cpt", "units": 1 },
    { "code": "72148", "code_system": "cpt", "units": 1 }
  ]
}
```

`clinical_note` may be omitted. `procedures` has 1 to 20 entries.

Filing rules, all evaluated, all returned together:

| Issue code | Rule | Message intent |
| --- | --- | --- |
| `member_not_linked` | The member has no link to the caller's practice that covers the date of service | Name the member and say they are not linked to this practice on that date |
| `coverage_inactive` | No coverage row is active on the date of service | Say coverage is not active on that date |
| `date_of_service_in_the_past` | The date is before today in the practice timezone | Say the date has passed and retro review is a different process |
| `date_of_service_too_far` | The date is more than 365 days after today in the practice timezone | Say the date must be within one year |
| `diagnosis_invalid` | The value is not an ICD-10-CM shape | Show the expected shape, with `M54.5` as the example |
| `procedures_required` | The list is empty or missing | Say at least one procedure is required |
| `too_many_procedures` | More than 20 lines | Say the limit is 20 |
| `procedure_code_invalid` | CPT is not five digits, or HCPCS is not one letter A–V plus four digits | Name the line and the expected shape |
| `procedure_code_system_invalid` | `code_system` is not `cpt` or `hcpcs` | Name the line and the two allowed values |
| `units_invalid` | Units is missing, not an integer, or less than 1 | Name the procedure and say units must be a whole number of at least 1 |
| `units_too_high` | Units is greater than 30 | Name the procedure and the submitted number, and say to enter 30 or fewer |
| `clinical_note_too_long` | Note is longer than 10,000 characters | Say the limit |

Diagnosis and procedure codes are trimmed and stored uppercased. A dotted or undotted ICD-10 form is accepted when the shape matches. ICD-10 shape: a letter other than U, a digit, a digit or A/B, then an optional dot and 1 to 4 letters or digits.

On success the request is `pending`, every line is `pending`, and no reviewer is assigned. The response is 201 and the office projection.

On failure the response is 422 `submission_invalid`. Either way, a submission attempt is stored: the outcome, the issues, and the payload. A failed submission does not insert an authorization request.

Accepted and rejected submissions each write an audit event. A rejection's audit event points at the submission attempt, because there is no request yet.

#### CheckAuthStatus

`GET /v1/authorizations/{id}`

`GET /v1/authorizations`

Permission and forced scope:

| Caller permissions | What the list contains | Id lookup the caller cannot see |
| --- | --- | --- |
| `view_own_requests` | Requests for the caller's `member_id` | 404 |
| `view_practice_requests` | Requests for the caller's `practice_id` | 404 |
| `view_queue` and `view_assigned` | Pending unassigned requests whose member has no treating relationship with this reviewer, plus requests assigned to this reviewer, plus requests this reviewer decided | 404 |
| `view_all` | Every request | 404 only when the id does not exist |

Query parameters on the list, each optional, and ignored when they would widen the caller's scope:

| Parameter | Meaning |
| --- | --- |
| `status` | One of the five statuses |
| `member_id` | Further restrict. A member caller's value must be their own |
| `practice_id` | Further restrict. An office caller's value must be their own |
| `queue` | `unassigned`. Meaningful for reviewers; admins may use it too |
| `assigned_to` | `me`. Reviewer only |
| `limit` | Default 50, maximum 200 |
| `offset` | Default 0 |

Order is `created_at` ascending, then `id`, so the oldest pending work is first.

- 200 one projection, or `{ "requests": [ ... ] }`
- 401 / 403 / 404 as in the shared rules

#### UpdateAuthStatus

`POST /v1/authorizations/{id}/actions`

The body is one action. A body with a `status` field and no `action` is 400 `invalid_action`.

**Pick up**

```json
{ "action": "pick_up" }
```

Permission `pick_up_request`. The request is pending and unassigned. The caller has a `reviewer_id`. That reviewer has no treating relationship with the member.

The write is conditional on the request still being unassigned, so two reviewers cannot both win.

- 200 reviewer projection, now assigned to the caller
- 403 `treating_conflict` when the caller treats the member
- 409 `already_assigned` or `not_pending`
- 404 when the caller cannot see the request. A treating conflict on pickup of a request that was never in their queue is 404, because they should not have learned the id. `treating_conflict` is returned when they can otherwise see the request, which is the reassign path below and any direct pickup of a visible id

**Reassign**

```json
{ "action": "reassign", "reviewer_id": "..." }
```

Permission `reassign_request`. The request is pending. The target reviewer exists and has no treating relationship with the member. Reassignment may move an unassigned request or move it from one reviewer to another. The previous assignment is recorded in the audit event.

- 200 admin projection
- 403 `treating_conflict`
- 404 `unknown_reviewer` when the reviewer id does not exist, or unknown request
- 409 `not_pending`

**Decide**

```json
{
  "action": "decide",
  "procedures": [
    { "line_number": 1, "decision": "approved" },
    { "line_number": 2, "decision": "denied", "denial_reason": "Imaging is not indicated for this diagnosis." }
  ]
}
```

Permission `decide_request`. The caller is the assigned reviewer. The request is pending. The body names every line of the request exactly once. Each line is `approved` or `denied`. An approved line has no denial reason. A denied line has a non-blank reason of at most 2,000 characters after trim.

On success, line decisions are stored, denial reasons are stored only on denied lines, and the request status becomes `approved`, `denied`, or `partial`. `decided_by_reviewer_id` is the assigned reviewer. `decided_at` is the commit time. This is one transaction with the audit event. A second decision attempt returns 409 `already_decided`.

- 200 reviewer projection
- 403 when the caller is not the assigned reviewer
- 409 `not_pending` (includes expired and already decided)
- 422 `decision_invalid` with an issue per missing line, extra line, missing reason, or reason on an approval

There is no client action for expiry.

#### List submission attempts

`GET /v1/submission-attempts`

Permission `view_submission_attempts` returns every attempt. Permission `view_own_submissions` returns attempts for the caller's practice. Anyone else receives 403.

Query: `practice_id`, `outcome` (`accepted` or `rejected`), `since` (timestamp), `limit`, `offset`.

The response includes the stored issues and the outcome, so the support desk can answer "what happened." Clinical-note text is included only for callers who also hold `view_clinical_note`. Operations admins hold it. An office reading its own attempts holds it too.

#### Read the audit trail

`GET /v1/authorizations/{id}/audit`

Permission `view_audit`, and the caller must be allowed to know the request exists.

```json
{
  "request_id": "...",
  "events": [
    {
      "action": "submitted",
      "actor_kind": "user",
      "actor_user_id": "...",
      "at": "2026-11-25T18:04:11Z",
      "detail": { "practice_id": "...", "member_id": "..." }
    }
  ]
}
```

Order is `at` ascending. Actions: `submitted`, `submission_rejected`, `picked_up`, `reassigned`, `decided`, `expired`. A `decided` event's detail includes `reviewer_id`, `status`, and each line's decision. It includes denial reasons because the caller already holds `view_audit`, which is granted together with `view_denial_reason` in the default admin set. The event is still written if a custom grant has audit without reasons; in that case the stored row keeps the reasons and this endpoint omits them.

### 5.3 Expiry

Acropolis runs a loop every five minutes. It selects pending requests whose date of service is before today in that request's practice timezone, and for each one commits a transaction: set status to `expired` only if it is still `pending`, and insert an audit event with `actor_kind` `system` and a null actor user. A request decided between the select and the update stays decided, because the update matches zero rows and the transaction writes nothing.

### 5.4 Gaia

Base URL is the in-cluster service `http://gaia:8080`. No ingress. Caller header `Authorization: Bearer <service-token>` plus `X-Actor-Service: apollo` or `X-Actor-Service: acropolis`.

#### SelectRows

`POST /v1/rows/select`

```json
{
  "table": "auth_requests",
  "columns": ["id", "status", "member_id"],
  "filters": [{ "column": "status", "op": "eq", "value": "pending" }],
  "order_by": [{ "column": "created_at", "dir": "asc" }],
  "limit": 50,
  "offset": 0
}
```

Filter operators: `eq`, `neq`, `lt`, `lte`, `gt`, `gte`, `in`, `is_null`, `is_not_null`. Values are parameters. The service builds the statement. A filter value is never concatenated into SQL text.

`limit` is required and at most 500. `offset` defaults to 0.

#### InsertRows

`POST /v1/rows/insert`

```json
{ "table": "auth_request_procedures", "rows": [ { "id": "...", "request_id": "...", "line_number": 1 } ] }
```

Returns the inserted rows. Column defaults and database constraints apply.

#### UpdateRows

`POST /v1/rows/update`

```json
{
  "table": "auth_requests",
  "filters": [{ "column": "id", "op": "eq", "value": "..." }, { "column": "assigned_reviewer_id", "op": "is_null" }],
  "set": { "assigned_reviewer_id": "...", "assigned_at": "2026-11-25T18:10:00Z" },
  "require_count": 1
}
```

`require_count`, when present, demands that the number of updated rows equal that number. Pickup uses `require_count: 1`. A mismatch updates nothing and returns 409 `row_count_mismatch`. Without `require_count`, the matched set is updated and the count is returned.

`set` cannot name a primary key, a column of an append-only table, or a column absent from the allowlist.

#### ExecuteTransaction

`POST /v1/transactions`

```json
{
  "operations": [
    { "op": "insert", "table": "auth_requests", "rows": [] },
    { "op": "insert", "table": "auth_request_procedures", "rows": [] },
    { "op": "insert", "table": "audit_events", "rows": [] }
  ]
}
```

Operations run in order in one database transaction. A constraint failure or a `require_count` mismatch rolls the whole transaction back. The response is the per-operation results in order. This is the call StartAuth, Decide, SetPermissions, and expiry use. A single-row update that does not need siblings may call UpdateRows on its own.

There is no delete operation. Revoking a permission sets `revoked_at`. Ending a session sets `revoked_at`. Clinical rows stay.

Refusals, all 400 `gaia_rejected` unless noted:

| Case | Result |
| --- | --- |
| Unknown table, column, or operator | 400 |
| Update or any write to a column marked append-only | 400 |
| `audit_events` or `identity_audit_events` as the target of UpdateRows | 400 |
| `require_count` not met | 409, and for a transaction, full rollback |
| Database constraint failure | 409 `constraint_violation` with the constraint name, no SQL text and no row contents |
| Service token missing or not matching `X-Actor-Service` | 401 |

Gaia logs the actor service, operation, table, and row count. It does not log filter values or row bodies, because those contain clinical notes, denial reasons, and member identifiers.

### 5.5 Propylon

Propylon is a server-rendered client. The browser sends the session cookie to Propylon only. The cookie is `HttpOnly` and `SameSite=Lax`. Propylon stores the bearer token server-side against that cookie and attaches the bearer token when it calls Apollo and Acropolis.

Screens:

| Screen | Who | What it does |
| --- | --- | --- |
| Create account | Anonymous | Email field. Shows the success or the "already registered" error |
| Log in | Anonymous | Email field. On success, routes by role. An account with no permissions sees a page that says an operations admin has to grant access |
| Log out | Any session | Calls Logout and clears the cookie |
| My requests | Member | Lists CheckAuthStatus results in the member projection. Each procedure shows approved, denied, or pending |
| New submission | Provider office | Form for member, diagnosis, date of service, optional note, and procedure lines. On 422, shows every issue next to the field named. On 201, shows the new pending request |
| Practice requests | Provider office | Lists the practice's requests in the office projection |
| My submission attempts | Provider office | Lists this practice's attempts, including rejections and the messages |
| Queue | Reviewer | Lists `queue=unassigned`. A request for a member this reviewer treats is absent. Pick up posts `pick_up` |
| My assignments | Reviewer | Lists `assigned_to=me`. The decision form has one control per line and a reason box that is required when the line is denied. Submit posts `decide` once |
| All requests | Operations admin | Lists every status. Opening one shows the admin projection, the audit trail, and a reassign control. The reassign control posts `reassign` |
| Submission search | Operations admin | Lists attempts by practice and outcome |
| Accounts | Operations admin | Create is not repeated here; the admin looks up an account by the flow of registering, then SetPermissions. The screen sets role, links, and permissions |

Propylon renders the `message` strings the API returns. It does not invent a second explanation.

### 5.6 Partner use

A partner system is a provider-office account. It calls Apollo Login, keeps the token, sends `Authorization: Bearer` and an `Idempotency-Key` on Acropolis StartAuth, and reads status with CheckAuthStatus. The office projection is the body it will see. This email session is the v1 partner credential. A production replacement would be a client credential issued to the provider group; the Acropolis API in front of it would stay as specified here.

## 6. Low-level design — tables

Database `prior_auth`, schema `app`. One database, because Gaia is the only service that speaks SQL. Ownership below is which service is allowed to write, via its database role.

Reference tables are loaded by the migrate job and granted read-only to both service roles.

### 6.1 Apollo-owned

#### `accounts`

The login table. If the email is not here, Login fails.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `email` | citext UNIQUE NOT NULL | Stored trimmed and lowercased |
| `role` | text NULL | `member`, `provider_office`, `reviewer`, `ops_admin` |
| `member_id` | uuid NULL FK → members | |
| `practice_id` | uuid NULL FK → practices | |
| `reviewer_id` | uuid NULL FK → reviewers | |
| `created_at` | timestamptz NOT NULL | |

Check: `role` is null or one of the four values. The "which link is required" rule is enforced by SetPermissions. A database check cannot express "member_id exists when role is member" cleanly across optional foreign keys without blocking the pre-grant state, so the pre-grant state is the legal one: `role` null and all three links null.

#### `sessions`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `user_id` | uuid NOT NULL FK → accounts | |
| `token_hash` | text UNIQUE NOT NULL | Hash of the bearer token |
| `created_at` | timestamptz NOT NULL | |
| `expires_at` | timestamptz NOT NULL | |
| `revoked_at` | timestamptz NULL | Set by Logout |

A session is usable when `revoked_at` is null and `expires_at` is in the future.

#### `permissions`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `user_id` | uuid NOT NULL FK → accounts | |
| `permission` | text NOT NULL | One code from the table in section 4.2 |
| `granted_at` | timestamptz NOT NULL | |
| `granted_by` | uuid NULL FK → accounts | Null for the seeded admin's own grants |
| `revoked_at` | timestamptz NULL | |

Partial unique index on `(user_id, permission)` where `revoked_at` is null. SetPermissions, in one transaction, sets `revoked_at` on the current rows and inserts the replacement rows. Older rows remain, which is the history of who granted what.

#### `identity_audit_events`

Append-only.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | bigint GENERATED PK | |
| `action` | text NOT NULL | `account_created`, `login_succeeded`, `login_failed`, `logout`, `permissions_replaced` |
| `actor_user_id` | uuid NULL | |
| `subject_user_id` | uuid NULL | |
| `email` | citext NULL | Populated for login attempts |
| `at` | timestamptz NOT NULL | |
| `detail` | jsonb NOT NULL | Role and permission codes after a replacement. No clinical data |

Trigger: update and delete on this table raise an exception.

### 6.2 Reference data

Seeded. No public write API.

#### `members`

| Column | Type |
| --- | --- |
| `id` | uuid PK |
| `member_number` | text UNIQUE NOT NULL |
| `given_name` | text NOT NULL |
| `family_name` | text NOT NULL |
| `date_of_birth` | date NOT NULL |

#### `practices`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `name` | text NOT NULL | |
| `timezone` | text NOT NULL | IANA name, e.g. `Pacific/Honolulu` |

#### `member_practice_links`

A member may be linked to more than one practice, over dated spans.

| Column | Type |
| --- | --- |
| `member_id` | uuid NOT NULL FK |
| `practice_id` | uuid NOT NULL FK |
| `active_from` | date NOT NULL |
| `active_to` | date NULL |

Primary key `(member_id, practice_id, active_from)`. `active_to` null means open-ended. The link covers a date of service when `active_from <= date` and (`active_to` is null or `date <= active_to`).

#### `coverage`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `member_id` | uuid NOT NULL FK | |
| `plan_name` | text NOT NULL | |
| `status` | text NOT NULL | `active` or `inactive` |
| `effective_from` | date NOT NULL | |
| `effective_to` | date NULL | |

Covers a date when `status = 'active'` and `effective_from <= date` and (`effective_to` is null or `date <= effective_to`). Any one covering row is enough.

#### `reviewers`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `given_name` | text NOT NULL | |
| `family_name` | text NOT NULL | |
| `kind` | text NOT NULL | `nurse` or `physician` |

#### `treating_relationships`

| Column | Type |
| --- | --- |
| `reviewer_id` | uuid NOT NULL FK |
| `member_id` | uuid NOT NULL FK |

Primary key `(reviewer_id, member_id)`. A row means this reviewer must not be assigned to, and must not decide, this member's requests. The queue query excludes those requests for that reviewer.

### 6.3 Acropolis-owned

#### `auth_requests`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `member_id` | uuid NOT NULL FK | |
| `practice_id` | uuid NOT NULL FK | Taken from the caller, not the body |
| `submitted_by_user_id` | uuid NOT NULL FK → accounts | |
| `diagnosis_code` | text NOT NULL | |
| `date_of_service` | date NOT NULL | |
| `clinical_note` | text NULL | |
| `status` | text NOT NULL | `pending`, `approved`, `denied`, `partial`, `expired` |
| `assigned_reviewer_id` | uuid NULL FK → reviewers | |
| `assigned_at` | timestamptz NULL | |
| `decided_by_reviewer_id` | uuid NULL FK → reviewers | |
| `decided_at` | timestamptz NULL | |
| `created_at` | timestamptz NOT NULL | |
| `updated_at` | timestamptz NOT NULL | |

Checks:

- `status` is one of the five values.
- `assigned_reviewer_id` and `assigned_at` are both null or both set.
- `decided_by_reviewer_id` and `decided_at` are both null or both set.
- `status` in (`approved`, `denied`, `partial`) requires both decision columns.
- `status` in (`pending`, `expired`) requires both decision columns to be null.
- When both a decider and an assignee are set, they are the same reviewer.

The cross-table rule "lines agree with status" is a deferred constraint trigger, because a check constraint cannot read `auth_request_procedures`. It runs at commit:

- `pending` or `expired`: every line is `pending`.
- `approved`: every line is `approved`, and there is at least one line.
- `denied`: every line is `denied`, and there is at least one line.
- `partial`: at least one `approved` line and at least one `denied` line, and no `pending` line.

#### `auth_request_procedures`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `request_id` | uuid NOT NULL FK | ON DELETE no action. Requests are not deleted |
| `line_number` | int NOT NULL | Starts at 1, unique per request |
| `code` | text NOT NULL | |
| `code_system` | text NOT NULL | `cpt` or `hcpcs` |
| `units` | int NOT NULL | 1 through 30 |
| `decision` | text NOT NULL | `pending`, `approved`, `denied` |
| `denial_reason` | text NULL | |

Unique `(request_id, line_number)`.

Checks:

- `units` between 1 and 30 inclusive.
- `decision = 'denied'` requires a non-empty `denial_reason`.
- `decision` in (`pending`, `approved`) requires `denial_reason` null.
- `code_system` in (`cpt`, `hcpcs`).

#### `submission_attempts`

| Column | Type | Notes |
| --- | --- | --- |
| `id` | uuid PK | |
| `idempotency_key` | text NULL | |
| `submitted_by_user_id` | uuid NOT NULL FK | |
| `practice_id` | uuid NOT NULL FK | |
| `request_id` | uuid NULL FK | Set only when accepted |
| `outcome` | text NOT NULL | `accepted` or `rejected` |
| `payload` | jsonb NOT NULL | The submission body. Contains the clinical note when one was sent |
| `issues` | jsonb NULL | The issue array on rejection |
| `created_at` | timestamptz NOT NULL | |

Unique `(submitted_by_user_id, idempotency_key)` where the key is not null.

#### `audit_events`

Append-only. This is the record an auditor walks.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | bigint GENERATED PK | |
| `request_id` | uuid NULL FK | Null for a submission rejection |
| `submission_attempt_id` | uuid NULL FK | |
| `action` | text NOT NULL | `submitted`, `submission_rejected`, `picked_up`, `reassigned`, `decided`, `expired` |
| `actor_kind` | text NOT NULL | `user` or `system` |
| `actor_user_id` | uuid NULL | Required when `actor_kind` is `user`. Null for expiry |
| `at` | timestamptz NOT NULL | |
| `detail` | jsonb NOT NULL | Action-specific facts. For `decided`, includes `reviewer_id` |

Checks:

- `actor_kind = 'user'` requires `actor_user_id`.
- `actor_kind = 'system'` requires `actor_user_id` null.
- `action = 'decided'` requires `detail` to contain `reviewer_id`.
- `action` in (`submitted`, `picked_up`, `reassigned`, `decided`, `expired`) requires `request_id`.
- `action = 'submission_rejected'` requires `submission_attempt_id` and a null `request_id`.

Trigger: update and delete raise an exception.

A decided request therefore has two independent records of the reviewer: `auth_requests.decided_by_reviewer_id`, protected by the check constraint, and an audit event whose `decided` detail must contain `reviewer_id`. Writing the status without both fails the commit.

### 6.4 Allowlist summary

| Table | apollo_svc | acropolis_svc | Update | Append-only |
| --- | --- | --- | --- | --- |
| accounts | read/write | none | yes | no |
| sessions | read/write | none | yes, to set `revoked_at` | no |
| permissions | read/write | none | yes, to set `revoked_at` | no |
| identity_audit_events | insert/select | none | no | yes |
| members, practices, links, coverage, reviewers, treating_relationships | select | select | no | n/a, seed only |
| auth_requests | none | read/write | yes | no |
| auth_request_procedures | none | read/write | yes | no |
| submission_attempts | none | insert/select | no | yes |
| audit_events | none | insert/select | no | yes |

## 7. Seed data

Synthetic. Enough to exercise every rule from Propylon without hand-written SQL.

| Account email | Role | Linked to |
| --- | --- | --- |
| `ops-admin@example.com` | operations admin | — |
| `member@example.com` | member | Member A |
| `office-maine@example.com` | provider office | Practice Maine, timezone `America/New_York` |
| `office-hawaii@example.com` | provider office | Practice Hawaii, timezone `Pacific/Honolulu` |
| `reviewer-nurse@example.com` | reviewer | Nurse, treats nobody in the seed |
| `reviewer-physician@example.com` | reviewer | Physician who treats Member B |

Members:

- Member A, linked to Practice Maine, coverage active and open-ended. The happy path.
- Member B, linked to Practice Maine, coverage active. Used to show that the physician reviewer does not see this member's requests and cannot be reassigned onto them. The nurse can pick them up.
- Member C, linked to Practice Hawaii, coverage that ends before a date the office might type. Used to show `coverage_inactive`.
- Member D, not linked to either practice. Used to show `member_not_linked` if an office submits that id. The id is printed in the seed output for the demo.

No authorization requests are seeded. The queue starts empty so a walkthrough is the real workflow. Apollo's audit rows and the admin grants are seeded.

## 8. Invariants the build has to keep

1. A request in `approved`, `denied`, or `partial` has `decided_by_reviewer_id` and `decided_at`, and a `decided` audit event naming that same reviewer, all from one commit.
2. A caller cannot set status by sending a status. Status changes only inside pick-up's non-change, decide's derivation, and the expiry loop.
3. Decide names every line once, and refuses a denial without a reason.
4. A reviewer with a treating relationship never sees that member's request in the queue, never picks it up, and is never the target of reassign.
5. Two pickups of one unassigned request produce one assignment.
6. Members never receive `clinical_note`, `denial_reason`, reviewer ids, or audit detail.
7. Provider offices never receive `denial_reason` or reviewer ids.
8. Filing failures return every issue, and are stored as submission attempts even though no request exists.
9. Audit tables and submission attempts are not updated or deleted.
10. Gaia is unreachable from the ingress, and application logs omit clinical notes, denial reasons, and member demographics.

## 9. What the next build step is

Implementation follows this document: schema and constraints first, Gaia second, Apollo third, Acropolis fourth, Propylon last, Helm and kind around them. Where this document and a later idea disagree, this document wins until we change it.

One vocabulary choice is worth confirming before that work starts. Clinical status is `denied`, and a filing failure is a submission rejection rather than a status. Request status also includes `partial`. The sketch's word `rejected` is reserved for the filing failure.
