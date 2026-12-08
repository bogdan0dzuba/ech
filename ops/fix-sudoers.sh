#!/usr/bin/env bash
# Исправление sudoers для echo-deploy (малый скрипт, не повторяет bootstrap).
# Трогает только /etc/sudoers.d/echo-deploy. SSH, брандмауэр, Caddy, базу не меняет.
# Порядок: проверка нового файла -> копия старого -> атомарная замена -> проверка поведения -> откат при ошибке.
set -Eeuo pipefail
umask 077
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin
fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }

[[ $(id -u) -eq 0 ]] || fail "нужен root"
src=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sudoers-echo-deploy
[[ -f "$src" ]] || fail "рядом нет sudoers-echo-deploy"
id echo-deploy >/dev/null 2>&1 || fail "нет пользователя echo-deploy"
switch=/opt/echo/bin/deploy-switch
[[ -f "$switch" && ! -L "$switch" && $(stat -c '%u:%g' "$switch") == 0:0 ]] || fail "нет root-скрипта $switch (сначала bootstrap)"
target=/etc/sudoers.d/echo-deploy
[[ ! -L "$target" ]] || fail "$target симлинк"

# 1. Проверка нового файла до любой замены (обычный visudo и sudo-rs понимают этот синтаксис).
tmp=$(mktemp "/etc/sudoers.d/.echo-deploy.XXXXXX")   # точка в имени: sudo пропускает такие файлы
backup=""
cleanup() { rm -f -- "$tmp"; }
trap cleanup EXIT
install -m 0440 -o root -g root "$src" "$tmp"
visudo -cf "$tmp" >/dev/null || fail "новый файл не прошел visudo -cf; ничего не изменено"

if [[ -f "$target" ]] && cmp -s "$src" "$target"; then
  log "Файл уже актуален."
else
  # 2. Резервная копия вне /etc/sudoers.d.
  if [[ -f "$target" ]]; then
    install -d -m 0700 -o root -g root /var/backups/echo
    backup=/var/backups/echo/sudoers-echo-deploy.$(date -u +%Y%m%dT%H%M%SZ)
    cp -p -- "$target" "$backup"
    log "Копия старого файла: $backup"
  fi
  # 3. Атомарная замена.
  mv -T -- "$tmp" "$target"
fi

rollback() {
  log "Откатываю sudoers."
  if [[ -n "$backup" ]]; then cp -p -- "$backup" "$target"; else rm -f -- "$target"; fi
  visudo -c >/dev/null || log "ВНИМАНИЕ: после отката visudo -c не прошел, проверить вручную"
}
trap 'rollback; cleanup; fail "проверка поведения не прошла, возврат к прежнему файлу"' ERR

# 4. Проверки: весь sudoers цел, echo-deploy получает ровно нужное и ничего лишнего.
visudo -c >/dev/null
runuser -u echo-deploy -- sudo -n "$switch" status >/dev/null
if runuser -u echo-deploy -- sudo -n /usr/bin/id >/dev/null 2>&1; then false; fi
if runuser -u echo-deploy -- sudo -n "$switch" switch ../../etc >/dev/null 2>&1; then false; fi
trap - ERR
log "Готово: echo-deploy может запускать только deploy-switch (команды проверяет скрипт), restart/status служб echo-api и echo-publisher."
