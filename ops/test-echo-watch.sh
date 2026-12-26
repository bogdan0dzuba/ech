#!/usr/bin/env bash
# Сторож служб echo-watch (Issue #628): копия скрипта с путями во временном каталоге и заглушками systemctl, curl, runuser.
# Главное: сообщение уходит при закрытой базе (канал из файла, без базы и ключа), упавшая служба видна сразу, повторы редки,
# токен не попадает в аргументы curl и в вывод, файл канала не исполняется.
# shellcheck disable=SC2034,SC2016  # переменные используются в eval проверок chk
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/stubs" "$T/state" "$T/down" "$T/sent"
TOKEN='1234567890:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'

sed -e "s#^export LC_ALL=C.UTF-8 PATH=.*#export LC_ALL=C.UTF-8 PATH=$T/stubs:/usr/bin:/bin#" \
    -e "s#^CHANNEL=.*#CHANNEL=$T/channel.env#" -e "s#^STATE=.*#STATE=$T/state#" -e "s#^API_FLAG=.*#API_FLAG=$T/api-enabled#" \
    -e "s#^TOKEN_ENV=.*#TOKEN_ENV=$T/token.env#" -e "s#^BACKUP_CONF=.*#BACKUP_CONF=$T/backup.env#" -e "s#^BACKUP_OK=.*#BACKUP_OK=$T/last-ok#" \
    -e "s#^UPKEEP_OK=.*#UPKEEP_OK=$T/upkeep-ok#" -e "s#^UPKEEP_LOCK=.*#UPKEEP_LOCK=$T/upkeep.lock#" -e "s#^UPKEEP_TIMER=.*#UPKEEP_TIMER=$T/upkeep.timer#" -e "s#^UPKEEP_OFF=.*#UPKEEP_OFF=$T/upkeep.off#" \
    "$here/echo-watch" > "$T/echo-watch"
grep -q "^CHANNEL=$T/channel.env" "$T/echo-watch" && grep -q "PATH=$T/stubs" "$T/echo-watch" || { echo "подстановка путей не прошла"; exit 1; }

# $T/down/ИМЯ: что сломано в этом проходе
cat > "$T/stubs/runuser" <<EOF
#!/bin/bash
[[ -e $T/down/db ]] && { echo "could not connect" >&2; exit 2; }
echo 1
EOF
cat > "$T/stubs/systemctl" <<EOF
#!/bin/bash
args=(); for a in "\$@"; do [[ \$a == --quiet ]] || args+=("\$a"); done
verb=\${args[0]}; unit=\${args[1]}
case "\$verb" in
  show) u=\${args[\$((\${#args[@]} - 1))]}
        if [[ -e $T/down/failed-\$u ]]; then echo failed; elif [[ -e $T/down/running-\$u ]]; then echo activating; else echo inactive; fi ;;
  is-enabled) [[ \$unit == *.timer ]] ;;
  is-active) [[ ! -e $T/down/stopped-\$unit ]] ;;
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
  n=\$(ls $T/sent | wc -l); printf '%s\n' "\$cfg" > $T/sent/\$(printf '%03d' \$n)
  echo '{"ok":true}'
else
  [[ -e $T/down/api ]] && { printf 000; exit 7; }
  printf 200
fi
EOF
printf '#!/bin/bash\n[[ ! -e %s/down/hold ]] || echo caddy; echo cloud-init\n' "$T" > "$T/stubs/apt-mark"
chmod +x "$T/stubs"/*

fails=0
chk() { if eval "$1"; then echo "  ok: $2"; else echo "  ПРОВАЛ: $2"; fails=$((fails+1)); echo "--- вывод:"; cat "$T/out"; fi; }
run() { bash "$T/echo-watch" run > "$T/out" 2>&1; }
count() { ls "$T/sent" | wc -l; }
last() { cat "$T/sent/$(ls "$T/sent" | tail -n 1)"; }
channel() { printf 'TOKEN=%s\nCHAT=-1001234567890\n' "$TOKEN" > "$T/channel.env"; }
reset() { rm -rf "$T/state" "$T/down" "$T/sent"; mkdir -p "$T/state" "$T/down" "$T/sent"; : > "$T/curl.args"; channel; }
age() {  # age КЛЮЧ СЕКУНДЫ: будто все, что записано о беде, случилось раньше
  local f=$T/state/$1 a b c d; read -r a b c d < "$f"
  (( a == 0 )) || a=$((a - $2)); (( b == 0 )) || b=$((b - $2)); (( d == 0 )) || d=$((d - $2)); echo "$a $b $c $d" > "$f"
}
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
chk '[[ $(count) == 0 && ! -e $T/state/api ]]' "API выключен намеренно (нет api-enabled): не проверяется"
: > "$T/api-enabled"
reset; : > "$T/token.env"; run
chk '[[ $(count) == 1 ]] && last | grep -q "token.env"' "пустой файл ключа"
echo 'TOKEN_ENC_KEY=x' > "$T/token.env"
reset; echo "$(( $(date +%s) - 40 * 3600 )) db=x" > "$T/last-ok"; run
chk '[[ $(count) == 1 ]] && last | grep -q "резервной копии за последние 36 часов"' "старая копия"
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

echo "== только известная команда"
rc=0; bash "$T/echo-watch" nonsense > "$T/out" 2>&1 || rc=$?
chk '[[ $rc == 2 ]]' "неизвестная команда отвергнута"
chk '[[ ! -e $T/unexpected ]]' "сторож только читает состояние служб"

(( fails == 0 )) || { echo "test-echo-watch: провалов $fails"; exit 1; }
echo "test-echo-watch: все проверки прошли"
