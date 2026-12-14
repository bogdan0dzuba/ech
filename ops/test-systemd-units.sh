#!/usr/bin/env bash
# Разбор unit-файлов systemd (приемка PR 296): ошибка разбора (комментарий в конце строки, неизвестный параметр, неверное значение) означает,
# что параметр молча отброшен и защиты или предела времени нет. Проверяются файлы, которые ставит root-apply.sh и launch-setup.sh.
# Предупреждение «нет исполняемого файла» здесь не считается (оно зависит от сервера). Предупреждение «RuntimeMaxSec= has no effect» (oneshot, Issue 298) и
# отброшенный StartLimit* в [Service] (Issue 301) считаются ошибкой. У каждой службы Type=oneshot итоговый TimeoutStartSec должен быть конечным: для oneshot по умолчанию
# он бесконечный, и зависший запуск не останавливается никогда. Итог читается из дампа `SYSTEMD_LOG_LEVEL=debug systemd-analyze verify` (параметр, который systemd отбросил, в дамп не попадает).
set -uo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command -v systemd-analyze >/dev/null || { echo "нет systemd-analyze"; exit 1; }
fail=0
units=("$here"/systemd/*.service "$here"/systemd/*.timer "$here/echo-backup.service" "$here/echo-backup.timer" "$here/echo-api.service")
[[ ${#units[@]} -ge 11 && -e "$here/echo-api.service" ]] || { echo "ОШИБКА: список unit-файлов неполон"; exit 1; }
for u in "${units[@]}"; do
  out=$(systemd-analyze verify --man=no "$u" 2>&1 || true)
  if grep -Eqi 'Failed to parse|Unknown (key name|section|lvalue)|Invalid|bad setting|Ignoring|has no effect' <<< "$out"; then
    echo "ОШИБКА разбора в $(basename "$u"):"; grep -Ei 'Failed to parse|Unknown|Invalid|bad setting|Ignoring|has no effect' <<< "$out" | sed 's/^/  /'
    fail=1
  fi
  if [[ $u == *.service ]] && grep -qE '^Type=oneshot[[:space:]]*$' "$u"; then
    # итоговое значение именно этого unit: блок «-> Unit имя:» в дампе
    dump=$(SYSTEMD_LOG_LEVEL=debug systemd-analyze verify --man=no "$u" 2>&1 || true)
    tso=$(awk -v n="$(basename "$u")" '$0 == "\t-> Unit " n ":" {f=1; next} f && /^\t-> Unit / {f=0} f && /^\t\tTimeoutStartSec: / {sub(/^[^:]*: /, ""); print; exit}' <<< "$dump")
    if [[ -z $tso || $tso == infinity ]]; then
      echo "ОШИБКА: у oneshot $(basename "$u") нет конечного TimeoutStartSec (итог: ${tso:-не найден}), зависший запуск не остановится"; fail=1
    fi
  fi
  # комментарий в конце строки параметра: systemd его не понимает
  if grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | grep -v "ExecStart=" >/dev/null; then
    echo "ОШИБКА: комментарий в конце строки параметра в $(basename "$u"):"; grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | sed 's/^/  /'; fail=1
  fi
done
(( fail == 0 )) && echo "unit-файлы разбираются без ошибок"
exit $fail
