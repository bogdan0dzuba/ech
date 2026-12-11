#!/usr/bin/env bash
# Импорт статей разрешен только из релиза, равного вершине main (решение 65, 66). Использование:
#   ops/check-import-release.sh REL [TIP]   REL: sha текущего релиза сервера; TIP: вершина main (по умолчанию git ls-remote)
# Код 0: равны. Код 1: не равны или sha неверный. Релиз можно собрать из любой ветки, а откат делает текущим прежний релиз.
set -Eeuo pipefail
rel=${1:-}; tip=${2:-}
[[ "$rel" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::sha релиза должен быть 40 hex"; exit 1; }
if [[ -z "$tip" ]]; then
  tip=$(git ls-remote "https://github.com/${GITHUB_REPOSITORY:?}.git" refs/heads/main | cut -f1)
fi
[[ "$tip" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::не удалось узнать вершину main"; exit 1; }
[[ "$rel" == "$tip" ]] || { echo "::error::текущий релиз сервера ($rel) не равен вершине main ($tip): импорт отклонен (после отката или выката не из main). Сначала выкатить вершину main"; exit 1; }
