#!/usr/bin/env bash
# Проверка deploy-switch на временном каталоге (без root и без сервера).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T/releases" "$T/run"
sed -e "s#^ROOT=/opt/echo#ROOT=$T#" -e "s#^LOGDIR=/var/log/echo#LOGDIR=$T/log#" \
    -e "s#install -d -m 0750 -o root -g root#install -d -m 0750#" \
    -e "s#^LOCKDIR=.*#LOCKDIR=$T/run#" -e "s#install -d -m 0700 -o root -g root#install -d -m 0700#" \
    -e "s#^SYSTEMCTL=.*#SYSTEMCTL=$T/systemctl#" -e "s#^RESTART_TIMEOUT=[0-9]*#RESTART_TIMEOUT=2#" "$here/deploy-switch" > "$T/ds"
chmod +x "$T/ds"
# Подмена systemctl: юнит echo-api «установлен», только если есть файл $T/unit; restart пишет в $T/restarts релиз,
# на который указывает current в момент перезапуска; падает, если этот релиз записан в $T/bad (одна строка на релиз),
# и зависает, если записан в $T/hang.
cat > "$T/systemctl" <<STUB
#!/usr/bin/env bash
case "\$1" in
  cat) [[ -f "$T/unit" ]] ;;
  reset-failed) echo reset >> "$T/restarts" ;;
  restart)
    id=\$(basename "\$(readlink "$T/current" 2>/dev/null)")
    echo "\$id" >> "$T/restarts"
    grep -qx "\$id" "$T/hang" 2>/dev/null && sleep 30
    ! grep -qx "\$id" "$T/bad" 2>/dev/null ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$T/systemctl"
A=$(printf 'a%.0s' {1..40}); B=$(printf 'b%.0s' {1..40}); C=$(printf 'c%.0s' {1..40})
for id in $A $B $C; do mkdir -p "$T/releases/$id/site"; echo "$id" > "$T/releases/$id/site/index.html"; done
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
reset() { rm -f "$T/current" "$T/previous" "$T/restarts" "$T/bad" "$T/hang"; }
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
mkdir -p "$T/releases/$A/site"; echo "$A" > "$T/releases/$A/site/index.html"; rm -f "$T/bad"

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

echo "deploy-switch: все проверки прошли"
