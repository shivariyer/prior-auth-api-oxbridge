# Seed data

The accounts and patients from design section 7. No requests are seeded. Load `sample.sql`, or `apollo.json` after the coverage rows exist. They share primary keys, so loading both stops on the first duplicate.

`sample.sql` is the full seed, run once as the database owner against an empty database. It inserts the four permission lists, coverage for patients A through D, the six accounts, and the patient lists. Patient C's coverage ended on 2024-12-31. Patient D is covered and on nobody's list; the script prints that id. Coverage cannot be inserted through Gaia.

```bash
docker exec -i prior-auth-postgres-1 psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 < db/seed/sample.sql
```

`apollo.json` is the same accounts and lists as one Gaia transaction, for trying the CLI. The four coverage rows must already exist, because Apollo cannot insert them.

```bash
GAIA_APOLLO_TOKEN=local-apollo-token python -m gaia.cli --service apollo transaction --file db/seed/apollo.json
```
