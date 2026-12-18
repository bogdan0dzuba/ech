#!/usr/bin/env bash
# Сборка страниц echo-ai.tech со статьями блога (site-live, решение 895, часть 5б), задание без секретов.
# Использование: build.sh SITE IN CODE OUT
#   SITE  каталог site/ выкатываемого кода (npm ci уже выполнен): разбор статей и сборка только его кодом
#   IN    вывод fetch.sh (tree/blog/*.md, meta)
#   CODE  sha кода, под который идет сборка (40 hex)
#   OUT   сюда: site/ (готовые страницы с site-version.txt и blog.list), blog.tar (исходник статей), name, expect
# Дерево сверяется с перечнем, решенным сервером (sha1 «blob путь»), каждый файл разбирается site/lib/blog.mjs того же кода.
# Не прошло: код 1, сборки нет, страницы на сервере остаются прежними (выкат продукта от этого не стоит).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
site=${1:?} in=${2:?} code=${3:?} out=${4:?}
fail() { echo "::error::сборка блога echo-ai.tech: $*"; exit 1; }
[[ "$code" =~ ^[0-9a-f]{40}$ ]] || fail "неверный sha кода"
# пути абсолютные: сборка идет из каталога site (cd), а BLOG_DIR и SITE_OUT читает build.mjs
site=$(cd "$site" && pwd) && in=$(cd "$in" && pwd) || fail "нет каталога site или вывода fetch.sh"
out=$(realpath -m -- "$out")
meta() { sed -n "s/^$1=//p" "$in/meta" | head -n1; }
manifest=$(meta manifest); live=$(meta live); commit=$(meta commit); decisions=$(meta decisions)
[[ "$manifest" =~ ^[0-9a-f]{40}$ && ( "$live" == none || "$live" =~ ^[0-9a-f]{40}$ ) ]] || fail "meta без перечня"
[[ -z "$commit" || "$commit" =~ ^[0-9a-f]{40}$ ]] && [[ "$decisions" =~ ^[0-9a-f]{40}$ ]] || fail "meta без коммита или решений"

rm -rf "$out"; mkdir -p "$out"
# 1. дерево то, что решил сервер: только blog/<slug>.md, перечень совпал
got=$(python3 -I "$here/blogtree.py" manifest "$in/tree" "$out/blog.list") || fail "дерево статей не нашего вида"
[[ "$got" == "$manifest" ]] || fail "дерево статей не совпало с решением сервера"
# 2. разбор и правила статей кодом выкатываемого сайта
node "$here/check-blog.mjs" "$site" "$in/tree/blog" || fail "статьи не прошли проверку формата (список выше): страницы остаются прежними"
# 3. сборка
(cd "$site" && BLOG_DIR="$in/tree/blog" SITE_OUT="$out/site" node build.mjs) || fail "сборка сайта не прошла"
test -s "$out/site/index.html" && test -s "$out/site/404.html" || fail "в сборке нет index.html или 404.html"
rm -f "$out/site/version.txt"   # /version.txt отдает только релиз
[[ -z "$(find "$out/site" -type l -print -quit)" ]] || fail "в сборке есть симлинки"
cp "$out/blog.list" "$out/site/blog.list"
printf 'code=%s\nblog=%s\nblog_commit=%s\ndecisions=%s\n' "$code" "$manifest" "$commit" "$decisions" > "$out/site/site-version.txt"
# 4. исходник статей для следующих сборок (сервер хранит его рядом со сборками: репозиторий может стать недоступен)
mkdir -p "$out/src/blog"
cp -p "$in"/tree/blog/*.md "$out/src/blog/" 2>/dev/null || true
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --format=gnu -cf "$out/blog.tar" -C "$out/src" blog
rm -rf "$out/src"
echo "$code-$manifest" > "$out/name"
echo "$live" > "$out/expect"
echo "сборка блога: $code-$manifest (выложен $live), статей $(wc -l < "$out/blog.list")"
