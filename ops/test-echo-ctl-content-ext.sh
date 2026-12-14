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
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" | tee -a "$LOG" >&2 || true; }
die() { log "ОШИБКА: $*"; exit 1; }
STATE=$T/state
ROOT=$T/opt; VENVS=$T/venvs; EXT=$ROOT/content-ext; EXT_OWNER=nobody
CONTENT_ID=$(sed -n 's/^CONTENT_ID=\([0-9]*\).*/\1/p' "$here/echo-ctl")
PUBLIC_CLIENTS=$(sed -n 's/^PUBLIC_CLIENTS="\([a-z0-9 -]*\)".*/\1/p' "$here/echo-ctl")
[[ "$PUBLIC_CLIENTS" == echo-ai ]] || fail "PUBLIC_CLIENTS в echo-ctl: «$PUBLIC_CLIENTS»"
[[ "$(sed -n 's/^EXT=//p;s/^EXT_OWNER=//p' "$here/echo-ctl" | tr '\n' ' ')" == '$ROOT/content-ext echo-deploy ' ]] || fail "EXT и EXT_OWNER в echo-ctl не /opt/echo/content-ext и echo-deploy"
SUBUID_FILE=$T/no-subuid; SUBGID_FILE=$T/no-subgid; NSSWITCH_FILE=$T/no-nsswitch
for fn in check_sha release_api lock_id check_content_tree id_taken subid_taken subid_files_only content_resolves content_id as_content \
          live_content_procs kill_content_procs snapshot_content content_clients_check ext_marker_file ext_marker ext_marker_write \
          content_ext_prepare content_import_ext; do
  def=$(sed -n "/^$fn() {/,/^}/p" "$here/echo-ctl")
  [[ -n $def ]] || def=$(grep -E "^$fn\(\) \{.*\}$" "$here/echo-ctl" || true)
  [[ -n $def ]] || fail "в echo-ctl нет функции $fn"
  eval "$def"
done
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
[[ "$(stat -c '%U %a' "$EXT")" == "nobody 711" ]] || fail "права каталога: $(stat -c '%U %a' "$EXT")"
ext_marker_write "$A" 1700000000 1 0
[[ "$( ( set -e; content_ext_prepare ) 2>/dev/null )" == "content-ext=$A ct=1700000000 missing=1 rc=0" ]] || fail "prepare не печатает отметку"
rm -f "$STATE/content-ext-imported"
chmod 0755 "$EXT"; ( set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "каталог 0755 принят"
[[ "$(stat -c %a "$EXT")" == 755 ]] || fail "права изменены молча"; chmod 0711 "$EXT"
chown root "$EXT"; ( set -e; content_ext_prepare ) >/dev/null 2>&1 && fail "чужой владелец принят"; chown nobody "$EXT"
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
run_py_as_echo() {  # подставной python: alembic на head; импорт печатает отчет с именами клиентов и файлов, как настоящий
  shift 2
  if [[ "$*" == "-m alembic current" ]]; then echo "abc123 (head)"; return 0; fi
  [[ $1 == -m && $2 == echo_api.publishing && $3 == import-release && $5 == --merge-sha ]] || { echo "неожиданный вызов: $*"; return 9; }
  printf '%s %s\n' "$6" "$(find "$4" -type f | sort | tr '\n' ' ')" >> "$T/py-calls"
  printf 'created\tkuhni\t2026-12/01-kak-vybrat.md\tkak-vybrat\t\n'
  printf 'created\tkuhni\t2026-12/channels/01-kak-vybrat.tg.md\t\t\n'
  printf 'skipped\tokna\tokna\t\tclient_missing\n'
  printf '%s\n' "$PY_SUMMARY"
  return "$PY_RC"
}
mkext() {  # mkext SHA [КЛИЕНТ...]: каталог коммита, как его кладет workflow (echo-deploy, a+rX)
  local s=$1 c; shift; rm -rf "${EXT:?}/$s"
  for c in "${@:-kuhni}"; do
    mkdir -p "$EXT/$s/content/$c/2026-12/channels"
    printf -- '---\ntitle: x\n---\nтекст\n' > "$EXT/$s/content/$c/2026-12/01-kak-vybrat.md"
    printf -- '---\narticle: 01-kak-vybrat\n---\nx\n' > "$EXT/$s/content/$c/2026-12/channels/01-kak-vybrat.tg.md"
  done
  chown -R nobody "$EXT/$s"; chmod -R a+rX "$EXT/$s"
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
mkext "$C"; : > "$EXT/$C/content/kuhni/2026-12/bad name.md"; : > "$LOG"; run "$C" "$now"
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
echo "OK: content-import-ext"
echo "echo-ctl content-ext: все проверки прошли"
