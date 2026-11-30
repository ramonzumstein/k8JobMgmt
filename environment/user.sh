#!/usr/bin/env bash
# Users of the job API (D23). A user is a ServiceAccount in the users namespace.
#   user.sh add <name>     create the ServiceAccount
#   user.sh del <name>     delete it. Its tokens stop working within auth.cacheSeconds (30).
#   user.sh token <name>   print a token for the audience job-api and store it in
#                          ~/.config/kjob/token (KJOB_TOKEN_FILE). Lifetime: TOKEN_DURATION.
# Rights come from the groups in the chart values auth.submitterGroups and auth.viewerGroups.
source "$(dirname "$0")/lib.sh"
need kubectl

usage() { echo "usage: $0 add|del|token <name>" >&2; exit 2; }
[ "$#" -eq 2 ] || usage
action="$1" name="$2"
[[ "$name" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || { echo "invalid user name: $name" >&2; exit 2; }
TOKEN_DURATION="${TOKEN_DURATION:-24h}"
token_file="${KJOB_TOKEN_FILE:-$HOME/.config/kjob/token}"

case "$action" in
  add)
    kubectl create namespace "$USERS_NAMESPACE" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    kubectl -n "$USERS_NAMESPACE" create serviceaccount "$name" --dry-run=client -o yaml |
      kubectl apply -f -
    ;;
  del)
    kubectl -n "$USERS_NAMESPACE" delete serviceaccount "$name"
    ;;
  token)
    token="$(kubectl -n "$USERS_NAMESPACE" create token "$name" --audience=job-api \
      --duration="$TOKEN_DURATION")"
    dir="$(dirname "$token_file")"
    [ -d "$dir" ] || (umask 077 && mkdir -p "$dir")  # a directory it makes is private
    (umask 077 && printf '%s\n' "$token" > "$token_file")
    chmod 600 "$token_file"  # also when the file existed before
    printf '%s\n' "$token"
    ;;
  *) usage ;;
esac
