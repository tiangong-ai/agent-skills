#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
tag="tiangong-research-forensics:local-$$"
trap 'docker image rm "$tag" >/dev/null 2>&1 || true' EXIT
case "${1:-}" in
    --cold-build) set -- --no-cache ;;
    "") set -- ;;
    *) exit 2 ;;
esac
docker build "$@" -f "$here/Dockerfile" -t "$tag" "$here/../.."
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,nosuid,nodev,mode=1777 -e HOME=/tmp "$tag"
