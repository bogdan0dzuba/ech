#!/usr/bin/env bash
# Песочница для echo-sysupdate + root-apply.sh --from-sysupdate (решение 62): свое пространство монтирования, tmpfs поверх
# shellcheck disable=SC2034,SC2154  # переменные используются в eval проверок chk
# каталогов сервера, заглушки systemctl/curl/runuser/caddy/logger, свой ключ RSA вместо ключей GitHub.
# Проверяет: установку владельцем, применение, повтор, запрет отката версии, подмену архива, выключатель, check без изменений,
# откат при сбое root-apply.sh, при падении сайта и при попытке изменить sudoers. Нужен root: sudo ops/test-echo-sysupdate.sh
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
[[ $(id -u) -eq 0 ]] || { echo "нужен root"; exit 1; }

if [[ "${1:-}" != inner ]]; then
  S=$(mktemp -d /tmp/sysupd-sbx.XXXXXX); export S
  mkdir -p "$S/repo"; cp -a "$repo/ops" "$S/repo/ops"   # /home закрывается tmpfs, рабочая копия может лежать там
  placeholders=()
  for b in /usr/bin/caddy /usr/bin/logger; do [[ -e $b ]] || { : > "$b"; placeholders+=("$b"); }; done
  trap 'rm -rf "$S"; for p in "${placeholders[@]}"; do rm -f "$p"; done' EXIT
  unshare -m "$0" inner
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
case "$verb" in
  daemon-reload) exit 0 ;;
  reload|restart)
    if [[ $unit == caddy.service ]]; then
      grep -q '#INVALID' /etc/caddy/Caddyfile && { echo "stub: caddy invalid" >&2; exit 1; }
      cp /etc/caddy/Caddyfile $ST/loaded_caddyfile
    fi
    [[ $unit == *.timer ]] && touch "$ST/active_$unit"
    exit 0 ;;
  stop) rm -f "$ST/active_$unit"; exit 0 ;;
  enable) touch "$ST/enabled_$unit"; [[ "$*" == *--now* ]] && touch "$ST/active_$unit"; exit 0 ;;
  disable) rm -f "$ST/enabled_$unit"; exit 0 ;;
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
printf '#!/bin/bash\nexit 0\n' > /opt/echo/bin/deploy-switch; chmod 755 /opt/echo/bin/deploy-switch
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
mint() {  # mint TAR COMMIT -> токен в inbox
  python3 - "$1" "$2" "$S/key.pem" > /home/echo-deploy/sysupdate/token <<'EOF'
import base64, hashlib, json, subprocess, sys, time
tar, commit, key = sys.argv[1:]
b = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode()
now = int(time.time()); wf = "bogdan0dzuba/ech/.github/workflows/sysupdate.yml@refs/heads/main"
c = {"iss": "https://token.actions.githubusercontent.com", "aud": "echo-sysupdate:" + hashlib.sha256(open(tar, "rb").read()).hexdigest(),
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
  (cd "$stage" && tar --owner=0 --group=0 --numeric-owner -cf "$S/$name.tar" ops/BUILD ops/root-apply.sh ops/echo-ctl ops/Caddyfile \
    ops/echo-sysupdate ops/sysupdate_verify.py ops/sysupdate-policy ops/systemd/*.service ops/systemd/*.timer)
  install -m 600 -o echo-deploy -g echo-deploy "$S/$name.tar" /home/echo-deploy/sysupdate/echo-ops.tar
  mint "$S/$name.tar" "$(printf "$c%.0s" {1..40})"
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
# песочница: ключи GitHub заменяем своими (сеть не нужна), политику меняет только root вручную
sed -i "s#^jwks=.*#jwks=$S/jwks.json#" /etc/echo/sysupdate-policy
chmod 755 "$S"; chmod 644 "$S/jwks.json"
rc=0; bash "$inst/ops/root-apply.sh" > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc == 0 ]] && grep -q "политика доверия отличается от архива и не изменена" "$ST/out" && grep -q "jwks=$S" /etc/echo/sysupdate-policy' "повтор root-apply не трогает измененную политику"

echo "== 2. применение проверенного архива"
bundle v2 b $((NOW-100)) 'echo "# v2" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && grep -q "ГОТОВО" "$ST/out"' "apply rc=0, ГОТОВО"
chk 'tail -1 /opt/echo/bin/echo-ctl | grep -q "# v2"' "echo-ctl из архива установлен"
chk 'grep -q "^commit=bbbb" /var/lib/echo-sysupdate/applied' "отметка примененного коммита"
chk '[[ ! -e /var/backups/echo-sysupdate/*/in/token ]] 2>/dev/null; ! ls /var/backups/echo-sysupdate/*/in/token >/dev/null 2>&1' "копия токена удалена после применения"
chk 'grep -q "проверено: коммит bbbb" /var/log/echo/sysupdate.log' "журнал на сервере"
ctl sysupdate-status
chk '[[ $rc == 0 ]] && grep -q "применено: commit=bbbb" "$ST/out" && grep -q "автоприменение: включено" "$ST/out"' "status показывает состояние"

echo "== 3. повтор того же архива: без изменений"
a=$(snapfs); bundle v2b b $((NOW-100)) 'echo "# v2" >> ops/echo-ctl'; ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc == 0 && "$a" == "$b" ]]' "повтор rc=0, файлы не изменились"

echo "== 4. откат версии запрещен"
a=$(snapfs); bundle old a $((NOW-5000)) 'echo "# old" >> ops/echo-ctl'; ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "откат версии" "$ST/out"' "старый коммит отвергнут, ничего не изменено"

echo "== 5. подмена архива после выдачи токена"
bundle v3 c $((NOW-50)) 'echo "# v3" >> ops/echo-ctl'
echo "# evil" >> "$S/v3.tar"; install -m 600 -o echo-deploy "$S/v3.tar" /home/echo-deploy/sysupdate/echo-ops.tar
a=$(snapfs); ctl sysupdate-apply; b=$(snapfs)
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "не на этот архив" "$ST/out"' "подмененный архив отвергнут"

echo "== 6. check: проверка и план без изменений"
bundle v3 c $((NOW-50)) 'echo "# v3" >> ops/echo-ctl'
a=$(snapfs); ctl sysupdate-check; b=$(snapfs)
chk '[[ $rc == 0 && "$a" == "$b" ]] && grep -q "План (изменения не выполняются)" "$ST/out" && grep -q "изменится: echo-ctl" "$ST/out"' "check rc=0, план, ничего не изменено"
chk 'grep -q "^commit=bbbb" /var/lib/echo-sysupdate/applied' "check не пишет отметку"

echo "== 7. выключатель владельца"
touch /etc/echo/sysupdate.disabled; a=$(snapfs); ctl sysupdate-apply; b=$(snapfs); rm -f /etc/echo/sysupdate.disabled
chk '[[ $rc != 0 && "$a" == "$b" ]] && grep -q "выключено владельцем" "$ST/out"' "при выключателе ничего не применяется"

echo "== 8. сбой root-apply.sh после изменений: откат снимка"
before_ctl=$(sha256sum < /opt/echo/bin/echo-ctl)
bundle fail d $((NOW-40)) 'echo "# v4" >> ops/echo-ctl' \
  'before_units "printf \"[Unit]\\n\" > /etc/systemd/system/echo-evil.service; exit 9"'
ctl sysupdate-apply
chk '[[ $rc != 0 ]] && grep -q "ОТКАТ выполнен, сервер в прежнем состоянии" "$ST/out"' "сбой -> откат, проверка после отката пройдена"
chk '[[ "$(sha256sum < /opt/echo/bin/echo-ctl)" == "$before_ctl" ]]' "echo-ctl возвращен"
chk '[[ ! -e /etc/systemd/system/echo-evil.service ]]' "новый unit-файл удален"
chk 'grep -q "^commit=bbbb" /var/lib/echo-sysupdate/applied' "отметка не продвинута"

echo "== 9. сайт не отвечает после применения: откат"
bundle down e $((NOW-30)) 'echo "#SITE_DOWN" >> ops/Caddyfile'
cf_before=$(sha256sum < /etc/caddy/Caddyfile)
ctl sysupdate-apply
chk '[[ $rc != 0 && "$(sha256sum < /etc/caddy/Caddyfile)" == "$cf_before" ]]' "Caddyfile возвращен (root-apply или снимок)"

echo "== 10. обновление пытается изменить sudoers: откат и возврат доступа"
sud_before=$(sha256sum < /etc/sudoers.d/echo-deploy)
bundle sudo f $((NOW-20)) \
  'before_units "echo \"echo-deploy ALL=(ALL) NOPASSWD: ALL\" > /etc/sudoers.d/zz-evil; echo \"# x\" >> /etc/sudoers.d/echo-deploy"'
ctl sysupdate-apply
chk '[[ $rc != 0 ]] && grep -q "изменены sudoers" "$ST/out"' "изменение sudoers обнаружено"
chk '[[ ! -e /etc/sudoers.d/zz-evil && "$(sha256sum < /etc/sudoers.d/echo-deploy)" == "$sud_before" ]]' "sudoers возвращены, лишний файл удален"

echo "== 11. автоматика не передает решения владельца и не меняет политику"
rc=0; bash "$inst/ops/root-apply.sh" --from-sysupdate --enable-token-health > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]] && grep -q "решения владельца" "$ST/out"' "--from-sysupdate с --enable-token-health отвергнут"
rc=0; bash "$inst/ops/root-apply.sh" --from-sysupdate --replace-trust-policy > "$ST/out" 2>&1 || rc=$?
chk '[[ $rc != 0 ]]' "--from-sysupdate с --replace-trust-policy отвергнут"
ctl sysupdate-apply extra
chk '[[ $rc != 0 ]] && grep -q "лишние аргументы" "$ST/out"' "лишние аргументы echo-ctl отвергнуты"

echo "== 12. следующий нормальный архив после сбоев применяется"
bundle v5 9 $((NOW-10)) 'echo "# v5" >> ops/echo-ctl'
ctl sysupdate-apply
chk '[[ $rc == 0 ]] && tail -1 /opt/echo/bin/echo-ctl | grep -q "# v5" && grep -q "^commit=9999" /var/lib/echo-sysupdate/applied' "применено после сбоев"

(( fails == 0 )) || { echo "echo-sysupdate: ПРОВАЛОВ: $fails"; exit 1; }
echo "echo-sysupdate: все проверки прошли"
