# Стратегия

Назначение: Набор тем, план месяца и его согласование, калитка выпуска по индексации, вход генерации статей.
Сервер: `strategy*` `admin_strategy_routes` `topics_input` `generation_input` `query_norm` `index_gate` `admin_index_gate_routes` `search_updates`
Кабинет: `screens/Strategy*` `screens/strategy*` `screens/PlanMonth*` `screens/planMonth*` `admin/Strategy*`
Документы: `STRATEGY.md` `INDEX-GATE.md` `CONTENT-GENERATION.md`
Тесты: `test_strategy*` `test_index_gate`

Входы: `strategy_routes`, раздел «Стратегия» админки.

Не ломать:
- `strategy` это чистые функции без сети, базы и моделей.
- Нормализация запроса `query_norm` общая с `scripts/check_articles.py`: менять только вместе.
- Условия согласования плана клиентом всегда полного уровня приемки.
