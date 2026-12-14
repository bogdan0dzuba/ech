#!/usr/bin/env bash
# Доставка блога клиента на поддомене на сервер (Issue #323, решение 76, docs/CLIENT-BLOG.md).
# Запускает workflow blog-deliver.yml на раннере; на сервере работает пользователь echo-deploy (не root).
#
# Вход (переменные окружения):
#   CLIENT      slug клиента (каталог content/<CLIENT>, client_id генератора)
#   EXPORT      файл JSON: ответ `echo-ctl blog-export CLIENT` (настройки блога и карта согласованных хешей, без ПДн)
#   SSH_OPTS    параметры ssh (проверка ключа сервера обязательна, их задает workflow); хост ssh: echo
# Необязательно (для тестов): REPO_ROOT, BLOGS_ROOT (по умолчанию /var/lib/echo-blogs), BLOG_DNS_CHECK (команда проверки DNS).
#
# Что делает (ready): проверка DNS именем и адресом -> сборка генератором site/client-blog.mjs -> проверка состава
# (только обычные файлы) -> загрузка архива и смена каталога sites/<CLIENT> (снятые статьи исчезают) -> привязка имени
# hosts/<имя> командой ln -sT (чужой каталог не затирается) -> проверка https://<имя>/sitemap.xml.
# Что делает (disabled): снимает привязку имени и каталог клиента. Коды выхода: 0 порядок, 1 ошибка, 3 имя занято.
set -Eeuo pipefail
umask 022
export LC_ALL=C

die() { echo "ОШИБКА: $*" >&2; exit 1; }
CLIENT=${CLIENT:-}; EXPORT=${EXPORT:-}
[[ "$CLIENT" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || die "CLIENT: slug клиента (латиница, цифры, дефис)"
[[ -f "$EXPORT" && ! -L "$EXPORT" ]] || die "EXPORT: нет файла выгрузки"
REPO=${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
BLOGS=${BLOGS_ROOT:-/var/lib/echo-blogs}
DNS_CHECK=${BLOG_DNS_CHECK:-"python3 -I $REPO/app/echo_api/blog_dns.py check"}
WORK=$(mktemp -d); trap 'rm -rf -- "$WORK"' EXIT

# Разбор выгрузки: все значения проверяются здесь, дальше в команды попадает только проверенное.
parsed=$(python3 -I - "$EXPORT" "$CLIENT" "$WORK/config.json" <<'PY'
import json, re, sys
path, client, out = sys.argv[1:4]
data = json.load(open(path, encoding="utf-8"))
if not isinstance(data, dict) or data.get("schema") != 1 or data.get("client_id") != client:
    sys.exit("выгрузка не этого клиента или неизвестной версии")
state = data.get("state")
if state not in ("ready", "disabled"):
    sys.exit("выгружать нечего (state=%r, reason=%r)" % (state, data.get("reason")))
label = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
host = data.get("host")
if not isinstance(host, str) or not re.fullmatch(label + r"(\." + label + r"){2,}", host) or len(host) > 253:
    sys.exit("в выгрузке неверное имя блога")
ip = ""
if state == "ready":
    ip = data.get("ip")
    if not isinstance(ip, str) or not re.fullmatch(r"(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}", ip):
        sys.exit("в выгрузке неверный адрес сервера")
    keys = ("client_id", "name", "host", "site_url", "description", "metrika_id", "indexable", "approved")
    json.dump({k: data[k] for k in keys if k in data}, open(out, "w", encoding="utf-8"), ensure_ascii=False)
print(state)
print(host)
print(ip)
PY
) || die "выгрузка не принята"
mapfile -t P <<<"$parsed"
STATE=${P[0]}; HOST=${P[1]}; IP=${P[2]:-}
[[ "$STATE" =~ ^(ready|disabled)$ && "$HOST" =~ ^[a-z0-9.-]+$ ]] || die "разбор выгрузки вернул неожиданное значение"

# shellcheck disable=SC2086  # SSH_OPTS намеренно разбивается на слова
remote() { ssh ${SSH_OPTS:-} echo "$@"; }

# Часть на сервере. Аргументы: корень блогов, действие, slug клиента, имя, [sha256 архива].
REMOTE=$(cat <<'REMOTE_EOF'
set -Eeuo pipefail
umask 022
root=$1; action=$2; client=$3; host=$4; sha=${5:-}
[[ -d "$root" && ! -L "$root" ]] || { echo "на сервере нет каталога $root (его создает ops/root-apply.sh)"; exit 1; }
[[ "$client" =~ ^[a-z0-9][a-z0-9-]{0,62}$ && "$host" =~ ^[a-z0-9.-]+$ ]] || { echo "неверные аргументы"; exit 1; }
cd "$root"
mkdir -p sites hosts
[[ -d sites && ! -L sites && -d hosts && ! -L hosts ]] || { echo "sites и hosts должны быть каталогами, не ссылками"; exit 1; }
target="../sites/$client"
# Привязки этого клиента под другими именами (имя блога меняли): снимаются, чтобы старое имя не раздавало блог.
drop_other_names() {
  local keep=$1 l
  for l in hosts/*; do
    [[ -L "$l" && "$(readlink "$l")" == "$target" && "${l#hosts/}" != "$keep" ]] && { rm -f -- "$l"; echo "снята старая привязка ${l#hosts/}"; }
  done
  return 0
}
case "$action" in
  install)
    tar_file=".incoming-$client.tar"
    [[ -f "$tar_file" && ! -L "$tar_file" ]] || { echo "архив не загружен"; exit 1; }
    [[ "$(sha256sum "$tar_file" | cut -d' ' -f1)" == "$sha" ]] || { rm -f -- "$tar_file"; echo "архив поврежден при загрузке"; exit 1; }
    new="sites/.new-$client"; old="sites/.old-$client"
    rm -rf -- "$new" "$old"
    mkdir "$new"
    tar -xf "$tar_file" -C "$new" --no-same-owner --no-same-permissions
    rm -f -- "$tar_file"
    # состав проверяется уже на сервере: ссылки и устройства не принимаются, имена служебных файлов тоже
    if [[ -n "$(find "$new" ! -type f ! -type d -print -quit)" ]]; then rm -rf -- "$new"; echo "в архиве есть ссылки или устройства"; exit 1; fi
    [[ -s "$new/index.html" ]] || { rm -rf -- "$new"; echo "в архиве нет index.html"; exit 1; }
    chmod -R u=rwX,go=rX "$new"
    if [[ -e "sites/$client" || -L "sites/$client" ]]; then
      [[ -d "sites/$client" && ! -L "sites/$client" ]] || { rm -rf -- "$new"; echo "sites/$client не каталог"; exit 1; }
      mv -T "sites/$client" "$old"
    fi
    mv -T "$new" "sites/$client"
    rm -rf -- "$old"
    echo "каталог sites/$client обновлен"
    if [[ -L "hosts/$host" ]]; then
      [[ "$(readlink "hosts/$host")" == "$target" ]] || { echo "имя $host уже привязано к другому каталогу: $(readlink "hosts/$host")"; exit 3; }
    elif [[ -e "hosts/$host" ]]; then
      echo "hosts/$host уже есть и не ссылка"; exit 3
    else
      ln -sT "$target" "hosts/$host"   # занятое имя дает ошибку EEXIST, а не замену
      echo "имя $host привязано"
    fi
    drop_other_names "$host" ;;
  remove)
    if [[ -L "hosts/$host" ]]; then
      if [[ "$(readlink "hosts/$host")" == "$target" ]]; then rm -f -- "hosts/$host"; echo "привязка $host снята"
      else echo "hosts/$host принадлежит другому каталогу, не трогаю"; fi
    fi
    drop_other_names ""
    if [[ -d "sites/$client" && ! -L "sites/$client" ]]; then rm -rf -- "sites/$client"; echo "каталог sites/$client удален"; fi ;;
  *) echo "неизвестное действие"; exit 1 ;;
esac
REMOTE_EOF
)

run_remote() { remote bash -s -- "$BLOGS" "$@" <<<"$REMOTE"; }

if [[ "$STATE" == disabled ]]; then
  echo "Блог выключен клиентом: снимаю $HOST"
  run_remote remove "$CLIENT" "$HOST"
  exit 0
fi

# 1. DNS: имя ведет на наш адрес, без AAAA, CNAME и запрещающего CAA. Нет данных = не привязываем.
set +e
# shellcheck disable=SC2086  # команда проверки может быть из нескольких слов
dns_out=$($DNS_CHECK --host "$HOST" --ip "$IP" 2>&1); dns_rc=$?
set -e
echo "DNS: $dns_out"
[[ $dns_rc -eq 0 ]] || die "DNS имени $HOST не готов (код $dns_rc: 1 есть замечания, 3 нет данных). Ничего не выложено"

# 2. Сборка генератором. Согласование по хешу делает сам генератор: чужая или измененная статья пропускается.
SITE_OUT="$WORK/out"
gen_out=$(node "$REPO/site/client-blog.mjs" --config "$WORK/config.json" --articles "$REPO/content/$CLIENT" --out "$SITE_OUT") \
  || die "генератор блога остановился"
echo "$gen_out"
if [[ "$gen_out" =~ статей\ ([0-9]+) && "${BASH_REMATCH[1]}" == 0 ]]; then
  echo "Вышедших и согласованных статей нет: блог не выкладывается"
  exit 0
fi
DIR="$SITE_OUT/sites/$CLIENT"
[[ -s "$DIR/index.html" ]] || die "генератор не создал index.html"
[[ -z "$(find "$DIR" ! -type f ! -type d -print -quit)" ]] || die "в сборке есть ссылки или не обычные файлы"
files=$(find "$DIR" -type f | wc -l)
size=$(du -sb "$DIR" | cut -f1)
(( files <= 5000 && size <= 52428800 )) || die "сборка слишком большая ($files файлов, $size байт)"

# 3. Загрузка архива, смена каталога клиента и привязка имени.
tar --owner=0 --group=0 --numeric-owner --sort=name -C "$DIR" -cf "$WORK/blog.tar" .
sum=$(sha256sum "$WORK/blog.tar" | cut -d' ' -f1)
# shellcheck disable=SC2029  # корень и slug проверены выше, раскрытие на стороне раннера нужно
remote "umask 077; cat > '$BLOGS/.incoming-$CLIENT.tar'" < "$WORK/blog.tar"
set +e
run_remote install "$CLIENT" "$HOST" "$sum"
rc=$?
set -e
[[ $rc -eq 0 ]] || { echo "Доставка остановлена на сервере (код $rc)"; exit "$rc"; }

# 4. Проверка снаружи. Первый запрос запускает выпуск сертификата (Caddy on_demand): ждем до минуты.
ok=0
for _ in 1 2 3 4 5 6; do
  if body=$(curl -fsS --max-time 30 "https://$HOST/sitemap.xml" 2>/dev/null) && [[ "$body" == *"https://$HOST/"* ]]; then ok=1; break; fi
  sleep "${BLOG_VERIFY_SLEEP:-10}"
done
[[ $ok -eq 1 ]] || die "страницы выложены, но https://$HOST/sitemap.xml не отвечает (DNS еще обновляется или сертификат не выпущен): повторите запуск позже"
echo "Готово: https://$HOST/ отвечает, sitemap.xml на месте"
