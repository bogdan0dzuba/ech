#!/usr/bin/env bash
# Облачная среда агента (Codex, Claude Code): Node.js из .nvmrc, Python 3.14, PostgreSQL, age и пакеты проекта (docs/CLOUD-ENV.md).
# Запускать, пока есть интернет: в шаге настройки среды. Повторный запуск безопасен. Без секретов, ключей и доступа к серверу.
set -eo pipefail
cd "$(git rev-parse --show-toplevel)"
SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo
export PATH="$HOME/.local/bin:$PATH" DEBIAN_FRONTEND=noninteractive
need=$(cat .nvmrc)

# PostgreSQL берется из Ubuntu образа: scripts/dev_check.py сам поднимает из него одноразовую базу
$SUDO apt-get update -qq || echo "часть списков пакетов не обновилась, продолжаю"
$SUDO apt-get install -y -qq --no-install-recommends postgresql age python3-pip >/dev/null

mkdir -p "$HOME/.local/bin"
# uv из образа Codex (0.7) ставит вместо 3.14 ее бета-версию, с которой API не запускается: нужен свежий
/usr/bin/python3 -m pip install -q --disable-pip-version-check --root-user-action=ignore --upgrade --target "$HOME/.uv-new" uv
ln -sf "$HOME/.uv-new/bin/uv" "$HOME/.local/bin/uv"
uv python install -q --managed-python 3.14
py=$(uv python find --managed-python 3.14)
ln -sf "$py" "$HOME/.local/bin/python3.14"; ln -sf "$py" "$HOME/.local/bin/python3"; ln -sf "$py" "$HOME/.local/bin/python"

export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
if [ -s "$NVM_DIR/nvm.sh" ]; then . "$NVM_DIR/nvm.sh"; nvm install "$need" >/dev/null; nvm alias default "$need" >/dev/null; nvm use "$need" >/dev/null
elif [ -d "/opt/node$need/bin" ]; then export PATH="/opt/node$need/bin:$PATH"; fi
node_bin=$(dirname "$(command -v node)")
case "$(node -v)" in v"$need".*) ;; *) echo "нужен Node.js $need, а стоит $(node -v)"; exit 1 ;; esac

# Шаг настройки и агент это разные оболочки: PATH сохраняется в файлы, которые читает агент. В начало .bashrc: ниже
# в нем стоит выход для неинтерактивной оболочки
line="export PATH=\"$node_bin:$HOME/.local/bin:\$PATH\" # echo-cloud"
for f in "$HOME/.bashrc" "$HOME/.profile" "$HOME/.bash_profile"; do
  [ -e "$f" ] || [ "$f" != "$HOME/.bash_profile" ] || continue
  touch "$f"; sed -i '/# echo-cloud$/d' "$f"
  if [ "$f" = "$HOME/.bashrc" ]; then printf '%s\n' "$line" | cat - "$f" > "$f.echo" && cat "$f.echo" > "$f" && rm -f "$f.echo"
  else [ -z "$(tail -c 1 "$f")" ] || echo >> "$f"; printf '%s\n' "$line" >> "$f"; fi
done
export PATH="$node_bin:$HOME/.local/bin:$PATH"

(cd web && npm ci --no-audit --no-fund --silent)
(cd site && npm ci --no-audit --no-fund --silent)
# среда Python по замкам и проверка, что база поднимается и миграции применяются
python3 scripts/dev_check.py --env -- alembic current || echo "ВНИМАНИЕ: среда Python или база не поднялась, причина выше; кабинет и сайт готовы, тесты API проверит CI"
echo "Версии: Node $(node -v), $(python3 --version), $(ls -d /usr/lib/postgresql/* | sort -V | tail -1 | sed 's#.*/#PostgreSQL #')"
