#!/usr/bin/env bash
# Доставка и выкладка сборки site-live на сервер (решение 895, часть 5б): задание с SSH (окружение production).
# Использование: deliver.sh BUILD   (вывод build.sh: site/, blog.tar, name, expect)
# Окружение: SSH_OPTS (хост echo), BASE_URL (https://echo-ai.tech), тестовые подмены SSH_BIN, CURL_BIN, RETRIES, DELAY.
# Шаги: каталог сборки /opt/echo/site-builds/<имя> (новый, готовый не меняется), исходник статей site-builds/blog/<sha1>.tar,
# затем echo-ctl site-live-set <имя> <ожидаемый выложенный перечень> (сервер сверяет код релиза и решения по файлам),
# проверка публичного /site-version.txt, очистка старых сборок.
# Коды: 0 выложено; 3 не выложено по известной причине сервера (решение по файлам не сошлось, блог успел выложить другой
# запуск, код уже не текущий): следующая синхронизация соберет заново; 1 сбой.
set -Eeuo pipefail
b=${1:?нужен каталог сборки}
SSH_BIN=${SSH_BIN:-ssh}; CURL_BIN=${CURL_BIN:-curl}
BASE_URL=${BASE_URL:-https://echo-ai.tech}
RETRIES=${RETRIES:-6}; DELAY=${DELAY:-10}
read -r -a SSH_ARGS <<< "${SSH_OPTS:-}"
remote() { "$SSH_BIN" "${SSH_ARGS[@]}" echo "$1"; }
fail() { echo "::error::выкладка блога echo-ai.tech: $*"; exit 1; }
name=$(cat "$b/name"); expect=$(cat "$b/expect")
[[ "$name" =~ ^[0-9a-f]{40}-[0-9a-f]{40}$ ]] || fail "неверное имя сборки"
[[ "$expect" == none || "$expect" =~ ^[0-9a-f]{40}$ ]] || fail "неверный ожидаемый перечень"
code=${name%-*}; hash=${name#*-}

# 1. каталог сборки: распаковка во временный каталог и переименование; уже доставленная сборка не перезаписывается
tar --sort=name --owner=0 --group=0 --numeric-owner -cf - -C "$b/site" . | remote "set -e; d=/opt/echo/site-builds/$name
if [ -d \$d ]; then cat >/dev/null; echo 'сборка уже на сервере'; exit 0; fi
rm -rf -- \$d.tmp; mkdir \$d.tmp; tar -xf - -C \$d.tmp --no-same-owner --no-same-permissions; chmod -R a+rX \$d.tmp; mv -T \$d.tmp \$d" \
  || fail "сборка не доставлена"
# 2. исходник статей (по нему следующие сборки берут удержанное и выложенное, если репозиторий не читается)
remote "set -e; s=/opt/echo/site-builds/blog; mkdir -p -m 0750 \$s; if [ -f \$s/$hash.tar ]; then cat >/dev/null; exit 0; fi
cat > \$s/$hash.tar.tmp; mv -T \$s/$hash.tar.tmp \$s/$hash.tar" < "$b/blog.tar" || fail "исходник статей не доставлен"

# 3. выкладка: сравнение с заменой на сервере
rc=0
out=$(remote "sudo -n /opt/echo/bin/echo-ctl site-live-set $name $expect" 2>&1) || rc=$?
printf '%s\n' "$out" | grep -E '^site-live=' || true
case "$rc" in
  0) ;;
  4) echo "::warning::блог echo-ai.tech: перечень $hash не прошел решение сервера при выкладке (сняли статью или одобрение): страницы прежние, следующая синхронизация соберет заново"; exit 3 ;;
  5) echo "::warning::блог echo-ai.tech: другой запуск уже выложил блог: страницы его, следующая синхронизация соберет заново"; exit 3 ;;
  6) echo "::warning::блог echo-ai.tech: сборка под код $code, а текущий релиз уже другой: следующая синхронизация соберет под него"; exit 3 ;;
  *) fail "echo-ctl site-live-set вернул код $rc" ;;
esac

# 4. снаружи отдается именно эта сборка
ok=0
for ((i = 1; i <= RETRIES; i++)); do
  got=$("$CURL_BIN" --fail --silent --show-error --max-time 15 --proto '=https,http' "$BASE_URL/site-version.txt" 2>/dev/null || true)
  if grep -qx "code=$code" <<< "$got" && grep -qx "blog=$hash" <<< "$got"; then ok=1; break; fi
  (( i < RETRIES )) && sleep "$DELAY"
done
(( ok )) || fail "после выкладки $BASE_URL/site-version.txt не называет сборку $name"

# 5. очистка: остаются выложенная сборка, 5 самых новых и самая новая под каждый релиз на сервере; исходники только у оставшихся
remote 'bash -s' <<'REMOTE' || echo "::warning::очистка старых сборок блога не прошла"
set -e
cd /opt/echo/site-builds
live=$(basename "$(readlink /opt/echo/site-live 2>/dev/null)" 2>/dev/null || true)
find . -maxdepth 1 -type d -name '*.tmp' -mmin +60 -exec rm -rf -- {} +
keep=$( { echo "$live"; ls -1dt -- */ 2>/dev/null | tr -d / | grep -E '^[0-9a-f]{40}-[0-9a-f]{40}$' | head -n 5
  for r in $(ls -1 /opt/echo/releases 2>/dev/null | grep -E '^[0-9a-f]{40}$'); do ls -1dt -- "$r"-*/ 2>/dev/null | tr -d / | head -n 1; done; } | sort -u)
for d in $(ls -1 | grep -E '^[0-9a-f]{40}-[0-9a-f]{40}$'); do grep -qx "$d" <<< "$keep" || rm -rf -- "$d"; done
if [ -d blog ]; then
  for t in $(ls -1 blog | grep -E '^[0-9a-f]{40}\.tar$'); do
    h=${t%.tar}
    grep -q -- "-$h\$" <<< "$keep" || rm -f -- "blog/$t"
  done
  find blog -maxdepth 1 -name '*.tar.tmp' -mmin +60 -delete
fi
echo "сборок блога на сервере: $(ls -1 | grep -cE '^[0-9a-f]{40}-[0-9a-f]{40}$')"
REMOTE
echo "### Блог echo-ai.tech: выложена сборка $name (было $expect)" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
