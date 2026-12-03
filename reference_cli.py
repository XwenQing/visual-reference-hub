"""Collect directly, or share short-lived visual searches with the HTTP workbench."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit


def local_url(value):
    """Keep CLI image uploads on a literal local origin, outside system proxies."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if host == 'localhost':
            host = '127.0.0.1'
        address = ipaddress.ip_address(host)
        if (parsed.scheme not in {'http', 'https'} or not address.is_loopback
                or getattr(address, 'ipv4_mapped', None) is not None or parsed.username is not None
                or parsed.password is not None or parsed.path not in {'', '/'} or '?' in value or '#' in value
                or any(char.isspace() for char in value) or '%' in host):
            raise ValueError
        port = parsed.port
        host = f'[{address.compressed}]' if address.version == 6 else address.compressed
        return f'{parsed.scheme}://{host}' + (f':{port}' if port else '')
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError('服务地址必须是本机 HTTP(S) 地址') from None


def crop_value(value):
    try:
        from app import VisualSearchRequest
        numbers = [float(part) for part in value.split(',')]
        if len(numbers) != 4:
            raise ValueError
        crop = dict(zip(('x', 'y', 'width', 'height'), numbers))
        return VisualSearchRequest.clean_crop(crop)
    except ValueError:
        raise argparse.ArgumentTypeError('裁剪使用 x,y,width,height，四项为 0–1 比例且在图片范围内') from None


def search_id(value):
    if not re.fullmatch(r'[a-f0-9]{32}', value):
        raise argparse.ArgumentTypeError('搜索编号应为 32 位小写十六进制字符串')
    return value


def batch_count(value):
    try:
        count = int(value)
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError('搜索批次数应为 1–10 的整数') from None
    if not 1 <= count <= 10:
        raise argparse.ArgumentTypeError('搜索批次数应为 1–10 的整数')
    return count


def add_precision_arguments(command):
    command.add_argument('--pixiv-cookies', default=None, help='选填：Pixiv Netscape cookies 文件的本机路径')
    command.add_argument('--precision', action=argparse.BooleanOptionalAction, default=None,
                         help='启用候选图视觉筛选；--no-precision 关闭')
    command.add_argument('--must-have', default=None, help='必须满足的视觉条件')
    command.add_argument('--exclude', default=None, help='要排除的视觉特征')
    command.add_argument('--focus', action='append', default=None,
                         choices=['subject', 'composition', 'layout', 'color', 'typography', 'texture'])
    command.add_argument('--min-score', type=int, default=None, help='最低匹配分 0–100')
    command.add_argument('--discover-following', action=argparse.BooleanOptionalAction, default=None,
                         help='沿支持的公开作者关注列表扩展一层')
    command.add_argument('--max-following-authors', type=int, choices=range(1, 11), default=None)


def precision_patch(args, parser):
    values = {key: value for key, value in (
        ('enabled', args.precision), ('must_have', args.must_have), ('exclude', args.exclude),
        ('focus', args.focus), ('min_score', args.min_score)) if value is not None}
    if not values:
        return None
    if args.command != 'visual-retry' and 'enabled' not in values:
        values['enabled'] = True
    from precision_search import PrecisionOptions
    try:
        validated = PrecisionOptions.model_validate(values)
    except ValueError:
        parser.error('精准条件无效：分数应为 0–100，条件文本最长 1200 字')
    return validated.model_dump(include=set(values))


def discovery_options(args):
    return {key: value for key, value in (('source_urls', args.source_url), ('pixiv_cookies', args.pixiv_cookies),
            ('discover_following', args.discover_following), ('max_following_authors', args.max_following_authors))
            if value is not None}


def visual_service_command(args, parser):
    import httpx
    with httpx.Client(base_url=args.url, timeout=60, trust_env=False, follow_redirects=False) as client:
        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

        if args.command == 'visual-search':
            if not args.image and not args.text.strip() and not args.keyword and not args.source_url:
                parser.error('visual-search 至少需要 --image、--text、--keyword 或 --source-url')
            precision = precision_patch(args, parser)
            if args.crop and not args.image:
                parser.error('--crop 需要 --image')
            if len(args.image) > 4:
                parser.error('一次最多上传 4 张参考图')
            if args.crop and len(args.image) > 1:
                parser.error('--crop 仅支持单张参考图；多图裁剪请使用工作台')
            paths = [Path(value).expanduser().resolve() for value in args.image]
            for path in paths:
                if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
                    parser.error('查询图片不存在或超过 20 MB')
            image_ids = []
            for path in paths:
                with path.open('rb') as stream:
                    image_ids.append(request('POST', '/api/reference-images',
                        files={'file': (path.name, stream, 'application/octet-stream')})['image_id'])
            payload = {
                'text': args.text.strip(),
                'targets': args.target or ['eagle'], 'sources': args.source or ['pinterest', 'artstation'],
                'keywords': args.keyword, 'ai_mode': args.ai, 'library_key': args.library_key,
                'limit': args.limit, 'batch_count': args.batch_count}
            payload.update(discovery_options(args))
            if precision is not None:
                payload['precision'] = precision
            if len(image_ids) > 1:
                payload['images'] = [{'image_id': image_id} for image_id in image_ids]
            else:
                payload.update(image_id=image_ids[0] if image_ids else None, crop=args.crop)
            result = request('POST', '/api/visual-searches', json=payload)
        elif args.command == 'visual-show':
            result = request('GET', f'/api/visual-searches/{args.search_id}')
        elif args.command == 'visual-retry':
            payload = {key: value for key, value in (('text', args.text), ('keywords', args.keyword),
                       ('sources', args.source), ('ai_mode', args.ai), ('batch_count', args.batch_count)) if value is not None}
            payload.update(discovery_options(args))
            precision = precision_patch(args, parser)
            if precision is not None:
                previous = request('GET', f'/api/visual-searches/{args.search_id}')
                retained = previous.get('query', {}).get('precision', {})
                payload['precision'] = {**retained, **precision}
            result = request('POST', f'/api/visual-searches/{args.search_id}/external', json=payload)
        elif args.command == 'visual-cancel':
            result = request('POST', f'/api/visual-searches/{args.search_id}/cancel')
        elif args.command == 'visual-feedback':
            result = request('POST', f'/api/visual-searches/{args.search_id}/feedback', json={
                'result_id': args.result_id, 'vote': args.vote, 'reason': args.reason})
        else:
            result = request('POST', f'/api/visual-searches/{args.search_id}/import-eagle', json={
                'result_ids': args.result_id, 'folder_name': args.folder_name, 'folder_id': args.folder_id,
                'subfolder_id': args.subfolder_id, 'library_key': args.library_key})
        if getattr(args, 'wait', False):
            deadline = time.monotonic() + args.wait_timeout
            while result.get('status') in {'queued', 'planning', 'running', 'searching', 'processing',
                                          'downloading', 'classifying', 'syncing', 'cancel_requested'}:
                if time.monotonic() >= deadline:
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    message = ('等待停止确认超时；可用 visual-show 继续查询。' if result.get('status') == 'cancel_requested'
                               else '等待超时；搜索继续运行，可用 visual-show 查询。')
                    print(message, file=__import__('sys').stderr)
                    return 2
                time.sleep(1.2)
                result = request('GET', f"/api/visual-searches/{search_id(result['id'])}")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get('status') == 'failed' else 0

def main():
    from app import SOURCES
    parser = argparse.ArgumentParser(description="按需求搜集并分类参考图")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    input_group = run.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--brief")
    input_group.add_argument("--request-file", help="UTF-8 JSON 文件，使用网页请求的同一字段")
    run.add_argument("--source", action="append", choices=list(SOURCES))
    run.add_argument("--keyword", action="append", default=[])
    run.add_argument("--source-url", action="append", default=[], help="可选作品、作者或画板链接；不填则按关键词搜索，可重复填写")
    add_precision_arguments(run)
    run.add_argument("--limit", type=int, default=24)
    run.add_argument('--batch-count', type=batch_count, default=1, help='搜索批次数 1–10，默认 1；limit 为每批数量')
    run.add_argument("--ai", choices=["api", "codex", "none"], default="api")
    run.add_argument("--pinterest-cookies", default="")
    run.add_argument("--eagle", action=argparse.BooleanOptionalAction, default=True)
    run.add_argument("--eagle-folder-name", default="")
    run.add_argument("--eagle-folder-id", default="", help="追加到已有 Eagle 合集 ID")
    run.add_argument("--eagle-subfolder-id", default="", help="整批放进该子合集；须属于选定合集")
    run.add_argument("--eagle-library-key", default="", help="GET /api/eagle/collections 返回的当前素材库标识")
    export = sub.add_parser("export")
    export.add_argument("job_id")
    export.add_argument("--out", required=True)
    show = sub.add_parser("show")
    show.add_argument("job_id")
    visual = sub.add_parser("visual-search", help="使用本地图片、文字或两者搜索 Eagle 与外部灵感")
    visual.add_argument("--image", action="append", default=[], help="本地参考图路径，可重复，最多 4 张")
    visual.add_argument("--text", default="", help="可选文字描述")
    visual.add_argument("--target", action="append", choices=["eagle", "external"], default=[])
    visual.add_argument("--source", action="append", choices=list(SOURCES), default=[])
    visual.add_argument("--ai", choices=["api", "codex", "none"], default="api")
    visual.add_argument("--library-key", default="")
    visual.add_argument("--limit", type=int, default=60)
    visual.add_argument('--batch-count', type=batch_count, default=1,
                        help='外部搜索批次数 1–10，默认 1；每批最多 60，本地 Eagle 只搜索一次')
    visual.add_argument("--crop", type=crop_value, help="单图裁剪：x,y,width,height，使用 0–1 比例")
    visual.add_argument("--keyword", action="append", default=[], help="手动外部搜索词；跳过关键词规划，精准筛选仍会看图，可重复")
    visual.add_argument('--source-url', action='append', default=None, help='指定作品、作者或画板链接，可重复')
    add_precision_arguments(visual)
    visual_show = sub.add_parser('visual-show', help='查询视觉搜索进度和结果')
    visual_show.add_argument('search_id', type=search_id)
    visual_retry = sub.add_parser('visual-retry', help='修改外部关键词或补文字后重搜，保留本地结果')
    visual_retry.add_argument('search_id', type=search_id)
    visual_retry.add_argument('--text', default=None)
    visual_retry.add_argument('--keyword', action='append', default=None)
    visual_retry.add_argument('--source', action='append', choices=list(SOURCES), default=None)
    visual_retry.add_argument('--ai', choices=['api', 'codex', 'none'], default=None)
    visual_retry.add_argument('--source-url', action='append', default=None)
    visual_retry.add_argument('--batch-count', type=batch_count, default=None, help='本轮外部批次数 1–10；省略保留原值')
    add_precision_arguments(visual_retry)
    visual_cancel = sub.add_parser('visual-cancel', help='停止视觉搜索，保留已保存结果；--wait 等待停止确认')
    visual_cancel.add_argument('search_id', type=search_id)
    visual_feedback = sub.add_parser('visual-feedback', help='喜欢、不喜欢或撤销反馈；不调用模型')
    visual_feedback.add_argument('search_id', type=search_id)
    visual_feedback.add_argument('--result-id', required=True)
    visual_feedback.add_argument('--vote', choices=['like', 'dislike', 'none'], required=True)
    visual_feedback.add_argument('--reason', default='')
    visual_import = sub.add_parser('import-visual-eagle', help='只导入选定的视觉搜索外部图片')
    visual_import.add_argument('search_id', type=search_id)
    visual_import.add_argument('--result-id', action='append', required=True)
    visual_import.add_argument('--folder-name', default='')
    visual_import.add_argument('--folder-id', default='')
    visual_import.add_argument('--subfolder-id', default='')
    visual_import.add_argument('--library-key', default='')
    for command in (visual, visual_show, visual_retry, visual_cancel, visual_import, visual_feedback):
        command.add_argument('--url', type=local_url, default=os.getenv('REFERENCE_HUB_URL', 'http://127.0.0.1:8766'),
                             help='运行中的本机服务地址，默认 REFERENCE_HUB_URL 或 8766')
    for command in (visual, visual_show, visual_retry, visual_cancel):
        command.add_argument('--wait', action='store_true',
                             help='等待停止确认后再返回' if command is visual_cancel else '等外部搜索完成后再返回')
        command.add_argument('--wait-timeout', type=float, default=300)
    eagle = sub.add_parser('import-eagle')
    eagle.add_argument('job_id')
    eagle.add_argument('--folder-name', default='')
    args = parser.parse_args()
    if args.command in {'visual-search', 'visual-show', 'visual-retry', 'visual-cancel', 'import-visual-eagle', 'visual-feedback'}:
        import httpx
        try:
            return visual_service_command(args, parser)
        except (httpx.HTTPError, OSError, KeyError, ValueError) as exc:
            parser.exit(1, f'视觉搜索未完成：{type(exc).__name__}；请检查本机服务和参数。\n')
    from app import NewJob, execute_job, make_job, read_job, export_zip, public_job, run_eagle
    if args.command == "run":
        extra = discovery_options(args)
        precision = precision_patch(args, parser)
        if precision is not None:
            extra['precision'] = precision
        body = NewJob.model_validate_json(Path(args.request_file).expanduser().read_text(encoding="utf-8")) if args.request_file else NewJob(brief=args.brief, sources=args.source or ["pinterest", "artstation"],
                      keywords=args.keyword, limit=args.limit, batch_count=args.batch_count, ai_mode=args.ai, **extra,
                      pinterest_cookies=args.pinterest_cookies, eagle_import=args.eagle, eagle_folder_name=args.eagle_folder_name,
                      eagle_folder_id=args.eagle_folder_id, eagle_subfolder_id=args.eagle_subfolder_id, eagle_library_key=args.eagle_library_key)
        job = make_job(body)
        print(f"参考集 {job['id']} 已创建；正在采集与分析。", flush=True)
        result = execute_job(job["id"], body)
        print(json.dumps(public_job(result), ensure_ascii=False, indent=2))
        return 1 if result["status"] == "failed" else 0
    if args.command == 'import-eagle':
        result = run_eagle(args.job_id, args.folder_name)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['status'] == 'complete' else 1
    if args.command == "export":
        response = export_zip(args.job_id)
        target = Path(args.out).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.body)
        print(target)
        return 0
    print(json.dumps(public_job(read_job(args.job_id)), ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
