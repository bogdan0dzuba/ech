#!/usr/bin/env bash
# Проверка ops/deploy-recover.sh (Issue 372): настоящий deploy-switch на временном каталоге, подмены ssh, systemctl и
# проверок здоровья. Модель API: файл $T/apiver хранит версию, с которой «работает» служба; перезапуск ставит туда
# релиз, на который указывает current; сбой перезапуска оставляет прежнюю версию.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/releases" "$T/run" "$T/bin"
sed -e "s#^ROOT=/opt/echo#ROOT=$T#" -e "s#^LOGDIR=/var/log/echo#LOGDIR=$T/log#" \
    -e "s#install -d -m 0750 -o root -g root#install -d -m 0750#" \
    -e "s#^LOCKDIR=.*#LOCKDIR=$T/run#" -e "s#install -d -m 0700 -o root -g root#install -d -m 0700#" \
    -e "s#^SYSTEMCTL=.*#SYSTEMCTL=$T/systemctl#" -e "s#^RESTART_TIMEOUT=[0-9]*#RESTART_TIMEOUT=5#" \
    -e "s#^API_FLAG=.*#API_FLAG=$T/no-api#" "$here/deploy-switch" > "$T/ds"
chmod +x "$T/ds"
cat > "$T/systemctl" <<STUB
#!/usr/bin/env bash
case "\$1" in
  cat) [[ -f "$T/unit" ]] ;;
  restart)
    id=\$(basename "\$(readlink "$T/current" 2>/dev/null)")
    grep -qx "\$id" "$T/bad" 2>/dev/null && exit 1
    echo "\$id" > "$T/apiver" ;;
  *) exit 1 ;;
esac
STUB
# ssh: «хост» echo и команда одной строкой. $T/down: сколько вызовов подряд отвечать обрывом связи (код 255).
# $T/drop-after: после выполнения команды, содержащей это слово, оборвать связь (команда на сервере выполнилась).
cat > "$T/bin/ssh" <<STUB
#!/usr/bin/env bash
cmd=\${@: -1}
if [[ -s "$T/down" ]]; then n=\$(cat "$T/down"); if (( n > 0 )); then echo \$((n-1)) > "$T/down"; exit 255; fi; fi
case "\$cmd" in
  "sudo -n /opt/echo/bin/deploy-switch status") if [[ -f "$T/status-empty" ]] || { [[ -f "$T/status-empty-after" ]] && grep -q 'switch rollback' "$T/ssh.log"; }; then rc=0; else "$T/ds" status; rc=\$?; fi ;;
  "sudo -n /opt/echo/bin/deploy-switch rollback") if [[ -s "$T/misroute" ]]; then "$T/ds" switch "\$(cat "$T/misroute")"; rc=\$?; else "$T/ds" rollback; rc=\$?; fi ;;
  "sudo -n /opt/echo/bin/deploy-switch "*) args=\${cmd#sudo -n /opt/echo/bin/deploy-switch }; "$T/ds" \$args; rc=\$? ;;
  "test -x /opt/echo/bin/echo-ctl") [[ ! -f "$T/ctl-down" ]] || exit 255; [[ -f "$T/ctl" ]]; rc=\$? ;;
  "sudo -n /opt/echo/bin/echo-ctl status") cat "$T/ctl"; rc=0 ;;
  "sudo -n /opt/echo/bin/echo-ctl rollback-check "*) cat "$T/check"; rc=\$(cat "$T/check-rc" 2>/dev/null || echo 0) ;;
  "sudo -n /opt/echo/bin/echo-ctl publisher-disable") rc=\$(cat "$T/pub-rc" 2>/dev/null || echo 0) ;;
  "sudo -n /opt/echo/bin/echo-ctl site-live-follow") echo "follow \$(basename "\$(readlink "$T/current" 2>/dev/null)" 2>/dev/null)" >> "$T/follow"; rc=\$(cat "$T/follow-rc" 2>/dev/null || echo 0); echo "site-live=x" ;;
  *) echo "неожиданная команда ssh: \$cmd" >&2; exit 99 ;;
esac
echo "\$cmd" >> "$T/ssh.log"
if [[ -s "$T/drop-after" ]] && [[ "\$cmd" == *"\$(cat "$T/drop-after")"* ]]; then exit 255; fi
exit \$rc
STUB
cat > "$T/health" <<STUB
#!/usr/bin/env bash
# сайт отвечает версией current; none: current нет (503); версии из $T/health-bad не отвечают
cur=\$(basename "\$(readlink "$T/current" 2>/dev/null)" 2>/dev/null || true); [[ -e "$T/current" ]] || cur=none
grep -qx "\$1" "$T/health-bad" 2>/dev/null && exit 1
[[ "\$1" == "\$cur" ]]
STUB
cat > "$T/api" <<STUB
#!/usr/bin/env bash
# как check-api.sh: required=1 нужна точная версия; required=0 допустим отсутствующий API
v=\$(cat "$T/apiver" 2>/dev/null || true)
[[ "\$v" == "\$1" ]] && exit 0
[[ "\$2" == 0 && -z "\$v" ]]
STUB
chmod +x "$T/systemctl" "$T/bin/ssh" "$T/health" "$T/api"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40}); C=$(printf 'c%.0s' {1..40})
for id in $A $B $C; do mkdir -p "$T/releases/$id/site"; echo "$id" > "$T/releases/$id/site/index.html"; done
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
cur() { basename "$(readlink "$T/current" 2>/dev/null)" 2>/dev/null || true; }
prev() { cat "$T/previous" 2>/dev/null || true; }
reset() { rm -rf "$T/worked" "$T/check" "$T/check-rc" "$T/pub-rc" "$T/rolled-back" "$T/follow" "$T/follow-rc" "$T/summary" "$T/status-empty" "$T/misroute" "$T/ctl-down" "$T/current" "$T/previous" "$T/apiver" "$T/bad" "$T/health-bad" "$T/down" "$T/drop-after" "$T/ssh.log" "$T/log"; touch "$T/unit"; rm -f "$T/ctl"; }
sw() { "$T/ds" switch "$1" 2>/dev/null; }
rec() {  # rec <аргументы deploy-recover.sh>: код выхода в $rc, вывод в $T/out
  rc=0
  PATH="$T/bin:$PATH" SSH_OPTS="" CHECK_HEALTH="$T/health" CHECK_API="$T/api" MIGRATIONS="$T/mig" STATUS_RETRIES=3 STATUS_DELAY=0 \
    "$here/deploy-recover.sh" "$@" > "$T/out" 2>&1 || rc=$?
}
rollbacks() { grep -c 'deploy-switch rollback' "$T/ssh.log" 2>/dev/null || true; }
export GITHUB_STEP_SUMMARY=$T/summary

# 1. релиз переключен, проверка здоровья не прошла: откат на предыдущий, сайт и API подтверждены
reset; sw "$A"; sw "$B"; echo "$B" > "$T/health-bad"
rec after-failure "$B" "$A" 1
[[ $rc == 0 && $(cur) == "$A" && "$(cat "$T/apiver")" == "$A" ]] || { cat "$T/out"; fail "1: rc=$rc current=$(cur)"; }
[[ $(rollbacks) == 1 ]] || fail "1: откат не вызван один раз"

# 2. сервер сам откатил релиз (сбой перезапуска, код 10): второй откат НЕ делается, previous не затронут
reset; sw "$A"; sw "$B"; echo "$C" > "$T/bad"
rc2=0; "$T/ds" switch "$C" 2>/dev/null || rc2=$?
[[ $rc2 == 10 && $(cur) == "$B" && $(prev) == "$A" ]] || fail "2: подготовка rc=$rc2 current=$(cur) previous=$(prev)"
rm -f "$T/ssh.log"; rec after-failure "$C" "$B" 1
[[ $rc == 0 && $(cur) == "$B" && $(prev) == "$A" && "$(cat "$T/apiver")" == "$B" ]] || { cat "$T/out"; fail "2: rc=$rc current=$(cur) previous=$(prev)"; }
[[ $(rollbacks) == 0 ]] || fail "2: выполнен лишний откат (ушли бы на $A)"

# 3. старый deploy-switch: связь оборвалась между переключением симлинка и перезапуском (current=C, API еще на B)
reset; sw "$A"; sw "$B"; printf '%s\n' "$B" > "$T/previous"; ln -sfn "$T/releases/$C" "$T/current"
rec after-failure "$C" "$B" 1
[[ $rc == 0 && $(cur) == "$B" && "$(cat "$T/apiver")" == "$B" ]] || { cat "$T/out"; fail "3: rc=$rc current=$(cur) apiver=$(cat "$T/apiver")"; }

# 4. переключение выполнилось, но связь оборвалась ответом 255: состояние сверяется, а не угадывается
reset; sw "$A"; printf 'switch' > "$T/drop-after"
rc4=0; PATH="$T/bin:$PATH" SSH_OPTS="" ssh echo "sudo -n /opt/echo/bin/deploy-switch switch $B" >/dev/null 2>&1 || rc4=$?
[[ $rc4 == 255 && $(cur) == "$B" ]] || fail "4: подготовка rc=$rc4 current=$(cur)"
rm -f "$T/drop-after"; echo 2 > "$T/down"   # первые два запроса состояния тоже оборваны
rec after-failure "$B" "$A" 1
[[ $rc == 0 && $(cur) == "$A" ]] || { cat "$T/out"; fail "4: rc=$rc current=$(cur)"; }

# 5. связи нет совсем: человек, ничего не угадывается и не откатывается
reset; sw "$A"; sw "$B"; echo 99 > "$T/down"
rec after-failure "$B" "$A" 1
[[ $rc == 1 && $(cur) == "$B" ]] || fail "5: rc=$rc current=$(cur)"
grep -q "::error::" "$T/out" || fail "5: нет ::error::"

# 6. проверка не прошла у релиза, который уже был текущим до выката (PREV=SHA): откат не делается
reset; sw "$A"; echo "$A" > "$T/health-bad"
rec after-failure "$A" "$A" 1
[[ $rc == 1 && $(cur) == "$A" && $(rollbacks) == 0 ]] || fail "6: rc=$rc"

# 6б. повтор уже текущего релиза (PREV=SHA), перезапуск падает: сервер сам вернул previous (код 10, previous=сбойный релиз);
#     второй откат не делается, версия вернувшегося релиза подтверждается (Д1 приемки PR 390)
reset; sw "$A"; sw "$B"; echo "$B" > "$T/bad"
rc2=0; "$T/ds" switch "$B" 2>/dev/null || rc2=$?
[[ $rc2 == 10 && $(cur) == "$A" && $(prev) == "$B" ]] || fail "6б: подготовка rc=$rc2 current=$(cur) previous=$(prev)"
rm -f "$T/ssh.log"; rec after-failure "$B" "$B" 1
[[ $rc == 0 && $(cur) == "$A" && $(rollbacks) == 0 && "$(cat "$T/apiver")" == "$A" ]] || { cat "$T/out"; fail "6б: rc=$rc current=$(cur)"; }
grep -q "возврат на $A" "$T/out" || fail "6б: версия вернувшегося релиза не подтверждена"
# 6в. то же, но вернувшийся релиз не отвечает: ошибка, а не тихий успех
echo "$A" > "$T/health-bad"; rec after-failure "$B" "$B" 1
[[ $rc == 1 ]] || fail "6в: rc=$rc"
# 6г. повтор единственного релиза (previous пуст), перезапуск падает: сервер current НЕ снимает (код 11, сайт жив),
#     recover по правилу «у уже текущего релиза откат не делаю» просит человека (С1 приемки «сломай» PR 390)
reset; sw "$A"; echo "$A" > "$T/bad"
rc2=0; "$T/ds" switch "$A" 2>/dev/null || rc2=$?
[[ $rc2 == 11 && $(cur) == "$A" ]] || fail "6г: подготовка rc=$rc2 current=$(cur)"
rm -f "$T/ssh.log"; rec after-failure "$A" "$A" 0
[[ $rc == 1 && $(cur) == "$A" && $(rollbacks) == 0 ]] || { cat "$T/out"; fail "6г: rc=$rc"; }
# 6е. PREV=SHA, current пуст (снят не нашим откатом): не «откат сервера», нужен человек (Д3 дельты приемки PR 390)
reset; sw "$A"; sw "$B"; rm -f "$T/current"; printf '%s\n' "$B" > "$T/previous"
rec after-failure "$B" "$B" 1
[[ $rc == 1 && $(rollbacks) == 0 ]] || { cat "$T/out"; fail "6е: пустой current принят как откат сервера (rc=$rc)"; }
# 6д. PREV=SHA, но current чужой релиз, previous не SHA: это не наш откат
reset; sw "$A"; sw "$B"
rec after-failure "$C" "$C" 1
[[ $rc == 1 && $(cur) == "$B" && $(rollbacks) == 0 ]] || fail "6д: rc=$rc"

# 7. неожиданное состояние (current не SHA и не PREV): ничего не трогаем
reset; sw "$A"; sw "$B"
rec after-failure "$C" "$A" 1
[[ $rc == 1 && $(cur) == "$B" && $(rollbacks) == 0 ]] || fail "7: rc=$rc"

# 7б. rollback ушел не на PREV (previous на сервере не равен PREV, который знает workflow): ошибка, а не «Откат выполнен»
reset; sw "$A"; sw "$B"; sw "$C"
rec after-failure "$C" "$A" 1
[[ $rc == 1 ]] || { cat "$T/out"; fail "7б: rc=$rc, откат не на PREV принят"; }
grep -q "должен быть" "$T/out" || fail "7б: нет сообщения о сверке current после отката"
# 7в. status ответил кодом 0, но пустым выводом (нет строк current= и previous=): состояние неизвестно, человек
reset; sw "$A"; sw "$B"; touch "$T/status-empty"
rec after-failure "$B" "$A" 1
[[ $rc == 1 && $(rollbacks) == 0 ]] || fail "7в: rc=$rc"
grep -q "состояние релиза неизвестно" "$T/out" || { cat "$T/out"; fail "7в: пустой status принят как состояние"; }

# 8. первый выкат (PREV=none): откат снимает current, сайт без релиза отвечает 503
reset; sw "$A"; echo "$A" > "$T/health-bad"
rec after-failure "$A" none 0
[[ $rc == 0 && -z "$(cur)" ]] || { cat "$T/out"; fail "8: rc=$rc current=$(cur)"; }
# 8б. первый выкат, сервер сам снял current после сбоя перезапуска (код 10): второй откат не нужен
reset; echo "$A" > "$T/bad"; rc2=0; "$T/ds" switch "$A" 2>/dev/null || rc2=$?
[[ $rc2 == 10 && -z "$(cur)" ]] || fail "8б: подготовка rc=$rc2"
rm -f "$T/ssh.log"; rec after-failure "$A" none 0
[[ $rc == 0 && $(rollbacks) == 0 ]] || { cat "$T/out"; fail "8б: rc=$rc"; }

# 9. откат на предыдущий релиз не перезапустил его API: ОШИБКА (человек), а не тихий успех
reset; sw "$A"; sw "$B"; echo "$A" > "$T/bad"; echo "$B" > "$T/health-bad"
rec after-failure "$B" "$A" 1
[[ $rc == 1 ]] || { cat "$T/out"; fail "9: rc=$rc, ожидалась ошибка"; }
grep -q "API не отвечает" "$T/out" || fail "9: нет сообщения про API"

# 10. после отката сайт не отвечает версией предыдущего релиза: ошибка
reset; sw "$A"; sw "$B"; printf '%s\n%s\n' "$A" "$B" > "$T/health-bad"
rec after-failure "$B" "$A" 1
[[ $rc == 1 ]] || fail "10: rc=$rc"

# 11. неверные аргументы
rec after-failure "zz" none 0; [[ $rc != 0 ]] || fail "11: плохой sha принят"

# --- ручной откат ---
# 12. ручной откат проверяет версию API (API включен: флаг запуска есть)
reset; sw "$A"; sw "$B"; echo "флаг-запуска=есть" > "$T/ctl"
rec manual-rollback
[[ $rc == 0 && $(cur) == "$A" && "$(cat "$T/apiver")" == "$A" ]] || { cat "$T/out"; fail "12: rc=$rc"; }
# 13. ручной откат: перезапуск API не удался (старый API остался на другой версии): ошибка, не тихий успех
reset; sw "$A"; sw "$B"; echo "флаг-запуска=есть" > "$T/ctl"; echo "$A" > "$T/bad"
rec manual-rollback
[[ $rc == 1 ]] || { cat "$T/out"; fail "13: rc=$rc, ожидалась ошибка"; }
# 14. ручной откат: API включен, но служба остановлена (нет версии): ошибка; API не включен: успех без версии
reset; sw "$A"; sw "$B"; echo "флаг-запуска=есть" > "$T/ctl"; rm -f "$T/unit" "$T/apiver"
rec manual-rollback; [[ $rc == 1 ]] || fail "14: API без версии принят при включенном API (rc=$rc)"
reset; sw "$A"; sw "$B"; rm -f "$T/unit" "$T/apiver"
rec manual-rollback; [[ $rc == 0 && $(cur) == "$A" ]] || { cat "$T/out"; fail "14б: rc=$rc"; }
# 15. нет предыдущего релиза: откатывать некуда
reset; sw "$A"
rec manual-rollback; [[ $rc == 1 && $(cur) == "$A" ]] || fail "15: rc=$rc"
# 15б. previous совпадает с current (Issue 630): откат не вызывается, рабочий релиз на месте
echo "$A" > "$T/previous"
rec manual-rollback; [[ $rc == 1 && $(cur) == "$A" ]] && grep -q "previous совпадает с текущим релизом" "$T/out" && ! grep -q "откат: код" "$T/out" || fail "15б: rc=$rc $(cat "$T/out")"
# 16. нет связи при определении включенного API: ошибка, а не «API нет»
reset; sw "$A"; sw "$B"; echo "флаг-запуска=есть" > "$T/ctl"; touch "$T/ctl-down"
rec manual-rollback; [[ $rc == 1 ]] || fail "16: rc=$rc, при обрыве связи API нельзя считать выключенным"
grep -q "нет связи с сервером (ssh код 255)" "$T/out" || fail "16: нет сообщения об обрыве"

# 17. ручной откат: rollback вернул код 11 (перезапуск не удался), API не обязателен и версии нет: сам код 11 это ошибка
reset; sw "$A"; sw "$B"; rm -f "$T/apiver"; echo "$A" > "$T/bad"
rec manual-rollback
[[ $rc == 1 ]] || { cat "$T/out"; fail "17: код 11 отката принят (rc=$rc)"; }
grep -q "откат вернул код 11" "$T/out" || fail "17: нет сообщения про код отката"
# 18. ручной откат ушел не на previous: ошибка (иначе verify сверял бы current с самим собой)
reset; sw "$A"; sw "$B"; sw "$C"; echo "$A" > "$T/misroute"
rec manual-rollback
[[ $rc == 1 ]] || { cat "$T/out"; fail "18: откат не на previous принят (rc=$rc)"; }

# 19. страницы echo-ai.tech (решение 895, часть 5а): после сверки site-live переводится на фактический текущий релиз
reset; sw "$A"; sw "$B"; echo "$B" > "$T/health-bad"
rec after-failure "$B" "$A" 1
[[ $rc == 0 && "$(cat "$T/follow" 2>/dev/null)" == "follow $A" ]] || { cat "$T/out"; fail "19: follow не вызван после отката на $A (rc=$rc)"; }
# 19б. сборки под релиз нет (код 5): предупреждение, итог отката не меняется
reset; sw "$A"; sw "$B"; echo "$B" > "$T/health-bad"; echo 5 > "$T/follow-rc"
rec after-failure "$B" "$A" 1
[[ $rc == 0 ]] && grep -q "без статей блога" "$T/out" && grep -q "Блог echo-ai.tech" "$T/summary" || { cat "$T/out"; fail "19б: код 5 follow (rc=$rc)"; }
# 19в. follow не сработал (старый echo-ctl, код 1): итог отката тот же, в сводке «нужен человек»
reset; sw "$A"; sw "$B"; echo "$B" > "$T/health-bad"; echo 1 > "$T/follow-rc"
rec after-failure "$B" "$A" 1
[[ $rc == 0 ]] && grep -q "site-live-follow, код 1" "$T/summary" || { cat "$T/out"; fail "19в: сбой follow (rc=$rc)"; }
# 19г. откат не удался: follow все равно по факту сервера, код отказа сохраняется
reset; sw "$A"; sw "$B"; sw "$C"; echo "$A" > "$T/misroute"; echo "$C" > "$T/health-bad"
rec after-failure "$C" "$B" 0
[[ $rc == 1 && -s "$T/follow" ]] || { cat "$T/out"; fail "19г: rc=$rc, follow $(cat "$T/follow" 2>/dev/null)"; }
# 19д. неверные аргументы: к серверу не обращаемся
reset; rec after-failure zz none 0
[[ $rc == 2 && ! -e "$T/follow" ]] || fail "19д: rc=$rc, follow при неверных аргументах"
# 19е. ручной откат: follow после отката
reset; sw "$A"; sw "$B"
rec manual-rollback
[[ $rc == 0 && "$(cat "$T/follow" 2>/dev/null)" == "follow $A" ]] || { cat "$T/out"; fail "19е: ручной откат без follow (rc=$rc)"; }

# 20. повтор ручного отката (Re-run красного запуска, второе нажатие): откаченный релиз не возвращается (Issue 630)
rm -f "$T/ssh.log"; rec manual-rollback
[[ $rc == 1 && $(cur) == "$A" && $(rollbacks) == 0 ]] && grep -q "повторный откат вернул бы откаченный код" "$T/out" || { cat "$T/out"; fail "20: rc=$rc current=$(cur)"; }
# 20б. автоматический откат, затем ручной: сбойный релиз не возвращается
reset; sw "$A"; sw "$B"; echo "$B" > "$T/health-bad"; rec after-failure "$B" "$A" 1; [[ $rc == 0 ]] || fail "20б: rc=$rc"
rec manual-rollback; [[ $rc == 1 && $(cur) == "$A" ]] || fail "20б: rc=$rc current=$(cur)"

# 21. откат прошел через миграцию (Issue 630, A12-05): предупреждение, итог отката не меняется
ctl() { printf 'флаг-запуска=есть\n== миграции (alembic current)\n%s\n' "$1" > "$T/ctl"; }
note() { grep -q "База новее кода" "$T/summary" 2>/dev/null; }
reset; sw "$A"; sw "$B"; echo "$B" > "$T/health-bad"; ctl "нет данных"
rec after-failure "$B" "$A" 1; [[ $rc == 0 ]] && note && grep -q "::warning::код на сервере не узнает ревизию базы" "$T/out" || { cat "$T/out"; fail "21: rc=$rc"; }
reset; sw "$A"; sw "$B"; ctl "нет данных"; rec manual-rollback; [[ $rc == 0 ]] && note || { cat "$T/out"; fail "21: ручной откат rc=$rc"; }
# 21б. ревизия на вершине или API не включен: предупреждения нет
reset; sw "$A"; sw "$B"; ctl "0168 (head)"; rec manual-rollback; [[ $rc == 0 ]] && ! note || fail "21б: rc=$rc"
reset; sw "$A"; sw "$B"; rec manual-rollback; [[ $rc == 0 ]] && ! note || fail "21б: без echo-ctl rc=$rc"

# --- Issue 2049: откат на отработавший релиз по SHA. Правило миграций настоящее (scripts/migration_gate.py) ---
mkdir -p "$T/mig"
printf 'from alembic import op\nimport sqlalchemy as sa\nrevision = "0201"\ndown_revision = "0200"\ndef upgrade():\n    op.add_column("article", sa.Column("x", sa.Text(), nullable=True))\ndef downgrade():\n    pass\n' > "$T/mig/0201_add.py"
printf 'from alembic import op\nrevision = "0202"\ndown_revision = "0201"\ndef upgrade():\n    op.drop_column("article", "x")\ndef downgrade():\n    pass\n' > "$T/mig/0202_drop.py"
three() { reset; sw "$A"; sw "$B"; sw "$C"; echo 'флаг-запуска=есть' > "$T/ctl"; printf 'api=on\nschema=head\n' > "$T/check"; rm -f "$T/ssh.log"; }
said() { grep -q "$1" "$T/ssh.log"; }
untouched() { [[ $rc == 1 && $(cur) == "$C" && $(rollbacks) == 0 ]] && grep -q '::error::' "$T/out"; }
# 30. база та же: откат через релиз, сайт и API подтверждены, публикатор не трогаем
three; rec manual-rollback "$A"
[[ $rc == 0 && $(cur) == "$A" && "$(cat "$T/apiver")" == "$A" ]] && ! said publisher-disable && grep -q "Ручной откат: $C -> $A" "$T/summary" || { cat "$T/out"; fail "30: rc=$rc current=$(cur)"; }
# 30б. повтор того же запуска: второго переключения нет, состояние подтверждено
rec manual-rollback "$A"; [[ $rc == 0 && $(cur) == "$A" && $(rollbacks) == 1 ]] || { cat "$T/out"; fail "30б: rc=$rc"; }
# 30в. прошлый запуск оборвался до перезапуска: релиз сменен, API держит прежний код; повтор перезапускает API
echo "$C" > "$T/apiver"; rec manual-rollback "$A"; [[ $rc == 0 && "$(cat "$T/apiver")" == "$A" && $(rollbacks) == 1 ]] || { cat "$T/out"; fail "30в: rc=$rc"; }
# 30г. API остановлен: его версия не обязательна; сервер не сказал, включен ли API: отказ; состояние echo-ctl (ждет долгие команды) до переключения не спрашиваем
three; printf 'api=off\nschema=head\n' > "$T/check"; echo x > "$T/ctl"; rec manual-rollback "$A"; [[ $rc == 0 && $(cur) == "$A" ]] || { cat "$T/out"; fail "30г: rc=$rc"; }
three; rec manual-rollback "$A"; [[ "$(sed '/switch rollback/,$d' "$T/ssh.log")" != *'echo-ctl status'* ]] || fail "30г: status до переключения"
three; echo schema=head > "$T/check"; rec manual-rollback "$A"; untouched || fail "30г: без api= rc=$rc"
# 31. после релиза только добавляющая миграция: публикатор выключен до переключения
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; rec manual-rollback "$A"
[[ $rc == 0 && $(cur) == "$A" && "$(grep -nE 'publisher-disable|switch rollback' "$T/ssh.log" | cut -d: -f1 | tr '\n' ' ')" =~ ^[0-9]+\ [0-9]+\ $ && "$(grep -m 1 -E 'publisher-disable|switch rollback' "$T/ssh.log")" == *publisher* ]] && grep -q 'Публикатор выключен' "$T/summary" || { cat "$T/out"; fail "31: rc=$rc"; }
# 31б. связь пропала после переключения: первый запуск и повтор оба говорят о выключенном публикаторе
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; echo 'switch rollback' > "$T/drop-after";
touch "$T/status-empty-after"; rec manual-rollback "$A"; rm -f "$T/status-empty-after"; [[ $rc == 1 ]] && grep -q 'состояние неизвестно.*Публикатор выключен' "$T/out" || { cat "$T/out"; fail "31б: rc=$rc"; }
rm -f "$T/drop-after" "$T/summary"; rec manual-rollback "$A"; [[ $rc == 0 && $(rollbacks) == 1 ]] && grep -q 'Публикатор выключен' "$T/summary" || { cat "$T/out"; fail "31б: повтор rc=$rc"; }
# 32. миграция удаляет столбец, неизвестна main, имя с путем, список пуст, непонятный ответ: отказ до переключения
for c in 'api=on\nschema=newer\nmigration=0201_add.py\nmigration=0202_drop.py\n' 'api=on\nschema=newer\nmigration=0203_none.py\n' 'api=on\nschema=newer\nmigration=../mig/0201_add.py\n' 'api=on\nschema=newer\n' 'чужое\n'; do
  three; printf "$c" > "$T/check"; rec manual-rollback "$A"; untouched && ! said publisher-disable || { cat "$T/out"; fail "32: $c rc=$rc"; }
done
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\nmigration=0202_drop.py\n' > "$T/check"; rec manual-rollback "$A"; grep -q '(0202_drop.py)' "$T/out" || fail "32: причина не названа"
# 33. сервер отказал в проверке базы или окружения; публикатор не выключился: отказ до переключения
three; echo 'ОШИБКА: rollback-check: окружения python уже нет' > "$T/check"; echo 1 > "$T/check-rc"; rec manual-rollback "$A"; untouched && grep -q 'ничего не изменено.*окружения python' "$T/out" || { cat "$T/out"; fail "33: rc=$rc"; }
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; echo 1 > "$T/pub-rc"; rec manual-rollback "$A"; untouched || fail "33: публикатор rc=$rc"
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; echo 3 > "$T/pub-rc"; rec manual-rollback "$A"; [[ $rc == 0 && $(cur) == "$A" ]] || fail "33: без таймера публикатора rc=$rc"
# 34. релиз не работал, текущий, неполный SHA, нет связи
D=$(printf '4%.0s' {1..40}); mkdir -p "$T/releases/$D/site"; echo x > "$T/releases/$D/site/index.html"
three; rec manual-rollback "$D"; untouched && grep -q "Можно на: $B $A" "$T/out" || { cat "$T/out"; fail "34: rc=$rc"; }
three; rec manual-rollback "$C"; untouched || fail "34: текущий rc=$rc"
for bad in "${A:0:12}" "$A; id" ''; do three; rec manual-rollback "$bad"; [[ $rc == 2 && ! -s "$T/ssh.log" ]] || fail "34: «$bad» rc=$rc"; done
three; echo 99 > "$T/down"; rec manual-rollback "$A"; [[ $rc == 1 && $(cur) == "$C" ]] && grep -q "нет связи" "$T/out" || fail "34: нет связи rc=$rc"
# 35. выбранный релиз не поднялся: сервер вернул нынешний, запуск красный и говорит о выключенном публикаторе
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; echo "$A" > "$T/bad"; rec manual-rollback "$A"
[[ $rc == 1 && $(cur) == "$C" ]] && grep -q "не выполнен (код 10), на сервере $C. Публикатор выключен" "$T/out" || { cat "$T/out"; fail "35: rc=$rc"; }
# 36. связь оборвалась во время переключения: итог по состоянию сервера
three; echo 'switch rollback' > "$T/drop-after"; rec manual-rollback "$A"; [[ $rc == 0 && $(cur) == "$A" ]] || { cat "$T/out"; fail "36: rc=$rc"; }
# 37. сайт после отката не отвечает версией релиза: красный
three; echo "$A" > "$T/health-bad"; rec manual-rollback "$A"; [[ $rc == 1 ]] && grep -q 'сайт не отвечает' "$T/out" || fail "37: rc=$rc"
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; echo "$A" > "$T/health-bad"; rec manual-rollback "$A"; [[ $rc == 1 ]] && grep -q 'сайт не отвечает версией.*Публикатор выключен' "$T/out" || { cat "$T/out"; fail "37: публикатор rc=$rc"; }
three; printf 'api=on\nschema=newer\nmigration=0201_add.py\n' > "$T/check"; rm "$T/unit"; rec manual-rollback "$A"; [[ $rc == 1 ]] && grep -q 'API не отвечает версией.*Публикатор выключен' "$T/out" || { cat "$T/out"; fail "37: API и публикатор rc=$rc"; }

echo "deploy-recover: все проверки прошли"
