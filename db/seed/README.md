# Seed data

The accounts and patients from design section 7. No requests are seeded. Each seeded member has one primary plan, and `patient_id` on that row is the member's account id. Load `sample.sql`. It inserts the accounts before coverage, because a coverage row references the member account. `apollo.json` is the same accounts and lists; loading both stops on the first duplicate.

`sample.sql` is the full seed, run once as the database owner against an empty database. It inserts the four permission lists, the nine accounts, coverage for the four members, and the patient lists. Patients A, B, and D are covered through 2028-12-31. Patient C's coverage ended on 2024-12-31. Patient D is on nobody's list; the script prints that account id. A patient list requires a coverage row for each id, so `apollo.json` can run only after those four coverage rows exist. Apollo can also record coverage for a member. The seed still loads these four rows.

```bash
docker exec -i prior-auth-postgres-1 psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 < db/seed/sample.sql
```

`apollo.json` is the same accounts and lists as one Gaia transaction, for trying the CLI. The four coverage rows must already exist, because a patient list requires each member's coverage row.

```bash
GAIA_APOLLO_TOKEN=local-apollo-token python -m gaia.cli --service apollo transaction --file db/seed/apollo.json
```
