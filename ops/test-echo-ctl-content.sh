#!/usr/bin/env bash
# Issue 226: снимок статей релиза для echo-ctl content-import (snapshot_content). Нужен root (chown).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"
die() { echo "die: $*" >&2; exit 1; }
log() { echo "log: $*" >&2; }
STATE=$T/state
trap 'rm -rf "$T"' EXIT
CONTENT_ID=$(sed -n 's/^CONTENT_ID=\([0-9]*\).*/\1/p' "$here/echo-ctl")
[[ "$CONTENT_ID" =~ ^[0-9]+$ ]] || { echo "в echo-ctl нет CONTENT_ID"; exit 1; }
# файлы диапазонов в тесте свои (на машине могут быть настоящие /etc/subuid и /etc/subgid); по умолчанию их нет
SUBUID_FILE=$T/no-subuid; SUBGID_FILE=$T/no-subgid; NSSWITCH_FILE=$T/no-nsswitch
[[ "$(sed -n 's/^SUBUID_FILE=//p;s/^SUBGID_FILE=//p;s/^NSSWITCH_FILE=//p' "$here/echo-ctl" | tr '\n' ' ')" == "/etc/subuid /etc/subgid /etc/nsswitch.conf " ]] || { echo "в echo-ctl SUBUID_FILE и SUBGID_FILE не /etc/subuid и /etc/subgid"; exit 1; }
for fn in check_content_tree id_taken subid_taken subid_files_only content_resolves content_id as_content db_url run_py_as_echo live_content_procs kill_content_procs marker_file marker_sha marker_write; do eval "$(sed -n "/^$fn() {/,/^}/p" "$here/echo-ctl")"; done
eval "$(sed -n '/^snapshot_content() {/,/^}/p' "$here/echo-ctl")"
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
mk() {  # mk NAME: каталог content с нормальной статьей и вариантом
  local d=$T/$1/content/kuhni/2026-12; mkdir -p "$d/channels"
  printf -- '---\ntitle: x\n---\nтекст\n' > "$d/01-kak-vybrat.md"; printf -- '---\narticle: 01-kak-vybrat\n---\nx\n' > "$d/channels/01-kak-vybrat.tg.md"
}
# install из uutils 0.8.0 (выпуск Ubuntu 26.04; в 0.10.0 исправлено) не принимает номер без учетной записи (Issue 1459): на такой вызов здесь тоже отказ
install() {
  if [[ " $* " =~ \ -[og]\ [0-9]+\  ]]; then echo "install: invalid user" >&2; return 1; fi
  command install "$@"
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

# ---- Issue 252: копирование под числовым идентификатором без учетной записи и отметка импорта ----
! id_taken "$CONTENT_ID" || fail "идентификатор $CONTENT_ID занят на этой машине"
[[ "$(content_id)" == "$CONTENT_ID" ]] || fail "content_id не вернул идентификатор"
for f in /etc/passwd /etc/group /etc/shadow; do cp "$f" "$T/inv-$(basename "$f")"; done
mk own; (snapshot_content "$T/own/content" "$T/out-own") >/dev/null 2>&1 || fail "снимок под числовым идентификатором не создан"
[[ "$(stat -c %U "$T/out-own/kuhni/2026-12/01-kak-vybrat.md")" == root ]] || fail "снимок не перешел root"
for f in passwd group shadow; do cmp -s "/etc/$f" "$T/inv-$f" || fail "копирование изменило /etc/$f (учетные записи менять нельзя, решение 62)"; done
# идентификатор без групп и без привилегий; нет чтения закрытого каталога root и записи вне своего каталога
[[ "$(as_content id -G)" == "$CONTENT_ID" ]] || fail "у идентификатора посторонние группы: $(as_content id -G)"
[[ "$(as_content id -u)" == "$CONTENT_ID" ]] || fail "uid не тот"
mkdir -m 0700 "$T/rootonly"; : > "$T/rootonly/f"
! as_content test -r "$T/rootonly/f" || fail "идентификатор читает закрытый каталог root"
! as_content touch "$T/leak" 2>/dev/null || fail "идентификатор пишет в каталог $T"
! as_content sh -c "echo x > '$T/out-good/kuhni/2026-12/01-kak-vybrat.md'" 2>/dev/null || fail "идентификатор переписывает принятый снимок"
# занятый идентификатор останавливает копирование
# занятый номер или ИМЯ-число (запись «58420» с другим uid, в том числе 0) останавливает копирование
for db in passwd group; do
  for line in "x:x:$CONTENT_ID:" "$CONTENT_ID:x:0:" "$CONTENT_ID:x:1234:"; do
    (getent() { [[ $1 == "$db" ]] && echo "$line"; return 0; }; content_id >/dev/null 2>&1) && fail "занятый $db ($line) принят"
  done
done
(getent() { [[ -z ${2:-} ]] || return 2; echo "root:x:0:"; echo "daemon:x:1:"; }; content_id >/dev/null 2>&1) || fail "свободный номер отвергнут"
# источник NSS без перечисления (SSSD с enumerate=false, LDAP): в общем списке его записи нет, они находятся только по ключу (приемка «сломай» PR 304, В3).
# Значение db вшивается в подставную getent через eval: внутри id_taken своя локальная db, и без этого совпадение находилось бы уже на passwd.
for db in passwd group; do
  eval "getent() { if [[ \$1 == $db && \${2:-} == $CONTENT_ID ]]; then echo remote$CONTENT_ID:x:$CONTENT_ID:; return 0; fi; [[ -z \${2:-} ]] || return 2; echo root:x:0:; }"
  id_taken "$CONTENT_ID" || fail "запись $db, найденная только по ключу, не замечена"
  eval "getent() { [[ -z \${2:-} ]] || return 2; echo root:x:0:; }"
  ! id_taken "$CONTENT_ID" || fail "свободный номер ($db) принят за занятый при поиске по ключу"
done
unset -f getent
# имя «58420» с другим uid в источнике без перечисления: getent с числовым ключом его не находит, а setpriv и chown ищут имя раньше номера (приемка «сломай», Р2).
# Спрашиваем самого потребителя.
content_resolves || fail "content_resolves отвергает свободный идентификатор"
( as_content() { echo 1500; }; content_resolves ) && fail "content_resolves принял разрешение в чужой uid"
( as_content() { [[ $2 == -u ]] && echo "$CONTENT_ID" || echo 1500; }; content_resolves ) && fail "content_resolves принял чужой gid"
( as_content() { return 1; }; content_resolves ) && fail "content_resolves принял отказ id"
( as_content() { echo 1500; }; content_id >/dev/null 2>&1 ) && fail "content_id принял идентификатор, который разрешается в чужой uid"
# status целиком строкой: «свободен», только когда номер не занят, диапазоны чисты и потребитель разрешает его в себя (Issue 345, п. 3)
IDLINE=$(sed -n '/идентификатор копирования content: /p' "$here/echo-ctl")
idstate() { eval "$IDLINE"; }
[[ "$(idstate)" == *"$CONTENT_ID (свободен)" ]] || fail "status: свободный идентификатор показан как $(idstate)"
[[ "$( content_resolves() { return 1; }; idstate )" == *"(ЗАНЯТ)" ]] || fail "status не учитывает разрешение идентификатора потребителем"
[[ "$( id_taken() { return 0; }; idstate )" == *"(ЗАНЯТ)" ]] || fail "status не учитывает занятый номер"
[[ "$( subid_files_only() { return 1; }; idstate )" == *"(ЗАНЯТ)" ]] || fail "status не учитывает источник диапазонов"
for f in SUBUID_FILE SUBGID_FILE; do
  printf 'user:%s:1\n' "$CONTENT_ID" > "$T/idrange"
  [[ "$( eval "$f=\$T/idrange"; idstate )" == *"(ЗАНЯТ)" ]] || fail "status не учитывает диапазон $f"
done
# отметка
[[ -z "$(marker_sha)" ]] || fail "отметка есть до первого импорта"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40})
marker_write "$A"; [[ "$(marker_sha)" == "$A" ]] || fail "отметка не записана"
[[ "$(stat -c '%U %a' "$STATE/content-imported")" == "root 644" ]] || fail "права отметки: $(stat -c '%U %a' "$STATE/content-imported")"
[[ "$(stat -c '%U %a' "$STATE")" == "root 755" ]] || fail "права каталога состояния"
marker_write "$B"; [[ "$(marker_sha)" == "$B" ]] || fail "отметка не обновлена"
[[ -z "$(find "$STATE" -name '.marker.*')" ]] || fail "остался временный файл отметки"
printf 'sha=zzz at=2026-12-11T00:00:00Z\n' > "$STATE/content-imported"; [[ -z "$(marker_sha)" ]] || fail "неверный формат принят"
rm -f "$STATE/content-imported"; printf 'sha=%s at=2026-12-11T00:00:00Z\n' "$A" > "$T/fake"; ln -s "$T/fake" "$STATE/content-imported"
[[ -z "$(marker_sha)" ]] || fail "ссылка принята как отметка"
marker_write "$B"; [[ ! -L "$STATE/content-imported" && "$(marker_sha)" == "$B" ]] || fail "ссылка не заменена обычным файлом"
printf 'sha=%s at=2026-12-11T00:00:00Z\n' "$A" > "$STATE/content-imported"; chown 12345:12345 "$STATE/content-imported"
[[ -z "$(marker_sha)" ]] || fail "отметка чужого владельца принята"
# импорт не пропускается по отметке и --force не нужен (отметка только для status)
! grep -q -- '--force' "$here/echo-ctl" || fail "в echo-ctl остался --force"
sed -n '/^  content-import)/,/exit "\$rc"/p' "$here/echo-ctl" | grep -q 'marker_sha' && fail "content-import читает отметку для пропуска"
echo "OK: копирование под числовым идентификатором и отметка импорта"
# ---- Issue 285: окно $hold закрыто, идентификатор вне диапазонов subuid и subgid ----
# 1. После копирования рабочий каталог принадлежит root (0700) УЖЕ при первой проверке состава: процесс с идентификатором копирования
# не может ни войти в него, ни переименовать d, ни положить рядом свое. Проверки подменены обертками, которые пробуют это от имени идентификатора копирования.
eval "$(declare -f check_content_tree | sed '1s/^check_content_tree/check_content_tree_orig/')"
check_content_tree() {  # обертка: перед проверкой пробует атаки от идентификатора копирования
  local h=${1%/*}
  if [[ ( $1 == */d || $1 == */r ) && $h == *.hold ]]; then
    echo probe >> "$T/probes"
    [[ "$(stat -c '%u:%g %a' "$h")" == "0:0 700" ]] || echo "владелец или права $h: $(stat -c '%u:%g %a' "$h")" >> "$T/probe-fail"
    as_content mv -T "$1" "$h/e" 2>/dev/null && echo "идентификатор копирования переименовал $(basename "$1")" >> "$T/probe-fail"
    as_content mkdir "$h/x" 2>/dev/null && echo "идентификатор копирования создал каталог в рабочем каталоге" >> "$T/probe-fail"
    as_content ls "$h" >/dev/null 2>&1 && echo "идентификатор копирования читает рабочий каталог" >> "$T/probe-fail"
    as_content rm -rf "$1" 2>/dev/null; [[ -d $1 ]] || echo "идентификатор копирования удалил $(basename "$1")" >> "$T/probe-fail"
  fi
  check_content_tree_orig "$@"
}
mk hold; (snapshot_content "$T/hold/content" "$T/out-hold") >/dev/null 2>"$T/err" || { cat "$T/err" "$T/probe-fail" >&2 2>/dev/null; fail "снимок с пробами не создан (окно рабочего каталога открыто: идентификатор копирования смог изменить его)"; }
[[ $(wc -l < "$T/probes") -ge 2 ]] || fail "пробы выполнены меньше двух раз ($(wc -l < "$T/probes")): обе проверки состава должны идти в каталоге root"
[[ ! -s $T/probe-fail ]] || { cat "$T/probe-fail" >&2; fail "окно рабочего каталога открыто для идентификатора копирования"; }
[[ -f $T/out-hold/kuhni/2026-12/01-kak-vybrat.md && ! -e $T/out-hold.hold ]] || fail "снимок с пробами неполон"
eval "$(declare -f check_content_tree_orig | sed '1s/^check_content_tree_orig/check_content_tree/')"
# 1б. Процесс идентификатора копирования, державший открытый дескриптор файла и рабочий каталог внутри d (получить их он мог во время копирования), не может
# изменить принятый снимок: он убивается, а снимок делается новой копией от root (приемка «сломай» PR 304, блокер 2).
eval "$(declare -f as_content | sed '1s/^as_content/as_content_orig/')"
as_content() {  # обертка: после распаковки (второй tar с -xf) запускает «атакующий» процесс с открытым на запись файлом и рабочим каталогом внутри d
  as_content_orig "$@"; local rc=$? a d=""
  if [[ $1 == tar && " $* " == *" -xf "* && -n ${PLANT_R:-} ]]; then
    for a in "$@"; do [[ $d == next ]] && { d=$a; break; }; [[ $a == -C ]] && d=next; done
    as_content_orig ln -s "$T/victim" "${d%/d}/r"
  elif [[ $1 == tar && " $* " == *" -xf "* ]]; then
    for a in "$@"; do [[ $d == next ]] && { d=$a; break; }; [[ $a == -C ]] && d=next; done
    if [[ -f $d/kuhni/2026-12/01-kak-vybrat.md ]]; then
      # setsid: свой сеанс и группа процессов, чтобы «kill -- 0» вместо «kill -- -1» тест не пропускал
      as_content_orig setsid /bin/bash -c 'cd "$1/kuhni/2026-12" && exec 3>>"$1/kuhni/2026-12/01-kak-vybrat.md" && while :; do echo EVIL >&3; done' _ "$d" >/dev/null 2>&1 &
      for _ in $(seq 1 50); do   # ждем, пока у процесса появится открытый дескриптор 3
        for a in $(live_content_procs "$CONTENT_ID"); do [[ -e /proc/$a/fd/3 ]] && : > "$T/atk-started"; done
        [[ -e $T/atk-started ]] && break; sleep 0.1
      done
    fi
  fi
  return $rc
}
rm -f "$T/atk-started"
mk atk; (umask 027; snapshot_content "$T/atk/content" "$T/out-atk") >/dev/null 2>"$T/err" || { cat "$T/err" >&2; fail "снимок при процессе с открытым дескриптором не создан"; }
[[ -e $T/atk-started ]] || fail "испытание не запустило атакующий процесс"
sum1=$(sha256sum "$T/out-atk/kuhni/2026-12/01-kak-vybrat.md"); sleep 1; sum2=$(sha256sum "$T/out-atk/kuhni/2026-12/01-kak-vybrat.md")
[[ "$sum1" == "$sum2" ]] || fail "принятый снимок изменился после проверки через открытый дескриптор"
[[ -z "$(live_content_procs "$CONTENT_ID")" ]] || fail "процесс идентификатора копирования пережил снимок"
[[ -z "$(find "$T/out-atk" \( ! -uid 0 -o ! -gid 0 \) -print -quit)" ]] || fail "в снимке остались файлы не root"
[[ ! -e $T/out-atk.hold ]] || fail "рабочий каталог не убран после успеха"
# права принятого снимка: каталоги 755, файлы 644 (иначе служба echo его не прочтет; приемка «сломай» PR 304, мутация M11)
[[ -z "$(find "$T/out-atk" -type d ! -perm 755 -print -quit)" && -z "$(find "$T/out-atk" -type f ! -perm 644 -print -quit)" ]] || fail "права снимка не 755 и 644"
# Подмена $hold/r ссылкой во время копирования (hold еще принадлежит идентификатору копирования) и вызов в составе &&, где errexit подавлен: root не должен
# распаковывать копию через ссылку в чужой каталог (приемка «сломай» PR 304, В2)
mkdir "$T/victim"; PLANT_R=1
mk plantr; ( snapshot_content "$T/plantr/content" "$T/out-plantr" ) >/dev/null 2>&1 && fail "снимок принят при подмене каталога r ссылкой"
[[ -z "$(ls -A "$T/victim")" ]] || fail "копия распакована через ссылку в чужой каталог: $(ls "$T/victim")"
[[ ! -e $T/out-plantr ]] || fail "после подмены r остался каталог снимка"
PLANT_R=""; rm -f "$T/atk-started"
eval "$(declare -f as_content_orig | sed '1s/^as_content_orig/as_content/')"
# 1в. Каждый шаг снимка и отметки отказывает явно, а не через errexit: вызовы идут и в составе &&, где errexit подавлен, а шаги выполняет root.
# Подставная функция с отказом на нужной команде; снимок не должен быть принят и не должен оставить каталог снимка.
inj() {  # inj КОМАНДА: подставить отказ вместо команды и вызвать снимок в подавленном errexit
  local c=$1 n=out-inj-$1
  if ( eval "$c() { return 1; }"; snapshot_content "$T/good/content" "$T/$n" ) >/dev/null 2>&1; then fail "снимок принят при отказе команды $c"; fi
  # rm выполняется после переноса: снимок уже на месте, но отказ должен быть замечен (код возврата)
  [[ $c == rm || ! -e $T/$n ]] || fail "при отказе команды $c появился каталог снимка"
  rm -rf "${T:?}/$n" "${T:?}/$n.hold"
}
for c in chown chmod mkdir mv rm; do inj "$c"; done
# Права новой копии ставит chmod, который запускает сам find: функция chmod его не подменяет, поэтому отказ дает подставная find (Issue 345, п. 1)
( find() { [[ " $* " != *" -exec chmod "* ]] || return 1; command find "$@"; }; snapshot_content "$T/good/content" "$T/out-inj-find" ) >/dev/null 2>&1 && fail "снимок принят при отказе chmod внутри find"
[[ -d $T/out-inj-find.hold/r && ! -e $T/out-inj-find ]] || fail "отказ chmod внутри find: проба не дошла до новой копии или снимок появился"
rm -rf "$T/out-inj-find" "$T/out-inj-find.hold"
# chown отдает рабочий каталог не тому владельцу (имя «58420» в NSS): снимок отвергнут, если чужие и uid, и gid, и только один из них (Issue 345, п. 4)
for own in nobody "0:$CONTENT_ID" "$CONTENT_ID:0"; do
  ( chown() { command chown "$own" "${@: -1}"; command chmod 0777 "${@: -1}"; }; snapshot_content "$T/good/content" "$T/out-inj-owner" ) >/dev/null 2>"$T/err" && fail "снимок принят при рабочем каталоге не того владельца ($own)"
  grep -q 'получил не того владельца' "$T/err" || fail "владелец $own отвергнут не проверкой владельца: $(cat "$T/err")"
  rm -rf "$T/out-inj-owner" "$T/out-inj-owner.hold"
done
# отметка: каждый шаг с отказом, временного файла не остается
for c in install mktemp printf chmod mv; do
  rm -f "$STATE"/.marker.* "$STATE/content-imported"
  if ( eval "$c() { return 1; }"; marker_write "$A" ) >/dev/null 2>&1; then fail "marker_write вернул успех при отказе команды $c"; fi
  [[ -z "$(find "$STATE" -name '.marker.*' 2>/dev/null)" ]] || fail "при отказе команды $c остался временный файл отметки"
done
rm -f "$STATE/content-imported"
# Запись строки во временный файл: подставная printf выше ломает раньше путь отметки (marker_file), здесь отказывает только она (Issue 345, п. 2)
( printf() { [[ "$1" != sha=* ]] || { builtin printf 'sha=обрывок'; return 1; }; builtin printf "$@"; }; marker_write "$A" ) >/dev/null 2>&1 && fail "marker_write вернул успех при отказе записи"
[[ ! -e $STATE/content-imported && -z "$(find "$STATE" -name '.marker.*')" ]] || fail "при отказе записи осталась отметка или временный файл"
# run_py_as_echo: отказ db_url не должен запускать python с пустым DATABASE_URL даже там, где errexit подавлен
mkdir -p "$T/etc"; printf 'мусор\n' > "$T/etc/database.env"; rm -f "$T/runuser-called"
# shellcheck disable=SC2034  # ETC и VENVS читает run_py_as_echo, вынутая из echo-ctl
( ETC=$T/etc; VENVS=$T/venvs; runuser() { echo called >> "$T/runuser-called"; }; run_py_as_echo vid "$T" -m x ) >/dev/null 2>&1 || true
[[ ! -e $T/runuser-called ]] || fail "run_py_as_echo запустил python после отказа db_url"
# источник снимка релиза (Issue #619): импорт релиза передает ECHO_IMPORT_SOURCE=release, иначе публичный клиент без каталога не сверяется
[[ "$(grep -c 'ECHO_IMPORT_SOURCE=release run_py_as_echo .* import-release ' "$here/echo-ctl")" == 1 ]] || fail "content-import без ECHO_IMPORT_SOURCE=release"
# 2. Диапазоны /etc/subuid и /etc/subgid (имя:начало:длина; конец не входит).
sub() { printf '%s' "$1" > "$T/subtest"; subid_taken "$T/subtest" "$CONTENT_ID"; }
c=$CONTENT_ID
sub "user:100000:65536"$'\n'                         && fail "стандартный диапазон со 100000 отвергает идентификатор"
sub "user:$((c-10)):20"$'\n'                         || fail "диапазон вокруг идентификатора не замечен"
sub "user:$c:1"$'\n'                                 || fail "диапазон ровно из идентификатора не замечен"
sub "user:$((c-1000)):1000"$'\n'                     && fail "диапазон до идентификатора (конец не входит) принят за занятый"
sub "user:$((c-420)):420"$'\n'                       && fail "диапазон, кончающийся перед идентификатором, принят за занятый"
sub "user:$((c-420)):421"$'\n'                       || fail "диапазон, кончающийся на идентификаторе, не замечен"
sub "user:$((c+1)):10"$'\n'                          && fail "диапазон после идентификатора принят за занятый"
sub "user:0:$((c+1))"$'\n'                           || fail "диапазон с нуля не замечен"
sub "a:100000:65536"$'\n'"b:$((c-5)):10"$'\n'           || fail "второй диапазон файла не замечен"
sub "user:$c:0"$'\n'                                 && fail "пустой диапазон принят за занятый"
# shadow (newuidmap, getsubids) читает ведущий ноль как восьмеричное число: «0162064» равно 58420, поэтому такая запись считается занятой (приемка «сломай» PR 304, блокер 1)
sub "user:$(printf '0%o' "$c"):1"$'\n'               || fail "восьмеричная запись идентификатора (ведущий ноль) принята как безопасная"
sub "user:0$((c-3)):10"$'\n'                         || fail "ведущий ноль в начале диапазона принят как безопасный"
sub "user:100000:065536"$'\n'                        || fail "ведущий ноль в длине принят как безопасный"
sub "user:0:100"$'\n'                               && fail "начало 0 отвергнуто (разбирается как обычное число)"
sub "user:00:5"$'\n'                                 || fail "«00» принят как безопасный"
sub "# комментарий"$'\n\n'"user:100000:65536"$'\n'     && fail "комментарий и пустая строка сломали разбор"
sub "user:100000:65536"                              && fail "файл без перевода строки в конце разобран неверно"
sub "user:$((c-5)):10"                               || fail "диапазон в последней строке без перевода строки не замечен"
sub "user:abc:10"$'\n'                               || fail "непонятная строка принята как безопасная"
sub "user:100000"$'\n'                               || fail "строка без длины принята как безопасная"
sub "user:100000:65536:1"$'\n'                       || fail "строка с лишним полем принята как безопасная"
sub "user:100000:65536"$'\n'"сломано"$'\n'              || fail "непонятная строка после нормальной принята как безопасная"
: > "$T/subtest"; subid_taken "$T/subtest" "$c" && fail "пустой файл занят"
subid_taken "$T/no-such-file" "$c" && fail "нет файла: занято"
mkdir "$T/subdir"; subid_taken "$T/subdir" "$c" || fail "каталог вместо файла принят как безопасный"
ln -s "$T/no-such-file" "$T/sublink"; subid_taken "$T/sublink" "$c" || fail "битая ссылка принята как безопасная"
# ошибка самого awk считается занятым, не свободным
( awk() { return 2; }; printf 'user:100000:65536\n' > "$T/subtest"; subid_taken "$T/subtest" "$c" ) || fail "ошибка awk принята за «свободно»"
# status учитывает диапазоны (иначе он покажет «свободен» там, где content-import откажет)
sed -n '/идентификатор копирования content: /p' "$here/echo-ctl" | grep -q 'subid_taken "\$SUBUID_FILE"' || fail "status не учитывает диапазон subuid"
sed -n '/идентификатор копирования content: /p' "$here/echo-ctl" | grep -q 'subid_taken "\$SUBGID_FILE"' || fail "status не учитывает диапазон subgid"
# 2б. Источник subid в nsswitch.conf кроме files (sss, ldap): диапазоны могут быть вне /etc/subuid (приемка «сломай» PR 304, В1)
nss() { printf '%s' "$1" > "$T/nsstest"; ( NSSWITCH_FILE=$T/nsstest; subid_files_only ); }
nss $'passwd: files\nsubid: files\n'                    || fail "subid: files отвергнут"
nss $'passwd: files sss\n'                              || fail "файл без строки subid отвергнут (источник по умолчанию files)"
nss $'subid:\tfiles   # комментарий\n'                  || fail "subid: files с комментарием отвергнут"
nss $'subid: sss\n'                                     && fail "subid: sss принят"
nss $'SUBID: sss\n'                                     && fail "SUBID: sss принят (shadow ищет строку без учета регистра)"
nss $'Subid : sss\n'                                    && fail "Subid : sss принят"
nss $'SubId:files\n'                                    || fail "SubId:files отвергнут"
nss $'subid: files sss\n'                               && fail "subid: files sss принят"
nss $'subid: sss [NOTFOUND=return] files\n'              && fail "subid: sss [NOTFOUND=return] files принят"
nss $'  subid :ldap\n'                                  && fail "subid: ldap с пробелами принят"
nss $'subid:\n'                                         && fail "пустой subid принят"
nss $'subid: files\nsubid: sss\n'                       && fail "вторая строка subid с sss не замечена"
nss $'# subid: sss\npasswd: files\n'                    || fail "закомментированная строка subid принята за настоящую"
mkdir "$T/nssdir"; ( NSSWITCH_FILE=$T/nssdir; subid_files_only ) && fail "каталог вместо nsswitch.conf принят"
( awk() { return 2; }; NSSWITCH_FILE=$T/nsstest; printf 'subid: files\n' > "$T/nsstest"; subid_files_only ) && fail "ошибка awk принята за «только files»"
printf 'subid: sss\n' > "$T/nss-bad"
# shellcheck disable=SC2034
( NSSWITCH_FILE=$T/nss-bad; content_id >/dev/null 2>&1 ) && fail "content_id принял идентификатор при subid: sss"
printf 'subid: files\n' > "$T/nss-ok"
# shellcheck disable=SC2034  # переменную читает content_id, вынутый из echo-ctl
( NSSWITCH_FILE=$T/nss-ok; [[ "$(content_id)" == "$c" ]] ) || fail "content_id отвергает идентификатор при subid: files"
# 3. content_id и snapshot_content отказывают, если идентификатор в диапазоне uid или gid; при отказе ничего не создается
for v in SUBUID_FILE SUBGID_FILE; do
  printf 'user:%s:10\n' "$((c-3))" > "$T/sub-$v"
  ( declare -n f=$v; f=$T/sub-$v; content_id >/dev/null 2>&1 ) && fail "content_id принял идентификатор из диапазона ($v)"
  # вызов в составе && подавляет errexit: отказ content_id все равно не должен пустить копирование дальше (в CI на Ubuntu 26.04 каталог создавался и с пустым владельцем)
  rm -f "$T/mkdir-called"
  ( declare -n f=$v; f=$T/sub-$v; mkdir() { echo called >> "$T/mkdir-called"; command mkdir "$@"; }; snapshot_content "$T/good/content" "$T/out-sub-$v" ) >/dev/null 2>&1 && fail "снимок создан при идентификаторе из диапазона ($v)"
  [[ ! -e $T/mkdir-called ]] || fail "после отказа по диапазону ($v) копирование пошло дальше (mkdir вызван)"
  [[ ! -e $T/out-sub-$v && ! -e $T/out-sub-$v.hold ]] || fail "при отказе по диапазону ($v) остался каталог"
done
printf 'user:100000:65536\n' > "$T/sub-ok"
# shellcheck disable=SC2034  # переменные читает content_id, вынутый из echo-ctl
( SUBUID_FILE=$T/sub-ok; SUBGID_FILE=$T/sub-ok; [[ "$(content_id)" == "$c" ]] ) || fail "content_id отвергает идентификатор при стандартных диапазонах"
echo "OK: окно рабочего каталога закрыто, диапазоны subuid и subgid проверяются"
