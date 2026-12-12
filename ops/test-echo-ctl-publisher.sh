#!/usr/bin/env bash
# Issue 95: echo-ctl publisher-init (publisher_init): секрет создается один раз, права, отказ при подмене. Нужен root (chown).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
die() { echo "die: $*" >&2; exit 1; }
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^publisher_init() {/,/^}/p' "$here/echo-ctl")"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
grp=$(id -gn)   # у проверки нет группы echo: используется группа запускающего

# 1. создание: файл, формат, права, секрет не попал в журнал
mkdir "$T/etc"; : > "$T/log"
( publisher_init "$T/etc" "$grp" ) || fail "создание не прошло"
f=$T/etc/publisher.env
grep -qE '^ECHO_MARKER_SECRET=[A-Za-z0-9_-]{43}$' "$f" || fail "неверный формат секрета"
[[ "$(wc -l < "$f")" == 1 ]] || fail "в файле больше одной строки"
[[ "$(stat -c '%U:%G %a' "$f")" == "root:$grp 640" ]] || fail "права файла: $(stat -c '%U:%G %a' "$f")"
sec=$(cut -d= -f2 "$f"); ! grep -qF "$sec" "$T/log" || fail "секрет попал в журнал"
[[ "$(find "$T/etc" -mindepth 1 | wc -l)" == 1 ]] || fail "остался временный файл"
# секрет принимается публикатором (32 байта base64url)
[[ "$(printf '%s' "$sec" | tr '_-' '/+' | base64 -d 2>/dev/null | wc -c)" == 32 ]] || fail "секрет не 32 байта"

# 2. повтор не меняет секрет
before=$(sha256sum "$f" | cut -d' ' -f1)
( publisher_init "$T/etc" "$grp" ) || fail "повтор не прошел"
[[ "$(sha256sum "$f" | cut -d' ' -f1)" == "$before" ]] || fail "повтор изменил секрет"

# 3. права исправляются, содержимое нет
chmod 0600 "$f"; ( publisher_init "$T/etc" "$grp" ) || fail "исправление прав"
[[ "$(stat -c %a "$f")" == 640 && "$(sha256sum "$f" | cut -d' ' -f1)" == "$before" ]] || fail "права не исправлены или секрет изменен"

# 4. испорченный файл не перезаписывается
echo 'ECHO_MARKER_SECRET=коротко' > "$f"
( publisher_init "$T/etc" "$grp" ) >/dev/null 2>&1 && fail "испорченный файл принят" || true
grep -q 'коротко' "$f" || fail "испорченный файл перезаписан"

# 5. симлинк вместо файла отвергается, цель не меняется
rm "$f"; echo цель > "$T/target"; ln -s "$T/target" "$f"
( publisher_init "$T/etc" "$grp" ) >/dev/null 2>&1 && fail "симлинк принят" || true
[[ "$(cat "$T/target")" == цель ]] || fail "цель симлинка изменена"
# 6. лишняя строка после верной (systemd возьмет последнюю): файл отвергается
rm -f "$f"; printf 'ECHO_MARKER_SECRET=%s\nECHO_MARKER_SECRET=short\n' "$sec" > "$f"; chmod 640 "$f"
( publisher_init "$T/etc" "$grp" ) >/dev/null 2>&1 && fail "файл с лишней строкой принят" || true

# 7. сбой при записи (нет такой группы): временный файл с секретом не остается, publisher.env не создан
rm -f "$f"
( publisher_init "$T/etc" "нет_такой_группы_$$" ) >/dev/null 2>&1 && fail "создание с неверной группой прошло" || true
[[ ! -e "$f" ]] || fail "publisher.env создан при сбое"
[[ "$(find "$T/etc" -mindepth 1 | wc -l)" == 0 ]] || fail "после сбоя остался временный файл: $(ls -A "$T/etc")"
echo "OK: publisher-init"
