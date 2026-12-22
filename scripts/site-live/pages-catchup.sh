#!/usr/bin/env bash
# После выката: на сайте те же текстовые страницы, что в main? Нет (правка вышла, пока шел выкат, или страницы выката без
# сборки site-live): запускает синхронизацию site-blog-sync.yml. Расписание GitHub редкое, ждать его нельзя.
# Использование: pages-catchup.sh PAGES   (свежий site/pages из main). Нужны GH_TOKEN с actions: write, GITHUB_REPOSITORY.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
want=$(bash "$here/pages-hash.sh" "${1:?нужен каталог}")
got=$("${CURL_BIN:-curl}" --fail --silent --max-time 15 "${BASE_URL:-https://echo-ai.tech}/site-version.txt" 2>/dev/null | sed -n 's/^pages=//p' | head -n1) || got=""
if [[ "$got" == "$want" ]]; then echo "текстовые страницы на сайте те же, что в main"; exit 0; fi
echo "::notice::текстовые страницы на сайте (${got:-нет отпечатка}) не те, что в main ($want): запускаю синхронизацию"
"${GH_BIN:-gh}" api -X POST "repos/${GITHUB_REPOSITORY:?}/actions/workflows/site-blog-sync.yml/dispatches" -f ref=main
