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
units=("$here"/*.service "$here"/*.timer "$here"/systemd/*.service "$here"/systemd/*.timer)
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
    elif [[ $typ == oneshot ]]; then
      tso=$(sed -n 's/^\t\tTimeoutStartSec: //p' <<< "$blk" | head -n1)
      if [[ -z $tso || $tso == infinity ]]; then
        echo "ОШИБКА: у oneshot $(basename "$u") нет конечного TimeoutStartSec (итог: ${tso:-не найден}), зависший запуск не остановится"; fail=1
      fi
    fi
  fi
  # комментарий в конце строки параметра: systemd его не понимает
  if grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | grep -v "ExecStart=" >/dev/null; then
    echo "ОШИБКА: комментарий в конце строки параметра в $(basename "$u"):"; grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | sed 's/^/  /'; fail=1
  fi
done
(( fail == 0 )) && echo "unit-файлы разбираются без ошибок"
exit $fail
