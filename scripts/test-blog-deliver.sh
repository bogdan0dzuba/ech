#!/usr/bin/env bash
# Проверка scripts/blog-deliver.sh без сети и без сервера (Issue #323): ssh, curl и проверка DNS заменены заглушками,
# «сервер» это каталог во временной папке. Генератор site/client-blog.mjs настоящий (нужен npm ci в site/).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
[[ -d "$repo/site/node_modules/marked" ]] || fail "нужен npm ci в site/"

# Заглушки на PATH
mkdir -p "$T/bin"
cat > "$T/bin/ssh" <<'STUB'
#!/usr/bin/env bash
# ssh <параметры> echo <команда...>: выполняет команду локально, как пользователь echo-deploy на сервере
while [[ $# -gt 0 && "$1" != echo ]]; do shift; done
shift
echo "ssh: $*" >> "$STUB_LOG"
if [[ "$1" == bash ]]; then shift; exec bash "$@"; fi
if [[ -n "${STUB_CORRUPT:-}" && "$*" == *cat\ \>* ]]; then bash -c "$*"; echo x >> "$(sed -E "s/.*'(.*)'.*/\1/" <<<"$*")"; exit 0; fi
exec bash -c "$*"
STUB
cat > "$T/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo "curl: $*" >> "$STUB_LOG"
[[ "${STUB_CURL:-ok}" == ok ]] || exit 22
url=${*: -1}
printf '<urlset><url><loc>%s</loc></url></urlset>' "${url%sitemap.xml}"
STUB
cat > "$T/bin/dnscheck" <<'STUB'
#!/usr/bin/env bash
echo "dnscheck: $*" >> "$STUB_LOG"
echo '{"problems":[],"status":"ok"}'
exit "${STUB_DNS_RC:-0}"
STUB
chmod +x "$T"/bin/*
export PATH="$T/bin:$PATH" STUB_LOG="$T/log" BLOG_DNS_CHECK="$T/bin/dnscheck" BLOG_VERIFY_SLEEP=0 TZ=Europe/Moscow
: > "$T/log"

# Репозиторий для запуска: настоящий генератор, статья клиента kuhni
R=$T/repo; mkdir -p "$R/content/kuhni/2026-12" "$R/app/echo_api"
ln -s "$repo/site" "$R/site"
cp "$repo/site/test/fixtures/blog/01-primer-stati.md" "$R/content/kuhni/2026-12/01-primer-stati.md"
sha=$(sha256sum "$R/content/kuhni/2026-12/01-primer-stati.md" | cut -d' ' -f1)
export REPO_ROOT=$R CLIENT=kuhni
B=$T/blogs; export BLOGS_ROOT=$B
reset_blogs() { rm -rf "$B"; mkdir -p "$B"; chmod 2755 "$B"; : > "$T/log"; }

mkexport() {  # mkexport ФАЙЛ СОСТОЯНИЕ ИМЯ approved-json
  python3 -I - "$@" <<'PY'
import json, sys
path, state, host, approved = sys.argv[1:5]
d = {"schema": 1, "client_id": "kuhni", "host": host, "state": state}
if state == "ready":
    d.update({"name": "Кухни Тест", "site_url": "https://kuhni.ru", "description": "Статьи о кухнях", "metrika_id": "",
              "indexable": True, "approved": json.loads(approved), "ip": "159.194.252.11"})
json.dump(d, open(path, "w", encoding="utf-8"), ensure_ascii=False)
PY
}
deliver() { set +e; bash "$here/blog-deliver.sh" > "$T/out" 2>&1; rc=$?; set -e; }
ok_map="{\"primer-stati\": \"$sha\"}"

# 1. Обычная доставка
reset_blogs; mkexport "$T/e.json" ready blog.kuhni.ru "$ok_map"; export EXPORT=$T/e.json
deliver; [[ $rc -eq 0 ]] || { cat "$T/out"; fail "доставка не прошла, код $rc"; }
[[ -s "$B/sites/kuhni/index.html" && -s "$B/sites/kuhni/primer-stati/index.html" && -s "$B/sites/kuhni/sitemap.xml" ]] || fail "страницы не выложены"
[[ "$(readlink "$B/hosts/blog.kuhni.ru")" == "../sites/kuhni" ]] || fail "имя не привязано"
[[ -s "$B/hosts/blog.kuhni.ru/index.html" ]] || fail "через привязку страницы не открываются"
[[ -z "$(find "$B" -name '.incoming*' -o -name '.new-*' -o -name '.old-*')" ]] || fail "остались временные файлы: $(find "$B" -name '.*' -mindepth 1)"
[[ -z "$(find "$B/sites" -type l)" ]] || fail "в sites есть ссылки"
perm=$(stat -c %a "$B/sites/kuhni/index.html" "$B/sites/kuhni"); [[ "$perm" =~ ^644[[:space:]]2?755$ ]] || fail "права $perm"  # setgid каталога блогов наследуется
grep -q 'dnscheck: --host blog.kuhni.ru --ip 159.194.252.11' "$T/log" || fail "DNS не проверялся до доставки"
grep -q 'curl: .*https://blog.kuhni.ru/sitemap.xml' "$T/log" || fail "адрес не проверен снаружи"
grep -q 'Готово: https://blog.kuhni.ru/' "$T/out" || fail "нет итоговой строки"

# 2. Повтор безопасен; снятая статья исчезает с сервера
deliver; [[ $rc -eq 0 ]] || fail "повтор не прошел"
[[ -s "$B/sites/kuhni/primer-stati/index.html" ]] || fail "повтор потерял страницу"
mkexport "$T/e.json" ready blog.kuhni.ru '{}'; deliver
[[ $rc -eq 0 ]] && grep -q 'нет' "$T/out" || fail "пустая карта должна пропускать выкладку"
[[ -s "$B/sites/kuhni/primer-stati/index.html" ]] || fail "пустая карта удалила страницы (удаляет только выключение)"
# две статьи, затем одна снята с согласования: ее страница исчезает с сервера, вторая остается
cp "$R/content/kuhni/2026-12/01-primer-stati.md" "$R/content/kuhni/2026-12/02-vtoraya.md"
mkexport "$T/e.json" ready blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"vtoraya\": \"$sha\"}"; deliver
[[ $rc -eq 0 && -s "$B/sites/kuhni/vtoraya/index.html" ]] || fail "вторая статья не выложена"
other_sha=$(printf x | sha256sum | cut -d' ' -f1)
mkexport "$T/e.json" ready blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"vtoraya\": \"$other_sha\"}"; deliver
grep -q 'не согласована' "$T/out" || fail "статья с другим хешем не пропущена"
[[ $rc -eq 0 && -s "$B/sites/kuhni/primer-stati/index.html" && ! -e "$B/sites/kuhni/vtoraya" ]] || fail "снятая статья осталась на сервере"
grep -q 'vtoraya' "$B/sites/kuhni/sitemap.xml" && fail "снятая статья осталась в sitemap.xml"
rm "$R/content/kuhni/2026-12/02-vtoraya.md"

# 3. Имя занято чужим каталогом: код 3, чужое не тронуто
reset_blogs; mkdir -p "$B/sites/other" "$B/hosts"; echo cho > "$B/sites/other/index.html"; ln -s ../sites/other "$B/hosts/blog.kuhni.ru"
mkexport "$T/e.json" ready blog.kuhni.ru "$ok_map"; deliver
[[ $rc -eq 3 ]] || { cat "$T/out"; fail "занятое имя: код $rc вместо 3"; }
[[ "$(readlink "$B/hosts/blog.kuhni.ru")" == "../sites/other" && "$(cat "$B/sites/other/index.html")" == cho ]] || fail "чужой каталог затронут"
reset_blogs; mkdir -p "$B/hosts/blog.kuhni.ru"   # на месте имени настоящий каталог, не ссылка
deliver; [[ $rc -eq 3 && -d "$B/hosts/blog.kuhni.ru" && ! -L "$B/hosts/blog.kuhni.ru" ]] || fail "каталог на месте имени не должен заменяться"

# 4. DNS не готов: ничего на сервере
reset_blogs; STUB_DNS_RC=1 deliver
[[ $rc -eq 1 && ! -e "$B/sites" && ! -e "$B/hosts" ]] || fail "при плохом DNS что-то выложено (код $rc)"
STUB_DNS_RC=3 deliver; [[ $rc -eq 1 && ! -e "$B/sites" ]] || fail "нет данных DNS: имя привязано"
grep -q 'ssh:' "$T/log" && fail "при плохом DNS был вызов ssh"

# 5. Смена имени: старая привязка снимается
reset_blogs; deliver; [[ $rc -eq 0 ]] || fail "первая доставка"
mkexport "$T/e.json" ready blog.novoe.kuhni.ru "$ok_map"; deliver
[[ $rc -eq 0 && ! -e "$B/hosts/blog.kuhni.ru" && -L "$B/hosts/blog.novoe.kuhni.ru" ]] || fail "старое имя не снято"
grep -q 'снята старая привязка blog.kuhni.ru' "$T/out" || fail "нет сообщения о снятии"

# 6. Выключение: привязка и каталог клиента снимаются, чужая привязка остается
mkdir -p "$B/sites/other"; ln -s ../sites/other "$B/hosts/blog.other.ru"
mkexport "$T/e.json" disabled blog.novoe.kuhni.ru '{}'; deliver
[[ $rc -eq 0 && ! -e "$B/sites/kuhni" && ! -L "$B/hosts/blog.novoe.kuhni.ru" ]] || { cat "$T/out"; fail "блог не снят"; }
[[ -L "$B/hosts/blog.other.ru" && -d "$B/sites/other" ]] || fail "выключение затронуло чужое"
mkexport "$T/e.json" disabled blog.other.ru '{}'; deliver   # имя чужого каталога: не снимается
[[ -L "$B/hosts/blog.other.ru" ]] || fail "чужая привязка снята выключением другого клиента"
deliver; [[ $rc -eq 0 ]] || fail "повторное выключение"

# 7. Выгрузка не принимается: нет вызовов ssh
reset_blogs
bad() { deliver; [[ $rc -ne 0 && ! -s "$T/log" ]] || { cat "$T/out"; fail "$1: выгрузка принята (код $rc)"; }; }
mkexport "$T/e.json" ready 'blog.kuhni.ru;touch${IFS}x' "$ok_map"; bad "метасимволы в имени"
mkexport "$T/e.json" ready '../etc.kuhni.ru' "$ok_map"; bad "точки и косая черта"
mkexport "$T/e.json" ready 'kuhni.ru' "$ok_map"; bad "имя без поддомена"
python3 -I -c "import json;d={'schema':1,'client_id':'chuzhoj','host':'blog.kuhni.ru','state':'ready'};json.dump(d,open('$T/e.json','w'))"; bad "чужой клиент"
python3 -I -c "import json;d={'schema':1,'client_id':'kuhni','host':'blog.kuhni.ru','state':'not_ready','reason':'not_verified'};json.dump(d,open('$T/e.json','w'))"; bad "не готов"
python3 -I -c "import json;d={'schema':2,'client_id':'kuhni','host':'blog.kuhni.ru','state':'ready'};json.dump(d,open('$T/e.json','w'))"; bad "другая версия"
echo '{' > "$T/e.json"; bad "не JSON"
mkexport "$T/e.json" ready blog.kuhni.ru "$ok_map"
python3 -I -c "import json;d=json.load(open('$T/e.json'));d['ip']='1.2.3;4';json.dump(d,open('$T/e.json','w'))"; bad "неверный адрес сервера"
( CLIENT='../x' deliver; [[ $rc -ne 0 ]] ) || fail "slug с точками принят"
( CLIENT='' deliver; [[ $rc -ne 0 ]] ) || fail "пустой slug принят"

# 8. Повреждение при загрузке: сервер отказывает, ничего не меняется
reset_blogs; mkexport "$T/e.json" ready blog.kuhni.ru "$ok_map"; STUB_CORRUPT=1 deliver
[[ $rc -ne 0 && ! -e "$B/sites/kuhni" && ! -e "$B/.incoming-kuhni.tar" ]] || { cat "$T/out"; fail "поврежденный архив принят"; }
grep -q 'поврежден' "$T/out" || fail "нет сообщения о повреждении"

# 9. Ссылка в сборке: остановка до загрузки
reset_blogs
mkdir -p "$T/evilbin"; cat > "$T/evilbin/node" <<'STUB'
#!/usr/bin/env bash
real=$(PATH=${PATH#*:} command -v node); "$real" "$@" && ln -s /etc/passwd "$(ls -d "${@: -1}"/sites/*)/passwd" && echo "Блог: статей 1"
STUB
chmod +x "$T/evilbin/node"; PATH="$T/evilbin:$PATH" deliver
[[ $rc -ne 0 && ! -e "$B/sites" ]] && grep -q 'ссылки' "$T/out" || { cat "$T/out"; fail "ссылка в сборке не остановила доставку"; }

# 10. Адрес снаружи не отвечает: страницы выложены, код 1 с понятным текстом
reset_blogs; STUB_CURL=fail deliver
[[ $rc -eq 1 && -s "$B/sites/kuhni/index.html" ]] && grep -q 'не отвечает' "$T/out" || fail "сбой проверки снаружи не замечен"
echo "OK: blog-deliver"
