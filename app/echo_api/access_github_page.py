"""Карточка «Сайт на GitHub» страницы /access-link: часть ее скрипта (вставляет `access_page`), тексты отказов и
согласия. Правила шага на сервере, в `access_github`."""
import json

from echo_api import access_github
from echo_api.repo_access import LINK_CONSENT_VERSION

SCRIPT = r"""
 // Сайт из репозитория GitHub: приложение ставят на GitHub, вход в Echo AI не нужен. Правила на сервере (access_github)
 const ghConsent = GHCONSENT;
 const ghAgain = 'Нажмите кнопку в карточке «Сайт на GitHub» еще раз.';
 const ghWrite = 'Напишите тому, кто прислал ссылку.';
 const ghSetup = 'Откройте приложение Echo AI на GitHub, нажмите «Configure», проверьте, что выбран репозиторий ' +
   'сайта, и примите права, если GitHub об этом просит. Затем нажмите «Приложение уже установлено».';
 const ghTexts = {
   denied: 'Вы не подтвердили доступ на GitHub. Если это случайность, повторите. ' + ghAgain,
   state_invalid: 'Время вышло или страница открыта в другом браузере. На вход есть 10 минут. ' + ghAgain,
   oauth_failed: 'GitHub не подтвердил вход. ' + ghAgain,
   installed: 'Приложение установлено, осталось подтвердить вход. Поставьте отметку и нажмите «Приложение уже ' +
     'установлено».',
   requested: 'Заявка отправлена владельцу организации на GitHub. Когда он одобрит ее, откройте эту ссылку еще раз.',
   updated: 'Настройки на GitHub сохранены. Чтобы закончить, нажмите «Приложение уже установлено».',
   choose: 'Осталось выбрать репозиторий, из которого собирается сайт.',
   no_repo: 'На GitHub не нашлось репозитория, куда вы можете вносить изменения. Проверьте, что вошли в тот аккаунт, ' +
     'который ведет сайт, и что при установке выбран репозиторий сайта. ' + ghSetup,
   not_this_site: 'Этот репозиторий не подключен: в нем не указан адрес сайта, на который выписана ссылка. Если он ' +
     'не от этого сайта, выберите другой. Если от этого, впишите адрес сайта на странице репозитория на GitHub: ' +
     'справа «About», значок шестеренки, поле «Website». Затем нажмите кнопку еще раз.',
   repo_taken: 'Этот репозиторий уже подключен к другому сайту в Echo AI. Выберите другой или напишите тому, кто ' +
     'прислал ссылку.',
   repo_protected: 'Это репозиторий программы Echo AI, статьи в него не пишутся. Выберите репозиторий сайта.',
   repo_not_allowed: 'Этот репозиторий подключить нельзя: он в аккаунте, где лежит программа Echo AI. Нужен ' +
     'репозиторий сайта из другого аккаунта или организации.',
   archived: 'Репозиторий в архиве, изменить его нельзя. Верните его из архива на GitHub или выберите другой.',
   repo_moved: 'Репозиторий переименовали или перенесли. ' + ghAgain,
   repo_not_found: 'GitHub не показывает нам этот репозиторий. ' + ghSetup,
   contents_unreadable: 'Репозиторий пустой, или приложению не дали его читать. ' + ghSetup,
   pulls_unreadable: 'Приложению не дали права на запросы на слияние. ' + ghSetup,
   forbidden: 'GitHub не дает приложению вносить изменения. ' + ghSetup,
   token_invalid: 'GitHub больше не принимает доступ. ' + ghAgain,
   app_removed: 'Приложение Echo AI удалено из GitHub. Установите его еще раз.',
   app_repo_removed: 'Приложению закрыли этот репозиторий или не приняли его права. ' + ghSetup,
   app_suspended: 'Приложение на GitHub приостановлено. Откройте его, нажмите «Configure», снимите приостановку и ' +
     'нажмите «Приложение уже установлено».',
   no_choice: 'Список репозиториев устарел или открыт в другом браузере. Нажмите «Приложение уже установлено», и ' +
     'он появится снова.',
   superseded: 'Пока вы были на GitHub, подключение изменили. Ниже то, что есть сейчас.',
   site_changed: 'Адрес сайта изменили, эта ссылка к нему не подходит. Попросите новую.',
   already_connected: 'GitHub уже подключен.',
   disconnected: 'Подключение отключили в нашем кабинете. Если оно снова нужно, попросите новую ссылку.',
   not_offered: 'Этому сайту подключать GitHub больше не нужно.',
   consent_outdated: 'Условия обновились. Обновите страницу, прочитайте их и повторите.',
   consent_required: 'Поставьте отметку под условиями, затем нажмите кнопку.',
   network: 'GitHub не ответил. Повторите через минуту.',
   busy: 'Сейчас много проверок. Повторите через 10 секунд.',
   service_hold: 'Работа с сайтом сейчас приостановлена. ' + ghWrite,
   invalid_link: 'Ссылка больше не действует. Попросите новую у того, кто ее прислал.',
   failed: 'GitHub не подключился. Повторите, а если не помогло, напишите тому, кто прислал ссылку.'
 };
 const ghText = code => Object.hasOwn(ghTexts, code || '') ? ghTexts[code] : ghTexts.failed;
 let ghAgreed = false, ghPicked = '', ghList = null, ghAsking = false;
 const ghAsk = async (path, body = {}) => {
   try { return await request('github/' + path, {token, ...body}, ghTexts); }
   catch (error) {
     if (!Object.hasOwn(ghTexts, error.message) || error.message === 'service_hold') throw error;
     if (error.message === 'no_choice') ghList = {items: []};
     if (['already_connected', 'disconnected', 'not_offered', 'superseded', 'no_choice'].includes(error.message))
       show(await request('status', {token}));
     notice(ghTexts[error.message]);
     return null;
   }
 };
 const ghOpen = mode => run(async () => {
   if (!ghAgreed) return notice(ghTexts.consent_required);
   const result = await ghAsk('start', {consent: true, consent_version: ghConsent.version, mode});
   if (!result) return;
   const url = new URL(result.url);
   if (url.protocol !== 'https:' || url.username || url.password || url.port ||
     url.hostname !== 'github.com') throw new Error('url');
   try { sessionStorage.setItem(key, token); } catch (_) { throw new Error('storage'); }
   history.replaceState(null, '', location.pathname);
   location.assign(url.href);
 });
 const ghSkip = card => {
   add(card, 'button', 'Пропустить', 'secondary').onclick = () => run(async () => {
     const result = await ghAsk('skip');
     if (result) show({...last, github: result.github});
   });
 };
 const ghApp = (card, github, text) => {
   const link = add(card, 'a', text);
   link.href = github.app_page; link.target = '_blank'; link.rel = 'noopener noreferrer';
 };
 // права, что меняем и как отозвать: видно до кнопки, полные условия раскрываются, согласие это отдельная отметка
 const ghForm = (card, buttons) => {
   const list = add(card, 'ul', '');
   ['Что попросим: читать файлы и добавлять свои изменения только в том репозитории, который вы выберете. Паролей и ' +
      'ключей не просим.',
     'Что меняем на сайте: добавляем новые статьи. О каждой на GitHub появится запрос, и не раньше чем через час ' +
      'Echo AI сам выпустит ее на сайт. За этот час статью можно посмотреть, поправить или отклонить.',
     'Если сайт обновляется от изменений в любой ветке, статья появится на нем сразу, без этого часа. Чтобы так не ' +
      'было, обновляйте сайт только из основной ветки.',
     'Как отозвать: на GitHub откройте приложение Echo AI, нажмите «Configure» и уберите репозиторий или удалите ' +
      'приложение. Можно в любой момент.'
   ].forEach(text => add(list, 'li', text));
   const terms = add(fold(card, 'Полные условия'), 'ul', '');
   ghConsent.risks.forEach(text => add(terms, 'li', text));
   const label = add(card, 'label', '');
   const box = add(label, 'input', '');
   box.type = 'checkbox'; box.checked = ghAgreed;
   box.onchange = () => { ghAgreed = box.checked; };
   add(label, 'span', ghConsent.label);
   add(card, 'p', 'На GitHub выберите аккаунт, где лежит сайт, затем «Only select repositories» и один репозиторий ' +
     'сайта. Подтвердите, и GitHub вернет вас сюда.', 'muted');
   add(card, 'p', 'Если приложение уже стоит, GitHub откроет его настройки и сам сюда не вернет. Отметьте там ' +
     'репозиторий сайта, нажмите «Save», откройте эту ссылку еще раз и нажмите «Приложение уже установлено».', 'muted');
   buttons.forEach(([text, mode], i) => {
     add(card, 'button', text, i ? 'secondary' : '').onclick = () => ghOpen(mode);
   });
 };
 const ghInstall = ['Подключить GitHub', 'install'], ghReady = ['Приложение уже установлено', 'authorize'];
 // список живет 10 минут в браузере, где подтверждали доступ: показываем, когда сервер его отдаст
 const ghLoad = async () => {
   if (ghList || ghAsking) return;
   ghAsking = true;
   const got = await request('github/choices', {token}, ghTexts).catch(error =>
     error.message === 'no_choice' ? {items: []} : null);
   ghAsking = false;
   if (!last || !last.github || last.github.status !== 'choosing') return;
   ghList = got || {items: [], failed: true};
   const text = by('notice').textContent;
   show(last); notice(text);
 };
 const ghChoose = () => run(async () => {
   const item = ghList && ghList.items.find(one => one.installation_id + ':' + one.repository_id === ghPicked);
   if (!item) return notice('Выберите репозиторий сайта.');
   const result = await ghAsk('choose', {installation_id: item.installation_id, repository_id: item.repository_id});
   if (!result) return;
   ghList = null; ghPicked = '';
   show({...last, github: result.github});
 });
 const ghChoice = (card, github) => {
   if (!ghList) { add(card, 'p', 'Загружаем список репозиториев.'); return ghLoad(); }
   if (ghList.failed) {
     add(card, 'p', 'Список репозиториев не загрузился.');
     add(card, 'button', 'Показать список').onclick = () => { ghList = null; show(last); };
     return;
   }
   if (!ghList.items.length) {
     add(card, 'p', ghTexts.no_choice);
     return ghForm(card, [ghReady, ghInstall]);
   }
   add(card, 'p', 'Выберите репозиторий, из которого собирается сайт ' + siteName() + '.');
   for (const one of ghList.items) {
     const id = one.installation_id + ':' + one.repository_id, label = add(card, 'label', '');
     const dot = add(label, 'input', '');
     dot.type = 'radio'; dot.name = 'gh-repo'; dot.checked = ghPicked === id;
     dot.onchange = () => { ghPicked = id; };
     add(label, 'span', one.repo + (one.names_site ? ' (в нем указан адрес этого сайта)' : ''));
   }
   if (ghList.hidden && !ghList.more) add(card, 'p', 'Показаны не все: репозитории аккаунта, где лежит программа ' +
     'Echo AI, подключить нельзя. Если сайта в списке нет, ничего не выбирайте. ' + ghWrite);
   add(card, 'button', 'Подключить выбранный').onclick = ghChoose;
   if (ghList.whole_account) {
     add(card, 'p', 'Вы открыли приложению все репозитории аккаунта, а нужен только репозиторий сайта. Лишние можно ' +
       'закрыть: «Configure», затем «Only select repositories».');
     ghApp(card, github, 'Открыть приложение на GitHub');
   }
   const other = fold(card, 'Нужного репозитория здесь нет');
   if (ghList.more) add(other, 'p', 'Показаны не все. Оставьте приложению на GitHub только репозиторий сайта.');
   ghForm(other, [ghInstall, ghReady]);
 };
 let ghCard = null;
 function githubCard(cards, github) {
   const card = document.createElement('section'); card.className = 'card'; ghCard = card;
   cards.append(card);
   add(card, 'h2', 'Сайт на GitHub');
   const {status, reason} = github, done = {open: 0, connected: 0, off: false};
   if (status !== 'choosing') { ghList = null; ghPicked = ''; }
   if (status === 'connected') {
     add(card, 'p', labels.connected, 'status');
     add(card, 'p', github.ready && github.merge ? 'Новые статьи будут выходить на сайте сами.'
       : github.ready ? 'Новые статьи будут приходить запросами на GitHub. На сайте статья появится, когда запрос ' +
         'примет тот, кто ведет репозиторий.'
       : 'Осталось проверить, как статьи встанут на ваш сайт. Это сделает тот, кто прислал ссылку, или команда ' +
         'Echo AI. До этого в репозиторий ничего не добавляем.');
     if (!github.app) {
       add(card, 'p', 'Доступ дали ключом, а не через приложение. Отозвать его можно в любой момент: удалите ключ в ' +
         'настройках GitHub или напишите тому, кто прислал ссылку.', 'muted');
       return {...done, connected: 1};
     }
     add(card, 'p', 'Отозвать доступ можно в любой момент: на GitHub откройте приложение Echo AI, «Configure».',
       'muted');
     ghApp(card, github, 'Открыть приложение на GitHub');
     return {...done, connected: 1};
   }
   if (status === 'off') {
     add(card, 'p', labels.off, 'status');
     add(card, 'p', ghTexts.disconnected);
     return {...done, off: true};
   }
   if (status === 'requested') {
     add(card, 'p', 'Ждем владельца организации', 'status');
     add(card, 'p', 'Репозиторий принадлежит организации, и приложение в ней разрешает ее владелец. GitHub отправил ' +
       'ему заявку. Когда он одобрит ее, откройте эту ссылку и нажмите «Владелец одобрил, продолжить».');
     ghForm(card, [['Владелец одобрил, продолжить', 'authorize'], ['Отправить заявку еще раз', 'install']]);
     ghSkip(card);
     return done; // что делать потом, говорит и общая строка внизу (approval)
   }
   const failed = status === 'failed' || status === 'lost' || (status === 'waiting' && reason === 'expired');
   if (labels[status]) add(card, 'p', labels[status], 'status');
   if (status === 'waiting') add(card, 'p', reason === 'expired'
     ? 'Подключение не закончили: на вход есть 10 минут. Начните еще раз, ссылка действует.'
     : 'Подключение начато, но не закончено. Репозиторий на GitHub уже отметили? Нажмите «Приложение уже ' +
       'установлено». Если нет, начните еще раз.');
   else if (reason) add(card, 'p', ghText(reason));
   if (status === 'choosing') ghChoice(card, github);
   else {
     if (!failed) add(card, 'p', github.main ? 'Чтобы новые статьи сами появлялись на сайте, нужен доступ к его ' +
       'файлам на GitHub.' : 'Файлы вашего сайта лежат на GitHub? Тогда новые статьи смогут появляться на нем сами. ' +
       'Не знаете, что это, пропустите шаг или перешлите ссылку тому, кто делал сайт.');
     // только спрашиваем: у кого сайт не на GitHub, тот видит вопрос и «Пропустить», а не условия
     const asks = !github.main && ['pending', 'skipped'].includes(status);
     const place = asks ? fold(card, 'Да, сайт лежит на GitHub') : card;
     add(place, 'p', 'Подключает тот, кто ведет сайт и входит в GitHub. Если это не вы, перешлите ему эту ссылку ' +
       'кнопкой внизу. Входить в Echo AI не нужно.');
     const ready = ['no_repo', 'app_repo_removed', 'app_suspended', 'not_this_site', 'pulls_unreadable', 'forbidden',
       'installed'];
     ghForm(place, ready.includes(reason) ? [ghReady, ghInstall] : [ghInstall, ghReady]);
   }
   if (status !== 'skipped') ghSkip(card);
   return {...done, open: github.main && status !== 'skipped' ? 1 : 0};
 }
"""


def script() -> str:
    """Скрипт карточки с текстом согласия нынешней версии. `</` в данных не закроет тег script."""
    consent = json.dumps({"version": LINK_CONSENT_VERSION, "risks": access_github.CONSENT_RISKS,
                          "label": access_github.CONSENT_LABEL}, ensure_ascii=False).replace("</", "<\\/")
    return SCRIPT.replace("GHCONSENT", consent)
