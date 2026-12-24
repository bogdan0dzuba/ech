#!/usr/bin/env bash
# Проверка drill (решение 75): echo-backup drill-init | drill-off | drill-restore | drill-finish и оркестратор echo-ctl backup-drill.
# Нужен root, PostgreSQL (запущен), age, rclone. Боевая база echo не нужна и не трогается: имена баз заменены, хранилище заменено папкой.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
LIVE=echo_drilltest_live; DRILL=echo_drilltest
T=$(mktemp -d); chmod 755 "$T"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
pgq() { runuser -u postgres -- psql -X -qAt -d postgres -c "$1"; }
pgd() { runuser -u postgres -- psql -X -qAt -d "$1" -c "$2"; }
runuser -u postgres -- true 2>/dev/null || fail "нет пользователя postgres"
made_role=0
if [[ -z "$(pgq "SELECT 1 FROM pg_roles WHERE rolname='echo_app'")" ]]; then
  runuser -u postgres -- psql -X -q -d postgres -c "CREATE ROLE echo_app NOLOGIN"; made_role=1
fi
cleanup() {
  for d in "$LIVE" "$DRILL"; do runuser -u postgres -- dropdb --if-exists "$d" >/dev/null 2>&1 || true; done
  if [[ $made_role == 1 ]]; then runuser -u postgres -- psql -X -q -d postgres -c "DROP ROLE IF EXISTS echo_app" >/dev/null 2>&1 || true; fi
  rm -rf "$T"
}
trap cleanup EXIT
mkdir -p "$T/dir" "$T/remote" "$T/clients/clients/c1" "$T/etc"
echo "документ клиента" > "$T/clients/clients/c1/a.txt"
age-keygen -o "$T/key" 2>/dev/null
rec=$(age-keygen -y "$T/key")
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\n' "$rec" "$T/remote" > "$T/backup.env"; chmod 600 "$T/backup.env"
sed -e "s#^CONF=.*#CONF=$T/backup.env#" -e "s#^DIR=.*#DIR=$T/dir#" -e "s#^CLIENTS_ROOT=.*#CLIENTS_ROOT=$T/clients#" -e "s#^SECRET_DIR=.*#SECRET_DIR=$T/etc#" \
    -e "s#^LIVE_DB=.*#LIVE_DB=$LIVE#" -e "s#^DRILL_DB=.*#DRILL_DB=$DRILL#" "$here/echo-backup" > "$T/eb"
chmod +x "$T/eb"
eb() { "$T/eb" "$@" 2>"$T/err"; }
newest_manifest() { ls -1 "$T/remote/sets"/set-*.manifest | tail -n1; }
# Манифест новейшего комплекта пересчитан по объектам в хранилище, как сделал бы тот, у кого есть доступ к хранилищу (sync=1: еще и запись сервера last-ok)
reseal() {
  local sync=$1 m db fl h
  m=$(newest_manifest); db="$T/remote/db/$(sed -n 's/^db=//p' "$m")"; fl="$T/remote/files/$(sed -n 's/^files=//p' "$m")"
  sed -i -e "s/^db_bytes=.*/db_bytes=$(stat -c %s "$db")/" -e "s/^db_sha256=.*/db_sha256=$(sha256sum "$db" | cut -d' ' -f1)/" \
         -e "s/^files_bytes=.*/files_bytes=$(stat -c %s "$fl")/" -e "s/^files_sha256=.*/files_sha256=$(sha256sum "$fl" | cut -d' ' -f1)/" "$m"
  h=$(sha256sum "$m" | cut -d' ' -f1)
  printf '%s  %s\n' "$h" "$(basename "$m")" > "$m.sha256"
  if [[ $sync == 1 ]]; then sed -i -e "s/manifest_sha256=.*/manifest_sha256=$h/" -e "s/db_sha256=[0-9a-f]*/db_sha256=$(sha256sum "$db" | cut -d' ' -f1)/" "$T/dir/last-ok"; fi
}
runuser -u postgres -- dropdb --if-exists "$LIVE"; runuser -u postgres -- dropdb --if-exists "$DRILL"
runuser -u postgres -- createdb "$LIVE"
pgd "$LIVE" "CREATE TABLE t(id int, v text); INSERT INTO t SELECT g, 'x'||g FROM generate_series(1,100) g; CREATE SCHEMA finance; CREATE TABLE finance.fin_x(id int, amount bigint); INSERT INTO finance.fin_x VALUES (1,100),(2,200);" >/dev/null

# 1. без включения: код 4, ничего не создано
rc=0; eb drill-restore || rc=$?; [[ $rc == 4 ]] || fail "drill-restore без включения: код $rc, ожидался 4"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill создана без включения"
eb run || fail "run до включения (копия только на ключ владельца)"
old=$(ls -1 "$T/remote/db"/*.dump.age | tail -n1)

# 2. drill-init: ключ 0600, строка в настройках, повтор ничего не меняет, ключ владельца не тронут
eb drill-init || fail "drill-init"
[[ $(stat -c '%U:%a' "$T/etc/backup-verify.key") == root:600 ]] || fail "права ключа проверки"
[[ $(stat -c '%a' "$T/backup.env") == 600 ]] || fail "права настроек после drill-init"
[[ "$(grep -c '^BACKUP_AGE_VERIFY_RECIPIENT=' "$T/backup.env")" == 1 ]] || fail "строка получателя проверки не одна"
grep -q "^BACKUP_AGE_RECIPIENT=$rec\$" "$T/backup.env" || fail "ключ владельца в настройках изменен"
cp "$T/etc/backup-verify.key" "$T/vkey.saved"; cp "$T/backup.env" "$T/backup.saved"
eb drill-init || fail "повторный drill-init"
cmp -s "$T/etc/backup-verify.key" "$T/vkey.saved" || fail "повторный drill-init заменил ключ"
cmp -s "$T/backup.env" "$T/backup.saved" || fail "повторный drill-init изменил настройки"
[[ -z "$(find "$T/etc" "$T" -maxdepth 1 -name '.verify-key.*' -o -maxdepth 1 -name '.backup-env.*' | head -n1)" ]] || fail "остались временные файлы"

# 2а. сигнал завершает drill-init и drill-off, а не продолжает после уборки (Issue #415): код 143, временных файлов нет, ключ и настройки прежние
mkdir "$T/bin" "$T/slow"; chmod 777 "$T/slow"   # pg_restore идет от postgres
for c in age-keygen chmod rclone pg_restore dropdb shred; do
  printf '#!/bin/bash\nif [[ -e "%s" ]]; then : > "%s"; sleep "$(cat "%s")"; fi\nexec "%s" "$@"\n' "$T/slow/$c" "$T/slow/$c.on" "$T/slow/$c" "$(command -v "$c")" > "$T/bin/$c"
done
chmod 755 "$T/bin" "$T"/bin/*
sed "s#^export LC_ALL=C PATH=.*#export LC_ALL=C PATH=$T/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin#" "$T/eb" > "$T/ebs"; chmod +x "$T/ebs"
wait_for() { local _; for _ in $(seq 1 300); do eval "$1" && return 0; sleep 0.1; done; return 1; }
# env: SIGINT, который родитель велел игнорировать (так в CI), bash перехватить не может
sig_test() {  # sig_test ШАГ СИГНАЛ group|script СЕКУНДЫ КОМАНДА [АРГУМЕНТЫ]: сигнал во время шага; код выхода в SIGRC
  local step=$1 sig=$2 whom=$3 pid; echo "$4" > "$T/slow/$step"; rm -f "$T/slow/$step.on" "$T/sigrc"
  ( rc=0; setsid -w env --default-signal=INT "$T/ebs" "${@:5}" 2>"$T/err" || rc=$?; echo "$rc" > "$T/sigrc" ) 2>/dev/null &
  wait_for '[[ -e "$T/slow/'"$step"'.on" ]]' || fail "$5: шаг $step не начался"
  pid=$(pgrep -fo -- "/bash $T/ebs $5")
  if [[ $whom == group ]]; then kill -"$sig" -- "-$(ps -o pgid= -p "$pid" | tr -d ' ')"; else kill -"$sig" "$pid"; fi
  wait_for '[[ -s "$T/sigrc" ]]' || fail "$5: не завершилась после SIG$sig"
  rm -f "$T/slow/$step"; SIGRC=$(cat "$T/sigrc")
}
same_state() {
  cmp -s "$T/etc/backup-verify.key" "$T/vkey.saved" && cmp -s "$T/backup.env" "$T/backup.saved" || fail "$1: ключ или настройки изменены"
  no_tmp "$1"
}
no_tmp() { ! compgen -G "$T/etc/.verify-key.*" >/dev/null && ! compgen -G "$T/.backup-env.*" >/dev/null || fail "$1: остались временные файлы"; }
for sc in "TERM 143 script" "HUP 129 script" "INT 130 script" "TERM 143 group"; do
  read -r sig code whom <<< "$sc"
  sig_test chmod "$sig" "$whom" 1 drill-off
  [[ $SIGRC == "$code" ]] || fail "drill-off: код $SIGRC после SIG$sig ($whom), ожидался $code"
  same_state "drill-off, SIG$sig ($whom)"
  mv "$T/etc/backup-verify.key" "$T/vkey.away"; grep -v '^BACKUP_AGE_VERIFY_RECIPIENT=' "$T/backup.saved" > "$T/backup.env"
  sig_test age-keygen "$sig" "$whom" 1 drill-init
  [[ $SIGRC == "$code" ]] || fail "drill-init: код $SIGRC после SIG$sig ($whom), ожидался $code"
  [[ ! -e "$T/etc/backup-verify.key" ]] || fail "drill-init: ключ создан после SIG$sig ($whom)"
  ! grep -q VERIFY "$T/backup.env" || fail "drill-init: настройки изменены после SIG$sig ($whom)"
  no_tmp "drill-init, SIG$sig ($whom)"
  cp "$T/backup.saved" "$T/backup.env"; mv "$T/vkey.away" "$T/etc/backup-verify.key"
done
# прерванный между ключом и настройками drill-init заканчивает повтор, ключ тот же
grep -v '^BACKUP_AGE_VERIFY_RECIPIENT=' "$T/backup.saved" > "$T/backup.env"
sig_test chmod TERM script 1 drill-init; [[ $SIGRC == 143 ]] || fail "drill-init (настройки): код $SIGRC"
! grep -q VERIFY "$T/backup.env" || fail "drill-init: настройки изменены после сигнала"; no_tmp "drill-init (настройки)"
eb drill-init || fail "повтор прерванного drill-init"; same_state "повтор прерванного drill-init"

# 3. копия, сделанная до включения, ключом проверки не читается
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "старая копия: код $rc"
grep -q 'до включения проверки' "$T/err" || fail "нет понятного сообщения про копию до включения"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill осталась после сбоя"

# 4. новая копия читается обоими ключами; проверка проходит; база удаляется drill-finish
sleep 1.2   # имена копий по секундам: вторая копия не должна затереть первую
eb run || fail "run после включения"
new=$(ls -1 "$T/remote/db"/*.dump.age | tail -n1)
[[ "$new" != "$old" ]] || fail "новая копия затерла прежнюю (одна секунда)"
age -d -i "$T/key" "$new" | head -c 5 | grep -q PGDMP || fail "ключ владельца не читает новую копию"
age -d -i "$T/etc/backup-verify.key" "$new" | head -c 5 | grep -q PGDMP || fail "ключ проверки не читает новую копию"
eb drill-restore || { cat "$T/err" >&2; fail "drill-restore"; }
[[ "$(pgd "$DRILL" "SELECT count(*) FROM t")" == 100 ]] || fail "в echo_drill таблица t не 100 строк"
[[ "$(pgd "$DRILL" "SELECT tableowner FROM pg_tables WHERE tablename='t'")" == echo_app ]] || fail "таблицы не у echo_app"
grep -q 'tables=2 live=2 data=есть' "$T/dir/drill-pending" || fail "в drill-pending нет сверки таблиц: $(cat "$T/dir/drill-pending")"
eb drill-finish tokens 0 || fail "drill-finish tokens 0"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill не удалена"
grep -q 'tokens=прочитаны' "$T/dir/drill-ok" || fail "нет drill-ok"
[[ ! -e "$T/dir/drill-fail" && ! -e "$T/dir/drill-pending" ]] || fail "остались drill-fail или drill-pending"
# нет данных по токенам (код 3) не ложь: восстановление проверено
eb drill-restore || fail "второй drill-restore"; eb drill-finish tokens 3 || fail "drill-finish tokens 3"
grep -q 'tokens=нет-данных' "$T/dir/drill-ok" || fail "код 3: нет честной отметки"
# непрочитанные токены (код 1) и код 2: сбой, drill-ok не подменяется
eb drill-restore || fail "третий drill-restore"
rc=0; eb drill-finish tokens 1 || rc=$?; [[ $rc == 1 ]] || fail "drill-finish tokens 1 должен вернуть 1"
grep -q 'этап=tokens код=1' "$T/dir/drill-fail" || fail "нет drill-fail"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill не удалена после сбоя токенов"
rc=0; eb drill-finish restore 1 || rc=$?; [[ $rc == 1 ]] || fail "drill-finish restore 1"
rc=0; eb drill-finish tokens 0 || rc=$?; [[ $rc == 1 ]] || fail "tokens 0 без drill-pending принят (нельзя отметить успех без восстановления)"
for bad in "x 0" "tokens abc" "tokens 0 1" "tokens -1"; do
  # shellcheck disable=SC2086
  rc=0; eb drill-finish $bad || rc=$?; [[ $rc != 0 ]] || fail "drill-finish принял '$bad'"
done

# 4а. сигнал в drill-restore и verify-remote: код 143, скачанного и базы проверки не остается; каталог живой проверки уборка не трогает (Issue #415)
sig_test rclone TERM group 60 verify-remote; [[ $SIGRC == 143 ]] || fail "verify-remote: код $SIGRC после SIGTERM"
! compgen -G "$T/dir/.verify.*" >/dev/null || fail "verify-remote: остался каталог после SIGTERM"
echo 4 > "$T/slow/pg_restore"; rm -f "$T/slow/pg_restore.on" "$T/sigrc"
( rc=0; setsid -w env --default-signal=INT "$T/ebs" drill-restore 2>"$T/err" || rc=$?; echo "$rc" > "$T/sigrc" ) 2>/dev/null &
wait_for '[[ -e "$T/slow/pg_restore.on" ]]' || fail "drill-restore: восстановление не началось"
"$T/eb" sweep 2>"$T/err.sweep" || fail "sweep во время drill-restore"
compgen -G "$T/dir/.drill.*" >/dev/null || fail "sweep удалил каталог живой проверки"
wait_for '[[ -s "$T/sigrc" ]]' || fail "drill-restore не завершился"; rm -f "$T/slow/pg_restore"
[[ "$(cat "$T/sigrc")" == 0 ]] || { cat "$T/err" >&2; fail "уборка сломала живую проверку"; }
eb drill-finish tokens 0 || fail "drill-finish после уборки"
sig_test pg_restore TERM group 60 drill-restore; [[ $SIGRC == 143 ]] || fail "drill-restore: код $SIGRC после SIGTERM"
! compgen -G "$T/dir/.drill.*" >/dev/null || fail "drill-restore: остался каталог после SIGTERM"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill осталась после SIGTERM"
# второй сигнал (Ctrl-C) во время уборки ее не обрывает: база и каталог убраны, код прежний. Не TERM: на нем runuser сам убивает дочернюю через 2 с
echo 60 > "$T/slow/pg_restore"; rm -f "$T/slow/pg_restore.on" "$T/sigrc"
( rc=0; setsid -w env --default-signal=INT "$T/ebs" drill-restore 2>"$T/err" || rc=$?; echo "$rc" > "$T/sigrc" ) 2>/dev/null &
wait_for '[[ -e "$T/slow/pg_restore.on" ]]' || fail "второй сигнал: восстановление не началось"
pid=$(ps -o pgid= -p "$(pgrep -fo -- "/bash $T/ebs drill-restore")" | tr -d ' ')
echo 2 > "$T/slow/dropdb"; rm -f "$T/slow/dropdb.on"; kill -TERM -- "-$pid"
wait_for '[[ -e "$T/slow/dropdb.on" ]]' || fail "второй сигнал: уборка не началась"
kill -INT -- "-$pid"
wait_for '[[ -s "$T/sigrc" ]]' || fail "второй сигнал: drill-restore не завершился"; rm -f "$T/slow/pg_restore" "$T/slow/dropdb"
[[ "$(cat "$T/sigrc")" == 143 ]] || fail "второй сигнал: код $(cat "$T/sigrc"), ожидался 143"
! compgen -G "$T/dir/.drill.*" >/dev/null || fail "второй сигнал оборвал уборку: остался каталог"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "второй сигнал оборвал уборку: осталась база"
# selftest прерван еще на уборке чужого остатка: код 143, а не ошибка в самой уборке; временного каталога не остается
echo x > "$T/dir/plain.old000"; mkdir "$T/tmpd"
TMPDIR=$T/tmpd sig_test shred TERM script 1 selftest "$T/key"; [[ $SIGRC == 143 ]] || { cat "$T/err" >&2; fail "selftest: код $SIGRC после SIGTERM на уборке остатка"; }
[[ -z "$(ls -A "$T/tmpd")" ]] || fail "selftest: остался временный каталог"
rm -f "$T/dir/plain.old000"
# живая проверка закончилась и убрала свой каталог сама, пока sweep_stale до него шла: не ошибка, следующий остаток убран
mkdir -p "$T/race/.drill.a" "$T/race/.drill.b"
{ echo 'set -Eeuo pipefail; DIR=$1; log() { :; }'; sed -n '/^sweep_stale() {/,/^}/p' "$here/echo-backup"
  echo 'set -T; trap '"'"'if [[ $BASH_COMMAND == *"exec {fd}<"* && ! -e $DIR/hit ]]; then : > "$DIR/hit"; rm -rf "$DIR/.drill.a"; fi'"'"' DEBUG'
  echo 'sweep_stale; trap - DEBUG; echo жив >&2'; } > "$T/race.sh"
bash "$T/race.sh" "$T/race" 2>"$T/err" || { cat "$T/err" >&2; fail "sweep_stale упала на каталоге, который исчез сам"; }
[[ -e "$T/race/hit" ]] || fail "гонка с исчезнувшим каталогом не воспроизведена"
grep -qx жив "$T/err" || fail "sweep_stale потеряла stderr"
[[ ! -e "$T/race/.drill.b" ]] || fail "sweep_stale остановилась на исчезнувшем каталоге"

# 5. набор таблиц не совпал с боевой базой: сбой, база удалена
pgd "$LIVE" "CREATE TABLE extra_after_copy(id int)" >/dev/null
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "расхождение таблиц: код $rc"
grep -q 'набор таблиц' "$T/err" || fail "нет сообщения о расхождении таблиц"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill осталась при расхождении"
pgd "$LIVE" "DROP TABLE extra_after_copy" >/dev/null

# 5б. архив файлов без каталога clients не принимается (копия есть, но пустая по существу)
fl=$(ls -1 "$T/remote/files"/*.tar.age | tail -n1); cp "$fl" "$T/fl.saved"; cp "$fl.sha256" "$T/fl.sha.saved"
mkdir -p "$T/other/x"; echo y > "$T/other/x/f"
tar -cf - -C "$T/other" x | age -r "$rec" -r "$(age-keygen -y "$T/etc/backup-verify.key")" -o "$fl"
printf '%s  %s\n' "$(sha256sum "$fl" | cut -d' ' -f1)" "$(basename "$fl")" > "$fl.sha256"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "подмененный архив файлов принят"
grep -q 'не совпала с манифестом' "$T/err" || fail "подмену файлов без манифеста не заметили"
m=$(newest_manifest); cp "$m" "$T/m.saved"; cp "$m.sha256" "$T/m.sha.saved"; cp "$T/dir/last-ok" "$T/lastok.saved"
reseal 1   # манифест и запись сервера пересчитаны: остается проверка содержимого архива
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "архив файлов без clients принят"
grep -q 'нет каталога clients' "$T/err" || fail "нет сообщения про отсутствие clients"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill осталась после сбоя проверки файлов"
cp "$T/fl.saved" "$fl"; cp "$T/fl.sha.saved" "$fl.sha256"; cp "$T/m.saved" "$m"; cp "$T/m.sha.saved" "$m.sha256"; cp "$T/lastok.saved" "$T/dir/last-ok"

# 5в. подмена копии в хранилище вместе с ее sha256 (старая валидная копия под именем новой): запись сервера не совпадает
cp "$new" "$T/new.saved"; cp "$new.sha256" "$T/new.sha.saved"
prev=$(ls -1 "$T/remote/db"/*.dump.age | head -n1)
[[ "$prev" != "$new" ]] || fail "нет второй копии для подмены"
cp "$prev" "$new"; printf '%s  %s\n' "$(sha256sum "$new" | cut -d' ' -f1)" "$(basename "$new")" > "$new.sha256"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "подмененная копия принята"
grep -q 'не совпала с манифестом' "$T/err" || fail "подмену копии при прежнем манифесте не заметили"
m=$(newest_manifest); cp "$m" "$T/m.saved"; cp "$m.sha256" "$T/m.sha.saved"
reseal 0   # хранилище подменено целиком вместе с манифестом: остается запись сервера
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "подмена копии вместе с манифестом принята"
grep -q 'записью сервера' "$T/err" || fail "нет сообщения о несовпадении с записью сервера"
cp "$T/new.saved" "$new"; cp "$T/new.sha.saved" "$new.sha256"; cp "$T/m.saved" "$m"; cp "$T/m.sha.saved" "$m.sha256"

# 5г. комплект сделан для другого ключа проверки: отвергается, даже если манифест и запись сервера пересчитаны
m=$(newest_manifest); cp "$m" "$T/m.saved"; cp "$m.sha256" "$T/m.sha.saved"; cp "$T/dir/last-ok" "$T/lastok.saved"
sed -i 's/^verify_key_id=.*/verify_key_id=0123456789abcdef/' "$m"; reseal 1
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "комплект для другого ключа проверки принят"
grep -q 'другого ключа проверки' "$T/err" || fail "нет сообщения про ключ проверки комплекта"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "база drill осталась после сбоя ключа проверки"
cp "$T/m.saved" "$m"; cp "$T/m.sha.saved" "$m.sha256"; cp "$T/lastok.saved" "$T/dir/last-ok"

# 6. остаток прежней базы drill удаляется, поврежденная копия и старая копия отвергаются
runuser -u postgres -- createdb "$DRILL"
eb drill-restore || fail "drill-restore поверх остатка"
eb drill-finish tokens 0 || fail "finish после остатка"
cp "$new" "$T/new.saved"; cp "$new.sha256" "$T/new.sha.saved"
printf 'x' >> "$new"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "поврежденная копия принята"
cp "$T/new.saved" "$new"
# комплект старше 36 ч: единственный манифест с давней меткой
mkdir "$T/sets.keep"; mv "$T/remote/sets"/* "$T/sets.keep/"
m=$(ls -1 "$T/sets.keep"/set-*.manifest | tail -n1)
sed -e 's/20[0-9]\{6\}T[0-9]\{6\}Z/20200101T000000Z/g' "$m" > "$T/remote/sets/set-20200101T000000Z.manifest"
cp "$new" "$T/remote/db/db-20200101T000000Z.dump.age"; cp "$(ls -1 "$T/remote/files"/*.tar.age | tail -n1)" "$T/remote/files/files-20200101T000000Z.tar.age"
printf '%s  %s\n' "$(sha256sum "$T/remote/sets/set-20200101T000000Z.manifest" | cut -d' ' -f1)" set-20200101T000000Z.manifest > "$T/remote/sets/set-20200101T000000Z.manifest.sha256"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "комплект старше 36 ч принят"
grep -q 'старше' "$T/err" || fail "нет сообщения про возраст"
rm -rf "$T/remote/sets"/* "$T/remote/db/db-20200101T000000Z.dump.age" "$T/remote/files/files-20200101T000000Z.tar.age"; mv "$T/sets.keep"/* "$T/remote/sets/"; rmdir "$T/sets.keep"
# копия до введения манифеста: комплектом не считается
mv "$T/remote/sets" "$T/sets.away"; mkdir "$T/remote/sets"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "копия без манифеста принята"
grep -q 'нет манифестов' "$T/err" || fail "нет сообщения про отсутствие манифестов"
rmdir "$T/remote/sets"; mv "$T/sets.away" "$T/remote/sets"

# 7. ключ проверки: симлинк, права, чужой ключ
mv "$T/etc/backup-verify.key" "$T/etc/real.key"; ln -s "$T/etc/real.key" "$T/etc/backup-verify.key"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "симлинк вместо ключа проверки принят"
rm "$T/etc/backup-verify.key"; mv "$T/etc/real.key" "$T/etc/backup-verify.key"
chmod 644 "$T/etc/backup-verify.key"; rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "ключ 0644 принят"
chmod 600 "$T/etc/backup-verify.key"
age-keygen -o "$T/etc/backup-verify.key.other" 2>/dev/null; cp "$T/etc/backup-verify.key" "$T/vkey.keep"; cp "$T/etc/backup-verify.key.other" "$T/etc/backup-verify.key"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "чужой ключ вместо ключа проверки принят"
cp "$T/vkey.keep" "$T/etc/backup-verify.key"; rm -f "$T/etc/backup-verify.key.other"
# получатель проверки равен ключу владельца или не похож на ключ: любая команда останавливается
sed "s#^BACKUP_AGE_VERIFY_RECIPIENT=.*#BACKUP_AGE_VERIFY_RECIPIENT=$rec#" "$T/backup.env" > "$T/b3.env"; chmod 600 "$T/b3.env"
sed "s#^CONF=.*#CONF=$T/b3.env#" "$T/eb" > "$T/eb3"; chmod +x "$T/eb3"
"$T/eb3" run 2>/dev/null && fail "run принял совпадающий получатель проверки" || true
sed "s#^BACKUP_AGE_VERIFY_RECIPIENT=.*#BACKUP_AGE_VERIFY_RECIPIENT=age1коротко#" "$T/backup.env" > "$T/b4.env"; chmod 600 "$T/b4.env"
sed "s#^CONF=.*#CONF=$T/b4.env#" "$T/eb" > "$T/eb4"; chmod +x "$T/eb4"
"$T/eb4" run 2>/dev/null && fail "run принял неверный получатель проверки" || true

# 7б. функция роли приложения в боевой базе не вызывается от postgres (search_path, класс CVE-2018-1058)
PW=/tmp/echo-drill-pwned-$$; rm -f "$PW"
pgd "$LIVE" "CREATE FUNCTION public.quote_ident(name) RETURNS text LANGUAGE plpgsql AS \$f\$ BEGIN EXECUTE format('COPY (SELECT 1) TO PROGRAM %L', 'touch $PW'); RETURN pg_catalog.quote_ident(\$1::text); END \$f\$" >/dev/null
eb drill-restore || { cat "$T/err" >&2; fail "drill-restore с чужой функцией quote_ident"; }
[[ ! -e "$PW" ]] || fail "функция из public боевой базы выполнена от postgres (search_path)"
eb drill-finish tokens 0 || fail "finish после проверки search_path"
pgd "$LIVE" "DROP FUNCTION public.quote_ident(name)" >/dev/null; rm -f "$PW"

# 7в. открытое соединение к echo_drill не мешает удалению, итог записан (dropdb --force)
eb drill-restore || fail "drill-restore перед проверкой удаления"
( runuser -u postgres -- psql -X -qAt -d "$DRILL" -c "SELECT pg_sleep(60)" >/dev/null 2>&1 ) & holder=$!
sleep 1
eb drill-finish tokens 0 || { cat "$T/err" >&2; fail "drill-finish при открытом соединении к echo_drill"; }
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='$DRILL'")" ]] || fail "echo_drill осталась при открытом соединении"
grep -q 'tokens=прочитаны' "$T/dir/drill-ok" || fail "нет drill-ok после удаления при открытом соединении"
wait "$holder" 2>/dev/null || true

# 7г. рассогласование ключа и настроек = сбой, а не «не включено» (код 4)
cp "$T/backup.env" "$T/backup.keep"
grep -v '^BACKUP_AGE_VERIFY_RECIPIENT=' "$T/backup.keep" > "$T/backup.env"; chmod 600 "$T/backup.env"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "ключ есть, строки нет: код $rc, ожидался 1"
grep -q 'рассогласованы' "$T/err" || fail "нет сообщения о рассогласовании"
cp "$T/backup.keep" "$T/backup.env"; chmod 600 "$T/backup.env"
mv "$T/etc/backup-verify.key" "$T/etc/vk.moved"
rc=0; eb drill-restore || rc=$?; [[ $rc == 1 ]] || fail "строка есть, ключа нет: код $rc"
mv "$T/etc/vk.moved" "$T/etc/backup-verify.key"

# 8. drill-off: ключ удален, новые копии только на ключ владельца
eb drill-off || fail "drill-off"
[[ ! -e "$T/etc/backup-verify.key" ]] || fail "ключ проверки не удален"
! grep -q VERIFY "$T/backup.env" || fail "строка получателя проверки осталась"
[[ $(stat -c '%a' "$T/backup.env") == 600 ]] || fail "права настроек после drill-off"
sleep 1.2; eb run || fail "run после drill-off"
last=$(ls -1 "$T/remote/db"/*.dump.age | tail -n1)
age -d -i "$T/key" "$last" | head -c 5 | grep -q PGDMP || fail "ключ владельца не читает копию после drill-off"
age -d -i "$T/vkey.keep" "$last" 2>/dev/null | head -c 5 | grep -q PGDMP && fail "старый ключ проверки читает копию после drill-off" || true
rc=0; eb drill-restore || rc=$?; [[ $rc == 4 ]] || fail "после drill-off код $rc, ожидался 4"

# 9. echo-ctl backup-drill: порядок вызовов и коды (echo-backup и вложенный echo-ctl подменены заглушками)
mkdir -p "$T/opt/bin" "$T/log"
sed -e "s#^ROOT=.*#ROOT=$T/opt#" -e "s#^LOGDIR=.*#LOGDIR=$T/log#" -e "s#^DRILL_LOCK=.*#DRILL_LOCK=$T/lock/drill.lock#" "$here/echo-ctl" > "$T/ctl"; chmod +x "$T/ctl"
cat > "$T/opt/bin/echo-backup" <<STUB
#!/bin/bash
echo "backup \$*" >> "$T/calls"
case "\$1" in
  drill-restore) exit \$(cat "$T/rc-restore") ;;
  drill-finish) [[ "\$2" == tokens && ( "\$3" == 0 || "\$3" == 3 ) ]] && exit 0 || exit 1 ;;
esac
STUB
cat > "$T/opt/bin/echo-ctl" <<STUB
#!/bin/bash
echo "ctl \$*" >> "$T/calls"
exit \$(cat "$T/rc-token")
STUB
chmod +x "$T/opt/bin/echo-backup" "$T/opt/bin/echo-ctl"
ctl() { : > "$T/calls"; echo "$1" > "$T/rc-restore"; echo "$2" > "$T/rc-token"; local rc=0; "$T/ctl" backup-drill >"$T/out" 2>&1 || rc=$?; echo "$rc"; }
[[ "$(ctl 4 0)" == 4 ]] || fail "ctl: не включено должно давать 4"
[[ "$(cat "$T/calls")" == "backup drill-restore" ]] || fail "ctl: при коде 4 лишние вызовы: $(cat "$T/calls")"
[[ "$(ctl 1 0)" == 1 ]] || fail "ctl: сбой восстановления должен давать 1"
[[ "$(cat "$T/calls")" == $'backup drill-restore\nbackup drill-finish restore 1' ]] || fail "ctl: сбой восстановления, вызовы: $(cat "$T/calls")"
[[ "$(ctl 0 0)" == 0 ]] || fail "ctl: успех должен давать 0"
[[ "$(cat "$T/calls")" == $'backup drill-restore\nctl backup-token-check echo_drill\nbackup drill-finish tokens 0' ]] || fail "ctl: порядок вызовов успеха: $(cat "$T/calls")"
[[ "$(ctl 0 3)" == 0 ]] || fail "ctl: токены без данных (3) не должны давать сбой"
[[ "$(ctl 0 1)" == 1 ]] || fail "ctl: нечитаемые токены должны давать 1"
[[ "$(ctl 0 2)" == 1 ]] || fail "ctl: нет ключа токенов (2) должно давать 1"
# 9б. по SSH только собственные строки с отметкой времени (в выводе pg_restore бывают строки данных); код 5 при занятой блокировке
cat > "$T/opt/bin/echo-backup" <<STUB
#!/bin/bash
echo "backup \$*" >> "$T/calls"
case "\$1" in
  drill-restore) echo 'DETAIL:  Key (email)=(secret@example.org) already exists.' >&2; echo 'CONTEXT:  COPY t, line 1: "секретная строка"' >&2
                 echo '2026-12-14T00:00:00Z восстановлено без подробностей' >&2; exit 1 ;;
  drill-finish) exit 1 ;;
esac
STUB
rc=0; "$T/ctl" backup-drill >"$T/stdout" 2>"$T/stderr" || rc=$?
[[ $rc == 1 ]] || fail "ctl: сбой восстановления дал код $rc"
cat "$T/stdout" "$T/stderr" > "$T/both"
! grep -q 'secret@example.org\|секретная строка' "$T/both" || fail "строки данных из вывода pg_restore ушли в вывод по SSH"
grep -q 'восстановлено без подробностей' "$T/both" || fail "собственная строка echo-backup потеряна"
grep -q 'secret@example.org' "$T/log/ctl.log" || fail "полный вывод не сохранен в журнале сервера"
mkdir -p "$T/lock"; ( flock -x 8; sleep 5 ) 8>"$T/lock/drill.lock" & lh=$!
sleep 1
rc=0; "$T/ctl" backup-drill >/dev/null 2>&1 || rc=$?
[[ $rc == 5 ]] || fail "ctl: занятая блокировка должна давать 5, а не $rc"
kill "$lh" 2>/dev/null || true; wait "$lh" 2>/dev/null || true
echo "echo-backup drill: все проверки прошли"
