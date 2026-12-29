#!/usr/bin/env bash
# Доставка блогов клиентов на поддоменах на сервер (Issue #323, решение 90, docs/CLIENT-BLOG.md).
# Запускает workflow blog-deliver.yml на раннере; на сервере работает пользователь echo-deploy (не root).
#
# Журнал Actions публичного репозитория видят все (решение 83): здесь не печатаются ни имя клиента, ни slug, ни адрес сайта,
# ни имя поддомена, ни номер счетчика, ни вывод DNS-проверки и генератора, ни ответ сервера. Печатаются порядковый номер
# клиента в выгрузке, фиксированные слова и счетчики. Весь вывод подпроцессов уходит в файлы рабочего каталога.
#
# Вход (переменные окружения):
#   EXPORT       файл JSON: ответ `echo-ctl blog-export` (схема 2: настройки блогов ВСЕХ клиентов и карты согласованных хешей)
#   BLOG_RECONCILE_FORCE  1 разрешает снять больше половины блогов за один запуск (ручной запуск); по умолчанию 0
#   SSH_OPTS     параметры ssh (проверка ключа сервера обязательна, их задает workflow); хост ssh: echo
# Необязательно (для тестов): REPO_ROOT, BLOGS_ROOT (по умолчанию /var/lib/echo-blogs), BLOG_CTL (команда echo-ctl на сервере,
# по умолчанию sudo -n /opt/echo/bin/echo-ctl), BLOG_DNS_CHECK (команда проверки DNS), BLOG_VERIFY_SLEEP.
#
# Статьи берутся из базы сервера (Issue #620, A12-02, A10-03): `echo-ctl blog-articles <клиент>` отдает html статей, переданных
# в блог (тот же html, что клиент видел в карточке и что уходит в WordPress), с хешами из той же базы, что карта согласования.
# Файл в репозитории содержимого блог больше не читает: правка или удаление файла после выхода страницу не снимает.
# Для каждого готового блога: DNS -> статьи с сервера -> сборка генератором -> проверка состава -> загрузка архива и смена каталога
# sites/<клиент> -> привязка имени hosts/<имя> командой ln -sT -> проверка https://<имя>/sitemap.xml. «Вышла» статье ставит не
# доставка, а публикатор на сервере после живой проверки адреса статьи (состояние awaiting до нее).
# Неисправная запись выгрузки (генератор ее не принял) пропускается, остальные статьи клиента выходят; запуск краснеет.
# Сначала снятие привязок и каталогов, которые доставка сделала раньше, но которых нет среди готовых блогов
# (выключен, домен не подтвержден, сменился адрес сайта или имя, клиент удален), затем установка готовых.
# Коды выхода: 0 порядок, 1 есть ошибки, неисправные статьи или занятое имя. Нет данных DNS и нет статей это не ошибка: следующий запуск повторит.
set -Eeuo pipefail
umask 022
export LC_ALL=C

die() { echo "ОШИБКА: $*" >&2; exit 1; }
EXPORT=${EXPORT:-}
[[ -f "$EXPORT" && ! -L "$EXPORT" ]] || die "EXPORT: нет файла выгрузки"
REPO=${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
BLOGS=${BLOGS_ROOT:-/var/lib/echo-blogs}
CTL=${BLOG_CTL:-sudo -n /opt/echo/bin/echo-ctl}
DNS_CHECK=${BLOG_DNS_CHECK:-"python3 -I $REPO/app/echo_api/blog_dns.py check"}
WORK=$(mktemp -d) || die "не удалось создать рабочий каталог"
[[ -n "$WORK" && -d "$WORK" && ! -L "$WORK" ]] || die "рабочий каталог не создан"
trap 'rm -rf -- "$WORK"' EXIT

# Разбор выгрузки: все значения проверяются здесь, дальше в команды попадает только проверенное. Сообщения без значений из выгрузки.
python3 -I - "$EXPORT" "$WORK" <<'PY' >"$WORK/parse.out" 2>/dev/null || die "выгрузка не принята"
import json, re, sys
path, work = sys.argv[1:3]
data = json.load(open(path, encoding="utf-8"))
if not isinstance(data, dict) or data.get("schema") != 2 or not isinstance(data.get("items"), list) or len(data["items"]) > 1000:
    sys.exit(1)
slug_re = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
label = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
host_re = re.compile(label + r"(\." + label + r"){2,}")
ip_re = re.compile(r"(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}")
keys = ("client_id", "name", "host", "site_url", "description", "metrika_id", "indexable", "indexnow_key", "approved",
        "yandex_verification", "google_verification", "zen_verification")
key_re = re.compile(r"[A-Za-z0-9-]{8,128}")
slugs, hosts, rows, closed = set(), set(), [], 0
counts = {"ready": 0, "disabled": 0, "not_ready": 0}
for n, it in enumerate(data["items"], 1):
    if not isinstance(it, dict):
        sys.exit(1)
    slug, state = it.get("client_id"), it.get("state")
    if not isinstance(slug, str) or not slug_re.fullmatch(slug) or slug in slugs or state not in counts:
        sys.exit(1)
    slugs.add(slug)
    counts[state] += 1
    if state != "ready":
        continue
    host, ip = it.get("host"), it.get("ip")
    if not isinstance(host, str) or len(host) > 240 or not host_re.fullmatch(host) or host in hosts:
        sys.exit(1)
    if not isinstance(ip, str) or not ip_re.fullmatch(ip) or not isinstance(it.get("approved"), dict):
        sys.exit(1)
    hosts.add(host)
    ixk = it.get("indexnow_key", "")   # ключ IndexNow (Issue #39): пусто или по шаблону, иначе выгрузка не принимается
    if not isinstance(ixk, str) or (ixk and not key_re.fullmatch(ixk)):
        sys.exit(1)
    json.dump({k: it[k] for k in keys if k in it}, open("%s/cfg-%d.json" % (work, n), "w", encoding="utf-8"), ensure_ascii=False)
    rows.append((n, slug, host, ip, len(it["approved"])))
    closed += it.get("indexable") is False
with open(work + "/ready.tsv", "w", encoding="utf-8") as f:
    for r in rows:
        f.write("%d\t%s\t%s\t%s\t%d\n" % r)
print(len(data["items"]), counts["ready"], counts["disabled"], counts["not_ready"], closed)
PY
read -r N_TOTAL N_READY N_DISABLED N_NOT_READY N_CLOSED < "$WORK/parse.out"
echo "Выгрузка принята: блогов $N_TOTAL, готовых $N_READY, выключенных $N_DISABLED, не готовых к доставке $N_NOT_READY, из готовых закрыты от поиска $N_CLOSED"

# shellcheck disable=SC2086  # SSH_OPTS намеренно разбивается на слова
remote() { ssh ${SSH_OPTS:-} echo "$@"; }

# Часть на сервере. Аргументы: корень блогов, действие, дальше по действию. Печатает только фиксированные слова и числа.
# SIGPIPE игнорируется: закрытый канал не должен оборвать смену каталога между mv и привязкой имени.
REMOTE=$(cat <<'REMOTE_EOF'
set -Eeuo pipefail
trap '' PIPE
umask 022
root=$1; action=$2; shift 2
# нет каталога блогов и держать нечего (сервер еще не готов, блогов нет): снимать нечего, это не ошибка
if [[ "$action" == reconcile && $# -eq 1 && ! -e "$root" ]]; then echo "снято: привязок 0, каталогов 0"; exit 0; fi
[[ -d "$root" && ! -L "$root" ]] || { echo "нет-каталога-блогов"; exit 1; }
cd "$root"
mkdir -p sites hosts .delivered
[[ -d sites && ! -L sites && -d hosts && ! -L hosts && -d .delivered && ! -L .delivered ]] || { echo "каталоги-не-каталоги"; exit 1; }
slug_re='^[a-z0-9][a-z0-9-]{0,62}$'; host_re='^[a-z0-9.-]+$'
case "$action" in
  status)  # slug host sha256: «то-же» только если метка доставки, привязка имени и сумма совпадают
    client=$1; host=$2; sha=$3
    [[ "$client" =~ $slug_re && "$host" =~ $host_re ]] || { echo "неверные-аргументы"; exit 1; }
    if [[ -f ".delivered/$client" && ! -L ".delivered/$client" && "$(cat ".delivered/$client")" == "$sha" \
          && -d "sites/$client" && ! -L "sites/$client" && -L "hosts/$host" && "$(readlink "hosts/$host")" == "../sites/$client" ]]; then
      echo "то-же"; else echo "изменилось"; fi ;;
  was)  # slug: блог этого клиента уже выкладывала доставка (метка и каталог на месте); нужен для случая «статей не осталось»
    client=$1
    [[ "$client" =~ $slug_re ]] || { echo "неверные-аргументы"; exit 1; }
    if [[ -f ".delivered/$client" && ! -L ".delivered/$client" && -d "sites/$client" && ! -L "sites/$client" ]]; then
      echo "было"; else echo "не-было"; fi ;;
  install)  # slug host sha256 архива
    client=$1; host=$2; sha=$3
    [[ "$client" =~ $slug_re && "$host" =~ $host_re && "$sha" =~ ^[0-9a-f]{64}$ ]] || { echo "неверные-аргументы"; exit 1; }
    target="../sites/$client"
    # имя проверяется до смены каталога: занято другим каталогом или чем-то не ссылкой (куда ведет чужая ссылка, не печатается)
    if [[ -L "hosts/$host" ]]; then
      [[ "$(readlink "hosts/$host")" == "$target" ]] || { echo "имя-занято"; exit 3; }
    elif [[ -e "hosts/$host" ]]; then
      echo "имя-занято"; exit 3
    fi
    tar_file=".incoming-$client.tar"
    [[ -f "$tar_file" && ! -L "$tar_file" ]] || { echo "архив-не-загружен"; exit 1; }
    [[ "$(sha256sum "$tar_file" | cut -d' ' -f1)" == "$sha" ]] || { rm -f -- "$tar_file"; echo "архив-поврежден"; exit 1; }
    new="sites/.new-$client"; old="sites/.old-$client"
    rm -rf -- "$new" "$old"
    mkdir "$new"
    # состав проверяется на сервере до распаковки: только обычные файлы и каталоги, без выхода за каталог
    if tar -tvf "$tar_file" 2>/dev/null | cut -c1 | grep -qv '^[-d]' || tar -tf "$tar_file" 2>/dev/null | grep -qE '(^|/)\.\.(/|$)|^/'; then
      rm -rf -- "$new" "$tar_file"; echo "в-архиве-недопустимое"; exit 1
    fi
    # -m: время файлов это время выкладки. По времени и размеру Caddy считает ETag: с постоянным временем архива правка,
    # не меняющая размер страницы (дата «24» на «25»), дала бы прежний ETag, и браузер держал бы старую страницу
    tar -xmf "$tar_file" -C "$new" --no-same-owner --no-same-permissions 2>/dev/null || { rm -rf -- "$new" "$tar_file"; echo "распаковка-не-удалась"; exit 1; }
    rm -f -- "$tar_file"
    if [[ -n "$(find "$new" ! -type f ! -type d -print -quit)" ]]; then rm -rf -- "$new"; echo "в-архиве-недопустимое"; exit 1; fi
    [[ -s "$new/index.html" ]] || { rm -rf -- "$new"; echo "нет-index"; exit 1; }
    chmod -R u=rwX,go=rX "$new"
    if [[ -e "sites/$client" || -L "sites/$client" ]]; then
      [[ -d "sites/$client" && ! -L "sites/$client" ]] || { rm -rf -- "$new"; echo "sites-не-каталог"; exit 1; }
      mv -T "sites/$client" "$old"
    fi
    mv -T "$new" "sites/$client"
    rm -rf -- "$old"
    printf '%s' "$sha" > ".delivered/$client"   # метка: этот каталог создала доставка (снимает ее же reconcile, чужие не трогаются)
    if [[ ! -L "hosts/$host" ]]; then ln -sT "$target" "hosts/$host"; fi   # занятое имя дает EEXIST, а не замену
    echo "выложено" || true ;;   # закрытый канал (EPIPE) не должен превращать готовую доставку в ошибку
  reconcile)  # force и пары slug:host готовых блогов; снимается то, что создала доставка и чего среди них нет
    force=$1; shift
    [[ "$force" =~ ^[01]$ ]] || { echo "неверные-аргументы"; exit 1; }
    declare -A keep=()
    for pair in "$@"; do
      [[ "$pair" =~ ^([a-z0-9][a-z0-9-]{0,62}):([a-z0-9.-]+)$ ]] || { echo "неверные-аргументы"; exit 1; }
      keep["${BASH_REMATCH[1]}"]=${BASH_REMATCH[2]}
    done
    # предохранитель: пустая или урезанная выгрузка (подмена базы, восстановление копии) не должна снять почти все блоги разом
    total=0; gone=0
    for m in .delivered/*; do
      [[ -f "$m" && ! -L "$m" && "${m#.delivered/}" =~ $slug_re ]] || continue
      total=$((total+1))
      [[ -n "${keep[${m#.delivered/}]+x}" ]] || gone=$((gone+1))
    done
    if (( total >= 3 && gone * 2 > total )) && [[ "$force" != 1 ]]; then echo "отложено: снятие больше половины блогов ($gone из $total), нужен ручной запуск"; exit 0; fi
    nl=0; nd=0
    for l in hosts/*; do
      [[ -L "$l" ]] || continue
      t=$(readlink "$l")
      [[ "$t" =~ ^\.\./sites/([a-z0-9][a-z0-9-]{0,62})$ ]] || continue          # не наша привязка
      s=${BASH_REMATCH[1]}
      [[ -f ".delivered/$s" && ! -L ".delivered/$s" ]] || continue              # каталог не создан доставкой
      if [[ "${keep[$s]:-}" != "${l#hosts/}" ]]; then rm -f -- "$l"; nl=$((nl+1)); fi
    done
    for m in .delivered/*; do
      [[ -f "$m" && ! -L "$m" ]] || continue
      s=${m#.delivered/}
      [[ "$s" =~ $slug_re ]] || continue
      [[ -n "${keep[$s]+x}" ]] && continue
      if [[ -d "sites/$s" && ! -L "sites/$s" ]]; then rm -rf -- "sites/$s"; nd=$((nd+1)); fi
      rm -f -- "$m"
    done
    echo "снято: привязок $nl, каталогов $nd" ;;
  *) echo "неизвестное-действие"; exit 1 ;;
esac
REMOTE_EOF
)

# run_remote ДЕЙСТВИЕ аргументы...: вывод сервера в файл $WORK/remote.out, код выхода возвращается; на экран ничего не идет
run_remote() { local rc=0; remote bash -s -- "$BLOGS" "$@" <<<"$REMOTE" >"$WORK/remote.out" 2>/dev/null || rc=$?; return "$rc"; }
remote_word() { tail -n 1 "$WORK/remote.out" 2>/dev/null || true; }

EMPTIES=() A_EMPTY_HELD=0 A_MISMATCH=0 A_BROKEN=0
A_DELIVERED=0 A_SAME=0 A_NOTHING=0 A_DNS_BAD=0 A_DNS_NODATA=0 A_NO_CONTENT=0 A_TAKEN=0 A_ERRORS=0
fin() { echo "клиент $1: $2"; }

# Шаги 4 и 5 для одного клиента: архив, сравнение с сервером, загрузка, смена каталога, проверка снаружи.
# install_one индекс slug host каталог-сборки число-статей слово-успеха. Печатает строку клиента и считает итоги.
install_one() {
  local idx=$1 slug=$2 host=$3 DIR=$4 articles=$5 done_word=$6 sum rc ok body
  # 4. Архив (детерминированный: те же страницы дают ту же сумму) и сравнение с тем, что уже на сервере.
  # Постоянное время нужно только сумме. Сменить его значит один раз выложить все блоги заново (26.12.2026, замечание 57, Issue 1206).
  tar --owner=0 --group=0 --numeric-owner --sort=name --mtime='UTC 2000-01-02' -C "$DIR" -cf "$WORK/blog.tar" .
  sum=$(sha256sum "$WORK/blog.tar" | cut -d' ' -f1)
  if run_remote status "$slug" "$host" "$sum" && [[ "$(remote_word)" == "то-же" ]]; then
    A_SAME=$((A_SAME+1)); fin "$idx" "без изменений, статей $articles"; return 0
  fi
  # shellcheck disable=SC2029  # корень и slug проверены выше, раскрытие на стороне раннера нужно
  if ! remote "umask 077; cat > '$BLOGS/.incoming-$slug.tar'" < "$WORK/blog.tar" >/dev/null 2>&1; then
    A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: загрузка архива не удалась"; return 0
  fi
  rc=0; run_remote install "$slug" "$host" "$sum" || rc=$?
  if [[ $rc -eq 3 ]]; then A_TAKEN=$((A_TAKEN+1)); fin "$idx" "имя занято другим каталогом (код 3), ничего не изменено"; return 0; fi
  if [[ $rc -ne 0 ]]; then A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка на сервере (код $rc: $(remote_word))"; return 0; fi

  # 5. Проверка снаружи. Первый запрос запускает выпуск сертификата (Caddy on_demand): ждем до минуты.
  ok=0
  for _ in 1 2 3 4 5 6; do
    if body=$(curl -fsS --max-time 30 "https://$host/sitemap.xml" 2>/dev/null) && [[ "$body" == *"https://$host/"* ]]; then ok=1; break; fi
    sleep "${BLOG_VERIFY_SLEEP:-10}"
  done
  if [[ $ok -eq 1 ]]; then A_DELIVERED=$((A_DELIVERED+1)); fin "$idx" "$done_word, статей $articles, адрес отвечает"
  else A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: страницы выложены, но адрес не отвечает (DNS или сертификат еще не готовы): запуск повторится"; fi
}

# Снятие лишнего (до установки, чтобы имя, освобожденное одним клиентом, сразу заняло другой): привязки и каталоги, которые
# создала доставка и которых нет среди готовых блогов. Больше половины блогов автоматически не снимается (BLOG_RECONCILE_FORCE=1 при ручном запуске).
pairs=()
while IFS=$'\t' read -r _ slug host _; do pairs+=("$slug:$host"); done < "$WORK/ready.tsv"
rc=0; run_remote reconcile "${BLOG_RECONCILE_FORCE:-0}" "${pairs[@]}" || rc=$?
if [[ $rc -eq 0 ]]; then echo "Сервер: $(remote_word)"
else A_ERRORS=$((A_ERRORS+1)); echo "Сервер: снятие лишнего не выполнено (код $rc)"; fi

while IFS=$'\t' read -r idx slug host ip n_approved; do
  [[ "$idx" =~ ^[0-9]+$ && "$slug" =~ ^[a-z0-9][a-z0-9-]{0,62}$ && "$host" =~ ^[a-z0-9.-]+$ && "$ip" =~ ^[0-9.]+$ && "$n_approved" =~ ^[0-9]+$ ]] || die "разбор выгрузки вернул неожиданное значение"
  # 1. DNS: имя ведет на наш адрес, без AAAA, CNAME и запрещающего CAA. Нет данных = не привязываем (прежняя привязка остается).
  dns_rc=0
  # shellcheck disable=SC2086  # команда проверки может быть из нескольких слов
  $DNS_CHECK --host "$host" --ip "$ip" >"$WORK/dns.out" 2>&1 || dns_rc=$?
  case "$dns_rc" in
    0) ;;
    1) A_DNS_BAD=$((A_DNS_BAD+1)); fin "$idx" "DNS не готов (есть замечания), не выкладываю"; continue ;;
    3) A_DNS_NODATA=$((A_DNS_NODATA+1)); fin "$idx" "нет данных DNS, не выкладываю"; continue ;;
    *) A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка проверки DNS (код $dns_rc)"; continue ;;
  esac

  # 2. Статьи с сервера: html из базы (echo-ctl blog-articles, Issue #620). Код 3: блог перестал быть готовым между выгрузками.
  src_rc=0
  # shellcheck disable=SC2029  # slug проверен выше, раскрытие на стороне раннера нужно
  remote "$CTL blog-articles $slug" >"$WORK/posts.json" 2>/dev/null </dev/null || src_rc=$?
  if [[ $src_rc -eq 3 ]]; then A_NO_CONTENT=$((A_NO_CONTENT+1)); fin "$idx" "выгрузка текстов на сервере не готова, повторится"; continue; fi
  if [[ $src_rc -ne 0 || ! -s "$WORK/posts.json" ]]; then A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: статьи с сервера не получены (код $src_rc)"; continue; fi
  (( $(stat -c %s "$WORK/posts.json") <= 67108864 )) || { A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: статьи слишком велики"; continue; }

  # 3. Сборка генератором. Согласование по хешу делает сам генератор: статья, сменившаяся между выгрузками, пропускается;
  # неисправная запись пропускается со счетчиком, остальные статьи клиента выходят.
  out="$WORK/out-$idx"
  if ! node "$REPO/site/client-blog.mjs" --config "$WORK/cfg-$idx.json" --posts "$WORK/posts.json" --out "$out" >"$WORK/gen.out" 2>&1; then
    A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: генератор остановился"; continue
  fi
  rm -f -- "$WORK/posts.json"
  articles=0 broken=0
  if [[ "$(<"$WORK/gen.out")" =~ статей\ ([0-9]+),\ неисправных\ ([0-9]+) ]]; then articles=${BASH_REMATCH[1]}; broken=${BASH_REMATCH[2]}; fi
  skipped=$(grep -c '^пропущена ' "$WORK/gen.out" || true)
  if [[ "$broken" != 0 ]]; then A_BROKEN=$((A_BROKEN+broken)); fin "$idx" "неисправных статей в выгрузке: $broken (пропущены, нужна проверка)"; fi
  # Статей не осталось. Блог, который доставка еще не выкладывала, не выкладывается: нечего показывать. У уже выложенного
  # пустая страница вместо старых встает ТОЛЬКО когда карта согласованных статей в выгрузке пуста (все сняты или не
  # согласованы, решение 128). Карта не пуста, а генератор статей не собрал (статья сменилась между выгрузками, хеш html в
  # базе не сошелся, запись неисправна): это несход, страницы остаются как были (ничего не затираем), в итог идет счетчик. Выкладка пустых отложена
  # до конца прохода: предохранитель, как у снятия лишнего.
  if [[ "$articles" == 0 ]]; then
    was_rc=0; run_remote was "$slug" || was_rc=$?
    if [[ $was_rc -ne 0 || "$(remote_word)" != "было" ]]; then
      A_NOTHING=$((A_NOTHING+1)); fin "$idx" "вышедших и согласованных статей нет (пропущено статей: $skipped), не выкладываю"; continue
    fi
    if [[ "$n_approved" != 0 ]]; then
      A_MISMATCH=$((A_MISMATCH+1)); fin "$idx" "статей не нашлось, а согласованные есть (пропущено статей: $skipped): страницы не трогаю, нужна проверка"; continue
    fi
  fi
  DIR="$out/sites/$slug"
  [[ -s "$DIR/index.html" ]] || { A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: генератор не создал index.html"; continue; }
  [[ -z "$(find "$DIR" ! -type f ! -type d -print -quit)" ]] || { A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: в сборке есть ссылки или не обычные файлы"; continue; }
  files=$(find "$DIR" -type f | wc -l)
  size=$(du -sb "$DIR" | cut -f1)
  (( files <= 5000 && size <= 52428800 )) || { A_ERRORS=$((A_ERRORS+1)); fin "$idx" "ошибка: сборка слишком большая"; continue; }
  if [[ "$articles" == 0 ]]; then EMPTIES+=("$idx"$'\t'"$slug"$'\t'"$host"); continue; fi

  install_one "$idx" "$slug" "$host" "$DIR" "$articles" "выложено"
done < "$WORK/ready.tsv"

# Блоги, у которых не осталось статей, но которые уже выкладывались: пустая страница вместо старых. Больше половины готовых
# блогов разом (пустая карта из-за сбоя базы или импорта) автоматически не пустеют: нужен ручной запуск (BLOG_RECONCILE_FORCE=1).
if (( ${#EMPTIES[@]} > 0 )); then
  if (( N_READY >= 3 && ${#EMPTIES[@]} * 2 > N_READY )) && [[ "${BLOG_RECONCILE_FORCE:-0}" != 1 ]]; then
    A_EMPTY_HELD=${#EMPTIES[@]}
    for e in "${EMPTIES[@]}"; do IFS=$'\t' read -r idx _ _ <<<"$e"; fin "$idx" "статей не осталось, пустую страницу не выкладываю: таких слишком много разом, нужен ручной запуск"; done
  else
    for e in "${EMPTIES[@]}"; do
      IFS=$'\t' read -r idx slug host <<<"$e"
      install_one "$idx" "$slug" "$host" "$WORK/out-$idx/sites/$slug" 0 "статей не осталось, выложена пустая страница"
    done
  fi
fi

echo "Итого: выложено $A_DELIVERED, без изменений $A_SAME, без новых статей $A_NOTHING, DNS не готов $A_DNS_BAD, нет данных DNS $A_DNS_NODATA, тексты не готовы на сервере $A_NO_CONTENT, отложено пустых $A_EMPTY_HELD, карта не сошлась со статьями $A_MISMATCH, неисправных статей $A_BROKEN, имя занято $A_TAKEN, ошибок $A_ERRORS"
[[ $((A_TAKEN + A_ERRORS + A_BROKEN)) -eq 0 ]] || exit 1
