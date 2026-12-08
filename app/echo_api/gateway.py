"""Вызовы Яндекса одним объектом: в тестах подменяется зависимостью FastAPI."""
from echo_api import yandex_oauth as y


class YandexGateway:
    def exchange_code(self, code, required=y.LOGIN_SCOPES):
        return y.exchange_code(code, required=required)

    def user_info(self, access_token):
        return y.fetch_user_info(access_token)


def get_gateway() -> YandexGateway:
    return YandexGateway()
