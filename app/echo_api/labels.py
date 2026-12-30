"""Метки вместо личных данных в тексте, который уходит зарубежной нейросети.

Катя 29.12.2026: «организуйте шифрование метками, персональные данные, чтобы за границу ничего не уходило».
До отправки имена людей заменяются на ИМЯ1, ИМЯ2, а телефоны, почта, адреса, имя с фамилией и прочие находки pii.py на
ЛИЧНОЕ1 и так далее. Соответствие меток и значений живет только в памяти нашего сервера на время запроса: в базу, журнал
и к нейросети не попадает. В ответе restore ставит значения на место.

- Имена ищет словарь pymorphy3, который стоит на нашем сервере. Сомнение решается в пользу метки: лишняя метка вернется
  на место, а пропущенное имя уже не вернуть. Поэтому прячутся и «Вера», и «Роман» в начале фразы, и незнакомое слово с
  заглавной буквы внутри нее (это может быть фамилия, может быть марка).
- Метка обратно не вернется (файл для авторов статей на GitHub): вызывающий передает keep, слова из названия
  компании и ее городов (public_words). Тогда прячем того, кто похож на человека по словарю, должности или фамилии
  рядом, а марки, города и «болезнь Паркинсона» остаются: иначе из анкеты пропало бы то, о чем писать.
- После замены текст еще раз проверяет pii.kinds. Осталась находка: hide поднимает Leak, запрос не уходит.
- Телефоны и адреса ищут еще и свои правила: в pii.py они узкие, чтобы проверка не закрывала анкету зря, а здесь
  лишняя метка дешевле пропуска.
Предел: имя или фамилия, которые словарь считает обычным словом («Мельник просит», «вера ждет»), без имени, должности
или слова «подпишите» рядом, редкое имя латиницей без фамилии и прозвище не узнаются; в «на Ленина 5» номер дома
остается.
"""
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from urllib.parse import urlsplit

from echo_api import pii
from echo_api.query_mask import _morph

NAME, OTHER = "ИМЯ", "ЛИЧНОЕ"
LABEL = re.compile(rf"\b({NAME}|{OTHER})(\d{{1,3}})\b")
# «имя 1», «Имя1», «ИМЯ»: метка, которую испортили
_LIKE = re.compile(rf"(?i:(?<![а-яё])(?:{NAME}|{OTHER})[ \t_\-№#]*\d)"
                   rf"|(?<![А-ЯЁа-яё])(?:{NAME}|{OTHER})(?![А-ЯЁа-яё])")
# и так, как ее пишут от спама: «ivan @ mail.ru», «ivan [at] mail.ru», «ivan собака mail.ru»
# группа одна: split оставляет почту в списке. «{1,64}+» назад не отдает: дальше все равно нужен знак не из этого набора
EMAIL = re.compile(r"([\w.+-]{1,64}+(?:[ \t]{0,2}@[ \t]{0,2}"
                   r"|[ \t]{0,2}[(\[{<][ \t]?(?i:at|собака)[ \t]?[)\]}>][ \t]{0,2}"
                   r"|[ \t]{1,2}(?i:собака)[ \t]{1,2})[\w-]{1,63}(?:\.[\w-]{1,63}){1,6})")
# «ул.\u00a0Ленина, 5»: неразрывный и узкий пробел для правил обычный, длина текста та же
_SPACES = dict.fromkeys((0xA0, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000), " ")
_WORD = re.compile(r"[А-ЯЁа-яё]{2,}")
_CAPS = re.compile(r"\b[А-ЯЁ]{3,}\b")
# метка не должна слипнуться с соседней буквой или цифрой
_TAIL, _HEAD = re.compile(r"(?<!\w)\w*+\Z"), re.compile(r"\w*")
_LETTERS = re.compile(r"[А-ЯЁа-яё]+")
# «John Smith», «J. Smith»; марка из двух слов тоже прячется и вернется на место, известные сервисы не прячем
_LATIN = re.compile(r"\b(?:[A-Z]\.[ \t]?){0,9}[A-Z][a-z]+(?:[ \t]+(?:[A-Z]\.|[A-Z][A-Za-z'’\-]*[a-z]))+"
                    r"|\b(?:[A-Z]\.[ \t]?){1,9}[A-Z][a-z]+")
_SERVICES = frozenset(
    "google yandex telegram threads instagram facebook whatsapp youtube microsoft windows apple android wordpress "
    "tilda bitrix search core page business open chat claude gemini perplexity deep featured rich schema tag looker "
    "data power adobe photoshop mail".split())
# частые имена латиницей: с ними слово рядом это фамилия, а не марка («Maria Petrova», «MARIA PETROVA», «maria petrova»)
_LATIN_FIRST = (
    "alexander|aleksandr|alexandr|alexey|aleksey|alexei|aleksei|andrey|andrei|andrew|anton|artem|artyom|boris|vadim|valentin"
    "|valentina|valery|valeria|vasily|vasiliy|victor|viktor|victoria|viktoria|viktoriya|vitaly|vitaliy|vladimir|vladislav"
    "|gennady|georgy|gleb|grigory|daniil|daniel|denis|dmitry|dmitriy|dmitri|dima|evgeny|evgeniy|evgenia|evgeniya|egor|ivan"
    "|igor|ilya|kirill|konstantin|leonid|maxim|maksim|matvey|michael|mikhail|nikita|nikolay|nikolai|oleg|pavel|petr|pyotr"
    "|roman|ruslan|sergey|sergei|stanislav|stepan|timofey|timur|fedor|yuri|yury|yaroslav|anastasia|anastasiya|anna|alina"
    "|alena|alyona|galina|darya|daria|ekaterina|katerina|elena|helen|elizaveta|elizabeth|irina|ksenia|kseniya|larisa|lidia"
    "|lubov|lyudmila|ludmila|margarita|maria|mariya|marina|natalia|nataliya|natalya|nadezhda|nina|oksana|olga|polina|svetlana"
    "|sofia|sofya|tatiana|tatyana|yulia|julia|yana|ildar|rustam|gulnara|zulfiya|aigul|john|james|robert|william|david|thomas"
    "|peter|paul|george|mary|sarah|emma|kate|jane|alice|steve|kevin")
_LATIN_NAME = re.compile(
    rf"(?<![\w./@\-])(?:[A-Z][A-Za-z'’\-]{{1,40}}+[ \t]+)?(?i:{_LATIN_FIRST})(?![\w/@\-]|\.\w)"
    r"(?:(?:[ \t]+[A-Z]\.)?(?:[ \t]+[A-Z][A-Za-z'’\-]+){1,2}"
    r"|[ \t]+[a-z]{2,}(?:ov|ova|ev|eva|in|ina|sky|skiy|skaya|ko|uk|yuk|yan|ich|son|th|es)\b)?")
_NICK = re.compile(  # «телеграм marina_shop», «вк id12345»; «Telegram Ads» с заглавной не ник
    # после «телеграм» слово целиком («*+»), а слитный ник («телеграмmarina_shop») только в его первых 40 знаках
    r"(?i:\b(?:(?:телеграм|инстаграм|ватсап|вотсап|вайбер|скайп|аккаунт)(?:\w*+|\w{0,40})|телег[аеу]|telegram|тг|tg|инст[аеу]"
    r"|instagram|вк|вконтакте|vk|whatsapp|viber|skype|ник|профиль))[ \t]*+(?:[:\-–—][ \t]*+)?"
    r"((?:[a-z]|[A-Z](?=[A-Za-z.]{0,40}+[\d_]))[A-Za-z0-9_.]{2,}[A-Za-z0-9_])(?![\w/])|(?<![\w.@/])(@[A-Za-z]\w{3,31})")
_START = re.compile(r"(?:^|[.!?…:;\n|>#*•«\"(\[]|[-–—][ \t])[ \t*_«\"(\[]*$")  # перед словом начало фразы или пункта
_NEAR = re.compile(r"[ \t]+(?:[А-ЯЁ]\.[ \t]*){0,2}|-")  # между словами одного имени
_BREAK = re.compile(r"(?=(?<!\w)([А-ЯЁ][а-яё]+)[ \t]*\r?\n[ \t]*([А-ЯЁ][а-яё]+)(?!\w))")  # «Ольга\nМельник»
# словарь знает имена Пол, Пола, Тема, Август, а в статьях это обычные слова
_NOT_NAME = frozenset(
    "анти пол пола полу полом поле полы полов полам полами полах поля полю полем полей полями полям "
    "тем тема темы теме тему темой темам темами темах том тому тома томе март август мини ник "
    "лид лиды лидов лидам лидами дан даны вели велит ось осей".split())
_SHORT = frozenset(("ян", "ия", "ию", "ли"))  # имена из двух букв; остальные слова такой длины не имена
# имена и фамилии, которые словарь знает только словами: город, камень, лыко
_NAMES = frozenset("софия софии софию софией алмаз алмаза алмазу алмазом лыков лыкова зимин зимина".split())
# фамилии, которые словарь считает обычными словами: прячем рядом с именем
_WORD_SURNAMES = frozenset(
    "мельник коваль ковач бондарь кравец ткач ткачук гончар мороз зима лис лиса жук сокол орел кот козел баран голуб "
    "голубь соловей воробей гусь чайка сорока муха медведь кузнец швец рыбак пастух король князь скляр бочар стрелец "
    "калина малина береза дуб верба заяц волк бык белых черных седых русских долгих крутых сухих гладких лебедь "
    "журавель карась щука ерш сом шевчук писарь дьяк гайдук чумак казак козак лось бобер барсук соболь хорек сыч "
    "грач галка синица снегирь кузин родин кулаков мещеряков".split())
# звери, народы, деревья: фамилия, только когда стоит рядом с именем («список: Сова Анна»). Занятий, товаров, садовых
# культур и дней недели тут нет: «Пасечник Анна», «Груша Виктория» и «Пятница Анна» чаще не фамилия
_NOUN_SURNAMES = _WORD_SURNAMES | frozenset(
    "сова беркут ястреб коршун филин дятел зяблик скворец стриж перепел перепелица цапля аист глухарь фазан кречет "
    "сапсан удод чиж щегол кукушка ворон ласточка голубка сойка дрозд чибис волчок шакал тигр лев рысь лисица олень "
    "кабан вепрь хомяк суслик выдра куница еж горностай белка мышь крыса крот бурундук бычок козлик ягненок осел "
    "жеребец кобыла конь хорт гончак окунь судак лещ пескарь налим линь карп сазан плотва осетр белуга рак краб оса "
    "пчела шмель комар муравей кузнечик стрекоза мотылек блоха клоп таракан паук скорпион гадюка полоз ящерица "
    "пономарь дьячок попович шаповал кожемяка колесник чеботарь кухарь шинкарь корчмарь кобзарь дударь цимбал цыган "
    "гуцул волох мазур поляк лях турчин литвин русак москаль серб венгр швед немец черкес подолян полищук волынец "
    "полтавец донец кубанец хохол казах башкир калмык барвинок гарбуз цибуля колос сноп терн шиповник ясень вяз "
    "клен граб сосна ольха липа верес чабрец полынь кавун галушка калач бублик сухарь буря вьюга метель пурга туман "
    "гром хмара иней яр бугор серп чепрак кнут батог макитра чобот лапоть чуприна кулак горб крикун говорун вереда "
    "куцый середа".split())
# после этих слов идет человек: «мастер Мельник», «подпишите: Ян», «от имени света»
_CUE_WORDS = (
    rf"\b(?:{pii._ROLES}|автор\w*|мастер\w*|директор\w*|менеджер\w*|дизайнер\w*|замерщик\w*|эксперт\w*"
    r"|специалист\w*|клиент(?:ка|ки|ке|ку|а|у|ом)?|хозя\w+|коллег\w+|подпи[сш]\w+|зовут|имени|спрос\w+"
    r"|спрашивайте|позвон\w+|звоните|обращайтесь|передайте)")
_CUE = re.compile(
    rf"(?i){_CUE_WORDS}[ \t]*[:,\-–—]?[ \t]*[«\"*]*"
    r"(?:(?:от|у|к|имени|как|нашего|наш|наша)[ \t]+)?$")
_NOT_NOUN = ("VERB", "INFN", "GRND", "ADVB", "PREP", "CONJ", "PRCL", "NPRO", "PRED", "NUMR", "COMP", "PRTS", "ADJS")

# города, которые словарь знает фамилией или именем. Составное название это город в любом тексте, а отдельные его слова
# («Матвеев», «Ола») и одиночное название («Березовский») нет: одиночное остается только в самом поле «Регионы»
_TOWN_LONG = re.compile(
    r"(?i)(?<![\w-])(?:йошкар-ола|нарьян-мар|тарко-сале|сергиев\s+посад|павловский\s+посад|великие\s+луки"
    r"|матвеев\s+курган|нижний\s+ломов)(?![\w-])")
_TOWN_ONE = re.compile(
    r"(?im)(?:(?:(?<=[,;(/])|(?<=\s[-–—и]\s)|(?<=ая область:)|(?<=ий край:))\s*+|^[^\S\n]*+)"
    r"(?:[-–—•*]\s*|\d+[.)]\s*)?(?:г\.\s*|г\s+|город\s+)?"
    r"(бер[её]зовский|кропоткин)(?=[\s.]*(?:$|[,;)(/]|\s[-–—и]\s))")
# режим keep. Марки и блюда, которые словарь принимает за имена и фамилии: в анкете они остаются
_BRANDS = frozenset(
    "лада веста октавия рено логан мазда порше камри хендай хундай скания никон сони занусси индезит кнауф петрович "
    "леруа мерлен вкусвилл тинькофф альфа рестилайн нобель штрауман лореаль маркет яндекс алиса наполеон оливье "
    "цезарь роза лилия виниры таркетт эггер мако пирелли виссманн церезит сиде росреестр".split())
# имена, в которых словарь сомневается: «София» для него город
_ALSO_NAMES = frozenset("софия софа милана айдар лейсан сережа сергей слава света катя лена".split())
_PET = re.compile(r"([а-яё]{2,})(?:очк|ечк|оньк|еньк)(?:а|и|е|у|ой|ою)")
_STRESS = re.compile(r"(?<=[А-ЯЁа-яё])[\u0300\u0301]")
# «улица Гагарина», «болезнь Паркинсона», «закон Яровой»: фамилия в названии, человек не наш
_NAMED_AFTER = re.compile(
    r"(?i)\b(?:ул|улиц\w+|площад\w+|проспект\w*|переул\w+|шоссе|набережн\w+|метро|станци\w+|парк\w*|музе\w+"
    r"|театр\w*|болезн\w+|синдром\w*|симптом\w*|диет\w+|метод\w*|закон\w*|шкал\w+|тест\w*|проб\w+|икон\w+"
    r"|храм\w*)\b\.?[ \t]+$")
_SOLE = re.compile(r"(?<!\w)ИП(?!\w)|(?i:\bпредпринимател)")  # «ИП Петров»: Петров это человек, а не марка
_OV = re.compile(r"..(?:[оеё]в|[иы]н)(?:а|ой|у|ым|е|ы|ых|ыми)?$")
_SHORT_SURNAMES = frozenset("ли пак ким цой хан тен юн".split())
_SURNAME_END = re.compile(r"...(?:[оеё]в|[иы]н|[сц]к(?:ий|ой)|(?:[оеё]в|[иы]н|[сц]к)(?:а|ая|ой|у|ую|ым|ого|ому|им|е))$")
_JOB_WORDS = (
    r"\b(?:косметолог|парикмахер|массажист|логопед|нян|репетитор|адвокат|юрист|нотариус|риелтор|повар|фотограф"
    r"|визажист|стилист|барбер|тренер|преподавател|педагог|учител|психолог|бухгалтер|сотрудни|администратор"
    r"|основател|ип|предпринимател)\w*")
_JOB = re.compile(
    rf"(?i){_JOB_WORDS}[ \t]+$"
    r"|(?i:\b(?:врач|доктор|директор|менеджер|хирург|стоматолог|терапевт|ортодонт)(?:а|у|ом|ем|е))[ \t]+$"
    r"|(?i:\b(?:хирург|стоматолог|терапевт|ортодонт))[ \t]+$")  # не «стоматологии Подольска»
_WORKER = re.compile(rf"(?i){_CUE_WORDS}|{_JOB_WORDS}|\b(?:хирург|стоматолог|терапевт|ортодонт|стаж)")
_URL_PHONE = re.compile(
    r"(?<!\d)(?:\+7[ \-()]*(?:\d[ \-()]*){9}\d|[78][ \-(]+\d{3}[ \-)]+\d{3}[ \-]?\d\d[ \-]?\d\d)(?!\d)")
# после «?» и «#» и без «+7»: мобильный или то, что названо телефоном
_TAIL_PHONE = re.compile(r"(?<!\d)(?<!(?i:id)=)[78][ .\-(+]*9(?:[ .\-()+]*\d){9}(?!\d)|\+(?:[ .\-()]*\d){10,14}(?!\d)"
                         r"|(?i:(?<!ho)(?<!hos)tel(?!egram)|phone|(?<!auto)mob(?!ile_v)|whatsapp|viber|contact"
                         r"|(?<!авто)моб|тел|контакт)[^&;=#\d]{0,20}(?:\d{1,2}\]?=|=)?(?:[ .\-()+]*\d){10,14}(?!\d)")
# «- Катя, стаж 5 лет»: пункт списка людей
_AFTER = re.compile(r"[ \t*_»\"]*(?:$|[\n,:;(]|[-–—][ \t]|[ \t]и[ \t]+[А-ЯЁ])")
_INITIALS = re.compile(r"(?i)\b([а-яё]{3,})[ \t]+[а-яё]\.[ \t]?[а-яё]\b\.?")  # «петров и.р.»
_NEXT = re.compile(r"[ \t]+([а-яё]{2,})")

_GAP = r"[ \t\xa0\u2000-\u200b\u202f\-\u2010-\u2015\u2212./_()]{0,3}"  # между цифрами номера
_PHONE = re.compile(rf"(?<!\d)\+?[78](?:{_GAP}\d){{10}}(?!\d)|(?<!\d)\(?9\d\d(?:{_GAP}\d){{7}}(?!\d)"
                    rf"|\(\d{{3,5}}\)(?:{_GAP}\d){{5,7}}(?!\d)")  # городской с кодом: «(4822) 45-67-89»
# в просьбе и без слова о телефоне: «45-67-89», СНИЛС, паспорт, счет
_DIGITS_ASK = re.compile(r"(?<![\d-])\d{2,3}-\d{2}-\d{2}(?![\d-])"
                         r"|(?<!\d)(?:\d{9,}|\d{2} ?\d{2} \d{6})(?!\d)")
# короткий номер только после слова о телефоне; цена («звоните, от 15 000 руб.») не номер
_PHONE_SHORT = re.compile(
    r"(?i)\b(?:тел|моб|телефон\w*|мобильн\w+|номер\w*|(?>\w*?звон)\w++|наб[ие]р\w+|whats\w+|вотсап\w*|ватсап\w*)\b"
    rf"[^\d\n]{{0,20}}(\d(?:{_GAP}\d){{4,8}})(?!{_GAP}\d)(?!\s*(?:руб|₽|р\.|тыс|%|м\b|м²|кв))")
# знак «+» после «*»: пробелы назад не отдаем, иначе время растет как квадрат их числа
_HOUSE = (
    r"[ \t]*+(?:,[ \t]*+)?(?:(?:д|дом|зд|вл)\b\.?[ \t]*+)?(?:№[ \t]*+)?\d{1,4}(?!\d)(?:[а-яА-Я]\b|[ \t][абгАБВГД]\b)?"
    r"(?:[ \t]?[/\-][ \t]?\d{1,4})?"
    r"(?![ \t]*(?:м²|м2|м\b|кв\.?[ \t]?м|руб|%|лет\b|год|мин|градус|домов|дома\b))"
    r"(?:[ \t]*+(?:,[ \t]*+)?(?:к|корп|корпус|стр|строение|оф|офис|кв|квартира|под|подъезд|эт|этаж|пом|помещение)\b\.?"
    r"[ \t]*+(?:№[ \t]*+)?\d{1,4})*")
_STREET = (
    r"(?:ул|пр|пр-т|пр-кт|просп|пер|наб|пл|ш|б-р|бул|пр-д|мкр|туп|улиц[аеуы]|проспект[аеу]?|переул(?:ок|ка|ке)"
    r"|набережн\w+|площад[ьи]|шоссе|бульвар[аеу]?|проезд[аеу]?|тупик[аеу]?|алле[яеи]|микрорайон[аеу]?)\b\.?")
_TITLE = (r"(?:\d{1,3}(?:-?[а-я]{1,2})?[ \t]+(?:лет[ \t]+)?)?[А-ЯЁ][\w\-]{0,30}\.?"
          r"(?:[ \t]+[А-ЯЁ][\w\-]{0,30}\.?){0,2}")
_ADDRESS = re.compile(rf"\b(?i:{_STREET})[ \t]*(?:им(?:\.|ени)[ \t]*)?{_TITLE}{_HOUSE}"
                      rf"|\b{_TITLE}[ \t]+(?i:{_STREET}){_HOUSE}"
                      # без слова «улица»: «Советская, д. 12», «Советская дом 12», «Советская 12, кв 5»
                      rf"|\b(?:{_TITLE},|[А-ЯЁ][а-яё]{{2,30}}(?:ая|ой|ова|ева|ина|ого|их))"
                      rf"(?=[ \t]*(?:д\b|дом\b)){_HOUSE}"
                      rf"|\b{_TITLE}(?=[ \t]*+(?:,[ \t]*+)?\d{{1,4}}[а-яА-Я]?[ \t]*+(?:,[ \t]*+)?(?:кв|оф|офис|корп)\b)"
                      rf"{_HOUSE}")
_ADDRESS_ASK = re.compile(  # в просьбе и строчными: «ул ленина 5»
    r"(?i)\b(?:ул|улиц[аеуы]|пр-т|проспект[аеу]?|пер|переул(?:ок|ка|ке)|наб|мкр|б-р|бульвар[аеу]?)\b\.?[ \t]*"
    rf"[а-яё\-]{{3,40}}(?:[ \t]+[а-яё\-]{{3,40}})?{_HOUSE}")


class Leak(ValueError):
    """Спрятать удалось не все: такой текст за границу не отправляем. kinds: виды находок, без фрагментов."""

    def __init__(self, kinds: list[str] | None = None):
        super().__init__(", ".join(kinds or []))
        self.kinds = kinds or []


@lru_cache(maxsize=20000)
def _person(word: str) -> tuple[float, float, bool]:
    """(вес разборов «имя или отчество», вес «фамилия», знает ли слово словарь)."""
    if word in _NOT_NAME:
        return 0.0, 0.0, True
    names = surnames = 0.0
    for p in _morph().parse(word):
        if "Name" in p.tag or "Patr" in p.tag:
            names += p.score
        elif "Surn" in p.tag:
            surnames += p.score
    return names, surnames, bool(_morph().word_is_known(word))


@lru_cache(maxsize=20000)
def _may_be_surname(word: str) -> bool:
    """Слово рядом с именем, должностью или «подпишите:» может быть фамилией или именем, это не глагол и не предлог."""
    names, surnames, known = _person(word)
    if len(word) < 3 or word in _NOT_NAME:
        return word in _SHORT
    return names + surnames > 0 or not known or not any(tag in _morph().parse(word)[0].tag for tag in _NOT_NOUN)


def _is_name(text: str, at: re.Match, ask: bool) -> bool:
    word = at[0]
    before = text[max(0, at.start() - 60):at.start()]
    if (word[0].isupper() or ask) and _CUE.search(before):
        found = _person(word.lower())
        if word[0].isupper() and _may_be_surname(word.lower()) or found[0] > 0 or word.lower() in _WORD_SURNAMES:
            return True
    if len(word) == 2:
        return word.istitle() and word.lower() in _SHORT
    names, surnames, known = _person(word.lower())
    if word[0].isupper() and word.lower() in _NAMES:
        return True
    if word[0].islower():
        return known and (names >= (0.3 if ask else 0.8) or ask and surnames >= 0.5)
    if word.isupper():  # «АННА» это имя, «ИИ» и «ГГГГ» нет
        return known and len(word) > 2 and (names > 0 or surnames >= 0.5)
    if _START.search(before[-12:] if at.start() > 12 else before):
        return names + surnames > 0
    return names + surnames > 0 or not known


@lru_cache(maxsize=20000)
def _lemmas(word: str) -> frozenset[str]:
    return frozenset(p.normal_form for p in _morph().parse(word)) | {word}


@lru_cache(maxsize=20000)
def _tag(word: str, tag: str) -> float:
    return sum(p.score for p in _morph().parse(word) if tag in p.tag)


@lru_cache(maxsize=20000)
def _likely(word: str) -> tuple[float, float, bool]:
    """_person и имена, которые словарь не узнает: «Мариночка», «София» (для него это город)."""
    names, surnames, known = _person(word)
    if not _ALSO_NAMES.isdisjoint(_lemmas(word)):
        return 1.0, surnames, True
    if not known and not _BRANDS.isdisjoint(_lemmas(word)):
        return 0.0, 0.0, False
    if not known and (pet := _PET.fullmatch(word)):
        names = max(names, _tag(pet[1] + "а", "Name"))
    return names, surnames, known


def _surname(word: str) -> bool:
    """Слово с заглавной рядом с именем это фамилия: «Анна Мельник», «Ольга Гук»."""
    low = word.lower()
    if len(low) < 3 or not word[0].isupper() or low in _NOT_NAME or not _BRANDS.isdisjoint(_lemmas(low)):
        return False
    _, surnames, known = _person(low)
    return low in _WORD_SURNAMES or not _WORD_SURNAMES.isdisjoint(_lemmas(low)) or surnames >= 0.3 or not known


def _towns(text: str, listed: bool) -> list[tuple[int, int]]:
    """Где в тексте город, который словарь принял бы за человека. listed: сам текст это список городов компании.
    Назван работник («Екатеринбург, директор: Березовский»): одиночное название в этом списке может быть фамилией."""
    out = [m.span() for m in _TOWN_LONG.finditer(text)]
    if listed and not _WORKER.search(text):
        out += [m.span(1) for m in _TOWN_ONE.finditer(text)]
    return out


def public_words(brands: str, towns: str = "") -> frozenset[str]:
    """Слова, которые в файле для авторов остаются: названия (brands) и города (towns). Имя с фамилией названием не
    считается: «ИП Иванов Иван» и «Чуйков Владимир» это человек."""
    out: set[str] = set()
    for line in re.split(r"[\n,;]", brands):
        words = list(_WORD.finditer(line))
        pair = any(_NEAR.fullmatch(line, a.end(), b.start()) and _pair(a[0], b[0]) for a, b in zip(words, words[1:]))
        if not pair and not _SOLE.search(line) and not pii.kinds(line, names=False):
            out.update(*(_lemmas(w[0].lower()) for w in words))
    for found in _WORD.finditer(towns):
        if _tag(found[0].lower(), "Geox"):
            out.update(_lemmas(found[0].lower()))
    return frozenset(out)


def _clear_name(word: str) -> bool:
    return _likely(word.lower())[0] >= 0.5 and _person(word.lower())[2] or word.lower() in _ALSO_NAMES


def _maybe_surname(word: str) -> bool:
    return len(word) > 2 and _person(word.lower())[1] >= (0.001 if word[0].isupper() else 0.1)


def _ends_surname(word: str) -> bool:
    """«Кириллова» для словаря только поселок, а рядом с именем это фамилия."""
    return word[0].isupper() and word.lower() not in _NOT_NAME and bool(_SURNAME_END.search(word.lower())) and (
        _tag(word.lower(), "Geox") > 0 or _maybe_surname(word))


@lru_cache(maxsize=20000)
def _thing(word: str) -> bool:
    return any(p.score >= 0.3 for p in _morph().parse(word) if {"masc", "nomn", "inan"} in p.tag)


def _beside_name(word: str) -> bool:
    """Рядом с явным именем фамилия и та, что словарь считает городом или словом: «Кириллова», «Кулаков», «Пак»."""
    low = word.lower()
    if _maybe_surname(word) or _ends_surname(word):
        return True
    return word[0].isupper() and low not in _NOT_NAME and (
        low in _SHORT_SURNAMES or bool(_OV.search(low)) and not _thing(low) and _tag(low, "ADJF") < 0.5)


def _pair(a: str, b: str) -> bool:
    """Два слова подряд это имя с фамилией."""
    (name_a, last_a, _), (name_b, last_b, _) = _likely(a.lower()), _likely(b.lower())
    if _clear_name(a) and _beside_name(b) or _clear_name(b) and _beside_name(a):
        return True
    if a[0].isupper() and b[0].isupper() and (  # «Лев Королев», «Романа Борисова»
            name_a >= 0.04 and _beside_name(b) or name_b >= 0.04 and _beside_name(a)):
        return True
    return (name_a >= 0.1 and (_surname(b) or last_b >= 0.5 or name_b >= 0.5)
            or name_b >= 0.1 and (_surname(a) or last_a >= 0.5))


def _kept(word: str, keep: frozenset[str]) -> bool:
    lemmas = _lemmas(word.lower())
    return not lemmas.isdisjoint(keep) or not lemmas.isdisjoint(_BRANDS) or (
        _tag(word.lower(), "Geox") >= 0.3 and lemmas.isdisjoint(_ALSO_NAMES))


@lru_cache(maxsize=2000)
def _many(role: str) -> bool:
    """«мастера», «сотрудники»: должность названа во множественном числе."""
    return sum(p.score for p in _morph().parse(role) if {"NOUN", "plur"} in p.tag and "Fixd" not in p.tag) >= 0.3


def _is_person(text: str, at: re.Match, keep: frozenset[str]) -> bool:
    """Режим keep: прячем того, кто похож на человека, марки, города и названия остаются."""
    word, low = at[0], at[0].lower()
    before = text[max(0, at.start() - 60):at.start()]
    names, surnames, known = _likely(low)
    if word[0].islower():
        return known and names >= 0.8 and not _kept(word, keep)
    if _CUE.search(before) or _JOB.search(before):  # «мастер Анна» в «Салоне Анна» это человек
        # «врач Кириллова», «менеджеру Осташкову», но «мастера Саратова» и «сотрудники Тамбова» это город
        role = _WORD.findall(before)[-1].lower()
        return low in _SHORT_SURNAMES or len(word) > 2 and (
            names >= 0.02 or _maybe_surname(word) or not _many(role) and _ends_surname(word)
            or _surname(word) and (known or not _kept(word, keep)))
    if len(word) < 3 or low in ("марка", "марки", "марку") or _NAMED_AFTER.search(before):  # «Марка Villeroy Boch»
        return False
    after = _NEXT.match(text, at.end())
    does = after is not None and _tag(after[1], "VERB") >= 0.3
    if _kept(word, keep):  # «Королев ведет прием»: город сам прием не ведет
        return does and _ends_surname(word) and _lemmas(low).isdisjoint(keep) and _lemmas(low).isdisjoint(_BRANDS)
    if word.isupper() and (len(word) < 4 or surnames < 0.5 and (names < 0.5 or not known)):  # «АСТ», «ОКВЭД», «ИНН»
        return False
    if _START.search(before[-12:] if at.start() > 12 else before) and names + surnames < 0.7:
        # «Роман о любви» это книга, «Вера ведет замеры» и «Соколов, стаж 5 лет» человек
        return max(names, surnames) >= 0.1 and (does or bool(_AFTER.match(text, at.end())))
    return names + surnames >= 0.5 if not known else (
        names >= 0.05 or surnames >= 0.35  # «Вчера Комаров прислал фото», но «школа котлов рассказывает»
        or does and _ends_surname(word) and _tag(low, "inan") < 0.5)


def _company_noun(word: str, keep: frozenset[str]) -> bool:
    """«Клиника Белка Анна Ивановна»: «Белка» это название компании, а не фамилия."""
    return word.lower() in _NOUN_SURNAMES and word.lower() in keep


def _low_pair(text: str, a: re.Match, b: re.Match, keep: frozenset[str]) -> bool:
    """«анна кириллова» строчными: фамилию словарь знает только городом."""
    before = _last_name(a[0]) and not _company_noun(a[0], keep)
    return (_clear_name(a[0]) and _last_name(b[0]) or _clear_name(b[0]) and before) \
        and not _IN_TOWN.search(text[max(0, a.start() - 20):a.start()])


def _people(text: str, keep: frozenset[str], listed: bool = False) -> list[tuple[int, int, str]]:
    towns = {m.start() for a, b in _towns(text, listed) for m in _WORD.finditer(text, a, b)}
    words = [m for m in _WORD.finditer(text) if m.start() not in towns]
    out = [(m.start(), m.end(), NAME) for m in words if _is_person(text, m, keep)]
    for a, b in zip(words, words[1:]):  # «Анна Мельник» и «иванов иван» прячем, даже если «Анна» это название компании
        if _NEAR.fullmatch(text, a.end(), b.start()) and (_pair(a[0], b[0]) or _low_pair(text, a, b, keep)) and (
                _lemmas(a[0].lower()).isdisjoint(_BRANDS) or _lemmas(b[0].lower()).isdisjoint(_BRANDS)):
            out.append((a.start(), b.end(), NAME))
    return out + [(m.start(), m.end(), NAME) for m in _INITIALS.finditer(text)
                  if _person(m[1].lower())[1] >= 0.5 or _last_name(m[1])]


def _brand(found: str, keep: frozenset[str]) -> bool:
    """«Салон Анна», «Город Владимир»: имя в находке это слово названия или города, человека рядом нет."""
    words = [w[0] for w in _WORD.finditer(found)]
    if any(_tag(w.lower(), "Anum") >= 0.5 for w in words):  # «Петр Первый» это не имя с фамилией
        return True
    if any(_ends_surname(w) and _lemmas(w.lower()).isdisjoint(keep) for w in words):  # «Уберите Борисов»: город или нет
        return False
    return any(_kept(w, keep) for w in words) and all(
        _kept(w, keep) or sum(_likely(w.lower())[:2]) < 0.1 and not _surname(w) for w in words)


def _plain(text: str) -> str:
    """Без невидимых знаков, ударений и составных букв: «Мари́на» и «Андрей» с отдельной дужкой это те же имена."""
    return unicodedata.normalize("NFC", _STRESS.sub("", pii.strip_invisible(text)))


def found(text: str, keep: frozenset[str], *, full: bool = False) -> bool:
    """Есть что прятать: для текста, где метка не годится (заголовок вышедшей страницы, вопрос замера, тема плана).
    full: только имя с фамилией и контакты, «Петр Первый биография» это тема."""
    try:
        hidden = Labels().hide(text, ask=text == text.lower(), keep=keep)
        return bool(Labels.private(hidden)) if full else hidden != text
    except Leak:
        return True


def _letters(coded: re.Match) -> str:
    raw = bytes.fromhex(coded[0].replace("%", ""))
    plain = raw.decode(errors="ignore")  # лишний или обрезанный байт имя не портит
    return plain if not plain.isascii() or raw.isascii() else raw.decode("cp1251", errors="ignore")


def _decoded(part: str) -> str:
    """Часть адреса буквами: бывает закодирована дважды и в старой кодировке сайта (cp1251)."""
    for _ in range(3):
        plain = re.sub(r"(?:%[0-9A-Fa-f]{2})+", _letters, part)
        if plain == part:
            break
        part = plain
    return part


def in_url(url: str, keep: frozenset[str]) -> bool:
    """Человек или контакт в самом адресе страницы: в пути, строке запроса и якоре. Номера товаров
    («/product/1234567890») это не телефоны. Имя латиницей («/doctors/anna-smirnova») не узнаем."""
    head = re.split(r"[?#]", url, maxsplit=1)[0]
    path, tail = _decoded(urlsplit(head).path if "://" in head else head), _decoded(url[len(head):])
    tail = re.sub(r"\s", " ", tail)
    if any(EMAIL.search(x) or _URL_PHONE.search(x) for x in (path, tail)) or _TAIL_PHONE.search(tail):
        return True
    # параметры строками, чтобы слова разных не сложились в имя с фамилией
    said = re.sub(r"[^\w\n,:]+|_+", " ", re.sub(r"[&;?#]", "\n", tail))
    return bool(_people(re.sub(r"[/_.\-]+", " ", path), keep) or _people(said, keep))


def _trim(text: str, found: re.Match) -> tuple[int, int]:
    """Имя в находке pii без слов вокруг: «Позвоните», «мастер» перед ним и «Советует» после, иначе фразу не понять."""
    at = found.start()
    for word in _WORD.finditer(text, at, found.end()):
        low = word[0].lower()
        if word.end() == found.end() or low in _WORD_SURNAMES or _person(low) != (0.0, 0.0, True):
            break
        at = word.end()
    end, words = found.end(), list(_WORD.finditer(text, at, found.end()))
    if len(words) > 1 and words[-1].end() == end and not _may_be_surname(words[-1][0].lower()):
        end = words[-2].end()
    while text[at].isspace():
        at += 1
    return at, end


def _half(low: str) -> bool:
    """Вторая половина двойной фамилии, а не обычное слово после дефиса."""
    name, surname, known = _person(low)
    return low in _NOUN_SURNAMES or name + surname > 0 or not known or _last_name(low)


def _beside(text: str, start: int, end: int, ask: bool) -> tuple[int, int]:
    """Имя вместе с фамилией рядом, которую словарь считает обычным словом: «Заяц Ольга», «Ольга Коваль»."""
    after = re.compile(r"[ \t]+([А-ЯЁа-яё]{3,})(?!\w)").match(text, end)
    if after:
        word, low = after[1], after[1].lower()
        capital = word[0].isupper() and (word[1:].islower() or text[start:end].isupper())
        if capital and _may_be_surname(low) or ask and (low in _NOUN_SURNAMES or not _person(low)[2]):
            # «Анна литвин-воронова» уходит целиком, а у «Анна коваль-уберите цены» слово просьбы остается
            tail = re.compile(r"-([А-ЯЁа-яё]{3,})(?!\w)").match(text, after.end())
            end = tail.end() if tail and _half(tail[1].lower()) else after.end()
    before = re.search(r"(?<!\w)([А-ЯЁа-яё]{3,})[ \t]+\Z", text[max(0, start - 40):start])
    if before:
        word, low = before[1], before[1].lower()
        at = start - len(before[0])
        first = _START.search(text[max(0, at - 12):at]) or at == 0
        if low in _WORD_SURNAMES and word[0].isupper() or ask and low in _NOUN_SURNAMES or (
                word[0].isupper() and not first and _may_be_surname(low) and not _CUE.search(before[0])) or (
                ask and not _person(low)[2]):
            start = at
    initials = re.search(r"(?<!\w)(?:[А-ЯЁ]\.[ \t]?){1,2}\Z", text[max(0, start - 8):start])
    return start - len(initials[0]) if initials else start, end


_LAST = r"[А-ЯЁа-яё]{3,}(?:-[А-ЯЁа-яё]{3,})?"
_LAST_BEFORE, _LAST_AFTER = re.compile(rf"(?<![\w-])({_LAST})(?:[ \t]+|-)\Z"), re.compile(rf"[ \t]+({_LAST})(?![\w-])")
_NEXT_LINE = re.compile(rf"(?=(?<![\w-])({_LAST})[ \t]*+(?:\r?\n[ \t]*+){{1,2}}({_LAST})(?![\w-]))")
_NEXT_INITIAL = re.compile(
    r"(?=(?<![\w.])((?:[А-ЯЁ]\.[ \t]?)?[А-ЯЁ]\.)[ \t]*+(?:\r?\n[ \t]*+){1,2}"
    rf"((?:[А-ЯЁ]\.[ \t]*+)?({_LAST})(?![\w-])|[А-ЯЁ]\.))")
_INITIALS_BELOW = re.compile(
    rf"(?=(?<![\w-])({_LAST})[ \t]*+(?:\r?\n[ \t]*+){{1,2}}([А-ЯЁ]\.[ \t]?[А-ЯЁ]\.)(?!\w))")
_IN_TOWN = re.compile(r"(?i)\b(?:в|во|из|под|до|по|г\.?|гор\.|город\w*)[ \t]*\Z")  # «в Саратове Анна принимает»


def _last_name(word: str) -> bool:
    """Слово рядом с именем это фамилия, даже если словарь знает его только городом или словом."""
    if word[0].isupper():
        return any(_beside_name(x) or x.lower() in _NOUN_SURNAMES
                   or _may_be_surname(x.lower()) and not _NOUN_SURNAMES.isdisjoint(_lemmas(x.lower()))
                   or _OV.search(x.lower()) and _tag(x.lower(), "Geox") > 0  # «Азов»: мужского рода и короче остальных
                   for x in word.split("-") if x[0].isupper())
    return bool(_SURNAME_END.search(word)) and (
        _tag(word, "Geox") > 0 or _person(word)[1] >= 0.1)


def _long_town(text: str, start: int, end: int) -> bool:
    """Здесь город из нескольких слов («Сергиев Посад Анна Петровна»), а не фамилия."""
    left = max(0, start - 20)
    return any(left + m.start() < end and start < left + m.end() for m in _TOWN_LONG.finditer(text[left:end + 20]))


def _with_last_name(text: str, start: int, end: int, keep: frozenset[str] = frozenset()) -> tuple[int, int]:
    """Имя, имя с отчеством или инициалы вместе с фамилией: в списках она стоит первой, а просьбы пишут строчными."""
    words = _LETTERS.findall(text[start:end])
    if not any(len(w) == 1 or _clear_name(w) or w[0].isupper() and _likely(w.lower())[0] >= 0.04
               or _tag(w.lower(), "Patr") > 0 for w in words):
        return start, end
    before = _LAST_BEFORE.search(text[max(0, start - 60):start])
    if before and _company_noun(before[1], keep):
        before = None
    # «Тополь А. И.»: перед одними инициалами любое слово, кроме должности
    alone = len(words) == 2 and max(map(len, words)) == 1 and not re.match(r"[ \t]*[А-ЯЁ]", text[end:end + 9])
    if before and (_last_name(before[1]) or alone and before[1][0].isupper() and not _CUE.search(before[0])):
        at = start - len(before[0])
        if not _IN_TOWN.search(text[max(0, start - 80):at]) and not _long_town(text, at, start):
            start = at
    after = _LAST_AFTER.match(text, end)
    if after and (after[1].islower() or "-" in after[1]) and _last_name(after[1]) \
            and not _long_town(text, end, after.end()):
        return start, after.end()
    return start, end


def _first_name(word: str) -> bool:
    return _clear_name(word) or _tag(word.lower(), "Patr") > 0


def _other_line(text: str, found: list[tuple[int, int, str]], ask: bool) -> list[tuple[int, int, str]]:
    """Фамилия на соседней строке с именем, должностью или инициалами: в просьбе перенос ставят где попало."""
    starts, ends = {a for a, _, kind in found if kind == NAME}, {b for _, b, kind in found if kind == NAME}

    def last(word: str) -> bool:
        # незнакомое слово со строчной чаще услуга: «напишите про виниры\nОльга», а «Ольга» подпись
        return _last_name(word) or _surname(word) or ask and word.lower() in _NOUN_SURNAMES

    out = []
    for m in _NEXT_LINE.finditer(text):
        before = text[max(0, m.start(1) - 60):m.end(1)] + " "
        # после должности незнакомое слово чаще услуга («стоматолог\nвиниры»), после имени чаще фамилия
        if m.end(1) in ends and (last(m[2]) or ask and not _person(m[2].lower())[2]) \
                or ask and (_last_name(m[2]) or m[2].lower() in _NOUN_SURNAMES) and (
                    _CUE.search(before) or _JOB.search(before)):
            out.append((*m.span(2), NAME))
        elif m.start(2) in starts and _first_name(m[2]) and last(m[1]) \
                and not _IN_TOWN.search(before[:-len(m[1]) - 1]):
            out.append((*m.span(1), NAME))
    if ask:  # «Иванов И.\nП.», «А. П.\nКириллова» и «Кириллова\nА. П.»; с конца, чтобы дойти до «А.\nП.\nКириллова»
        for m in reversed(list(_NEXT_INITIAL.finditer(text))):
            # «отзыв Анны К.\nУберите цены»: дальше идет сама просьба, а не фамилия
            if m.start(2) in starts or (last(m[3]) if m[3] else m.end(1) in ends):
                out += [(*m.span(1), NAME), (*m.span(2), NAME)]
                starts.add(m.start(1))
        out += [(*m.span(g), NAME) for m in _INITIALS_BELOW.finditer(text) if last(m[1]) for g in (1, 2)]
    return out


def _spans(text: str, ask: bool, names: bool, seen: set[str] | None = None,
           keep: frozenset[str] | None = None, towns: bool = False) -> list[tuple[int, int, str]]:
    """seen: слова уже спрятанных имен, с заглавной прячем их везде («Директор Мельник. Мельник просит»)."""
    text = text.translate(_SPACES)
    found = [(m.start(), m.end(), OTHER) for m in EMAIL.finditer(text)]
    found += [(m.start(), m.end(), OTHER) for m in LABEL.finditer(text)]  # в тексте клиента уже стоит «ИМЯ1»
    for _, rx in pii.RULES:
        if rx is not None and rx is not pii.EMAIL_RE and (names or rx not in (pii.NAME_RE, pii.ROLE_NAME_RE)):
            person = rx in pii._NAME_RULES
            found += [(*(_trim(text, m) if person else m.span()), NAME if person else OTHER)
                      for m in rx.finditer(text) if keep is None or rx is not pii.NAME_RE or not _brand(m[0], keep)]
    own = (_PHONE, _ADDRESS, _ADDRESS_ASK, _DIGITS_ASK) if ask else (_PHONE, _ADDRESS)
    found += [(m.start(), m.end(), OTHER) for rx in own for m in rx.finditer(text)]
    found += [(m.start(1), m.end(1), OTHER) for m in _PHONE_SHORT.finditer(text)]
    if names and keep is not None:
        found += _people(text, keep, towns)
    if names and (keep is None or ask):
        found += [(*_beside(text, m.start(), m.end(), ask), NAME)
                  for m in _WORD.finditer(text) if _is_name(text, m, ask)
                  and (keep is None or m[0][0].islower() and not _kept(m[0], keep))]
    sure = {i for a, b, kind in found if kind == NAME for i in range(a, b)}
    found = [(*_with_last_name(text, a, b, keep or frozenset()), kind) if kind == NAME else (a, b, kind)
             for a, b, kind in found]
    if names and (keep is None or ask):  # метка возвращается, лишняя не страшна; в файлах авторам строки это список
        found += _other_line(text, found, ask)
    if names:  # фамилия, похожая на обычное слово, на новой строке после спрятанного имени (#800)
        ends = {end for _, end, kind in found if kind == NAME}
        found += [(*m.span(2), NAME) for m in _BREAK.finditer(text)
                  if m.end(1) in ends and _clear_name(m[1]) and m[2].lower() in _WORD_SURNAMES
                  and (keep is None or not _kept(m[2], keep))]
        if seen is not None:
            seen |= {w[0].lower() for a, b, kind in found if kind == NAME for w in _WORD.finditer(text, a, b)
                     if len(w[0]) > 3 and w[0][0].isupper() and (keep is None or not _kept(w[0], keep))
                     and (w.start() in sure or _last_name(w[0]))}  # «Договор А. И.»: слово «договор» дальше остается
            found += [(*m.span(), NAME) for m in _WORD.finditer(text) if m[0][0].isupper() and m[0].lower() in seen]
        for rx in (_LATIN, _LATIN_NAME) if keep is None else (_LATIN_NAME,):  # «Villeroy Boch» в анкете это марка
            for m in rx.finditer(text):
                words = list(re.finditer(r"\S+", m[0]))
                while words and words[0][0].lower() in _SERVICES:  # «Telegram Maria Petrova»: сервис остается, имя нет
                    words.pop(0)
                if len(words) > 1 or words and rx is _LATIN_NAME and keep is None:
                    kind = OTHER if rx is _LATIN_NAME and len(words) > 1 else NAME
                    found.append((m.start() + words[0].start(), m.end(), kind))
        if keep is None or ask:  # в анкете это канал компании
            found += [(*m.span(m.lastindex or 0), OTHER) for m in _NICK.finditer(text)]
    out: list[tuple[int, int, str]] = []
    for start, end, kind in sorted(found):
        if start == end:
            continue
        start -= max(map(len, _TAIL.findall(text[max(0, start - 60):start])))
        end += len(_HEAD.findall(text[end:end + 60])[0])
        last = out[-1] if out else (0, 0, "")
        if start < last[1] or kind == last[2] == NAME and _NEAR.fullmatch(text, last[1], start):
            out[-1] = (last[0], max(end, last[1]), NAME if kind == last[2] == NAME else OTHER)
        else:
            out.append((start, end, kind))
    return [(a, b, OTHER if _full_name(text[a:b]) else kind) for a, b, kind in out]


def _full_name(value: str) -> bool:
    """Имя с фамилией или инициалами уже личные данные: в новый пост их не ставим. Марка из двух слов («Керама Марацци»)
    тоже прячется, но вернуться в пост может."""
    words = [w.lower() for w in _LETTERS.findall(value)]
    return len(words) > 1 and any(
        len(w) == 1 or w in _SHORT or w in _WORD_SURNAMES or _person(w)[2] and sum(_person(w)[:2]) > 0 for w in words)


def _calm(text: str) -> str:
    """Обычные слова капсом строчными: «НОВАЯ ВЕРСИЯ» pii.kinds принимает за имя с фамилией на «Вер»."""
    return _CAPS.sub(lambda m: m[0].lower() if _person(m[0].lower()) == (0.0, 0.0, True) else m[0], text)


class Labels:
    """Метки одного запроса: одно и то же значение во всех его частях получает одну метку."""

    def __init__(self) -> None:
        self._label: dict[str, str] = {}
        self._value: dict[str, str] = {}
        self._last: Counter[str] = Counter()  # номер последней метки каждого вида
        self._seen: set[str] = set()
        self._like: set[str] = set()  # «имя 1» обычными словами в исходном тексте: это не испорченная метка

    @property
    def values(self) -> dict[str, str]:
        """Метка -> значение. Личные данные: не писать ни в журнал, ни в базу, ни наружу."""
        return dict(self._value)

    def __repr__(self) -> str:
        return "Labels(%d)" % len(self._value)  # случайный вывод в журнал значений не покажет

    def _put(self, value: str, kind: str) -> str:
        if value not in self._label:
            self._last[kind] += 1
            label = f"{kind}{self._last[kind]}"
            self._label[value], self._value[label] = label, value
        return self._label[value]

    def hide(self, text: str, *, ask: bool = False, names: bool = True, keep: frozenset[str] | None = None,
             towns: bool = False) -> str:
        """Текст с метками или Leak. ask: просьба клиента, ее пишут наспех, поэтому имена ищем и среди строчных.
        names=False: поле с названиями («Салон Анна»), имена из словаря не прячем, как у pii.kinds.
        keep: метка обратно не вернется, прячем только людей, а эти слова (public_words), марки и города остаются.
        towns: сам текст это поле «Регионы», одиночный «Березовский» в нем город."""
        source = text
        if keep is not None:
            text = _plain(text)
        parts, at = [], 0
        for start, end, kind in _spans(text, ask, names, self._seen, keep, towns):
            parts += [text[at:start], self._put(text[start:end], kind)]
            at = end
        hidden = "".join(parts) + text[at:]
        plain = LABEL.sub("•", hidden)
        self._like |= set(_LIKE.findall(plain))
        if keep is not None:
            plain = pii.NAME_RE.sub(lambda m: "•" if _brand(m[0], keep) else m[0], plain)
        kinds = pii.kinds(_calm(plain), names=names)
        # «ivan собака mail точка ru»: после замены имени почту уже не узнать, поэтому смотрим исходный текст
        if "email" not in kinds and any(pii.has_email(part) for part in EMAIL.split(text)[::2]):
            kinds.append("email")
        if kinds or self.restore(hidden) != text:
            raise Leak(kinds or ["метка"])
        return hidden if parts else source

    def hide_lines(self, text: str) -> str:
        """То же для справочного текста: строка, где спрятать все не вышло, не уходит вовсе."""
        try:
            return self.hide(text)
        except Leak:
            pass
        out = []
        for line in text.split("\n"):
            try:
                out.append(self.hide(line))
            except Leak:
                continue
        return "\n".join(out)

    def restore(self, text: str) -> str | None:
        """Значения на местах меток. None: метка испорчена или такой не было."""
        broken = set(_LIKE.findall(LABEL.sub("•", text))) - self._like
        if broken or any(m[0] not in self._value for m in LABEL.finditer(text)):
            return None
        return LABEL.sub(lambda m: self._value[m[0]], text)

    @staticmethod
    def found(text: str, known: str = "") -> bool:
        """Есть ли в ответе полное имя, телефон, почта или адрес, которых нет в known. Метки не считаются."""
        plain = LABEL.sub("•", text)
        return any(kind == OTHER and plain[a:b] not in known for a, b, kind in _spans(plain, False, True)) \
            or bool(set(pii.kinds(_calm(plain))) - set(pii.kinds(_calm(known))))

    @staticmethod
    def private(text: str) -> set[str]:
        """Метки контактов, адресов и полных имен в тексте: новых в ответе быть не должно."""
        return {m[0] for m in LABEL.finditer(text) if m[1] == OTHER}
