#!/usr/bin/env bash
# Разбор unit-файлов systemd (приемка PR 296): ошибка разбора (комментарий в конце строки, неизвестный параметр, неверное значение) означает,
# что параметр молча отброшен и защиты или предела времени нет. Проверяются все unit-файлы, которые ставят root-apply.sh и launch-setup.sh (маски ниже).
# Предупреждение «нет исполняемого файла» здесь не считается (оно зависит от сервера). Предупреждение «RuntimeMaxSec= has no effect» (oneshot, Issue 298) и
# отброшенный StartLimit* в [Service] (Issue 301) считаются ошибкой. У каждой службы Type=oneshot итоговый TimeoutStartSec должен быть конечным: для oneshot по умолчанию
# он бесконечный, и зависший запуск не останавливается никогда. Тип и итог читаются из дампа `SYSTEMD_LOG_LEVEL=debug systemd-analyze verify` (то, что systemd отбросил, в дамп
# не попадает), а не из текста файла. Дамп разный в systemd 255 (Ubuntu 24.04) и 259 (Ubuntu 26.04, runner и сервер): заголовок блока «-> Unit» или «→ Unit», поэтому язык
# и вывод фиксируются (LC_ALL=C, SYSTEMD_UTF8=0) и принимаются обе стрелки; если блока службы в дампе нет, это ошибка, а не «прошло».
set -uo pipefail
export LC_ALL=C SYSTEMD_UTF8=0
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command -v systemd-analyze >/dev/null || { echo "нет systemd-analyze"; exit 1; }
fail=0
shopt -s nullglob
units=("$here"/*.service "$here"/*.timer "$here"/systemd/*.service "$here"/systemd/*.timer "$here"/systemd/*.socket)
shopt -u nullglob
[[ ${#units[@]} -ge 11 && -e "$here/echo-api.service" && -e "$here/systemd/echo-notify.service" ]] || { echo "ОШИБКА: список unit-файлов неполон (${#units[@]})"; exit 1; }
for u in "${units[@]}"; do
  out=$(systemd-analyze verify --man=no "$u" 2>&1 || true)
  if grep -Eqi 'Failed to parse|Unknown (key name|section|lvalue)|Invalid|bad (unit file )?setting|Refusing|Ignoring|has no effect' <<< "$out"; then
    echo "ОШИБКА разбора в $(basename "$u"):"; grep -Ei 'Failed to parse|Unknown|Invalid|bad (unit file )?setting|Refusing|Ignoring|has no effect' <<< "$out" | sed 's/^/  /'
    fail=1
  fi
  if [[ $u == *.service ]]; then
    # итоговые значения именно этого unit: блок «-> Unit имя:» (systemd 255) или «→ Unit имя:» (259) в дампе
    dump=$(SYSTEMD_LOG_LEVEL=debug systemd-analyze verify --man=no "$u" 2>&1 || true)
    blk=$(awk -v n="$(basename "$u")" '
      $0 == "\t-> Unit " n ":" || $0 == "\t→ Unit " n ":" { f = 1; next }
      f && ($0 ~ /^\t-> Unit / || $0 ~ /^\t→ Unit /) { f = 0 }
      f { print }' <<< "$dump")
    typ=$(sed -n 's/^\t\tType: //p' <<< "$blk" | head -n1)
    if [[ -z $typ ]]; then
      echo "ОШИБКА: в дампе systemd-analyze нет блока службы $(basename "$u") (или в нем нет Type): итоговые значения не проверены"; fail=1
    elif [[ -e ${u%.service}.timer && $typ != oneshot ]]; then
      echo "ОШИБКА: служба $(basename "$u") под таймером должна быть Type=oneshot (итог: $typ): иначе предел TimeoutStartSec не действует как задумано"; fail=1
    elif [[ $typ == oneshot ]]; then
      tso=$(sed -n 's/^\t\tTimeoutStartSec: //p' <<< "$blk" | head -n1)
      if [[ -z $tso || $tso == infinity ]]; then
        echo "ОШИБКА: у oneshot $(basename "$u") нет конечного TimeoutStartSec (итог: ${tso:-не найден}), зависший запуск не остановится"; fail=1
      fi
    fi
    # постоянная служба (без таймера) должна запускаться после перезагрузки: без [Install] с WantedBy systemctl enable
    # ничего не делает, is-enabled дает static (приемка PR 684, Б2)
    if [[ ! -e ${u%.service}.timer ]] && ! awk '/^[[:space:]]*\[/ { sec = $0 } sec ~ /^\[Install\]/ && /^[[:space:]]*WantedBy[[:space:]]*=[[:space:]]*[^[:space:]]/ { f = 1 } END { exit !f }' "$u"; then
      echo "ОШИБКА: у службы $(basename "$u") без таймера нет [Install] с WantedBy: после перезагрузки она не запустится"; fail=1
    fi
  fi
  # предел перезапусков echo-api (Issue 301): в дамп systemd он не попадает, поэтому читается текст файла. Любое из имен StartLimitIntervalSec, StartLimitInterval и
  # StartLimitBurst (в [Service] systemd принимает старые имена и они меняют тот же предел), пробелы вокруг «=» допустимы; для каждого параметра действует ПОСЛЕДНЯЯ строка.
  # Условия: все они только в [Unit], интервал конечный и не ноль, число попыток больше нуля, последний Restart равен on-failure.
  if [[ $(basename "$u") == echo-api.service ]]; then
    sl=$(awk '
      /^[[:space:]]*\[/ { sec = $0; gsub(/[[:space:]]/, "", sec); next }
      /^[[:space:]]*(StartLimitIntervalSec|StartLimitInterval|StartLimitBurst|Restart)[[:space:]]*=/ {
        k = $0; sub(/[[:space:]]*=.*/, "", k); sub(/^[[:space:]]+/, "", k)
        v = $0; sub(/^[^=]*=[[:space:]]*/, "", v); sub(/[[:space:]]+$/, "", v)
        if (k == "StartLimitInterval") k = "StartLimitIntervalSec"
        print sec "\t" k "\t" v
      }' "$u")
    bad_sec=$(awk -F'\t' '$2 ~ /^StartLimit/ && $1 != "[Unit]"' <<< "$sl")
    [[ -z $bad_sec ]] || { echo "ОШИБКА: StartLimit* вне [Unit] в echo-api.service (старые имена в [Service] меняют тот же предел):"; sed 's/^/  /' <<< "$bad_sec"; fail=1; }
    iv=$(awk -F'\t' '$2 == "StartLimitIntervalSec" { v = $3 } END { print v }' <<< "$sl"); bu=$(awk -F'\t' '$2 == "StartLimitBurst" { v = $3 } END { print v }' <<< "$sl")
    rs=$(awk -F'\t' '$2 == "Restart" { v = $3 } END { print v }' <<< "$sl")
    [[ $iv =~ ^[1-9][0-9]*(s|min)?$ ]] || { echo "ОШИБКА: в echo-api.service нет конечного ненулевого StartLimitIntervalSec (итог: ${iv:-нет})"; fail=1; }
    [[ $bu =~ ^[1-9][0-9]*$ ]] || { echo "ОШИБКА: в echo-api.service нет StartLimitBurst числом больше нуля (итог: ${bu:-нет})"; fail=1; }
    [[ $rs == on-failure ]] || { echo "ОШИБКА: в echo-api.service последний Restart не on-failure (итог: ${rs:-нет})"; fail=1; }
  fi
  # комментарий в конце строки параметра: systemd его не понимает
  if grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | grep -v "ExecStart=" >/dev/null; then
    echo "ОШИБКА: комментарий в конце строки параметра в $(basename "$u"):"; grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | sed 's/^/  /'; fail=1
  fi
done
# Адрес журнала роботов держит сокет systemd всегда (приемка PR 684 на 7844742): без держателя при остановленной службе
# Caddy пишет записи журнала целиком в stderr (journald). Сокет на том же адресе, что вывод журнала в Caddyfile, с [Install];
# служба требует сокет и не имеет условий запуска (при невыполненном условии сокет срабатывал бы до предела и закрылся).
ab="$here/systemd/echo-ai-bots.service"; abs="$here/systemd/echo-ai-bots.socket"
caddy_addr=$(sed -n 's/^[[:space:]]*output net udp\/\([0-9.:]*\).*/\1/p' "$here/Caddyfile" | head -n1)
sock_addr=$(sed -n 's/^ListenDatagram=//p' "$abs" 2>/dev/null | head -n1)
if [[ -z $caddy_addr || $caddy_addr != "$sock_addr" ]]; then
  echo "ОШИБКА: адрес журнала роботов в Caddyfile (${caddy_addr:-нет}) не держит echo-ai-bots.socket (ListenDatagram=${sock_addr:-нет})"; fail=1
fi
if ! awk '/^[[:space:]]*\[/ { sec = $0 } sec ~ /^\[Install\]/ && /^WantedBy=sockets\.target/ { f = 1 } END { exit !f }' "$abs" 2>/dev/null; then
  echo "ОШИБКА: у echo-ai-bots.socket нет [Install] WantedBy=sockets.target: после перезагрузки адрес не занят"; fail=1
fi
grep -q '^Requires=echo-ai-bots.socket' "$ab" || { echo "ОШИБКА: echo-ai-bots.service не требует echo-ai-bots.socket"; fail=1; }
if grep -nE '^Also=' "$ab"; then
  echo "ОШИБКА: Also= у echo-ai-bots.service: systemctl disable службы выключил бы и сокет, после перезагрузки адрес свободен"; fail=1
fi
if grep -nE '^(Condition|Assert)[A-Za-z]*=' "$ab"; then
  echo "ОШИБКА: у echo-ai-bots.service условия запуска: запущенная сокетом служба не читала бы его, сокет закрылся бы после предела срабатываний"; fail=1
fi
if grep -nE '^(WorkingDirectory|EnvironmentFile)=[^-]' "$ab"; then
  echo "ОШИБКА: у echo-ai-bots.service обязательный каталог или файл окружения: до выката служба падала бы на старте"; fail=1
fi
(( fail == 0 )) && echo "unit-файлы разбираются без ошибок"
exit $fail
