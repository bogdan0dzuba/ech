#!/usr/bin/env bash
# Issue 630 (A12-05): что делает каждая команда echo-ctl, когда база на вершине, старше кода, новее кода (откат через миграцию) и недоступна.
# echo-ctl берется целиком, на копии с путями временного каталога; python, systemctl и копии заменены заглушками. Нужен root.
# Слова настоящего alembic («Can't locate revision») сверяет app/tests/test_echo_ctl_schema.py.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"; trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
R=$(printf 'a%.0s' {1..40}); X=$(printf 'c%.0s' {1..40}); CT=1798000000
ROOT=$T/opt; ETC=$T/etc; E=$T/echo-ctl
mkdir -p "$ROOT/bin" "$ROOT/releases/$R/api/"{echo_api,migrations,wheelhouse} "$ROOT/releases/$R/content/kuhni/2026-12" "$ROOT/content-ext/$X/content" "$ETC" "$T/bin" "$T/log" "$T/run" "$T/tmp" "$T/bk" "$T/units"
: > "$ROOT/releases/$R/api/alembic.ini"; : > "$ROOT/releases/$R/api/echo_api/ai_launch.py"; echo 'x==1' > "$ROOT/releases/$R/api/requirements.lock"
ln -s "$ROOT/releases/$R" "$ROOT/current"
sed -e "s#^export LC_ALL=C PATH=#export LC_ALL=C PATH=$T/bin:#" -e "s#^ROOT=/opt/echo\$#ROOT=$ROOT#" -e "s#^ETC=/etc/echo\$#ETC=$ETC#" \
    -e "s#^LOGDIR=/var/log/echo\$#LOGDIR=$T/log#" -e "s#^STATE=/var/lib/echo-ctl #STATE=$T/state #" -e "s#^FLAG=.*#FLAG=$T/api-enabled#" \
    -e "s#^BKDIR=.*#BKDIR=$T/bk#" -e "s#^UNIT_DIR=.*#UNIT_DIR=$T/units#" -e "s#/run/echo#$T/run#g" -e "s#/var/tmp#$T/tmp#g" "$here/echo-ctl" > "$E"
for want in "PATH=$T/bin:" "ROOT=$ROOT" "ETC=$ETC" "LOGDIR=$T/log" "STATE=$T/state " "FLAG=$T/api-enabled" "BKDIR=$T/bk"; do grep -qF -- "$want" "$E" || fail "копия echo-ctl без «$want»"; done
! grep -nE '^[A-Z_]+=/(opt/echo|etc/echo|var/backups|var/lib/echo-ctl)' "$E" || fail "в копии остались пути сервера"
chmod +x "$E"
printf 'DATABASE_URL=postgresql+psycopg://echo_app:%064d@127.0.0.1:5432/echo\n' 0 > "$ETC/database.env"
printf 'TOKEN_ENC_KEY=%s\n' "$(printf 'k%.0s' {1..43})" > "$ETC/token.env"
printf 'BACKUP_AGE_RECIPIENT=age1%s\n' "$(printf 'q%.0s' {1..58})" > "$ETC/backup.env"
# runuser: команда идет сразу, без смены пользователя; psql и прочее от postgres отвечает пустотой
cat > "$T/bin/runuser" <<'S'
#!/bin/bash
[[ "$2" == echo ]] || exit 0
while [[ $1 != -- ]]; do shift; done; shift; exec "$@"
S
printf '#!/bin/bash\n' > "$T/bin/chgrp"   # группы echo на машине теста нет
printf '#!/bin/bash\necho "systemctl $*" >> "%s/calls"\n' "$T" > "$T/bin/systemctl"
printf '#!/bin/bash\necho "backup $*" >> "%s/calls"\n' "$T" > "$ROOT/bin/echo-backup"
vid=$(sha256sum "$ROOT/releases/$R/api/requirements.lock" | cut -c1-40); mkdir -p "$ROOT/venvs/$vid/bin"
cat > "$ROOT/venvs/$vid/bin/python" <<S
#!/bin/bash
if [[ "\$*" == "-m alembic current" ]]; then
  echo 'INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.' >&2
  case "\$(cat "$T/base")" in
    head) echo '0181 (head)' ;;
    behind) echo 0180 ;;
    empty) ;;
    newer) echo "FAILED: Can't locate revision identified by '0999'"; exit 255 ;;
    down) echo "sqlalchemy.exc.OperationalError: postgresql+psycopg://echo_app:x@127.0.0.1/echo postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1/echo (head)" >&2; exit 1 ;;
  esac
  exit 0
fi
echo "python \$*" >> "$T/calls"
S
chmod +x "$T/bin/"* "$ROOT/bin/echo-backup" "$ROOT/venvs/$vid/bin/python"
run() {  # run БАЗА КОМАНДА...: rc, $T/o (stdout), $T/e (stderr), $T/calls
  echo "$1" > "$T/base"; shift
  rm -f "$T/calls" "$T/api-enabled"; : > "$T/calls"; rc=0
  local in=/dev/null; [[ $1 != niche-reach ]] || in=$T/ask   # пустой запрос она отвергает сама
  "$E" "$@" >"$T/o" 2>"$T/e" <"$in" || rc=$?
  ! grep -q TOPSECRET "$T/o" "$T/e" "$T/log/ctl.log" || fail "$1: пароль базы в выводе или журнале"
}
acted() { grep -qE '^(python|systemctl restart)' "$T/calls"; }   # дошла до дела: python кроме alembic current или запуск службы
printf '{"items":[{"slug":"kuhni","sources":[["vk","kuhni"]]}],"schema":1}\n' > "$T/ask"
CID=0a1b2c3d-1111-4222-8333-444455556666; REQ=9f8e7d6c-1111-4222-8333-444455556666; W=octocat:1
# команда | что на базе новее кода
MATRIX="api-start $R|allow
numbers|allow
metrika-probe lida|allow
niche-reach|allow
publisher-status|allow
publication-decide $CID $REQ failed $W|allow
work-access|allow
blog-export|refuse
blog-articles kuhni|refuse
site-blog-decide|allow
client-delete list - - $W|allow
client-delete dry-run $CID - $W|refuse
client-delete verify $CID - $W|refuse
client-delete revoke $CID $REQ $W|refuse
client-delete apply $CID $REQ $W|refuse
client-delete apply-overdue $CID $REQ $W|refuse
weekly-rebuild 1 2026-12-21 late_data $W|refuse
ai-launch status - $W|refuse
ai-launch stop-pictures - $W|allow
content-input|refuse
content-import $R|refuse
content-import-ext $X $CT|refuse"
n=0
while IFS='|' read -r cmd newer; do
  n=$((n + 1)); read -ra a <<< "$cmd"
  # база старше кода или пустая: отказ и верный совет
  for b in behind empty; do
    run "$b" "${a[@]}"; [[ $rc != 0 ]] && ! acted && grep -q "миграции не на head: сначала migrate $R" "$T/e" || fail "$cmd, база $b: rc=$rc $(cat "$T/e" "$T/calls")"
  done
  # ревизию узнать не удалось: отказ без совета про миграцию, причина в журнале сервера
  : > "$T/log/ctl.log"
  run down "${a[@]}"; [[ $rc != 0 ]] && ! acted && grep -q 'ревизия базы не определена' "$T/e" && ! grep -q migrate "$T/e" || fail "$cmd, база недоступна: rc=$rc $(cat "$T/e" "$T/calls")"
  grep -q '^alembic current: .*OperationalError' "$T/log/ctl.log" || fail "$cmd: причины нет в журнале сервера"
  ! grep -q OperationalError "$T/e" "$T/o" || fail "$cmd: подробности сбоя alembic ушли в канал SSH (публичный журнал Actions)"
  run newer "${a[@]}"
  ! grep -q 'сначала migrate' "$T/e" "$T/o" || fail "$cmd: на базе новее кода советует migrate"
  grep -q "база новее кода (ревизия 0999 неизвестна релизу $R" "$T/e" && ! grep -q 'новее кода' "$T/o" || fail "$cmd: нет объяснения или оно в stdout: $(cat "$T/e")"
  if [[ $newer == allow ]]; then acted || fail "$cmd: не выполнена на базе новее кода: $(cat "$T/e")"
  else [[ $rc != 0 && ! -s $T/calls ]] && grep -q 'команда ждет выката исправленного коммита' "$T/e" || fail "$cmd: выполнена на базе новее кода: $(cat "$T/calls")"; fi
  run head "${a[@]}"; ! grep -qE 'migrate|новее кода|не определена' "$T/e" || fail "$cmd: на вершине: $(cat "$T/e")"
  case "$cmd" in content-import*) ;; *) acted || fail "$cmd: на вершине не выполнена: $(cat "$T/e")" ;; esac   # импорт целиком: test-echo-ctl-content-ext.sh
done <<< "$MATRIX"
run newer api-start "$R"; [[ $rc == 0 && -e $T/api-enabled ]] || fail "api-start на базе новее кода: rc=$rc"
run behind api-start "$R"; [[ ! -e $T/api-enabled ]] || fail "api-start выдал разрешение на базе старше кода"
# новая команда с проверкой ревизии идет только через schema_gate и должна попасть в таблицу выше
[[ $(grep -c '^ *\(PGOPTIONS=$ro \)\?schema_gate "' "$here/echo-ctl") == 15 ]] || fail "число вызовов schema_gate изменилось: дополнить таблицу"
[[ $(grep -c 'сначала migrate' "$here/echo-ctl") == 1 ]] || fail "проверка ревизии мимо schema_gate"

# migrate: на базе новее кода отказ до копии; на отставшей и пустой копия и upgrade идут как раньше
run newer migrate "$R"; [[ $rc != 0 ]] && ! grep -qE 'backup run|alembic upgrade' "$T/calls" && grep -q 'база новее кода (ревизия 0999' "$T/e" || fail "migrate на базе новее кода: rc=$rc $(cat "$T/e" "$T/calls")"
for b in head behind; do run "$b" migrate "$R"; [[ $rc == 0 ]] && grep -q 'backup run' "$T/calls" && grep -q 'python -m alembic upgrade head' "$T/calls" || fail "migrate, база $b: rc=$rc $(cat "$T/e")"; done
run empty migrate "$R"; grep -q 'python -m alembic upgrade head' "$T/calls" || fail "первая миграция пустой базы не идет: $(cat "$T/e")"
# status: ops/deploy-recover.sh и server-verify.yml ищут в строке ревизии «(head)»
line() { sed -n '/^== миграции/{n;p;q;}' "$T/o"; }
run newer status; [[ $rc == 0 && "$(line)" == "база новее кода: ревизия 0999 "* && "$(line)" != *'(head)'* ]] || fail "status: $(line)"
run head status; [[ $rc == 0 && "$(line)" == '0181 (head)' ]] || fail "status на вершине: $(line)"
run behind status; [[ $rc == 0 && "$(line)" == 0180 ]] || fail "status на отставшей базе: $(line)"
run down status; [[ $rc == 0 && "$(line)" == 'нет данных' ]] || fail "status без базы: $(line)"
# Issue 2049, rollback-check: подходит ли прежнему релизу нынешняя база. У каждого релиза своя вершина: окружение python по
# его requirements.lock отвечает head, если вершина равна ревизии базы из $T/rev, и «не знаю ревизию», если она больше
O=$(printf '1%.0s' {1..40}); N=$(printf '2%.0s' {1..40})   # O прежний (0180), R текущий, N не поднялся после выката (0183)
rel() {  # rel SHA ВЕРШИНА: релиз со всеми миграциями до нее
  local api=$ROOT/releases/$1/api v i; mkdir -p "$api/"{echo_api,migrations/versions,wheelhouse}; : > "$api/alembic.ini"; echo "x==$2" > "$api/requirements.lock"
  for i in 0179 0180 0181 0182 0183; do (( 10#$i > 10#$2 )) || : > "$api/migrations/versions/${i}_m.py"; done
  v=$(sha256sum "$api/requirements.lock" | cut -c1-40); mkdir -p "$ROOT/venvs/$v/bin"
  printf '#!/bin/bash\nr=$(cat "%s/rev"); [[ $r != down ]] || { echo "OperationalError postgresql+psycopg://echo_app:TOPSECRET@h/e"; exit 1; }\n[[ $r == %s ]] && { echo "$r (head)"; exit; }\n[[ $r > %s ]] && { echo "FAILED: Can\x27t locate revision identified by \x27$r\x27"; exit 255; }\necho "$r"\n' "$T" "$2" "$2" > "$ROOT/venvs/$v/bin/python"
  chmod +x "$ROOT/venvs/$v/bin/python"; echo "$ROOT/venvs/$v" > "$T/venv-$1"
}
rc_check() { echo "$1" > "$T/rev"; rc=0; : > "$T/calls"; "$E" rollback-check "${2:-$O}" > "$T/o" 2> "$T/e" || rc=$?; ! grep -q TOPSECRET "$T/o" "$T/e" "$T/log/ctl.log" || fail "rollback-check: пароль базы"; }
rel "$O" 0180; rel "$R" 0182; : > "$T/api-enabled"
rc_check 0180; [[ $rc == 0 && "$(cat "$T/o")" == $'api=on\nschema=head' ]] || fail "rollback-check, база та же: rc=$rc $(cat "$T/o" "$T/e")"
rc_check 0182; [[ $rc == 0 && "$(cat "$T/o")" == $'api=on\nschema=newer\nmigration=0181_m.py\nmigration=0182_m.py' && ! -s $T/calls ]] || fail "rollback-check через миграции: rc=$rc $(cat "$T/o" "$T/e")"
# базу обновил релиз, который сам не поднялся: текущий ее ревизии тоже не знает
rc_check 0183; [[ $rc == 1 ]] && grep -q 'ни один релиз на сервере не знает' "$T/e" || fail "rollback-check, ревизию никто не знает: rc=$rc"
rel "$N" 0183; rc_check 0183; [[ $rc == 0 && "$(grep -c '^migration=018[123]_m.py$' "$T/o")" == 3 ]] || fail "rollback-check после неудачного выката: rc=$rc $(cat "$T/o" "$T/e")"
for b in 0179 down; do rc_check $b; [[ $rc == 1 && ! -s $T/o ]] || fail "rollback-check, база $b: rc=$rc"; done
: > "$ROOT/releases/$R/api/migrations/versions/0182 \$(id).py"; rc_check 0182; rm "$ROOT/releases/$R/api/migrations/versions/0182 \$(id).py"; [[ $rc == 1 && ! -s $T/o ]] || fail "rollback-check: странное имя файла прошло"
rc_check 0182 "${O:0:12}"; [[ $rc == 1 ]] || fail "rollback-check: неполный SHA"
# долгая команда echo-ctl откат не держит
( exec 8> "$T/run/echo-ctl.lock"; flock 8; sleep 3 ) & sleep 0.3; s=$SECONDS; rc_check 0182; [[ $rc == 0 ]] && (( SECONDS - s < 3 )) || fail "rollback-check ждет общую блокировку"; wait
# API остановлен (api-stop): база проверяется все равно, его включат на ней же
rm "$T/api-enabled"; rc_check 0182; [[ $rc == 0 && "$(head -n 2 "$T/o")" == $'api=off\nschema=newer' ]] || fail "rollback-check при выключенном API: rc=$rc"; : > "$T/api-enabled"
mv "$(cat "$T/venv-$O")" "$T/gone"; rc_check 0182; [[ $rc == 1 ]] && grep -q 'окружения python' "$T/e" || fail "rollback-check без окружения: rc=$rc"
echo "OK: команды echo-ctl и ревизия базы, проверено команд: $n"
