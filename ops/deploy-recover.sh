#!/usr/bin/env bash
# Сверка состояния сервера и откат после сбоя выката (Issue 372, замечание A-OPS-01). Запускается в GitHub Actions
# (не на сервере, не от root). Использование:
#   deploy-recover.sh after-failure <sha релиза> <sha предыдущего | none> <api_required 0|1>
#   deploy-recover.sh manual-rollback [<sha релиза>]   без sha на предыдущий релиз, с sha на любой отработавший (Issue #2049)
# Правило AGENTS.md: результат неизвестен, значит сначала сверить состояние, потом действовать. Поэтому решение
# принимается по фактическому `deploy-switch status` на сервере, а не по коду выхода шага: связь могла оборваться
# после переключения, и сервер мог откатить релиз сам (коды 10 и 11 команды switch только поясняют причину).
# Работает и со старым deploy-switch (без кодов 10 и 11, без отката при сбое перезапуска).
# База данных автоматически не откатывается (миграции только расширяющие, решение 21).
# После сверки страницы echo-ai.tech переводятся на текущий релиз: echo-ctl site-live-follow (решение 895, часть 5а).
# Тестовые подмены через окружение: SSH_BIN, CHECK_HEALTH, CHECK_API, MIGRATIONS, MIGRATION_GATE, STATUS_RETRIES, STATUS_DELAY.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SSH_BIN=${SSH_BIN:-ssh}
CHECK_HEALTH=${CHECK_HEALTH:-$here/check-health.sh}
CHECK_API=${CHECK_API:-$here/check-api.sh}
MIGRATIONS=${MIGRATIONS:-$here/../app/migrations/versions}
MIGRATION_GATE=${MIGRATION_GATE:-$here/../scripts/migration_gate.py}
# status ждет блокировку deploy-switch до 60 с, а переключение с возвратом держит ее до 8 минут (два перезапуска по 180 с и
# два ожидания ответа API по 60 с): 8 попыток это около 9 минут
STATUS_RETRIES=${STATUS_RETRIES:-8}
STATUS_DELAY=${STATUS_DELAY:-10}
SWITCH=/opt/echo/bin/deploy-switch
read -r -a SSH_ARGS <<< "${SSH_OPTS:-}"

summary() { if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then printf '%s\n' "$*" >> "$GITHUB_STEP_SUMMARY"; fi; }
err() { echo "::error::$*"; summary "### Нужен человек: $*"; }
remote() { "$SSH_BIN" "${SSH_ARGS[@]}" echo "$1"; }

CUR=""; PRV=""; RBK=""
read_status() {  # CUR, PRV и RBK (откаченный релиз, если previous указывает на него; прежний deploy-switch строку не печатает) из deploy-switch status; потеря связи повторяется, пустой ответ без current= не принимается
  local i out
  for ((i = 1; i <= STATUS_RETRIES; i++)); do
    if out=$(remote "sudo -n $SWITCH status" 2>/dev/null) && grep -q '^current=' <<< "$out" && grep -q '^previous=' <<< "$out"; then
      CUR=$(sed -n 's/^current=//p' <<< "$out" | head -n 1); PRV=$(sed -n 's/^previous=//p' <<< "$out" | head -n 1)
      RBK=$(sed -n 's/^rolledback=//p' <<< "$out" | head -n 1)
      return 0
    fi
    echo "состояние сервера не получено (попытка $i/$STATUS_RETRIES)"
    sleep "$STATUS_DELAY"
  done
  return 1
}

verify() {  # verify <sha | none> <api_required>: сайт и API отвечают версией релиза
  local want=$1 req=$2
  RETRIES=6 DELAY=5 "$CHECK_HEALTH" "$want" || return 1
  if [[ "$want" != none ]]; then RETRIES=6 DELAY=5 "$CHECK_API" "$want" "$req" || return 2; fi
}

api_required() {  # 1, если API уже включен на сервере (тогда версия API обязательна); сбой связи это отказ, а не «нет API»
  local rc=0 st
  remote 'test -x /opt/echo/bin/echo-ctl' || rc=$?
  if [[ "$rc" == 0 ]]; then
    st=$(remote 'sudo -n /opt/echo/bin/echo-ctl status') || { echo "::error::не удалось прочитать echo-ctl status" >&2; return 1; }
    if grep -q 'флаг-запуска=есть' <<< "$st"; then echo 1; else echo 0; fi
  elif [[ "$rc" == 1 ]]; then echo 0
  else echo "::error::нет связи с сервером (ssh код $rc)" >&2; return 1
  fi
}

after_failure() {
  local sha=${1:?нужен sha релиза} prev=${2:?нужен sha предыдущего или none} req=${3:?нужен api_required}
  [[ "$sha" =~ ^[0-9a-f]{40}$ && ( "$prev" == none || "$prev" =~ ^[0-9a-f]{40}$ ) && "$req" =~ ^[01]$ ]] || { echo "неверные аргументы" >&2; return 2; }
  local expect=$prev; [[ "$prev" != none ]] || expect=""
  read_status || { err "после сбоя выката нет связи с сервером: состояние релиза неизвестно (ожидался $sha или $prev)"; return 1; }
  echo "состояние после сбоя: current=${CUR:-нет} previous=${PRV:-нет}"
  local want=$prev   # на какой релиз сайт и API должны отвечать после сверки
  if [[ "$CUR" == "$sha" ]]; then
    if [[ "$prev" == "$sha" ]]; then
      err "проверка не прошла у уже текущего релиза $sha: откат на старый релиз не делаю"; return 1
    fi
    local rc=0
    remote "sudo -n $SWITCH rollback" || rc=$?
    echo "откат: код $rc"
    read_status || { err "после отката нет связи с сервером: состояние неизвестно"; return 1; }
    if [[ "$CUR" != "$expect" ]]; then err "после отката current=${CUR:-нет}, а должен быть ${prev}"; return 1; fi
  elif [[ "$prev" == "$sha" ]]; then
    # Повтор уже текущего релиза (PREV=SHA): при сбое перезапуска сервер возвращает previous и записывает в previous
    # сбойный релиз (код 10). У единственного релиза current не снимается (код 11, тогда CUR равен SHA, ветка выше).
    # Пустой current или другое состояние это не наш откат: человек.
    if [[ -n "$CUR" && "$PRV" == "$sha" ]]; then
      echo "повтор текущего релиза: сервер сам вернул $CUR, второй откат не нужен"
      want=$CUR
    else
      err "неожиданное состояние сервера: current=${CUR:-нет} previous=${PRV:-нет}, ожидался $sha"; return 1
    fi
  elif [[ "$CUR" == "$expect" ]]; then
    echo "current уже ${prev}: переключение не состоялось или сервер откатил релиз сам (switch код 10), второй откат не нужен"
  else
    err "неожиданное состояние сервера: current=${CUR:-нет}, ожидался $sha или $prev"; return 1
  fi
  local vrc=0
  verify "$want" "$req" || vrc=$?
  if (( vrc == 1 )); then err "после отката на $want сайт не отвечает этой версией"; return 1; fi
  if (( vrc == 2 )); then err "после отката на $want API не отвечает этой версией"; return 1; fi
  local what="сайт и API подтверждены"
  [[ "$want" != none ]] || what="сайт без релиза отвечает 503"
  [[ "$want" == none || "$req" == 1 ]] || what="сайт подтвержден, API не обязателен (не был включен)"
  echo "### Откат выполнен: релиз $sha не прошел проверку, возврат на $want ($what)"
  summary "### Откат выполнен: релиз $sha не прошел проверку, возврат на $want ($what)"
}

manual_rollback() {
  read_status || { err "нет связи с сервером"; return 1; }
  local want=$PRV
  [[ -n "$want" ]] || { err "предыдущего релиза нет, откатывать некуда"; return 1; }
  [[ "$want" != "$CUR" ]] || { err "previous совпадает с текущим релизом $CUR, откатывать некуда"; return 1; }
  # Повтор отката: previous это релиз, с которого уже ушли (Issue 630), второй откат вернул бы его
  [[ "$want" != "$RBK" ]] || { err "с релиза $want уже ушли откатом, на сервере $CUR; повторный откат вернул бы откаченный код и не выполнен. Другой релиз: «Выкат» с rollback и полным SHA в ref либо revert-коммит в main и выкат его полным SHA"; return 1; }
  local before=$CUR rc=0
  remote "sudo -n $SWITCH rollback" || rc=$?
  read_status || { err "после отката нет связи с сервером: состояние неизвестно"; return 1; }
  echo "откат: код $rc, current $before -> ${CUR:-нет}"
  if (( rc != 0 )); then err "откат вернул код $rc (current=${CUR:-нет}): проверьте echo-api на сервере"; return 1; fi
  if [[ "$CUR" != "$want" ]]; then err "после отката current=${CUR:-нет}, а ожидался $want"; return 1; fi
  local req vrc=0
  req=$(api_required) || return 1
  verify "$CUR" "$req" || vrc=$?
  if (( vrc == 1 )); then err "после отката сайт не отвечает версией $CUR"; return 1; fi
  if (( vrc == 2 )); then err "после отката API не отвечает версией $CUR (api_required=$req)"; return 1; fi
  local what="сайт и API подтверждены версией"
  [[ "$req" == 1 ]] || what="сайт подтвержден версией, API не обязателен (не был включен)"
  summary "### Ручной откат: $before -> $CUR, $what"
}

# Откат на любой отработавший релиз, который еще лежит на сервере (Issue #2049). Все, что может его запретить, проверяется до
# переключения: работал ли релиз, цело ли его окружение python, работает ли он на нынешней базе. Последнее верно, если после него
# применены только добавляющие миграции: то же правило (scripts/migration_gate.py), по которому их выкатывают без человека.
publisher_off() {  # прежний код может отправить пост, который клиент изменил и не утвердил (решение 1929, п. 6)
  local rc=0
  remote "sudo -n /opt/echo/bin/echo-ctl publisher-disable" || rc=$?
  # 3: таймера публикатора на сервере нет
  (( rc == 0 || rc == 3 )) || { echo "публикатор не выключился (код $rc)"; return 1; }
  (( rc == 3 )) || { PUB_OFF=1; on=". Публикатор выключен: «Запуск API», publisher-run, затем publisher-enable"; }   # on: local у rollback_to
}
PUB_OFF=0
rollback_to() {
  local want=$1 before req out rc=0 vrc=0 n bad="" on=''
  [[ "$want" =~ ^[0-9a-f]{40}$ ]] || { err "нужен полный SHA релиза (40 знаков), получено «${want:0:60}»"; return 2; }
  read_status || { err "нет связи с сервером, ничего не изменено"; return 1; }
  before=$CUR
  if [[ "$want" == "$CUR" ]]; then
    # повтор запуска после обрыва связи: откат уже выполнен, остается подтвердить его
    [[ -n "$RBK" ]] || { err "$want уже текущий релиз, откатывать нечего"; return 1; }
    echo "$want уже на сервере после отката с $RBK: только проверяю"
    req=$(api_required) || { err "не удалось узнать, включен ли API"; return 1; }
    out=$(remote "sudo -n /opt/echo/bin/echo-ctl rollback-check $want" 2>&1) || out=""
    if ! grep -q '^schema=head$' <<< "$out"; then publisher_off || { err "откат на $want выполнен, но публикатор не выключен: «Запуск API», publisher-disable"; return 1; }; fi
  else
    out=$(remote "sudo -n $SWITCH targets" 2>/dev/null) || { err "сервер не показал список релизов для отката, ничего не изменено"; return 1; }
    echo "можно откатиться на: $(tr '\n' ' ' <<< "${out:-нет}")"
    grep -qx "$want" <<< "$out" || { err "на релиз $want откатиться нельзя: он не работал на сервере до текущего, с него ушли откатом или его каталог уже удален. Можно на: $(tr '\n' ' ' <<< "${out:-нет}"). Ничего не изменено"; return 1; }
    out=$(remote "sudo -n /opt/echo/bin/echo-ctl rollback-check $want" 2>&1) || { printf '%s\n' "$out"; err "релиз $want не подходит серверу, ничего не изменено: $(tail -n 1 <<< "$out")"; return 1; }
    printf '%s\n' "$out"
    case "$(sed -n 's/^api=//p' <<< "$out")" in on) req=1 ;; off) req=0 ;; *) err "сервер не сказал, включен ли API, ничего не изменено"; return 1 ;; esac
    case "$(sed -n 's/^schema=//p' <<< "$out")" in
      head) ;;
      newer)
        n=$(sed -n 's/^migration=//p' <<< "$out")
        [[ -n "$n" ]] || { err "сервер не назвал миграции после релиза $want, ничего не изменено"; return 1; }
        while read -r n; do
          [[ "$n" =~ ^[0-9]{4}_[a-z0-9_]{1,80}\.py$ && -f "$MIGRATIONS/$n" ]] && python3 -I "$MIGRATION_GATE" "$MIGRATIONS/$n" || bad+="${bad:+, }$n"
        done < <(sed -n 's/^migration=//p' <<< "$out")
        [[ -z "$bad" ]] || { err "база уже не подходит релизу $want: после него применены миграции не только с добавляющими операциями ($bad). Ничего не изменено. Нужен revert-коммит в main и выкат его полным SHA"; return 1; }
        publisher_off || { err "публикатор не выключился, релиз не переключен"; return 1; } ;;
      *) err "сервер не сказал, подходит ли база релизу $want, ничего не изменено"; return 1 ;;
    esac
    remote "sudo -n $SWITCH rollback $want" || rc=$?
    read_status || { err "после отката нет связи с сервером: состояние неизвестно, повторите запуск$on"; return 1; }
    echo "откат: код $rc, current $before -> ${CUR:-нет}"
    if [[ "$CUR" != "$want" ]]; then
      err "откат на $want не выполнен (код $rc), на сервере ${CUR:-нет релиза}$on"; return 1
    fi
  fi
  verify "$want" "$req" || vrc=$?
  if (( vrc == 2 )) && [[ "$before" == "$want" ]]; then
    # прошлый запуск оборвался между сменой релиза и перезапуском: switch текущего релиза перезапускает API и отметку не снимает
    echo "API держит прежний код: перезапускаю"
    remote "sudo -n $SWITCH switch $want" || true
    vrc=0; verify "$want" "$req" || vrc=$?
  fi
  if (( vrc == 1 )); then err "после отката сайт не отвечает версией $want$on"; return 1; fi
  if (( vrc == 2 )); then err "после отката API не отвечает версией $want (api_required=$req)$on"; return 1; fi
  summary "### Ручной откат: ${RBK:-$before} -> $want, сайт и API подтверждены. Автовыкат стоит до ручного выката исправления полным SHA"
  (( PUB_OFF == 0 )) || { echo "::warning::публикатор выключен до выката исправления"; summary "### Публикатор выключен: прежний код не знает новых отметок базы. После выката исправления: «Запуск API», publisher-run, затем publisher-enable"; }
}

# База при откате не возвращается (решение 21). Если откат прошел через миграцию, прежний код не знает новую ревизию: сайт, API
# и таймеры работают (миграции только расширяющие), а команды echo-ctl с проверкой вершины отказывают (Issue 630, A12-05).
# Здесь только предупреждение: иначе отказ импорта статей через час выглядит отдельной поломкой. Итог отката не меняет.
schema_note() {
  local st mig
  remote 'test -x /opt/echo/bin/echo-ctl' || return 0
  st=$(remote 'sudo -n /opt/echo/bin/echo-ctl status') || return 0
  grep -q 'флаг-запуска=есть' <<< "$st" || return 0
  mig=$(sed -n '/^== миграции/{n;p;q;}' <<< "$st")
  [[ -n "$mig" && "$mig" != *'(head)'* ]] || return 0
  echo "::warning::код на сервере не узнает ревизию базы: похоже, откат прошел через миграцию. Импорт статей и другие команды echo-ctl с проверкой миграций будут отказывать, пока не выкачен исправленный коммит. Базу назад не возвращать"
  summary "### База новее кода: импорт статей и команды echo-ctl с проверкой миграций будут отказывать до выката исправленного коммита (ops/README.md). Базу назад не возвращать"
}

# Страницы echo-ai.tech (решение 895, часть 5а) идут из /opt/echo/site-live, а не из current: после любого исхода сверки
# (откат, сервер откатил сам, неожиданное состояние) они переводятся на сборку под фактический текущий релиз, иначе на сайт
# релиза без статей блога. Сбой этого шага не меняет итог отката: /version.txt и API от site-live не зависят.
site_follow() {
  local rc=0 out
  out=$(remote "sudo -n /opt/echo/bin/echo-ctl site-live-follow" 2>&1) || rc=$?
  case "$rc" in
    0) echo "страницы сайта: $(grep -m1 '^site-live=' <<< "$out" || true)" ;;
    5) echo "::warning::страницы сайта переведены на сайт релиза без статей блога: сборки под текущий релиз нет (ее соберет синхронизация блога)"
       summary "### Блог echo-ai.tech: статьи не отдаются до сборки под текущий релиз (синхронизация блога, до 15 минут)" ;;
    *) echo "::warning::страницы сайта не сверены с текущим релизом (echo-ctl site-live-follow, код $rc)"
       summary "### Нужен человек: страницы echo-ai.tech не сверены с текущим релизом (echo-ctl site-live-follow, код $rc)" ;;
  esac
}

case "${1:-}" in
  after-failure)
    shift; rc=0; after_failure "$@" || rc=$?
    (( rc == 2 )) || { site_follow; schema_note; }   # 2: неверные аргументы, к серверу не обращались
    exit "$rc" ;;
  manual-rollback)
    [[ $# -le 2 ]] || { echo "лишние аргументы" >&2; exit 2; }
    rc=0
    if [[ $# -eq 2 ]]; then rollback_to "$2" || rc=$?; else manual_rollback || rc=$?; fi
    # ворота автовыката видят запуск отката, а не его итог
    (( rc == 0 )) || summary "### Автовыкат стоит и после неудачного отката: его возобновит ручной «Выкат» полным SHA"
    (( rc == 2 )) || { site_follow; schema_note; }
    exit "$rc" ;;
  *) echo "команды: after-failure <sha> <prev|none> <0|1> | manual-rollback [<sha>]" >&2; exit 2 ;;
esac
