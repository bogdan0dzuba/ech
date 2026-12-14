#!/usr/bin/env bash
# Issue 323: echo-ctl blog-export (функция blog_export): только текущий релиз, разбор slug, строго одна строка JSON,
# коды 0 и 3, адрес базы не попадает в вывод, временные файлы не остаются. Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
die() { echo "die: $*" >&2; exit 1; }
log() { echo "log: $*" >> "$T/log"; }
eval "$(sed -n '/^blog_export() {/,/^}/p' "$here/echo-ctl")"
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
    "-m alembic current") echo "${HEADS:-0025 (head)}"; return 0 ;;
    "-m echo_api.blog export "*)
      case "$MODE" in
        ok) echo '{"client_id":"kuhni","host":"blog.kuhni.ru","schema":1,"state":"ready"}' ;;
        three) echo '{"reason":"not_verified","state":"not_ready"}'; return 3 ;;
        crash) echo "Traceback: postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; return 1 ;;
        leak) echo "postgresql+psycopg://echo_app:TOPSECRET@127.0.0.1:5432/echo" >&2; echo '{"ok":1}' ;;
        two) printf '{"a":1}\n{"b":2}\n' ;;
        text) echo 'Traceback (most recent call last)' ;;
        empty) : ;;
        big) printf '{"x":"%s"}\n' "$(head -c 1100000 /dev/zero | tr '\0' a)" ;;
      esac ;;
  esac
}
: > "$T/calls"; : > "$T/rel"; : > "$T/log"
tmp_before=$(find /var/tmp -maxdepth 1 -name 'echo-blog.*' 2>/dev/null | wc -l)

# 1. обычный ответ и разбор текущего релиза
out=$(blog_export kuhni) || fail "готовый блог: код $?"
[[ "$out" == '{"client_id":"kuhni","host":"blog.kuhni.ru","schema":1,"state":"ready"}' ]] || fail "вывод изменен: $out"
[[ "$(sort -u "$T/rel")" == "$SHA" ]] || fail "использован не текущий релиз: $(cat "$T/rel")"
grep -q 'py: -m echo_api.blog export kuhni$' "$T/calls" || fail "модуль выгрузки не вызван"
# try КОМАНДА...: как в echo-ctl, где действует set -e; код в rc, вывод в $T/o и $T/e (в условии && набор -e отключается)
try() { set +e; ( set -e; "$@" ) >"$T/o" 2>"$T/e"; rc=$?; set -e; }
# 2. код 3 передается, JSON выводится
MODE=three; try blog_export kuhni
[[ $rc -eq 3 && "$(cat "$T/o")" == *'"not_verified"'* ]] || fail "код 3 потерян: rc=$rc"
# 3. сбой python: отказ, адрес базы не показан
MODE=crash; try blog_export kuhni
[[ $rc -ne 0 && ! -s "$T/o" ]] || fail "сбой python принят за успех (rc=$rc)"
[[ "$(cat "$T/e")" != *TOPSECRET* && "$(cat "$T/e")" == *'postgresql+psycopg://***'* ]] || fail "адрес базы с паролем в выводе: $(cat "$T/e")"
MODE=leak; try blog_export kuhni
[[ $rc -eq 0 && "$(cat "$T/e")" != *TOPSECRET* ]] || fail "пароль базы в сообщении успешной выгрузки"
# 4. вывод не одна строка JSON
for m in two text empty big; do
  MODE=$m; try blog_export kuhni
  [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "режим $m: вывод принят (rc=$rc)"
done
# 5. неверный slug не доходит до python
MODE=ok; : > "$T/calls"
for bad in '' '../x' 'A' 'a b' '-x' 'x;y' "$(printf 'a%.0s' {1..64})" '$(id)'; do
  try blog_export "$bad"; [[ $rc -ne 0 ]] || fail "slug «$bad» принят"
done
[[ ! -s "$T/calls" ]] || fail "неверный slug дошел до python"
# 6. миграции не на head и нет окружения: отказ
HEADS="0024"; try blog_export kuhni; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "миграции не на head: принято"; unset HEADS
mv "$VENVS/vid" "$VENVS/vid.off"; try blog_export kuhni; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет окружения: принято"; mv "$VENVS/vid.off" "$VENVS/vid"
# 7. нет текущего релиза
rm "$ROOT/current"; try blog_export kuhni; [[ $rc -ne 0 && ! -s "$T/o" ]] || fail "нет текущего релиза: принято"
# 8. временные каталоги не остаются
[[ "$(find /var/tmp -maxdepth 1 -name 'echo-blog.*' 2>/dev/null | wc -l)" == "$tmp_before" ]] || fail "остался временный каталог в /var/tmp"
# 9. ветка в echo-ctl: аргументы и код
grep -qE '^  blog-export\)' "$here/echo-ctl" && grep -q 'нужен slug клиента' "$here/echo-ctl" || fail "в echo-ctl нет ветки blog-export"
echo "OK: blog-export"
