#!/usr/bin/env bash
# Дерево статей блога echo-ai.tech для сборки (решение 895, часть 5б; docs/SITE-REPO-ISOLATION.md, раздел 3).
# Задание с ключами (окружение production): читает вершину main закрытого echo-ai-blog ключом только на чтение, получает от
# сервера решение по каждому файлу (echo-ctl site-blog-decide: только пути и blob SHA) и собирает дерево blog/*.md, где
# удержанное заменено версией из выложенного блога. Текст статей здесь не разбирается: это делает задание сборки без секретов.
# Использование: fetch.sh OUT
# Текстовые страницы сайта (site/pages) из вершины main кладутся рядом: PAGES_SRC (каталог, пусто: страницы своего кода).
# Окружение: SSH_OPTS (хост echo в ~/.ssh/config), BLOG_REPO (владелец/имя), BLOG_GIT_SSH (команда ssh с ключом чтения;
# пусто: ключа нет), BLOG_FREEZE=1 (стоп-кран: только выложенное), BLOG_KEY_DIR (каталог key-write.sh: разбор отказа ключа), тестовые подмены SSH_BIN, BLOG_URL (адрес клона вместо git@github.com:BLOG_REPO.git).
# В OUT: tree/blog/*.md (дерево сборки), deployed/blog/*.md (выложенный блог, запасное дерево), meta (строки key=value),
# pages/*.md (текстовые страницы), в meta pages= (их отпечаток) и pages_live= (отпечаток выложенных);
# в meta удержанное только числами по видам (пути не попадают в публичный журнал и артефакт).
# Репозиторий не читается (ключа нет, отозван, GitHub недоступен) или история переписана (вершина не потомок последнего
# прочитанного коммита): дерево строится из выложенного блога, решение сервера то же (mode=deployed), выкат не стоит.
# Коды: 0 дерево готово; 2 на сервере нет части 5а (прежний echo-ctl): блог не собирается; 1 сбой (нет связи с сервером, неверный ответ): сборка блога пропускается, страницы остаются прежними.
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
out=${1:?нужен каталог}
SSH_BIN=${SSH_BIN:-ssh}
read -r -a SSH_ARGS <<< "${SSH_OPTS:-}"
CTL='sudo -n /opt/echo/bin/echo-ctl'
BT=(python3 -I "$here/blogtree.py")
remote() { "$SSH_BIN" "${SSH_ARGS[@]}" echo "$1"; }
fail() { echo "::error::блог echo-ai.tech: $*"; exit 1; }
warn() { echo "::warning::блог echo-ai.tech: $*"; }

rm -rf "$out"; mkdir -p "$out/tree" "$out/deployed"
w=$out/.work; mkdir -p "$w"

# 1. Что выложено и какой релиз текущий
rc=0; st=$(remote "$CTL site-live-status" 2>"$w/status.err") || rc=$?
if (( rc != 0 )); then
  # прежний echo-ctl (до системного обновления с частью 5а) не знает команду и перечисляет известные
  if grep -q 'команды:' "$w/status.err" && ! grep -q 'site-live-status' "$w/status.err"; then
    echo "::notice::блог echo-ai.tech: на сервере нет части 5а (echo-ctl без site-live-status, нужно системное обновление): блог не собирается"
    exit 2
  fi
  fail "нет ответа site-live-status (код $rc)"
fi
live=$(sed -n 's/^blog=//p' <<< "$st" | head -n1); code=$(sed -n 's/^current=//p' <<< "$st" | head -n1)
match=$(sed -n 's/^match=//p' <<< "$st" | head -n1)
[[ "$live" == none || "$live" =~ ^[0-9a-f]{40}$ ]] || fail "неверный ответ site-live-status"
[[ "$code" =~ ^[0-9a-f]{40}$ ]] || fail "на сервере нет текущего релиза"
[[ "$match" == yes || "$match" == no ]] || fail "неверный ответ site-live-status"

# 2. Исходник выложенного блога и последний прочитанный коммит (из состава выложенной сборки)
last=""
if [[ "$live" != none ]]; then
  remote "cat /opt/echo/site-builds/blog/$live.tar" > "$w/deployed.tar" || fail "нет исходника выложенного блога $live"
  "${BT[@]}" extract "$w/deployed.tar" "$out/deployed" > "$w/deployed.list" || fail "исходник выложенного блога не нашего вида"
  [[ "$(sha1sum < "$w/deployed.list" | cut -c1-40)" == "$live" ]] || fail "исходник выложенного блога не совпал с перечнем $live"
  # последний прочитанный коммит: из самой новой сборки с этим перечнем, а не из страниц site-live (после отката
  # без сборки под код релиза site-live смотрит на сайт релиза без site-version.txt, и проверка истории пропала бы)
  last=$(remote "d=\$(ls -1dt /opt/echo/site-builds/*-$live 2>/dev/null | head -n1); [ -n \"\$d\" ] && cat \"\$d/site-version.txt\"" \
    | sed -n 's/^blog_commit=//p' | head -n1) || last=""
  [[ -z "$last" || "$last" =~ ^[0-9a-f]{40}$ ]] || last=""
else
  : > "$w/deployed.list"
fi

# 2а. Текстовые страницы: свежие из main и отпечаток тех, что на сайте (docs/REVIEW-TIERS.md, раздел 1в)
pages="" pages_live=""
if [[ -n "${PAGES_SRC:-}" && -d "$PAGES_SRC" ]]; then
  # только обычные файлы .md: ссылка из репозитория не должна попасть в артефакт из задания с ключами
  mkdir "$out/pages"; find "$PAGES_SRC" -mindepth 1 -maxdepth 1 -type f -name '*.md' -exec cp -t "$out/pages" -- {} +
  pages=$(bash "$here/pages-hash.sh" "$out/pages")
  pages_live=$(remote "cat /opt/echo/site-live/site-version.txt 2>/dev/null || true" | sed -n 's/^pages=//p' | head -n1) || pages_live=""
  [[ "$pages_live" == none || "$pages_live" =~ ^[0-9a-f]{40}$ ]] || pages_live=""
fi

# 3. Вершина echo-ai-blog
mode=head head="" gitdir=-
url=${BLOG_URL:-git@github.com:${BLOG_REPO:?}.git}
if [[ "${BLOG_FREEZE:-0}" == 1 ]]; then
  # стоп-кран блога (открытая Issue с меткой blog-freeze): новое не читается, выложенный перечень собирается под текущий код
  mode=deployed; warn "открыта Issue с меткой blog-freeze: репозиторий статей не читается, блог собирается из выложенного"
elif [[ -z "${BLOG_GIT_SSH:-}" && -z "${BLOG_URL:-}" ]]; then
  mode=deployed; warn "ключ чтения ECHO_BLOG_READ_KEY не задан: блог собирается из выложенного"
elif ! GIT_SSH_COMMAND=${BLOG_GIT_SSH:-ssh} git clone --quiet --bare --no-tags --single-branch --branch main "$url" "$w/repo.git" 2>"$w/clone.err"; then
  mode=deployed; warn "репозиторий статей не прочитан: блог собирается из выложенного (тревога: проверьте ключ ECHO_BLOG_READ_KEY и доступ)"
  # разбор отказа ключа только фиксированными словами (тот же, что у ech-content); текст ошибки git не печатается
  if [[ -n "${BLOG_KEY_DIR:-}" && -f "$BLOG_KEY_DIR/key" ]]; then
    bash "$here/../content-repo/key-diagnose.sh" "$BLOG_KEY_DIR/key" "$BLOG_KEY_DIR/known_hosts" "${BLOG_REPO:?}" "$BLOG_KEY_DIR/cleaned" || true
  fi
else
  gitdir=$w/repo.git
  head=$(git --git-dir "$gitdir" rev-parse --verify -q refs/heads/main) || head=""
  [[ "$head" =~ ^[0-9a-f]{40}$ ]] || { mode=deployed; gitdir=-; warn "в репозитории статей нет ветки main"; }
  if [[ "$mode" == head && -n "$last" ]] \
     && ! { git --git-dir "$gitdir" cat-file -e "$last^{commit}" 2>/dev/null && git --git-dir "$gitdir" merge-base --is-ancestor "$last" "$head"; }; then
    mode=deployed; gitdir=-
    echo "::error::блог echo-ai.tech: история main репозитория статей переписана (вершина $head не потомок $last): вся вершина держится, выложенный блог остается; нужен человек"
  fi
fi
if [[ "$mode" == head ]]; then
  "${BT[@]}" ls-tree "$gitdir" "$head" > "$w/head.list" || fail "не прочитано дерево вершины"
  commit=$head
else
  cp "$w/deployed.list" "$w/head.list"
  commit=$last
fi

# 4. Решение сервера по каждому файлу
remote "$CTL site-blog-decide" < "$w/head.list" > "$w/decide.out" || fail "site-blog-decide отказал"
[[ "$(wc -l < "$w/decide.out")" == 2 && "$(head -n1 "$w/decide.out")" == "live=$live" ]] \
  || fail "выложенный блог сменился во время чтения (другая синхронизация): следующий запуск соберет заново"
sed -n 2p "$w/decide.out" > "$w/decision.json"
manifest=$("${BT[@]}" assemble "$w/decision.json" "$gitdir" "$out/deployed" "$out/tree") || fail "дерево по решению сервера не собрано"
python3 -I - "$w/decision.json" "$out" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
# удержанное только числами по видам ([путь, вид, выложенный blob, blob вершины]): журнал и артефакт публичного ech
# видны вошедшим в GitHub, пути неодобренных файлов туда не пишутся (приемка «сломай» PR 1001, Н2)
kinds = [item[1] for item in d["held"]]
with open(sys.argv[2] + "/meta", "a") as f:
    f.write("decisions=%s\nnew_pending=%d\nheld=%d\nheld_new=%d\nheld_edit=%d\nheld_delete=%d\ncapped=%d\n" % (
        d["decisions"], int(d["new_pending"]), len(d["held"]), kinds.count("new"), kinds.count("edit"),
        kinds.count("delete"), int(d.get("pending_capped", 0))))
PY
# запасное дерево сборки: выложенный перечень как есть (если вершина не пройдет разбор в задании сборки, страницы
# собираются из него под тот же код, а не пропадают)
fallback=$(sha1sum < "$w/deployed.list" | cut -c1-40)
{ echo "live=$live"; echo "code=$code"; echo "match=$match"; echo "commit=$commit"; echo "mode=$mode"; echo "manifest=$manifest"
  echo "fallback=$fallback"; echo "last=$last"; echo "pages=$pages"; echo "pages_live=$pages_live"; } >> "$out/meta"
rm -rf "$w"
held=$(sed -n 's/^held=//p' "$out/meta")
capped=$(sed -n 's/^capped=//p' "$out/meta")
(( capped == 0 )) || warn "очередь «Ждет решения»: $capped удержанных файлов не записаны (предел новых строк за круг), запишутся следующими кругами"
if (( held > 0 )); then
  m() { sed -n "s/^$1=//p" "$out/meta"; }
  warn "держится до решения человека в «Ждет решения»: новых $(m held_new), правок $(m held_edit), удалений $(m held_delete) (пути только в админке)"
fi
echo "блог echo-ai.tech: режим $mode, перечень $manifest (выложен $live), удержано $held"
