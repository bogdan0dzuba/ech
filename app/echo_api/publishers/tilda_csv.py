"""CSV для импорта записей в поток (блог) Тильды: «Ещё -> Импорт записей из CSV».

Тильда не создает поля потока сама и просит сопоставить колонки файла с полями вручную (help.tilda.cc/cms-feeds),
поэтому колонки названы так же, как поля потока, которые создаются заранее по инструкции клиенту/нам.
Что Тильда делает при повторном импорте того же файла (дубли?), в документации нет: проверяется на тестовом проекте.
"""
import csv
import io
import re

from .base import Article

COLUMNS = ("Title", "Descr", "Text", "Date", "Slug")
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def build_csv(articles: list[Article], delimiter: str = ";") -> bytes:
    """UTF-8 с BOM (так файл одинаково читают Excel и Тильда), разделитель по умолчанию «;»."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=delimiter, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for a in articles:
        if not SLUG.fullmatch(a.slug):
            raise ValueError("slug должен быть латиницей, цифрами и дефисами")
        if not a.title.strip() or not a.html.strip():
            raise ValueError("пустой заголовок или текст")
        writer.writerow([a.title, a.description, a.html, a.published_on, a.slug])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")
