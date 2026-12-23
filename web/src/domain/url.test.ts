// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkSiteUrl, webmasterHostName } from './url';

describe('checkSiteUrl', () => {
  it.each(['company.ru', 'https://company.ru/', 'http://www.company.ru/uslugi', 'сайт.рф', 'xn--80aswg.xn--p1ai', 'Shop.Example.com.', 'my-site.ru', 'мой-сайт.рф'])('accepts %s', (v) => {
    expect(checkSiteUrl(v).ok).toBe(true);
  });
  it('normalizes', () => {
    const r = checkSiteUrl('  Company.RU/ ');
    expect(r.ok && r.url).toBe('https://company.ru');
  });
  it.each([
    ['', 'empty'],
    ['localhost', 'internal'],
    ['http://localhost:3000', 'port'],
    ['127.0.0.1', 'internal'],
    ['10.0.0.5', 'internal'],
    ['192.168.1.1', 'internal'],
    ['172.20.1.1', 'internal'],
    ['169.254.169.254', 'internal'],
    ['100.64.0.1', 'internal'],
    ['0x7f000001', 'internal'],
    ['2130706433', 'internal'],
    ['[::1]', 'ip'],
    ['8.8.8.8', 'ip'],
    ['printer.local', 'internal'],
    ['db.internal', 'internal'],
    ['ftp://company.ru', 'scheme'],
    ['javascript:alert(1)', 'scheme'],
    ['https://user:pass@company.ru', 'credentials'],
    ['company', 'format'],
    ['comp any.ru', 'format'],
    ['-bad.ru', 'format'],
    ['bad-.ru', 'format'],
  ])('rejects %s as %s', (v, reason) => {
    const r = checkSiteUrl(v);
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.reason).toBe(reason);
  });
});


describe('webmasterHostName: адрес сайта Вебмастера для клиента', () => {
  it('читает идентификатор Яндекса', () => {
    expect(webmasterHostName('https:lida-ai.ru:443')).toBe('lida-ai.ru');
    expect(webmasterHostName('https:WWW.Example.ru:443')).toBe('www.example.ru');
    expect(webmasterHostName('http:example.ru:80')).toBe('http://example.ru');
    expect(webmasterHostName('https:example.ru:8443')).toBe('example.ru:8443');
  });
  it('нечитаемое или пустое не выдумывает', () => {
    for (const bad of [null, undefined, '', 'example.ru', 'ftp:example.ru:21', 'https:example.ru', 'https::443', 'https:example.ru:0', 'https:example.ru:99999']) {
      expect(webmasterHostName(bad as string | null | undefined)).toBeNull();
    }
  });
});
