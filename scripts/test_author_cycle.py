"""Почасовой исполнитель статей (Issue #625) на временных репозиториях Git, без сети и ключей. Проверяется порядок денег:
резерв на GitHub до запроса, ответ сразу после, оплаченное не заказывается снова, лимиты общие, в main только проверенное."""
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from decimal import Decimal
from pathlib import Path
from unittest import mock

import author_cycle as ac
import author_state as ast_
import check_articles as ca

NOW = dt.datetime(2026, 12, 21, 21, 35, tzinfo=dt.timezone.utc)
AUTHOR, EDITOR = "google/gemini-3.8-flash", "anthropic/claude-haiku-5.5"
CONFIG = """mode = "on"
clients = ["shop-a", "shop-b"]
day_rub = 100
month_rub = 1000

[author]
model = "google/gemini-3.8-flash"
max_in = 170
max_out = 850

[editor]
model = "anthropic/claude-haiku-5.5"
max_in = 30
max_out = 150
"""
BRIEF = """# Облачный бриф

domain: %s.example

## Компания

Мастерская делает кухни на заказ.

## Услуги и товары

Кухни на заказ. Срок изготовления 21 день.
"""
TOPICS = {  # запрос темы: (заголовок, предмет). Ответы разные, иначе статьи одного клиента были бы повтором друг друга
    "кухня на заказ": ("Кухня на заказ: размеры модулей и порядок замера дома", "кухни", "трубы", "духовку"),
    "шкаф для прихожей": ("Шкаф для прихожей: какие размеры снять до заказа мебели", "шкафа", "дверь", "обувь"),
    "полка для книг": ("Полка для книг: как рассчитать длину и выбрать крепление", "полки", "розетку", "альбомы"),
}
BODY = """Перед заказом {0} проверьте размеры стен и отметьте {1}.

## Что измерить для {0}

| Что | Зачем |
|---|---|
| Стена под {2} | понять длину {0} |

## Порядок замера {0}

- Измерить стену рядом с местом, где {1} мешает.
- Отметить {1} на плане и записать, куда встанут {2}.

## Вывод

Срок изготовления {0} 21 день, об остальном скажет замер.
"""


BODY_B = """Мастер {0} приедет, когда {1} уже не мешают, а про {2} все решено.

## Подготовка {0}

Уберите от {0} все, чем закрыты {1}: так {2} видно сразу.

| Угол для {0} | Что там {1} |
|---|---|
| Возле {2} | свободен для {0} |

## Разговор про {0}

Покажите для {0}, где {1} раздражают, и назовите вслух {2}.

## Что дальше

Изготовление {0} занимает 21 день, про {1} и {2} согласуют после визита.
"""


# по абзацу на тему и клиента: статьи одного сайта, где заменены только слова, правила считают повтором (Issue #97)
OWN = {
    "кухня на заказ": (
        "Духовку и мойку разводят по разным стенам, если комната узкая. Холодильник ставят у входа, чтобы дверца не билась о стол. "
        "Вытяжку сверяют с каналом под потолком, а стык плит прячут за пеналом.",
        "Посуду на время работ сложите в коробки, плиту отключите заранее. Соседям скажите, в какие часы будет шумно, "
        "а старые ящики вынесите до обеда: мастеру нужен проход."),
    "шкаф для прихожей": (
        "Куртки зимой толще, поэтому глубину проверяют на самой объемной вешалке. Низ оставляют открытым под сапоги, "
        "зеркало вешают напротив лампы. Наличник не дает створке раскрыться до конца, его выступ тоже записывают.",
        "Половик уберите, велосипед перенесите на балкон. Покажите счетчик и щиток: закрывать их нельзя. "
        "Скажите, кто в семье самый высокий, от этого зависит штанга."),
    "полка для книг": (
        "Тяжелые тома прогибают доску посередине, длинный пролет делят стойкой. В кирпич идет один дюбель, в гипсокартон другой. "
        "Крайний корешок не должен торчать за кромку: его заденут плечом.",
        "Разберите библиотеку на стопки по росту переплетов. Подсчитайте самые крупные издания, сфотографируйте угол у окна днем "
        "и вечером. Старые отверстия замазывать не спешите."),
}


def body(query, shop=0):
    """Текст статьи темы: 0 обычный, 1 для второго магазина."""
    return (BODY, BODY_B)[shop].format(*TOPICS[query][1:]) + "\n" + OWN[query][shop] + "\n"


def good(query, extra=""):
    title, *words = TOPICS[query]
    return f"# {title}\nОписание: Как снять размеры {words[0]} и что проверить до заказа.\n\n" + body(query) + extra


def GOOD(query):
    return good(query)


def BAD(query):  # суммы в брифе нет: правило price
    return good(query).replace("об остальном", "цена 77 000 рублей, об остальном")


PASS = json.dumps({"verdict": "пройдено", "notes": [], "checked": []}, ensure_ascii=False)


def review(verdict, code="padding"):
    return lambda query: json.dumps({"verdict": verdict, "checked": [], "notes": [
        {"code": code, "quote": "Измерить стену рядом с местом", "fix": "Убрать повтор."}]}, ensure_ascii=False)


def sh(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def plan(slugs, sha="a" * 64):
    rows = [f"{s}\t{list(TOPICS)[i]}\tобучение\tтаблица размеров модулей\tновая\tнет\tнет данных\tнет"
            for i, s in enumerate(slugs)]
    return "# slug\tprimary_query\tintent\tasset\tdecision\tclosest\tdemand\tymyl\n# plan_sha=" + sha + "\n" + "\n".join(rows) + "\n"


class Model:
    """Подставной роутер: каталог и ответы по очереди. Ответ может быть исключением."""

    def __init__(self, *replies):
        self.replies, self.calls, self.prices = list(replies), [], {AUTHOR: (81, 407), EDITOR: (11, 54)}
        self.before = None

    def __call__(self, method, path, payload):
        if path == "/models":
            return {"data": [{"id": k, "pricing": {"prompt": f"{i / 1e6:.8f}", "completion": f"{o / 1e6:.8f}"}}
                             for k, (i, o) in self.prices.items()]}
        self.calls.append(payload)
        if self.before:
            self.before()
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        finish = "stop"
        if isinstance(r, tuple):
            r, finish = r
        if callable(r):
            text = payload["messages"][1]["content"]
            r = r(next(q for q in TOPICS if f"Основной запрос: {q}\n" in text or f'"query": "{q}"' in text))
            if "shop-b.example" in text:  # одинаковые статьи двух клиентов в main не проходят (Issue #1569)
                for topic in TOPICS:
                    r = r.replace(body(topic), body(topic, 1))
            page = re.search(r"^- (https://\S+) \| ", text, re.M)  # автор ссылается на страницу из задания, если ее там назвали
            if page and r.startswith("# "):
                r += f"\nПосмотрите, [что делает мастерская]({page.group(1)}).\n"
        return {"model": payload["model"], "usage": {"prompt_tokens": 100, "completion_tokens": 200},
                "choices": [{"finish_reason": finish, "message": {"content": r}}]}

    def roles(self):
        return ["editor" if c["model"] == EDITOR else "author" for c in self.calls]


def http(code):
    return urllib.error.HTTPError("https://x.test", code, "x", {}, io.BytesIO(b""))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Заготовка один раз на класс: тест получает ее копию."""
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = root = Path(tmp.name) / "t"
        root.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(root / "origin.git")], check=True)
        seed = root / "seed"
        subprocess.run(["git", "clone", "-q", str(root / "origin.git"), str(seed)], check=True, capture_output=True)
        (seed / "author.toml").write_text(CONFIG, encoding="utf-8")
        for c in ("shop-a", "shop-b"):
            d = seed / "content" / c
            d.mkdir(parents=True)
            (d / "brief-public.md").write_text(BRIEF % c, encoding="utf-8")
            (d / "site-pages.tsv").write_text(f"https://{c}.example/about\tО мастерской\tО мастерской\n", encoding="utf-8")
            (d / "plan.tsv").write_text(plan(["pervaya", "vtoraya", "tretya"]), encoding="utf-8")
        sh(seed, "add", "-A")
        sh(seed, "commit", "-q", "-m", "вход")
        sh(seed, "push", "-q", "origin", "HEAD:main")
        ast_.State(seed, root / "state0", create=True)
        sh(seed, "worktree", "remove", "--force", str(root / "state0"))

    def setUp(self):
        mock.patch.object(ast_, "PAUSE", 0).start()
        self.addCleanup(mock.patch.stopall)
        self.fresh()

    def fresh(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "t"
        shutil.copytree(self.template, self.root)
        self.origin, self.seed = self.root / "origin.git", self.root / "seed"
        sh(self.seed, "remote", "set-url", "origin", str(self.origin))
        self.n, self.asked, self.answer, self.now = 0, [], ("ok", None), NOW

    def commit(self, message):
        sh(self.seed, "add", "-A")
        sh(self.seed, "commit", "-q", "-m", message)
        sh(self.seed, "push", "-q", "origin", "HEAD:main")

    def clone(self):
        """Новая машина: чистый клон и каталог журнала, как в каждом запуске Actions."""
        self.n += 1
        repo = self.root / f"run{self.n}"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(repo)], check=True, capture_output=True)
        return repo, self.root / f"state{self.n}"

    def ask(self, body):
        self.asked.append(body)
        return self.answer(body) if callable(self.answer) else self.answer

    def cycle(self, model, **over):
        repo, path = self.clone()
        text = (repo / "author.toml").read_text(encoding="utf-8")
        for k, v in over.items():
            text = (f"{k} = {json.dumps(v)}\n" if f"\n{k} =" not in "\n" + text else "") + "\n".join(
                f"{k} = {json.dumps(v)}" if line.startswith(f"{k} =") else line for line in text.split("\n"))
        (repo / "author.toml").write_text(text, encoding="utf-8")
        cfg = ac.load_config(repo / "author.toml")
        self.last = ac.Cycle(repo, ast_.State(repo, path), cfg, ca.load_config(), key="k", ask=self.ask, transport=model,
                             now=lambda: self.now, sleep=lambda s: None)
        return self.last

    def run_once(self, *replies, **over):
        self.model = Model(*replies)
        self.code = self.cycle(self.model, **over).run()
        return [e for e in self.last.log]

    def articles(self):
        return [x for x in sh(self.origin, "ls-tree", "-r", "--name-only", "main").splitlines() if "/2026-12/" in x]

    def works(self):
        repo, path = self.clone()
        return ast_.State(repo, path).works()

    def used(self):
        return Decimal(ac.status(self.last.state, self.last.repo, self.last.cfg, self.now)["month_rub"])

    def reasons(self):
        return {(e["client"], e["event"]): e.get("reason") for e in self.last.log if e["event"] != "call"}


class Path1(Base):
    def test_article_goes_to_main_after_independent_editor(self):
        log = self.run_once(GOOD, PASS)
        self.assertEqual((self.code, self.model.roles()), (0, ["author", "editor"]))
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-pervaya.md"])
        text = sh(self.origin, "show", "main:content/shop-a/2026-12/01-pervaya.md")
        meta, _ = ca.parse_front_matter(text)
        sha = hashlib.sha256((BRIEF % "shop-a").encode()).hexdigest()
        self.assertEqual((meta["date"], meta["brief_sha"], meta["primary_query"]), ("2026-12-29", sha[:12], "кухня на заказ"))
        self.assertEqual(sh(self.origin, "diff", "--name-only", "main^", "main"), "content/shop-a/2026-12/01-pervaya.md")
        # допуск спрошен перед каждым запросом и перед записью в main
        body = {"kind": "articles", "client": "shop-a", "brief_sha": sha, "plan_sha": "a" * 64, "topics": ["pervaya"],
                "month": "2026-12"}
        self.assertEqual(self.asked, [body] * 3)
        done = [e for e in log if e["event"] == "delivered"][0]
        cost = Decimal(100 * 81 + 200 * 407 + 100 * 11 + 200 * 54) / 1_000_000
        self.assertEqual((Decimal(done["cost"]), self.used(), done["commit"]), (cost, cost, sh(self.origin, "rev-parse", "main")))

    def test_output_has_no_texts(self):
        self.run_once(BAD, GOOD, review("доработка"), GOOD, PASS)
        out = json.dumps([self.last.log, ac.status(self.last.state, self.last.repo, self.last.cfg, self.now)], ensure_ascii=False)
        for word in ("кухн", "Кухн", "мастерск", "77 000", "Убрать", "Измерить"):
            self.assertNotIn(word, out)

    def test_clients_take_turns_and_nothing_repeats(self):
        for _ in range(6):
            self.run_once(GOOD, PASS)
            self.now += dt.timedelta(hours=1)
        self.assertEqual(sorted(self.articles()), sorted(
            f"content/shop-{c}/2026-12/0{i}-{s}.md" for c in "ab" for i, s in enumerate(("pervaya", "vtoraya", "tretya"), 1)))
        before = sh(self.origin, "rev-parse", "main")
        used = self.used()
        self.run_once(mode="trial")  # тем больше нет: ни запроса, ни коммита, ни списания
        self.assertEqual((self.model.calls, sh(self.origin, "rev-parse", "main"), self.used()), ([], before, used))

    def test_articles_are_not_written_too_far_ahead(self):
        for _ in range(3):
            self.run_once(GOOD, PASS, clients=["shop-a"], ahead_days=8)
        self.assertEqual((self.code, self.model.calls, self.reasons()["shop-a", "skipped"]), (0, [], "enough_ahead"))
        dates = [ca.parse_front_matter(sh(self.origin, "show", "main:" + p))[0]["date"] for p in self.articles()]
        self.assertEqual(dates, ["2026-12-29", "2026-12-30"])
        self.assertEqual(ac.status(self.last.state, self.last.repo, self.last.cfg, self.now)["clients"]["shop-a"]["articles"], 2)
        self.now += dt.timedelta(days=1)
        self.run_once(GOOD, PASS, clients=["shop-a"], ahead_days=8)
        self.assertEqual(len(self.articles()), 3)

    def test_rules_then_editor_then_pass(self):
        self.run_once(BAD, GOOD, review("доработка"), GOOD, PASS)
        self.assertEqual(self.model.roles(), ["author", "author", "editor", "author", "editor"])
        self.assertIn("[price]", self.model.calls[1]["messages"][1]["content"])
        self.assertIn("Убрать повтор.", self.model.calls[3]["messages"][1]["content"])
        # автор и доработка: рассуждение сокращено, предел ответа с запасом; редактор думает как раньше
        self.assertEqual([(c.get("reasoning"), c["max_tokens"]) for c in self.model.calls[:4]],
                         [({"effort": "low"}, ac.AUTHOR_MAX_TOKENS)] * 2 + [(None, ac.ae.EDITOR_MAX_TOKENS)]
                         + [({"effort": "low"}, ac.AUTHOR_MAX_TOKENS)])
        self.assertEqual(len(self.articles()), 1)

    def test_not_written_after_last_revision_or_block(self):
        for replies, reason in (((BAD,) * (ac.MAX_REVISIONS + 1), "rule:price"),
                                ((GOOD, review("доработка")) * (ac.MAX_REVISIONS + 1), "editor:padding"),
                                ((GOOD, review("заблокировано")), "editor_blocked:padding"),
                                ((GOOD, review("доработка", "ymyl")), "editor_blocked:ymyl"),
                                (("мусор", "мусор"), "author_bad_answer"), (((GOOD, "length"), (GOOD, "length")), "author_bad_answer"),
                                ((GOOD, "не json", "не json"), "editor_bad_answer")):
            with self.subTest(reason=reason):
                self.fresh()
                self.run_once(*replies, clients=["shop-a"])
                self.assertEqual((self.code, self.model.replies, self.articles()), (1, [], []))
                self.assertEqual(self.reasons()["shop-a", "stopped"], reason)
                self.now += dt.timedelta(hours=1)
                self.run_once(GOOD, PASS, clients=["shop-a"])  # остановленная тема не повторяется, идет следующая
                self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md"])

    def test_invented_source_does_not_pass_without_editor_noticing(self):
        self.run_once(lambda q: good(q, "\n## Источники\n\n- https://vydumka.example/tseny, проверено 01.12.2026\n"), GOOD, PASS)
        self.assertEqual(self.model.roles(), ["author", "author", "editor"])

    def test_editor_does_not_reopen_topic_choice(self):
        p = self.seed / "content" / "shop-a"
        (p / "site-pages.tsv").write_text("https://shop-a.example/k\tКухни по размерам\tКухни\nhttps://shop-a.example/o\tО мастерской\tО\n",
                                          encoding="utf-8")
        (p / "plan.tsv").write_text(plan(["pervaya"]).replace("\tновая\tнет\t", "\tновая\thttps://shop-a.example/k\t"), encoding="utf-8")
        self.commit("близкая страница")
        self.run_once(GOOD, PASS, clients=["shop-a"])
        seen = self.model.calls[1]["messages"][1]["content"]
        self.assertNotIn("Кухни по размерам", seen)  # план уже решил, что тема новая
        self.assertIn("О мастерской", seen)
        self.assertEqual(len(self.articles()), 1)

    def test_first_topic_is_the_named_one(self):
        (self.seed / "author.toml").write_text(CONFIG + '\n[first]\nshop-a = "vtoraya"\n', encoding="utf-8")
        self.commit("первая тема")
        self.run_once(GOOD, PASS)
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md"])

    def test_named_topic_missing_is_not_replaced(self):
        (self.seed / "author.toml").write_text(CONFIG + '\n[first]\nshop-a = "drugaya"\n', encoding="utf-8")
        self.commit("первая тема")
        self.run_once(GOOD, PASS)
        self.assertEqual(self.reasons()["shop-a", "skipped"], "first_topic_missing")
        self.assertEqual((self.code, self.articles()), (1, ["content/shop-b/2026-12/01-pervaya.md"]))

    def test_stopped_or_refused_named_topic_is_red(self):
        (self.seed / "author.toml").write_text(CONFIG + '\n[first]\nshop-a = "vtoraya"\n', encoding="utf-8")
        self.commit("первая тема")
        self.answer = ("capped", 0)
        self.run_once(clients=["shop-a"])
        self.assertEqual((self.code, self.reasons()["shop-a", "skipped"]), (1, "server:capped"))
        self.answer = ("ok", None)
        self.run_once(GOOD, review("заблокировано"), clients=["shop-a"])
        self.run_once(clients=["shop-a"])
        self.assertEqual((self.code, self.reasons()["shop-a", "skipped"]), (1, "first_topic_stopped"))
        ac.release(self.last.state, self.works()[0]["id"][:12], self.now)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.code, self.articles()), (0, ["content/shop-a/2026-12/01-vtoraya.md"]))


class Money(Base):
    def test_reserve_is_on_github_before_request(self):
        model, seen = Model(GOOD, PASS), []

        def look():
            text = sh(self.origin, "show", "author-state:" + sh(self.origin, "ls-tree", "-r", "--name-only", "author-state",
                                                                 "works/").splitlines()[0])
            seen.append([s["status"] for s in json.loads(text)["steps"]])

        model.before = look
        self.cycle(model).run()
        self.assertEqual(seen, [["reserved"], ["ok", "reserved"]])

    def test_no_request_when_journal_is_taken_by_other_run(self):
        model = Model(GOOD, PASS)
        cycle = self.cycle(model)
        self.cycle(Model(GOOD, PASS)).run()  # другой запуск успел раньше
        self.assertEqual(cycle.run(), 1)
        self.assertEqual((model.calls, cycle.log[-1]["reason"]), ([], "журнал изменил другой запуск"))
        self.assertEqual(len(self.articles()), 1)

    def test_two_runs_in_one_second_pay_once(self):
        date = {"GIT_AUTHOR_DATE": "2026-12-21T21:35:00Z", "GIT_COMMITTER_DATE": "2026-12-21T21:35:00Z"}
        with mock.patch.dict("os.environ", date):  # без метки запуска оба коммита резерва совпали бы до байта
            one, two = Model(GOOD, KeyboardInterrupt()), Model(GOOD, PASS)
            late = self.cycle(two, clients=["shop-a"])
            one.before = lambda: None if len(one.calls) > 1 else self.assertEqual(late.run(), 1)
            with self.assertRaises(KeyboardInterrupt):
                self.cycle(one, clients=["shop-a"]).run()
        self.assertEqual((two.calls, late.log[-1]["reason"]), ([], "журнал изменил другой запуск"))

    def test_price_named_by_router_is_counted(self):
        def reply(cost):
            model = Model(GOOD, PASS)

            def send(*args):
                resp = model(*args)
                if "usage" in resp:
                    resp["usage"]["cost"] = cost
                return resp
            return model, send
        for cost, code, calls in ((0.5, 0, 2), ("0.000001", 0, 2), (60, 1, 1), (float("nan"), 0, 2), (True, 0, 2), (-5, 0, 2)):
            with self.subTest(cost=cost):
                self.fresh()
                model, send = reply(cost)
                self.assertEqual((self.cycle(send, clients=["shop-a"]).run(), len(model.calls)), (code, calls))
                self.assertEqual(self.used(), Decimal("60") if cost == 60 else Decimal(1) if cost == 0.5 else Decimal("0.1014"))
        self.assertEqual(self.works()[0]["phase"], "delivered")

    def test_six_refusals_stop_the_topic(self):
        for _ in range(ac.MAX_REFUSED):
            self.run_once(http(402), clients=["shop-a"])
            self.assertEqual(len(self.model.calls), 1)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.reasons()["shop-a", "stopped"], self.model.calls), ("router_refused", []))

    def test_step_limit(self):
        steps, call = [{"status": "ok"}] * ac.MAX_STEPS, ac.Call("author", [], 1, 0)
        self.assertEqual(ac.within_steps({"steps": steps}, call).reason, "too_many_steps")
        self.assertIs(ac.within_steps({"steps": steps[1:] + [{"status": "refused"}] * 5}, call), call)

    def test_refusals_do_not_eat_the_full_path(self):
        """Бесплатные отказы, негодный ответ каждой роли и все доработки: статья все равно выходит, ответ не пропадает."""
        for _ in range(4):
            self.run_once(http(402), clients=["shop-a"])
        self.assertEqual(ac.MAX_REVISIONS, 4)  # решение 1264, дополнение 22.12.2026
        path = ["мусор"] + [GOOD, review("доработка")] * ac.MAX_REVISIONS + [GOOD, "не json", PASS]
        self.run_once(*path, clients=["shop-a"])
        self.assertEqual((self.code, self.model.replies, len(self.articles())), (0, [], 1))
        self.assertEqual(self.model.calls[-1]["max_tokens"], 12288)

    def test_step_limit_ends_the_work(self):
        path = ["мусор", GOOD, "не json", review("доработка")] * ac.MAX_REVISIONS
        self.run_once(*path[:ac.MAX_STEPS], clients=["shop-a"])
        self.assertEqual((self.model.replies, self.reasons()["shop-a", "stopped"]), ([], "too_many_steps"))

    def test_ready_answer_of_last_step_is_used(self):
        with mock.patch.object(ac, "MAX_STEPS", 2):
            self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(len(self.articles()), 1)

    def test_no_new_request_near_deadline(self):
        cycle = self.cycle(Model(GOOD, PASS), clients=["shop-a"])
        cycle.deadline = ac.time.monotonic() + ac.ga.CALL_TIMEOUT - 5
        self.assertEqual((cycle.run(), cycle.transport.calls, cycle.log[-1]["reason"]), (0, [], "time_over"))
        self.assertEqual(cycle.state.works(), [])

    def test_failure_before_request_leaves_no_reserve(self):
        real = ast_.State.put

        def put(state, work, now):
            if work["client"] == "shop-a":
                raise RuntimeError("диск")  # резерв в ledger.sqlite уже записан, файла работы нет
            return real(state, work, now)
        with mock.patch.object(ast_.State, "put", put):
            self.run_once(GOOD, PASS)
        self.assertEqual((self.code, self.model.roles(), len(self.articles())), (1, ["author", "editor"], 1))
        self.assertLess(self.used(), Decimal(1))  # резерв клиента shop-a (больше 3 руб.) в журнал не попал

    def test_broken_characters_in_answer(self):
        self.run_once(lambda q: good(q) + "\ud800", GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.code, self.model.roles(), len(self.articles())), (0, ["author", "author", "editor"], 1))

    def test_failure_on_one_client_leaves_others_and_journal(self):
        real = ac.Cycle.evaluate

        def broken(cycle, inp, *args):
            if inp.client == "shop-a":
                raise RuntimeError("текст клиента")
            return real(cycle, inp, *args)
        with mock.patch.object(ac.Cycle, "evaluate", broken):
            self.run_once(GOOD, GOOD, PASS)
        self.assertEqual((self.code, self.reasons()["shop-a", "error"]), (1, "RuntimeError"))
        self.assertEqual(self.articles(), ["content/shop-b/2026-12/01-pervaya.md"])
        self.run_once(PASS, clients=["shop-a"])  # оплаченный ответ автора не пропал
        self.assertEqual((self.code, self.model.roles()), (0, ["editor"]))

    def test_killed_after_answer_continues_without_paying_again(self):
        cycle = self.cycle(Model(GOOD, KeyboardInterrupt()), clients=["shop-a"])
        with self.assertRaises(KeyboardInterrupt):
            cycle.run()  # машина пропала на втором запросе: ответ автора уже в журнале, второй шаг остался «reserved»
        self.assertEqual([s["status"] for s in self.works()[0]["steps"]], ["ok", "reserved"])
        self.run_once(clients=["shop-a"], mode="trial")
        self.assertEqual((self.code, self.model.calls), (1, []))

    def test_interrupted_between_steps_resumes(self):
        with mock.patch.object(ac.Cycle, "pay", autospec=True, side_effect=self.pay_once(ac.Cycle.pay)):
            self.run_once(GOOD, clients=["shop-a"])
        self.assertEqual(self.reasons()["shop-a", "skipped"], "time_over")
        self.now += dt.timedelta(hours=1)
        self.run_once(PASS, clients=["shop-a"])
        self.assertEqual((self.model.roles(), len(self.articles())), (["editor"], 1))

    @staticmethod
    def pay_once(real):
        done = []

        def pay(cycle, *args):
            if done:
                raise ac.Refusal("time_over")
            done.append(1)
            return real(cycle, *args)
        return pay

    def test_unknown_outcome_is_not_repeated_until_release(self):
        self.run_once(TimeoutError(), clients=["shop-a"])
        self.assertEqual((self.code, len(self.model.calls)), (1, 1))
        self.assertEqual(self.reasons()["shop-a", "stopped"], "unknown_outcome")
        held = self.used()
        self.assertGreater(held, Decimal("3"))  # полный резерв остается расходом
        self.now += dt.timedelta(hours=1)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md"])
        ac.release(self.last.state, self.works()[0]["id"][:12], self.now)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertIn("content/shop-a/2026-12/02-pervaya.md", self.articles())
        self.assertGreater(self.used(), held)  # прежний резерв не снят

    def test_interrupted_request_is_unknown(self):
        cycle = self.cycle(Model(KeyboardInterrupt()), clients=["shop-a"])
        with self.assertRaises(KeyboardInterrupt):
            cycle.run()
        self.run_once(clients=["shop-a"], trial_articles=1, mode="trial")
        self.assertEqual((self.code, self.model.calls), (1, []))
        self.assertEqual(self.reasons()["shop-a", "stopped"], "unknown_outcome")
        self.assertGreater(self.used(), Decimal("3"))

    def test_refusal_of_router_costs_nothing_and_5xx_holds_reserve(self):
        self.run_once(http(402))
        self.assertEqual((self.code, len(self.model.calls), self.used()), (1, 1, Decimal(0)))
        self.assertEqual(self.reasons()["-", "halt"], "роутер отказал: http_402")
        self.run_once(http(429), GOOD, PASS)
        self.assertEqual((self.code, len(self.articles())), (0, 1))
        base = self.used()
        self.run_once(http(503), clients=["shop-b"])
        self.assertGreater(self.used() - base, Decimal("3"))
        self.run_once(GOOD, PASS, clients=["shop-b"])  # после 5xx следующий запуск пробует еще раз
        self.assertEqual(len(self.articles()), 2)

    def test_router_timeout_codes_are_unknown(self):
        base = Decimal(0)
        for client, code in (("shop-a", 408), ("shop-b", 499)):
            self.run_once(http(code), clients=[client], mode="trial")
            self.assertEqual(self.reasons()[client, "stopped"], "unknown_outcome")
            self.assertGreater(self.used() - base, Decimal("3"))
            base = self.used()
            self.run_once(GOOD, PASS, clients=[client], mode="trial")  # без release запрос не повторяется
            self.assertEqual((self.model.calls, self.articles()), ([], []))

    def test_two_5xx_stop_the_topic(self):
        for _ in range(2):
            self.run_once(http(503), clients=["shop-a"])
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.reasons()["shop-a", "stopped"], self.model.calls), ("router_5xx", []))

    def test_limits_are_common_for_clients(self):
        self.run_once(GOOD, PASS, day_rub=7)  # резерв автора около 7 руб. не помещается
        self.assertEqual((self.code, self.model.calls), (0, []))
        self.assertIn("лимит периода 2026-12-22", self.reasons()["-", "limit"])
        self.run_once(TimeoutError(), clients=["shop-a"], day_rub=10)
        self.run_once(GOOD, PASS, clients=["shop-b"], day_rub=10)
        self.assertEqual(self.model.calls, [])  # расход первого клиента занял общий день
        self.now += dt.timedelta(days=1)
        self.run_once(GOOD, PASS, clients=["shop-b"], day_rub=10, month_rub=12)
        self.assertEqual(self.model.calls, [])  # и общий месяц

    def test_price_above_ceiling_or_model_missing(self):
        for prices in ({AUTHOR: (171, 407), EDITOR: (11, 54)}, {AUTHOR: (81, 851), EDITOR: (11, 54)}, {EDITOR: (11, 54)},
                       {AUTHOR: (81, 0), EDITOR: (11, 54)}):
            model = Model(GOOD, PASS)
            model.prices = prices
            self.assertEqual((self.cycle(model).run(), model.calls), (1, []))
        model.prices = {AUTHOR: (160, 800), EDITOR: (11, 54)}  # цена выросла в пределах потолка: работа идет
        self.assertEqual(self.cycle(model).run(), 0)

    def test_lost_journal_is_not_recreated(self):
        sh(self.origin, "update-ref", "-d", "refs/heads/author-state")
        with self.assertRaises(ast_.StateError):
            self.cycle(Model())
        repo, path = self.clone()
        ast_.State(repo, path, create=True)
        with self.assertRaises(ast_.StateError):
            ast_.State(*self.clone(), create=True)

    def test_damaged_journal_stops(self):
        repo, path = self.clone()
        st = ast_.State(repo, path)
        (path / "works" / "shop-a").mkdir(parents=True)
        (path / "works" / "shop-a" / "x.json").write_text("{}")
        st.save("порча")
        with self.assertRaises(ast_.StateError):
            self.run_once(GOOD, PASS)
        self.assertEqual(self.model.calls, [])


class Admission(Base):
    def test_refused_client_does_not_block_others(self):
        self.answer = lambda b: ("service_hold", None) if b["client"] == "shop-a" else ("ok", 5)
        self.run_once(GOOD, PASS)
        self.assertEqual(self.reasons()["shop-a", "skipped"], "server:service_hold")
        self.assertEqual((self.code, self.articles()), (0, ["content/shop-b/2026-12/01-pervaya.md"]))

    def test_stopped_client_keeps_paid_work_until_resumed(self):
        self.run_once(GOOD, http(502), clients=["shop-a"])  # автор оплачен, редактор не ответил
        flag = self.seed / "content/shop-a/improve-tasks.json"
        flag.write_text(json.dumps({"schema": 1, "tasks": [], "service_off": True}), encoding="utf-8")
        self.commit("остановка")
        self.run_once(clients=["shop-a"])
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"], self.works()[0]["phase"]),
                         ([], "service_off", "open"))
        flag.write_text(json.dumps({"schema": 1, "tasks": []}), encoding="utf-8")
        self.commit("вернулся")
        self.run_once(PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-pervaya.md"])

    def test_topic_rejected_after_plan_gives_way_to_next(self):
        self.answer = lambda body: ("no_topic", None) if body["topics"] == ["pervaya"] else ("ok", None)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.code, self.articles()), (0, ["content/shop-a/2026-12/01-vtoraya.md"]))
        self.assertEqual([(e["event"], e.get("reason"), e.get("topic")) for e in self.last.log if e["event"] != "call"][0],
                         ("skipped", "server:no_topic", "pervaya"))
        # сервер не знает ни одной темы: запросов к модели нет, проход конечен
        self.answer = lambda body: ("no_topic" if body["kind"] == "articles" else "no_brief", None)
        self.run_once(clients=["shop-a"])
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"]), ([], "server:no_brief"))
        self.assertEqual(self.cycle(Model()).probe("shop-a"), "server:no_topic")

    def test_topic_rejected_after_payment_closes_work(self):
        self.run_once(GOOD, http(502), clients=["shop-a"])  # автор оплачен, редактор не ответил
        self.answer = lambda body: ("no_topic" if (body["client"], body["topics"]) == ("shop-a", ["pervaya"]) else "ok", None)
        self.run_once(GOOD, PASS, GOOD, PASS, articles_per_run=2)
        self.assertEqual((self.code, self.model.replies), (0, []))
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md", "content/shop-b/2026-12/01-pervaya.md"])
        old = next(w for w in self.works() if (w["client"], w["topic"]) == ("shop-a", "pervaya"))
        self.assertEqual((old["phase"], old["reason"], len(old["steps"])), ("stale", "topic_gone", 2))

    def test_refusal_before_delivery_keeps_article_and_costs(self):
        answers = [("ok", None), ("ok", None), ("stale_brief", None)]
        self.answer = lambda b: answers.pop(0)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.articles(), self.works()[0]["phase"]), ([], "open"))
        self.answer = ("ok", None)
        self.run_once(clients=["shop-a"])  # допуск вернулся: статья уходит без нового запроса
        self.assertEqual((self.model.calls, len(self.articles())), ([], 1))

    def test_month_place_minus_fresh_articles(self):
        self.answer = ("ok", 1)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(len(self.articles()), 1)
        with mock.patch.object(ac, "RECENT_H", 24 * 3650):
            self.run_once(GOOD, PASS, clients=["shop-a"])  # статья еще не дошла до сервера, место одно
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"]), ([], "server:capped"))

    def test_server_down_stops_before_money(self):
        def down(body):
            raise ac.Halt("сервер допуска не ответил")
        self.answer = down
        self.run_once(GOOD, PASS)
        self.assertEqual((self.code, self.model.calls, self.used()), (1, [], Decimal(0)))

    def test_changed_plan_closes_old_work(self):
        with mock.patch.object(ac.Cycle, "pay", autospec=True, side_effect=Money.pay_once(ac.Cycle.pay)):
            self.run_once(GOOD, clients=["shop-a"])
        (self.seed / "content" / "shop-a" / "plan.tsv").write_text(plan(["novaya"], "b" * 64), encoding="utf-8")
        self.commit("новый план")
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-novaya.md"])
        self.assertEqual(sorted(w["phase"] for w in self.works()), ["delivered", "stale"])

    def test_answer_formats(self):
        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Opener:
            def __init__(self, *bodies):
                self.bodies, self.seen = list(bodies), []

            def open(self, req, timeout):
                self.seen.append(req)
                b = self.bodies.pop(0)
                if isinstance(b, Exception):
                    raise b
                return Resp(b)

        token = b'{"value": "t0k"}'
        env = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://gh.test/x?a=1", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "r"}
        with mock.patch.dict(ac.os.environ, env):
            op = Opener(token, b'{"code": "ok", "month_left": 3}')
            self.assertEqual(ac.ask_server({"kind": "topics"}, op), ("ok", 3))
            self.assertEqual(op.seen[0].full_url, "https://gh.test/x?a=1&audience=echo-author-admission")
            self.assertEqual((op.seen[1].full_url, op.seen[1].get_header("Authorization")), (ac.ADMISSION_URL, "Bearer t0k"))
            for bad in (http(401), http(503), OSError("x"), b"[]", b"{}", b'{"code": "OK!"}', b'{"code": "ok", "month_left": true}',
                        b"\xff"):
                with self.subTest(bad=bad), self.assertRaises(ac.Halt) as e:
                    ac.ask_server({}, Opener(token, bad))
                self.assertNotIn("t0k", str(e.exception))
            with self.assertRaises(ac.Halt):
                ac.ask_server({}, Opener(b"{}"))
        with mock.patch.dict(ac.os.environ, {}, clear=True), self.assertRaises(ac.Halt):
            ac.ask_server({}, Opener())


class Delivery(Base):
    def test_main_moved_during_work(self):
        model = Model(GOOD, PASS)

        def other():
            (self.seed / "content" / "shop-b" / "prices.md").write_text("Кухня от 90 000 рублей.\n" * len(model.calls), encoding="utf-8")
            self.commit("вход соседа")
        model.before = other
        self.assertEqual(self.cycle(model).run(), 0)
        self.assertEqual(len(self.articles()), 1)
        self.assertIn("content/shop-b/prices.md", sh(self.origin, "ls-tree", "-r", "--name-only", "main"))

    def test_brief_changed_during_work_is_not_delivered(self):
        model = Model(GOOD, PASS)

        def other():
            (self.seed / "content" / "shop-a" / "brief-public.md").write_text(BRIEF % "shop-a" + f"\nНовое {len(model.calls)}.\n", encoding="utf-8")
            self.commit("бриф")
        model.before = other
        self.cycle(model, clients=["shop-a"]).run()
        self.assertEqual(self.articles(), [])

    def during_editor(self, action):
        """Проход shop-a, во время которого action меняет main перед ответом редактора."""
        model = Model(GOOD, PASS)
        model.before = lambda: action() if len(model.calls) == 2 else None
        self.model, self.code = model, self.cycle(model, clients=["shop-a"]).run()

    def neighbour(self, slug):
        """Статья того же текста, которую положил кто-то другой."""
        d = self.seed / "content" / "shop-a" / "2026-12"
        d.mkdir(exist_ok=True)
        title, _, body = GOOD("кухня на заказ").partition("\n\n")
        name, description = title.split("\n")
        (d / f"05-{slug}.md").write_text(
            f'---\ntitle: "{name[2:]}"\ndescription: "{description[10:]}"\ndate: 2026-12-28\nstatus: published\n'
            f"primary_query: кухня своими руками\n---\n{body}", encoding="utf-8")
        self.commit("чужая статья")

    def test_rules_are_checked_again_before_main(self):
        self.during_editor(lambda: self.neighbour("chuzhaya"))
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/05-chuzhaya.md"])
        self.assertIn("rule_at_delivery:", self.reasons()["shop-a", "stopped"])

    def other_client(self):
        """Тот же текст вышел у соседнего клиента (Issue #1569: исполнитель пишет в main мимо content-ci.yml)."""
        d = self.seed / "content" / "shop-b" / "2026-12"
        d.mkdir(exist_ok=True)
        title, _, body = GOOD("кухня на заказ").partition("\n\n")
        (d / "05-sosed.md").write_text(f'---\ntitle: "Соседняя статья о кухне"\ndate: 2026-12-28\n---\n{body}',
                                       encoding="utf-8")
        self.commit("статья соседа")

    def test_article_like_other_client_goes_back_to_author_and_not_to_main(self):
        self.other_client()
        self.run_once(*[GOOD] * (ac.MAX_REVISIONS + 1), clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-b/2026-12/05-sosed.md"])
        self.assertEqual(self.reasons()["shop-a", "stopped"], "rule:other-client-text")
        self.assertEqual(self.model.roles(), ["author"] * (ac.MAX_REVISIONS + 1))  # редактора не звали
        task = self.model.calls[1]["messages"][1]["content"]
        self.assertIn("[other-client-text] Похоже на чужую статью", task)
        self.assertIn("Перед заказом кухни проверьте размеры стен", task)
        # цитата ровно та строка, что совпала, а не соседняя (#1569)
        own = next(line for line in GOOD("кухня на заказ").split("\n\n", 1)[1].splitlines() if line.strip())
        self.assertIn(f"Совпавшие места: «{own.strip()[:80]}»", task)
        self.assertNotIn("shop-b", task)
        self.assertNotIn("Соседняя статья", task)

    def test_other_client_is_checked_again_before_main(self):
        self.during_editor(self.other_client)
        self.assertEqual(self.articles(), ["content/shop-b/2026-12/05-sosed.md"])
        self.assertEqual(self.reasons()["shop-a", "stopped"], "rule_at_delivery:other-client-text")

    def test_same_topic_written_by_other(self):
        self.during_editor(lambda: self.neighbour("pervaya"))
        self.assertEqual((self.code, self.reasons()["shop-a", "skipped"]), (0, "already_written"))
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/05-pervaya.md"])

    def test_commit_with_foreign_file_is_not_pushed(self):
        real, before = ac.git, sh(self.origin, "rev-parse", "main")

        def git(repo, *args, **kw):
            if args[0] == "commit":
                (repo / "content" / "shop-b" / "lishnee.md").write_text("x")
                real(repo, "add", "-A", "--", "content")
            return real(repo, *args, **kw)
        with mock.patch.object(ac, "git", git):
            self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.code, self.reasons()["-", "halt"]), (1, "коммит статьи меняет лишнее"))
        self.assertEqual(sh(self.origin, "rev-parse", "main"), before)

    def test_three_stops_in_a_week_need_a_person(self):
        for _ in range(ac.MAX_STOPPED):
            self.run_once("мусор", "мусор", clients=["shop-a"])
        p = self.seed / "content" / "shop-a" / "plan.tsv"
        p.write_text(p.read_text(encoding="utf-8") + "eshche\tстол в кухню\tобучение\tтаблица размеров модулей\tновая\tнет\tнет данных\tнет\n",
                     encoding="utf-8")
        self.commit("четвертая тема")
        self.run_once("мусор", clients=["shop-a"])
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"]), ([], "stuck"))
        self.now += dt.timedelta(days=8)
        self.run_once("мусор", "мусор", clients=["shop-a"])
        self.assertEqual(len(self.model.calls), 2)

    def test_pushed_but_not_recorded_is_found(self):
        real = ast_.State.save

        def save(state, message):
            if message.startswith("Итог"):
                raise ast_.StateError("обрыв")
            return real(state, message)
        with mock.patch.object(ast_.State, "save", save):
            self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual((self.code, len(self.articles())), (1, 1))
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-pervaya.md", "content/shop-a/2026-12/02-vtoraya.md"])
        self.assertEqual({w["topic"]: w["reason"] for w in self.works()}, {"pervaya": "found_in_main", "vtoraya": None})

    def test_article_removed_by_hand_is_not_written_again(self):
        self.run_once(GOOD, PASS, clients=["shop-a"])
        sh(self.seed, "pull", "-q", "origin", "main")
        (self.seed / self.articles()[0]).unlink()
        self.commit("статья снята")
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md"])
        ac.release(self.last.state, next(w["id"] for w in self.works() if w["topic"] == "pervaya"), self.now)
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertIn("content/shop-a/2026-12/02-pervaya.md", self.articles())

    def test_topic_left_plan_with_same_mark(self):
        with mock.patch.object(ac.Cycle, "pay", autospec=True, side_effect=Money.pay_once(ac.Cycle.pay)):
            self.run_once(GOOD, clients=["shop-a"])
        p = self.seed / "content" / "shop-a" / "plan.tsv"
        p.write_text("".join(x for x in p.read_text(encoding="utf-8").splitlines(True) if "pervaya" not in x), encoding="utf-8")
        self.commit("план руками")
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md"])
        self.assertEqual({w["topic"]: w["reason"] for w in self.works()}, {"pervaya": "topic_gone", "vtoraya": None})

    def test_broken_file_stops_only_its_client(self):
        bad = self.seed / "content" / "shop-a" / "2026-12"
        bad.mkdir()
        (bad / "01-staraya.md").write_bytes(b"---\ntitle: \xff\xfe\n---\n")
        self.commit("файл не в UTF-8")
        self.run_once(GOOD, PASS)
        self.assertEqual(self.reasons()["shop-a", "skipped"], "client_files_broken")
        self.assertIn("content/shop-b/2026-12/01-pervaya.md", self.articles())

    def test_unmarked_plan_is_refused(self):
        p = self.seed / "content" / "shop-a" / "plan.tsv"
        p.write_text(plan(["pervaya"]).replace("# plan_sha=", "# x="), encoding="utf-8")
        self.commit("план руками")
        self.run_once(clients=["shop-a"])
        self.assertEqual(self.reasons()["shop-a", "skipped"], "plan_unmarked")

    def test_sensitive_topic_is_left_to_people(self):
        p = self.seed / "content" / "shop-a" / "plan.tsv"
        p.write_text(plan(["pervaya", "vtoraya"]).replace("нет\n", "медицина\n", 1), encoding="utf-8")
        self.commit("план")
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.assertEqual(self.articles(), ["content/shop-a/2026-12/01-vtoraya.md"])


def topics(*queries):
    return json.dumps({"topics": [{"cluster": "Кухни", "query": q, "intent": "обучение", "asset": "Общая тема: таблица размеров по шагам",
                                   "reason": "нет такой страницы"} for q in queries]}, ensure_ascii=False)


class Topics(Base):
    def setUp(self):
        super().setUp()
        for c in ("shop-a", "shop-b"):
            (self.seed / "content" / c / "plan.tsv").unlink()
        self.commit("без плана")

    def files(self):
        return [x for x in sh(self.origin, "ls-tree", "-r", "--name-only", "main").splitlines() if "/topics/" in x]

    def test_new_brief_gets_topic_set(self):
        self.run_once(topics("как хранить посуду", "чем мыть фасады"), topics("какой выбрать цоколь"), clients=["shop-a"], topics_total=30)
        self.assertEqual((self.code, self.files()), (0, ["content/shop-a/topics/2026-12-22.json"]))
        body = json.loads(sh(self.origin, "show", "main:" + self.files()[0]))
        self.assertEqual((len(body["topics"]), body["source"]), (3, "model"))
        self.assertIn("как хранить посуду", self.model.calls[1]["messages"][1]["content"])
        self.assertEqual((self.model.calls[0]["reasoning"], self.model.calls[0]["max_tokens"]), ({"effort": "low"}, 12288))
        self.assertEqual({b["kind"] for b in self.asked}, {"topics"})
        self.run_once(clients=["shop-a"])  # ждет согласования плана клиентом
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"]), ([], "waiting_plan"))

    def test_topic_with_client_facts_reaches_the_set(self):
        own = "Данные компании: «срок изготовления 21 день»; что успеть до установки"
        body = json.loads(topics("как хранить посуду", "чем мыть фасады"))
        body["topics"][0]["asset"] = own
        self.run_once(json.dumps(body, ensure_ascii=False), clients=["shop-a"], topics_total=10)
        got = json.loads(sh(self.origin, "show", "main:" + self.files()[0]))["topics"]
        self.assertEqual([t["asset"] for t in got if t["query"] == "как хранить посуду"], [own])

    def test_bad_portion_repeats_only_itself(self):
        self.run_once(topics("как хранить посуду"), "мусор", topics("какой выбрать цоколь"), clients=["shop-a"], topics_total=30)
        self.assertEqual((len(self.model.calls), len(self.files())), (3, 1))

    def test_page_numbers_survive_a_restart_only_with_the_same_list(self):
        for name, changed in (("тот же", False), ("другой", True)):
            with self.subTest(name):
                inp = mock.Mock(client="shop-a", brief_sha="b" * 64, pages="https://a.example/1\tЛампы\t\n", queries=[],
                                titles=[], cdir=self.seed / "content" / "shop-a")
                work = ac.new_work(inp, "topics", "topics-2026-12", self.now, 0)
                body = json.loads(topics("как хранить посуду"))
                body["topics"][0]["pages"] = [1]
                work["steps"].append({"status": "ok", "role": "topics", "finish": "stop", "text": json.dumps(body)})
                if changed:
                    inp.pages = "https://a.example/0\tСтолы\t\n" + inp.pages
                got = json.loads(ac.next_topics_move(work, inp, 1).text)["topics"][0].get("pages")
                self.assertEqual(got, None if changed else ["https://a.example/1"])

    def test_pushed_but_not_recorded_set_is_found(self):
        real = ast_.State.save

        def save(state, message):
            if message.startswith("Итог"):
                raise ast_.StateError("обрыв")
            return real(state, message)
        with mock.patch.object(ast_.State, "save", save):
            self.run_once(topics("как хранить посуду"), clients=["shop-a"], topics_total=10)
        self.now += dt.timedelta(days=1)
        self.run_once(topics("чем мыть фасады"), clients=["shop-a"], topics_total=10)
        self.assertEqual((self.model.calls, len(self.files())), ([], 1))
        self.assertEqual([(w["phase"], w["reason"]) for w in self.works()], [("delivered", "found_in_main")])

    def test_stopped_set_is_not_ordered_again_this_month(self):
        self.run_once("мусор", "мусор", clients=["shop-a"], topics_total=10)
        self.run_once(topics("как хранить посуду"), clients=["shop-a"], topics_total=10)
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"]), ([], "topics_this_month"))

    def test_trial_does_not_order_topics(self):
        self.run_once(topics("как хранить посуду"), mode="trial")
        self.assertEqual((self.model.calls, self.files()), ([], []))

    def test_second_month_refill_when_plan_is_written(self):
        (self.seed / "content" / "shop-a" / "plan.tsv").write_text(plan(["pervaya"]), encoding="utf-8")
        self.commit("план из одной темы")
        self.run_once(GOOD, PASS, clients=["shop-a"])
        self.run_once(topics("как хранить посуду", "чем мыть фасады"), clients=["shop-a"], topics_total=10)
        self.assertEqual(len(self.files()), 1)
        self.run_once(clients=["shop-a"])  # тем хватает на следующий план: новый набор не заказывается
        self.assertEqual((self.model.calls, self.reasons()["shop-a", "skipped"]), ([], "plan_done"))


class Settings(Base):
    def test_config_is_strict(self):
        p = self.root / "a.toml"
        for change in (('mode = "on"', 'mode = "yes"'), ('mode = "on"', ""), ("day_rub = 100", "day_rub = 0"),
                       ("day_rub = 100", 'day_rub = "100"'), ("day_rub = 100", "day_rub = true"), ("month_rub = 1000", ""),
                       ("day_rub = 100", "day_rub = 100\nlimit = 5"), ("shop-b", "echo-ai"), ("shop-b", "../x"), ("shop-b", "shop-a"),
                       (AUTHOR, "openai/gpt-9"), (AUTHOR, "google/gemini-3.8-flash-lite"), (EDITOR, AUTHOR),
                       ("max_in = 170", "max_in = nan"), ("max_in = 170", ""), ("[editor]", "[editor]\nx = 1"),
                       ("day_rub = 100", "day_rub = 100\narticles_per_run = 9"), ("day_rub = 100", "day_rub = 100\nahead_days = 6"),
                       ("day_rub = 100", "day_rub = 100\narticles_per_day = 3")):
            p.write_text(CONFIG.replace(*change), encoding="utf-8")
            with self.subTest(change=change), self.assertRaises(ac.Halt):
                ac.load_config(p)
        p.write_text(CONFIG, encoding="utf-8")
        self.assertEqual(ac.load_config(p).day_rub, "100")
        with self.assertRaises(ac.Halt):
            ac.load_config(self.root / "none.toml")

    def main(self, *args, **env):
        repo, path = self.clone()
        out = io.StringIO()
        with mock.patch.dict(ac.os.environ, env), mock.patch("sys.stdout", out), mock.patch.object(
                ac.Cycle, "run", side_effect=AssertionError("запуск не ожидался")):
            code = ac.main([*args, "--repo", str(repo), "--state", str(path)])
        return code, json.loads(out.getvalue())

    def test_off_and_trial_by_schedule_do_nothing(self):
        for mode, event, want in (("off", "workflow_dispatch", {"mode": "off"}), ("off", "schedule", {"mode": "off"}),
                                  ("trial", "schedule", {"mode": "trial", "schedule": "skipped"})):
            (self.seed / "author.toml").write_text(CONFIG.replace('"on"', f'"{mode}"', 1) + f"# {event}\n", encoding="utf-8")
            self.commit(mode + event)
            self.assertEqual(self.main("run", GITHUB_EVENT_NAME=event, ROUTER_AI_RU="k"), (0, want))

    def test_no_key_stops(self):
        self.assertEqual(self.main("run", ROUTER_AI_RU="")[0], 1)

    def test_status_needs_no_key(self):
        code, data = self.main("status", ROUTER_AI_RU="")
        self.assertEqual((code, data["month_rub"], data["clients"]["shop-a"]["plan"]), (0, "0", "ok"))

    def test_status_asks_server_without_paying(self):
        asked = []

        def opened(req, timeout):
            if req.full_url.startswith("https://token.test/"):
                return io.BytesIO(b'{"value": "t"}')
            self.assertEqual(req.full_url, ac.ADMISSION_URL)  # каталог и модель не запрашиваются
            asked.append(json.loads(req.data))
            return io.BytesIO(b'{"code": "ok", "month_left": 5}' if asked[-1]["client"] == "shop-a"
                              else b'{"code": "stale_brief", "month_left": null}')

        before = ast_.remote_tip(self.clone()[0], "author-state")
        with mock.patch.object(ac.ga.OPENER, "open", opened):
            code, data = self.main("status", ROUTER_AI_RU="k", ACTIONS_ID_TOKEN_REQUEST_URL="https://token.test/?v=1",
                                   ACTIONS_ID_TOKEN_REQUEST_TOKEN="t")
        self.assertEqual((code, data["admission"]), (0, {"shop-a": "ok", "shop-b": "server:stale_brief"}))
        self.assertEqual((len(asked), data["month_rub"], data["works"]), (2, "0", []))
        self.assertEqual(ast_.remote_tip(self.clone()[0], "author-state"), before)

    def test_trial_stops_after_one_article_per_client(self):
        for _ in range(2):
            self.run_once(GOOD, PASS, mode="trial")
            self.now += dt.timedelta(hours=1)
        self.run_once(GOOD, PASS, mode="trial")
        self.assertEqual((self.model.calls, len(self.articles())), ([], 2))
        self.assertEqual(set(self.reasons().values()), {"trial_done"})


if __name__ == "__main__":
    unittest.main()
