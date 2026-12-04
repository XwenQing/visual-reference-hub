from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path
from .config import Config, DEFAULT_AUTO_RUN, saved_auto_run, validate_auto_run
from .eagle_client import ImportVerificationError
from .service import Application, AlreadyRunningError
from .scheduler import schedule
from .evolution_engine import EvolutionEngine


def parser():
    p = argparse.ArgumentParser(prog="art-collector", description="Download-first art references; explicit human review required")
    p.add_argument("--root", help="Repository containing config and schemas (or ART_COLLECTOR_ROOT)")
    p.add_argument("--data-dir")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("healthcheck", "init-eagle", "auto-run", "collect", "score", "import", "replay-pending", "evolve", "report", "search", "install-schedule", "update-schedule", "mcp"):
        cmd = sub.add_parser(name)
        # Also accept global options after the command.
        cmd.add_argument("--root", default=argparse.SUPPRESS)
        cmd.add_argument("--data-dir", default=argparse.SUPPRESS)
        cmd.add_argument("--json", action="store_true", help="Output is always JSON")
        if name in ("init-eagle", "auto-run", "import", "replay-pending", "evolve", "install-schedule", "update-schedule"):
            cmd.add_argument("--dry-run", action="store_true")
        if name in ("collect", "score", "import", "report"):
            cmd.add_argument("--run-id", required=name != "collect")
        if name == "auto-run":
            cmd.add_argument("--platforms", help="Comma-separated platforms (default: artstation,pinterest,x_twitter,pixiv,weibo,xiaohongshu)")
            cmd.add_argument("--query", help="Optional search query override")
            cmd.add_argument("--limit", type=int)
            cmd.add_argument("--target-folder-id")
            cmd.add_argument("--use-saved-prefs", action="store_true")
            cmd.add_argument("--slot", default="manual", choices=["manual", "09:00_CST", "21:00_CST"])
            cmd.add_argument("--strategy", choices=["balanced", "priority_fill"], default=None)
        if name == "collect":
            cmd.add_argument("--input", required=True)
            cmd.add_argument("--platform", default="all", choices=["all", "pixiv", "weibo", "x_twitter", "artstation", "xiaohongshu"])
            cmd.add_argument("--slot", default="manual", choices=["manual", "09:00_CST", "21:00_CST"])
        if name == "score":
            cmd.add_argument("--scores-file", required=True)
            cmd.add_argument("--mode", default="human", choices=["human", "vlm_pre_score", "hybrid_verified"])
        if name == "report":
            cmd.add_argument("--output")
        if name == "replay-pending":
            cmd.add_argument("--limit", type=int, default=100)
        if name == "evolve":
            cmd.add_argument("--mode", choices=["post-run", "weekly"], default="post-run")
            cmd.add_argument("--apply-safe-updates", action="store_true")
            cmd.add_argument("--feedback-file", help="Reviewed query_stats/metrics/variant_feedback/lessons JSON")
        if name == "search":
            cmd.add_argument("query", nargs="?", default="")
            cmd.add_argument("--image")
            cmd.add_argument("--seed-file", help="Index reviewed sample/reference JSON array")
            cmd.add_argument("--limit", type=int, default=10)
        if name in ("install-schedule", "update-schedule"):
            cmd.add_argument("--times", required=True)
            cmd.add_argument("--os", choices=["auto", "macos", "windows"], default="auto")
            cmd.add_argument("--output-dir")
            cmd.add_argument("--platforms")
            cmd.add_argument("--limit", type=int)
            cmd.add_argument("--target-folder-id")
            cmd.add_argument("--query")
    return p


def execute(args, app):
    command = args.command
    if command == "healthcheck":
        result = app.healthcheck()
        return result, 0 if result["online"] and result.get("folders_complete") else 2 if not result["online"] else 1
    if command == "init-eagle":
        return app.init_eagle(args.dry_run), 0
    if command == "auto-run":
        defaults = saved_auto_run(app.config.data_dir) if args.use_saved_prefs else dict(DEFAULT_AUTO_RUN, limit=10)
        platforms = [p.strip() for p in args.platforms.split(',') if p.strip()] if args.platforms is not None else None
        prefs = validate_auto_run(platforms, args.limit, args.target_folder_id, args.query, defaults=defaults)
        kwargs = {**prefs, "slot": args.slot, "dry_run": args.dry_run}
        if args.strategy is not None:
            kwargs['strategy'] = args.strategy
        result = app.auto_run(**kwargs)
        code = auto_run_exit_code(result)
        return result, code
    if command in ("install-schedule", "update-schedule"):
        cfg_file = app.config.root / ("config/pipeline.yaml" if (app.config.root / "config/pipeline.yaml").is_file() else "config/pipeline.json")
        platforms = [p.strip() for p in args.platforms.split(',') if p.strip()] if args.platforms is not None else None
        return schedule(cfg_file, args.times, args.os, args.dry_run, args.output_dir, app.config.data_dir, app.config.root,
                        platforms=platforms, limit=args.limit, target_folder_id=args.target_folder_id, query=args.query), 0
    if command == "collect":
        result = app.collect(args.input, args.run_id, args.platform, args.slot)
        return result, 3 if result["compliance_status"]["captcha_or_ban_detected"] else 1 if result["errors"] else 0
    if command == "score":
        reviews = json.loads(Path(args.scores_file).read_text(encoding="utf-8"))
        return app.score(args.run_id, [dict(r, mode=args.mode) for r in reviews]), 0
    if command in ("import", "replay-pending"):
        result = app.import_run(args.run_id, args.dry_run) if command == "import" else app.replay_pending(args.limit, args.dry_run)
        if command == "import" and not args.dry_run:
            result.update(app.report(args.run_id))
        return result, 2 if result.get("status") == "offline" else 0
    if command == "search":
        if args.seed_file:
            for item in json.loads(Path(args.seed_file).read_text(encoding="utf-8")):
                app.search_index.index(item)
        return {"backend": "fts5" if app.search_index.fts else "like", "results": app.search_index.search(args.query, args.image, args.limit)}, 0
    if command == "evolve":
        feedback = json.loads(Path(args.feedback_file).read_text(encoding="utf-8")) if args.feedback_file else {}
        mapping_path = app.config.data_dir / "eagle_mapping.json"
        ids = list(json.loads(mapping_path.read_text(encoding="utf-8"))["folders"].values()) if mapping_path.exists() else [f["id"] for f in app.config.folders["folders"]]
        items = app.eagle.list_items(ids)
        result = EvolutionEngine(app.config).run(items, apply=args.apply_safe_updates, dry_run=args.dry_run, **feedback)
        return result, 5 if result["alerts"] else 0
    if command == "report":
        return app.report(args.run_id, args.output), 0
    raise ValueError("Unsupported command")


def auto_run_exit_code(result):
    """Frozen auto-run exit table with compatibility for legacy test doubles."""
    if not isinstance(result, dict) or 'outcome' not in result:
        compliance = (result or {}).get('compliance_status', {}) if isinstance(result, dict) else {}
        if compliance.get('captcha_or_ban_detected'):
            return 3
        return 2 if isinstance(result, dict) and result.get('status') == 'completed_with_pending' else 0
    outcome = result.get('outcome')
    return {'halted_compliance': 3, 'import_verification_failed': 4, 'cancelled': 10,
            'access_failed': 7, 'download_failed': 8, 'screening_failed': 9,
            'pending_import': 2, 'partial_success': 6, 'success': 0, 'no_new_items': 0,
            'preflight_failed': 1, 'already_running': 11}.get(outcome, 4)


def main(argv=None):
    args = parser().parse_args(argv)
    app = None
    try:
        app = Application(Config(args.root, args.data_dir))
        if args.command == "mcp":
            from .mcp_server import serve
            serve(app)
            return 0
        result, code = execute(args, app)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    except ImportVerificationError as error:
        print(json.dumps({"error": "import_verification_failed", "import_verification": error.verification}, ensure_ascii=False))
        return 4
    except AlreadyRunningError:
        print(json.dumps({'outcome':'already_running','error_code':'already_running',
                          'message':'已有自动采集任务正在运行'}, ensure_ascii=False))
        return 11
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
        print(json.dumps({"error": type(error).__name__, "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        if app:
            app.close()


if __name__ == "__main__":
    sys.exit(main())
