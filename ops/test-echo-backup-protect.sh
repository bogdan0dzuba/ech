#!/usr/bin/env bash
# Issue 18: echo-backup protect-check на подставном curl (сети нет). Нужен root. PostgreSQL и rclone не нужны.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/dir"
rec=$(age-keygen 2>/dev/null | sed -n 's/^# public key: //p')
KEYID=AKIATESTKEY12 SECRET='sEcr3t/Key+value=ABCDEF'
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_ENDPOINT=https://s3.example.test\nBACKUP_S3_BUCKET=echo-test\nBACKUP_S3_KEY_ID=%s\nBACKUP_S3_SECRET=%s\n' "$rec" "$KEYID" "$SECRET" > "$T/backup.env"
chmod 600 "$T/backup.env"
# подставной curl: ответ по сценарию из $T/scn (строки «versioning=КОД|ТЕЛО» и «object-lock=КОД|ТЕЛО»), argv и stdin пишет в файлы
cat > "$T/curl" <<'STUB'
#!/bin/bash
T=$(dirname "$0")
printf '%s\n' "$*" >> "$T/argv"; cat > "$T/stdin.$$"; cat "$T/stdin.$$" >> "$T/stdin"; rm -f "$T/stdin.$$"
url=${*: -1}; res=${url##*\?}
line=$(grep "^$res=" "$T/scn" || true); line=${line#*=}
printf '%s\n%s' "${line#*|}" "${line%%|*}"
STUB
chmod +x "$T/curl"
sed -e "s#^CONF=.*#CONF=$T/backup.env#" -e "s#^DIR=.*#DIR=$T/dir#" -e "s#^CURL=.*#CURL=$T/curl#" "$here/echo-backup" > "$T/eb"; chmod +x "$T/eb"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
VER_ON='<VersioningConfiguration><Status>Enabled</Status></VersioningConfiguration>'
VER_OFF='<VersioningConfiguration/>'
LOCK_ON='<ObjectLockConfiguration><ObjectLockEnabled>Enabled</ObjectLockEnabled><Rule><DefaultRetention><Mode>COMPLIANCE</Mode><Days>30</Days></DefaultRetention></Rule></ObjectLockConfiguration>'
LOCK_NONE='<Error><Code>ObjectLockConfigurationNotFoundError</Code></Error>'
run() {  # run ОЖИДАЕМЫЙ_КОД ПРОВЕРОЧНОЕ_ИМЯ  (сценарий в $T/scn)
  local want=$1 name=$2 rc=0
  : > "$T/argv"; : > "$T/stdin"; rm -f "$T/dir/protect"
  "$T/eb" protect-check 2>"$T/err" || rc=$?
  [[ $rc == "$want" ]] || { cat "$T/err" >&2; fail "$name: код $rc, ожидался $want"; }
}
printf 'versioning=200|%s\nobject-lock=404|%s\n' "$VER_OFF" "$LOCK_NONE" > "$T/scn"
run 1 "защиты нет"; grep -q 'level=none versioning=off lock=off' "$T/dir/protect" || fail "отметка protect не записана: $(cat "$T/dir/protect")"
printf 'versioning=200|%s\nobject-lock=404|%s\n' "$VER_ON" "$LOCK_NONE" > "$T/scn"
run 2 "версионирование без блокировки"; grep -q 'level=partial versioning=Enabled lock=off' "$T/dir/protect" || fail "versioning=Enabled не записано"
grep -q 'ЧАСТИЧНАЯ' "$T/err" || fail "нет предупреждения о частичной защите"
printf 'versioning=200|%s\nobject-lock=200|%s\n' "$VER_ON" "$LOCK_ON" > "$T/scn"
run 0 "блокировка включена"; grep -q 'level=full .*lock=Enabled_режим=COMPLIANCE_дней=30_лет=0' "$T/dir/protect" || fail "параметры блокировки не записаны: $(cat "$T/dir/protect")"
# приемка PR 269 («сломай»): блокировка без срока по умолчанию и GOVERNANCE НЕ полная защита (ключ сервера их снимает или объекты без срока)
LOCK_NORULE='<ObjectLockConfiguration><ObjectLockEnabled>Enabled</ObjectLockEnabled></ObjectLockConfiguration>'
LOCK_GOV='<ObjectLockConfiguration><ObjectLockEnabled>Enabled</ObjectLockEnabled><Rule><DefaultRetention><Mode>GOVERNANCE</Mode><Days>30</Days></DefaultRetention></Rule></ObjectLockConfiguration>'
LOCK_YEARS='<ObjectLockConfiguration><ObjectLockEnabled>Enabled</ObjectLockEnabled><Rule><DefaultRetention><Mode>COMPLIANCE</Mode><Years>1</Years></DefaultRetention></Rule></ObjectLockConfiguration>'
LOCK_ZERO='<ObjectLockConfiguration><ObjectLockEnabled>Enabled</ObjectLockEnabled><Rule><DefaultRetention><Mode>COMPLIANCE</Mode><Days>0</Days></DefaultRetention></Rule></ObjectLockConfiguration>'
for c in "$LOCK_NORULE" "$LOCK_GOV" "$LOCK_ZERO"; do
  printf 'versioning=200|%s\nobject-lock=200|%s\n' "$VER_OFF" "$c" > "$T/scn"
  run 2 "блокировка не полная"; grep -q 'level=partial' "$T/dir/protect" || fail "level=partial не записан: $(cat "$T/dir/protect")"
  grep -q 'ЧАСТИЧНАЯ' "$T/err" || fail "нет предупреждения о частичной защите"
done
printf 'versioning=200|%s\nobject-lock=200|%s\n' "$VER_OFF" "$LOCK_YEARS" > "$T/scn"
run 0 "COMPLIANCE со сроком в годах"; grep -q 'level=full' "$T/dir/protect" || fail "срок в годах не засчитан"
printf 'versioning=501|<Error><Code>NotImplemented</Code></Error>\nobject-lock=501|<Error><Code>NotImplemented</Code></Error>\n' > "$T/scn"
run 3 "хранилище не поддерживает"; grep -q 'NotImplemented' "$T/err" || fail "код ошибки хранилища не показан"
grep -q 'считать копии НЕ защищенными' "$T/err" || fail "«нет данных» не превращено в предупреждение"
printf 'versioning=403|<Error><Code>AccessDenied</Code></Error>\nobject-lock=404|%s\n' "$LOCK_NONE" > "$T/scn"
run 3 "доступ запрещен"
printf 'versioning=200|мусор\nobject-lock=404|%s\n' "$LOCK_NONE" > "$T/scn"
run 1 "ответ без Status означает «никогда не включалось»"
printf 'versioning=200|<Status>Evil;rm -rf</Status>\nobject-lock=404|%s\n' "$LOCK_NONE" > "$T/scn"
run 3 "неожиданное значение Status не принимается за ответ"
# ключи не в аргументах curl (их читают все пользователи), а в stdin; значения не в журнале
! grep -qF "$SECRET" "$T/argv" || fail "секретный ключ в аргументах curl"
! grep -qF "$KEYID" "$T/argv" || fail "ID ключа в аргументах curl"
grep -qF "$SECRET" "$T/stdin" || fail "ключ не передан через stdin"
! grep -qF "$SECRET" "$T/err" || fail "секретный ключ в журнале"
grep -q -- '--aws-sigv4 aws:amz:us-east-1:s3' "$T/argv" || fail "подпись или регион по умолчанию не заданы"
grep -q 'https://s3.example.test/echo-test/?versioning' "$T/argv" || fail "неверный адрес запроса"
# только чтение: ни одного метода кроме GET (curl без -X и без данных)
! grep -qE -- '(^| )(-X|--request|-d|--data|-T|--upload-file) ' "$T/argv" || fail "запрос не только чтения"
# без S3 в настройках: «нет данных», не успех
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\n' "$rec" "$T/remote" > "$T/backup2.env"; chmod 600 "$T/backup2.env"
sed "s#^CONF=.*#CONF=$T/backup2.env#" "$T/eb" > "$T/eb2"; chmod +x "$T/eb2"
"$T/eb2" protect-check 2>/dev/null && fail "protect-check без S3 прошел" || true
echo "echo-backup protect-check: все проверки прошли"
