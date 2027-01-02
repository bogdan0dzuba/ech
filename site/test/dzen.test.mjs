import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { DZEN_ITEMS, clientDzen, dzenFeed, dzenFile, dzenHtml, withoutPitch } from '../lib/dzen.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const post = (extra = {}) => ({
  slug: 'primer', title: 'Аудит & проверка', description: 'Кратко < 160', date: '2026-12-29', body: 'Текст статьи.',
  image: { path: '/blog/primer/cover.png?v=12345678' }, scene: '/blog/primer/scene.png', ...extra,
});

test('лента: адрес, постоянный guid, дата по Москве, обложка, статья закрыта от поиска, черновиком не помечена', () => {
  const xml = dzenFeed([post()]);
  assert.match(xml, /<title>Аудит &amp; проверка<\/title>/);
  assert.match(xml, /<link>https:\/\/echo-ai\.tech\/blog\/primer\/<\/link>/);
  assert.match(xml, /<guid isPermaLink="true">https:\/\/echo-ai\.tech\/blog\/primer\/<\/guid>/);
  assert.match(xml, /<pubDate>Tue, 29 Dec 2026 00:00:00 \+0300<\/pubDate>/);
  assert.match(xml, /<enclosure url="https:\/\/echo-ai\.tech\/blog\/primer\/cover\.png" type="image\/png"\/>/);
  assert.match(xml, /<!\[CDATA\[<figure><img src="https:\/\/echo-ai\.tech\/blog\/primer\/scene\.png"><\/figure>/);
  assert.match(xml, /<category>format-article<\/category>\n<category>noindex<\/category>/);
  assert.ok(!xml.includes('native-draft'), 'черновик ждал бы человека в Студии');
  assert.match(xml, /utm_source=dzen&amp;utm_medium=social&amp;utm_campaign=echo/);
});

test('лента: статья без картинки ждет, предел числа статей, конец CDATA и управляющие знаки в тексте', () => {
  assert.ok(!dzenFeed([post({ image: undefined, scene: undefined })]).includes('<item>'));
  assert.equal(dzenFeed(Array.from({ length: DZEN_ITEMS + 5 }, (_, i) => post({ slug: `s-${i}` }))).split('<item>').length - 1, DZEN_ITEMS);
  const xml = dzenFeed([post({ body: 'a ]]> b \u0007c' })]);
  assert.ok(!xml.includes('\u0007'));
  assert.equal(xml.split('<![CDATA[').length, xml.split(']]>').length, 'каждый CDATA закрыт один раз');
});

test('подписи клиента: подпись сайта из файла статьи в Дзен не идет, у Дзена своя перед источником', () => {
  const xml = dzenFeed([post({ body: 'Текст.\n\n***\n\nСередина.\n\n***\n\nЗакажите замер на [kuhni.ru](https://kuhni.ru)\n', feedCall: '<p>Больше советов</p>' })]);
  assert.ok(!xml.includes('Закажите замер'));
  assert.match(xml, /Середина[\s\S]*<p>Больше советов<\/p><p>Источник/);
  assert.match(dzenFeed([post({ body: 'Раз.\n\n***\n\nДва.\n\nТри.' })]), /Два[\s\S]*Три/, 'черта в середине статьи не подпись');
});

test('таблица становится списком, подписи столбцов остаются', () => {
  assert.equal(dzenHtml('| Задача | Срок | Кто |\n|---|---|---|\n| Аудит | день | вы |\n| Что дальше? | | мы |').trim(),
    '<ul><li><b>Аудит</b>. Срок: день; Кто: вы</li><li><b>Что дальше?</b> Кто: мы</li></ul>');
  assert.equal(dzenHtml('| Слово | Значение |\n|---|---|\n| **SEO** | поиск |').trim(), '<ul><li><b>SEO</b>: поиск</li></ul>');
  assert.equal(dzenHtml('| Критерий | Вопрос | Фирма А | Фирма Б |\n|---|---|---|---|\n| Опыт | Есть кейс? | | |').trim(),
    '<ul><li><b>Опыт</b>: Есть кейс?</li></ul>\n<p>Заполните сами: Фирма А, Фирма Б.</p>');
});

test('списки: абзацы и код пункта не слипаются, вложенный список на месте, пустых тегов нет', () => {
  assert.match(dzenHtml('1. Откройте отчет.\n\n   Выберите период.'), /<li>Откройте отчет\. Выберите период\.<\/li>/);
  assert.match(dzenHtml('- файл\n\n  ```\n  User-agent: *\n  Disallow: /\n  ```'), /User-agent: \* Disallow: \//);
  const nested = dzenHtml('- Пункт. Закажите аудит Echo AI.\n  - вложенный');
  assert.match(nested, /<li>Пункт\.<ul>\n<li>вложенный<\/li>/);
  assert.equal(dzenHtml('## Раздел\n\n- Закажите аудит Echo AI.\n\n> Закажите аудит Echo AI.\n\n| a | b |\n|---|---|').trim(), '');
});

test('картинка в абзаце, ячейке и пункте; длинный ряд картинок не вешает сборку', () => {
  assert.equal(dzenHtml('до ![к](/a.png) после').trim(),
    '<p>до после</p>\n<figure><img src="https://echo-ai.tech/a.png"><figcaption>к</figcaption></figure>');
  assert.equal(dzenHtml('- ![к](/a.png)').trim(), '<ul>\n<li>к</li>\n</ul>');
  const start = Date.now();
  dzenHtml(`${'![a](/a.png) '.repeat(3000)}x`);
  assert.ok(Date.now() - start < 3000);
});

test('только теги, которые Дзен показывает; ссылки полные, якорь и сырой HTML остаются текстом', () => {
  const h = dzenHtml('## Раздел\n\n**жир** *курсив* `код` [сайт](/kontakty/) [ниже](#nizhe) [плохо](javascript:alert) <script>x</script>\n\n'
    + '![схема](/a.png)\n\n---\n\n- один\n- два\n  - внутри\n\n```\nстрока\n```\n\n> цитата\n\n##### Мелкий\n\nконец');
  const tags = new Set([...h.matchAll(/<\/?([a-z0-9]+)/g)].map((m) => m[1]));
  for (const t of tags) assert.ok(['p', 'a', 'b', 'i', 'u', 's', 'h1', 'h2', 'h3', 'h4', 'blockquote', 'ul', 'ol', 'li', 'img', 'figure', 'figcaption'].includes(t), t);
  assert.match(h, /<a href="https:\/\/echo-ai\.tech\/kontakty\/">сайт<\/a> ниже плохо/);
  assert.match(h, /\n<figure><img src="https:\/\/echo-ai\.tech\/a\.png"><figcaption>схема<\/figcaption><\/figure>\n/);
  assert.match(h, /<h4>Мелкий<\/h4>/);
});

test('приглашение к себе в Дзен не идет, совет и рассказ об услуге остаются (решение 1875, п. 4)', () => {
  const call = 'Закажите [бесплатный аудит](https://echo-ai.tech/#audit).';
  assert.equal(dzenHtml(`Польза.\n\n${call}`).trim(), '<p>Польза.</p>');
  assert.equal(dzenHtml(`Аудит входит в услуги Echo AI. ${call}`).trim(), '<p>Аудит входит в услуги Echo AI.</p>');
  assert.equal(dzenHtml('Подключите Echo AI. Сервис подберет темы.').trim(), '', 'остаток без первого предложения непонятен');
  assert.equal(dzenHtml(`## Как\n\nТекст.\n\n## Проверьте сайт\n\n${call}`).trim(), '<h2>Как</h2>\n<p>Текст.</p>');
  assert.equal(dzenHtml('## Раздел\n\n### Подраздел\n\nТекст.').match(/<h\d>/g).length, 2);
  for (const text of ['Первую проверку можно [заказать без оплаты](/#audit).', '## Закажите аудит у Echo AI', '| Шаг | Что |\n|---|---|\n| 1 | Закажите аудит Echo AI |',
    'Свяжитесь с Echo AI.', 'Напишите нам.', 'Скидка в Echo AI до пятницы.']) assert.equal(dzenHtml(text).trim(), '', text);
  for (const link of ['https://echo-ai.tech/blog/tseli/', '/blog/tseli/', 'https://echo-ai.tech/podklyuchenie/drugoy/']) {
    const p = dzenHtml(`Начните с целей: порядок в [статье](${link}). Затем сверьте отчет.`);
    assert.match(p, /^<p>Начните с целей.*сверьте отчет\.<\/p>\n$/s, link);
    assert.equal(dzenHtml(`1. Получите доступ, шаги в [инструкции](${link}).\n2. Поставьте цель.`).split('<li>').length, 3, link);
  }
  for (const text of ['Оставьте заявку [на сайте](https://echo-ai.tech/kontakty/).', 'Оставьте заявку [на сайте](/).', 'Закажите аудит у [Echo AI](https://echo-ai.tech/).',
    'Закажите [продвижение автосервиса](https://echo-ai.tech/prodvizhenie-avtoservisa/).', 'Оставьте заявку на [странице для клиник](/prodvizhenie-sayta-kliniki/).',
    'Закажите [аудит](http://www.echo-ai.tech/).', 'Сообщите, где расположен блог, и уточните порядок на echo-ai.tech.',
    'Следующий шаг: запросите бесплатный аудит на [главной странице Echo AI](https://echo-ai.tech/).', 'Доверьте статьи Echo AI.', 'Поручите аудит Echo AI.',
    'Проверка [здесь](/?utm=1#audit).', 'Звоните: +7 900 000-00-00.']) assert.equal(dzenHtml(text).trim(), '', text);
  assert.equal(withoutPitch('Польза. <b>Важно. Закажите аудит Echo AI.</b> Еще.'), '', 'незакрытое выделение в ленту не идет');
  const advice = 'Позвоните в банк 8 (800) 000-00-00. Закажите выгрузку журнала у хостинга. Запросите у подрядчика отчет. Поручите правку программисту. Напишите владельцу сайта. В вашем отчете начните с заявок. Удалите страницы со старыми скидками. Замените «обратитесь к нам» на предмет работы.';
  assert.equal(dzenHtml(advice).trim(), `<p>${advice}</p>`);
});

test('сбой ленты не останавливает сборку: пустой текст и предупреждение', () => {
  assert.equal(dzenFile([post()], () => { throw new Error('поломка'); }), '');
  assert.match(dzenFile([post()]), /<item>/);
  assert.match(readFileSync(join(root, 'build.mjs'), 'utf8'), /dzenFile\(posts\.filter/);
  assert.match(dzenFeed([post({ scene: undefined })]), /<figure><img src="https:\/\/echo-ai\.tech\/blog\/primer\/cover\.png">/);
});

test('страницы услуг и отраслей на сайте есть, а в ленте Дзена их нет', () => {
  const src = join(root, 'test', 'fixtures', 'blog');
  const text = readFileSync(join(src, '01-primer-stati.md'), 'utf8');
  const blog = mkdtempSync(join(tmpdir(), 'echo-blog-'));
  const page = (slug, field) => writeFileSync(join(blog, `${slug}.md`), text.replace(/^slug:.*\n/m, '').replace(/^---\n/, `---\nslug: ${slug}\n${field}`));
  page('statya', '');
  page('usluga', 'service: true\n');
  page('otrasl', 'segment: "Клиники"\n');
  const out = mkdtempSync(join(tmpdir(), 'echo-dzen-'));
  execFileSync('node', [join(root, 'build.mjs')], { env: { PATH: process.env.PATH, SITE_OUT: out, BUILD_DATE: '2026-12-08', BLOG_DIR: blog, UPDATES_DIR: join(root, 'test', 'fixtures', 'updates') } });
  for (const slug of ['statya', 'usluga', 'otrasl']) assert.ok(existsSync(join(out, 'blog', slug, 'index.html')), slug);
  assert.deepEqual([...readFileSync(join(out, 'dzen.xml'), 'utf8').matchAll(/<link>[^<]*\/blog\/([a-z]+)\/<\/link>/g)].map((m) => m[1]), ['statya']);
});

test('сборка кладет dzen.xml рядом с картой сайта; закрытый от поиска сайт ленту не отдает', () => {
  const build = (env) => {
    const out = mkdtempSync(join(tmpdir(), 'echo-dzen-'));
    execFileSync('node', [join(root, 'build.mjs')], { env: { PATH: process.env.PATH, SITE_OUT: out, BUILD_DATE: '2026-12-08',
      BLOG_DIR: join(root, 'test', 'fixtures', 'blog'), UPDATES_DIR: join(root, 'test', 'fixtures', 'updates'), ...env } });
    return out;
  };
  const xml = readFileSync(join(build(), 'dzen.xml'), 'utf8');
  assert.match(xml, /blog\/primer-stati\/<\/link>/);
  assert.ok(!xml.includes('chernovik'));
  for (const [, path] of xml.matchAll(/(?:url|img src)="https:\/\/echo-ai\.tech(\/blog\/[^"]+\.png)"/g)) assert.ok(existsSync(join(build(), path)), path);
  assert.ok(!existsSync(join(build({ SITE_INDEX: '0' }), 'dzen.xml')));
});

// ---------- лента блога клиента ----------
const CLIENT = clientDzen({ name: 'ООО «Кухни Ромашка»', host: 'blog.kuhni-test.ru', siteUrl: 'https://kuhni-test.ru', description: '' });

test('лента клиента: адреса на его поддомене, имя клиента, нашего имени и домена нет', () => {
  const xml = dzenFeed([post({ body: 'Смотрите [другую статью](/drugaya/).', image: { path: '/primer/cover.png?v=1' }, scene: '/primer/scene.png' })], CLIENT);
  assert.match(xml, /<link>https:\/\/blog\.kuhni-test\.ru\/primer\/<\/link>/);
  assert.match(xml, /<enclosure url="https:\/\/blog\.kuhni-test\.ru\/primer\/cover\.png"/);
  assert.match(xml, /<a href="https:\/\/blog\.kuhni-test\.ru\/drugaya\/">/);
  assert.match(xml, /<title>Блог ООО «Кухни Ромашка»<\/title>/);
  assert.doesNotMatch(xml, /echo-ai|Echo AI/i);
});

test('общие примеры с лентой в репозитории сайта: оба отбора дают один текст', () => {
  const { site, cases } = JSON.parse(readFileSync(join(root, 'test', 'dzen-cases.json'), 'utf8'));
  const me = clientDzen({ ...site, description: '' });
  for (const { md, dzen } of cases) assert.equal(dzenHtml(md, me), dzen, md);
});

test('лента клиента: призыв к клиенту уходит, рассказ о нем, совет и чужое имя остаются', () => {
  for (const call of ['Закажите замер в «Кухнях Ромашке».', 'Обратитесь в Кухни Ромашка сегодня.', 'Оставьте заявку [на сайте](https://kuhni-test.ru/zamer/).',
    'Оставьте заявку [тут](https://www.kuhni-test.ru).', 'Позвоните нам.', 'Напишите [сюда](https://msk.kuhni-test.ru/kontakty).',
    'Купите кухню у нас со скидкой 20%.', 'Мы дарим скидку 10% до конца месяца.', 'Приезжайте к нам в салон.', 'Скидка для наших гостей.', 'Забронируйте замер: 8-900-000-00-00.', 'Запишитесь по телефону +7 (900) 000–00–00.', 'Запишитесь: 8 900 000.00.00.', 'Запишитесь по телефону +7 (900) 000-00-00.']) {
    assert.equal(dzenHtml(`Польза.\n\n${call}`, CLIENT).trim(), '<p>Польза.</p>', call);
  }
  for (const text of ['Кухни Ромашка делает фасады с 2010 года.', 'Закажите замер у двух компаний.', 'Закажите аудит у Echo AI.',
    'Купите рулетку длиной 5 метров.', 'Нашли скидку? Проверьте срок.', 'Нашёл скидку? Проверьте срок.', 'Приёмы продавцов: скидка бывает мнимой.', 'Выбирайте дом за 7 500 000 - 8 500 000 рублей.', 'Выбирайте дом до 8 000 000 рублей.', 'Спросите о скидке у продавца.', 'У нас в стране нормы другие.', 'Мы советуем: начните с замера.',
    'Начните с [размеров](https://blog.kuhni-test.ru/razmery/).', 'Начните с [размеров](https://kuhni-test.ru/blog/razmery/).',
    'Напишите [в реестр](https://kuhni-test.ru.example.com/).']) {
    assert.notEqual(dzenHtml(text, CLIENT).trim(), '', text);
  }
});

test('лента: заголовок не нарисовать на обложке, статья идет с картинкой без заголовка', () => {
  const xml = dzenFeed([post({ title: 'Кухня 10 м²', image: undefined })]);
  assert.match(xml, /<enclosure url="https:\/\/echo-ai\.tech\/blog\/primer\/scene\.png" type="image\/png"\/>/);
});

test('лента клиента: знаки имени и описания не ломают разметку, картинки и ссылки на его домене в списках и таблицах', () => {
  const me = clientDzen({ name: 'Дом & <Сад>', host: 'blog.sad-test.ru', siteUrl: 'https://sad-test.ru', description: 'О <b> & саде' });
  const xml = dzenFeed([post({ body: '- [пункт](/a/)\n\n| а | б |\n|---|---|\n| в | [г](/b/) |\n\n![подпись](/c.png)' })], me);
  assert.match(xml, /<title>Блог Дом &amp; &lt;Сад&gt;<\/title>/);
  assert.match(xml, /<description>О &lt;b&gt; &amp; саде<\/description>/);
  for (const path of ['a/', 'b/', 'c.png']) assert.ok(xml.includes(`"https://blog.sad-test.ru/${path}"`), path);
  assert.match(xml, /блог Дом &amp; &lt;Сад&gt;<\/a>/);
});

test('лента клиента: призыв узнается по имени со знаком &, с «ё», уточнением через запятую и в падеже, похожие слова не мешают', () => {
  const kept = (name, text) => dzenHtml(text, clientDzen({ name, host: 'blog.t-test.ru', siteUrl: 'https://t-test.ru', description: '' })).trim() !== '';
  for (const [name, text] of [['H&M', 'Закажите замер у H&M.'], ['Тёплый Дом', 'Закажите замер в Тёплом Доме.'], ['Тёплый Дом', 'Закажите замер в Теплом доме.'],
    ['Кухни Ромашка, студия', 'Закажите замер в Кухнях Ромашке.'], ['Северная верфь', 'Обратитесь в «Северную верфь».']]) assert.ok(!kept(name, text), text);
  for (const [name, text] of [['Мария', 'Закажите до 5 марта.'], ['Линия', 'Закажите линзы.'], ['Окна', 'Начните с [замера](https://t-test.ru/blog).']]) assert.ok(kept(name, text), text);
});

test('лента клиента: имя из одной-двух букв, со знаками и на латинице, домен на кириллице', () => {
  const of = (name, siteUrl = 'https://site-test.ru') => clientDzen({ name, host: 'blog.site-test.ru', siteUrl, description: '' });
  assert.notEqual(dzenHtml('Закажите шкаф у мастера.', of('ИП Я')).trim(), '');
  assert.equal(dzenHtml('Закажите окна в A+B (Окна).', of('A+B (Окна)')).trim(), '');
  assert.equal(dzenHtml('Попробуйте Fit-Lab сегодня.', of('Fit Lab')).trim(), '');
  const idn = of('Дом', new URL('https://окна.рф').origin);
  assert.equal(dzenHtml('Оставьте заявку [тут](https://окна.рф/).', idn).trim(), '');
  assert.equal(dzenHtml('Оставьте заявку [тут](https://xn--80atjc.xn--p1ai/).', idn).trim(), '');
});
