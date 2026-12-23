# Временно: чтение открытых страниц сайта (только GET), вывод зашифрован.
import base64, collections, json, os, re, sys, urllib.parse
sys.path.insert(0, 'app')
from echo_api import site_probe as sp

HOST = base64.b64decode(os.environ['T']).decode()
out = {'probe': sp.probe('https://%s/' % HOST, discover=True)}

def page(path, limit=sp.LIMIT_PAGE):
    try:
        return sp.Fetcher(sp.resolve, sp.connect, None, __import__('time').monotonic).get(
            path if path.startswith('http') else 'https://%s%s' % (HOST, path), limit)
    except Exception as e:  # noqa
        return str(getattr(e, 'message', e))

def facts(p):
    if isinstance(p, str):
        return {'error': p}
    t = p.text
    meta = sp.parse_meta(t)
    f = {'status': p.status, 'url': p.url, 'bytes': len(t), 'truncated': p.truncated}
    f['headers'] = {h: p.header(h) for h in ('server', 'x-powered-by', 'x-powered-cms', 'content-type', 'last-modified') if p.header(h)}
    f['cookie_names'] = [c.split('=')[0] for c in (p.header('set-cookie') or [])]
    f['title'] = (re.findall(r'<title[^>]*>(.*?)</title>', t, re.S | re.I) or [''])[0].strip()[:160]
    f['h1'] = [re.sub(r'<[^>]+>', ' ', x).strip()[:120] for x in re.findall(r'<h1[^>]*>(.*?)</h1>', t, re.S | re.I)][:3]
    f['meta'] = [(n, c[:120]) for n, c in meta.metas if re.search('generator|verification|robots|viewport', n or '', re.I)]
    src = re.findall(r'(?:src|href)=["\']([^"\']+)["\']', t)
    pref = collections.Counter()
    ext = collections.Counter()
    for s in src:
        u = urllib.parse.urlsplit(s)
        if u.netloc and HOST.replace('www.', '') not in u.netloc:
            ext[u.netloc] += 1
        elif re.search(r'\.(js|css|png|jpe?g|webp|svg|woff2?)$', u.path):
            pref['/'.join(u.path.split('/')[:4])] += 1
    f['asset_prefixes'] = pref.most_common(10)
    f['external_hosts'] = ext.most_common(20)
    f['jsonld_types'] = sorted(set(re.findall(r'"@type"\s*:\s*"([A-Za-z]+)"', t)))
    f['marks'] = sorted(set(m.lower() for m in re.findall(r'(?i)(wp-content|wp-json|/bitrix/|tildacdn|static\.tildacdn|/_astro/|/_next/|__NUXT__|netcat|umi\.|joomla|drupal|modx|/assets/template|ucoz|insales|opencart|flexbe|lpmotor|creatium|taplink|wix\.com)', t)))
    f['gtm'] = sorted(set(re.findall(r'GTM-[A-Z0-9]{4,}', t)))
    f['gtag'] = sorted(set(re.findall(r'\b(?:G|UA)-[A-Z0-9-]{6,}', t)))
    f['metrika_ids'] = sp.find_counters(t, p.truncated)
    f['forms'] = len(re.findall(r'<form\b', t, re.I))
    f['dates'] = re.findall(r'"date(?:Published|Modified)"\s*:\s*"([^"]+)"', t)[:4]
    f['links'] = None
    return f

home = page('/')
out['home'] = facts(home)
stati = page('/stati/')
out['stati'] = facts(stati)
links = []
if not isinstance(stati, str):
    for h in re.findall(r'<a[^>]+href=["\']([^"\'#]+)["\']', stati.text):
        u = urllib.parse.urlsplit(urllib.parse.urljoin(stati.url, h))
        if u.path.startswith('/stati/') and u.path.rstrip('/') != '/stati':
            x = u.path + ('?' + u.query if u.query else '')
            if x not in links:
                links.append(x)
out['stati_links'] = {'count': len(links), 'sample': links[:15], 'paging': [x for x in links if re.search(r'page|PAGEN', x, re.I)][:5]}
arts = [x for x in links if not re.search(r'page|PAGEN', x, re.I)]
out['articles'] = [dict(facts(page(x)), path=x) for x in arts[:2]]

r = page('/robots.txt', sp.LIMIT_ROBOTS)
out['robots_txt'] = r if isinstance(r, str) else {'status': r.status, 'text': r.text[:1200]}
seen, queue, urls = set(), ['/sitemap.xml'], []
if not isinstance(r, str):
    queue += re.findall(r'(?im)^sitemap:\s*(\S+)', r.text)
while queue and len(seen) < 8:
    s = queue.pop(0)
    if s in seen:
        continue
    seen.add(s)
    p = page(s, sp.LIMIT_SITEMAP)
    if isinstance(p, str) or p.status >= 400:
        out.setdefault('sitemap_errors', []).append([s, p if isinstance(p, str) else p.status])
        continue
    for block in re.findall(r'<(?:url|sitemap)>(.*?)</(?:url|sitemap)>', p.text, re.S):
        loc = re.search(r'<loc>\s*(.*?)\s*</loc>', block, re.S)
        mod = re.search(r'<lastmod>\s*(.*?)\s*</lastmod>', block, re.S)
        if not loc:
            continue
        if loc.group(1).endswith('.xml'):
            queue.append(loc.group(1))
        else:
            urls.append((urllib.parse.urlsplit(loc.group(1)).path, mod.group(1)[:10] if mod else ''))
sec = collections.Counter('/' + u.split('/')[1] for u, _ in urls)
st = [(u, m) for u, m in urls if u.startswith('/stati')]
out['sitemap_urls'] = {'files': sorted(seen), 'total': len(urls), 'sections': sec.most_common(12), 'stati': len(st),
                       'stati_newest': sorted((m for _, m in st), reverse=True)[:5], 'stati_sample': [u for u, _ in st][:8]}
json.dump(out, sys.stdout, ensure_ascii=False, separators=(',', ':'), default=str)
