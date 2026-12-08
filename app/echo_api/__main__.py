"""Запуск службы: python -m echo_api. Журнал доступа выключен в коде: в адресах возврата входа есть code и state."""
import os

import uvicorn


def server_options() -> dict:
    return {
        "app": "echo_api.main:app",
        "host": "127.0.0.1",  # наружу службу отдает Caddy
        "port": int(os.getenv("ECHO_PORT", "8000")),
        "access_log": False,
        "server_header": False,
    }


if __name__ == "__main__":
    uvicorn.run(**server_options())
