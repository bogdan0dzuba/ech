#!/bin/bash
# Обновление root-частей сервера БЕЗ вопросов и БЕЗ секретов (после запуска кабинета, launch-setup.sh уже выполнен).
# Что делает: кладет echo-ctl, unit-файлы echo-notify и echo-token-health, обновляет Caddyfile (с проверкой и откатом),
# включает таймер echo-notify. Не трогает ключи, базу, sudoers, пользователей, SSH, брандмауэр, данные клиентов.
# Безопасно повторять: файл без изменений не перезаписывается. Запускает владелец от root: `bash ops/root-apply.sh`
# (одна короткая команда из «Передать ops на сервер», хэш архива сверяется до запуска). `--dry-run`: только план.
# `--enable-token-health`: дополнительно включить таймер проверки токенов Яндекса (по умолчанию он только устанавливается).
set +x
set -Eeuo pipefail
umask 022
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin

fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
bk=''
trap 'printf "Остановлено на строке %s.%s Можно запустить снова.\n" "$LINENO" "${bk:+ Прежние файлы лежат в $bk.}" >&2' ERR

dry=0 th=0
for a in "$@"; do
  case "$a" in
    --dry-run) dry=1 ;;
    --enable-token-health) th=1 ;;
    *) fail "неизвестный параметр" ;;
  esac
done
[[ $# -le 2 ]] || fail "лишние параметры"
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
units=(echo-notify.service echo-notify.timer echo-token-health.service echo-token-health.timer)
for f in echo-ctl Caddyfile; do [[ -f "$src/$f" && ! -L "$src/$f" ]] || fail "рядом нет $f (нужен весь каталог ops)"; done
for f in "${units[@]}"; do [[ -f "$src/systemd/$f" && ! -L "$src/systemd/$f" ]] || fail "рядом нет systemd/$f"; done
bash -n "$src/echo-ctl"
command -v caddy >/dev/null || fail "нет caddy"
command -v curl >/dev/null || fail "нет curl"
caddy validate --config "$src/Caddyfile" --adapter caddyfile >/dev/null 2>&1 || fail "Caddyfile из архива не прошел проверку caddy validate"
caddyfile=/etc/caddy/Caddyfile
[[ -f "$caddyfile" && ! -L "$caddyfile" ]] || fail "нет $caddyfile или это симлинк"
grep -q 'echo-managed\|Управляется ops/bootstrap.sh' "$caddyfile" || fail "в $caddyfile чужая конфигурация: требуется проверка владельцем"

if (( dry )); then
  cat <<'PLAN'
План (изменения не выполняются):
- Копия прежних файлов в /var/backups/echo-root-apply/<время>.
- /opt/echo/bin/echo-ctl, unit-файлы echo-notify и echo-token-health в /etc/systemd/system (только если отличаются).
- /etc/caddy/Caddyfile из архива после проверки caddy validate; reload; при ошибке прежний Caddyfile возвращается.
- systemctl daemon-reload, включение echo-notify.timer (сводки в Telegram; без токена бота ничего не отправляют).
- echo-token-health.{service,timer} кладутся; таймер включается только с параметром --enable-token-health (решение 57).
- Если нет каталога /var/lib/echo-blogs (блоги клиентов), он создается: echo-deploy:echo, 2755.
PLAN
  if [[ -d /var/lib/echo-blogs && ! -L /var/lib/echo-blogs ]]; then log "каталог блогов: $(stat -c '%U:%G %a' /var/lib/echo-blogs) (нужно echo-deploy:echo 2755; иное остановит запуск, права молча не меняются)"; elif [[ -e /var/lib/echo-blogs || -L /var/lib/echo-blogs ]]; then log "ВНИМАНИЕ: /var/lib/echo-blogs не каталог или симлинк: запуск остановится"; else log "каталог блогов будет создан"; fi
  if cmp -s "$src/echo-ctl" /opt/echo/bin/echo-ctl; then log "без изменений: echo-ctl"; else log "изменится: echo-ctl"; fi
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
bk=/var/backups/echo-root-apply/$(date -u +%Y%m%dT%H%M%SZ)
install -d -m 0700 -o root -g root "$bk"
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

changed=0
put() {  # put ИСТОЧНИК НАЗНАЧЕНИЕ РЕЖИМ
  local from=$1 dest=$2 mode=$3
  [[ ! -L "$dest" ]] || fail "симлинк: $dest"
  if [[ -f "$dest" ]] && cmp -s "$from" "$dest"; then
    chown root:root "$dest"; chmod "$mode" "$dest"
    log "без изменений: $dest"; return 0
  fi
  backup "$dest"
  atomic_install "$from" "$dest" "$mode" || fail "не удалось записать $dest (проверьте место: df -h); этот файл остался прежним, копия в $bk"
  log "обновлен: $dest"; changed=1
}

log "1/4. echo-ctl"
put "$src/echo-ctl" /opt/echo/bin/echo-ctl 0755
restore_ctl() {
  if [[ -s "$bk/echo-ctl" ]]; then atomic_install "$bk/echo-ctl" /opt/echo/bin/echo-ctl 0755 || fail "прежний echo-ctl не возвращен (копия $bk/echo-ctl): нужен агент"; log "Прежний echo-ctl возвращен"
  else log "echo-ctl в этом запуске не менялся (копии нет): проверьте правило sudo и сам файл"; fi
}
if ! runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl status >/dev/null 2>&1; then
  restore_ctl; fail "новый echo-ctl не отвечает на status для echo-deploy (правило sudo или сам скрипт); смотрите строку выше о возврате прежнего"
fi
if runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl nonsense >/dev/null 2>&1; then restore_ctl; fail "echo-ctl принял неизвестную команду; смотрите строку выше о возврате прежнего"; fi

log "2/4. Unit-файлы"
for f in "${units[@]}"; do put "$src/systemd/$f" "/etc/systemd/system/$f" 0644; done
systemctl daemon-reload

log "3/4. Каталог блогов клиентов и Caddyfile (проверка, reload, откат)"
if [[ -e /var/lib/echo-blogs || -L /var/lib/echo-blogs ]]; then
  [[ -d /var/lib/echo-blogs && ! -L /var/lib/echo-blogs ]] || fail "/var/lib/echo-blogs не каталог или симлинк"
  got=$(stat -c '%U:%G %a' /var/lib/echo-blogs)
  [[ "$got" == "echo-deploy:echo 2755" ]] || fail "/var/lib/echo-blogs: владелец и права $got, нужны echo-deploy:echo 2755. Скрипт права не меняет молча: проверьте, зачем они изменены, и исправьте вручную (chown echo-deploy:echo /var/lib/echo-blogs && chmod 2755 /var/lib/echo-blogs), затем запустите снова"
  log "без изменений: /var/lib/echo-blogs ($got)"
else
  install -d -m 2755 -o echo-deploy -g echo /var/lib/echo-blogs
  log "создан: /var/lib/echo-blogs (echo-deploy:echo, 2755)"
fi
if cmp -s "$src/Caddyfile" "$caddyfile"; then
  log "без изменений: $caddyfile"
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
  log "обновлен: $caddyfile, caddy перезагружен"
fi

log "4/4. Таймер echo-notify"
check_timer() {  # включен (автозапуск после перезагрузки) и запущен, оба условия отдельно
  systemctl is-enabled --quiet "$1" || fail "$1 не включен (автозапуск после перезагрузки не настроен)"
  systemctl is-active --quiet "$1" || fail "$1 не запущен"
}
systemctl enable --now echo-notify.timer || fail "не удалось включить echo-notify.timer"
if (( changed )); then systemctl restart echo-notify.timer || fail "не удалось перезапустить echo-notify.timer"; fi
check_timer echo-notify.timer
if (( th )); then
  systemctl enable --now echo-token-health.timer || fail "не удалось включить echo-token-health.timer"
  check_timer echo-token-health.timer
fi
systemctl is-active --quiet caddy.service || fail "caddy не работает"
if systemctl is-active --quiet echo-api.service; then apimsg="echo-api active"; else apimsg="echo-api НЕ active (если его останавливали вручную, это ожидаемо; иначе нужен агент)"; log "ВНИМАНИЕ: $apimsg"; fi
if (( th )); then thmsg="echo-token-health.timer включен"; else thmsg="echo-token-health.timer установлен, но не включен (параметр --enable-token-health)"; fi
log "Готово. Службы: caddy active, $apimsg, таймер echo-notify включен, $thmsg. Дальше: агент запускает «Запуск API» -> status и sync-env, владелец жмет Start у бота и вводит токен в «Админка -> Telegram-бот»."
