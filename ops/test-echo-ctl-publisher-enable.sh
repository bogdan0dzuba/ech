#!/usr/bin/env bash
# Включение публикатора без SSH (решения 74, 98): echo-ctl publisher-run, publisher-enable, publisher-disable.
# Функции выполняются как есть; подменены systemctl, journalctl, timeout, log, publisher_queue (root и боевые каталоги не нужны).
set -Eeuo pipefail
export LC_ALL=C
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
FUNC=$(sed -n '/^PB_UNIT=/,/^TH_UNIT=/p' "$here/echo-ctl" | sed '$d')
for f in publisher_preflight publisher_run publisher_enable publisher_disable; do grep -q "^$f() {" <<< "$FUNC" || fail "$f не найдена в echo-ctl"; done
CTL=$here/echo-ctl
for c in publisher-run publisher-enable publisher-disable; do
  grep -q "^  $c)\$" "$CTL" || fail "ветки $c нет в echo-ctl"
  grep -q "$c" "$here/../.github/workflows/launch-api.yml" || fail "действия $c нет в launch-api.yml"
  grep -q "$c" <<< "$(sed -n '/^  \*) die "команды:/p' "$CTL")" || fail "$c нет в списке сообщения об ошибке"
done

ROOT=$T/opt; FLAG=$T/api-enabled; ETC=$T/etc; STATE=$T/state; PB_OK=$STATE/publisher-run-ok
mkdir -p "$ROOT/current/api" "$T/etc-systemd" "$ETC"
: > "$FLAG"
log() { echo "$*" >> "$T/log"; }
FUNC=${FUNC//\/etc\/systemd\/system\//$T\/etc-systemd\/}
SEC=$(printf 'k%.0s' {1..43}); printf 'ECHO_MARKER_SECRET=%s\n' "$SEC" > "$ETC/publisher.env"
: > "$T/etc-systemd/echo-publisher.service"; : > "$T/etc-systemd/echo-publisher.timer"
timeout() { shift 2; "$@"; }
# CI запускает этот тест без root: владельца root:root обычный пользователь назначить не может, права и путь проверяются как есть
install() {
  local a=()
  while (( $# )); do case "$1" in -o|-g) [[ "$2" == root ]] || fail "install: владелец не root"; shift 2 ;; *) a+=("$1"); shift ;; esac; done
  command install "${a[@]}"
}
SC_START_RC=0 SC_COND=yes SC_RESULT=success SC_STATUS=0 SC_INV=0123456789abcdef0123456789abcdef SC_ENABLE_RC=0 SC_TIMER_ENABLED=disabled SC_TIMER_ACTIVE=inactive SC_ACTIVE=inactive SC_CODE=1 SC_NOCHANGE=0 SC_NDR=no SC_STATUS_TXT='' SC_EXEC=100
systemctl() {
  echo "systemctl $*" >> "$T/calls"
  case "$1" in
    start) [[ -z "${SC_NEWINV:-}" ]] || SC_INV=$SC_NEWINV; case "${SC_NOEXEC:-0}" in 1) ;; 2) SC_EXEC=0 ;; *) SC_EXEC=$((SC_EXEC+1)) ;; esac; return "$SC_START_RC" ;;
    enable) if [[ $SC_ENABLE_RC == 0 && $SC_NOCHANGE != 1 ]]; then SC_TIMER_ENABLED=enabled; SC_TIMER_ACTIVE=active; fi; return "$SC_ENABLE_RC" ;;
    disable) if [[ $SC_ENABLE_RC == 0 && $SC_NOCHANGE != 1 ]]; then SC_TIMER_ENABLED=disabled; SC_TIMER_ACTIVE=inactive; fi; return "$SC_ENABLE_RC" ;;
    status) printf '%s\n' "$SC_STATUS_TXT" ;;
    cat) printf '[Unit]\nConditionPathExists=%s\nConditionPathExists=%s\nConditionPathExists=/nonexistent/echo-test-flag\n# ConditionPathExists=/commented secret\nConditionPathExists=/x-secret secret\nExecStart=/bin/sh -c secret\n' "$FLAG" "$ETC/publisher.env" ;;
    is-enabled) echo "$SC_TIMER_ENABLED" ;;
    is-active) echo "$SC_TIMER_ACTIVE" ;;
    show) case "$3" in
        ActiveState) echo "$SC_ACTIVE" ;; ExecMainCode) echo "$SC_CODE" ;; ConditionResult) echo "$SC_COND" ;; NeedDaemonReload) echo "$SC_NDR" ;; ExecMainStartTimestampMonotonic) echo "$SC_EXEC" ;; Result) echo "$SC_RESULT" ;; ExecMainStatus) echo "$SC_STATUS" ;; InvocationID) echo "$SC_INV" ;;
      esac ;;
  esac
}
JOURNAL=''
JOURNAL_U=''
journalctl() {
  echo "journalctl $*" >> "$T/calls"
  case " $* " in
    *" --show-cursor "*) [[ "${NOCURSOR:-0}" == 1 ]] || echo "-- cursor: s=abc123;i=1" ;;
    *" _PID=1 "*) printf '%s\n' "$JOURNAL_U" ;;          # записи самого systemd о службе
    *" _SYSTEMD_UNIT="*) printf '%s\n' "$JOURNAL" ;;   # вывод процесса службы
  esac
}
QUEUE=$'restore_hold no\nalerts_pending 0 oldest_age_s - max_tries 0\nattention_unknown_needs_human 0\nattention_failed 0\nalerts_overdue no'
QUEUE_RC=0
# publisher-enable просит refuse: на базе новее кода (откат через миграцию) сводки нет и таймер не включается (Issue 630)
publisher_queue() { [[ "$*" == refuse ]] || return 1; printf '%s\n' "$QUEUE"; return "$QUEUE_RC"; }
eval "$FUNC"
run() { : > "$T/log"; : > "$T/calls"; local rc=0; "$@" || rc=$?; echo "$rc"; }

mark() {  # mark [ВОЗРАСТ_с] [РЕЛИЗ]: отметка успешного прохода как ее пишет publisher-run
  mkdir -p "$STATE"; rm -f "$PB_OK"
  printf 'ok %s %s\n' "$(( $(date +%s) - ${1:-60} ))" "${2:-$(publisher_release)}" > "$PB_OK"
}

# 1. publisher-run: успех, в журнал только Result, ExecMainStatus и счетчики «имя число»
JOURNAL=$'claimed 1\npublished 1\nindexnow_skipped 0\nERROR secret-client: токен отозван\nclient=Lida 3\nfoo bar\nclaimed 12345678901'
[[ "$(run publisher_run)" == 0 ]] || fail "run: код не 0"
grep -qxF 'publisher-run: Result=success ExecMainStatus=0' "$T/log" || fail "нет Result: $(cat "$T/log")"
for w in 'claimed 1' 'published 1' 'indexnow_skipped 0'; do grep -qxF "publisher-run: счетчик $w" "$T/log" || fail "нет счетчика $w"; done
grep -q 'secret-client\|Lida\|foo bar\|12345678901' "$T/log" && fail "в журнал попали строки не из белого списка"
grep -q '^systemctl start echo-publisher.service' "$T/calls" || fail "служба не запущена блокирующим start"
grep -q -- '--no-block' "$T/calls" && fail "start без ожидания"
grep -q 'enable' "$T/calls" && fail "publisher-run включил таймер"
grep -q '^journalctl _PID=1 UNIT=echo-publisher.service --after-cursor=s=abc123;i=1 ' "$T/calls" || fail "записи systemd не читаются после курсора: $(cat "$T/calls")"
grep -q '^journalctl _SYSTEMD_UNIT=echo-publisher.service --after-cursor=s=abc123;i=1 ' "$T/calls" || fail "вывод службы не читается после курсора"
grep -q '_SYSTEMD_INVOCATION_ID' "$T/calls" && fail "журнал по InvocationID (он может быть чужим)"
[[ -f "$PB_OK" && ! -L "$PB_OK" ]] || fail "после успешного прохода нет отметки"
[[ "$(cut -d' ' -f1,3 "$PB_OK")" == "ok $(publisher_release)" ]] || fail "в отметке не тот релиз: $(cat "$PB_OK")"
[[ "$(cut -d' ' -f2 "$PB_OK")" =~ ^[0-9]{10}$ ]] || fail "в отметке нет времени"
[[ "$(stat -c %a "$PB_OK")" == 644 ]] || fail "права отметки не 0644: $(stat -c %a "$PB_OK")"
JOURNAL=''

# 2. служба упала, отвергнутый запуск, мусор в значениях systemd, неверный InvocationID
SC_RESULT=exit-code SC_STATUS=1 SC_START_RC=1 SC_NEWINV=fedcba9876543210fedcba9876543210
[[ "$(run publisher_run)" == 1 ]] || fail "сбой службы: код не 1"
grep -qxF 'publisher-run: Result=exit-code ExecMainStatus=1' "$T/log" || fail "сбой: нет Result"
[[ ! -e "$PB_OK" ]] || fail "отметка успеха не снята после ошибки службы"
SC_RESULT=success SC_STATUS=0 SC_START_RC=1 SC_NEWINV='' SC_NOEXEC=1; JOURNAL='claimed 1'
[[ "$(run publisher_run)" == 1 ]] || fail "отвергнутый запуск: код не 1"
grep -q 'запуск не удался' "$T/log" || fail "нет сообщения «запуск не удался»"
grep -q 'claimed\|publisher-run: Result=' "$T/log" && fail "показан итог прошлого прогона: $(cat "$T/log")"
SC_START_RC=0 SC_NOEXEC=0; JOURNAL=''
SC_RESULT='success; echo secret' SC_STATUS='0 secret'
[[ "$(run publisher_run)" == 1 ]] || fail "неверный формат Result: код не 1"
grep -q secret "$T/log" && fail "произвольный текст из systemctl попал в журнал"
SC_RESULT=success SC_STATUS=0

# 3. таймаут ожидания: 2 (выход команды 0), служба не останавливается
timeout() { shift 2; "$@" || return "${FAKE_TIMEOUT_RC:-0}"; }
mark   # прежняя отметка успеха: проход, начатый этой командой, еще идет, итог неизвестен, отметка снимается
SC_START_RC=1 FAKE_TIMEOUT_RC=124; [[ "$(run publisher_run)" == 2 ]] || fail "таймаут 124: код не 2"
[[ ! -e "$PB_OK" ]] || fail "отметка успеха осталась при незавершенном ожидании прохода"
grep -q 'systemctl stop\|systemctl kill' "$T/calls" && fail "служба остановлена по таймауту ожидания"
FAKE_TIMEOUT_RC=137; [[ "$(run publisher_run)" == 2 ]] || fail "таймаут 137: код не 2"
SC_START_RC=0 FAKE_TIMEOUT_RC=0; timeout() { shift 2; "$@"; }

# 4. отказы до запуска (общие для run и enable): нет флага API, симлинк-флаг, нет релиза, нет unit-файлов, нет или пустой ключ, симлинк ключа, условие службы
for fn in publisher_run publisher_enable; do
  mv "$FLAG" "$T/flag.off"; [[ "$(run $fn)" == 3 ]] || fail "$fn: нет флага API: код не 3"
  grep -q 'systemctl start\|systemctl enable' "$T/calls" && fail "$fn: действие без разрешения API"
  ln -s "$T/flag.off" "$FLAG"; [[ "$(run $fn)" == 3 ]] || fail "$fn: флаг-симлинк принят"; rm -f "$FLAG"; mv "$T/flag.off" "$FLAG"
  mv "$ROOT/current/api" "$T/api.off"; [[ "$(run $fn)" == 3 ]] || fail "$fn: нет релиза"; mv "$T/api.off" "$ROOT/current/api"
  for u in service timer; do
    mv "$T/etc-systemd/echo-publisher.$u" "$T/unit.off"; [[ "$(run $fn)" == 3 ]] || fail "$fn: нет unit $u"
    grep -q 'systemctl start\|systemctl enable' "$T/calls" && fail "$fn: действие без unit-файла $u"
    ln -s "$T/unit.off" "$T/etc-systemd/echo-publisher.$u"; [[ "$(run $fn)" == 3 ]] || fail "$fn: unit $u симлинком принят"
    grep -q 'systemctl start\|systemctl enable' "$T/calls" && fail "$fn: действие при unit $u симлинком"
    rm -f "$T/etc-systemd/echo-publisher.$u"; mv "$T/unit.off" "$T/etc-systemd/echo-publisher.$u"
  done
  mv "$ETC/publisher.env" "$T/env.off"; [[ "$(run $fn)" == 3 ]] || fail "$fn: нет publisher.env"
  : > "$ETC/publisher.env"; [[ "$(run $fn)" == 3 ]] || fail "$fn: пустой publisher.env принят"
  printf 'ECHO_MARKER_SECRET=short\n' > "$ETC/publisher.env"; [[ "$(run $fn)" == 3 ]] || fail "$fn: короткий ключ принят"
  grep -q 'short' "$T/log" && fail "значение ключа в журнале"
  rm -f "$ETC/publisher.env"; ln -s "$T/env.off" "$ETC/publisher.env"; [[ "$(run $fn)" == 3 ]] || fail "$fn: симлинк publisher.env принят"
  rm -f "$ETC/publisher.env"; mv "$T/env.off" "$ETC/publisher.env"
done
SC_NOEXEC=1 JOURNAL_U=$'Condition check resulted in Echo AI: публикатор (secret-client) being skipped.\nsecret-client token leaked\nPython traceback secret' SC_COND=no SC_NDR=yes SC_STATUS_TXT=$'Condition: start condition failed\n           └─ ConditionPathExists=/var/lib/echo/x-flag was not met\nConditionPathExists=/a?b=secret was not met\n/bin/sh: secret-client token ConditionPathExists=/in-journal was not met\n/bin/sh: ConditionPathExists=/in-journal2 was not met'; [[ "$(run publisher_run)" == 3 ]] || fail "условие службы не выполнено: код не 3 (успех-пустышка)"
grep -q 'условие службы не выполнено' "$T/log" || fail "нет объяснения про условие"
grep -qxF 'publisher-run: служба загружена до последней замены unit-файла (NeedDaemonReload): yes' "$T/log" || fail "нет NeedDaemonReload: $(cat "$T/log")"
grep -qxF 'publisher-run: systemd: не выполнено ConditionPathExists=/var/lib/echo/x-flag' "$T/log" || fail "не названо условие из status: $(cat "$T/log")"
grep -qxF "publisher-run: условие $FLAG: путь есть" "$T/log" || fail "нет проверки пути флага"
grep -qxF 'publisher-run: условие /nonexistent/echo-test-flag: пути нет' "$T/log" || fail "нет проверки отсутствующего пути"
grep -q 'secret' "$T/log" && fail "в журнал попал посторонний текст status/cat"
grep -q 'in-journal' "$T/log" && fail "условие из середины строки status попало в журнал: $(cat "$T/log")"
grep -q '/commented\|/x-secret' "$T/log" && fail "строка cat не по шаблону попала в журнал"
grep -q '^systemctl status --no-pager --full --lines=0 echo-publisher.service' "$T/calls" || fail "status без --lines=0 (читается журнал службы): $(cat "$T/calls")"
SC_NDR='yes; secret' SC_STATUS_TXT=''; run publisher_run >/dev/null
grep -qxF 'publisher-run: служба загружена до последней замены unit-файла (NeedDaemonReload): неизвестно' "$T/log" || fail "значение NeedDaemonReload не из yes|no не заменено: $(cat "$T/log")"
grep -q secret "$T/log" && fail "посторонний текст NeedDaemonReload попал в журнал"
grep -qF 'Skipped=yes' "$T/log" || fail "признак пропуска по условию не показан: $(cat "$T/log")"
grep -q 'secret' "$T/log" && fail "текст журнала службы попал в журнал Actions"
SC_NOEXEC=0 JOURNAL_U=''
# systemd показывает ConditionResult=no (значение по умолчанию у ни разу не запускавшейся службы), но запуск был: итог по Result, код 0
SC_COND=no JOURNAL='claimed 2'
[[ "$(run publisher_run)" == 0 ]] || fail "ConditionResult=no при состоявшемся запуске: код не 0: $(cat "$T/log")"
grep -qxF 'publisher-run: Result=success ExecMainStatus=0' "$T/log" || fail "нет итога при ConditionResult=no и запуске"
grep -qxF 'publisher-run: счетчик claimed 2' "$T/log" || fail "нет счетчика при ConditionResult=no и запуске"
grep -qF 'ConditionResult=no' "$T/log" || fail "нет признаков запуска при ConditionResult=no"
grep -qF 'ExecMainStartTimestamp изменился=да' "$T/log" || fail "нет признака смены метки запуска"
# нового запуска нет (журнал службы пуст, свойства не менялись), ConditionResult=yes: итог не выдается за новый, код 1
SC_COND=yes SC_NOEXEC=1 JOURNAL='' JOURNAL_U=''
[[ "$(run publisher_run)" == 1 ]] || fail "нет нового запуска: код не 1"
grep -q 'publisher-run: Result=\|счетчик' "$T/log" && fail "итог прошлого прохода показан как новый"
grep -q 'запуск не подтвержден' "$T/log" || fail "нет сообщения о неподтвержденном запуске"
[[ ! -e "$PB_OK" ]] || fail "отметка успеха осталась при неподтвержденном запуске"
# реальный случай сервера: после успешного oneshot свойства сброшены (ConditionResult=no, метка и InvocationID не менялись), а журнал показывает запуск и успех
SC_COND=no SC_NOEXEC=1 SC_RESULT='' SC_STATUS='' JOURNAL_U=$'Starting Echo AI: публикатор...\nFinished Echo AI: публикатор.\necho-publisher.service: Deactivated successfully.' JOURNAL=$'claimed 4\npublished 0\nsecret-client token 12\nechoerr: Failed with result x'
[[ "$(run publisher_run)" == 0 ]] || fail "запуск и успех только по журналу службы: код не 0: $(cat "$T/log")"
grep -qxF 'publisher-run: итог по журналу службы: успешно' "$T/log" || fail "нет итога по журналу службы"
for w in 'claimed 4' 'published 0'; do grep -qxF "publisher-run: счетчик $w" "$T/log" || fail "нет счетчика $w из журнала службы"; done
grep -q 'secret' "$T/log" && fail "посторонняя строка журнала службы попала в журнал Actions"
grep -q 'не запускалась' "$T/log" && fail "успешный проход назван незапущенным"
grep -q '^journalctl --sync' "$T/calls" || fail "журнал не синхронизирован перед чтением"
SC_RESULT=success SC_STATUS=0
# вывод процесса службы («Failed with result» в его строках) успех не отменяет: признаки только из записей systemd
JOURNAL=$'Failed with result 1\nStarting hacked\nFinished hacked'
[[ "$(run publisher_run)" == 0 ]] || fail "строки вывода процесса изменили итог: $(cat "$T/log")"
JOURNAL=''
# «Deactivated successfully» без «Finished» тоже успех, «Failed to start» без «Failed with result» сбой
JOURNAL_U=$'Starting x\necho-publisher.service: Deactivated successfully.'
[[ "$(run publisher_run)" == 0 ]] || fail "Deactivated successfully не признано успехом"
grep -qxF 'publisher-run: итог по журналу службы: успешно' "$T/log" || fail "итог не по журналу при Deactivated successfully"
JOURNAL_U=$'Starting x\nFailed to start Echo AI: публикатор.'
[[ "$(run publisher_run)" == 1 ]] || fail "Failed to start не признан сбоем"
# ошибка важнее успеха при любом порядке записей (два прохода: таймер и ручной)
JOURNAL_U=$'Starting x\nFailed with result \'exit-code\'.\nStarting x\nFinished x.'
[[ "$(run publisher_run)" == 1 ]] || fail "Failed раньше Finished: код не 1"
JOURNAL_U=$'Starting x\nFinished x.\nStarting x\nFailed with result \'exit-code\'.'
[[ "$(run publisher_run)" == 1 ]] || fail "Failed после Finished: код не 1"
# start вернул 1, в журнале только «Starting», свойства по умолчанию: успех не засчитывается
JOURNAL_U=$'Starting x' SC_START_RC=1
[[ "$(run publisher_run)" == 1 ]] || fail "start с кодом 1 при записи Starting: код не 1: $(cat "$T/log")"
grep -q 'итог по журналу службы: успешно\|итог по свойствам systemd: успешно' "$T/log" && fail "ложный успех при коде start 1"
[[ ! -e "$PB_OK" ]] || fail "отметка успеха при коде start 1"
SC_START_RC=0
# нет записи о завершении, код start 0, свойства успешные: успех по свойствам с оговоркой
JOURNAL_U=$'Starting x'
[[ "$(run publisher_run)" == 0 ]] || fail "успех по свойствам без записи о завершении: код не 0"
grep -qxF 'publisher-run: итог по свойствам systemd: успешно (записи о завершении службы в журнале нет)' "$T/log" || fail "нет оговорки про итог по свойствам"
# журнал службы: ошибка, пропуск (обе формы строки systemd), пределы
JOURNAL_U=$'Starting Echo AI: публикатор\nechos.service: Failed with result \'exit-code\'.\nFailed to start Echo AI: публикатор'
[[ "$(run publisher_run)" == 1 ]] || fail "ошибка службы по журналу: код не 1"
grep -q 'итог: ошибка или не подтвержден' "$T/log" || fail "нет итога об ошибке"
for skipline in "echo-publisher.service - Echo AI: публикатор (secret-client) was skipped because of an unmet condition check (ConditionPathExists=/var/lib/echo/x)." "Condition check resulted in Echo AI: публикатор (secret-client) being skipped."; do
  JOURNAL_U=$skipline$'\nsecret-client token leaked'
  [[ "$(run publisher_run)" == 3 ]] || fail "пропуск по условию в журнале systemd: код не 3: $skipline"
  grep -q 'условие службы не выполнено' "$T/log" || fail "нет сообщения об условии при пропуске по журналу"
  grep -q 'secret' "$T/log" && fail "текст журнала службы попал в журнал Actions"
done
# пропуск при ConditionResult=yes и сменившихся свойствах: все равно не запускалась; присоединение к идущему проходу пропуск отменяет
SC_COND=yes SC_NOEXEC=0 JOURNAL_U=$'echo-publisher.service - X was skipped because of an unmet condition check (ConditionPathExists=/x).'
[[ "$(run publisher_run)" == 3 ]] || fail "пропуск по журналу при сменившихся свойствах: код не 3"
SC_NOEXEC=1
[[ "$(run publisher_run)" == 3 ]] || fail "пропуск по журналу при ConditionResult=yes: код не 3"
SC_ACTIVE=activating SC_COND=no
[[ "$(run publisher_run)" != 3 ]] || fail "присоединение к идущему проходу отменено записью о пропуске"
SC_ACTIVE=inactive SC_COND=yes
# «was skipped» не про условие пропуском не считается (код 1: признаков запуска нет)
JOURNAL_U=$'Unit foo is being skipped by secret'
[[ "$(run publisher_run)" == 1 ]] || fail "посторонний being skipped принят за пропуск по условию"
# запуск виден только по смене InvocationID
SC_COND=yes SC_NOEXEC=1 SC_NEWINV=fedcba9876543210fedcba9876543210 JOURNAL_U=''
[[ "$(run publisher_run)" == 0 ]] || fail "смена InvocationID не признана запуском: $(cat "$T/log")"
SC_NEWINV=
# курсор недоступен: чтение по времени, не с начала журнала
NOCURSOR=1 JOURNAL_U=$'Starting x\nFinished x.'
[[ "$(run publisher_run)" == 0 ]] || fail "без курсора: код не 0"
grep -qE '^journalctl _PID=1 UNIT=echo-publisher.service --since 20[0-9]{2}-[0-9]{2}-[0-9]{2} [0-9:]{8} ' "$T/calls" || fail "без курсора нет --since с датой запуска команды: $(cat "$T/calls")"
NOCURSOR=0
# предел 40 счетчиков
JOURNAL_U=$'Starting x\nFinished x.' JOURNAL=$(for a in {a..z}; do for b in a b; do echo "$a$b 1"; done; done)
run publisher_run >/dev/null
[[ "$(grep -c 'publisher-run: счетчик ' "$T/log")" == 40 ]] || fail "предел 40 счетчиков не соблюден: $(grep -c 'publisher-run: счетчик ' "$T/log")"
SC_COND=yes SC_NOEXEC=0 JOURNAL_U='' JOURNAL=''
# присоединение к идущему проходу: код start не 0 при joined итог не отменяет (проход мог закончиться успешно, а ожидание оборвать)
SC_ACTIVE=activating SC_NOEXEC=1 SC_COND=yes SC_START_RC=1 JOURNAL_U=$'Starting x\nFinished x.' JOURNAL=''
[[ "$(run publisher_run)" == 2 ]] || fail "присоединение к идущему проходу при коде start 1: код не 2: $(cat "$T/log")"
grep -qxF 'publisher-run: итог по журналу службы: успешно' "$T/log" || fail "итог идущего прохода при коде start 1 отменен"
SC_ACTIVE=inactive SC_START_RC=0 JOURNAL_U=''
# релиз сменился во время прохода: отметка не пишется (проход шел на прежнем релизе)
real_release=$(declare -f publisher_release)
publisher_release() { if [[ -e "$T/started" ]]; then printf rel-B; else printf rel-A; fi; }
systemctl_orig=$(declare -f systemctl)
eval "${systemctl_orig/systemctl ()/systemctl_real ()}"   # прежняя заглушка под другим именем: start помечает переключение релиза
systemctl() { if [[ "$1" == start ]]; then : > "$T/started"; fi; systemctl_real "$@"; }
rm -f "$T/started"; JOURNAL_U=$'Starting x\nFinished x.'
[[ "$(run publisher_run)" == 1 ]] || fail "смена релиза во время прохода: код не 1: $(cat "$T/log")"
grep -q 'релиз сменился во время прохода' "$T/log" || fail "нет сообщения о смене релиза"
[[ ! -e "$PB_OK" ]] || fail "отметка записана после смены релиза во время прохода"
rm -f "$T/started"; publisher_release() { printf unknown; }
[[ "$(run publisher_run)" == 1 ]] || fail "релиз не определен: код не 1"
[[ ! -e "$PB_OK" ]] || fail "отметка записана при неопределенном релизе"
rm -f "$T/started"; unset -f publisher_release systemctl; eval "$real_release"; eval "${systemctl_orig}"; JOURNAL_U=''
# сбой записи отметки: код 1, успех enable'у не подтверждается
JOURNAL_U=$'Starting x\nFinished x.'
mkdir -p "$T/ro"; chmod 0500 "$T/ro"
if [[ "$(id -u)" != 0 ]]; then
  STATE_SAVE=$STATE STATE=$T/ro/state; PB_OK=$STATE/publisher-run-ok
  [[ "$(run publisher_run)" == 1 ]] || fail "сбой записи отметки: код не 1"
  STATE=$STATE_SAVE; PB_OK=$STATE/publisher-run-ok
else
  # root обходит права каталога: сбой создает занятый файл на месте каталога состояния
  STATE_SAVE=$STATE; : > "$T/notdir"; STATE=$T/notdir/state; PB_OK=$STATE/publisher-run-ok
  [[ "$(run publisher_run)" == 1 ]] || fail "сбой записи отметки: код не 1: $(cat "$T/log")"
  grep -q 'отметка успеха не записана' "$T/log" || fail "нет сообщения о сбое записи отметки"
  STATE=$STATE_SAVE; PB_OK=$STATE/publisher-run-ok
fi
JOURNAL_U=''
# служба уже шла до вызова (повтор после кода 2, проход таймера): start ждет тот же проход, его итог показывается, код по Result
SC_ACTIVE=activating SC_NOEXEC=1 SC_COND=yes JOURNAL='claimed 3' JOURNAL_U=''
mark   # прежняя отметка снимается и при присоединении
[[ "$(run publisher_run)" == 2 ]] || fail "присоединение к идущему проходу: код не 2: $(cat "$T/log")"
[[ ! -e "$PB_OK" ]] || fail "отметка записана при присоединении к чужому проходу"
grep -q 'проход начат не этой командой' "$T/log" || fail "нет пояснения про чужой проход"
grep -qxF 'publisher-run: Result=success ExecMainStatus=0' "$T/log" || fail "нет итога идущего прохода"
grep -q 'дождались прохода, начатого ранее' "$T/log" || fail "нет пояснения про идущий проход"
grep -q 'запуск не подтвержден' "$T/log" && fail "идущий проход принят за отсутствие запуска"
SC_ACTIVE=inactive
# значение запуска было пустым, стало 0: нового запуска нет (0 не число запуска)
SC_EXEC='' SC_NOEXEC=2 SC_COND=no
[[ "$(run publisher_run)" == 1 ]] || fail "пустое до и 0 после: код не 1 (ConditionResult=no без записи о пропуске отказом не считается): $(cat "$T/log")"
SC_EXEC=0
[[ "$(run publisher_run)" == 1 ]] || fail "0 до и после: код не 1"
[[ ! -e "$PB_OK" ]] || fail "отметка успеха при незапущенной службе"
SC_EXEC=100 SC_COND=yes
SC_NOEXEC=0 JOURNAL_U='' JOURNAL=''

SC_NDR=no SC_STATUS_TXT=''
SC_COND=yes; [[ "$(run publisher_run)" == 0 ]] || fail "после возврата условий код не 0"

# 5. publisher-enable: успех только при отметке успешного прохода этого релиза, службе inactive, restore_hold no, alerts_overdue no, нет «неясно, вышла ли»
mark
[[ "$(run publisher_enable)" == 0 ]] || fail "enable: код не 0 при выполненных условиях: $(cat "$T/log")"
grep -q '^systemctl enable --now echo-publisher.timer' "$T/calls" || fail "enable --now не вызван"
grep -q 'включен' "$T/log" || fail "нет строки о включении"
SC_TIMER_ENABLED=disabled SC_TIMER_ACTIVE=inactive
bad_enable() {  # bad_enable ОПИСАНИЕ: enable отказывает кодом 3 и не трогает таймер
  [[ "$(run publisher_enable)" == 3 ]] || fail "enable: $1: код не 3: $(cat "$T/log")"
  grep -q 'systemctl enable' "$T/calls" && fail "enable: $1: таймер включен"; return 0
}
# свойства systemd после успешного oneshot сброшены (InvocationID пуст, ExecMainCode 0): enable их не требует, ему нужна отметка
SC_INV='' SC_CODE=0 SC_RESULT=success SC_STATUS=0
[[ "$(run publisher_enable)" == 0 ]] || fail "enable: сброшенные свойства systemd помешали включению: $(cat "$T/log")"
SC_TIMER_ENABLED=disabled SC_TIMER_ACTIVE=inactive SC_INV=0123456789abcdef0123456789abcdef SC_CODE=1
rm -f "$PB_OK"; bad_enable "не было прохода (нет отметки)"
mark; mv "$PB_OK" "$T/mk.real"; ln -s "$T/mk.real" "$PB_OK"; bad_enable "отметка симлинк на настоящий файл"; rm -f "$PB_OK" "$T/mk.real"
printf 'junk ok %s %s\n' "$(date +%s)" "$(publisher_release)" > "$PB_OK"; bad_enable "мусор перед отметкой"
publisher_release() { printf unknown; }
mark 60 unknown; bad_enable "и в отметке, и сейчас релиз неизвестен"
unset -f publisher_release; eval "$(sed -n '/^publisher_release() {/,/^}/p' "$here/echo-ctl")"
mark 2460; bad_enable "проход старше 40 минут: первый проход таймера дал бы запрет run_gap (Issue #622)"
mark -3000; bad_enable "время отметки в будущем"
mark 60 other-release; bad_enable "проход был на другом релизе"
mark 60 unknown; bad_enable "релиз отметки unknown"
printf 'ok 123 x extra\n' > "$PB_OK"; bad_enable "мусор в отметке"
printf 'ok %s rel; echo\n' "$(date +%s)" > "$PB_OK"; bad_enable "посторонние знаки в отметке"
mark
# служба должна быть остановлена в чистом состоянии
SC_ACTIVE=activating; bad_enable "проход еще идет (activating)"
SC_ACTIVE=failed; bad_enable "последний проход с ошибкой (failed)"
SC_ACTIVE=''; bad_enable "состояние службы неизвестно"
SC_ACTIVE=inactive
QUEUE=${QUEUE/restore_hold no/restore_hold yes}; bad_enable "запрет после восстановления"; QUEUE=${QUEUE/restore_hold yes/restore_hold no}
QUEUE=${QUEUE/alerts_overdue no/alerts_overdue yes}; bad_enable "просроченные оповещения"; QUEUE=${QUEUE/alerts_overdue yes/alerts_overdue no}
QUEUE=${QUEUE/attention_unknown_needs_human 0/attention_unknown_needs_human 2}; bad_enable "публикации ждут решения"; QUEUE=${QUEUE/attention_unknown_needs_human 2/attention_unknown_needs_human 0}
QUEUE_RC=1; bad_enable "сводка не собрана"; QUEUE_RC=0
QUEUE=${QUEUE/restore_hold no/}; bad_enable "нет строки restore_hold"; QUEUE=$'restore_hold no\n'${QUEUE#$'\n'}
QUEUE=$'restore_hold no\nalerts_overdue no'; bad_enable "нет строки attention (релиз без PR 688)"
QUEUE=$'restore_hold no\nalerts_pending 0 oldest_age_s - max_tries 0\nattention_unknown_needs_human 0\nattention_failed 0\nalerts_overdue no'
SC_ENABLE_RC=1; [[ "$(run publisher_enable)" == 1 ]] || fail "enable: сбой systemctl: код не 1"; SC_ENABLE_RC=0
SC_NOCHANGE=1; [[ "$(run publisher_enable)" == 1 ]] || fail "enable: код 0 без смены состояния таймера принят"; SC_NOCHANGE=0
grep -q 'включен (каждые' "$T/log" && fail "enable: сообщил о включении при неизменном таймере"
SC_TIMER_ENABLED=disabled; SC_TIMER_ACTIVE=inactive

# 6. publisher-disable
SC_TIMER_ENABLED=enabled SC_TIMER_ACTIVE=active
[[ "$(run publisher_disable)" == 0 ]] || fail "disable: код не 0"
grep -q '^systemctl disable --now echo-publisher.timer' "$T/calls" || fail "disable --now не вызван"
grep -q 'systemctl stop echo-publisher.service\|kill' "$T/calls" && fail "disable остановил идущую службу"
SC_ENABLE_RC=1; [[ "$(run publisher_disable)" == 1 ]] || fail "disable: сбой: код не 1"; SC_ENABLE_RC=0
SC_NOCHANGE=1; [[ "$(run publisher_disable)" == 1 ]] || fail "disable: код 0, но таймер остался включенным, принят"; SC_NOCHANGE=0
grep -q 'выключен$' "$T/log" && fail "disable: сообщил о выключении при включенном таймере"
SC_TIMER_ENABLED=enabled SC_TIMER_ACTIVE=active
mv "$T/etc-systemd/echo-publisher.timer" "$T/unit.off"; ln -s "$T/unit.off" "$T/etc-systemd/echo-publisher.timer"
[[ "$(run publisher_disable)" == 3 ]] || fail "disable: unit-файл таймера симлинком принят"
rm -f "$T/etc-systemd/echo-publisher.timer"; mv "$T/unit.off" "$T/etc-systemd/echo-publisher.timer"
mv "$T/etc-systemd/echo-publisher.timer" "$T/unit.off"; [[ "$(run publisher_disable)" == 3 ]] || fail "disable: нет unit"; mv "$T/unit.off" "$T/etc-systemd/echo-publisher.timer"

# 7. ветки команд: лишние аргументы, выход «еще идет» = 0
die() { echo "die: $*" >&2; exit 1; }
BR=$(sed -n '/^  publisher-run)$/,/^    exit "\$rc" ;;$/p' "$CTL" | sed '1d; $ s/ ;;$//')
[[ -n "$BR" ]] || fail "ветка publisher-run не извлечена"
for pair in 0:0 1:1 2:0 3:3; do
  fr=${pair%%:*} want=${pair##*:}; got=0
  ( set -- publisher-run; publisher_run() { return "$fr"; }; eval "$BR" ) >/dev/null 2>&1 || got=$?
  [[ "$got" == "$want" ]] || fail "выход publisher-run при коде функции $fr: $got, нужен $want"
done
for c in publisher-run publisher-enable publisher-disable; do
  B=$(sed -n "/^  $c)\$/,/^    exit \"\\\$rc\" ;;\$/p" "$CTL" | sed '1d; $ s/ ;;$//'); [[ -n "$B" ]] || fail "ветка $c не извлечена"
  got=0; ( set -- "$c" extra; eval "$B" ) >/dev/null 2>&1 || got=$?; [[ "$got" == 1 ]] || fail "$c: лишний аргумент принят"
done
echo "echo-ctl publisher-run/enable/disable: все проверки прошли"
