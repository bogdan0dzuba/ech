#!/usr/bin/env bash
# Отпечаток текстовых страниц сайта (site/pages/*.md): sha1 перечня «sha1 имя» по порядку имен. Нет каталога: none.
# По нему синхронизация и выкат узнают, что на сайте не те тексты, что в main (docs/SITE-REPO-ISOLATION.md, раздел 3а).
set -euo pipefail
d=${1:?нужен каталог}
[[ -d "$d" ]] || { echo none; exit 0; }
cd "$d"
find . -mindepth 1 -maxdepth 1 -type f -name '*.md' -printf '%f\0' | LC_ALL=C sort -z | xargs -0 -r sha1sum -- | sha1sum | cut -c1-40
