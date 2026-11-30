# Seed data

Synthetic rows for a local `prior_auth` database. Load `sample.sql`, or the two JSON files. They share primary keys, so loading both stops on the first duplicate.

`sample.sql` is the full sample, run once as the database owner against an empty database. It inserts coverage, accounts, patient lists, and the pending request for Alex Rivera. Coverage cannot be inserted through Gaia.

```bash
docker exec -i prior-auth-postgres-1 psql -U postgres -d prior_auth -v ON_ERROR_STOP=1 < db/seed/sample.sql
```

`apollo.json` and `milo.json` are Gaia transaction files, for trying the CLI. Each file is one service and one transaction. `apollo.json` inserts permissions, the Maine and Hawaii officers, the nurse reviewer, and their patient lists. `milo.json` inserts one pending request and its submitted step. Coverage for Alex Rivera and Blake Chen must already exist, and the Apollo transaction must be committed before the Milo one. The JSON sample is smaller than `sample.sql`: it omits the admin, the physician, and the member, and the request has one procedure line.

```bash
GAIA_APOLLO_TOKEN=local-apollo-token python -m gaia.cli --service apollo transaction --file db/seed/apollo.json
GAIA_MILO_TOKEN=local-milo-token python -m gaia.cli --service milo transaction --file db/seed/milo.json
```
