"""Unit & contract tests for official `douyin-open-cli` integration."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from art_collector import douyin_cli
import art_collector_routes as routes
from collectors import SourceError
from reference_mcp import ReferenceHubClient, create_server

ROOT = Path(__file__).resolve().parents[1]
TINY_PNG = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
    b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
)


@pytest.fixture(autouse=True)
def reset_douyin_state():
    douyin_cli._invalidate_status_cache()
    douyin_cli._clear_pending()
    yield
    douyin_cli._invalidate_status_cache()
    douyin_cli._clear_pending()


def _fake_bin(tmp_path: Path) -> Path:
    path = tmp_path / 'douyin-open-cli'
    path.write_text('#!/bin/sh\n', encoding='utf-8')
    path.chmod(0o755)
    return path


def test_not_installed_status_and_start_login(monkeypatch):
    monkeypatch.setattr(douyin_cli, 'find_binary', lambda *a, **k: None)
    status = douyin_cli.get_status(refresh=True)
    assert status['installed'] is False
    assert status['logged_in'] is False
    assert status['state'] == 'not_installed'
    started = douyin_cli.start_login()
    assert started['installed'] is False
    assert started['state'] == 'not_installed'


def test_qr_begin_poll_pending_success_expired_and_logout(monkeypatch, tmp_path):
    binary = _fake_bin(tmp_path)
    qr_file = tmp_path / 'qr.png'
    qr_file.write_bytes(TINY_PNG)
    monkeypatch.setattr(douyin_cli, 'find_binary', lambda *a, **k: binary)
    monkeypatch.setattr(douyin_cli, '_cli_version', lambda _b: '1.0.8')

    calls = []
    responses = [
        (0, {'ok': True, 'data': {'status': 'pending', 'qr_image_path': str(qr_file), 'expires_at': '2026-12-05T12:00:00Z', 'retry_after_seconds': 4}}, ''),
        (0, {'ok': True, 'data': {'status': 'pending', 'retry_after_seconds': 4}}, ''),
        (0, {'ok': True, 'data': {'status': 'success', 'logged_in': True, 'expires_at': '2026-12-05T21:00:00Z'}}, ''),
        (0, {'ok': True, 'data': {'logged_out': True}}, ''),
    ]

    def fake_run(args, timeout=20.0):
        calls.append(args)
        return responses.pop(0)

    monkeypatch.setattr(douyin_cli, '_run_cli', fake_run)

    started = douyin_cli.start_login(refresh=True)
    assert calls[0][:4] == ['auth', 'login', '--begin', '--force']
    assert started['state'] == 'waiting_scan'
    assert started['qr_image_data_url'].startswith('data:image/png;base64,')
    assert started['retry_after_seconds'] == 4

    # While pending, cached QR is retained so the modal never flickers.
    polled1 = douyin_cli.poll_login()
    assert calls[1][:3] == ['auth', 'login', '--complete']
    assert polled1['state'] == 'waiting_scan'
    assert polled1['qr_image_data_url'] == started['qr_image_data_url']

    # Confirmed login clears pending QR and reports logged_in.
    polled2 = douyin_cli.poll_login()
    assert polled2['logged_in'] is True
    assert polled2['state'] == 'logged_in'
    assert 'qr_image_data_url' not in polled2

    # Logout clears state cleanly.
    logged_out = douyin_cli.logout()
    assert calls[3][:2] == ['auth', 'logout']
    assert logged_out['logged_in'] is False
    assert logged_out['state'] == 'logged_out'


def test_qr_rejects_symlinks_and_non_png(tmp_path):
    real = tmp_path / 'real.png'
    real.write_bytes(TINY_PNG)
    link = tmp_path / 'link.png'
    link.symlink_to(real)
    bad = tmp_path / 'not_png.png'
    bad.write_bytes(b'<html>not a png</html>')
    assert douyin_cli._read_qr_data_url(str(real)).startswith('data:image/png;base64,')
    assert douyin_cli._read_qr_data_url(str(link)) is None
    assert douyin_cli._read_qr_data_url(str(bad)) is None


def test_search_candidates_parses_image_text_and_filters_cdn(monkeypatch, tmp_path):
    binary = _fake_bin(tmp_path)
    monkeypatch.setattr(douyin_cli, 'find_binary', lambda *a, **k: binary)
    calls = []

    def fake_run(args, timeout=25.0):
        calls.append(args)
        if args[:2] == ['search', 'image-text']:
            return 0, {
                'ok': True,
                'data': {
                    'data': [
                        {
                            'aweme_id': '7345678901234567890',
                            'title': '国风配色海报参考',
                            'author': {'nickname': '画师甲', 'sec_uid': 'MS4wLjAB_artist'},
                            'images': [
                                {'url_list': ['https://evil.example/steal.jpg', 'https://p3.douyinpic.com/img-1.jpg'], 'width': 1080, 'height': 1440},
                                {'url_list': ['https://p9.douyinpic.com/img-2.jpg'], 'width': 1080, 'height': 1440},
                            ],
                            'video': {'play_addr': {'url_list': ['https://v26.douyinvod.com/video.mp4']}},
                        },
                        {
                            'type': 'live',
                            'aweme_id': '7345678901234567899',
                            'cover': 'https://p3.douyinpic.com/live.jpg',
                        },
                    ],
                },
            }, ''
        return 0, {
            'ok': True,
            'data': {
                'result': [
                    {
                        'aweme_info': {
                            'aweme_id': '7345678901234567891',
                            'desc': '插画上色过程',
                            'author': {'nickname': '画师乙'},
                            'video': {'origin_cover': {'url_list': ['https://p3.douyinpic.com/cover-1.jpg']}},
                        }
                    }
                ]
            },
        }, ''

    monkeypatch.setattr(douyin_cli, '_run_cli', fake_run)
    items = douyin_cli.search_candidates(['国风海报'], 5)
    assert calls[0][:4] == ['search', 'image-text', '--keyword', '国风海报']
    assert calls[1][:4] == ['search', 'all', '--keyword', '国风海报']
    urls = [item.image_url for item in items]
    assert urls == [
        'https://p3.douyinpic.com/img-1.jpg',
        'https://p9.douyinpic.com/img-2.jpg',
        'https://p3.douyinpic.com/cover-1.jpg',
    ]
    assert items[0].source_url == 'https://www.douyin.com/note/7345678901234567890'
    assert items[2].source_url == 'https://www.douyin.com/video/7345678901234567891'
    assert '视频封面' in items[2].title


def test_search_candidates_raises_clear_error_when_auth_expired(monkeypatch, tmp_path):
    binary = _fake_bin(tmp_path)
    monkeypatch.setattr(douyin_cli, 'find_binary', lambda *a, **k: binary)
    monkeypatch.setattr(
        douyin_cli,
        '_run_cli',
        lambda args, timeout=25.0: (1, {'ok': False, 'error': {'code': 'AUTH_REQUIRED', 'message': 'token expired'}}, ''),
    )
    with pytest.raises(SourceError, match='24 小时'):
        douyin_cli.search_candidates(['概念场景'], 5)


def test_work_candidates_parses_video_get_and_rejects_bad_id(monkeypatch, tmp_path):
    binary = _fake_bin(tmp_path)
    monkeypatch.setattr(douyin_cli, 'find_binary', lambda *a, **k: binary)
    monkeypatch.setattr(
        douyin_cli,
        '_run_cli',
        lambda args, timeout=20.0: (
            0,
            {
                'ok': True,
                'data': {
                    'VideoInfo': [
                        {
                            'VideoId': '7345678901234567892',
                            'Title': '角色立绘细节',
                            'CoverUrl': 'https://p3.douyinpic.com/detail-cover.jpg',
                        }
                    ]
                },
            },
            '',
        ),
    )
    items = douyin_cli.work_candidates('7345678901234567892', 'https://www.douyin.com/video/7345678901234567892')
    assert len(items) == 1
    assert items[0].image_url == 'https://p3.douyinpic.com/detail-cover.jpg'
    with pytest.raises(SourceError):
        douyin_cli.work_candidates('not-a-number')


def test_routes_and_mcp_support_douyin_without_leaking_secrets(monkeypatch, tmp_path):
    @contextmanager
    def application():
        yield SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path))

    monkeypatch.setattr(routes, '_application', application)
    monkeypatch.setattr(douyin_cli, 'get_status', lambda refresh=False: {
        'platform': 'douyin', 'installed': True, 'version': '1.0.8', 'logged_in': False,
        'state': 'needs_login', 'unified_state': 'needs_login', 'expires_at': None,
        'detail': '待扫码', 'checked_at': '2026-12-04T21:50:00+08:00',
    })
    monkeypatch.setattr(douyin_cli, 'start_login', lambda refresh=False: {
        'platform': 'douyin', 'installed': True, 'version': '1.0.8', 'logged_in': False,
        'state': 'waiting_scan', 'unified_state': 'needs_login',
        'qr_image_data_url': 'data:image/png;base64,AAAA', 'retry_after_seconds': 3,
        'detail': '请扫码', 'checked_at': '2026-12-04T21:50:01+08:00',
    })
    monkeypatch.setattr(douyin_cli, 'poll_login', lambda: {
        'platform': 'douyin', 'installed': True, 'version': '1.0.8', 'logged_in': True,
        'state': 'logged_in', 'unified_state': 'logged_in',
        'detail': '已登录', 'checked_at': '2026-12-04T21:50:05+08:00',
    })
    monkeypatch.setattr(douyin_cli, 'logout', lambda: {
        'platform': 'douyin', 'installed': True, 'version': '1.0.8', 'logged_in': False,
        'state': 'logged_out', 'unified_state': 'needs_login',
        'detail': '已退出', 'checked_at': '2026-12-04T21:50:10+08:00',
    })

    app = FastAPI(version='0.20.1')
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.get('/api/art-collector/douyin/cli').json()['version'] == '1.0.8'
        assert client.post('/api/art-collector/auth/douyin/start', json={'refresh': False}).json()['state'] == 'waiting_scan'
        assert client.get('/api/art-collector/auth/douyin/status').json()['logged_in'] is True
        assert client.post('/api/art-collector/auth/douyin/logout').json()['state'] == 'logged_out'
        # Cookies import is only for pixiv/weibo, never douyin CLI.
        assert client.post('/api/art-collector/auth/douyin/cookies', json={'cookie_path': '/tmp/c.txt'}).status_code == 400

    def mcp_transport(request):
        if request.url.path == '/api/art-collector/auth/douyin/start':
            return httpx.Response(200, json={'state': 'waiting_scan', 'logged_in': False, 'qr_image_data_url': 'secret-qr', 'checked_at': '2026-12-04T21:50:01+08:00'})
        if request.url.path == '/api/art-collector/auth/douyin/status':
            return httpx.Response(200, json={'state': 'logged_in', 'logged_in': True, 'checked_at': '2026-12-04T21:50:05+08:00'})
        raise AssertionError(request.url.path)

    hub = ReferenceHubClient(transport=httpx.MockTransport(mcp_transport))
    server = create_server(hub)
    started_mcp = asyncio.run(server.call_tool('start_platform_login', {'platform': 'douyin', 'refresh': False}))[1]
    assert started_mcp['platform'] == 'douyin' and started_mcp['state'] == 'waiting_scan'
    assert 'secret-qr' not in json.dumps(started_mcp)
    polled_mcp = asyncio.run(server.call_tool('poll_platform_login', {'platform': 'douyin'}))[1]
    assert polled_mcp['logged_in'] is True and '24 小时' in polled_mcp['detail']


def test_connect_modal_has_douyin_cli_qr_tab():
    html = (ROOT / 'static/index.html').read_text(encoding='utf-8')
    js = (ROOT / 'static/app.js').read_text(encoding='utf-8')
    for token in (
        'data-connect-platform="douyin"',
        'data-connect-pane="douyin"',
        'id="connect-douyin-state"',
        'id="connect-douyin-qr-wrap"',
        'id="connect-douyin-qr-img"',
        'id="connect-douyin-start"',
        'id="connect-douyin-check"',
        'id="connect-douyin-logout"',
    ):
        assert token in html, token
    for token in ('/api/art-collector/douyin/cli', 'connect-douyin-qr-wrap', 'loadDouyinCliStatus'):
        assert token in js, token
