#!/bin/bash
# Load local tokens, two member sessions, and one session for each other role.
#
# Source this file so the variables stay in the shell:
#
#   source setup_env.sh
#
#   eval "$(./setup_env.sh)"
#
# Login replaces the current session for that account.

_root=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

_prior_auth_field() {
  local column="$1"
  shift
  local body
  body=$(
    cd "$_root" || exit 1
    python -m gaia.cli --json select "$@"
  ) || return 1
  printf '%s\n' "$body" | python -c 'import json, sys; print(json.load(sys.stdin)["rows"][0][sys.argv[1]])' "$column"
}

_prior_auth_login() {
  local body
  body=$(
    cd "$_root" || exit 1
    python -m apollo.cli login "$1"
  ) || return 1
  printf '%s\n' "$body" | python -c 'import json, sys; print(json.load(sys.stdin)["token"])'
}

_prior_auth_members() {
  local body
  body=$(
    cd "$_root" || exit 1
    python -m gaia.cli --json select users --columns id,name,email --where user_type=eq:member --order id:asc --limit 2
  ) || return 1
  printf '%s\n' "$body" | python -c '
import json, re, sys
rows = json.load(sys.stdin)["rows"]
if len(rows) < 2:
    sys.exit("Need two member accounts.")
seen = set()
for row in rows:
    first = str(row["name"]).split()[0]
    key = re.sub(r"[^A-Za-z0-9]", "", first).upper()
    if not key or key in seen:
        sys.exit("A member name cannot be used in a variable.")
    seen.add(key)
    print("%s\t%s\t%s" % (key, row["id"], row["email"]))
'
}

_setup_prior_auth_env() {
  export GAIA_MILO_TOKEN=local-milo-token
  export GAIA_APOLLO_TOKEN=local-apollo-token
  local -a names=(
    GAIA_MILO_TOKEN
    GAIA_APOLLO_TOKEN
  )
  local members key id email token
  members=$(_prior_auth_members) || return 1
  while IFS=$'\t' read -r key id email; do
    export "PRIOR_AUTH_TEST_MEMBER_${key}_ID=${id}"
    export "PRIOR_AUTH_TEST_MEMBER_${key}_EMAIL=${email}"
    token=$(_prior_auth_login "$email") || return 1
    export "PRIOR_AUTH_TEST_MEMBER_${key}_SESSION_TOKEN=${token}"
    names+=(
      "PRIOR_AUTH_TEST_MEMBER_${key}_ID"
      "PRIOR_AUTH_TEST_MEMBER_${key}_EMAIL"
      "PRIOR_AUTH_TEST_MEMBER_${key}_SESSION_TOKEN"
    )
  done <<< "$members"

  export PRIOR_AUTH_TEST_OFFICER_ID
  PRIOR_AUTH_TEST_OFFICER_ID=$(_prior_auth_field id users --columns id --where user_type=eq:officer --order id:asc --limit 1) || return 1
  export PRIOR_AUTH_TEST_OFFICER_EMAIL
  PRIOR_AUTH_TEST_OFFICER_EMAIL=$(_prior_auth_field email users --columns email --where "id=eq:${PRIOR_AUTH_TEST_OFFICER_ID}" --limit 1) || return 1
  export PRIOR_AUTH_TEST_OFFICER_SESSION_TOKEN
  PRIOR_AUTH_TEST_OFFICER_SESSION_TOKEN=$(_prior_auth_login "$PRIOR_AUTH_TEST_OFFICER_EMAIL") || return 1

  export PRIOR_AUTH_TEST_REVIEWER_ID
  PRIOR_AUTH_TEST_REVIEWER_ID=$(_prior_auth_field id users --columns id --where user_type=eq:reviewer --order id:asc --limit 1) || return 1
  export PRIOR_AUTH_TEST_REVIEWER_EMAIL
  PRIOR_AUTH_TEST_REVIEWER_EMAIL=$(_prior_auth_field email users --columns email --where "id=eq:${PRIOR_AUTH_TEST_REVIEWER_ID}" --limit 1) || return 1
  export PRIOR_AUTH_TEST_REVIEWER_SESSION_TOKEN
  PRIOR_AUTH_TEST_REVIEWER_SESSION_TOKEN=$(_prior_auth_login "$PRIOR_AUTH_TEST_REVIEWER_EMAIL") || return 1

  export PRIOR_AUTH_TEST_ADMIN_ID
  PRIOR_AUTH_TEST_ADMIN_ID=$(_prior_auth_field id users --columns id --where user_type=eq:admin --order id:asc --limit 1) || return 1
  export PRIOR_AUTH_TEST_ADMIN_EMAIL
  PRIOR_AUTH_TEST_ADMIN_EMAIL=$(_prior_auth_field email users --columns email --where "id=eq:${PRIOR_AUTH_TEST_ADMIN_ID}" --limit 1) || return 1
  export PRIOR_AUTH_TEST_ADMIN_SESSION_TOKEN
  PRIOR_AUTH_TEST_ADMIN_SESSION_TOKEN=$(_prior_auth_login "$PRIOR_AUTH_TEST_ADMIN_EMAIL") || return 1

  local name
  for name in "${names[@]}" \
    PRIOR_AUTH_TEST_OFFICER_ID \
    PRIOR_AUTH_TEST_OFFICER_EMAIL \
    PRIOR_AUTH_TEST_OFFICER_SESSION_TOKEN \
    PRIOR_AUTH_TEST_REVIEWER_ID \
    PRIOR_AUTH_TEST_REVIEWER_EMAIL \
    PRIOR_AUTH_TEST_REVIEWER_SESSION_TOKEN \
    PRIOR_AUTH_TEST_ADMIN_ID \
    PRIOR_AUTH_TEST_ADMIN_EMAIL \
    PRIOR_AUTH_TEST_ADMIN_SESSION_TOKEN
  do
    printf 'export %s=%q\n' "$name" "${!name}"
  done
}

_setup_prior_auth_env
_status=$?
unset -f _prior_auth_field _prior_auth_login _prior_auth_members _setup_prior_auth_env
unset _root

if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  eval "unset _status; return ${_status}"
fi
exit "${_status}"
