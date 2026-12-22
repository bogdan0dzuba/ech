#!/usr/bin/env bash
# Доставка и выкладка сборки site-live на сервер (решение 895, часть 5б): задание с SSH (окружение production).
# Использование: deliver.sh BUILD   (вывод build.sh: site/, blog.tar, name, expect, expect-pages)
# Окружение: SSH_OPTS (хост echo), BASE_URL (https://echo-ai.tech), тестовые подмены SSH_BIN, CURL_BIN, RETRIES, DELAY.
# Шаги: каталог сборки /opt/echo/site-builds/<имя> (новый; у готового меняются только текстовые страницы), исходник статей site-builds/blog/<sha1>.tar,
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

# 1. каталог сборки: распаковка в свой временный каталог (mktemp: выкат и синхронизация могут одновременно доставлять одно
# имя, общий $d.tmp один запуск удалял бы у другого посреди распаковки) и переименование. Уже доставленная сборка не
# перезаписывается: если другой запуск успел первым, mv -T не заменит непустой каталог, свой временный удаляется.
# Исключение: имя то же (код и статьи прежние), а текстовые страницы (site/pages) другие. Тогда под своей блокировкой
# заменяются только отличающиеся файлы, каждый одним переименованием, site-version.txt последним: посетитель не видит
# половины файла, а прерванную замену следующий запуск повторит: на время замены отпечаток pages=none. Перед заменой сверяется,
# что на сайте те страницы, которые видел fetch.sh: повтор упавшего старого задания не вернет прежний текст (код 3).
pages=$(sed -n 's/^pages=//p' "$b/site/site-version.txt")
[[ "$pages" == none || "$pages" =~ ^[0-9a-f]{40}$ ]] || fail "сборка без отпечатка текстовых страниц"
pexpect=$(cat "$b/expect-pages")
[[ "$pexpect" =~ ^(|none|unknown|[0-9a-f]{40})$ ]] || fail "неверный ожидаемый отпечаток текстовых страниц"
rc=0
tar --sort=name --owner=0 --group=0 --numeric-owner -cf - -C "$b/site" . | remote "set -e; d=/opt/echo/site-builds/$name
if [ -d \$d ] && grep -qx 'pages=$pages' \$d/site-version.txt; then cat >/dev/null; echo 'сборка уже на сервере'; exit 0; fi
t=\$(mktemp -d \$d.tmp.XXXXXX); trap 'rm -rf -- \"\$t\" \"\$t.version\"' EXIT
tar -xf - -C \$t --no-same-owner --no-same-permissions; chmod -R a+rX \$t; chmod 0755 \$t
if mv -T \$t \$d 2>/dev/null; then trap - EXIT; exit 0; fi
[ -d \$d ] || exit 1
exec 8>/opt/echo/site-builds/.pages.lock; flock -w 60 8
if grep -qx 'pages=$pages' \$d/site-version.txt; then echo 'сборка уже на сервере'; exit 0; fi
cur=\$(sed -n 's/^pages=//p' /opt/echo/site-live/site-version.txt 2>/dev/null | head -n1) || cur=''
[ '$pexpect' = unknown ] || [ \"\$cur\" = '$pexpect' ] || exit 7
cmp -s \$t/blog.list \$d/blog.list
sed 's/^pages=.*/pages=none/' \$d/site-version.txt > \$t.version; chmod 0644 \$t.version; mv -T \$t.version \$d/site-version.txt
cd \$t; find . -type f ! -path ./site-version.txt | while IFS= read -r f; do
  cmp -s \"\$f\" \"\$d/\$f\" && continue
  p=\"\$d/\${f%/*}\"; [ -d \"\$p\" ] || { mkdir -p \"\$p\"; chmod 0755 \"\$p\"; }
  mv -T \"\$f\" \"\$d/\$f\"; : > \"\$f\"
done
cd \$d; find . -type f | while IFS= read -r f; do [ -e \"\$t/\$f\" ] || rm -f -- \"\$f\"; done
mv -T \$t/site-version.txt \$d/site-version.txt; echo 'текстовые страницы обновлены'" \
  || rc=$?
if (( rc == 7 )); then echo "::warning::блог echo-ai.tech: текстовые страницы на сайте уже сменил другой запуск: страницы его, следующая синхронизация соберет заново"; exit 3; fi
(( rc == 0 )) || fail "сборка не доставлена"
# 2. исходник статей (по нему следующие сборки берут удержанное и выложенное, если репозиторий не читается); свой
# временный файл, замена атомарная (одно имя = один перечень)
remote "set -e; s=/opt/echo/site-builds/blog; mkdir -p -m 0750 \$s; if [ -f \$s/$hash.tar ]; then cat >/dev/null; exit 0; fi
t=\$(mktemp \$s/$hash.tar.tmp.XXXXXX); trap 'rm -f -- \"\$t\"' EXIT
cat > \$t; chmod 0644 \$t; mv -T \$t \$s/$hash.tar; trap - EXIT" < "$b/blog.tar" || fail "исходник статей не доставлен"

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
  if grep -qx "code=$code" <<< "$got" && grep -qx "blog=$hash" <<< "$got" && grep -qx "pages=$pages" <<< "$got"; then ok=1; break; fi
  (( i < RETRIES )) && sleep "$DELAY"
done
(( ok )) || fail "после выкладки $BASE_URL/site-version.txt не называет сборку $name"

# 5. очистка старых сборок на сервере под блокировкой выкладки (echo-ctl site-live-gc, часть 5в): параллельная выкладка из
# другой очереди не сменит ссылку, пока сервер считает, что оставить (приемка «сломай» PR 1001, Н1). Сервер без этой
# команды (системное обновление части 5в не применено): очистка пропускается, сборки копятся до обновления.
rc=0
# предел 2 минуты: на сервере без команды она ждет общую блокировку echo-ctl (до 15 минут при migrate) и только потом
# отказывает (приемка «сломай» PR 1006, Н4); прерванная очистка безопасна (сборка сначала переименовывается)
out=$(remote "timeout 120 sudo -n /opt/echo/bin/echo-ctl site-live-gc" 2>&1) || rc=$?
if (( rc == 0 )); then
  printf '%s\n' "$out" | grep -E '^site-live-gc:' || true
elif grep -q 'команды:' <<< "$out" && ! grep -q 'site-live-gc' <<< "$out"; then
  echo "::notice::очистка старых сборок блога пропущена: на сервере нет echo-ctl site-live-gc (нужно системное обновление)"
elif (( rc == 124 )); then
  echo "::notice::очистка старых сборок блога не уложилась в 2 минуты (на сервере идет другая команда echo-ctl): следующая выкладка повторит"
else
  echo "::warning::очистка старых сборок блога не прошла (код $rc)"
fi
echo "### Блог echo-ai.tech: выложена сборка $name (было $expect)" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
