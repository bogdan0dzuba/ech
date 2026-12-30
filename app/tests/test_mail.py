import io
import re
import smtplib
from email.generator import BytesGenerator
from html import unescape

import pytest

from echo_api import email_auth, mail, mail_check, mail_templates

CFG = mail.MailConfig("key-id", "key-secret", "noreply@echo-ai.tech")
OFF = "https://api.echo-ai.tech/mail/unsubscribe?t=abc"
VALUES = dict(project="П", items=["Т"], code="123456", about="ваш сайт", site="a.ru",
              repo="o/r", how="выходят", end="ответьте.", until="01.01.2027",
              report="https://api.echo-ai.tech/r", confirm="https://api.echo-ai.tech/c")


def letter(name, **values):
    """Письмо по шаблону; ссылка отписки только там, где она положена."""
    off = OFF if name in mail_templates.OPTIONAL else None
    return mail_templates.render(name, "https://app.echo-ai.tech", unsubscribe=off, **{**VALUES, **values})


class FakeSmtp:
    log = []
    fail = None

    def __init__(self, host, port, timeout):
        self.log = FakeSmtp.log = [("connect", host, port, timeout)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def quit(self):
        self.log.append(("quit",))

    def starttls(self, context):
        assert context.verify_mode.name == "CERT_REQUIRED"  # сертификат проверяется
        self.log.append(("starttls",))

    def login(self, user, password):
        if FakeSmtp.fail:
            raise FakeSmtp.fail
        self.log.append(("login", user, password))

    def send_message(self, msg):
        self.log.append(("send", msg))


@pytest.fixture(autouse=True)
def reset():
    FakeSmtp.log, FakeSmtp.fail = [], None


def test_send_uses_starttls_then_login_then_message():
    mail.send("client@example.ru", "Тема", "Текст", CFG, FakeSmtp)
    kinds = [x[0] for x in FakeSmtp.log]
    assert kinds == ["connect", "starttls", "login", "send", "quit"]
    assert FakeSmtp.log[0][1:3] == ("postbox.cloud.yandex.net", 587)
    msg = FakeSmtp.log[3][1]  # send
    assert msg["To"] == "client@example.ru" and "noreply@echo-ai.tech" in msg["From"]


def test_disabled_without_keys(monkeypatch):
    for name in ("POSTBOX_KEY_ID", "POSTBOX_KEY_SECRET", "POSTBOX_FROM"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(mail.MailDisabled):
        mail.send("a@example.ru", "t", "x", None, FakeSmtp)
    assert FakeSmtp.log == []  # в сеть не ходили


def test_config_from_env_validates_sender(monkeypatch):
    monkeypatch.setenv("POSTBOX_KEY_ID", "i")
    monkeypatch.setenv("POSTBOX_KEY_SECRET", "s")
    monkeypatch.setenv("POSTBOX_FROM", "Эхо <x@echo-ai.tech>")
    with pytest.raises(mail.MailDisabled):
        mail.MailConfig.from_env()
    monkeypatch.setenv("POSTBOX_FROM", "noreply@echo-ai.tech")
    assert mail.MailConfig.from_env().sender == "noreply@echo-ai.tech"


@pytest.mark.parametrize(
    "to",
    ["", "a", "a@b", "a b@example.ru", "a@example.ru\nBcc: x@y.ru", "a@example.ru,b@example.ru", "<a@x.ru>", None],
)
def test_bad_recipient_never_connects(to):
    with pytest.raises(mail.MailError):
        mail.send(to, "t", "x", CFG, FakeSmtp)
    assert FakeSmtp.log == []


@pytest.mark.parametrize("subject", ["", "a\nBcc: x@y.ru", "a\rb", "x" * 201])
def test_bad_subject_rejected(subject):
    with pytest.raises(mail.MailError):
        mail.send("a@example.ru", subject, "x", CFG, FakeSmtp)
    assert FakeSmtp.log == []


@pytest.mark.parametrize(
    "error,words",
    [
        (smtplib.SMTPAuthenticationError(535, b"bad creds key-secret"), "отклонил ключ"),
        (smtplib.SMTPRecipientsRefused({"a@example.ru": (550, b"no")}), "отклонил адрес"),
        (OSError("timeout to client@example.ru"), "недоступен"),
    ],
)
def test_errors_do_not_leak_address_or_secret(error, words):
    FakeSmtp.fail = error
    with pytest.raises(mail.MailError) as e:
        mail.send("client@example.ru", "t", "x", CFG, FakeSmtp)
    text = str(e.value)
    assert words in text and "client@example.ru" not in text and "key-secret" not in text


def test_templates_render_one_line_values():
    subject, text, html = mail_templates.render(
        "client_action", "https://app.echo-ai.tech/", project="Как выбрать\nBcc: x",
        items=["Статья\nTo: y", "{app_origin}"], unsubscribe=OFF)
    assert "\n" not in subject and "Как выбрать Bcc: x" in text and "Как выбрать Bcc: x" in html
    assert "Статья To: y\n{app_origin}\n" in text  # каждый пункт своей строкой, скобки из значения не подставляются
    with pytest.raises(mail_templates.UnknownTemplate):
        mail_templates.render("nope", "https://x.ru")
    with pytest.raises(mail_templates.UnknownTemplate):
        mail_templates.render("client_action", "https://x.ru", unsubscribe=OFF)  # нет project и items


def test_sender_and_templates_use_product_name():
    """Отправитель и письма называют продукт так же, как кабинет и сайт (web/src/brand.ts), а не «Эхо» (Issue #696)."""
    msg = mail.build(CFG, "a@example.ru", "Тема", "Текст")
    assert msg["From"].startswith("Echo AI <") and "noreply@echo-ai.tech" in msg["From"]
    for name in mail_templates.TEMPLATES:
        subject, text, html = letter(name)
        assert "Эхо" not in subject + text + html, name
    subject = letter("login_code").subject
    assert subject == "Код для входа в Echo AI: 123456"


def test_all_templates_build_valid_messages():
    for name in mail_templates.TEMPLATES:
        subject, text, html = letter(name)
        assert mail.build(CFG, "a@example.ru", subject, text, html)["Subject"]


def test_mail_check_requires_yes_and_valid_address(capsys):
    assert mail_check.main(["a@example.ru"]) == 2
    assert mail_check.main(["bad", "--yes"]) == 2
    assert capsys.readouterr().out.count("Использование") == 2


@pytest.mark.parametrize("to", ["a..b@mail.ru", ".a@mail.ru", "a.@mail.ru", "a@-x.ru", "a@x-.ru", "a@x..ru"])
def test_address_shape_is_strict(to):
    assert not mail.valid_address(to)
    assert mail.valid_address("ivan.petrov+echo@mail.ru") and mail.valid_address("a@xn--80ak6aa92e.com")


def test_message_has_date_and_message_id():
    msg = mail.build(CFG, "a@example.ru", "t", "x")
    assert msg["Date"] and msg["Message-ID"].endswith("@echo-ai.tech>")


def test_sender_refused_has_clear_text():
    FakeSmtp.fail = smtplib.SMTPSenderRefused(550, b"no", "noreply@echo-ai.tech")
    with pytest.raises(mail.MailError) as e:
        mail.send("a@example.ru", "t", "x", CFG, FakeSmtp)
    assert "отправителя" in str(e.value)


def test_quit_failure_after_send_is_not_an_error():
    class Flaky(FakeSmtp):
        def quit(self):
            raise smtplib.SMTPServerDisconnected("closed")

    mail.send("a@example.ru", "t", "x", CFG, Flaky)
    assert [x[0] for x in Flaky.log][-1] == "send"


def test_template_values_cannot_override_origin_and_bad_template_is_controlled(monkeypatch):
    _, text, _ = mail_templates.render("client_action", "https://app.echo-ai.tech", project="T", items=[],
                                       unsubscribe=OFF, app_origin="https://evil.ru")
    assert "evil.ru" not in text
    monkeypatch.setitem(mail_templates.TEMPLATES, "bad", ("s", (mail_templates.P, "{ oops")))
    with pytest.raises(mail_templates.UnknownTemplate):
        mail_templates.render("bad", "https://x.ru")


def test_secrets_file_read_without_shell(tmp_path, monkeypatch):
    for n in mail_check.NAMES:
        # delenv(raising=False) у отсутствующей переменной не запоминает откат: load_secrets ниже пишет в os.environ,
        # и ключи остались бы у следующих тестов воркера (Issue #996). setenv сначала запоминает прежнее состояние.
        monkeypatch.setenv(n, "x")
        monkeypatch.delenv(n)
    f = tmp_path / "secrets.env"
    f.write_text("PSI_API_KEY=zzz\nPOSTBOX_KEY_ID=abc\nPOSTBOX_KEY_SECRET=s3cr3t\nPOSTBOX_FROM=noreply@echo-ai.tech\n")
    mail_check.load_secrets(f)
    assert mail.MailConfig.from_env() == mail.MailConfig("abc", "s3cr3t", "noreply@echo-ai.tech")
    import os
    assert "PSI_API_KEY" not in os.environ or os.environ["PSI_API_KEY"] != "zzz"


@pytest.mark.parametrize("error", [
    smtplib.SMTPAuthenticationError(535, b"bad credentials"),
    smtplib.SMTPSenderRefused(550, b"rejected", "sender@example.test"),
    smtplib.SMTPRecipientsRefused({"recipient@example.test": (550, b"rejected")}),
    smtplib.SMTPDataError(554, b"rejected"),
])
def test_known_rejections_have_distinct_type_and_safe_text(error):
    FakeSmtp.fail = error
    with pytest.raises(mail.MailRejected) as exc:
        mail.send("recipient@example.test", "t", "x", CFG, FakeSmtp)
    assert "example.test" not in str(exc.value)


@pytest.mark.parametrize("where,expected", [("connect", mail.MailUnreachable), ("starttls", mail.MailUnreachable),
                                            ("login", mail.MailUnreachable), ("send_message", mail.MailError)])
def test_network_failure_tells_whether_letter_could_have_left(where, expected):
    def broken(*a, **k):
        raise OSError("сеть")

    smtp = broken if where == "connect" else type("Broken", (FakeSmtp,), {where: broken})
    with pytest.raises(mail.MailError) as exc:
        mail.send("a@example.ru", "t", "x", CFG, smtp)
    assert type(exc.value) is expected


@pytest.mark.parametrize("error", [smtplib.SMTPAuthenticationError(535, b"bad"),
                                   smtplib.SMTPSenderRefused(550, b"no", "noreply@echo-ai.tech")])
def test_key_or_sender_refusal_blocks_every_letter(error):
    FakeSmtp.fail = error
    with pytest.raises(mail.MailBlocked):
        mail.send("a@example.ru", "t", "x", CFG, FakeSmtp)


@pytest.mark.parametrize("name", sorted(mail_templates.TEMPLATES))
def test_both_versions_say_the_same(name):
    """Текстовая и оформленная версии несут одни слова: код, адреса кнопок и пункты есть в обеих."""
    _, text, html = letter(name)
    assert not re.search(r"\{\w+\}", text + html), "значение не подставлено"
    words = unescape(re.sub(r"<[^>]+>", " ", html.split("</h1>", 1)[1]))
    for line in filter(None, text.split("\n")):
        shown = line.split(": https://")[0]  # у кнопки и отписки адрес в href
        assert " ".join(shown.split()) in " ".join(words.split()), (name, line)
        for url in re.findall(r"https://\S+", line):
            assert 'href="%s"' % url in html, (name, url)


def test_values_cannot_bring_markup_into_the_letter():
    _, text, html = letter("client_action", project='<img src="https://evil.example/x">', items=["<b>a</b> & {code}"])
    assert "<b>a</b> & {code}" in text
    assert "evil.example/x\"" not in html and "<b>" not in html and "&lt;b&gt;a&lt;/b&gt; &amp; {code}" in html


@pytest.mark.parametrize("name", sorted(mail_templates.TEMPLATES))
def test_no_letter_lets_markup_through(name):
    """Название компании и сайт стоят и в скрытой строке предпросмотра, она экранируется отдельно от текста."""
    evil = "<u>зло</u>"
    html = letter(name, **{k: [evil] if isinstance(v, list) else evil for k, v in VALUES.items()
                           if k not in ("report", "confirm")}).html  # эти два адреса собирает сам сервер
    assert "<u>" not in html


@pytest.mark.parametrize("name", sorted(mail_templates.TEMPLATES))
def test_only_chosen_letters_can_be_refused(name):
    """Код входа, безопасность и приглашения не рассылка: ссылки отписки в них нет, а письмо по выбору без нее не
    собирается."""
    optional = name in ("client_action", "client_report")
    assert ("Отписаться" in letter(name).html) is optional
    with pytest.raises(mail_templates.UnknownTemplate):
        mail_templates.render(name, "https://x.ru", unsubscribe=None if optional else OFF, **VALUES)


def test_letter_has_no_tracking():
    for name in mail_templates.TEMPLATES:
        assert re.findall(r'src="([^"]+)"', letter(name).html) == ["https://app.echo-ai.tech/icon-192.png"], name


def test_unsubscribe_headers_reach_the_wire_unencoded():
    """Длинную ссылку стандартная политика превращает в =?utf-8?q?...?=: кнопки «Отписаться» не будет."""
    url = "https://api.echo-ai.tech/mail/unsubscribe?t=" + "Ab1_" * 16
    made = letter("client_action")
    mail.send("a@example.ru", made.subject, made.text, CFG, FakeSmtp, html=made.html, unsubscribe=url)
    msg = FakeSmtp.log[3][1]
    out = io.BytesIO()
    BytesGenerator(out).flatten(msg, linesep="\r\n")  # так письмо пишет smtplib.send_message
    head = out.getvalue().split(b"\r\n\r\n")[0].decode("ascii").split("\r\n")
    assert "List-Unsubscribe: <%s>" % url in head and "List-Unsubscribe-Post: List-Unsubscribe=One-Click" in head
    assert msg.get_content_type() == "multipart/alternative"  # иначе почта покажет обе версии подряд
    assert [p.get_content_type() for p in msg.iter_parts()] == ["text/plain", "text/html"]
    assert all(len(line) <= 998 for line in out.getvalue().split(b"\r\n"))


def test_letter_without_unsubscribe_has_no_list_headers():
    msg = mail.build(CFG, "a@example.ru", "t", "x", "<p>x</p>")
    assert msg["List-Unsubscribe"] is None and msg["List-Unsubscribe-Post"] is None


@pytest.mark.parametrize("url", ["", "javascript:alert(1)",
                                 OFF + "\r\nBcc: x@y.ru", OFF + ">", "https://a.ru/" + "x" * 401])
def test_bad_unsubscribe_link_never_connects(url):
    with pytest.raises(mail.MailError):
        mail.send("a@example.ru", "t", "x", CFG, FakeSmtp, unsubscribe=url)
    assert FakeSmtp.log == []


def test_answers_go_to_a_real_mailbox():
    """У отправителя noreply@ ящика нет: ответ человека должен прийти туда, где его прочтут."""
    assert mail.build(CFG, "a@example.ru", "t", "x")["Reply-To"] == mail.SUPPORT == "info@echo-ai.tech"
    assert all(mail.SUPPORT in letter(name).text for name in mail_templates.TEMPLATES)


def test_answer_to_client_request_goes_to_the_client():
    """Обращение «Написать нам» (Issue #560): отвечаем клиенту прямо из почты."""
    mail.send(mail.SUPPORT, "t", "x", CFG, FakeSmtp, reply_to="client@example.ru")
    msg = next(x[1] for x in FakeSmtp.log if x[0] == "send")
    assert (msg["To"], msg["Reply-To"]) == (mail.SUPPORT, "client@example.ru")


@pytest.mark.parametrize("address", ["", "a@example.ru, b@example.ru", "a@example.ru\nBcc: b@example.ru", "нет"])
def test_bad_answer_address_is_refused_before_network(address):
    FakeSmtp.log = []
    with pytest.raises(mail.MailError):
        mail.send(mail.SUPPORT, "t", "x", CFG, FakeSmtp, reply_to=address)
    assert FakeSmtp.log == []


def test_code_and_notice_go_out_in_both_versions():
    sent = []
    email_auth.send_code(lambda *a, **k: sent.append((a, k)), "login_code", "a@example.ru", "482915", "https://x.ru")
    email_auth.send_notice(lambda *a, **k: sent.append((a, k)), "password_set", "a@example.ru", "https://x.ru")
    assert "482915" in sent[0][0][2] and "482915" in sent[0][1]["html"] and "пароль" in sent[1][1]["html"]
