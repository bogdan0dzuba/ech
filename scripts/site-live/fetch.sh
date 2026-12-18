#!/usr/bin/env bash
# Дерево статей блога echo-ai.tech для сборки (решение 895, часть 5б; docs/SITE-REPO-ISOLATION.md, раздел 3).
# Задание с ключами (окружение production): читает вершину main закрытого echo-ai-blog ключом только на чтение, получает от
# сервера решение по каждому файлу (echo-ctl site-blog-decide: только пути и blob SHA) и собирает дерево blog/*.md, где
# удержанное заменено версией из выложенного блога. Текст статей здесь не разбирается: это делает задание сборки без секретов.
# Использование: fetch.sh OUT
# Окружение: SSH_OPTS (хост echo в ~/.ssh/config), BLOG_REPO (владелец/имя), BLOG_GIT_SSH (команда ssh с ключом чтения;
# пусто: ключа нет), BLOG_FREEZE=1 (стоп-кран: только выложенное), BLOG_KEY_DIR (каталог key-write.sh: разбор отказа ключа), тестовые подмены SSH_BIN, BLOG_URL (адрес клона вместо git@github.com:BLOG_REPO.git).
# В OUT: tree/blog/*.md (дерево сборки), meta (строки key=value), held.txt (удержанное: «вид путь»).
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
  last=$(remote "cat /opt/echo/site-live/site-version.txt" | sed -n 's/^blog_commit=//p' | head -n1) || last=""
  [[ -z "$last" || "$last" =~ ^[0-9a-f]{40}$ ]] || last=""
else
  : > "$w/deployed.list"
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
with open(sys.argv[2] + "/held.txt", "w") as f:
    for item in d["held"]:   # [путь, вид, выложенный blob, blob вершины]
        f.write("%s %s\n" % (item[1], item[0]))
with open(sys.argv[2] + "/meta", "a") as f:
    f.write("decisions=%s\nnew_pending=%d\nheld=%d\ncapped=%d\n" % (
        d["decisions"], int(d["new_pending"]), len(d["held"]), int(d.get("pending_capped", 0))))
PY
{ echo "live=$live"; echo "code=$code"; echo "match=$match"; echo "commit=$commit"; echo "mode=$mode"; echo "manifest=$manifest"; } >> "$out/meta"
rm -rf "$w" "$out/deployed"
held=$(sed -n 's/^held=//p' "$out/meta")
capped=$(sed -n 's/^capped=//p' "$out/meta")
(( capped == 0 )) || warn "очередь «Ждет решения»: $capped удержанных файлов не записаны (предел новых строк за круг), запишутся следующими кругами"
if (( held > 0 )); then
  # пути статей блога echo-ai.tech публичны после выхода; текста и blob здесь нет
  while read -r kind path; do warn "держится до решения человека ($kind): $path"; done < "$out/held.txt"
fi
echo "блог echo-ai.tech: режим $mode, перечень $manifest (выложен $live), удержано $held"
