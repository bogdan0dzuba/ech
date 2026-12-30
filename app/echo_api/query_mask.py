"""Маска запросов клиента перед передачей за границу (Issue #1773, docs/STRATEGY.md, раздел 12).

Катя 28 и 29.12.2026: запросы сайта можно отдать автору тем, но данные клиента маскировать. Наружу годится
только общая фраза об услуге. Порядок разрешительный: фраза проходит, если КАЖДОЕ ее слово есть в услугах и тематике
одобренной анкеты или в списке обычных слов ниже. Лишнее слово не вырезается и не заменяется звездочками: фраза
отбрасывается целиком. Сомнение решается в пользу отказа, поэтому часть хороших фраз теряется.

Слово анкеты годится, если словарь русского языка (pymorphy3, OpenCorpora) его знает и ни в одном разборе не считает
именем, фамилией, отчеством, местом или маркой: незнакомое слово («хабибуллин», «рехау») не проходит. Сверх словаря:
- название, домен и slug клиента, конкуренты: по словам, целиком, слитно и латиницей (skeleton); два слова названия
  вместе, даже обычные («дом чая»);
- слова анкеты, похожие на названия: в кавычках, с заглавной буквы посреди фразы, пункт списка из одного слова;
- слово рядом с именем, после профессии и в адресе; родня и должности; два человека в одной фразе;
- прилагательное без своего существительного: «двери на строительной» это улица;
- существительное, которым называют улицы, если анкета так не пишет: «медосмотр на труда» при охране труда в услугах;
- города, цифры и знаки, латиница не из списка, фраза длиннее MAX_WORDS слов.
Показов, кликов, позиций, дат и адресов на выходе нет, порядок по алфавиту: место в списке не выдает частоту.

Пределы: чужое название, которое словарь знает как обычное слово и которое в анкете стоит строчными («ромашка»), и
фамилия вида «Белых» от обычных слов не отличаются; «мебель садовая» пройдет, если садовая мебель есть в услугах, как и
улица-существительное не из списков _STREETS и _STREET_PEOPLE («двери на поляны», если поляны есть в услугах).
Модуль ничего не отправляет и не читает базу: анкету и имена передает queries_export.masked. После него фразу второй
раз проверяет phrases_gate. Любая правка этого файла
заставляет phrases_export собрать списки всех клиентов заново.
"""
import re
import time
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple

import pymorphy3  # type: ignore[import-untyped]

from echo_api import query_norm
from echo_api import strategy as st
from echo_api.webmaster_queries import looks_personal

MAX_WORDS = 6  # длиннее: чаще вопрос одного человека, чем общая фраза
MIN_SHOWS = 10  # редкую фразу мог набрать один человек
MIN_PHRASES = 3  # меньше: работаем как с сайтом без истории
MAX_PHRASES = 100

SERVICE_FIELDS = ("services", "topic")  # отсюда слова разрешаются
NAMED_FIELDS = ("company", "services", "topic", "price_note", "experience", "sources", "audience", "regions",
                "competitors", "goal", "facts")  # отсюда берутся названия, которые запрещены
ALL_WORDS_FIELDS = ("regions", "competitors")  # здесь название каждое слово, кроме обычных

# Слова запроса и общие слова об услугах: проходят у любого клиента, даже если входят в его название (само название
# целиком не проходит). Слова, которых нет в словаре, действуют только в тех формах, что написаны.
_ORDINARY = """
и в во на по с со к из от до для как что это под при о об за или не без через между после перед над у какой какая
какое какие каких какую какого где когда зачем почему чем нужно нужен нужна можно надо сколько кто купить куплю
покупка заказать заказ заказы закажу цена цены цену ценам стоимость стоит прайс тариф тарифы расчет рассчитать
расценки смета недорого дешево дешевый недорогой бюджетный выгодно скидка скидки акция рассрочка кредит оплата оптом
опт розница срочно срочный быстро быстрый круглосуточно круглосуточный бесплатно бесплатный платный ключ
самостоятельно самому своими руками выбрать выбор подобрать подбор лучший лучшие хороший качественный качество
надежный профессиональный современный готовый индивидуальный новый отзывы рейтинг сравнение отличие отличия разница
виды типы размеры размер срок сроки гарантия договор этапы процесс порядок правила советы инструкция пример примеры
ошибки проблемы причины плюсы минусы преимущества недостатки список онлайн дистанционно удаленно рядом услуга услуги
сервис работа работы компания компании фирма фирмы организация предприятие производство производитель производители
изготовление изготовить продажа продажи поставка поставки поставщик поставщики доставка доставить установка установить
монтаж демонтаж сборка настройка настроить подключение подключить обслуживание обслужить ремонт отремонтировать замена
заменить восстановление диагностика проверка проверить осмотр замер консультация консультации помощь поддержка
сопровождение разработка разработать создание создать проектирование проект проекты дизайн оформление оформить аренда
арендовать прокат обучение обучиться курс курсы урок уроки занятия тренинг магазин магазины магазинов салон салоны
студия студии центр центры клиника клиники мастерская агентство бюро школа склад офис офиса офисов бизнес бизнеса
клиент клиенты клиентов покупатель покупатели человек людей взрослый взрослых новых ребенок ребенка дети детей детский
детская детское детские детских детского мужской мужская мужские женский женская женские дом дома домов квартира
квартиры квартир комната комнаты ванная ванна ванны ванн ванну кухня кухни кухонь кухонный коттедж дача гараж здание
помещение помещения участок окно окна окон двери дверь дверей крыша крыши кровля фасад фасады забор заборы потолок
потолки пол полы стена стены лестница лестницы мебель шкаф шкафы стол столы стул стулья диван диваны кровать кровати
материал материалы дерево деревянный металл металлический пластиковый пластиковые пластиковых натяжной натяжные
натяжных керамический строительство строительный отделка отопление водоснабжение канализация вентиляция кондиционер
кондиционеры котел котлы электрика сантехника утепление плитка авто автомобиль автомобиля автомобилей автомобили
машина машины машин автосервис шины запчасти двигатель кузов грузовой легковой перевозка перевозки грузоперевозки
переезд стоматология стоматологический стоматологическая стоматолог зуб зубы зубов имплантация имплант импланты
протезирование брекеты пломба лечение лечить удаление отбеливание чистка анализы обследование узи мрт врач врача
массаж косметология косметолог маникюр педикюр стрижка окрашивание эпиляция процедура процедуры реабилитация юрист
юриста юристов адвокат адвоката юридический юридическая юридические бухгалтер бухгалтерия бухгалтерский бухгалтерские
бухгалтерское налог налоги налоговый банкротство регистрация лицензия сертификат сертификация документы аудит оценка
страхование недвижимость ипотека сделка сайт сайты сайта сайтов интернет реклама рекламный рекламная маркетинг
маркетинговый продвижение поиск поисковый программа программы программный приложение приложения автоматизация система
системы данные чат бот боты нейросеть нейросети искусственный интеллект статья статьи контент текст тексты логотип
печать полиграфия фото фотосъемка видео съемка оборудование станок станки инструмент инструменты техника насос насосы
кабель упаковка этикетка одежда обувь ткань ткани подарок подарки цветы букет букеты продукты питание еда кофе чай
торт торты праздник праздники мероприятие мероприятия свадьба свадебный свадебная отель гостиница гостиницы тур туры
экскурсия экскурсии фитнес тренировки тренировка бассейн бассейны ип ооо seo smm crm erp cms api it виниры винир
виниров клининг клининга клининговый ламинат ламината кейтеринг лендинг лендинга лендинги лендингов септик септики
медицинский хозяйственный городской слесарный технический практический физический математический экономический
химический электрический механический гидравлический стратегический управленческий логистический туристический
спортивный торговый ипотечный земельный семейный трудовой жилищный уголовный гражданский арбитражный нотариальный
кадровый складской компьютерный мобильный облачный печатный наружный внутренний входной межкомнатный кровельный
фасадный сварочный малярный штукатурный электромонтажный сантехнический отделочный ландшафтный натуральный
автоматический стоматологии стоматологию бассейнов котлов полов магазина язык
"""
# Берем только из услуг и только как язык: «турецкий массаж» не в счет, а «Турецкий» бывает фамилией адвоката.
_LANGUAGES = """
английский немецкий французский испанский итальянский китайский японский корейский турецкий арабский португальский
польский чешский греческий русский
"""
_LEARN = "репетитор преподаватель переводчик ребенок взрослый"  # рядом с ними язык не фамилия: «репетитор английского»
_SCHOOL = "язык репетитор переводчик экзамен егэ огэ"  # без такого слова в анкете «Турецкий» языком не считаем
# Люди: родня и должности. По такой фразе узнают человека, даже если слово есть в анкете.
_PEOPLE = """
муж жена супруг супруга сын дочь дочка мать мама отец папа брат сестра бабушка дедушка внук внучка теща свекровь невеста
жених вдова сосед соседка коллега одноклассник знакомый друг подруга фамилия имя отчество директор учитель учительница
начальник депутат судья прокурор мэр глава полковник священник блогер певец певица актер актриса
"""
# Чем называют улицы: в родительном падеже или после предлога такое слово похоже на адрес.
_STREETS = """
победа мир труд свобода революция октябрь май дружба космос юность молодежь комсомол коммуна культура наука просвещение
авиация конституция независимость единство согласие весна радость счастье заря восход рассвет прогресс индустрия спорт
здоровье искусство восстание оборона баррикада подвиг память знание сирень интернационал кооперация авангард звезда
созвездие мужество надежда братство равенство солидарность республика съезд партия совет химия металлургия связь отдых
армия гвардия флот космонавтика электрификация пятилетка целина урожай
"""
# То же о людях, но только во множественном числе («на строителей»): «услуги мастера» это не улица.
_STREET_PEOPLE = """
строитель металлург шахтер горняк химик энергетик нефтяник газовик авиатор летчик машиностроитель станкостроитель
судостроитель кораблестроитель автозаводец космонавт геолог геофизик связист ветеран герой партизан пионер декабрист
энтузиаст металлист текстильщик моряк матрос танкист артиллерист разведчик пограничник десантник гвардеец боец ополченец
стрелок токарь литейщик кузнец мастер водник речник портовик железнодорожник паровозник вагонник автомобилист дорожник
транспортник юннат студент ткач изобретатель испытатель конструктор стахановец ударник садовод рыбак охотник
монтажник механизатор хлебороб колхозник тракторист лесоруб бумажник печатник полиграфист электрик медик физкультурник
спортсмен инженер писатель художник композитор поэт ученый красноармеец красногвардеец комсомолец коммунар
коммунист революционер интернационалист буровик старатель переселенец первопроходец дружинник пожарник кооператор маляр
"""
_PLACES = frozenset("улица ул проспект просп пр переулок пер метро станция микрорайон мкр район область обл край "
                    "республика респ бульвар шоссе площадь набережная проезд тц трц бц жк город г поселок село деревня "
                    "корпус корп".split())
_LEGAL = frozenset("ип ооо оао зао пао ао нко ано гк тд группа компания компаний".split())

# после «на детской», «у детской» такое слово уже не про нее: «стоматология у детской цены»
_PRICE = frozenset(("цена", "стоимость", "отзыв", "рейтинг", "акция", "скидка", "рассрочка"))
# какой падеж бывает после предлога: иначе «на детской цены» сошло бы за «детской цены»
_CASES = {"на": ("acc", "loc"), "в": ("acc", "loc"), "во": ("acc", "loc"), "к": ("dat",), "по": ("dat",),
          "под": ("acc", "abl"), "за": ("acc", "abl"), "с": ("gen", "abl"), "со": ("gen", "abl"), "у": ("gen",),
          "от": ("gen",), "до": ("gen",), "из": ("gen",), "для": ("gen",), "без": ("gen",), "о": ("loc",),
          "при": ("loc",)}
# предлоги места: слово-улица после них похоже на адрес в любом падеже («на победе», «рядом с победой»)
_NEAR = frozenset("на к по под за с со у от до из в во перед над между через после".split())
_PROPER = frozenset(("Name", "Surn", "Patr", "Geox", "Orgn", "Trad"))
_POSSESSIVE = re.compile(r"[а-я]+(?:ов|ев|ин|ын)(?:а|о|ы)?")  # краткое «соснова», «дубова» от прилагательного: фамилия
_FROM_PLACE = re.compile(r"[а-я]+(?:ск|цк)(?:ий|ой)")  # «зеленодольский», «волжский»
_ACTION = re.compile(r"[а-я]{3,}(?:ние|тие|ция|сия|ство|вка|аж)")  # «тонировка», «остекление»: не марка и не фамилия
_WORD = re.compile(r"[^\W\d_]+")
_QUOTED = re.compile(r"[«\"“„‘'`]([^«»\"“”„‘’'`\n]{1,100})[»\"”“’'`]")
_ITEM = re.compile(r"[^\w\n«\"“„]*+(?:\d{1,2}[.)])?[^\w\n«\"“„]*+")  # от начала строки до слова только маркер списка
# слово короче четырех букв с точкой и эти пять это сокращения, фразу они не кончают
_SENTENCE = re.compile(r"(?:(?!проф|просп|респ|корп|акад)\b[а-яё]{4,}[)»\"”]?[.!?]|;)\s*$", re.IGNORECASE)
# после слова номер дома: «победы, 5», «победы, дом №5», «победы 5 вход со двора», но не «охрана труда, 40 часов»
_UNIT = (r"(?:[а-я]+[иы]х[ \t]+)?(?:(?:час(?:а|ов)?|ч|минут[аы]?(?![ \t]+(?:от|до|пеш|ход|езд))|день|дн(?:я|ей)"
         r"|недел[иья]|мес|месяц(?:а|ев)?|года?|лет|урок(?:а|ов)?|заняти[еяй]|модул[ьяей]+|групп[аы]?|человека?|чел|р|шт(?:ук)?"
         r"|руб(?:л[яь]|лей)?|(?:январ|феврал|апрел|июн|июл|сентябр|октябр|ноябр|декабр)[ья]|марта?|ма[йя]|августа?)"
         r"(?![а-я-])|₽|%)")
_HOUSE = re.compile(
    r"[ \t,:(/#–—-]*(?:(?:д|дом|стр|строение|к|корп|корпус|вл|владение|оф|офис|кв|зд|здание|пом|помещение|павильон"
    r"|подъезд)\.?[ \t]*)?(?:(?:№|no\.?|n)[ \t]*)?\d{1,3}(?!\d|(?:[ \t]000)*(?:-\d+)?[ \t]*" + _UNIT + ")",
    re.IGNORECASE)
_ALONE = re.compile(r"[ \t]*(?:$|[,;:.!?\n(])")  # после слова пункт списка кончился


class Word(NamedTuple):
    lemmas: frozenset  # начальные формы
    known: bool  # словарь знает слово, это не имя, место или марка и не фамилия по форме («соснова»)
    from_place: bool  # «сибирский»: такое слово анкеты не берем, обычные («детский») перечислены в списке
    person: bool  # имя или отчество
    animate: bool  # человек: «стоматолог», «ребенок»
    adjective: bool


LONGEST = 40  # букв: обычных слов длиннее нет
NAME_WORDS = 10  # слов в названии: длиннее это обычный текст прописными, а не марка
SECONDS = 20  # времени процессора на правила одного клиента и столько же на его фразы: обычно меньше секунды
NAME_CUT = 100  # знаков по обе стороны разреза: слово с разреза длиннее не бывает


class _Dictionary(pymorphy3.MorphAnalyzer):
    """Словарь, который помнит разборы: остаток слова после приставки он иначе разбирал бы заново. Слово длиннее LONGEST
    разбирает по его концу: там окончание."""

    def __init__(self):
        super().__init__()
        self._seen = lru_cache(maxsize=5000)(super().parse)

    def parse(self, word: str) -> list:
        return self._seen(word[-LONGEST:])


@lru_cache(maxsize=1)
def _morph() -> _Dictionary:
    return _Dictionary()  # около 25 МБ в памяти: грузится при первой маске, а не при старте службы


@lru_cache(maxsize=20000)
def look(word: str) -> Word:
    """Что словарь знает о слове (строчными, «е» вместо «ё»)."""
    parses = _morph().parse(word)
    tags = [p.tag for p in parses]
    lemmas = frozenset(query_norm.norm_text(p.normal_form) for p in parses)
    listed = _morph().word_is_known(word)
    proper = any(name in tag for tag in tags for name in _PROPER)
    surname = _POSSESSIVE.fullmatch(word) and any("ADJS" in tag for tag in tags)
    person = any("Patr" in tag or (listed and "Name" in tag) for tag in tags) and word not in query_norm.STOP_WORDS
    return Word(lemmas, listed and not proper and not surname, any(_FROM_PLACE.fullmatch(x) for x in lemmas), person,
                listed and "anim" in tags[0], tags[0].POS in ("ADJF", "ADJS", "PRTF"))


def _words(text: str) -> list[str]:
    return _WORD.findall(query_norm.norm_text(text))


def _keys(word: str) -> frozenset:
    """Чем слово сравнивается с названием: начальные формы и основа."""
    return look(word).lemmas | {query_norm.stems([word])[0]}


@lru_cache(maxsize=1)
def _lists() -> tuple[frozenset, frozenset, frozenset]:
    """Обычные слова как написаны, их начальные формы и начальные формы слов о людях."""
    exact, people = frozenset(_words(_ORDINARY)), _words(_PEOPLE)
    return (exact, frozenset(x for w in exact for x in look(w).lemmas),
            frozenset(x for w in people for x in look(w).lemmas))


@lru_cache(maxsize=8)
def _lemmas(text: str) -> frozenset:
    return frozenset(x for w in _words(text) for x in look(w).lemmas)


@lru_cache(maxsize=20000)
def numeral(word: str) -> bool:
    """«Восемь», «пятый»: число словами."""
    return any(p.tag.POS == "NUMR" or "Anum" in p.tag for p in _morph().parse(word))


@lru_cache(maxsize=1)
def ordinary_sounds() -> frozenset:
    """Обычные слова грубой записью звуков: домен `magazin` никого не называет."""
    return frozenset(skeleton(w) for w in _lists()[0])


def ordinary(word: str) -> bool:
    exact, lemmas, _ = _lists()
    return word in exact or (look(word).known and bool(look(word).lemmas & lemmas))


_CYR = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя",
                ["a", "b", "v", "g", "d", "e", "z", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u",
                 "f", "h", "c", "c", "s", "s", "", "i", "", "e", "u", "a"], strict=True))
_LAT = [(re.compile(a), b) for a, b in (
    ("shch|sch|sh", "s"), ("ch|ts|tz", "1"), ("zh", "z"), ("kh", "h"), ("ph", "f"), ("ck", "k"), ("c(?=[eiy])", "1"),
    ("c|q", "k"), ("w", "v"), ("x", "ks"), ("[yj]", "i"), ("1", "c"))]
# где латиницу читают по-разному: `cvetov` «цветов», `service` «сервис», `pizza` «пицца», `mex` «мех», `auto` «авто»
_UNCLEAR = re.compile(r"auto|euro|zz|x|c(?!h)")
# «c» по всем трем: на разрезе (`tanec|elok`) она теряет соседнюю букву, и обычное прочтение меняется
_OTHER = {"auto": ("avto",), "euro": ("evro",), "zz": ("ts",), "x": ("h",), "c": ("ts", "s", "k")}


def _join(sounds: str) -> str:
    """Звуки, которые сливаются рядом: двойная буква и «и» перед гласной."""
    out = re.sub(r"i(?=[aeou])", "", re.sub(r"(.)\1+", r"\1", sounds))
    return re.sub(r"(.)\1+", r"\1", out)


def skeleton(text: str) -> str:
    """Грубая запись звуков, одна для русского слова и его латиницы: «Улыбка», `ulybka` и `ulibka` дают одно и то же."""
    out = re.sub(r"[^а-яa-z]", "", query_norm.norm_text(text))
    for rx, to in _LAT:
        out = rx.sub(to, out)
    return _join("".join(_CYR.get(ch, ch) for ch in out))


def readings(name: str) -> set[str]:
    """Все прочтения латинского названия, по первым четырем неясным местам. Обычное остается всегда: новое прочтение
    только добавляет запреты."""
    out = {name}
    for m in list(_UNCLEAR.finditer(name))[:4][::-1]:  # с конца, чтобы места впереди не сдвигались
        out |= {x[:m.start()] + other + x[m.end():] for x in out for other in _OTHER[m.group(0)]}
    return out


def _sounds(word: str) -> set[str]:
    return {skeleton(x) for x in (word, *_keys(word))} - {""}


@lru_cache(maxsize=20000)
def spoken(word: str) -> frozenset:
    """Запись звуков слова во всех его формах: в домене `domeda` «еда», в запросе «еды»."""
    forms = {skeleton(f.word) for p in _morph().parse(word) for f in p.lexeme} | _sounds(word)
    return frozenset(forms - {""})


@lru_cache(maxsize=1)
def _links() -> frozenset:
    """Чем в слитном названии связаны два слова: ничем или служебным словом («edadlyadoma»)."""
    return frozenset(skeleton(w) for w in query_norm.STOP_WORDS) | {""}


@lru_cache(maxsize=20000)
def _linked(word: str) -> tuple[str, ...]:
    """Слово во всех формах, само и после служебного."""
    return tuple({_join(link + x) for x in spoken(word) for link in _links()})


def _cuts(name: str) -> set[tuple[str, str]]:
    """Слитное название, разрезанное в каждом месте: звуки на стыке слов не сливаются («remont|studia», «чай|узи»)."""
    return {(skeleton(name[max(0, i - NAME_CUT):i]), skeleton(name[i:i + NAME_CUT])) for i in range(2, len(name) - 1)}


@lru_cache(maxsize=20000)
def _forms(word: str, *kinds: str) -> frozenset:
    """Падеж, число и род слова в каждом его разборе этой частью речи. Местоимения («какой», «свой») не в счет."""
    return frozenset((str(t.case)[:3], t.number, None if t.number == "plur" else t.gender)
                     for t in (p.tag for p in _morph().parse(word)) if t.POS in kinds and "Apro" not in t)


def _has(word: str, text: str) -> bool:
    """Слово в любой форме есть в списке."""
    return bool(look(word).lemmas & _lemmas(text))


def _like_street(word: str, before: str = "") -> bool:
    """Так пишут улицу: «победы», «строителей», «на победе». before: предлог перед словом."""
    many = _has(word, _STREET_PEOPLE)
    forms = {(case, number) for case, number, _ in _forms(word, "NOUN") if case == "gen" or before in _NEAR}
    return (many or _has(word, _STREETS)) and any(number == "plur" or not many for _, number in forms)


def _language(word: str) -> bool:
    """«Курсы английского»: язык сам существительное. Улица была бы женского рода («на английской»)."""
    forms = _forms(word, "ADJF")
    return _has(word, _LANGUAGES) and any(number == "sing" for _, number, _ in forms) \
        and all(gender != "femn" for *_, gender in forms)


def _own_noun(words: list[str], gaps: list[str], at: int, step: int) -> str:
    """Ближайшее существительное через однородные прилагательные: у «турецкий и общий массаж» это «массаж»."""
    k = at + step
    while 0 <= k < len(words):
        between = gaps[max(k, k - step)]
        if look(words[k]).adjective or words[k] in ("и", "или"):
            if re.search(r"[;.\n]", between):
                return ""
        else:
            return "" if re.search(r"[,;.\n]", between) or words[k] in query_norm.STOP_WORDS else words[k]
        k += step
    return ""


def _tongues(words: list[str], gaps: list[str]) -> set[int]:
    """Где в анкете язык назван языком: рядом слово «язык» или нет своего существительного («курсы английского»).
    «Турецкий массаж» и «массаж турецкий» это не язык."""
    out = set()
    for i, word in enumerate(words):
        if _has(word, _LANGUAGES):
            beside = (_own_noun(words, gaps, i, 1), _own_noun(words, gaps, i, -1))
            if any(_has(w, "язык") for w in beside) \
                    or (_language(word) and not any(_forms(word, "ADJF") & _forms(w, "NOUN")
                                                    for w in beside if not _has(w, _LEARN))):
                out.add(i)
    return out


def _nouns(word: str) -> frozenset:
    """Формы существительного. Язык не одушевлен: «на английского» это не винительный падеж."""
    if not _language(word):
        return _forms(word, "NOUN")
    return frozenset(f for f in _forms(word, "ADJF") if f[0] != "acc" or not word.endswith("ого"))


class TooLong(Exception):
    """Анкета разбирается дольше SECONDS: фраз у этого клиента нет, остальные не ждут."""


def _until() -> float:
    return time.thread_time() + SECONDS


def _check(until: float) -> None:
    if time.thread_time() > until:
        raise TooLong


class Mask:
    """Правила одного клиента. brief: поля одобренной анкеты; identity: название, slug, домены и контакт клиента."""

    def __init__(self, brief: dict, identity: Iterable[str]):
        self.until = _until()
        self.lemmas: set[str] = set()  # слова услуг
        self.denied: set[str] = set()  # слова названий
        self.names: set[str] = set()  # названия целиком, слитной записью
        self.cuts: set[tuple[str, str]] = set()  # они же, разрезанные надвое
        self.titles: list[list[set[str]]] = []  # названия по словам: чем узнается каждое слово
        self.pairs: set[tuple[str, str]] = set()  # соседние слова услуг: «охрана труда»
        self.streets: set[str] = set()  # слова адреса: не проходят, даже если это обычные слова
        self.sounds: set[str] = set()  # все, внутри чего ищется слово запроса
        for value in identity:
            self._name(value)
        for item in re.split(r"[,;\n]", brief.get("competitors") or ""):
            if len(_words(item)) > 1:
                self._name(item)
        for field in NAMED_FIELDS:
            self._read(field, brief.get(field) or "")

    def _name(self, value: str) -> None:
        words = [w for w in _words(value) if w not in _LEGAL]
        for name in readings("".join(words)):
            _check(self.until)
            self.names.add(skeleton(name))
            self.cuts |= _cuts(name)
        if words:
            self.titles.append([_sounds(w) for w in words])
        for word in words:
            self._deny(word)

    def _deny(self, word: str) -> None:
        self.denied |= _keys(word)
        self.sounds.add(skeleton(word))

    def _read(self, field: str, text: str) -> None:
        """Названия поля запомнить, обычные слова услуг разрешить."""
        for m in _QUOTED.finditer(text):
            if field in ("company", "competitors") or not all(ordinary(w) for w in _words(m.group(1))):
                self._name(m.group(1))  # «под ключ» в услугах это не название
        found = [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(text)]
        low = [query_norm.norm_text(w) for w, _, _ in found]
        gaps = [text[a[2]:b[1]] for a, b in zip([("", 0, 0), *found], found, strict=False)]  # что перед словом
        tongues = _tongues(low, gaps) if any(_has(w, _SCHOOL) for w in low) else set()
        run: list[str] = []  # слова с заглавной подряд: «Дом Кухни»
        street = 0  # сколько следующих слов еще могут быть адресом
        for i, (word, at, end) in enumerate(found):
            lower, seen, gap = word == word.lower(), look(low[i]), gaps[i]
            run = [] if lower else [*(run[1 - NAME_WORDS:] if gap == " " else []), word]
            if len(run) > 1:
                self._name(" ".join(run))
            sentence = _SENTENCE.search(text[max(0, at - 20):at]) is not None
            start = sentence or _ITEM.fullmatch(text, text.rfind("\n", 0, at) + 1, at) is not None
            # одно слово с заглавной может быть и услугой, и маркой: верим только названию действия
            titled = word[1:] == word[1:].lower() and (
                (start and _ALONE.match(text, end) is None) or _ACTION.fullmatch(low[i]) is not None
                or i in tongues)
            near = [found[k][0] for k, between in ((i - 1, gap), (i + 1, "".join(gaps[i + 1:i + 2])))
                    if 0 <= k < len(found) and "\n" not in between]
            # «цветы» по словарю еще и имя Цвета: строчными из списка обычных слов это не человек
            person = any((len(w) == 1 and w.isupper())
                         or (look(query_norm.norm_text(w)).person and w not in _lists()[0]) for w in near)
            role = i > 0 and not re.search(r"[,;\n]", gap) and look(low[i - 1]).animate \
                and not (i in tongues and _has(low[i - 1], _LEARN))
            if sentence or re.search(r"[,;\n]", gap):
                street = 0
            if _keys(low[i]) & _PLACES:
                street = 5
            place = street > 0 or (gaps[i + 1:i + 2] == [" "] and bool(_keys(low[i + 1]) & _PLACES))  # «садовая улица»
            street -= 1
            house = _like_street(low[i]) and _HOUSE.match(text, end) is not None  # «цветы победы, 5»
            if house or (place and (seen.adjective or not lower)):  # «ул. Строительная», но не «площадь кухни»
                self.streets |= _keys(low[i])
            known = ordinary(low[i]) or (seen.known and not seen.from_place) or i in tongues
            if field in ALL_WORDS_FIELDS or person or role or place or not known \
                    or (not lower and (field == "company" or not (start or gap.rstrip()[-1:] in (",", ":")))):
                self._deny(low[i])
            elif field in SERVICE_FIELDS and (lower or titled):
                self.lemmas |= seen.lemmas
                before = low[i - 1] if i else ""  # «на победы» в анкете это свой адрес, а «по химии» предмет
                if gap == " " and (before == "по" or before not in query_norm.STOP_WORDS):
                    self.pairs |= {(a, b) for a in look(before).lemmas for b in seen.lemmas}

    def _branded(self, word: str) -> bool:
        sound = skeleton(query_norm.stems([word])[0])
        if _keys(word) & self.denied:
            return True
        labels = self.sounds | self.names
        if len(sound) >= 4:
            return any(sound in label for label in labels)
        return len(sound) == 3 and any(label.startswith(sound) or label.endswith(sound) for label in labels)

    def _service(self, word: str) -> bool:
        return word in self.lemmas or (look(word).known and bool(look(word).lemmas & self.lemmas))

    def _glued(self, first: str, second: str) -> bool:
        """В слитном названии эти слова стоят подряд или одно в начале, другое в конце (`domvkusnoieda`)."""
        ends, starts = tuple(spoken(first)), tuple(spoken(second))
        return any(left.endswith(ends) and right.startswith(_linked(second)) for left, right in self.cuts) \
            or any(name.startswith(ends) and name.endswith(starts) for name in self.names)

    def _named(self, words: list[str]) -> bool:
        """Название: все его слова или любые два, кроме служебных, в любой форме и порядке, хоть и короткие («Дом чая»).
        То же для слитной записи: `domkuhnikazan`, `podkluch`."""
        content = [w for w in words if w not in query_norm.STOP_WORDS]
        said, said_content = set().union(*map(spoken, words)), set().union(*map(spoken, content))
        if any(all(part & said for part in title) or sum(bool(part & said_content) for part in title) > 1
               for title in self.titles):
            return True
        joined = {skeleton("".join(words[i:j])) for i in range(len(words)) for j in range(i + 1, len(words) + 1)}
        parts = {part for part in (skeleton(query_norm.stems([w])[0]) for w in content) if len(part) >= 3}
        return bool(joined & self.names) or any(sum(part in name for part in parts) > 1 for name in self.names) \
            or any(self._glued(a, b) for a in content for b in content)

    def _street(self, words: list[str]) -> bool:
        """«Двери на строительной»: у прилагательного нет своего существительного, это улица или район. Стоять после
        существительного («стоматология детская») в единственном числе может только слово услуг."""
        # «ванная» по первому разбору существительное
        adjectives = [_forms(w, "ADJF", "PRTF") if look(w).adjective and not _language(w) else frozenset()
                      for w in words]
        for i, (word, forms) in enumerate(zip(words, adjectives, strict=True)):
            if _language(word) and words[i - 1] in _NEAR - {"на", "по", "с"} \
                    and not _forms(word, "ADJF") & _forms(words[min(i + 1, len(words) - 1)], "NOUN"):
                return True  # «клуб за английским», но «на английском» и «в английском языке»
            if not forms:
                continue
            case = _CASES.get(words[i - 1]) if i else None
            after = next((words[k] for k in range(i + 1, len(words)) if not adjectives[k]), "")
            fits = {f for f in forms if not case or f[0] in case} & _nouns(after)
            if (fits or re.search("[a-z]", after)) and not (case and look(after).lemmas & _PRICE):
                continue
            before = next((words[k] for k in range(i - 1, -1, -1) if not adjectives[k]), "")
            agreed = forms & _nouns(before)
            if not agreed or not (self._service(word) or any(number == "plur" for _, number, _ in agreed)):
                return True
        return False

    def _street_noun(self, words: list[str]) -> bool:
        """«Медосмотр на труда», «цветы победы»: существительное не в том падеже, какой бывает после предлога, либо им
        называют улицы, а рядом нет того же слова, что в анкете («охрана труда»). После «для» это не адрес."""
        for i, word in enumerate(words):
            forms = _nouns(word)
            before = next((w for w in words[:i][::-1] if not look(w).adjective), "")
            if not forms or before == "для":
                continue
            cases = {case for case, *_ in forms}
            if before in _CASES and not cases & set(_CASES[before]):
                return True
            left = look(words[i - 1]).lemmas if i else ()
            if _like_street(word, before) \
                    and not any((a, b) in self.pairs for a in left for b in look(word).lemmas):
                return True
        return False

    def passes(self, phrase: str) -> bool:
        """Фразу можно отдать. Непонятное слово, цифра или знак: нет, их нет ни в одном списке."""
        text = " ".join(query_norm.norm_text(phrase).split())
        if looks_personal(text):
            return False
        words = re.split("[ -]", text)
        if len(words) > MAX_WORDS or not any(self._service(w) for w in words):
            return False  # ни одного слова из услуг: это не фраза об услуге
        if any(look(w).lemmas & _lists()[2] or _keys(w) & self.streets for w in words):
            return False
        if any(_has(w, _LANGUAGES) for w in words) and any(
                look(w).animate and not _has(w, _LEARN) and not _has(w, _LANGUAGES) for w in words):
            return False  # «польский адвокат отзывы»: рядом с человеком это может быть фамилия
        if not all(ordinary(w) or (self._service(w) and not self._branded(w)) for w in words):
            return False
        people = [i for i, w in enumerate(words) if look(w).animate and not _language(w)]
        if len(people) > 1:
            return False
        if people:  # «стоматолог зубов», «врач белая», «мастер кедр»: после профессии может стоять фамилия
            following = [w for w in words[people[0] + 1:people[0] + 2]
                         if not _language(w)]
            if any(not ordinary(w) for w in following) \
                    or any(not look(w).known and re.search("[а-я]{3}", w) for w in words):
                return False
        return not self._named(words) and not self._street(words) and not self._street_noun(words)


def select(mask: Mask, rows: Iterable[dict]) -> list[str]:
    """Общие фразы из снимка Вебмастера по алфавиту. Тема, по которой сайт хоть одной словоформой уже на первой
    странице, не берется: новая статья спорила бы со своей страницей (как wordstat_keys.py site). Меньше MIN_PHRASES
    фраз: пусто. Строка не разобралась или проверка сломалась: эта фраза не уходит. Дольше SECONDS: TooLong."""
    groups: dict[str, dict] = {}
    until = _until()
    for row in rows:
        _check(until)
        try:
            phrase, shows, position = row["query"], row["shows"], row.get("position")
            group = groups.setdefault(st.topic_key(phrase), {"first": False, "best": None})
            if position is not None and position <= st.FIRST_PAGE:
                group["first"] = True
            found = (shows, " ".join(query_norm.norm_text(phrase).split()))
            if shows >= MIN_SHOWS and (group["best"] is None or found > group["best"]) and mask.passes(phrase):
                group["best"] = found
        except Exception:  # noqa: BLE001 - сомнение решается отказом, текст ошибки мог бы назвать фразу
            continue
    best = sorted((g["best"] for g in groups.values() if g["best"] and not g["first"]), reverse=True)[:MAX_PHRASES]
    return sorted(phrase for _, phrase in best) if len(best) >= MIN_PHRASES else []
