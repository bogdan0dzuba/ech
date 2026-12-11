#!/usr/bin/python3 -I
# Проверка происхождения и целостности системного обновления (решение 62, docs/SYSUPDATE.md).
# Запускает только /opt/echo/bin/echo-sysupdate от root: python3 -I /opt/echo/lib/sysupdate_verify.py verify ...
# Только стандартная библиотека и /usr/bin/openssl (проверка подписи RSA); своей криптографии нет, только кодирование ключа.
#
# verify INBOX WORK POLICY STATE
#   INBOX  каталог echo-deploy с файлами echo-ops.tar и token (им не доверяем: только чтение копий)
#   WORK   новый пустой каталог root 0700: сюда копии, затем распаковка в WORK/src
#   POLICY /etc/echo/sysupdate-policy (root): чему доверяем
#   STATE  /var/lib/echo-sysupdate/applied: последний примененный коммит (запрет отката версии)
# Успех: код 0 и строки commit=, commit_time=, run_id=, run_attempt=, event=, sha256= на stdout.
import base64
import hashlib
import json
import os
import re
import ssl
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request

MAX_TAR = 5 * 1024 * 1024
MAX_TOKEN = 16 * 1024
MAX_JWKS = 256 * 1024
OPENSSL = "/usr/bin/openssl"
POLICY_KEYS = {
    "iss", "jwks", "repository", "repository_id", "repository_owner_id", "ref",
    "workflow_ref", "environment", "events", "runner_environment", "aud_prefix",
}
MEMBER_RE = re.compile(r"^ops(/[A-Za-z0-9._-]+)*/?$")


class Refused(Exception):
    pass


def refuse(msg):
    raise Refused(msg)


def read_policy(path):
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        refuse(f"политика {path}: нужен обычный файл root без записи для других")
    pol = {}
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            k, sep, v = line.partition("=")
            if not sep or k not in POLICY_KEYS or k in pol:
                refuse(f"политика, строка {n}: неизвестный или повторный ключ")
            pol[k] = v
    missing = POLICY_KEYS - pol.keys()
    if missing:
        refuse("в политике нет: " + ", ".join(sorted(missing)))
    return pol


def safe_copy(dir_fd, src, dst, limit):
    """Копия файла, которым владеет не root: без перехода по ссылкам (ни в имени, ни в каталоге), только обычный файл, предел."""
    try:
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError as e:
        refuse(f"не открыть {os.path.basename(src)}: {e.strerror}")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            refuse(f"{os.path.basename(src)} не обычный файл")
        if st.st_size > limit:
            refuse(f"{os.path.basename(src)} больше {limit} байт")
        out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        total = 0
        h = hashlib.sha256()
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    refuse(f"{os.path.basename(src)} больше {limit} байт")
                h.update(chunk)
                os.write(out, chunk)
        finally:
            os.close(out)
    finally:
        os.close(fd)
    return h.hexdigest()


def b64url(s):
    if not re.fullmatch(r"[A-Za-z0-9_-]*", s):
        refuse("токен: недопустимые символы")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def der_len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def der(tag, body):
    return bytes([tag]) + der_len(len(body)) + body


def der_int(x):
    b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return der(0x02, b)


def rsa_pem(n, e):
    rsa_oid = der(0x06, bytes.fromhex("2a864886f70d010101"))
    alg = der(0x30, rsa_oid + b"\x05\x00")
    key = der(0x30, der_int(n) + der_int(e))
    spki = der(0x30, alg + der(0x03, b"\x00" + key))
    body = base64.encodebytes(spki).decode().replace("\n", "")
    lines = [body[i:i + 64] for i in range(0, len(body), 64)]
    return "-----BEGIN PUBLIC KEY-----\n" + "\n".join(lines) + "\n-----END PUBLIC KEY-----\n"


def load_jwks(src):
    if src.startswith("/"):  # только для проверок в CI: путь задает политика root
        with open(src, "rb") as f:
            data = f.read(MAX_JWKS + 1)
    else:
        if not src.startswith("https://"):
            refuse("jwks: только https")
        ctx = ssl.create_default_context()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
        try:
            with opener.open(src, timeout=20) as r:
                data = r.read(MAX_JWKS + 1)
        except Exception as e:  # сеть, TLS, HTTP: отказ, а не пропуск проверки
            refuse(f"ключи GitHub не получены: {type(e).__name__}")
    if len(data) > MAX_JWKS:
        refuse("jwks слишком большой")
    try:
        keys = json.loads(data)["keys"]
    except Exception:
        refuse("jwks: неверный формат")
    return keys


def verify_rs256(signing_input, sig, jwk, work):
    if jwk.get("kty") != "RSA":
        refuse("ключ не RSA")
    n = int.from_bytes(b64url(jwk["n"]), "big")
    e = int.from_bytes(b64url(jwk["e"]), "big")
    if n.bit_length() < 2048:
        refuse("ключ RSA короче 2048 бит")
    pem, data, sigf = (os.path.join(work, x) for x in ("jwk.pem", "jwt.data", "jwt.sig"))
    for path, content in ((pem, rsa_pem(n, e).encode()), (data, signing_input), (sigf, sig)):
        with open(path, "wb") as f:
            f.write(content)
    r = subprocess.run([OPENSSL, "dgst", "-sha256", "-verify", pem, "-signature", sigf, data],
                       stdin=subprocess.DEVNULL, capture_output=True, env={"PATH": "/usr/bin:/bin"})
    for p in (pem, data, sigf):
        os.unlink(p)
    if r.returncode != 0 or r.stdout.strip() != b"Verified OK":
        refuse("подпись токена не прошла проверку")


def check_token(token, jwks_keys, pol, bundle_sha256, commit, now, work):
    parts = token.split(".")
    if len(parts) != 3:
        refuse("токен: неверный формат")
    try:
        header = json.loads(b64url(parts[0]))
        claims = json.loads(b64url(parts[1]))
    except Refused:
        raise
    except Exception:
        refuse("токен: неверный JSON")
    if header.get("alg") != "RS256":
        refuse("токен: алгоритм не RS256")
    kid = header.get("kid")
    match = [k for k in jwks_keys if isinstance(k, dict) and kid is not None and k.get("kid") == kid]
    if len(match) != 1:
        refuse("токен: ключ подписи не найден среди ключей GitHub")
    verify_rs256((parts[0] + "." + parts[1]).encode(), b64url(parts[2]), match[0], work)

    def eq(name, want):
        got = claims.get(name)
        if not isinstance(got, (str, int)) or str(got) != want:
            refuse(f"токен: {name} не совпадает с политикой")

    eq("iss", pol["iss"])
    aud = claims.get("aud")
    if aud != pol["aud_prefix"] + bundle_sha256:
        refuse("токен: выдан не на этот архив (aud и sha256 копии различаются)")
    eq("repository", pol["repository"])
    eq("repository_id", pol["repository_id"])
    eq("repository_owner_id", pol["repository_owner_id"])
    eq("ref", pol["ref"])
    eq("workflow_ref", pol["workflow_ref"])
    if "job_workflow_ref" in claims:
        eq("job_workflow_ref", pol["workflow_ref"])
    if pol["environment"] != "-":
        eq("environment", pol["environment"])
    eq("runner_environment", pol["runner_environment"])
    if claims.get("event_name") not in pol["events"].split(","):
        refuse("токен: событие запуска не разрешено политикой")
    eq("sha", commit)
    if claims.get("workflow_sha", commit) != commit:
        refuse("токен: workflow_sha не совпадает с коммитом архива")
    try:
        exp, iat = int(claims["exp"]), int(claims["iat"])
        nbf = int(claims.get("nbf", iat))
    except Exception:
        refuse("токен: нет сроков")
    if not (nbf - 60 <= now < exp) or exp - iat > 3600 or iat > now + 60:
        refuse("токен: срок действия истек или неверен (проверьте время сервера)")
    return claims


def check_tar(tar_path):
    with tarfile.open(tar_path, "r:") as tf:
        members = tf.getmembers()
        if not members or len(members) > 500:
            refuse("архив: пустой или слишком много файлов")
        names = set()
        for m in members:
            if not (m.isreg() or m.isdir()):
                refuse(f"архив: {m.name} не обычный файл и не каталог")
            name = m.name.rstrip("/")
            if not MEMBER_RE.fullmatch(m.name) or ".." in name.split("/") or name in names:
                refuse("архив: недопустимое или повторное имя файла")
            names.add(name)
        for need in ("ops/BUILD", "ops/root-apply.sh"):
            if need not in names:
                refuse(f"архив: нет {need}")
        build = tf.extractfile("ops/BUILD").read(4096).decode("ascii", "strict")
    m = re.fullmatch(r"commit=([0-9a-f]{40})\ncommit_time=([0-9]{1,12})\n", build)
    if not m:
        refuse("архив: неверный ops/BUILD")
    return m.group(1), int(m.group(2))


def check_state(state_path, commit, commit_time):
    if not os.path.exists(state_path):
        return
    with open(state_path, encoding="ascii") as f:
        s = dict(line.strip().split("=", 1) for line in f if "=" in line)
    last_t = int(s.get("commit_time", "0"))
    last_c = s.get("commit", "")
    if commit_time < last_t or (commit_time == last_t and commit != last_c):
        refuse(f"откат версии запрещен: архив коммита {commit[:12]} старше примененного {last_c[:12]}")


def extract(tar_path, dest):
    os.mkdir(dest, 0o700)
    with tarfile.open(tar_path, "r:") as tf:
        tf.extractall(dest, filter="data")
    for root, dirs, files in os.walk(dest):
        for x in dirs + files:
            p = os.path.join(root, x)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                refuse("архив: после распаковки найден симлинк")
            os.chown(p, 0, 0, follow_symlinks=False)
            os.chmod(p, (st.st_mode & 0o755) | (0o755 if stat.S_ISDIR(st.st_mode) else 0o644))
    os.chown(dest, 0, 0)
    os.chmod(dest, 0o755)


def main(argv):
    if len(argv) != 5 or argv[0] != "verify":
        refuse("использование: verify INBOX WORK POLICY STATE")
    inbox, work, policy, state = argv[1:]
    if os.geteuid() != 0:
        refuse("нужен root")
    pol = read_policy(policy)
    wst = os.lstat(work)
    if not stat.S_ISDIR(wst.st_mode) or wst.st_uid != 0 or wst.st_mode & 0o077 or os.listdir(work):
        refuse("рабочий каталог должен быть новым пустым каталогом root 0700")
    tar_copy, tok_copy = os.path.join(work, "echo-ops.tar"), os.path.join(work, "token")
    try:
        dfd = os.open(inbox, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        refuse(f"не открыть каталог загрузки: {e.strerror}")
    try:
        sha = safe_copy(dfd, "echo-ops.tar", tar_copy, MAX_TAR)
        safe_copy(dfd, "token", tok_copy, MAX_TOKEN)
    finally:
        os.close(dfd)
    with open(tok_copy, encoding="ascii", errors="strict") as f:
        token = f.read().strip()
    commit, commit_time = check_tar(tar_copy)
    claims = check_token(token, load_jwks(pol["jwks"]), pol, sha, commit, int(time.time()), work)
    check_state(state, commit, commit_time)
    extract(tar_copy, os.path.join(work, "src"))
    print(f"commit={commit}\ncommit_time={commit_time}\nrun_id={int(claims.get('run_id', 0))}\n"
          f"run_attempt={int(claims.get('run_attempt', 0))}\nevent={claims.get('event_name')}\nsha256={sha}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Refused as e:
        print(f"ОТКАЗ: {e}", file=sys.stderr)
        sys.exit(2)
    except (OSError, tarfile.TarError, UnicodeError, ValueError) as e:
        print(f"ОТКАЗ: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2)
