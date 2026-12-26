#!/usr/bin/env bash
# Еженедельное обновление системы (ops/echo-upkeep): настоящие apt и dpkg Ubuntu 26.04 в одноразовом контейнере, свои пакеты в
# двух локальных источниках («Ubuntu» и сторонний) и заглушка systemctl. Сеть нужна только для образа. Нужен docker.
# shellcheck disable=SC2016,SC2034  # переменные используются в eval проверок chk
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [[ "${1:-}" != inner ]]; then
  exec docker run --rm --network none -v "$here:/ops:ro" mirror.gcr.io/library/ubuntu:26.04 bash /ops/test-echo-upkeep.sh inner
fi

T=/tmp/t; ST=$T/st; mkdir -p "$ST" "$T/ubuntu" "$T/other" /opt/echo/bin /var/lib/echo /etc/echo /var/log/echo /run/echo
rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*
install -m 755 "$here/echo-upkeep" /opt/echo/bin/echo-upkeep
sed -i -e 's/^SETTLE=.*/SETTLE=0/' -e 's/^IDLE_WAIT=.*/IDLE_WAIT=2/' -e 's/^LOCK_WAIT=.*/LOCK_WAIT=1/' -e 's/flock -w [0-9]\+/flock -w 1/' /opt/echo/bin/echo-upkeep
U=/opt/echo/bin/echo-upkeep; LOG=/var/log/echo/upkeep.log
: > /var/lib/echo/api-enabled
cat > /opt/echo/bin/echo-backup <<'S'
#!/bin/bash
echo "backup $1 caddy=$(sed -n 2p /usr/bin/caddy)" >> /tmp/t/calls
[[ ! -e /tmp/t/st/slow ]] || exec sleep 30
[[ ! -e /tmp/t/st/nobackup ]]
S
cat > /usr/bin/systemctl <<'S'
#!/bin/bash
ST=/tmp/t/st; a=(); for x in "$@"; do [[ $x == --quiet ]] || a+=("$x"); done
echo "systemctl ${a[*]}" >> /tmp/t/calls
u=${a[1]:-}
case ${a[0]} in
  is-active) [[ -e $ST/active_$u ]] ;;
  is-enabled) if [[ -e $ST/disabled_$u ]]; then echo disabled; exit 1; fi; echo enabled ;;
  show) if [[ -e $ST/busy_${a[4]} ]]; then echo activating; else echo inactive; fi ;;
  start) if [[ -s $ST/nostart_$u ]]; then sed -i 1d "$ST/nostart_$u"; exit 1; fi; touch "$ST/active_$u" ;;   # строк в файле: сколько раз откажет
  stop) rm -f "$ST/active_$u" ;;
  restart) if [[ $u != caddy.service ]] || /usr/bin/caddy; then touch "$ST/active_$u"; else rm -f "$ST/active_$u"; fi ;;
  reboot) [[ ! -e $ST/noreboot ]] ;;
esac
S
cat > /usr/bin/curl <<'S'
#!/bin/bash
[[ "$*" == */health* ]] && { [[ -e /tmp/t/st/apidown ]] && printf 500 || printf 200; exit; }
[[ -e /tmp/t/st/active_caddy.service ]] && printf 200 || { printf 000; exit 7; }
S
printf '#!/bin/bash\n[[ ! -e /tmp/t/st/dbdown ]] && echo 1\n' > /usr/sbin/runuser
chmod 755 /opt/echo/bin/echo-backup /usr/bin/systemctl /usr/bin/curl /usr/sbin/runuser

deb() {  # deb КАТАЛОГ ИМЯ ВЕРСИЯ [СТРОКА caddy] [ПОЛЕ control]
  local d=$T/pkg/$2-$3; rm -rf "$d"; mkdir -p "$d/DEBIAN"
  printf 'Package: %s\nVersion: %s\nArchitecture: all\nMaintainer: t <t@example.invalid>\n%sDescription: t\n' "$2" "$3" "${5:+$5$'\n'}" > "$d/DEBIAN/control"
  if [[ $2 == caddy ]]; then
    mkdir -p "$d/usr/bin"; printf '#!/bin/bash\n# %s\n%s\n' "$3" "${4:-exit 0}" > "$d/usr/bin/caddy"; chmod 755 "$d/usr/bin/caddy"
    printf '#!/bin/sh\nsystemctl restart caddy.service\n' > "$d/DEBIAN/postinst"; chmod 755 "$d/DEBIAN/postinst"
  elif [[ -n "${4:-}" ]]; then printf '#!/bin/sh\n%s\n' "$4" > "$d/DEBIAN/postinst"; chmod 755 "$d/DEBIAN/postinst"; fi
  dpkg-deb -b "$d" "$T/$1/$2_$3.deb" >/dev/null
}
index() {  # Packages и Release обоих источников
  local r f
  for r in ubuntu other; do
    ( cd "$T/$r"; : > Packages
      for f in *.deb; do [[ -e $f ]] || continue
        { dpkg-deb -f "$f"; printf 'Filename: ./%s\nSize: %s\nSHA256: %s\n\n' "$f" "$(stat -c %s "$f")" "$(sha256sum "$f" | cut -d' ' -f1)"; } >> Packages; done
      if [[ $r == ubuntu ]]; then printf 'Origin: Ubuntu\nLabel: Ubuntu\nSuite: resolute-updates\nVersion: 26.04\n'; else printf 'Origin: cloudsmith\nLabel: caddy\nSuite: any\n'; fi > Release
      printf 'Date: %s\nSHA256:\n %s %s Packages\n' "$(LC_ALL=C date -Ru)" "$(sha256sum Packages | cut -d' ' -f1)" "$(stat -c %s Packages)" >> Release )
    echo "deb [trusted=yes] file:$T/$r ./"
  done > /etc/apt/sources.list
}
clear_repo() { rm -f "$T"/ubuntu/*.deb "$T"/other/*.deb; }
ver() { dpkg-query -W -f '${Version}' "$1"; }
fails=0
chk() { if eval "$1"; then echo "  ok: $2"; else echo "  ПРОВАЛ: $2"; fails=$((fails+1)); echo "--- вывод:"; tail -n 20 "$T/out"; fi; }
go() { rc=0; : > "$T/calls"; "$U" run > "$T/out" 2>&1 || rc=$?; paused=$(cat /run/echo/upkeep-paused 2>/dev/null || true); "$U" resume >> "$T/out" 2>&1; }

deb other caddy 2.11.8; deb ubuntu echo-lib 1.0
dpkg -i "$T/other/caddy_2.11.8.deb" "$T/ubuntu/echo-lib_1.0.deb" >/dev/null
touch "$ST/active_caddy.service" "$ST/active_echo-notify.timer" "$ST/active_echo-backup.timer"   # echo-publisher.timer выключен намеренно

echo "== обычное обновление без перезагрузки"
clear_repo; deb ubuntu echo-lib 1.1; deb other caddy 2.11.9; index
"$U" check > "$T/out" 2>&1
chk '[[ $(ver echo-lib) == 1.0 ]] && grep -q "обновится пакетов: 2" "$T/out" && grep -q "caddy 2.11.8 -> 2.11.9" "$T/out"' "check показывает план и ничего не ставит"
go
chk '[[ $rc == 0 && $(ver echo-lib) == 1.1 && $(ver caddy) == 2.11.9 ]]' "пакеты обеих сторон обновлены"
chk '[[ "$(head -c 60 "$T/calls")" == *is-active* ]] && grep -q "backup run caddy=# 2.11.8" "$T/calls" && grep -q "backup verify-remote" "$T/calls"' "копия снята и проверена до обновления"
chk '[[ "$paused" == $'"'"'echo-backup.timer\necho-notify.timer'"'"' && -e $ST/active_echo-notify.timer && ! -e $ST/active_echo-publisher.timer ]]' "таймеры остановлены и возвращены, выключенный не включен"
chk 'grep -q "restart echo-api.service" "$T/calls" && ! grep -q "systemctl reboot" "$T/calls" && [[ -s /var/lib/echo-upkeep/last-ok ]]' "API перезапущен, перезагрузки нет, отметка успеха есть"
go
chk '[[ $rc == 0 ]] && ! grep -q "backup\|stop\|restart" "$T/calls"' "обновлять нечего: ничего не тронуто"

echo "== перезагрузка"
clear_repo; deb ubuntu echo-lib 1.2 'touch /run/reboot-required'; index; go
chk '[[ $rc == 0 ]] && grep -q "systemctl reboot" "$T/calls" && [[ ! -e $ST/active_echo-notify.timer ]]' "система просит: перезагрузка, таймеры поднимет загрузка"
rm -f /run/echo/upkeep-reboot; touch "$ST/noreboot"; go
chk '[[ $rc != 0 && ! -e /run/echo/upkeep-reboot && -e $ST/active_echo-notify.timer ]]' "перезагрузка не началась: ошибка, таймеры вернулись"
rm -f "$ST/noreboot"; go; chk 'grep -q "systemctl reboot" "$T/calls"' "перезагрузка нужна и без новых пакетов"
chk '[[ ! -e $ST/active_echo-notify.timer ]]' "таймеры остановлены до загрузки"
rm -f /run/reboot-required; rm -rf /run/echo; mkdir /run/echo   # загрузка: /run пуст, включенные таймеры подняты
touch "$ST/active_echo-backup.timer"                            # echo-notify.timer выключили намеренно
clear_repo; deb ubuntu echo-lib 1.2.1; index; go
chk '[[ $rc == 0 && ! -e $ST/active_echo-notify.timer && -e $ST/active_echo-backup.timer ]]' "таймер, выключенный после перезагрузки, следующее обновление не включает"
touch "$ST/active_echo-notify.timer"
cp /usr/bin/perl /usr/bin/old-lib; /usr/bin/old-lib -e 'sleep 60' & old=$!; sleep 0.2; rm /usr/bin/old-lib; go
chk '[[ $rc == 0 ]] && grep -q "systemctl reboot" "$T/calls" && grep -q "backup run" "$T/calls" && grep -q "старые библиотеки в памяти: old-lib" "$T/out"' "служба на удаленной библиотеке: копия и перезагрузка, хотя пакеты ее не просят"
kill "$old"; rm -f /run/echo/upkeep-reboot; "$U" resume

echo "== отказы до изменений"
clear_repo; deb ubuntu echo-lib 1.3; index
refuse() { go; chk "[[ \$rc != 0 && \$(ver echo-lib) == 1.2.1 && \$(ver caddy) == 2.11.9 && -e \$ST/active_echo-notify.timer ]] && grep -q \"$1\" \"\$T/out\"" "$2"; }
touch "$ST/nobackup"; refuse 'резервной копии нет' "нет копии: не обновлять"; rm "$ST/nobackup"
touch "$ST/dbdown"; refuse 'не в порядке до обновления' "база лежит: не обновлять"; rm "$ST/dbdown"
touch "$ST/busy_echo-publisher.service"; refuse 'не дождался окончания: echo-publisher' "идет публикация: не прерывать"; rm "$ST/busy_echo-publisher.service"
mkdir -p /var/lib/echo-sysupdate; touch /var/lib/echo-sysupdate/inprogress; refuse 'обновление прервано' "прерванный sysupdate: не обновлять"; rm /var/lib/echo-sysupdate/inprogress
exec 5>/run/echo/upkeep.lock; flock 5; refuse 'уже идет' "второй запуск одновременно"; exec 5>&-
exec 5>/run/echo/echo-sysupdate.lock; flock 5; refuse 'идет системное обновление' "идет sysupdate"; exec 5>&-
exec 5>/run/echo/echo-ctl.lock; flock 5; refuse 'идет команда echo-ctl' "идет команда echo-ctl"; exec 5>&-
exec 5>/run/echo/deploy-switch.lock; flock 5; refuse 'идет переключение релиза' "идет выкат"; exec 5>&-
touch "$ST/apidown"; refuse 'API не отвечает' "API лежит: не обновлять"; rm "$ST/apidown"
sed -i 's/^MIN_FREE_KB=.*/MIN_FREE_KB=999999999999/' "$U"; refuse 'мало места' "мало места на диске"; sed -i 's/^MIN_FREE_KB=.*/MIN_FREE_KB=1/' "$U"
cp /etc/apt/sources.list "$T/sources"; echo "deb [trusted=yes] file:$T/нет ./" >> /etc/apt/sources.list; refuse 'списки пакетов не обновились' "источник пропал: не считать, что все новое"
echo "deb [trusted=yes] http://127.0.0.1:9/ ./" | cat "$T/sources" - > /etc/apt/sources.list; refuse 'списки пакетов не обновились' "источник не отвечает по сети: то же"; cp "$T/sources" /etc/apt/sources.list
clear_repo; deb other echo-lib 1.3; index; refuse 'пакет не из Ubuntu' "сторонний источник подменяет пакет системы"
clear_repo; deb other caddy 3.0.0; index; refuse 'крупная версия Caddy' "Caddy 3: отдельное решение"
clear_repo; deb ubuntu echo-lib 1.3; index; touch /etc/echo/upkeep.off; go
chk '[[ $rc == 0 && $(ver echo-lib) == 1.2.1 ]] && [[ ! -s $T/calls || -z "$(grep -v resume "$T/calls" | grep backup)" ]]' "выключатель"; rm /etc/echo/upkeep.off

echo "== убит посреди работы"
: > "$T/calls"; touch "$ST/slow"; "$U" run > "$T/out" 2>&1 & p=$!
for _ in $(seq 100); do ! grep -q 'backup run' "$T/calls" || break; sleep 0.1; done
kill -9 "$p"; wait "$p" 2>/dev/null || true; rm "$ST/slow"
chk '[[ ! -e $ST/active_echo-notify.timer ]]' "таймеры остались остановлены"
"$U" resume > "$T/out" 2>&1
chk '[[ -e $ST/active_echo-notify.timer && -e $ST/active_echo-backup.timer ]] && flock -n /run/echo/upkeep.lock true && flock -n /run/echo/echo-ctl.lock true' "resume вернул таймеры, блокировки свободны, хотя копия еще идет"

echo "== таймер не запускается после обслуживания"
P=/run/echo/upkeep-paused
back() { rc=0; : > "$T/calls"; "$U" resume > "$T/out" 2>&1 || rc=$?; }
left() { rm -f "$ST"/active_echo-*.timer; printf 'echo-backup.timer\necho-notify.timer\n' > "$P"; }
left; seq 2 > "$ST/nostart_echo-backup.timer"; back
chk '[[ $rc == 0 && ! -e $P && -e $ST/active_echo-backup.timer && -e $ST/active_echo-notify.timer ]]' "отказал два раза: повторили и вернули"
left; seq 100 > "$ST/nostart_echo-backup.timer"; back
chk '[[ $rc != 0 && "$(cat "$P")" == echo-backup.timer && -e $ST/active_echo-notify.timer ]] && grep -q "таймеры не вернулись: echo-backup.timer" "$T/out"' "не запускается: ошибка, в списке остался только он, остальные вернулись"
chk '[[ $(grep -c "start echo-notify.timer" "$T/calls") == 1 ]]' "вернувшийся второй раз не запускаем"
rm "$ST/nostart_echo-backup.timer"; back
chk '[[ $rc == 0 && ! -e $P && -e $ST/active_echo-backup.timer ]]' "причина ушла: следующий вызов вернул"
left; touch "$ST/disabled_echo-backup.timer"; back
chk '[[ $rc == 0 && ! -e $P && ! -e $ST/active_echo-backup.timer && -e $ST/active_echo-notify.timer ]]' "таймер тем временем выключили намеренно: не включаем"
rm "$ST/disabled_echo-backup.timer"; touch "$ST/active_echo-backup.timer"

echo "== сломанное обновление"
clear_repo; deb other caddy 2.11.10 'exit 1'; deb ubuntu echo-lib 1.3; index; go
chk '[[ $rc == 0 && "$(sed -n 2p /usr/bin/caddy)" == "# 2.11.9" && -e $ST/active_caddy.service && "$(apt-mark showhold)" == caddy ]]' "новый Caddy не запустился: прежний вернулся, пакет заморожен (о нем сообщает echo-watch)"
apt-mark unhold caddy >/dev/null
clear_repo; deb ubuntu echo-lib 1.4 'exit 1'; index; go
chk '[[ $rc != 0 && -e $ST/active_echo-notify.timer ]] && grep -q "apt остановился" "$T/out" && ! grep -q "systemctl reboot" "$T/calls"' "сбой установки: ошибка, без перезагрузки"
rm -f /var/lib/echo-upkeep/last-ok; go
chk '[[ $rc != 0 && ! -e /var/lib/echo-upkeep/last-ok ]] && grep -q "остались ненастроенными: echo-lib" "$T/out" && grep -q "backup run" "$T/calls"' "пакет так и не настроен: снова ошибка, а не «обновлять нечего»"
sed -i 's/^exit 1$/exit 0/' /var/lib/dpkg/info/echo-lib.postinst; go
chk '[[ $rc == 0 && "$(dpkg-query -W -f "\${db:Status-Status}" echo-lib)" == installed ]]' "причина ушла: пакет донастроен"
cp /var/lib/dpkg/status "$T/status"; printf 'Package: echo-lib\nStatus: install ok unpacked\nVersion: 1.4\nArchitecture: all\nMaintainer: t\nDescription: t\n' > /var/lib/dpkg/updates/0001; go
chk '[[ $rc == 0 && -z "$(ls /var/lib/dpkg/updates)" ]] && dpkg-query -W -f "\${db:Status-Status}" echo-lib | grep -qx installed' "прерванный dpkg доделан"
clear_repo; deb other caddy 2.11.10 'exit 1'; deb ubuntu echo-lib 1.5 'exit 1'; index; go
chk '[[ $rc != 0 && "$(sed -n 2p /usr/bin/caddy)" == "# 2.11.9" && -e $ST/active_caddy.service ]] && grep -q "apt остановился" "$T/out"' "сломаны и Caddy, и другой пакет: сайты вернулись, запуск красный"
"$U" status > "$T/out" 2>&1; chk '[[ $? == 0 ]] && grep -q "^последнее успешное: 20" "$T/out" && grep -q "^ядро: работает" "$T/out"' "status"
rc=0; "$U" nonsense >/dev/null 2>&1 || rc=$?; chk '[[ $rc == 2 ]]' "неизвестная команда отвергнута"

(( fails == 0 )) || { echo "test-echo-upkeep: провалов $fails"; exit 1; }
echo "test-echo-upkeep: все проверки прошли"
