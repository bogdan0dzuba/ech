#!/usr/bin/env bash
# Автовыкат без человека или нет (Issue 728, docs/research/pr-to-deploy-2026-12.md). Вызывает задание verify в deploy.yml
# только при запуске от push в main (не при ручном запуске), после scripts/wait-checks.sh.
# Запуск: scripts/deploy-auto-gate.sh <полный sha>. Нужны gh и GH_TOKEN (contents: read), GITHUB_REPOSITORY, curl.
# Текущий релиз берется из публичного https://echo-ai.tech/version.txt (его пишет сборка, по нему же проверка здоровья).
# Пишет go=true|false в GITHUB_OUTPUT (если задан) и причину в GITHUB_STEP_SUMMARY.
#   go=true:  с текущего релиза коммит только впереди и не меняет миграции и app/requirements.lock;
#   go=false, код 0: уже выкачен этот или более новый коммит, или есть миграции/зависимости (выкат вручную, как раньше);
#   код 1: решить нельзя (нет версии на сайте, сбой API, история расходится, слишком много файлов): выкат вручную.
set -Eeuo pipefail
sha=${1:-}
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::нужен полный sha, получено '$sha'" >&2; exit 1; }
[ -n "${GITHUB_REPOSITORY:-}" ] || { echo "::error::нет GITHUB_REPOSITORY" >&2; exit 1; }
base=${BASE_URL:-https://echo-ai.tech}
# Пути, изменение которых требует человека: миграции базы и зависимости API (новое окружение python).
MANUAL_RE='^(app/migrations/|app/requirements\.lock$)'
# compare отдает не больше 300 файлов: при 300 и больше список может быть неполным
MAX_FILES=300

out() { [ -n "${GITHUB_OUTPUT:-}" ] && echo "go=$1" >> "$GITHUB_OUTPUT"; echo "go=$1"; }
note() { echo "$*"; [ -n "${GITHUB_STEP_SUMMARY:-}" ] && echo "$*" >> "$GITHUB_STEP_SUMMARY"; return 0; }
undecided() { echo "::error::автовыкат $sha не решен: $*. Выкатите вручную (Actions > Выкат, ref = main)" >&2; note "Автовыкат не решен: $*. Нужен ручной выкат."; out false; exit 1; }

prev=""
for i in 1 2 3; do
  prev=$(curl -sS -m 20 "$base/version.txt" 2>/dev/null | tr -d '[:space:]' || true)
  [[ "$prev" =~ ^[0-9a-f]{40}$ ]] && break
  prev=""; [ "$i" -lt 3 ] && sleep "${GATE_DELAY:-5}"
done
[ -n "$prev" ] || undecided "не удалось прочитать текущий релиз $base/version.txt"

if [ "$prev" = "$sha" ]; then note "Автовыкат: $sha уже на сервере."; out false; exit 0; fi

if ! cmp=$(gh api "repos/${GITHUB_REPOSITORY}/compare/${prev}...${sha}" \
    --jq '"\(.status) \(.files // [] | length)", ((.files // [])[].filename)' 2>/dev/null); then
  undecided "не удалось сравнить текущий релиз $prev с $sha"
fi
head_line=$(printf '%s\n' "$cmp" | sed -n 1p)
status=${head_line%% *}
nfiles=${head_line##* }
case "$status" in
  ahead) ;;
  behind|identical) note "Автовыкат: на сервере уже более новый релиз $prev, $sha не выкатывается."; out false; exit 0 ;;
  *) undecided "текущий релиз $prev и $sha: сравнение '$status'" ;;
esac
[[ "$nfiles" =~ ^[0-9]+$ ]] || undecided "неожиданный ответ сравнения"
[ "$nfiles" -lt "$MAX_FILES" ] || undecided "с релиза $prev изменено $nfiles файлов и больше, список неполный"

# без grep -q в конвейере (SIGPIPE при pipefail, docs/CI-SPEED.md): сначала весь список, потом проверка
manual=$(printf '%s\n' "$cmp" | sed -n '2,$p' | grep -E "$MANUAL_RE" || true)
if [ -n "$manual" ]; then
  note "Автовыкат: с релиза $prev изменены миграции или зависимости, нужен ручной выкат (Actions > Выкат, ref = main):"
  note "$(printf '%s\n' "$manual" | sed 's/^/- /')"
  out false; exit 0
fi
note "Автовыкат: $sha после $prev, миграций и смены зависимостей нет."
out true
