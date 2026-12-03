import socket

import httpx
import pytest

import app


HOST = 'mir-s3-cdn-cf.behance.net'
URL = 'https://' + HOST + '/project_modules/source/image.jpg'


@pytest.fixture(autouse=True)
def dns_cache():
    app._cached_cdn_public_dns.cache_clear()
    yield
    app._cached_cdn_public_dns.cache_clear()


def local_answers(monkeypatch, ips):
    monkeypatch.setattr(app.socket, 'getaddrinfo', lambda *a, **k: [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in ips])


def proxy(monkeypatch, value='http://127.0.0.1:7897', bypass=False):
    monkeypatch.setattr(app.urllib.request, 'getproxies', lambda: {'https': value})
    monkeypatch.setattr(app.urllib.request, 'proxy_bypass', lambda host: bypass)


def public_dns(monkeypatch, *, private=None, empty=False, status=200):
    requests = []
    original = httpx.Client
    def respond(request):
        requests.append(request)
        qtype = 1 if request.url.params['type'] == 'A' else 28
        answer = [] if empty or qtype == 28 else [{'name': HOST, 'type': qtype, 'data': private or '18.65.3.76'}]
        return httpx.Response(status, json={'Status': 0, 'Question': [{'name': HOST, 'type': qtype}], 'Answer': answer})
    monkeypatch.setattr(app.httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(respond), trust_env=False))
    return requests


def test_fixed_behance_teredo_anomaly_is_rechecked_using_public_dns_and_cached(monkeypatch):
    local_answers(monkeypatch, ['199.59.148.246', '2001::caa0:80ee'])
    proxy(monkeypatch)
    requests = public_dns(monkeypatch)
    app.check_public_url(URL)
    app.check_public_url(URL)
    assert len(requests) == 2
    assert all(r.url.host == 'cloudflare-dns.com' for r in requests)
    assert [r.url.params['type'] for r in requests] == ['A', 'AAAA']
    assert all(r.url.params['name'] == HOST for r in requests)


@pytest.mark.parametrize('address', ['127.0.0.1', '192.168.1.3', '169.254.169.254', '::1', 'fc00::1', 'fe80::1', '198.18.0.1'])
def test_private_addresses_still_fail_for_fixed_cdn(monkeypatch, address):
    local_answers(monkeypatch, ['18.65.3.76', address])
    monkeypatch.setattr(app, '_verify_behance_public_dns', lambda *a: pytest.fail('unsafe DNS fallback'))
    with pytest.raises(ValueError, match='不是公开'):
        app.check_public_url(URL)


def test_other_hosts_and_http_cannot_use_behance_dns_fallback(monkeypatch):
    local_answers(monkeypatch, ['2001::caa0:80ee'])
    monkeypatch.setattr(app, '_verify_behance_public_dns', lambda *a: pytest.fail('unsafe DNS fallback'))
    for url in ['http://' + HOST + '/x', 'https://evil.test/x', 'https://mir-s3-cdn-cf.behance.net.evil.test/x']:
        with pytest.raises(ValueError, match='不是公开'):
            app.check_public_url(url)


@pytest.mark.parametrize('value,bypass', [('', False), ('http://proxy.example:1234', False), ('http://127.0.0.1:7897', True)])
def test_dns_fallback_requires_existing_local_proxy(monkeypatch, value, bypass):
    local_answers(monkeypatch, ['2001::caa0:80ee'])
    proxy(monkeypatch, value, bypass)
    monkeypatch.setattr(app.httpx, 'Client', lambda **k: pytest.fail('DNS request without valid proxy'))
    with pytest.raises(ValueError, match='不是公开'):
        app.check_public_url(URL)


@pytest.mark.parametrize('private', ['127.0.0.1', '192.168.1.2', '2001::caa0:80ee'])
def test_doh_private_answer_is_rejected(monkeypatch, private):
    local_answers(monkeypatch, ['2001::caa0:80ee'])
    proxy(monkeypatch)
    public_dns(monkeypatch, private=private)
    with pytest.raises(ValueError, match='不是公开'):
        app.check_public_url(URL)


@pytest.mark.parametrize('empty,status', [(True, 200), (False, 403), (False, 500)])
def test_doh_failure_is_never_accepted(monkeypatch, empty, status):
    local_answers(monkeypatch, ['2001::caa0:80ee'])
    proxy(monkeypatch)
    public_dns(monkeypatch, empty=empty, status=status)
    with pytest.raises(ValueError):
        app.check_public_url(URL)


def test_regular_public_dns_does_not_make_external_dns_calls(monkeypatch):
    local_answers(monkeypatch, ['18.65.3.76', '2600:9000:1234::1'])
    monkeypatch.setattr(app, '_verify_behance_public_dns', lambda *a: pytest.fail('unnecessary fallback'))
    app.check_public_url(URL)


@pytest.mark.parametrize('url', ['http://127.0.0.1/x', 'https://user:password@' + HOST + '/x', 'https://' + HOST + ':8766/x', 'file:///tmp/x'])
def test_invalid_url_formats_and_literal_private_ips_stay_rejected(monkeypatch, url):
    local_answers(monkeypatch, ['127.0.0.1'])
    with pytest.raises(ValueError):
        app.check_public_url(url)


def test_cached_dns_never_skips_current_proxy_gate(monkeypatch):
    local_answers(monkeypatch, ['2001::caa0:80ee'])
    proxy(monkeypatch)
    requests = public_dns(monkeypatch)
    app.check_public_url(URL)
    assert len(requests) == 2
    proxy(monkeypatch, '')
    with pytest.raises(ValueError, match='不是公开'):
        app.check_public_url(URL)
    proxy(monkeypatch, bypass=True)
    with pytest.raises(ValueError, match='不是公开'):
        app.check_public_url(URL)
    assert len(requests) == 2
