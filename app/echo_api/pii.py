"""Автопроверка текста на персональные данные (Issue #16, #96, решение 20).

Первая ступень защиты облачного брифа: главная защита это белый список полей (brief.CLOUD_FIELDS), вторая просмотр
владельцем. Проверка находит шаблоны (почта, телефон, ИНН, СНИЛС, паспорт, адрес) и имена людей (отчество, инициалы,
имя из словаря рядом с фамилией). Произвольное имя без этих признаков она пропустить может: поэтому находка блокирует
выгрузку, а отсутствие находки выгрузку не разрешает без просмотра.

Шаблоны первых шести правил совпадают с scripts/check_articles.py (проверка статей в CI): тест
app/tests/test_brief_public.py сверяет их исходный текст, расхождение ломает тест.
Возвращаются только виды находок, сами фрагменты не возвращаются и в журналы не пишутся.
"""
import re
import unicodedata

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<![\w.])(?:\+7|8)[\s\-]*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
INN_RE = re.compile(r"\bинн\b[\s:№]*\d{10}(?:\d{2})?\b", re.IGNORECASE)
SNILS_RE = re.compile(r"\b\d{3}-\d{3}-\d{3}[ -]\d{2}\b")
# два «\s*» подряд не ставим, «*+» и «++» пробелы назад не отдают: иначе время растет как квадрат их числа
PASSPORT_RE = re.compile(r"\bпаспорт\w*[^.\n]{0,20}?\b\d{2}\s?\d{2}(?:\s*(?:№|номер))?\s*\d{6}\b", re.IGNORECASE)
ADDRESS_RE = re.compile(
    r"\b(?:ул\.|улица|пр-т|проспект|пер\.|переулок|шоссе|бульвар|б-р)\s+[А-ЯЁA-Z][\w\-]+[^.\n]{0,25}?,?\s*(?:д\.|дом)\s*\d+",
    re.IGNORECASE,
)

# Доступы и секреты (аудит A3-02, Issue #632): пароль, логин, ключ API, токен, пароль приложения WordPress, адрес с
# логином и паролем, ключи известных видов. Находка называется «секрет»: в облачный бриф доступы не вписываются никогда.
# Время разбора растет как длина текста, а не как ее квадрат: у каждого места, с которого шаблон может начаться,
# просмотр вперед ограничен («{0,40}+») или место одно на все слово
_END = r"[а-яё]{0,40}+"  # окончание: «паролями», «секретный» и слитно с соседними словами
_SECRET_WORD = (rf"(?:парол{_END}|логин{_END}|password|passwd|pwd|(?<![a-z])pass(?![a-z])|login|токен{_END}|token|"
                rf"secret|секрет{_END}|api[\s_-]*key|ключ{_END}\s+(?:api|доступа|апи)|апи[\s-]*ключ)")
_SIGN = r"\d!@#$%^&*"  # цифра или знак: без них слово после «пароль» это обычный текст
# Значение от четырех знаков; знаки «:=-» перед ним в счет («пароль:=a12»). Разделитель забираем целиком («++»), а эти
# знаки считаем назад: иначе время растет как квадрат длины разделителя
_SEP = r"[\s:=\-—]"
_SECRET_TAIL = "|".join([r"[^\s,;]{4,}"] + [rf"(?<={_SEP}[:=\-—]{{{n}}})[^\s,;]{{{4 - n},}}" for n in (1, 2, 3)]
                        + [rf"(?<={_SEP}[:=\-—]{{4}})"])
SECRET_VALUE_RE = re.compile(
    rf"(?i:{_SECRET_WORD}){_SEP}++(?:[а-яёa-z]+{_SEP}++){{0,2}}?(?=[^\s{_SIGN}]{{0,200}}+[{_SIGN}])(?:{_SECRET_TAIL})")
LOGIN_RE = re.compile(rf"(?i:логин{_END}|login|username)[\s:=\-—]+[A-Za-z][A-Za-z0-9._-]{{2,}}"  # «admin / Qwerty123»
                      rf"|\b(?i:admin|administrator|root)[ \t]*[/|:][ \t]*(?:[^\s,;{_SIGN}]{{0,200}}+[{_SIGN}])+")
SECRET_FORMAT_RE = re.compile(
    r"\bsk-[A-Za-z0-9_-]{16,}|\b(?:gh[pousr])_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{30,}"
    r"|(?<![A-Za-z0-9_-])(?>[A-Za-z0-9_-]*?\bey)[A-Za-z0-9_-]{15,}+\.[A-Za-z0-9_-]{10,}+\.[A-Za-z0-9_-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b\d{8,10}:[A-Za-z0-9_-]{30,}|\by0_[A-Za-z0-9_-]{20,}"
    r"|\bAQVN[A-Za-z0-9_-]{20,}"
    r"|\b[a-z][a-z0-9+.-]{0,30}+://[^\s/@:]+:[^\s/@]+@"
    r"|\b(?:[A-Za-z0-9]{4}[ ]){5}[A-Za-z0-9]{4}\b")  # пароль приложения WordPress: шесть групп по четыре знака
# Длинная строка из латиницы и цифр без пробелов (токен, хеш): не часть адреса или пути. Поиск идет только с ее начала,
# а если она продолжает адрес («?key=...»), то с места после первого «+»
LONG_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_+])(?:(?<![/\w=.\-])|[A-Za-z0-9_]*+\+)"
    r"(?=[A-Za-z_+]*+\d)(?=[0-9_+]*+[A-Za-z])[A-Za-z0-9_+]{32,}(?![\w/\-])")

# Личные контакты и реквизиты, которые прошли первую проверку (A3-02)
PHONE_ANY_RE = re.compile(
    r"(?<![\w.])(?:\+?7|8)(?:[\s\-().]*\d){10}(?!\d)|(?<![\w.])\+\d{1,3}(?:[\s\-().]*\d){8,12}(?!\d)")
PHONE_LANDLINE_RE = re.compile(r"(?<![\d\-])\d{3}-\d{2}-\d{2}(?![\d\-])")
# ник «@имя_1985» с цифрой или подчеркиванием это личный аккаунт; простой «@salon» ник компании, выгрузку не закрывает
ACCOUNT_LINK_RE = re.compile(
    r"(?i)\b(?:wa\.me|viber\.com|vk\.com/id\d|vk\.ru/id\d)\S*"
    # t.me/ник и t.me/s/ник: ник только с цифрой или «_»
    r"|(?i:\b(?:t|telegram)\.me/(?:s/)?(?=[A-Za-z0-9_]*[\d_])[A-Za-z][A-Za-z0-9_]{4,31}\b)"
    r"|(?<![\w.@])@(?=[A-Za-z0-9_]*[\d_])[A-Za-z][A-Za-z0-9_]{4,31}\b")
BIRTH_RE = re.compile(
    r"(?i)(?:дат[аеу]\s+рождени\w*|день\s+рождени\w*|д\.\s?р\.|born|birth(?:day)?"
    r"|(?<!компания )(?<!фирма )(?<!студия )(?<!бренд )(?<!команда )родил(?:ся|ась))[^.\n]{0,25}?"
    r"(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}\s+(?:январ|феврал|март|апрел|ма[яй]|июн|июл|август|сентябр|октябр|ноябр|декабр)"
    r"[а-яё]*\s+\d{4})")
# номер квартиры; «квартиры 45 м²», «квартиры 1-3 комнатные», «квартира 2-комнатная» не адрес
FLAT_RE = re.compile(
    r"(?i)\b(?:кв\.\s*|кв\s+|квартир[аеуы]?\s*+(?:№\s*+)?)\d{1,4}(?!\d)"
    r"(?!\s*(?:м\b|м[²2]|кв\b|комн|спальн|%|руб|тыс|кг|мм|см\b)|\s?[-–]\s?(?:\d|х?\s*комн))")
PASSPORT_SERIES_RE = re.compile(r"(?i)\bсери[яи]\s+\d{2}\s?\d{2}[\s,;]*+(?:(?:№|номер)\s*+)?\d{6}\b")
# Имя и фамилия человека после должности: словарь имен не нужен («Главный врач Хабибуллин Ильдар»)
_ROLES = (r"(?:главн\w+\s+врач|врач|доктор|директор|владелец|владелица|основател\w+|руководител\w+|менеджер|мастер|"
          r"бухгалтер|юрист|адвокат|генеральн\w+\s+директор)")
# первое слово похоже на фамилию («Хабибуллин», «Орловская», «Петренко») или это частое имя; второе любое с заглавной.
# «Менеджер Яндекс Директа», «основателя Школы Котлов» человеком не считаются (ложная находка приемки PR 734)
_SURNAME = r"[А-ЯЁ][а-яё]{2,}(?:ов|ев|ёв|ин|ын|ский|ская|цкий|цкая|енко|ук|юк|ян|ич|ова|ева|ина|ына)(?:а|у|ым|ом|ой|е)?"
_NOT_SURNAME = (r"(?:Проект|Магазин|Продаж|Клиент|Заказ|Отдел|Филиал|Компани|Школ|Студи|Центр|Салон|Клиник|"
                r"Производств|Закупк|Сервис)")
_ROLE_NAME_TMPL = (
    rf"(?:\b(?i:{_ROLES})[ \t]+(?:(?!{_NOT_SURNAME}){_SURNAME}|(?-i:__NAMES__)[а-яё]{{0,3}})[ \t]+[А-ЯЁ][а-яё]{{2,}}\b)"
    rf"|(?:\b(?i:{_ROLES})[ \t]+[А-ЯЁ][а-яё]{{2,}}[ \t]+(?-i:__NAMES__)[а-яё]{{0,3}}\b)"
    r"|(?:\b(?i:owner|director|manager|ceo|founder|doctor)(?:\s*+:)?\s++[A-Z][a-z]{2,}[ \t]+[A-Z][a-z]{2,}\b)")

# Имена людей. Пробел между словами только горизонтальный: имя в конце строки и фамилия в начале следующей не пара.
_CAP = r"[А-ЯЁ][а-яё]{2,}"
_SP = r"[ \t]+"
_PATRONYMIC = r"[А-ЯЁ][а-яё]*(?:ович|евич|ьич|овна|евна|ична|инична)(?:а|у|ем|ом|е|ой|ы|и)?"
PATRONYMIC_RE = re.compile(rf"(?:\b{_CAP}{_SP}\b{_PATRONYMIC}\b)|(?:\b{_PATRONYMIC}{_SP}{_CAP}\b)")
INITIALS_RE = re.compile(
    rf"(?:\b[А-ЯЁ]\.[ \t]?[А-ЯЁ]\.[ \t]?{_CAP}\b)|(?:\b{_CAP}{_SP}[А-ЯЁ]\.[ \t]?[А-ЯЁ]\.)"
    rf"|(?:\b{_CAP}{_SP}[А-ЯЁ]\.(?!\w))"
)
INTRO_RE = re.compile(r"\b(?:меня зовут|мое имя|моё имя|зовут)[ \t]+[А-ЯЁ][а-яё]{2,}", re.IGNORECASE)

# Основы частых русских имен. Окончание до трех букв (падежи, суффикс фамилии: Иван, Ивана, Иванов).
_NAME_STEMS = (
    "Александр Алексей Андрей Антон Артем Артём Борис Вадим Валентин Валерий Василий Виктор Виталий Владимир "
    "Владислав Вячеслав Геннадий Георгий Глеб Григорий Даниил Денис Дмитрий Евгений Егор Иван Игорь Илья Кирилл "
    "Константин Леонид Максим Матвей Михаил Никита Николай Олег Павел Петр Пётр Роман Руслан Сергей Станислав "
    "Степан Тимофей Тимур Фёдор Федор Юрий Ярослав Анастаси Анн Алин Алён Ален Валентин Валери Вер Виктори Галин "
    "Дарь Евгени Екатерин Елен Елизавет Ирин Ксени Лариса Лидия Любов Людмил Маргарит Мария Марин Наталь Наталия "
    "Надежд Нин Оксан Ольг Полин Светлан Софи Татьян Улья Юли Яна"
).split()
ROLE_NAME_RE = re.compile(_ROLE_NAME_TMPL.replace("__NAMES__", "(?:" + "|".join(_NAME_STEMS) + ")"))
NAME_RE = re.compile(
    r"(?:\b(?:" + "|".join(_NAME_STEMS) + rf")[а-яё]{{0,3}}{_SP}{_CAP}\b)"
    r"|(?:\b" + _CAP + _SP + r"(?:" + "|".join(_NAME_STEMS) + r")[а-яё]{0,3}\b)"
)

# Дополнительные шаблоны сверх проверки статей (там их нет): обходы, найденные приемкой PR 311.
PHONE_LOOSE_RE = re.compile(r"(?<![\w.])(?:(?:\+7|8)[\s\-.]*)?\(?\d{3}\)?[\s\-.]*\d{3}[\s\-.]*\d{2}[\s\-.]*\d{2}(?!\d)")
# «ИП Иванов Иван»: ФИО предпринимателя это ПДн (docs/ARCHITECTURE.md), ловится и там, где имена из словаря не ищем.
SOLE_TRADER_RE = re.compile(rf"\b(?:ИП|(?i:индивидуальный[ \t]+предприниматель))[ \t]+{_CAP}[ \t]+{_CAP}\b")
INN_LOOSE_RE = re.compile(r"\bинн\b[\s:№]*(?:\d[ \t]*){10,12}", re.IGNORECASE)
# Смешение букв: в слове с русскими буквами есть отрезок не русских букв, целиком состоящий из двойников (латинские
# A B C E H K M O P T X Y a c e o p x y) или из букв вне ASCII (греческие, малые прописные латинские ᴋ ʜ ᴛ, чероки,
# коптские, армянские): «Aнна», «Ceргей», «Mapия», «Ольгa», «Ниᴋолай», «Οльга». Так обходят словарь имен.
# Не находка: отрезок с буквой, не похожей на русскую («ЭкоLife», «СRM», «SEOшник»), прописная аббревиатура из двух и
# более ASCII-букв перед строчной русской частью («PHPшник»), одна прописная ASCII-буква в конце слова после строчной
# русской («ТехноX»), знаки единиц Ω и µ («10 кΩ», «5 µм»). Проверка идет по тексту до NFKC (Ω и µ там еще не
# греческие).
MIXED_ALPHABET_RE = None  # правило не регулярное: см. mixed_alphabet()
# Русские буквы и буквы национальных алфавитов на кириллице (украинский, белорусский, казахский и др.): не двойники.
# Весь блок U+0400-052F брать нельзя: в нем есть Ѻ и ѻ, похожие на «О».
_RU = "А-Яа-яЁё"
_NATIONAL = "ІЇЄҐЎҚҒҢӨҰҮҺӘіїєґўқғңөұүһә"
_CYR_LETTER = re.compile(rf"[{_RU}{_NATIONAL}]")
_RUNS = re.compile(rf"[{_RU}{_NATIONAL}]+|[^{_RU}{_NATIONAL}]+")
_LOOK = frozenset("ABCEHKMOPTXYaceopxy")
_TO_RU = str.maketrans("ABCEHKMOPTXYaceopxy", "АВСЕНКМОРТХУасеорху")
# Национальные буквы, похожие на русские: в слове не двойники (mixed_alphabet), но в скелете имени заменяются русскими.
_NAT_TO_RU = str.maketrans("ҚқҢңҒғҐґҮүҰұЎўЄєӨө", "ККННГГГГУУУУУУЕЕОО")
_ASCII_LOOK_UP = re.compile(r"[ABCEHKMOPTXY][ABCEHKMOPTXYaceopxy]{2,}")
_UNIT_SIGNS = frozenset("\u2126\u03a9\u00b5\u03bc")
_NON_LETTER = re.compile(r"[^\W\d_]+")


def _letter_words(text: str):
    """Слова из букв (категории L*). Знаки ², ³, ½, Ⅳ и другие цифровые категории слово делят, как пробел."""
    return _NON_LETTER.findall("".join(ch if unicodedata.category(ch)[0] == "L" else " " for ch in text))


def _confusable(run: str) -> bool:
    return all(ch in _LOOK or (ord(ch) > 127 and ch not in _UNIT_SIGNS) for ch in run)


def mixed_alphabet(text: str) -> bool:
    for word in _letter_words("".join(ch for ch in text if unicodedata.category(ch) != "Mn")):  # ударения слово не рвут
        if not _CYR_LETTER.search(word):
            continue
        runs = _RUNS.findall(word)
        for i, run in enumerate(runs):
            if _CYR_LETTER.match(run) or not _confusable(run):
                continue
            prev_run = runs[i - 1] if i > 0 else ""
            next_run = runs[i + 1] if i + 1 < len(runs) else ""
            if run.isascii() and run.isupper():
                if len(run) >= 2 and next_run.islower():  # «PHPшник»
                    continue
                if len(run) == 1 and not next_run and prev_run[-1:].islower():  # «ТехноX»
                    continue
            return True
    return False


RULES = (
    ("email", EMAIL_RE),
    ("телефон", PHONE_RE),
    ("ИНН", INN_RE),
    ("СНИЛС", SNILS_RE),
    ("паспорт", PASSPORT_RE),
    ("адрес", ADDRESS_RE),
    ("ФИО", PATRONYMIC_RE),
    ("ФИО", INITIALS_RE),
    ("ФИО", INTRO_RE),
    ("ФИО", NAME_RE),
    ("ФИО", SOLE_TRADER_RE),
    ("телефон", PHONE_LOOSE_RE),
    ("ИНН", INN_LOOSE_RE),
    ("смешение букв", MIXED_ALPHABET_RE),
    ("секрет", SECRET_VALUE_RE),
    ("секрет", LOGIN_RE),
    ("секрет", SECRET_FORMAT_RE),
    ("секрет", LONG_TOKEN_RE),
    ("телефон", PHONE_ANY_RE),
    ("телефон", PHONE_LANDLINE_RE),
    ("ссылка на аккаунт", ACCOUNT_LINK_RE),
    ("дата рождения", BIRTH_RE),
    ("адрес", FLAT_RE),
    ("паспорт", PASSPORT_SERIES_RE),
    ("ФИО", ROLE_NAME_RE),
)
_NAME_RULES = (PATRONYMIC_RE, INITIALS_RE, INTRO_RE, NAME_RE, SOLE_TRADER_RE, ROLE_NAME_RE)
# Невидимые и форматирующие знаки: категории Cc (кроме перевода строки и табуляции), Cf (в том числе знаки-теги
# U+E0000-E007F, U+200B-200F, U+202A-202E, U+2060-2064), Co, Cn, Cs; селекторы вариантов и пустышки хангыля/брайля.
# Белый список по категориям надежнее перечня знаков: перечень невидимого в Юникоде растет.
_KEEP = {"\n", "\t"}
_EXTRA_INVISIBLE = {"\u034f", "\u115f", "\u1160", "\u17b4", "\u17b5", "\u180e", "\u2800", "\u3164", "\uffa0"}


def _is_invisible(ch: str) -> bool:
    if ch in _KEEP:
        return False
    cp = ord(ch)
    return (unicodedata.category(ch)[0] in ("C",) or ch in _EXTRA_INVISIBLE or 0xFE00 <= cp <= 0xFE0F
            or 0xE0100 <= cp <= 0xE01EF or 0x180B <= cp <= 0x180F)


_LINE_BREAKS = re.compile(r"\r\n|[\r\x85\u2028\u2029]")


def unify_lines(text: str) -> str:
    """Все переводы строки это \\n: проверка статей читает файл с универсальными переводами строк."""
    return _LINE_BREAKS.sub("\n", text)


def strip_invisible(text: str) -> str:
    """Убрать невидимое (см. выше). Переводы строк приводятся к \\n до этого: NEL (\\x85) это Cc и иначе пропал бы."""
    return "".join(ch for ch in unify_lines(text) if not _is_invisible(ch))


def normalize(text: str) -> str:
    """Склеенный из невидимых знаков и «широких» форм текст не должен обходить шаблоны."""
    return strip_invisible(unicodedata.normalize("NFKC", unify_lines(text)))


_AT = re.compile(r"@|\(at\)|\[at\]|\{at\}|\(a\)|\[a\]|собака|sobaka|\bat\b", re.IGNORECASE)
_LOCAL = re.compile(r"[\w.+-]")
_DOT_WORDS = r"\(dot\)|\[dot\]|\{dot\}|\bdot\b|точка|tochka"
_DOMAIN_WORDY = re.compile(
    rf"[\w-]{{1,63}}(?:(?:[.\u3002]|[ \t]*(?:{_DOT_WORDS})[ \t]*)[\w-]{{1,63}}){{1,6}}", re.IGNORECASE
)


def has_email(text: str) -> bool:
    """Почта, в том числе «ivan(at)mail.ru» и «ivan собака mail точка ru». Без вложенных повторов: время линейно
    (поиск `[\\w.+-]+@` по длинному слову квадратичен: 40 000 знаков держали процесс API несколько секунд).
    Предела на число разделителей нет: каждое совпадение проверяется ограниченными повторами, а слово «собака» или «at»
    без адреса справа находкой не считается."""
    for m in _AT.finditer(text):
        i = m.start()
        while i > 0 and text[i - 1] in " \t" and m.start() - i < 3:
            i -= 1
        if i == 0 or not _LOCAL.match(text[i - 1]):
            continue
        j = m.end()
        while j < len(text) and text[j] in " \t" and j - m.end() < 3:
            j += 1
        if _DOMAIN_WORDY.match(text, j):
            return True
    return False


_ALL_CAPS = re.compile(r"[А-ЯЁ]{3,}")


def _name_skeleton(text: str) -> str:
    """Двойники-ASCII в словах с русскими буквами заменены русскими, слово приведено к виду имени: так находятся
    «MAрия», «ОльгA», «CEргей», которые проходят исключения в mixed_alphabet."""
    def fix(m):
        word = m.group(0)
        # слово целиком из прописных ASCII-двойников («AHHA», «OKCAHA») тоже переводится
        if not _CYR_LETTER.search(word) and not _ASCII_LOOK_UP.fullmatch(word):
            return word
        word = word.translate(_TO_RU).translate(_NAT_TO_RU)
        # короткое слово из прописных («ИП») оставляем: его ждет правило «ИП Фамилия Имя»
        return word.capitalize() if word[:1].isupper() and not (len(word) < 3 and word.isupper()) else word
    return _NON_LETTER.sub(fix, text)


_CARD_RE = re.compile(r"(?<!\d)(?:\d{4}[ \-]\d{4}[ \-]\d{4}[ \-]\d{1,7}|\d{16})(?!\d)")
_INN12_RE = re.compile(r"(?<![\d\-])\d{12}(?![\d\-])")
_NUM_WORD = (r"(?:ноль|нуль|один|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|одиннадцать|двенадцать|"
             r"тринадцать|четырнадцать|пятнадцать|шестнадцать|семнадцать|восемнадцать|девятнадцать|двадцать|тридцать|сорок|"
             r"пятьдесят|шестьдесят|семьдесят|восемьдесят|девяносто|сто|двести|триста|четыреста|пятьсот|шестьсот|семьсот|"
             r"восемьсот|девятьсот)")
_SPOKEN_RE = re.compile(rf"(?<![а-яё])(?:{_NUM_WORD}(?![а-яё])[\s,.\-]+){{6,}}{_NUM_WORD}(?![а-яё])", re.IGNORECASE)


def luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def has_card(text: str) -> bool:
    """Номер банковской карты: 16 цифр подряд или четыре группы, контрольная сумма Луна сходится."""
    return any(luhn(re.sub(r"\D", "", m.group())) for m in _CARD_RE.finditer(text)
               if 13 <= len(re.sub(r"\D", "", m.group())) <= 19)


def has_inn12(text: str) -> bool:
    """ИНН физлица без слова «ИНН»: 12 цифр с верной контрольной суммой."""
    for m in _INN12_RE.finditer(text):
        d = [int(c) for c in m.group()]
        c1 = sum(k * v for k, v in zip((7, 2, 4, 10, 3, 5, 9, 4, 6, 8), d)) % 11 % 10
        c2 = sum(k * v for k, v in zip((3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8), d)) % 11 % 10
        if c1 == d[10] and c2 == d[11]:
            return True
    return False


def has_spoken_phone(text: str) -> bool:
    """Телефон словами: семь и больше слов-цифр подряд («восемь девятьсот девяносто девять ...»)."""
    return bool(_SPOKEN_RE.search(text))


def kinds(text: str, *, names: bool = True) -> list[str]:
    """Виды находок без повторов, в порядке правил. Пусто значит «шаблонов не нашли», а не «ПДн нет».

    names=False: не искать имя из словаря рядом со словом с заглавной буквы (NAME_RE). Для полей, где обычно названия
    компаний и городов («Салон Анна», «Город Владимир»): отчество, инициалы и «меня зовут» там ищутся по-прежнему."""
    raw = strip_invisible(text)
    text = "".join(ch for ch in normalize(text) if unicodedata.category(ch) != "Mn")  # лишние ударения рвут имя
    caps = _ALL_CAPS.sub(lambda m: m.group(0).capitalize(), text)  # «ИВАН ПЕТРОВ» читается как «Иван Петров»
    skeleton = _name_skeleton(text)
    out: list[str] = []
    for kind, rx in RULES:
        if kind in out or (rx in (NAME_RE, ROLE_NAME_RE) and not names):
            continue
        if rx is MIXED_ALPHABET_RE:  # правило не регулярное, идет по тексту до NFKC
            if mixed_alphabet(raw):
                out.append(kind)
            continue
        if rx is EMAIL_RE:  # квадратичный шаблон проверки статей заменен линейным разбором (там 5000 знаков не бывает)
            if has_email(text):
                out.append(kind)
            continue
        if rx.search(text) or (rx in _NAME_RULES and (rx.search(caps) or rx.search(skeleton))):
            out.append(kind)
    for kind, found in (("банковская карта", has_card), ("ИНН", has_inn12), ("телефон", has_spoken_phone)):
        if kind not in out and found(text):
            out.append(kind)
    return out
