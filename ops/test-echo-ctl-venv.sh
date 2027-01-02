#!/usr/bin/env bash
# Issue #315: сборка окружения python в echo-ctl api-install (build_venv). Окружение собирает числовой идентификатор без учетной
# записи, его процессы убиваются после сборки, готовое окружение принадлежит root и никому кроме него не открыто на запись,
# в том числе то, что пакет во время установки или чужой процесс пытались оставить за собой. Нужен root: sudo ops/test-echo-ctl-venv.sh
# shellcheck disable=SC2034
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
T=$(mktemp -d); chmod 755 "$T"
die() { echo "die: $*" >&2; exit 1; }
log() { echo "log: $*" >&2; }
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
CONTENT_ID=$(sed -n 's/^CONTENT_ID=\([0-9]*\).*/\1/p' "$here/echo-ctl")
trap 'pkill -KILL -u "$CONTENT_ID" 2>/dev/null || true; rm -rf "$T"' EXIT
SUBUID_FILE=$T/no-subuid; SUBGID_FILE=$T/no-subgid; NSSWITCH_FILE=$T/no-nsswitch
for fn in id_taken subid_taken subid_files_only content_resolves content_id as_content live_content_procs kill_content_procs build_venv; do
  eval "$(sed -n "/^$fn() {/,/^}/p" "$here/echo-ctl")"
  declare -F "$fn" >/dev/null || fail "в echo-ctl нет функции $fn"
done
# install из uutils 0.8.0 (выпуск Ubuntu 26.04; в 0.10.0 исправлено) не принимает номер без учетной записи (Issue 1459): на такой вызов здесь тоже отказ
install() {
  if [[ " $* " =~ \ -[og]\ [0-9]+\  ]]; then echo "install: invalid user" >&2; return 1; fi
  command install "$@"
}
grep -q 'build_venv "$work" "$VENVS/$vid"' "$here/echo-ctl" || fail "api-install не зовет build_venv"
! grep -q 'runuser -u nobody' "$here/echo-ctl" || fail "в echo-ctl осталась сборка под nobody"

work=$T/work; mkdir -p "$work/src/wheelhouse"; chmod 755 "$work" "$work/src" "$work/src/wheelhouse"
# крошечный настоящий wheel: pip ставит его без сети с проверкой хэша
python3 - "$work/src/wheelhouse/probe-1.0-py3-none-any.whl" <<'PY'
import base64, hashlib, sys, zipfile
files = {"probe.py": b"VALUE = 7\n",
         "probe-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: probe\nVersion: 1.0\n",
         "probe-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
record = "".join("%s,sha256=%s,%d\n" % (n, base64.urlsafe_b64encode(hashlib.sha256(d).digest()).decode().rstrip("="), len(d))
                 for n, d in files.items()) + "probe-1.0.dist-info/RECORD,,\n"
with zipfile.ZipFile(sys.argv[1], "w") as z:
    for n, d in files.items():
        z.writestr(n, d)
    z.writestr("probe-1.0.dist-info/RECORD", record)
PY
printf 'probe==1.0 \\\n    --hash=sha256:%s\n' "$(sha256sum "$work/src/wheelhouse/"*.whl | cut -d' ' -f1)" > "$work/src/requirements.lock"
chmod -R go+rX "$work/src"

# процесс того же идентификатора, оставшийся «с прошлого раза»: после сборки он не должен пережить передачу окружения root
setpriv --reuid="$CONTENT_ID" --regid="$CONTENT_ID" --clear-groups -- sleep 300 & leftover=$!
# umask 000: пакет и venv создают файлы, открытые на запись всем; после передачи root таких остаться не должно
(umask 000; build_venv "$work" "$T/venv") || fail "окружение не собралось"
[[ "$("$T/venv/bin/python" -I -c 'import probe; print(probe.VALUE)')" == 7 ]] || fail "пакет из wheel не установлен"
[[ "$(stat -c '%u:%g' "$T/venv")" == 0:0 ]] || fail "окружение не принадлежит root"
[[ -z "$(find "$T/venv" ! -uid 0 -print -quit)" ]] || fail "в окружении остались чужие файлы"
[[ -z "$(find "$T/venv" ! -type l -perm /022 -print -quit)" ]] || fail "в окружении есть файлы, открытые на запись группе или всем"
[[ -z "$(live_content_procs "$CONTENT_ID")" ]] || fail "процессы идентификатора сборки живы"
wait "$leftover" 2>/dev/null || true
[[ "$(stat -c '%u:%g %a' "$work/build")" == "0:0 700" ]] || fail "каталог сборки не закрыт"
for u in nobody "#$CONTENT_ID"; do
  id=${u#\#}; [[ $u == nobody ]] && id=$(id -u nobody)
  ! setpriv --reuid="$id" --regid="$id" --clear-groups -- /bin/sh -c ': > "$1/probe.new"' sh "$T/venv/bin" 2>/dev/null || fail "$u пишет в окружение"
done
# занятый числовой идентификатор: отказ, а не сборка под чужой учетной записью
rm -rf "$work/build" "$T/venv"
(CONTENT_ID=0; build_venv "$work" "$T/venv") >/dev/null 2>&1 && fail "сборка под занятым идентификатором принята" || true
[[ ! -e $T/venv ]] || fail "после отказа осталось окружение"

# Issue 2049: уборка в api-install оставляет окружения всех лежащих релизов, иначе откат на них невозможен
ROOT=$T/opt; VENVS=$ROOT/venvs; mkdir -p "$VENVS"
eval "$(sed -n '/^lock_id() {/,/}$/p' "$here/echo-ctl" | sed '/^}$/q')"; declare -F lock_id >/dev/null || fail "в echo-ctl нет функции lock_id"
for i in 1 2 3 4 5 6 7; do
  api=$ROOT/releases/$(printf "$i%.0s" {1..40})/api; mkdir -p "$api"; echo "x==$i" > "$api/requirements.lock"; v=$(lock_id "$api"); mkdir "$VENVS/$v"; touch -d "@$((1700000000 + i))" "$VENVS/$v"
  (( i > 2 )) || rm -rf "${api%/api}"   # два самых старых окружения остались без релиза
done
vid=$v; sweep=$(sed -n '/^    keep=" \$vid "$/,/^    done$/p; /^    ls -1dt "\$VENVS"/,/^    done$/p' "$here/echo-ctl")
[[ "$sweep" == *'rm -rf -- "$d"'* ]] || fail "уборка окружений в echo-ctl не найдена"
eval "$sweep"
[[ $(find "$VENVS" -mindepth 1 -maxdepth 1 | wc -l) == 5 ]] || fail "уборка: осталось $(ls "$VENVS" | wc -l) окружений, нужно 5"
for api in "$ROOT"/releases/*/api; do [[ -d $VENVS/$(lock_id "$api") ]] || fail "уборка удалила окружение лежащего релиза ${api%/api}"; done
echo "test-echo-ctl-venv: окружение собирается отдельным идентификатором и достается root"
