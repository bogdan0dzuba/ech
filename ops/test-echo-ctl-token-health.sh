#!/usr/bin/env bash
# Issue 511: echo-ctl token-health-run (token_health_run): отказы до запуска, коды выхода, что уходит в журнал (только Result, ExecMainStatus и счетчики).
# Функция выполняется как есть; подменены systemctl, journalctl, timeout, log (root и боевые каталоги не нужны).
set -Eeuo pipefail
export LC_ALL=C   # как в echo-ctl
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
FUNC=$(sed -n '/^TH_UNIT=/,/^TH_WAIT=/p; /^token_health_lines() {/,/^}/p; /^token_health_failed() {/,/^}/p; /^token_health_last() {/,/^}/p; /^token_health_run() {/,/^}/p' "$here/echo-ctl")
[[ -n "$FUNC" ]] && grep -q '^token_health_run() {' <<< "$FUNC" || fail "token_health_run не найдена в echo-ctl"
CASE=$(sed -n '/^  token-health-run)$/,/^    exit "\$rc" ;;$/p' "$here/echo-ctl")
[[ -n "$CASE" ]] || fail "ветка token-health-run не найдена в echo-ctl"
grep -q 'trap .. PIPE' <<< "$CASE" || fail "в ветке нет trap '' PIPE (обрыв SSH)"
grep -q 'token-health-run' "$here/../.github/workflows/launch-api.yml" || fail "действия token-health-run нет в launch-api.yml"
grep -q 'token-health-run' <<< "$(sed -n '/^  \*) die "команды:/p' "$here/echo-ctl")" || fail "команды нет в списке сообщения об ошибке"

ROOT=$T/opt; FLAG=$T/api-enabled
mkdir -p "$ROOT/current/api" "$T/etc-systemd"
: > "$FLAG"
log() { echo "$*" >> "$T/log"; }
# unit-файл ищется по /etc/systemd/system: подменяем путь в выполняемой функции
FUNC=${FUNC//\/etc\/systemd\/system\//$T\/etc-systemd\/}
: > "$T/etc-systemd/echo-token-health.service"
timeout() { shift 2; "$@"; }   # timeout --kill-after=10 N КОМАНДА: без ожидания; код берется у КОМАНДЫ
SC_START_RC=0 SC_COND=yes SC_RESULT=success SC_STATUS=0 SC_INV=0123456789abcdef0123456789abcdef
systemctl() {
  echo "systemctl $*" >> "$T/calls"
  case "$1" in
    start) [[ -z "${SC_NEWINV:-}" ]] || SC_INV=$SC_NEWINV; return "$SC_START_RC" ;;
    show) case "$3" in
        ConditionResult) echo "$SC_COND" ;; Result) echo "$SC_RESULT" ;; ExecMainStatus) echo "$SC_STATUS" ;; InvocationID) echo "$SC_INV" ;;
        ActiveState) echo "${SC_ACT:-inactive}" ;; ExecMainExitTimestamp) echo "${SC_END:-Fri 2027-01-01 04:01:02 UTC}" ;;
      esac ;;
  esac
}
JOURNAL=''
journalctl() {
  echo "journalctl $*" >> "$T/calls"
  case "$*" in
    *MESSAGE_ID=*) printf '%s\n' "${FAILED_REC:-}" ;;
    *=bbbb0000bbbb0000bbbb0000bbbb0000*) printf '%s\n' "$FAILED_JOURNAL" ;;
    *) printf '%s\n' "$JOURNAL" ;;
  esac
}
eval "$FUNC"
run() { : > "$T/log"; : > "$T/calls"; local rc=0; token_health_run || rc=$?; echo "$rc"; }

# 1. успех: код 0, в журнал Result, ExecMainStatus и строка со счетчиками этого запуска
JOURNAL=$'INFO echo_api.token_health: Проверка подключения 42: ошибка\n- secret-client: токен отозван\nитог: ok=3, revoked=1'
[[ "$(run)" == 0 ]] || fail "успех: код не 0"
grep -qxF 'token-health-run: Result=success ExecMainStatus=0' "$T/log" || fail "нет строки Result: $(cat "$T/log")"
grep -qxF 'token-health-run: итог: ok=3, revoked=1' "$T/log" || fail "нет строки со счетчиками: $(cat "$T/log")"
grep -q 'secret-client\|ошибка' "$T/log" && fail "в журнал попали строки службы кроме счетчиков"
grep -q 'journalctl _SYSTEMD_INVOCATION_ID=0123456789abcdef0123456789abcdef' "$T/calls" || fail "журнал не отфильтрован по запуску"
grep -q '^systemctl start echo-token-health.service' "$T/calls" || fail "служба не запущена блокирующим start"
grep -q -- '--no-block' "$T/calls" && fail "start без ожидания: итог был бы от прошлого запуска"

# 2. «подключений нет» и мусорные строки итога
JOURNAL='итог: подключений нет'; [[ "$(run)" == 0 ]] || fail "подключений нет: код не 0"
grep -qxF 'token-health-run: итог: подключений нет' "$T/log" || fail "нет итога «подключений нет»"
for bad in 'итог: ok=3; rm -rf /' 'итог: ok=3, secret-client=1' 'итог: токен=abc' 'итог: ok=x' 'итог: ok=1,revoked=2' 'итог: ok=3 evil'; do
  JOURNAL="$bad"; [[ "$(run)" == 0 ]] || fail "код при мусорной строке: $bad"
  grep -q 'token-health-run: итог:' "$T/log" && fail "мусорная строка итога прошла в журнал: $bad"
  grep -qF 'строки «итог:» в журнале службы нет' "$T/log" || fail "нет пометки об отсутствии итога: $bad"
done
JOURNAL=$'итог: ok=1\nитог: ok=2'; run >/dev/null; grep -qxF 'token-health-run: итог: ok=2' "$T/log" || fail "берется не последняя строка итога"
JOURNAL=''

# 2a. строки сборщиков чисел (Issue #454): печатаются закрытые счетчики; мусор, чужой текст и метка в середине строки не проходят
JOURNAL=$'итог: ok=1\nитог metrika (числа): clients=2, ok=2\nитог webmaster (числа): clients=1, rights_not_verified=1, skip_no_host=2\nитог Google (числа): подключений нет\nитог результатов статей: нет работы'
[[ "$(run)" == 0 ]] || fail "строки сборщиков: код не 0"
for want in 'token-health-run: итог metrika (числа): clients=2, ok=2' 'token-health-run: итог webmaster (числа): clients=1, rights_not_verified=1, skip_no_host=2' \
            'token-health-run: итог Google (числа): подключений нет' 'token-health-run: итог результатов статей: нет работы'; do
  grep -qxF "$want" "$T/log" || fail "нет строки сборщика «$want»: $(cat "$T/log")"
done
# причина сбоя разреза по источнику визита (Issue #759): счетчик sources_<код> из a-z и _ проходит белый список; ключ с цифрой нет (поэтому в кодах цифр нет)
JOURNAL=$'итог: ok=1\nитог metrika (числа): clients=2, ok=0, sources_totals_less=2'; run >/dev/null
grep -qxF 'token-health-run: итог metrika (числа): clients=2, ok=0, sources_totals_less=2' "$T/log" || fail "счетчик причины сбоя разреза не напечатан: $(cat "$T/log")"
JOURNAL=$'итог: ok=1\nитог metrika (числа): clients=2, ok=2, rest_direct=2, rest_organic=1'; run >/dev/null
grep -qxF 'token-health-run: итог metrika (числа): clients=2, ok=2, rest_direct=2, rest_organic=1' "$T/log" || fail "счетчики остатка rest_<источник> не напечатаны: $(cat "$T/log")"
JOURNAL=$'итог: ok=1\nитог metrika (числа): clients=2, sources_http_400=2'; run >/dev/null
grep -qF 'итог metrika (числа): ' "$T/log" && fail "ключ с цифрой прошел белый список"
JOURNAL=$'итог: ok=1\nитог webmaster (числа): клиентов нет'; run >/dev/null
grep -qxF 'token-health-run: итог webmaster (числа): клиентов нет' "$T/log" || fail "нет «клиентов нет» у Вебмастера"
grep -qF 'строки «итог metrika (числа)» в журнале службы нет' "$T/log" || fail "нет пометки об отсутствии строки Метрики"
for bad in 'итог webmaster (числа): rights_verified=1; rm -rf /' 'итог webmaster (числа): client-secret=1' 'итог webmaster (числа): rights_verified=x' \
           'итог webmaster (числа): rights_verified=1,skip_no_host=1' 'итог webmaster (числа): clients=1 evil' 'ERROR итог webmaster (числа): clients=1' \
           ' итог webmaster (числа): clients=1' 'итог webmaster (числа): https://secret.example=1' 'итог webmaster (числа): клиентов нет!' \
           'итог webmaster (числа): Lida=1' 'итог webmaster (числа): lida ivanova=1' 'итог webmaster (числа): id79161234567=1' 'итог webmaster (числа): =1' \
           'итог webmaster (числа): clients=-1' 'итог webmaster (числа): clients=1234567890' $'итог webmaster (числа): clients=1\r' 'итог webmaster (числа): clients=1,' \
           "итог webmaster (числа): $(printf 'x%.0s' {1..41})=1" "итог webmaster (числа): $(printf 'a=1, %.0s' {1..200})a=1" \
           "итог webmaster (числа): a=1, $(printf 'x%.0s' {1..41})=1" 'итог webmaster (числа): a=1, b=1234567890' 'итог webmaster (числа): a=1, B=1'; do
  JOURNAL=$bad; run >/dev/null
  grep -qF 'итог webmaster (числа): ' "$T/log" && fail "мусорная строка Вебмастера прошла в журнал: $bad"
  grep -qF 'строка «итог webmaster (числа)» в журнале службы не по белому списку' "$T/log" || grep -qF 'строки «итог webmaster (числа)» в журнале службы нет' "$T/log" || fail "нет пометки о непрошедшей строке Вебмастера: $bad"
  grep -qF 'строки «итог Google (числа)» в журнале службы нет' "$T/log" || fail "плохая строка Вебмастера дала пометку у другой метки: $bad"
done
# строка сверки репозиториев (Issue #824): счетчики проверки доступов и app_* сверки установок проходят; «доступов нет»; мусор нет
JOURNAL=$'итог: ok=1\nитог сверки репозиториев: app_installations=2, app_whole_guarded=1, ok=1'; run >/dev/null
grep -qxF 'token-health-run: итог сверки репозиториев: app_installations=2, app_whole_guarded=1, ok=1' "$T/log" || fail "нет строки сверки репозиториев: $(cat "$T/log")"
JOURNAL=$'итог сверки репозиториев: доступов нет'; run >/dev/null
grep -qxF 'token-health-run: итог сверки репозиториев: доступов нет' "$T/log" || fail "нет «доступов нет» у сверки репозиториев"
JOURNAL=$'итог сверки репозиториев: lida: repo_moved=1'; run >/dev/null
grep -qF 'итог сверки репозиториев: lida' "$T/log" && fail "slug клиента прошел в журнал"
grep -qF 'строка «итог сверки репозиториев» в журнале службы не по белому списку' "$T/log" || fail "нет пометки о непрошедшей строке сверки"
# строка калитки индексации (Issue #1569, решение 1792): счетчики состояний и «нет клиентов»; имя клиента не проходит
JOURNAL=$'итог: ok=1\nитог калитки индексации: closed=1, insufficient=2, open=3'; run >/dev/null
grep -qxF 'token-health-run: итог калитки индексации: closed=1, insufficient=2, open=3' "$T/log" || fail "нет строки калитки: $(cat "$T/log")"
JOURNAL=$'итог калитки индексации: нет клиентов'; run >/dev/null
grep -qxF 'token-health-run: итог калитки индексации: нет клиентов' "$T/log" || fail "нет «нет клиентов» у калитки"
JOURNAL=$'итог калитки индексации: lida: closed=1'; run >/dev/null
grep -qF 'итог калитки индексации: lida' "$T/log" && fail "slug клиента прошел в журнал через строку калитки"
# строки проверки страниц, своей проверки и причин поиска (Issue #1768): счетчики и «нет проектов»; адрес и slug не проходят
for label in 'итог проверки страниц' 'итог своей проверки страниц' 'итог причин поиска'; do
  JOURNAL=$'итог: ok=1\n'"$label: ok=2, stopped_sitemap_not_found=1"; run >/dev/null
  grep -qxF "token-health-run: $label: ok=2, stopped_sitemap_not_found=1" "$T/log" || fail "нет строки «$label»: $(cat "$T/log")"
  JOURNAL="$label: нет проектов"; run >/dev/null
  grep -qxF "token-health-run: $label: нет проектов" "$T/log" || fail "нет «нет проектов» у строки «$label»"
  JOURNAL="$label: https://lida.example/a=1"; run >/dev/null
  grep -qF 'lida.example' "$T/log" && fail "адрес сайта прошел в журнал через строку «$label»"
  grep -qF "строка «$label» в журнале службы не по белому списку" "$T/log" || fail "нет пометки о непрошедшей строке «$label»"
done
# числа дня, оперативные числа, чтение статей и исчерпанные аккаунты Метрики (Issue #1777): счетчики и свое «ничего нет»
for spec in 'итог чисел дня|клиентов нет' 'итог оперативных чисел|клиентов нет' 'итог чтения статей|клиентов нет' 'итог аккаунтов Метрики|исчерпанных нет'; do
  label=${spec%%|*}; none=${spec##*|}
  JOURNAL=$'итог: ok=1\n'"$label: account_limit=2, clients=3"; run >/dev/null
  grep -qxF "token-health-run: $label: account_limit=2, clients=3" "$T/log" || fail "нет строки «$label»: $(cat "$T/log")"
  JOURNAL="$label: $none"; run >/dev/null
  grep -qxF "token-health-run: $label: $none" "$T/log" || fail "нет «$none» у строки «$label»"
done
# строка скорости PageSpeed (Issue #38, решение 1016): счетчики сборщика скорости и «клиентов нет»; адрес страницы и slug не проходят
JOURNAL=$'итог: ok=1\nитог PageSpeed (скорость): clients=1, measured=4, recent=0, speed_ok=1'; run >/dev/null
grep -qxF 'token-health-run: итог PageSpeed (скорость): clients=1, measured=4, recent=0, speed_ok=1' "$T/log" || fail "нет строки скорости: $(cat "$T/log")"
JOURNAL=$'итог PageSpeed (скорость): no_key=1'; run >/dev/null
grep -qxF 'token-health-run: итог PageSpeed (скорость): no_key=1' "$T/log" || fail "нет no_key у скорости"
JOURNAL=$'итог PageSpeed (скорость): клиентов нет'; run >/dev/null
grep -qxF 'token-health-run: итог PageSpeed (скорость): клиентов нет' "$T/log" || fail "нет «клиентов нет» у скорости"
JOURNAL=$'итог: ok=1'; run >/dev/null
grep -qF 'строки «итог PageSpeed (скорость)» в журнале службы нет' "$T/log" || fail "нет пометки об отсутствии строки скорости"
for bad in 'итог PageSpeed (скорость): https://lida-ai.ru/=1' 'итог PageSpeed (скорость): lida: measured=1' 'итог PageSpeed (скорость): error_http_429=1' \
           'итог PageSpeed (скорость): measured=1; ключ AIzaSy' 'итог pagespeed (скорость): measured=1'; do
  JOURNAL=$bad; run >/dev/null
  grep -qF 'token-health-run: итог PageSpeed (скорость): ' "$T/log" && fail "мусорная строка скорости прошла в журнал: $bad"
  grep -qF 'итог PageSpeed (скорость)» в журнале службы' "$T/log" || fail "нет пометки о непрошедшей строке скорости: $bad"
done
# строка отклика постов в соцсетях (Issue #1131, решение 1759): счетчики и «клиентов нет»; канал, адрес поста, клиент и заголовок не проходят
JOURNAL=$'итог: ok=1\nитог отклика постов: views_ok=4, views_no_key=1, visits_http_bad_request=1'; run >/dev/null
grep -qxF 'token-health-run: итог отклика постов: views_ok=4, views_no_key=1, visits_http_bad_request=1' "$T/log" || fail "нет строки отклика постов: $(cat "$T/log")"
JOURNAL=$'итог отклика постов: клиентов нет'; run >/dev/null
grep -qxF 'token-health-run: итог отклика постов: клиентов нет' "$T/log" || fail "нет «клиентов нет» у отклика постов"
JOURNAL=$'итог: ok=1'; run >/dev/null
grep -qF 'строки «итог отклика постов» в журнале службы нет' "$T/log" || fail "нет пометки об отсутствии строки отклика постов"
for bad in 'итог отклика постов: https://t.me/primer/11=1' 'итог отклика постов: @primer=1' 'итог отклика постов: primer-site: views_ok=1' \
           'итог отклика постов: views_ok=1; Как выбрать кухню' 'итог отклика постов: post_11=1' 'итог отклика постов: skipped_TemporaryError=1' \
           'ERROR итог отклика постов: views_ok=1'; do
  JOURNAL=$bad; run >/dev/null
  grep -qF 'token-health-run: итог отклика постов: ' "$T/log" && fail "мусорная строка отклика постов прошла в журнал: $bad"
  grep -q 'primer\|кухню\|post_11' "$T/log" && fail "данные клиента попали в журнал: $bad"
  grep -qF 'итог отклика постов» в журнале службы' "$T/log" || fail "нет пометки о непрошедшей строке отклика постов: $bad"
done
# строка профилей Threads (Issue #1133, решение 1762): по ней видно недельное продление доступа; имя профиля и токен не проходят
JOURNAL=$'итог: ok=1\nитог Threads: ok=2, refreshed=1'; run >/dev/null
grep -qxF 'token-health-run: итог Threads: ok=2, refreshed=1' "$T/log" || fail "нет строки профилей Threads: $(cat "$T/log")"
JOURNAL=$'итог Threads: профилей нет'; run >/dev/null
grep -qxF 'token-health-run: итог Threads: профилей нет' "$T/log" || fail "нет «профилей нет» у Threads"
JOURNAL=$'итог: ok=1'; run >/dev/null
grep -qF 'строки «итог Threads» в журнале службы нет' "$T/log" || fail "нет пометки об отсутствии строки Threads"
for bad in 'итог Threads: @primer=1' 'итог Threads: ok=1; THQprimer' 'итог Threads: primer: ok=1' 'ERROR итог Threads: ok=1'; do
  JOURNAL=$bad; run >/dev/null
  grep -qF 'token-health-run: итог Threads: ' "$T/log" && fail "мусорная строка Threads прошла в журнал: $bad"
  grep -q 'primer' "$T/log" && fail "данные профиля попали в журнал: $bad"
  grep -qF 'итог Threads» в журнале службы' "$T/log" || fail "нет пометки о непрошедшей строке Threads: $bad"
done
# строка вклада статей (Issue #875): по ней подтверждаются числа Google по статьям; коды и числа, клиент и адрес не проходят
JOURNAL=$'итог: ok=1\nитог вклада статей: day_ok=4, google_fresh=3, google_ok=3, metrika_ok=3, ok=6'; run >/dev/null
grep -qxF 'token-health-run: итог вклада статей: day_ok=4, google_fresh=3, google_ok=3, metrika_ok=3, ok=6' "$T/log" || fail "нет строки вклада статей: $(cat "$T/log")"
JOURNAL=$'итог вклада статей: клиентов нет'; run >/dev/null
grep -qxF 'token-health-run: итог вклада статей: клиентов нет' "$T/log" || fail "нет «клиентов нет» у вклада статей"
JOURNAL=$'итог: ok=1'; run >/dev/null
grep -qF 'строки «итог вклада статей» в журнале службы нет' "$T/log" || fail "нет пометки об отсутствии строки вклада статей"
for bad in 'итог вклада статей: https://primer.ru/blog/a=1' 'итог вклада статей: primer: google_ok=1' 'итог вклада статей: skipped_TemporaryError=1' \
           'итог вклада статей: google_ok=1; Как выбрать кухню' 'ERROR итог вклада статей: google_ok=1'; do
  JOURNAL=$bad; run >/dev/null
  grep -qF 'token-health-run: итог вклада статей: ' "$T/log" && fail "мусорная строка вклада статей прошла в журнал: $bad"
  grep -q 'primer\|кухню' "$T/log" && fail "данные клиента попали в журнал: $bad"
  grep -qF 'итог вклада статей» в журнале службы' "$T/log" || fail "нет пометки о непрошедшей строке вклада статей: $bad"
done
K40=$(printf 'x%.0s' {1..40})
EDGE="итог webmaster (числа): $K40=123456789$(printf ', a=1%.0s' {1..198}), $K40=123456789"
JOURNAL=$EDGE; run >/dev/null
grep -qxF "token-health-run: $EDGE" "$T/log" || fail "строка ровно на пределе (200 пар, ключ 40 знаков, 9 цифр) не напечатана"
JOURNAL=$'итог: ok=1\nитог metrika (числа): клиентов нет'; run >/dev/null
grep -qxF 'token-health-run: итог metrika (числа): клиентов нет' "$T/log" || fail "нет «клиентов нет» у Метрики"
JOURNAL=$'итог webmaster (числа): clients=1\nитог webmaster (числа): clients=1 evil'; run >/dev/null
grep -qxF 'token-health-run: итог webmaster (числа): clients=1' "$T/log" || fail "хорошая строка пропала из-за плохой после нее"
JOURNAL='итог webmaster (числа): clients=1 evil'; run >/dev/null
grep -qF 'не по белому списку' "$T/log" || fail "нет пометки «не по белому списку»"
JOURNAL=$'итог webmaster (числа): clients=1\nитог webmaster (числа): clients=2'; run >/dev/null
grep -qxF 'token-health-run: итог webmaster (числа): clients=2' "$T/log" || fail "берется не последняя строка Вебмастера"
JOURNAL=''

# 3. служба упала: код 1, значения Result и статус показаны
SC_RESULT=exit-code SC_STATUS=1 SC_START_RC=1 SC_NEWINV=fedcba9876543210fedcba9876543210
[[ "$(run)" == 1 ]] || fail "сбой службы: код не 1"
grep -qxF 'token-health-run: Result=exit-code ExecMainStatus=1' "$T/log" || fail "сбой: нет Result: $(cat "$T/log")"
SC_RESULT=success SC_STATUS=0 SC_START_RC=0 SC_NEWINV=
SC_RESULT=timeout SC_STATUS=0; [[ "$(run)" == 1 ]] || fail "Result не success при статусе 0: код не 1"
SC_RESULT=success SC_STATUS=3; [[ "$(run)" == 1 ]] || fail "статус не 0 при Result=success: код не 1"
SC_RESULT=success SC_STATUS=0

# 3a. запуск отвергнут (unit замаскирован, задание отменено): новой записи запуска нет, прошлый Result и итог не показываются, код 1
SC_RESULT=success SC_STATUS=0 SC_START_RC=1 SC_NEWINV=; JOURNAL='итог: ok=3'
[[ "$(run)" == 1 ]] || fail "отвергнутый запуск: код не 1 (показан итог прошлого прогона)"
grep -q 'запуск не удался' "$T/log" || fail "нет сообщения «запуск не удался»: $(cat "$T/log")"
grep -q 'итог: ok=3\|Result=' "$T/log" && fail "показан итог прошлого прогона при отвергнутом запуске"
SC_START_RC=0; JOURNAL=''

# 4. значения от systemd проходят только по формату (в журнал нельзя пронести произвольный текст)
SC_RESULT='success; echo secret' SC_STATUS='0 secret'
[[ "$(run)" == 1 ]] || fail "неверный формат Result/статуса: код не 1"
grep -q 'secret' "$T/log" && fail "произвольный текст из systemctl show попал в журнал"
grep -qxF 'token-health-run: Result=неизвестно ExecMainStatus=неизвестно' "$T/log" || fail "нет «неизвестно»: $(cat "$T/log")"
SC_RESULT=success SC_STATUS=0
SC_INV='../../etc'; JOURNAL='итог: ok=1'; run >/dev/null
grep -q '^journalctl' "$T/calls" && fail "журнал читается при неверном InvocationID"
SC_INV=0123456789abcdef0123456789abcdef; JOURNAL=''

# 5. таймаут ожидания (код 124 и 137 у timeout): функция возвращает 2, службу не останавливаем (выход команды 0, см. п. 8)
timeout() { shift 2; "$@" || return "${FAKE_TIMEOUT_RC:-0}"; }
SC_START_RC=1 FAKE_TIMEOUT_RC=124
[[ "$(run)" == 2 ]] || fail "таймаут 124: код не 2"
grep -q 'еще идет' "$T/log" || fail "нет сообщения «еще идет»"
grep -q 'systemctl stop\|systemctl kill' "$T/calls" && fail "служба остановлена по таймауту ожидания"
FAKE_TIMEOUT_RC=137; [[ "$(run)" == 2 ]] || fail "таймаут 137: код не 2"
SC_START_RC=0 FAKE_TIMEOUT_RC=0
timeout() { shift 2; "$@"; }

# 6. отказы до запуска: нет флага API, нет релиза, нет unit-файла, условие службы не выполнено; start при отказе не вызывается
mv "$FLAG" "$T/flag.off"
[[ "$(run)" == 3 ]] || fail "нет $FLAG: код не 3"
grep -q 'systemctl start' "$T/calls" && fail "служба запущена без разрешения API"
ln -s "$T/flag.off" "$FLAG"; [[ "$(run)" == 3 ]] || fail "флаг-симлинк принят"; rm -f "$FLAG"; mv "$T/flag.off" "$FLAG"
mv "$ROOT/current/api" "$T/api.off"; [[ "$(run)" == 3 ]] || fail "нет текущего релиза: код не 3"; mv "$T/api.off" "$ROOT/current/api"
mv "$T/etc-systemd/echo-token-health.service" "$T/unit.off"; [[ "$(run)" == 3 ]] || fail "нет unit-файла: код не 3"
grep -q 'systemctl start' "$T/calls" && fail "start без unit-файла"; mv "$T/unit.off" "$T/etc-systemd/echo-token-health.service"
SC_COND=no; [[ "$(run)" == 3 ]] || fail "условие службы не выполнено: код не 3 (успех-пустышка)"
grep -q 'условие службы не выполнено' "$T/log" || fail "нет объяснения про условие"
SC_COND=yes; [[ "$(run)" == 0 ]] || fail "после возврата условий код не 0"

# 6а. token-health-last (Issue #2193): итог прошлого запуска без нового; те же строки счетчиков и только классы ошибок
last() { : > "$T/log"; : > "$T/calls"; local rc=0; token_health_last || rc=$?; echo "$rc"; }
SC_RESULT=exit-code SC_STATUS=1 SC_ACT=failed
JOURNAL=$'итог: ok=3\nитог webmaster (числа): client_failed=1, clients=5\nERROR echo_api.webmaster_collect: Вебмастер, клиент secret-client: ошибка AttributeError\nERROR echo_api.token_health: Числа дня упали: TypeError\nERROR echo.repo_health: Сверка установок упала: TypeError\nERROR echo_api.x: упал (KeyUnavailable)\nTraceback (most recent call last):\n  File "/opt/x.py", line 1\nsqlalchemy.exc.IntegrityError: (psycopg) secret-client\nERROR echo_api.z: сбор упал (RateLimited)\npsycopg.errors.UniqueViolation: secret-client\nhttpx.ReadTimeout\nERROR echo_api.y: клиент Ivanov\nERROR lib.z: письмо SecretError\nINFO echo_api.y: SecretError'
[[ "$(last)" == 0 ]] || fail "last: код не 0 после сбоя службы"
grep -qE 'systemctl (start|restart|stop|kill|reset-failed)' "$T/calls" && fail "last меняет состояние службы"
grep -qxF 'token-health-last: Result=exit-code ExecMainStatus=1 закончилась=Fri 2027-01-01 04:01:02 UTC' "$T/log" || fail "last: нет итога: $(cat "$T/log")"
grep -qxF 'token-health-last: итог webmaster (числа): client_failed=1, clients=5' "$T/log" || fail "last: нет строки счетчиков: $(cat "$T/log")"
grep -qxF 'token-health-last: ошибки в журнале службы: AttributeError=1, IntegrityError=1, KeyUnavailable=1, RateLimited=1, ReadTimeout=1, TypeError=2, UniqueViolation=1, прочих строк ERROR: 2' "$T/log" || fail "last: классы ошибок: $(cat "$T/log")"
grep -q 'secret-client\|Ivanov\|SecretError\|psycopg\|/opt/x' "$T/log" && fail "last: в журнал попал текст строки службы: $(cat "$T/log")"
JOURNAL='итог: ok=1'; last >/dev/null
grep -qxF 'token-health-last: ошибки в журнале службы: классов нет, прочих строк ERROR: 0' "$T/log" || fail "last: без ошибок: $(cat "$T/log")"
grep -qxF 'token-health-last: неудачных запусков за 7 дней в журнале нет' "$T/log" || fail "last: нет строки «неудачных нет»: $(cat "$T/log")"
# удачный повтор не прячет прошлый сбой: он показан отдельно под своим именем
FAILED_REC=$'Fri 2027-01-01 03:59:41.123456 UTC [s=ab;i=1]\n    INVOCATION_ID=bbbb0000bbbb0000bbbb0000bbbb0000'
FAILED_JOURNAL=$'итог чисел дня: client_failed=1\nERROR echo_api.metric_days: числа дня: клиент secret-client (TypeError)'
[[ "$(last)" == 0 ]] || fail "last: неудачный запуск: код не 0"
for want in 'token-health-last: итог: ok=1' 'token-health-last: ниже последний неудачный запуск, закончился 2027-01-01 03:59:41 UTC' \
            'token-health-failed: итог чисел дня: client_failed=1' 'token-health-failed: ошибки в журнале службы: TypeError=1, прочих строк ERROR: 0'; do
  grep -qxF "$want" "$T/log" || fail "last: нет строки «$want»: $(cat "$T/log")"
done
grep -q 'secret-client' "$T/log" && fail "last: метка клиента из неудачного запуска"
grep -q '^journalctl _PID=1 UNIT=echo-token-health.service MESSAGE_ID=' "$T/calls" || fail "last: сбой ищется не по записи systemd о своей службе"
FAILED_REC="    INVOCATION_ID=$SC_INV"; last >/dev/null
grep -q 'token-health-failed\|неудачн' "$T/log" && fail "last: показанный запуск напечатан второй раз"
FAILED_REC='' FAILED_JOURNAL=''
SC_ACT=activating; [[ "$(last)" == 0 ]] && grep -q 'еще идет' "$T/log" && ! grep -q 'Result=' "$T/log" || fail "last: идущая проверка: $(cat "$T/log")"
SC_ACT=inactive SC_RESULT='x; secret' SC_STATUS='1 secret' SC_END='secret'; last >/dev/null
grep -qxF 'token-health-last: Result=неизвестно ExecMainStatus=неизвестно закончилась=неизвестно' "$T/log" || fail "last: текст systemctl: $(cat "$T/log")"
SC_INV=''; [[ "$(last)" == 3 ]] || fail "last: нет записи запуска: код не 3"
JOURNAL=$'Fri 2027-01-01 04:01:02 UTC [s=ab]\n    _SYSTEMD_INVOCATION_ID=aaaabbbbccccddddeeeeffff00001111\nитог: ok=7'
[[ "$(last)" == 0 ]] || fail "last: запуск не найден по журналу"
grep -q '^journalctl _SYSTEMD_UNIT=echo-token-health.service -n 1 ' "$T/calls" || fail "last: запуск ищется не по своей службе: $(cat "$T/calls")"
grep -qx 'journalctl _SYSTEMD_INVOCATION_ID=aaaabbbbccccddddeeeeffff00001111 .*' "$T/calls" && grep -qxF 'token-health-last: итог: ok=7' "$T/log" && ! grep -q 'Result=' "$T/log" || fail "last: запуск из журнала: $(cat "$T/calls" "$T/log")"
SC_INV=0123456789abcdef0123456789abcdef SC_RESULT=success SC_STATUS=0 SC_ACT='' SC_END='' JOURNAL=''
mv "$T/etc-systemd/echo-token-health.service" "$T/unit.off"; [[ "$(last)" == 3 ]] || fail "last: нет unit-файла: код не 3"; mv "$T/unit.off" "$T/etc-systemd/echo-token-health.service"
grep -q '^  token-health-last)$' "$here/echo-ctl" && grep -q 'token-health-last' <<< "$(sed -n '/^  \*) die "команды:/p' "$here/echo-ctl")" || fail "команды token-health-last нет в echo-ctl"
grep -q 'echo-ctl token-health-last' "$here/../.github/workflows/server-verify.yml" || fail "server-verify не показывает token-health-last"

# 7a. выход команды: «еще идет» (2 у функции) это 0 (не красный запуск Actions), прочие коды сохраняются
BR=$(sed '1d; $ s/ ;;$//' <<< "$CASE")
die() { echo "die: $*" >&2; exit 1; }
for pair in 0:0 1:1 2:0 3:3; do
  fr=${pair%%:*} want=${pair##*:}
  got=0; ( set -- token-health-run; token_health_run() { return "$fr"; }; eval "$BR" ) >/dev/null 2>&1 || got=$?
  [[ "$got" == "$want" ]] || fail "выход команды при коде функции $fr: $got, нужен $want"
done
got=0; ( set -- token-health-run extra; token_health_run() { return 0; }; eval "$BR" ) >/dev/null 2>&1 || got=$?
[[ "$got" == 1 ]] || fail "лишний аргумент принят"

# 7. лишние аргументы
grep -q 'лишние аргументы' <<< "$CASE" && grep -q '\[\[ \$# -eq 1 \]\]' <<< "$CASE" || fail "ветка не проверяет отсутствие аргументов"
echo "echo-ctl token-health-run: все проверки прошли"
