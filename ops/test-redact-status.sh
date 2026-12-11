#!/usr/bin/env bash
# Проверка ops/redact-status.sh: в выводе не остается логинов, отпечатка rcpt и имени хоста (Issue 180). Значения вымышленные.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
in=$'== несекретные настройки (значения)\nECHO_SIGNUP=allowlist\nECHO_SIGNUP_ALLOWLIST=testlogin1,testlogin2\nOTHER_X=secretish\n== копии\nrestore-verified: 2026-01-01T00:00:00Z selftest=ok tables=3 rows=5 rcpt=0123456789abcdef\nkey-confirmed: 2026-01-01T00:00:00Z key=confirmed rcpt=0123456789abcdef\nlast-ok: 2026-01-01 db_sha256=abc123\nUser echo-deploy may run the following commands on fake-host-1:\n    (root) NOPASSWD: /opt/echo/bin/deploy-switch\n'
out=$("$here/redact-status.sh" <<< "$in")
for bad in testlogin1 testlogin2 0123456789abcdef secretish fake-host-1 abc123; do
  grep -q "$bad" <<< "$out" && fail "в выводе осталось $bad"
done
grep -qx 'ECHO_SIGNUP: allowlist' <<< "$out" || fail "режим ECHO_SIGNUP потерян"
grep -qx 'ECHO_SIGNUP_ALLOWLIST: задан' <<< "$out" || fail "нет пометки «задан»"
grep -q '^restore-verified: 2026-01-01T00:00:00Z selftest=ok' <<< "$out" || fail "отметка restore-verified испорчена (server-verify ищет ее по началу строки)"
grep -q '^key-confirmed: [0-9]' <<< "$out" || fail "key-confirmed испорчен"
grep -q 'NOPASSWD: /opt/echo/bin/deploy-switch' <<< "$out" || fail "правило sudo потеряно"
grep -q 'may run the following commands on' <<< "$out" && fail "остался хвост «on хост»"
echo "redact-status: все проверки прошли"
