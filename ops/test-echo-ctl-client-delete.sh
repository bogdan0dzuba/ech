#!/usr/bin/env bash
# Issue 627: echo-ctl client-delete: аргументы проверяются до python, apply идет только после свежей проверенной копии, флаг исполнения
# живет только в окружении одного процесса, наружу (публичный журнал Actions) идет одна строка итога. Root не нужен: python, релиз и
# копия заменены заглушками, данных нет.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
LOG=$T/ctl.log
eval "$(grep -E '^(log|die)\(\) \{' "$here/echo-ctl")"
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^client_delete() {/,/^}/p; /^load_token_env() {/,/^}/p' "$here/echo-ctl")"
KEY=$(printf 'k%.0s' {1..43}); RCPT=age1$(printf 'q%.0s' {1..58})
ETC=$T/etc; mkdir "$ETC"; PREV=$(printf 'p%.0s' {1..43}); printf 'TOKEN_ENC_KEY=%s\nTOKEN_ENC_KEY_PREV=%s\n' "$KEY" "$PREV" > "$ETC/token.env"; printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_S3_SECRET=s3cret\n' "$RCPT" > "$ETC/backup.env"
[[ "$(type -t log)$(type -t die)$(type -t client_delete)" == functionfunctionfunction ]] || fail "функции не найдены в echo-ctl"

SHA=$(printf 'c%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs; BACKUP=$T/backup
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
printf '#!/bin/sh\necho "backup $1" >> "%s/calls"\n[ "$1" != run ] || { date -u +%%FT%%TZ > "%s/began"; sleep 1; }\n[ "$1" != "$(cat "%s/broken" 2>/dev/null)" ]\n' "$T" "$T" "$T" > "$BACKUP"; chmod +x "$BACKUP"
release_api() { [[ "$1" == "$SHA" ]] || die "не текущий релиз"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
CID=0a1b2c3d-1111-4222-8333-444455556666; REQ=9f8e7d6c-1111-4222-8333-444455556666; W=octocat-bot:123456
MODE=ok
run_py_as_echo() {
  shift 2
  if [[ "$*" == "-m alembic current" ]]; then echo "${HEADS:-0164 (head)}"; return 0; fi
  echo python >> "$T/calls"
  printf '%s\n' "$@" > "$T/args"
  printf 'flag=%s\nrcpt=%s\nkey=%s\n' "${ECHO_CLIENT_DELETE_APPLY:-}" "${ECHO_DELETION_AGE_RECIPIENT:-}" "${TOKEN_ENC_KEY:-}${TOKEN_ENC_KEY_PREV:+,$TOKEN_ENC_KEY_PREV}" > "$T/env"
  case "$MODE" in
    ok) echo 'dry-run: {"tables": {"site": 41}}'; echo "итог: dry-run request=$REQ from=2026-12-26T10:29:00+00:00 to=2027-01-13T10:29:00+00:00 revoked=no live_access=connection,telegram accounts=1 rows=812" ;;
    refused) echo 'client_delete: отказ plan_mismatch: числа строк изменились у kuhni' >&2; return 2 ;;
    db) echo 'client_delete: ошибка базы OperationalError 55P03, исход неизвестен' >&2; return 3 ;;
    leak) echo 'Traceback postgresql+psycopg://echo_app:TOPSECRET@h/echo клиент kuhni ivan@kuhni.ru' >&2; return 1 ;;
    mixed) echo "итог: apply request=$REQ name=кухни ivan@kuhni.ru" ;;
  esac
}
try() { rm -f "$T/args" "$T/env" "$T/calls"; : > "$LOG"; rc=0; ( client_delete "$@" ) >"$T/o" 2>&1 || rc=$?; }
args() { printf '%s\n' -m echo_api.client_delete "$@" | cmp -s - "$T/args" || fail "аргументы: $(cat "$T/args")"; }

# 1. шаги без удаления: ни флага, ни ключей, ни копии; наружу только строка итога
for step in dry-run verify; do
  try $step "$CID" - "$W"; [[ $rc == 0 ]] || fail "$step: код $rc: $(cat "$T/o")"
  args $step "$CID"
  [[ "$(cat "$T/env")" == $'flag=\nrcpt=\nkey=' && "$(cat "$T/calls")" == python ]] || fail "$step: лишнее окружение или копия: $(cat "$T/env" "$T/calls")"
done
grep -q "client-delete verify: клиент $CID, $W: итог: dry-run request=$REQ .*live_access=connection,telegram accounts=1 rows=812, код 0$" "$T/o" || fail "вывод: $(cat "$T/o")"
! grep -q '"site"' "$T/o" && grep -q '"site": 41' "$LOG" || fail "числа по таблицам: только в журнал сервера"
try list - - "$W"; [[ $rc == 0 && "$(cat "$T/env")" == $'flag=\nrcpt=\nkey=' ]] || fail "list: $rc $(cat "$T/o")"; args list
# 2. отзыв: флаг и ключ платформы только в окружении процесса
try revoke "$CID" "$REQ" "$W"; [[ $rc == 0 ]] || fail "revoke: $rc $(cat "$T/o")"; args revoke "$CID" --request "$REQ"
[[ "$(cat "$T/env")" == "flag=1"$'\n'"rcpt="$'\n'"key=$KEY,$PREV" ]] || fail "revoke: окружение"
! grep -q "$KEY" "$T/args" "$T/o" "$LOG" || fail "ключ платформы виден"
# 3. удаление: проверка восстановления, копия, проверка копии и только потом python с флагом и открытым ключом владельца
try apply "$CID" "$REQ" "$W"; [[ $rc == 0 ]] || fail "apply: $rc $(cat "$T/o")"
[[ "$(tr '\n' ' ' < "$T/calls")" == "backup gate backup run backup verify-remote python " ]] || fail "порядок: $(cat "$T/calls")"
at=$(tail -n 1 "$T/args"); [[ "$at" =~ ^20[0-9-]{8}T[0-9:]{8}Z$ ]] || fail "время копии: $at"
[[ ! "$at" > "$(cat "$T/began")" ]] || fail "время копии взято после ее снятия: копия казалась бы свежее, чем есть"
args apply "$CID" --request "$REQ" --backup-at "$at"
[[ "$(cat "$T/env")" == "flag=1"$'\n'"rcpt=$RCPT"$'\n'"key=" ]] || fail "apply: окружение $(cat "$T/env")"
try apply-overdue "$CID" "$REQ" "$W"; [[ $rc == 0 && "$(tail -n 1 "$T/args")" == --overdue ]] || fail "apply-overdue"
[[ -z "${ECHO_CLIENT_DELETE_APPLY:-}${TOKEN_ENC_KEY:-}" ]] && ! grep -rq ECHO_CLIENT_DELETE_APPLY "$ETC" || fail "флаг остался после команды"
# 4. без любой из трех проверок копии python не запускается
for bad in gate run verify-remote; do
  echo "$bad" > "$T/broken"; try apply "$CID" "$REQ" "$W"; [[ $rc != 0 && ! -e "$T/args" ]] || fail "копия не прошла ($bad), а удаление запущено"
done; rm "$T/broken"
sed -i.bak '/RECIPIENT/d' "$ETC/backup.env"; try apply "$CID" "$REQ" "$W"; [[ $rc != 0 && ! -e "$T/calls" ]] || grep -qx 'backup gate' "$T/calls" || fail "без ключа владельца"
[[ ! -e "$T/args" ]] || fail "без ключа владельца python запущен"; mv "$ETC/backup.env.bak" "$ETC/backup.env"
chmod -x "$BACKUP"; try apply "$CID" "$REQ" "$W"; [[ $rc != 0 && ! -e "$T/args" ]] && grep -q 'копирование не настроено' "$T/o" || fail "нет копирования"; chmod +x "$BACKUP"
# 5. неверные аргументы до python и копии не доходят
for bad in "list $CID - $W" "list - $REQ $W" "dry-run - - $W" "apply - $REQ $W" "drop $CID - $W" "apply $CID - $W" "apply $CID kuhni $W" "dry-run $CID $REQ $W" "dry-run kuhni - $W" "dry-run ${CID^^} - $W" "revoke $CID - $W" "revoke $CID; $REQ $W" "revoke $CID $REQ octocat" "verify $CID - -x:1"; do
  # shellcheck disable=SC2086  # слова намеренно разделяются
  try $bad; [[ $rc != 0 && ! -e "$T/args" && ! -e "$T/calls" ]] || fail "аргументы приняты: $bad"
done
# 6. отказ и сбой: наружу только код, ни имени, ни почты, ни строки подключения
MODE=refused; try apply "$CID" "$REQ" "$W"; [[ $rc == 2 ]] && grep -q 'отказ plan_mismatch, код 2$' "$T/o" || fail "отказ: $rc $(cat "$T/o")"; ! grep -q kuhni "$T/o" || fail "утечка в отказе"
MODE=db; try apply "$CID" "$REQ" "$W"; [[ $rc == 3 ]] && grep -q 'ошибка базы OperationalError, исход неизвестен: запустите verify, код 3$' "$T/o" || fail "ошибка базы: $(cat "$T/o")"
try revoke "$CID" "$REQ" "$W"; grep -q 'ошибка базы OperationalError, доступы могли быть отозваны частично: повторите revoke, код 3$' "$T/o" || fail "ошибка базы в отзыве: $(cat "$T/o")"
try dry-run "$CID" - "$W"; grep -q 'ошибка базы OperationalError, код 3$' "$T/o" || fail "ошибка базы в сухом прогоне: $(cat "$T/o")"
MODE=leak; try apply "$CID" "$REQ" "$W"; grep -q ': исход неизвестен: запустите verify, код 1$' "$T/o" || fail "сбой apply: $(cat "$T/o")"
try verify "$CID" - "$W"; [[ $rc == 1 ]] && grep -q 'ответа нет' "$T/o" || fail "сбой: $rc $(cat "$T/o")"
for w in TOPSECRET kuhni ivan@ postgresql Traceback; do ! grep -q -- "$w" "$T/o" || fail "утечка в канал SSH: $w"; done
! grep -q TOPSECRET "$LOG" || fail "пароль базы в журнале сервера"
MODE=mixed; try verify "$CID" - "$W"; ! grep -q 'кухни\|ivan@' "$T/o" || fail "лишний текст в строке итога вышел наружу"
# 7. миграции не на head: python удаления не запускается
MODE=ok HEADS=0024; try apply "$CID" "$REQ" "$W"; [[ $rc != 0 && ! -e "$T/calls" ]] || fail "не head: принято"
# 8. ветка и список команд; постоянно флаг не включить; workflow передает шаги
grep -q 'client_delete "\$2" "\$3" "\$4" "\$5" || rc=\$?' "$here/echo-ctl" && grep -q 'exit "\$rc" ;;' <<< "$(grep -A1 'client_delete "\$2"' "$here/echo-ctl")" && grep -q '| client-delete ШАГ КЛИЕНТ ЗАЯВКА КТО |' "$here/echo-ctl" || fail "нет ветки или команды в списке"
grep -qx 'ECHO_CLIENT_DELETE_APPLY 0' "$here/echo-ctl" || fail "флаг исполнения можно включить надолго"
wf=$here/../.github/workflows/launch-api.yml
grep -q 'options: \[не выбран, list, dry-run, revoke, apply, apply-overdue, verify\]' "$wf" && grep -qF '"$ctl client-delete $DELETE_STEP $DELETE_CLIENT $DELETE_REQUEST $who"' "$wf" || fail "launch-api.yml не передает client-delete"
echo "OK: client-delete"
