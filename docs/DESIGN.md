# Prior authorization system — design

This document is the design for the Oxbridge utilization-management prior authorization system. It is the source of truth for the build. No application code is implied to exist yet.

Words in bold on first use in a section are defined in [GLOSSARY.md](../GLOSSARY.md). "Authorization" alone is ambiguous in this system, because it also means access control. This document says **authorization request** for the clinical workflow and **permission** for access control. Apollo covers login and permissions. Milo covers the clinical workflow.

## 1. What we are building

A provider office asks the plan, before the procedure happens, whether specific planned procedures will be covered for a member. Reviewers decide each procedure. Members, offices, reviewers, and operations admins see different slices of the same request. Every step is reconstructable later: who did what, and when.

Four application services run as containers on a local [kind](https://kind.sigs.k8s.io/) cluster, installed with Helm, with images built by the local Docker engine:

| Service | Name | Responsibility |
| --- | --- | --- |
| Prior authorization | Milo | Accept submissions, run the queue, record decisions, redact by permission, write the audit trail. |
| UI | Propylon | Browser screens for the four groups. A client of Apollo and Milo. |
| Identity | Apollo | Create an account, update its name and email, record and remove coverage, log in, log out, read and replace permissions, delete an account, and enable or disable an account. |
| Storage | Gaia | The only service that talks to PostgreSQL. |

PostgreSQL is infrastructure inside the cluster, not a fifth application.

Partners call Milo directly. Propylon is another client of that same API. Field hiding is done in Milo, so a partner cannot see clinical notes or denial reasons by skipping Propylon.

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
- Notifications when a decision is made, and reviewer workload dashboards. Assignment and audit data are shaped so those can be added later without a schema break.
- A fifth role for auditors. Permissions are data, so a later auditor account is a grant, not a code change.

## 2. Calls made where the sources disagree

The challenge README, the utilization-management note, and the service sketch we agreed on do not line up. These are the calls.

1. **Login exists.** The tech lead said to fake a token and skip sign-up. We are building Apollo, the identity service that was asked for. An account is an email address, a display name, and a user type. A new account is a member, unless an admin chooses another type. Login fails when that email is absent. There is no password. A seeded operations admin is the first account that can grant permissions. Two addresses that differ only by case are one address.
2. **A UI exists.** The tech lead said screens were unnecessary. We are building Propylon. Partners still integrate from the Milo HTTP API alone.
3. **Deploy locally, not to AWS.** The tech lead said the service should be runnable on AWS and did not need to be deployed. We deploy to kind on the local Docker engine. Nothing in the design is AWS-specific.
4. **`denied` is the clinical status. A filing failure is only an HTTP error.** The sketch listed status values approved / pending / rejected / expired. A reviewer denial and a filing failure are different events. Offices already cannot tell those apart, which is the complaint we have to fix. Clinical status uses `denied`. A submission that breaks a filing rule returns 422 with every issue, and Milo writes nothing. The caller already has the reason.
5. **`partial` is a real status.** Reviewers approve or deny each procedure, and a request can mix both. Forcing that into approved or denied would lie. Request status is derived from the lines: all approved → `approved`, all denied → `denied`, mixed → `partial`.
6. **`expired` means the date of service passed with no decision.** Nothing in the requirements defines it. A pending request expires when the practice-local calendar date moves past the date of service. Retro review is out of scope, so an expired request cannot be decided. An approved, denied, or partial request stays in that status; expiry does not rewrite a decision. Milo performs expiry. Clients cannot set it.
7. **`UpdateRequest` is a command, not a status write.** A free-form "set status to approved" is how last year's audit bug happened. The operation accepts an action: `pick_up`, `reassign`, or `decide`. A body that contains a raw status is refused.
8. **Six tables, not fifteen.** The working set is the list in [SCHEMA.md](SCHEMA.md): `users`, `permissions`, `patient_health_coverage`, `patients`, `requests`, and `request_workflows`. Procedure lines live inside the request. Each health plan is its own coverage row, keyed by `coverage_id`, and the member's name stays on the account. The office panel and the treating list share `patients`. The audit trail is the `steps` array on the one workflow row.
9. **Gaia is not an open SQL connection.** `SelectRows` and `UpdateRows` stay, and the interface adds `InsertRows`, `DeleteRows`, and `ExecuteTransaction`. `DeleteRows` lets Apollo remove a `patients` row, a `users` row, or a coverage row. Requests and workflow rows cannot be deleted. Removing one coverage row leaves the account, the member's other plans, and any request that names that member. Deleting an account removes every coverage row for that member in the same transaction, and only when the account delete itself succeeds. A decision and its audit event commit in one transaction. Database constraints reject an approved, denied, or partial request that has no deciding reviewer.
10. **One account has one user type, and permissions belong to the type.** The values are `member`, `officer`, `reviewer`, and `admin`. A physician who also submits requests needs a second email. Two reviewers always have the same permissions; narrowing one person means adding a user type, not a per-user grant. A treating relationship is that reviewer's row in `patients`, and it blocks them even though their user type is only `reviewer`.
11. **Office visibility is the whole practice.** "Offices see the requests they submitted" is read as the practice, not the individual staff account. Staff share the work.
12. **Support reads requests that were accepted.** There is no support role. Admins read `request_workflows.steps` for a request that exists. A filing that never became a request is not in the database. The desk has the office resubmit, and the 422 lists what to fix again.
13. **More than 30 units is refused.** The note says it is almost always a typo. The submission is rejected with a message that names the procedure and tells the office to enter 30 or fewer. Thirty is accepted. There is no override.
14. **Code checks are format checks.** CPT, HCPCS, and ICD-10 are validated by shape. A well-formed code is accepted even if it is not a real billed code. A code catalog is not part of this design.
15. **Denial reasons and clinical notes stay inside the plan, with one exception.** Members never receive clinical notes or denial reasons. Offices never receive denial reasons. Offices do receive the clinical note they wrote, and they receive each procedure's approved or denied outcome. Reviewers and operations admins receive notes and reasons.
16. **The date window uses the officer's timezone.** Offices run from Maine to Hawaii. There is no practice table. `users.timezone` is the IANA timezone for an officer. The request stores that officer and reads the timezone from the account. "Already happened" and "more than a year out" use the officer's current timezone, as does expiry. A later change to the timezone is what a later filing check and the expiry loop both use. The date of service may be today. Yesterday is rejected. A date 365 days out is accepted. A date 366 days out is rejected.

## 3. High-level design

### 3.1 Runtime context

```mermaid
flowchart LR
  browser[Browser]
  partner[Partner system]
  propylon[Propylon]
  apollo[Apollo]
  milo[Milo]
  gaia[Gaia]
  pg[(PostgreSQL)]

  browser --> propylon
  partner --> apollo
  partner --> milo
  propylon --> apollo
  propylon --> milo
  milo --> apollo
  milo --> gaia
  apollo --> gaia
  gaia --> pg
```

The browser talks only to Propylon. Propylon holds the session and calls Apollo and Milo. Partner systems call those two APIs themselves. Milo asks Apollo who the caller is on every request, then asks Gaia to read and write. Gaia is the only process with a database connection.

```mermaid
sequenceDiagram
  participant Office as Office or partner
  participant Milo
  participant Apollo
  participant Gaia

  Office->>Milo: SubmitRequest
  Milo->>Apollo: Resolve session
  Apollo-->>Milo: Account id, user type, permissions, practice name, timezone, and patient list
  Milo->>Gaia: Read patient coverage
  alt Filing rules fail
    Milo-->>Office: 422 with every issue. Nothing is written.
  else Filing rules pass
    Milo->>Gaia: Transaction: insert request and workflow row
    Milo-->>Office: 201 pending request
  end
```

```mermaid
sequenceDiagram
  participant Reviewer
  participant Milo
  participant Gaia

  Reviewer->>Milo: UpdateRequest pick_up
  Milo->>Gaia: Transaction: assign only if still unassigned
  Reviewer->>Milo: UpdateRequest decide
  Milo->>Gaia: Transaction: write every line, derive status, insert audit
  Note over Gaia: Constraint refuses a decided status with no reviewer
```

### 3.2 Module responsibilities

**Milo** is the deep module. Callers learn a short list of operations. Behind them sit filing rules, the queue, treating-relationship exclusions, per-line decisions, status derivation, redaction, idempotency, and the audit trail.

**Apollo** answers "who is this session, and what may they do?" It does not know what an authorization request is. Other services forward the caller's bearer token to Apollo. They do not trust a user id sent by the client. A member's account id is the patient id. A member can have several plans, and one of them is primary. A new account stores a name and a user type. The type is `member` unless an admin chooses another one. The member, or an admin, records a plan, changes the fields on one plan, or removes one plan without removing the account. Only an admin may delete, disable, or enable an account. Apollo checks that session before it asks Gaia to change the `users` row. Delete removes every coverage row in the same transaction as the account. The account stays when a request names it, a workflow row names it, its own patient list is non-empty, or its id is on an officer or reviewer list, and in those cases every coverage row stays too. An empty patient list is removed in the same transaction as the account. A disabled account keeps its row. It cannot log in, and its current session stops working, until an admin enables it.

**Gaia** is the only SQL speaker. Its interface is select, insert, update, delete of a `patients` or `users` row, and a transaction of those. It hides SQL, the allowlist, database roles, and transactions. It does not know filing rules or permissions. That ignorance is safe only because of the walls in section 3.4.

**Propylon** renders one screen set per role and displays the filing errors the API returns. It does not decide status, hide fields on its own, or talk to Gaia or PostgreSQL.

### 3.3 Deployment

One Helm chart, `deploy/helm/prior-auth`, installs into namespace `prior-auth` on a kind cluster whose nodes are local Docker containers.

Workloads:

| Workload | Kind | Exposed outside the namespace |
| --- | --- | --- |
| `propylon` | Deployment | Yes, through the ingress |
| `apollo` | Deployment | Yes, through the ingress |
| `milo` | Deployment | Yes, through the ingress |
| `gaia` | Deployment | No |
| `postgres` | StatefulSet, one replica, persistent volume | No |
| `migrate` | Helm hook Job | No |

Images are built by local Docker and loaded into kind (`kind load docker-image`). Pods use `imagePullPolicy: IfNotPresent` so kind uses the loaded images.

Ingress is ingress-nginx, published on the kind node with host port 80 mapped to the ingress. Hosts:

- `http://propylon.localhost` → Propylon
- `http://apollo.localhost` → Apollo
- `http://milo.localhost` → Milo

The chart and the namespace stay `prior-auth`. That name is the release, not a service. The four Deployments use the service names above.

Gaia and PostgreSQL have ClusterIP services and no ingress rules. A NetworkPolicy allows Gaia ingress only from Apollo, Milo, and the migrate job. PostgreSQL ingress is allowed only from Gaia and the migrate job.

The chart creates the database Secret. Configuration is environment variables: database coordinates for Gaia, the Apollo base URL for the other services, public origins, and session lifetime. Probes are `GET /healthz` on each application. A probe checks that the process is up. It does not call the other services, so one outage does not restart the rest.

Schema changes run in the migrate job as the database owner, before the application pods serve traffic. Seed data runs in that same job when `seed.enabled` is true.

PostgreSQL persistence uses a PersistentVolumeClaim. The kind cluster setup includes a local-path storage class so the volume has somewhere to land. Restarting a pod keeps the data. Recreating the cluster does not.

### 3.4 Trust boundaries

- The end-user credential is an opaque bearer token. Gaia never sees it.
- Milo and Propylon resolve the token by calling Apollo. Permissions are read from the database on that call, so a `SetPermissions` change applies on the next request without waiting for the session to end.
- Gaia accepts a service credential, one per calling service. The credential selects a PostgreSQL role:
  - `apollo_svc` may write `users`, `permissions`, `patients`, and `patient_health_coverage`.
  - `milo_svc` may write `requests` and `request_workflows`, and may read `patient_health_coverage`, `patients`, and the non-secret columns of `users`.
  - The owner role, used only by the migrate job, creates objects and loads seed data.
- A transaction uses one role for every statement in it. Apollo writes and Milo writes never share a transaction. No workflow needs them to.
- Gaia refuses any table or column outside the allowlist, any operator outside the allowed set, and any update or delete against an append-only table.
- Application code enforces who may do what. Database constraints enforce the facts that must survive a bug in that code: a decided request has a reviewer and a timestamp, every line agrees with the request status, a denied line has a reason, audit rows are never updated or deleted.

### 3.5 Request path in one paragraph

The caller presents a bearer token. Milo resolves it with Apollo. If the session is missing or revoked, the answer is 401. If the account is disabled, the answer is 403. If the permission is missing, the answer is 403. If the caller asks for a specific request they are not allowed to see, the answer is 404, so existence does not leak. Milo then reads or writes through Gaia and returns the projection that permission allows.

## 4. Permissions

The permissions table has one row per user type. Every account of that type gets that list. Requests check the list for the caller's `user_type`. The columns are in [SCHEMA.md](SCHEMA.md).

| Permission | member | officer | reviewer | admin |
| --- | --- | --- | --- | --- |
| `view_own_requests` | yes | | | |
| `submit_request` | | yes | | |
| `view_practice_requests` | | yes | | |
| `view_queue` | | | yes | |
| `pick_up_request` | | | yes | |
| `decide_request` | | | yes | |
| `view_assigned` | | | yes | |
| `reassign_request` | | | | yes |
| `view_all` | | | | yes |
| `view_clinical_note` | | yes | yes | yes |
| `view_denial_reason` | | | yes | yes |
| `view_audit` | | | | yes |
| `manage_permissions` | | | | yes |

`view_clinical_note` for an officer returns `requester_notes` on that practice's own requests. It does not reveal notes on other practices' requests, because those requests are already filtered out.

A future auditor is a new `user_type` row whose list is `view_all`, `view_clinical_note`, `view_denial_reason`, and `view_audit`. One person cannot be granted a narrower set than the rest of their type without a new type.

## 5. APIs

Operations, paths, request and response bodies, and error codes are in [API.md](API.md).

### Expiry

Milo runs a loop every five minutes. It selects `pending` requests whose date of service is before today in the requester's current timezone, and for each one commits a transaction: set `approval_status` to `expired` only if it is still `pending`, and append an `expired` step with `actor_kind` `system` and a null actor. A request decided between the select and the update stays decided, because the update matches zero rows and the transaction writes nothing.

### Propylon screens

Propylon is a server-rendered client. The browser sends the session cookie to Propylon only. The cookie is `HttpOnly` and `SameSite=Lax`. Propylon stores the bearer token server-side against that cookie and attaches it when calling Apollo and Milo. It renders the `message` strings the API returns.

| Screen | Who | What it does |
| --- | --- | --- |
| Create account | Anonymous, or an admin | Name and email. An admin creates the account in the form and keeps their own session. Shows the success or the "already registered" error. A signed-in caller who is not an admin is refused, and the address is not looked up |
| Account | That account, or an admin | Changes the display name, the email, or both. The session stays |
| Coverage | That member, or an admin | Records a plan, including the last covered day, changes the fields on one existing plan, or removes that plan. Removing one plan leaves the account and the member's other plans. One plan is primary |
| Log in | Anonymous | Email field. On success, routes by user type. A member sees My requests. A disabled account sees a page that says an admin has to enable it |
| Log out | Any session | Calls Logout and clears the cookie |
| My requests | Member | Lists ViewRequest results in the member projection. Each procedure shows approved, denied, or pending |
| New submission | Officer | Form for patient, diagnosis, date of service, optional note, and procedure lines. On 422, shows every issue next to the field named. On 201, shows the new pending request |
| Practice requests | Officer | Lists this practice's requests |
| Queue | Reviewer | Lists `queue=unassigned`. A request for a patient on this reviewer's list is absent. Pick up posts `pick_up` |
| My assignments | Reviewer | Lists `assigned_to=me`. The decision form has one control per line and a reason box that is required when the line is denied. Submit posts `decide` once |
| All requests | Admin | Lists every status. Opening one is a ViewRequest and includes the audit trail. The reassign control posts `reassign` |
| Accounts | Admin | Creates an account. Sets user type, and for an officer the practice name, timezone, and member list. For a reviewer, the member list is who they treat. A member's account id is the patient id. Changes a name or email. Records a plan, changes one plan, or removes one plan. Deletes an account that no request or workflow row names, whose own patient list is empty, and whose id is on nobody's list. That delete also removes every plan for the member. A refused delete leaves the account and every plan. Disables and enables an account. A disabled account keeps its row and cannot log in until it is enabled |

### Partners

A partner system is an officer account. It calls Apollo Login, keeps the token, sends `Authorization: Bearer` and an `Idempotency-Key` on Milo SubmitRequest, and reads status with ViewRequest. The officer projection is the body it will see. This email session is the v1 partner credential. A production replacement would be a client credential issued to the provider group; the Milo API in front of it would stay as specified in [API.md](API.md).

## 6. Schema

Columns, types, and per-column rules are in [SCHEMA.md](SCHEMA.md). There is one database, `prior_auth`, schema `app`. Gaia is the only service that speaks SQL. Who may read or write each table is in section 3.4.

## 7. Seed data

Synthetic. Enough to exercise every rule from Propylon without hand-written SQL.

| Email | User type | Linked to |
| --- | --- | --- |
| `admin@example.com` | admin | — |
| `member@example.com` | member | Alex Rivera, Patient A. Account id `6b9f1c2a-1111-4222-8333-444455556666` |
| `blake@example.com` | member | Blake Chen, Patient B. Account id `7c0e2d3b-2222-4333-8444-555566667777` |
| `casey@example.com` | member | Casey Nguyen, Patient C. Account id `8d1f3e4c-3333-4444-8555-666677778888` |
| `dana@example.com` | member | Dana Ortiz, Patient D. Account id `9e2a4f5d-4444-4555-8666-777788889999` |
| `office-maine@example.com` | officer | Practice name Maine Orthopedics, timezone `America/New_York`, patients A and B |
| `office-hawaii@example.com` | officer | Practice name Hawaii Clinic, timezone `Pacific/Honolulu`, patient C |
| `reviewer-nurse@example.com` | reviewer | `patient_ids` empty |
| `reviewer-physician@example.com` | reviewer | `patient_ids` is Patient B |

Each seeded member has one `patient_health_coverage` row, and that row is the primary plan. `patient_id` is the member's account id. The member's name is `users.name`. A member can have more than one plan; the seed uses one.

- Patient A, covered through 2028-12-31. The happy path for Maine.
- Patient B, covered through 2028-12-31, on the Maine list. The physician reviewer does not see this patient's requests and cannot be reassigned onto them. The nurse can pick them up.
- Patient C, on the Hawaii list, `coverage_end` 2024-12-31. A filing for a later date succeeds with `health_plan_id` null.
- Patient D, covered through 2028-12-31, and in nobody's `patients` row. Used to show `patient_not_linked`. The account id is printed in the seed output for the demo.

`permissions` is seeded with the four lists from section 4. No requests are seeded. The queue starts empty so a walkthrough is the real workflow.

## 8. Invariants the build has to keep

1. A request in `approved`, `denied`, or `partial` has `last_reviewed_by` and `last_reviewed_at`, and a `decided` step naming that same reviewer, all from one commit.
2. A caller cannot set `approval_status` by sending a status. Status changes only inside decide's derivation and the expiry loop. Pickup and reassign change `request_workflows` only.
3. Decide names every procedure once, and refuses a denial without a reason.
4. A reviewer whose `patients` row contains the patient never sees that request in the queue, never picks it up, and is never the target of reassign.
5. Two pickups of one unassigned request produce one assignment.
6. Members never receive `requester_notes`, `denial_reason`, reviewer ids, or workflow steps.
7. Officers never receive `denial_reason` or reviewer ids.
8. Filing failures return every issue in the 422 body and write no row.
9. `request_workflows.steps` is never shortened or deleted.
10. Gaia is unreachable from the ingress, and application logs omit requester notes, denial reasons, and patient names.

## 9. What the next build step is

Implementation follows this document: schema and constraints first, Gaia second, Apollo third, Milo fourth, Propylon last, Helm and kind around them. Where this document and a later idea disagree, this document wins until we change it.

Clinical status `denied` is a stored decision. A filing failure is a 422 and is not an `approval_status`. A mixed decision is `partial`.
