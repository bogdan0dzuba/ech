#!/bin/bash
# Обновление root-частей сервера БЕЗ вопросов и БЕЗ секретов (после запуска кабинета, launch-setup.sh уже выполнен).
# Что делает: кладет deploy-switch (Issue #392), echo-ctl, echo-backup и сторож echo-watch (Issue #628), unit-файлы (в том числе
# echo-api и echo-backup, Issue #314: без перезапуска службы, новый файл echo-api подхватывает следующий выкат), обновляет Caddyfile
# (с проверкой и откатом), включает таймеры echo-notify и echo-watch. Не трогает ключи, базу, sudoers, пользователей, SSH, брандмауэр, данные клиентов.
# Безопасно повторять: файл без изменений не перезаписывается. Запускает владелец от root: `bash ops/root-apply.sh`
# (одна короткая команда из «Передать ops на сервер», хэш архива сверяется до запуска). `--dry-run`: только план.
# `--enable-token-health`: вручную включить таймер проверки токенов (echo-token-health) и записать отметку «включен» (решение 57).
# В автоматическом режиме (--from-sysupdate) таймер echo-token-health включается один раз сам (Issue #511, решение 123): пока нет отметки
# /var/lib/echo-sysupdate/token-health-enabled, а после включения автоматика его больше не трогает (выключенный владельцем остается выключенным).
# `--enable-publisher`: дополнительно включить таймер публикатора echo-publisher вручную под root (решения 74, 98; сначала `echo-ctl publisher-init`); без SSH его включает координатор командой `echo-ctl publisher-enable` из launch-api.yml (решение 963).
# Ставит и обновляет механизм автоматических системных обновлений (решение 62, docs/SYSUPDATE.md): echo-sysupdate,
# sysupdate_verify.py и политику доверия (только если ее нет). После первой установки этот скрипт запускает echo-sysupdate
# из проверенного архива с `--from-sysupdate`; в этом режиме политика доверия не меняется никогда.
# `--replace-trust-policy`: только вручную от root, заменить политику доверия на версию из архива.
# `--clear-interrupted`: только вручную от root; если автообновление было прервано (/var/lib/echo-sysupdate/inprogress),
# этот запуск ставит полный набор файлов и после успеха снимает отметку (без флага скрипт останавливается, приемка PR 223, Б6).
set +x
set -Eeuo pipefail
umask 022
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin

fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
bk=''
trap 'printf "Остановлено на строке %s.%s Можно запустить снова.\n" "$LINENO" "${bk:+ Прежние файлы лежат в $bk.}" >&2' ERR

dry=0 th=0 pb=0 fs=0 rp=0 ci=0
for a in "$@"; do
  case "$a" in
    --dry-run) dry=1 ;;
    --enable-token-health) th=1 ;;
    --enable-publisher) pb=1 ;;
    --from-sysupdate) fs=1 ;;
    --replace-trust-policy) rp=1 ;;
    --clear-interrupted) ci=1 ;;
    *) fail "неизвестный параметр" ;;
  esac
done
[[ $# -le 5 ]] || fail "лишние параметры"
(( !(fs && (rp || th || pb || ci)) )) || fail "в автоматическом режиме политика доверия и решения владельца (--enable-token-health, --enable-publisher) не меняются"
[[ $(id -u) -eq 0 ]] || fail "нужен root"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 26.04 ]] || fail "требуется Ubuntu 26.04"
id echo-deploy >/dev/null 2>&1 && id echo >/dev/null 2>&1 || fail "нет пользователей echo-deploy и echo"
[[ -x /opt/echo/bin/deploy-switch && -x /opt/echo/bin/echo-ctl && -f /etc/echo/token.env ]] || fail "кабинет не запущен (launch-setup.sh не выполнялся)"
for d in /opt/echo /opt/echo/bin; do
  [[ -d "$d" && ! -L "$d" && $(stat -c '%u' "$d") == 0 && $(stat -c '%a' "$d") =~ ^[0-7][0-5][0-5]$ ]] || fail "$d должен принадлежать root и быть закрыт для записи другим"
done
src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(stat -c '%u' "$src") == 0 && $(stat -c '%a' "$src") =~ ^[0-7][0-5][0-5]$ ]] || fail "каталог $src должен принадлежать root и быть закрыт для записи другим (используйте короткую команду из «Передать ops на сервер»)"
units=(echo-notify.service echo-notify.timer echo-token-health.service echo-token-health.timer echo-audit-retention.service echo-audit-retention.timer echo-ai-probe.service echo-ai-probe.timer echo-publisher.service echo-publisher.timer echo-ai-bots.service echo-ai-bots.socket echo-watch.service echo-watch.timer echo-upkeep.service echo-upkeep.timer)
# unit-файлы, которые в архиве лежат рядом со скриптом (их первым ставил launch-setup.sh)
root_units=(echo-api.service echo-backup.service echo-backup.timer)
for f in deploy-switch echo-ctl echo-backup echo-watch echo-upkeep echo-api.service echo-backup.service echo-backup.timer Caddyfile echo-sysupdate sysupdate_verify.py sysupdate-policy; do [[ -f "$src/$f" && ! -L "$src/$f" ]] || fail "рядом нет $f (нужен весь каталог ops)"; done
for f in "${units[@]}" caddy-echo.conf; do [[ -f "$src/systemd/$f" && ! -L "$src/systemd/$f" ]] || fail "рядом нет systemd/$f"; done
bash -n "$src/deploy-switch"
[[ "$(head -n 1 "$src/deploy-switch")" == '#!/bin/bash' ]] || fail "deploy-switch из архива: первая строка не #!/bin/bash"
bash -n "$src/echo-ctl"
bash -n "$src/echo-backup"
bash -n "$src/echo-watch"
bash -n "$src/echo-upkeep"
bash -n "$src/echo-sysupdate"
command -v python3 >/dev/null || fail "нет python3"
command -v openssl >/dev/null || fail "нет openssl (проверка подписи обновлений)"
python3 -I -c 'import ast, sys; ast.parse(open(sys.argv[1], encoding="utf-8").read())' "$src/sysupdate_verify.py" || fail "sysupdate_verify.py из архива не разбирается python3"
policy=/etc/echo/sysupdate-policy
interrupted=/var/lib/echo-sysupdate/inprogress
# Прерванное автообновление: ручной запуск без явного флага не продолжает, иначе позже его откат вернул бы файлы старше этой работы.
if (( !fs )) && [[ -e $interrupted ]] && (( !ci )); then
  fail "автообновление было прервано ($(head -c 200 "$interrupted")). Ничего не изменено. Запустите эту же команду, добавив в конец --clear-interrupted: она поставит полный набор файлов и после успеха снимет отметку"
fi
command -v caddy >/dev/null || fail "нет caddy"
command -v curl >/dev/null || fail "нет curl"
caddy validate --config "$src/Caddyfile" --adapter caddyfile >/dev/null 2>&1 || fail "Caddyfile из архива не прошел проверку caddy validate"
caddyfile=/etc/caddy/Caddyfile
[[ -f "$caddyfile" && ! -L "$caddyfile" ]] || fail "нет $caddyfile или это симлинк"
grep -q 'echo-managed\|Управляется ops/bootstrap.sh' "$caddyfile" || fail "в $caddyfile чужая конфигурация: требуется проверка владельцем"

# Своя добавка к unit-файлу пакета Caddy: подъем после падения (Issue #2047)
caddy_dropin=/etc/systemd/system/caddy.service.d/echo.conf

# Все остановки по состоянию сервера и архива до первого изменения (на полпути скрипт не останавливается по этим причинам).
if [[ -e /opt/echo/lib || -L /opt/echo/lib ]]; then
  [[ -d /opt/echo/lib && ! -L /opt/echo/lib && $(stat -c '%u' /opt/echo/lib) == 0 && $(stat -c '%a' /opt/echo/lib) =~ ^[0-7][0-5][0-5]$ ]] || fail "/opt/echo/lib должен быть каталогом root, закрытым для записи другим"
fi
for f in /opt/echo/bin/deploy-switch /opt/echo/bin/echo-ctl /opt/echo/bin/echo-backup /opt/echo/bin/echo-watch /opt/echo/bin/echo-upkeep /opt/echo/bin/echo-sysupdate /opt/echo/lib/sysupdate_verify.py "$policy" "$caddy_dropin" "${units[@]/#/\/etc\/systemd\/system\/}" "${root_units[@]/#/\/etc\/systemd\/system\/}"; do
  [[ ! -L "$f" ]] || fail "симлинк на заменяемом файле: $f"
done
[[ -d "$src/systemd" && ! -L "$src/systemd" && $(stat -c '%u' "$src/systemd") == 0 && $(stat -c '%a' "$src/systemd") =~ ^[0-7][0-5][0-5]$ ]] || fail "каталог $src/systemd должен принадлежать root и быть закрыт для записи другим"
for f in "$src/deploy-switch" "$src/echo-ctl" "$src/echo-backup" "$src/echo-watch" "$src/echo-upkeep" "${root_units[@]/#/$src\/}" "$src/Caddyfile" "$src/echo-sysupdate" "$src/sysupdate_verify.py" "$src/sysupdate-policy" "$src/systemd/caddy-echo.conf" "${units[@]/#/$src\/systemd\/}"; do
  [[ $(stat -c '%u' "$f") == 0 && $(stat -c '%a' "$f") =~ ^[0-7][0-5][0-5]$ ]] || fail "файл $f должен принадлежать root и быть закрыт для записи другим"
done
if [[ -e ${caddy_dropin%/*} || -L ${caddy_dropin%/*} ]]; then
  [[ -d ${caddy_dropin%/*} && ! -L ${caddy_dropin%/*} && $(stat -c '%u' "${caddy_dropin%/*}") == 0 && $(stat -c '%a' "${caddy_dropin%/*}") =~ ^[0-7][0-5][0-5]$ ]] || fail "${caddy_dropin%/*} должен быть каталогом root, закрытым для записи другим"
fi
if [[ -e /var/lib/echo-blogs || -L /var/lib/echo-blogs ]]; then
  [[ -d /var/lib/echo-blogs && ! -L /var/lib/echo-blogs ]] || fail "/var/lib/echo-blogs не каталог или симлинк"
  blogs_state=$(stat -c '%U:%G %a' /var/lib/echo-blogs)
  [[ "$blogs_state" == "echo-deploy:echo 2755" ]] || fail "/var/lib/echo-blogs: владелец и права $blogs_state, нужны echo-deploy:echo 2755. Скрипт права не меняет молча: проверьте, зачем они изменены, и исправьте вручную (chown echo-deploy:echo /var/lib/echo-blogs && chmod 2755 /var/lib/echo-blogs), затем запустите снова"
fi
# Страницы echo-ai.tech со статьями блога (решение 895, часть 5а): сборки пишет echo-deploy в /opt/echo/site-builds, Caddy
# отдает их через симлинк /opt/echo/site-live (переключает echo-ctl site-live-set). Новый Caddyfile читает site-live, поэтому
# симлинк ставится до замены Caddyfile, сначала на сайт релиза (/opt/echo/current/site): страницы те же, что до обновления.
if [[ -e /opt/echo/site-builds || -L /opt/echo/site-builds ]]; then
  [[ -d /opt/echo/site-builds && ! -L /opt/echo/site-builds ]] || fail "/opt/echo/site-builds не каталог или симлинк"
  builds_state=$(stat -c '%U:%G %a' /opt/echo/site-builds)
  [[ "$builds_state" == "echo-deploy:echo 2755" ]] || fail "/opt/echo/site-builds: владелец и права $builds_state, нужны echo-deploy:echo 2755 (скрипт права молча не меняет)"
fi
if [[ -e /opt/echo/site-live || -L /opt/echo/site-live ]]; then
  [[ -L /opt/echo/site-live ]] || fail "/opt/echo/site-live не симлинк: нужен агент"
  live_t=$(readlink /opt/echo/site-live)
  [[ "$live_t" == /opt/echo/current/site || "$live_t" =~ ^/opt/echo/site-builds/[0-9a-f]{40}-[0-9a-f]{40}$ ]] || fail "/opt/echo/site-live указывает на $live_t: нужен агент"
fi

# Решение владельца выключить таймер сводок (откат из runbook PR 168) автоматика не отменяет (приемка PR 223, Б3):
# в режиме --from-sysupdate уже установленный и выключенный echo-notify.timer остается выключенным.
notify_keep_off=0
if (( fs )) && [[ -f /etc/systemd/system/echo-notify.timer ]] && ! systemctl is-enabled --quiet echo-notify.timer 2>/dev/null; then notify_keep_off=1; fi

# Сторож служб (Issue #628): выключенный владельцем таймер автоматика тоже не включает.
watch_keep_off=0
if (( fs )) && [[ -f /etc/systemd/system/echo-watch.timer ]] && ! systemctl is-enabled --quiet echo-watch.timer 2>/dev/null; then watch_keep_off=1; fi

# То же для еженедельного обновления системы (docs/SERVER-UPKEEP.md).
upkeep_keep_off=0
if (( fs )) && [[ -f /etc/systemd/system/echo-upkeep.timer ]] && ! systemctl is-enabled --quiet echo-upkeep.timer 2>/dev/null; then upkeep_keep_off=1; fi

# То же для очистки заявок аудита (Issue #202): определяется до установки unit-файлов, иначе новый (еще не включенный) таймер принимался бы за выключенный владельцем.
audit_keep_off=0
if (( fs )) && [[ -f /etc/systemd/system/echo-audit-retention.timer ]] && ! systemctl is-enabled --quiet echo-audit-retention.timer 2>/dev/null; then audit_keep_off=1; fi

# То же для контрольных вопросов нейросетям (Issue #662). Включенный таймер денег не тратит: без режима live и согласия суперадмина служба сразу выходит.
probe_keep_off=0
if (( fs )) && [[ -f /etc/systemd/system/echo-ai-probe.timer ]] && ! systemctl is-enabled --quiet echo-ai-probe.timer 2>/dev/null; then probe_keep_off=1; fi

# Счет роботов нейросетей на блогах (Issue #611): сокет echo-ai-bots.socket держит адрес журнала Caddy всегда, поэтому
# служба и сокет включаются каждым запуском; владелец выключает счет файлом /etc/echo/ai-bots.off (служба ждет, не читая
# сокет). Выключить сам сокет нельзя, пока Caddyfile шлет журнал роботов: Caddy писал бы записи в journald (приемка PR 684).

# Однократное включение echo-token-health.timer автоматикой (Issue #511, решение 123). Таймер ставился выключенным и ни разу не включался,
# поэтому «выключен владельцем» от «еще не включали» отличает только отметка $th_mark: `done` (включение подтверждено прошлым успешным
# обновлением или ручным --enable-token-health) или `pending=<коммит>` (записана в запуске, который еще мог быть откачен).
# Откат запуска (echo-sysupdate restore) возвращает состояние таймера, но не эту отметку, а старый echo-sysupdate о ней не знает:
# поэтому `pending=<коммит>` считается подтвержденной, только если этот коммит записан как примененный (/var/lib/echo-sysupdate/applied
# пишет echo-sysupdate лишь после успешной проверки); иначе запуск откачен или не завершен, и таймер включается заново.
th_mark=/var/lib/echo-sysupdate/token-health-enabled
th_auto=0 th_promote=0 th_drop=0 th_note=''
th_mark_write() {  # th_mark_write done|pending=КОММИТ: запись целиком через временный файл (каталог только root), любая ошибка останавливает запуск
  install -d -m 0700 -o root -g root /var/lib/echo-sysupdate || return 1
  ( umask 077; printf '%s\n' "$1" > "$th_mark.tmp" ) && mv -fT "$th_mark.tmp" "$th_mark" || { rm -f -- "$th_mark.tmp"; return 1; }
}
fs_commit=''
if (( fs )); then
  fs_commit=$(sed -n 's/^commit=\([0-9a-f]\{40\}\)$/\1/p' "$src/BUILD" 2>/dev/null | head -n 1 || true)
  [[ -n "$fs_commit" ]] || fail "в архиве автообновления нет ops/BUILD с коммитом"
fi
# Подтверждение отметки читается и ручным запуском: он может продвинуть applied (ниже), и тогда pending осталась бы неподтвержденной.
applied_commit=$(sed -n 's/^commit=\([0-9a-f]\{40\}\)$/\1/p' /var/lib/echo-sysupdate/applied 2>/dev/null | head -n 1 || true)
if [[ ! -e $th_mark && ! -L $th_mark ]]; then
  if (( fs )); then th_auto=1; fi
elif [[ -f $th_mark && ! -L $th_mark ]]; then
  th_mark_val=''; IFS= read -r th_mark_val < "$th_mark" || true
  if [[ "$th_mark_val" == "done" ]]; then
    th_note="echo-token-health.timer уже включался автоматикой: не трогаю"
  elif [[ "$th_mark_val" =~ ^pending=([0-9a-f]{40})$ ]]; then
    if [[ -n "$applied_commit" && "${BASH_REMATCH[1]}" == "$applied_commit" ]]; then
      th_promote=1; th_note="echo-token-health.timer уже включался автоматикой (запуск подтвержден): не трогаю"
    elif (( fs )); then
      th_auto=1  # запуск с отметкой откачен или не завершен: таймер вернулся в прежнее состояние
    else
      # Ручной запуск продвигает applied (ниже), и неподтвержденная отметка после этого сошлась бы с applied и стала «подтвержденной»
      # (приемка «сломай» PR 519, А1): откат автообновления плюс ручная установка того же коммита оставили бы таймер выключенным навсегда.
      th_drop=1; th_note="отметка $th_mark (pending не подтвержден применением) удаляется: следующее автообновление включит таймер"
    fi
  else
    th_note="отметка $th_mark повреждена: echo-token-health.timer не трогаю (нужен агент)"
  fi
else
  th_note="отметка $th_mark не обычный файл: echo-token-health.timer не трогаю (нужен агент)"
fi

if (( dry )); then
  cat <<'PLAN'
План (изменения не выполняются):
- Копия прежних файлов в /var/backups/echo-root-apply/<время>.
- /opt/echo/bin/deploy-switch (переключение релизов, Issue #392): замена атомарная (rename), перед ней ожидание окончания идущего выката (блокировка /run/echo/deploy-switch.lock), после нее проверка от echo-deploy (status отвечает, неизвестная команда отвергается), при отказе возвращается прежний файл.
- /opt/echo/bin/echo-ctl и /opt/echo/bin/echo-backup (root-скрипт копий), unit-файлы echo-notify, echo-token-health, echo-audit-retention и echo-ai-probe в /etc/systemd/system (только если отличаются).
- /etc/caddy/Caddyfile из архива после проверки caddy validate; reload; при ошибке прежний Caddyfile возвращается.
- /opt/echo/bin/echo-watch и unit-файлы echo-watch (сторож служб и оповещения о сбоях, Issue #628): таймер echo-watch.timer включается.
- /opt/echo/bin/echo-upkeep и unit-файлы echo-upkeep (еженедельное обновление системы, docs/SERVER-UPKEEP.md): echo-upkeep.timer включается, само обновление сейчас не запускается.
- /etc/systemd/system/caddy.service.d/echo.conf: упавший Caddy поднимается сам (Issue #2047). Caddy не перезапускается.
- unit-файлы echo-api и echo-backup (служба и таймер) в /etc/systemd/system (Issue #314): echo-api НЕ перезапускается, настройки запуска и песочницы действуют со следующего выката; таймер копий берет новое расписание сразу, но не включается, если был выключен.
- systemctl daemon-reload, включение echo-notify.timer (сводки в Telegram; без токена бота ничего не отправляют).
- Включение echo-audit-retention.timer (раз в сутки очистка заявок аудита старше 365 дней; пока нет заявок, ничего не удаляет).
- Включение echo-ai-probe.timer (раз в час днем контрольные вопросы нейросетям; пока ECHO_AI_PROBE_MODE не live и замер не включен в админке, служба сразу выходит, платных запросов нет).
- Включение и запуск echo-ai-bots.socket (держит адрес журнала роботов 127.0.0.1:9124) до замены Caddyfile; не поднялся: Caddyfile не меняется.
- Включение и перезапуск echo-ai-bots.service (счет роботов нейросетей на блогах клиентов по журналу Caddy, Issue #611; в базу только агрегаты); выключение владельцем: файл /etc/echo/ai-bots.off.
- echo-token-health.{service,timer} кладутся; вручную таймер включается параметром --enable-token-health (решение 57), а автоматика (--from-sysupdate) включает его один раз, пока нет отметки /var/lib/echo-sysupdate/token-health-enabled (Issue #511, решение 123).
- echo-publisher.{service,timer} кладутся; таймер включается параметром --enable-publisher (вручную под root) или командой `echo-ctl publisher-enable` из launch-api.yml (решение 963) после `echo-ctl publisher-init` (секрет ключа повтора); автоматика (--from-sysupdate) его не включает и не выключает.
- Если нет каталога /var/lib/echo-blogs (блоги клиентов), он создается: echo-deploy:echo, 2755.
- Страницы echo-ai.tech (решение 895, часть 5а): если нет, создаются каталог сборок /opt/echo/site-builds (echo-deploy:echo, 2755) и симлинк /opt/echo/site-live на сайт релиза (до замены Caddyfile).
- Автоматические системные обновления (решение 62): /opt/echo/bin/echo-sysupdate, /opt/echo/lib/sysupdate_verify.py;
  политика доверия /etc/echo/sysupdate-policy кладется, только если ее нет (замена только вручную --replace-trust-policy).
PLAN
  if [[ -d /var/lib/echo-blogs && ! -L /var/lib/echo-blogs ]]; then log "каталог блогов: $(stat -c '%U:%G %a' /var/lib/echo-blogs) (нужно echo-deploy:echo 2755; иное остановит запуск, права молча не меняются)"; elif [[ -e /var/lib/echo-blogs || -L /var/lib/echo-blogs ]]; then log "ВНИМАНИЕ: /var/lib/echo-blogs не каталог или симлинк: запуск остановится"; else log "каталог блогов будет создан"; fi
  if [[ -d /opt/echo/site-builds ]]; then log "без изменений: /opt/echo/site-builds"; else log "будет создан: /opt/echo/site-builds (echo-deploy:echo 2755)"; fi
  if [[ -L /opt/echo/site-live ]]; then log "без изменений: /opt/echo/site-live -> $(readlink /opt/echo/site-live)"; else log "будет создан: /opt/echo/site-live -> /opt/echo/current/site"; fi
  if cmp -s "$src/deploy-switch" /opt/echo/bin/deploy-switch; then log "без изменений: deploy-switch"; else log "изменится: deploy-switch"; fi
  if cmp -s "$src/echo-ctl" /opt/echo/bin/echo-ctl; then log "без изменений: echo-ctl"; else log "изменится: echo-ctl"; fi
  if cmp -s "$src/echo-backup" /opt/echo/bin/echo-backup 2>/dev/null; then log "без изменений: echo-backup"; else log "изменится: echo-backup"; fi
  if cmp -s "$src/echo-watch" /opt/echo/bin/echo-watch 2>/dev/null; then log "без изменений: echo-watch"; else log "изменится: echo-watch"; fi
  if cmp -s "$src/echo-upkeep" /opt/echo/bin/echo-upkeep 2>/dev/null; then log "без изменений: echo-upkeep"; else log "изменится: echo-upkeep"; fi
  for f in "${root_units[@]}"; do cmp -s "$src/$f" "/etc/systemd/system/$f" 2>/dev/null && log "без изменений: $f" || log "изменится: $f"; done
  if cmp -s "$src/systemd/caddy-echo.conf" "$caddy_dropin" 2>/dev/null; then log "без изменений: caddy.service.d/echo.conf"; else log "изменится: caddy.service.d/echo.conf"; fi
  if (( watch_keep_off )); then log "echo-watch.timer выключен владельцем: автоматика его не включает"; fi
  if (( upkeep_keep_off )); then log "echo-upkeep.timer выключен владельцем: автоматика его не включает"; fi
  if (( notify_keep_off )); then log "echo-notify.timer выключен владельцем: автоматика его не включает"; fi
  if (( audit_keep_off )); then log "echo-audit-retention.timer выключен владельцем: автоматика его не включает"; fi
  if (( probe_keep_off )); then log "echo-ai-probe.timer выключен владельцем: автоматика его не включает"; fi
  if [[ -e /etc/echo/ai-bots.off ]]; then log "счет роботов выключен владельцем (/etc/echo/ai-bots.off): служба ждет, сокет держит адрес"; fi
  if (( th_auto )); then log "будет включен однократно: echo-token-health.timer (отметки включения нет или запуск с ней откачен)"; elif [[ -n "$th_note" ]]; then log "$th_note"; fi
  cmp -s "$src/echo-sysupdate" /opt/echo/bin/echo-sysupdate 2>/dev/null && log "без изменений: echo-sysupdate" || log "изменится: echo-sysupdate"
  cmp -s "$src/sysupdate_verify.py" /opt/echo/lib/sysupdate_verify.py 2>/dev/null && log "без изменений: sysupdate_verify.py" || log "изменится: sysupdate_verify.py"
  if [[ ! -f "$policy" ]]; then log "будет создана: политика доверия $policy"
  elif cmp -s "$src/sysupdate-policy" "$policy"; then log "без изменений: политика доверия"
  elif (( rp )); then log "изменится (--replace-trust-policy): политика доверия"; diff -u "$policy" "$src/sysupdate-policy" || true
  else log "политика доверия отличается от архива и НЕ будет изменена (замена только вручную --replace-trust-policy)"; fi
  for f in "${units[@]}"; do cmp -s "$src/systemd/$f" "/etc/systemd/system/$f" 2>/dev/null && log "без изменений: $f" || log "изменится: $f"; done
  if cmp -s "$src/Caddyfile" "$caddyfile"; then
    log "без изменений: Caddyfile"
  else
    log "изменится: Caddyfile (различия ниже; секретов в нем нет)"
    diff -u "$caddyfile" "$src/Caddyfile" || true
  fi
  exit 0
fi

install -d -m 0700 -o root -g root /run/echo
exec 9>/run/echo/echo-root-apply.lock
flock -n 9 || fail "уже выполняется"
bkroot=/var/backups/echo-root-apply
[[ ! -L /var/backups && ! -L "$bkroot" ]] || fail "симлинк в пути копий: /var/backups или $bkroot"
install -d -m 0700 -o root -g root "$bkroot"
bk=$(mktemp -d "$bkroot/$(date -u +%Y%m%dT%H%M%SZ).XXXXXX") || fail "не удалось создать каталог копий в $bkroot (место: df -h)"
log "Копия прежних файлов: $bk"
# Копия обязательна и сверяется: пустая или обрезанная копия (нет места в /var/backups) не должна стать «прежним» файлом.
backup() {
  [[ -f "$1" ]] || return 0
  local dst
  dst=$bk/$(basename "$1")
  cp -p -- "$1" "$dst" && cmp -s -- "$1" "$dst" || fail "копия $1 не записана в $bk (проверьте место: df -h /var/backups); этот файл не изменен"
}
live_ok() {  # живая проверка на этом сервере (без DNS): Caddy отвечает по HTTPS с действительным сертификатом (любой код HTTP, 503 до первого релиза допустим)
  local h code
  for h in echo-ai.tech app.echo-ai.tech; do
    code=$(curl -sS -m 15 --resolve "$h:443:127.0.0.1" "https://$h/" -o /dev/null -w '%{http_code}' 2>/dev/null) || return 1
    [[ "$code" =~ ^[1-5][0-9][0-9]$ ]] || return 1
  done
}

# Запись файла целиком или никак: временный файл рядом, сверка, затем mv (rename в одной файловой системе).
# Сбой записи (нет места, ошибка) оставляет прежний файл нетронутым и убирает временный.
atomic_install() {  # atomic_install ИСТОЧНИК НАЗНАЧЕНИЕ РЕЖИМ
  local from=$1 dest=$2 mode=$3 tmp
  tmp=$(mktemp "$dest.new.XXXXXX") || return 1
  if install -T -m "$mode" -o root -g root "$from" "$tmp" && cmp -s "$from" "$tmp" && mv -fT "$tmp" "$dest"; then return 0; fi
  rm -f "$tmp"
  return 1
}

put() {  # put ИСТОЧНИК НАЗНАЧЕНИЕ РЕЖИМ
  local from=$1 dest=$2 mode=$3
  [[ ! -L "$dest" ]] || fail "симлинк: $dest"
  if [[ -f "$dest" ]] && cmp -s "$from" "$dest"; then
    got=$(stat -c '%U:%G %a' "$dest")
    if [[ "$got" != "root:root ${mode#0}" ]]; then log "ПРАВА ИСПРАВЛЕНЫ у $dest: было $got, стало root:root ${mode#0}"; fi
    chown root:root "$dest"; chmod "$mode" "$dest"
    log "без изменений: $dest"; return 0
  fi
  backup "$dest"
  atomic_install "$from" "$dest" "$mode" || fail "не удалось записать $dest (проверьте место: df -h); этот файл остался прежним, копия в $bk"
  log "обновлен: $dest"
}

log "1а. deploy-switch (Issue #392)"
# Новый deploy-switch доходит до сервера так же, как echo-ctl, но с тремя отличиями (его запускает выкат из Actions от root):
# 1) замена только между переключениями: ждем блокировку /run/echo/deploy-switch.lock, которую держит запущенный switch
#    (так проверка status ниже не упирается в чужой выкат); блокировка снимается сразу после замены, иначе status ждал бы нас;
# 2) замена атомарная (rename): уже запущенный switch держит прежний файл и дочитывает его (bash читает скрипт по ходу работы,
#    запись поверх файла испортила бы идущий выкат);
# 3) проверка от echo-deploy (status отвечает, неизвестная команда отвергается), при отказе прежний файл возвращается.
ds=/opt/echo/bin/deploy-switch
ds_changed=0
cmp -s "$src/deploy-switch" "$ds" || ds_changed=1
if (( ds_changed )); then
  exec 8>>/run/echo/deploy-switch.lock
  flock -w 240 8 || fail "идет выкат: deploy-switch держит блокировку больше 4 минут; deploy-switch не заменен, запустите снова после выката"
fi
put "$src/deploy-switch" "$ds" 0755
if (( ds_changed )); then flock -u 8; exec 8>&-; fi
as_deploy() {  # as_deploy СЕКУНД КОМАНДА...: sudo от echo-deploy, как в Actions, с пределом времени на всю цепочку (Issue 462)
  # Одного timeout мало: runuser по TERM завершает sudo, а команда под sudo остается сиротой, держит вывод $(...) и блокировку
  # deploy-switch. Поэтому цепочка идет своим сеансом, и после предела времени убивается весь сеанс.
  local limit=$1 pid rc=0; shift
  setsid timeout --kill-after=10 "$limit" runuser -u echo-deploy -- sudo -n "$@" </dev/null 2>/dev/null &
  pid=$!
  wait "$pid" || rc=$?
  if (( rc == 124 || rc == 137 )); then pkill -KILL -s "$pid" || true; fi
  return "$rc"
}
ds_ok() {  # status отвечает двумя строками, неизвестная команда отвергнута; от echo-deploy через sudo, как в Actions
  local out
  # timeout: сам status ждет блокировку выката до 60 секунд, зависший скрипт не должен повесить ручной запуск root-apply.sh (приемка PR 404, Ж4).
  out=$(as_deploy 90 "$ds" status) || return 1
  grep -q '^current=' <<< "$out" && grep -q '^previous=' <<< "$out" || return 1
  if as_deploy 90 "$ds" nonsense >/dev/null; then return 2; fi
  return 0
}
restore_ds() {  # возвращает прежний deploy-switch только если этот запуск его менял (копия своя, каталог уникален); rename безопасен и без блокировки
  if (( ds_changed )) && [[ -s "$bk/deploy-switch" ]]; then
    atomic_install "$bk/deploy-switch" "$ds" 0755 || fail "прежний deploy-switch не возвращен (копия $bk/deploy-switch): нужен агент срочно, выкат не работает"
    if ds_ok; then log "Прежний deploy-switch возвращен и отвечает на status"
    else log "ВНИМАНИЕ: прежний deploy-switch возвращен, но status не проходит: нужен агент (правило sudo)"; fi
  else log "deploy-switch в этом запуске не менялся: проверьте правило sudo и сам файл"; fi
}
ds_rc=0; ds_ok || ds_rc=$?
if (( ds_rc == 1 )); then restore_ds; fail "новый deploy-switch не отвечает на status для echo-deploy (правило sudo или сам скрипт); смотрите строку выше о возврате прежнего"; fi
if (( ds_rc == 2 )); then restore_ds; fail "deploy-switch принял неизвестную команду; смотрите строку выше о возврате прежнего"; fi

log "1/4. echo-ctl"
ctl_changed=0
cmp -s "$src/echo-ctl" /opt/echo/bin/echo-ctl || ctl_changed=1
put "$src/echo-ctl" /opt/echo/bin/echo-ctl 0755
# echo-backup (Issue #18): новые команды копий (protect-check) должны доходить до сервера без консоли; файл заменяется атомарно,
# запущенная копия дочитывает прежнюю версию; при отказе проверки после обновления снимок sysupdate возвращает и его (/opt/echo/bin).
put "$src/echo-backup" /opt/echo/bin/echo-backup 0755
put "$src/echo-watch" /opt/echo/bin/echo-watch 0755   # до unit-файлов: OnFailure и echo-watch.timer зовут его
put "$src/echo-upkeep" /opt/echo/bin/echo-upkeep 0755
restore_ctl() {  # возвращает прежний echo-ctl только если этот запуск его менял (копия своя, каталог уникален)
  if (( ctl_changed )) && [[ -s "$bk/echo-ctl" ]]; then
    atomic_install "$bk/echo-ctl" /opt/echo/bin/echo-ctl 0755 || fail "прежний echo-ctl не возвращен (копия $bk/echo-ctl): нужен агент"
    if runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl status >/dev/null 2>&1; then log "Прежний echo-ctl возвращен и отвечает на status"
    else log "ВНИМАНИЕ: прежний echo-ctl возвращен, но status не проходит: нужен агент (правило sudo)"; fi
  else log "echo-ctl в этом запуске не менялся: проверьте правило sudo и сам файл"; fi
}
if ! runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl status >/dev/null 2>&1; then
  restore_ctl; fail "новый echo-ctl не отвечает на status для echo-deploy (правило sudo или сам скрипт); смотрите строку выше о возврате прежнего"
fi
if runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl nonsense >/dev/null 2>&1; then restore_ctl; fail "echo-ctl принял неизвестную команду; смотрите строку выше о возврате прежнего"; fi

log "1б. Механизм системных обновлений (решение 62)"
install -d -m 0755 -o root -g root /opt/echo/lib
put "$src/echo-sysupdate" /opt/echo/bin/echo-sysupdate 0755   # работающий echo-sysupdate держит прежний файл: замена через rename
put "$src/sysupdate_verify.py" /opt/echo/lib/sysupdate_verify.py 0644
if [[ ! -f "$policy" ]]; then
  atomic_install "$src/sysupdate-policy" "$policy" 0644 || fail "не удалось записать $policy"
  log "создана: политика доверия $policy"
elif cmp -s "$src/sysupdate-policy" "$policy"; then
  log "без изменений: политика доверия"
elif (( rp )); then
  backup "$policy"
  atomic_install "$src/sysupdate-policy" "$policy" 0644 || fail "не удалось записать $policy"
  log "заменена вручную: политика доверия (копия прежней в $bk)"
else
  log "ВНИМАНИЕ: политика доверия отличается от архива и не изменена (замена только вручную: --replace-trust-policy)"
fi

# Адрес журнала роботов (Issue 611): автоматика его не меняет. systemd 255 после смены ListenDatagram и daemon-reload
# оставляет сокет активным, но адрес не держит ни прежний, ни новый (приемка PR 684 на 16d5ad7), и записи Caddy уходят в
# journald. Смена адреса только вручную по docs/AI-BOTS.md, раздел 7. В архиве адрес сокета и журнала в Caddyfile совпадают.
aibots_want=$(sed -n 's/^[[:space:]]*output net udp\/\([0-9.:]*\).*/\1/p' "$src/Caddyfile" | head -n1)
aibots_file_addr() { sed -n 's/^ListenDatagram=//p' "$1" 2>/dev/null | head -n1; }
aibots_new=$(aibots_file_addr "$src/systemd/echo-ai-bots.socket")
[[ -z $aibots_want || $aibots_want == "$aibots_new" ]] || fail "в архиве журнал роботов в Caddyfile идет на $aibots_want, а echo-ai-bots.socket держит ${aibots_new:-ничего}; unit-файлы и Caddyfile не изменены"
if [[ -f /etc/systemd/system/echo-ai-bots.socket ]]; then
  aibots_old=$(aibots_file_addr /etc/systemd/system/echo-ai-bots.socket)
  [[ $aibots_old == "$aibots_new" ]] || fail "адрес echo-ai-bots.socket меняется ($aibots_old -> $aibots_new): автоматика адрес не меняет (systemd после daemon-reload перестает его держать); ручной порядок: docs/AI-BOTS.md, раздел 7. Unit-файлы и Caddyfile не изменены"
fi
# Пробный bind: адрес занят (сокет держит его), иначе он свободен и Caddy писал бы журнал в journald
aibots_held() { /usr/bin/python3 -I -c 'import errno, socket, sys
h, _, p = sys.argv[1].rpartition(":")
s = socket.socket(socket.AF_INET6 if ":" in h else socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.bind((h.strip("[]"), int(p)))
except OSError as e:
    sys.exit(0 if e.errno == errno.EADDRINUSE else 2)
sys.exit(1)' "$1"; }

log "2/4. Unit-файлы"
for f in "${units[@]}"; do put "$src/systemd/$f" "/etc/systemd/system/$f" 0644; done
for f in "${root_units[@]}"; do put "$src/$f" "/etc/systemd/system/$f" 0644; done   # без перезапуска служб (Issue #314)
install -d -m 0755 -o root -g root "${caddy_dropin%/*}"
put "$src/systemd/caddy-echo.conf" "$caddy_dropin" 0644   # действует сразу после daemon-reload, Caddy не перезапускается
systemctl daemon-reload

# Адрес журнала роботов занимается до замены Caddyfile: Caddy с журналом роботов без держателя адреса пишет записи в journald.
systemctl enable echo-ai-bots.socket || fail "не удалось включить echo-ai-bots.socket; Caddyfile не изменен"
systemctl start echo-ai-bots.socket && systemctl is-active --quiet echo-ai-bots.socket || fail "echo-ai-bots.socket не запущен (адрес 127.0.0.1:9124 занят? ss -ulpn); Caddyfile не изменен"
# Сокет может быть активным, но не держать адрес (например, после ручной смены unit-файла и daemon-reload): тогда
# перезапуск (служба остановится вместе с ним и перезапустится ниже); адрес не занят и после него: Caddyfile не меняется.
if [[ -n $aibots_want ]] && ! aibots_held "$aibots_want"; then
  log "echo-ai-bots.socket активен, но адрес $aibots_want никто не держит: перезапуск сокета"
  systemctl restart echo-ai-bots.socket || fail "echo-ai-bots.socket не перезапущен; Caddyfile не изменен"
  sleep 1
  aibots_held "$aibots_want" || fail "адрес журнала роботов $aibots_want никто не держит и после перезапуска echo-ai-bots.socket; Caddyfile не изменен"
fi

log "3/4. Каталог блогов клиентов и Caddyfile (проверка, reload, откат)"
if [[ -e /var/lib/echo-blogs ]]; then
  log "без изменений: /var/lib/echo-blogs ($blogs_state)"
else
  install -d -m 2755 -o echo-deploy -g echo /var/lib/echo-blogs
  log "создан: /var/lib/echo-blogs (echo-deploy:echo, 2755)"
fi
if [[ -d /opt/echo/site-builds ]]; then
  log "без изменений: /opt/echo/site-builds ($builds_state)"
else
  install -d -m 2755 -o echo-deploy -g echo /opt/echo/site-builds
  log "создан: /opt/echo/site-builds (echo-deploy:echo, 2755)"
fi
if [[ -L /opt/echo/site-live ]]; then
  log "без изменений: /opt/echo/site-live -> $(readlink /opt/echo/site-live)"
else
  rm -f /opt/echo/.site-live.new
  { ln -s /opt/echo/current/site /opt/echo/.site-live.new && mv -T /opt/echo/.site-live.new /opt/echo/site-live; } \
    || fail "/opt/echo/site-live не создан: новый Caddyfile не ставится (echo-ai.tech отдавал бы 404)"
  [[ "$(readlink /opt/echo/site-live)" == /opt/echo/current/site ]] || fail "/opt/echo/site-live после создания указывает не на сайт релиза"
  log "создан: /opt/echo/site-live -> /opt/echo/current/site (сайт релиза; сборки со статьями выкладывает echo-ctl site-live-set)"
fi
# Окно «новый файл на диске, проверка не закончена»: сигналы игнорируются, иначе прерывание оставило бы непроверенный
# Caddyfile без отката. Повтор и без изменений файла перезагружает Caddy и проверяет сайты (файл на диске мог не быть загружен).
trap '' INT HUP TERM
log "Замена Caddyfile и проверка Caddy занимают до 1 минуты, не прерывайте."
if cmp -s "$src/Caddyfile" "$caddyfile"; then
  log "Caddyfile без изменений: перезагрузка и проверка Caddy"
  if ! systemctl reload caddy.service || ! systemctl is-active --quiet caddy.service || ! { sleep 2; live_ok; }; then
    fail "Caddy не отвечает по HTTPS при неизмененном Caddyfile: нужен агент (журнал: journalctl -u caddy)"
  fi
else
  backup "$caddyfile"
  atomic_install "$src/Caddyfile" "$caddyfile" 0644 || fail "не удалось записать $caddyfile (проверьте место: df -h); прежний файл на месте, копия в $bk"
  if ! systemctl reload caddy.service || ! systemctl is-active --quiet caddy.service || ! { sleep 2; live_ok; }; then
    atomic_install "$bk/Caddyfile" "$caddyfile" 0644 || fail "Caddy: новый Caddyfile отвергнут, а прежний НЕ удалось вернуть (копия $bk/Caddyfile): нужен агент срочно"
    if { systemctl reload caddy.service || systemctl restart caddy.service; } && systemctl is-active --quiet caddy.service && { sleep 2; live_ok; }; then
      fail "Caddy не принял новый Caddyfile или сайт не ответил после reload, возвращен прежний (копия в $bk). echo-ctl и unit-файлы выше уже обновлены: после устранения причины запустите скрипт снова"
    fi
    fail "Caddy НЕ РАБОТАЕТ или сайты не отвечают по HTTPS после отката: новый Caddyfile отвергнут, прежний возвращен, но проверка не прошла. Нужен агент срочно (копия в $bk)"
  fi
  log "обновлен: $caddyfile, caddy перезагружен и отвечает"
fi
trap - INT HUP TERM

log "4/4. Таймер echo-notify"
check_timer() {  # включен (автозапуск после перезагрузки) и запущен, оба условия отдельно
  systemctl is-enabled --quiet "$1" || fail "$1 не включен (автозапуск после перезагрузки не настроен)"
  systemctl is-active --quiet "$1" || fail "$1 не запущен"
}
if (( notify_keep_off )); then
  log "echo-notify.timer выключен владельцем: не включаю (автоматический режим); включить: systemctl enable --now echo-notify.timer"
  notifymsg="таймер echo-notify выключен владельцем и не тронут"
else
  systemctl enable --now echo-notify.timer || fail "не удалось включить echo-notify.timer"
  systemctl restart echo-notify.timer || fail "не удалось перезапустить echo-notify.timer"  # всегда: повтор после сбоя применяет текущие unit-файлы
  check_timer echo-notify.timer
  notifymsg="таймер echo-notify включен"
fi
# Сторож служб (Issue #628): как у остальных таймеров, сбой включения останавливает запуск (иначе следующее обновление
# приняло бы невключенный таймер за выключенный владельцем и не включило бы его никогда).
if (( watch_keep_off )); then
  watchmsg="таймер echo-watch выключен владельцем и не тронут"; log "$watchmsg"
else
  systemctl enable --now echo-watch.timer || fail "не удалось включить echo-watch.timer"
  check_timer echo-watch.timer
  watchmsg="сторож служб включен"
fi
if (( upkeep_keep_off )); then
  log "echo-upkeep.timer выключен владельцем: не включаю (автоматический режим)"
else
  systemctl enable --now echo-upkeep.timer || fail "не удалось включить echo-upkeep.timer"
  check_timer echo-upkeep.timer
fi
# Очистка заявок по сроку хранения (Issue #202): включается всегда; автоматика не включает ее повторно, если владелец выключил таймер.
if (( audit_keep_off )); then
  log "echo-audit-retention.timer выключен владельцем: не включаю (автоматический режим)"
  auditmsg="таймер echo-audit-retention выключен владельцем и не тронут"
else
  systemctl enable --now echo-audit-retention.timer || fail "не удалось включить echo-audit-retention.timer"
  check_timer echo-audit-retention.timer
  auditmsg="таймер echo-audit-retention включен"
fi
if (( probe_keep_off )); then
  log "echo-ai-probe.timer выключен владельцем: не включаю (автоматический режим)"
else
  systemctl enable --now echo-ai-probe.timer || fail "не удалось включить echo-ai-probe.timer"
  check_timer echo-ai-probe.timer
fi
# Счет роботов нейросетей (Issue #611): постоянная служба; перезапуск применяет текущий unit-файл. Служба не нужна для
# работы сайтов: ее сбой не останавливает запуск, только пишется в итог (адрес держит сокет, визиты не считаются).
if ! systemctl enable echo-ai-bots.service || [[ "$(systemctl is-enabled echo-ai-bots.service 2>/dev/null)" != enabled ]]; then
  aibotsmsg="служба echo-ai-bots НЕ включена (systemctl enable не удался или служба не enabled, нужен агент)"; log "ВНИМАНИЕ: $aibotsmsg"
elif ! systemctl restart echo-ai-bots.service || ! sleep 2 || ! systemctl is-active --quiet echo-ai-bots.service; then
  aibotsmsg="служба echo-ai-bots НЕ работает (journalctl -u echo-ai-bots), нужен агент; адрес держит сокет"; log "ВНИМАНИЕ: $aibotsmsg"
elif [[ -e /etc/echo/ai-bots.off ]]; then
  aibotsmsg="счет роботов выключен владельцем (/etc/echo/ai-bots.off), сокет держит адрес"
elif [[ ! -e /var/lib/echo/api-enabled || ! -e /opt/echo/current/api ]]; then
  aibotsmsg="служба echo-ai-bots ждет выката API (сокет держит адрес)"
else
  aibotsmsg="служба echo-ai-bots работает"
fi
# Подтвержденная отметка pending заменяется на done до всего остального: следующие запуски (в том числе откаченные) ее уже не пересматривают.
if (( th_promote )); then th_mark_write "done" || fail "не удалось записать отметку $th_mark"; fi
if (( th_drop && !th )); then rm -f -- "$th_mark" || fail "не удалось удалить отметку $th_mark"; log "$th_note"; fi
if (( th )); then
  systemctl enable --now echo-token-health.timer || fail "не удалось включить echo-token-health.timer"
  check_timer echo-token-health.timer
  th_mark_write "done" || fail "не удалось записать отметку $th_mark"
  thmsg="echo-token-health.timer включен"
elif (( th_auto )); then
  log "echo-token-health.timer: однократное включение автоматикой (Issue #511)"
  systemctl enable --now echo-token-health.timer || fail "не удалось включить echo-token-health.timer"
  check_timer echo-token-health.timer
  th_mark_write "pending=$fs_commit" || fail "не удалось записать отметку $th_mark"  # только после успешного включения
  thmsg="echo-token-health.timer включен автоматикой (однократно)"
elif (( fs )); then
  thmsg="${th_note:-echo-token-health.timer не тронут}"
else
  thmsg="echo-token-health.timer установлен, но не включен (параметр --enable-token-health)"
fi
if (( pb )); then
  [[ -f /etc/echo/publisher.env && ! -L /etc/echo/publisher.env ]] || fail "нет /etc/echo/publisher.env: сначала действие publisher-init в «Запуск API» (echo-ctl publisher-init)"
  systemctl enable --now echo-publisher.timer || fail "не удалось включить echo-publisher.timer"
  check_timer echo-publisher.timer
fi
systemctl is-active --quiet caddy.service || fail "caddy не работает"
live_ok || fail "сайты не отвечают по HTTPS в конце запуска: нужен агент"
# Отметка примененного коммита для запрета отката версии (приемка PR 223, Р4): ручной запуск тоже ее продвигает,
# иначе первое автообновление приняло бы любой подписанный коммит main, в том числе старый. В автоматическом режиме ее пишет echo-sysupdate.
if (( !fs )) && [[ -f "$src/BUILD" ]]; then
  b_commit=$(sed -n 's/^commit=\([0-9a-f]\{40\}\)$/\1/p' "$src/BUILD"); b_time=$(sed -n 's/^commit_time=\([0-9]\{1,12\}\)$/\1/p' "$src/BUILD")
  last_time=$(sed -n 's/^commit_time=\([0-9]*\)$/\1/p' /var/lib/echo-sysupdate/applied 2>/dev/null || true)
  if [[ -n "$b_commit" && -n "$b_time" ]] && (( b_time > ${last_time:-0} )); then
    install -d -m 0700 -o root -g root /var/lib/echo-sysupdate
    printf 'commit=%s\ncommit_time=%s\nrun_id=manual\nat=%s\n' "$b_commit" "$b_time" "$(date -u +%FT%TZ)" > /var/lib/echo-sysupdate/applied.tmp
    mv -fT /var/lib/echo-sysupdate/applied.tmp /var/lib/echo-sysupdate/applied
    log "отметка примененного коммита: $b_commit (ручной запуск)"
  fi
fi
if (( ci )) && [[ -e $interrupted ]]; then rm -f -- "$interrupted"; log "отметка прерванного автообновления снята (--clear-interrupted)"; fi
rmdir "$bk" 2>/dev/null || true  # пустой каталог копий (ничего не менялось) не копим
if systemctl is-active --quiet echo-api.service; then apimsg="echo-api active"; else apimsg="echo-api НЕ active (если его останавливали вручную, это ожидаемо; иначе нужен агент)"; log "ВНИМАНИЕ: $apimsg"; fi
if (( pb )); then pbmsg="echo-publisher.timer включен"
elif systemctl is-enabled --quiet echo-publisher.timer 2>/dev/null; then pbmsg="echo-publisher.timer включен (ранее: --enable-publisher или echo-ctl publisher-enable, решение 963), этот запуск его не менял"
else pbmsg="echo-publisher.timer установлен, но не включен (параметр --enable-publisher или echo-ctl publisher-enable, решения 98 и 963)"; fi
log "Готово. Службы: caddy active, $apimsg, $notifymsg, $watchmsg, $auditmsg, $aibotsmsg, $thmsg, $pbmsg. Системные обновления: echo-sysupdate установлен, дальше workflow «Системные обновления сервера» без консоли. Дальше: агент запускает «Запуск API» -> status и sync-env, владелец жмет Start у бота и вводит токен в «Админка -> Telegram-бот»."
