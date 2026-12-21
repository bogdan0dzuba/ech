"""Эталон раскладки оплаты по месяцам: даты и копейки заданы вручную."""
from datetime import date

from echo_api.finance import payments


def test_leap_year_monthly_payment_reference():
    # 31 марта входит в период и начинает третий месяц. Остаток идет в него.
    assert payments.monthly(date(2028, 1, 31), date(2028, 3, 31), 1001) == [
        {"from": "2028-01-31", "to": "2028-02-28", "amount_minor": 333},
        {"from": "2028-02-29", "to": "2028-03-30", "amount_minor": 333},
        {"from": "2028-03-31", "to": "2028-03-31", "amount_minor": 335},
    ]


def test_last_day_before_third_month_reference():
    # При окончании 30 марта третий месяц еще не начался.
    assert payments.monthly(date(2028, 1, 31), date(2028, 3, 30), 1001) == [
        {"from": "2028-01-31", "to": "2028-02-28", "amount_minor": 500},
        {"from": "2028-02-29", "to": "2028-03-30", "amount_minor": 501},
    ]


def test_small_payment_remainder_reference():
    # Две копейки на три месяца: целая доля нулевая, остаток в последнем.
    assert payments.monthly(date(2027, 1, 31), date(2027, 3, 31), 2) == [
        {"from": "2027-01-31", "to": "2027-02-27", "amount_minor": 0},
        {"from": "2027-02-28", "to": "2027-03-30", "amount_minor": 0},
        {"from": "2027-03-31", "to": "2027-03-31", "amount_minor": 2},
    ]
