# Prior authorization

The language of Oxbridge utilization management: who asks the plan to cover planned care, who decides, and what each outcome is called.

## People and access

**Account**:
An email address that may log in. While disabled, it keeps its row and cannot log in until an admin enables it.
_Avoid_: user, login, credential

**Session**:
A period during which an **Account** is logged in.
_Avoid_: token, cookie

**Role**:
The job an **Account** holds: member, officer, reviewer, or admin.
_Avoid_: permission, user type, group

**Permission**:
A single access grant shared by every **Account** of one **Role**, such as submitting a request or deciding one.
_Avoid_: role

**Member**:
A person with an account the plan can cover. Their account id is the patient id. A member can have more than one **Coverage**. One of those is the primary plan.
_Avoid_: patient, user, beneficiary

**Provider office**:
Staff at a **Practice** who submit **Authorization requests** for **Members** linked to that practice.
_Avoid_: provider, doctor, office user

**Practice**:
The organization a **Provider office** belongs to.
_Avoid_: clinic, provider group, office

**Reviewer**:
A plan nurse or physician who decides **Authorization requests**.
_Avoid_: approver, nurse, medical director

**Treating relationship**:
The fact that a **Reviewer** also treats a **Member**.
_Avoid_: conflict, panel, patient list

**Operations admin**:
Plan staff who oversee the queue, reassign **Reviewers**, and manage **Permissions**.
_Avoid_: admin, support, superuser

**Coverage**:
One health plan for a **Member**: a dated span, from a start through an end, and the rules for that plan. A member has one or more. One is the primary plan.
_Avoid_: eligibility, benefit, plan

## Requests and decisions

**Prior authorization**:
The plan's decision on whether it will cover planned care for a **Member**.
_Avoid_: auth, precert, approval

**Authorization request**:
A **Provider office**'s ask for a **Prior authorization** for one **Member**, one **Date of service**, one diagnosis, and one or more **Procedure lines**.
_Avoid_: auth, claim, case, referral

**Procedure line**:
One procedure on an **Authorization request**, identified by a CPT or HCPCS code and a number of units.
_Avoid_: service, item, code

**Date of service**:
The calendar date on which the procedures are planned to be performed.
_Avoid_: appointment, DOS, service date

**Clinical note**:
Text a **Provider office** attaches to an **Authorization request** to explain the clinical picture.
_Avoid_: attachment, comment, reviewer note

**Submission**:
An attempt by a **Provider office** to create an **Authorization request**.
_Avoid_: request, auth

**Submission rejection**:
The refusal of a **Submission** that broke a filing rule, sent back with what to fix.
_Avoid_: denial, rejection status

**Queue**:
The pending, unassigned **Authorization requests** a **Reviewer** is allowed to pick up.
_Avoid_: worklist, inbox

**Assignment**:
A **Reviewer**'s exclusive claim on a pending **Authorization request**.
_Avoid_: lock, owner, pickup

**Decision**:
A **Reviewer**'s final call on every **Procedure line** of an **Authorization request**, recorded together.
_Avoid_: status update, adjudication, determination

**Denial reason**:
The **Reviewer**'s written reason for denying a **Procedure line**.
_Avoid_: rejection message, note, rationale

**Status**:
Where an **Authorization request** stands: pending, approved, denied, partial, expired, or withdrawn.
_Avoid_: state, auth status

**Pending**:
An **Authorization request** that was accepted and has no **Decision** yet.
_Avoid_: in review, open, submitted

**Approved**:
An **Authorization request** whose every **Procedure line** was approved.
_Avoid_: authorized, accepted

**Denied**:
An **Authorization request** whose every **Procedure line** was denied.
_Avoid_: rejected, declined

**Partial**:
An **Authorization request** on which some **Procedure lines** were approved and some were denied.
_Avoid_: mixed, split decision

**Expired**:
A pending **Authorization request** whose **Date of service** passed with no **Decision**.
_Avoid_: lapsed, timed out, void

**Withdrawn**:
A pending **Authorization request** pulled back before a **Decision**. It leaves the expiry loop and may be resubmitted.
_Avoid_: deleted, cancelled, void

**Edit**:
A change to the clinical or coverage fields of a pending **Authorization request**, recorded as a new snapshot.
_Avoid_: patch, mutate

**Withdraw**:
Pulling back a pending **Authorization request** so it leaves the queue and the expiry loop while keeping its record for audit.
_Avoid_: delete, cancel, archive

**Resubmit**:
Returning a **Withdrawn** **Authorization request** to pending, clearing any prior **Assignment**, and re-checking every filing rule.
_Avoid_: reopen, restore

**Audit event**:
An immutable snapshot record of who took an action on an **Authorization request**, when, and the resulting request row.
_Avoid_: log, history, trail
