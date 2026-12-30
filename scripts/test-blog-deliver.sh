#!/usr/bin/env bash
# Проверка scripts/blog-deliver.sh без сети и без сервера (Issue #323): ssh, curl и проверка DNS заменены заглушками,
# «сервер» это каталоги во временной папке, `echo-ctl blog-articles` отдает заготовленный JSON (html статей из базы, Issue #620).
# Генератор site/client-blog.mjs настоящий (нужен npm ci в site/).
# Главное свойство: журнал (stdout и stderr скрипта) не содержит ни имени клиента, ни slug, ни адреса сайта, ни имени
# поддомена, ни номера счетчика (журнал Actions публичного репозитория, решение 83).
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
echo "ssh: ${*:0:200}" >> "$STUB_LOG"
if [[ "$1" == bash ]]; then shift; exec bash "$@"; fi
if [[ -n "${STUB_CORRUPT:-}" && "$*" == *cat\ \>* ]]; then bash -c "$*"; echo x >> "$(sed -E "s/.*'(.*)'.*/\1/" <<<"$*")"; exit 0; fi
if [[ -n "${STUB_SSH_DOWN:-}" && "$*" == *blog-articles* ]]; then exit 255; fi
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
echo "stub-dns-says: $*"   # в журнал это попасть не должно
exit "${STUB_DNS_RC:-0}"
STUB
cat > "$T/bin/echoctl" <<'STUB'
#!/usr/bin/env bash
# echo-ctl blog-articles <клиент> на сервере: заготовленная выгрузка $ARTS_DIR/<клиент>.json, нет файла: блог не готов (код 3)
echo "ctl: $*" >> "$STUB_LOG"
[[ "$1" == blog-articles && $# -eq 2 ]] || exit 1
echo "ctl-stderr-says: $2" >&2   # stderr echo-ctl (строки журнала) в журнал доставки попасть не должен
if [[ -n "${STUB_CTL_RC:-}" ]]; then echo '{"schema":1,"state":"not_ready","reason":"disabled"}'; exit "$STUB_CTL_RC"; fi
[[ -f "$ARTS_DIR/$2.json" ]] || { echo '{"schema":1,"state":"not_ready","reason":"no_blog"}'; exit 3; }
sleep "${STUB_CTL_SLEEP:-0}"
cat "$ARTS_DIR/$2.json"
STUB
chmod +x "$T"/bin/*
export PATH="$T/bin:$PATH" STUB_LOG="$T/log" BLOG_DNS_CHECK="$T/bin/dnscheck" BLOG_CTL="$T/bin/echoctl" BLOG_VERIFY_SLEEP=0 TZ=Europe/Moscow
: > "$T/log"

# «Сервер»: выгрузки текстов статей по клиентам (как echo-ctl blog-articles) и каталог блогов
ARTS_DIR=$T/arts; export ARTS_DIR; mkdir -p "$ARTS_DIR"
# mkarts КЛИЕНТ slug:sha[:title] ...: выгрузка схемы 1 с html статьи; title «-» дает неисправную запись (пустой заголовок)
mkarts() {
  python3 -I - "$ARTS_DIR/$1.json" "$@" <<'PY'
import json, sys
import os
path, client, specs = sys.argv[1], sys.argv[2], sys.argv[3:]
items = []
for spec in specs:
    slug, sha, *rest = spec.split(":", 2)
    title = rest[0] if rest else "Пример статьи блога клиента для проверки доставки на поддомен"
    items.append({"slug": slug, "title": "" if title == "-" else title, "description": "Описание примера статьи.",
                  "date": "2026-12-01", "html": "<p>Первый абзац примера статьи для проверки доставки блога.</p>", "sha256": sha})
json.dump({"schema": 1, "state": "ready", "client_id": client, "items": items,
           "skipped": int(os.environ.get("MKARTS_SKIPPED", "0"))}, open(path, "w", encoding="utf-8"),
          ensure_ascii=False)
PY
}
sha=$(printf primer | sha256sum | cut -d' ' -f1)
mkarts kuhni "primer-stati:$sha"
export REPO_ROOT=$repo
B=$T/blogs; export BLOGS_ROOT=$B
reset_blogs() { rm -rf "$B"; mkdir -p "$B"; chmod 2755 "$B"; : > "$T/log"; }

# mkexport ФАЙЛ спецификация...: спецификация «состояние:slug:host[:approved-json]»; схема 2, как у echo-ctl blog-export
mkexport() {
  local f=$1; shift
  python3 -I - "$f" "$@" <<'PY'
import hashlib, json, os, sys
path, specs = sys.argv[1], sys.argv[2:]
items = []
for spec in specs:
    state, slug, host, *rest = spec.split(":", 3)
    it = {"client_id": slug, "host": host, "state": state}
    if state == "ready":
        it.update({"name": "Кухни Тест", "site_url": "https://kuhni.ru", "description": "Статьи о кухнях", "metrika_id": "12345678",
                   "indexable": True, "indexnow_key": os.environ.get("IX_KEY", ""), "approved": json.loads(rest[0]) if rest else {}, "ip": "159.194.252.11"})
        # подпись статей считает база; здесь это сумма заготовленной выгрузки текстов. NO_SIGN=1: прежний релиз без подписи
        arts = "%s/%s.json" % (os.environ["ARTS_DIR"], slug)
        if not os.environ.get("NO_SIGN"):
            it["data"] = hashlib.sha256(open(arts, "rb").read() if os.path.isfile(arts) else b"").hexdigest()
    if state == "not_ready":
        it["reason"] = "not_verified"
    items.append(it)
json.dump({"schema": 2, "items": items}, open(path, "w", encoding="utf-8"), ensure_ascii=False)
PY
}
deliver() { set +e; bash "$here/blog-deliver.sh" > "$T/out" 2>&1; rc=$?; set -e; }
ok_map="{\"primer-stati\": \"$sha\"}"
ready() { echo "ready:${1:-kuhni}:${2:-blog.kuhni.ru}:${3:-$ok_map}"; }
no_leaks() {  # в журнале нет ничего из выгрузки, статей и ответов подпроцессов
  local w
  for w in kuhni blog.kuhni ru other chuzhoj sekret Кухни 12345678 primer-stati stub-dns-says ctl-stderr-says 159.194 'Блог ' 'ssh:' 'ctl:' vtoraya novoe slomana 'Первый абзац'; do
    if grep -qiF -- "$w" "$T/out"; then cat "$T/out"; fail "в журнале есть «$w»"; fi
  done
}
export EXPORT=$T/e.json

# 1. Обычная доставка
reset_blogs; mkexport "$EXPORT" "$(ready)"; started=$(date +%s)
deliver; [[ $rc -eq 0 ]] || { cat "$T/out"; fail "доставка не прошла, код $rc"; }
no_leaks
# время страниц это время выкладки, а не архива: иначе правка без смены размера не меняет ETag и браузер держит старую страницу
[[ -z "$(find "$B/sites/kuhni" -type f ! -newermt "@$((started-1))" -print -quit)" ]] || fail "у страницы время архива, а не выкладки"
[[ -s "$B/sites/kuhni/index.html" && -s "$B/sites/kuhni/primer-stati/index.html" && -s "$B/sites/kuhni/sitemap.xml" ]] || fail "страницы не выложены"
[[ "$(readlink "$B/hosts/blog.kuhni.ru")" == "../sites/kuhni" ]] || fail "имя не привязано"
[[ -s "$B/hosts/blog.kuhni.ru/index.html" ]] || fail "через привязку страницы не открываются"
[[ -f "$B/.delivered/kuhni" ]] || fail "нет метки доставки"
[[ -z "$(find "$B" -name '.incoming*' -o -name '.new-*' -o -name '.old-*')" ]] || fail "остались временные файлы"
[[ -z "$(find "$B/sites" -type l)" ]] || fail "в sites есть ссылки"
perm=$(stat -c %a "$B/sites/kuhni/index.html" "$B/sites/kuhni"); [[ "$perm" =~ ^644[[:space:]]2?755$ ]] || fail "права $perm"
grep -q 'dnscheck: --host blog.kuhni.ru --ip 159.194.252.11' "$T/log" || fail "DNS не проверялся до доставки"
grep -q 'curl: .*https://blog.kuhni.ru/sitemap.xml' "$T/log" || fail "адрес не проверен снаружи"
grep -q '^ctl: blog-articles kuhni$' "$T/log" || fail "статьи не взяты из базы сервера (echo-ctl blog-articles)"
grep -q 'Первый абзац примера статьи' "$B/sites/kuhni/primer-stati/index.html" || fail "в странице нет html статьи из выгрузки"
grep -q 'клиент 1: выложено, статей 1, адрес отвечает' "$T/out" || fail "нет строки о доставке"
grep -q 'Итого: выложено 1,' "$T/out" || fail "нет итога"

# 2. Повтор: без изменений, ни DNS, ни тексты, ни архив не запрашиваются; снятая статья исчезает с сервера
: > "$T/log"; deliver; [[ $rc -eq 0 ]] && grep -q 'Очередь: собрать 0, без изменений 1' "$T/out" && grep -q 'Итого: выложено 0, без изменений 1,' "$T/out" || { cat "$T/out"; fail "повтор должен быть без изменений"; }
grep -qE 'cat > |^ctl:|^dnscheck:|^curl:' "$T/log" && fail "повтор собирал неизменный блог"
no_leaks
mkarts kuhni; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')"; deliver
# статей не осталось у уже выложенного блога: старые страницы не остаются (Issue #39 хвост, решение 128), имя и каталог на месте
[[ $rc -eq 0 ]] && grep -q 'статей не осталось, выложена пустая страница' "$T/out" || { cat "$T/out"; fail "пустая карта: пустая страница не выложена"; }
[[ ! -e "$B/sites/kuhni/primer-stati" && -s "$B/sites/kuhni/index.html" && -L "$B/hosts/blog.kuhni.ru" && -f "$B/.delivered/kuhni" ]] || fail "пустая карта: старые страницы остались или блог снят"
grep -q 'primer-stati' "$B/sites/kuhni/sitemap.xml" && fail "снятая статья осталась в sitemap.xml после пустой карты"
no_leaks
deliver; [[ $rc -eq 0 ]] && grep -q 'Очередь: собрать 0, без изменений 1' "$T/out" || { cat "$T/out"; fail "повтор с пустой картой должен быть без изменений"; }
mkarts kuhni "primer-stati:$sha" "vtoraya:$sha"
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"vtoraya\": \"$sha\"}")"; deliver
[[ $rc -eq 0 && -s "$B/sites/kuhni/vtoraya/index.html" ]] || fail "вторая статья не выложена"
other_sha=$(printf x | sha256sum | cut -d' ' -f1)
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"vtoraya\": \"$other_sha\"}")"; deliver
[[ $rc -eq 0 && -s "$B/sites/kuhni/primer-stati/index.html" && ! -e "$B/sites/kuhni/vtoraya" ]] || fail "снятая статья осталась на сервере"
no_leaks
grep -q 'vtoraya' "$B/sites/kuhni/sitemap.xml" && fail "снятая статья осталась в sitemap.xml"
mkarts kuhni "primer-stati:$sha"

# 2а0. Карта не пуста, а статей генератор не собрал: страницы НЕ затираются (статья сменилась между выгрузками или ее нет в выгрузке)
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; [[ $rc -eq 0 ]] || fail "доставка перед проверкой несхода карты"
other_sha2=$(printf y | sha256sum | cut -d' ' -f1)
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru "{\"primer-stati\": \"$other_sha2\"}")"; deliver
[[ $rc -eq 0 && -s "$B/sites/kuhni/primer-stati/index.html" && -L "$B/hosts/blog.kuhni.ru" ]] && grep -q 'карта не сошлась со статьями 1' "$T/out" && ! grep -q 'выложена пустая страница' "$T/out" || { cat "$T/out"; fail "расхождение хеша затерло живой блог"; }
no_leaks
mkarts kuhni; mkexport "$EXPORT" "$(ready)"; deliver
mkarts kuhni "primer-stati:$sha"
[[ $rc -eq 0 && -s "$B/sites/kuhni/primer-stati/index.html" ]] && grep -q 'карта не сошлась со статьями 1' "$T/out" || { cat "$T/out"; fail "статья без текста в выгрузке затерла живой блог"; }
no_leaks
# 2а1. Новый блог с непустой картой без статей на сервере: как раньше, не выкладывается
reset_blogs; mkarts kuhni; mkexport "$EXPORT" "$(ready)"; deliver
mkarts kuhni "primer-stati:$sha"
[[ $rc -eq 0 && ! -e "$B/sites/kuhni" ]] && grep -q 'не выкладываю' "$T/out" || { cat "$T/out"; fail "новый блог без статей на сервере выложен"; }

# 2в. Неисправная запись выгрузки: пропущена со счетчиком, остальные статьи клиента вышли, запуск краснеет (нужна проверка)
reset_blogs; mkarts kuhni "primer-stati:$sha" "slomana:$sha:-"
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"slomana\": \"$sha\"}")"; deliver
[[ $rc -eq 1 && -s "$B/sites/kuhni/primer-stati/index.html" && ! -e "$B/sites/kuhni/slomana" ]] && grep -q 'неисправных статей в выгрузке: 1' "$T/out" \
  && grep -q 'неисправных статей 1,' "$T/out" && grep -q 'клиент 1: выложено, статей 1' "$T/out" || { cat "$T/out"; fail "неисправная статья остановила блог или не посчитана (код $rc)"; }
no_leaks
mkarts kuhni "primer-stati:$sha"

# 2в1. Сервер не выгрузил статью (html в базе не сходится с хешем, skipped): остальные вышли, запуск краснеет (приемка PR 698, С2)
reset_blogs; MKARTS_SKIPPED=1 mkarts kuhni "primer-stati:$sha"; mkexport "$EXPORT" "$(ready)"; deliver
[[ $rc -eq 1 && -s "$B/sites/kuhni/primer-stati/index.html" ]] && grep -q 'неисправных статей в выгрузке: 1' "$T/out" \
  || { cat "$T/out"; fail "статья, которую сервер не выгрузил, не посчитана (код $rc)"; }
no_leaks
mkarts kuhni "primer-stati:$sha"

# 2а. Блог, который доставка еще не выкладывала, с пустой картой не выкладывается совсем
reset_blogs; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')"; deliver
[[ $rc -eq 0 && ! -e "$B/sites/kuhni" && ! -e "$B/hosts/blog.kuhni.ru" ]] && grep -q 'вышедших и согласованных статей нет' "$T/out" || { cat "$T/out"; fail "новый блог без статей выложен"; }
# 2б. Статья вернулась после пустой страницы: блог выкладывается как обычно
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')"; deliver
[[ -s "$B/sites/kuhni/index.html" && ! -e "$B/sites/kuhni/primer-stati" ]] || fail "перед возвратом статьи не встала пустая страница"
mkexport "$EXPORT" "$(ready)"; deliver
[[ $rc -eq 0 && -s "$B/sites/kuhni/primer-stati/index.html" ]] && grep -q 'клиент 1: выложено, статей 1' "$T/out" || { cat "$T/out"; fail "статья после пустой страницы не вернулась"; }
# 2г. Ключ IndexNow: файл в корне блога, повтор без изменений, смена ключа убирает старый файл; ключ с мусором: выгрузка не принята
IX=0123456789abcdef0123456789abcdef
reset_blogs; mkexport "$EXPORT" "$(ready)"; IX_KEY=$IX mkexport "$EXPORT" "$(ready)"; deliver
[[ $rc -eq 0 && "$(cat "$B/sites/kuhni/$IX.txt")" == "$IX" ]] || { cat "$T/out"; fail "файл ключа IndexNow не выложен"; }
grep -q "$IX" "$T/out" && fail "ключ IndexNow попал в журнал"
no_leaks
deliver; [[ $rc -eq 0 ]] && grep -q 'без изменений' "$T/out" || fail "повтор с ключом должен быть без изменений"
IX2=fedcba9876543210fedcba9876543210
IX_KEY=$IX2 mkexport "$EXPORT" "$(ready)"; deliver
[[ $rc -eq 0 && -f "$B/sites/kuhni/$IX2.txt" && ! -e "$B/sites/kuhni/$IX.txt" ]] || { cat "$T/out"; fail "смена ключа IndexNow не заменила файл"; }
reset_blogs; IX_KEY='bad key;touch x' mkexport "$EXPORT" "$(ready)"; deliver
[[ $rc -ne 0 && ! -s "$T/log" ]] || { cat "$T/out"; fail "ключ IndexNow с метасимволами принят"; }

# 3. Имя занято чужим каталогом: код 1, чужое не тронуто, slug чужого в журнале нет
reset_blogs; mkdir -p "$B/sites/chuzhoj" "$B/hosts"; echo cho > "$B/sites/chuzhoj/index.html"; ln -s ../sites/chuzhoj "$B/hosts/blog.kuhni.ru"
mkexport "$EXPORT" "$(ready)"; deliver
[[ $rc -eq 1 ]] || { cat "$T/out"; fail "занятое имя: код $rc вместо 1"; }
grep -q 'имя занято другим каталогом' "$T/out" || fail "нет сообщения о занятом имени"
no_leaks
[[ "$(readlink "$B/hosts/blog.kuhni.ru")" == "../sites/chuzhoj" && "$(cat "$B/sites/chuzhoj/index.html")" == cho ]] || fail "чужой каталог затронут"
[[ ! -e "$B/sites/kuhni" ]] || fail "каталог клиента создан при занятом имени"
reset_blogs; mkdir -p "$B/hosts/blog.kuhni.ru"   # на месте имени настоящий каталог, не ссылка
deliver; [[ $rc -eq 1 && -d "$B/hosts/blog.kuhni.ru" && ! -L "$B/hosts/blog.kuhni.ru" ]] || fail "каталог на месте имени не должен заменяться"

# 4. DNS не готов: ничего не выложено и не привязано, прежняя привязка остается, запуск не краснеет
reset_blogs; mkexport "$EXPORT" "$(ready)"; STUB_DNS_RC=1 deliver
[[ $rc -eq 0 && ! -e "$B/sites/kuhni" && ! -L "$B/hosts/blog.kuhni.ru" ]] || { cat "$T/out"; fail "при плохом DNS что-то выложено (код $rc)"; }
grep -q 'DNS не готов 1' "$T/out" || fail "плохой DNS не посчитан"
STUB_DNS_RC=3 deliver; [[ $rc -eq 0 && ! -e "$B/sites/kuhni" ]] && grep -q 'нет данных DNS 1' "$T/out" || fail "нет данных DNS: имя привязано или не посчитано"
no_leaks
deliver; [[ $rc -eq 0 ]] || fail "доставка после DNS"
rm "$B/.sources/kuhni"; STUB_DNS_RC=1 deliver; [[ $rc -eq 0 && -L "$B/hosts/blog.kuhni.ru" && -s "$B/sites/kuhni/index.html" ]] || fail "сбой DNS снял работающий блог"

# 5. Смена имени: старая привязка снимается
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; [[ $rc -eq 0 ]] || fail "первая доставка"
mkexport "$EXPORT" "$(ready kuhni blog.novoe.kuhni.ru)"; deliver
[[ $rc -eq 0 && ! -e "$B/hosts/blog.kuhni.ru" && -L "$B/hosts/blog.novoe.kuhni.ru" ]] || { cat "$T/out"; fail "старое имя не снято"; }
grep -q 'снято: привязок 1' "$T/out" || fail "снятие не посчитано"
no_leaks
# сменили имя, а новое еще не подтверждено (клиент в выгрузке не готов): блог перестает раздаваться
mkexport "$EXPORT" "not_ready:kuhni:blog.tretye.kuhni.ru"; deliver
[[ $rc -eq 0 && ! -e "$B/hosts/blog.novoe.kuhni.ru" && ! -e "$B/sites/kuhni" && ! -e "$B/.delivered/kuhni" ]] || { cat "$T/out"; fail "не подтвержденный блог остался на сервере"; }

# 6. Выключение, удаленный клиент: привязка и каталог снимаются, чужое и положенное руками остается
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; [[ $rc -eq 0 ]] || fail "доставка перед выключением"
mkdir -p "$B/sites/chuzhoj" "$B/sites/ruchnoj"; ln -s ../sites/chuzhoj "$B/hosts/blog.chuzhoj.ru"; echo ruka > "$B/sites/ruchnoj/index.html"
mkexport "$EXPORT" "disabled:kuhni:blog.kuhni.ru"; deliver
[[ $rc -eq 0 && ! -e "$B/sites/kuhni" && ! -L "$B/hosts/blog.kuhni.ru" && ! -e "$B/.delivered/kuhni" && ! -e "$B/.sources/kuhni" ]] || { cat "$T/out"; fail "выключенный блог не снят"; }
[[ -L "$B/hosts/blog.chuzhoj.ru" && -d "$B/sites/chuzhoj" && "$(cat "$B/sites/ruchnoj/index.html")" == ruka ]] || fail "снятие затронуло то, что доставка не создавала"
no_leaks
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; [[ $rc -eq 0 ]] || fail "доставка перед удалением клиента"
mkexport "$EXPORT"; deliver   # клиента нет в выгрузке совсем (удален)
[[ $rc -eq 0 && ! -e "$B/sites/kuhni" && ! -L "$B/hosts/blog.kuhni.ru" ]] || { cat "$T/out"; fail "блог удаленного клиента остался"; }
deliver; [[ $rc -eq 0 ]] || fail "повторное снятие"

# 7. Выгрузка не принимается: на сервер не ходим ни разу
reset_blogs
bad() { deliver; [[ $rc -ne 0 && ! -s "$T/log" ]] || { cat "$T/out"; fail "$1: выгрузка принята (код $rc, вызовов ssh: $(wc -l < "$T/log"))"; }; no_leaks; }
mkexport "$EXPORT" "$(ready kuhni 'blog.kuhni.ru;touch${IFS}x')"; bad "метасимволы в имени"
mkexport "$EXPORT" "$(ready kuhni '../etc.kuhni.ru')"; bad "точки и косая черта"
mkexport "$EXPORT" "$(ready kuhni 'kuhni.ru')"; bad "имя без поддомена"
mkexport "$EXPORT" "$(ready 'Kuhni;id')"; bad "метасимволы в slug"
mkexport "$EXPORT" "$(ready ../x)"; bad "slug с точками"
mkexport "$EXPORT" "$(ready kuhni a.kuhni.ru)" "$(ready kuhni b.kuhni.ru)"; bad "дубль slug"
mkexport "$EXPORT" "$(ready kuhni a.kuhni.ru)" "$(ready other a.kuhni.ru)"; bad "дубль имени"
mkexport "$EXPORT" "weird:kuhni:blog.kuhni.ru"; bad "неизвестное состояние"
python3 -I -c "import json;json.dump({'schema':1,'client_id':'kuhni','host':'blog.kuhni.ru','state':'ready'},open('$EXPORT','w'))"; bad "схема 1"
python3 -I -c "import json;json.dump({'schema':2,'items':{}},open('$EXPORT','w'))"; bad "items не список"
python3 -I -c "import json;json.dump({'schema':2,'items':['x']},open('$EXPORT','w'))"; bad "элемент не объект"
echo '{' > "$EXPORT"; bad "не JSON"
mkexport "$EXPORT" "$(ready)"
python3 -I -c "import json;d=json.load(open('$EXPORT'));d['items'][0]['ip']='1.2.3;4';json.dump(d,open('$EXPORT','w'))"; bad "неверный адрес сервера"
mkexport "$EXPORT" "$(ready)"
python3 -I -c "import json;d=json.load(open('$EXPORT'));d['items'][0]['data']='x y';json.dump(d,open('$EXPORT','w'))"; bad "неверная подпись статей"

# 8. Повреждение при загрузке: сервер отказывает, ничего не меняется
reset_blogs; mkexport "$EXPORT" "$(ready)"; STUB_CORRUPT=1 deliver
[[ $rc -ne 0 && ! -e "$B/sites/kuhni" && ! -e "$B/.incoming-kuhni.tar" ]] || { cat "$T/out"; fail "поврежденный архив принят"; }
no_leaks

# 9. Ссылка в сборке: остановка до загрузки
reset_blogs
mkdir -p "$T/evilbin"; cat > "$T/evilbin/node" <<'STUB'
#!/usr/bin/env bash
real=$(PATH=${PATH#*:} command -v node); "$real" "$@" && ln -s /etc/passwd "$(ls -d "${@: -1}"/sites/*)/passwd"
STUB
chmod +x "$T/evilbin/node"; PATH="$T/evilbin:$PATH" deliver
[[ $rc -ne 0 && ! -e "$B/sites/kuhni" ]] && grep -q 'ссылки' "$T/out" || { cat "$T/out"; fail "ссылка в сборке не остановила доставку"; }
no_leaks

# 10. Адрес снаружи не отвечает: страницы выложены, код 1 с понятным текстом
reset_blogs; STUB_CURL=fail deliver
[[ $rc -eq 1 && -s "$B/sites/kuhni/index.html" ]] && grep -q 'адрес не отвечает' "$T/out" || fail "сбой проверки снаружи не замечен"
no_leaks

# 11. Блог перестал быть готовым между выгрузками (echo-ctl blog-articles код 3): не выкладываем, не ошибка, лишнее снимаем.
# Память о сборке здесь убирается, чтобы блог встал в очередь: неизменный доставка пропускает (раздел 15).
# Сбой echo-ctl и обрыв канала: ошибка (код 1), прежний блог остается
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; [[ $rc -eq 0 ]] || fail "доставка перед проверкой «блог не готов»"
mkexport "$EXPORT" "$(ready)" "disabled:vtoroj:blog.vtoroj.ru"
rm "$B/.sources/kuhni"; STUB_CTL_RC=3 deliver; [[ $rc -eq 0 ]] && grep -q 'тексты не готовы на сервере 1' "$T/out" && [[ -L "$B/hosts/blog.kuhni.ru" ]] || { cat "$T/out"; fail "код 3: нет сообщения или блог снят"; }
no_leaks
mkexport "$EXPORT" "$(ready kuhni2 blog.kuhni2.ru)"; deliver
[[ $rc -eq 0 ]] && grep -q 'выгрузка текстов на сервере не готова' "$T/out" && [[ ! -e "$B/hosts/blog.kuhni.ru" && ! -e "$B/sites/kuhni" ]] || { cat "$T/out"; fail "нет выгрузки клиента: нет сообщения или лишнее не снято"; }
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver
rm "$B/.sources/kuhni"; STUB_CTL_RC=1 deliver; [[ $rc -eq 1 && -s "$B/sites/kuhni/primer-stati/index.html" ]] && grep -q 'статьи с сервера не получены' "$T/out" || { cat "$T/out"; fail "сбой echo-ctl принят за порядок"; }
STUB_SSH_DOWN=1 deliver; [[ $rc -eq 1 && -s "$B/sites/kuhni/primer-stati/index.html" ]] || fail "обрыв чтения статей принят за порядок"
no_leaks

# 12. Выгрузка текстов не той схемы или чужого клиента: генератор останавливается, ничего не выложено
reset_blogs; mkexport "$EXPORT" "$(ready)"
python3 -I -c "import json;d=json.load(open('$ARTS_DIR/kuhni.json'));d['client_id']='chuzhoj';json.dump(d,open('$ARTS_DIR/kuhni.json','w'))"
deliver; [[ $rc -ne 0 && ! -e "$B/sites/kuhni" ]] && grep -q 'генератор остановился' "$T/out" || { cat "$T/out"; fail "выгрузка чужого клиента принята"; }
no_leaks
echo 'не JSON' > "$ARTS_DIR/kuhni.json"; deliver
[[ $rc -ne 0 && ! -e "$B/sites/kuhni" ]] || fail "не JSON принят"
mkarts kuhni "primer-stati:$sha"

# 13. Рабочий каталог не создается: отказ без записи куда попало
reset_blogs
mkdir -p "$T/nomk"; printf '#!/usr/bin/env bash\nexit 1\n' > "$T/nomk/mktemp"; chmod +x "$T/nomk/mktemp"
PATH="$T/nomk:$PATH" deliver; [[ $rc -ne 0 && ! -s "$T/log" ]] || fail "сбой mktemp принят"

# 14а. Имя переходит от одного клиента к другому за один запуск (снятие идет до установки)
for c in stroi tri; do mkarts "$c" "primer-stati:$sha"; done
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver; [[ $rc -eq 0 ]] || fail "доставка перед передачей имени"
mkexport "$EXPORT" "disabled:kuhni:blog.kuhni.ru" "$(ready stroi blog.kuhni.ru)"; deliver
[[ $rc -eq 0 && "$(readlink "$B/hosts/blog.kuhni.ru")" == "../sites/stroi" && ! -e "$B/sites/kuhni" ]] || { cat "$T/out"; fail "имя не перешло к другому клиенту за один запуск (код $rc)"; }

# 14б. Предохранитель: пустая выгрузка не снимает больше половины блогов сама, ручной запуск снимает
reset_blogs; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru)" "$(ready stroi blog.stroi.kuhni.ru)" "$(ready tri blog.tri.kuhni.ru)"; deliver
[[ $rc -eq 0 && "$(find "$B/hosts" -type l | wc -l)" == 3 ]] || { cat "$T/out"; fail "три блога не выложены"; }
mkexport "$EXPORT"; deliver
[[ $rc -eq 0 && "$(find "$B/hosts" -type l | wc -l)" == 3 ]] && grep -q 'отложено: снятие больше половины' "$T/out" || { cat "$T/out"; fail "предохранитель не сработал"; }
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru)"; deliver   # два из трех: тоже больше половины
[[ "$(find "$B/hosts" -type l | wc -l)" == 3 ]] || fail "предохранитель пропустил снятие двух из трех"
BLOG_RECONCILE_FORCE=1 deliver
[[ $rc -eq 0 && "$(find "$B/hosts" -type l | wc -l)" == 1 && -L "$B/hosts/blog.kuhni.ru" ]] || { cat "$T/out"; fail "ручной запуск не снял лишнее"; }
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru)" "$(ready stroi blog.stroi.kuhni.ru)"; deliver   # один из двух снимается сам (меньше трех блогов в метках не считается)
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru)"; deliver
[[ $rc -eq 0 && ! -e "$B/hosts/blog.stroi.kuhni.ru" ]] || fail "снятие одного блога из двух не прошло"

# 14б2. Предохранитель пустых страниц: у большинства блогов сразу не осталось статей (сбой базы или импорта), страницы остаются
reset_blogs; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru)" "$(ready stroi blog.stroi.kuhni.ru)" "$(ready tri blog.tri.kuhni.ru)"; deliver
[[ $rc -eq 0 ]] || fail "три блога не выложены (предохранитель пустых)"
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')" "$(ready stroi blog.stroi.kuhni.ru '{}')" "$(ready tri blog.tri.kuhni.ru)"; deliver
[[ $rc -eq 0 && -s "$B/sites/kuhni/primer-stati/index.html" && -s "$B/sites/stroi/primer-stati/index.html" ]] && grep -q 'отложено пустых 2' "$T/out" || { cat "$T/out"; fail "предохранитель пустых страниц не сработал"; }
no_leaks
BLOG_RECONCILE_FORCE=1 deliver
[[ $rc -eq 0 && ! -e "$B/sites/kuhni/primer-stati" && ! -e "$B/sites/stroi/primer-stati" && -s "$B/sites/tri/primer-stati/index.html" ]] || { cat "$T/out"; fail "ручной запуск не выложил пустые страницы"; }
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')" "$(ready stroi blog.stroi.kuhni.ru)" "$(ready tri blog.tri.kuhni.ru)"; deliver   # один из трех пустеет сам
[[ $rc -eq 0 && -s "$B/sites/stroi/primer-stati/index.html" ]] || fail "один пустой блог из трех задержан зря"

# 15. Доставка приращениями (Issue #634): что собирается заново, а что пропускается
queue() { grep -q "Очередь: собрать $1, без изменений $2\$" "$T/out" || { cat "$T/out"; fail "$3: очередь не «собрать $1, без изменений $2»"; }; no_leaks; }
two() { mkexport "$EXPORT" "$(ready)" "$(ready stroi blog.stroi.kuhni.ru)"; }
reset_blogs; two; deliver; queue 2 0 "первая доставка"; deliver; queue 0 2 "повтор"
# 15а. Сменились тексты одного клиента: собирается он один, правка на месте
mkarts kuhni "primer-stati:$sha:Новый заголовок примера статьи для проверки доставки"; two; : > "$T/log"; deliver; queue 1 1 "правка статьи"
grep -q 'Новый заголовок' "$B/sites/kuhni/primer-stati/index.html" || fail "правка статьи не доехала"
[[ "$(grep -c '^ctl:' "$T/log")" == 1 ]] || fail "тексты неизменного блога запрошены"
mkarts kuhni "primer-stati:$sha"; two; deliver; deliver; queue 0 2 "возврат текста"
# 15б. Сменились настройки блога (ключ IndexNow): собираются все, у кого они сменились
IX_KEY=$IX two; deliver; queue 2 0 "смена настроек"; [[ -f "$B/sites/stroi/$IX.txt" ]] || fail "новый ключ не доехал"; two; deliver
# 15в. Каталог, привязка, метка или память о сборке пропали или чужие: блог собирается заново
rm -rf "$B/sites/kuhni"; deliver; queue 1 1 "нет каталога"; [[ -s "$B/sites/kuhni/index.html" ]] || fail "каталог не восстановлен"
rm "$B/hosts/blog.kuhni.ru"; deliver; queue 1 1 "нет привязки"; [[ -L "$B/hosts/blog.kuhni.ru" ]] || fail "привязка не восстановлена"
rm "$B/.sources/kuhni"; deliver; queue 1 1 "нет памяти о сборке"; grep -q 'клиент 1: без изменений, статей 1' "$T/out" || fail "без памяти архив загружен еще раз"
echo x > "$B/.delivered/kuhni"; deliver; queue 1 1 "чужая метка"; deliver; queue 0 2 "после восстановления"
# 15г. Сменился генератор: пересобираются все; раз в сутки каждый блог собирается, даже если ничего не менялось
R=$T/repo; mkdir -p "$R/scripts" "$R/app"; cp -R "$repo/site" "$R/site"; cp "$here/blog-deliver.sh" "$R/scripts/"
export REPO_ROOT=$R; deliver; queue 0 2 "та же копия генератора"
echo '/* правка */' >> "$R/site/client-assets/blog.css"; deliver; queue 2 0 "смена генератора"; deliver; queue 0 2 "после смены генератора"
export REPO_ROOT=$repo; deliver
now=$(date +%s); seen=0
for h in 0 4 8 12 16 20; do BLOG_NOW=$((now+86400*3+h*3600)) deliver; n=$(sed -nE 's/^Очередь: собрать ([0-9]+),.*/\1/p' "$T/out"); seen=$((seen+n)); done
[[ $seen -ge 2 && $seen -le 4 ]] || fail "за сутки блоги собраны $seen раз вместо одного-двух на каждый"
# 15д. Все файлы, которые читает генератор, входят в отпечаток
python3 -I - "$repo" "$here/blog-deliver.sh" <<'PY' || fail "генератор берет файл, которого нет в отпечатке (GENERATOR в blog-deliver.sh)"
import pathlib, re, sys
root = pathlib.Path(sys.argv[1]).resolve()
listed = re.search(r"^GENERATOR=\(([^)]*)\)", open(sys.argv[2], encoding="utf-8").read(), re.M).group(1).split()
todo, seen = [root / "site/client-blog.mjs"], set()
while todo:
    f = todo.pop()
    if f in seen:
        continue
    seen.add(f)
    todo += [(f.parent / m).resolve() for m in re.findall(r"""(?:from|import)\s*\(?\s*['"](\.[^'"]+)['"]""", f.read_text(encoding="utf-8"))]
missing = [str(f.relative_to(root)) for f in seen if not any(f.is_relative_to(root / one) for one in listed)]
sys.exit("нет в отпечатке: %s" % missing if missing or len(seen) < 5 else 0)
PY
# 15е. Прежний релиз без подписи статей: блог собирается каждый раз, как раньше, архив второй раз не грузится
NO_SIGN=1 two; deliver; queue 2 0 "без подписи"; : > "$T/log"; deliver; queue 2 0 "без подписи, повтор"
grep -q 'cat > ' "$T/log" && fail "без подписи неизменный архив загружен еще раз"
# 15ж. Собрано не все или адрес не ответил: блог не считается готовым и собирается снова, запуск опять красный
reset_blogs; mkarts kuhni "primer-stati:$sha" "slomana:$sha:-"
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"slomana\": \"$sha\"}")"; deliver; deliver
[[ $rc -eq 1 ]] || fail "неисправная статья замолчала на втором запуске"; queue 1 0 "неисправная статья"
reset_blogs; mkarts kuhni "primer-stati:$sha" "vtoraya:$sha"   # вторая статья сменилась между выгрузками: сборка неполная
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru "{\"primer-stati\": \"$sha\", \"vtoraya\": \"$other_sha\"}")"; deliver; deliver; queue 1 0 "пропущенная статья"
reset_blogs; mkarts kuhni "primer-stati:$sha"; deliver; deliver; queue 1 0 "статьи карты нет в текстах"
reset_blogs; mkexport "$EXPORT" "$(ready)"; STUB_CURL=fail deliver; deliver; queue 1 0 "адрес не отвечал"
[[ $rc -eq 0 ]] || fail "повтор после сбоя адреса"; deliver; queue 0 1 "адрес ответил"
# 15з. Срок запуска вышел: начатый блог доделан, остальные отложены с предупреждением, запуск не красный; следующий доделывает
reset_blogs; mkexport "$EXPORT" "$(ready)" "$(ready stroi blog.stroi.kuhni.ru)" "$(ready tri blog.tri.kuhni.ru)"
BLOG_BUDGET=2 STUB_CTL_SLEEP=2 deliver
[[ $rc -eq 0 && "$(find "$B/hosts" -type l | wc -l)" == 1 ]] && grep -q '^::warning::Блогов отложено до следующего запуска: 2 ' "$T/out" && grep -q 'отложено по сроку 2,' "$T/out" || { cat "$T/out"; fail "срок запуска не соблюден (код $rc)"; }
no_leaks; deliver; queue 2 1 "после срока"; [[ $rc -eq 0 && "$(find "$B/hosts" -type l | wc -l)" == 3 ]] || fail "отложенные блоги не доделаны"
# Срок вышел, а опустели почти все: предохранитель считает всю выгрузку, а не пройденную часть
mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')" "$(ready stroi blog.stroi.kuhni.ru '{}')" "$(ready tri blog.tri.kuhni.ru)"
BLOG_BUDGET=0 deliver; deliver; [[ -s "$B/sites/kuhni/primer-stati/index.html" && -s "$B/sites/stroi/primer-stati/index.html" ]] || fail "предохранитель пустых обойден сроком"
# Опустевшие давно блоги плановую пересборку не держат: данные у них прежние
mkarts kuhni; mkarts stroi; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')" "$(ready stroi blog.stroi.kuhni.ru '{}')" "$(ready tri blog.tri.kuhni.ru)"
BLOG_RECONCILE_FORCE=1 deliver; BLOG_NOW=$((now+86400*20)) deliver; queue 3 0 "плановая пересборка"
grep -q 'отложено пустых 0,' "$T/out" || { cat "$T/out"; fail "плановая пересборка пустых блогов задержана"; }
# Но в счет предохранителя они идут: иначе блоги пустели бы понемногу, запуск за запуском
mkarts tri; mkexport "$EXPORT" "$(ready kuhni blog.kuhni.ru '{}')" "$(ready stroi blog.stroi.kuhni.ru '{}')" "$(ready tri blog.tri.kuhni.ru '{}')"
BLOG_NOW=$((now+86400*20)) deliver; queue 1 2 "последний блог опустел"
[[ $rc -eq 0 && -s "$B/sites/tri/primer-stati/index.html" ]] && grep -q 'отложено пустых 1,' "$T/out" || { cat "$T/out"; fail "предохранитель пустых обойден по частям"; }
for c in kuhni stroi tri; do mkarts "$c" "primer-stati:$sha"; done
BLOG_BUDGET=x deliver; [[ $rc -ne 0 ]] || fail "нечисловой срок принят"
# 15и. Новые и измененные блоги идут раньше плановой пересборки
reset_blogs; two; deliver; mkarts stroi "primer-stati:$sha:Свежий заголовок примера статьи для проверки очереди"; two
for _ in 1 2 3 4 5; do
  BLOG_NOW=$((now+86400*9)) deliver; [[ "$(grep -m1 -oE '^клиент [0-9]+' "$T/out")" == 'клиент 2' ]] || { cat "$T/out"; fail "пересборка обогнала измененный блог"; }
  sed -i 's/^[0-9a-f]*/0/' "$B/.sources/stroi"; sed -i -E 's/^([0-9a-f]+) [0-9a-f]+/\1 0/' "$B/.sources/kuhni"
done
mkarts stroi "primer-stati:$sha"
# 15к. Список по многим клиентам: снятие лишнего и план не упираются в предел аргумента ssh; обрезанный список сервер не принимает
reset_blogs; mkexport "$EXPORT" "$(ready)"; deliver
python3 -I - "$EXPORT" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
one = d["items"][0]
d["items"] += [{**one, "client_id": "novyj-klient-s-dlinnym-imenem-%d" % n, "host": "blog.novyj-klient-s-dlinnym-imenem-%d.kuhni.ru" % n, "approved": {}} for n in range(2500)]
json.dump(d, open(sys.argv[1], "w"))
PY
BLOG_BUDGET=0 deliver; [[ $rc -eq 0 ]] && grep -q 'снято: привязок 0, каталогов 0' "$T/out" || { cat "$T/out" | tail -5; fail "2501 блог не принят (код $rc)"; }
queue 2500 1 "2501 блог"
awk "/^REMOTE=/{f=1;next} /^REMOTE_EOF\$/{f=0} f" "$here/blog-deliver.sh" > "$T/remote.sh"
for tail in 'kuhni:blog.kuhni.ru' $'kuhni:blog.kuhni.ru\nkuhni2:blog.ku' $'kuhni:blog.kuhni.ru\nkuhni2:blog.kuhni2.ru\nконец-спи'; do
for act in "reconcile 1 2" "plan 2"; do
  # shellcheck disable=SC2086  # действие и аргументы разбиваются на слова
  { cat "$T/remote.sh"; echo "$tail"; } | bash -s -- "$B" $act > "$T/out" && fail "обрезанный список принят: $act"
  grep -q 'список-не-целиком' "$T/out" && [[ -L "$B/hosts/blog.kuhni.ru" ]] || { cat "$T/out"; fail "обрезанный список: нет отказа или блог снят"; }
done; done

# 14в. Сервер еще не готов (нет каталога блогов), готовых блогов нет: не ошибка
rm -rf "$B"; : > "$T/log"; mkexport "$EXPORT" "disabled:kuhni:blog.kuhni.ru"; deliver
[[ $rc -eq 0 ]] || { cat "$T/out"; fail "пустая выгрузка при неготовом сервере дала ошибку"; }

# 14. Сервер игнорирует SIGPIPE (смена каталога не обрывается закрытым каналом)
grep -q "^trap '' PIPE" "$here/blog-deliver.sh" || fail "в серверной части нет trap '' PIPE"
echo "OK: blog-deliver"
