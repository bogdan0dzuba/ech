#!/usr/bin/env bash
# Разбор unit-файлов systemd (приемка PR 296): ошибка разбора (комментарий в конце строки, неизвестный параметр, неверное значение) означает,
# что параметр молча отброшен и защиты или предела времени нет. Проверяются файлы, которые ставит root-apply.sh и launch-setup.sh.
# Предупреждения вида «нет исполняемого файла» и «RuntimeMaxSec не действует» здесь не считаются (первое зависит от сервера, второе Issue 298).
set -uo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command -v systemd-analyze >/dev/null || { echo "нет systemd-analyze"; exit 1; }
fail=0
units=("$here"/systemd/*.service "$here"/systemd/*.timer "$here/echo-backup.service" "$here/echo-backup.timer")
for u in "${units[@]}"; do
  out=$(systemd-analyze verify --man=no "$u" 2>&1 || true)
  if grep -Eqi 'Failed to parse|Unknown (key name|section|lvalue)|Invalid|bad setting|Ignoring' <<< "$(grep -v 'RuntimeMaxSec= has no effect' <<< "$out")"; then
    echo "ОШИБКА разбора в $(basename "$u"):"; grep -Ei 'Failed to parse|Unknown|Invalid|bad setting|Ignoring' <<< "$out" | grep -v 'RuntimeMaxSec= has no effect' | sed 's/^/  /'
    fail=1
  fi
  # комментарий в конце строки параметра: systemd его не понимает
  if grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | grep -v "ExecStart=" >/dev/null; then
    echo "ОШИБКА: комментарий в конце строки параметра в $(basename "$u"):"; grep -nE '^[A-Za-z]+=.*[[:space:]]#' "$u" | sed 's/^/  /'; fail=1
  fi
done
(( fail == 0 )) && echo "unit-файлы разбираются без ошибок"
exit $fail
