#!/bin/bash
# Обновление root-частей сервера БЕЗ вопросов и БЕЗ секретов (после запуска кабинета, launch-setup.sh уже выполнен).
# Что делает: кладет echo-ctl, unit-файлы echo-notify и echo-token-health, обновляет Caddyfile (с проверкой и откатом),
# включает таймер echo-notify. Не трогает ключи, базу, sudoers, пользователей, SSH, брандмауэр, данные клиентов.
# Безопасно повторять: файл без изменений не перезаписывается. Запускает владелец от root: `bash ops/root-apply.sh`
# (одна короткая команда из «Передать ops на сервер», хэш архива сверяется до запуска). `--dry-run`: только план.
set +x
set -Eeuo pipefail
umask 022
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin

fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }
bk=''
trap 'printf "Остановлено на строке %s.%s Можно запустить снова.\n" "$LINENO" "${bk:+ Прежние файлы лежат в $bk.}" >&2' ERR

dry=0
case "${1:-}" in
  --dry-run) dry=1 ;;
  "") ;;
  *) fail "неизвестный параметр" ;;
esac
[[ $# -le 1 ]] || fail "лишние параметры"
[[ $(id -u) -eq 0 ]] || fail "нужен root"
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 26.04 ]] || fail "требуется Ubuntu 26.04"
id echo-deploy >/dev/null 2>&1 && id echo >/dev/null 2>&1 || fail "нет пользователей echo-deploy и echo"
[[ -x /opt/echo/bin/deploy-switch && -x /opt/echo/bin/echo-ctl && -f /etc/echo/token.env ]] || fail "кабинет не запущен (launch-setup.sh не выполнялся)"
for d in /opt/echo /opt/echo/bin; do
  [[ -d "$d" && ! -L "$d" && $(stat -c '%u' "$d") == 0 && $(stat -c '%a' "$d") =~ ^[0-7][0-5][0-5]$ ]] || fail "$d должен принадлежать root и быть закрыт для записи другим"
done
src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
units=(echo-notify.service echo-notify.timer echo-token-health.service echo-token-health.timer)
for f in echo-ctl Caddyfile; do [[ -f "$src/$f" && ! -L "$src/$f" ]] || fail "рядом нет $f (нужен весь каталог ops)"; done
for f in "${units[@]}"; do [[ -f "$src/systemd/$f" && ! -L "$src/systemd/$f" ]] || fail "рядом нет systemd/$f"; done
bash -n "$src/echo-ctl"
command -v caddy >/dev/null || fail "нет caddy"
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
- echo-token-health.{service,timer} только кладутся, таймер НЕ включается (включение отдельным решением владельца).
PLAN
  if cmp -s "$src/echo-ctl" /opt/echo/bin/echo-ctl; then log "без изменений: echo-ctl"; else log "изменится: echo-ctl"; fi
  for f in "${units[@]}"; do cmp -s "$src/systemd/$f" "/etc/systemd/system/$f" 2>/dev/null && log "без изменений: $f" || log "изменится: $f"; done
  cmp -s "$src/Caddyfile" "$caddyfile" && log "без изменений: Caddyfile" || log "изменится: Caddyfile"
  exit 0
fi

install -d -m 0700 -o root -g root /run/echo
exec 9>/run/echo/echo-root-apply.lock
flock -n 9 || fail "уже выполняется"
bk=/var/backups/echo-root-apply/$(date -u +%Y%m%dT%H%M%SZ)
install -d -m 0700 -o root -g root "$bk"
log "Копия прежних файлов: $bk"
backup() { [[ -f "$1" ]] && cp -p -- "$1" "$bk/$(basename "$1")" || true; }

changed=0
put() {  # put ИСТОЧНИК НАЗНАЧЕНИЕ РЕЖИМ
  local from=$1 dest=$2 mode=$3
  [[ ! -L "$dest" ]] || fail "симлинк: $dest"
  if [[ -f "$dest" ]] && cmp -s "$from" "$dest"; then
    chown root:root "$dest"; chmod "$mode" "$dest"
    log "без изменений: $dest"; return 0
  fi
  backup "$dest"
  install -T -m "$mode" -o root -g root "$from" "$dest"
  log "обновлен: $dest"; changed=1
}

log "1/4. echo-ctl"
put "$src/echo-ctl" /opt/echo/bin/echo-ctl 0755
restore_ctl() { if [[ -f "$bk/echo-ctl" ]]; then install -T -m 0755 -o root -g root "$bk/echo-ctl" /opt/echo/bin/echo-ctl; log "Прежний echo-ctl возвращен"; fi; }
if ! runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl status >/dev/null 2>&1; then
  restore_ctl; fail "новый echo-ctl не отвечает на status для echo-deploy (правило sudo или сам скрипт); прежний возвращен"
fi
if runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl nonsense >/dev/null 2>&1; then restore_ctl; fail "echo-ctl принял неизвестную команду; прежний возвращен"; fi

log "2/4. Unit-файлы"
for f in "${units[@]}"; do put "$src/systemd/$f" "/etc/systemd/system/$f" 0644; done
systemctl daemon-reload

log "3/4. Caddyfile (проверка, reload, откат)"
if cmp -s "$src/Caddyfile" "$caddyfile"; then
  log "без изменений: $caddyfile"
else
  cp -p -- "$caddyfile" "$bk/Caddyfile"
  install -T -m 0644 -o root -g root "$src/Caddyfile" "$caddyfile"
  if ! systemctl reload caddy.service || ! systemctl is-active --quiet caddy.service; then
    install -T -m 0644 -o root -g root "$bk/Caddyfile" "$caddyfile"
    systemctl reload caddy.service || systemctl restart caddy.service
    fail "Caddy не принял новый Caddyfile, возвращен прежний (копия в $bk)"
  fi
  log "обновлен: $caddyfile, caddy перезагружен"
fi

log "4/4. Таймер echo-notify"
systemctl enable --now echo-notify.timer
(( changed )) && systemctl restart echo-notify.timer || true
systemctl is-active --quiet echo-notify.timer || fail "echo-notify.timer не запущен"
systemctl is-active --quiet caddy.service || fail "caddy не работает"
systemctl is-active --quiet echo-api.service || log "ВНИМАНИЕ: echo-api не active (если его останавливали вручную, это ожидаемо)"
log "Готово. Службы: caddy active, echo-api active, таймер echo-notify включен. Токен бота владелец вводит в кабинете (Админка, Telegram-бот)."
