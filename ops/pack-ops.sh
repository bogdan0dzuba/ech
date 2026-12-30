#!/usr/bin/env bash
# Детерминированный архив ops для сервера (workflow «Передать ops на сервер» и «Системные обновления сервера»).
# pack-ops.sh OUT.tar : архив из текущего коммита (рабочее дерево должно совпадать с коммитом) и ops/BUILD (commit, время коммита).
# ops/BUILD нужен echo-sysupdate: коммит сверяется с подписанным токеном GitHub, время коммита запрещает откат версии (решение 62).
set -euo pipefail
out=${1:?нужен путь архива}
cd "$(git rev-parse --show-toplevel)"
files=(ops/bootstrap.sh ops/deploy-switch ops/Caddyfile ops/sudoers-echo-deploy ops/fix-sudoers.sh ops/launch-setup.sh ops/echo-ctl
  ops/echo-backup ops/echo-api.service ops/echo-backup.service ops/echo-backup.timer ops/root-apply.sh
  ops/echo-sysupdate ops/sysupdate_verify.py ops/sysupdate-policy
  ops/systemd/echo-notify.service ops/systemd/echo-notify.timer ops/systemd/echo-token-health.service ops/systemd/echo-token-health.timer
  ops/systemd/echo-audit-retention.service ops/systemd/echo-audit-retention.timer
  ops/systemd/echo-ai-probe.service ops/systemd/echo-ai-probe.timer
  ops/systemd/echo-publisher.service ops/systemd/echo-publisher.timer ops/systemd/echo-ai-bots.service ops/systemd/echo-ai-bots.socket
  ops/echo-watch ops/systemd/echo-watch.service ops/systemd/echo-watch.timer
  ops/echo-upkeep ops/systemd/echo-upkeep.service ops/systemd/echo-upkeep.timer
  ops/systemd/caddy-echo.conf)
git diff --quiet HEAD -- "${files[@]}" || { echo "файлы ops отличаются от коммита: архив собирается только из коммита" >&2; exit 1; }
bash -n ops/bootstrap.sh ops/deploy-switch ops/fix-sudoers.sh ops/launch-setup.sh ops/echo-ctl ops/echo-backup ops/echo-watch ops/echo-upkeep ops/root-apply.sh ops/echo-sysupdate
stage=$(mktemp -d); trap 'rm -rf "$stage"' EXIT
for f in "${files[@]}"; do install -D -m "$( [[ -x $f ]] && echo 0755 || echo 0644 )" "$f" "$stage/$f"; done
printf 'commit=%s\ncommit_time=%s\n' "$(git rev-parse HEAD)" "$(git log -1 --format=%ct HEAD)" > "$stage/ops/BUILD"
(cd "$stage" && tar --sort=name --owner=0 --group=0 --numeric-owner --mtime='2026-01-01 00:00:00' --no-recursion -cf - ops/BUILD "${files[@]}") > "$out"
