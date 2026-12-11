#!/usr/bin/env bash
# Issue 226: снимок статей релиза для echo-ctl content-import (snapshot_content). Нужен root (chown).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"
die() { echo "die: $*" >&2; exit 1; }
log() { echo "log: $*" >&2; }
CONTENT_USER=echo-content
STATE=$T/state
created_user=0
if ! id -u echo-content >/dev/null 2>&1; then   # на сервере его создает root-apply.sh; на runner создаем так же и убираем после
  useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin echo-content; created_user=1
fi
trap 'rm -rf "$T"; [[ $created_user -eq 0 ]] || userdel echo-content 2>/dev/null || true' EXIT
for fn in check_content_tree content_user marker_file marker_sha marker_write; do eval "$(sed -n "/^$fn() {/,/^}/p" "$here/echo-ctl")"; done
eval "$(sed -n '/^snapshot_content() {/,/^}/p' "$here/echo-ctl")"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
mk() {  # mk NAME: каталог content с нормальной статьей и вариантом
  local d=$T/$1/content/kuhni/2026-12; mkdir -p "$d/channels"
  printf -- '---\ntitle: x\n---\nтекст\n' > "$d/01-kak-vybrat.md"; printf -- '---\narticle: 01-kak-vybrat\n---\nx\n' > "$d/channels/01-kak-vybrat.tg.md"
}
ok()  { (snapshot_content "$T/$1/content" "$T/out-$1") >/dev/null 2>"$T/err" || { cat "$T/err" >&2; fail "$2"; }; }
bad() { (snapshot_content "$T/$1/content" "$T/out-$1") >/dev/null 2>&1 && fail "$2" || true; }
mk good;   ok good "нормальный каталог отвергнут"
[[ "$(stat -c %U "$T/out-good/kuhni/2026-12/01-kak-vybrat.md")" == root ]] || fail "снимок не принадлежит root"
[[ -f $T/out-good/kuhni/2026-12/channels/01-kak-vybrat.tg.md ]] || fail "вариант не скопирован"
# ссылка с именем *.md: tar либо кладет ее в снимок обычным файлом с текстом пути (так делает GNU tar для ссылок наружу), либо
# проверка снимка ее отвергает; содержимое файла, на который она указывает, в снимок попасть не должно, ссылок в снимке нет
mk link;   ln -s /etc/hostname "$T/link/content/kuhni/2026-12/02-x.md"
# успешный снимок не должен содержать ссылок и содержимого файла, на который она указывала (при отказе промежуточный каталог
# остается закрытым для всех, кроме nobody и root, его удаляет trap echo-ctl вместе с рабочим каталогом)
if (snapshot_content "$T/link/content" "$T/out-link") >/dev/null 2>&1; then
  [[ -z "$(find "$T/out-link" -type l -print 2>/dev/null)" ]] || fail "ссылка попала в принятый снимок"
  if [[ -e $T/out-link/kuhni/2026-12/02-x.md ]]; then
    ! cmp -s /etc/hostname "$T/out-link/kuhni/2026-12/02-x.md" || fail "содержимое /etc/hostname попало в снимок по ссылке"
  fi
else
  [[ ! -e $T/out-link ]] || fail "после отказа появился каталог снимка"
  [[ "$(stat -c %a "$T/out-link.hold")" == 700 ]] || fail "после отказа рабочий каталог открыт для чтения"
fi
mk dlink;  ln -s /etc "$T/dlink/content/kuhni/2026-12/channels2";                      bad dlink "ссылка на каталог принята"
mk clink;  ln -s /etc "$T/clink/content/drugoy";                                        bad clink "ссылка вместо клиента принята"
mk sh;     : > "$T/sh/content/kuhni/2026-12/run.sh";                                    bad sh "файл не .md принят"
mk depth;  : > "$T/depth/content/kuhni/01-x.md";                                        bad depth "файл вне месяца принят"
mk deep;   mkdir -p "$T/deep/content/kuhni/2026-12/a/b"; : > "$T/deep/content/kuhni/2026-12/a/b/x.md"; bad deep "лишняя вложенность принята"
mk upper;  mkdir -p "$T/upper/content/Kuhni/2026-12"; : > "$T/upper/content/Kuhni/2026-12/01-x.md"; bad upper "имя клиента с заглавной принято"
mk month;  mkdir -p "$T/month/content/kuhni/dec"; : > "$T/month/content/kuhni/dec/01-x.md"; bad month "каталог не ГГГГ-ММ принят"
mk name;   : > "$T/name/content/kuhni/2026-12/bad name.md";                              bad name "пробел в имени файла принят"
mk fifo;   mkfifo "$T/fifo/content/kuhni/2026-12/f.md";                                  bad fifo "fifo принят"
mk big;    head -c 1100000 /dev/zero > "$T/big/content/kuhni/2026-12/big.md";            bad big "файл больше 1 МБ принят"
mkdir -p "$T/nocontent"; bad nocontent "отсутствие content принято"
mk top;    : > "$T/top/content/readme.md";                                              bad top "файл в корне content принят"
mk hard;   ln "$T/hard/content/kuhni/2026-12/01-kak-vybrat.md" "$T/hard/content/kuhni/2026-12/02-hard.md"; bad hard "жесткая ссылка принята"
mk total;  for i in $(seq 1 60); do head -c 1000000 /dev/zero > "$T/total/content/kuhni/2026-12/$(printf '%02d' "$i")-x.md"; done; bad total "больше 50 МБ принято"
# Подмена content ссылкой на каталог root (приемка PR 248, Б1): секрет root не должен попасть в снимок ни при каких условиях
mkdir -m 0700 "$T/secret"; printf 'TOKEN_ENC_KEY=секрет\n' > "$T/secret/api.env"; chmod 600 "$T/secret/api.env"; mkdir -p "$T/secret/2026-12"
mkdir -p "$T/swap"; mk swap; mv "$T/swap/content" "$T/swap/real"; ln -s "$T/secret" "$T/swap/content"
(snapshot_content "$T/swap/content" "$T/out-swap") >/dev/null 2>&1 && fail "ссылка на каталог root принята"
[[ -z "$(find "$T" -path "$T/secret" -prune -o -name api.env -print 2>/dev/null)" ]] || fail "секрет root попал в снимок (ссылка)"
# гонка: content быстро переставляется между настоящим каталогом и ссылкой на каталог root, снимок вызывается много раз
mk race; mv "$T/race/content" "$T/race/real"
( while [[ ! -e $T/stop ]]; do ln -sfn "$T/race/real" "$T/race/content"; ln -sfn "$T/secret" "$T/race/content"; done ) &
swapper=$!
for i in $(seq 1 40); do
  (snapshot_content "$T/race/content" "$T/out-race-$i") >/dev/null 2>&1 || true
  [[ -z "$(find "$T/out-race-$i" -name api.env -print 2>/dev/null)" ]] || { touch "$T/stop"; wait "$swapper" 2>/dev/null || true; fail "секрет root попал в снимок (гонка, попытка $i)"; }
  if [[ -d $T/out-race-$i ]]; then [[ "$(stat -c %U "$T/out-race-$i")" == root || ! -e $T/out-race-$i/kuhni ]] || true; fi
done
touch "$T/stop"; wait "$swapper" 2>/dev/null || true
# снимок после проверки принадлежит root, читается всеми, файлы 0644, каталоги 0755
[[ "$(stat -c '%a %U' "$T/out-good")" == "755 root" ]] || fail "права каталога снимка: $(stat -c '%a %U' "$T/out-good")"
[[ "$(stat -c '%a %U' "$T/out-good/kuhni/2026-12/01-kak-vybrat.md")" == "644 root" ]] || fail "права файла снимка"
# шаблон имен deploy.yml и echo-ctl одинаковый: подходящие под find -regex файлы проходят проверку снимка
mk same; mkdir -p "$T/same/content/kuhni/2026-12"; : > "$T/same/content/kuhni/2026-12/02-a_b.c-1.md"
n=$(find "$T/same/content" -type f -regextype posix-extended -regex '.*/content/[a-z0-9][a-z0-9-]{0,63}/[0-9]{4}-[0-9]{2}(/channels)?/[A-Za-z0-9._-]{1,150}\.md' | wc -l)
[[ $n -eq 3 ]] || fail "find -regex не нашел три файла: $n"
ok same "файл с точкой и подчеркиванием отвергнут"
echo "echo-ctl content: все проверки прошли"

# ---- Issue 252: отдельный пользователь копирования и отметка импорта ----
[[ "$(content_user)" == echo-content ]] || fail "копирование не от echo-content"
[[ "$(id -Gn echo-content)" == echo-content ]] || fail "у echo-content посторонние группы: $(id -Gn echo-content)"
[[ "$(getent passwd echo-content | cut -d: -f7)" == /usr/sbin/nologin ]] || fail "у echo-content есть оболочка для входа"
[[ "$(id -u echo-content)" -lt 1000 ]] || fail "echo-content не системная учетная запись"
# нет прав записи вне своего закрытого каталога, нет чтения закрытого каталога root
mkdir -m 0700 "$T/rootonly"; : > "$T/rootonly/f"
! runuser -u echo-content -- test -r "$T/rootonly/f" || fail "echo-content читает закрытый каталог root"
! runuser -u echo-content -- touch "$T/state-leak" 2>/dev/null || fail "echo-content пишет в каталог $T"
! runuser -u echo-content -- sh -c "echo x > '$T/out-good/kuhni/2026-12/01-kak-vybrat.md'" 2>/dev/null || fail "echo-content переписывает принятый снимок"
# файлы снимка создает echo-content, но принадлежат root уже после копирования (проверено выше), владелец закрытого каталога
mk own; (snapshot_content "$T/own/content" "$T/out-own") >/dev/null 2>&1 || fail "снимок от echo-content не создан"
[[ "$(stat -c %U "$T/out-own/kuhni/2026-12/01-kak-vybrat.md")" == root ]] || fail "снимок от echo-content не перешел root"
# нет пользователя: прежний nobody с предупреждением, импорт не останавливается
(export CONTENT_USER=echo-content-absent; [[ "$(content_user 2>/dev/null)" == nobody ]]) || fail "без echo-content нет возврата к nobody"
# отметка
[[ -z "$(marker_sha)" ]] || fail "отметка есть до первого импорта"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40})
marker_write "$A"; [[ "$(marker_sha)" == "$A" ]] || fail "отметка не записана"
[[ "$(stat -c '%U %a' "$STATE/content-imported")" == "root 644" ]] || fail "права отметки: $(stat -c '%U %a' "$STATE/content-imported")"
[[ "$(stat -c '%U %a' "$STATE")" == "root 755" ]] || fail "права каталога состояния"
marker_write "$B"; [[ "$(marker_sha)" == "$B" ]] || fail "отметка не обновлена"
[[ -z "$(find "$STATE" -name '.marker.*')" ]] || fail "остался временный файл отметки"
# подделка: неверный формат, ссылка, чужой владелец не считаются отметкой
printf 'sha=%s at=2026\nlevo\n' "$A" > "$STATE/content-imported"; [[ "$(marker_sha)" == "$A" ]] || fail "первая строка с лишним хвостом должна читаться"
printf 'sha=zzz at=2026-12-11T00:00:00Z\n' > "$STATE/content-imported"; [[ -z "$(marker_sha)" ]] || fail "неверный формат принят"
rm -f "$STATE/content-imported"; printf 'sha=%s at=2026-12-11T00:00:00Z\n' "$A" > "$T/fake"; ln -s "$T/fake" "$STATE/content-imported"
[[ -z "$(marker_sha)" ]] || fail "ссылка принята как отметка"
marker_write "$B"; [[ ! -L "$STATE/content-imported" && "$(marker_sha)" == "$B" ]] || fail "ссылка не заменена обычным файлом"
printf 'sha=%s at=2026-12-11T00:00:00Z\n' "$A" > "$STATE/content-imported"; chown 12345:12345 "$STATE/content-imported"
[[ -z "$(marker_sha)" ]] || fail "отметка чужого владельца принята"
# echo-deploy не пишет в каталог состояния
id echo-deploy >/dev/null 2>&1 && { ! runuser -u echo-deploy -- touch "$STATE/x" 2>/dev/null || fail "echo-deploy пишет в каталог состояния"; }
echo "OK: пользователь копирования и отметка импорта"
