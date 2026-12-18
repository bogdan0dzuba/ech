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
O=$T/opt; mkdir -p "$O/site-builds" "$O/bin" "$T/bin" "$T/state"
CODE=$(printf 'c%.0s' {1..40}); echo "$CODE" > "$T/state/current"
: > "$T/state/ours"; : > "$T/state/approved"

# echo-ctl на «сервере»
cat > "$O/bin/echo-ctl" <<EOF
#!/usr/bin/env bash
set -Eeuo pipefail
S=$T/state; O=$O
live_hash() { local n; n=\$(basename "\$(readlink "\$O/site-live" 2>/dev/null)" 2>/dev/null || true); [[ "\$n" =~ ^[0-9a-f]{40}-[0-9a-f]{40}\$ ]] && echo "\${n#*-}" || echo none; }
[[ ! -f \$S/old ]] || { echo "echo-ctl: команды: status | api-install SHA" >&2; exit 1; }
case "\$1" in
  site-live-status)
    n=\$(basename "\$(readlink "\$O/site-live" 2>/dev/null)" 2>/dev/null || true)
    echo "site-live=\${n:-none}"; echo "blog=\$(live_hash)"; echo "current=\$(cat \$S/current)"
    [[ "\${n%-*}" == "\$(cat \$S/current)" ]] && echo match=yes || echo match=no ;;
  site-blog-decide)
    h=\$(live_hash); echo "live=\$h"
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
    mkdir -p \$S/lists; cp "\$O/site-builds/\$2/blog.list" "\$S/lists/\${2#*-}.list"
    ln -sfn "\$O/site-builds/\$2" "\$O/site-live"; echo "site-live=\$2" ;;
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
grep -q 'держится до решения человека (new): blog/chuzhaya.md' "$T/fetch.out" || fail "1: удержанное не названо"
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
grep -q 'держится до решения человека (edit): blog/pervaya.md' "$T/fetch.out" || fail "2: правка не названа"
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
printf 'live=none\ncommit=\ndecisions=%s\nmanifest=%s\n' "$H1" "$h" > "$T/bad/meta"
rc=0; bash "$here/build.sh" "$site" "$T/bad" "$CODE" "$T/bb" > "$T/o" 2>&1 || rc=$?
[[ $rc == 1 ]] && grep -q 'slug в шапке не равен имени файла' "$T/o" || { cat "$T/o"; fail "6: slug не по имени принят"; }
printf 'live=none\ncommit=\ndecisions=%s\nmanifest=%s\n' "$H1" "$H1" > "$T/bad/meta"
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

# 8. очистка: выложенная сборка и ее исходник остаются
live=$(basename "$(readlink "$O/site-live")")
[[ -d "$O/site-builds/$live" && -f "$O/site-builds/blog/${live#*-}.tar" ]] || fail "8: выложенное удалено очисткой"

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
pr_case 1 slug 'article drugoj BBBBB > blog/dva.md'
pr_case 1 name 'article Dva BBBBB > blog/Dva.md'
pr_case 1 link 'ln -s /etc/passwd blog/dva.md'
pr_case 1 nested 'mkdir -p blog/x && article dva BBBBB > blog/x/dva.md'
grep -q 'не blog/<slug>.md' "$T/o" || { cat "$T/o"; fail "10 nested: причина"; }

echo "site-live: fetch, build, deliver, check-pr: все проверки прошли"
