#!/usr/bin/env bash
# Ждет сборку страниц echo-ai.tech соседнего задания этого же запуска (deploy.yml: blog-build), чтобы выкат продукта ее не
# ждал до переключения. Использование: wait-build.sh ИМЯ_ЗАДАНИЯ АРТЕФАКТ
# Окружение: GH_TOKEN, GITHUB_REPOSITORY, GITHUB_RUN_ID, GITHUB_OUTPUT; тестовые подмены GH_BIN, LIMIT, DELAY (секунды).
# Пишет ready=true, когда задание закончилось и артефакт есть; иначе ready=false. Код всегда 0: блог выкат не держит.
# Сбой API это не «сборки нет», спрашиваем снова до предела. LIMIT покрывает обычную сборку с большим запасом.
set -Eeuo pipefail
job=${1:?нужно имя задания} artifact=${2:?нужно имя артефакта}
GH_BIN=${GH_BIN:-gh}; LIMIT=${LIMIT:-600}; DELAY=${DELAY:-3}
run="repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
answer() { echo "ready=$1" >> "$GITHUB_OUTPUT"; echo "сборка страниц: $2"; exit 0; }
end=$((SECONDS + LIMIT))
while :; do
  # берем последнюю попытку задания (filter=latest у API по умолчанию); нет ответа или задания: пусто
  state=$("$GH_BIN" api "$run/jobs?per_page=100" 2>/dev/null \
    | JOB="$job" python3 -I -c 'import json, os, sys
jobs = [j for j in json.load(sys.stdin)["jobs"] if j["name"] == os.environ["JOB"]]
print(jobs[0]["status"] if len(jobs) == 1 else "")' 2>/dev/null) || state=""
  if [[ "$state" == completed ]]; then
    count=$("$GH_BIN" api "$run/artifacts?name=$artifact" --jq '[.artifacts[] | select(.expired | not)] | length' 2>/dev/null) || count=""
    [[ "$count" == 0 ]] && answer false "сборки нет (причина в задании «$job»)"
    [[ "$count" =~ ^[1-9][0-9]*$ ]] && answer true "готова"
  fi
  if (( SECONDS >= end )); then
    echo "::warning::блог echo-ai.tech: сборка страниц не готова за $LIMIT с"
    answer false "не дождались"
  fi
  sleep "$DELAY"
done
