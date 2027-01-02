"""Связи между страницами в бесплатном аудите: битые ссылки, переадресации, карта сайта, копии адресов, повторы текста.

Проверки те же, что в плане оптимизации клиента (site_plan), здесь их находки переводятся в вид блока «страницы» отчета.
Чистые функции: все нужное уже собрал обход (audit_crawl, detail=True). Модуль отдельный от audit_checks, потому что
site_plan сам строится на audit_checks.
"""
from echo_api import audit_pages, site_plan

CHECKS = (site_plan._c_canonical, site_plan._c_redirects, site_plan._c_sitemap, site_plan._c_links, site_plan._c_content,
          site_plan._c_markup, site_plan._c_variants)
# structured_org уже есть в проверках нейросетей (geo_structured_data); pages_blocked это отказ нашему роботу, а не ошибка сайта
SKIP = frozenset(("structured_org", "pages_blocked"))
# общая находка и те, что говорят о тех же страницах точнее: названа дважды, она дважды снизила бы оценку
COVERED = (("page_status", ("broken_links", "sitemap_errors")), ("page_noindex", ("sitemap_noindex",)),
           ("title_duplicate", ("dup_content",)), ("dup_description", ("dup_content",)))
MISSING_TITLE = "Несуществующие адреса открываются как обычные страницы"
MISSING_FIX = ("Настроить сервер, чтобы на несуществующий адрес он отвечал кодом 404 и своей страницей «Не найдено». Иначе в поиск "
               "попадают пустые копии, а битые ссылки не найти.")


def extend(stored, crawl):
    """Готовый отчет audit_checks.build -> он же с находками о связях страниц. Нечего добавить: без изменений."""
    block = stored.get("pages")
    if not isinstance(block, dict) or not isinstance(crawl, dict) or crawl.get("status") != "ok":
        return stored
    site = site_plan._Site(crawl)
    if not site.got:
        return stored
    items = []
    for check in CHECKS:
        try:
            check(site, None, "unknown", items, [])
        except Exception:  # noqa: BLE001 - одна сломанная проверка не лишает посетителя остального отчета
            continue
    # сайт открывает любой адрес: адрес с другим слешем тоже открылся поэтому, причину называет soft_404
    skip = SKIP | {"dup_slash"} if crawl.get("missing") else SKIP
    items = [i for i in items if i["id"] not in skip]
    found = [{"id": i["id"], "title": i["title"], "severity": i["severity"], "count": i["count"], "of": i["of"],
              "pages": i["where"], "fix": i["fix"]} for i in items]
    if crawl.get("missing"):
        found.append({"id": "soft_404", "title": MISSING_TITLE, "severity": audit_pages.WARNING, "count": 1, "of": 1,
                      "pages": [audit_pages._short_path(crawl["missing"])], "fix": MISSING_FIX})
    # в карте сайта и ссылках стоит адрес до переадресации, а в находке о самой странице конечный: сводим к конечному
    final = {site_plan._short(p["requested"]): site_plan._short(p["url"]) for p in site.got if p.get("requested")}
    addrs = {i["id"]: {final.get(a, a) for a in i["_keys"]} for i in items}
    for i in audit_pages.analyze(site.got, cap=None):
        addrs[i["id"]] = set(i["pages"])
    gone = {cid for cid, better in COVERED
            if addrs.get(cid) and addrs[cid] <= set().union(*(addrs.get(b, set()) for b in better))}
    issues = [i for i in [*block["issues"], *found] if i["id"] not in gone]
    issues.sort(key=lambda i: (audit_pages.SEV_RANK[i["severity"]], -i["count"]))
    return dict(stored, pages=dict(block, issues=issues))
