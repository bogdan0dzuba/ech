#!/usr/bin/env bash
# Проверка deploy-switch на временном каталоге (без root и без сервера).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/releases" "$T/run"
sed -e "s#^ROOT=/opt/echo#ROOT=$T#" -e "s#^LOGDIR=/var/log/echo#LOGDIR=$T/log#" \
    -e "s#install -d -m 0750 -o root -g root#install -d -m 0750#" \
    -e "s#^LOCKDIR=.*#LOCKDIR=$T/run#" -e "s#install -d -m 0700 -o root -g root#install -d -m 0700#" \
    -e "s#^SYSTEMCTL=.*#SYSTEMCTL=$T/systemctl#" -e "s#^RESTART_TIMEOUT=[0-9]*#RESTART_TIMEOUT=2#" \
    -e "s#^API_FLAG=.*#API_FLAG=$T/api-enabled#" -e "s#^HEALTH_WAIT=[0-9]*#HEALTH_WAIT=2#" -e "s#^HEALTH_DELAY=.*#HEALTH_DELAY=0.1#" "$here/deploy-switch" > "$T/ds"
chmod +x "$T/ds"
# Подмена systemctl: юнит echo-api «установлен», только если есть файл $T/unit; restart пишет в $T/restarts релиз,
# на который указывает current в момент перезапуска; падает, если этот релиз записан в $T/bad (одна строка на релиз),
# и зависает, если записан в $T/hang. is-failed: предел перезапусков исчерпан у релиза из $T/crash.
cat > "$T/systemctl" <<STUB
#!/usr/bin/env bash
case "\$1" in
  cat) [[ -f "$T/unit" ]] ;;
  reset-failed) echo reset >> "$T/restarts" ;;
  restart)
    id=\$(basename "\$(readlink "$T/current" 2>/dev/null)")
    echo "\$id" >> "$T/restarts"
    [[ ! -e "$T/full" ]] || mkdir -p "$T/worked.tmp"
    grep -qx "\$id" "$T/hang" 2>/dev/null && sleep 30
    ! grep -qx "\$id" "$T/bad" 2>/dev/null ;;
  is-failed) grep -qx "\$(basename "\$(readlink "$T/current")")" "$T/crash" 2>/dev/null ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$T/systemctl"
# Подмена curl: /health отвечает версией current, если этот релиз не записан в $T/dead (процесс создан, но приложение не
# поднялось); релиз из $T/slow начинает отвечать с третьего запроса; $T/wrong: ответ чужой версией. Вызовы в $T/curls.
# Релиз из $T/nodb отвечает, но базы не видит; из $T/latedb видит ее с третьего запроса; $T/olddb: прежний ответ без поля db.
mkdir -p "$T/bin"
cat > "$T/bin/curl" <<STUB
#!/usr/bin/env bash
[[ "\${@: -1}" == http://127.0.0.1:8000/health ]] || exit 99
id=\$(basename "\$(readlink "$T/current" 2>/dev/null)")
echo "\$id" >> "$T/curls"
grep -qx "\$id" "$T/dead" 2>/dev/null && exit 7
grep -qx "\$id" "$T/slow" 2>/dev/null && (( \$(grep -cx "\$id" "$T/curls") < 3 )) && exit 7
[[ ! -s "$T/wrong" ]] || id=\$(cat "$T/wrong")
db=ok; ! grep -qx "\$id" "$T/nodb" 2>/dev/null || db=down
if grep -qx "\$id" "$T/latedb" 2>/dev/null && (( \$(grep -cx "\$id" "$T/curls") < 3 )); then db=down; fi
if [[ -e "$T/olddb" ]]; then printf '{"status":"ok","version":"%s"}' "\$id"; else printf '{"status":"ok","version":"%s","db":"%s"}' "\$id" "\$db"; fi
STUB
chmod +x "$T/bin/curl"
sed -i "s#^export LC_ALL=C PATH=#export LC_ALL=C PATH=$T/bin:#" "$T/ds"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40}); C=$(printf 'c%.0s' {1..40})
for id in $A $B $C; do mkdir -p "$T/releases/$id/site" "$T/releases/$id/api"; echo "$id" > "$T/releases/$id/site/index.html"; done
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
cur() { basename "$(readlink "$T/current")"; }

"$T/ds" switch "$A" 2>/dev/null; [[ $(cur) == "$A" ]] || fail "switch A"
"$T/ds" switch "$A" 2>/dev/null; [[ $(cur) == "$A" ]] || fail "повтор switch A"
"$T/ds" switch "$B" 2>/dev/null; [[ $(cur) == "$B" ]] || fail "switch B"
[[ $(cat "$T/previous") == "$A" ]] || fail "previous = A"
"$T/ds" rollback 2>/dev/null; [[ $(cur) == "$A" ]] || fail "rollback -> A"
# неверные входные данные не меняют состояние
for bad in "../x" "${A:0:39}" "${A}0" "ZZ" ""; do
  if "$T/ds" switch "$bad" 2>/dev/null; then fail "принят плохой id: $bad"; fi
done
"$T/ds" switch 2>/dev/null && fail "switch без аргумента" || true
"$T/ds" nonsense 2>/dev/null && fail "неизвестная команда" || true
[[ $(cur) == "$A" ]] || fail "состояние изменилось после плохих входных данных"
# релиз-симлинк отвергается
ln -s "$T/releases/$B" "$T/releases/$(printf 'd%.0s' {1..40})"
"$T/ds" switch "$(printf 'd%.0s' {1..40})" 2>/dev/null && fail "принят симлинк-релиз" || true
# симлинк внутри релиза отвергается
F=$(printf 'f%.0s' {1..40}); mkdir -p "$T/releases/$F/site"; echo x > "$T/releases/$F/site/index.html"
ln -s /etc "$T/releases/$F/site/leak"
"$T/ds" switch "$F" 2>/dev/null && fail "принят релиз с симлинком" || true
# релиз без site/index.html отвергается
mkdir "$T/releases/$(printf 'e%.0s' {1..40})"
"$T/ds" switch "$(printf 'e%.0s' {1..40})" 2>/dev/null && fail "принят пустой релиз" || true
# первый выкат без предыдущего: rollback снимает current
rm -f "$T/current" "$T/previous"
"$T/ds" switch "$C" 2>/dev/null; "$T/ds" rollback 2>/dev/null
[[ ! -e "$T/current" ]] || fail "current должен сняться"
# Issue 630: previous совпадает с current (switch оборвался между записью previous и сменой current): отказ, рабочий релиз на месте
"$T/ds" rollback 2>/dev/null && fail "rollback без current и previous прошел" || true
"$T/ds" switch "$C" 2>/dev/null; echo "$C" > "$T/previous"
if out=$("$T/ds" rollback 2>&1); then fail "rollback при previous = current прошел"; fi
[[ $(cur) == "$C" && $(cat "$T/previous") == "$C" && "$out" == *"ничего не изменено"* ]] || fail "rollback при previous = current: $out"
"$T/ds" switch "$A" 2>/dev/null; "$T/ds" rollback 2>/dev/null; [[ $(cur) == "$C" ]] || fail "после следующего switch rollback снова работает"
rm -f "$T/current" "$T/previous"

# --- Issue 372: сбой перезапуска echo-api при переключении ---
touch "$T/unit"
prev() { cat "$T/previous" 2>/dev/null || true; }
restarts() { grep -vx reset "$T/restarts" 2>/dev/null | tr '\n' ' ' | sed 's/ $//' || true; }
rawcalls() { tr '\n' ' ' < "$T/restarts" 2>/dev/null | sed 's/ $//'; }
reset() { rm -f "$T/current" "$T/previous" "$T/restarts" "$T/bad" "$T/hang" "$T/rolled-back" "$T/dead" "$T/slow" "$T/wrong" "$T/crash" "$T/curls" "$T/api-enabled" "$T/nodb" "$T/latedb" "$T/olddb" "$T/worked"; }
rc_of() { local rc=0; "$@" 2>/dev/null || rc=$?; echo "$rc"; }

# 1. нормальное переключение перезапускает API на новом релизе
reset; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null
[[ $(cur) == "$B" && $(prev) == "$A" ]] || fail "1: переключение A->B"
[[ "$(restarts)" == "$A $B" ]] || fail "1: перезапуски '$(restarts)'"

# 2. сбой перезапуска нового релиза: симлинк и previous возвращены, API предыдущего перезапущен, код 10
reset; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null   # current=B, previous=A
rm -f "$T/restarts"; echo "$C" > "$T/bad"
rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 10 ]] || fail "2: код выхода $rc, ожидался 10"
[[ $(cur) == "$B" ]] || fail "2: current $(cur), ожидался B"
[[ $(prev) == "$A" ]] || fail "2: previous '$(prev)', ожидался A (как до попытки)"
[[ "$(restarts)" == "$C $B" ]] || fail "2: перезапуски '$(restarts)', ожидалось C затем B"
[[ -z "$(ls "$T"/.current.* 2>/dev/null)" ]] || fail "2: остался временный симлинк"
grep -q "откат выполнен" "$T/log/switch.log" || fail "2: нет записи об откате в журнале"

# 3. повтор того же релиза после исправления: новый перезапуск, успех
rm -f "$T/bad"; rm -f "$T/restarts"
"$T/ds" switch "$C" 2>/dev/null
[[ $(cur) == "$C" && $(prev) == "$B" ]] || fail "3: повтор C: current $(cur) previous $(prev)"
[[ "$(restarts)" == "$C" ]] || fail "3: перезапуски '$(restarts)'"

# 4. повтор того же SHA, который уже текущий, перезапускает службу (раньше молча ничего не делал)
rm -f "$T/restarts"; "$T/ds" switch "$C" 2>/dev/null
[[ "$(restarts)" == "$C" ]] || fail "4: повтор не перезапустил API: '$(restarts)'"
[[ $(cur) == "$C" && $(prev) == "$B" ]] || fail "4: состояние изменилось"

# 5. повтор текущего релиза, перезапуск падает: возврат на previous, код 10, previous=сбойный релиз (как после rollback)
rm -f "$T/restarts"; echo "$C" > "$T/bad"
rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 10 && $(cur) == "$B" && $(prev) == "$C" ]] || fail "5: rc=$rc current=$(cur) previous=$(prev)"
rm -f "$T/bad"

# 6. откат не удался: сбоят оба релиза, код 11, current остается на предыдущем (человек разберется), цикла нет
reset; "$T/ds" switch "$A" 2>/dev/null
printf '%s\n%s\n' "$A" "$B" > "$T/bad"; rm -f "$T/restarts"
rc=$(rc_of "$T/ds" switch "$B")
[[ "$rc" == 11 ]] || fail "6: код выхода $rc, ожидался 11"
[[ $(cur) == "$A" ]] || fail "6: current $(cur), ожидался A"
[[ "$(restarts)" == "$B $A" ]] || fail "6: перезапуски '$(restarts)' (ровно по одному на релиз)"
grep -q "откат не удался" "$T/log/switch.log" || fail "6: нет записи 'откат не удался'"

# 7. предыдущего релиза не было (первый выкат), перезапуск падает: current снят, код 10
reset; echo "$A" > "$T/bad"
rc=$(rc_of "$T/ds" switch "$A")
[[ "$rc" == 10 && ! -e "$T/current" && -z "$(prev)" ]] || fail "7: rc=$rc"

# 8. зависший перезапуск прерывается по времени и откатывается
reset; "$T/ds" switch "$A" 2>/dev/null; echo "$B" > "$T/hang"
start=$SECONDS; rc=$(rc_of "$T/ds" switch "$B")
[[ "$rc" == 10 && $(cur) == "$A" ]] || fail "8: rc=$rc current=$(cur)"
(( SECONDS - start < 20 )) || fail "8: перезапуск не прерван по времени"

# 9. каталог предыдущего релиза исчез, перезапуск нового падает: код 11, симлинк не переключается на пустоту
reset; "$T/ds" switch "$A" 2>/dev/null; echo "$B" > "$T/bad"; rm -rf "$T/releases/$A"
rc=$(rc_of "$T/ds" switch "$B")
[[ "$rc" == 11 ]] || fail "9: код выхода $rc, ожидался 11"
mkdir -p "$T/releases/$A/site" "$T/releases/$A/api"; echo "$A" > "$T/releases/$A/site/index.html"; rm -f "$T/bad"

# 10. rollback: перезапуск предыдущего падает: код 11; успех: код 0 и API перезапущен
reset; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null; echo "$A" > "$T/bad"
rc=$(rc_of "$T/ds" rollback)
[[ "$rc" == 11 ]] || fail "10: rollback код $rc, ожидался 11"
rm -f "$T/bad" "$T/restarts"; "$T/ds" switch "$B" 2>/dev/null; rm -f "$T/restarts"
"$T/ds" rollback 2>/dev/null; [[ $(cur) == "$A" && "$(restarts)" == "$A" ]] || fail "10: rollback не перезапустил API"

# 11. API не установлен (юнита нет): переключение работает без перезапуска, как раньше
reset; rm -f "$T/unit"; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null
[[ $(cur) == "$B" && ! -e "$T/restarts" ]] || fail "11: без юнита не должно быть перезапусков"
touch "$T/unit"

# 12. канал SSH закрыт (читатель stderr ушел: обрыв связи, отмена задания) во время switch: SIGPIPE не должен убить
#     скрипт между переключением симлинка и откатом; журнал пишется в файл (Б1 приемки PR 390)
reset; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null; echo "$C" > "$T/bad"; rm -f "$T/restarts"
rc=0; ( sleep 0.5; exec "$T/ds" switch "$C" ) 2> >(true) || rc=$?
[[ "$rc" == 10 ]] || fail "12: код выхода $rc при закрытом канале, ожидался 10"
[[ $(cur) == "$B" && $(prev) == "$A" && "$(restarts)" == "$C $B" ]] || fail "12: current $(cur) previous $(prev) перезапуски '$(restarts)'"
grep -q "switch: $B -> $C" "$T/log/switch.log" && grep -q "откат выполнен" "$T/log/switch.log" || fail "12: журнал неполный"
# закрытый канал во время rollback: тоже доходит до перезапуска
reset; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null; rm -f "$T/restarts"
rc=0; ( sleep 0.5; exec "$T/ds" rollback ) 2> >(true) || rc=$?
[[ "$rc" == 0 && $(cur) == "$A" && "$(restarts)" == "$A" ]] || fail "12б: rollback при закрытом канале rc=$rc current=$(cur)"

# 13. повтор единственного релиза (previous пуст), перезапуск падает: current НЕ снимается (сайт жив), код 11 (С1 приемки PR 390)
reset; "$T/ds" switch "$A" 2>/dev/null; echo "$A" > "$T/bad"
rc=$(rc_of "$T/ds" switch "$A")
[[ "$rc" == 11 && $(cur) == "$A" ]] || fail "13: rc=$rc current=$(cur): единственный релиз снят или код не 11"
rm -f "$T/bad"

# 14. перед каждым перезапуском сбрасывается предел запусков (reset-failed), иначе start-limit-hit при откате (Ж3 приемки)
reset; "$T/ds" switch "$A" 2>/dev/null; rm -f "$T/restarts"; echo "$B" > "$T/bad"
"$T/ds" switch "$B" 2>/dev/null || true
[[ "$(rawcalls)" == "reset $B reset $A" ]] || fail "14: порядок вызовов '$(rawcalls)'"

# --- Issue 630, A4-03: перезапуск «успешен», а приложение не поднялось ---
dead() { printf '%s\n' "$@" > "$T/dead"; }
two() { reset; touch "$T/api-enabled"; "$T/ds" switch "$A" 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null; rm -f "$T/restarts" "$T/curls"; }   # current=B, previous=A

# 15. новый релиз не отвечает: сервер сам возвращает прежний, код 10; previous прежний
two; dead "$C"; rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 10 && $(cur) == "$B" && $(prev) == "$A" && "$(restarts)" == "$C $B" ]] || fail "15: rc=$rc current=$(cur) previous=$(prev) перезапуски '$(restarts)'"
# 15б. чужая версия в ответе это не новый релиз
two; echo "$B" > "$T/wrong"; rc=$(rc_of "$T/ds" switch "$C"); [[ "$rc" == 10 && $(cur) == "$B" ]] || fail "15б: rc=$rc current=$(cur)"
# 15в. служба ответила не сразу: выкат успешен
two; echo "$C" > "$T/slow"; rc=$(rc_of "$T/ds" switch "$C"); [[ "$rc" == 0 && $(cur) == "$C" ]] || fail "15в: rc=$rc current=$(cur)"
# 15г. предел перезапусков исчерпан: откат сразу, без ожидания до конца
two; dead "$C"; echo "$C" > "$T/crash"; rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 10 && $(grep -cx "$C" "$T/curls") == 1 ]] || fail "15г: rc=$rc запросов $(grep -cx "$C" "$T/curls")"
# 15д. не отвечает и прежний: код 11, current на прежнем, цикла нет
two; dead "$B" "$C"; rc=$(rc_of "$T/ds" switch "$C"); [[ "$rc" == 11 && $(cur) == "$B" && "$(restarts)" == "$C $B" ]] || fail "15д: rc=$rc current=$(cur)"
# 15е. повтор текущего релиза, не отвечает: не уходим на старый код, решает человек
two; dead "$B"; rc=$(rc_of "$T/ds" switch "$B"); [[ "$rc" == 11 && $(cur) == "$B" && $(prev) == "$A" ]] || fail "15е: rc=$rc current=$(cur) previous=$(prev)"
# 15ж. API не включен (нет файла запуска) или в релизе нет api: ответ не требуется
two; rm -f "$T/api-enabled"; dead "$C"; rc=$(rc_of "$T/ds" switch "$C"); [[ "$rc" == 0 && $(cur) == "$C" ]] || fail "15ж: rc=$rc"
two; rmdir "$T/releases/$C/api"; dead "$C"; rc=$(rc_of "$T/ds" switch "$C"); mkdir "$T/releases/$C/api"; [[ "$rc" == 0 ]] || fail "15ж: релиз без api: rc=$rc"
# 15з. ручной откат на релиз, который не отвечает: код 11
two; dead "$A"; rc=$(rc_of "$T/ds" rollback); [[ "$rc" == 11 && $(cur) == "$A" ]] || fail "15з: rc=$rc"

# --- Issue 2047: релиз отвечает своей версией, но не видит базу ---
nodb() { printf '%s\n' "$@" > "$T/nodb"; }
# 17. новый релиз без базы: сервер возвращает прежний, код 10, причина в журнале
two; nodb "$C"; rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 10 && $(cur) == "$B" && $(prev) == "$A" && "$(restarts)" == "$C $B" ]] || fail "17: rc=$rc current=$(cur) previous=$(prev)"
grep -q "echo-api на релизе $C отвечает, но за 2 с не связался с базой" "$T/log/switch.log" || fail "17: в журнале нет причины"
# 17б. лежит сама база: возврат прежнего релиза это удавшийся откат (10), а не «не удался» (11)
two; nodb "$B" "$C"; rc=$(rc_of "$T/ds" switch "$C"); [[ "$rc" == 10 && $(cur) == "$B" ]] || fail "17б: rc=$rc current=$(cur)"
# 17в. ручной откат при лежащей базе выполняется
two; nodb "$A" "$B"; rc=$(rc_of "$T/ds" rollback); [[ "$rc" == 0 && $(cur) == "$A" ]] || fail "17в: rc=$rc current=$(cur)"
# 17г. база ответила не сразу: выкат ее дожидается
two; echo "$C" > "$T/latedb"; rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 0 && $(cur) == "$C" && $(grep -cx "$C" "$T/curls") == 3 ]] || fail "17г: rc=$rc current=$(cur)"
# 17д. релиз старше этого ответа (поля db нет) выкатывается, как раньше
two; : > "$T/olddb"; rc=$(rc_of "$T/ds" switch "$C"); [[ "$rc" == 0 && $(cur) == "$C" ]] || fail "17д: rc=$rc current=$(cur)"
# 17е. повтор уже текущего релиза без базы: релиз на месте, код 11 (причина не в нем)
two; nodb "$B"; rc=$(rc_of "$T/ds" switch "$B"); [[ "$rc" == 11 && $(cur) == "$B" ]] || fail "17е: rc=$rc current=$(cur)"

# --- Issue 630: повтор отката не возвращает откаченный релиз ---
status() { "$T/ds" status | tr '\n' ' '; }
# 16. второй rollback отказывает и ничего не меняет, status называет откаченный релиз
two; [[ "$(status)" == "current=$B previous=$A " ]] || fail "16: до отката '$(status)'"
"$T/ds" rollback 2>/dev/null; [[ "$(status)" == "current=$A previous=$B rolledback=$B " ]] || fail "16: после отката '$(status)'"
rm -f "$T/restarts"; rc=$(rc_of "$T/ds" rollback)
[[ "$rc" == 1 && $(cur) == "$A" && $(prev) == "$B" && -z "$(restarts)" ]] || fail "16: повтор отката rc=$rc current=$(cur)"
# 16б. следующий выкат снимает отметку: откат с него работает; осознанный выкат того же B тоже
"$T/ds" switch "$C" 2>/dev/null; [[ "$(status)" == "current=$C previous=$A " ]] || fail "16б: '$(status)'"
"$T/ds" rollback 2>/dev/null; [[ $(cur) == "$A" ]] || fail "16б: откат после нового выката"
two; "$T/ds" rollback 2>/dev/null; "$T/ds" switch "$B" 2>/dev/null; "$T/ds" switch "$C" 2>/dev/null; "$T/ds" rollback 2>/dev/null
[[ $(cur) == "$B" ]] || fail "16б: B выкачен заново, откат на него отвергнут"
# 16в. неудачный выкат после отката возвращает и отметку
two; "$T/ds" rollback 2>/dev/null; dead "$C"; rc=$(rc_of "$T/ds" switch "$C")
[[ "$rc" == 10 && "$(status)" == "current=$A previous=$B rolledback=$B " ]] || fail "16в: rc=$rc '$(status)'"
# 16г. повтор текущего релиза после отката, перезапуск падает: на откаченный не возвращаемся
two; "$T/ds" rollback 2>/dev/null; echo "$A" > "$T/bad"; rc=$(rc_of "$T/ds" switch "$A")
[[ "$rc" == 11 && $(cur) == "$A" ]] || fail "16г: rc=$rc current=$(cur)"
# 16д. сервер сам ушел с упавшего текущего релиза (случай 5): ручной откат на него не возвращает
two; echo "$B" > "$T/bad"; rc=$(rc_of "$T/ds" switch "$B"); rm -f "$T/bad"; [[ "$rc" == 10 && $(cur) == "$A" ]] || fail "16д: rc=$rc"
rc=$(rc_of "$T/ds" rollback); [[ "$rc" == 1 && $(cur) == "$A" ]] || fail "16д: rollback rc=$rc current=$(cur)"
# 16е. откат оборвался между отметкой и переключением: отметка стоит на текущем релизе, повтор отката работает
two; echo "$B" > "$T/rolled-back"; rc=$(rc_of "$T/ds" rollback); [[ "$rc" == 0 && $(cur) == "$A" ]] || fail "16е: rc=$rc current=$(cur)"

# --- Issue 2049: откат на любой отработавший релиз по SHA ---
D=$(printf '4%.0s' {1..40}); G=$(printf '5%.0s' {1..40})
for id in $D $G; do mkdir -p "$T/releases/$id/site" "$T/releases/$id/api"; echo "$id" > "$T/releases/$id/site/index.html"; done
tg() { "$T/ds" targets | tr '\n' ' '; }
four() { two; "$T/ds" switch "$C" 2>/dev/null; "$T/ds" switch "$D" 2>/dev/null; rm -f "$T/restarts" "$T/curls"; }   # A B C D, current=D
# 18. на третий релиз назад одним действием; отметка «ушли откатом» та же, что у обычного отката
four; [[ "$(tg)" == "$C $B $A " ]] || fail "18: список '$(tg)'"
"$T/ds" rollback "$A" 2>/dev/null || fail "18: откат на A не прошел"
[[ "$(status)" == "current=$A previous=$D rolledback=$D " && "$(restarts)" == "$A" && -z "$(tg)" ]] || fail "18: '$(status)' перезапуски '$(restarts)' список '$(tg)'"
rc=$(rc_of "$T/ds" rollback); [[ "$rc" == 1 && $(cur) == "$A" ]] || fail "18: повтор обычного отката вернул откаченный релиз"
# 18б. релизы, с которых ушли, назад не предлагаются и после следующего выката; отработавшие до них остаются
four; "$T/ds" rollback "$B" 2>/dev/null; "$T/ds" switch "$G" 2>/dev/null; [[ "$(tg)" == "$B $A " ]] || fail "18б: '$(tg)'"
for id in $C $D; do rc=$(rc_of "$T/ds" rollback "$id"); [[ "$rc" == 1 && $(cur) == "$G" && $(prev) == "$B" ]] || fail "18б: откат на $id: rc=$rc"; done
"$T/ds" rollback "$A" 2>/dev/null; [[ $(cur) == "$A" ]] || fail "18б: второй откат, глубже"
# 18в. отказ до переключения: текущий, не работавший, удаленный с диска, неполный SHA, лишний аргумент
four; for bad in "$D" "$G" "${A:0:12}" "../x" ""; do rc=$(rc_of "$T/ds" rollback "$bad"); [[ "$rc" == 1 && "$(status)" == "current=$D previous=$C " && -z "$(restarts)" ]] || fail "18в: '$bad' rc=$rc '$(status)'"; done
rc=$(rc_of "$T/ds" rollback "$A" x); [[ "$rc" == 1 && $(cur) == "$D" ]] || fail "18в: лишний аргумент"
mv "$T/releases/$A" "$T/gone"; [[ "$(tg)" == "$C $B " ]] || fail "18в: удаленный релиз в списке"; rc=$(rc_of "$T/ds" rollback "$A"); mv "$T/gone" "$T/releases/$A"; [[ "$rc" == 1 && $(cur) == "$D" ]] || fail "18в: удаленный"
# 18г. выбранный релиз не поднялся или не видит базу: нынешний возвращен, код 10, список и отметки прежние
for how in dead nodb; do four; $how "$A"; rc=$(rc_of "$T/ds" rollback "$A")
  [[ "$rc" == 10 && "$(status)" == "current=$D previous=$C " && "$(restarts)" == "$A $D" && "$(tg)" == "$C $B $A " ]] || fail "18г $how: rc=$rc '$(status)' '$(tg)'"; done
# 18д. релиз, не поднявшийся при выкате, отработавшим не считается; ушли обычным откатом: тоже
four; dead "$G"; rc=$(rc_of "$T/ds" switch "$G"); [[ "$rc" == 10 && "$(tg)" == "$C $B $A " ]] || fail "18д: '$(tg)'"
rm "$T/dead"; "$T/ds" rollback 2>/dev/null; "$T/ds" switch "$G" 2>/dev/null; [[ "$(tg)" == "$C $B $A " ]] || fail "18д: после отката с D '$(tg)'"
four; echo "$D" > "$T/bad"; rc=$(rc_of "$T/ds" switch "$D"); rm "$T/bad"; "$T/ds" switch "$G" 2>/dev/null; [[ "$rc" == 10 && "$(tg)" == "$C $B $A " ]] || fail "18д: сервер сам ушел с D: '$(tg)'"
# 18е. перезапуск текущего список не меняет; осознанный выкат откаченного возвращает его в список
four; "$T/ds" switch "$D" 2>/dev/null; [[ "$(tg)" == "$C $B $A " ]] || fail "18е: '$(tg)'"
"$T/ds" rollback 2>/dev/null; "$T/ds" switch "$D" 2>/dev/null; "$T/ds" switch "$G" 2>/dev/null; [[ "$(tg)" == "$D $C $B $A " ]] || fail "18е: D выкачен снова '$(tg)'"
# 18ж. первый вызов после обновления скрипта (списка еще нет): известны текущий и прежний, откаченный не предлагается
two; rm "$T/worked"; [[ "$(tg)" == "$A " && ! -e "$T/worked" ]] || fail "18ж: '$(tg)'"; "$T/ds" switch "$C" 2>/dev/null; [[ "$(tg)" == "$B $A " ]] || fail "18ж: после выката '$(tg)'"
two; "$T/ds" rollback 2>/dev/null; rm "$T/worked"; [[ -z "$(tg)" ]] || fail "18ж: откаченный B в списке '$(tg)'"
# 18з. закрытый канал SSH: откат доходит до перезапуска
four; rc=0; ( sleep 0.3; exec "$T/ds" rollback "$B" ) 2> >(true) || rc=$?; [[ "$rc" == 0 && $(cur) == "$B" && "$(restarts)" == "$B" ]] || fail "18з: rc=$rc"
# 18и. место на диске кончилось за время перезапуска (список не пишется): возврат все равно выполнен, удачный выкат не красный
four; dead "$A"; : > "$T/full"; rc=$(rc_of "$T/ds" rollback "$A"); rm -rf "$T/full" "$T/worked.tmp"
[[ "$rc" == 10 && "$(status)" == "current=$D previous=$C " && "$(restarts)" == "$A $D" ]] || fail "18и: rc=$rc '$(status)'"
four; : > "$T/full"; rc=$(rc_of "$T/ds" switch "$G"); rm -rf "$T/full" "$T/worked.tmp"; [[ "$rc" == 0 && $(cur) == "$G" ]] || fail "18и: выкат rc=$rc"
# 18к. процесс убит посреди отката на A: обычный откат не возвращает релиз, с которого уходили, повтор доводит дело до конца
killed() { sed "$1" "$T/ds" > "$T/ds-kill"; ! cmp -s "$T/ds" "$T/ds-kill" || fail "18к: подмена не сработала"; chmod +x "$T/ds-kill"; "$T/ds-kill" rollback "$A" 2>/dev/null && fail "18к: не убит" || true; }
for at in 's/^      point "\$id"$/      kill -9 $$/' 's/^      set_rolled_back "\$cur"$/      kill -9 $$/'; do   # второй: в обеих ветках отката отступ один
  four; killed "$at"; [[ "$(status)" == "current=$D previous=$D " ]] || fail "18к: до смены релиза '$(status)'"
  rc=$(rc_of "$T/ds" rollback); [[ "$rc" == 1 && $(cur) == "$D" ]] || fail "18к: обычный откат rc=$rc"
  "$T/ds" rollback "$A" 2>/dev/null; [[ "$(status)" == "current=$A previous=$D rolledback=$D " ]] || fail "18к: повтор '$(status)'"
done
four; killed 's/^      log "rollback: .*выбран по SHA.*/      kill -9 $$/'; [[ "$(status)" == "current=$A previous=$D rolledback=$D " && -z "$(restarts)" ]] || fail "18к: после смены '$(status)'"
"$T/ds" switch "$A" 2>/dev/null; [[ "$(status)" == "current=$A previous=$D rolledback=$D " && "$(restarts)" == "$A" && -z "$(tg)" ]] || fail "18к: перезапуск '$(status)'"

echo "deploy-switch: все проверки прошли"
