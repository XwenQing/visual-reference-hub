#!/usr/bin/env python3
"""Exercise an installed, relocated payload with its bundled Python and both MCP transports.

Run with the payload's Python so the SDK under test is also the shipped SDK.
No model calls, external collections, or Eagle writes are made.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import tempfile

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


async def check_session(session: ClientSession) -> dict:
    initialized = await session.initialize()
    tools = await session.list_tools()
    names = {tool.name for tool in tools.tools}
    assert {'get_status', 'list_jobs', 'search_references', 'get_job', 'visual_search_references',
            'get_setup_verify', 'get_platform_status', 'run_download_preflight', 'start_platform_login',
            'poll_platform_login', 'get_xhs_service_status', 'manage_xhs_service'} <= names
    result = await session.call_tool('list_jobs', {'limit': 2})
    assert not result.isError, result
    assert result.structuredContent['total'] == 0, result
    return {'server': initialized.serverInfo.name, 'tools': len(names), 'list_jobs_total': 0}


async def exercise(payload: Path, directory: Path) -> dict:
    python = payload / ('runtime/python.exe' if os.name == 'nt' else 'runtime/bin/python3.12')
    entry = payload / 'app/desktop.py'
    # Keep only OS essentials; never inherit the developer's model credentials,
    # source data/config overrides, Python environment or user site packages.
    keep = {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}
    environment = {name: value for name, value in os.environ.items() if name.upper() in keep}
    environment.update(REFERENCE_HUB_HOME=str(directory), PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
                       PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1', PATH=os.defpath)
    parameters = StdioServerParameters(command=str(python), args=['-B', '-X', 'utf8', str(entry), '--mcp'], env=environment)

    async def stdio():
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                return await check_session(session)

    try:
        # Two concurrent cold clients must start and share one backend.
        stdio_results = await asyncio.wait_for(asyncio.gather(stdio(), stdio()), timeout=50)
        record = json.loads((directory / 'runtime.json').read_text(encoding='utf-8'))
        base = record['url']
        async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
            async with streamable_http_client(base + '/mcp/', http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    http_result = await check_session(session)
            for route in ('/', '/desktop', '/static/app.js', '/static/style.css', '/desktop/mcp.json'):
                response = await client.get(base + route)
                assert response.status_code == 200, (route, response.status_code)
            info = (await client.get(base + '/api/desktop')).json()
            assert info['instance_id'] == record['instance_id']
            assert (await client.get(base + '/api/desktop', headers={'Host': 'evil.example'})).status_code == 403
            assert (await client.get(base + '/api/desktop', headers={'Origin': 'https://evil.example'})).status_code == 403
            config = (await client.get(base + '/desktop/mcp.json')).json()
            assert config['mcpServers']['visual-reference-hub']['command'] == str(python.resolve())

        # Every import and subprocess uses the bundled interpreter, with a clean PATH.
        verification = '''import sys,json,io
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import desktop; desktop.configure_environment()
import app,api_settings,eagle_bridge,huaban_browser,batch_collectors,collectors,source_discovery
from zoneinfo import ZoneInfo
from PIL import Image
from file_lock import lock_file,unlock_file
root=Path(sys.argv[2]); assert app.DATA==root/'data'; assert api_settings.CONFIG_PATH==root/'config/ai.json'
assert str(ZoneInfo('Asia/Shanghai'))=='Asia/Shanghai'
eagle_bridge._save(root/'同步 中文.json',{'note':'跨平台'})
with (root/'实际 锁.lock').open('a+b') as lock:
 lock_file(lock); unlock_file(lock)
image=Image.new('RGB',(3,2),'red'); out=io.BytesIO(); image.save(out,format='PNG'); assert out.getvalue().startswith(b'\\x89PNG')
print(json.dumps({'prefix':sys.prefix,'eagle_state':True,'timezone':True,'pillow':True},ensure_ascii=False))
'''
        imports = await asyncio.to_thread(subprocess.run, [str(python), '-X', 'utf8', '-c', verification,
            str(entry.parent), str(directory)], env=environment, cwd=directory,
            capture_output=True, text=True, encoding='utf-8', timeout=20)
        assert imports.returncode == 0, imports.stderr
        imported = json.loads(imports.stdout)
        assert Path(imported['prefix']).resolve() == (payload / 'runtime').resolve()
        worker = await asyncio.to_thread(subprocess.run, [str(python), '-X', 'utf8',
            str(entry.parent / 'collectors.py'), '--pinterest-worker'], input='{}',
            env=environment, cwd=directory, capture_output=True, text=True, encoding='utf-8', timeout=15)
        assert worker.returncode == 0, worker.stderr
        assert json.loads(worker.stdout)['error'] == 'KeyError', worker.stdout
        gallery = await asyncio.to_thread(subprocess.run, [str(python), '-m', 'gallery_dl', '--version'],
            env=environment, cwd=directory, capture_output=True, text=True, encoding='utf-8', timeout=15)
        assert gallery.returncode == 0 and gallery.stdout.strip() == '1.32.15', gallery.stderr
        return {'payload': str(payload), 'url': base, 'instance_id': record['instance_id'],
                'stdio_concurrent_clients': stdio_results, 'streamable_http': http_result,
                'bundled_runtime': imported, 'pinterest_worker': True, 'gallery_dl': gallery.stdout.strip(),
                'http_origin_guard': True, 'private_state_isolated': True, 'model_requests': 0, 'eagle_writes': 0}
    finally:
        stopped = await asyncio.to_thread(subprocess.run, [str(python), '-X', 'utf8', str(entry), '--stop'],
            env=environment, cwd=directory, capture_output=True, text=True, encoding='utf-8', timeout=15)
        assert stopped.returncode == 0, stopped.stderr
        assert not (directory / 'config/ai.json').exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--payload', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='ReferenceDesk 验证 空格 ') as temporary:
        result = asyncio.run(exercise(args.payload.resolve(), Path(temporary).resolve()))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
