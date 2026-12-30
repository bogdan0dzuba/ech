#!/usr/bin/env bash
# Песочница для echo-sysupdate + root-apply.sh --from-sysupdate (решение 62): свое пространство монтирования, tmpfs поверх
# shellcheck disable=SC2034,SC2154  # переменные используются в eval проверок chk
# каталогов сервера, заглушки systemctl/curl/runuser/caddy/logger, свой ключ RSA вместо ключей GitHub.
# Проверяет: установку владельцем, применение, повтор, запрет отката версии, подмену архива, выключатель, check без изменений,
# откат при сбое root-apply.sh, при падении сайта и при попытке изменить sudoers, обрыв канала, SIGKILL, выключенный таймер. Нужен root: sudo ops/test-echo-sysupdate.sh
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }
# Части для параллельных заданий CI (Issue 931): 1 = сценарии 3-22, 2 = сценарии 23-26; установка и первое применение
# (сценарии 1 и 2) идут в обеих. Без аргумента выполняется все подряд. Две части на одной машине разом не запускать (pkill).
part=${1:-all}
if [[ "$part" == inner ]]; then part=${2:-}; inner=1; else inner=0; fi
[[ "$part" == all || "$part" == 1 || "$part" == 2 ]] || { echo "неизвестная часть: $part (all, 1 или 2)"; exit 2; }

if [[ $inner == 0 ]]; then
  S=$(mktemp -d /tmp/sysupd-sbx.XXXXXX); export S
  mkdir -p "$S/repo"; cp -a "$repo/ops" "$S/repo/ops"   # /home закрывается tmpfs, рабочая копия может лежать там
  placeholders=()
  for b in /usr/bin/caddy /usr/bin/logger; do [[ -e $b ]] || { : > "$b"; placeholders+=("$b"); }; done
  trap 'for h in "$S"/state/holder_*; do [[ -f $h ]] && kill "$(cat "$h")" 2>/dev/null; done; rm -rf "$S"; for p in "${placeholders[@]}"; do rm -f "$p"; done' EXIT
  unshare -m "$0" inner "$part"
  exit $?
fi

# ---------------- внутри пространства монтирования ----------------
repo=$S/repo
ST=$S/state; mkdir -p "$ST" "$S/stubs" "$S/fx"
mount --make-rprivate /
cat > "$S/stubs/systemctl" <<'EOF'
#!/bin/bash
ST=$S/state
echo "systemctl $*" >> $ST/calls
args=(); for a in "$@"; do [[ $a == --quiet || $a == --now || $a == --no-pager ]] || args+=("$a"); done
verb=${args[0]:-}; unit=${args[1]:-}
q=0; [[ "$*" == *--quiet* ]] && q=1
# Сокет как в systemd 255 (приемка PR 684 на 16d5ad7): адрес держит настоящий процесс-держатель; daemon-reload при смене
# ListenDatagram или удалении unit-файла оставляет сокет активным, но адрес отпускает, а Listen показывает адрес из файла.
file_addr() { sed -n 's/^ListenDatagram=//p' "/etc/systemd/system/$1" 2>/dev/null | head -n1; }
drop() { [[ -f $ST/holder_$1 ]] && kill "$(cat "$ST/holder_$1")" 2>/dev/null; rm -f "$ST/holder_$1"; }
hold() {  # hold UNIT: занять адрес из unit-файла; не вышло (адрес занят): ошибка запуска
  local a; a=$(file_addr "$1"); drop "$1"; echo "$a" > "$ST/listen_$1"
  [[ -n $a ]] || return 0
  # дескрипторы вызывающего (блокировка root-apply на fd 9, каналы echo-sysupdate) держатель закрывает сразу
  setsid python3 -I -c 'import os, signal, socket, sys
os.closerange(3, 1024)
h, _, p = sys.argv[1].rpartition(":"); s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((h, int(p))); signal.pause()' "$a" </dev/null >/dev/null 2>&1 &
  echo $! > "$ST/holder_$1"; sleep 0.3; kill -0 "$(cat "$ST/holder_$1")" 2>/dev/null
}
case "$verb" in
  daemon-reload)
    for f in "$ST"/active_*.socket; do
      [[ -f $f ]] || continue; u=${f#"$ST"/active_}
      if [[ ! -f /etc/systemd/system/$u || "$(file_addr "$u")" != "$(cat "$ST/listen_$u" 2>/dev/null)" ]]; then drop "$u"; file_addr "$u" > "$ST/listen_$u"; fi
    done
    exit 0 ;;
  reload|restart)
    if [[ $unit == caddy.service ]]; then
      grep -q '#INVALID' /etc/caddy/Caddyfile && { echo "stub: caddy invalid" >&2; exit 1; }
      cp /etc/caddy/Caddyfile $ST/loaded_caddyfile
    fi
    [[ $unit == *.timer ]] && touch "$ST/active_$unit"
    if [[ $unit == *.socket ]]; then  # перезапуск сокета занимает адрес из текущего unit-файла
      [[ -f $ST/fail_start_$unit ]] && { drop "$unit"; rm -f "$ST/active_$unit"; exit 1; }
      hold "$unit" || { rm -f "$ST/active_$unit"; exit 1; }; touch "$ST/active_$unit"
    fi
    exit 0 ;;
  start)  # запущенный unit start не меняет (и не возвращает отпущенный адрес); сокет при запуске занимает адрес из файла
    [[ -f $ST/fail_start_$unit ]] && exit 1
    if [[ ! -f $ST/active_$unit && $unit == *.socket ]]; then hold "$unit" || exit 1; fi
    touch "$ST/active_$unit"; exit 0 ;;
  show)  # только «show -p Listen --value UNIT» для сокета
    u=${args[$((${#args[@]} - 1))]}; [[ -f $ST/listen_$u ]] && echo "$(cat "$ST/listen_$u") (Datagram)"; exit 0 ;;
  stop) drop "$unit"; rm -f "$ST/active_$unit"; exit 0 ;;
  enable)
    touch "$ST/enabled_$unit"
    if [[ "$*" == *--now* && ! -f $ST/active_$unit ]]; then [[ $unit == *.socket ]] && { hold "$unit" || exit 1; }; touch "$ST/active_$unit"; fi
    exit 0 ;;
  disable) rm -f "$ST/enabled_$unit"; [[ "$*" == *--now* ]] && { drop "$unit"; rm -f "$ST/active_$unit"; }; exit 0 ;;
  is-enabled) if [[ -f $ST/enabled_$unit ]]; then ((q)) || echo enabled; exit 0; fi; ((q)) || echo disabled; exit 1 ;;
  is-active)
    case $unit in
      caddy.service) ((q)) || echo active; exit 0 ;;
      echo-api.service) ((q)) || echo active; exit 0 ;;
      *) if [[ -f $ST/active_$unit ]]; then ((q)) || echo active; exit 0; fi; ((q)) || echo inactive; exit 3 ;;
    esac ;;
  *) exit 0 ;;
esac
EOF
cat > "$S/stubs/curl" <<'EOF'
#!/bin/bash
# живая проверка сайтов: падает, если в Caddyfile есть #SITE_DOWN
grep -q '#SITE_DOWN' /etc/caddy/Caddyfile && exit 7
printf 200
EOF
cat > "$S/stubs/runuser" <<'EOF'
#!/bin/bash
# runuser -u echo-deploy -- sudo -n /opt/echo/bin/echo-ctl CMD : echo-ctl запускается от root напрямую
[[ "$1" == -u ]] && shift 2; [[ "$1" == -- ]] && shift
[[ "$1" == sudo ]] && { shift; [[ "$1" == -n ]] && shift; }
exec "$@"
EOF
printf '#!/bin/bash\n[[ "$1" == validate ]] || exit 0\nf=${3:-/etc/caddy/Caddyfile}\n! grep -q "#INVALID" "$f"\n' > "$S/stubs/caddy"
printf '#!/bin/bash\nexit 0\n' > "$S/stubs/logger"
sed -i "s#\$S/state#$ST#g" "$S"/stubs/*   # echo-sysupdate запускает root-apply.sh с пустым окружением: путь вписан в заглушку
chmod 755 "$S"/stubs/*
for b in systemctl curl caddy logger; do mount --bind "$S/stubs/$b" "/usr/bin/$b"; done
mount --bind "$S/stubs/runuser" /usr/sbin/runuser
printf 'ID=ubuntu\nVERSION_ID=26.04\n' > "$S/fx/os-release"; mount --bind "$S/fx/os-release" /etc/os-release
cp /etc/passwd "$S/fx/passwd"; cp /etc/group "$S/fx/group"
getent passwd echo-deploy >/dev/null || echo 'echo-deploy:x:2901:2901::/home/echo-deploy:/bin/bash' >> "$S/fx/passwd"
getent passwd echo >/dev/null || echo 'echo:x:2902:2902::/var/lib/echo:/usr/sbin/nologin' >> "$S/fx/passwd"
getent group echo-deploy >/dev/null || echo 'echo-deploy:x:2901:' >> "$S/fx/group"
getent group echo >/dev/null || echo 'echo:x:2902:' >> "$S/fx/group"
mount --bind "$S/fx/passwd" /etc/passwd; mount --bind "$S/fx/group" /etc/group
mkdir -p /etc/sudoers.d /etc/caddy /opt/echo /etc/echo /var/log/echo
for d in /opt/echo /etc/echo /etc/caddy /etc/systemd/system /var/lib /run /var/log/echo /var/backups /home /etc/sudoers.d; do mount -t tmpfs tmpfs "$d"; done
chmod 755 /opt/echo /etc/echo /etc/caddy /etc/systemd/system /var/lib /var/backups /home; chmod 750 /etc/sudoers.d
install -d -m 755 /opt/echo/bin
cat > /opt/echo/bin/deploy-switch <<'DSEOF'
#!/bin/bash
# старый deploy-switch (песочница): status отвечает, остальное отвергается
case "${1:-}" in status) printf 'current=\nprevious=\n' ;; *) exit 1 ;; esac
DSEOF
chmod 755 /opt/echo/bin/deploy-switch
printf '#!/bin/bash\n# старый echo-ctl\n[[ "$1" == status ]]\n' > /opt/echo/bin/echo-ctl; chmod 755 /opt/echo/bin/echo-ctl
install -m 600 /dev/null /etc/echo/token.env
cp "$repo/ops/Caddyfile" /etc/caddy/Caddyfile; sed -i '1i # echo-managed (песочница)' /etc/caddy/Caddyfile
printf 'echo-deploy ALL=(root) NOPASSWD: /opt/echo/bin/echo-ctl\n' > /etc/sudoers.d/echo-deploy; chmod 440 /etc/sudoers.d/echo-deploy
install -d -m 700 -o echo-deploy -g echo-deploy /home/echo-deploy /home/echo-deploy/sysupdate

# ---- ключ и токены ----
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$S/key.pem" 2>/dev/null
mod=$(openssl rsa -in "$S/key.pem" -noout -modulus | cut -d= -f2)
python3 - "$mod" > "$S/jwks.json" <<'EOF'
import base64, json, sys
n = base64.urlsafe_b64encode(bytes.fromhex(sys.argv[1])).rstrip(b"=").decode()
print(json.dumps({"keys": [{"kty": "RSA", "kid": "t1", "alg": "RS256", "e": "AQAB", "n": n}]}))
EOF
mint() {  # mint TAR COMMIT [MODE] -> токен в inbox
  python3 - "$1" "$2" "$S/key.pem" "${3:-apply}" > /home/echo-deploy/sysupdate/token <<'EOF'
import base64, hashlib, json, subprocess, sys, time
tar, commit, key, mode = sys.argv[1:]
b = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode()
now = int(time.time()); wf = "bogdan0dzuba/ech/.github/workflows/sysupdate.yml@refs/heads/main"
c = {"iss": "https://token.actions.githubusercontent.com", "aud": "echo-sysupdate:" + mode + ":" + hashlib.sha256(open(tar, "rb").read()).hexdigest(),
     "repository": "bogdan0dzuba/ech", "repository_id": "1488787173", "repository_owner_id": "90786425", "ref": "refs/heads/main",
     "workflow_ref": wf, "job_workflow_ref": wf, "environment": "sysupdate", "runner_environment": "github-hosted",
     "event_name": "push", "sha": commit, "workflow_sha": commit, "run_id": "77", "run_attempt": "1", "iat": now, "nbf": now, "exp": now + 300}
si = b(json.dumps({"alg": "RS256", "kid": "t1"}).encode()) + "." + b(json.dumps(c).encode())
sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key], input=si.encode(), capture_output=True, check=True).stdout
print(si + "." + b(sig))
EOF
}
# bundle NAME COMMIT_HEX_CHAR CTIME [ПРАВКА...] : архив ops из рабочего дерева с правкой (функция-строка, выполняется в stage)
bundle() {
  local name=$1 c=$2 t=$3; shift 3
  local stage=$S/b-$name; rm -rf "$stage"; mkdir -p "$stage"
  cp -a "$repo/ops" "$stage/ops"
  (cd "$stage" && for e in "$@"; do eval "$e"; done)
  printf 'commit=%s\ncommit_time=%s\n' "$(printf "$c%.0s" {1..40})" "$t" > "$stage/ops/BUILD"
  (cd "$stage" && tar --owner=0 --group=0 --numeric-owner -cf "$S/$name.tar" ops/BUILD ops/root-apply.sh ops/deploy-switch ops/echo-ctl ops/echo-backup ops/echo-watch ops/echo-upkeep ops/echo-api.service ops/echo-backup.service ops/echo-backup.timer ops/Caddyfile \
    ops/echo-sysupdate ops/sysupdate_verify.py ops/sysupdate-policy ops/systemd/*.service ops/systemd/*.timer ops/systemd/*.socket ops/systemd/*.conf)
  install -m 600 -o echo-deploy -g echo-deploy "$S/$name.tar" /home/echo-deploy/sysupdate/echo-ops.tar
  mint "$S/$name.tar" "$(printf "$c%.0s" {1..40})" "${BMODE:-apply}"
  chown echo-deploy:echo-deploy /home/echo-deploy/sysupdate/token
}
NOW=$(date +%s)
before_units() {  # вставить строку в ops/root-apply.sh перед шагом unit-файлов (после замены echo-ctl)
  python3 - "$1" <<'PY'
import sys
p = "ops/root-apply.sh"; s = open(p).read(); m = 'log "2/4. Unit-файлы"'
assert m in s; open(p, "w").write(s.replace(m, sys.argv[1] + "\n" + m, 1))
PY
}
snapfs() { find /opt/echo /etc/caddy /etc/systemd/system /etc/sudoers.d /etc/echo -printf '%p %M %u:%g\n' | sort; find /opt/echo /etc/caddy /etc/systemd/system /etc/sudoers.d /etc/echo -type f -exec sha256sum {} + | sort; }
fails=0
chk() { if eval "$1"; then echo "  ok: $2"; else echo "  ПРОВАЛ: $2"; fails=$((fails+1)); echo "--- вывод:"; tail -n 25 "$ST/out"; fi; }
ctl() { rc=0; /opt/echo/bin/echo-ctl "$@" > "$ST/out" 2>&1 || rc=$?; }

echo "== 1. установка владельцем: root-apply.sh вручную из каталога root"
inst=$(mktemp -d); cp -a "$repo/ops" "$inst/ops"; chown -R root:root "$inst"; chmod -R go-w "$inst"
rc=0; bash "$inst/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]]' "root-apply.sh вручную rc=0"
chk 'cmp -s "$repo/ops/echo-sysupdate" /opt/echo/bin/echo-sysupdate && cmp -s "$repo/ops/sysupdate_verify.py" /opt/echo/lib/sysupdate_verify.py' "echo-sysupdate и проверка установлены"
chk 'cmp -s "$repo/ops/sysupdate-policy" /etc/echo/sysupdate-policy && [[ $(stat -c "%U %a" /etc/echo/sysupdate-policy) == "root 644" ]]' "политика доверия установлена root 0644"
chk 'cmp -s "$repo/ops/echo-ctl" /opt/echo/bin/echo-ctl' "новый echo-ctl с командами sysupdate"
chk 'cmp -s "$repo/ops/deploy-switch" /opt/echo/bin/deploy-switch && [[ "$(stat -c %U:%G:%a /opt/echo/bin/deploy-switch)" == root:root:755 ]]' "deploy-switch из архива установлен root:root 755 (Issue 392)"
chk 'grep -q "старый deploy-switch" /var/backups/echo-root-apply/*/deploy-switch' "копия прежнего deploy-switch сохранена"
chk 'cmp -s "$repo/ops/echo-watch" /opt/echo/bin/echo-watch && [[ "$(stat -c %U:%G:%a /opt/echo/bin/echo-watch)" == root:root:755 ]]' "сторож echo-watch установлен root:root 755 (Issue 628)"
chk '[[ -f $ST/enabled_echo-watch.timer && -f $ST/active_echo-watch.timer ]]' "таймер сторожа включен и запущен"
chk 'cmp -s "$repo/ops/echo-upkeep" /opt/echo/bin/echo-upkeep && [[ -f $ST/enabled_echo-upkeep.timer && -f $ST/active_echo-upkeep.timer ]]' "еженедельное обслуживание установлено, таймер включен"
chk 'cmp -s "$repo/ops/systemd/echo-ai-probe.service" /etc/systemd/system/echo-ai-probe.service && [[ -f $ST/enabled_echo-ai-probe.timer && -f $ST/active_echo-ai-probe.timer ]]' "контрольные вопросы нейросетям: служба установлена, таймер включен (Issue 662)"
chk 'cmp -s "$repo/ops/echo-api.service" /etc/systemd/system/echo-api.service && cmp -s "$repo/ops/echo-backup.service" /etc/systemd/system/echo-backup.service' "unit-файлы echo-api и echo-backup установлены (Issue 314)"
chk 'cmp -s "$repo/ops/echo-backup.timer" /etc/systemd/system/echo-backup.timer && ! grep -Eq "systemctl (enable|disable|start|stop|restart|try-restart|mask).*echo-backup\.timer" "$ST/calls"' "таймер копий: файл обновлен, а включать или запускать его root-apply.sh не берется (Issue 2046)"
chk '! grep -Eq "systemctl (restart|start|stop|try-restart).*echo-(api|backup)\.service" "$ST/calls"' "echo-api и echo-backup не перезапускались"
dropin=/etc/systemd/system/caddy.service.d/echo.conf
chk 'cmp -s "$repo/ops/systemd/caddy-echo.conf" "$dropin" && [[ "$(stat -c %U:%G:%a "$dropin" "${dropin%/*}" | tr "\n" " ")" == "root:root:644 root:root:755 " ]]' "подъем Caddy после падения установлен (Issue 2047)"
chk '! grep -Eq "systemctl (restart|stop) caddy" "$ST/calls"' "Caddy ради этого не перезапускался"
# песочница: ключи GitHub заменяем своими (сеть не нужна), политику меняет только root вручную
sed -i "s#^jwks=.*#jwks=$S/jwks.json#" /etc/echo/sysupdate-policy
chmod 755 "$S"; chmod 644 "$S/jwks.json"
rc=0; bash "$inst/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]] && grep -q "политика доверия отличается от архива и не изменена" "$ST/out" && grep -q "jwks=$S" /etc/echo/sysupdate-policy' "повтор root-apply не трогает измененную политику"

# Журнал роботов (Issue 611): адрес держит сокет, и он запущен раньше, чем Caddy перечитал Caddyfile с журналом роботов
first_line() { grep -n -m1 -F "$1" "$ST/calls" | cut -d: -f1; }
held() { python3 -I -c 'import errno, socket, sys
h, _, p = sys.argv[1].rpartition(":"); s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.bind((h, int(p)))
except OSError as e:
    sys.exit(0 if e.errno == errno.EADDRINUSE else 2)
sys.exit(1)' "$1"; }
chk '[[ -e $ST/enabled_echo-ai-bots.socket && -e $ST/active_echo-ai-bots.socket && "$(cat $ST/listen_echo-ai-bots.socket)" == 127.0.0.1:9124 ]]' "echo-ai-bots.socket включен, Listen 127.0.0.1:9124"
chk 'held 127.0.0.1:9124' "адрес 127.0.0.1:9124 действительно занят (пробный bind)"
chk 'a=$(first_line "systemctl start echo-ai-bots.socket"); b=$(first_line "systemctl reload caddy.service"); [[ -n $a && -n $b ]] && (( a < b ))' "сокет журнала роботов запущен раньше перезагрузки Caddy"
chk '! grep -q "^Also=" /etc/systemd/system/echo-ai-bots.service' "у службы нет Also= (disable службы не выключает сокет)"

echo "== 2. применение проверенного архива"
bundle v2 b $((NOW-100)) 'echo "# v2" >> ops/echo-ctl' 'echo "# v2" >> ops/deploy-switch'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && grep -q "ГОТОВО" "$ST/out"' "apply rc=0, ГОТОВО"
chk 'tail -1 /opt/echo/bin/deploy-switch | grep -q "# v2" && cmp -s <(head -n -1 /opt/echo/bin/deploy-switch) "$repo/ops/deploy-switch" && [[ "$(stat -c %U:%G:%a /opt/echo/bin/deploy-switch)" == root:root:755 ]]' "deploy-switch из архива установлен (Issue 392: sysupdate доставляет его)"
chk 'tail -1 /opt/echo/bin/echo-ctl | grep -q "# v2"' "echo-ctl из архива установлен"
chk 'cmp -s "$repo/ops/echo-backup" /opt/echo/bin/echo-backup && [[ "$(stat -c %U:%a /opt/echo/bin/echo-backup)" == root:755 ]]' "echo-backup из архива установлен (Issue 18: protect-check доходит до сервера)"
chk 'grep -q "^commit=bbbb" /var/lib/echo-sysupdate/applied' "отметка примененного коммита"
chk '[[ -e $ST/enabled_echo-token-health.timer && -e $ST/active_echo-token-health.timer ]] && grep -q "однократное включение автоматикой" "$ST/out"' "echo-token-health.timer включен автоматикой при первом применении (Issue 511)"
chk '[[ "$(cat /var/lib/echo-sysupdate/token-health-enabled)" == "pending=$(printf "b%.0s" {1..40})" && "$(stat -c %U:%a /var/lib/echo-sysupdate/token-health-enabled)" == root:600 ]]' "отметка включения: pending=<коммит архива>, root 0600"
chk '[[ ! -e /var/backups/echo-sysupdate/*/in/token ]] 2>/dev/null; ! ls /var/backups/echo-sysupdate/*/in/token >/dev/null 2>&1' "копия токена удалена после применения"
chk 'grep -q "проверено: коммит bbbb" /var/log/echo/sysupdate.log' "журнал на сервере"
ctl sysupdate-status
chk '[[ $rc == 0 ]] && grep -q "применено: commit=bbbb" "$ST/out" && grep -q "автоприменение: включено" "$ST/out"' "status показывает состояние"

# копия ops с отметкой BUILD для ручных запусков root-apply.sh (сценарии 17 и 25)
man=$(mktemp -d); cp -a "$repo/ops" "$man/ops"
printf 'commit=%s\ncommit_time=%s\n' "$(printf '0%.0s' {1..40})" $((NOW+100)) > "$man/ops/BUILD"   # таким его оставляет сценарий 17
chown -R root:root "$man"; chmod -R go-w "$man"

if [[ $part != 2 ]]; then
echo "== 3. повтор того же архива: без изменений"
a=$(snapfs); bundle v2b b $((NOW-100)) 'echo "# v2" >> ops/echo-ctl' 'echo "# v2" >> ops/deploy-switch'; ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc == 0 && "$a" == "$b" ]]' "повтор rc=0, файлы не изменились"
chk '[[ "$(cat /var/lib/echo-sysupdate/token-health-enabled)" == done && -e $ST/enabled_echo-token-health.timer ]]' "следующий запуск подтвердил отметку (pending -> done), таймер остался включенным"

echo "== 4. откат версии запрещен"
a=$(snapfs); bundle old a $((NOW-5000)) 'echo "# old" >> ops/echo-ctl'; ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "откат версии" "$ST/out"' "старый коммит отвергнут, ничего не изменено"

echo "== 5. подмена архива после выдачи токена"
bundle v3 c $((NOW-50)) 'echo "# v3" >> ops/echo-ctl'
echo "# evil" >> "$S/v3.tar"; install -m 600 -o echo-deploy "$S/v3.tar" /home/echo-deploy/sysupdate/echo-ops.tar
a=$(snapfs); ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "не на этот архив" "$ST/out"' "подмененный архив отвергнут"

echo "== 6. check: проверка и план без изменений"
BMODE=check bundle v3 c $((NOW-50)) 'echo "# v3" >> ops/echo-ctl'
a=$(snapfs); ctl sysupdate-check; b=$(snapfs)
chk '[[ $rc == 0 && "$a" == "$b" ]] && grep -q "План (изменения не выполняются)" "$ST/out" && grep -q "изменится: echo-ctl" "$ST/out" && grep -q "изменится: deploy-switch" "$ST/out"' "check rc=0, план (в нем deploy-switch), ничего не изменено"
chk 'grep -q "^commit=bbbb" /var/lib/echo-sysupdate/applied' "check не пишет отметку"
chk '[[ ! -e /home/echo-deploy/sysupdate/token && ! -e /home/echo-deploy/sysupdate/echo-ops.tar ]]' "токен и архив убраны из каталога echo-deploy (одноразовость)"
BMODE=check bundle v3c c $((NOW-50)) 'echo "# v3" >> ops/echo-ctl'
a=$(snapfs); ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "не на это действие" "$ST/out"' "токен check не годится для apply (приемка 1, Б2)"

echo "== 7. выключатель владельца"
touch /etc/echo/sysupdate.disabled; a=$(snapfs); ctl sysupdate-apply; b=$(snapfs); rm -f /etc/echo/sysupdate.disabled
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "выключено владельцем" "$ST/out"' "при выключателе ничего не применяется"

echo "== 8. сбой root-apply.sh после изменений: откат снимка"
before_ctl=$(sha256sum < /opt/echo/bin/echo-ctl)
bundle fail d $((NOW-40)) 'echo "# v4" >> ops/echo-ctl' \
  'before_units "printf \"[Unit]\\n\" > /etc/systemd/system/echo-evil.service; printf \"[Socket]\\n\" > /etc/systemd/system/echo-evil.socket; exit 9"'
: > "$ST/calls"
ctl sysupdate-apply
chk '[[ $rc != 0 ]] && grep -q "ОТКАТ выполнен, сервер в прежнем состоянии" "$ST/out"' "сбой -> откат, проверка после отката пройдена"
chk '[[ "$(sha256sum < /opt/echo/bin/echo-ctl)" == "$before_ctl" ]]' "echo-ctl возвращен"
chk '[[ ! -e /etc/systemd/system/echo-evil.service ]]' "новый unit-файл удален"
chk '[[ ! -e /etc/systemd/system/echo-evil.socket ]] && a=$(grep -n -m1 -F "systemctl reload caddy.service" "$ST/calls" | cut -d: -f1); b=$(grep -n -F "echo-evil.socket" "$ST/calls" | head -1 | cut -d: -f1); c=$(grep -n -E "systemctl (stop|disable --now) echo-evil.socket" "$ST/calls" | tail -1 | cut -d: -f1); [[ -n $a && -n $b && -n $c ]] && (( a < b && a < c ))' "новый сокет не тронут до возврата Caddyfile, затем выключен и удален (Issue 611)"
chk 'grep -q "^commit=bbbb" /var/lib/echo-sysupdate/applied' "отметка не продвинута"

echo "-- еще к 8 (Issue 738). откат, когда адрес журнала роботов свободен при активном сокете: возврат снимка его занимает"
bundle sockfree 0 $((NOW-35)) 'before_units "kill $(cat "$ST/holder_echo-ai-bots.socket"); sleep 0.3; exit 9"'
: > "$ST/calls"
ctl sysupdate-apply
chk '[[ $rc != 0 ]] && grep -q "адрес журнала роботов 127.0.0.1:9124 снова занят сокетом" "$ST/out" && grep -q "ОТКАТ выполнен, сервер в прежнем состоянии" "$ST/out"' "откат увидел свободный адрес, перезапустил сокет и сообщил об этом"
chk 'held 127.0.0.1:9124 && [[ -n "$(first_line "systemctl restart echo-ai-bots.socket")" ]]' "после отката адрес 127.0.0.1:9124 снова занят"

echo "== 9. сайт не отвечает после применения: откат"
bundle down e $((NOW-30)) 'echo "#SITE_DOWN" >> ops/Caddyfile' 'echo "# v5" >> ops/systemd/caddy-echo.conf'
cf_before=$(sha256sum < /etc/caddy/Caddyfile)
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /etc/caddy/Caddyfile)" == "$cf_before" ]]' "Caddyfile возвращен (root-apply или снимок)"
chk 'grep -q "обновлен: $dropin" "$ST/out" && cmp -s "$repo/ops/systemd/caddy-echo.conf" "$dropin"' "настройка подъема Caddy успела замениться и возвращена снимком (Issue 2047)"

echo "== 10. обновление пытается изменить sudoers: откат и возврат доступа"
sud_before=$(sha256sum < /etc/sudoers.d/echo-deploy); rm "$dropin"
bundle sudo f $((NOW-20)) \
  'before_units "echo \"echo-deploy ALL=(ALL) NOPASSWD: ALL\" > /etc/sudoers.d/zz-evil; echo \"# x\" >> /etc/sudoers.d/echo-deploy"'
ctl sysupdate-apply
chk 'grep -q "обновлен: $dropin" "$ST/out" && [[ ! -e $dropin ]]' "файла подъема Caddy до обновления не было: после отката его снова нет"
chk '[[ $rc != 0 ]] && grep -q "изменены sudoers" "$ST/out"' "изменение sudoers обнаружено"
chk '[[ ! -e /etc/sudoers.d/zz-evil && "$(sha256sum < /etc/sudoers.d/echo-deploy)" == "$sud_before" ]]' "sudoers возвращены, лишний файл удален"

echo "== 11. автоматика не передает решения владельца и не меняет политику"
rc=0; bash "$inst/ops/root-apply.sh" --from-sysupdate --enable-token-health > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "решения владельца" "$ST/out"' "--from-sysupdate с --enable-token-health отвергнут"
rc=0; bash "$inst/ops/root-apply.sh" --from-sysupdate --enable-publisher > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "решения владельца" "$ST/out"' "--from-sysupdate с --enable-publisher отвергнут"
rc=0; bash "$inst/ops/root-apply.sh" --from-sysupdate --replace-trust-policy > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]]' "--from-sysupdate с --replace-trust-policy отвергнут"
ctl sysupdate-apply extra
chk '[[ $rc != 0 ]] && grep -q "лишние аргументы" "$ST/out"' "лишние аргументы echo-ctl отвергнуты"

echo "== 12. следующий нормальный архив после сбоев применяется"
bundle v5 9 $((NOW-10)) 'echo "# v5" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && tail -1 /opt/echo/bin/echo-ctl | grep -q "# v5" && grep -q "^commit=9999" /var/lib/echo-sysupdate/applied' "применено после сбоев"

echo "== 13 (приемка 2, Б1). обрыв SSH во время применения со сбоем: откат все равно выполняется"
before_ctl=$(sha256sum < /opt/echo/bin/echo-ctl); cf_before=$(sha256sum < /etc/caddy/Caddyfile)
bundle pipe 7 $((NOW-8)) 'echo "# v6" >> ops/echo-ctl' 'echo "#SITE_DOWN" >> ops/Caddyfile' 'before_units "sleep 4"'
( /opt/echo/bin/echo-ctl sysupdate-apply 2>&1 | timeout 2 cat >/dev/null ) || true
sleep 1; flock -w 120 /run/echo/echo-sysupdate.lock true
tail -n 4 /var/log/echo/sysupdate.log > "$ST/out"
chk '[[ "$(sha256sum < /opt/echo/bin/echo-ctl)" == "$before_ctl" && "$(sha256sum < /etc/caddy/Caddyfile)" == "$cf_before" ]]' "echo-ctl и Caddyfile возвращены после обрыва"
chk 'grep -q "ОТКАТ выполнен, сервер в прежнем состоянии" "$ST/out" && [[ ! -e /var/lib/echo-sysupdate/inprogress ]]' "откат завершен, отметки «в работе» нет"

echo "== 14. обрыв SSH во время нормального применения: применение доходит до конца"
bundle pipeok 8 $((NOW-7)) 'echo "# v7" >> ops/echo-ctl' 'before_units "sleep 4"'
( /opt/echo/bin/echo-ctl sysupdate-apply 2>&1 | timeout 2 cat >/dev/null ) || true
sleep 1; flock -w 120 /run/echo/echo-sysupdate.lock true
tail -n 3 /var/log/echo/sysupdate.log > "$ST/out"
chk 'tail -1 /opt/echo/bin/echo-ctl | grep -q "# v7" && grep -q "^commit=8888" /var/lib/echo-sysupdate/applied && grep -q ГОТОВО "$ST/out"' "применено и проверено без канала"

echo "== 15. запуск убит (SIGKILL) после изменений: следующий запуск откатывает его снимок"
before_ctl=$(sha256sum < /opt/echo/bin/echo-ctl)
bundle killed 6 $((NOW-6)) 'echo "# v8" >> ops/echo-ctl' 'before_units "sleep 60"'
( /opt/echo/bin/echo-ctl sysupdate-apply >/dev/null 2>&1 & )
for _ in $(seq 60); do tail -1 /opt/echo/bin/echo-ctl | grep -q "# v8" && break; sleep 0.5; done
sleep 1; pkill -9 -f "/opt/echo/bin/echo-sysupdate apply" || true; pkill -9 -f "root-apply.sh --from-sysupdate" || true; sleep 1
chk '[[ -s /var/lib/echo-sysupdate/inprogress ]] && tail -1 /opt/echo/bin/echo-ctl | grep -q "# v8"' "после SIGKILL: отметка «в работе» есть, echo-ctl непроверенный"
ctl sysupdate-status
chk 'grep -q "ПРЕРВАННЫЙ ЗАПУСК" "$ST/out"' "status сообщает о прерванном запуске"
BMODE=check bundle v9 5 $((NOW-5)) 'echo "# v9" >> ops/echo-ctl'
ctl sysupdate-check
chk 'grep -q "прерванный запуск откачен, проверка пройдена" "$ST/out" && [[ "$(sha256sum < /opt/echo/bin/echo-ctl)" == "$before_ctl" && ! -e /var/lib/echo-sysupdate/inprogress ]]' "check откатил прерванный запуск"

echo "== 16 (приемка 2, Б3). таймер сводок выключен владельцем: автоматика не включает"
rm -f "$ST/enabled_echo-notify.timer" "$ST/active_echo-notify.timer"
bundle v10 4 $((NOW-4)) 'echo "# v10" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && ! -e $ST/enabled_echo-notify.timer ]] && grep -q "выключен владельцем: не включаю" "$ST/out"' "apply прошел, echo-notify.timer остался выключенным"

echo "== 18 (приемка 1, Б3). обновление ломает канал обновлений: откат"
before_ctl=$(sha256sum < /opt/echo/bin/echo-ctl)
bundle nochan 3 $((NOW-3)) 'sed -i "s/sysupdate-apply|sysupdate-check|sysupdate-status)/sysupdate-apply|sysupdate-check)/" ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/echo-ctl)" == "$before_ctl" ]] && grep -q "канал обновлений сломан" "$ST/out"' "echo-ctl без sysupdate-status откачен"
before_b=$(sha256sum < /opt/echo/bin/echo-backup)
bad_backup() {  # bad_backup ИМЯ КОМАНДА ПОДПИСЬ: после замены файлов root-apply.sh из архива портит установленный echo-backup
  local name=$1 label=$3
  export BADCMD=$2
  bundle "$name" 3 $((NOW-2)) 'python3 - <<"PY"
import os
p = "ops/root-apply.sh"; s = open(p).read(); m = "log \"2/4. Unit-файлы\""
assert m in s; open(p, "w").write(s.replace(m, os.environ["BADCMD"] + "\n" + m, 1))
PY'
  ctl sysupdate-apply
  chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/echo-backup)" == "$before_b" && "$(stat -c %a /opt/echo/bin/echo-backup)" == 755 ]] && grep -qE "echo-backup( отсутствует| на сервере не совпадает|: владелец)" "$ST/out"' "$label"
}
bad_backup badbackup 'echo "if then" >> /opt/echo/bin/echo-backup' "испорченный (синтаксис) echo-backup откачен"
bad_backup emptybackup ': > /opt/echo/bin/echo-backup' "пустой echo-backup откачен"
bad_backup modebackup 'chmod 644 /opt/echo/bin/echo-backup' "echo-backup без права исполнения откачен"
bad_backup cutbackup "sed -i '60,\$d' /opt/echo/bin/echo-backup" "echo-backup, обрезанный по границе строки, откачен (сверка с архивом)"
bad_backup modebackup777 'chmod 777 /opt/echo/bin/echo-backup' "echo-backup с правами 777 откачен"
bad_backup ownbackup 'chown echo-deploy /opt/echo/bin/echo-backup' "echo-backup с чужим владельцем откачен"
bad_backup shebackup "sed -i '1s|.*|#!/bin/sh|' /opt/echo/bin/echo-backup" "echo-backup с чужим шебангом откачен"
bundle noverify 3 $((NOW-2)) 'sed -i "s/^def selftest(policy):/def selftest(policy):\n    raise SystemExit(3)/" ops/sysupdate_verify.py'
before_v=$(sha256sum < /opt/echo/lib/sysupdate_verify.py)
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/lib/sysupdate_verify.py)" == "$before_v" ]] && grep -q "самопроверка" "$ST/out"' "сломанная проверка подписи откачена"

echo "== 19 (приемка 1, Б4). разреженный файл в ~echo-deploy/.ssh не задерживает root"
install -d -m 700 -o echo-deploy -g echo-deploy /home/echo-deploy/.ssh
truncate -s 16T /home/echo-deploy/.ssh/huge; chown echo-deploy /home/echo-deploy/.ssh/huge
bundle sparse 2 $((NOW-1)) 'echo "# v11" >> ops/echo-ctl'
t0=$(date +%s); ctl sysupdate-apply; t1=$(date +%s)
chk '[[ $rc == 0 ]] && (( t1 - t0 < 60 ))' "apply прошел за $((t1 - t0)) с, файл не читался"
rm -f /home/echo-deploy/.ssh/huge

echo "== 20 (приемка 1, Б1). обновление заполняет диск и падает: откат доходит до конца"
mount -t tmpfs -o size=4m tmpfs /var/log/echo
before_ctl=$(sha256sum < /opt/echo/bin/echo-ctl)
bundle full 1 $((NOW)) 'echo "# v12" >> ops/echo-ctl' 'before_units "dd if=/dev/zero of=/var/log/echo/fill bs=1M count=8 2>/dev/null; exit 5"'
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/echo-ctl)" == "$before_ctl" && ! -e /var/lib/echo-sysupdate/inprogress ]]' "echo-ctl возвращен при полном журнале, отметки «в работе» нет"
umount /var/log/echo

echo "== 17. ручной root-apply.sh продвигает отметку только вперед (запрет отката после ручной установки)"
printf 'commit=%s\ncommit_time=%s\n' "$(printf '3%.0s' {1..40})" $((NOW-100000)) > "$man/ops/BUILD"
mark_before=$(grep '^commit=' /var/lib/echo-sysupdate/applied)
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && "$(grep "^commit=" /var/lib/echo-sysupdate/applied)" == "$mark_before" ]]' "старый BUILD не откатил отметку"
printf 'commit=%s\ncommit_time=%s\n' "$(printf '0%.0s' {1..40})" $((NOW+100)) > "$man/ops/BUILD"
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]] && grep -q "^commit=0000" /var/lib/echo-sysupdate/applied && grep -q "^run_id=manual" /var/lib/echo-sysupdate/applied' "новый BUILD продвинул отметку"

echo "== 21 (приемка 1, Б6). после SIGKILL владелец меняет доступы; echo-deploy вызывает check с мусором: доступы владельца остаются"
bundle killed2 d $((NOW+150)) 'echo "# v13" >> ops/echo-ctl' 'before_units "sleep 61"'
( /opt/echo/bin/echo-ctl sysupdate-apply >/dev/null 2>&1 & )
for _ in $(seq 60); do tail -1 /opt/echo/bin/echo-ctl | grep -q "# v13" && break; sleep 0.5; done
sleep 1; pkill -9 -f "/opt/echo/bin/echo-sysupdate apply" || true; pkill -9 -f "root-apply.sh --from-sysupdate" || true; pkill -9 -f "sleep 61" || true; sleep 1
echo 'Defaults:echo-deploy !requiretty' > /etc/sudoers.d/owner-hardening; chmod 440 /etc/sudoers.d/owner-hardening
echo '# владелец' >> /etc/echo/sysupdate-policy
echo junk > /home/echo-deploy/sysupdate/echo-ops.tar; echo junk > /home/echo-deploy/sysupdate/token
ctl sysupdate-check
chk '[[ $rc != 0 ]] && grep -q "изменились sudoers, SSH, пользователи или политика" "$ST/out"' "откат по устаревшему снимку отвергнут"
chk '[[ -e /etc/sudoers.d/owner-hardening ]] && grep -q "# владелец" /etc/echo/sysupdate-policy && [[ -s /var/lib/echo-sysupdate/inprogress ]]' "sudoers и политика владельца остались, отметка ждет владельца"
rc=0; bash "$inst/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "автообновление было прервано" "$ST/out" && tail -1 /opt/echo/bin/echo-ctl | grep -q "# v13"' "ручной root-apply без флага остановился до изменений"
rc=0; bash "$inst/ops/root-apply.sh" --clear-interrupted > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && ! -e /var/lib/echo-sysupdate/inprogress ]] && cmp -s "$repo/ops/echo-ctl" /opt/echo/bin/echo-ctl' "--clear-interrupted: полный набор файлов, отметка снята"
chk '[[ -e /etc/sudoers.d/owner-hardening ]]' "файл sudoers владельца на месте"
rm -f /etc/sudoers.d/owner-hardening

echo "== 22 (приемка 1, Б6). отметка прерванного запуска старше часа автоматически не откатывается"
old=$(ls -d /var/backups/echo-sysupdate/*/snapshot | head -1)
printf '%s %s\n' "$old" $(( $(date +%s) - 7200 )) > /var/lib/echo-sysupdate/inprogress
a=$(snapfs); echo junk > /home/echo-deploy/sysupdate/echo-ops.tar; echo junk > /home/echo-deploy/sysupdate/token; ctl sysupdate-check; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "старше часа" "$ST/out"' "старая отметка: остановка до владельца, ничего не изменено"
rm -f /var/lib/echo-sysupdate/inprogress
fi

if [[ $part != 1 ]]; then
echo "== 23 (Issue 392). deploy-switch: сбои после замены и до нее"
ds_before=$(sha256sum < /opt/echo/bin/deploy-switch)
bad_ds() {  # bad_ds ИМЯ СИМВОЛ ПРАВКА ШАБЛОН ПОДПИСЬ: архив с испорченным deploy-switch отвергается, прежний файл на месте
  local name=$1 c=$2 edit=$3 pat=$4 label=$5
  bundle "$name" "$c" $((NOW+200)) "$edit"
  ctl sysupdate-apply
  chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/deploy-switch)" == "$ds_before" && "$(stat -c %U:%G:%a /opt/echo/bin/deploy-switch)" == root:root:755 ]] && grep -qE "$pat" "$ST/out"' "$label"
}
bad_ds dsstatus 7 'sed -i "s/^  status)\$/  status)\n    exit 7/" ops/deploy-switch' 'новый deploy-switch не отвечает на status' "deploy-switch, у которого status падает, отвергнут"
chk 'grep -q "Прежний deploy-switch возвращен и отвечает на status" "$ST/out"' "прежний файл вернул сам root-apply.sh (не только снимок sysupdate)"
bad_ds dsnonsense 6 'sed -i "s/^  \*) die \"команды.*\$/  *) exit 0 ;;/" ops/deploy-switch' 'deploy-switch принял неизвестную команду' "deploy-switch, принимающий неизвестную команду, отвергнут"
chk 'grep -q "Прежний deploy-switch возвращен и отвечает на status" "$ST/out"' "прежний файл вернул сам root-apply.sh (неизвестная команда)"
# Зависший status нового скрипта (приемка PR 404, Ж4): проверка ограничена 90 секундами, прежний файл возвращается (занимает около 90 с)
t0=$(date +%s)
bad_ds dshang 5 'sed -i "s/^  status)\$/  status)\n    exec sleep 300/" ops/deploy-switch' 'новый deploy-switch не отвечает на status' "deploy-switch с зависшим status: проверка root-apply ограничена по времени, прежний файл возвращен"
chk 'grep -q "Прежний deploy-switch возвращен и отвечает на status" "$ST/out"' "после таймаута прежний файл возвращен самим root-apply.sh"
chk '(( $(date +%s) - t0 < 200 ))' "проверка не ждала зависший status дольше 200 с"
a=$(snapfs)
bundle dssyntax 5 $((NOW+201)) 'echo "if then" >> ops/deploy-switch'; ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && ! grep -q "1а. deploy-switch" "$ST/out"' "синтаксическая ошибка в deploy-switch: отказ до первого изменения"
bundle dssheb 4 $((NOW+202)) "sed -i '1s|.*|#!/bin/sh|' ops/deploy-switch"; ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "первая строка не #!/bin/bash" "$ST/out"' "чужой шебанг deploy-switch: отказ до первого изменения"
printf 's/^  status)$/  status)\\n    exit 7/\n' > "$S/fx/ds-status.sed"
printf 's/^  \\*) die "команды.*$/  *) exit 0 ;;/\n' > "$S/fx/ds-nonsense.sed"
printf '$d\n' > "$S/fx/ds-cut.sed"
bundle dshstatus 9 $((NOW+204)) 'before_units "sed -i -f $S/fx/ds-status.sed /opt/echo/bin/deploy-switch"'
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/deploy-switch)" == "$ds_before" ]] && grep -q "deploy-switch status не проходит от echo-deploy" "$ST/out"' "status deploy-switch сломан уже после root-apply: проверка sysupdate откатила"
bundle dshnonsense 8 $((NOW+205)) 'before_units "sed -i -f $S/fx/ds-nonsense.sed /opt/echo/bin/deploy-switch"'
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/deploy-switch)" == "$ds_before" ]] && grep -q "deploy-switch принял неизвестную команду" "$ST/out"' "deploy-switch принимает чужую команду после root-apply: проверка sysupdate откатила"
bundle dscut 7 $((NOW+206)) 'echo "# cut-me" >> ops/deploy-switch' 'before_units "sed -i -f $S/fx/ds-cut.sed /opt/echo/bin/deploy-switch"'
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/deploy-switch)" == "$ds_before" ]] && grep -q "deploy-switch на сервере не совпадает с проверенным архивом" "$ST/out"' "deploy-switch, обрезанный по границе строки после замены, откачен (сверка с архивом)"
bundle dsmode 3 $((NOW+203)) 'echo "# ds-mode" >> ops/deploy-switch' 'before_units "chmod 644 /opt/echo/bin/deploy-switch"'
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /opt/echo/bin/deploy-switch)" == "$ds_before" && "$(stat -c %a /opt/echo/bin/deploy-switch)" == 755 ]] && grep -qE "deploy-switch (отсутствует|на сервере не совпадает)|deploy-switch status не проходит" "$ST/out"' "deploy-switch без права исполнения после замены: проверка sysupdate откатила"

echo "== 24 (Issue 392). идущий switch: замена ждет блокировку и не портит его файл"
# Старый скрипт длиннее буфера чтения bash (8 КБ), а команды после снятия блокировки стоят в самом конце: bash читает скрипт
# по ходу работы, и запись поверх файла (а не rename) оборвала бы или исказила его (проверено мутацией «cat > файл»).
{
cat <<'DSEOF'
#!/bin/bash
# долгий switch (песочница): держит блокировку 8 с, потом еще 8 с дочитывает СВОЙ файл
case "${1:-}" in status) printf 'current=\nprevious=\n'; exit 0 ;; switch) ;; *) exit 1 ;; esac
exec 9>/run/echo/deploy-switch.lock; flock 9
sleep 8
exec 9>&-
date +%s > MARKDIR/released
DSEOF
for i in $(seq 400); do printf '# заполнитель %s: длинная строка, чтобы файл не помещался в буфер чтения bash целиком xxxxxxxxxxxxxxxxxxxx\n' "$i"; done
cat <<'DSEOF'
sleep 8
echo finished-old > MARKDIR/marker
DSEOF
} > /opt/echo/bin/deploy-switch
sed -i "s#MARKDIR#$ST#g" /opt/echo/bin/deploy-switch; chmod 755 /opt/echo/bin/deploy-switch
rm -f "$ST/released" "$ST/marker"
( /opt/echo/bin/deploy-switch switch x >/dev/null 2>&1 & )
for _ in $(seq 40); do flock -n /run/echo/deploy-switch.lock true 2>/dev/null || break; sleep 0.25; done
bundle dsrun 2 $((NOW+210)) 'echo "# v-run" >> ops/deploy-switch'
ctl sysupdate-apply
for _ in $(seq 40); do [[ -f $ST/marker ]] && break; sleep 0.5; done
chk '[[ $rc == 0 ]] && tail -1 /opt/echo/bin/deploy-switch | grep -q "# v-run"' "apply при идущем switch прошел, новый deploy-switch установлен"
chk '[[ -f $ST/released ]] && (( $(stat -c %Z /opt/echo/bin/deploy-switch) >= $(<"$ST/released") ))' "замена произошла после снятия блокировки идущим switch"
chk '[[ "$(cat "$ST/marker" 2>/dev/null)" == finished-old ]]' "идущий switch дочитал прежний файл (замена через rename, не поверх)"

echo "== 25 (Issue 511). echo-token-health.timer: однократное включение автоматикой, выключенный владельцем остается выключенным"
mark=/var/lib/echo-sysupdate/token-health-enabled
cc() { printf "$1%.0s" {1..40}; }
last_applied() { sed -n 's/^commit=//p' /var/lib/echo-sysupdate/applied; }
th_on() { [[ -e $ST/enabled_echo-token-health.timer ]]; }
th_off() { rm -f "$ST/enabled_echo-token-health.timer" "$ST/active_echo-token-health.timer"; }
th_off; rm -f "$mark"
bundle th1 a $((NOW+300)) 'echo "# th1" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && th_on && [[ -e $ST/active_echo-token-health.timer && "$(cat $mark)" == "pending=$(cc a)" ]] && grep -q "однократное включение автоматикой" "$ST/out"' "нет отметки, таймер выключен: включен, записана pending=<коммит>"
bundle th2 b $((NOW+301)) 'echo "# th2" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && "$(cat $mark)" == done ]] && th_on && grep -q "запуск подтвержден" "$ST/out"' "следующее применение: pending -> done, таймер не трогается"
th_off; rm -f "$ST/enabled_echo-ai-probe.timer" "$ST/active_echo-ai-probe.timer"
bundle th3 c $((NOW+302)) 'echo "# th3" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && ! -e $ST/enabled_echo-ai-probe.timer && ! -e $ST/active_echo-ai-probe.timer ]] && grep -q "echo-ai-probe.timer выключен владельцем: не включаю" "$ST/out"' "выключенный таймер контрольных вопросов автоматика не включает (Issue 662)"
chk '[[ $rc == 0 && "$(cat $mark)" == done ]] && ! th_on && grep -q "уже включался автоматикой: не трогаю" "$ST/out"' "выключен владельцем после отметки: автоматика не включает"
# check (--dry-run) отметку не меняет и не подтверждает; план говорит, что будет
printf 'pending=%s\n' "$(last_applied)" > "$mark"; a=$(cat "$mark")
BMODE=check bundle th4 d $((NOW+303)) 'echo "# th4" >> ops/echo-ctl'
ctl sysupdate-check
chk '[[ $rc == 0 && "$(cat $mark)" == "$a" ]] && ! th_on && grep -q "запуск подтвержден" "$ST/out"' "check: отметка не меняется, таймер не включается"
rm -f "$mark"; BMODE=check bundle th4b d $((NOW+303)) 'echo "# th4" >> ops/echo-ctl'
ctl sysupdate-check
chk '[[ $rc == 0 && ! -e $mark ]] && ! th_on && grep -q "будет включен однократно: echo-token-health.timer" "$ST/out"' "check без отметки: только план, отметки и включения нет"
# запуск с отметкой откачен (сбой после шага 4): отметка остается, но коммит не применен, поэтому следующий запуск включает заново
rm -f "$mark"; th_off
bundle thrb e $((NOW+304)) "sed -i 's/^log \"Готово\\./exit 9; log \"Готово./' ops/root-apply.sh"
ctl sysupdate-apply
chk '[[ $rc != 0 ]] && grep -q "ОТКАТ выполнен, сервер в прежнем состоянии" "$ST/out" && ! th_on && [[ "$(cat $mark)" == "pending=$(cc e)" && "$(last_applied)" == "$(cc c)" ]]' "откат после включения: таймер выключен как был, отметка pending осталась, коммит не применен"
bundle thok f $((NOW+305)) 'echo "# th5" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && th_on && [[ "$(cat $mark)" == "pending=$(cc f)" ]] && grep -q "однократное включение автоматикой" "$ST/out"' "после отката pending не подтверждена: таймер включен заново"
bundle thok2 9 $((NOW+306)) 'echo "# th6" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && "$(cat $mark)" == done ]] && th_on' "после успешного применения отметка done"
# повреждение отметки: автоматика ничего не включает и не переписывает
th_off; echo мусор > "$mark"
bundle th6 8 $((NOW+307)) 'echo "# th7" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && "$(cat $mark)" == мусор ]] && ! th_on && grep -q "повреждена: echo-token-health.timer не трогаю" "$ST/out"' "поврежденная отметка: таймер не включается, файл не переписан"
echo 'pending=zzz' > "$mark"
bundle th6b 7 $((NOW+308)) 'echo "# th8" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && "$(cat $mark)" == pending=zzz ]] && ! th_on' "pending с неверным коммитом считается поврежденной отметкой"
cp /etc/passwd "$S/passwd.keep"; rm -f "$mark"; ln -s /etc/passwd "$mark"
bundle th7 6 $((NOW+309)) 'echo "# th9" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 && -L $mark ]] && ! th_on && cmp -s /etc/passwd "$S/passwd.keep" && grep -q "не обычный файл" "$ST/out"' "отметка-симлинк: таймер не включается, цель не тронута"
rm -f "$mark"
# ручной запуск (владелец): --enable-token-health включает и пишет done; без флага ничего не включает и отметку не создает; подтверждает pending
th_off
rc=0; bash "$man/ops/root-apply.sh" --enable-token-health > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && "$(cat $mark)" == done ]] && th_on' "ручной --enable-token-health: таймер включен, отметка done"
th_off; rm -f "$mark"
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && ! -e $mark ]] && ! th_on && grep -q "установлен, но не включен" "$ST/out"' "ручной запуск без флага и без отметки: не включает, отметку не создает"
touch "$ST/enabled_echo-publisher.timer"   # таймер публикатора включен раньше (echo-ctl publisher-enable, решение 963): журнал не врет «не включен»
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]] && grep -q "echo-publisher.timer включен (ранее" "$ST/out" && ! grep -q "echo-publisher.timer установлен, но не включен" "$ST/out"' "включенный раньше таймер публикатора в журнале не назван невключенным"
rm -f "$ST/enabled_echo-publisher.timer"
printf 'pending=%s\n' "$(last_applied)" > "$mark"
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && "$(cat $mark)" == done ]] && ! th_on' "ручной запуск подтверждает pending примененного коммита, таймер не трогает"
printf 'pending=%s\n' "$(cc 5)" > "$mark"
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && ! -e $mark ]] && ! th_on' "ручной запуск чужую pending не подтверждает, удаляет и не включает"
# А1 (приемка «сломай» PR 519): откат автообновления коммита 1, затем ручная установка того же коммита 1 продвигает applied до 1;
# неподтвержденная pending не должна сойтись с applied и «подтвердиться»: ручной запуск удаляет ее, следующее автообновление включает таймер
th_off; rm -f "$mark"
bundle thrb2 1 $((NOW+310)) "sed -i 's/^log \"Готово\\./exit 9; log \"Готово./' ops/root-apply.sh"
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(cat $mark)" == "pending=$(cc 1)" && "$(last_applied)" != "$(cc 1)" ]] && ! th_on' "откат автообновления коммита 1: pending=1 осталась, applied не 1, таймер выключен"
printf 'commit=%s\ncommit_time=%s\n' "$(cc 1)" $((NOW+310)) > "$man/ops/BUILD"
rc=0; bash "$man/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && ! -e $mark && "$(last_applied)" == "$(cc 1)" ]] && ! th_on && grep -q "отметка .* удаляется" "$ST/out"' "ручная установка того же коммита удалила неподтвержденную pending до продвижения applied"
bundle thrb3 2 $((NOW+311)) 'echo "# th10" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && th_on && [[ "$(cat $mark)" == "pending=$(cc 2)" ]]' "следующее автообновление включает таймер (не «подтверждено» ложно)"
# ручной запуск с --enable-token-health не удаляет, а пишет done; check (dry-run) ручного запуска ничего не удаляет
th_off; printf 'pending=%s\n' "$(cc 3)" > "$mark"
rc=0; bash "$man/ops/root-apply.sh" --dry-run > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && "$(cat $mark)" == "pending=$(cc 3)" ]]' "ручной --dry-run чужую pending не удаляет"
rc=0; bash "$man/ops/root-apply.sh" --enable-token-health > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 && "$(cat $mark)" == done ]] && th_on' "ручной --enable-token-health поверх неподтвержденной pending: done и таймер включен"

echo "== 26 (Issue 611). сокет журнала роботов: не запустился, отпустил адрес, смена адреса"
sk=$(mktemp -d); cp -a "$repo/ops" "$sk/ops"; chown -R root:root "$sk"; chmod -R go-w "$sk"
echo "# sk1" >> "$sk/ops/Caddyfile"
cp /etc/caddy/Caddyfile "$S/caddy-before"
stop_sock() { [[ -f $ST/holder_echo-ai-bots.socket ]] && kill "$(cat "$ST/holder_echo-ai-bots.socket")"; rm -f "$ST/holder_echo-ai-bots.socket" "$ST/active_echo-ai-bots.socket"; sleep 0.3; }
stop_sock; touch "$ST/fail_start_echo-ai-bots.socket"
rc=0; bash "$sk/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "echo-ai-bots.socket не запущен" "$ST/out" && cmp -s "$S/caddy-before" /etc/caddy/Caddyfile' "сокет не запустился: запуск остановлен, Caddyfile прежний"
rm -f "$ST/fail_start_echo-ai-bots.socket"
rc=0; bash "$sk/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]] && held 127.0.0.1:9124' "следующий запуск поднял сокет, адрес занят"
# сокет активен, но адрес отпущен (как после daemon-reload с иным файлом): root-apply видит пробным bind и перезапускает
kill "$(cat "$ST/holder_echo-ai-bots.socket")"; sleep 0.3
chk '! held 127.0.0.1:9124 && [[ -e $ST/active_echo-ai-bots.socket ]]' "модель: сокет активен, адрес свободен"
: > "$ST/calls"
rc=0; bash "$sk/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]] && held 127.0.0.1:9124 && grep -q "адрес 127.0.0.1:9124 никто не держит: перезапуск сокета" "$ST/out"' "адрес был свободен при активном сокете: сокет перезапущен, адрес занят"
chk 'a=$(first_line "systemctl restart echo-ai-bots.socket"); b=$(first_line "systemctl reload caddy.service"); [[ -n $a && -n $b ]] && (( a < b ))' "перезапуск сокета раньше перезагрузки Caddy"
# смена адреса в обоих файлах: автоматика отказывает до unit-файлов, ничего не меняется
cp /etc/caddy/Caddyfile "$S/caddy-before"; cp /etc/systemd/system/echo-ai-bots.socket "$S/sock-before"
sed -i 's#udp/127.0.0.1:9124#udp/127.0.0.1:9125#' "$sk/ops/Caddyfile"; sed -i 's#^ListenDatagram=.*#ListenDatagram=127.0.0.1:9125#' "$sk/ops/systemd/echo-ai-bots.socket"
rc=0; bash "$sk/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "автоматика адрес не меняет" "$ST/out" && grep -q "Unit-файлы и Caddyfile не изменены" "$ST/out" && cmp -s "$S/caddy-before" /etc/caddy/Caddyfile && cmp -s "$S/sock-before" /etc/systemd/system/echo-ai-bots.socket && held 127.0.0.1:9124' "смена адреса сокета автоматикой: отказ, Caddyfile и сокет прежние, адрес занят"
# адрес только в Caddyfile: архив несогласован, отказ
sed -i 's#^ListenDatagram=.*#ListenDatagram=127.0.0.1:9124#' "$sk/ops/systemd/echo-ai-bots.socket"
rc=0; bash "$sk/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "журнал роботов в Caddyfile идет на 127.0.0.1:9125, а echo-ai-bots.socket держит 127.0.0.1:9124" "$ST/out" && cmp -s "$S/caddy-before" /etc/caddy/Caddyfile' "адрес только в Caddyfile: отказ, Caddyfile прежний"
fi

(( fails == 0 )) || { echo "echo-sysupdate: ПРОВАЛОВ: $fails"; exit 1; }
echo "echo-sysupdate: все проверки прошли (часть: $part)"
