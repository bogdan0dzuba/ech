# Финансы

Назначение: Деньги компании: выписки, ДДС, оплаты клиентов, затраты и прибыльность.
Сервер: `finance/` `finance_routes`
Кабинет: `admin/Business*` `admin/Ledger*` `admin/ledger*` `admin/Organizations*` `admin/Payments*` `admin/payments*` `admin/Profitability*` `admin/profitability*`
Документы: `ADMIN.md`
Тесты: `test_finance_*` `test_payment_monthly_reference`

Входы: `/api/admin/finance/*` (раздел «finance», у admin закрыт по умолчанию).

Не ломать:
- Таблицы схемы `finance` читает только пакет `finance`.
- Деньги считаются только по операциям выписок.
- Всегда полный уровень приемки.
