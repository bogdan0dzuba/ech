#!/usr/bin/env bash
# Issue 323: echo-ctl blog-export (функция blog_export, выгрузка по всем клиентам) и blog-articles SLUG (та же функция со SLUG,
# тексты статей одного блога, Issue #620): только текущий релиз, строго одна строка JSON,
# ошибки python только в журнал сервера (канал SSH уходит в публичный журнал Actions), сбой mktemp в контексте `|| rc=$?`,
# временные файлы не остаются. Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
LOG=$T/ctl.log
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^schema_state() {/,/^}/p; /^schema_gate() {/,/^}/p; /^blog_export() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t blog_export)" == function ]] || fail "функция blog_export не найдена в echo-ctl"

SHA=$(printf 'a%.0s' {1..40})
ROOT=$T/opt; VENVS=$T/venvs
mkdir -p "$ROOT/releases/$SHA/api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "неверный идентификатор релиза"; echo "$1" >> "$T/rel"; printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
MODE=ok
run_py_as_echo() {  # run_py_as_echo VID API args...
  shift 2
  echo "py: $*" >> "$T/calls"
  case "$*" in
    "-m alembic current") echo "${HEADS:-0037 (head)}"; return 0 ;;
    "-m echo_api.blog export-all")
      case "$MODE" in
        TERM|HUP|INT) echo '{"text":"client"}'; kill -"$MODE" "$BASHPID" ;;
        ok) echo '{"items":[{"client_id":"kuhni","host":"blog.kuhni.ru","state":"ready"}],"schema":2}' ;;
        three) echo '{"items":[],"schema":2}'; return 3 ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        leak) echo "postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; echo '{"ok":1}' ;;
        two) printf '{"a":1}\n{"b":2}\n' ;;
        text) echo 'Traceback (most recent call last)' ;;
        empty) : ;;
        nine) printf '{"x":"%s"}\n' "$(head -c 9000000 /dev/zero | tr '\0' a)" ;;
        big) printf '{"x":"%s"}\n' "$(head -c 68000000 /dev/zero | tr '\0' a)" ;;
      esac ;;
    "-m echo_api.blog articles "*)
      case "$MODE" in
        TERM|HUP|INT) echo '{"text":"client"}'; kill -"$MODE" "$BASHPID" ;;
        ok) echo '{"client_id":"kuhni","items":[],"schema":1,"skipped":0,"state":"ready"}' ;;
        three) echo '{"reason":"disabled","schema":1,"state":"not_ready"}'; return 3 ;;
        old) echo "использование: python -m echo_api.blog export-all | export <slug клиента>" >&2; return 2 ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        two) printf '{"a":1}\n{"b":2}\n' ;;
        nine) printf '{"x":"%s"}\n' "$(head -c 9000000 /dev/zero | tr '\0' a)" ;;
        huge) printf '{"x":"%s"}\n' "$(head -c 68000000 /dev/zero | tr '\0' a)" ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$T/log"
tmp_before=$(find /var/tmp -maxdepth 1 -name 'echo-blog.*' 2>/dev/null | wc -l)

# 1. обычный ответ и разбор текущего релиза
out=$(blog_export) || fail "выгрузка: код $?"
[[ "$out" == '{"items":[{"client_id":"kuhni","host":"blog.kuhni.ru","state":"ready"}],"schema":2}' ]] || fail "вывод изменен: $out"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз: $(cat "$T/rel")"
grep -q 'py: -m echo_api.blog export-all$' "$T/calls" || fail "модуль выгрузки не вызван"
# try КОМАНДА...: как в echo-ctl, где действует set -e; код в rc, вывод в $T/o и $T/e (в условии && набор -e отключается)
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }
# 2. любой код python кроме 0 это отказ (выгрузка всех клиентов не имеет «нечего выгружать»)
MODE=three; try blog_export
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "код 3 принят: rc=$rc"
# 3. сбой python: отказ; в канал SSH (публичный журнал) ни текста ошибки, ни адреса базы; в журнал сервера без пароля
: > "$LOG"
MODE=crash; try blog_export
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой python принят за успех (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *Traceback* && "$(cat "$T/e")" != *postgresql* ]] || fail "текст ошибки python в канале SSH: $(cat "$T/e")"
[[ "$(cat "$LOG")" != *TOPSECRET* && "$(cat "$LOG")" == *'postgresql+psycopg://***'* ]] || fail "журнал сервера: адрес базы с паролем или нет записи: $(cat "$LOG")"
MODE=leak; : > "$LOG"; try blog_export
[[ $rc -eq 0 && "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" != *postgresql* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "пароль базы в сообщении успешной выгрузки"
# 4. вывод не одна строка JSON
for m in two text empty big; do
  MODE=$m; try blog_export
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc)"
done
# 5. сбой mktemp: отказ даже в контексте `|| rc=$?` (там set -e не действует), в корень ничего не пишется
MODE=ok; : > "$T/calls"
mktemp() { return 1; }
rc=0; ( blog_export ) >"$T/o" 2>"$T/e" || rc=$?   # в контексте || набор -e не действует, как в echo-ctl
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой mktemp принят (rc=$rc)"
[[ ! -s "$T/calls" || "$(grep -c 'export-all' "$T/calls")" == 0 ]] || fail "python вызван без рабочего каталога"
mktemp() { echo ""; }
rc=0; ( blog_export ) >"$T/o" 2>"$T/e" || rc=$?   # в контексте || набор -e не действует, как в echo-ctl
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "пустой каталог mktemp принят (rc=$rc)"
unset -f mktemp
# 6. миграции не на head и нет окружения: отказ
HEADS="0024"; try blog_export; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "миграции не на head: принято"; unset HEADS
mv "$VENVS/vid" "$VENVS/vid.off"; try blog_export; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет окружения: принято"; mv "$VENVS/vid.off" "$VENVS/vid"
# 7. нет текущего релиза
rm "$ROOT/current"; try blog_export; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет текущего релиза: принято"
# 8. временные каталоги не остаются
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-blog.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "остался временный каталог в /var/tmp"
# 8а. blog-articles SLUG: модуль статей одного клиента; код 3 (блог не готов) отдается вместе с JSON; предел у обеих выгрузок 64 МБ
ln -sfn "$ROOT/releases/$SHA" "$ROOT/current"   # п. 7 убрал текущий релиз
: > "$T/calls"; MODE=ok
out=$(blog_export kuhni) || fail "статьи: код $?"
[[ "$out" == '{"client_id":"kuhni","items":[],"schema":1,"skipped":0,"state":"ready"}' ]] || fail "статьи: вывод изменен: $out"
grep -q 'py: -m echo_api.blog articles kuhni$' "$T/calls" || fail "модуль статей не вызван с именем клиента"
MODE=three; try blog_export kuhni
[[ $rc -eq 3 && "$(cat "$T/o")" == '{"reason":"disabled","schema":1,"state":"not_ready"}' ]] || fail "статьи: код 3 не передан (rc=$rc)"
# релиз без команды articles (выкат кода отстал от echo-ctl или откат): код 2 модуля это «тексты не готовы», код 3 с JSON
MODE=old; try blog_export kuhni
[[ $rc -eq 3 && "$(cat "$T/o")" == '{"reason":"release","schema":1,"state":"not_ready"}' ]] || fail "статьи: код 2 старого релиза не стал кодом 3 (rc=$rc)"
MODE=nine; try blog_export kuhni; [[ $rc -eq 0 && -s "$T/o" ]] || fail "статьи: 9 МБ не приняты (предел у статей 64 МБ)"
MODE=nine; try blog_export; [[ $rc -eq 0 && -s "$T/o" ]] || fail "выгрузка всех клиентов: 9 МБ не приняты (на 1000 клиентов карты занимают больше 6 МБ)"
for m in crash two huge; do
  MODE=$m; : > "$LOG"; try blog_export kuhni
  [[ $rc -ne 0 && $rc -ne 3 && ! -s "$T/o" ]] || fail "статьи: режим $m принят (rc=$rc)"
  [[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$LOG")" != *TOPSECRET* ]] || fail "статьи: пароль базы в канале или журнале"
done
: > "$T/calls"; MODE=ok
for bad in 'Kuhni' '../x' 'a;id' '-kuhni' '' "$(printf 'a%.0s' {1..64})"; do
  try blog_export "$bad"
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "статьи: неверное имя «$bad» принято"
done
[[ "$(grep -c 'articles' "$T/calls" || true)" == 0 ]] || fail "python вызван с неверным именем клиента"
# у выгрузки всех клиентов код 3 по-прежнему отказ (проверено в п. 2), а у статей это ответ
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-blog.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "статьи: остался временный каталог"
# 8б. сигнал во время выгрузки (обрыв SSH, остановка): каталог с текстами клиента не остается. Ловушки берутся из самих
# веток echo-ctl и выполняются в подоболочке, как в боевом вызове; python-заглушка шлет сигнал своей оболочке
for b in blog-export blog-articles; do
  traps=$(sed -n "/^  $b)/,/exit \"\$rc\" ;;/p" "$here/echo-ctl" | grep "trap " || true)
  [[ -n "$traps" ]] || fail "$b: в ветке нет ловушек очистки"
  [[ $b == blog-export ]] && arg=() || arg=(kuhni)
  for MODE in TERM HUP INT; do
    : > "$T/calls"
    set +e; ( set -e; eval "$traps"; rc=0; blog_export "${arg[@]}" || rc=$?; exit "$rc" ) >"$T/o" 2>"$T/e"; rc=$?; set -e
    grep -q "py: -m echo_api.blog " "$T/calls" || fail "$b, $MODE: выгрузка не дошла до python"
    [[ $rc -eq 1 && ! -s "$T/o" ]] || fail "$b, $MODE: сигнал не прервал выгрузку (rc=$rc)"
    [[ "$(find /var/tmp -maxdepth 1 -name 'echo-blog.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "$b, $MODE: остался временный каталог"
  done
done
# 9. ветка в echo-ctl: аргументы и код
grep -qE '^  blog-export\)' "$here/echo-ctl" && grep -q 'blog-export без аргументов' "$here/echo-ctl" || fail "в echo-ctl нет ветки blog-export"
sed -n '/^  blog-export)/,/exit "\$rc" ;;/p' "$here/echo-ctl" | grep -q 'blog_export || rc=\$?' || fail "вызов blog_export не в контексте || rc=\$?, как в echo-ctl (тест выше его моделирует)"
grep -qE '^  blog-articles\)' "$here/echo-ctl" && grep -q 'blog-articles SLUG: тексты статей' "$here/echo-ctl" || fail "в echo-ctl нет ветки blog-articles"
branch=$(sed -n '/^  blog-articles)/,/exit "\$rc" ;;/p' "$here/echo-ctl")
grep -q 'blog_export "\$2" || rc=\$?' <<<"$branch" || fail "вызов blog_export SLUG не в контексте || rc=\$?"
grep -q '\[\[ \$# -eq 2 \]\]' <<<"$branch" || fail "blog-articles: нет проверки числа аргументов"
echo "OK: blog-export, blog-articles"
