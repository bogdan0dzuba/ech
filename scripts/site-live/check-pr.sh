#!/usr/bin/env bash
# Проверка PR в репозитории статей echo-ai-blog (решение 895, часть 5б; docs/SITE-REPO-ISOLATION.md, раздел 3).
# Запускает check.yml репозитория статей (шаблон scripts/site-live/echo-ai-blog-check.yml): код проверки и сборщика из
# публичного ech (main), из выгрузки PR ничего не исполняется, файлы статей только читаются из объектов git (не из рабочей копии:
# симлинк в PR не прочитает чужой файл раннера).
# Использование: check-pr.sh PR SITE
#   PR    рабочая копия PR (коммит слияния pull_request, первый родитель это база, fetch-depth: 2)
#   SITE  каталог site/ из ech (npm ci уже выполнен)
# Правила: PR меняет ровно один файл, это blog/<slug>.md (добавление или правка, обычный файл), slug в шапке равен имени
# файла, все статьи вершины разбираются site/lib/blog.mjs. Без правил ветки проверка не обязательна: это сигнал владельцу
# сайта, защита на стороне выкладки (решение сервера по каждому файлу). Код 0 годно, 1 нет (в выводе пути и правила, без текста).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
pr=${1:?нужна рабочая копия PR} site=${2:?нужен каталог site}
fail() { echo "::error::$*"; exit 1; }
NAME_RE='^blog/[a-z0-9]+(-[a-z0-9]+)*\.md$'

head=$(git -C "$pr" rev-parse --verify -q 'HEAD^{commit}') || fail "нет коммита PR"
base=$(git -C "$pr" rev-parse --verify -q 'HEAD^1^{commit}') || fail "нет базы PR (нужен коммит слияния и fetch-depth: 2)"
# вывод -z разбирается по NUL: путь с переводом строки не распадается на «вид» и «путь» (приемка «сломай» PR 1001, Н4)
mapfile -d '' -t changes < <(git -C "$pr" diff --name-status --no-renames -z "$base" "$head")
n=$(( ${#changes[@]} / 2 ))
(( ${#changes[@]} == 2 )) || fail "PR меняет $n файлов, а должен ровно один blog/<slug>.md (README.md, .echo-ai.json и workflow меняются не через PR статьи)"
status=${changes[0]} path=${changes[1]}
[[ "$status" == A || "$status" == M ]] || fail "изменение вида $status: PR статьи только добавляет или правит файл"
[[ "$path" != *[[:cntrl:]]* ]] && LC_ALL=C grep -qxE "$NAME_RE" <<< "$path" \
  || fail "путь не blog/<slug>.md (slug: строчные латинские буквы, цифры, дефисы)"
mode=$(git -C "$pr" ls-tree "$head" -- "$path" | cut -d' ' -f1)
[[ "$mode" == 100644 || "$mode" == 100755 ]] || fail "$path: не обычный файл (ссылка или подмодуль)"

t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
mkdir -p "$t/blog"
# все обычные файлы blog/<slug>.md вершины из объектов git; файлы другого вида в blog/ разбор все равно отклонит
git -C "$pr" ls-tree -r -z "$head" -- blog/ | while IFS= read -r -d '' rec; do
  meta=${rec%%$'\t'*}; p=${rec#*$'\t'}
  [[ "$p" != blog/.gitkeep ]] || continue   # пустой каталог при создании репозитория
  read -r m typ sha <<< "$meta"
  [[ "$typ" == blob && ( "$m" == 100644 || "$m" == 100755 ) ]] || { echo "::error::$p: не обычный файл"; exit 1; }
  [[ "$p" != *[[:cntrl:]]* ]] && LC_ALL=C grep -qxE "$NAME_RE" <<< "$p" || { echo "::error::в blog/ имя не blog/<slug>.md"; exit 1; }
  git -C "$pr" cat-file blob "$sha" > "$t/$p"
done || fail "в каталоге blog/ есть файлы не нашего вида"
node "$here/check-blog.mjs" "$site" "$t/blog" || fail "статья не прошла разбор (список выше)"
echo "PR статьи годен: $status $path"
