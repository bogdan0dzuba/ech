#!/usr/bin/env bash
# Решение 1988: echo-ctl ai-launch: ключи доходят до python только стандартным вводом, наружу (публичный журнал Actions) идут
# только строки «итог:» из закрытых слов. Root не нужен: python и релиз заменены заглушками.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
LOG=$T/ctl.log
eval "$(grep -E '^(log|die)\(\) \{' "$here/echo-ctl")"
eval "$(sed -n '/^ai_launch() {/,/^}/p; /^load_token_env() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t log)$(type -t die)$(type -t ai_launch)" == functionfunctionfunction ]] || fail "функции не найдены в echo-ctl"
ENC=$(printf 'k%.0s' {1..43}); ETC=$T/etc; mkdir "$ETC"; printf 'TOKEN_ENC_KEY=%s\n' "$ENC" > "$ETC/token.env"
SHA=$(printf 'c%.0s' {1..40}); ROOT=$T/opt; VENVS=$T/venvs
API=$ROOT/releases/$SHA/api
mkdir -p "$API/echo_api" "$VENVS/vid/bin"; ln -s "$ROOT/releases/$SHA" "$ROOT/current"; : > "$API/echo_api/ai_launch.py"
: > "$VENVS/vid/bin/python"; chmod +x "$VENVS/vid/bin/python"
release_api() { printf '%s' "$ROOT/releases/$1/api"; }
lock_id() { printf vid; }
schema_gate() { printf '%s' "$4" > "$T/gate"; }
SAY='итог: keys routerai=added_ok yandex=kept'; CODE=0
run_py_as_echo() {
  shift 2; printf '%s\n' "$@" > "$T/args"; env > "$T/env"; cat > "$T/stdin"
  [[ "${TOKEN_ENC_KEY:-}" == "$ENC" ]] || return 9
  printf '%s\n' "$SAY"; echo "Traceback postgresql://u:TOPSECRET@h client@kuhni.ru" >&2; return "$CODE"
}
W=octocat-bot:123456 S=0a1f SECRET=sk-secret-value-0123456789
try() { rm -f "$T"/{args,env,stdin,gate}; : > "$LOG"; rc=0; ( ai_launch "$@" ) > "$T/o" 2>&1 <<< "routerai=$SECRET" || rc=$?; }

# 1. ключи: ввод доходит целиком, в аргументах, окружении, выводе и журнале их нет
try keys - "$W"; [[ $rc == 0 ]] || fail "keys: код $rc $(cat "$T/o")"
[[ "$(cat "$T/stdin")" == "routerai=$SECRET" ]] || fail "ввод не дошел"
printf '%s\n' -m echo_api.ai_launch keys --who "$W" | cmp -s - "$T/args" || fail "аргументы: $(cat "$T/args")"
! grep -q "$SECRET" "$T/args" "$T/env" "$T/o" "$LOG" || fail "ключ вышел наружу"
! grep -qE "TOPSECRET|kuhni|Traceback|$ENC" "$T/o" || fail "посторонний вывод вышел наружу"
grep -q 'ai-launch keys: итог: keys routerai=added_ok yandex=kept$' "$T/o" || fail "итог: $(cat "$T/o")"
# 2. другим шагам ввод не нужен и не отдается; режим сервера берется из api-public.env, без строки или с чужой строкой off
for step in "probe $S" "rewrite -" "stop-probe -" "stop-rewrite -" "stop-pictures -" "status -"; do
  # shellcheck disable=SC2086
  try $step "$W"; [[ $rc == 0 && ! -s "$T/stdin" ]] || fail "$step: код $rc"
  grep -qx ECHO_AI_PROBE_MODE=off "$T/env" || fail "$step: режим не off"
  # выключение работает и на базе новее кода, остальное ждет выката
  want=refuse; [[ "$step" != stop-* ]] || want=allow
  [[ "$(cat "$T/gate")" == "$want" ]] || fail "$step: база новее кода: $(cat "$T/gate")"
done
printf 'ECHO_AI_PROBE_MODE=off\nECHO_AI_PROBE_MODE=live\n' > "$ETC/api-public.env"
try probe "$S" "$W"; grep -qx ECHO_AI_PROBE_MODE=live "$T/env" || fail "режим не live"
printf '%s\n' -m echo_api.ai_launch probe --who "$W" --site "$S" | cmp -s - "$T/args" || fail "аргументы probe: $(cat "$T/args")"
# 3. неверные аргументы до python не доходят
for bad in "probe - $W" "probe shop.ru $W" "probe ${S}0 $W" "keys $S $W" "status shop.ru $W" "stop - $W" "stop-probe $S $W" "stop-keys - $W" "status - octocat" "status - -x:1"; do
  # shellcheck disable=SC2086
  try $bad; [[ $rc != 0 && ! -e "$T/args" ]] || fail "аргументы приняты: $bad"
done
# 4. строка не по образцу не печатается, код python доходит
SAY="итог: keys routerai=client@kuhni.ru"; CODE=2
try keys - "$W"; [[ $rc == 2 ]] && ! grep -q kuhni "$T/o" && grep -q 'ответа нет' "$T/o" || fail "чужая строка: $rc $(cat "$T/o")"
# 5. релиз без команды и сервер без token.env: отказ до запуска
CODE=0; rm "$API/echo_api/ai_launch.py"; try status - "$W"; [[ $rc != 0 && ! -e "$T/args" ]] || fail "прежний релиз принят"
: > "$API/echo_api/ai_launch.py"; rm "$ETC/token.env"; try status - "$W"; [[ $rc != 0 && ! -e "$T/args" ]] || fail "без token.env принято"
# 6. workflow: секреты только у шага keys и только стандартным вводом
wf=$here/../.github/workflows/ai-launch.yml
grep -q 'options: \[status, keys, probe, rewrite, stop-probe, stop-rewrite, stop-pictures\]' "$wf" || fail "список шагов в workflow"
[[ "$(grep -c "inputs.step == 'keys' && secrets\.[A-Za-z_]* || ''" "$wf")" == 3 ]] || fail "ключи не привязаны к шагу keys"
[[ "$(grep -cE 'secrets\.(router_ai_ru|YANDEX)' "$wf")" == 3 ]] || fail "лишний ключ в workflow"
echo "OK: ai-launch"
