# Стратегия

Назначение: Набор тем, план месяца и его согласование, калитка выпуска по индексации, вход генерации статей.
Сервер: `strategy*` `admin_strategy_routes` `topics_input` `generation_input` `query_norm` `topic_research` `niche_reach` `topic_groups` `index_gate` `admin_index_gate_routes`
Кабинет: `screens/Strategy*` `screens/strategy*` `screens/PlanMonth*` `screens/planMonth*` `admin/Strategy*`
Документы: `CABINET.md` `STRATEGY.md` `INDEX-GATE.md` `CONTENT-GENERATION.md` `TOPIC-RESEARCH.md` `NICHE-REACH.md`
Тесты: `test_strategy*` `test_index_gate` `test_topic_research` `test_niche_reach`

Входы: `strategy_routes`, раздел «Стратегия» админки.

Не ломать:
- `strategy` это чистые функции без сети, базы и моделей.
- У `scripts/check_articles.py` своя копия нормализации `query_norm`: совпадение держит тест, менять обе вместе.
- Условия согласования плана клиентом всегда полного уровня приемки.
