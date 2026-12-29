"""Адрес сайта, на который ушла статья (Issue #401, site_baseline.py): исходный срез «до» нужен каждому адресу.

Столбец новый и пустой, прежний код о нем не знает. Адрес пишет триггер, а не код: строку переводят публикатор, сверка
после восстановления базы и человек, и после отката релиза прежний код тоже его запишет. Выкат ручной: функция,
триггер и перенос это SQL текстом.

Перенос: у начатых строк прежний адрес неизвестен, пишем нынешний. Так признак «сайт уже менялся» у клиентов остается
тем же, что до миграции, а новый срез понадобится при следующем переезде.

Revision ID: 0190
Revises: 0188
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0190'
down_revision: Union[str, Sequence[str], None] = '0188'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Начатая строка (то же условие, что site_baseline._changed_filter) помнит адрес. Он обновляется у новой отправки (выход
# из pending) и страница, вышедшая на нынешнем сайте: запрос на слияние открыли до переезда, а приняли после.
# Остановка неясной строки (pending -> unknown или failed) его не меняет: на новый адрес ничего не уходило.
STAMP = """
CREATE FUNCTION publication_site_url() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE
  here text;
  page text;
  home text;
BEGIN
  IF NEW.status NOT IN ('publishing', 'unknown', 'awaiting', 'published') AND NOT NEW.maybe_posted THEN
    RETURN NEW;
  END IF;
  SELECT url INTO here FROM site WHERE client_id = NEW.client_id;
  IF here IS NULL THEN
    RETURN NEW;
  END IF;
  IF NEW.site_url IS NULL THEN
    NEW.site_url := here;
  ELSIF TG_OP = 'UPDATE' THEN
    page := lower(substring(NEW.url from '^https?://([^/?#:]+)'));
    home := regexp_replace(lower(substring(here from '^https?://([^/?#:]+)')), '^www[.]', '');
    IF (OLD.status = 'pending' AND (NEW.status IN ('publishing', 'awaiting', 'published') OR NOT OLD.maybe_posted))
       OR (NEW.status = 'published' AND OLD.status <> 'published'
           AND (page = home OR right(page, length(home) + 1) = '.' || home)) THEN
      NEW.site_url := here;
    END IF;
  END IF;
  RETURN NEW;
END
$fn$
"""


def upgrade() -> None:
    op.add_column('publication', sa.Column('site_url', sa.String(length=255), nullable=True))
    op.execute(STAMP)
    op.execute("CREATE TRIGGER publication_site_url BEFORE INSERT OR UPDATE OF status, maybe_posted ON publication "
               "FOR EACH ROW WHEN (NEW.channel = 'site') EXECUTE FUNCTION publication_site_url()")
    op.execute("UPDATE publication SET site_url = site.url FROM site WHERE site.client_id = publication.client_id "
               "AND channel = 'site' AND (status IN ('publishing', 'unknown', 'awaiting', 'published') "
               "OR maybe_posted)")


def downgrade() -> None:
    op.execute("DROP TRIGGER publication_site_url ON publication")
    op.execute("DROP FUNCTION publication_site_url()")
    op.drop_column('publication', 'site_url')
