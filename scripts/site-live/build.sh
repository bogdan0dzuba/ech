#!/usr/bin/env bash
# Сборка страниц echo-ai.tech со статьями блога (site-live, решение 895, часть 5б), задание без секретов.
# Использование: build.sh SITE IN CODE OUT
#   SITE  каталог site/ выкатываемого кода (npm ci уже выполнен): разбор статей и сборка только его кодом
#   IN    вывод fetch.sh (tree/blog/*.md, deployed/blog/*.md, meta)
#         и pages/*.md: текстовые страницы из вершины main (нет каталога: берутся из SITE)
#   CODE  sha кода, под который идет сборка (40 hex)
#   OUT   сюда: site/ (готовые страницы с site-version.txt и blog.list), blog.tar (исходник статей), name, expect,
#         expect-pages (отпечаток текстовых страниц, который был на сайте при чтении; unknown: свежих страниц не было);
#         fallback (одна строка причины), если собран выложенный перечень вместо вершины
# Дерево сверяется с перечнем, решенным сервером (sha1 «blob путь»), каждый файл разбирается site/lib/blog.mjs того же кода.
# Вершина не прошла (разбор, сборка, дерево не то): собирается выложенный перечень под тот же код (страницы не пропадают,
# решение 1001), в журнале ошибка, файл OUT/fallback. Не прошел и он: код 1, сборки нет, страницы на сервере прежние.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
site=${1:?} in=${2:?} code=${3:?} out=${4:?}
fail() { echo "::error::сборка блога echo-ai.tech: $*"; exit 1; }
err() { echo "::error::сборка блога echo-ai.tech: $*"; }
[[ "$code" =~ ^[0-9a-f]{40}$ ]] || fail "неверный sha кода"
# пути абсолютные: сборка идет из каталога site (cd), а BLOG_DIR и SITE_OUT читает build.mjs
site=$(cd "$site" && pwd) && in=$(cd "$in" && pwd) || fail "нет каталога site или вывода fetch.sh"
out=$(realpath -m -- "$out")
meta() { sed -n "s/^$1=//p" "$in/meta" | head -n1; }
manifest=$(meta manifest); live=$(meta live); commit=$(meta commit); decisions=$(meta decisions)
fallback=$(meta fallback); last=$(meta last)
[[ "$manifest" =~ ^[0-9a-f]{40}$ && ( "$live" == none || "$live" =~ ^[0-9a-f]{40}$ ) ]] || fail "meta без перечня"
[[ -z "$commit" || "$commit" =~ ^[0-9a-f]{40}$ ]] && [[ "$decisions" =~ ^[0-9a-f]{40}$ ]] || fail "meta без коммита или решений"
[[ "$fallback" =~ ^[0-9a-f]{40}$ && ( -z "$last" || "$last" =~ ^[0-9a-f]{40}$ ) ]] || fail "meta без запасного перечня"

# Текстовые страницы: свежие из main, если код их разбирает. Не разобрал: под новый код или при страницах не под текущий
# релиз собираются тексты самого кода (иначе сайт остался бы без статей), а страницы на своем месте не трогаются.
pages=$site/pages
if [[ -d "$in/pages" ]]; then
  rc=0; node "$here/check-pages.mjs" "$site" "$in/pages" || rc=$?
  case "$rc" in
    0) pages=$in/pages ;;
    2) echo "::notice::код $code текстовых страниц еще не знает: они выйдут после выката" ;;
    *) [[ "$code" != "$(meta code)" || "$(meta match)" != yes ]] || fail "текстовые страницы из main не разобраны: страницы на сайте остаются прежними"
       pagesbad=1; err "текстовые страницы из main не разобраны, собраны тексты кода $code: исправьте файл в site/pages" ;;
  esac
fi
# отпечаток свежих страниц пишется и тогда, когда код их еще не знает: иначе каждый круг собирал бы сайт заново
if [[ -d "$in/pages" && "${pagesbad:-0}" == 0 ]]; then phash=$(meta pages); else phash=$(bash "$here/pages-hash.sh" "$site/pages"); fi
[[ "$phash" == none || "$phash" =~ ^[0-9a-f]{40}$ ]] || fail "meta без отпечатка текстовых страниц"

pexpect=unknown; [[ ! -d "$in/pages" ]] || pexpect=$(meta pages_live)

attempt() {  # attempt КАТАЛОГ_ДЕРЕВА ПЕРЕЧЕНЬ КОММИТ: сборка в $out; 0 готово, 1 нет (причина в журнале)
  local tree=$1 want=$2 cm=$3 got
  rm -rf "$out"; mkdir -p "$out" "$tree/blog"
  # 1. дерево то, что решил сервер: только blog/<slug>.md, перечень совпал
  got=$(python3 -I "$here/blogtree.py" manifest "$tree" "$out/blog.list") || { err "дерево статей не нашего вида"; return 1; }
  [[ "$got" == "$want" ]] || { err "дерево статей не совпало с решением сервера"; return 1; }
  # 2. разбор и правила статей кодом выкатываемого сайта
  node "$here/check-blog.mjs" "$site" "$tree/blog" || { err "статьи не прошли проверку формата (список выше)"; return 1; }
  # 3. сборка
  (cd "$site" && BLOG_DIR="$tree/blog" PAGES_DIR="$pages" SITE_OUT="$out/site" node build.mjs) || { err "сборка сайта не прошла"; return 1; }
  test -s "$out/site/index.html" && test -s "$out/site/404.html" || { err "в сборке нет index.html или 404.html"; return 1; }
  # без данных content/echo-ai/updates build.mjs молча собирает сайт без справочника: 23.12 /obnovleniya/ отдавал 404
  test -s "$out/site/obnovleniya/index.html" || { err "в сборке нет страниц /obnovleniya/: нет данных content/echo-ai/updates"; return 1; }
  rm -f "$out/site/version.txt"   # /version.txt отдает только релиз
  [[ -z "$(find "$out/site" -type l -print -quit)" ]] || { err "в сборке есть симлинки"; return 1; }
  cp "$out/blog.list" "$out/site/blog.list" \
    && printf 'code=%s\nblog=%s\nblog_commit=%s\ndecisions=%s\npages=%s\n' "$code" "$want" "$cm" "$decisions" "$phash" > "$out/site/site-version.txt" \
    || { err "состав сборки не записан"; return 1; }
  # 4. исходник статей для следующих сборок (сервер хранит его рядом со сборками: репозиторий может стать недоступен)
  mkdir -p "$out/src/blog"
  cp -p "$tree"/blog/*.md "$out/src/blog/" 2>/dev/null || true
  tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --format=gnu -cf "$out/blog.tar" -C "$out/src" blog \
    && rm -rf "$out/src" && echo "$code-$want" > "$out/name" && echo "$live" > "$out/expect" && echo "$pexpect" > "$out/expect-pages" \
    || { err "исходник статей не записан"; return 1; }
}

if attempt "$in/tree" "$manifest" "$commit"; then
  echo "сборка блога: $code-$manifest (выложен $live), статей $(wc -l < "$out/blog.list")"
  exit 0
fi
[[ "$manifest" != "$fallback" ]] || fail "выложенный блог не собирается под код $code: страницы остаются прежними, нужен человек"
# вершина негодна: страницы под этот код из выложенного перечня (его файлы уже на сайте и выходят без нового решения);
# прочитанным коммитом остается прежний, чтобы следующий круг проверял историю от последней годной вершины
attempt "$in/deployed" "$fallback" "$last" \
  || fail "ни вершина, ни выложенный блог не собираются под код $code: страницы остаются прежними, нужен человек"
echo "вершина echo-ai-blog не прошла проверку: собран выложенный перечень $fallback" > "$out/fallback"
echo "::error::блог echo-ai.tech: вершина репозитория статей не прошла проверку (причина выше), собран выложенный перечень $fallback под код $code; новые статьи не выйдут до исправления файла"
echo "сборка блога: $code-$fallback (запасная, выложен $live), статей $(wc -l < "$out/blog.list")"
