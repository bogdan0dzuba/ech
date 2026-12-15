"""Предел времени на одного клиента у сборщиков чисел (Issue #523, решение 120): Метрика, Вебмастер, Google.

Зачем: суточная служба echo-token-health живет не дольше TimeoutStartSec (30 минут), а срок сборщика
(token_health.METRICS_DEADLINE) проверялся только между клиентами. Один клиент с медленным сайтом или длинным индексом
карт (до 45 чтений по 25 с и до 30 страниц выборки по 20 с) выводил службу за срок: systemd завершал ее без оповещения.

Как: у каждого клиента свой Budget. Сборщик спрашивает его перед каждым новым вызовом наружу (чтение карты, страница
выборки, запрос к API, следующий источник), а не прерывает вызов на лету, поэтому состояние базы и блокировок остается
целым. Предел одного клиента CLIENT_LIMIT; общий жесткий срок службы hard_stop (token_health.HARD_STOP) ограничивает его
сверху, чтобы клиент, начатый в последнюю минуту, не пережил службу. Вызов, начатый до срока, договаривает свой
собственный таймаут (до 25 с у чтения сайта, 20 с у API), поэтому худший конец клиента: срок плюс один вызов.

Исход при срабатывании: ClientTimeout (код `timeout` из site_health.ERROR_CODES); сборщик пишет у источника
`timeout` (прежние числа и их дата остаются), считает `client_timeout` и сообщает нам (token_health). Клиент, не
уложившийся в срок, не теряет данные: незавершенное идет в следующем запуске, а у него позже очередь (порядок «давно
не собиравшиеся первыми»).
"""
import time

CLIENT_LIMIT = 4 * 60  # секунд на одного клиента у одного сборщика
SITEMAP_LIMIT = 2 * 60  # секунд на чтение карты сайта одного клиента (внутри предела клиента)


class ClientTimeout(Exception):
    """Время клиента вышло: новых вызовов не начинаем. code: код сбоя сбора из site_health.ERROR_CODES."""

    code = "timeout"


class Budget:
    """Остаток времени клиента. end считается один раз при создании: монотонные часы, поправки времени не влияют.

    limit: секунд от создания; hard_stop: момент time.monotonic() (общий срок запуска), раньше которого предел не
    может кончиться позже; parent: объемлющий Budget (чтение карты внутри клиента)."""

    def __init__(self, limit: float, hard_stop: float | None = None, parent: "Budget | None" = None, clock=None):
        self.clock = clock or (parent.clock if parent is not None else time.monotonic)
        end = self.clock() + max(0.0, float(limit))
        if hard_stop is not None:
            end = min(end, hard_stop)
        if parent is not None:
            end = min(end, parent.end)
        self.end = end

    def left(self) -> float:
        return self.end - self.clock()

    def expired(self) -> bool:
        return self.left() <= 0

    def check(self) -> None:
        """Перед новым вызовом наружу: ClientTimeout, если время вышло."""
        if self.expired():
            raise ClientTimeout()

    def child(self, limit: float) -> "Budget":
        return Budget(limit, parent=self)
