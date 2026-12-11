#!/usr/bin/env python3
# Проверки ops/sysupdate_verify.py (решение 62) на своих ключах RSA: подпись, утверждения токена, архив, откат версии.
# Нужен root (verify требует root и меняет владельца файлов). Запуск: sudo python3 ops/test_sysupdate_verify.py
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VERIFY = os.path.join(HERE, "sysupdate_verify.py")
T = tempfile.mkdtemp()
COMMIT = "a" * 40
NOW = int(time.time())
fails = []


def sh(*a, **kw):
    return subprocess.run(a, check=True, capture_output=True, **kw).stdout


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def newkey(name):
    k = os.path.join(T, name + ".pem")
    sh("openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", k)
    mod = sh("openssl", "rsa", "-in", k, "-noout", "-modulus").decode().strip().split("=", 1)[1]
    return k, {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": name, "e": "AQAB", "n": b64u(bytes.fromhex(mod))}


KEY, JWK = newkey("k1")
EVIL, _ = newkey("k2")
JWKS = os.path.join(T, "jwks.json")
with open(JWKS, "w") as f:
    json.dump({"keys": [JWK]}, f)

POLICY = os.path.join(T, "policy")
POL = {
    "iss": "https://token.actions.githubusercontent.com", "jwks": JWKS, "aud_prefix": "echo-sysupdate:",
    "repository": "bogdan0dzuba/ech", "repository_id": "1488787173", "repository_owner_id": "90786425",
    "ref": "refs/heads/main", "workflow_ref": "bogdan0dzuba/ech/.github/workflows/sysupdate.yml@refs/heads/main",
    "environment": "sysupdate", "events": "push,workflow_dispatch", "runner_environment": "github-hosted",
}


def write_policy(pol=POL, mode=0o644):
    with open(POLICY, "w") as f:
        f.write("# test\n" + "".join(f"{k}={v}\n" for k, v in pol.items()))
    os.chmod(POLICY, mode)


def bundle(commit=COMMIT, ctime=NOW - 100, extra=None, build=True, entry=True):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        def add(name, data=b"x", **kw):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = 0o755
            for k, v in kw.items():
                setattr(ti, k, v)
            tf.addfile(ti, io.BytesIO(data) if ti.isreg() else None)
        if build:
            add("ops/BUILD", f"commit={commit}\ncommit_time={ctime}\n".encode())
        if entry:
            add("ops/root-apply.sh", b"#!/bin/bash\necho ok\n")
        add("ops/systemd/echo-notify.timer", b"[Timer]\n")
        for e in extra or []:
            add(*e[:2], **(e[2] if len(e) > 2 else {}))
    return buf.getvalue()


def claims(sha256, mode="apply", **over):
    c = {
        "iss": POL["iss"], "aud": f"echo-sysupdate:{mode}:" + sha256, "repository": POL["repository"],
        "repository_id": POL["repository_id"], "repository_owner_id": POL["repository_owner_id"],
        "ref": "refs/heads/main", "workflow_ref": POL["workflow_ref"], "job_workflow_ref": POL["workflow_ref"],
        "environment": "sysupdate", "runner_environment": "github-hosted", "event_name": "push",
        "sha": COMMIT, "workflow_sha": COMMIT, "run_id": "123", "run_attempt": "1",
        "iat": NOW - 10, "nbf": NOW - 10, "exp": NOW + 290,
    }
    for k, v in over.items():
        if v is None:
            c.pop(k, None)
        else:
            c[k] = v
    return c


def token(c, key=KEY, header=None):
    h = b64u(json.dumps(header or {"alg": "RS256", "kid": "k1", "typ": "JWT"}).encode())
    p = b64u(json.dumps(c).encode())
    sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key], input=f"{h}.{p}".encode(),
                         check=True, capture_output=True).stdout
    return f"{h}.{p}.{b64u(sig)}"


def sha(b):
    import hashlib
    return hashlib.sha256(b).hexdigest()


def run(name, tar_bytes, tok, expect_ok, state=None, want=None, prep=None, mode="apply"):
    case = os.path.join(T, "c-" + name)
    inbox, work = os.path.join(case, "inbox"), os.path.join(case, "work")
    os.makedirs(inbox)
    os.mkdir(work, 0o700)
    with open(os.path.join(inbox, "echo-ops.tar"), "wb") as f:
        f.write(tar_bytes)
    with open(os.path.join(inbox, "token"), "w") as f:
        f.write(tok + "\n")
    st = os.path.join(case, "applied")
    if state:
        with open(st, "w") as f:
            f.write(state)
    if prep:
        prep(inbox, work)
    r = subprocess.run([sys.executable, "-I", VERIFY, "verify", mode, inbox, work, POLICY, st], capture_output=True, text=True)
    if os.path.isdir(inbox) and not os.path.islink(inbox) and set(os.listdir(inbox)) & {"echo-ops.tar", "token"} and not prep:
        fails.append(f"{name}: токен или архив остались в каталоге загрузки")
    ok = r.returncode == 0
    msg = (r.stdout + r.stderr).strip().replace("\n", " | ")
    if ok != expect_ok or (want and want not in msg):
        fails.append(f"{name}: ожидалось {'успех' if expect_ok else 'отказ'}{' с «' + want + '»' if want else ''}, получено: {msg}")
    else:
        print(f"ok  {name}: {msg[:110]}")
    return work


write_policy()
B = bundle()
S = sha(B)
GOOD = token(claims(S))

w = run("good", B, GOOD, True, want=f"commit={COMMIT}")
for p, m in (("src/ops/root-apply.sh", 0o100755), ("src/ops/systemd/echo-notify.timer", 0o100755)):
    st = os.lstat(os.path.join(w, p))
    if st.st_uid != 0 or st.st_mode & 0o022:
        fails.append(f"good: {p} не root или доступен на запись")
run("good-dispatch", B, token(claims(S, event_name="workflow_dispatch")), True)
run("tampered-tar", bundle(extra=[("ops/evil.sh", b"rm -rf /")]), GOOD, False, want="не на этот архив")
run("check-token-for-apply", B, token(claims(S, mode="check")), False, want="не на это действие")
run("apply-token-for-check", B, GOOD, False, mode="check", want="не на это действие")
run("check-ok", B, token(claims(S, mode="check")), True, mode="check")
run("old-aud-format", B, token(claims(S, aud="echo-sysupdate:" + S)), False, want="aud")
run("wrong-key", B, token(claims(S), key=EVIL), False, want="подпись")
run("unknown-kid", B, token(claims(S), header={"alg": "RS256", "kid": "zz"}), False, want="ключ подписи не найден")
run("alg-none", B, GOOD.rsplit(".", 1)[0].replace(GOOD.split(".")[0], b64u(b'{"alg":"none","kid":"k1"}')) + ".", False, want="RS256")
run("alg-hs256", B, token(claims(S), header={"alg": "HS256", "kid": "k1"}), False, want="RS256")
run("branch-ref", B, token(claims(S, ref="refs/heads/claude/x")), False, want="ref")
run("pr-ref", B, token(claims(S, ref="refs/pull/1/merge")), False, want="ref")
run("other-workflow", B, token(claims(S, workflow_ref="bogdan0dzuba/ech/.github/workflows/ci.yml@refs/heads/main",
                                       job_workflow_ref=None)), False, want="workflow_ref")
run("workflow-from-branch", B, token(claims(S, workflow_ref=POL["workflow_ref"].replace("main", "x"))), False, want="workflow_ref")
run("reusable-other", B, token(claims(S, job_workflow_ref="evil/repo/.github/workflows/a.yml@refs/heads/main")), False, want="job_workflow_ref")
run("fork-repo-id", B, token(claims(S, repository_id="1")), False, want="repository_id")
run("owner-id", B, token(claims(S, repository_owner_id="2")), False, want="repository_owner_id")
run("repo-name", B, token(claims(S, repository="evil/ech")), False, want="repository")
run("issuer", B, token(claims(S, iss="https://evil")), False, want="iss")
run("environment", B, token(claims(S, environment="production")), False, want="environment")
run("no-environment", B, token(claims(S, environment=None)), False, want="environment")
run("self-hosted", B, token(claims(S, runner_environment="self-hosted")), False, want="runner_environment")
run("event-pr", B, token(claims(S, event_name="pull_request")), False, want="событие")
run("sha-mismatch", B, token(claims(S, sha="b" * 40, workflow_sha="b" * 40)), False, want="sha")
run("workflow-sha", B, token(claims(S, workflow_sha="b" * 40)), False, want="workflow_sha")
run("expired", B, token(claims(S, iat=NOW - 900, nbf=NOW - 900, exp=NOW - 600)), False, want="срок")
run("long-lived", B, token(claims(S, exp=NOW + 86400)), False, want="срок")
run("aud-list", B, token(claims(S, aud=["echo-sysupdate:" + S])), False, want="не на этот архив")
run("downgrade", B, GOOD, False, state=f"commit={'c' * 40}\ncommit_time={NOW}\n", want="откат версии")
run("same-commit-rerun", B, GOOD, True, state=f"commit={COMMIT}\ncommit_time={NOW - 100}\n")
run("same-time-other", B, GOOD, False, state=f"commit={'c' * 40}\ncommit_time={NOW - 100}\n", want="откат версии")
run("newer", B, GOOD, True, state=f"commit={'c' * 40}\ncommit_time={NOW - 5000}\n")


def tok_for(b, **over):
    return token(claims(sha(b), **over))


for name, extra, want in (
    ("symlink", [("ops/link", b"", {"type": tarfile.SYMTYPE, "linkname": "/etc/shadow"})], "не обычный файл"),
    ("hardlink", [("ops/hl", b"", {"type": tarfile.LNKTYPE, "linkname": "ops/BUILD"})], "не обычный файл"),
    ("dotdot", [("ops/../etc/x", b"x")], "имя"),
    ("absolute", [("/etc/x", b"x")], "имя"),
    ("outside-ops", [("etc/x", b"x")], "имя"),
    ("fifo", [("ops/f", b"", {"type": tarfile.FIFOTYPE})], "не обычный файл"),
    ("duplicate", [("ops/BUILD", b"commit=" + b"b" * 40 + b"\ncommit_time=1\n")], "повтор"),
    ("dot-component", [("ops/./root-apply.sh", b"evil")], "имя"),
    ("hidden", [("ops/.x", b"x")], "имя"),
):
    b = bundle(extra=extra)
    run("tar-" + name, b, tok_for(b), False, want=want)
b = bundle(build=False)
run("no-build", b, tok_for(b), False, want="ops/BUILD")
b = bundle(entry=False)
run("no-entry", b, tok_for(b), False, want="root-apply.sh")


def symlink_tar(inbox, work):
    os.replace(os.path.join(inbox, "echo-ops.tar"), os.path.join(inbox, "real.tar"))
    os.symlink("real.tar", os.path.join(inbox, "echo-ops.tar"))


def fifo_token(inbox, work):
    os.unlink(os.path.join(inbox, "token"))
    os.mkfifo(os.path.join(inbox, "token"))


def big_tar(inbox, work):
    with open(os.path.join(inbox, "echo-ops.tar"), "ab") as f:
        f.truncate(6 * 1024 * 1024)


def inbox_symlink(inbox, work):
    os.rename(inbox, inbox + ".real")
    os.symlink(inbox + ".real", inbox)


def dirty_work(inbox, work):
    open(os.path.join(work, "x"), "w").close()


run("inbox-symlink", B, GOOD, False, prep=symlink_tar, want="не открыть")
run("inbox-fifo", B, GOOD, False, prep=fifo_token, want="не обычный файл")
run("inbox-big", B, GOOD, False, prep=big_tar, want="больше")
run("inbox-dir-symlink", B, GOOD, False, prep=inbox_symlink, want="каталог загрузки")
run("work-not-empty", B, GOOD, False, prep=dirty_work, want="рабочий каталог")
write_policy(mode=0o666)
run("policy-writable", B, GOOD, False, want="политика")
write_policy({**POL, "extra": "1"})
run("policy-unknown-key", B, GOOD, False, want="политика")
write_policy({k: v for k, v in POL.items() if k != "environment"})
run("policy-missing-key", B, GOOD, False, want="нет: environment")
write_policy({**POL, "jwks": "http://token.actions.githubusercontent.com/.well-known/jwks"})
run("jwks-http", B, GOOD, False, want="только https")

write_policy()
r = subprocess.run([sys.executable, "-I", VERIFY, "selftest", POLICY], capture_output=True, text=True)
if r.returncode != 0 or "selftest: ok" not in r.stdout:
    fails.append(f"selftest: {r.stdout} {r.stderr}")
else:
    print("ok  selftest")
r = subprocess.run([sys.executable, "-I", VERIFY, "verify", "deploy", T, T, POLICY, T], capture_output=True, text=True)
if r.returncode == 0:
    fails.append("неизвестное назначение принято")
shutil.rmtree(T)
if fails:
    print("\nПРОВАЛ:\n" + "\n".join(fails))
    sys.exit(1)
print("sysupdate_verify: все проверки прошли")
