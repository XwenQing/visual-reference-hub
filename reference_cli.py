"""The same pipeline as the web app, usable by Codex without a resident service."""
import argparse
import json
from pathlib import Path

def main():
    parser = argparse.ArgumentParser(description="按需求搜集并分类参考图")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    input_group = run.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--brief")
    input_group.add_argument("--request-file", help="UTF-8 JSON 文件，使用网页请求的同一字段")
    run.add_argument("--source", action="append", choices=["pinterest", "huaban", "artstation", "behance"])
    run.add_argument("--keyword", action="append", default=[])
    run.add_argument("--source-url", action="append", default=[])
    run.add_argument("--limit", type=int, default=24)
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
    eagle = sub.add_parser('import-eagle')
    eagle.add_argument('job_id')
    eagle.add_argument('--folder-name', default='')
    args = parser.parse_args()
    from app import NewJob, execute_job, make_job, read_job, export_zip, public_job, run_eagle
    if args.command == "run":
        body = NewJob.model_validate_json(Path(args.request_file).expanduser().read_text(encoding="utf-8")) if args.request_file else NewJob(brief=args.brief, sources=args.source or ["pinterest", "artstation"],
                      keywords=args.keyword, source_urls=args.source_url, limit=args.limit, ai_mode=args.ai,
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
