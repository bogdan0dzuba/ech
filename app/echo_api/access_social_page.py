"""Карточки соцсетей на странице /access-link: вопрос «что у вас есть», ВКонтакте и Дзен (access_social).

Карточка Telegram остается в access_page: здесь только решение, показывать ли ее. Общие помощники (add, run, request,
notice, show, fold, copyButton) объявлены на странице.
"""
from echo_api import access_social, vk_access

SCRIPT = r""" // Соцсети: вопрос, что у клиента есть, затем шаги только для отмеченного. Правила: access_social
 const nets = {tg:'Telegram-канал', vk:'Сообщество ВКонтакте', dzen:'Канал в Дзене'};
 const netTexts = {
   key_format:'Это не похоже на ключ сообщества. Скопируйте его целиком.',
   key_invalid:'Ключ не действует: его удалили или скопировали не полностью. Создайте новый.',
   not_community_key:'Нужен ключ сообщества, а не личный. Создайте его в настройках сообщества.',
   no_wall_right:'У ключа нет доступа к стене. Создайте новый ключ и отметьте доступ к стене сообщества.',
   group_taken:'Это сообщество уже подключено к другому проекту. Напишите тому, кто прислал ссылку.',
   no_site:'Сообщество пока не подключить. Напишите тому, кто прислал ссылку.',
   not_open:'Подключение ВКонтакте сейчас закрыто. Пропустите этот шаг.',
   network:'ВКонтакте не отвечает. Повторите позже.',
   busy:'Сейчас много проверок. Повторите через 10 секунд.',
   rate_limited:'Слишком часто. Повторите через 10 секунд.',
   consent_outdated:'Страница обновилась. Откройте ссылку еще раз.',
   already_connected:'Уже подключено. Чтобы сменить, напишите тому, кто прислал ссылку.',
   bad_url:'Нужен адрес канала, например https://dzen.ru/vash-kanal. Ссылка на статью не подойдет.',
   service_hold:'Работа с сайтом сейчас приостановлена. Напишите тому, кто прислал ссылку.'
 };
 // введенное живет только на странице: карточки рисуются заново, а ключ в память браузера не пишем
 let picks = null, vkKey = '', vkAddress = '', dzenUrl = '', netsEdit = false;
 let vkFound = {address:null}, vkTimer = 0, vkDraw = () => {};
 // «Пропустить» ответ клиента не меняет: сотрудник должен знать, что соцсеть есть, но не подключена
 let netSkipped = [];
 try { netSkipped = (sessionStorage.getItem(netSkip) || '').split(',').filter(Boolean); } catch (_) {}
 const netSetSkip = ids => {
   netSkipped = ids;
   try { if (ids.length) sessionStorage.setItem(netSkip, ids.join(',')); else sessionStorage.removeItem(netSkip); }
   catch (_) {}
 };
 const netAsk = async (path, body) => {
   try {
     show({...last, ...await request('social/' + path, {token, ...body}, netTexts)});
     return true;
   } catch (error) {
     if (!Object.hasOwn(netTexts, error.message) || error.message === 'service_hold') throw error;
     if (error.message === 'already_connected') show(await request('status', {token}));
     notice(netTexts[error.message]);
     return false;
   }
 };
 const netChoose = channels => run(async () => {
   if (!await netAsk('choose', {channels})) return;
   picks = null; netsEdit = false; netSetSkip([]); show(last);
 });
 const netSkipButton = (card, id) => {
   add(card, 'button', 'Пропустить', 'secondary').onclick = () => { netSetSkip([...netSkipped, id]); show(last); };
 };
 const netLink = (parent, text, href) => {
   const link = add(parent, 'a', text, 'button');
   link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer';
 };
 const netField = (parent, label, limit, value, changed) => {
   const field = add(parent, 'input', '');
   field.ariaLabel = label; field.maxLength = limit;
   field.value = value; field.autocomplete = 'off'; field.spellcheck = false;
   field.oninput = () => changed(field.value);
   return field;
 };
 const netCard = (cards, title) => {
   const card = document.createElement('section'); card.className = 'card';
   cards.append(card); add(card, 'h2', title);
   return card;
 };
 // вместо шагов пропущенной соцсети: вернуться к ней можно в любой момент
 const netSkippedCard = (cards, id) => {
   const card = netCard(cards, nets[id]);
   add(card, 'p', labels.skipped, 'status');
   add(card, 'button', 'Подключить сейчас', 'secondary').onclick = () => {
     netSetSkip(netSkipped.filter(c => c !== id)); show(last);
   };
 };
 function netQuestion(cards, social, joined) {
   const rest = social.offer.filter(id => !joined(id)), chosen = social.chosen;
   if (!rest.length) return 0;
   if (chosen && !netsEdit) {
     const names = chosen.map(id => nets[id]).join(', ');
     const card = netCard(cards, 'Соцсети для анонсов');
     add(card, 'p', names ? 'Вы выбрали: ' + names + '.' : 'Вы ответили, что соцсетей нет.');
     add(card, 'button', 'Изменить выбор', 'secondary').onclick = () => { netsEdit = true; show(last); };
     return 0;
   }
   const card = netCard(cards, 'Какие соцсети у вас есть?');
   add(card, 'p', 'Когда на сайте выйдет статья, мы сами опубликуем там анонс со ссылкой на нее. Отметьте, что у вас ' +
     'есть: ниже появятся шаги только для отмеченного.');
   picks = picks || new Set(chosen || []);
   const boxes = {};
   for (const id of rest) {
     const label = add(card, 'label', ''), box = add(label, 'input', '');
     box.type = 'checkbox'; box.checked = picks.has(id); boxes[id] = box;
     add(label, 'span', nets[id] + (id === 'dzen' ? '. Дзен берет посты из Telegram, поэтому нужен и Telegram-канал'
       : ''));
     box.onchange = () => {
       picks[box.checked ? 'add' : 'delete'](id);
       const [other, on] = id === 'dzen' && box.checked ? ['tg', true] : id === 'tg' && !box.checked ? ['dzen', false]
         : [];
       if (other && boxes[other]) { boxes[other].checked = on; picks[on ? 'add' : 'delete'](other); }
     };
   }
   const ready = social.offer.filter(joined);
   add(card, 'button', 'Продолжить').onclick = () => picks.size ? netChoose([...new Set([...ready, ...picks])])
     : notice('Отметьте, что у вас есть, или нажмите «Ничего из этого нет».');
   add(card, 'button', 'Ничего из этого нет', 'secondary').onclick = () => netChoose(ready);
   return chosen ? 0 : 1;
 }
 // страница ключей сообщества по его адресу; те же правила в кабинете (web/src/vkChannel.ts) и на сервере (vk_page)
 const vkName = address => {
   const name = address.trim().replace(/^(https?:\/\/)?((www|m)\.)?vk\.(com|ru)\//i, '').replace(/^@/, '')
     .split(/[?#]/)[0].replace(/\/+$/, '').replace(/^(public|event|club)?([1-9][0-9]{0,14})$/i, 'club$2');
   if (!/^[a-z0-9_.]{2,64}$/i.test(name) || !/[a-z]/i.test(name)) return null;
   return /^(id[0-9]+|feed|im|groups|settings|.*\.(com|ru|me))$/i.test(name) ? null : name;
 };
 const vkPage = name => 'https://vk.ru/' + name + '?act=tokens';
 const vkNumbered = name => /^club[1-9][0-9]{0,14}$/.test(name);
 // номер короткого имени узнает сервер; не узнал: ссылки нет, человек идет по меню
 const vkTyped = value => {
   vkAddress = value; clearTimeout(vkTimer); vkDraw();
   const name = vkName(value);
   if (!name || vkNumbered(name) || vkFound.address === value && vkFound.problem !== 'unknown') return;
   vkTimer = setTimeout(async () => {
     let found;
     try { found = await request('social/vk-page', {token, address:name}, netTexts); }
     catch (error) {
       if (error.message === 'gone') return refuse('gone'); // ссылку отозвали: не посылаем за ключом
       found = {url:null, problem:'unknown'};
     }
     if (vkAddress !== value) return;
     vkFound = {...found, address:value}; vkDraw();
   }, 600);
 };
 // шаги 1 и 2 из трех: ссылка на сообщество и страница его ключей
 const vkLinkSteps = steps => {
   const first = add(steps, 'li', 'Вставьте ссылку на свое сообщество ВКонтакте:');
   netField(first, 'Ссылка на сообщество ВКонтакте', 200, vkAddress, vkTyped).placeholder = 'vk.ru/…';
   const words = add(first, 'p', '', 'muted');
   const second = add(steps, 'li', 'Создайте ключ.');
   const buttons = add(second, 'div', '');
   add(second, 'p', 'Откройте в браузере, где вы вошли во ВКонтакте как администратор сообщества. Нажмите ' +
     '«Создать ключ» и скопируйте ключ в поле ниже. Если открылась форма входа, войдите и откройте ссылку еще раз.');
   add(second, 'p', 'Отметьте только доступ к стене сообщества.', 'important');
   const help = fold(second, 'Страница не открылась? Путь по меню');
   add(help, 'p', 'Откройте свое сообщество и пройдите по кнопкам. Это схема, а не снимок ВКонтакте.');
   const path = add(help, 'p', '', 'path');
   ['Управление', 'Дополнительно', 'Работа с API', 'Ключи доступа', 'Создать ключ',
     '☑ только стена'].forEach((part, i) => {
     if (i) add(path, 'small', ' → ');
     add(path, 'span', part);
   });
   vkDraw = () => {
     const name = vkName(vkAddress);
     const answer = name && !vkNumbered(name) && vkFound.address === vkAddress ? vkFound : null;
     const url = !name ? null : vkNumbered(name) ? vkPage(name) : answer && answer.url;
     words.textContent = !name ? (vkAddress.trim() ? 'Это не похоже на ссылку сообщества. Пример: vk.ru/club123.' : '')
       : !vkNumbered(name) && !answer ? 'Определяем номер сообщества…'
       : answer && answer.problem === 'not_group' ? 'Не нашли такое сообщество. Проверьте ссылку: нужно ' +
         'сообщество, а не личная страница.'
       : answer && answer.problem ? 'Не смогли узнать номер сообщества. Откройте ключи по шагам ниже.' : '';
     const stuck = Boolean(answer && !answer.url); // прямой ссылки не будет: путь по меню открыт сразу
     if (stuck) help.open = true;
     words.hidden = !words.textContent;
     buttons.replaceChildren();
     if (!url) return stuck ? null : add(buttons, 'p', 'Кнопка появится после ссылки на сообщество.', 'muted');
     netLink(buttons, 'Открыть ключи ВКонтакте', url);
     copyButton(buttons, 'Скопировать ссылку', url);
   };
   vkDraw();
 };
 function vkCard(cards, vk) {
   const card = netCard(cards, nets.vk), name = vk.group ? '«' + vk.group + '» ' : '';
   if (vk.status === 'connected') {
     add(card, 'p', 'Подключено', 'status');
     add(card, 'p', 'Сообщество ' + name + 'подключено. ' + (vk.autopost === false
       ? 'Автоматические анонсы сейчас выключены, сами они выходить не будут.'
       : 'Анонсы новых статей будут выходить сами.'));
     return;
   }
   if (vk.status === 'lost') add(card, 'p', 'Прежний ключ сообщества ' + name + 'больше не действует, нужен новый.');
   add(card, 'p', 'Подключает администратор сообщества. Удобнее с компьютера.');
   const steps = add(card, 'ol', '');
   vkLinkSteps(steps);
   const paste = add(steps, 'li', 'Скопируйте ключ и вставьте только сюда, не присылайте его в письмах и чатах:');
   netField(paste, 'Ключ сообщества ВКонтакте', 2000, vkKey, value => { vkKey = value; }).type = 'password';
   add(card, 'p', 'VKCONSENT', 'muted');
   add(card, 'p', 'Автоматические анонсы включатся сразу после подключения.', 'status');
   add(card, 'button', 'Разрешить и подключить').onclick = () => run(async () => {
     if (!vkKey.trim()) return notice(netTexts.key_format);
     if (await netAsk('vk', {key:vkKey.trim(), consent:true, consent_version:'VKVERSION'})) vkKey = '';
   });
   netSkipButton(card, 'vk');
 }
 function dzenCard(cards, url, tg) {
   const card = netCard(cards, nets.dzen);
   if (url) {
     add(card, 'p', 'Адрес сохранен', 'status');
     add(card, 'p', url + '. Пока Дзен не принял ленту статей с сайта, он берет посты из вашего Telegram-канала: ' +
       'когда выйдет первый анонс, проверьте, что он появился и в Дзене. О ленте напишите ' +
       'тому, кто прислал ссылку.');
     return;
   }
   const skip = () => netSkipButton(card, 'dzen');
   if (tg.status !== 'connected') {
     add(card, 'p', 'Дзен берет посты из Telegram-канала. Сначала подключите его выше, тогда здесь появятся шаги.');
     return skip();
   }
   if (!tg.channel) {
     add(card, 'p', 'Дзен берет посты только из открытого Telegram-канала, а у вашего нет адреса вида t.me/имя. ' +
       'Задайте его в настройках канала и напишите тому, кто прислал ссылку, или пропустите шаг.');
     return skip();
   }
   const steps = add(card, 'ol', ''), address = 'https://t.me/' + tg.channel;
   add(steps, 'li', 'В Студии Дзена откройте «Настройки», «Кросспостинг», «Telegram» и скопируйте код.');
   netLink(add(steps, 'li', 'Отправьте код боту Дзена @zen_sync_bot.'), 'Открыть бота Дзена',
     'https://t.me/zen_sync_bot');
   add(steps, 'li', 'Добавьте @zen_sync_bot администратором канала @' + tg.channel + '. Права ему не нужны.');
   const sync = add(steps, 'li', 'Отправьте боту команду /sync, а затем адрес канала:');
   add(sync, 'code', address);
   copyButton(sync, 'Скопировать адрес Telegram-канала', address);
   add(steps, 'li', 'Отправьте боту команду /changemode и выберите автоматический режим: в Дзен будут попадать все ' +
     'новые посты канала.');
   netField(add(steps, 'li', 'Вставьте сюда адрес своего канала в Дзене:'), 'Адрес канала в Дзене', 500, dzenUrl,
     value => { dzenUrl = value; }).placeholder = 'https://dzen.ru/…';
   add(card, 'button', 'Готово, сохранить адрес').onclick = () => run(async () => {
     if (!dzenUrl.trim()) return notice(netTexts.bad_url);
     if (await netAsk('dzen', {url:dzenUrl.trim()})) dzenUrl = '';
   });
   skip();
 }
 // social нет: предложить нечего, вопроса тоже нет
 function socialCards(cards, data) {
   const social = data.social, tg = data.telegram || {status:'off'};
   const joined = id => id === 'tg' ? tg.status === 'connected' : id === 'vk' ? social.vk.status === 'connected'
     : Boolean(social.dzen);
   const wants = id => social.offer.includes(id) && (social.chosen || []).includes(id);
   let open = social ? netQuestion(cards, social, joined) : 0, connected = 0;
   // начатое подключение Telegram видно и до ответа на вопрос
   if (!social || joined('tg') || wants('tg') || (!social.chosen && ['waiting', 'found'].includes(tg.status))) {
     const state = telegramCard(cards, tg);
     open += state.open ? 1 : 0; connected += state.connected ? 1 : 0;
   } else tgStatus = '';
   if (!social) return {open, connected};
   const steps = [['vk', () => vkCard(cards, social.vk)], ['dzen', () => dzenCard(cards, social.dzen, tg)]];
   for (const [id, draw] of steps) {
     if (!joined(id) && !wants(id)) continue;
     if (!joined(id) && netSkipped.includes(id)) { netSkippedCard(cards, id); continue; }
     draw();
     if (joined(id)) connected += 1; else open += 1;
   }
   return {open, connected};
 }
"""


def script() -> str:
    return SCRIPT.replace("VKCONSENT", access_social.VK_CONSENT_TEXT).replace("VKVERSION", vk_access.CONSENT_VERSION)
