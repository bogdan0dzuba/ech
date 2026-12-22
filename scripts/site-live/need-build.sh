#!/usr/bin/env bash
# Нужна ли сборка блога echo-ai.tech в site-blog-sync.yml (решение 895, часть 5б). Вход: meta из fetch.sh.
# Сборка не нужна, только если страницы уже «код текущего релиза + тот же перечень» (match=yes у site-live-status и
# перечень дерева равен выложенному) и текстовые страницы (site/pages) те же, что в main: тогда страницы те же. Одобрение удержанного файла, снятие статьи, новая наша
# публикация меняют перечень дерева; выкат или откат меняют код (match=no). В GITHUB_OUTPUT: go=true|false, code=<sha>.
set -euo pipefail
m=${1:?нужен файл meta}
get() { sed -n "s/^$1=//p" "$m" | head -n1; }
code=$(get code) manifest=$(get manifest) live=$(get live) match=$(get match) pages=$(get pages) pages_live=$(get pages_live)
[[ "$code" =~ ^[0-9a-f]{40}$ && "$manifest" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::meta без кода или перечня"; exit 1; }
out=${GITHUB_OUTPUT:-/dev/stdout}
echo "code=$code" >> "$out"
if [[ "$match" == yes && "$manifest" == "$live" && "$pages" == "$pages_live" ]]; then
  echo "go=false" >> "$out"
  echo "блог echo-ai.tech: страницы уже под код $code и перечень $live, сборка не нужна"
else
  echo "go=true" >> "$out"
  echo "блог echo-ai.tech: нужна сборка $code-$manifest (выложен $live, страницы под текущий код: $match, текстовые страницы ${pages:-своего кода}, на сайте ${pages_live:-нет отпечатка})"
fi
