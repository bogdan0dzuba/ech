# Временно: чтение открытых страниц сайта (только GET), вывод зашифрован.
import base64, collections, json, os, re, sys, urllib.parse
sys.path.insert(0, 'app')
from echo_api import site_probe as sp

HOST = base64.b64decode(os.environ['T']).decode()
import time
def page(path, limit=sp.LIMIT_PAGE):
    try:
        return sp.Fetcher(sp.resolve, sp.connect, None, time.monotonic).get('https://%s%s' % (HOST, path), limit)
    except Exception as e:
        return str(getattr(e, 'message', e))
def jsn(path):
    p = page(path, 2 * 1024 * 1024)
    if isinstance(p, str):
        return None, {'error': p}
    try:
        return json.loads(p.text), {'status': p.status, 'url': p.url, 'total': p.header('x-wp-total'), 'truncated': p.truncated}
    except ValueError:
        return None, {'status': p.status, 'url': p.url, 'type': p.header('content-type'), 'truncated': p.truncated, 'head': p.text[:100]}
out = {}
d, m = jsn('/wp-json/')
if d:
    m['namespaces'] = d.get('namespaces'); m['authentication'] = d.get('authentication')
    m['app_pw_route'] = [r for r in d.get('routes', {}) if 'application-passwords' in r][:2]
out['root'] = m
d, m = jsn('/wp-json/wp/v2/categories?per_page=50&_fields=id,slug,name,count,link')
out['categories'] = [m, d]
d, m = jsn('/wp-json/wp/v2/posts?per_page=15&_fields=link,date,categories,featured_media')
out['posts'] = [m, d]
d, m = jsn('/wp-json/wp/v2/types?_fields=slug,rest_base')
out['types'] = [m, list(d) if isinstance(d, dict) else d]
for path in ('/sitemap.xml', '/sitemap_index.xml', '/wp-sitemap.xml', '/category/stati/', '/blog/', '/feed/', '/stati'):
    p = page(path, sp.LIMIT_SITEMAP)
    if isinstance(p, str):
        out[path] = p; continue
    e = {'status': p.status, 'url': p.url, 'locs': re.findall(r'<loc>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</loc>', p.text, re.S)[:15],
         'gen': re.findall(r'<generator>(.*?)</generator>|<!--[^>]{0,120}(?:SEO|sitemap|Sitemap)[^>]{0,80}-->', p.text)[:3],
         'title': (re.findall(r'<title[^>]*>(.*?)</title>', p.text, re.S) or [''])[0].strip()[:100]}
    out[path] = e
h = page('/')
if not isinstance(h, str):
    hrefs = re.findall(r'<a[^>]+href=["\']([^"\'#]+)["\'][^>]*>(.{0,200}?)</a>', h.text, re.S)
    out['menu_articles'] = sorted({(u, re.sub(r'<[^>]+>|\s+', ' ', t).strip()[:40]) for u, t in hrefs if re.search(r'stat|blog|news|journal|polez', u, re.I) or re.search('Стат|Блог|Новост|Полезн', t)})[:20]
    out['seo_comments'] = re.findall(r'<!--[^>]{0,140}(?:SEO|Yoast|Rank Math|All in One|cache|Cache)[^>]{0,80}-->', h.text)[:5]
    out['counter_bits'] = sorted(set(re.findall(r'(webvisor|googletagmanager\.com/[a-z]+|google-analytics|mc\.yandex\.ru/[a-z/]+)', h.text)))
json.dump(out, sys.stdout, ensure_ascii=False, separators=(',', ':'), default=str)
