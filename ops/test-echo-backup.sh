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
# хранилище это папка, а верное время отдает заглушка curl: без сверки часов прореживание осторожничает (раздел 7)
printf '#!/bin/bash\nprintf "HTTP/1.1 403 Forbidden\\r\\nDate: %%s\\r\\n\\r\\n" "$(LC_ALL=C /usr/bin/date -u "+%%a, %%d %%b %%Y %%H:%%M:%%S GMT")"\n' > "$T/curl"; chmod 755 "$T/curl"
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\nBACKUP_S3_ENDPOINT=https://s3.test.invalid\n' "$rec" "$T/remote" > "$T/backup.env"; chmod 600 "$T/backup.env"
sed -e "s#^CONF=.*#CONF=$T/backup.env#" -e "s#^DIR=.*#DIR=$T/dir#" -e "s#^CLIENTS_ROOT=.*#CLIENTS_ROOT=$T/clients#" -e "s#^SECRET_DIR=.*#SECRET_DIR=$T/etc#" \
    -e "s#^PRUNE_KEEP=7 .*#PRUNE_KEEP=2#" -e "s#^CURL=.*#CURL=$T/curl#" -e "s#install -d -m 0750 -o echo -g echo#install -d -m 0750#" "$here/echo-backup" > "$T/eb"
grep -qx 'PRUNE_KEEP=2' "$T/eb" || { echo "ПРОВАЛ: предел PRUNE_KEEP не подменен"; exit 1; }   # разделы 1-6 проверяют удаление старых комплектов на малом их числе; боевой предел в разделе 7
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
  # вчерашний комплект нужен, чтобы старый не попал в последние PRUNE_KEEP=2 суток с копиями
  od=$(date -u -d '-80 days' +%Y%m%d); yd=$(date -u -d '-1 day' +%Y%m%d); : > "$T/remote/sets/set-${yd}T020000Z.manifest"
  : > "$T/remote/sets/set-${od}T020000Z.manifest"; : > "$T/remote/sets/set-${od}T020000Z.manifest.sha256"
  : > "$T/remote/db/db-${od}T020000Z.dump.age"; : > "$T/remote/files/files-${od}T020000Z.tar.age"
  echo "*/sets/set-${od}T*.manifest" > "$T/fail"; sleep 1.2; ebf run || fail "run при сбое удаления манифеста"; : > "$T/fail"
  [[ -e "$T/remote/sets/set-${od}T020000Z.manifest" && -e "$T/remote/db/db-${od}T020000Z.dump.age" && -e "$T/remote/files/files-${od}T020000Z.tar.age" ]] \
    || fail "после сбоя удаления манифеста комплект разобран частично"
  sleep 1.2; ebf run || fail "run после сбоя удаления"
  [[ ! -e "$T/remote/sets/set-${od}T020000Z.manifest" && ! -e "$T/remote/db/db-${od}T020000Z.dump.age" && ! -e "$T/remote/files/files-${od}T020000Z.tar.age" ]] \
    || fail "следующий запуск не удалил старый комплект целиком"
  rm -f "$T/remote/sets/set-${yd}T020000Z.manifest"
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
  # Issue #410: настоящая запись last-ok проходит status -> фильтр журнала -> оценку backup-watch, и сумма манифеста остается в журнале GitHub
  sum1=$(sha256sum "$m1" | cut -d' ' -f1)
  st410=$(sed -n '/^    echo "== копии"$/,/^    done$/p' "$here/echo-ctl"); [[ "$st410" == *'last-ok remote-ok'*done ]] || fail "раздел «копии» в echo-ctl status изменился"
  # shellcheck disable=SC2034  # ETC и BKDIR читает строка echo-ctl внутри eval
  status410() { ( ETC=$T/etc410 BKDIR=$1; eval "$st410" ) | "$here/redact-status.sh"; }
  status410 "$T/dir" > "$T/st410"
  grep -qE "^last-ok: [0-9]+ db=db-$set1\.dump\.age files=files-$set1\.tar\.age set=$set1 manifest_sha256=$sum1\$" "$T/st410" || fail "status не показал метку и сумму манифеста: $(cat "$T/st410")"
  ! grep -q db_sha256 "$T/st410" || fail "status показал db_sha256"
  python3 -I "$here/../scripts/check_backup_status.py" < "$T/st410" > "$T/verdict410" || true   # таймера и отметки хранилища здесь нет, код не важен
  grep -qxF "след: последний комплект $set1, manifest_sha256=$sum1" "$T/verdict410" || fail "оценка backup-watch не показала сумму манифеста: $(cat "$T/verdict410")"
  # запись другого вида (старая или испорченная) печатается только до db_sha256, как раньше
  mkdir "$T/dir410"; printf '1 db=a files=b db_sha256=%064d set=20260101T000000Z manifest_sha256=x лишнее\n' 0 > "$T/dir410/last-ok"
  status410 "$T/dir410" > "$T/st410"; grep -qxF 'last-ok: 1 db=a files=b' "$T/st410" || fail "запись last-ok другого вида напечатана целиком"
  printf '1 db=a files=b db_sha256=%064d set=20260101T000000Z manifest_sha256=%064d лишнее\n' 0 0 > "$T/dir410/last-ok"
  status410 "$T/dir410" > "$T/st410"; grep -qxF 'last-ok: 1 db=a files=b' "$T/st410" || fail "хвост после суммы манифеста напечатан"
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
  grep -q "комплект $set2: manifest_sha256=$(sha256sum "$T/remote/sets/set-$set2.manifest" | cut -d' ' -f1);" "$T/err" || fail "restore-set не назвал сумму манифеста для сверки (Issue #410)"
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
# 5в2. новый сервер без локали: кластер в SQL_ASCII, восстановленная база все равно UTF8 (со SQL_ASCII приложение не работает)
ver5=$(psq postgres "SELECT current_setting('server_version_num')::int / 10000"); enc_c=echoenc$$
trap 'pg_dropcluster --stop "$ver5" "$enc_c" >/dev/null 2>&1 || true; drop_test_dbs; cleanup_role; rm -rf "$T"' EXIT
pg_createcluster --locale C -e SQL_ASCII "$ver5" "$enc_c" --start >"$T/enc.log" 2>&1 || { cat "$T/enc.log" >&2; fail "кодировка: пробный кластер не создан"; }
enc_port=$(pg_lsclusters -h | awk -v c="$enc_c" '$2 == c {print $3}')
[[ "$(PGPORT=$enc_port psq postgres "SHOW server_encoding")" == SQL_ASCII ]] || fail "кодировка: пробный кластер не SQL_ASCII, проверка ничего не докажет"
PGPORT=$enc_port eb5 restore "$T/legacy.age" "$T/key" echo_a501_enc >/dev/null || { cat "$T/err5" >&2; fail "кодировка: restore на кластере SQL_ASCII"; }
[[ "$(PGPORT=$enc_port psq echo_a501_enc "SHOW server_encoding")" == UTF8 ]] || fail "кодировка: восстановленная база не UTF8"
[[ "$(PGPORT=$enc_port psq echo_a501_enc "SELECT char_length(obj_description('public.t'::regclass))")" == 204000 ]] || fail "кодировка: русский текст после восстановления считается не по буквам"
pg_dropcluster --stop "$ver5" "$enc_c" || fail "кодировка: пробный кластер не удален"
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
# 6. Аудит A5-06: сигнал во время pg_dump и tar не оставляет открытый дамп и секрет, блокировка снимается; недоступное хранилище не копит локальные копии
test_dbs="$test_dbs"
mkdir -p "$T/dir6" "$T/bin6" "$T/remote6"
psq "$L" "DROP EVENT TRIGGER IF EXISTS a501_et; DROP FUNCTION IF EXISTS a501_evt()"   # событийный триггер раздела 5 ломает восстановление, а здесь копии восстанавливаются
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\n' "$rec" "$T/remote6" > "$T/backup6.env"; chmod 600 "$T/backup6.env"
cat > "$T/bin6/rclone" <<SHIM
#!/bin/bash
[[ -e "$T/down6" ]] && { echo "хранилище недоступно" >&2; exit 1; }
exec /usr/bin/rclone "\$@"
SHIM
cat > "$T/bin6/pg_dump" <<SHIM
#!/bin/bash
if [[ -s "$T/dumpslow6" ]]; then head -c 100000 /dev/zero | tr '\0' 'x'; sleep "\$(cat "$T/dumpslow6")"; exit 1; fi
exec /usr/bin/pg_dump "\$@"
SHIM
cat > "$T/bin6/tar" <<SHIM
#!/bin/bash
if [[ -s "$T/tarslow6" ]]; then sleep "\$(cat "$T/tarslow6")"; fi
exec /usr/bin/tar "\$@"
SHIM
chmod 755 "$T/bin6" "$T/bin6/rclone" "$T/bin6/pg_dump" "$T/bin6/tar"
sed -e "s#^CONF=.*#CONF=$T/backup6.env#" -e "s#^DIR=.*#DIR=$T/dir6#" -e "s#^LIVE_DB=.*#LIVE_DB=\"$L\"#" \
    -e "s#^export LC_ALL=C PATH=.*#export LC_ALL=C PATH=$T/bin6:/usr/sbin:/usr/bin:/sbin:/bin#" "$T/eb" > "$T/eb6"; chmod +x "$T/eb6"
eb6() { "$T/eb6" "$@" 2>"$T/err6"; }
has() { compgen -G "$1" >/dev/null; }   # есть ли файл по шаблону
wait_for() { local _; for _ in $(seq 1 300); do eval "$1" && return 0; sleep 0.1; done; return 1; }
W6=run
run6_bg() { rm -f "$T/rc6"; ( rc=0; setsid -w "$T/eb6" "$@" 2>"$T/err6" || rc=$?; echo "$rc" > "$T/rc6" ) 2>/dev/null & }   # свой сеанс: сигнал группе, как systemd
sp6() { pgrep -fo -- "$T/eb6 $W6"; }
unlocked() { wait_for "flock -n /run/echo/echo-backup.lock true"; }   # дочерние процессы (runuser) завершаются не мгновенно
no_leftovers() {  # после обрыва: открытых дампов, каталога с секретом, недописанных файлов этого запуска нет, блокировка снята
  ! has "$T/dir6/plain.*" || fail "A5-06: $1: остался открытый дамп $(ls "$T"/dir6/plain.*)"
  ! has "$T/dir6/.stage.*" || fail "A5-06: $1: остался промежуточный каталог с секретом"
  unlocked || fail "A5-06: $1: блокировка копий не снята"
}
eb6 run || { cat "$T/err6" >&2; fail "A5-06: первая копия"; }
s0=$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir6/last-ok"); [[ -n "$s0" && -s "$T/dir6/set-$s0.manifest" ]] || fail "A5-06: нет комплекта s0"
whole() { [[ -s "$T/dir6/db-$s0.dump.age" && -s "$T/dir6/files-$s0.tar.age" && -s "$T/dir6/set-$s0.manifest" && "$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir6/last-ok")" == "$s0" ]] || fail "A5-06: $1: последний полный комплект тронут"; }
sleep 1.2
# 6а. SIGTERM (143) и SIGHUP (129) группе процессов (как systemd) во время pg_dump: открытый файл дампа уже есть и растет
for sc in "TERM 143" "HUP 129"; do
  sig=${sc% *}; code=${sc#* }
  echo 60 > "$T/dumpslow6"; run6_bg run
  wait_for 'has "$T/dir6/plain.*" && [[ -n "$(sp6)" ]]' || fail "A5-06: дамп не начался"
  [[ "$(stat -c %s "$T"/dir6/plain.* | head -n1)" -gt 0 ]] || { sleep 1; [[ "$(stat -c %s "$T"/dir6/plain.* | head -n1)" -gt 0 ]] || fail "A5-06: в открытом дампе нет данных (сценарий не воспроизведен)"; }
  pg6=$(ps -o pgid= -p "$(sp6)" | tr -d ' '); kill -"$sig" -- "-$pg6"
  wait_for '[[ -s "$T/rc6" ]]' || fail "A5-06: запуск не завершился после SIG$sig"
  [[ "$(cat "$T/rc6")" == "$code" ]] || fail "A5-06: код после SIG$sig $(cat "$T/rc6"), ожидался $code"
  no_leftovers "SIG$sig во время pg_dump"; whole "SIG$sig во время pg_dump"
  [[ "$(ls "$T"/dir6/db-*.dump.age | wc -l)" == 1 ]] || fail "A5-06: остался недописанный файл копии после SIG$sig"
  sleep 1.2
done
# 6б. SIGTERM только процессу скрипта (дочерние живы): сигнал не теряется, после дампа запуск завершается, дальше не идет (в хранилище нового нет)
echo 3 > "$T/dumpslow6"; run6_bg run
wait_for 'has "$T/dir6/plain.*" && [[ -n "$(sp6)" ]]' || fail "A5-06: дамп не начался (б)"
kill -TERM "$(sp6)"
wait_for '[[ -s "$T/rc6" ]]' || fail "A5-06: запуск не завершился после SIGTERM только скрипту"
[[ "$(cat "$T/rc6")" == 143 ]] || fail "A5-06: код $(cat "$T/rc6") после SIGTERM скрипту, ожидался 143"
no_leftovers "SIGTERM скрипту во время pg_dump"; whole "SIGTERM скрипту"
[[ "$(ls "$T"/remote6/db/*.dump.age | wc -l)" == 1 ]] || fail "A5-06: после SIGTERM запуск продолжил и отправил копию"
# 6в. SIGTERM во время архива файлов (промежуточный каталог с секретом publisher.env, готовый файл базы)
rm -f "$T/dumpslow6"; echo 60 > "$T/tarslow6"; [[ -f "$T/etc/publisher.env" ]] || fail "нет publisher.env для проверки"; run6_bg run
wait_for 'has "$T/dir6/.stage.*" && [[ -n "$(sp6)" ]]' || fail "A5-06: архив файлов не начался"
has "$T/dir6/db-2*.dump.age" || fail "A5-06: нет файла базы"
pg6=$(ps -o pgid= -p "$(sp6)" | tr -d ' '); kill -TERM -- "-$pg6"
wait_for '[[ -s "$T/rc6" ]]' || fail "A5-06: запуск не завершился после SIGTERM (архив)"
[[ "$(cat "$T/rc6")" == 143 ]] || fail "A5-06: код $(cat "$T/rc6") после SIGTERM (архив)"
no_leftovers "SIGTERM во время архива"; whole "SIGTERM во время архива"
[[ "$(ls "$T"/dir6/db-*.dump.age | wc -l)" == 1 && "$(ls "$T"/dir6/files-*.tar.age | wc -l)" == 1 ]] || fail "A5-06: недописанные файлы остались после SIGTERM (архив)"
# 6г. SIGKILL (ловушка не работает): открытый дамп и секрет остаются, следующий запуск их убирает
rm -f "$T/tarslow6"; echo 60 > "$T/dumpslow6"; run6_bg run
wait_for 'has "$T/dir6/plain.*" && [[ -n "$(sp6)" ]]' || fail "A5-06: дамп не начался (г)"
pg6=$(ps -o pgid= -p "$(sp6)" | tr -d ' '); kill -KILL -- "-$pg6"; wait_for '[[ -s "$T/rc6" ]]' || fail "A5-06: запуск не завершился после SIGKILL"
has "$T/dir6/plain.*" || fail "A5-06: после SIGKILL открытого дампа нет, сценарий не воспроизведен"
rm -f "$T/dumpslow6"; mkdir "$T/dir6/.stage.old000"; echo секрет > "$T/dir6/.stage.old000/publisher.env"
sleep 1.2; eb6 run || { cat "$T/err6" >&2; fail "A5-06: запуск после SIGKILL"; }
no_leftovers "после SIGKILL следующий запуск"
grep -q 'удален открытый дамп' "$T/err6" || fail "A5-06: в журнале нет строки об удаленном открытом дампе"
rm -f "$T/tarslow6"; s0=$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir6/last-ok")
# 6д. хранилище недоступно, настоящие запуски (оболочка rclone падает на любом вызове): каждый запуск оставляет полный локальный комплект, лишние
# удаляются, последний отправленный (last-ok) остается, и в новейших копиях есть данные, записанные после него (иначе точка восстановления застряла бы на last-ok)
test_dbs="$test_dbs echo_a506_r1 echo_a506_r2"
rm -f "$T/dir6"/db-* "$T/dir6"/files-* "$T/dir6"/set-*
eb6 run || { cat "$T/err6" >&2; fail "A5-06: копия s0 для сценария недоступного хранилища"; }
s0=$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir6/last-ok")
psq "$L" "INSERT INTO t SELECT 1000 + g, 'после-s0' FROM generate_series(1,7) g"
touch "$T/down6"
for i in 1 2 3 4; do sleep 1.2; rc=0; eb6 run || rc=$?; [[ $rc == 1 ]] || fail "A5-06: run при недоступном хранилище вернул $rc, ожидалась ошибка 1 (запуск $i)"; done
rm -f "$T/down6"
no_leftovers "недоступное хранилище (настоящие запуски)"
nset=$(printf '%s\n' "$T"/dir6/set-*.manifest | wc -l)
[[ "$nset" == 3 && -s "$T/dir6/set-$s0.manifest" && -s "$T/dir6/db-$s0.dump.age" && -s "$T/dir6/files-$s0.tar.age" ]] || fail "A5-06: после 4 сбоев хранилища не s0 и две новейшие копии: $(cd "$T/dir6" && printf '%s ' db-* set-*)"
grep -q " set=$s0 " "$T/dir6/last-ok" || fail "A5-06: last-ok изменен недоступным хранилищем"
[[ "$(ls "$T"/dir6/db-*.dump.age "$T"/dir6/files-*.tar.age | wc -l)" == 6 ]] || fail "A5-06: лишние файлы копий на диске: $(cd "$T/dir6" && ls)"
newest6=$(ls -1 "$T"/dir6/db-*.dump.age | tail -n1); [[ "$newest6" != *"$s0"* ]] || fail "A5-06: новейшей локальной копии нет (осталась только s0)"
eb6 restore "$newest6" "$T/key" echo_a506_r1 >/dev/null || { cat "$T/err6" >&2; fail "A5-06: новейшая локальная копия не восстановилась"; }
[[ "$(psq echo_a506_r1 "SELECT count(*) FROM t WHERE v='после-s0'")" == 7 ]] || fail "A5-06: в новейшей локальной копии нет данных, записанных после last-ok"
eb6 restore "$T/dir6/db-$s0.dump.age" "$T/key" echo_a506_r2 >/dev/null || fail "A5-06: s0 не восстановилась"
[[ "$(psq echo_a506_r2 "SELECT count(*) FROM t WHERE v='после-s0'")" == 0 ]] || fail "A5-06: в s0 оказались данные после нее"
# крайние случаи по именам (подложенные комплекты): неполные, нечитаемый манифест, манифест с чужой меткой, метка из будущего, чужие имена; last-ok = комплект без файлов на диске
rm -f "$T/dir6"/db-* "$T/dir6"/files-* "$T/dir6"/set-*
z64=$(printf '%064d' 0)
seed() {  # завершенный локальный комплект: база, файлы и читаемый манифест (как после запуска); $2 метка в манифесте, если не совпадает с именем
  : > "$T/dir6/db-$1.dump.age"; : > "$T/dir6/db-$1.dump.age.sha256"; : > "$T/dir6/files-$1.tar.age"; : > "$T/dir6/files-$1.tar.age.sha256"
  printf '%s\n' "echo-backup-manifest 1" "set=${2:-$1}" "schema=none" "key_id=0123456789abcdef" "verify_key_id=none" "db=db-${2:-$1}.dump.age" "db_bytes=0" "db_sha256=$z64" "db_at=1" \
    "files=files-${2:-$1}.tar.age" "files_bytes=0" "files_sha256=$z64" "files_at=1" "tar_code=0" > "$T/dir6/set-$1.manifest"; : > "$T/dir6/set-$1.manifest.sha256"
}
for d in 01 02 03 04 05 06 07; do seed "202601${d}T020000Z"; done
seed 20990101T020000Z
seed 20260110T020000Z; printf 'обрыв' > "$T/dir6/set-20260110T020000Z.manifest"   # манифест не читается: комплект не завершен
seed 20260111T020000Z 20250101T020000Z                                          # метка в манифесте не равна метке в имени: не завершен
: > "$T/dir6/db-20260108T020000Z.dump.age"; : > "$T/dir6/files-20260109T020000Z.tar.age"   # неполные: нет остальных частей
: > "$T/dir6/db-junk.dump.age"; : > "$T/dir6/set-20261399T000000Z.manifest"; : > "$T/dir6/db-20261399T000000Z.dump.age"; echo x > "$T/dir6/README"   # чужие имена и метки не по дате
printf '%s db=db-20260103T020000Z.dump.age files=files-20260103T020000Z.tar.age db_sha256=%064d set=20260103T020000Z manifest_sha256=%064d\n' "$(date -u +%s)" 0 0 > "$T/dir6/last-ok"
touch "$T/down6"; sleep 1.2
# Отделяем комплект именно этого запуска от заранее подготовленных файлов.
manifests6() { (cd "$T/dir6" && printf '%s\n' set-*.manifest | LC_ALL=C sort); }
manifests6 > "$T/before6"
start6=$(date -u +%Y%m%dT%H%M%SZ)
rc=0; eb6 run || rc=$?; [[ $rc == 1 ]] || fail "A5-06: run при недоступном хранилище вернул $rc, ожидалась ошибка 1"
rm -f "$T/down6"
no_leftovers "недоступное хранилище (подложенные комплекты)"
end6=$(date -u +%Y%m%dT%H%M%SZ)
manifests6 > "$T/after6"
added6=$(LC_ALL=C comm -13 "$T/before6" "$T/after6")
[[ $added6 =~ ^set-([0-9]{8}T[0-9]{6}Z)\.manifest$ ]] || fail "A5-06: ожидался один новый манифест, найдено: $added6"
newn=${BASH_REMATCH[1]}
[[ ! $newn < $start6 && ! $newn > $end6 ]] || fail "A5-06: метка $newn вне времени запуска $start6..$end6"
left=$(cd "$T/dir6" && printf '%s\n' db-* files-* set-* | sort | tr '\n' ' ')
want=""; for st in 20260103T020000Z 20260107T020000Z; do want+="db-$st.dump.age db-$st.dump.age.sha256 files-$st.tar.age files-$st.tar.age.sha256 set-$st.manifest set-$st.manifest.sha256 "; done
want+="db-$newn.dump.age files-$newn.tar.age set-$newn.manifest "   # есть ли рядом с ними .sha256, зависит от устройства отправки и здесь не важно
left=" $left"; for f in "db-$newn.dump.age" "files-$newn.tar.age" "set-$newn.manifest"; do left=${left/" $f.sha256 "/" "}; done; left=${left# }
want+="db-20261399T000000Z.dump.age db-junk.dump.age set-20261399T000000Z.manifest"
want=$(printf '%s\n' $want | sort | tr '\n' ' ')
[[ "$left" == "$want" ]] || fail "A5-06: после сбоя при недоступном хранилище остались не те файлы: $left (ожидалось: $want)"
[[ -e "$T/dir6/README" ]] && grep -q ' set=20260103T020000Z ' "$T/dir6/last-ok" || fail "A5-06: тронуты чужие файлы или last-ok"
# last-ok указывает на комплект, которого на диске нет: он не занимает место в пределе, остаются три новейших полных
printf '%s db=db-20240101T020000Z.dump.age files=files-20240101T020000Z.tar.age db_sha256=%064d set=20240101T020000Z manifest_sha256=%064d\n' "$(date -u +%s)" 0 0 > "$T/dir6/last-ok"
seed 20260112T020000Z; seed 20260113T020000Z
touch "$T/down6"; sleep 1.2; rc=0; eb6 run || rc=$?; rm -f "$T/down6"; [[ $rc == 1 ]] || fail "A5-06: run вернул $rc (last-ok без файлов)"
[[ "$(cd "$T/dir6" && printf '%s\n' set-2*.manifest | grep -vc '^set-20261399')" == 3 ]] \
  || fail "A5-06: при last-ok без файлов на диске остались не три комплекта: $(cd "$T/dir6" && ls set-*.manifest | tr '\n' ' ')"
[[ ! -e "$T/dir6/set-20260103T020000Z.manifest" && ! -e "$T/dir6/set-20260107T020000Z.manifest" && ! -e "$T/dir6/set-20260112T020000Z.manifest" && -e "$T/dir6/set-20260113T020000Z.manifest" ]] || fail "A5-06: last-ok без файлов оставил старое или удалил новое"
# 6ж. SIGTERM группе во время дампа в selftest: открытого дампа и пробных баз после него нет
echo 60 > "$T/dumpslow6"; W6=selftest; : > "$T/dir6/plain.stale"; mkdir "$T/dir6/.stage.stale"   # остатки прерванного запуска: selftest убирает их при старте
run6_bg selftest "$T/key"
wait_for 'has "$T/dir6/plain.??????" && [[ -n "$(sp6)" ]]' || fail "A5-06: дамп selftest не начался"
[[ ! -e "$T/dir6/plain.stale" && ! -e "$T/dir6/.stage.stale" ]] || fail "A5-06: selftest не убрал остатки прерванного запуска"
pg6=$(ps -o pgid= -p "$(sp6)" | tr -d ' '); kill -TERM -- "-$pg6"; W6=run
wait_for '[[ -s "$T/rc6" ]]' || fail "A5-06: selftest не завершился после SIGTERM"
[[ "$(cat "$T/rc6")" == 143 ]] || fail "A5-06: код selftest после SIGTERM $(cat "$T/rc6"), ожидался 143"
no_leftovers "SIGTERM во время дампа selftest"; rm -f "$T/dumpslow6"
[[ -z "$(pgq "SELECT 1 FROM pg_database WHERE datname LIKE 'echo_selftest%'")" ]] || fail "A5-06: пробные базы selftest остались после SIGTERM"
[[ -z "$(ls "$T/remote6/selftest" 2>/dev/null)" ]] || fail "A5-06: пробные файлы selftest остались в хранилище"
# 6е. хранилище вернулось: обычный запуск проходит, лишнего не накапливается
eb6 run || { cat "$T/err6" >&2; fail "A5-06: запуск после возвращения хранилища"; }
setn=$(sed -n 's/.* set=\([0-9TZ]*\) .*/\1/p' "$T/dir6/last-ok")
[[ "$setn" != 20240101T020000Z && -s "$T/dir6/set-$setn.manifest" && -s "$T/dir6/set-$setn.manifest.sha256" && -s "$T/dir6/db-$setn.dump.age.sha256" ]] || fail "A5-06: last-ok не обновлен после возвращения хранилища"
[[ "$(cd "$T/dir6" && printf '%s\n' set-2*.manifest | grep -vc '^set-20261399')" == 3 && -e "$T/remote6/sets/set-$setn.manifest" ]] \
  || fail "A5-06: после успешного запуска локальные комплекты не прорежены до предела или манифест не в хранилище: $(cd "$T/dir6" && printf '%s ' set-*)"
no_leftovers "после возвращения хранилища"
# 6з. остаток после SIGKILL убирает и sweep, которую systemd вызывает после остановки службы (Issue #415): без следующей копии; каталоги живой проверки не трогает
grep -qx 'ExecStopPost=-/opt/echo/bin/echo-backup sweep' "$here/echo-backup.service" || fail "415: служба копий не вызывает уборку после остановки"
echo 60 > "$T/dumpslow6"; run6_bg run
wait_for 'has "$T/dir6/plain.*" && [[ -n "$(sp6)" ]]' || fail "415: дамп не начался (з)"
pg6=$(ps -o pgid= -p "$(sp6)" | tr -d ' '); kill -KILL -- "-$pg6"; wait_for '[[ -s "$T/rc6" ]]' || fail "415: запуск не завершился после SIGKILL"
rm -f "$T/dumpslow6"; has "$T/dir6/plain.*" || fail "415: после SIGKILL открытого дампа нет, сценарий не воспроизведен"
for d in .stage .verify .restore .drill; do mkdir "$T/dir6/$d.old000"; echo x > "$T/dir6/$d.old000/db.age"; done
mkdir "$T/dir6/.drill.live00" "$T/victim6"; echo x > "$T/victim6/f"; ln -s "$T/victim6" "$T/dir6/.verify.link00"
exec 7<"$T/dir6/.drill.live00"; flock -n 7
before6=$(cd "$T/dir6" && ls | LC_ALL=C sort | grep -v '^plain\.')
unlocked || fail "415: блокировка не снята после SIGKILL"
eb6 sweep || { cat "$T/err6" >&2; fail "415: sweep"; }
no_leftovers "sweep после SIGKILL"
for d in .stage .verify .restore .drill; do [[ ! -e "$T/dir6/$d.old000" ]] || fail "415: sweep не убрал $d.*"; done
[[ -d "$T/dir6/.drill.live00" ]] || fail "415: sweep удалил каталог живой проверки"
[[ -L "$T/dir6/.verify.link00" && -s "$T/victim6/f" ]] || fail "415: sweep пошел по симлинку"
[[ "$(cd "$T/dir6" && ls | LC_ALL=C sort)" == "$before6" ]] || fail "415: sweep тронул копии: $(ls "$T/dir6")"
exec 7<&-; rm "$T/dir6/.verify.link00"; eb6 sweep || fail "415: повторный sweep"
[[ ! -e "$T/dir6/.drill.live00" ]] || fail "415: каталог завершившейся проверки не убран"
# настоящий systemd (в CI есть, в контейнере нет): служба того же вида убита SIGKILL, уборка прошла сама
if [[ -d /run/systemd/system ]]; then
  echo 60 > "$T/dumpslow6"; u6=echo-sweep-test-$$
  systemd-run -q --no-block --unit "$u6" -p Type=oneshot -p "ExecStopPost=-$T/eb6 sweep" "$T/eb6" run || fail "415: служба не запущена"
  wait_for 'has "$T/dir6/plain.*"' || fail "415: дамп в службе не начался"
  systemctl kill -s KILL "$u6"
  wait_for '! has "$T/dir6/plain.*"' || fail "415: systemd не убрал открытый дамп после SIGKILL"
  wait_for '[[ "$(systemctl show -p ActiveState --value "$u6")" =~ ^(failed|inactive)$ ]]' || fail "415: служба не остановилась"
  systemctl reset-failed "$u6" 2>/dev/null || true; rm -f "$T/dumpslow6"
else
  echo "пропущено без systemd: уборка службой после SIGKILL"
fi
# 6и. собранный манифест неверного вида (сумма файлов испорчена) до хранилища не доходит, last-ok прежний
cat > "$T/bin6/sha256sum" <<SHIM
#!/bin/bash
[[ -e "$T/badsum6" && "\${1:-}" == */files-*.tar.age ]] && { echo "zz  \$1"; exit 0; }
exec /usr/bin/sha256sum "\$@"
SHIM
chmod 755 "$T/bin6/sha256sum"; cp "$T/dir6/last-ok" "$T/lastok6"; ls -R "$T/remote6" > "$T/remote6.before"
touch "$T/badsum6"; sleep 1.2; rc=0; eb6 run || rc=$?; rm -f "$T/badsum6"
[[ $rc == 1 ]] && grep -q 'собранный манифест не прошел' "$T/err6" || { cat "$T/err6" >&2; fail "415: испорченный манифест принят (код $rc)"; }
cmp -s "$T/dir6/last-ok" "$T/lastok6" || fail "415: last-ok изменен запуском с испорченным манифестом"
[[ "$(ls -R "$T/remote6")" == "$(cat "$T/remote6.before")" ]] || fail "415: части комплекта с испорченным манифестом ушли в хранилище"
# 7. Аудит A5-05 (Issue #631): сдвинутые часы не удаляют последние комплекты; минимум PRUNE_KEEP=7 остается при любом возрасте
mkdir -p "$T/dir7" "$T/remote7/sets" "$T/remote7/db" "$T/remote7/files" "$T/bin7"
printf 'BACKUP_AGE_RECIPIENT=%s\nBACKUP_REMOTE=%s\nBACKUP_S3_ENDPOINT=https://s3.test.invalid\n' "$rec" "$T/remote7" > "$T/backup7.env"; chmod 600 "$T/backup7.env"
cat > "$T/bin7/date" <<SHIM
#!/bin/bash
# часы сервера сдвинуты на число секунд из файла; разбор даты (-d) не меняется; каждый запуск считается (раздел 7з)
echo x >> "$T/dates7"
for a in "\$@"; do [[ "\$a" == -d ]] && exec /usr/bin/date "\$@"; done
exec /usr/bin/date -d "@\$(( \$(/usr/bin/date +%s) + \$(cat "$T/shift7") ))" "\$@"
SHIM
cat > "$T/bin7/curl" <<SHIM
#!/bin/bash
# хранилище: верное время в заголовке Date; пустой ответ, если есть noclock7
[[ -e "$T/noclock7" ]] && { echo "нет связи" >&2; exit 7; }
printf 'HTTP/1.1 403 Forbidden\r\nDate: %s\r\nServer: test\r\n\r\n' "\$(LC_ALL=C /usr/bin/date -u '+%a, %d %b %Y %H:%M:%S GMT')"
SHIM
cat > "$T/bin7/rclone" <<SHIM
#!/bin/bash
[[ -e "$T/nolist7" && "\$1" == lsf && "\$*" == */sets* ]] && { echo "список не отдан" >&2; exit 1; }
exec /usr/bin/rclone "\$@"
SHIM
chmod 755 "$T/bin7" "$T/bin7"/*
sed -e "s#^CONF=.*#CONF=$T/backup7.env#" -e "s#^DIR=.*#DIR=$T/dir7#" -e "s#^LIVE_DB=.*#LIVE_DB=\"$L\"#" -e "s#^CURL=.*#CURL=$T/bin7/curl#" -e "s#^PRUNE_KEEP=2\$#PRUNE_KEEP=7#" \
    -e "s#^export LC_ALL=C PATH=.*#export LC_ALL=C PATH=$T/bin7:/usr/sbin:/usr/bin:/sbin:/bin#" "$T/eb" > "$T/eb7"; chmod +x "$T/eb7"
eb7() { sleep 1.1; "$T/eb7" "$@" 2>"$T/err7"; }
day() { date -u -d "$1" +%Y%m%d; }
lab7() { if [[ "$1" == *T* ]]; then L7=$1; else L7=${1}T020000Z; fi; }   # дата (тогда 02:00) или полная метка комплекта
seed7() { local d; for d in "$@"; do lab7 "$d"; : > "$T/remote7/sets/set-$L7.manifest"; : > "$T/remote7/sets/set-$L7.manifest.sha256"; : > "$T/remote7/db/db-$L7.dump.age"; : > "$T/remote7/files/files-$L7.tar.age"; done; }
snap7() { (cd "$T/remote7" && find . -type f | sort); }
whole7() { local d; for d in "$@"; do lab7 "$d"; [[ -e "$T/remote7/sets/set-$L7.manifest" && -e "$T/remote7/db/db-$L7.dump.age" && -e "$T/remote7/files/files-$L7.tar.age" ]] || fail "A5-05: комплект $d удален или разобран"; done; }
gone7() { local d; for d in "$@"; do lab7 "$d"; [[ ! -e "$T/remote7/sets/set-$L7.manifest" && ! -e "$T/remote7/db/db-$L7.dump.age" && ! -e "$T/remote7/files/files-$L7.tar.age" ]] || fail "A5-05: комплект $d не удален"; done; }
reset7() { rm -rf "$T/remote7" "$T/dir7"; mkdir -p "$T/remote7/sets" "$T/remote7/db" "$T/remote7/files" "$T/dir7"; rm -f "$T/noclock7" "$T/nolist7"; echo 0 > "$T/shift7"; }
daily=(); for i in 1 2 3 4 5 6 7 8 9 10; do daily+=("$(day "-$i days")"); done
# 7а. часы сверены и ушли вперед на 60 суток или назад на 40: копия не делается, ни в хранилище, ни на диске ничего не удалено
for sh7 in 5184000 -3456000; do
  reset7; seed7 "${daily[@]}"; eb7 run || { cat "$T/err7" >&2; fail "A5-05: run при верных часах"; }
  touch "$T/dir7/db-20260105T020000Z.dump.age"; snap7 > "$T/before7"; ls "$T/dir7" > "$T/before7l"; echo "$sh7" > "$T/shift7"
  eb7 run && fail "A5-05: копия сделана при часах, сдвинутых на $sh7 с" || true
  grep -q 'часы сервера расходятся с хранилищем' "$T/err7" || { cat "$T/err7" >&2; fail "A5-05: нет сообщения о сдвиге часов"; }
  snap7 | cmp -s - "$T/before7" || fail "A5-05: хранилище изменено при сдвиге часов $sh7"
  ls "$T/dir7" | cmp -s - "$T/before7l" || fail "A5-05: локальные копии изменены при сдвиге часов $sh7"
done
# 7б. время хранилища не получено, часы ушли вперед: запуск идет, прореживание пропущено (разрыв между новой и прежними метками)
reset7; seed7 "${daily[@]}"; touch "$T/noclock7"; echo 5184000 > "$T/shift7"
eb7 run || { cat "$T/err7" >&2; fail "A5-05: run без времени хранилища"; }
grep -q 'прореживание пропущено' "$T/err7" || fail "A5-05: прореживание не пропущено при неизвестном времени"
whole7 "${daily[@]}"
# запусков с теми же часами больше, чем PRUNE_KEEP: разрыв ищется по всему списку, прежние комплекты целы
for i in 1 2 3 4 5 6 7 8; do eb7 run || fail "A5-05: повторный run $i при неизвестном времени"; done
whole7 "${daily[@]}"
# часы исправлены: метки из будущего названы и не удаляются, прежние комплекты целы
echo 0 > "$T/shift7"; rm -f "$T/noclock7"; eb7 run || { cat "$T/err7" >&2; fail "A5-05: run после исправления часов"; }
grep -q 'комплектов с меткой из будущего: 9' "$T/err7" || { cat "$T/err7" >&2; fail "A5-05: метки из будущего не названы"; }
whole7 "${daily[@]}"
[[ "$("$T/eb7" sets 2>/dev/null | grep -c 'из будущего$')" == 9 && "$("$T/eb7" sets 2>/dev/null | grep -vc 'из будущего$')" == 11 ]] || fail "A5-05: команда sets: $("$T/eb7" sets 2>&1 | tr '\n' ' ')"
# 7в. минимум: часы верны, но копий давно не было. Новая копия и шесть прежних остаются при любом возрасте, более старые удаляются
reset7; old=(); for i in 100 101 102 103 104 105 106 107; do old+=("$(day "-$i days")"); done; seed7 "${old[@]}"
eb7 run || { cat "$T/err7" >&2; fail "A5-05: run после долгого простоя"; }
whole7 "${old[@]:0:6}"; gone7 "${old[@]:6}"
# 7г. обычный режим не изменился: старше 14 суток остаются только воскресенья, старше 56 суток ничего
reset7; seed7 "${daily[@]}"; sun=$(day 'last sunday -3 weeks'); sat=$(day "$sun -1 day"); seed7 "$sun" "$sat" "$(day '-60 days')"
eb7 run || fail "A5-05: обычный run"
whole7 "${daily[@]}" "$sun"; gone7 "$sat" "$(day '-60 days')"
# границы сроков: 14 суток держатся все, на 15-е только воскресенье; воскресенье держится по 56-е сутки, следующее удаляется
reset7; d15=$(day '-15 days'); [[ "$(date -u -d "$d15" +%u)" != 7 ]] || d15=$(day '-16 days')
for ((k = 50; k <= 56; k++)); do s56=$(day "-$k days"); [[ "$(date -u -d "$s56" +%u)" == 7 ]] && break; done; s63=$(day "$s56 -7 days")
seed7 "${daily[@]}" "$(day '-14 days')" "$d15" "$s56" "$s63"; eb7 run || fail "run на границах сроков"
whole7 "${daily[@]}" "$(day '-14 days')" "$s56"; gone7 "$d15" "$s63"
# 7д. список комплектов не получен: ничего не удаляется (ошибка чтения это не «комплектов нет»), команда sets отвечает ошибкой
reset7; seed7 "${daily[@]}" "$(day '-60 days')"; touch "$T/nolist7"
eb7 run || fail "A5-05: run без списка комплектов"
grep -q 'список комплектов хранилища не получен' "$T/err7" || fail "A5-05: нет предупреждения о списке комплектов"
whole7 "${daily[@]}" "$(day '-60 days')"
eb7 sets && fail "A5-05: sets при ошибке списка вернул успех" || true
rm -f "$T/nolist7"; rm -rf "$T/remote7/sets"; [[ -z "$("$T/eb7" sets 2>/dev/null)" ]] || fail "A5-05: sets пустого хранилища не пуст"
# 7е. Аудит A5-04: пока восстановление сервера не закончено, копия пустой базы не делается; после переключения баз делается
reset7; seed7 "${daily[@]}"; snap7 > "$T/before7"
printf 'set=20260101T020000Z\nrestored=1\n' > "$T/etc/restore-pending"
eb7 run && fail "A5-04: копия сделана во время восстановления сервера" || true
grep -q 'идет восстановление сервера из копии' "$T/err7" || fail "A5-04: нет сообщения о незаконченном восстановлении"
snap7 | cmp -s - "$T/before7" || fail "A5-04: хранилище изменено во время восстановления"
echo 'switched=1' >> "$T/etc/restore-pending"; eb7 run || { cat "$T/err7" >&2; fail "A5-04: копия после переключения баз"; }
rm -f "$T/etc/restore-pending"
# 7ж. копий в сутки много (каждые три часа и при каждом выкате): последние семь комплектов это часы, поэтому после простоя держится еще
# и новейшая копия каждых из последних семи суток с копиями (сегодня, вчера и пять давних); остальные копии давних суток удаляются
reset7; y7=(); for h in 01 02 03 04 05 06 07 08; do y7+=("$(day '-1 day')T${h}0000Z"); done; seed7 "${y7[@]}"
late=(); early=(); for i in 100 101 102 103 104 105 106; do early+=("$(day "-$i days")T010000Z"); late+=("$(day "-$i days")T020000Z"); done; seed7 "${late[@]}" "${early[@]}"
eb7 run || { cat "$T/err7" >&2; fail "run после простоя с частыми копиями"; }
whole7 "${y7[@]}" "${late[@]:0:5}"; gone7 "${late[@]:5}" "${early[@]}"
# 7з. цена прореживания: число запусков date не растет с числом комплектов (29.12.2026: 530 комплектов, 25 секунд из 30 каждой копии)
reset7; seed7 "${daily[@]}"; : > "$T/dates7"; eb7 run || fail "run при десяти комплектах"; few=$(wc -l < "$T/dates7")
for h in 03 05 07 09 11 13 15 17 19 21; do for d in "${daily[@]}"; do seed7 "${d}T${h}0000Z"; done; done
: > "$T/dates7"; eb7 run || fail "run при ста десяти комплектах"; many=$(wc -l < "$T/dates7")
(( few > 0 && many - few < 30 )) || fail "прореживание снова запускает date на каждый комплект: $few раз при 10 комплектах, $many при 110"
# 7и. счет времени метки совпадает с date на всех днях 2024-2032 годов, негодные метки отвергаются
sed -n '/^EP=0$/,/^}$/p' "$here/echo-backup" > "$T/label.sh"; grep -q '^label_epoch()' "$T/label.sh" || fail "нет label_epoch в echo-backup"
( set -Eeuo pipefail; . "$T/label.sh"
  for ((i = 0; i < 3288; i++)); do printf '@%s\n' "$((1704067200 + i * 86400 + i * 7919 % 86400))"; done | date -u -f - '+%Y%m%dT%H%M%SZ %s' > "$T/labels7"
  while read -r l e; do label_epoch "$l" && [[ "$EP" == "$e" ]] || { echo "метка $l: $EP вместо $e" >&2; exit 1; }; done < "$T/labels7"
  for l in 20260229T000000Z 21000229T000000Z 20260431T000000Z 20261301T000000Z 20260001T000000Z 20260100T000000Z 20260132T000000Z 20260101T240000Z 20260101T006000Z 20260101T000060Z 20260101T000000 x20260101T000000Z ''; do
    ! label_epoch "$l" || { echo "принята негодная метка $l" >&2; exit 1; }
  done
  [[ "$(sort -u "$T/labels7" | wc -l)" == 3288 ]] ) || fail "счет времени метки разошелся с date"
drop_test_dbs
echo "echo-backup: все проверки прошли"
