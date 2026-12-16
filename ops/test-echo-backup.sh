#!/usr/bin/env bash
# Проверка echo-backup на временных путях: нужен root, PostgreSQL (запущен), age, rclone. Хранилище заменено папкой.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/dir" "$T/remote" "$T/clients/clients/c1" "$T/etc"
echo "документ клиента" > "$T/clients/clients/c1/a.txt"
age-keygen -o "$T/key" 2>/dev/null
rec=$(age-keygen -y "$T/key")
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\n' "$rec" "$T/remote" > "$T/backup.env"; chmod 600 "$T/backup.env"
sed -e "s#^CONF=.*#CONF=$T/backup.env#" -e "s#^DIR=.*#DIR=$T/dir#" -e "s#^CLIENTS_ROOT=.*#CLIENTS_ROOT=$T/clients#" -e "s#^SECRET_DIR=.*#SECRET_DIR=$T/etc#" \
    -e "s#install -d -m 0750 -o echo -g echo#install -d -m 0750#" "$here/echo-backup" > "$T/eb"
chmod +x "$T/eb"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
pgq() { runuser -u postgres -- psql -X -qAt -d postgres -c "$1"; }
runuser -u postgres -- true 2>/dev/null || fail "нет пользователя postgres"
# роль приложения нужна, чтобы проверить владельца таблиц после восстановления
if [[ -z "$(pgq "SELECT 1 FROM pg_roles WHERE rolname='echo_app'")" ]]; then
  runuser -u postgres -- psql -X -q -d postgres -c "CREATE ROLE echo_app NOLOGIN"
  made_role=1
fi
cleanup_role() { if [[ "${made_role:-0}" == 1 ]]; then runuser -u postgres -- psql -X -q -d postgres -c "DROP ROLE IF EXISTS echo_app" >/dev/null 2>&1 || true; fi; }
trap 'cleanup_role; rm -rf "$T"' EXIT
# 1. полный круг на пробной базе
"$T/eb" selftest "$T/key" 2>/dev/null || fail "selftest"
[[ -s "$T/dir/restore-verified" ]] || fail "нет отметки restore-verified"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname LIKE 'echo_selftest%'")" ]] || fail "пробные базы не удалены"
[[ -z "$(ls "$T/remote/selftest" 2>/dev/null)" ]] || fail "пробные файлы в хранилище не удалены"
"$T/eb" gate 2>/dev/null && fail "gate прошел без подтверждения ключа (B3)" || true
"$T/eb" confirm-key 2>/dev/null || fail "confirm-key"
"$T/eb" gate 2>/dev/null || fail "gate после confirm-key"
sed "s#^BACKUP_AGE_RECIPIENT=.*#BACKUP_AGE_RECIPIENT=$(age-keygen 2>/dev/null | sed -n 's/^# public key: //p')#" "$T/backup.env" > "$T/backup2.env"; chmod 600 "$T/backup2.env"
sed "s#^CONF=.*#CONF=$T/backup2.env#" "$T/eb" > "$T/eb3"; chmod +x "$T/eb3"
"$T/eb3" gate 2>/dev/null && fail "gate принят для другого ключа" || true
# 2. чужой ключ отвергается
age-keygen -o "$T/other" 2>/dev/null
"$T/eb" selftest "$T/other" 2>/dev/null && fail "принят чужой ключ" || true
# 3. копия базы echo: создаем базу echo (пустую и с данными) только если ее нет
if [[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='echo'")" ]]; then
  runuser -u postgres -- createdb echo
  test_dbs="echo echo_restored echo_rs1 echo_rs2 echo_rs3 echo_rs4 echo_rs6 echo_rs7 echo_rs8 echo_rs9 echo_rs10 echo_rs11 echo_rs12"
  drop_test_dbs() { local d; for d in $test_dbs; do runuser -u postgres -- dropdb --if-exists --force "$d" >/dev/null 2>&1 || true; done; }
  trap 'drop_test_dbs; cleanup_role; rm -rf "$T"' EXIT
  "$T/eb" run 2>/dev/null || fail "run на пустой базе"
  runuser -u postgres -- psql -X -q -d echo -c "CREATE TABLE t(id int, v text); INSERT INTO t SELECT g, 'x'||g FROM generate_series(1,100) g; CREATE SCHEMA finance; CREATE TABLE finance.fin_x(id int, amount bigint); INSERT INTO finance.fin_x VALUES (1,100),(2,200),(3,300);"
  "$T/eb" run 2>/dev/null || fail "run"
  # B2: каталог clients подменен симлинком: root не идет по нему и не меняет владельца цели
  mkdir "$T/victim"; chown 12345:12345 "$T/victim"; mv "$T/clients/clients" "$T/clients/clients.real"; ln -s "$T/victim" "$T/clients/clients"
  "$T/eb" run 2>/dev/null && fail "run принял симлинк вместо каталога clients" || true
  [[ "$(stat -c %u "$T/victim")" == 12345 ]] || fail "владелец цели симлинка изменен"
  rm "$T/clients/clients"; mv "$T/clients/clients.real" "$T/clients/clients"
  [[ -s "$T/dir/last-ok" ]] || fail "нет last-ok"
  # выписки админки (docs/ADMIN.md, раздел 3) входят в копию файлов; симлинк вместо каталога admin отвергается
  mkdir -p "$T/clients/admin/finance"; echo "выписка" > "$T/clients/admin/finance/stmt.csv"
  "$T/eb" run 2>/dev/null || fail "run с каталогом admin"
  fnew=$(ls -1 "$T/remote/files"/*.tar.age | tail -n1)
  age -d -i "$T/key" "$fnew" | tar -tf - > "$T/members" || fail "архив файлов не читается"
  grep -q '^admin/finance/stmt.csv$' "$T/members" || fail "выписка не вошла в копию файлов"
  grep -q '^clients/c1/a.txt$' "$T/members" || fail "файлы клиентов не вошли в копию файлов"
  # секрет ключа повтора (publisher.env) входит в копию файлов, если он есть; симлинк вместо файла отвергается
  grep -q '^publisher.env$' "$T/members" && fail "publisher.env в копии, хотя файла не было"
  printf 'ECHO_MARKER_SECRET=%s\n' "$(head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '=')" > "$T/etc/publisher.env"; chmod 640 "$T/etc/publisher.env"
  "$T/eb" run 2>/dev/null || fail "run с publisher.env"
  fnew=$(ls -1 "$T/remote/files"/*.tar.age | tail -n1)
  age -d -i "$T/key" "$fnew" | tar -tf - > "$T/members" || fail "архив файлов не читается (publisher.env)"
  grep -q '^publisher.env$' "$T/members" || fail "publisher.env не вошел в копию файлов"
  age -d -i "$T/key" "$fnew" | tar -xOf - publisher.env | grep -qE '^ECHO_MARKER_SECRET=[A-Za-z0-9_-]{43}$' || fail "в копии publisher.env искажен"
  secval=$(cut -d= -f2 "$T/etc/publisher.env")
  ! grep -aqF "$secval" "$fnew" || fail "в зашифрованной копии виден открытый текст секрета"
  [[ -z "$(find "$T/dir" -maxdepth 1 -name '.stage.*' -print -quit)" ]] || fail "после копии остался промежуточный каталог с секретом"
  mv "$T/etc/publisher.env" "$T/etc/publisher.real"; ln -s "$T/etc/publisher.real" "$T/etc/publisher.env"
  "$T/eb" run 2>/dev/null && fail "run принял симлинк вместо publisher.env" || true
  rm "$T/etc/publisher.env"; mv "$T/etc/publisher.real" "$T/etc/publisher.env"
  mv "$T/clients/admin" "$T/clients/admin.real"; ln -s "$T/victim" "$T/clients/admin"
  "$T/eb" run 2>/dev/null && fail "run принял симлинк вместо каталога admin" || true
  rm "$T/clients/admin"; mv "$T/clients/admin.real" "$T/clients/admin"
  ls "$T/remote/db"/*.age >/dev/null || fail "копия базы не в хранилище"
  ls "$T/remote/files"/*.age >/dev/null || fail "копия клиентов не в хранилище"
  "$T/eb" verify-remote 2>/dev/null || fail "verify-remote"
  # открытого текста в копии нет
  newest=$(ls -1 "$T/remote/db"/*.dump.age | tail -n1)
  ! grep -aq 'x42' "$newest" || fail "в копии виден открытый текст"
  # восстановление в новую базу и сверка
  rest=$("$T/eb" restore "$newest" "$T/key" echo_restored 2>/dev/null) || fail "restore"
  grep -q '^public.t 100 ' <<< "$rest" || fail "восстановленная таблица t не 100 строк"
  grep -q '^finance.fin_x 3 ' <<< "$rest" || fail "таблица схемы finance не видна в сверке восстановления"
  [[ "$(pgq "SELECT 1")" == 1 ]]; [[ "$(runuser -u postgres -- psql -X -qAt -d echo_restored -c "SELECT tableowner FROM pg_tables WHERE tablename='t'")" == echo_app ]] || fail "таблицы после restore не у echo_app"
  # поверх существующей и в echo восстановить нельзя
  "$T/eb" restore "$newest" "$T/key" echo_restored 2>/dev/null && fail "восстановление поверх существующей базы" || true
  "$T/eb" restore "$newest" "$T/key" echo 2>/dev/null && fail "восстановление в echo" || true
  # повреждение копии: verify-remote замечает
  printf 'x' >> "$newest"
  "$T/eb" verify-remote 2>/dev/null && fail "verify-remote принял поврежденный файл" || true
  # ротация: старые копии не воскресают, воскресенье живет 8 недель
  for d in 20260101 20260104 20260120; do : > "$T/remote/db/db-${d}T020000Z.dump.age"; : > "$T/remote/db/db-${d}T020000Z.dump.age.sha256"; done
  "$T/eb" run 2>/dev/null
  [[ ! -e "$T/remote/db/db-20260101T020000Z.dump.age" ]] || fail "старая копия не удалена"
  # 3б. комплект копии (A-OPS-02, решение 97): манифест последним, проверка и восстановление только завершенного комплекта
  # ротация удаляет манифест вместе с частями комплекта
  mkdir -p "$T/remote/sets" "$T/remote/files"
  old_d=$(date -u -d '-70 days' +%Y%m%d); sun_d=$(date -u -d 'last sunday -3 weeks' +%Y%m%d)   # старше 56 суток; воскресенье в пределах 8 недель
  for d in $old_d $sun_d; do
    : > "$T/remote/sets/set-${d}T020000Z.manifest"; : > "$T/remote/sets/set-${d}T020000Z.manifest.sha256"
    : > "$T/remote/db/db-${d}T020000Z.dump.age"; : > "$T/remote/files/files-${d}T020000Z.tar.age"
  done
  sleep 1.2; "$T/eb" run 2>/dev/null || fail "run (ротация комплектов)"
  [[ ! -e "$T/remote/sets/set-${old_d}T020000Z.manifest" && ! -e "$T/remote/sets/set-${old_d}T020000Z.manifest.sha256" ]] || fail "манифест старого комплекта не удален"
  [[ ! -e "$T/remote/db/db-${old_d}T020000Z.dump.age" && ! -e "$T/remote/files/files-${old_d}T020000Z.tar.age" ]] || fail "части старого комплекта не удалены"
  [[ -e "$T/remote/sets/set-${sun_d}T020000Z.manifest" ]] || fail "манифест воскресного комплекта удален"
  rm -f "$T"/remote/sets/set-${sun_d}* "$T"/remote/db/db-${sun_d}* "$T"/remote/files/files-${sun_d}*
  # оболочка над rclone и tar: сбой по шаблону имени (обрыв между загрузками) и «файл изменился при чтении»
  mkdir "$T/bin" "$T/rsroot"; : > "$T/fail"
  cat > "$T/bin/rclone" <<SHIM
#!/bin/bash
if [[ -s "$T/fail" ]]; then pat=\$(cat "$T/fail"); for a in "\$@"; do [[ "\$a" == \$pat ]] && { echo "обрыв по шаблону \$pat" >&2; exit 1; }; done; fi
exec /usr/bin/rclone "\$@"
SHIM
  cat > "$T/bin/tar" <<SHIM
#!/bin/bash
/usr/bin/tar "\$@"; rc=\$?
[[ -e "$T/tarchg" ]] && exit 1
exit \$rc
SHIM
  chmod +x "$T/bin/rclone" "$T/bin/tar"
  sed "s#^export LC_ALL=C PATH=.*#export LC_ALL=C PATH=$T/bin:/usr/sbin:/usr/bin:/sbin:/bin#" "$T/eb" > "$T/ebf"; chmod +x "$T/ebf"
  ebf() { "$T/ebf" "$@" 2>"$T/err"; }
  newest_m() { ls -1 "$T/remote/sets"/set-*.manifest | tail -n1; }
  reseal() {  # манифест новейшего комплекта пересчитан по объектам в хранилище, как сделал бы владелец доступа к хранилищу
    local m db fl; m=$(newest_m); db="$T/remote/db/$(sed -n 's/^db=//p' "$m")"; fl="$T/remote/files/$(sed -n 's/^files=//p' "$m")"
    sed -i -e "s/^db_bytes=.*/db_bytes=$(stat -c %s "$db")/" -e "s/^db_sha256=.*/db_sha256=$(sha256sum "$db" | cut -d' ' -f1)/" \
           -e "s/^files_bytes=.*/files_bytes=$(stat -c %s "$fl")/" -e "s/^files_sha256=.*/files_sha256=$(sha256sum "$fl" | cut -d' ' -f1)/" "$m"
    printf '%s  %s\n' "$(sha256sum "$m" | cut -d' ' -f1)" "$(basename "$m")" > "$m.sha256"
  }
  expect_fail() {  # expect_fail ТЕКСТ КОМАНДА...: команда завершилась ошибкой и в сообщении есть ТЕКСТ
    local want=$1 rc=0; shift
    ebf "$@" || rc=$?; [[ $rc != 0 ]] || fail "принято, а должно быть отвергнуто ($want)"
    grep -q -- "$want" "$T/err" || { cat "$T/err" >&2; fail "нет сообщения «$want»"; }
  }
  # ротация: если манифест старого комплекта удалить не удалось, его части остаются (манифеста без частей и частей без манифеста не появляется)
  od=$(date -u -d '-80 days' +%Y%m%d)
  : > "$T/remote/sets/set-${od}T020000Z.manifest"; : > "$T/remote/sets/set-${od}T020000Z.manifest.sha256"
  : > "$T/remote/db/db-${od}T020000Z.dump.age"; : > "$T/remote/files/files-${od}T020000Z.tar.age"
  echo "*/sets/set-${od}T*.manifest" > "$T/fail"; sleep 1.2; ebf run || fail "run при сбое удаления манифеста"; : > "$T/fail"
  [[ -e "$T/remote/sets/set-${od}T020000Z.manifest" && -e "$T/remote/db/db-${od}T020000Z.dump.age" && -e "$T/remote/files/files-${od}T020000Z.tar.age" ]] \
    || fail "после сбоя удаления манифеста комплект разобран частично"
  sleep 1.2; ebf run || fail "run после сбоя удаления"
  [[ ! -e "$T/remote/sets/set-${od}T020000Z.manifest" && ! -e "$T/remote/db/db-${od}T020000Z.dump.age" && ! -e "$T/remote/files/files-${od}T020000Z.tar.age" ]] \
    || fail "следующий запуск не удалил старый комплект целиком"
  # объекты с неверной датой и чужие имена не роняют запуск
  : > "$T/remote/sets/set-20261399T000000Z.manifest"; : > "$T/remote/db/db-20261399T000000Z.dump.age"; : > "$T/remote/sets/junk.txt"
  sleep 1.2; ebf run || { cat "$T/err" >&2; fail "run с мусорными именами в хранилище"; }
  rm -f "$T/remote/sets/set-20261399T000000Z.manifest" "$T/remote/db/db-20261399T000000Z.dump.age" "$T/remote/sets/junk.txt"
  runuser -u postgres -- psql -X -q -d echo -c "CREATE TABLE public.alembic_version(version_num varchar(32) PRIMARY KEY); INSERT INTO public.alembic_version VALUES ('rev0042')"
  # завершенный комплект: манифест с общей меткой, хешами, схемой и ключом
  sleep 1.2; ebf run || fail "run (комплект)"
  m1=$(newest_m); set1=$(basename "$m1" .manifest); set1=${set1#set-}
  grep -qx 'echo-backup-manifest 1' "$m1" && grep -qx "set=$set1" "$m1" && grep -qx 'schema=rev0042' "$m1" && grep -qx "key_id=$(printf '%s' "$rec" | sha256sum | cut -c1-16)" "$m1" \
    && grep -qx 'verify_key_id=none' "$m1" && grep -qx "db=db-$set1.dump.age" "$m1" && grep -qx "files=files-$set1.tar.age" "$m1" && grep -qx 'tar_code=0' "$m1" || fail "манифест комплекта неполон: $(cat "$m1")"
  grep -qx "db_sha256=$(sha256sum "$T/remote/db/db-$set1.dump.age" | cut -d' ' -f1)" "$m1" || fail "хеш базы в манифесте не совпал"
  grep -q " set=$set1 manifest_sha256=$(sha256sum "$m1" | cut -d' ' -f1)\$" "$T/dir/last-ok" || fail "запись сервера last-ok без метки комплекта и суммы манифеста"
  ebf verify-remote || { cat "$T/err" >&2; fail "verify-remote завершенного комплекта"; }
  grep -q "завершенный комплект $set1" "$T/err" || fail "verify-remote не назвал комплект"
  # данных и файлов в манифесте нет: только имена, размеры, хеши, метки
  ! grep -aq 'документ клиента\|x42' "$m1" || fail "в манифесте видны данные"
  # файлы менялись при чтении (tar код 1): комплект завершен, но манифест и проверка это показывают
  touch "$T/tarchg"; sleep 1.2; ebf run || fail "run при tar код 1"; rm -f "$T/tarchg"
  grep -qx 'tar_code=1' "$(newest_m)" || fail "tar код 1 не записан в манифест"
  ebf verify-remote || fail "verify-remote при tar код 1"; grep -q 'менялись во время копирования' "$T/err" || fail "нет предупреждения про tar код 1"
  m2=$(newest_m); set2=$(basename "$m2" .manifest); set2=${set2#set-}
  cp "$T/dir/last-ok" "$T/lastok.2"
  # ОБРЫВ 1 (сценарий карточки A-OPS-02): база загружена, файлы нет. Свежая база без файлов того же запуска комплектом не считается
  echo '*/files/files-*.tar.age' > "$T/fail"; sleep 1.2
  ebf run && fail "run при обрыве загрузки файлов вернул успех"
  : > "$T/fail"
  orph=$(ls -1 "$T/remote/db"/db-*.dump.age | tail -n1); [[ "$orph" != *"$set2"* ]] || fail "нет свежей базы без файлов (сценарий не воспроизведен)"
  [[ "$(newest_m)" == "$m2" ]] || fail "манифест появился без файлов"
  cmp -s "$T/dir/last-ok" "$T/lastok.2" || fail "last-ok изменен после неудачного запуска"
  ebf verify-remote || fail "verify-remote при остатке прерванной копии"
  grep -q "завершенный комплект $set2" "$T/err" || fail "проверка взяла не последний завершенный комплект"
  grep -q 'новее последнего завершенного комплекта' "$T/err" || fail "нет предупреждения об остатке прерванной копии"
  rest=$(ebf restore-set latest "$T/key" echo_rs1 "$T/rsroot/1") || { cat "$T/err" >&2; fail "restore-set latest"; }
  grep -q "комплект $set2 восстановлен" "$T/err" || fail "restore-set взял не завершенный комплект"
  grep -q '^public.t 100 ' <<< "$rest" || fail "restore-set: таблица t"
  [[ -f "$T/rsroot/1/clients/c1/a.txt" && "$(cat "$T/rsroot/1/clients/c1/a.txt")" == "документ клиента" ]] || fail "restore-set: файлы клиента не восстановлены"
  # ОБРЫВ 2: база и файлы загружены, манифеста нет (сама сумма манифеста лежит, манифест нет)
  echo '*/sets/*.manifest' > "$T/fail"; sleep 1.2
  ebf run && fail "run при обрыве загрузки манифеста вернул успех"
  : > "$T/fail"
  [[ "$(newest_m)" == "$m2" ]] || fail "манифест есть, хотя загрузка оборвана"
  ebf verify-remote || fail "verify-remote при комплекте без манифеста"; grep -q "завершенный комплект $set2" "$T/err" || fail "взят комплект без манифеста"
  # никакого завершенного комплекта: свежие база и файлы без манифеста проверку не проходят
  mkdir "$T/sets.away"; mv "$T/remote/sets"/* "$T/sets.away/"
  expect_fail 'нет манифестов' verify-remote
  expect_fail 'нет манифестов' restore-set latest "$T/key" echo_rs2 "$T/rsroot/2"
  mv "$T/sets.away"/* "$T/remote/sets/"; rmdir "$T/sets.away"
  # потеря части, подмена части, подмена манифеста и его суммы
  sleep 1.2; ebf run || fail "run (комплект для подмен)"; m=$(newest_m); set3=$(basename "$m" .manifest); set3=${set3#set-}
  db3="$T/remote/db/db-$set3.dump.age"; fl3="$T/remote/files/files-$set3.tar.age"
  cp "$fl3" "$T/fl3.saved"; cp "$fl3.sha256" "$T/fl3.sha.saved"; cp "$db3" "$T/db3.saved"; cp "$m" "$T/m3.saved"; cp "$m.sha256" "$T/m3.sha.saved"
  back() { cp "$T/fl3.saved" "$fl3"; cp "$T/fl3.sha.saved" "$fl3.sha256"; cp "$T/db3.saved" "$db3"; cp "$T/m3.saved" "$m"; cp "$T/m3.sha.saved" "$m.sha256"; }
  ebf verify-remote || fail "verify-remote перед подменами"
  mv "$fl3" "$T/fl3.away"; expect_fail 'неполный' verify-remote; mv "$T/fl3.away" "$fl3"
  mv "$db3" "$T/db3.away"; expect_fail 'неполный' verify-remote; expect_fail 'неполный' restore-set "$set3" "$T/key" echo_rs3 "$T/rsroot/3"; mv "$T/db3.away" "$db3"
  [[ ! -e "$T/rsroot/3" ]] || fail "restore-set оставил каталог после сбоя"
  # вчерашние файлы под именем сегодняшних (сумма рядом подогнана): манифест не совпал
  cp "$T/remote/files/files-$set2.tar.age" "$fl3"; printf '%s  %s\n' "$(sha256sum "$fl3" | cut -d' ' -f1)" "$(basename "$fl3")" > "$fl3.sha256"
  expect_fail 'не совпала с манифестом' verify-remote; expect_fail 'не совпала с манифестом' restore-set latest "$T/key" echo_rs3 "$T/rsroot/3"
  back
  # манифест без частей собственной суммы, неверный вид, чужие ключи, метка не по имени
  printf 'x' >> "$m"; expect_fail 'контрольная сумма манифеста' verify-remote; back
  for mut in 's/^db_sha256=.*/db_sha256=xyz/' '/^schema=/d' 's/^tar_code=0/tar_code=7/' 's/^db=.*/db=db-..\/..\/etc.dump.age/' '$a\evil=1' '$a\set=20200101T000000Z' '$a\tar_code=0' 's/^key_id=.*/key_id=bad/'; do
    sed -i "$mut" "$m"; printf '%s  %s\n' "$(sha256sum "$m" | cut -d' ' -f1)" "$(basename "$m")" > "$m.sha256"
    expect_fail 'неверного вида' verify-remote; back
  done
  sed -i "s/^key_id=.*/key_id=0123456789abcdef/" "$m"; printf '%s  %s\n' "$(sha256sum "$m" | cut -d' ' -f1)" "$(basename "$m")" > "$m.sha256"
  expect_fail 'другого ключа' verify-remote; back
  sed -i 's/20[0-9]\{6\}T[0-9]\{6\}Z/20200101T000000Z/g' "$m"; printf '%s  %s\n' "$(sha256sum "$m" | cut -d' ' -f1)" "$(basename "$m")" > "$m.sha256"
  expect_fail 'метка в манифесте' verify-remote; back
  ebf verify-remote || fail "verify-remote после возврата подмен"
  # подложенный архив файлов (манифест и части согласованы между собой): особые файлы, ссылки и чужие имена при восстановлении не распаковываются
  for kind in symlink hardlink fifo dotdot foreign absolute; do
    python3 -I - "$T/evil.tar" "$kind" <<'PY'
import io, sys, tarfile
out, kind = sys.argv[1:3]
with tarfile.open(out, "w", format=tarfile.GNU_FORMAT) as t:
    d = tarfile.TarInfo("clients"); d.type = tarfile.DIRTYPE; d.mode = 0o777; t.addfile(d)
    f = tarfile.TarInfo("clients/a.txt"); data = b"x"; f.size = 1; t.addfile(f, io.BytesIO(data))
    e = tarfile.TarInfo({"symlink": "clients/l", "hardlink": "clients/h", "fifo": "clients/p", "dotdot": "clients/../evil", "foreign": "etc/evil", "absolute": "/evil"}[kind])
    if kind == "symlink": e.type = tarfile.SYMTYPE; e.linkname = "/tmp"
    elif kind == "hardlink": e.type = tarfile.LNKTYPE; e.linkname = "clients/a.txt"
    elif kind == "fifo": e.type = tarfile.FIFOTYPE
    else: e.size = 1; t.addfile(e, io.BytesIO(b"y")); e = None
    if e is not None: t.addfile(e)
PY
    age -r "$rec" -o "$fl3" "$T/evil.tar"; reseal
    expect_fail 'в архиве файлов комплекта' restore-set "$set3" "$T/key" echo_rs9 "$T/rsroot/9"
    [[ ! -e "$T/rsroot/9" ]] || fail "каталог остался после отклоненного архива ($kind)"
    [[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname='echo_rs9'")" ]] || fail "база создана для отклоненного архива ($kind)"
    back
  done
  ebf restore-set "$set3" "$T/key" echo_rs9 "$T/rsroot/9" >/dev/null || { cat "$T/err" >&2; fail "restore-set после возврата архива"; }
  runuser -u postgres -- dropdb echo_rs9; rm -rf "$T/rsroot/9"
  # права из архива не берутся: каталог 0777 и файл с setuid после восстановления 0700 и без s-бита
  python3 -I - "$T/perm.tar" <<'PY'
import io, sys, tarfile
with tarfile.open(sys.argv[1], "w", format=tarfile.GNU_FORMAT) as t:
    d = tarfile.TarInfo("clients"); d.type = tarfile.DIRTYPE; d.mode = 0o777; t.addfile(d)
    f = tarfile.TarInfo("clients/s.sh"); f.mode = 0o4777; f.size = 1; t.addfile(f, io.BytesIO(b"x"))
PY
  age -r "$rec" -o "$fl3" "$T/perm.tar"; reseal
  ebf restore-set "$set3" "$T/key" echo_rs12 "$T/rsroot/12" >/dev/null || { cat "$T/err" >&2; fail "restore-set с правами в архиве"; }
  [[ "$(stat -c %a "$T/rsroot/12")" == 700 && "$(stat -c %a "$T/rsroot/12/clients")" == 700 && "$(stat -c %a "$T/rsroot/12/clients/s.sh")" == 700 ]] \
    || fail "права из архива перенесены: $(stat -c %a "$T/rsroot/12" "$T/rsroot/12/clients" "$T/rsroot/12/clients/s.sh" | tr '\n' ' ')"
  runuser -u postgres -- dropdb echo_rs12; rm -rf "$T/rsroot/12"; back
  # файл ключа с двумя ключами (владельца и проверки): подходящий не отвергается
  age-keygen -o "$T/extra" 2>/dev/null; cat "$T/extra" "$T/key" > "$T/key2"
  ebf restore-set "$set3" "$T/key2" echo_rs10 "$T/rsroot/10" >/dev/null || { cat "$T/err" >&2; fail "ключ из двух identity отвергнут"; }
  runuser -u postgres -- dropdb echo_rs10; rm -rf "$T/rsroot/10"
  # метка из будущего: ни проверка, ни latest, ни явная метка
  fut=20990101T000000Z
  sed "s/$set3/$fut/g" "$m" > "$T/remote/sets/set-$fut.manifest"; cp "$db3" "$T/remote/db/db-$fut.dump.age"; cp "$fl3" "$T/remote/files/files-$fut.tar.age"
  printf '%s  %s\n' "$(sha256sum "$T/remote/sets/set-$fut.manifest" | cut -d' ' -f1)" "set-$fut.manifest" > "$T/remote/sets/set-$fut.manifest.sha256"
  expect_fail 'из будущего' verify-remote
  expect_fail 'из будущего' restore-set latest "$T/key" echo_rs11 "$T/rsroot/11"
  expect_fail 'из будущего' restore-set "$fut" "$T/key" echo_rs11 "$T/rsroot/11"
  rm -f "$T/remote/sets/set-$fut".* "$T/remote/db/db-$fut.dump.age" "$T/remote/files/files-$fut.tar.age"
  # запись сервера: проверка хранилища сверяет сумму манифеста с last-ok
  cp "$T/dir/last-ok" "$T/lastok.keep"; sed -i 's/manifest_sha256=[0-9a-f]*/manifest_sha256=0000000000000000000000000000000000000000000000000000000000000000/' "$T/dir/last-ok"
  expect_fail 'записью сервера' verify-remote; cp "$T/lastok.keep" "$T/dir/last-ok"
  ebf verify-remote || fail "verify-remote после возврата last-ok"
  # манифест старше предела: тот же комплект больше суток не проходит проверку свежести
  mv "$T/remote/sets" "$T/sets.keep"; mkdir "$T/remote/sets"
  sed 's/20[0-9]\{6\}T[0-9]\{6\}Z/20200101T000000Z/g' "$T/sets.keep/set-$set3.manifest" > "$T/remote/sets/set-20200101T000000Z.manifest"
  printf '%s  %s\n' "$(sha256sum "$T/remote/sets/set-20200101T000000Z.manifest" | cut -d' ' -f1)" set-20200101T000000Z.manifest > "$T/remote/sets/set-20200101T000000Z.manifest.sha256"
  cp "$db3" "$T/remote/db/db-20200101T000000Z.dump.age"; cp "$fl3" "$T/remote/files/files-20200101T000000Z.tar.age"
  expect_fail 'старше' verify-remote
  ebf restore-set 20200101T000000Z "$T/key" echo_rs4 "$T/rsroot/4" >/dev/null || fail "старый завершенный комплект по метке не восстановлен"
  runuser -u postgres -- dropdb echo_rs4; rm -rf "$T/rsroot/4" "$T/remote/sets" "$T/remote/db/db-20200101T000000Z.dump.age" "$T/remote/files/files-20200101T000000Z.tar.age"; mv "$T/sets.keep" "$T/remote/sets"
  # restore-set: только новое, только свой ключ, только по метке
  expect_fail 'уже существует' restore-set "$set3" "$T/key" echo_rs1 "$T/rsroot/5"; [[ ! -e "$T/rsroot/5" ]] || fail "каталог создан при сбое восстановления базы"
  expect_fail 'должен быть новым' restore-set "$set3" "$T/key" echo_rs6 "$T/rsroot/1"
  expect_fail 'должен быть новым' restore-set "$set3" "$T/key" echo_rs6 "относительный/путь"
  expect_fail 'не подходит к комплекту' restore-set "$set3" "$T/other" echo_rs6 "$T/rsroot/6"; [[ ! -e "$T/rsroot/6" ]] || fail "каталог создан для чужого ключа"
  expect_fail 'метка комплекта неверного вида' restore-set "../x" "$T/key" echo_rs6 "$T/rsroot/6"
  expect_fail 'не скачан' restore-set 20990101T000000Z "$T/key" echo_rs6 "$T/rsroot/6"
  expect_fail 'недопустимое имя базы' restore-set "$set3" "$T/key" echo "$T/rsroot/7"; [[ ! -e "$T/rsroot/7" ]] || fail "каталог создан для запрещенной базы"
  ebf restore-set "$set3" "$T/key" echo_rs8 "$T/rsroot/8" >/dev/null || { cat "$T/err" >&2; fail "restore-set по метке"; }
  [[ "$(stat -c %a "$T/rsroot/8")" == 700 ]] || fail "права каталога файлов не 0700"
  runuser -u postgres -- psql -X -q -d echo -c "DROP TABLE public.alembic_version"
  for d in echo_rs1 echo_rs8; do runuser -u postgres -- dropdb --if-exists "$d"; done
  [[ -z "$(find "$T/dir" -maxdepth 1 -name '.restore.*' -o -maxdepth 1 -name '.verify.*' | head -n1)" ]] || fail "остались временные каталоги после проверок и восстановления"
else
  fail "база echo уже существует: разделы про копию базы и комплекты не выполнены (удалите ее или запустите на чистом PostgreSQL)"
fi
# 4. без настроек не работает
sed "s#^CONF=.*#CONF=$T/nope.env#" "$T/eb" > "$T/eb2"; chmod +x "$T/eb2"
"$T/eb2" run 2>/dev/null && fail "run без настроек" || true
# 5. Аудит A5-01: оглавление копии больше буфера конвейера (64 КБ), как у боевой схемы; хвост после данных у копий, снятых до
# исправления (pg_dump с перенаправлением в файл дописывал второе оглавление); сбой восстановления базу не удаляет, а помечает
L=echo_a501_live
test_dbs="$test_dbs $L echo_a501_r0 echo_a501_r1 echo_a501_r2 echo_a501_r3 echo_a501_r4"
mkdir -p "$T/dir5" "$T/rs5"
sed -e "s#^LIVE_DB=.*#LIVE_DB=\"$L\"#" -e "s#^DIR=.*#DIR=$T/dir5#" "$T/eb" > "$T/eb5"; chmod +x "$T/eb5"
eb5() { "$T/eb5" "$@" 2>"$T/err5"; }
psq() { runuser -u postgres -- psql -X -qAt -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }
runuser -u postgres -- createdb "$L"
psq "$L" "CREATE TABLE t(id int, v text); INSERT INTO t SELECT g, 'x'||g FROM generate_series(1,100) g; CREATE SCHEMA finance; CREATE TABLE finance.fin_x(id int, amount bigint); INSERT INTO finance.fin_x VALUES (1,100),(2,200),(3,300);"
psq "$L" "DO \$\$BEGIN EXECUTE format('COMMENT ON TABLE t IS %L', repeat('оглавление копии ', 12000)); END\$\$"
toc=$(runuser -u postgres -- pg_dump -Fc --schema-only -d "$L" | wc -c); (( toc > 131072 )) || fail "A5-01: оглавление пробной базы меньше 128 КБ ($toc), проверка ничего не докажет"
# 5а. новая копия без хвоста: штатный конвейер без дочитывания проходит (код age 0, а не SIGPIPE 141)
eb5 run || { cat "$T/err5" >&2; fail "A5-01: run"; }
set5=$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir5/last-ok"); dbf="$T/remote/db/db-$set5.dump.age"
[[ -s "$dbf" ]] || fail "A5-01: нет копии базы комплекта $set5"
runuser -u postgres -- createdb echo_a501_r0
set +e; age -d -i "$T/key" "$dbf" | runuser -u postgres -- pg_restore --no-owner --exit-on-error -d echo_a501_r0; ps5="${PIPESTATUS[*]}"; set -e
[[ "$ps5" == "0 0" ]] || fail "A5-01: копия базы с хвостом после данных (age|pg_restore без дочитывания: $ps5)"
# 5б. restore-set новой копии
rest=$(eb5 restore-set latest "$T/key" echo_a501_r1 "$T/rs5/1") || { cat "$T/err5" >&2; fail "A5-01: restore-set копии с большим оглавлением"; }
grep -q '^public.t 100 ' <<< "$rest" && grep -q '^finance.fin_x 3 ' <<< "$rest" || fail "A5-01: restore-set: таблицы не совпали"
[[ -z "$(psq postgres "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='echo_a501_r1'")" ]] || fail "A5-01: успешное восстановление помечено как незавершенное"
# 5в. копия старого вида: прямое перенаправление pg_dump в файл (как dump_db до исправления); если эта версия PostgreSQL не дописывает
# второе оглавление, хвост 256 КБ добавляется явно: pg_restore из конвейера его не читает так же
runuser -u postgres -- pg_dump --format=custom --no-owner -d "$L" > "$T/legacy.dump"
runuser -u postgres -- pg_dump --format=custom --no-owner -d "$L" | cat > "$T/piped.dump"
if (( $(stat -c %s "$T/legacy.dump") < $(stat -c %s "$T/piped.dump") + 65536 )); then head -c 262144 /dev/zero >> "$T/legacy.dump"; fi
age -r "$rec" -o "$T/legacy.age" < "$T/legacy.dump"; rm -f "$T/legacy.dump" "$T/piped.dump"
rest=$(eb5 restore "$T/legacy.age" "$T/key" echo_a501_r2) || { cat "$T/err5" >&2; fail "A5-01: restore копии старого вида (хвост после данных)"; }
grep -q '^public.t 100 ' <<< "$rest" && grep -q '^finance.fin_x 3 ' <<< "$rest" || fail "A5-01: restore копии старого вида: таблицы не совпали"
# 5г. сбой в самом конце восстановления (событийный триггер создает только суперпользователь, восстановление идет от echo_app):
# данные уже в базе; база и каталог файлов остаются, база помечена, код ошибки ненулевой
psq "$L" "CREATE FUNCTION a501_evt() RETURNS event_trigger LANGUAGE plpgsql AS \$\$BEGIN END\$\$; CREATE EVENT TRIGGER a501_et ON ddl_command_start EXECUTE FUNCTION a501_evt();"
eb5 run || { cat "$T/err5" >&2; fail "A5-01: run с событийным триггером"; }
set6=$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir5/last-ok"); dbf6="$T/remote/db/db-$set6.dump.age"
check_kept() {  # база осталась, в ней данные, помечена «не завершено», в журнале сказано, что не удалена
  [[ "$(psq postgres "SELECT 1 FROM pg_database WHERE datname='$1'")" == 1 ]] || fail "A5-01: $2: база $1 удалена после сбоя"
  [[ "$(psq "$1" "SELECT count(*) FROM public.t")" == 100 ]] || fail "A5-01: $2: в оставленной базе нет данных"
  psq postgres "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='$1'" | grep -q '^echo-backup: восстановление НЕ завершено' || fail "A5-01: $2: база не помечена"
  grep -q "база $1 НЕ удалена" "$T/err5" || fail "A5-01: $2: в журнале нет строки об оставленной базе"
}
eb5 restore-set latest "$T/key" echo_a501_r3 "$T/rs5/3" >/dev/null && fail "A5-01: restore-set прошел при сбое pg_restore" || true
grep -q "ОШИБКА: восстановление не удалось" "$T/err5" || { cat "$T/err5" >&2; fail "A5-01: restore-set: нет сообщения о сбое"; }
check_kept echo_a501_r3 restore-set
[[ -d "$T/rs5/3/clients" ]] || fail "A5-01: restore-set удалил каталог файлов после начала восстановления базы"
eb5 restore "$dbf6" "$T/key" echo_a501_r4 >/dev/null && fail "A5-01: restore прошел при сбое pg_restore" || true
check_kept echo_a501_r4 restore
# сбой до восстановления базы (база уже есть) по-прежнему убирает каталог файлов и чужую базу не трогает и не помечает
eb5 restore-set latest "$T/key" echo_a501_r1 "$T/rs5/5" >/dev/null && fail "A5-01: restore-set поверх существующей базы" || true
[[ ! -e "$T/rs5/5" ]] || fail "A5-01: каталог файлов остался после отказа до восстановления базы"
[[ -z "$(psq postgres "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname='echo_a501_r1'")" ]] || fail "A5-01: отказ пометил чужую базу"
drop_test_dbs
echo "echo-backup: все проверки прошли"
