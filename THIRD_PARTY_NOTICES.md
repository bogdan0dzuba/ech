# Уведомления о стороннем коде

Здесь перечислены сторонние проекты, из которых в Echo AI перенесен код или текст либо адаптированы алгоритмы. Файл, куда что-то перенесено, в шапке ссылается на источник и коммит. Правило: `docs/research/openseo/README.md`, раздел 8.

## OpenSEO

Источник: https://github.com/every-app/open-seo, коммит 90ec204eea64ac7ee6347f01ddd50f3c8edbd246. Используется: адаптация алгоритмов и правил (Issue #962). Название и логотип OpenSEO не используются.

```
MIT License

Copyright (c) 2026 Ben Senescu

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## OpenCorpora

Источник: http://opencorpora.org, словарь русского языка в пакете `pymorphy3-dicts-ru` 2.4.417150.4580142 (PyPI). Используется: разбор слов в `app/echo_api/query_mask.py` через библиотеку `pymorphy3` (MIT). Код и словарь в репозиторий не перенесены, ставятся как зависимость. Данные словаря: лицензия Creative Commons Attribution-ShareAlike 3.0 Unported, https://creativecommons.org/licenses/by-sa/3.0/.
