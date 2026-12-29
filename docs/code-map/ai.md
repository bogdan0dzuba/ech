# Нейросети

Назначение: Панель контрольных вопросов, замеры ответов нейросетей, расходы и лимиты, выводы для команды.
Сервер: `ai_answer` `ai_insights` `ai_keys` `ai_launch` `ai_panel*` `ai_probe_*` `ai_providers` `ai_results` `admin_ai_*`
Кабинет: `screens/AiVisibility*` `screens/aiVisibility*` `admin/AiKeys*` `admin/aiKeys*` `admin/AiProbe*` `admin/aiProbe*` `admin/AiPanelEditor*` `api/aiProbe*`
Документы: `CABINET.md` `AI-VISIBILITY.md` `AI-PROBE-PROVIDERS.md` `AI-PROBE-STORAGE.md` `AI-INSIGHTS.md`
Тесты: `test_ai_answer` `test_ai_insights` `test_ai_launch` `test_ai_panel*` `test_ai_probe_*` `test_ai_results` `test_admin_ai_*`

Входы: `ai_panel_routes`, админские `admin_ai_*_routes`.

Не ломать:
- Платная попытка сначала резервируется атомарно в `ai_probe_limits`; лимиты меняет только суперадмин.
- Платные запросы без согласования владельца запрещены.
