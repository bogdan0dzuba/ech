"""Полный отчет посетителя после контакта: вывод, публикации, проверка сайта с советами, чем поможем.

Собран из разделов двух файлов для продаж: правки сайта (audit_sales_pdf) и публикации (audit_offer_pdf). Раздела «Следующий
шаг» с вопросами и кейсом нет: контакт уже оставлен. Открытая часть и отчет о сайте, который не открылся, остались в audit_pdf.
"""
from reportlab.platypus import Paragraph, Spacer  # type: ignore[import-untyped]

from echo_api import audit_offer_pdf, audit_publications, audit_sales_pdf
from echo_api.audit_sales_pdf import BODY, H1, H2, SMALL, _box, _t

NEXT = "Мы свяжемся с вами, покажем первые темы для вашей компании и посчитаем стоимость."
HONEST = ("Мест в поиске, трафика и упоминаний не обещаем: они зависят не только от нас. Обещаем понятный процесс и честный замер.")


def render(host: str, checked_at: str | None, data: dict, summary: dict, pages: dict | None, activity: dict | None) -> bytes:
    """activity None: публикации не считали (отчет старый или обход не удался), раздела о них нет."""
    parts = audit_sales_pdf.sections(host, checked_at, data, summary, pages, examples=10)
    said = audit_publications.brief(activity, True)
    if said:
        parts.insert(1, ("Публикации", [Paragraph(_t(said["title"]), H1), Paragraph(_t(said["text"]), BODY), Spacer(1, 12),
                                        *audit_offer_pdf.table(activity)[1:]]))  # заголовок свой: сам вывод
    parts[-1][1].extend([Spacer(1, 12), _box([Paragraph("Что дальше", H2), Paragraph(NEXT, BODY)]), Spacer(1, 10), Paragraph(HONEST, SMALL)])
    return audit_sales_pdf.document("Диагностика сайта %s" % host, host, audit_sales_pdf._day(checked_at), parts,
                                    audit_sales_pdf.source_line(checked_at), audit_sales_pdf.OURS)
