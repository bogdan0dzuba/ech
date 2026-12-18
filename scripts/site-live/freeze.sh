#!/usr/bin/env bash
# Стоп-кран блога echo-ai.tech (решение 895): открытая Issue с меткой blog-freeze. Для deploy.yml и site-blog-sync.yml.
# Открыта или не удалось проверить (закрыто по умолчанию): в GITHUB_ENV пишется BLOG_FREEZE=1, fetch.sh тогда не читает
# репозиторий статей и собирает выложенный перечень под текущий код (новое не выходит, вышедшее не пропадает).
# Окружение: GH_TOKEN (issues: read), GITHUB_REPOSITORY, GITHUB_ENV. Код 0 всегда, кроме сбоя записи GITHUB_ENV.
set -uo pipefail
n=$(gh api -X GET "repos/$GITHUB_REPOSITORY/issues" -f labels=blog-freeze -f state=open -f per_page=1 --jq length 2>/dev/null)
if [[ "$n" == 0 ]]; then
  echo "стоп-крана блога нет"
elif [[ "$n" =~ ^[0-9]+$ ]]; then
  echo "::warning::открыта Issue с меткой blog-freeze: новые статьи echo-ai.tech не выкладываются, выложенное остается"
  echo "BLOG_FREEZE=1" >> "$GITHUB_ENV" || exit 1
else
  echo "::warning::метка blog-freeze не проверена (ошибка API): как при стоп-кране, новые статьи не выкладываются"
  echo "BLOG_FREEZE=1" >> "$GITHUB_ENV" || exit 1
fi
