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
# Обходы: пробелы вокруг «=», отступ, export, rcpt после табуляции и в кавычках (вымышленные значения)
in2=$'== несекретные настройки (значения)\n  ECHO_SIGNUP_ALLOWLIST = fakelogin3\n\texport ECHO_SIGNUP_ALLOWLIST="fakelogin4"\nECHO_SIGNUP = "allowlist"\n== копии\nkey-confirmed: 2026-01-01T00:00:00Z key=confirmed\trcpt=fedcba9876543210\nrestore-verified: 2026-01-01T00:00:00Z selftest=ok rcpt="fedcba9876543210" db_sha256 = zz99\n'
out2=$("$here/redact-status.sh" <<< "$in2")
for bad in fakelogin3 fakelogin4 fedcba9876543210 zz99; do
  grep -q "$bad" <<< "$out2" && fail "обход: в выводе осталось $bad"
done
grep -qx 'ECHO_SIGNUP: allowlist' <<< "$out2" || fail "обход: режим ECHO_SIGNUP с пробелами и кавычками потерян"
grep -q '^key-confirmed: 2026-01-01T00:00:00Z key=confirmed' <<< "$out2" || fail "обход: key-confirmed испорчен"
echo "redact-status: все проверки прошли"
