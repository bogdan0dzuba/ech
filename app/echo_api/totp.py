"""Одноразовые коды по времени (TOTP, RFC 6238) для входа админов (Issue #64, docs/ADMIN.md, правило 5).

Только вычисления, без базы: секрет, код, сверка с окном, адрес otpauth:// и QR-код в SVG. Параметры совместимы со
всеми распространенными приложениями (Яндекс Ключ, Google Authenticator, 1Password и др.): SHA-1, 6 цифр, 30 секунд.
Код сравнивается за постоянное время; шаг, уже принятый раньше, повторно не принимается (защита от повтора кода).
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
import struct
from urllib.parse import quote

STEP = 30  # секунд на код
DIGITS = 6
WINDOW = 1  # допускается соседний шаг до и после: расхождение часов телефона до 30 секунд
SECRET_BYTES = 20  # 160 бит, как рекомендует RFC 4226
ISSUER = "Echo AI"

RECOVERY_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # без 0/o, 1/l/i: код переписывают с бумаги
_RECOVERY_LEN = 10  # 10 символов из 31: около 49 бит, перебор при пяти попытках на 15 минут невозможен

_CODE = re.compile(r"\d{%d}" % DIGITS)
_RECOVERY = re.compile(r"[%s]{%d}" % (_RECOVERY_ALPHABET, _RECOVERY_LEN))


def new_secret() -> str:
    """Секрет в base32 без знаков «=» (так его ждут приложения)."""
    return base64.b32encode(os.urandom(SECRET_BYTES)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def step_at(ts: float) -> int:
    return int(ts // STEP)


def code_at(secret: str, step: int) -> str:
    """HOTP (RFC 4226) от номера шага."""
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def normalize(code: str) -> str:
    """Пробелы и дефисы убираются (приложения показывают «123 456», коды восстановления пишутся «abcde-fghjk»)."""
    return re.sub(r"[\s\-]", "", code or "").lower()


def is_totp_code(code: str) -> bool:
    return bool(_CODE.fullmatch(code))


def is_recovery_code(code: str) -> bool:
    return bool(_RECOVERY.fullmatch(code))


def match(secret: str, code: str, ts: float, last_step: int | None) -> int | None:
    """Номер шага, которому соответствует код, или None. Шаги не позже last_step не принимаются: код, уже
    использованный для входа, второй раз не сработает, даже в пределах своих 30 секунд."""
    if not is_totp_code(code):
        return None
    current = step_at(ts)
    found = None
    for step in range(current - WINDOW, current + WINDOW + 1):
        # без раннего выхода: время сравнения не зависит от того, какой шаг совпал
        if hmac.compare_digest(code_at(secret, step), code) and (last_step is None or step > last_step):
            found = step if found is None else found
    return found


def otpauth_uri(secret: str, label: str) -> str:
    """Адрес для QR-кода. label без персональных данных: он виден только в приложении самого человека."""
    name = quote("%s:%s" % (ISSUER, label))
    return "otpauth://totp/%s?secret=%s&issuer=%s&algorithm=SHA1&digits=%d&period=%d" % (
        name, secret, quote(ISSUER), DIGITS, STEP)


def qr_svg(data: str) -> str:
    """QR-код как компактный SVG (одна фигура path). Кодировщик reportlab уже есть в зависимостях (PDF аудита)."""
    from reportlab.graphics.barcode import qrencoder

    qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    qr.addData(data)
    qr.make()
    n = qr.getModuleCount()
    quiet = 4
    size = n + 2 * quiet
    parts = []
    for row in range(n):
        for col in range(n):
            if qr.isDark(row, col):
                parts.append("M%d %dh1v1h-1z" % (col + quiet, row + quiet))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges">'
            '<rect width="%d" height="%d" fill="#fff"/><path fill="#000" d="%s"/></svg>') % (
        size, size, size, size, "".join(parts))


def new_recovery_codes() -> list[str]:
    return ["".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_LEN))
            for _ in range(RECOVERY_COUNT)]


def show_recovery(code: str) -> str:
    """Для показа человеку: две группы по пять символов."""
    return code[:5] + "-" + code[5:]


def recovery_hash(code: str) -> str:
    """У кода около 49 бит случайности: sha256 достаточно, медленный хэш не нужен (перебор ограничен блокировкой)."""
    return hashlib.sha256(("echo-totp-recovery|" + code).encode()).hexdigest()
