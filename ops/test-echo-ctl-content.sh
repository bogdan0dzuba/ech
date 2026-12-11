#!/usr/bin/env bash
# Issue 226: снимок статей релиза для echo-ctl content-import (snapshot_content). Нужен root (chown).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
die() { echo "die: $*" >&2; exit 1; }
eval "$(sed -n '/^check_content_tree() {/,/^}/p' "$here/echo-ctl")"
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
mk link;   ln -s /etc/hostname "$T/link/content/kuhni/2026-12/02-x.md";               bad link "ссылка на файл принята"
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
# файл, появившийся после первой проверки источника, не попадает в снимок (проверка и копирование в одной функции)
mk late; check_content_tree "$T/late/content"; : > "$T/late/content/kuhni/2026-12/evil name.md"; bad late "подмена источника принята"
# шаблон имен deploy.yml и echo-ctl одинаковый: подходящие под find -regex файлы проходят проверку снимка
mk same; mkdir -p "$T/same/content/kuhni/2026-12"; : > "$T/same/content/kuhni/2026-12/02-a_b.c-1.md"
n=$(find "$T/same/content" -type f -regextype posix-extended -regex '.*/content/[a-z0-9][a-z0-9-]{0,63}/[0-9]{4}-[0-9]{2}(/channels)?/[A-Za-z0-9._-]{1,150}\.md' | wc -l)
[[ $n -eq 3 ]] || fail "find -regex не нашел три файла: $n"
ok same "файл с точкой и подчеркиванием отвергнут"
echo "echo-ctl content: все проверки прошли"
