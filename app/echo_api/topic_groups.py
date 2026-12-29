"""Какая группа тем нового набора продолжает группу прежнего (Issue #2067).

Выводы о группе (article_review.topic_feedback) копятся месяцами, а набор тем каждый раз пишется заново, и ту же группу
в нем могут назвать иначе. Пару находим по имени: то же имя (strategy.topic_key: словоформы и порядок слов не важны),
иначе единственное имя, где есть все слова прежнего, или наоборот («Экспертные статьи» и «Подготовка экспертных
статей»). Гадать нельзя, чужой вывод хуже потерянного, поэтому пары нет, если:
- таких имен несколько;
- имена лишь похожи: одно слово из четырех часто меняет услугу («Аренда ... офисов» и «Продажа ... офисов»);
- в одном из прежних наборов обе группы стояли рядом: это разные группы.
Правило одно у сервера и у scripts/check_topic_set.py.
"""
from collections.abc import Iterable

from echo_api import strategy as st


def _keys(names: Iterable) -> dict[str, str]:
    """{ключ группы: ее имя}; имена без значимых слов не берутся."""
    keys: dict[str, str] = {}
    for name in dict.fromkeys(n for n in names if isinstance(n, str)):  # имя группы повторено у каждой ее темы
        keys.setdefault(st.topic_key(name), name)
    keys.pop("", None)
    return keys


class Groups:
    """newest: имена групп новейшего набора; former: имена групп каждого прежнего набора."""

    def __init__(self, newest: Iterable, former: Iterable[Iterable] = ()):
        self._known = {key: (name, st.stemset(name)) for key, name in _keys(newest).items()}
        self._former = [_keys(names) for names in former]
        self._now: dict[str, str] = {}

    def matches(self, name: str) -> list[str]:
        """Имена, которые могут продолжать прежнюю группу: то же имя либо все вложенные. Пара это ровно одно имя."""
        old, stems = st.topic_key(name), st.stemset(name)
        if not old:
            return []
        if old in self._known:
            return [self._known[old][0]]
        near = [key for key, (_, other) in self._known.items() if stems <= other or other <= stems]
        if len(near) == 1 and any(old in keys and near[0] in keys for keys in self._former):
            return []
        return [self._known[key][0] for key in near]

    def now(self, name):
        """Имя прежней группы в новейшем наборе; пары нет: имя прежнее."""
        if not isinstance(name, str):
            return name
        if name not in self._now:
            found = self.matches(name)
            self._now[name] = found[0] if len(found) == 1 else name
        return self._now[name]
