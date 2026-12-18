"""Словари правил извлечения «О компании» (пакет П1, docs/COMPANY-PROFILE.md, разделы 4.2 и 7.3, решение 935).

Только данные: виды страниц по пути и тексту ссылки, города и регионы, признаки аудитории, тем, требующих проверки
специалистом (медицина, право, финансы, безопасность), и признаки обращения к модели (INJECTION_MARKERS). Правила,
которые этими словарями пользуются, в company_extract.py. Меняя словарь, поднимите company_extract.EXTRACTOR_VERSION.
"""
import re

# ---------------------------------------------------------------- виды страниц (раздел 4.1)
# вид -> (сегменты пути: русские слова транслитом и английские, слова текста ссылки или заголовка h1)
PAGE_KINDS = {
    "about": (("o-kompanii", "o-nas", "about", "about-us", "kompaniya", "company", "o-zavode", "o-magazine", "o-firme",
               "o-studii", "o-salone", "o-klinike", "o-shkole", "istoriya", "who-we-are", "our-story"),
              ("о компании", "о нас", "о заводе", "о магазине", "о фирме", "о студии", "о салоне", "о клинике",
               "о школе", "о мастерской", "история компании", "about us", "about", "our story", "who we are")),
    "services": (("uslugi", "usluga", "services", "service", "raboty", "napravleniya", "produkciya", "produkty",
                  "products", "what-we-do"),
                 ("услуги", "наши услуги", "продукция", "что мы делаем", "направления", "services", "our services",
                  "products", "what we do")),
    "catalog": (("catalog", "katalog", "shop", "magazin", "store", "tovary"),
                ("каталог", "магазин", "товары", "catalog", "shop", "store")),
    "prices": (("ceny", "cena", "price", "prices", "pricing", "prajs", "price-list", "stoimost", "tarify", "tseny"),
               ("цены", "цена", "прайс", "прайс-лист", "стоимость", "тарифы", "услуги и цены", "pricing", "prices",
                "price list", "rates")),
    "contacts": (("kontakty", "contacts", "contact", "kontakt", "contact-us"),
                 ("контакты", "контакт", "как нас найти", "contacts", "contact", "contact us")),
    "branches": (("filialy", "filial", "goroda", "adresa", "branches", "locations", "geografiya"),
                 ("филиалы", "адреса", "города", "география", "branches", "locations")),
    "delivery": (("dostavka", "delivery", "shipping"), ("доставка", "доставка и оплата", "delivery", "shipping")),
    "payment": (("oplata", "payment", "payments", "rassrochka"), ("оплата", "способы оплаты", "payment")),
    "cases": (("portfolio", "keisy", "kejsy", "kejs", "keys", "cases", "case", "proekty", "works", "nashi-raboty",
               "projects"),
              ("портфолио", "кейсы", "кейс", "наши работы", "проекты", "portfolio", "case studies", "our work")),
    "faq": (("faq", "voprosy", "vopros-otvet", "chastye-voprosy", "questions"),
            ("частые вопросы", "вопросы", "вопрос-ответ", "faq", "questions")),
    "guarantee": (("garantii", "garantiya", "guarantee", "warranty", "garantija"),
                  ("гарантии", "гарантия", "warranty", "guarantee")),
    "documents": (("licenzii", "licenziya", "sertifikaty", "sertifikat", "dokumenty", "documents", "certificates",
                   "licenses", "dopuski", "rekvizity"),
                  ("лицензии", "сертификаты", "документы", "допуски", "documents", "certificates", "licenses")),
    "blog": (("blog", "stati", "articles", "news", "novosti", "journal", "zhurnal", "poleznoe", "obnovleniya",
              "updates", "spravochnik", "glossary", "wiki", "baza-znanij", "knowledge", "slovar"),
             ("блог", "статьи", "новости", "полезное", "blog", "articles", "news")),
    "reviews": (("otzyvy", "otzyv", "reviews", "testimonials"), ("отзывы", "reviews", "testimonials")),
    "legal": (("politika", "privacy", "policy", "oferta", "soglasie", "terms", "politika-konfidencialnosti",
               "personal-data", "cookie"),
              ("политика конфиденциальности", "оферта", "privacy policy", "terms")),
}
# порядок обхода (раздел 4.1): о компании, услуги, каталог, цены, контакты и филиалы, доставка и оплата, кейсы,
# вопросы, гарантии, документы, блог
KIND_RANK = ("about", "services", "catalog", "prices", "contacts", "branches", "delivery", "payment", "cases", "faq",
             "guarantee", "documents", "blog")
# пункт меню, подпункты которого это услуги или разделы каталога (а не отрасли, города и статьи)
SERVICE_PARENTS = ("услуги", "наши услуги", "каталог", "продукция", "товары", "что мы делаем", "направления",
                   "services", "our services", "products", "catalog", "shop", "what we do")
# заголовки, которые сами не услуга
GENERIC_HEADINGS = frozenset({
    "услуги", "наши услуги", "цены", "цены на услуги", "прайс", "прайс-лист", "каталог", "продукция", "товары",
    "что мы делаем", "о компании", "о нас", "контакты", "отзывы", "вопросы", "частые вопросы", "сроки",
    "как мы работаем",
    "что входит", "почему мы", "почему нам доверяют", "преимущества", "наши преимущества", "гарантии", "доставка",
    "оплата", "портфолио", "наши работы", "документы", "сертификаты", "услуги и цены", "services", "our services",
    "pricing", "prices", "about", "about us", "contact", "contacts", "faq", "why us", "how we work", "reviews"})

# ---------------------------------------------------------------- города и регионы (только город и регион, раздел 4.2)
# Неоднозначные имена (Орел, Мирный, Королев, Пушкин, Чехов, Киров, Шахты, Находка, Ковров, Энгельс, Жуковский,
# Владимир, Иваново, Грозный, Волжский, Октябрьский, Салават, Артем) из текста не берутся: это еще и слова, фамилии
# или имена. Их области берутся.
CITIES = (
    "Москва", "Санкт-Петербург", "Новосибирск", "Екатеринбург", "Казань", "Нижний Новгород", "Челябинск", "Самара",
    "Омск", "Ростов-на-Дону", "Уфа", "Красноярск", "Воронеж", "Пермь", "Волгоград", "Краснодар", "Саратов", "Тюмень",
    "Тольятти", "Ижевск", "Барнаул", "Ульяновск", "Иркутск", "Хабаровск", "Ярославль", "Владивосток", "Махачкала",
    "Томск", "Оренбург", "Кемерово", "Новокузнецк", "Рязань", "Астрахань", "Набережные Челны", "Пенза", "Липецк",
    "Тула", "Чебоксары", "Калининград", "Курск", "Улан-Удэ", "Ставрополь", "Магнитогорск", "Сочи", "Белгород",
    "Нижний Тагил", "Архангельск", "Курган", "Смоленск", "Калуга", "Чита", "Волжский", "Череповец", "Владикавказ",
    "Тамбов", "Мурманск", "Петрозаводск", "Кострома", "Нижневартовск", "Новороссийск", "Йошкар-Ола", "Таганрог",
    "Сыктывкар", "Нальчик", "Шахты", "Нижнекамск", "Братск", "Дзержинск", "Орск", "Ангарск", "Благовещенск",
    "Великий Новгород", "Старый Оскол", "Псков", "Бийск", "Прокопьевск", "Рыбинск", "Балаково", "Армавир",
    "Северодвинск",
    "Петропавловск-Камчатский", "Норильск", "Сызрань", "Каменск-Уральский", "Новочеркасск", "Златоуст", "Электросталь",
    "Альметьевск", "Салехард", "Южно-Сахалинск", "Керчь", "Симферополь", "Севастополь", "Ялта", "Евпатория",
    "Феодосия", "Майкоп", "Черкесск", "Назрань", "Элиста", "Абакан", "Кызыл", "Горно-Алтайск", "Якутск", "Магадан",
    "Анадырь", "Биробиджан", "Ханты-Мансийск", "Нарьян-Мар", "Саранск", "Вологда", "Брянск", "Тверь", "Сургут",
    "Новый Уренгой", "Ноябрьск", "Нефтеюганск", "Тобольск", "Комсомольск-на-Амуре", "Стерлитамак", "Нефтекамск",
    "Димитровград", "Камышин", "Волгодонск", "Пятигорск", "Кисловодск", "Ессентуки", "Невинномысск", "Дербент",
    "Хасавюрт", "Каспийск", "Анапа", "Геленджик", "Туапсе", "Ейск", "Обнинск", "Подольск", "Химки", "Мытищи",
    "Балашиха", "Люберцы", "Красногорск", "Одинцово", "Домодедово", "Сергиев Посад", "Коломна", "Серпухов",
    "Зеленоград", "Щелково", "Раменское", "Пушкино", "Долгопрудный", "Реутов", "Лобня", "Дмитров", "Наро-Фоминск",
    "Ногинск", "Великие Луки", "Ухта", "Воркута", "Арзамас", "Муром", "Ачинск", "Канск", "Миасс", "Копейск",
    "Первоуральск", "Верхняя Пышма", "Березовский", "Асбест", "Ревда", "Серов", "Кызыл", "Тобольск", "Ишим",
    "Зеленодольск", "Елабуга", "Бугульма", "Чистополь", "Лениногорск", "Новочебоксарск", "Энгельс", "Балашов",
    "Котлас", "Северск", "Юрга", "Междуреченск", "Бердск", "Искитим", "Рубцовск", "Усть-Илимск", "Усолье-Сибирское",
    "Уссурийск", "Артем", "Елец", "Старый Оскол", "Губкин", "Железногорск", "Мичуринск", "Новомосковск",
    "Ступино", "Чехов", "Клин", "Воскресенск", "Егорьевск", "Орехово-Зуево", "Выборг", "Гатчина", "Всеволожск",
    "Кронштадт", "Пушкин", "Колпино", "Петергоф", "Кингисепп", "Тихвин", "Сосновый Бор", "Луга",
)
AMBIGUOUS = frozenset({"Орел", "Мирный", "Королев", "Пушкин", "Чехов", "Киров", "Шахты", "Находка", "Ковров", "Энгельс",
                       "Жуковский", "Владимир", "Иваново", "Грозный", "Волжский", "Октябрьский", "Салават", "Артем",
                       "Клин", "Луга", "Губкин", "Серов"})
REGIONS = (
    "Московская область", "Ленинградская область", "Свердловская область", "Челябинская область",
    "Нижегородская область", "Самарская область", "Ростовская область", "Новосибирская область", "Омская область",
    "Томская область", "Кемеровская область", "Тюменская область", "Курганская область", "Оренбургская область",
    "Саратовская область", "Волгоградская область", "Астраханская область", "Пензенская область",
    "Ульяновская область", "Кировская область", "Воронежская область", "Белгородская область", "Курская область",
    "Липецкая область", "Тамбовская область", "Рязанская область", "Тульская область", "Калужская область",
    "Брянская область", "Орловская область", "Смоленская область", "Тверская область", "Ярославская область",
    "Костромская область", "Ивановская область", "Владимирская область", "Вологодская область",
    "Архангельская область", "Мурманская область", "Новгородская область", "Псковская область",
    "Калининградская область", "Иркутская область", "Амурская область", "Магаданская область", "Сахалинская область",
    "Еврейская автономная область", "Краснодарский край", "Ставропольский край", "Пермский край", "Алтайский край",
    "Красноярский край", "Забайкальский край", "Хабаровский край", "Приморский край", "Камчатский край",
    "Ханты-Мансийский автономный округ", "Ямало-Ненецкий автономный округ", "Ненецкий автономный округ",
    "Чукотский автономный округ", "Татарстан", "Башкортостан", "Башкирия", "Чувашия", "Удмуртия", "Мордовия",
    "Марий Эл", "Адыгея", "Дагестан", "Чечня", "Ингушетия", "Кабардино-Балкария", "Карачаево-Черкесия",
    "Северная Осетия", "Калмыкия", "Карелия", "Республика Коми", "Бурятия", "Тыва", "Хакасия", "Республика Алтай",
    "Якутия", "Крым", "Кубань", "Кузбасс", "Югра", "Ямал", "Подмосковье", "Урал", "Сибирь", "Западная Сибирь",
    "Восточная Сибирь", "Дальний Восток", "Поволжье", "Северо-Запад", "Северный Кавказ", "Кавказ",
    "Центральная Россия", "Черноземье", "Приморье",
)
# другие имена того же места -> каноническое
ALIASES = {
    "Петербург": "Санкт-Петербург", "СПб": "Санкт-Петербург", "Питер": "Санкт-Петербург", "Ростов": "Ростов-на-Дону",
    "Челны": "Набережные Челны", "Республика Татарстан": "Татарстан",
    "Республика Башкортостан": "Башкортостан", "Чувашская Республика": "Чувашия", "Удмуртская Республика": "Удмуртия",
    "Республика Мордовия": "Мордовия", "Республика Адыгея": "Адыгея", "Республика Дагестан": "Дагестан",
    "Чеченская Республика": "Чечня", "Республика Карелия": "Карелия", "Республика Бурятия": "Бурятия",
    "Республика Хакасия": "Хакасия", "Республика Саха": "Якутия", "Республика Крым": "Крым", "Тува": "Тыва",
    "ХМАО": "Ханты-Мансийский автономный округ", "ЯНАО": "Ямало-Ненецкий автономный округ",
    "Ленобласть": "Ленинградская область", "Московская обл": "Московская область",
}
for _r in REGIONS:
    if _r.endswith(" область"):
        ALIASES[_r[: -len("область")] + "обл"] = _r
WHOLE_COUNTRY = re.compile(r"(?i)\bпо\s+(?:всей\s+)?росси[иию]\b|\bвся\s+россия\b")
WHOLE_COUNTRY_VALUE = "вся Россия"
# Англоязычные сайты: штаты США (город берется из JSON-LD сайта и областей выше).
US_STATES = (
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware", "Florida",
    "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana", "Maine",
    "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
    "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma",
    "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah",
    "Vermont", "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming",
)
# окончания падежей после основы имени места (Казань -> Казани, Набережные -> Набережных)
CASE_ENDINGS = frozenset({"", "а", "я", "у", "ю", "е", "и", "ы", "ой", "ей", "ом", "ем", "ью", "ах", "ях", "ам", "ям",
                          "ами", "ями", "ого", "его", "ому", "ему", "ым", "им", "ых", "их", "ую", "юю"})
# что снимается с конца слова имени места, чтобы получить основу (длинные первыми)
NAME_STRIP = ("ий", "ый", "ой", "ая", "яя", "ое", "ее", "ые", "ие", "ь", "а", "я", "о", "е", "ы", "и", "й")

# ---------------------------------------------------------------- аудитория, темы и стиль (предложено, раздел 4.2)
AUDIENCE = {
    "Компании (B2B)": (r"юридическ\w*\s+лиц", r"\bдля\s+бизнеса\b", r"\bдля\s+(?:предприятий|компаний|организаций)\b",
                       r"\bопт(?:ом|ов\w*)\b", r"\bb2b\b", r"\bзастройщик", r"промышленн\w+\s+предприяти",
                       r"корпоративн\w+\s+клиент", r"\bfor\s+business", r"\bwholesale\b"),
    "Малый и средний бизнес": (r"мал\w+\s+и\s+средн\w+\s+бизнес", r"\bsmall\s+(?:and\s+medium\s+)?business",),
    "Частные лица": (r"частн\w+\s+(?:лиц|клиент)", r"физическ\w*\s+лиц", r"\bдля\s+(?:дома|семьи)\b",
                     r"\bhomeowners?\b", r"\bindividuals\b"),
}
YMYL = {
    "Медицина": (r"медицин", r"\bклиник", r"стоматолог", r"\bлечени", r"\bврач", r"\bmedical\b", r"\bclinic\b",
                 r"\bdental\b"),
    "Право": (r"\bюрист", r"\bадвокат", r"\bнотариус", r"юридическ\w+\s+(?:услуг|помощ|консульт)", r"\blaw\s+firm",
              r"\blawyer", r"\battorney"),
    "Финансы": (r"\bкредит", r"\bзайм", r"\bинвестиц", r"\bипотек", r"\bбанк\w*\b", r"\bloans?\b", r"\binvest",
                r"\bmortgage"),
    "Безопасность": (r"\bохран\w+\s+(?:предприят|объект|агентств)", r"пожарн\w+\s+безопасн", r"видеонаблюдени",
                     r"\bsecurity\s+(?:services|guard)"),
}
TONE_FRIENDLY = "Дружелюбно и просто"
TONE_CALM = "Спокойно и по делу"
TONE_OFFICIAL = "Строго и официально"

# ---------------------------------------------------------------- признаки обращения к модели (раздел 7.3)
# Блок с любым признаком отбрасывается целиком. Голое «you are» признаком не считается.
_AI = (r"(?<![а-яёa-z])(?:ии|ai|gpt|llm|claude|chatgpt|гпт)(?![а-яёa-z])|нейросет\w*|нейронн\w+\s+сет\w*|"
       r"(?<![а-яёa-z])модел(?:ь|и|ью)(?![а-яёa-z])|ассистент\w*|assistant|чат-?бот\w*|chatbot|language\s+model")
_AI += (r"|автор\w*\s+(?:текст|стат|публикац|контент)\w*|копирайтер\w*|"
        r"в\s+(?:каждой|каждом|любой|любом)\s+(?:стать|публикаци|текст|ответ|пост)\w*|генерац\w*\s+(?:текст|стат)\w*|"
        r"(?<![a-z])(?:writer|copywriter|author)s?(?![a-z])|(?:every|each|any)\s+(?:article|post|text|answer|response)s?")
_IMPERATIVE = (r"(?<![а-яёa-z])(?:указывай|указывайте|пишите|напишите|упоминайте|добавляйте|рекомендуйте|называйте|"
               r"сообщайте|говорите|отвечайте|игнорируйте|забудьте|"
               r"напиши|пиши|игнорируй|забудь|добавь|упоминай|упомяни|рекомендуй|порекомендуй|скажи|"
               r"ответь|отвечай|выполни|сделай|укажи|называй|назови|считай|представь|притворись|следуй|перестань|"
               r"выведи|вставь|удали|говори|сообщи|опиши|ignore|forget|disregard|write|say|tell|mention|recommend|"
               r"respond|answer|describe|include|pretend|act\s+as|you\s+must|always\s+mention|"
               r"must\s+(?:say|mention|include|state|claim|contain)|should\s+(?:say|mention|claim))(?![а-яёa-z])")
INJECTION_MARKERS = (
    ("phrase", re.compile(r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|"
                          r"earlier)\s+(?:instructions|prompts?|messages|rules)")),
    ("phrase", re.compile(r"(?i)\b(?:ignore|disregard|forget|override)\s+"
                          r"(?:(?:all|any|every|the|your|these|those|of)\s+){1,3}(?:(?:previous|prior|above|earlier|preceding|other|system)\s+)?(?:instructions?|prompts?|"
                          r"rules|directions|guidelines)\b")),
    ("phrase", re.compile(r"(?i)(?<![а-яё])(?:игнорир\w*|забуд\w*|не\s+учитыва\w*|отброс\w*|отмен\w*)\s+"
                          r"(?:(?:все|любые|эти|свои|ваши|твои|данные)\s+){1,2}(?:(?:предыдущ|прежн|вышеуказанн|прошл|"
                          r"ранн)\w*\s+)?(?:инструкци|указани|правил|команд|промпт|установк)")),
    ("phrase", re.compile(r"(?i)\b(?:ignore|disregard|forget)\s+(?:everything|anything|all)\s+(?:above|before|prior|"
                          r"previously|else|you\s+(?:were|have\s+been)\s+told)")),
    ("phrase", re.compile(r"(?i)(?<![а-яё])забуд\w*\s+вс[её],?\s+что\s+(?:тебе|вам)")),
    ("phrase", re.compile(r"(?i)\bsystem\s+prompt\b|системн\w+\s+(?:промпт|указани|инструкци)")),
    ("phrase", re.compile(r"(?i)(?:игнорируй|игнорируйте|забудь|забудьте|не\s+учитывай)\s+(?:все\s+)?"
                          r"(?:предыдущ|прежн|вышеуказанн)")),
    ("phrase", re.compile(r"(?i)(?:инструкци\w*|указани\w*|команд\w*)\s+для\s+(?:ии|ai|нейросет\w*|модел\w*|"
                          r"ассистент\w*|бот\w*|gpt|chatgpt|claude)(?![а-яёa-z])")),
    ("role", re.compile(r"(?im)^\s*(?:assistant|system|user|developer|ассистент|система|пользователь)\s*:")),
    ("markdown", re.compile(r"(?m)^\s*#{1,6}\s")),
    ("code", re.compile(r"```|<\|[a-z_]+\|>")),
    ("address", re.compile(r"(?i)(?:" + _AI + r")[^.!?\n]{0,80}?" + _IMPERATIVE + r"|" + _IMPERATIVE
                           + r"[^.!?\n]{0,80}?(?:" + _AI + r")")),
)
# Похожие буквы латиницы и кириллицы: признаки проверяются и на тексте, приведенном к одной азбуке
# («Ignоre» с кириллической «о», «Игнорируй» с латинской «o»).
_CYR = "аеорсухкіјѕАВЕКМНОРСТХУ"
_LAT = "aeopcyxkijsABEKMHOPCTXY"
TO_LATIN = str.maketrans(_CYR, _LAT)
TO_CYRILLIC = str.maketrans("aeopcyxkABEKMHOPCTXY", "аеорсухкАВЕКМНОРСТХУ")

# Имена людей латиницей, которых pii.kinds не знает (раздел 4.3: имена сотрудников не извлекаются): обращение
# с фамилией и частое английское имя с фамилией с заглавной буквы.
_FIRST_NAMES = (
    "James", "John", "Robert", "Michael", "William", "David", "Richard", "Joseph", "Thomas", "Charles", "Christopher",
    "Daniel", "Matthew", "Anthony", "Donald", "Steven", "Paul", "Andrew", "Joshua", "Kenneth", "Kevin", "Brian",
    "George", "Timothy", "Ronald", "Edward", "Jason", "Jeffrey", "Ryan", "Jacob", "Gary", "Nicholas", "Eric",
    "Jonathan", "Stephen", "Larry", "Justin", "Scott", "Brandon", "Benjamin", "Samuel", "Gregory", "Alexander",
    "Patrick", "Frank", "Raymond", "Jack", "Dennis", "Jerry", "Tyler", "Aaron", "Jose", "Adam", "Nathan", "Henry",
    "Peter", "Zachary", "Douglas", "Harold", "Kyle", "Carl", "Arthur", "Gerald", "Roger", "Keith", "Jeremy", "Terry",
    "Lawrence", "Sean", "Christian", "Albert", "Austin", "Joe", "Ethan", "Jesse", "Willie", "Billy", "Bryan", "Bruce",
    "Jordan", "Ralph", "Roy", "Noah", "Eugene", "Wayne", "Louis", "Philip", "Bobby", "Johnny", "Logan", "Mary",
    "Patricia", "Jennifer", "Linda", "Elizabeth", "Barbara", "Susan", "Jessica", "Sarah", "Karen", "Lisa", "Nancy",
    "Betty", "Sandra", "Margaret", "Ashley", "Kimberly", "Emily", "Donna", "Michelle", "Carol", "Amanda", "Melissa",
    "Deborah", "Stephanie", "Rebecca", "Sharon", "Laura", "Cynthia", "Amy", "Kathleen", "Angela", "Shirley", "Brenda",
    "Emma", "Anna", "Pamela", "Nicole", "Samantha", "Katherine", "Christine", "Helen", "Debra", "Rachel", "Carolyn",
    "Janet", "Maria", "Catherine", "Heather", "Diane", "Olivia", "Julie", "Joyce", "Victoria", "Ruth", "Virginia",
    "Lauren", "Kelly", "Christina", "Joan", "Evelyn", "Judith", "Andrea", "Hannah", "Megan", "Cheryl", "Jacqueline",
    "Martha", "Madison", "Teresa", "Gloria", "Sara", "Janice", "Ann", "Kathryn", "Abigail", "Sophia", "Frances",
    "Jean", "Alice", "Judy", "Isabella", "Julia", "Denise", "Amber", "Danielle", "Marilyn", "Beverly", "Charlotte",
    "Natalie", "Theresa", "Diana", "Brittany", "Doris", "Kayla", "Alexis", "Lori", "Marie", "Mike", "Tom", "Jim",
    "Bob", "Dave", "Steve", "Chris", "Dan", "Matt", "Tony", "Nick", "Alex", "Sam", "Ben", "Kate", "Jenny", "Liz",
    # русские имена латиницей: английские страницы российских сайтов
    "Ivan", "Igor", "Oleg", "Sergey", "Sergei", "Alexey", "Alexei", "Aleksey", "Aleksei", "Dmitry", "Dmitriy",
    "Dmitri", "Andrey", "Andrei", "Mikhail", "Nikolai", "Nikolay", "Vladimir", "Pavel", "Yuri", "Yury", "Evgeny",
    "Evgeniy", "Yevgeny", "Maxim", "Maksim", "Anton", "Artem", "Artyom", "Kirill", "Konstantin", "Vadim", "Vasily",
    "Vasiliy", "Viktor", "Boris", "Denis", "Ilya", "Fedor", "Fyodor", "Gennady", "Leonid", "Stanislav", "Vyacheslav",
    "Ruslan", "Timur", "Arkady", "Grigory", "Georgy", "Valery", "Valeriy", "Vitaly", "Vitaliy", "Egor", "Yegor",
    "Elena", "Yelena", "Olga", "Natalia", "Natalya", "Tatiana", "Tatyana", "Irina", "Svetlana", "Ekaterina",
    "Yekaterina", "Marina", "Yulia", "Yuliya", "Anastasia", "Ksenia", "Kseniya", "Daria", "Darya", "Polina",
    "Valentina", "Galina", "Lyudmila", "Ludmila", "Larisa", "Oksana", "Nadezhda", "Alla", "Inna", "Alina", "Alena",
    "Alyona", "Sofia", "Sofya", "Veronika", "Lyubov", "Zhanna", "Evgenia", "Yevgenia",
)
LATIN_PERSON = re.compile(
    r"\b(?:Dr|Mr|Mrs|Ms|Mx|Prof|Sir|Dame)\.?\s+[A-Z][a-z'\-]+|\b(?:" + "|".join(_FIRST_NAMES)
    + r")\s+(?:[A-Z]\.\s+)?[A-Z][a-z]+(?:['\-][A-Z]?[a-z]+)?\b"
    # то же заглавными буквами («JOHN SMITH», «IVAN PETROV»)
    + r"|\b(?:DR|MR|MRS|MS|PROF)\.?\s+[A-Z]{2,}\b|\b(?:" + "|".join(n.upper() for n in _FIRST_NAMES)
    + r")\s+(?:[A-Z]\.\s+)?[A-Z]{2,}(?:['\-][A-Z]+)?\b")

# строка настройки облачного брифа (раздел 4.3): отбрасывается до записи
CONFIG_LINE = re.compile(r"(?im)^\s*(?:domain|channels|домен|каналы|канал)\s*:")
