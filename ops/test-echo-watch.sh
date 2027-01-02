#!/usr/bin/env bash
# Сторож служб echo-watch (Issue #628): копия скрипта с путями во временном каталоге и заглушками systemctl, curl, runuser.
# Главное: сообщение уходит при закрытой базе (канал из файла, без базы и ключа), упавшая служба видна сразу, повторы редки,
# токен не попадает в аргументы curl и в вывод, файл канала не исполняется.
# shellcheck disable=SC2034,SC2016  # переменные используются в eval проверок chk
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/stubs" "$T/state" "$T/down" "$T/sent" "$T/certs"
TOKEN='1234567890:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'

sed -e "s#^export LC_ALL=C.UTF-8 PATH=.*#export LC_ALL=C.UTF-8 PATH=$T/stubs:/usr/bin:/bin#" \
    -e "s#^CHANNEL=.*#CHANNEL=$T/channel.env#" -e "s#^STATE=.*#STATE=$T/state#" -e "s#^RUN_STATE=.*#RUN_STATE=$T/mem#" -e "s#^MEMINFO=.*#MEMINFO=$T/meminfo#" -e "s#^API_FLAG=.*#API_FLAG=$T/api-enabled#" \
    -e "s#^API_TRY_DELAY=.*#API_TRY_DELAY=0#" -e "s#^HEAL_WAIT=.*#HEAL_WAIT=1#" -e "s#^SWITCH_LOCK=.*#SWITCH_LOCK=$T/switch.lock#" -e "s#^SYSUPDATE_LOCK=.*#SYSUPDATE_LOCK=$T/sysupdate.lock#" \
    -e "s#^TOKEN_ENV=.*#TOKEN_ENV=$T/token.env#" -e "s#^BACKUP_CONF=.*#BACKUP_CONF=$T/backup.env#" -e "s#^BACKUP_OK=.*#BACKUP_OK=$T/last-ok#" \
    -e "s#^UPKEEP_OK=.*#UPKEEP_OK=$T/upkeep-ok#" -e "s#^UPKEEP_LOCK=.*#UPKEEP_LOCK=$T/upkeep.lock#" -e "s#^UPKEEP_TIMER=.*#UPKEEP_TIMER=$T/upkeep.timer#" -e "s#^UPKEEP_OFF=.*#UPKEEP_OFF=$T/upkeep.off#" \
    "$here/echo-watch" > "$T/echo-watch"
grep -q "^CHANNEL=$T/channel.env" "$T/echo-watch" && grep -q "PATH=$T/stubs" "$T/echo-watch" || { echo "подстановка путей не прошла"; exit 1; }

# $T/down/ИМЯ: что сломано в этом проходе
cat > "$T/stubs/runuser" <<EOF
#!/bin/bash
[[ -e $T/down/db ]] && { echo "could not connect" >&2; exit 2; }
# psql-*: событие, пока сторож ждал ответа API. Первый вопрос к базе в проходе это ее проверка, второй уже перед перезапуском
echo x >> $T/psqln; (( \$(wc -l < $T/psqln) >= 2 )) || { echo 1; exit; }
[[ -e $T/down/psql-revives-api ]] && rm -f $T/down/api
for f in sysupdate upkeep; do [[ ! -e $T/down/psql-locks-\$f ]] || { rm $T/down/psql-locks-\$f; setsid flock $T/\$f.lock sleep 2 > /dev/null 2>&1 9<&- & sleep 0.3; }; done
[[ -e $T/down/psql-stops-api ]] && rm -f $T/api-enabled
echo 1
EOF
cat > "$T/stubs/systemctl" <<EOF
#!/bin/bash
args=(); for a in "\$@"; do [[ \$a == --quiet ]] || args+=("\$a"); done
verb=\${args[0]}; unit=\${args[1]}
case "\$verb" in
  show) [[ " \$* " != *" NRestarts "* ]] || { cat $T/nrestarts; exit; }
        u=\${args[\$((\${#args[@]} - 1))]}
        if [[ -e $T/down/failed-\$u ]]; then echo failed; elif [[ \$u == echo-api.service && ! -e $T/down/stopped-\$u ]]; then echo active; elif [[ -e $T/down/running-\$u ]]; then echo activating; else echo inactive; fi ;;
  is-enabled) [[ ! -e $T/down/timer-off ]] || { echo disabled; exit 1; }
              [[ " \$* " == *" --quiet "* ]] || echo enabled; [[ \$unit == *.timer ]] ;;
  is-active) [[ ! -e $T/down/stopped-\$unit ]] ;;
  reset-failed) echo "reset-failed \$unit" >> $T/heals ;;
  restart) echo "restart \$unit" >> $T/heals
           flock -n $T/switch.lock true && echo "блокировка выката не взята" >> $T/heals
           if [[ -e $T/down/switch-after ]]; then setsid flock $T/switch.lock sleep 4 > /dev/null 2>&1 8<&- 9<&- & sleep 0.3; fi
           if [[ -e $T/down/healable ]]; then rm -f $T/down/api $T/down/failed-echo-api.service; fi ;;
  *) echo "неожиданно: \$*" >> $T/unexpected ;;
esac
EOF
cat > "$T/stubs/curl" <<EOF
#!/bin/bash
if [[ " \$* " == *" -K - "* ]]; then
  echo "\$*" >> $T/curl.args
  cfg=\$(cat)
  [[ -e $T/down/telegram ]] && exit 7
  [[ -e $T/down/reject ]] && { echo '{"ok":false,"error_code":401}'; exit 0; }
  [[ \$cfg == */getChat* ]] && { echo "\$cfg" >> $T/getchat; [[ -e $T/down/nochat ]] && echo '{"ok":false}' || echo '{"ok":true}'; exit 0; }
  n=\$(ls $T/sent | wc -l); printf '%s\n' "\$cfg" > $T/sent/\$(printf '%03d' \$n)
  echo '{"ok":true}'
else
  echo x >> $T/asked
  [[ -e $T/down/api-until ]] && (( \$(wc -l < $T/asked) >= \$(cat $T/down/api-until) )) && rm -f $T/down/api $T/down/api-until
  [[ -e $T/down/api ]] && { [[ " \$* " != *" -w "* ]] || printf 000; exit 7; }
  if [[ " \$* " == *" -w "* ]]; then printf 200
  elif [[ -e $T/down/api-old ]]; then echo '{"status":"ok","version":"x"}'
  elif [[ -e $T/down/api-db ]]; then echo '{"status":"ok","version":"x","db":"down"}'; else echo '{"status":"ok","version":"x","db":"ok"}'; fi
fi
EOF
printf '#!/bin/bash\n[[ ! -e %s/down/hold ]] || echo caddy; echo cloud-init\n' "$T" > "$T/stubs/apt-mark"
cat > "$T/stubs/df" <<EOF
#!/bin/bash
[[ ! -e $T/down/df ]] || exit 1
[[ ! -e $T/down/df-place || \$1 == -Pi ]] || exit 1
if [[ \$1 == -Pi ]]; then echo "Filesystem Inodes IUsed IFree IUse% Mounted on"; v=\$(cat $T/inodes)
else echo "Filesystem 1024-blocks Used Available Capacity Mounted on"; v=\$(cat $T/disk); fi
echo "/dev/vda1 100 1 1 \$v /"
EOF
cat > "$T/stubs/openssl" <<EOF
#!/bin/bash
[[ \$1 == s_client ]] || exec /usr/bin/openssl "\$@"
[[ "\$*" == *"-connect 127.0.0.1:443 -servername "* ]] || echo "неожиданно: openssl \$*" >> $T/unexpected
cat "$T/certs/\${@: -1}" 2>/dev/null
EOF
chmod +x "$T/stubs"/*

fails=0
chk() { if eval "$1"; then echo "  ok: $2"; else echo "  ПРОВАЛ: $2"; fails=$((fails+1)); echo "--- вывод:"; cat "$T/out"; fi; }
run() { : > "$T/psqln"; bash "$T/echo-watch" run > "$T/out" 2>&1; }
count() { ls "$T/sent" | wc -l; }
last() { cat "$T/sent/$(ls "$T/sent" | tail -n 1)"; }
channel() { printf 'TOKEN=%s\nCHAT=-1001234567890\n' "$TOKEN" > "$T/channel.env"; }
cert() { /usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days "$2" -subj "/CN=$1" -keyout /dev/null -out "$T/certs/$1" 2>/dev/null; }  # cert ИМЯ ДНЕЙ
mem() { printf 'MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: %s kB\n' "$1" > "$T/meminfo"; }
reset() { echo 0 > "$T/nrestarts"; echo 25% > "$T/disk"; echo 3% > "$T/inodes"; mem 800; rm -rf "$T/state" "$T/mem" "$T/down" "$T/sent"; mkdir -p "$T/state" "$T/down" "$T/sent"; : > "$T/curl.args"; : > "$T/heals"; : > "$T/asked"; : > "$T/switch.lock"; : > "$T/getchat"; channel; }
age() {  # age КЛЮЧ СЕКУНДЫ: будто все, что записано о беде, случилось раньше
  local f=$T/mem/$1 a b c d; read -r a b c d < "$f"
  (( a == 0 )) || a=$((a - $2)); (( b == 0 )) || b=$((b - $2)); (( d == 0 )) || d=$((d - $2)); echo "$a $b $c $d" > "$f"
  [[ -d $T/state/$1.tmp ]] || cp "$f" "$T/state/$1"
}
for d in echo-ai.tech www.echo-ai.tech app.echo-ai.tech api.echo-ai.tech; do cert "$d" 60; done
echo 'TOKEN_ENC_KEY=x' > "$T/token.env"; : > "$T/api-enabled"; : > "$T/backup.env"
echo "$(date +%s) db=x" > "$T/last-ok"

echo "== все в порядке: тишина"
reset; run; run
chk '[[ $(count) == 0 ]]' "сообщений нет"

echo "== база закрыта: сообщение уходит без базы, когда беда держится"
reset; : > "$T/down/db"; run; run; run
chk '[[ $(count) == 0 ]]' "частые проходы за секунды не подтверждают беду"
age db 600; run
chk '[[ $(count) == 1 ]] && last | grep -q "база PostgreSQL не отвечает" && last | grep -q "chat_id=-1001234567890"' "держится 10 минут: сообщение в чат команды"
chk 'last | grep -q "bot$TOKEN/sendMessage" && ! grep -q "$TOKEN" "$T/curl.args" && ! grep -q "$TOKEN" "$T/out"' "токен только в stdin curl"
run; run
chk '[[ $(count) == 1 ]]' "пока беда держится, повтора нет"
age db 90000; run
chk '[[ $(count) == 2 ]]' "через сутки напоминание"
rm "$T/down/db"; run; run
chk '[[ $(count) == 2 ]]' "короткий порядок еще не «прошло»"
age db 2000; run
chk '[[ $(count) == 3 ]] && last | grep -q "прошло: база"' "полчаса порядка: прошло"
: > "$T/down/db"; run; age db 600; run
chk '[[ $(count) == 4 ]] && last | grep -q "база PostgreSQL не отвечает"' "после «прошло» новый сбой сообщается, без тихих часов"

echo "== упавшие суточные службы: сразу, одним проходом"
reset; : > "$T/down/failed-echo-token-health.service"; run
chk '[[ $(count) == 1 ]] && last | grep -q "служба echo-token-health завершилась со сбоем"' "echo-token-health"
: > "$T/down/failed-echo-notify.service"; run
chk '[[ $(count) == 2 ]] && last | grep -q "служба echo-notify завершилась со сбоем"' "echo-notify"
run
chk '[[ $(count) == 2 ]]' "без повторов"
rm "$T/down/failed-echo-token-health.service"; : > "$T/down/running-echo-token-health.service"; run; age unit_echo-token-health 4000; run
chk '[[ $(count) == 2 ]]' "пока упавшая служба снова выполняется, «прошло» не пишется"
rm "$T/down/running-echo-token-health.service"; run; age unit_echo-token-health 4000; run
chk '[[ $(count) == 3 ]] && last | grep -q "прошло: служба echo-token-health"' "успешный запуск и полчаса порядка: прошло"

echo "== API, остановленный таймер, ключ, копия"
reset; : > "$T/down/api"; : > "$T/down/stopped-echo-notify.timer"; run; age api 600; age timer_echo-notify 600; run
chk '[[ $(count) == 2 ]] && grep -rq "API кабинета не отвечает" "$T/sent" && grep -rq "таймер echo-notify включен, но остановлен" "$T/sent"' "API и таймер"
reset; rm "$T/api-enabled"; : > "$T/down/api"; run
chk '[[ $(count) == 0 && ! -e $T/mem/api ]]' "API выключен намеренно (нет api-enabled): не проверяется"
: > "$T/api-enabled"

echo "== API молчит: сторож перезапускает его сам, не чаще раза в час"
healed() { grep -cx "restart echo-api.service" "$T/heals" || true; }
reset; : > "$T/down/api"; : > "$T/down/healable"; run
chk '[[ "$(cat "$T/heals")" == "reset-failed echo-api.service"$'"'\n'"'"restart echo-api.service" ]]' "зависший: снят предел запусков и перезапущен под блокировкой выката"
chk '[[ $(count) == 1 && ! -e $T/mem/api ]] && last | grep -q "сторож перезапустил его, снова работает"' "одно сообщение, что поднялся"
chk '[[ $(wc -l < "$T/asked") -ge 5 ]]' "до перезапуска четыре ответа подряд не получено"
: > "$T/down/api"; run; chk '[[ $(healed) == 1 && $(count) == 1 ]]' "снова замолчал в тот же час: второго перезапуска нет"
rm -r "$T/mem"; run; chk '[[ $(healed) == 2 ]]' "после перезагрузки (память пуста) перезапуск снова возможен"
echo $(( $(date +%s) - 3500 )) > "$T/mem/api-heal"; : > "$T/down/api"; run; chk '[[ $(healed) == 2 ]]' "58 минут: еще рано"
echo $(( $(date +%s) - 3700 )) > "$T/mem/api-heal"; run; chk '[[ $(healed) == 3 ]]' "больше часа: перезапуск"
reset; : > "$T/down/failed-echo-api.service"; : > "$T/down/api"; : > "$T/down/healable"; run
chk '[[ $(healed) == 1 ]] && grep -rq "снова работает" "$T/sent"' "упавший до предела тоже поднимается"
reset; : > "$T/down/api"; run
chk '[[ $(healed) == 1 && $(count) == 1 ]] && last | grep -q "API кабинета не отвечает"' "перезапуск не помог: команда узнает сразу, без девяти минут ожидания"
run; chk '[[ $(healed) == 1 && $(count) == 1 ]]' "и без повторов"
reset; : > "$T/down/api"; echo 3 > "$T/down/api-until"; run
chk '[[ $(healed) == 0 && $(count) == 0 ]]' "ответил с третьего раза: занят, а не завис"
reset; : > "$T/down/api"; : > "$T/down/stopped-echo-api.service"; run
chk '[[ $(healed) == 0 && ! -e $T/mem/api-heal ]]' "остановлен человеком: не запускаем"
reset; : > "$T/down/api"; : > "$T/down/db"; run
chk '[[ $(healed) == 0 ]]' "лежит база: перезапуск не поможет"
reset; : > "$T/down/api"; exec 5> "$T/switch.lock"; flock 5; run; exec 5>&-
chk '[[ $(healed) == 0 && ! -e $T/mem/api-heal ]] && grep -q "идет выкат" "$T/out"' "идет выкат: не вмешиваемся"
for f in sysupdate upkeep; do
  reset; : > "$T/down/api"; : > "$T/$f.lock"; : > "$T/down/psql-locks-$f"; run; rm "$T/$f.lock"
  chk '[[ $(healed) == 0 ]] && grep -q "идет обновление: не перезапускаю" "$T/out"' "обновление ($f) началось, пока сторож ждал ответа: не вмешиваемся"
done
reset; : > "$T/down/api"; : > "$T/down/psql-revives-api"; run
chk '[[ $(healed) == 0 && $(count) == 0 ]]' "ожил перед самым перезапуском (выкат закончился): здоровый не перезапускаем"
reset; : > "$T/down/api"; : > "$T/down/psql-stops-api"; run; : > "$T/api-enabled"
chk '[[ $(healed) == 0 && $(count) == 0 ]]' "остановлен командой api-stop, пока сторож ждал: не запускаем и не тревожим"
reset; : > "$T/down/api"; : > "$T/down/switch-after"; run
chk '[[ $(healed) == 1 && $(count) == 0 ]]' "сразу после перезапуска начался выкат: ответа ждет он, тревоги нет"
sleep 3; reset; : > "$T/down/api"
rm "$T/switch.lock"; run; chk '[[ $(healed) == 1 ]]' "файла блокировки нет (после перезагрузки не выкатывали): перезапуск"
reset; mkdir -p "$T/mem/api-heal" "$T/state/api-heal"; : > "$T/down/api"; run
chk '[[ $(healed) == 0 ]] && grep -q "отметку не записать" "$T/out"' "отметку не записать: иначе перезапуск был бы каждый проход"
reset; rm "$T/api-enabled"; : > "$T/down/api"; run; : > "$T/api-enabled"
chk '[[ $(healed) == 0 ]]' "API выключен намеренно: не трогаем"

echo "== Caddy падает и поднимается сам: команда об этом знает"
reset; run; echo 2 > "$T/nrestarts"; run
chk '[[ $(count) == 1 ]] && last | grep -q "Caddy (сайты и HTTPS) падал и поднялся сам"' "счетчик подъемов вырос: сообщено сразу"
run; chk '[[ $(count) == 1 && $(cut -d" " -f2 "$T/state/last-pass") == 0 ]]' "больше не падал: повтора нет, беда закрыта"
echo 0 > "$T/nrestarts"; run; echo 1 > "$T/nrestarts"; age caddy_falls 90000; run
chk '[[ $(count) == 2 ]]' "ручной запуск обнулил счетчик: порядок, новое падение видно"
reset; echo 5 > "$T/nrestarts"; run; age caddy_falls 90000; echo 1 > "$T/nrestarts"; run
chk '[[ $(count) == 2 ]]' "ручной запуск, и до прохода снова упал: счетчик меньше прежнего, но падение видно"
reset; run; : > "$T/down/stopped-caddy.service"; echo 90 > "$T/nrestarts"; run
chk '[[ $(count) == 0 ]]' "падает по кругу и сейчас лежит: «поднялся сам» не пишем, о простое скажет своя проверка"
rm "$T/down/stopped-caddy.service"; run; chk '[[ $(cat "$T/sent"/* | grep -c "падал и поднялся сам") == 1 ]]' "поднялся: теперь сообщено о падениях"
reset; : > "$T/nrestarts"; run; chk '[[ $(count) == 0 && ! -e $T/mem/caddy_falls ]]' "счетчик не прочитан: молчим"

echo "== кабинет не видит базу, хотя база отвечает"
reset; : > "$T/down/api-db"; run; chk '[[ $(count) == 0 ]]' "одним проходом: еще не сообщаем"
age api_db 600; run; chk '[[ $(count) == 1 && $(healed) == 0 ]] && last | grep -q "не видит базу, хотя база отвечает"' "держится: сообщено, без перезапуска"
: > "$T/down/db"; : > "$T/down/api-db"; reset; : > "$T/down/api-db"; : > "$T/down/db"; run; age db 600; run
chk '[[ $(count) == 1 && ! -e $T/mem/api_db ]] && last | grep -q "база PostgreSQL не отвечает"' "лежит сама база: одно сообщение, не два"
reset; : > "$T/down/api-old"; run; chk '[[ ! -e $T/mem/api_db ]]' "ответ прежнего релиза без поля db: порядок"

echo "== итог прохода для внешней проверки"
pass() { cat "$T/state/last-pass"; }
reset; run; now=$(date +%s)
chk '[[ "$(pass)" =~ ^([0-9]+)\ 0\ 0\ ([0-9]+)$ ]] && (( now - BASH_REMATCH[1] < 5 && now - BASH_REMATCH[2] < 5 ))' "порядок: бед нет, все ушло, Telegram подтвердил чат"
chk 'grep -q "bot$TOKEN/getChat" "$T/getchat" && grep -q "chat_id=-1001234567890" "$T/getchat" && [[ $(count) == 0 ]] && ! grep -q "$TOKEN" "$T/curl.args"' "чат проверен без сообщения, токен не в аргументах"
sure=$(pass | cut -d" " -f4); sleep 1; : > "$T/down/nochat"; : > "$T/down/failed-echo-notify.service"; run
chk '[[ "$(pass)" == *" 1 0 $sure" ]] && grep -q "не подтвердил" "$T/out"' "чат пропал: время прежнего подтверждения не двигается, беда посчитана"
reset; : > "$T/down/telegram"; : > "$T/down/failed-echo-notify.service"; run
chk '[[ "$(pass)" == *" 1 1 0" ]]' "Telegram недоступен: сообщение не ушло, подтверждения не было"
rm "$T/down/telegram"; run; chk '[[ "$(pass)" == *" 1 0 "[1-9]* ]]' "Telegram вернулся: все ушло"
# тот же путь, что у внешней проверки: echo-ctl status -> redact-status.sh -> check_backup_status.py
ctl=$(sed -n '/^    echo "== сторож"$/,/^    echo "timer: /p' "$here/echo-ctl")
outside() { ( PATH=$T/stubs:$PATH; WATCH_LAST=$T/state/last-pass; eval "$ctl" ) | bash "$here/redact-status.sh" | python3 -I -c '
import sys, time; sys.path.insert(0, sys.argv[1]); import check_backup_status as c
print("\n".join(c.watch(c.parse(sys.stdin.read(), "сторож"), int(time.time()))))' "$here/../scripts"; }
chk '[[ "$(outside)" == "ok: сторож сервера: проход 0 мин назад"$'"'\n'"'"заметка: сторож сервера: сейчас держится бед: 1"* ]]' "снаружи: сторож ходит, беда одна, о ней сообщено"
: > "$T/down/telegram"; rm -r "$T/mem" "$T/state"/unit_*; run; chk '[[ "$(outside)" == *"СБОЙ: сторож сервера: не ушло сообщений в Telegram: 1"* ]]' "снаружи: сообщение не ушло"
echo "$(( $(date +%s) - 7200 )) 0 0 0" > "$T/state/last-pass"; chk '[[ "$(outside)" == "СБОЙ: сторож сервера молчит: последний проход 120 мин назад" ]]' "снаружи: сторож остановился"
echo 'мусор $(id)' > "$T/state/last-pass"; chk '[[ "$(outside)" == "СБОЙ: сторож сервера: записи о проходе нет" ]]' "снаружи: испорченная запись не печатается"
: > "$T/down/timer-off"; chk '[[ "$(outside)" == "заметка: сторож сервера выключен намеренно"* ]]' "снаружи: выключен намеренно, это не сбой"
reset; : > "$T/down/db"; run; chk '[[ "$(pass)" == *" 0 0 "* ]]' "беда еще не подтверждена временем: не считается"
reset; : > "$T/upkeep.lock"; exec 5> "$T/upkeep.lock"; flock 5; run; exec 5>&-; rm "$T/upkeep.lock"
chk '[[ ! -e $T/state/last-pass ]]' "проход пропущен из-за обновления: отметки нет, зависшее обновление будет видно"
reset; mkdir "$T/state/last-pass.tmp"; run; chk '[[ ! -e $T/state/last-pass ]] && grep -q "итог прохода не записан" "$T/out"' "диск полон: запись останется старой"

echo "== ключ и копия"
reset; : > "$T/token.env"; run
chk '[[ $(count) == 1 ]] && last | grep -q "token.env"' "пустой файл ключа"
echo 'TOKEN_ENC_KEY=x' > "$T/token.env"
reset; echo "$(( $(date +%s) - 9 * 3600 )) db=x" > "$T/last-ok"; run
chk '[[ $(count) == 1 ]] && last | grep -q "резервной копии за последние 8 часов"' "старая копия"
reset; rm "$T/last-ok"; run
chk '[[ $(count) == 1 ]]' "нет отметки копии"
reset; rm "$T/backup.env"; run; chk '[[ $(count) == 0 ]]' "копии не настроены: тишина"
: > "$T/backup.env"; echo "$(date +%s) db=x" > "$T/last-ok"

echo "== еженедельное обновление системы"
reset; : > "$T/upkeep.timer"; run; chk '[[ $(count) == 0 ]]' "только что установлено: тишина"
touch -d '10 days ago' "$T/upkeep.timer"; run
chk '[[ $(count) == 1 ]] && last | grep -q "не обновлялась больше 9 дней"' "ни разу не запускалось за 10 дней"
echo "$(date +%s) x" > "$T/upkeep-ok"; reset; run; chk '[[ $(count) == 0 ]]' "свежее обновление"
echo "$(( $(date +%s) - 864000 )) x" > "$T/upkeep-ok"; : > "$T/upkeep.off"; run; chk '[[ $(count) == 0 ]]' "выключено намеренно: тишина"
rm "$T/upkeep.off"; reset; : > "$T/down/hold"; run; chk '[[ $(count) == 2 ]] && grep -rq "замороженные пакеты" "$T/sent"' "замороженный пакет: сообщено"
reset; : > "$T/down/failed-echo-upkeep.service"; exec 5> "$T/upkeep.lock"; flock 5; run
chk '[[ $(count) == 0 ]] && grep -q "проход пропущен" "$T/out"' "идет обновление: проход пропущен"
exec 5>&-; run; chk '[[ $(count) == 2 ]]' "обновление кончилось сбоем: сообщено о сбое и о сроке"
rm "$T/upkeep.lock"; mkdir "$T/upkeep.lock"; reset; : > "$T/down/failed-echo-upkeep.service"; run; chk '[[ $(count) == 2 ]]' "файл блокировки не читается: сторож не молчит"
rm -r "$T/upkeep.lock" "$T/upkeep.timer" "$T/upkeep-ok"

echo "== место на диске: 80% заранее, 95% сразу"
reset; echo 79% > "$T/disk"; echo 79% > "$T/inodes"; run
chk '[[ $(count) == 0 && ! -e $T/mem/disk_low ]]' "79%: тишина"
echo 80% > "$T/disk"; run
chk '[[ $(count) == 0 ]]' "80% одним проходом: всплеск, еще не сообщаем"
age disk_low 600; run
chk '[[ $(count) == 1 ]] && last | grep -q "место на диске кончается: занято 80%"' "80% держится: сообщено"
echo 94% > "$T/disk"; run; chk '[[ $(count) == 1 ]]' "94%: второго сообщения нет"
echo 95% > "$T/disk"; run
chk '[[ $(count) == 2 ]] && last | grep -q "диск почти полон: занято 95%"' "95%: сразу, хотя о 80% уже сказано"
echo 25% > "$T/disk"; run; age disk_low 2000; age disk_full 2000; run
chk '[[ $(count) == 4 ]] && grep -rq "прошло: место на диске" "$T/sent" && grep -rq "прошло: диск почти полон" "$T/sent"' "место освободили: прошло"
reset; echo 80% > "$T/inodes"; run; age disk_low 600; run
chk '[[ $(count) == 1 ]] && last | grep -q "место на диске кончается"' "кончаются inode при свободном месте: сообщено"
reset; echo 100% > "$T/disk"; : > "$T/down/df"; run
chk '[[ $(count) == 0 && ! -e $T/mem/disk_low && ! -e $T/mem/disk_full ]] && grep -q "место на диске не прочитано" "$T/out"' "df не ответил: пишем в журнал, не выдумываем"

reset; echo 96% > "$T/disk"; run; run
chk '[[ $(count) == 1 && ! -e $T/mem/disk_low ]]' "сразу 96%: одно письмо, без второго о 80%"
: > "$T/down/df-place"; run; age disk_full 2000; run
chk '[[ $(count) == 1 ]] && grep -q "место на диске не прочитано" "$T/out"' "место не прочитано, inode прочитаны: ложного «прошло» нет"
rm "$T/down/df-place"; echo 85% > "$T/disk"; run; age disk_low 600; run
chk '[[ $(count) == 2 ]] && last | grep -q "место на диске кончается"' "с 96% до 85%: дальше напоминает о 80%"

echo "== диск полон: отметки в памяти, без сообщения каждый проход"
reset; mkdir -p "$T/state/disk_full.tmp"; echo 100% > "$T/disk"; run; run; run
chk '[[ $(count) == 1 && ! -e $T/state/disk_full ]] && grep -q "отметка disk_full не записана на диск" "$T/out"' "на диск не записать: сообщение одно"
echo 25% > "$T/disk"; run; age disk_full 2000; run
chk '[[ $(count) == 2 ]] && last | grep -q "прошло: диск почти полон"' "отметка только в памяти: «прошло» тоже приходит"
reset; echo 100% > "$T/disk"; run; rm -r "$T/mem"; run
chk '[[ $(count) == 1 ]]' "после перезагрузки (память пуста) отметка берется с диска"
mkdir "$T/mem/disk_full.tmp"; run
chk '[[ $(count) == 1 && ! -e $T/mem/disk_full && -e $T/state/disk_full ]]' "в память не записать: старая отметка не остается"
reset; echo 95% > "$T/disk"; run; rm -r "$T/mem"; : > "$T/mem"; run
chk '[[ $(count) == 1 ]] && grep -q "отметки только на диске" "$T/out"' "нет каталога в памяти: работаем по диску"
rm "$T/mem"

echo "== память: доступно меньше 10%"
reset; mem 100; run; chk '[[ $(count) == 0 && ! -e $T/mem/memory ]]' "10%: тишина"
mem 99; run; chk '[[ $(count) == 0 ]]' "9% одним проходом: еще не сообщаем"
age memory 600; run
chk '[[ $(count) == 1 ]] && last | grep -q "мало свободной памяти: доступно меньше 10%"' "9% держится: сообщено"
reset; echo мусор > "$T/meminfo"; run
chk '[[ $(count) == 0 && ! -e $T/mem/memory ]] && grep -q "память не прочитана" "$T/out"' "не прочитано: только журнал"

echo "== сертификаты: меньше 14 дней"
reset; cert app.echo-ai.tech 15; run; chk '[[ $(count) == 0 && ! -e $T/mem/cert ]]' "15 дней: тишина"
cert app.echo-ai.tech 13; run; chk '[[ $(count) == 0 ]]' "13 дней одним проходом: еще не сообщаем"
rm "$T/certs/api.echo-ai.tech"; age cert 600; run
chk '[[ $(count) == 1 ]] && last | grep -q "сертификат HTTPS не продлен.*(app.echo-ai.tech, api.echo-ai.tech)"' "13 дней и сертификата нет: одно сообщение с обоими адресами"
cert app.echo-ai.tech 60; cert api.echo-ai.tech 60; run; age cert 2000; run
chk '[[ $(count) == 2 ]] && last | grep -q "прошло: сертификат HTTPS не продлен\""' "продлены: прошло"
reset; mv "$T/certs/app.echo-ai.tech" "$T/app.cert"; : > "$T/down/stopped-caddy.service"; run
chk '[[ ! -e $T/mem/cert ]]' "Caddy стоит: о сертификатах не гадаем"
mv "$T/app.cert" "$T/certs/app.echo-ai.tech"
cert app.echo-ai.tech 60; cert api.echo-ai.tech 60
chk 'diff <(sed -nE "s/^([a-z.-]*echo-ai\.tech) \{\$/\1/p" "$here/Caddyfile" | sort) <(sed -n "s/^CERT_DOMAINS=\"\(.*\)\"\$/\1/p" "$here/echo-watch" | tr " " "\n" | sort)' "проверяются все наши адреса из Caddyfile"

echo "== настоящие df и /proc/meminfo читаются"
reset; mv "$T/stubs/df" "$T/df.stub"; cp /proc/meminfo "$T/meminfo"; run
chk '! grep -q "не прочитан" "$T/out"' "формат вывода разобран"
mv "$T/df.stub" "$T/stubs/df"

echo "== не доставлено: повтор следующим проходом"
for how in telegram reject; do
  reset; : > "$T/down/failed-echo-backup.service"; : > "$T/down/$how"; run
  chk '[[ $(count) == 0 ]] && grep -q "не отправлено" "$T/out"' "$how: в журнале «не отправлено»"
  rm "$T/down/$how"; run
  chk '[[ $(count) == 1 ]]' "$how: следующий проход доставил"
done
reset; rm "$T/channel.env"; : > "$T/down/failed-echo-backup.service"; run
chk '[[ $(count) == 0 ]] && grep -q "запасного канала нет" "$T/out" && [[ ! -s $T/curl.args ]]' "нет канала: не шлем и пишем почему"
channel; run
chk '[[ $(count) == 1 ]]' "канал появился: доставлено"

echo "== файл канала только данные"
reset; : > "$T/down/failed-echo-backup.service"
printf 'TOKEN=$(touch %s/pwned)\nCHAT=`touch %s/pwned`\ntouch %s/pwned\n' "$T" "$T" "$T" > "$T/channel.env"; run
chk '[[ $(count) == 0 && ! -e $T/pwned ]]' "команды из файла не выполнены и не использованы"
reset; : > "$T/down/failed-echo-backup.service"; printf 'TOKEN=%s\nCHAT=-100\nurl = "https://evil.example"\n' "$TOKEN" > "$T/channel.env"
printf 'CHAT=1" \nurl = "x\n' >> "$T/channel.env"; run
chk '[[ $(count) == 1 ]] && ! last | grep -q evil && [[ $(last | grep -c "^url = ") == 1 ]]' "лишние строки не попадают в настройки curl"
reset; : > "$T/down/failed-echo-backup.service"; mv "$T/channel.env" "$T/real.env"; ln -s "$T/real.env" "$T/channel.env"; run
chk '[[ $(count) == 0 ]]' "симлинк вместо файла канала не читается"
rm "$T/channel.env"

echo "== живые проверки после выката (Issue 2048): итог пишет echo-ctl live-checks"
put=$(sed -n '/^  live-checks)$/,/exit 0 ;;$/p' "$here/echo-ctl" | sed -e 1d -e 's/exit 0 ;;$//' -e 's/-o root -g root//')
eval "$(sed -n '/^current_release() {/,/^}/p' "$here/echo-ctl")"
live() { ( LIVE_CHECKS=$T/state/live-checks; ROOT=$T/opt; log() { :; }; die() { exit 1; }; set -- live-checks "$@"; eval "$put" ); }
reset; run; chk '[[ $(count) == 0 ]]' "выкатов не было: молчит"
live red 777; run; chk '[[ $(count) == 1 ]] && last | grep -q "проверки после выката не прошли: https://github.com/bogdan0dzuba/ech/actions/runs/777"' "красные проверки: сообщение сразу и со ссылкой"
run; chk '[[ $(count) == 1 ]]' "повтор не раньше чем через сутки"
live ok 778; run; age live 2000; run; chk '[[ $(count) == 2 ]] && last | grep -q "прошло: проверки после выката"' "следующий выкат зеленый: одно «прошло»"
live red 779; run; chk '[[ $(count) == 3 ]] && last | grep -q "runs/779"' "новый красный после зеленого: сообщение"
live ok 780; run; live red 781; run; chk '[[ $(count) == 4 ]] && last | grep -q "runs/781"' "красный через один выкат, «прошло» еще не сказано: новая беда"
live red 782; run; chk '[[ $(count) == 4 ]]' "красный подряд: та же беда, без повтора"
N1=$(printf '1%.0s' {1..40}); N2=$(printf '2%.0s' {1..40})
mkdir -p "$T/opt"; ln -sfn "$T/opt/releases/$N2" "$T/opt/current"
live ok 783 "$N1"; chk '[[ $(cat "$T/state/live-checks") == "red 782" ]]' "поздний итог прежнего релиза не записан, хотя номер запуска больше"
live ok 700 "$N2"; chk '[[ $(cat "$T/state/live-checks") == "ok 700" ]]' "итог текущего релиза записан, хотя номер запуска меньше"
live red 700 "$N2"; chk '[[ $(cat "$T/state/live-checks") == "red 700" ]]' "перезапуск того же задания итог меняет"
for a in "red 1 ${N2:0:12}" "red 1 $N2 x"; do chk '! live $a' "итог «$a» не принят"; done
live ok 783; run; age live 2000; run; chk '[[ $(count) == 5 ]]' "и одно «прошло»"
for a in "red 1;id" "maybe 1" "red" "red 1 2"; do chk '! live $a' "итог «$a» не принят"; done
echo 'red $(id)' > "$T/state/live-checks"; run; chk '[[ $(count) == 5 ]]' "испорченная запись не уходит в чат"
rm -f "$T/channel.env" "$T/state/live-checks"

echo "== только известная команда"
rc=0; bash "$T/echo-watch" nonsense > "$T/out" 2>&1 || rc=$?
chk '[[ $rc == 2 ]]' "неизвестная команда отвергнута"
chk '[[ ! -e $T/unexpected ]]' "кроме перезапуска echo-api сторож только читает состояние служб"

(( fails == 0 )) || { echo "test-echo-watch: провалов $fails"; exit 1; }
echo "test-echo-watch: все проверки прошли"
