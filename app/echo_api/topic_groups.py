"""Какая группа тем нового набора продолжает группу прежнего (Issue #2067).

Выводы о группе (article_review.topic_feedback) копятся месяцами, а набор тем каждый раз пишется заново, и ту же группу
в нем могут назвать иначе. Пару находим по имени: то же имя (strategy.topic_key: словоформы и порядок слов не важны),
иначе единственная похожая в любую сторону (strategy._similar: «Экспертные статьи» и «Подготовка экспертных статей»).
Похожих несколько или ни одной: пары нет, гадать нельзя. Правило одно у сервера и у scripts/check_topic_set.py.
"""
from collections.abc import Iterable

from echo_api import strategy as st


class Groups:
    """Группы новейшего набора."""

    def __init__(self, names: Iterable):
        self._known: dict[str, tuple[str, frozenset]] = {}
        self._now: dict[str, str] = {}
        for name in names:
            if isinstance(name, str) and st.topic_key(name):
                self._known.setdefault(st.topic_key(name), (name, st.stemset(name)))

    def matches(self, name: str) -> list[str]:
        """Имена, которые могут продолжать прежнюю группу: то же имя либо все похожие. Пара это ровно одно имя."""
        same = self._known.get(st.topic_key(name))
        if same is not None:
            return [same[0]]
        old = st.stemset(name)
        return [new for new, stems in self._known.values() if st._similar(old, stems) or st._similar(stems, old)]

    def now(self, name):
        """Имя прежней группы в новейшем наборе; пары нет: имя прежнее."""
        if not isinstance(name, str):
            return name
        if name not in self._now:
            found = self.matches(name)
            self._now[name] = found[0] if len(found) == 1 else name
        return self._now[name]
