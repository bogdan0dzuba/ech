"""Ключи шлюза ИИ в админке (решение 48): роль, шифрование, маска, журнал, проверка /models, защита от утечки."""
import json
import logging
import uuid

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from echo_api import admin_routes, ai_keys, crypto
from echo_api import site_probe as sp
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, PlatformAuditLog, PlatformSecret, now

H = {"Origin": ORIGIN}
KEY = "sk-live-TEST-a8f3c9d2e7b14f60-9z9z"  # не настоящий ключ
KEY2 = "sk-second-TEST-77aa88bb99cc00dd-QwEr"
BEGET = "https://api-llm.beget.com/v1"
ROUTER = "https://routerai.ru/api/v1"


class FakeResponse:
    def __init__(self, status, body=b"", truncated=False):
        self.status, self.body, self.truncated = status, body, truncated


class FakeFetcher:
    def __init__(self):
        self.calls = []
        self.reply = FakeResponse(200, json.dumps({"object": "list", "data": [
            {"id": "google/gemini-3.8-flash"}, {"id": "anthropic/claude-sonnet-5.5"}, {"id": 5}, "x"]}).encode())
        self.error = None
        self.on_call = None
        self.anonymous = FakeResponse(401)  # без ключа шлюз отказывает: значит, ключ проверен

    def get(self, url, limit, follow=True, request_headers=None):
        self.calls.append({"url": url, "follow": follow, "headers": dict(request_headers or {})})
        if "Authorization" not in (request_headers or {}):
            return self.anonymous
        if self.on_call:
            self.on_call()
        if self.error:
            raise self.error
        return self.reply


@pytest.fixture
def fetcher():
    f = FakeFetcher()
    app.dependency_overrides[admin_routes.get_fetcher] = lambda: f
    yield f
    app.dependency_overrides.pop(admin_routes.get_fetcher, None)


@pytest.fixture
def admin(web, gw, monkeypatch):
    """Владелец (логин из ECHO_SUPERADMIN_YANDEX_LOGIN) после входа становится super_admin."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def client_user(gw, uid="2002", login="petr"):
    gw.info = y.YandexUser(uid, login, "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    return other


def create(web, **kw):
    body = {"name": "Роутер ИИ", "base_url": ROUTER, "model": "google/gemini-3.8-flash", "key": KEY,
            "is_primary": True}
    body.update(kw)
    return web.post("/api/admin/ai-keys", json=body, headers=H)


def assert_no_key(*texts):
    for t in texts:
        assert KEY not in t and KEY2 not in t
        assert KEY[8:24] not in t  # и средней части ключа


# ---- роль и матрица маршрутов ------------------------------------------------------------------

def test_owner_becomes_super_admin_others_stay_client(admin, db, gw):
    assert admin.get("/api/me").json()["platform_role"] == "super_admin"
    other = client_user(gw)
    assert other.get("/api/me").json()["platform_role"] == "client"
    roles = dict(db.execute(select(AppUser.yandex_login, AppUser.platform_role)).all())
    assert roles == {"ivan": "super_admin", "petr": "client"}


def test_second_owner_login_does_not_take_super_admin(admin, db, gw, monkeypatch):
    """Смена переменной логина не передает роль: super_admin один и привязан к человеку."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "petr")
    other = client_user(gw)
    assert other.get("/api/me").json()["platform_role"] == "client"
    assert admin.get("/api/me").json()["platform_role"] == "super_admin"


def test_only_one_super_admin_in_database(admin, db):
    with pytest.raises(IntegrityError):
        db.execute(text("INSERT INTO app_user (id, yandex_uid, yandex_login, display_name, platform_role, created_at) "
                        "VALUES (gen_random_uuid(), 'u2', 'b', 'B', 'super_admin', now())"))
    db.rollback()


def _admin_routes():
    return [(p, m) for p, methods, _ in admin_routes.api_routes(app) if p.startswith("/api/admin") for m in methods]


def _call(c, route, headers=H):
    path, method = route
    for name in ("{key_id}", "{user_id}", "{invite_id}", "{grant_id}", "{client_id}", "{import_id}", "{report_id}",
                 "{request_id}", "{transaction_id}", "{publication_id}", "{proposal_id}", "{cost_id}"):
        path = path.replace(name, "00000000-0000-0000-0000-000000000000")
    return c.request(method, path, headers=headers, json={} if method in ("POST", "PATCH", "PUT") else None)


AI_KEYS = {("/api/admin/ai-keys", "GET"), ("/api/admin/ai-keys/{key_id}/check", "POST"),
           ("/api/admin/telegram-bot", "GET"),  # бот уведомлений: раздел «Ключи ИИ» (решение 51)
           ("/api/admin/vk-key", "GET"),  # сервисный ключ ВКонтакте: смотреть
           ("/api/admin/threads-app", "GET"),  # приложение Meta для Threads: смотреть
           ("/api/admin/telegram-bot/team-chat", "GET")}  # чат оповещений команды: смотреть (решение 1228)
AUDIT = {("/api/admin/audit", "GET")}  # журнал: раздел «Журнал действий» (Issue #191)
CLIENTS = {("/api/admin/clients", "GET"),
           # приглашения клиентов: раздел «clients» (миграция 0083)
           ("/api/admin/client-add", "GET"), ("/api/admin/client-add", "POST"),  # форма нового клиента (Issue #1671)
           ("/api/admin/client-add/exists", "GET"),  # подсказка в ней: сайт уже есть у клиента
           ("/api/admin/client-invites", "GET"), ("/api/admin/client-invites", "POST"),
           ("/api/admin/client-invites/prepare", "POST"),
           ("/api/admin/client-invites/{invite_id}/resend", "POST"),
           ("/api/admin/client-invites/{invite_id}", "DELETE"),
           ("/api/admin/clients/{client_id}/overview", "GET"),  # карточка клиента: раздел «clients» (18.12)
           ("/api/admin/clients/{client_id}/asks", "GET"),  # что отправить клиенту: раздел «clients»
           ("/api/admin/clients/{client_id}/asks.pdf", "GET"),
           ("/api/admin/clients/{client_id}/asks/telegram", "POST"),
           ("/api/admin/clients/{client_id}/test", "POST"),  # метка «тестовый проект»: раздел «clients»
           ("/api/admin/clients/{client_id}/archive", "POST"),  # архив списка клиентов: раздел «clients»
           ("/api/admin/clients/{client_id}/contacts", "PUT"),  # контакт клиента: раздел «clients» (решение 949)
           ("/api/admin/clients/{client_id}/login", "POST"),  # вход клиента в кабинет сотрудника (Issue #1671)
           ("/api/admin/clients/{client_id}/login/{user_id}", "DELETE"),
           ("/api/admin/clients/{client_id}/publishing/pause", "POST"),  # пауза клиента (Issue #242)
           ("/api/admin/clients/{client_id}/publishing/resume", "POST"),
           ("/api/admin/clients/{client_id}/google-check", "GET"),  # санкции Google (Issue #2037)
           ("/api/admin/clients/{client_id}/google-check", "POST"),
           ("/api/admin/clients/{client_id}/brief-public", "GET"),  # облачный бриф для просмотра (Issue #96)
           ("/api/admin/clients/{client_id}/company-profile", "GET"),  # «О компании», вкладка (решение 967)
           ("/api/admin/deletion-requests", "GET"),  # заявки на удаление данных: список (Issue #195)
           ("/api/admin/clients/{client_id}/brief-exports", "GET"),  # журнал выгрузки брифа (Issue #371)
           ("/api/admin/brief-exports", "GET"),  # тот же журнал по client_ref (после удаления клиента)
           # исходный срез показателей сайта: раздел «clients» (Issue #377, решение 85)
           ("/api/admin/clients/{client_id}/baseline", "GET"), ("/api/admin/clients/{client_id}/baseline", "POST"),
           ("/api/admin/clients/{client_id}/baseline/control", "PUT"),
           # формат статьи канала «репозиторий сайта» (решение 131): раздел «clients»
           ("/api/admin/clients/{client_id}/repo-access", "GET"),
           ("/api/admin/clients/{client_id}/repo-access/format", "PUT"),
           ("/api/admin/clients/{client_id}/repo-access/format/suggest", "POST"),  # этап 4а (Issue #754)
           # правка вышедших страниц сотрудником (docs/PAGE-EDIT.md, раздел 4а): раздел «clients»
           ("/api/admin/clients/{client_id}/page-merge", "GET"),
           *(("/api/admin/clients/{client_id}/page-merge" + p, "POST") for p in (
               "/proposals", "/approve", "/reject", "/rollback", "/resume", "/check")),
           ("/api/admin/clients/{client_id}/page-edit", "GET"),
           ("/api/admin/clients/{client_id}/page-edit/near", "GET"),
           *(("/api/admin/clients/{client_id}/page-edit" + p, "POST") for p in (
               "/read", "/proposals", "/links", "/links/proposals", "/links/auto", "/links/approve",
               "/{edit_id}/approve", "/{edit_id}/reject", "/{edit_id}/rollback", "/{edit_id}/check")),
           # правка старых записей WordPress сотрудником (Issue #1590): раздел «clients»
           ("/api/admin/clients/{client_id}/site-edit", "GET"),
           ("/api/admin/clients/{client_id}/site-edit/text", "POST"),
           ("/api/admin/clients/{client_id}/site-edit/{edit_id}/text", "GET"),
           *(("/api/admin/clients/{client_id}/site-edit" + p, "POST") for p in (
               "/proposals", "/{edit_id}/approve", "/{edit_id}/reject", "/{edit_id}/rollback", "/{edit_id}/check")),
           # подключение Тильды у клиента (Issue #807): раздел «clients»
           ("/api/admin/clients/{client_id}/tilda", "GET"), ("/api/admin/clients/{client_id}/tilda", "PUT"),
           ("/api/admin/clients/{client_id}/tilda", "DELETE"),
           ("/api/admin/clients/{client_id}/baseline/items", "POST"),
           ("/api/admin/clients/{client_id}/baseline/capture", "POST"),
           ("/api/admin/clients/{client_id}/baseline/seal", "POST"),
           # набор тем стратегии и потолок статей в месяц (Issue #452), раздел «clients»
           ("/api/admin/clients/{client_id}/strategy-topics", "GET"),
           ("/api/admin/clients/{client_id}/webmaster-queries", "GET"),
           # подробности Вебмастера: проблемы сайта, события страниц, внешние ссылки (Issue #973), раздел «clients»
           ("/api/admin/clients/{client_id}/webmaster-details", "GET"),
           # входящие ссылки сайта и страницы для ссылок на статью (Issue #971), раздел «clients»
           ("/api/admin/clients/{client_id}/site-links", "GET"),
           ("/api/admin/clients/{client_id}/site-links/suggest", "GET"),
           ("/api/admin/clients/{client_id}/strategy-topics", "POST"),
           ("/api/admin/clients/{client_id}/strategy-month", "PUT"),
           ("/api/admin/clients/{client_id}/strategy-reviews", "POST"),
           ("/api/admin/clients/{client_id}/strategy-reviews/remove", "POST"),
           ("/api/admin/clients/{client_id}/strategy-ymyl", "PUT"),  # ymyl тем плана (PR #833)
           # просмотр выгрузки плана в генерацию (Issue #514); сама выгрузка с брифом в SUPER_ONLY
           ("/api/admin/clients/{client_id}/generation-input", "GET"),
           # просмотр входа треда набора тем (Issue #516); сама выгрузка с брифом в SUPER_ONLY
           ("/api/admin/clients/{client_id}/topics-input", "GET"),
           # панель контрольных вопросов к нейросетям (Issue #658, решение 142), раздел «clients»
           ("/api/admin/clients/{client_id}/ai-panel", "GET"),
           ("/api/admin/clients/{client_id}/ai-panel/draft", "POST"),
           ("/api/admin/clients/{client_id}/ai-panel/draft", "DELETE"),
           ("/api/admin/clients/{client_id}/ai-panel/draft/questions", "POST"),
           ("/api/admin/clients/{client_id}/ai-panel/draft/questions/{key}", "PUT"),
           ("/api/admin/clients/{client_id}/ai-panel/draft/questions/{key}", "DELETE"),
           ("/api/admin/clients/{client_id}/ai-panel/draft/aliases", "PUT"),
           ("/api/admin/clients/{client_id}/ai-panel/draft/approve", "POST"),
           # выводы из замеров нейросетей, только чтение (Issue #972)
           ("/api/admin/clients/{client_id}/ai-insights/gaps", "GET"),
           ("/api/admin/clients/{client_id}/ai-insights/sources", "GET"),
           ("/api/admin/clients/{client_id}/ai-insights/order", "GET"),
           ("/api/admin/clients/{client_id}/ai-insights/compare", "GET"),
           ("/api/admin/clients/{client_id}/ai-insights/services", "GET"),
           # калитка выпуска по индексации (Issue #609, решение 147), раздел «clients»
           ("/api/admin/clients/{client_id}/index-gate", "GET"),
           ("/api/admin/clients/{client_id}/index-gate", "PUT"),
           # «Ждет решения» (Issue #621, решение 150): список и решения по публикациям, раздел «clients»
           ("/api/admin/publications/attention", "GET"),
           ("/api/admin/publications/files/{file_id}/decision", "POST"),
           ("/api/admin/publications/{client_id}/{publication_id}/decision", "POST"),
           ("/api/admin/publications/{client_id}/{publication_id}/retry", "POST"),
           # ручные отметки «вышло» и отмена ошибочной (Issue #426, решение 1895), раздел «clients»
           ("/api/admin/publications/{client_id}/manual", "GET"),
           ("/api/admin/publications/{client_id}/{publication_id}/undo-published", "POST"),
           ("/api/admin/publications/{client_id}/{publication_id}/prices-checked", "POST"),
           # аудит сайта потенциального клиента и PDF (решение 1617), раздел «clients»
           ("/api/admin/site-audits", "GET"), ("/api/admin/site-audits", "POST"),
           ("/api/admin/site-audits/{report_id}/pdf", "POST"), ("/api/admin/site-audits/bot", "GET"),
           ("/api/admin/site-audits/bot/code", "POST"), ("/api/admin/site-audits/bot", "DELETE")}
# маршруты раздела «finance»: у обычного admin закрыт по умолчанию (решение 52), super_admin проходит
FINANCE = {("/api/admin/finance", "GET"), ("/api/admin/finance/accounts", "POST"),
           ("/api/admin/finance/template", "GET"), ("/api/admin/finance/imports", "POST"),
           ("/api/admin/finance/imports", "GET"), ("/api/admin/finance/imports/{import_id}/confirm", "POST"),
           ("/api/admin/finance/imports/{import_id}/reject", "POST"),  # счета и выписки (Issues #67, #68)
           # статусы и оплаты клиентов (Issue #93)
           ("/api/admin/finance/organizations", "GET"), ("/api/admin/finance/organizations", "POST"),
           ("/api/admin/finance/organizations/{organization_id}", "PUT"),
           ("/api/admin/finance/organizations/projects/{client_id}", "PUT"),
           ("/api/admin/finance/costs", "POST"), ("/api/admin/finance/costs/{cost_id}/void", "POST"),
           ("/api/admin/finance/profitability", "GET"),
           ("/api/admin/finance/clients", "GET"), ("/api/admin/finance/clients/{client_id}", "GET"),
           ("/api/admin/finance/clients/{client_id}/status", "POST"),
           ("/api/admin/finance/clients/{client_id}/payments", "POST"),
           ("/api/admin/finance/payments/{payment_id}/void", "POST"),
           ("/api/admin/finance/payments/{payment_id}/link", "POST"), ("/api/admin/finance/reconciliation", "GET"),
           # ДДС, приходы по клиентам, операции и разметка, статьи и счета (Issue #69)
           ("/api/admin/finance/categories", "GET"), ("/api/admin/finance/categories", "POST"),
           ("/api/admin/finance/categories/seed", "POST"),
           ("/api/admin/finance/categories/{category_id}", "POST"),
           ("/api/admin/finance/accounts/{account_id}", "POST"),
           ("/api/admin/finance/accounts/{account_id}/remove", "POST"),
           ("/api/admin/finance/transactions", "GET"), ("/api/admin/finance/transactions.csv", "GET"),
           ("/api/admin/finance/transactions/label", "POST"),
           ("/api/admin/finance/dds", "GET"), ("/api/admin/finance/income", "GET")}
# только просмотр прибыли и счета (Issue #1671)
FINANCE_VIEW = {("/api/admin/finance/view/profit", "GET"), ("/api/admin/finance/view/account", "GET")}
# чей платеж и какой период оплачен (Issue #1671); отмена в SUPER_ONLY
RECEIPTS = {("/api/admin/finance/receipts", "GET"), ("/api/admin/finance/receipts/waiting", "GET"),
            ("/api/admin/finance/receipts/{transaction_id}/assign", "POST")}
# раздел «leads» (Issue #202)
LEADS = {("/api/admin/audit-leads/{report_id}/proposals", "GET"),
         ("/api/admin/audit-leads/{report_id}/proposals", "POST"),
         ("/api/admin/audit-leads/{report_id}/proposals/{proposal_id}/approve", "POST"),
         ("/api/admin/sales", "GET"), ("/api/admin/sales/{report_id}", "GET"),
         ("/api/admin/sales/{report_id}", "POST"), ("/api/admin/sales", "POST"),
         ("/api/admin/sales/{report_id}/notes", "POST"), ("/api/admin/sales/{report_id}/notes/{note_id}", "PUT"),
         ("/api/admin/sales/{report_id}/notes/{note_id}/delete", "POST"),
         ("/api/admin/sales/{report_id}/recheck", "POST"),
         ("/api/admin/audit-leads", "GET"), ("/api/admin/audit-leads/erase-by-contact", "POST"),
         ("/api/admin/audit-leads/stop-mail", "POST"),
         ("/api/admin/audit-leads/{report_id}/contact", "POST"),
         ("/api/admin/audit-leads/{report_id}/pdf", "POST"),
         ("/api/admin/audit-leads/{report_id}/status", "POST"),
         ("/api/admin/audit-leads/{report_id}/erase", "POST"), ("/api/admin/audit-consent", "GET")}
SUPER_ONLY = {
    ("/api/admin/engine", "GET"),  # «Состояние движка» (Issue #1100)
    ("/api/admin/clients/{client_id}/hidden", "POST"),  # скрыть проект от остальных администраторов (Issue #1671)
    # лимиты расходов на замеры нейросетей и флаг live: только суперадмин (Issue #661)
    ("/api/admin/ai-probe", "GET"), ("/api/admin/ai-probe/limits", "PUT"), ("/api/admin/ai-probe/live", "PUT"),
    ("/api/admin/ai-probe/launch", "POST"),
    ("/api/admin/draft-rewrite", "GET"), ("/api/admin/draft-rewrite", "PUT"),
    ("/api/admin/draft-rewrite/pictures", "PUT"),
    ("/api/admin/ai-keys", "POST"), ("/api/admin/ai-keys/{key_id}", "PATCH"), ("/api/admin/ai-keys/{key_id}", "DELETE"),
    ("/api/admin/admins", "GET"), ("/api/admin/admins", "POST"), ("/api/admin/admins/{user_id}", "DELETE"),
    ("/api/admin/admins/{user_id}/disable", "POST"), ("/api/admin/admins/{user_id}/enable", "POST"),
    ("/api/admin/admins/{user_id}/sections", "PUT"),
    ("/api/admin/admins/{user_id}/totp/reset", "POST"),  # сброс приложения TOTP админа (Issue #64)
    ("/api/admin/admin-invites/{invite_id}", "DELETE"), ("/api/admin/signup", "GET"), ("/api/admin/signup", "PUT"),
    ("/api/admin/signup/allowlist", "POST"), ("/api/admin/signup/allowlist/{grant_id}", "DELETE"),
    ("/api/admin/vk-key", "PUT"), ("/api/admin/vk-key", "DELETE"),
    ("/api/admin/threads-app", "PUT"), ("/api/admin/threads-app", "DELETE"),
    ("/api/admin/telegram-bot", "PUT"), ("/api/admin/telegram-bot", "DELETE"),
    # приходы на счет компании: и чтение только для super_admin (Issue #1595)
    ("/api/admin/bank-income", "GET"), ("/api/admin/bank-income/token", "PUT"), ("/api/admin/bank-income", "PATCH"),
    ("/api/admin/bank-income/accounts", "PUT"), ("/api/admin/bank-income/topic", "PUT"),
    ("/api/admin/bank-income/code", "POST"), ("/api/admin/bank-income/test", "POST"),
    ("/api/admin/bank-income", "DELETE"),
    ("/api/admin/telegram-bot/team-chat/code", "POST"), ("/api/admin/telegram-bot/team-chat/test", "POST"),
    ("/api/admin/telegram-bot/team-chat/topic", "PUT"),
    ("/api/admin/telegram-bot/team-chat", "DELETE"),  # привязка чата оповещений команды (решение 1228)
    ("/api/admin/audit-consent", "PUT"), ("/api/admin/audit-consent/off", "POST"),  # сбор контактов (Issue #202)
    ("/api/admin/clients/{client_id}/brief-public/approve", "POST"),  # просмотр и выгрузка облачного брифа:
    ("/api/admin/clients/{client_id}/brief-public/export", "POST"),  # только владелец (Issue #96, решение 20)
    ("/api/admin/clients/{client_id}/generation-input", "POST"),  # архив для генерации с облачным брифом (Issue #514)
    ("/api/admin/clients/{client_id}/topics-input", "POST"),  # вход треда набора тем с облачным брифом (Issue #516)
    ("/api/admin/clients/{client_id}/handoff", "GET"),  # передача проекта другому сотруднику (Issue #1220)
    ("/api/admin/clients/{client_id}/handoff", "POST"),
    ("/api/admin/clients/{client_id}/slug", "POST"),  # переименовать slug клиента (Issue #457)
    ("/api/admin/brief-exports/{export_id}/copy-deleted", "POST"),  # копия брифа удалена у получателя (Issue #371)
    ("/api/admin/deletion-requests/{request_id}/approve", "POST"),  # решение по заявке на удаление данных (Issue #195)
    ("/api/admin/deletion-requests/{request_id}/decline", "POST"),
    ("/api/admin/deletion-requests/{request_id}/reopen", "POST"),  # возврат одобренной заявки в рассмотрение (#627)
    # запрет публикатора после восстановления базы (Issue #373, решение 86): состояние, включение, снятие
    ("/api/admin/publisher/guard", "GET"), ("/api/admin/publisher/guard/hold", "POST"),
    ("/api/admin/publisher/guard/release", "POST"),
    # выгрузка комментариев клиента автору статей (модель вне России): как выгрузка брифа, только super_admin (#621)
    ("/api/admin/publications/{client_id}/revisions.md", "POST"),
    # отменить привязку поступления и список, из которого ее отменяют (Issue #1671)
    ("/api/admin/finance/receipts/{transaction_id}/undo", "POST"), ("/api/admin/finance/receipts/linked", "GET"),
    ("/api/admin/clients/{client_id}/internal", "POST"),  # внутренний проект вне выручки (решение 945)
}
# тариф клиента и автопубликация: «service_packages» или «finance» (Issue #1671)
PACKAGES = {("/api/admin/clients/{client_id}/service-activation", "GET"),
            ("/api/admin/clients/{client_id}/service-activation", "PUT"),
            ("/api/admin/clients/{client_id}/service-package", "GET"),
            ("/api/admin/clients/{client_id}/service-package", "PUT"),
            ("/api/admin/clients/{client_id}/package", "GET"), ("/api/admin/clients/{client_id}/package", "PUT"),
            ("/api/admin/clients/{client_id}/package/end", "POST"),
            ("/api/admin/clients/{client_id}/package/activate", "POST"),
            ("/api/admin/clients/{client_id}/package/extend", "POST"),
            ("/api/admin/clients/{client_id}/package/history", "GET"),
            ("/api/admin/clients/{client_id}/service/suspend", "POST"),
            ("/api/admin/clients/{client_id}/service/resume", "POST")}
# справочник тарифов меняет «tariffs» или «finance», читает и тот, кто назначает
TARIFFS = {("/api/admin/tariffs", "POST"), ("/api/admin/tariffs/{plan_id}", "PATCH")}
TARIFF_LIST = {("/api/admin/tariffs", "GET")}
# переход на другой домен требует одновременно clients и finance, первые оплаты по заявкам еще и leads
DOMAIN_MOVE = {("/api/admin/clients/{client_id}/domain-move", "GET"),
               ("/api/admin/clients/{client_id}/domain-move", "POST"),
               ("/api/admin/clients/{client_id}/domain-move/activate", "POST"),
               ("/api/admin/clients/{client_id}/domain-move/cancel", "POST")}
LEAD_CREDIT = {("/api/admin/finance/lead-credit", "GET"), ("/api/admin/finance/lead-credit", "POST")}

# Что нужно маршруту: набор условий, выполнены должны быть все; в условии разделы, хватает любого из них.
MATRIX = [(CLIENTS, [{"clients"}]), (AI_KEYS, [{"ai_keys"}]), (AUDIT, [{"audit"}]), (LEADS, [{"leads"}]),
          (FINANCE, [{"finance"}]),
          (FINANCE_VIEW, [{"finance", "finance_view"}]), (RECEIPTS, [{"finance", "receipts"}]),
          (PACKAGES, [{"finance", "service_packages"}]),
          (TARIFFS, [{"finance", "tariffs"}]), (TARIFF_LIST, [{"finance", "service_packages", "tariffs"}]),
          (DOMAIN_MOVE, [{"clients"}, {"finance"}]), (LEAD_CREDIT, [{"clients"}, {"finance"}, {"leads"}]),
          (SUPER_ONLY, ["super_admin"])]
NEEDS = {route: need for routes, need in MATRIX for route in routes}


def staff_user(gw, db, uid="3003", login="olga", sections=("ai_keys", "audit", "clients")):
    """Обычный admin (не super_admin): вошел клиентом, роль выдана в базе."""
    c = client_user(gw, uid, login)
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = :u"), {"u": uid})
    if sections:
        db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, s, now() FROM app_user, "
                        "unnest(CAST(:s AS text[])) AS s WHERE yandex_uid = :u"), {"u": uid, "s": list(sections)})
    db.commit()
    return c


def _needs(dependant) -> list:
    """Условия маршрута по его зависимостям: разделы из require_section, "super_admin" из require_super."""
    found = []
    for d in dependant.dependencies:
        if d.call is admin_routes.require_super:
            found.append("super_admin")
        elif getattr(d.call, "role_guard", False):
            found.append(set(d.call.sections))  # у зависимости с role_guard без sections матрица падает
        found += _needs(d)
    return found


def test_every_admin_route_declares_who_opens_it():
    """Новый маршрут или новый раздел у прежнего маршрута без записи в MATRIX роняет тест: молча ничего не открыть."""
    assert sum(len(routes) for routes, _ in MATRIX) == len(NEEDS), "маршрут записан в матрице дважды"
    actual = {}
    for path, methods, dependant in admin_routes.api_routes(app):
        if path.startswith("/api/admin"):
            needs = _needs(dependant)
            unique = [n for i, n in enumerate(needs) if n not in needs[:i]]
            actual.update({(path, m): sorted(unique, key=sorted) for m in methods})
    assert set(actual) == set(NEEDS), "новый маршрут админки: добавьте его в матрицу"
    wrong = {route: need for route, need in actual.items() if need != sorted(NEEDS[route], key=sorted)}
    assert wrong == {}


@pytest.mark.parametrize("sections", [("service_packages",), ("tariffs",), ("finance",), ("finance_view",),
                                      ("receipts",), ("leads",),
                                      ("ai_keys", "audit", "clients"), ("clients", "service_packages", "tariffs")])
def test_sections_open_only_their_routes(admin, db, gw, fetcher, sections):
    """Сотрудник с этими разделами: настоящий запрос к каждому маршруту. Лишнего не открыто, свое открыто."""
    staff = staff_user(gw, db, sections=sections)
    for route, need in NEEDS.items():
        r = _call(staff, route)
        if need == ["super_admin"]:
            assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"}), route
        elif all(n & set(sections) for n in need):
            assert r.status_code not in (401, 403), route
        else:
            assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), route


def test_route_matrix_anonymous_client_admin_super(admin, db, gw, fetcher):
    """Каждый маршрут /api/admin/*: аноним 401, клиент 403 admin_only, admin без разделов 403; super_admin проходит
    проверку роли везде."""
    routes = _admin_routes()
    anon = TestClient(app, follow_redirects=False)
    other = client_user(gw)
    closed = staff_user(gw, db, "4004", "anna", sections=())
    for route in routes:
        r = _call(closed, route)
        expected = "super_admin_only" if route in SUPER_ONLY else "section_closed"
        assert (r.status_code, r.json()) == (403, {"error": expected}), route
        assert _call(anon, route).status_code == 401, route
        r = _call(other, route)
        assert (r.status_code, r.json()) == (403, {"error": "admin_only"}), route
        assert _call(admin, route).status_code not in (401, 403), route


def test_transfer_ack_of_the_ai_panel_is_for_super_admin_only(admin, db, gw, fetcher):
    """Отметка «имена людей в вопросах можно передавать внешним системам» открывает передачу ПДн (#16): admin раздела
    «clients» ее не ставит, super_admin ставит (приемка PR 668)."""
    staff = staff_user(gw, db)
    path = "/api/admin/clients/00000000-0000-0000-0000-000000000000/ai-panel/draft/aliases"
    body = {"brands": ["A1"], "domains": [], "competitors": [], "transfer_ack": True}
    r = staff.put(path, json=body, headers={"Origin": ORIGIN})
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    r = admin.put(path, json=body, headers={"Origin": ORIGIN})
    assert r.status_code == 404  # роль прошла, клиента с таким id нет


def test_admin_route_without_guard_is_detected():
    bare = FastAPI()
    leaky = APIRouter(prefix="/api/admin")
    leaky.add_api_route("/leak", lambda: {"ok": True})
    bare.include_router(leaky)
    bare.include_router(admin_routes.router)
    # только require_admin мало: такой маршрут открыт любому admin без раздела (решение 52)
    wide = APIRouter(prefix="/api/admin", dependencies=[Depends(admin_routes.require_admin)])
    wide.add_api_route("/wide", lambda: {"ok": True})
    wide.add_api_route("/narrow", lambda: {"ok": True}, dependencies=[Depends(admin_routes.require_section("finance"))])
    bare.include_router(wide)
    assert admin_routes.guarded(bare) == ["/api/admin/leak", "/api/admin/wide"]
    assert admin_routes.guarded(app) == []


def test_admin_routes_require_origin(admin):
    r = admin.post("/api/admin/ai-keys", json={"base_url": ROUTER, "key": KEY})
    assert r.status_code == 403 and r.json() == {"error": "forbidden_origin"}


def test_disabled_admin_loses_access(admin, db):
    db.execute(text("UPDATE app_user SET disabled_at = now()"))
    db.commit()
    assert admin.get("/api/admin/ai-keys").status_code == 401


def test_demoted_admin_loses_access_at_once(admin, db):
    db.execute(text("UPDATE app_user SET platform_role = 'client'"))
    db.commit()
    assert admin.get("/api/admin/ai-keys").json() == {"error": "admin_only"}


# ---- ключ не уходит наружу ----------------------------------------------------------------------

def test_create_masks_key_everywhere(admin, db, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    r = create(admin)
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["key_hint"] == "…9z9z" and item["is_primary"] is True and item["status"] == "unchecked"
    assert set(item) == {"id", "name", "base_url", "model", "key_hint", "is_primary", "status", "check_error",
                         "checked_at", "models_count", "model_found", "updated_at", "updated_by"}
    listed = admin.get("/api/admin/ai-keys")
    assert listed.json()["items"][0]["id"] == item["id"] and listed.json()["fresh_until"]
    me = admin.get("/api/me")
    # в базе только шифртекст: ни ключа, ни его частей в строках таблиц
    dump = db.execute(text("SELECT p::text FROM platform_secret p")).scalar_one()
    raw = db.execute(text("SELECT key_enc FROM platform_secret")).scalar_one()
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    out = capsys.readouterr()
    assert_no_key(r.text, listed.text, me.text, dump, audit, caplog.text, out.out, out.err)
    assert KEY.encode() not in bytes(raw) and KEY[-4:] not in audit
    row = db.scalar(select(PlatformSecret))
    assert ai_keys.open_key(row) == KEY


def test_short_key_has_no_hint(admin):
    r = create(admin, key="short-key-123")
    assert r.status_code == 201 and r.json()["key_hint"] == ""


def test_invalid_input_never_echoes_key(admin, caplog):
    caplog.set_level(logging.DEBUG)
    bad = [
        create(admin, base_url="http://routerai.ru/api/v1"),
        create(admin, base_url="https://10.0.0.1/v1"),
        create(admin, base_url="https://localhost/v1"),
        create(admin, base_url="https://routerai.ru:8443/v1"),
        create(admin, base_url="https://user:pass@routerai.ru/v1"),
        create(admin, base_url="https://routerai.ru/v1?x=1"),
        create(admin, key=KEY + "\r\nX-Evil: 1"),
        create(admin, key="sk test with spaces"),
        create(admin, model="bad model\n"),
        create(admin, name=""),
        create(admin, is_primary="yes"),  # 422: проверка pydantic
    ]
    codes = [(r.status_code, r.json()["error"]) for r in bad]
    assert codes == [(400, "bad_base_url")] * 6 + [(400, "bad_key")] * 2 + [(400, "bad_model"), (400, "bad_name"),
                                                                          (422, "invalid_request")]
    assert_no_key(caplog.text, *[r.text for r in bad])


def test_base_url_normalized_and_both_gateways(admin):
    a = create(admin, base_url=BEGET + "/", name="Шлюз Beget", model="")
    b = create(admin, name="Роутер ИИ", is_primary=True)
    assert a.json()["base_url"] == BEGET and b.json()["base_url"] == ROUTER
    items = admin.get("/api/admin/ai-keys").json()["items"]
    assert [(i["name"], i["is_primary"]) for i in items] == [("Роутер ИИ", True), ("Шлюз Beget", False)]
    assert create(admin, name="Роутер ИИ").json() == {"error": "name_taken"}


# ---- смена адреса и ключа -----------------------------------------------------------------------

def test_base_url_change_requires_new_key(admin, db):
    kid = create(admin).json()["id"]
    r = admin.patch(f"/api/admin/ai-keys/{kid}", json={"base_url": BEGET}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "key_required"})
    row = db.scalar(select(PlatformSecret))
    db.refresh(row)
    assert row.base_url == ROUTER and ai_keys.open_key(row) == KEY
    r = admin.patch(f"/api/admin/ai-keys/{kid}", json={"base_url": BEGET, "key": KEY2}, headers=H)
    assert r.status_code == 200 and r.json()["base_url"] == BEGET and r.json()["key_hint"] == "…QwEr"
    db.refresh(row)
    assert ai_keys.open_key(row) == KEY2
    actions = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                         .where(PlatformAuditLog.action.like("ai_key.%")).order_by(PlatformAuditLog.id)).all()
    assert [a for a, _ in actions] == ["ai_key.create", "ai_key.update"]
    assert actions[1][1]["fields"] == ["base_url", "key"] and actions[1][1]["key_changed"] is True
    assert_no_key(json.dumps([d for _, d in actions], ensure_ascii=False), r.text)


def test_ciphertext_is_bound_to_base_url(admin, db, fetcher):
    """Адрес сменили в базе в обход API: ключ не расшифруется и не уйдет на новый адрес."""
    kid = create(admin).json()["id"]
    db.execute(text("UPDATE platform_secret SET base_url = 'https://evil.example/v1'"))
    db.commit()
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    assert r.json()["item"]["status"] == "failed" and r.json()["item"]["check_error"] == "key_unreadable"
    assert fetcher.calls == []


def test_model_and_name_change_keep_key(admin, db):
    kid = create(admin).json()["id"]
    r = admin.patch(f"/api/admin/ai-keys/{kid}", json={"model": "anthropic/claude-sonnet-5.5", "name": "Роутер"},
                    headers=H)
    assert r.status_code == 200 and r.json()["model"] == "anthropic/claude-sonnet-5.5"
    row = db.scalar(select(PlatformSecret))
    db.refresh(row)
    assert ai_keys.open_key(row) == KEY


def test_primary_moves_between_keys(admin, db):
    a = create(admin, name="A", is_primary=False).json()
    assert a["is_primary"] is True  # первый ключ становится основным сам
    b = create(admin, name="B", key=KEY2, is_primary=True).json()
    items = {i["name"]: i["is_primary"] for i in admin.get("/api/admin/ai-keys").json()["items"]}
    assert items == {"A": False, "B": True}
    assert ai_keys.primary(db)[0] == ROUTER and ai_keys.primary(db)[2] == KEY2
    r = admin.patch(f"/api/admin/ai-keys/{b['id']}", json={"is_primary": False}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "primary_required"})  # снять можно, только выбрав другой
    admin.delete(f"/api/admin/ai-keys/{b['id']}", headers=H)
    assert ai_keys.primary(db)[2] == KEY  # удалили основной: основным стал оставшийся
    assert admin.get("/api/admin/ai-keys").json()["items"][0]["is_primary"] is True


def test_delete_and_not_found(admin, db):
    kid = create(admin).json()["id"]
    assert admin.delete(f"/api/admin/ai-keys/{kid}", headers=H).status_code == 204
    assert db.scalar(select(PlatformSecret)) is None
    assert admin.delete(f"/api/admin/ai-keys/{kid}", headers=H).json() == {"error": "not_found"}
    assert admin.patch("/api/admin/ai-keys/not-a-uuid", json={}, headers=H).json() == {"error": "not_found"}
    assert db.scalar(select(PlatformAuditLog.action).order_by(PlatformAuditLog.id.desc()).limit(1)) == "ai_key.delete"


# ---- проверка ключа ----------------------------------------------------------------------------

def test_check_ok_lists_models_and_sends_key_only_to_base_url(admin, db, fetcher, caplog):
    caplog.set_level(logging.DEBUG)
    kid = create(admin).json()["id"]
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    body = r.json()
    assert r.status_code == 200 and body["models"] == ["anthropic/claude-sonnet-5.5", "google/gemini-3.8-flash"]
    assert body["item"]["status"] == "ok" and body["item"]["models_count"] == 2 and body["item"]["model_found"] is True
    assert fetcher.calls == [
        {"url": ROUTER + "/models", "follow": False,
         "headers": {"Authorization": "Bearer " + KEY, "Accept": "application/json"}},
        {"url": ROUTER + "/models", "follow": False, "headers": {"Accept": "application/json"}},
    ]
    audit = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "ai_key.check"))
    assert audit["status"] == "ok"
    assert_no_key(r.text, json.dumps(audit), caplog.text)


@pytest.mark.parametrize("reply,code", [
    (FakeResponse(401, b'{"error":"bad key sk-live-TEST-a8f3c9d2e7b14f60-9z9z"}'), "unauthorized"),
    (FakeResponse(403), "unauthorized"),
    (FakeResponse(404), "not_found"),
    (FakeResponse(500), "bad_response"),
    (FakeResponse(302), "bad_response"),
    (FakeResponse(200, b"<html>"), "bad_response"),
    (FakeResponse(200, b'{"data": 1}'), "bad_response"),
    (FakeResponse(200, b'{"data": []}', truncated=True), "bad_response"),
])
def test_check_failures(admin, fetcher, reply, code):
    fetcher.reply = reply
    kid = create(admin).json()["id"]
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    item = r.json()["item"]
    assert (item["status"], item["check_error"], item["model_found"]) == ("failed", code, None)
    assert_no_key(r.text)  # тело ответа шлюза (даже с ключом внутри) в ответ не попадает


@pytest.mark.parametrize("error,code", [
    (sp.ProbeError("timeout", "t"), "timeout"), (sp.ProbeError("tls", "t"), "tls"),
    (sp.ProbeError("blocked_address", "t"), "blocked_address"), (sp.ProbeError("dns", "t"), "unreachable"),
    (sp.ProbeError("connection", "t"), "unreachable"),
])
def test_check_network_errors(admin, fetcher, error, code):
    fetcher.error = error
    kid = create(admin).json()["id"]
    assert admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).json()["item"]["check_error"] == code


def test_public_model_list_does_not_prove_key(admin, fetcher):
    """Список моделей отдается и без ключа: итог «не проверен», а не «ок» (ложный зеленый)."""
    fetcher.anonymous = fetcher.reply
    kid = create(admin).json()["id"]
    item = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).json()["item"]
    assert (item["status"], item["check_error"], item["models_count"], item["model_found"]) == (
        "unverified", "models_public", 2, True)


def test_check_model_missing_in_gateway(admin, fetcher):
    kid = create(admin, model="no/such-model").json()["id"]
    assert admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).json()["item"]["model_found"] is False


def test_check_rate_limited(admin, fetcher):
    kid = create(admin).json()["id"]
    assert admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).status_code == 200
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    assert (r.status_code, r.json(), r.headers["retry-after"]) == (429, {"error": "rate_limited"}, "10")
    assert len(fetcher.calls) == 2  # один запуск: с ключом и без


def test_check_result_dropped_if_key_replaced_meanwhile(admin, db, fetcher):
    """Пока шла проверка старого ключа, админ вставил новый: итог старого не помечает новый как проверенный."""
    kid = create(admin).json()["id"]

    def replace():
        row = db.scalar(select(PlatformSecret))
        db.refresh(row)
        ai_keys._seal(row, KEY2)
        db.commit()

    fetcher.on_call = replace
    item = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).json()["item"]
    assert item["status"] == "unchecked" and item["models_count"] is None
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "ai_key.check")) is None


def test_rate_limit_survives_edit(admin, fetcher):
    kid = create(admin).json()["id"]
    admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    admin.patch(f"/api/admin/ai-keys/{kid}", json={"model": "anthropic/claude-sonnet-5.5"}, headers=H)
    assert admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).status_code == 429


def test_aborted_check_keeps_old_result_and_date(admin, db, fetcher, monkeypatch):
    """Проверка сорвалась (нет ключа шифрования): прежний итог не получает свежую дату («ок, сейчас»)."""
    kid = create(admin).json()["id"]
    first = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).json()["item"]
    db.execute(text("UPDATE platform_secret SET check_claimed_at = now() - interval '1 minute'"))
    db.commit()
    monkeypatch.delenv("TOKEN_ENC_KEY")
    assert admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).status_code == 503
    monkeypatch.setenv("TOKEN_ENC_KEY", "A" * 43)
    item = admin.get("/api/admin/ai-keys").json()["items"][0]
    assert (item["status"], item["checked_at"]) == ("ok", first["checked_at"])


def test_base_url_too_long_after_normalization(admin):
    r = create(admin, base_url="https://шлюз-ии.рф/" + "путь" * 60 + "/v1")
    assert (r.status_code, r.json()) == (400, {"error": "bad_base_url"})


def test_conflict_codes():
    class Orig(Exception):
        pass

    from fastapi import Response

    def code(constraint):
        return admin_routes._conflict(Response(), IntegrityError("x", {}, Orig(constraint)))["error"]

    assert code('duplicate key "uq_platform_secret_kind_name"') == "name_taken"
    assert code('duplicate key "uq_platform_secret_primary"') == "conflict"


def test_check_without_encryption_key_is_503(admin, fetcher, monkeypatch):
    kid = create(admin).json()["id"]
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    assert (r.status_code, r.json()) == (503, {"error": "storage_unavailable"})
    assert fetcher.calls == []


def test_create_without_encryption_key_is_503_and_stores_nothing(admin, db, monkeypatch):
    monkeypatch.delenv("TOKEN_ENC_KEY")
    r = create(admin)
    assert (r.status_code, r.json()) == (503, {"error": "storage_unavailable"})
    assert db.scalar(select(PlatformSecret)) is None


# ---- сетевая часть без подмены: SSRF и заголовок только без редиректов -----------------------------

def test_fetch_models_refuses_private_address():
    f = sp.Fetcher(resolver=lambda host, port: ["10.0.0.5"],
                   connector=lambda *a: pytest.fail("соединения быть не должно"))
    result = ai_keys.fetch_models(ROUTER, KEY, f)
    assert (result.status, result.error) == ("failed", "blocked_address")


def test_fetcher_headers_only_without_redirects():
    with pytest.raises(ValueError):
        sp.Fetcher().get(ROUTER + "/models", 1000, follow=True, request_headers={"Authorization": "Bearer x"})


# ---- смена ключа шифрования -------------------------------------------------------------------

def test_rewrap_after_encryption_key_rotation(admin, db, monkeypatch):
    create(admin)
    old = "A" * 43
    new = crypto.generate_key()
    monkeypatch.setenv("TOKEN_ENC_KEY", new)
    monkeypatch.setenv("TOKEN_ENC_KEY_PREV", old)
    assert ai_keys.rewrap_all(db) == (1, 0)
    monkeypatch.delenv("TOKEN_ENC_KEY_PREV")
    row = db.scalar(select(PlatformSecret))
    db.refresh(row)
    assert ai_keys.open_key(row) == KEY


def test_view_has_no_ciphertext():
    """Защита от случайного вывода: view() не содержит полей с шифртекстом."""
    row = PlatformSecret(id=uuid.uuid4(), kind="ai_gateway", name="n", base_url=ROUTER, model="",
                         key_enc=b"\x01" + b"0" * 40, key_hint="", is_primary=False, status="unchecked",
                         updated_at=now())
    assert "key_enc" not in ai_keys.view(row) and b"0" * 40 not in json.dumps(ai_keys.view(row)).encode()


# ---- ревью ChatGPT к PR 144: отражение ключа, гонки проверки и основного ключа -----------------------

@pytest.mark.parametrize("reflected", [KEY, "gpt-" + KEY[3:20] + "-x", "Bearer " + KEY])
def test_key_reflected_in_model_ids_is_never_returned(admin, db, fetcher, caplog, reflected):
    """Шлюз вернул ключ (или кусок) как id модели: ответ отвергается, список не отдается и не сохраняется."""
    caplog.set_level(logging.DEBUG)
    fetcher.reply = FakeResponse(200, json.dumps({"data": [{"id": "google/gemini-3.8-flash"},
                                                            {"id": reflected}]}).encode())
    kid = create(admin).json()["id"]
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    body = r.json()
    assert (body["item"]["status"], body["item"]["check_error"], body["models"]) == ("failed", "bad_response", [])
    audit = db.execute(text("SELECT string_agg(a::text, ' ') FROM platform_audit_log a")).scalar_one()
    assert_no_key(r.text, audit, caplog.text)
    assert KEY[3:20] not in r.text


def test_reflects_key_windows():
    assert ai_keys.reflects_key("x" + KEY[5:17] + "y", KEY)
    assert not ai_keys.reflects_key("google/gemini-3.8-flash", KEY)
    assert not ai_keys.reflects_key("abc", "short")


def test_model_changed_during_check_is_not_stored(admin, db, fetcher):
    kid = create(admin, model="no/such-model").json()["id"]

    def change_model():
        db.execute(text("UPDATE platform_secret SET model = 'google/gemini-3.8-flash'"))
        db.commit()

    fetcher.on_call = change_model
    body = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H).json()
    assert body["item"]["status"] == "unchecked" and body["item"]["model_found"] is None and body["models"] == []
    assert body["item"]["model"] == "google/gemini-3.8-flash"


def test_key_deleted_during_check(admin, db, fetcher):
    kid = create(admin).json()["id"]

    def drop():
        db.execute(text("DELETE FROM platform_secret"))
        db.commit()

    fetcher.on_call = drop
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "ai_key.check")) is None


def test_concurrent_create_and_delete_primary_keep_one_primary(admin, db):
    """Создание неосновного и удаление основного в разных транзакциях: после обоих основной есть."""
    import threading

    from echo_api.database import session_factory

    old_id = create(admin, name="Старый").json()["id"]
    actor = db.scalar(select(AppUser))
    s1, s2 = session_factory()(), session_factory()()
    try:
        ai_keys.lock_kind(s1)
        ai_keys.create(s1, actor, "Новый", BEGET, "", KEY2, False)
        s1.flush()  # s1 держит блокировку, новая строка еще не видна другим

        done = threading.Event()

        def delete_primary():
            ai_keys.lock_kind(s2)  # ждет s1
            row = s2.get(PlatformSecret, uuid.UUID(old_id), with_for_update=True)
            ai_keys.remove(s2, actor, row)
            s2.commit()
            done.set()

        t = threading.Thread(target=delete_primary)
        t.start()
        assert not done.wait(0.5), "удаление должно ждать создания"
        s1.commit()
        t.join(10)
        assert done.is_set()
    finally:
        s1.close()
        s2.close()
    db.expire_all()
    rows = db.execute(select(PlatformSecret.name, PlatformSecret.is_primary)).all()
    assert rows == [("Новый", True)]


# ---- проверки 1 и 2 к PR 144 --------------------------------------------------------------------

def test_super_admin_grant_is_audited(admin, db):
    rows = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.actor_role, PlatformAuditLog.detail)).all()
    assert rows == [("role.grant_super_admin", "system",
                     {"reason": "owner_login", "source": "env", "previous": "client"})]
    admin.post("/auth/logout", headers=H)
    from helpers import sign_in as again

    again(admin)  # повторный вход роль не выдает заново и журнал не множит
    assert db.scalar(select(func.count()).select_from(PlatformAuditLog)) == 1


def test_deeply_nested_gateway_reply_is_bad_response(admin, fetcher):
    fetcher.reply = FakeResponse(200, b"[" * 300000)
    kid = create(admin).json()["id"]
    r = admin.post(f"/api/admin/ai-keys/{kid}/check", headers=H)
    assert r.status_code == 200 and r.json()["item"]["check_error"] == "bad_response"


def test_two_concurrent_primary_deletes_leave_a_primary(admin, db):
    """Удаление основного A и его наследника B в двух транзакциях: основным остается C."""
    import threading

    from echo_api.database import session_factory

    a = create(admin, name="A").json()["id"]
    b = create(admin, name="B", key=KEY2, is_primary=False).json()["id"]
    create(admin, name="C", is_primary=False)
    actor = db.scalar(select(AppUser))
    s1, s2 = session_factory()(), session_factory()()
    try:
        ai_keys.lock_kind(s1)
        ai_keys.remove(s1, actor, s1.get(PlatformSecret, uuid.UUID(a), with_for_update=True))
        s1.flush()  # B стал основным, но еще не зафиксирован
        errors = []

        def delete_b():
            try:
                ai_keys.lock_kind(s2)
                ai_keys.remove(s2, actor, s2.get(PlatformSecret, uuid.UUID(b), with_for_update=True))
                s2.commit()
            except Exception as e:  # noqa: BLE001 - тест сообщает любую ошибку потока
                errors.append(e)

        t = threading.Thread(target=delete_b)
        t.start()
        s1.commit()
        t.join(10)
        assert errors == []
    finally:
        s1.close()
        s2.close()
    db.expire_all()
    assert db.execute(select(PlatformSecret.name, PlatformSecret.is_primary)).all() == [("C", True)]


def test_downgrade_0009_refuses_to_drop_keys(admin, db):
    import importlib.util
    import pathlib

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    create(admin)
    path = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0009_platform_secret.py"
    spec = importlib.util.spec_from_file_location("m0009", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn = db.connection()
    with Operations.context(MigrationContext.configure(conn)):
        with pytest.raises(RuntimeError, match="не пуста"):
            mod.downgrade()
    db.rollback()
    assert db.scalar(select(func.count()).select_from(PlatformSecret)) == 1


def test_old_session_changes_everything(admin, db):
    """Повторный вход не нужен ни одному маршруту админки (docs/ADMIN.md, раздел 2б)."""
    db.execute(text("UPDATE user_session SET created_at = now() - interval '20 days'"))
    db.commit()
    refused = {r for r in _admin_routes()
               if r[1] != "GET" and _call(admin, r).json() == {"error": "reauth_required"}}
    assert refused == set()
