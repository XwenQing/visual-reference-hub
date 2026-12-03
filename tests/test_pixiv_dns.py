"""Pixiv fake-IP compatibility must retain the downloader's network boundary."""
import io
import socket

import httpx
from PIL import Image
import pytest

import app
from collectors import Candidate


HOST = 'i.pximg.net'
URL = 'https://i.pximg.net/img-original/img/2026/01/01/00/00/00/12345_p0.png'
PROXY = 'http://127.0.0.1:7897'


@pytest.fixture(autouse=True)
def clear_dns_cache():
    cache = app._cached_cdn_public_dns
    cache.cache_clear()
    yield
    cache.cache_clear()


def addresses(monkeypatch, ips):
    monkeypatch.setattr(app.socket, 'getaddrinfo', lambda *a, **k: [
        (socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in ips])


def proxy(monkeypatch, value=PROXY, bypass=False):
    monkeypatch.setattr(app.urllib.request, 'getproxies', lambda: {'https': value})
    monkeypatch.setattr(app.urllib.request, 'proxy_bypass', lambda host: bypass)


def dns_transport(monkeypatch, *, answer='210.140.92.140', wrong_question=False, image=None):
    requests, clients = [], []
    original = httpx.Client
    def respond(request):
        requests.append(request)
        if request.url.host != 'cloudflare-dns.com':
            assert image is not None and request.url.host == HOST
            assert request.headers['referer'] == 'https://www.pixiv.net/artworks/12345'
            assert 'cookie' not in request.headers
            return httpx.Response(200, content=image)
        qtype = 1 if request.url.params['type'] == 'A' else 28
        host = request.url.params['name']
        return httpx.Response(200, json={'Status': 0,
            'Question': [{'name': 'evil.test' if wrong_question else host, 'type': qtype}],
            'Answer': [{'name': host, 'type': 1, 'data': answer}] if qtype == 1 else []})
    def client(**kwargs):
        clients.append(kwargs)
        return original(transport=httpx.MockTransport(respond), trust_env=False)
    monkeypatch.setattr(app.httpx, 'Client', client)
    return requests, clients, original


def test_fixed_pixiv_fake_ip_requires_verified_proxy_and_caches_dns(monkeypatch):
    addresses(monkeypatch, ['198.18.0.60']); proxy(monkeypatch)
    requests, clients, _ = dns_transport(monkeypatch)
    assert app.check_public_url(URL) == PROXY
    assert app.check_public_url(URL) == PROXY
    assert len(requests) == 2 and clients[0]['proxy'] == PROXY
    assert all(request.url.params['name'] == HOST for request in requests)
    proxy(monkeypatch, '')
    with pytest.raises(ValueError):
        app.check_public_url(URL)
    assert len(requests) == 2


@pytest.mark.parametrize('ip', ['127.0.0.1', '192.168.1.3', '169.254.169.254', '10.0.0.3', '::1', 'fc00::1', '2001::caa0:80ee'])
def test_pixiv_other_private_addresses_still_fail(monkeypatch, ip):
    addresses(monkeypatch, ['198.18.0.60', ip]); proxy(monkeypatch)
    monkeypatch.setattr(app.httpx, 'Client', lambda **k: pytest.fail('unsafe DNS fallback'))
    with pytest.raises(ValueError):
        app.check_public_url(URL)


@pytest.mark.parametrize('url', ['http://i.pximg.net/image.png', 'https://evil.test/image.png', 'https://i.pximg.net.evil.test/image.png'])
def test_pixiv_fake_ip_fallback_is_https_and_fixed_host_only(monkeypatch, url):
    addresses(monkeypatch, ['198.18.0.60']); proxy(monkeypatch)
    monkeypatch.setattr(app.httpx, 'Client', lambda **k: pytest.fail('wrong-host DNS fallback'))
    with pytest.raises(ValueError):
        app.check_public_url(url)


@pytest.mark.parametrize('value,bypass', [('', False), ('http://remote-proxy.test:1234', False), (PROXY, True)])
def test_pixiv_fake_ip_requires_existing_local_proxy(monkeypatch, value, bypass):
    addresses(monkeypatch, ['198.18.0.60']); proxy(monkeypatch, value, bypass)
    monkeypatch.setattr(app.httpx, 'Client', lambda **k: pytest.fail('no proxy must not query DNS'))
    with pytest.raises(ValueError):
        app.check_public_url(URL)


@pytest.mark.parametrize('answer,wrong', [('127.0.0.1', False), ('198.18.0.1', False), ('210.140.92.140', True)])
def test_pixiv_unconfirmed_public_dns_is_rejected(monkeypatch, answer, wrong):
    addresses(monkeypatch, ['198.18.0.60']); proxy(monkeypatch)
    dns_transport(monkeypatch, answer=answer, wrong_question=wrong)
    with pytest.raises(ValueError):
        app.check_public_url(URL)


def test_pixiv_download_uses_verified_proxy_with_referrer(monkeypatch, tmp_path):
    output = io.BytesIO(); Image.new('RGB', (400, 300), '#123456').save(output, 'PNG')
    addresses(monkeypatch, ['198.18.0.60']); proxy(monkeypatch)
    requests, clients, original = dns_transport(monkeypatch, image=output.getvalue())
    candidate = Candidate('pixiv', '风景', URL, 'https://www.pixiv.net/artworks/12345')
    with original(transport=httpx.MockTransport(lambda r: pytest.fail('fake-IP image must use verified proxy'))) as client:
        result = app.download_image(candidate, tmp_path, client)
    assert len(requests) == 3 and len(clients) == 2
    assert all(client['proxy'] == PROXY for client in clients)
    assert (result['width'], result['height']) == (400, 300)


def test_pixiv_public_address_needs_no_proxy(monkeypatch):
    addresses(monkeypatch, ['210.140.92.140'])
    monkeypatch.setattr(app.httpx, 'Client', lambda **k: pytest.fail('public address needs no DNS fallback'))
    assert app.check_public_url(URL) is None


@pytest.mark.parametrize('target', [
    'https://unrelated-public.test/some-other-work.png',
    'https://i.pximg.net/img-original/img/2026/01/01/00/00/00/99999_p0.png',
    'https://i.pximg.net/img-original/img/2026/01/01/00/00/00/12345_p1.png',
    'https://i.pximg.net/img-original/../user-profile/12345_p0.png',
    'http://i.pximg.net/img-original/img/2026/01/01/00/00/00/12345_p0.png',
])
def test_pixiv_redirect_never_expands_work_or_page_scope(monkeypatch, tmp_path, target):
    monkeypatch.setattr(app, 'check_public_url', lambda url: None)
    requests = []
    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(302, headers={'Location': target})
        pytest.fail('redirect must stay within the original Pixiv work and page')
    candidate = Candidate('pixiv', '风景', URL, 'https://www.pixiv.net/artworks/12345')
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match='作品范围'):
            app.download_image(candidate, tmp_path, client)
    assert len(requests) == 1
