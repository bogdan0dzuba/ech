#!/usr/bin/env bash
# Issue 462: зависшая команда под sudo снимается целиком. Песочница ops/test-echo-sysupdate.sh заменяет runuser заглушкой и сироту не
# видит, поэтому здесь чистая Ubuntu 26.04 (как на сервере) с настоящими runuser, timeout, sudo и sudo-rs. Нужен docker.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
if [[ "${1:-}" != inner ]]; then
  # у каждого timeout в echo-sysupdate есть --kill-after: SIGTERM там игнорируется и наследуется
  bad=$(grep -nE '(^|[^_a-zA-Z-])timeout [^-]' "$here/echo-sysupdate" | grep -vE '^[0-9]+: *#' || true)
  [[ -z "$bad" ]] || fail "timeout без --kill-after в echo-sysupdate: $bad"
  bad=$(grep -nE 'runuser -u echo-deploy' "$here/echo-sysupdate" | grep -v 'setsid timeout --kill-after=10 "\$limit" runuser' || true)
  [[ -z "$bad" ]] || fail "команда от echo-deploy мимо as_deploy в echo-sysupdate: $bad"
  exec docker run --rm --init --network host -v "$here:/work/ops:ro" "${IMAGE:-mirror.gcr.io/library/ubuntu:26.04}" bash /work/ops/test-sysupdate-timeout.sh inner
fi

if ! command -v sudo-rs >/dev/null || ! command -v pkill >/dev/null; then
  apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends sudo sudo-rs procps >/dev/null
fi
id echo-deploy >/dev/null 2>&1 || useradd -m echo-deploy
body() { sed -n '/^as_deploy() {/,/^}/p' "$here/$1"; }
[[ -n "$(body echo-sysupdate)" && "$(body echo-sysupdate)" == "$(body root-apply.sh)" ]] || fail "as_deploy в echo-sysupdate и root-apply.sh должна совпадать"
eval "$(body echo-sysupdate)"
cat > /usr/local/bin/probe <<'P'
#!/bin/bash
case "$1" in
  ok) echo current=1; echo "лишнее" >&2 ;;
  bad) exit 7 ;;
  hang) exec 9>/run/probe.lock; flock 9; echo current=1; sleep 300 ;;   # как status, который держит блокировку и ждет потомка
esac
P
chmod 755 /usr/local/bin/probe; echo 'echo-deploy ALL=(root) NOPASSWD: /usr/local/bin/probe' > /etc/sudoers.d/probe; chmod 440 /etc/sudoers.d/probe
trap '' PIPE HUP INT TERM   # как в echo-sysupdate
base=$PATH
for impl in "$(readlink -f "$(command -v sudo.ws || command -v sudo)")" "$(command -v sudo-rs)"; do
  d=$(mktemp -d); chmod 755 "$d"; ln -s "$impl" "$d/sudo"; export PATH=$d:$base
  sudo --version | head -1
  out=$(as_deploy 20 /usr/local/bin/probe ok 2>&1) || fail "$impl: обычная команда не прошла"
  [[ "$out" == current=1 ]] || fail "$impl: вывод обычной команды: $out"
  rc=0; as_deploy 20 /usr/local/bin/probe bad || rc=$?
  [[ $rc == 7 ]] || fail "$impl: код команды потерян: $rc"
  rc=0; as_deploy 20 /usr/bin/id || rc=$?
  [[ $rc != 0 ]] || fail "$impl: чужая команда разрешена"
  t0=$SECONDS; rc=0; out=$(as_deploy 2 /usr/local/bin/probe hang) || rc=$?
  [[ "$out" == current=1 ]] || fail "$impl: зависшая команда не запустилась: $out"
  [[ $rc == 124 || $rc == 137 ]] || fail "$impl: код зависшей команды: $rc"
  (( SECONDS - t0 < 20 )) || fail "$impl: ждали зависшую команду $((SECONDS - t0)) с"
  # убитый процесс исчезает из списка не мгновенно, а зомби (Z) уже ничего не держит
  for _ in {1..50}; do
    left=$(ps -eo stat=,args= | awk '$1 !~ /^Z/ && /probe|sleep 300/ && !/awk/')
    [[ -n "$left" ]] || break
    sleep 0.1
  done
  [[ -z "$left" ]] || fail "$impl: остались процессы: $left"
  flock -w 5 /run/probe.lock true || fail "$impl: блокировка не освобождена"
done
echo "зависшая команда под sudo снимается целиком: все проверки прошли"
