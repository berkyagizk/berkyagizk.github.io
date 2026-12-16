#!/usr/bin/env bash
# V2A verification uses HEAD's build inputs. The existing checkout is shallow.
set -euo pipefail

[[ "$GITHUB_ACTIONS" == true && "$GITHUB_EVENT_NAME" == push &&
   "$GITHUB_REF" == refs/heads/ci/linux-css-verification &&
   "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]
[[ "$(uname -m)" == x86_64 && "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]
grep -qx 'VERSION_ID="24.04"' /etc/os-release

repo="$(git rev-parse --show-toplevel)"
helper="$repo/scripts/verify_linux_css.py"
uid="$(id -u)"
gid="$(id -g)"
parent_net="$(readlink /proc/self/ns/net)"
[[ "$uid" != 0 && -d "$RUNNER_TEMP" ]]
printf 'Verified event commit %s\n' "$GITHUB_SHA"
printf 'Runner image %s %s\n' "${ImageOS:-unknown}" "${ImageVersion:-unknown}"
cat /etc/os-release
uname -m
getconf GNU_LIBC_VERSION

# Fail before downloading if this image cannot create a private network namespace.
# Only the namespace/loopback setup runs as root. Package code runs as the runner UID.
if ! sudo -n /usr/bin/unshare --net -- /bin/true; then
  printf 'Private network namespaces are unavailable; refusing an unisolated run.\n' >&2
  exit 1
fi
umask 077
work="$(mktemp -d -- "$RUNNER_TEMP/portfolio-linux-css.XXXXXXXX")"
cleanup() {
  local status=$?
  trap - EXIT
  rm -rf -- "$work"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

/usr/bin/timeout -k 10s 290s /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
  /usr/bin/python3.12 -I -B "$helper" prepare "$repo" "$work" "$GITHUB_SHA"

# The verifier checks the actual namespace, interfaces and privileges before executing
# Node or pnpm. The HTTPS relay in that namespace only serves preverified local bytes.
/usr/bin/timeout -k 15s 480s /usr/bin/sudo -n /usr/bin/unshare --net -- \
  /usr/bin/env -i PATH=/usr/bin:/bin /bin/bash --noprofile --norc -euc '
    /usr/sbin/ip link set lo up
    exec /usr/bin/setpriv --reuid="$1" --regid="$2" --clear-groups \
      --bounding-set=-all --no-new-privs \
      /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
      /usr/bin/python3.12 -I -B "$3" verify "$4" "$5"
  ' namespace "$uid" "$gid" "$helper" "$work" "$parent_net"
