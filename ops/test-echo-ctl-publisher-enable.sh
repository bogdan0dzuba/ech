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

ROOT=$T/opt; FLAG=$T/api-enabled; ETC=$T/etc
mkdir -p "$ROOT/current/api" "$T/etc-systemd" "$ETC"
: > "$FLAG"
log() { echo "$*" >> "$T/log"; }
FUNC=${FUNC//\/etc\/systemd\/system\//$T\/etc-systemd\/}
SEC=$(printf 'k%.0s' {1..43}); printf 'ECHO_MARKER_SECRET=%s\n' "$SEC" > "$ETC/publisher.env"
: > "$T/etc-systemd/echo-publisher.service"; : > "$T/etc-systemd/echo-publisher.timer"
timeout() { shift 2; "$@"; }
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
    *" --show-cursor "*) echo "-- cursor: s=abc123;i=1" ;;
    *" -u "*) printf '%s\n' "$JOURNAL_U" "$JOURNAL" ;;
  esac
}
QUEUE=$'restore_hold no\nalerts_pending 0 oldest_age_s - max_tries 0\nattention_unknown_needs_human 0\nattention_failed 0\nalerts_overdue no'
QUEUE_RC=0
publisher_queue() { printf '%s\n' "$QUEUE"; return "$QUEUE_RC"; }
eval "$FUNC"
run() { : > "$T/log"; : > "$T/calls"; local rc=0; "$@" || rc=$?; echo "$rc"; }

# 1. publisher-run: успех, в журнал только Result, ExecMainStatus и счетчики «имя число»
JOURNAL=$'claimed 1\npublished 1\nindexnow_skipped 0\nERROR secret-client: токен отозван\nclient=Lida 3\nfoo bar\nclaimed 12345678901'
[[ "$(run publisher_run)" == 0 ]] || fail "run: код не 0"
grep -qxF 'publisher-run: Result=success ExecMainStatus=0' "$T/log" || fail "нет Result: $(cat "$T/log")"
for w in 'claimed 1' 'published 1' 'indexnow_skipped 0'; do grep -qxF "publisher-run: счетчик $w" "$T/log" || fail "нет счетчика $w"; done
grep -q 'secret-client\|Lida\|foo bar\|12345678901' "$T/log" && fail "в журнал попали строки не из белого списка"
grep -q '^systemctl start echo-publisher.service' "$T/calls" || fail "служба не запущена блокирующим start"
grep -q -- '--no-block' "$T/calls" && fail "start без ожидания"
grep -q 'enable' "$T/calls" && fail "publisher-run включил таймер"
grep -q '^journalctl -u echo-publisher.service --after-cursor=s=abc123;i=1 ' "$T/calls" || fail "журнал службы не читается после курсора: $(cat "$T/calls")"
grep -q '_SYSTEMD_INVOCATION_ID' "$T/calls" && fail "журнал по InvocationID (он может быть чужим)"
JOURNAL=''

# 2. служба упала, отвергнутый запуск, мусор в значениях systemd, неверный InvocationID
SC_RESULT=exit-code SC_STATUS=1 SC_START_RC=1 SC_NEWINV=fedcba9876543210fedcba9876543210
[[ "$(run publisher_run)" == 1 ]] || fail "сбой службы: код не 1"
grep -qxF 'publisher-run: Result=exit-code ExecMainStatus=1' "$T/log" || fail "сбой: нет Result"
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
SC_START_RC=1 FAKE_TIMEOUT_RC=124; [[ "$(run publisher_run)" == 2 ]] || fail "таймаут 124: код не 2"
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
grep -q 'признаков нового запуска нет' "$T/log" || fail "нет сообщения об отсутствии нового запуска"
# реальный случай сервера: после успешного oneshot свойства сброшены (ConditionResult=no, метка и InvocationID не менялись), а журнал службы показывает запуск и успех
SC_COND=no SC_NOEXEC=1 SC_RESULT='' SC_STATUS='' JOURNAL_U=$'Starting Echo AI: публикатор\nclaimed 4\npublished 0\nsecret-client token 12\nFinished Echo AI: публикатор\necho-publisher.service: Deactivated successfully.' JOURNAL=''
[[ "$(run publisher_run)" == 0 ]] || fail "запуск и успех только по журналу службы: код не 0: $(cat "$T/log")"
grep -qxF 'publisher-run: итог по журналу службы: успешно' "$T/log" || fail "нет итога по журналу службы"
for w in 'claimed 4' 'published 0'; do grep -qxF "publisher-run: счетчик $w" "$T/log" || fail "нет счетчика $w из журнала службы"; done
grep -q 'secret' "$T/log" && fail "посторонняя строка журнала службы попала в журнал Actions"
grep -q 'нет$\|не запускалась' "$T/log" && fail "успешный проход назван незапущенным"
grep -q '^journalctl --sync' "$T/calls" || fail "журнал не синхронизирован перед чтением"
SC_RESULT=success SC_STATUS=0
# журнал службы: ошибка службы; пропуск по условию; предел 40 счетчиков
JOURNAL_U=$'Starting Echo AI: публикатор\nechoerr 1\nechos 2\nechos.service: Failed with result \'exit-code\'.\nFailed to start Echo AI: публикатор'
[[ "$(run publisher_run)" == 1 ]] || fail "ошибка службы по журналу: код не 1"
grep -qxF 'publisher-run: итог по журналу службы: ошибка или не подтвержден' "$T/log" || fail "нет итога об ошибке"
JOURNAL_U=$'Condition check resulted in Echo AI: публикатор (secret-client) being skipped.\nsecret-client token leaked'
[[ "$(run publisher_run)" == 3 ]] || fail "пропуск по условию в журнале службы: код не 3"
grep -q 'условие службы не выполнено' "$T/log" || fail "нет сообщения об условии при пропуске по журналу"
grep -q 'secret' "$T/log" && fail "текст журнала службы попал в журнал Actions"
# пропуск по условию при ConditionResult=yes и признаках смены свойств: все равно не запускалась
SC_COND=yes SC_NOEXEC=0 JOURNAL_U=$'Condition check resulted in Echo AI: публикатор being skipped.'
[[ "$(run publisher_run)" == 3 ]] || fail "пропуск по журналу при сменившихся свойствах: код не 3"
SC_NOEXEC=1
[[ "$(run publisher_run)" == 3 ]] || fail "пропуск по журналу при ConditionResult=yes: код не 3"
# «being skipped» не про условие службы пропуском не считается (код 1: признаков запуска нет)
JOURNAL_U=$'Unit foo is being skipped by secret'
[[ "$(run publisher_run)" == 1 ]] || fail "посторонний being skipped принят за пропуск по условию"
# запуск виден только по смене InvocationID
SC_COND=yes SC_NOEXEC=1 SC_NEWINV=fedcba9876543210fedcba9876543210 JOURNAL_U=''
[[ "$(run publisher_run)" == 0 ]] || fail "смена InvocationID не признана запуском: $(cat "$T/log")"
SC_NEWINV=
JOURNAL_U=$(echo 'Starting x'; for a in {a..z}; do for b in a b; do echo "$a$b 1"; done; done)
run publisher_run >/dev/null
[[ "$(grep -c 'publisher-run: счетчик ' "$T/log")" == 40 ]] || fail "предел 40 счетчиков не соблюден: $(grep -c 'publisher-run: счетчик ' "$T/log")"
SC_COND=yes SC_NOEXEC=0 JOURNAL_U=''
# служба уже шла до вызова (повтор после кода 2, проход таймера): start ждет тот же проход, его итог показывается, код по Result
SC_ACTIVE=activating SC_NOEXEC=1 SC_COND=yes JOURNAL='claimed 3' JOURNAL_U=''
[[ "$(run publisher_run)" == 0 ]] || fail "присоединение к идущему проходу: код не 0: $(cat "$T/log")"
grep -qxF 'publisher-run: Result=success ExecMainStatus=0' "$T/log" || fail "нет итога идущего прохода"
grep -q 'дождались прохода, начатого ранее' "$T/log" || fail "нет пояснения про идущий проход"
grep -q 'признаков нового запуска нет' "$T/log" && fail "идущий проход принят за отсутствие запуска"
SC_ACTIVE=inactive
# значение запуска было пустым, стало 0: нового запуска нет (0 не число запуска)
SC_EXEC='' SC_NOEXEC=2 SC_COND=no
[[ "$(run publisher_run)" == 3 ]] || fail "пустое до и 0 после: код не 3"
SC_EXEC=0
[[ "$(run publisher_run)" == 3 ]] || fail "0 до и после: код не 3"
SC_EXEC=100 SC_COND=yes
SC_NOEXEC=0 JOURNAL_U='' JOURNAL=''

SC_NDR=no SC_STATUS_TXT=''
SC_COND=yes; [[ "$(run publisher_run)" == 0 ]] || fail "после возврата условий код не 0"

# 5. publisher-enable: успех только при успешном проходе, restore_hold no, alerts_overdue no, нет «неясно, вышла ли»
[[ "$(run publisher_enable)" == 0 ]] || fail "enable: код не 0 при выполненных условиях: $(cat "$T/log")"
grep -q '^systemctl enable --now echo-publisher.timer' "$T/calls" || fail "enable --now не вызван"
grep -q 'включен' "$T/log" || fail "нет строки о включении"
SC_TIMER_ENABLED=disabled SC_TIMER_ACTIVE=inactive
bad_enable() {  # bad_enable ОПИСАНИЕ: enable отказывает кодом 3 и не трогает таймер
  [[ "$(run publisher_enable)" == 3 ]] || fail "enable: $1: код не 3"
  grep -q 'systemctl enable' "$T/calls" && fail "enable: $1: таймер включен"; return 0
}
SC_INV=''; bad_enable "не было прохода"; SC_INV=0123456789abcdef0123456789abcdef
SC_RESULT=exit-code; bad_enable "последний проход с ошибкой"; SC_RESULT=success
SC_STATUS=1; bad_enable "статус не 0"; SC_STATUS=0
# проход еще идет: systemd при запуске сразу показывает новый InvocationID, Result=success, ExecMainStatus=0, но служба activating и главный процесс не завершен
SC_ACTIVE=activating SC_CODE=0; bad_enable "проход еще идет (activating)"
SC_ACTIVE=activating SC_CODE=1; bad_enable "служба activating"
SC_ACTIVE=inactive SC_CODE=0; bad_enable "главный процесс не завершен (ExecMainCode=0)"
SC_ACTIVE='' SC_CODE=''; bad_enable "состояние службы неизвестно"
SC_ACTIVE=inactive SC_CODE=1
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
