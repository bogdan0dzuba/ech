#!/usr/bin/env bash
# Issue 336, 757, 1022: echo-ctl sync-env и gh-app-key. sync-env переносит из secrets.env в api.env только разрешенные имена (в том числе ключи
# приложения Google; Google необязателен), прочие строки api.env (их пишет root) сохраняет. Ветка status с охраной GitHub (Issue 1022).
# Ветки sync-env и status выполняются как есть; подменены только stat, chown и log. Нужен root: диск заполняется
# на своем tmpfs (Issue 1029).
set -Eeuo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "ПРОВАЛ: $*" >&2; exit 1; }
BLOCK=$(sed -n '/^  sync-env)$/,/^    log "sync-env/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$BLOCK" ]] || fail "ветка sync-env не найдена в echo-ctl"
[[ $(id -u) -eq 0 ]] || fail "нужен root (tmpfs для проверки полного диска)"
eval "$(sed -n '/^api_env_new() {/,/^}/p; /^api_env_put() {/,/^}/p; /^gh_key_split() {/,/^}/p; /^gh_key_put() {/,/^}/p; /^gh_key_file() {/,/^}/p' "$here/echo-ctl")"
[[ "$(type -t gh_key_split)$(type -t gh_key_put)$(type -t gh_key_file)" == functionfunctionfunction ]] || fail "gh_key_split, gh_key_put и gh_key_file не найдены в echo-ctl"
# Разделы 1-8 идут с прежними unit-файлами (ключ GitHub App живет в api.env), раздел 9 с новыми (Issue 824)
# shellcheck disable=SC2034  # UNIT_DIR читает gh_key_split
UNIT_DIR=$T/no-units
# shellcheck disable=SC2034  # SYSUPDATE_INPROGRESS тоже читает gh_key_split
SYSUPDATE_INPROGRESS=$T/inprogress
[[ "$(type -t api_env_new)$(type -t api_env_put)" == functionfunction ]] || fail "api_env_new и api_env_put не найдены в echo-ctl"
# shellcheck disable=SC2034  # ETC и SECRETS_SRC читает выполняемая через eval ветка sync-env
ETC=$T/etc; mkdir "$ETC"; SECRETS_SRC=$T/secrets.env
log() { :; }
die() { echo "die: $*" >&2; exit 1; }
stat() { echo "echo-deploy:600"; }                                  # проверка владельца и прав (root не нужен)
chown() { echo "$*" >> "$T/chown"; }                               # группы echo на стенде нет
sync_env() { ( set -- sync-env "$@"; eval "$BLOCK" ) 2>&1; }
eval "$(grep -E '^GH_KEY_NAME=' "$here/echo-ctl" | sed 's/   #.*$//')"
[[ $GH_KEY_NAME == ECHO_GH_APP_PRIVATE_KEY_B64 && -n $GH_KEY_RE ]] || fail "GH_KEY_NAME и GH_KEY_RE не найдены в echo-ctl"

BASE=$'YANDEX_CLIENT_ID=yid\nYANDEX_CLIENT_SECRET=ysecret\nOAUTH_STATE_KEY=0123456789abcdef0123456789abcdef\n'
GOOGLE=$'GOOGLE_CLIENT_ID=123-abc.apps.googleusercontent.com\nGOOGLE_CLIENT_SECRET=GOCSPX-a_b-c\n'
EXTRA=$'WORDSTAT_API_KEY=w\nYANDEX_SEARCH_API_KEY=ys\nYANDEX_SEARCH_FOLDER_ID=f1\nPSI_API_KEY_X=p\nGOOGLE_CLIENT_SECRET_X=x\nGOOGLE_REFRESH_TOKEN=r\nLD_PRELOAD=/x\nCONNECTION_ENCRYPTION_KEY=k\nTOKEN_ENC_KEY=t\n'
names() { cut -d= -f1 "$ETC/api.env" | sort | tr '\n' ' '; }

# 1. с ключами Google: оба попадают в api.env, чужие имена нет
printf '%s' "$BASE$GOOGLE$EXTRA" > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync_env) || fail "sync-env с Google завершился ошибкой: $out"
[[ "$(names)" == "GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "набор имен: $(names)"
grep -qx 'GOOGLE_CLIENT_SECRET=GOCSPX-a_b-c' "$ETC/api.env" || fail "значение Google не перенесено"

# 1а. PageSpeed (Issue #38): PSI_API_KEY переносится (бесплатный ключ, нужен echo-token-health), Вордстат нет
printf '%s' "$BASE"$'PSI_API_KEY=AIza-psi_key-1\nWORDSTAT_API_KEY=w\n' > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync_env) || fail "sync-env с PSI_API_KEY завершился ошибкой: $out"
[[ "$(names)" == "OAUTH_STATE_KEY PSI_API_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "PageSpeed: набор имен $(names)"
grep -qx 'PSI_API_KEY=AIza-psi_key-1' "$ETC/api.env" || fail "значение PSI_API_KEY не перенесено"
[[ "$out" != *"AIza-psi_key-1"* ]] || fail "sync-env напечатал ключ PageSpeed"

# 2. без ключей Google (подключение Google выключено, google_available=false): sync-env проходит, имен Google в api.env нет
printf '%s' "$BASE$EXTRA" > "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync_env) || fail "sync-env без Google завершился ошибкой: $out"
[[ "$(names)" == "OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "без Google набор имен: $(names)"

# 3. только одно из двух имен Google: переносится как есть (пара проверяется кодом приложения, не sync-env)
printf '%s' "$BASE"$'GOOGLE_CLIENT_ID=only-id\n' > "$SECRETS_SRC"; rm -f "$ETC/api.env"
sync_env >/dev/null || fail "одно имя Google отвергнуто"
[[ "$(names)" == "GOOGLE_CLIENT_ID OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "одно имя Google: $(names)"

# 4. недопустимые символы и повтор в значениях Google: отказ, api.env не изменен
printf 'KEEP=1\n' > "$ETC/api.env"
for bad in 'GOOGLE_CLIENT_SECRET=a b' 'GOOGLE_CLIENT_SECRET=a;id' 'GOOGLE_CLIENT_ID=$(id)' 'GOOGLE_CLIENT_ID=' "GOOGLE_CLIENT_ID=$(printf 'a%.0s' $(seq 1 301))"; do
  printf '%s' "$BASE" > "$SECRETS_SRC"; printf '%s\n' "$bad" >> "$SECRETS_SRC"
  if sync_env >/dev/null; then fail "принято значение: ${bad:0:40}"; fi
  [[ "$(cat "$ETC/api.env")" == "KEEP=1" ]] || fail "api.env изменен после отказа: ${bad:0:40}"
done
printf '%s' "$BASE$GOOGLE" > "$SECRETS_SRC"; printf 'GOOGLE_CLIENT_ID=dup\n' >> "$SECRETS_SRC"
if sync_env >/dev/null; then fail "повтор GOOGLE_CLIENT_ID принят"; fi

# 5. GitHub App (Issue #757, решение 819): секрет клиента OAuth переносится из secrets.env; закрытый ключ из secrets.env НЕ берется
# (его читает ключ CI), а строка ключа, записанная в api.env командой gh-app-key, при sync-env сохраняется
KEYB64=$(printf -- '-----BEGIN RSA PRIVATE KEY-----\n%s\n-----END RSA PRIVATE KEY-----\n' "$(head -c 1200 /dev/zero | base64 -w0)" | base64 -w0)
GHS=$'ECHO_GH_APP_CLIENT_SECRET=0123456789abcdef0123456789abcdef01234567\n'
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"; printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYB64" >> "$SECRETS_SRC"; rm -f "$ETC/api.env"
out=$(sync_env) || fail "sync-env с GitHub App завершился ошибкой: $out"
[[ "$(names)" == "ECHO_GH_APP_CLIENT_SECRET OAUTH_STATE_KEY YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "ключ GitHub App взят из secrets.env или секрет потерян: $(names)"
printf 'OLD=1\nECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYB64" > "$ETC/api.env"
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"
out=$(sync_env) || fail "sync-env при ключе в api.env завершился ошибкой: $out"
[[ "$(names)" == "ECHO_GH_APP_CLIENT_SECRET ECHO_GH_APP_PRIVATE_KEY_B64 OAUTH_STATE_KEY OLD YANDEX_CLIENT_ID YANDEX_CLIENT_SECRET " ]] || fail "ключ GitHub App или прочая строка не сохранены при sync-env: $(names)"
grep -qx "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64" "$ETC/api.env" || fail "ключ GitHub App сохранен не целиком"
for badline in "ECHO_GH_APP_PRIVATE_KEY_B64=${KEYB64:0:500}" "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64"$'\nECHO_GH_APP_PRIVATE_KEY_B64='"$KEYB64"; do
  printf '%s\n' "$badline" > "$ETC/api.env"; before=$(cat "$ETC/api.env")
  if sync_env >/dev/null; then fail "принята испорченная строка ключа в api.env: ${badline:0:40}"; fi
  [[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "api.env изменен после отказа"
done
printf 'KEEP=1\n' > "$ETC/api.env"
printf '%s' "$BASE" > "$SECRETS_SRC"; printf 'ECHO_GH_APP_CLIENT_SECRET=%s\n' "$KEYB64" >> "$SECRETS_SRC"
if sync_env >/dev/null; then fail "принят секрет GitHub App длиннее 300"; fi

# 5а. gh-app-key: ключ из stdin в api.env, прочие строки не трогаются, повтор заменяет; не base64 и не PEM отвергаются
GBLOCK=$(sed -n '/^  gh-app-key)$/,/^    log "gh-app-key/p' "$here/echo-ctl" | sed '1d; $ s/ ;;$//')
[[ -n "$GBLOCK" ]] || fail "ветка gh-app-key не найдена в echo-ctl"
ghkey() { ( set -- gh-app-key; eval "$GBLOCK" ) 2>&1; }
printf 'A=1\nECHO_GH_APP_PRIVATE_KEY_B64=old\nB=2\n' > "$ETC/api.env"
out=$(printf '%s\n' "$KEYB64" | ghkey) || fail "gh-app-key отверг ключ: $out"
[[ "$out" != *"$KEYB64"* && "$out" != *"BEGIN"* ]] || fail "gh-app-key напечатал ключ"
[[ "$(grep -c '^ECHO_GH_APP_PRIVATE_KEY_B64=' "$ETC/api.env")" == 1 ]] || fail "ключ в api.env не один"
grep -qx "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64" "$ETC/api.env" || fail "ключ не записан"
grep -qx 'A=1' "$ETC/api.env" && grep -qx 'B=2' "$ETC/api.env" || fail "прочие строки api.env потеряны"
NOTPEM=$(head -c 1500 /dev/zero | base64 -w0)
for bad in "" "-----BEGIN RSA PRIVATE KEY-----" "${KEYB64:0:500}" "$NOTPEM" "${KEYB64}\$(id)"; do
  before=$(cat "$ETC/api.env")
  if printf '%s\n' "$bad" | ghkey >/dev/null; then fail "gh-app-key принял: ${bad:0:40}"; fi
  [[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "api.env изменен после отказа gh-app-key"
done
ln -s "$T/secrets.env" "$T/link"; ETC_SAVE=$ETC; ETC=$T/etc2; mkdir "$ETC"; ln -s "$T/link" "$ETC/api.env"
if printf '%s\n' "$KEYB64" | ghkey >/dev/null; then fail "gh-app-key записал через ссылку api.env"; fi
ETC=$ETC_SAVE

# 6. нет обязательных имен Яндекса: Google их не заменяет
printf '%s' "$GOOGLE" > "$SECRETS_SRC"
if sync_env >/dev/null; then fail "принят secrets.env без Яндекса"; fi

# 7. Issue 1022: строки api.env вне списка (их пишет root) sync-env переносит как есть, после имен списка; имена списка только из
# secrets.env (прежнее значение заменяется, удаленное из secrets.env пропадает); Вордстат и выдача Яндекса (решение 1049), комментарии и пустые строки убираются
GUARD=$'ECHO_GH_GUARDED_ACCOUNTS=111,222\nECHO_GH_GUARDED_REPO_IDS=333\nECHO_GH_PROTECTED_REPO_IDS=444\n'
logf=$T/log; log() { echo "log: $*" >> "$logf"; }
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"
{ printf '# комментарий root\n\nYANDEX_CLIENT_ID=old-yid\nPOSTBOX_KEY_ID=old-postbox\n%s' "$GUARD"
  printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\nWORDSTAT_API_KEY=w-old\nYANDEX_SEARCH_API_KEY=ys-old\nOTHER_ROOT_X=val1\nECHO_EMPTY=\n  ;другой комментарий\n' "$KEYB64"; } > "$ETC/api.env"
: > "$logf"; out=$(sync_env) || fail "sync-env с прежними строками root завершился ошибкой: $out"
expect="$BASE${GHS}${GUARD}ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64"$'\nOTHER_ROOT_X=val1\nECHO_EMPTY='
[[ "$(cat "$ETC/api.env")" == "$expect" ]] || fail "api.env после sync-env с прежними строками: $(cut -c1-60 "$ETC/api.env")"
grep -q 'old-yid\|old-postbox\|w-old\|ys-old\|YANDEX_SEARCH' "$ETC/api.env" && fail "прежнее значение имени списка или платный ключ (Вордстат, выдача) перенесены"
[[ "$(command stat -c %a "$ETC/api.env")" == 640 ]] || fail "права api.env: $(command stat -c %a "$ETC/api.env")"
grep -qF 'сохранены из прежнего api.env: ECHO_GH_GUARDED_ACCOUNTS ECHO_GH_GUARDED_REPO_IDS ECHO_GH_PROTECTED_REPO_IDS ECHO_GH_APP_PRIVATE_KEY_B64 ECHO_EMPTY, прочих имен: 1; убрано строк платных ключей: 2' "$logf" || fail "журнал sync-env: $(cat "$logf")"
for secret in 111 222 333 444 val1 OTHER_ROOT_X "${KEYB64:0:40}" yid ysecret 0123456789abcdef; do
  grep -q -- "$secret" "$logf" && fail "sync-env напечатал в журнал значение или чужое имя: $secret"
done
# повторный запуск ничего не меняет
before=$(cat "$ETC/api.env"); sync_env >/dev/null || fail "повторный sync-env завершился ошибкой"
[[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "повторный sync-env изменил api.env"
# повтор имени списка или Вордстата в прежнем api.env не мешает (их значения заменяются или убираются)
printf 'YANDEX_CLIENT_ID=a\nYANDEX_CLIENT_ID=b\nWORDSTAT_X=1\nWORDSTAT_X=2\n%s' "$GUARD" > "$ETC/api.env"
sync_env >/dev/null || fail "повтор имени списка в прежнем api.env отвергнут"
[[ "$(cat "$ETC/api.env")" == "$BASE$GHS${GUARD%$'\n'}" ]] || fail "api.env при повторе имени списка: $(cat "$ETC/api.env")"

# 7а. отказ без изменения api.env: строка, которую systemd прочел бы иначе (продолжение, кавычки, пробелы), повтор переносимого имени
bads=(
  $'ECHO_GH_GUARDED_REPO_IDS=333\\\nECHO_GH_GUARDED_ACCOUNTS=1'
  $'# выключено \\\nECHO_GH_GUARDED_REPO_IDS=333'
  $'YANDEX_CLIENT_ID="abc\nECHO_GH_GUARDED_REPO_IDS=333\nYANDEX_CLIENT_SECRET=x"'
  'ECHO_GH_GUARDED_REPO_IDS="333"'
  "ECHO_GH_GUARDED_REPO_IDS='333'"
  $'# выключено\rECHO_GH_GUARDED_REPO_IDS=333\nECHO_GH_GUARDED_ACCOUNTS=1'
  $';x\rECHO_GH_PROTECTED_REPO_IDS=777'
  $'ECHO_GH_GUARDED_REPO_IDS=333\tx'
  ' ECHO_GH_GUARDED_REPO_IDS=333'
  'ECHO_GH_GUARDED_REPO_IDS =333'
  'export ECHO_GH_GUARDED_REPO_IDS=333'
  'ECHO_GH_GUARDED_REPO_IDS'
  'ECHO_X=$(id)'
  $'ECHO_GH_GUARDED_REPO_IDS=333\r'
  $'ECHO_GH_GUARDED_REPO_IDS=333\nECHO_GH_GUARDED_REPO_IDS=444'
  "ECHO_X=$(printf 'a%.0s' $(seq 1 4097))"
)
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"
for bad in "${bads[@]}"; do
  printf '%s\n' "$bad" > "$ETC/api.env"; before=$(cat "$ETC/api.env")
  if sync_env >/dev/null; then fail "принята строка api.env: ${bad:0:60}"; fi
  [[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "api.env изменен после отказа: ${bad:0:60}"
done
# NUL: bash выбросил бы его и перенес другой номер (33<NUL>3 -> 333)
printf 'ECHO_GH_GUARDED_REPO_IDS=33\0003\n' > "$ETC/api.env"; cp "$ETC/api.env" "$T/before.bin"
if sync_env >/dev/null; then fail "принят api.env с NUL"; fi
cmp -s "$ETC/api.env" "$T/before.bin" || fail "api.env изменен после отказа на NUL"
# имена не ECHO_* не попадают в публичный журнал и в отказах
for bad in $'MY_PRIVATE_X=a"b' $'MY_PRIVATE_X=1\nMY_PRIVATE_X=2'; do
  printf '%s\n' "$bad" > "$ETC/api.env"
  if out=$(sync_env); then fail "принята строка: ${bad:0:30}"; fi
  [[ "$out" != *MY_PRIVATE_X* ]] || fail "отказ напечатал чужое имя: $out"
done
printf 'ECHO_X=%s\n' "$(printf 'a%.0s' $(seq 1 4096))" > "$ETC/api.env"
sync_env >/dev/null || fail "значение длиной 4096 отвергнуто"
# пробелы внутри значения (systemd и gh_guard читают «111, 222») и последняя строка без перевода строки переносятся как есть
printf 'ECHO_GH_GUARDED_ACCOUNTS=111, 222\nECHO_GH_GUARDED_REPO_IDS=333' > "$ETC/api.env"
sync_env >/dev/null || fail "значение с пробелом после запятой или последняя строка без перевода строки отвергнуты"
[[ "$(cat "$ETC/api.env")" == "$BASE$GHS"$'ECHO_GH_GUARDED_ACCOUNTS=111, 222\nECHO_GH_GUARDED_REPO_IDS=333' ]] || fail "пробелы или последняя строка: $(cat "$ETC/api.env")"
# api.env ссылка или каталог: отказ, цель ссылки не читается и не меняется
rm -f "$ETC/api.env"; printf 'ECHO_GH_GUARDED_REPO_IDS=999\n' > "$T/target"; ln -s "$T/target" "$ETC/api.env"
if sync_env >/dev/null; then fail "sync-env принял ссылку api.env"; fi
[[ -L "$ETC/api.env" && "$(cat "$T/target")" == "ECHO_GH_GUARDED_REPO_IDS=999" ]] || fail "ссылка api.env или ее цель изменены"
rm -f "$ETC/api.env"; mkdir "$ETC/api.env"
if sync_env >/dev/null; then fail "sync-env принял каталог api.env"; fi
rmdir "$ETC/api.env"

# 7б. Issue 1029: api.env заменяется переименованием, сбой на любом шаге оставляет прежний файл целиком и не оставляет временных.
# Диск заполнен по-настоящему: свой tmpfs; места нет совсем и есть одна страница (файл обрывается на середине).
printf '%s' "$BASE" > "$SECRETS_SRC"
FULL=$T/full; mkdir "$FULL"; mount -t tmpfs -o size=64k,mode=755 tmpfs "$FULL"; trap 'umount "$FULL" 2>/dev/null; rm -rf "$T"' EXIT
ETC_SAVE=$ETC; ETC=$FULL
OLD="${GUARD}ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64"$'\n'"ECHO_LONG=$(printf 'a%.0s' $(seq 1 4000))"
key_env() { printf '%s\n' "$KEYB64" | ghkey; }
only_api_env() { [[ "$(find "$ETC" -mindepth 1 ! -name filler -printf '%f\n')" == api.env ]]; }
MID="${GUARD}ECHO_LONG=$(printf 'a%.0s' $(seq 1 3000))"   # прочие строки помещаются в страницу, ключ уже нет
for case in "0 $OLD" "4096 $OLD" "0 YANDEX_CLIENT_ID=old" "4096 $MID"; do
  free=${case%% *} old=${case#* }
  for run in sync_env key_env; do
    [[ "$run$old" != "sync_env$MID" ]] || continue   # у sync-env эти строки помещаются
    rm -f "$ETC/filler"; printf '%s\n' "$old" > "$ETC/api.env"; before=$(command stat -c '%i %a' "$ETC/api.env")
    cat /dev/zero > "$ETC/filler" 2>/dev/null || true
    truncate -s "$(( $(command stat -c %s "$ETC/filler") - free ))" "$ETC/filler"
    [[ "$(( $(command stat -f -c '%a * %S' "$ETC") ))" == "$free" ]] || fail "стенд: свободно не $free"
    if out=$($run); then fail "$run при полном диске ($free) прошел"; fi
    [[ "$out" == *"api.env не изменен"* ]] || fail "$run при полном диске ($free): $out"
    [[ "$(cat "$ETC/api.env")" == "$old" && "$(command stat -c '%i %a' "$ETC/api.env")" == "$before" ]] || fail "$run при полном диске ($free): api.env изменен"
    only_api_env || fail "$run при полном диске ($free): остался временный файл"
  done
done
rm -f "$ETC/filler"
for run in sync_env key_env; do
  for step in chown chmod sync mv; do   # сбой каждого шага замены
    printf '%s\n' "$OLD" > "$ETC/api.env"
    if ( eval "$step() { return 1; }"; $run >/dev/null ); then fail "$run: сбой $step не замечен"; fi
    [[ "$(cat "$ETC/api.env")" == "$OLD" ]] && only_api_env || fail "$run: сбой $step изменил api.env или оставил временный файл"
  done
  : > "$T/chown"; exec 5< "$ETC/api.env"; inode=$(command stat -c %i "$ETC/api.env")
  : > "$ETC/.api.env.killed"   # остаток оборванного прошлого запуска убирается
  $run >/dev/null || fail "$run после освобождения места завершился ошибкой"
  [[ "$(cat <&5)" == "$OLD" && "$(command stat -c %i "$ETC/api.env")" != "$inode" ]] || fail "$run пишет поверх файла, а не переименованием"
  exec 5<&-
  [[ "$(command stat -c %a "$ETC/api.env")" == 640 ]] && grep -q '^root:echo -- ' "$T/chown" && only_api_env || fail "$run: права, владелец или временный файл"
  grep -qx 'ECHO_GH_GUARDED_REPO_IDS=333' "$ETC/api.env" && grep -qx "ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64" "$ETC/api.env" || fail "$run потерял строки root"
done
printf '%s\n' "$OLD" > "$ETC/api.env"
if ( grep() { return 2; }; key_env >/dev/null ); then fail "gh-app-key: сбой чтения прежних строк не замечен"; fi
[[ "$(cat "$ETC/api.env")" == "$OLD" ]] && only_api_env || fail "gh-app-key: сбой чтения изменил api.env"
ETC=$ETC_SAVE

# 8. status (Issue 1022): число номеров ECHO_GH_GUARDED_* и ECHO_GH_PROTECTED_REPO_IDS в api.env, без самих номеров
eval "$(sed -n '/^paid_access_mode() {/,/^}/p' "$here/echo-ctl")"
eval "$(sed -n '/^# BEGIN PUBLIC_SWITCHES$/,/^switch_value_ok() /p' "$here/echo-ctl")"   # перечень выключателей: status обходит его
STATUS=$(sed -n '/^    echo "== несекретные настройки/,/^    echo "== копии"/p' "$here/echo-ctl" | sed '$d')
grep -q 'ECHO_GH_GUARDED_REPO_IDS' <<< "$STATUS" || fail "в status нет ECHO_GH_GUARDED_REPO_IDS (или раздел изменился)"
status() { ( eval "$STATUS" ) 2>&1; }
printf 'ECHO_GH_GUARDED_ACCOUNTS=111, 222 ,111\nECHO_GH_GUARDED_REPO_IDS=333,abc,,0444,5\nECHO_GH_PROTECTED_REPO_IDS=777\n' > "$ETC/api.env"; rm -f "$ETC/api-public.env"
out=$(status)
for want in 'ECHO_GH_GUARDED_ACCOUNTS в api.env: задан, номеров: 2' 'ECHO_GH_GUARDED_REPO_IDS в api.env: задан, номеров: 2, неверных частей: 2' 'ECHO_GH_PROTECTED_REPO_IDS в api.env: задан, номеров: 1'; do
  grep -qxF "$want" <<< "$out" || fail "status: нет строки «$want»: $out"
done
for secret in 111 222 333 0444 777 abc; do grep -q -- "$secret" <<< "$out" && fail "status напечатал номер: $secret"; done
printf 'ECHO_GH_PROTECTED_REPO_IDS=888\n' > "$ETC/api-public.env"; out=$(status)
grep -qxF 'ECHO_GH_PROTECTED_REPO_IDS в api.env: задан, номеров: 1 (не действует: задан в api-public.env)' <<< "$out" || fail "status: не отмечено, что api-public.env заменяет значение: $out"
# повтор строки: как systemd, действует последняя
printf 'ECHO_GH_GUARDED_ACCOUNTS=1,2,3\nECHO_GH_GUARDED_ACCOUNTS=4\n' > "$ETC/api.env"; out=$(status)
grep -qxF 'ECHO_GH_GUARDED_ACCOUNTS в api.env: задан, номеров: 1' <<< "$out" || fail "status: при повторе взята не последняя строка: $out"
# api.env ссылка: status ее не читает
mv "$ETC/api.env" "$T/real.env"; ln -s "$T/real.env" "$ETC/api.env"; out=$(status)
grep -qxF 'ECHO_GH_GUARDED_ACCOUNTS в api.env: не задан' <<< "$out" || fail "status прочел api.env через ссылку: $out"
rm -f "$ETC/api.env"
printf 'OTHER=1\nECHO_GH_GUARDED_ACCOUNTS=\nECHO_GH_GUARDED_REPO_IDS= , \n' > "$ETC/api.env"; rm -f "$ETC/api-public.env"; out=$(status)
for n in ECHO_GH_GUARDED_ACCOUNTS ECHO_GH_GUARDED_REPO_IDS ECHO_GH_PROTECTED_REPO_IDS; do
  grep -qxF "$n в api.env: не задан" <<< "$out" || fail "status: пустое значение $n не «не задан»: $out"
done
# строки status проходят фильтр публичного журнала как есть, номера в старом виде NAME=значение нет
red=$(printf '== несекретные настройки (режим)\nECHO_GH_GUARDED_REPO_IDS в api.env: задан, номеров: 2, неверных частей: 1\nECHO_GH_PROTECTED_REPO_IDS в api.env: задан, номеров: 1 (не действует: задан в api-public.env)\nECHO_GH_PROTECTED_REPO_IDS: задан, номеров: 3\nECHO_GH_GUARDED_ACCOUNTS в api.env: 12345\nECHO_GH_GUARDED_REPO_IDS=67890\nECHO_GH_GUARDED_REPO_IDS в api.env: задан, номеров: 2, 24680\nECHO_GH_PROTECTED_REPO_IDS: задан, номеров: 1 13579\n' | "$here/redact-status.sh")
for want in 'ECHO_GH_GUARDED_REPO_IDS в api.env: задан, номеров: 2, неверных частей: 1' 'ECHO_GH_PROTECTED_REPO_IDS в api.env: задан, номеров: 1 (не действует: задан в api-public.env)' 'ECHO_GH_PROTECTED_REPO_IDS: задан, номеров: 3'; do
  grep -qxF "$want" <<< "$red" || fail "redact-status скрыл строку status «$want»: $red"
done
grep -q '12345\|67890\|24680\|13579' <<< "$red" && fail "redact-status пропустил номер: $red"
# 9. Issue 824: ключ GitHub App лежит в github-app.env, только когда его читают все три службы; ни на одном шаге ключ не теряется
printf '%s' "$BASE$GHS" > "$SECRETS_SRC"; ETC=$T/etc9; mkdir "$ETC"; logf=$T/log9; : > "$logf"
KEYOLD=$(printf -- '-----BEGIN RSA PRIVATE KEY-----\n%s\n-----END RSA PRIVATE KEY-----\n' "$(head -c 1200 /dev/zero | tr '\0' 'x' | base64 -w0)" | base64 -w0)
GF=$ETC/github-app.env; GL="ECHO_GH_APP_PRIVATE_KEY_B64=$KEYB64"
in_api() { grep -q '^ECHO_GH_APP_PRIVATE_KEY_B64=' "$ETC/api.env"; }
new_units() {  # свежий каталог с unit-файлами из репозитория
  UNIT_DIR=$(mktemp -d "$T/units.XXXXXX")
  cp "$here/echo-api.service" "$here/systemd/echo-publisher.service" "$here/systemd/echo-token-health.service" "$UNIT_DIR/"
}
for off in echo-api echo-publisher echo-token-health; do   # хоть одна служба с прежним файлом, без файла или со ссылкой: ключ остается в api.env
  for how in old none link comment; do
    new_units
    case $how in
      old) sed -i '/github-app\.env/d' "$UNIT_DIR/$off.service" ;;
      none) mv "$UNIT_DIR/$off.service" "$UNIT_DIR/$off.absent" ;;
      link) mv "$UNIT_DIR/$off.service" "$UNIT_DIR/$off.real"; ln -s "$UNIT_DIR/$off.real" "$UNIT_DIR/$off.service" ;;
      comment) sed -i 's/^EnvironmentFile=-\/etc\/echo\/github-app\.env$/#&/' "$UNIT_DIR/$off.service" ;;
    esac
    printf '%s\n' "$GL" > "$ETC/api.env"
    sync_env >/dev/null || fail "sync-env при $off ($how) завершился ошибкой"
    grep -qxF "$GL" "$ETC/api.env" && [[ ! -e $GF ]] || fail "$off ($how) не читает github-app.env, а ключ ушел из api.env"
    printf '%s\n' "$KEYB64" | ghkey >/dev/null && grep -qxF "$GL" "$ETC/api.env" && [[ ! -e $GF ]] || fail "gh-app-key при $off ($how) пишет не туда"
  done
done
# обновление сервера еще идет и может вернуть прежние unit-файлы: ключ не переносится, а уже перенесенный возвращается
new_units; : > "$SYSUPDATE_INPROGRESS"; printf '%s\n' "$GL" > "$ETC/api.env"
sync_env >/dev/null && in_api && [[ ! -e $GF ]] || fail "sync-env перенес ключ во время обновления сервера"
printf 'A=1\n' > "$ETC/api.env"; printf '%s\n' "$GL" > "$GF"
sync_env >/dev/null && grep -qxF "$GL" "$ETC/api.env" || fail "sync-env не вернул ключ во время обновления сервера"
mv "$SYSUPDATE_INPROGRESS" "$T/inprogress.done"; mv "$GF" "$T/gf.done"
# ответ gh_key_split меняется посреди команды (началось обновление сервера, не запустился grep): ключ все равно остается в одном из файлов
eval "real_$(declare -f gh_key_split)"
for flip in 1 0; do   # какой ответ приходит со второго вопроса
  new_units; : > "$T/asked"; printf 'A=1\n%s\nB=2\n' "$GL" > "$ETC/api.env"; printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYOLD" > "$GF"
  (( flip )) || sed -i '/github-app\.env/d' "$UNIT_DIR/echo-api.service"
  ( gh_key_split() { [[ ! -s $T/asked ]] || return "$flip"; echo x >> "$T/asked"; real_gh_key_split; }; sync_env ) >/dev/null || fail "sync-env при смене ответа gh_key_split ($flip)"
  [[ -s $T/asked ]] || fail "gh_key_split не вызывался"
  if (( flip )); then [[ "$(cat "$GF")" == "$GL" ]] && ! in_api || fail "ключ потерян: ответ gh_key_split сменился на отказ посреди sync-env"
  else grep -qxF "$GL" "$ETC/api.env" || fail "ключ потерян: ответ gh_key_split сменился на согласие посреди sync-env"; fi
done
mv "$GF" "$T/gf.done"
# все службы новые: перенос, прочие строки на месте, повтор ничего не меняет, значение не печатается
new_units; : > "$T/chown"; : > "$logf"
printf '%s%s\nOTHER_ROOT_X=val1\n' "$GUARD" "$GL" > "$ETC/api.env"
out=$(sync_env) || fail "перенос ключа: $out"
[[ "$(cat "$GF")" == "$GL" && "$(command stat -c %a "$GF")" == 600 ]] && grep -q '^root:root -- .*github-app' "$T/chown" || fail "github-app.env: содержимое, права или владелец"
[[ "$(cat "$ETC/api.env")" == "$BASE$GHS${GUARD}OTHER_ROOT_X=val1" ]] || fail "api.env после переноса: $(cut -c1-60 "$ETC/api.env")"
grep -q 'перенесен из api.env в github-app.env' "$logf" || fail "перенос не назван в журнале"
! grep -qF "${KEYB64:0:40}" "$logf" && [[ "$out" != *"${KEYB64:0:40}"* ]] || fail "ключ напечатан при переносе"
before=$(cat "$ETC/api.env"); sync_env >/dev/null || fail "повторный sync-env после переноса"
[[ "$(cat "$ETC/api.env")" == "$before" && "$(cat "$GF")" == "$GL" ]] || fail "повторный sync-env изменил файлы"
# строка в api.env (ее писала прежняя версия) свежее github-app.env
printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYOLD" > "$GF"; printf '%s\n' "$GL" > "$ETC/api.env"
sync_env >/dev/null || fail "перенос поверх старого ключа"; [[ "$(cat "$GF")" == "$GL" ]] && ! in_api || fail "старый github-app.env не заменен ключом из api.env"
# испорченный или повторенный ключ: отказ, оба файла прежние
for badline in "${GL:0:500}" "$GL"$'\n'"$GL"; do
  printf '%s\n' "$badline" > "$ETC/api.env"; printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYOLD" > "$GF"
  if sync_env >/dev/null; then fail "испорченная строка ключа принята при переносе"; fi
  [[ "$(cat "$ETC/api.env")" == "$badline" && "$(cat "$GF")" == *"$KEYOLD" ]] || fail "отказ изменил файлы"
done
# gh-app-key: новый ключ в github-app.env, прежняя строка из api.env убрана (она перекрыла бы новый), прочие строки на месте
printf 'A=1\nECHO_GH_APP_PRIVATE_KEY_B64=%s\nB=2\n' "$KEYOLD" > "$ETC/api.env"; : > "$logf"
printf '%s\n' "$KEYB64" | ghkey >/dev/null || fail "gh-app-key с новыми unit-файлами"
[[ "$(cat "$GF")" == "$GL" && "$(cat "$ETC/api.env")" == $'A=1\nB=2' ]] || fail "gh-app-key: файлы после записи"
inode=$(command stat -c %i "$ETC/api.env"); printf '%s\n' "$KEYOLD" | ghkey >/dev/null || fail "gh-app-key: замена ключа"
[[ "$(cat "$GF")" == *"$KEYOLD" && "$(command stat -c %i "$ETC/api.env")" == "$inode" ]] || fail "замена ключа не записана или зря переписан api.env"
# сбой любого шага записи github-app.env: api.env с ключом цел, временных файлов нет
for run in sync_env key_env; do
  for step in chown chmod sync mv; do
    printf 'A=1\n%s\n' "$GL" > "$ETC/api.env"; printf 'ECHO_GH_APP_PRIVATE_KEY_B64=%s\n' "$KEYOLD" > "$GF"
    if ( eval "$step() { return 1; }"; $run >/dev/null ); then fail "$run: сбой $step при записи github-app.env не замечен"; fi
    [[ "$(cat "$ETC/api.env")" == $'A=1\n'"$GL" && "$(cat "$GF")" == *"$KEYOLD" ]] || fail "$run: сбой $step изменил файлы"
    [[ -z "$(find "$ETC" -name '.*env.*')" ]] || fail "$run: сбой $step оставил временный файл"
  done
done
# откат: unit-файлы снова прежние, ключ возвращается в api.env (в GitHub его копии уже нет)
sync_env >/dev/null && ! in_api || fail "подготовка отката"
sed -i '/github-app\.env/d' "$UNIT_DIR/echo-api.service"; : > "$logf"
sync_env >/dev/null || fail "sync-env после отката unit-файлов"
[[ "$(grep -c "^ECHO_GH_APP_PRIVATE_KEY_B64=" "$ETC/api.env")" == 1 ]] && grep -qxF "$GL" "$ETC/api.env" || fail "ключ не вернулся в api.env"
grep -q 'возвращен из github-app.env в api.env' "$logf" || fail "возврат не назван в журнале"
before=$(cat "$ETC/api.env"); sync_env >/dev/null && [[ "$(cat "$ETC/api.env")" == "$before" ]] || fail "повтор после возврата изменил api.env"
for bad in "" "${GL:0:400}" "$GL"$'\n'"X=1" "OTHER=$KEYB64"; do   # вернуть нечего: отказ виден, а не тихая потеря ключа
  printf 'A=1\n' > "$ETC/api.env"; printf '%s\n' "$bad" > "$GF"
  if sync_env >/dev/null; then fail "испорченный github-app.env принят: ${bad:0:20}"; fi
  [[ "$(cat "$ETC/api.env")" == A=1 ]] || fail "отказ изменил api.env"
done
# github-app.env ссылка или каталог: отказ, ключ в api.env цел; api.env нет: ключ все равно записан
for how in link dir none; do
  new_units; ETC=$T/etc9-$how; GF=$ETC/github-app.env; mkdir "$ETC"
  case $how in link) ln -s "$T/elsewhere" "$GF" ;; dir) mkdir "$GF" ;; esac
  if [[ $how == none ]]; then
    printf '%s\n' "$KEYB64" | ghkey >/dev/null && [[ "$(cat "$GF")" == "$GL" && ! -e $ETC/api.env ]] || fail "gh-app-key без api.env"
    continue
  fi
  printf '%s\n' "$GL" > "$ETC/api.env"
  if sync_env >/dev/null; then fail "принят github-app.env вида $how"; fi
  in_api && [[ ! -e $T/elsewhere ]] || fail "отказ на $how изменил файлы"
done
# ключ получают ровно три службы; прочие, которые читают api.env, github-app.env не подключают
[[ "$(grep -l '^EnvironmentFile=.*github-app\.env' "$here"/*.service "$here"/systemd/*.service | xargs -n1 basename | sort | tr '\n' ' ')" == "echo-api.service echo-publisher.service echo-token-health.service " ]] || fail "github-app.env подключен не у тех служб"
for u in "$here/echo-api.service" "$here/systemd/echo-publisher.service" "$here/systemd/echo-token-health.service"; do
  [[ "$(grep '^EnvironmentFile=' "$u" | grep -A1 'github-app\.env$' | tail -n 1)" == 'EnvironmentFile=-/etc/echo/api.env' ]] || fail "$u: github-app.env не прямо перед api.env"
done

echo "echo-ctl sync-env: все проверки прошли"
