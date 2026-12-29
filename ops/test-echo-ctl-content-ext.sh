#!/usr/bin/env bash
# shellcheck disable=SC2034  # переменные (ROOT, EXT, CONTENT_ID и др.) читают функции, вынутые из echo-ctl
# Issue 348: echo-ctl content-ext-prepare и content-import-ext (статьи внешних клиентов из ech-content). Нужен root (chown, setpriv).
# Функции вынимаются из echo-ctl; python импорта подменен: проверяется граница источников, отметка, защита от старого коммита и то,
# что имена клиентов и файлов не уходят в канал SSH (stdout и stderr), а остаются в журнале сервера.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"
trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
LOG=$T/ctl.log; : > "$LOG"
# группа echo (на сервере ее создает bootstrap.sh): рабочий каталог импорта переходит ей после снимка
if ! getent group echo >/dev/null; then groupadd -r echo; trap 'rm -rf "$T"; groupdel echo 2>/dev/null || true' EXIT; fi
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" | tee -a "$LOG" >&2 || true; }
die() { log "ОШИБКА: $*"; exit 1; }
STATE=$T/state
ROOT=$T/opt; VENVS=$T/venvs; EXT=$ROOT/content-ext; EXT_OWNER=nobody
eval "$(grep -oE '^EXT_DISK_RESERVE=[0-9]+' "$here/echo-ctl")"
FREE=100000000000; df() { printf 'Avail\n%s\n' "$FREE"; }   # место на диске подменено: проверяется решение, а не машина
CONTENT_ID=$(sed -n 's/^CONTENT_ID=\([0-9]*\).*/\1/p' "$here/echo-ctl")
PUBLIC_CLIENTS=$(sed -n 's/^PUBLIC_CLIENTS="\([a-z0-9 -]*\)".*/\1/p' "$here/echo-ctl")
eval "$(grep -E '^(CT|EXT)_MAX_ENTRIES=[0-9]+ (CT|EXT)_MAX_BYTES=[0-9]+$' "$here/echo-ctl")"
[[ -n ${EXT_MAX_ENTRIES:-} && -n ${CT_MAX_ENTRIES:-} ]] || fail "в echo-ctl нет пределов"
[[ "$PUBLIC_CLIENTS" == echo-ai ]] || fail "PUBLIC_CLIENTS в echo-ctl: «$PUBLIC_CLIENTS»"
[[ "$(sed -n 's/^EXT=//p;s/^EXT_OWNER=//p' "$here/echo-ctl" | tr '\n' ' ')" == '$ROOT/content-ext echo-deploy ' ]] || fail "EXT и EXT_OWNER в echo-ctl не /opt/echo/content-ext и echo-deploy"
SUBUID_FILE=$T/no-subuid; SUBGID_FILE=$T/no-subgid; NSSWITCH_FILE=$T/no-nsswitch
for fn in check_sha release_api lock_id schema_state schema_gate check_content_tree id_taken subid_taken subid_files_only content_resolves content_id as_content \
          live_content_procs kill_content_procs snapshot_content content_clients_check ext_marker_file ext_marker ext_marker_write \
          db_ext_marker content_ext_prepare stale_work_clean ext_space_check content_import_ext; do
  def=$(sed -n "/^$fn() {/,/^}/p" "$here/echo-ctl")
  [[ -n $def ]] || def=$(grep -E "^$fn\(\) \{.*\}$" "$here/echo-ctl" || true)
  [[ -n $def ]] || fail "в echo-ctl нет функции $fn"
  eval "$def"
done
# install из uutils 0.8.0 (выпуск Ubuntu 26.04; в 0.10.0 исправлено) не принимает номер без учетной записи (Issue 1459): на такой вызов здесь тоже отказ
install() {
  if [[ " $* " =~ \ -[og]\ [0-9]+\  ]]; then echo "install: invalid user" >&2; return 1; fi
  command install "$@"
}
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40}); C=$(printf 'c%.0s' {1..40}); R=$(printf 'e%.0s' {1..40})
now=$(date +%s)

# ---- 1. content_clients_check: релиз только публичные клиенты, ech-content только внешние ----
mkd() { rm -rf "$T/cc"; mkdir -p "$T/cc"; for c in "$@"; do mkdir -p "$T/cc/$c/2026-12"; done; }
cc() { ( set -e; content_clients_check "$T/cc" "$1" ) >/dev/null 2>&1; }
mkd echo-ai;        cc release || fail "релиз с echo-ai отвергнут";        cc ext && fail "ech-content с echo-ai принят"
mkd kuhni;          cc ext || fail "ech-content с внешним клиентом отвергнут"; cc release && fail "релиз с внешним клиентом принят"
mkd echo-ai kuhni;  cc ext && fail "смесь принята в ech-content";          cc release && fail "смесь принята в релизе"
mkd echo-ai-2;      cc ext || fail "echo-ai-2 (не публичный) отвергнут в ech-content"; cc release && fail "echo-ai-2 принят в релизе"
mkd;                cc ext || fail "пустой каталог отвергнут"
( set -e; content_clients_check "$T/cc" other ) >/dev/null 2>&1 && fail "неверный режим принят"
sed -n '/^  content-import)/,/exit "\$rc"/p' "$here/echo-ctl" | grep -q 'content_clients_check "\$work/content" release' || fail "content-import не проверяет, что в релизе только публичные клиенты"
echo "OK: граница источников"

# ---- 2. отметка ----
[[ -z "$(ext_marker)" ]] || fail "отметка есть до первого импорта"
ext_marker_write "$A" 1700000000 0 0; [[ "$(ext_marker)" == "$A 1700000000 0 0" ]] || fail "отметка не записана: $(ext_marker)"
[[ "$(stat -c '%U %a' "$STATE/content-ext-imported")" == "root 644" ]] || fail "права отметки"
ext_marker_write "$B" 1700000100 2 3; [[ "$(ext_marker)" == "$B 1700000100 2 3" ]] || fail "отметка не обновлена"
[[ -z "$(find "$STATE" -name '.ext-marker.*')" ]] || fail "остался временный файл отметки"
for bad in "sha=$A at=2026-12-14T00:00:00Z ct=1 missing=0 rc=1" "sha=zz at=2026-12-14T00:00:00Z ct=1 missing=0 rc=0" "sha=$A at=x y ct=1 missing=0 rc=0" "sha=$A at=2026-12-14T00:00:00Z ct=1 missing=0"; do
  printf '%s\n' "$bad" > "$STATE/content-ext-imported"; [[ -z "$(ext_marker)" ]] || fail "неверная отметка принята: $bad"
done
rm -f "$STATE/content-ext-imported"; printf 'sha=%s at=2026-12-14T00:00:00Z ct=1 missing=0 rc=0\n' "$A" > "$T/fake"; ln -s "$T/fake" "$STATE/content-ext-imported"
[[ -z "$(ext_marker)" ]] || fail "ссылка принята как отметка"
ext_marker_write "$B" 1 0 0; [[ ! -L "$STATE/content-ext-imported" && "$(ext_marker)" == "$B 1 0 0" ]] || fail "ссылка не заменена обычным файлом"
chown 12345:12345 "$STATE/content-ext-imported"; [[ -z "$(ext_marker)" ]] || fail "отметка чужого владельца принята"
for c in install mktemp printf chmod mv; do
  rm -f "$STATE"/.ext-marker.* "$STATE/content-ext-imported"
  if ( eval "$c() { return 1; }"; ext_marker_write "$A" 1 0 0 ) >/dev/null 2>&1; then fail "ext_marker_write вернул успех при отказе команды $c"; fi
  [[ -z "$(find "$STATE" -name '.ext-marker.*' 2>/dev/null)" ]] || fail "при отказе $c остался временный файл"
done
rm -f "$STATE/content-ext-imported"
sed -n '/^  status)/,/;;$/p' "$here/echo-ctl" | grep -q 'ext_marker' || fail "status не показывает отметку ech-content"
echo "OK: отметка"

# ---- 3. content_ext_prepare: каталог создается один раз, чужие права молча не меняются ----
mkdir -p "$ROOT"
out=$( ( set -e; content_ext_prepare ) 2>/dev/null ) || fail "prepare не прошел"
[[ "$out" == "content-ext=нет" ]] || fail "prepare без отметки: $out"
[[ "$(stat -c '%U %g %a' "$EXT")" == "nobody $CONTENT_ID 2750" ]] || fail "права каталога: $(stat -c '%U %g %a' "$EXT")"
ext_marker_write "$A" 1700000000 1 0
[[ "$( ( set -e; content_ext_prepare ) 2>/dev/null )" == "content-ext=$A ct=1700000000 missing=1 rc=0" ]] || fail "prepare не печатает отметку"
rm -f "$STATE/content-ext-imported"
chmod 2755 "$EXT"; ( set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "каталог 2755 принят"
[[ "$(stat -c %a "$EXT")" == 2755 ]] || fail "права изменены молча"; chmod 2750 "$EXT"
chown root "$EXT"; ( set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "чужой владелец принят"; chown nobody "$EXT"; chmod 2750 "$EXT"
chgrp 0 "$EXT"; ( set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "чужая группа принята"; chgrp "$CONTENT_ID" "$EXT"; chmod 2750 "$EXT"
# занятый идентификатор копирования: каталог не создается и не принимается
( content_id() { die "занят"; }; set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "prepare прошел при занятом идентификаторе"
mv "$EXT" "$T/ext-real"; ln -s "$T/ext-real" "$EXT"; ( set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "ссылка вместо каталога принята"
rm "$EXT"; mv "$T/ext-real" "$EXT"
echo "OK: prepare"

# ---- 4. content_import_ext целиком (python подменен) ----
# релиз сервера: структура api, которую требует release_api; окружение python
mkdir -p "$ROOT/releases/$R/api/echo_api" "$ROOT/releases/$R/api/migrations" "$ROOT/releases/$R/api/wheelhouse"
: > "$ROOT/releases/$R/api/alembic.ini"; printf 'x==1 \\\n    --hash=sha256:%064d\n' 0 > "$ROOT/releases/$R/api/requirements.lock"
ln -sfn "releases/$R" "$ROOT/current"
vid=$(lock_id "$ROOT/releases/$R/api"); mkdir -p "$VENVS/$vid/bin"; : > "$VENVS/$vid/bin/python"; chmod +x "$VENVS/$vid/bin/python"
PY_RC=0; PY_SUMMARY="итого: created 2, skipped 1"
DB_MARK=""; DB_MARK_RC=2   # отметка ech-content в базе (Issue #622): по умолчанию как у старого релиза без import-mark (код 2)
run_py_as_echo() {  # подставной python: alembic на head; импорт печатает отчет с именами клиентов и файлов, как настоящий
  shift 2
  if [[ "$*" == "-m alembic current" ]]; then echo "abc123 (head)"; return 0; fi
  if [[ "$*" == "-m echo_api.publishing import-mark ext" ]]; then printf '%s\n' "$DB_MARK"; return "$DB_MARK_RC"; fi
  [[ $1 == -m && $2 == echo_api.publishing && $3 == import-release && $5 == --merge-sha && $7 == --topic-sets && $# == 7 ]] || { echo "неожиданный вызов: $*"; return 9; }
  # источник снимка (Issue #619): без него клиенты ech-content без каталога (удалены все статьи) не сверялись бы
  [[ "${ECHO_IMPORT_SOURCE:-}" == ext ]] || { echo "импорт без ECHO_IMPORT_SOURCE=ext"; return 9; }
  printf '%s %s\n' "$6" "$(find "$4" -type f | sort | tr '\n' ' ')" >> "$T/py-calls"
  printf '%s %s\n' "${ECHO_IMPORT_SOURCE:-нет}" "${ECHO_IMPORT_COMMIT_TIME:-нет}" > "$T/py-env"   # отметку в базу python пишет по ним
  # во время импорта снимок в /var/tmp (1777) не открыт соседям: ни список клиентов, ни текст статьи
  if runuser -u daemon -- ls "$4" >/dev/null 2>&1 || runuser -u daemon -- ls "${4%/content}" >/dev/null 2>&1; then echo daemon >> "$T/probe-leak"; fi
  [[ "$(stat -c '%U %G %a' "${4%/content}")" == "root echo 710" ]] || echo "рабочий каталог: $(stat -c '%U %G %a' "${4%/content}")" >> "$T/probe-leak"
  printf 'created\tkuhni\t2026-12/01-kak-vybrat.md\tkak-vybrat\t\n'
  printf 'created\tkuhni\t2026-12/channels/01-kak-vybrat.tg.md\t\t\n'
  printf 'skipped\tokna\tokna\t\tclient_missing\n'
  printf '%s\n' "$PY_SUMMARY"
  return "$PY_RC"
}
mkext() {  # mkext SHA [КЛИЕНТ...]: каталог коммита, как его кладет workflow: от echo-deploy (здесь nobody), umask 027, группу дает setgid.
  # Как в workflow: сначала все файлы (tar), потом chmod -R. chmod от не члена группы снимает setgid с каталогов, поэтому файлы после него
  # получили бы основную группу echo-deploy: это не открывает их соседям (o-rwx, каталог 2750), но копирование откажет. EXTRA: сколько еще файлов.
  local s=$1; shift; rm -rf "${EXT:?}/$s"
  runuser -u nobody -- /bin/bash -c 'umask 027; set -e; d=$1/$2; n=$3; pre=$4; shift 4
    for c in "${@:-kuhni}"; do
      mkdir -p "$d/content/$c/2026-12/channels"
      printf -- "---\ntitle: x\n---\nтекст\n" > "$d/content/$c/2026-12/01-kak-vybrat.md"
      printf -- "---\narticle: 01-kak-vybrat\n---\nx\n" > "$d/content/$c/2026-12/channels/01-kak-vybrat.tg.md"
    done
    for ((i = 1; i <= n; i++)); do : > "$d/content/${1:-kuhni}/2026-12/$(printf %05d "$i")-x.md"; done
    t=$d/content/${1:-kuhni}/topics; eval "$pre"   # PRE: дополнительные файлы до chmod -R, как кладет их tar в workflow (группа каталога у всех)
    chmod -R u+rwX,g+rX,g-w,o-rwx "$d"' _ "$EXT" "$s" "${EXTRA:-0}" "${PRE:-:}" "$@"
}
run() {  # run SHA CT: вызов отдельной командой (errexit как в echo-ctl), stdout и stderr раздельно, код в $rc
  : > "$T/py-calls"; set +e
  ( set -e; content_import_ext "$1" "$2" ) >"$T/out" 2>"$T/err"; rc=$?
  set -e
}
# имена клиентов и файлов, которые не должны попасть в канал SSH
noleak() {
  local w
  for w in kuhni okna kak-vybrat 01-kak "2026-12/" "bad name" "echo-ai"; do
    ! grep -qF -- "$w" "$T/out" "$T/err" || { cat "$T/out" "$T/err" >&2; fail "$1: в канал SSH ушло «$w»"; }
  done
}
mkext "$A"
run "$A" $((now - 100))
[[ $rc == 0 ]] || { cat "$T/err" >&2; fail "нормальный импорт: код $rc"; }
noleak "нормальный импорт"
[[ "$(cat "$T/out")" == $'итого: created 2, skipped 1\nклиентов без записи в базе: 1' ]] || { cat "$T/out" >&2; fail "stdout не только счетчики"; }
grep -q "^$A /var/tmp/echo-content\.[A-Za-z0-9]*/content/" "$T/py-calls" || fail "импорт вызван не с коммитом ech-content в --merge-sha"
grep -q 'kuhni/2026-12/01-kak-vybrat.md' "$T/py-calls" || fail "в снимке нет статьи"
grep -q $'created\tkuhni\t2026-12/01-kak-vybrat.md' "$LOG" || fail "подробный отчет не попал в журнал сервера"
[[ "$(ext_marker)" == "$A $((now - 100)) 1 0" ]] || fail "отметка после импорта: $(ext_marker)"
[[ "$(cat "$T/py-env")" == "ext $((now - 100))" ]] || fail "импорт ech-content без ECHO_IMPORT_SOURCE=ext и времени коммита: $(cat "$T/py-env")"
[[ -z "$(find /var/tmp -maxdepth 1 -name 'echo-content.*' -newer "$T/fake" 2>/dev/null)" ]] || fail "рабочий каталог не убран"
# повтор того же коммита идет в импорт (клиента могли завести позже)
run "$A" $((now - 100)); [[ $rc == 0 && -s $T/py-calls ]] || fail "повтор того же коммита не импортирован"
# более старый коммит (время меньше отметки) отвергается до снимка и импорта
mkext "$B"; run "$B" $((now - 200))
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "старый коммит импортирован"
grep -q 'старше последнего' "$T/err" || fail "нет причины отказа старого коммита"
# новее: идет
run "$B" $((now - 50)); [[ $rc == 0 ]] || fail "новый коммит отвергнут"
# время в будущем больше чем на час и неверные аргументы
run "$B" $((now + 7200)); [[ $rc != 0 && ! -s $T/py-calls ]] || fail "время в будущем принято"
for args in "x $now" "$B 0" "$B 12ab" "$B 012345678" "${B^^} $now"; do
  read -r s c <<< "$args"; run "$s" "$c"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "неверные аргументы приняты: $args"
done
# каталога нет, ссылка вместо каталога коммита
run "$C" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "отсутствующий каталог принят"
mkext "$A"; ln -s "$EXT/$A" "$EXT/$C"; run "$C" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "ссылка вместо каталога коммита принята"; rm "$EXT/$C"
# публичный клиент в каталоге ech-content: отказ, причина только в журнале сервера
mkext "$C" kuhni echo-ai; : > "$LOG"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "публичный клиент из ech-content импортирован"
noleak "публичный клиент"; grep -q 'публичный клиент echo-ai' "$LOG" || fail "причина отказа не в журнале сервера"
# недопустимый файл (имя клиента в пути) и ссылка: отказ, путь только в журнале сервера
mkext "$C"; runuser -u nobody -- touch "$EXT/$C/content/kuhni/2026-12/bad name.md"; : > "$LOG"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "недопустимый файл принят"
noleak "недопустимый файл"; grep -qF 'kuhni/2026-12/bad name.md' "$LOG" || fail "путь недопустимого файла не в журнале сервера"
mkext "$C"; ln -s /etc/hostname "$EXT/$C/content/kuhni/2026-12/02-x.md"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "ссылка в каталоге коммита принята"
noleak "ссылка"
# подмена каталога content ссылкой на каталог root
mkdir -m 0700 "$T/secret"; printf 'TOKEN_ENC_KEY=секрет\n' > "$T/secret/x.md"; mkdir -p "$T/secret/k/2026-12"
mkext "$C"; rm -rf "$EXT/$C/content"; ln -s "$T/secret" "$EXT/$C/content"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "ссылка вместо content принята"
# код 1 импорта: отметка не меняется (следующий запуск повторит); код 3: отметка с rc=3 (повтор дал бы тот же отказ)
mkext "$C"; before=$(ext_marker)
PY_RC=1; run "$C" "$now"; [[ $rc == 1 && "$(ext_marker)" == "$before" ]] || fail "код 1: rc=$rc, отметка $(ext_marker)"; noleak "код 1"
PY_RC=3; run "$C" "$now"; [[ $rc == 3 && "$(ext_marker)" == "$C $now 1 3" ]] || fail "код 3: rc=$rc, отметка $(ext_marker)"
PY_RC=0
# итог неожиданного вида (например, имя клиента в строке итога) в канал не идет
PY_SUMMARY=$'итого: created 1 kuhni'; run "$C" "$now"; [[ $rc == 0 ]] || fail "импорт с неожиданным итогом"; noleak "неожиданный итог"
grep -q '^итого: нет данных' "$T/out" || fail "неожиданный итог не заменен"
PY_SUMMARY="итого: нет файлов"; run "$C" "$now"; grep -qx 'итого: нет файлов' "$T/out" || fail "итог «нет файлов» не прошел"
PY_SUMMARY="итого: created 2, skipped 1"
# наборы тем (З5): content/<клиент>/topics/<ГГГГ-ММ-ДД>.json проходит проверку состава только в снимке ech-content (CT_TOPICS=1), в релизе кода нет
T1='mkdir -p "$t"; printf "{}\n" > "$t/2026-12-17.json"; printf "{}\n" > "$t/2026-12-18.json"'
PRE=$T1 mkext "$C"; run "$C" "$now"
[[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "набор тем в каталоге коммита отвергнут"; }
grep -q 'kuhni/topics/2026-12-17.json' "$T/py-calls" || fail "набор тем не попал в снимок для импорта"
noleak "набор тем"
for bad in 2026-12.json 2026-12-17.JSON 2026-12-17.json.bak 2026-12-17.md 'x y.json'; do
  PRE='mkdir -p "$t"; printf "{}\n" > "$t/'"$bad"'"' mkext "$C"; : > "$LOG"; run "$C" "$now"
  [[ $rc != 0 && ! -s $T/py-calls ]] || fail "недопустимое имя набора тем принято: $bad"
  noleak "имя набора тем $bad"
done
PRE=$T1'; mkdir "$t/sub"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "вложенный каталог в topics принят"
PRE=$T1'; ln -s /etc/hostname "$t/2026-12-19.json"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "ссылка вместо набора тем принята"
PRE=$T1'; head -c 1100000 /dev/zero > "$t/2026-12-19.json"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "набор тем больше 1 МБ принят"
# новые заголовки вышедших страниц (docs/PAGE-IMPROVE.md): content/<клиент>/improve/<ГГГГ-ММ-ДД>[-n].json, тоже только в снимке ech-content
I1='i=$t/../improve; mkdir -p "$i"; printf "{}\n" > "$i/2026-12-24.json"; printf "{}\n" > "$i/2026-12-24-2.json"'
PRE=$I1 mkext "$C"; run "$C" "$now"
[[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "новые заголовки в каталоге коммита отвергнуты"; }
grep -q 'kuhni/improve/2026-12-24-2.json' "$T/py-calls" || fail "новые заголовки не попали в снимок для импорта"
noleak "новые заголовки"
for bad in 2026-12-24-0.json 2026-12-24-123.json 2026-12-24.json.bak notes.json; do
  PRE='i=$t/../improve; mkdir -p "$i"; printf "{}\n" > "$i/'"$bad"'"' mkext "$C"; : > "$LOG"; run "$C" "$now"
  [[ $rc != 0 && ! -s $T/py-calls ]] || fail "недопустимое имя файла заголовков принято: $bad"
done
PRE=$I1'; mkdir "$i/sub"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "вложенный каталог в improve принят"
mkdir -p "$T/rel2/kuhni/improve"; printf '{}\n' > "$T/rel2/kuhni/improve/2026-12-24.json"
( set -e; check_content_tree "$T/rel2" ) >/dev/null 2>&1 && fail "релиз кода принял новые заголовки (CT_TOPICS не задан)"
[[ "$(grep -c '^CT_TOPICS=0' "$here/echo-ctl")" == 1 ]] || fail "в echo-ctl нет глобального CT_TOPICS=0 (значение из окружения вызова не должно расширять проверку релиза)"
mkdir -p "$T/rel/kuhni/topics"; printf '{}\n' > "$T/rel/kuhni/topics/2026-12-17.json"
( set -e; check_content_tree "$T/rel" ) >/dev/null 2>&1 && fail "релиз кода принял набор тем (CT_TOPICS не задан)"
( set -e; CT_TOPICS=1; check_content_tree "$T/rel" ) >/dev/null 2>&1 || fail "набор тем отвергнут при CT_TOPICS=1"
( set -e; CT_TOPICS=0; check_content_tree "$T/rel" ) >/dev/null 2>&1 && fail "набор тем принят при CT_TOPICS=0"
rm -rf "$T/rel"; mkext "$C"
# картинки статьи (Issue 806, решение 888): <основа>.media/<имя> проходит проверку состава только в снимке ech-content (CT_MEDIA=1), в релизе кода нет
M1='mkdir -p "$d/content/kuhni/2026-12/01-a.media"; printf "PNG" > "$d/content/kuhni/2026-12/01-a.media/hero.png"; printf "PNG" > "$d/content/kuhni/2026-12/01-a.media/sxema-2.webp"'
PRE=$M1 mkext "$C"; run "$C" "$now"
[[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "картинки статьи в каталоге коммита отвергнуты"; }
grep -q 'kuhni/2026-12/01-a.media/hero.png' "$T/py-calls" || fail "картинка не попала в снимок для импорта"
noleak "картинки статьи"
for bad in Hero.png hero.svg hero.gif hero.png.exe -hero.png 'x y.png' hero.PNG; do
  PRE='mkdir -p "$d/content/kuhni/2026-12/01-a.media"; printf "PNG" > "$d/content/kuhni/2026-12/01-a.media/'"$bad"'"' mkext "$C"; : > "$LOG"; run "$C" "$now"
  [[ $rc != 0 && ! -s $T/py-calls ]] || fail "недопустимое имя картинки принято: $bad"
  noleak "имя картинки $bad"
done
PRE=$M1'; mkdir "$d/content/kuhni/2026-12/01-a.media/sub"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "вложенный каталог в .media принят"
PRE=$M1'; ln -s /etc/hostname "$d/content/kuhni/2026-12/01-a.media/link.png"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "ссылка вместо картинки принята"
PRE=$M1'; ln "$d/content/kuhni/2026-12/01-a.media/hero.png" "$d/content/kuhni/2026-12/01-a.media/twin.png"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "жесткая ссылка на картинку принята"
PRE=$M1'; head -c 1100000 /dev/zero > "$d/content/kuhni/2026-12/01-a.media/big.png"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "картинка больше 1 МБ принята"
PRE=$M1'; mkdir -p "$d/content/kuhni/2026-12/channels/01-a.media"; printf PNG > "$d/content/kuhni/2026-12/channels/01-a.media/h.png"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail ".media внутри channels принят"
PRE='mkdir -p "$d/content/kuhni/media-no-month.media"; printf PNG > "$d/content/kuhni/media-no-month.media/h.png"' mkext "$C"; run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail ".media на уровне клиента принят"
[[ "$(grep -c '^CT_MEDIA=0' "$here/echo-ctl")" == 1 ]] || fail "в echo-ctl нет глобального CT_MEDIA=0 (значение из окружения вызова не должно расширять проверку релиза)"
mkdir -p "$T/rel/kuhni/2026-12/01-a.media"; printf PNG > "$T/rel/kuhni/2026-12/01-a.media/hero.png"
( set -e; check_content_tree "$T/rel" ) >/dev/null 2>&1 && fail "релиз кода принял картинки (CT_MEDIA не задан)"
( set -e; CT_MEDIA=1; check_content_tree "$T/rel" ) >/dev/null 2>&1 || fail "картинка отвергнута при CT_MEDIA=1"
( set -e; CT_MEDIA=0; check_content_tree "$T/rel" ) >/dev/null 2>&1 && fail "картинка принята при CT_MEDIA=0"
echo "OK: картинки статей"
rm -rf "$T/rel"; mkext "$C"
# миграции не на head и нет окружения python: отказ до снимка
eval "$(declare -f run_py_as_echo | sed '1s/^run_py_as_echo/run_py_ok/')"
run_py_as_echo() { [[ "$*" == *"alembic current"* ]] && { echo "abc123"; return 0; }; run_py_ok "$@"; }
run "$C" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "импорт при миграциях не на head"
eval "$(declare -f run_py_ok | sed '1s/^run_py_ok/run_py_as_echo/')"
mv "$VENVS/$vid" "$VENVS/x"; run "$C" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "импорт без окружения python"; mv "$VENVS/x" "$VENVS/$vid"
# текущего релиза нет
rm "$ROOT/current"; run "$C" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "импорт без текущего релиза"; ln -sfn "releases/$R" "$ROOT/current"
run "$C" "$now"; [[ $rc == 0 ]] || fail "после восстановления релиза импорт не идет"
# диспетчер: число аргументов
grep -A2 '^  content-import-ext)' "$here/echo-ctl" | grep -q '\[\[ \$# -eq 3 \]\]' || fail "content-import-ext не проверяет число аргументов"
grep -A2 '^  content-ext-prepare)' "$here/echo-ctl" | grep -q '\[\[ \$# -eq 1 \]\]' || fail "content-ext-prepare не проверяет число аргументов"
# сборка каталога настоящими скриптами доставки (упаковка и ext-remote.sh от echo-deploy): файлы получают группу каталога, соседям не видны
pack=$here/../scripts/content_ext_pack.py; remote=$here/../scripts/content-repo/ext-remote.sh
rmt() { runuser -u nobody -- env EXT_ROOT="$EXT" bash -s -- "$@" < "$remote"; }
deliver() {  # deliver SHA: упаковка $T/src относительно лежащего на сервере, куски, сборка; итог упаковки в $T/packed
  local full up base
  rmt have > "$T/have" || fail "список файлов сервера не получен"
  base=$(sed -n '1s/^base //p' "$T/have")
  python3 -I "$pack" "$T/src" "$T/src.tgz" 1765700000 "$T/have" > "$T/packed" || fail "упаковка: $(cat "$T/packed")"
  full=$(sha256sum < "$T/src.tgz" | cut -d' ' -f1); up=$EXT/$1.up-${full:0:12}
  runuser -u nobody -- mkdir "$up"; runuser -u nobody -- /bin/bash -c 'cat > "$1/p.0000"' _ "$up" < "$T/src.tgz"
  rmt build "$1" "${base:-none}" "$full" || fail "сборка каталога $1"
}
art() { mkdir -p "$T/src/content/$1/2026-12"; printf 'x\n' > "$T/src/content/$1/2026-12/$2.md"; }
art kuhni 01-kak-vybrat; mkdir "$T/src/content/kuhni/2026-12/channels"; printf 'x\n' > "$T/src/content/kuhni/2026-12/channels/01-kak-vybrat.tg.md"
rm -rf "${EXT:?}/"*; deliver "$B"
[[ -z "$(find "$EXT/$B" ! -gid "$CONTENT_ID" -print -quit)" ]] || fail "после сборки не все файлы в группе каталога: $(find "$EXT/$B" ! -gid "$CONTENT_ID" | head -3)"
! runuser -u daemon -- cat "$EXT/$B/content/kuhni/2026-12/01-kak-vybrat.md" >/dev/null 2>&1 || fail "посторонний читает собранную статью"
[[ -z "$(find "$EXT/$B" -mindepth 1 -maxdepth 1 ! -name content)" ]] || fail "в каталоге коммита остались списки доставки"
run "$B" "$now"; [[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "собранный каталог не импортирован"; }
grep -q 'channels/01-kak-vybrat.tg.md' "$T/py-calls" || fail "вариант из собранного каталога не попал в снимок"
# Issue 893: объем сверх прежнего предела 250 МБ доставляется, следующая доставка везет только новое, прошлый каталог потом можно удалить
for i in {1..27}; do
  art okna "$i-foto"; mkdir "$T/src/content/okna/2026-12/$i-foto.media"
  for j in {0..9}; do head -c 1048576 /dev/zero > "$T/src/content/okna/2026-12/$i-foto.media/p$j.png"; done
done
deliver "$A"; (( $(find "$EXT/$A" -type f -printf '%s\n' | awk '{ s += $1 } END { print s }') > 262144000 )) || fail "проверочный объем не больше 250 МБ"
run "$A" "$now"; [[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "объем сверх 250 МБ не импортирован"; }
[[ "$(tr ' ' '\n' < "$T/py-calls" | grep -c '\.png$')" == 270 ]] || fail "в снимок попали не все картинки"
art kuhni 02-novaya; deliver "$C"
grep -qx 'в архиве файлов: 1, байт: 2; уже на сервере: 299' "$T/packed" || fail "вторая доставка везет не только новое: $(cat "$T/packed")"
rm -rf "${EXT:?}/$A" "${EXT:?}/$B"
run "$C" "$now"; [[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "каталог, собранный из прошлого, не импортирован"; }
[[ "$(tr ' ' '\n' < "$T/py-calls" | grep -c '\.png$')" == 270 ]] || fail "картинки прошлой доставки потеряны"
noleak "доставка сверх 250 МБ"
# места нет под две копии снимка, рост базы и запас: отказ до снимка, в канале только числа; ровно хватает: идет
size=$(find "$EXT/$C" -type f -printf '%s\n' | awk '{ s += $1 } END { printf "%.0f", s }')
FREE=$((3 * size + EXT_DISK_RESERVE - 1)); run "$C" "$now"
[[ $rc != 0 && ! -s $T/py-calls ]] || fail "импорт начат без места на диске"
grep -q 'мало места на диске' "$T/err" || fail "нет причины отказа по месту"; noleak "нет места"
FREE=$((FREE + 1)); run "$C" "$now"; [[ $rc == 0 ]] || fail "импорт отвергнут, когда места ровно хватает"
FREE=мусор; run "$C" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "неизвестное место на диске принято"
FREE=100000000000; rm -rf "$T/src"
echo "OK: доставка сверх 250 МБ"
# соседи по серверу (любой локальный пользователь, кроме echo-deploy и идентификатора копирования) статьи не читают даже по известному SHA
mkext "$A"
! runuser -u daemon -- cat "$EXT/$A/content/kuhni/2026-12/01-kak-vybrat.md" >/dev/null 2>&1 || fail "посторонний пользователь читает статью по SHA"
! runuser -u daemon -- ls "$EXT/$A" >/dev/null 2>&1 || fail "посторонний пользователь видит каталог коммита"
as_content cat "$EXT/$A/content/kuhni/2026-12/channels/01-kak-vybrat.tg.md" >/dev/null || fail "идентификатор копирования не читает статью"
[[ -z "$(find "$EXT/$A" ! -gid "$CONTENT_ID" -print -quit)" ]] || fail "не все файлы получили группу каталога (setgid)"
# файл с основной группой echo-deploy (создан после снятия setgid) соседям тоже не виден, а копирование честно отказывает
runuser -u nobody -- /bin/bash -c 'umask 027; : > "$1/03-late.md"' _ "$EXT/$A/content/kuhni/2026-12"
! runuser -u daemon -- cat "$EXT/$A/content/kuhni/2026-12/03-late.md" >/dev/null 2>&1 || fail "посторонний читает файл без группы каталога"
run "$A" "$now"; [[ $rc != 0 && ! -s $T/py-calls ]] || fail "нечитаемый файл молча пропущен"; noleak "нечитаемый файл"
# пределы ech-content шире пределов релиза (вся история всех клиентов): 5100 записей проходят, а пределы релиза нет
EXTRA=5100 mkext "$C"
run "$C" "$now"; [[ $rc == 0 ]] || { tail -3 "$LOG" >&2; fail "5100 файлов ech-content отвергнуты"; }
( set -e; check_content_tree "$EXT/$C/content" ) >/dev/null 2>&1 && fail "пределы релиза приняли 5100 файлов"
[[ "$(sed -n 's/^EXT_MAX_ENTRIES=\([0-9]*\) EXT_MAX_BYTES=\([0-9]*\)$/\1 \2/p' "$here/echo-ctl")" == "50000 2147483648" ]] || fail "пределы ech-content в echo-ctl"
[[ "$(sed -n 's/^CT_MAX_ENTRIES=\([0-9]*\) CT_MAX_BYTES=\([0-9]*\)$/\1 \2/p' "$here/echo-ctl")" == "5000 52428800" ]] || fail "пределы релиза в echo-ctl изменились"
# снимок прерванного запуска (SIGKILL, перезагрузка) в /var/tmp убирается следующим импортом; чужие каталоги не трогаются
mkdir -m 0700 /var/tmp/echo-content.STALEtest; : > /var/tmp/echo-content.STALEtest/x.md
install -d -o nobody /var/tmp/echo-content.NOTROOT
run "$C" "$now"; [[ ! -e /var/tmp/echo-content.STALEtest ]] || fail "старый снимок не убран"
[[ -d /var/tmp/echo-content.NOTROOT ]] || fail "убран каталог не root"; rm -rf /var/tmp/echo-content.NOTROOT
# путь без импорта (в коммите нет внешних статей, purge): снимок убирает content-ext-prepare
mkdir -m 0700 /var/tmp/echo-content.STALEprep
( content_ext_prepare ) >/dev/null 2>&1 || fail "prepare не прошел"
[[ ! -e /var/tmp/echo-content.STALEprep ]] || fail "старый снимок не убран в content-ext-prepare"
# отметка из базы (Issue #622): после восстановления копии она старше отметки на диске, workflow должен снова импортировать вершину
ext_marker_write "$B" 1700000100 0 0
prep() { ( set -e; content_ext_prepare ) 2>/dev/null; }
DB_MARK="content-ext=$A ct=1700000000 missing=0 rc=0"; DB_MARK_RC=0
[[ "$(prep)" == "$DB_MARK" ]] || fail "prepare не берет отметку из базы: $(prep)"
DB_MARK="content-ext=нет"; [[ "$(prep)" == "content-ext=нет" ]] || fail "в базе отметки нет, а prepare печатает диск: $(prep)"
# старый релиз (код 2), сбой базы (код 1), ответ неожиданного вида: отметка с диска, как раньше
for case in "2|content-ext=нет" "1|" "0|content-ext=$A ct=1 missing=0 rc=1" "0|content-ext=$A ct=1 missing=0 rc=0 kuhni" "0|мусор"; do
  DB_MARK_RC=${case%%|*}; DB_MARK=${case#*|}
  [[ "$(prep)" == "content-ext=$B ct=1700000100 missing=0 rc=0" ]] || fail "prepare при ответе базы «$case»: $(prep)"
done
grep -q 'отметка ech-content из базы не прочитана' "$LOG" || fail "откат на отметку с диска не записан в журнал сервера"
# нет текущего релиза или окружения python: тоже диск, python не вызывается
DB_MARK="content-ext=$A ct=1700000000 missing=0 rc=0"; DB_MARK_RC=0
rm "$ROOT/current"; [[ "$(prep)" == "content-ext=$B ct=1700000100 missing=0 rc=0" ]] || fail "prepare без текущего релиза"; ln -sfn "releases/$R" "$ROOT/current"
mv "$VENVS/$vid" "$VENVS/x"; [[ "$(prep)" == "content-ext=$B ct=1700000100 missing=0 rc=0" ]] || fail "prepare без окружения python"; mv "$VENVS/x" "$VENVS/$vid"
DB_MARK=""; DB_MARK_RC=2
sed -n '/^  content-import)/,/exit "\$rc"/p' "$here/echo-ctl" | grep -q 'ECHO_IMPORT_SOURCE=release run_py_as_echo .* import-release' \
  || fail "content-import релиза без ECHO_IMPORT_SOURCE=release (отметка импорта в базе)"
# граница размера: ровно предел принят, на байт больше отказ (сумма размеров файлов)
mkdir -p "$T/sz/k/2026-12"; head -c 60 /dev/zero > "$T/sz/k/2026-12/01-a.md"; head -c 40 /dev/zero > "$T/sz/k/2026-12/02-b.md"
( set -e; CT_MAX_BYTES=100; check_content_tree "$T/sz" ) >/dev/null 2>&1 || fail "сумма ровно в предел отвергнута"
( set -e; CT_MAX_BYTES=99; check_content_tree "$T/sz" ) >/dev/null 2>&1 && fail "сумма на байт больше предела принята"
[[ ! -s $T/probe-leak ]] || { cat "$T/probe-leak" >&2; fail "снимок во время импорта открыт соседям по серверу"; }
grep -q 'chown root:"\$CONTENT_ID" "\$work"' "$here/echo-ctl" || fail "рабочий каталог снимка не передается группе идентификатора копирования"
echo "OK: content-import-ext"
echo "echo-ctl content-ext: все проверки прошли"
