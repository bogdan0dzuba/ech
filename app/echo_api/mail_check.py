"""Ручная проверка Postbox: `python -m echo_api.mail_check АДРЕС --yes` шлет ОДНО тестовое письмо.

Запускает человек, решивший отправить письмо. Без --yes ничего не отправляется.
"""
import os
import re
import sys
from pathlib import Path

from echo_api import mail, mail_templates
from echo_api.config import get_settings

SECRETS = Path("~/.config/echo-ai/secrets.env").expanduser()
NAMES = ("POSTBOX_KEY_ID", "POSTBOX_KEY_SECRET", "POSTBOX_FROM")
LINE = re.compile(r"^(POSTBOX_KEY_ID|POSTBOX_KEY_SECRET|POSTBOX_FROM)=([A-Za-z0-9._~+/:=@-]{1,8192})$")


def load_secrets(path: Path = SECRETS) -> None:
    """Файл secrets.env не исполняется через shell (docs/set-secret.md): читаются только три строки NAME=value."""
    if all(os.getenv(n) for n in NAMES) or not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        found = LINE.match(line)
        if found and not os.getenv(found.group(1)):
            os.environ[found.group(1)] = found.group(2)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] != "--yes" or not mail.valid_address(argv[0]):
        print("Использование: python -m echo_api.mail_check АДРЕС --yes")
        return 2
    load_secrets()
    letter = mail_templates.render("test", get_settings().app_origin)
    try:
        mail.send(argv[0], letter.subject, letter.text, html=letter.html)
    except mail.MailError as e:
        print("Не отправлено: %s" % e)
        return 1
    print("Отправлено")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
