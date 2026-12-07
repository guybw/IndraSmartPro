#!/bin/sh
# Deploy the committed custom_components/indra to a Home Assistant OS host
# through its SSH add-on, or roll back to the newest backup.
#
#   scripts/deploy_to_ha.sh [--rollback] HOST PORT
#
# HOST is what ssh connects to (for example root@homeassistant.local) and
# PORT is the SSH add-on's port. Authentication is left to ssh: keys or a
# prompt. Nothing here prints a password, key or token.
set -eu

USAGE_EXIT=2
STAGING_NAME=.indra-staging

usage() {
    echo "usage: $0 [--rollback] HOST PORT" >&2
    exit "$USAGE_EXIT"
}

# Runs on the Home Assistant host, as: sh -c SCRIPT indra-deploy deploy|rollback.
# INDRA_CONFIG_DIR exists so the tests can stand a temporary directory in for /config.
REMOTE_SCRIPT='
set -eu
config="${INDRA_CONFIG_DIR:-/config}"
target="$config/custom_components/indra"
staging="$config/'"$STAGING_NAME"'"

installed_version() {
    sed -n "s/.*\"version\": *\"\([^\"]*\)\".*/\1/p" "$target/manifest.json" | head -n 1
}

back_up_installed() {
    [ -d "$target" ] || return 0
    version=$(installed_version)
    backup="$config/indra-backup-${version:-unknown}-$(date -u +%Y%m%dT%H%M%SZ)"
    cp -a "$target" "$backup"
    echo "Backed up the installed integration to $backup"
}

stage_upload() {
    rm -rf "$staging"
    mkdir -p "$staging"
    tar -xf - -C "$staging"
    if [ ! -f "$staging/custom_components/indra/manifest.json" ]; then
        rm -rf "$staging"
        echo "The upload has no manifest.json; nothing was changed." >&2
        exit 1
    fi
}

swap_in_staged() {
    mkdir -p "$config/custom_components"
    rm -rf "$target"
    mv "$staging/custom_components/indra" "$target"
    rm -rf "$staging"
}

restore() {
    rm -rf "$target"
    if [ -n "$1" ]; then
        cp -a "$1" "$target"
    fi
}

newest_backup() {
    for dir in "$config"/indra-backup-*; do
        [ -d "$dir" ] && printf "%s %s\n" "${dir##*-}" "$dir"
    done | sort | tail -n 1 | cut -d " " -f 2-
}

deploy() {
    backup=""
    back_up_installed
    stage_upload
    swap_in_staged
    if ! ha core check; then
        restore "$backup"
        echo "ha core check failed; the previous version is back in place." >&2
        exit 1
    fi
    ha core restart
}

rollback() {
    backup=$(newest_backup)
    if [ -z "$backup" ]; then
        echo "No indra-backup-* directory in $config; nothing was changed." >&2
        exit 1
    fi
    restore "$backup"
    echo "Restored $backup"
    ha core restart
}

"$1"
'

# Wraps $1 in single quotes for the remote shell, whatever it contains.
single_quote() {
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

remote_command() {
    printf "%s\n" "sh -c $(single_quote "$REMOTE_SCRIPT") indra-deploy $1"
}

# Untracked files are ignored: git archive ships HEAD only, so they never reach
# the host, and refusing on them would block a deploy without protecting it.
refuse_dirty_tree() {
    if [ -n "$(git -C "$1" status --porcelain --untracked-files=no)" ]; then
        echo "The working tree has uncommitted changes; commit or discard them first." >&2
        exit 1
    fi
}

mode=deploy
if [ "${1:-}" = "--rollback" ]; then
    mode=rollback
    shift
fi
[ "$#" -eq 2 ] || usage
host=$1
port=$2
case "$port" in
    '' | *[!0-9]*) usage ;;
esac

repo=$(cd "$(dirname "$0")/.." && pwd)

if [ "$mode" = rollback ]; then
    ssh -p "$port" "$host" "$(remote_command rollback)" < /dev/null
    exit 0
fi

refuse_dirty_tree "$repo"
echo "Deploying $(git -C "$repo" rev-parse --short HEAD) to $host"
git -C "$repo" archive HEAD custom_components/indra \
    | ssh -p "$port" "$host" "$(remote_command deploy)"
