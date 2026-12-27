# Финансы

Назначение: Деньги компании: выписки, ДДС, оплаты клиентов, затраты и прибыльность.
Сервер: `finance/` `finance_routes`
Кабинет: `admin/AccountNotChosen*` `admin/ClientPayment*` `admin/Business*` `admin/LeadCredit*` `admin/FinanceView*` `admin/FinanceMore*` `admin/LinkCard*` `admin/Ledger*` `admin/ledger*` `admin/Organizations*` `admin/Payments*` `admin/payments*` `admin/Profitability*` `admin/profitability*` `admin/Receipts*`
Документы: `ADMIN.md`
Тесты: `test_finance_*` `test_payment_monthly_reference` `test_site_costs` `test_lead_credit`

Входы: `/api/admin/finance/*` (раздел «finance»; `view/*` еще и `finance_view`, `receipts` еще и `receipts`; у admin все закрыты по умолчанию).

Не ломать:
- Таблицы схемы `finance` читают только пакет `finance` и `finance_routes`; остальные исключения перечислены в `test_finance_schema.py`.
- ДДС и приходы считаются по операциям выписок; ручные оплаты (`client_payment`) дают покрытие услуги и в ДДС не входят.
- Всегда полный уровень приемки.
