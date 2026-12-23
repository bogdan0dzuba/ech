#!/usr/bin/env bash
# Проверка fetch.sh, build.sh, deliver.sh и check-pr.sh (решение 895, часть 5б) без сети: настоящий git-репозиторий статей во временном
# каталоге, «сервер» это каталог $T/opt, ssh и echo-ctl заменены заглушками (решение по файлам: наш blob или одобрение,
# как echo_api.site_blog.decide; саму функцию проверяют app/tests/test_site_blog.py), curl читает site-version.txt с «сервера».
# Нужны git, python3, node и npm ci в site/. Запуск: bash scripts/site-live/test-site-live.sh
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo_root=$(cd "$here/../.." && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
# Скрипты из git могут не иметь бита исполнения. Рабочие процессы запускают их через bash.
python3 -I - "$repo_root" <<'PYTEST'
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
expected = {
    "site-blog-sync.yml": {"freeze", "ssh-setup", "fetch", "need-build", "build", "deliver"},
    "deploy.yml": {"freeze", "ssh-setup", "fetch", "build", "wait-build", "deliver"},
}
for workflow, required in expected.items():
    found = set()
    path = root / ".github" / "workflows" / workflow
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for match in re.finditer(r"(?:tools/)?scripts/site-live/([a-z-]+)\.sh", line):
            if not line[:match.start()].endswith("bash "):
                sys.exit(f"{workflow}:{number}: скрипт site-live должен запускаться через bash")
            found.add(match.group(1))
    if required - found:
        sys.exit(f"{workflow}: нет вызовов {sorted(required - found)}")
PYTEST

# wait-build.sh: ответы API по очереди из $W/jobs.N (последний повторяется), число артефактов в $W/artifacts
W=$T/wait; mkdir -p "$W"
cat > "$W/gh" <<'GH'
#!/usr/bin/env bash
[[ "$2" == repos/o/r/actions/runs/7/* ]] || exit 9
case "$2" in
  */artifacts\?name=site-live) cat "$W/artifacts" ;;
  */jobs*) n=$(($(cat "$W/n") + 1)); [ -f "$W/jobs.$n" ] || n=$((n - 1)); echo "$n" > "$W/n"; grep -v '^сбой$' "$W/jobs.$n" ;;
esac
GH
chmod +x "$W/gh"
waits() {  # waits ОЖИДАЕМО АРТЕФАКТОВ ОТВЕТ...
  local want=$1 k=0 rc=0; echo "$2" > "$W/artifacts"; shift 2
  rm -f "$W"/jobs.* "$W/out"; echo 0 > "$W/n"
  for a in "$@"; do k=$((k + 1)); echo "$a" > "$W/jobs.$k"; done
  W=$W GH_BIN=$W/gh GITHUB_REPOSITORY=o/r GITHUB_RUN_ID=7 GITHUB_OUTPUT=$W/out LIMIT=${LIMIT:-30} DELAY=0.1 \
    bash "$here/wait-build.sh" 'Страницы' site-live > "$W/log" || rc=$?
  [[ "$rc" == 0 && "$(cat "$W/out")" == "ready=$want" ]] || { cat "$W/log" "$W/out"; fail "wait-build: ждали $want при $*"; }
}
j() { printf '{"jobs": [{"name": "Сборка", "status": "completed"}, {"name": "Страницы", "status": "%s"}]}' "$1"; }
waits true 1 "$(j completed)"
waits true 1 "$(j queued)" "$(j in_progress)" "$(j completed)"
waits true 1 сбой '{"jobs": []}' "$(j completed)"          # сбой API и еще не созданное задание: спросить снова
waits false 0 "$(j in_progress)" "$(j completed)"          # задание упало или пропущено: сборки нет
LIMIT=1 waits false 1 "$(j in_progress)"                           # не дождались: старый артефакт за готовый не считается
LIMIT=1 waits false сбой "$(j completed)"
echo "ok: ожидание сборки страниц"

O=$T/opt; mkdir -p "$O/site-builds" "$O/bin" "$T/bin" "$T/state"
CODE=$(printf 'c%.0s' {1..40}); echo "$CODE" > "$T/state/current"
: > "$T/state/ours"; : > "$T/state/approved"

# echo-ctl на «сервере»
cat > "$O/bin/echo-ctl" <<EOF
#!/usr/bin/env bash
set -Eeuo pipefail
S=$T/state; O=$O
# выложенный перечень как у сервера: запись site-live-set (не ссылка: после отката ссылка смотрит на сайт релиза)
live_hash() { cat "\$S/deployed" 2>/dev/null || echo none; }
[[ ! -f \$S/old ]] || { echo "echo-ctl: команды: status | api-install SHA" >&2; exit 1; }
case "\$1" in
  site-live-status)
    n=\$(basename "\$(readlink "\$O/site-live" 2>/dev/null)" 2>/dev/null || true)
    echo "site-live=\${n:-none}"; echo "blog=\$(live_hash)"; echo "current=\$(cat \$S/current)"
    [[ "\$n" == "\$(cat \$S/current)-\$(live_hash)" ]] && echo match=yes || echo match=no ;;
  site-blog-decide)
    h=\$(live_hash); if [[ -f \$S/decide-live ]]; then echo "live=\$(cat \$S/decide-live)"; else echo "live=\$h"; fi
    dl=/dev/null; [[ "\$h" == none ]] || dl=\$S/lists/\$h.list
    cat > "\$S/head.in"
    python3 -I - "\$dl" "\$S/ours" "\$S/approved" "\$S/head.in" <<'PY'
import hashlib, json, re, sys
dep = dict((l.split(" ")[1], l.split(" ")[0]) for l in open(sys.argv[1]).read().splitlines() if l)
ours = set(open(sys.argv[2]).read().split()); appr = set(open(sys.argv[3]).read().split())
head = {}
for line in open(sys.argv[4]).read().splitlines():
    b, p = line.split(" ", 1)
    if re.match(r"^blog/[a-z0-9]+(-[a-z0-9]+)*\.md$", p):
        head[p] = b
tree, held = [], []
for p in sorted(set(head) | set(dep)):
    h, d = head.get(p), dep.get(p)
    if h is not None and (h == d or h in ours or h in appr):
        tree.append([p, h, "head"])
    elif h is not None:
        held.append([p, "new" if d is None else "edit", d or "", h])
        if d is not None:
            tree.append([p, d, "deployed"])
    elif d is not None:
        held.append([p, "delete", d, ""]); tree.append([p, d, "deployed"])
m = "".join("%s %s\n" % (b, p) for p, b, _ in tree)
print(json.dumps({"schema": 1, "tree": tree, "held": held, "manifest": hashlib.sha1(m.encode()).hexdigest(),
                  "deployed": "x", "decisions": hashlib.sha1(("%s%s" % (sorted(ours), sorted(appr))).encode()).hexdigest(),
                  "client": True, "new_pending": len(held)}, separators=(",", ":")))
PY
    ;;
  site-live-set)
    [[ -f \$S/set-rc ]] && exit "\$(cat \$S/set-rc)"
    [[ "\$(live_hash)" == "\$3" ]] || exit 5
    [[ "\${2%-*}" == "\$(cat \$S/current)" ]] || exit 6
    mkdir -p \$S/lists; cp "\$O/site-builds/\$2/blog.list" "\$S/lists/\${2#*-}.list"; echo "\${2#*-}" > \$S/deployed
    ln -sfn "\$O/site-builds/\$2" "\$O/site-live"; echo "site-live=\$2" ;;
  site-live-gc)   # настоящая очистка проверяется в ops/test-echo-ctl-site-live.sh (сценарий 14)
    [[ ! -f \$S/gc-absent ]] || { echo "echo-ctl: команды: status | site-live-set ИМЯ ОЖИДАЕМЫЙ" >&2; exit 1; }
    echo gc >> \$S/gc.calls; echo "site-live-gc: удалено сборок 0, исходников 0, осталось сборок 1" ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$O/bin/echo-ctl"
cat > "$T/bin/ssh" <<EOF
#!/usr/bin/env bash
cmd=\${@: -1}
cmd=\${cmd//sudo -n \/opt\/echo\/bin\/echo-ctl/$O/bin/echo-ctl}
cmd=\${cmd//\/opt\/echo/$O}
echo "\$cmd" | head -c 200 >> "$T/ssh.log"; echo >> "$T/ssh.log"
if [[ "\$cmd" == "bash -s" ]]; then sed "s#/opt/echo#$O#g" | bash; else bash -c "\$cmd"; fi
EOF
cat > "$T/bin/curl" <<EOF
#!/usr/bin/env bash
cat "$O/site-live/site-version.txt"
EOF
chmod +x "$T/bin/ssh" "$T/bin/curl"
export SSH_BIN=$T/bin/ssh CURL_BIN=$T/bin/curl SSH_OPTS="" RETRIES=1 DELAY=0 GITHUB_STEP_SUMMARY=$T/summary

# репозиторий статей
article() {  # article SLUG ЗАГОЛОВОК_СУФФИКС
  printf -- '---\ntitle: "Проверка блога echo-ai.tech: статья для теста %s"\ndescription: "Описание статьи %s"\ndate: "2026-12-01"\nupdated: "2026-12-01"\nslug: "%s"\nstatus: "published"\n---\n\nТекст статьи %s.\n' "$2" "$1" "$1" "$1"
}
R=$T/blog; git init -q -b main "$R"; git -C "$R" config user.email t@t; git -C "$R" config user.name t
mkdir -p "$R/blog"; echo '{}' > "$R/.echo-ai.json"
article pervaya AAAAA > "$R/blog/pervaya.md"; article chuzhaya BBBBB > "$R/blog/chuzhaya.md"
git -C "$R" add -A; git -C "$R" commit -qm one
blob() { git -C "$R" rev-parse "HEAD:$1"; }
blob blog/pervaya.md > "$T/state/ours"
export BLOG_URL=$R
site=$repo_root/site
[[ -d "$site/node_modules" ]] || fail "нет site/node_modules: npm ci в site/"
run_all() {  # fetch, build, deliver; коды в rf rb rd
  rf=0; rb=0; rd=0
  bash "$here/fetch.sh" "$T/in" > "$T/fetch.out" 2>&1 || rf=$?
  (( rf == 0 )) || return 0
  bash "$here/build.sh" "$site" "$T/in" "$CODE" "$T/b" > "$T/build.out" 2>&1 || rb=$?
  (( rb == 0 )) || return 0
  bash "$here/deliver.sh" "$T/b" > "$T/deliver.out" 2>&1 || rd=$?
}
meta() { sed -n "s/^$1=//p" "$T/in/meta"; }

# 1. первый круг: наш файл выходит, чужой держится
run_all
[[ $rf == 0 && $rb == 0 && $rd == 0 ]] || { cat "$T/fetch.out" "$T/build.out" "$T/deliver.out"; fail "1: коды $rf $rb $rd"; }
[[ -f "$O/site-live/blog/pervaya/index.html" && ! -e "$O/site-live/blog/chuzhaya" ]] || fail "1: на сайте не то: $(ls "$O/site-live/blog")"
grep -q 'держится до решения человека в «Ждет решения»: новых 1, правок 0, удалений 0' "$T/fetch.out" || fail "1: удержанное не посчитано"
grep -q 'chuzhaya' "$T/fetch.out" && fail "1: путь удержанного файла в публичном журнале"
grep -rq chuzhaya "$T/in" && fail "1: путь удержанного файла в артефакте"
[[ "$(meta mode)" == head && "$(meta commit)" == "$(git -C "$R" rev-parse HEAD)" && "$(meta live)" == none ]] || fail "1: meta $(cat "$T/in/meta")"
grep -qx "blog_commit=$(git -C "$R" rev-parse HEAD)" "$O/site-live/site-version.txt" || fail "1: site-version без коммита"
[[ ! -e "$O/site-live/version.txt" && -f "$O/site-live/blog.list" ]] || fail "1: version.txt или blog.list"
H1=$(meta manifest); [[ -f "$O/site-builds/blog/$H1.tar" ]] || fail "1: исходник статей не доставлен"

# 2. чужая правка нашей статьи держится: на сайте прежняя версия (из исходника выложенного блога), новый файл одобрен
blob blog/chuzhaya.md > "$T/state/approved"
article pervaya CCCCC > "$R/blog/pervaya.md"; git -C "$R" commit -qam two
run_all
[[ $rf == 0 && $rb == 0 && $rd == 0 ]] || { cat "$T/fetch.out" "$T/build.out" "$T/deliver.out"; fail "2: коды $rf $rb $rd"; }
grep -q 'AAAAA' "$O/site-live/blog/pervaya/index.html" && ! grep -q 'CCCCC' "$O/site-live/blog/pervaya/index.html" || fail "2: чужая правка вышла"
[[ -f "$O/site-live/blog/chuzhaya/index.html" ]] || fail "2: одобренный файл не вышел"
grep -q 'правок 1' "$T/fetch.out" || fail "2: правка не посчитана"
H2=$(meta manifest); [[ "$H2" != "$H1" ]] || fail "2: перечень не сменился"

# 3. ничего не изменилось: тот же перечень, выкладка без изменений (повтор безопасен)
run_all
[[ $rf == 0 && $rd == 0 && "$(meta manifest)" == "$H2" && "$(meta live)" == "$H2" ]] || fail "3: повтор"

# 4. репозиторий не читается: дерево из выложенного блога, коммит прежний
BLOG_URL=$T/net-takogo run_all
[[ $rf == 0 && $rd == 0 && "$(meta mode)" == deployed && "$(meta manifest)" == "$H2" ]] || { cat "$T/fetch.out"; fail "4: rf=$rf mode=$(meta mode)"; }
[[ "$(meta commit)" == "$(git -C "$R" rev-parse HEAD)" ]] || fail "4: коммит потерян"

# 4а. стоп-кран blog-freeze: новая статья в репозитории не читается, выложенный перечень остается
article novaya FFFFF > "$R/blog/novaya.md"; git -C "$R" add -A; git -C "$R" commit -qm three
blob blog/novaya.md >> "$T/state/ours"
BLOG_FREEZE=1 run_all
[[ $rf == 0 && $rd == 0 && "$(meta mode)" == deployed && "$(meta manifest)" == "$H2" ]] || { cat "$T/fetch.out"; fail "4а: freeze mode=$(meta mode)"; }
grep -q 'blog-freeze' "$T/fetch.out" && [[ ! -e "$O/site-live/blog/novaya" ]] || fail "4а: при blog-freeze вышла новая статья"
# сборка с относительными путями (build.mjs читает BLOG_DIR и SITE_OUT из каталога site)
rc=0; (cd "$T" && bash "$here/build.sh" "$site" in "$CODE" brel) > "$T/o" 2>&1 || rc=$?
[[ $rc == 0 && -f "$T/brel/site/index.html" && "$(cat "$T/brel/name")" == "$CODE-$H2" ]] || { cat "$T/o"; fail "4а: относительные пути rc=$rc"; }

# 4б. Д1 приемки PR 1001: одобренная (наша) статья не проходит разбор: страницы из выложенного перечня, не пропадают
article plohaya GGGGG | sed 's/^slug: "plohaya"/slug: "drugaya"/' > "$R/blog/plohaya.md"; git -C "$R" add -A; git -C "$R" commit -qm bad
blob blog/plohaya.md >> "$T/state/ours"
run_all
[[ $rf == 0 && $rb == 0 && $rd == 0 && -f "$T/b/fallback" ]] || { cat "$T/build.out"; fail "4б: коды $rf $rb $rd"; }
[[ "$(basename "$(readlink "$O/site-live")")" == "$CODE-$H2" && ! -e "$O/site-live/blog/novaya" ]] || fail "4б: страницы не из выложенного"
grep -q 'slug в шапке не равен имени файла' "$T/build.out" && grep -q 'собран выложенный перечень' "$T/build.out" || fail "4б: нет причины"
# проверка истории идет от последней годной вершины: прочитанным коммитом осталась прежняя
# (сборка CODE-H2 уже на сервере и не перезаписывается, поэтому смотрим собранную, а не выложенную; приемка «сломай» PR 1001)
[[ -n "$(meta last)" && "$(meta last)" != "$(meta commit)" ]] || fail "4б: сценарий без нового коммита"
grep -qx "blog_commit=$(meta last)" "$T/b/site/site-version.txt" || fail "4б: коммит сдвинулся"
git -C "$R" rm -q blog/plohaya.md blog/novaya.md; git -C "$R" commit -qm fix
# Ж1 приемки PR 1001: после отката ссылка на сайт релиза без site-version.txt, а прочитанный коммит берется из сборки
mkdir -p "$O/relsite"; ln -sfn "$O/relsite" "$O/site-live"
bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1 || { cat "$T/o"; fail "Ж1: fetch"; }
[[ -n "$(meta last)" && "$(meta match)" == no && "$(meta manifest)" == "$H2" ]] || { cat "$T/in/meta"; fail "Ж1: прочитанный коммит потерян"; }
ln -sfn "$O/site-builds/$CODE-$H2" "$O/site-live"

# 5. история переписана (вершина не потомок прочитанного коммита): вся вершина держится, ошибка в журнале
git -C "$R" checkout -q --orphan new; git -C "$R" rm -rqf .; mkdir -p "$R/blog"
article vzlom DDDDD > "$R/blog/vzlom.md"; blob_v=$(git -C "$R" hash-object blog/vzlom.md); echo "$blob_v" >> "$T/state/approved"
git -C "$R" add -A; git -C "$R" commit -qm evil; git -C "$R" branch -qM new main
run_all
[[ $rf == 0 && "$(meta mode)" == deployed && "$(meta manifest)" == "$H2" ]] || { cat "$T/fetch.out"; fail "5: mode=$(meta mode)"; }
grep -q 'история main репозитория статей переписана' "$T/fetch.out" || fail "5: нет ошибки о переписанной истории"
[[ ! -e "$O/site-live/blog/vzlom" ]] || fail "5: статья из переписанной истории вышла"

# 6. сборка отвергает файл, чей slug не равен имени, и дерево, не совпавшее с решением сервера
mkdir -p "$T/bad/tree/blog"; article drugoj EEEEE > "$T/bad/tree/blog/imya.md"
h=$(python3 -I "$here/blogtree.py" manifest "$T/bad/tree" "$T/bad.list")
EMPTY=$(printf '' | sha1sum | cut -c1-40)
# запасной перечень (выложенный) не совпал с деревом deployed: сборки нет, код 1
printf 'live=none\ncommit=\ndecisions=%s\nmanifest=%s\nfallback=%s\nlast=\n' "$H1" "$h" "$H1" > "$T/bad/meta"
rc=0; bash "$here/build.sh" "$site" "$T/bad" "$CODE" "$T/bb" > "$T/o" 2>&1 || rc=$?
[[ $rc == 1 ]] && grep -q 'slug в шапке не равен имени файла' "$T/o" || { cat "$T/o"; fail "6: slug не по имени принят"; }
# Д1 приемки PR 1001: вершина негодна, выложенный (здесь пустой) перечень собирается под тот же код
printf 'live=none\ncommit=\ndecisions=%s\nmanifest=%s\nfallback=%s\nlast=\n' "$H1" "$h" "$EMPTY" > "$T/bad/meta"
rc=0; bash "$here/build.sh" "$site" "$T/bad" "$CODE" "$T/bb" > "$T/o" 2>&1 || rc=$?
[[ $rc == 0 && -f "$T/bb/fallback" && "$(cat "$T/bb/name")" == "$CODE-$EMPTY" && ! -s "$T/bb/blog.list" ]] \
  && grep -q 'собран выложенный перечень' "$T/o" || { cat "$T/o"; fail "6: нет запасной сборки"; }
printf 'live=none\ncommit=\ndecisions=%s\nmanifest=%s\nfallback=%s\nlast=\n' "$H1" "$H1" "$H1" > "$T/bad/meta"
rc=0; bash "$here/build.sh" "$site" "$T/bad" "$CODE" "$T/bb" > "$T/o" 2>&1 || rc=$?
[[ $rc == 1 ]] && grep -q 'не совпало с решением сервера' "$T/o" || fail "6: чужое дерево принято"
ln -s /etc/passwd "$T/bad/tree/blog/ssylka.md"
rc=0; python3 -I "$here/blogtree.py" manifest "$T/bad/tree" "$T/x" >/dev/null 2>&1 || rc=$?; [[ $rc == 1 ]] || fail "6: симлинк в дереве принят"

# 7. выкладка: сервер отказал известной причиной (код 5): код 3, не сбой
echo 5 > "$T/state/set-rc"
rc=0; bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1 || rc=$?
[[ $rc == 3 ]] && grep -q 'другой запуск уже выложил блог' "$T/o" || { cat "$T/o"; fail "7: rc=$rc"; }
echo 1 > "$T/state/set-rc"; rc=0; bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1 || rc=$?; [[ $rc == 1 ]] || fail "7: сбой принят: rc=$rc"
rm -f "$T/state/set-rc"

# 7а. две выкладки одной сборки одновременно (выкат и синхронизация, приемка «сломай» PR 1001, С2): у каждой свой
# временный каталог, итог полный, временных не остается, чужой временный (старое имя) не мешает
echo 5 > "$T/state/set-rc"
nfiles=$(find "$T/b/site" -type f | wc -l)
for i in 1 2 3 4 5; do
  rm -rf "$T/b2"; cp -R "$T/b" "$T/b2"; n2="$CODE-$(printf '%040d' "$i")"; echo "$n2" > "$T/b2/name"
  mkdir -p "$O/site-builds/$n2.tmp"
  r1=0; r2=0
  bash "$here/deliver.sh" "$T/b2" > "$T/o1" 2>&1 & p1=$!
  bash "$here/deliver.sh" "$T/b2" > "$T/o2" 2>&1 & p2=$!
  wait "$p1" || r1=$?; wait "$p2" || r2=$?
  [[ $r1 == 3 && $r2 == 3 ]] || { cat "$T/o1" "$T/o2"; fail "7а: коды $r1 $r2"; }
  [[ "$(find "$O/site-builds/$n2" -type f | wc -l)" == "$nfiles" ]] || fail "7а: сборка $n2 неполная"
  ls -d "$O/site-builds/$n2".tmp.* >/dev/null 2>&1 && fail "7а: остался временный каталог"
  ls "$O/site-builds/blog/"*.tar.tmp.* >/dev/null 2>&1 && fail "7а: остался временный исходник"
  rmdir "$O/site-builds/$n2.tmp"; rm -rf "${O:?}/site-builds/$n2"
done
rm -f "$T/state/set-rc"

# 7б. очистка делает сервер (site-live-gc под блокировкой выкладки); сервер без команды: пропуск с пометкой, не сбой
[[ -s "$T/state/gc.calls" ]] || fail "7б: очистка на сервере не вызвана"
touch "$T/state/gc-absent"; rc=0; bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1 || rc=$?; rm -f "$T/state/gc-absent"
[[ $rc == 0 ]] && grep -q 'нет echo-ctl site-live-gc' "$T/o" || { cat "$T/o"; fail "7б: rc=$rc"; }

# 8. очистка: выложенная сборка и ее исходник остаются
live=$(basename "$(readlink "$O/site-live")")
[[ -d "$O/site-builds/$live" && -f "$O/site-builds/blog/${live#*-}.tar" ]] || fail "8: выложенное удалено очисткой"

# 8а. выложенный перечень сменился между status и decide (другая синхронизация выложила): сбой, а не сборка по чужому
# решению (приемка «сломай» PR 1001, Н3)
printf '%040d\n' 7 > "$T/state/decide-live"
rc=0; bash "$here/fetch.sh" "$T/in9" > "$T/o" 2>&1 || rc=$?
rm -f "$T/state/decide-live"
[[ $rc == 1 ]] && grep -q 'выложенный блог сменился во время чтения' "$T/o" || { cat "$T/o"; fail "8а: rc=$rc"; }
# 9. исходник выложенного блога не совпал с перечнем: сбой, а не сборка из чужого
printf 'x' >> "$O/site-builds/blog/${live#*-}.tar"
tar_bad=$O/site-builds/blog/${live#*-}.tar; python3 - "$tar_bad" <<'PY'
import sys, tarfile, io
p = sys.argv[1]
with tarfile.open(p, "w") as tf:
    data = b"---\ntitle: x\n---\n"
    ti = tarfile.TarInfo("blog/pervaya.md"); ti.size = len(data); tf.addfile(ti, io.BytesIO(data))
PY
rc=0; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1 || rc=$?
[[ $rc == 1 ]] && grep -q 'не совпал с перечнем' "$T/o" || { cat "$T/o"; fail "9: подмененный исходник принят (rc=$rc)"; }

# 9а. сервер без части 5а (прежний echo-ctl): код 2, не сбой; need-build.sh: сборка только при смене кода или перечня
touch "$T/state/old"; rc=0; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1 || rc=$?; rm -f "$T/state/old"
[[ $rc == 2 ]] && grep -q 'нет части 5а' "$T/o" || { cat "$T/o"; fail "9а: прежний echo-ctl rc=$rc"; }
nb() {  # nb MATCH MANIFEST LIVE -> go
  printf 'code=%s\nmanifest=%s\nlive=%s\nmatch=%s\n' "$CODE" "$2" "$3" "$1" > "$T/m"
  : > "$T/go"; GITHUB_OUTPUT=$T/go bash "$here/need-build.sh" "$T/m" >/dev/null; sed -n 's/^go=//p' "$T/go"
}
[[ "$(nb yes "$H1" "$H1")" == false && "$(nb no "$H1" "$H1")" == true && "$(nb yes "$H2" "$H1")" == true \
   && "$(nb no "$H1" none)" == true ]] || fail "9а: need-build"

# 9б. assemble: выложенная копия файла не совпала с blob решения (перечень решения при этом согласован с подменой): отказ
A=$T/asm; rm -rf "$A"; mkdir -p "$A/dep/blog"; article pervaya ZZZZZ > "$A/dep/blog/pervaya.md"
python3 -I - "$A" <<'PY'
import hashlib, json, sys
a = sys.argv[1]
sha = "0" * 40   # не blob выложенной копии
m = "%s %s\n" % (sha, "blog/pervaya.md")
json.dump({"schema": 1, "tree": [["blog/pervaya.md", sha, "deployed"]], "held": [],
           "manifest": hashlib.sha1(m.encode()).hexdigest()}, open(a + "/dec.json", "w"))
PY
rc=0; python3 -I "$here/blogtree.py" assemble "$A/dec.json" - "$A/dep" "$A/out" > "$T/o" 2>&1 || rc=$?
[[ $rc == 1 ]] && grep -q 'blob_mismatch' "$T/o" || { cat "$T/o"; fail "9б: подмена выложенной копии принята, rc=$rc"; }

# 10. проверка PR репозитория статей (check-pr.sh): ровно один blog/<slug>.md, разбор кодом сайта
P=$T/pr; git init -q -b main "$P"; git -C "$P" config user.email t@t; git -C "$P" config user.name t
mkdir -p "$P/blog"; article odin AAAAA > "$P/blog/odin.md"; echo '{}' > "$P/.echo-ai.json"; : > "$P/blog/.gitkeep"
git -C "$P" add -A; git -C "$P" commit -qm base
pr_case() {  # pr_case ОЖИДАЕМЫЙ_КОД ИМЯ ДЕЙСТВИЕ...: ветка от main с изменением, коммит слияния, проверка
  local want=$1 name=$2; shift 2
  git -C "$P" checkout -q -B "$name" main; (cd "$P" && eval "$*"); git -C "$P" add -A; git -C "$P" commit -qm "$name"
  git -C "$P" checkout -q --detach main; git -C "$P" merge -q --no-ff --no-edit "$name"
  local rc=0; bash "$here/check-pr.sh" "$P" "$site" > "$T/o" 2>&1 || rc=$?
  git -C "$P" checkout -q main
  [[ $rc == "$want" ]] || { cat "$T/o"; fail "10 $name: код $rc, ждали $want"; }
}
pr_case 0 new 'article dva BBBBB > blog/dva.md'
pr_case 0 edit 'article odin CCCCC > blog/odin.md'
pr_case 1 two 'article dva BBBBB > blog/dva.md; article tri BBBBB > blog/tri.md'
pr_case 1 cfg 'article dva BBBBB > blog/dva.md; echo "{\"x\":1}" > .echo-ai.json'
pr_case 1 del 'git rm -q blog/odin.md'
grep -q 'изменение вида D' "$T/o" || { cat "$T/o"; fail "10 del: причина"; }
pr_case 1 slug 'article drugoj BBBBB > blog/dva.md'
pr_case 1 name 'article Dva BBBBB > blog/Dva.md'
pr_case 1 link 'ln -s /etc/passwd blog/dva.md'
grep -q 'не обычный файл (ссылка или подмодуль)' "$T/o" || { cat "$T/o"; fail "10 link: причина"; }
# путь с переводом строки: одна из строк похожа на blog/<slug>.md (приемка «сломай» PR 1001, Н4)
pr_case 1 newline 'd=$(printf "blog/x\nblog"); mkdir -p "$d"; article dva BBBBB > "$d/dva.md"'
grep -q 'путь не blog/<slug>.md' "$T/o" || { cat "$T/o"; fail "10 newline: причина"; }
pr_case 1 nested 'mkdir -p blog/x && article dva BBBBB > blog/x/dva.md'
grep -q 'не blog/<slug>.md' "$T/o" || { cat "$T/o"; fail "10 nested: причина"; }

# 11. текстовые страницы (site/pages, REVIEW-TIERS §1в): правка выходит под тем же кодом и теми же статьями
tar_ok() { rm -rf "$O/site-builds" "$O/site-live" "$T/state/deployed" "$T/state/lists"; mkdir -p "$O/site-builds"; }
tar_ok; export PAGES_SRC=$T/pages; mkdir -p "$PAGES_SRC"
page() {  # page ИМЯ ТЕКСТ
  printf -- '---\ntitle: "Проверка текстовой страницы сайта echo-ai.tech: тест"\ndescription: "Описание текстовой страницы для проверки быстрого пути, не меньше семидесяти знаков."\nheading: "Проверка"\nshort: "Проверка"\nupdated: 2026-12-22\n---\n%s\n' "$2" > "$PAGES_SRC/$1.md"
}
go() { : > "$T/go"; GITHUB_OUTPUT=$T/go bash "$here/need-build.sh" "$T/in/meta" >/dev/null; sed -n 's/^go=//p' "$T/go"; }
live_pages() { sed -n 's/^pages=//p' "$O/site-live/site-version.txt"; }
page raz ODIN; page dva DVA
run_all; [[ $rf == 0 && $rb == 0 && $rd == 0 ]] || { cat "$T/fetch.out" "$T/build.out" "$T/deliver.out"; fail "11: коды $rf $rb $rd"; }
grep -q ODIN "$O/site-live/raz/index.html" && [[ "$(live_pages)" == "$(bash "$here/pages-hash.sh" "$PAGES_SRC")" ]] || fail "11: страница не вышла"
bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1; [[ "$(go)" == false ]] || fail "11: лишняя сборка"
# правка, новая и убранная страницы: имя сборки то же, файлы заменены на месте
n1=$(readlink "$O/site-live"); ino=$(stat -c %i "$O/site-live/kontakty/index.html")
page raz ODINDVA; page tri TRI; rm "$PAGES_SRC/dva.md"
bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1; [[ "$(go)" == true ]] || fail "11: правка страницы не дала сборку"
run_all; [[ $rf == 0 && $rb == 0 && $rd == 0 ]] || { cat "$T/build.out" "$T/deliver.out"; fail "11: правка, коды $rf $rb $rd"; }
[[ "$(readlink "$O/site-live")" == "$n1" ]] || fail "11: имя сборки сменилось"
grep -q ODINDVA "$O/site-live/raz/index.html" && grep -q TRI "$O/site-live/tri/index.html" && [[ ! -e "$O/site-live/dva/index.html" ]] || fail "11: правка не вышла"
grep -q '/tri/' "$O/site-live/sitemap.xml" && ! grep -q '/dva/' "$O/site-live/sitemap.xml" || fail "11: карта сайта прежняя"
[[ "$(stat -c %i "$O/site-live/kontakty/index.html")" == "$ino" ]] || fail "11: заменен файл без изменений"
diff -r "$T/b/site" "$O/site-live/" > /dev/null || { rmdir "$O/site-live/dva" 2>/dev/null; diff -r "$T/b/site" "$O/site-live/" || fail "11: на сайте не вся сборка"; }
[[ "$(stat -c %a "$O/site-live/tri")" == 755 && "$(stat -c %a "$O/site-live/tri/index.html")" == 644 ]] || fail "11: права новых файлов"
[[ -z "$(find "$O/site-builds" -name '*.tmp.*')" ]] || fail "11: остались временные"
# прерванная замена: файлы новые, site-version.txt прежний: следующий запуск доводит до конца
sed -i 's/^pages=.*/pages=none/' "$O/site-live/site-version.txt"; : > "$O/site-live/raz/index.html"
bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1; [[ "$(go)" == true ]] || fail "11: прерванная замена не замечена"
run_all; [[ $rd == 0 ]] && grep -q ODINDVA "$O/site-live/raz/index.html" || { cat "$T/o"; fail "11: прерванная замена не доведена"; }
# на сайте сборка, сделанная до появления отпечатка: первая правка выходит
sed -i '/^pages=/d' "$O/site-live/site-version.txt"; page raz PERVYI; run_all
[[ $rf$rb$rd == 000 ]] && grep -q PERVYI "$O/site-live/raz/index.html" || { cat "$T/deliver.out"; fail "11: сборка без отпечатка, коды $rf $rb $rd"; }
# замена оборвалась на полпути, а правку в main отменили: отпечаток на сайте не прежний, сборка пойдет
page raz SBOI; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1; bash "$here/build.sh" "$site" "$T/in" "$CODE" "$T/b" > "$T/o" 2>&1
printf '#!/usr/bin/env bash\n[[ "$*" != *raz/index.html* || "$1" != -T ]] || exit 1\nexec /usr/bin/mv "$@"\n' > "$T/bin/mv"; chmod +x "$T/bin/mv"
if PATH="$T/bin:$PATH" bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1; then fail "11: сбой замены не виден"; fi
rm "$T/bin/mv"; [[ "$(live_pages)" == none ]] || fail "11: после оборванной замены отпечаток $(live_pages)"
page raz PERVYI; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1; [[ "$(go)" == true ]] || fail "11: оборванная замена не замечена после отмены правки"
run_all; [[ $rd == 0 ]] && grep -q PERVYI "$O/site-live/raz/index.html" || fail "11: отмененный текст остался"
# повтор упавшего старого задания: на сайте уже другие страницы, прежний текст не возвращается
cp -R "$T/b" "$T/bold"; page raz PYAT; run_all; [[ $rd == 0 ]] && grep -q PYAT "$O/site-live/raz/index.html" || fail "11: новая правка не вышла"
rc=0; bash "$here/deliver.sh" "$T/bold" > "$T/o" 2>&1 || rc=$?
[[ $rc == 3 ]] && grep -q 'уже сменил другой запуск' "$T/o" && grep -q PYAT "$O/site-live/raz/index.html" || { cat "$T/o"; fail "11: повтор вернул прежний текст, rc=$rc"; }
# замена ждет блокировку, чужой состав статей под тем же именем не трогает, а сайт с другим отпечатком не считается выложенным
page raz SHEST; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1; bash "$here/build.sh" "$site" "$T/in" "$CODE" "$T/b" > "$T/o" 2>&1
cp "$O/site-live/blog.list" "$T/list"; echo x >> "$O/site-live/blog.list"
if bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1; then fail "11: заменены страницы сборки с другим перечнем"; fi
grep -q PYAT "$O/site-live/raz/index.html" || fail "11: страницы сборки с другим перечнем изменены"; cp "$T/list" "$O/site-live/blog.list"
exec 7>"$O/site-builds/.pages.lock"; flock 7; bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1 7>&- & dp=$!
sleep 2; grep -q PYAT "$O/site-live/raz/index.html" || fail "11: замена не ждет блокировку"
exec 7>&-; wait "$dp" && grep -q SHEST "$O/site-live/raz/index.html" || { cat "$T/o"; fail "11: замена после блокировки"; }
printf '#!/usr/bin/env bash\nsed "s/^pages=.*/pages=none/" %q\n' "$O/site-live/site-version.txt" > "$T/bin/curl-old"; chmod +x "$T/bin/curl-old"
if CURL_BIN=$T/bin/curl-old bash "$here/deliver.sh" "$T/b" > "$T/o" 2>&1; then fail "11: снаружи прежние страницы, а выкладка зеленая"; fi
page raz ODINDVA; run_all
# страница не разбирается: под текущим кодом сборки нет и сайт прежний; под новый код собраны тексты кода, статьи не пропали
page raz '<script>x</script>'; run_all
[[ $rf == 0 && $rb == 1 ]] && grep -q 'HTML в тексте' "$T/build.out" && grep -q ODINDVA "$O/site-live/raz/index.html" || { cat "$T/build.out"; fail "11: негодная страница rb=$rb"; }
NEW=$(printf 'd%.0s' {1..40}); rc=0; bash "$here/build.sh" "$site" "$T/in" "$NEW" "$T/b3" > "$T/o" 2>&1 || rc=$?
[[ $rc == 0 && -f "$T/b3/site/oferta/index.html" && ! -e "$T/b3/site/raz" && -f "$T/b3/site/blog/index.html" ]] || { cat "$T/o"; fail "11: запасные тексты rc=$rc"; }
grep -qx "pages=$(bash "$here/pages-hash.sh" "$site/pages")" "$T/b3/site/site-version.txt" || fail "11: отпечаток запасных текстов"
# страницы на сайте не под текущий релиз (match=no): под него собираются тексты кода, статьи не пропадают
sed -i 's/^match=.*/match=no/' "$T/in/meta"; rc=0; bash "$here/build.sh" "$site" "$T/in" "$CODE" "$T/b3" > "$T/o" 2>&1 || rc=$?
[[ $rc == 0 && -f "$T/b3/site/oferta/index.html" ]] || { cat "$T/o"; fail "11: match=no, rc=$rc"; }
# адрес занят страницей, которую этот код собирает сам (откат на код до переезда страницы): тексты кода, статьи не пропадают
page raz ODIN; page kontakty TRI; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1
rc=0; bash "$here/build.sh" "$site" "$T/in" "$NEW" "$T/b3" > "$T/o" 2>&1 || rc=$?
[[ $rc == 0 && -f "$T/b3/site/blog/index.html" ]] && grep -q 'адрес.*занят' "$T/o" || { cat "$T/o"; fail "11: занятый адрес rc=$rc"; }
rm "$PAGES_SRC/kontakty.md"
# ссылка из репозитория в артефакт не попадает
ln -s /etc/passwd "$PAGES_SRC/ssylka.md"; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1
[[ ! -e "$T/in/pages/ssylka.md" && ! -L "$T/in/pages/ssylka.md" && -f "$T/in/pages/raz.md" ]] || fail "11: ссылка в выводе fetch.sh"; rm "$PAGES_SRC/ssylka.md"
# код без текстовых страниц (прежний релиз): сборка идет, отпечаток записан, повторов нет
page raz ODIN; cp -R "$site" "$T/oldsite"; rm "$T/oldsite/lib/text-pages.mjs"; bash "$here/fetch.sh" "$T/in" > "$T/o" 2>&1
sed -i '/text-pages/d; s/loadTextPages(pagesDir)/[]/' "$T/oldsite/build.mjs"
rc=0; bash "$here/build.sh" "$T/oldsite" "$T/in" "$CODE" "$T/b4" > "$T/o" 2>&1 || rc=$?
[[ $rc == 0 ]] && grep -q 'еще не знает' "$T/o" && grep -qx "pages=$(bash "$here/pages-hash.sh" "$PAGES_SRC")" "$T/b4/site/site-version.txt" || { cat "$T/o"; fail "11: прежний код rc=$rc"; }
# сверка после выката: совпало, разошлось, нет ответа
printf '#!/usr/bin/env bash\necho "$*" >> %q\n' "$T/gh.log" > "$T/bin/gh"; chmod +x "$T/bin/gh"
catchup() { : > "$T/gh.log"; GH_BIN=$T/bin/gh GITHUB_REPOSITORY=o/r bash "$here/pages-catchup.sh" "$PAGES_SRC" > "$T/o" 2>&1 || fail "11: catchup"; wc -l < "$T/gh.log"; }
run_all; [[ "$(catchup)" == 0 ]] || { cat "$T/o"; fail "11: лишний запуск синхронизации"; }
page raz TRIDVA; [[ "$(catchup)" == 1 ]] && grep -q 'site-blog-sync.yml/dispatches -f ref=main' "$T/gh.log" || fail "11: синхронизация не запущена"
mv "$O/site-live" "$O/x"; [[ "$(catchup)" == 1 ]] || fail "11: нет site-version.txt, а синхронизация не запущена"; mv "$O/x" "$O/site-live"
unset PAGES_SRC

echo "site-live: fetch, build, deliver, текстовые страницы, check-pr: все проверки прошли"
