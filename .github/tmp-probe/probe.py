# Временная проверка сайта клиента: только чтение (GET), ответ уходит в зашифрованный файл.
import gzip, json, re, socket, sys, time, urllib.request, urllib.error, http.client, ssl
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
SITE = 'https://lida-ai.ru'
UA = 'lida-seo-recon/1.0 (EchoAI, read-only)'
class NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None
op = urllib.request.build_opener(NoRedir)
def get(u, h=None):
    r = urllib.request.Request(u, headers={'User-Agent': UA, 'Accept-Encoding': 'gzip', **(h or {})})
    t = time.time()
    try:
        x = op.open(r, timeout=30); b = x.read(); s = x.status; hd = dict((k.lower(), v) for k, v in x.headers.items())
    except urllib.error.HTTPError as e:
        b = e.read(); s = e.code; hd = dict((k.lower(), v) for k, v in e.headers.items())
    except Exception as e:
        return {'url': u, 'err': repr(e)[:200], 't': round(time.time() - t, 3)}, b''
    raw = len(b)
    if hd.get('content-encoding') == 'gzip': b = gzip.decompress(b)
    return {'url': u, 's': s, 'h': hd, 'raw': raw, 'len': len(b), 't': round(time.time() - t, 3)}, b
class P(HTMLParser):
    def __init__(s):
        super().__init__(convert_charrefs=True); s.links = []; s.meta = {}; s.canon = []; s.text = []; s.skip = 0; s.zone = []; s.h1 = 0; s.ld = 0; s.title = ''; s.it = False
    def handle_starttag(s, t, a):
        a = dict(a)
        if t in ('script', 'style', 'noscript', 'svg'): s.skip += 1
        if t == 'script' and 'ld+json' in (a.get('type') or ''): s.ld += 1
        if t in ('nav', 'header', 'footer', 'main', 'article', 'aside'): s.zone.append(t)
        if t == 'a' and a.get('href'): s.links.append([a['href'], a.get('rel') or '', '/'.join(s.zone)])
        if t == 'meta' and a.get('name'): s.meta[a['name'].lower()] = a.get('content')
        if t == 'link' and 'canonical' in (a.get('rel') or ''): s.canon.append(a.get('href'))
        if t == 'h1': s.h1 += 1
        if t == 'title': s.it = True
    def handle_endtag(s, t):
        if t in ('script', 'style', 'noscript', 'svg') and s.skip: s.skip -= 1
        if t in s.zone: 
            while s.zone and s.zone.pop() != t: pass
        if t == 'title': s.it = False
    def handle_data(s, d):
        if s.it: s.title += d
        elif not s.skip and d.strip(): s.text.append([('/'.join(s.zone)), d.strip()])
out = {'files': {}, 'pages': {}, 'net': {}}
try: out['net']['addr'] = sorted({(a[0].name, a[4][0]) for a in socket.getaddrinfo('lida-ai.ru', 443)})
except Exception as e: out['net']['addr'] = repr(e)
for p in ['/robots.txt', '/sitemap.xml', '/sitemap-index.xml', '/sitemap-0.xml', '/llms.txt', '/rss.xml', '/blog/rss.xml', '/net-takoj-stranicy-proverka/', '/blog', '/index.html']:
    m, b = get(SITE + p); m['body'] = b.decode('utf-8', 'replace')[:400000]; out['files'][p] = m
for u in ['http://lida-ai.ru/', 'https://www.lida-ai.ru/', 'http://lida-ai.ru/blog/']:
    m, b = get(u); out['files'][u] = m
urls = []
for f in ('/sitemap-0.xml', '/sitemap.xml'):
    for u in re.findall(r'<loc>\s*([^<\s]+)', out['files'][f].get('body', '')):
        if u.endswith('.xml') or u in urls: continue
        urls.append(u)
seen = set(); queue = [SITE + '/', SITE + '/blog/'] + urls; extra = 0
while queue:
    u = queue.pop(0)
    if u in seen or urlsplit(u).hostname != 'lida-ai.ru': continue
    seen.add(u)
    if u not in urls:
        extra += 1
        if extra > 200: continue
    m, b = get(u); time.sleep(0.35)
    if m.get('s') == 200 and 'html' in m['h'].get('content-type', ''):
        p = P(); p.feed(b.decode('utf-8', 'replace'))
        L = []
        for h, r, z in p.links:
            x = urljoin(u, h).split('#')[0].split('?')[0]
            L.append([x, r, z])
            if urlsplit(x).hostname == 'lida-ai.ru' and x not in seen and not re.search(r'\.(png|jpe?g|svg|webp|pdf|xml|txt|css|js|ico|zip|docx?|xlsx?|csv|mp4)$', x): queue.append(x)
        m.update(links=L, meta=p.meta, canon=p.canon, title=p.title, h1=p.h1, ld=p.ld, text=p.text)
    out['pages'][u] = m
lm = out['pages'].get(SITE + '/blog/', {}).get('h', {})
if lm.get('last-modified') or lm.get('etag'):
    h = {}
    if lm.get('last-modified'): h['If-Modified-Since'] = lm['last-modified']
    if lm.get('etag'): h['If-None-Match'] = lm['etag']
    m, _ = get(SITE + '/blog/', h); out['net']['cond'] = m
out['urls'] = urls
json.dump(out, open('out.json', 'w'), ensure_ascii=False)
print('ok', len(out['pages']))
