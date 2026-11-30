#!/usr/bin/env bash
# The demo user of the platform (D23): a ServiceAccount in the users namespace. Every
# ServiceAccount there is in the group system:serviceaccounts:<users namespace>, which the
# chart binds to the Roles jobplatform-submitter and jobplatform-viewer.
source "$(dirname "$0")/../lib.sh"

log "User $DEMO_USER in namespace $USERS_NAMESPACE"
"$ROOT/environment/user.sh" add "$DEMO_USER"
"$ROOT/environment/user.sh" token "$DEMO_USER" > /dev/null
echo "token for $DEMO_USER stored in ${KJOB_TOKEN_FILE:-$HOME/.config/kjob/token}"
