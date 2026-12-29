#!/usr/bin/env bash
# Выкат под работающими таймерами (Issue 630, A12-10): служба, начатая до переключения current, до конца идет на коде своего
# релиза, даже если модули и файлы рядом с кодом она читает уже после переключения. Держится на том, что рабочий каталог
# юнита это current/api: ядро запоминает настоящий каталог, а `python -m` ставит его первым в sys.path.
# Команды запуска берутся из настоящих unit-файлов, python настоящий, пакет echo_api подставной.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
for v in old new; do
  p=$T/releases/$v/api/echo_api; mkdir -p "$p"
  echo same > "$T/releases/$v/api/requirements.lock"
  echo "$v" > "$p/data.txt"
  echo "V = '$v'" > "$p/late.py"
  cat > "$p/work.py" <<'PY'
import pathlib, sys
print("start", flush=True)
sys.stdin.readline()
from echo_api import late
print(late.V, (pathlib.Path(__file__).parent / "data.txt").read_text().strip())
PY
done
vid=$(sha256sum "$T/releases/old/api/requirements.lock" | cut -c1-40)
mkdir -p "$T/venvs/$vid/bin"; ln -s "$(command -v python3)" "$T/venvs/$vid/bin/python"
n=0
for unit in "$here/echo-api.service" "$here"/systemd/*.service; do
  grep -q '^ExecStart=.*/opt/echo/current' "$unit" || continue
  name=$(basename "$unit")
  dir=$(sed -n 's/^WorkingDirectory=-\{0,1\}//p' "$unit")
  [[ "$dir" == /opt/echo/current/api ]] || fail "$name: рабочий каталог '$dir', а не current/api"
  path=$(sed -n 's/^Environment=.*PYTHONPATH=\([^ ]*\).*/\1/p' "$unit")
  cmd=$(sed -n "s/^ExecStart=\/bin\/sh -c '\(.*\)'\$/\1/p" "$unit")
  # остается выбор окружения и запуск python -m; модуль службы заменяется подставным
  cmd=$(sed -E 's#^.*(exec /opt/echo/venvs/.*/bin/python) -m echo_api.*$#\1 -m echo_api.work#' <<< "$cmd")
  [[ "$cmd" == exec\ *" -m echo_api.work" ]] || fail "$name: не узнали команду запуска"
  ln -sfn "$T/releases/old" "$T/current"
  mkfifo "$T/in"
  ( cd "${dir/\/opt\/echo/$T}" && PYTHONPATH=${path/\/opt\/echo/$T} exec sh -c "${cmd//\/opt\/echo/$T}" ) < "$T/in" > "$T/out" 2>&1 &
  pid=$!
  exec 7> "$T/in"
  for _ in {1..100}; do grep -q start "$T/out" && break; sleep 0.1; done
  ln -s "$T/releases/new" "$T/next"; mv -T "$T/next" "$T/current"
  echo >&7; exec 7>&-
  wait "$pid" || fail "$name: $(cat "$T/out")"
  rm -f "$T/in"
  [[ "$(tail -n 1 "$T/out")" == "old old" ]] || fail "$name: после переключения релиза служба взяла чужой код: $(cat "$T/out")"
  n=$((n + 1))
done
(( n >= 6 )) || fail "проверено только $n служб"
echo "выкат под работающими таймерами: проверено служб $n"
