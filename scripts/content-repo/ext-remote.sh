#!/usr/bin/env bash
# Серверная часть доставки ech-content без повторной загрузки того, что на сервере уже есть (Issue 893, docs/CONTENT-REPO.md, раздел 4).
# Запускает content-deliver.yml от echo-deploy: ssh ... "bash -s -- КОМАНДА АРГУМЕНТЫ" < этот файл. Прав root нет: состав и содержимое потом
# заново проверяет echo-ctl в своем снимке. Журнал Actions публичный: ошибки команд (в них имена клиентов и файлов) не печатаются, только
# общие строки. Вывод have содержит пути файлов, workflow пишет его в файл раннера и не печатает.
#
#   have                        первая строка «base <коммит>» (самый свежий готовый каталог), дальше «<sha256>  content/<путь>»
#                               каждого его файла по настоящим байтам на диске; готовых каталогов нет: пусто. Файл чужого владельца или
#                               группы не называется: ссылку на него не сделать или не прочтет импорт, он едет заново
#   space BYTES SHA.up-...      убрать брошенные загрузки старше часа, кроме названной (ее докачивают); место под архив и распаковку BYTES байт с запасом RESERVE; не хватает: отказ до загрузки
#   build SHA BASE|none SHA256  собрать каталог SHA из кусков SHA.up-<12 знаков SHA256>: новое из архива, остальное жесткими ссылками на
#                               файлы BASE по тому же пути (место не занимают); весь каталог сверяется с manifest.sha256 из архива.
#                               Сборки идут по одной (блокировка каталога EXT_ROOT): первая могла остаться на сервере после обрыва SSH,
#                               и вторая удалила бы ее .tmp между сверкой и переносом (Issue 1459)
set -Eeuo pipefail
exec 2>/dev/null
export LC_ALL=C
EXT=${EXT_ROOT:-/opt/echo/content-ext}
RESERVE=2147483648   # 2 ГБ остаются базе и журналам (EXT_DISK_RESERVE в ops/echo-ctl)
LOCK_WAIT=${EXT_LOCK_WAIT:-300}   # секунд ждать чужую сборку; задание целиком идет не дольше своего timeout-minutes

stop() { echo "ext-remote: $*"; exit 1; }
trap 'echo "ext-remote: команда не удалась (подробности не печатаются)"' ERR
is_sha() { [[ ${1:-} =~ ^[0-9a-f]{40}$ ]]; }

have() {
  local base
  cd "$EXT"
  base=$(find . -mindepth 1 -maxdepth 1 -type d -regextype posix-extended -regex '\./[0-9a-f]{40}' -printf '%T@ %f\n' | sort -rn | sed -n '1s/^[^ ]* //p')
  [[ -n $base ]] || return 0
  cd "$base"
  echo "base $base"
  find content -type f -uid "$(id -u)" -gid "$(stat -c %g "$EXT")" -print0 | sort -z | xargs -0 -r sha256sum --
}

space() {
  [[ ${1:-} =~ ^[0-9]{1,13}$ ]] || stop "неверный размер"
  [[ ${2:-} =~ ^[0-9a-f]{40}\.up-[0-9a-f]{12}$ ]] || stop "неверный каталог загрузки"
  find "$EXT" -mindepth 1 -maxdepth 1 -type d \( -name '*.tmp' -o -name '*.up-*' \) ! -name "$2" -mmin +60 -exec rm -rf -- {} +
  local free
  free=$(df --output=avail -B1 "$EXT" | tail -n 1 | tr -d ' ')
  [[ $free =~ ^[0-9]{1,18}$ ]] || stop "свободное место не определено"
  (( free >= 2 * $1 + RESERVE )) || stop "мало места на диске: свободно $free, нужно $((2 * $1 + RESERVE)) байт"
}

build() {
  local d t up base=${2:-} f files
  is_sha "${1:-}" || stop "неверный коммит"
  [[ $base == none ]] || is_sha "$base" || stop "неверный прошлый каталог"
  [[ ${3:-} =~ ^[0-9a-f]{64}$ ]] || stop "неверный хэш архива"
  d=$EXT/$1; t=$d.tmp; up=$d.up-${3:0:12}
  umask 027
  exec 8< "$EXT"
  flock -w "$LOCK_WAIT" 8 || stop "другая сборка еще идет"
  if [[ -e $d ]]; then
    # Загрузку удаляет только сборка, которая уже перенесла каталог из этого же архива (имя загрузки это его хэш)
    [[ ! -e $up ]] || stop "каталог коммита уже есть, а загрузка не разобрана"
    echo "каталог уже собран другим запуском из того же архива"
    return 0
  fi
  rm -rf -- "$t"; mkdir "$t"
  [[ "$(cat "$up"/p.[0-9][0-9][0-9][0-9] | sha256sum | cut -d' ' -f1)" == "$3" ]] || stop "хэш архива не совпал"
  cat "$up"/p.[0-9][0-9][0-9][0-9] | tar -xzf - -C "$t" || stop "распаковка не удалась"
  [[ -d $t/content && -f $t/reuse.list && -f $t/manifest.sha256 ]] || stop "в архиве нет каталога или списков"
  while IFS= read -r f; do
    ln -- "$EXT/$base/$f" "$t/$f" || stop "файл прошлого каталога не найден"
  done < "$t/reuse.list"
  # весь каталог, а не только новое: число файлов и хэш каждого
  files=$(find "$t/content" ! -type d | wc -l)
  [[ $files == "$(wc -l < "$t/manifest.sha256")" ]] || stop "число файлов не совпало со списком"
  if (( files > 0 )); then (cd "$t"; sha256sum -c --strict --status manifest.sha256) || stop "файлы не совпали со списком"; fi
  rm -f -- "$t/reuse.list" "$t/manifest.sha256"
  # Группа каталога (идентификатор копирования, setgid у $EXT) читает, прочие локальные пользователи нет
  chmod -R u+rwX,g+rX,g-w,o-rwx "$t"
  mv -T -- "$t" "$d"
  rm -rf -- "$up"
}

main() {
  local c=${1:-}; shift || true
  case "$c" in have|space|build) "$c" "$@" ;; *) stop "неизвестная команда" ;; esac
}
main "$@" < /dev/null   # скрипт сам приходит по stdin: команды внутри не должны его читать
