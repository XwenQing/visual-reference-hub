"""Shared application operations for CLI and stdio MCP."""
from __future__ import annotations
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from .config import now
from .contracts import validate
from .storage import Storage, atomic_json, FileLock
from .collectors.base import PlatformCircuitBreaker, ComplianceError
from .collectors.browser_bridge import load_capture, normalize_capture
from .downloader import Downloader, inspect_image
from .scorer import score_candidate
from .dedupe import mark_duplicate_urls, collapse_variants
from .eagle_client import EagleClient, ImportVerificationError, flatten_folders
from .pending_queue import PendingQueue
from .semantic_search import SemanticSearch
from .evolution_engine import EvolutionEngine
from .reporter import build_manifest, write_report
from .auto_discovery import discover_from_sources
from .auto_screener import auto_screen_candidate


def new_run_id():
    return "run_" + now()[:10].replace("-", "") + "_" + now()[11:16].replace(":", "") + "_" + uuid.uuid4().hex[:8]


class AlreadyRunningError(RuntimeError):
    pass


class RunCancelled(RuntimeError):
    pass


class Application:
    def __init__(self, config, eagle=None):
        self.config = config
        self.eagle = eagle or EagleClient(config.pipeline["eagle"]["endpoint"])
        self.storage = Storage(config.data_dir)
        self.search_index = SemanticSearch(config.data_dir / "search.db")
        self.queue = PendingQueue(config.data_dir, self.eagle)

    def close(self):
        self.search_index.close()
        self.storage.close()

    def healthcheck(self):
        health = self.eagle.healthcheck()
        health.update(data_dir=str(self.config.data_dir), free_disk_bytes=shutil.disk_usage(self.config.data_dir).free)
        health["schema_compatibility_notes"] = self.config.schema_compatibility_notes
        if health["online"]:
            health["discovery"] = self.eagle.init_eagle_folders(self.config.folders, dry_run=True)
            health["folders_complete"] = not health["discovery"]["operations"]
        return health

    def init_eagle(self, dry_run=False):
        result = self.eagle.init_eagle_folders(self.config.folders, dry_run)
        if not dry_run:
            atomic_json(self.config.data_dir / "eagle_mapping.json", result)
        return result

    def collect(self, input_path, run_id=None, platform="all", slot="manual"):
        run_id = run_id or new_run_id()
        export = load_capture(input_path)
        breaker = PlatformCircuitBreaker()
        downloader = Downloader(self.config.data_dir / "staging" / run_id, breaker)
        found, errors = [], []
        with FileLock(self.config.data_dir / ".collect.lock"):
            for entry in export.get("items", []):
                p = entry.get("platform")
                if platform != "all" and p != platform:
                    continue
                if p in breaker.halted_platforms:
                    continue
                candidate = None
                try:
                    breaker.observe(p, entry.get("status", 200), entry.get("page_text", ""))
                    candidate = normalize_capture(entry, run_id)
                    validate(candidate, self.config.runtime_schema("candidate"))
                    if any(i["candidate_id"] == candidate["candidate_id"] for i in self.storage.candidates()):
                        continue
                    self.storage.save_candidate(candidate)
                    downloader.download(candidate)  # XHS is fetched in the same iteration, never deferred.
                    validate(candidate, self.config.runtime_schema("candidate"))
                    self.storage.save_candidate(candidate)
                    found.append(candidate)
                except ComplianceError:
                    if candidate:
                        candidate["state"] = "failed"
                        candidate["download"].update(status="blocked_captcha")
                        self.storage.save_candidate(candidate)
                except (ValueError, OSError, RuntimeError) as error:
                    if candidate:
                        candidate["state"] = "failed"
                        candidate["download"]["status"] = "failed"
                        self.storage.save_candidate(candidate)
                    errors.append({"platform": p, "error": type(error).__name__})
                except Exception as error:
                    # HTTP errors contain signed URLs: persist only class, never request strings.
                    if candidate:
                        candidate["state"] = "failed"
                        self.storage.save_candidate(candidate)
                    errors.append({"platform": p, "error": type(error).__name__})
            mark_duplicate_urls(found, self.storage.url_history)
            for candidate in found:
                self.storage.save_candidate(candidate)
            compliance = breaker.compliance_status()
            atomic_json(self.config.data_dir / "runs" / (run_id + ".json"), {"compliance": compliance, "errors": errors, "schedule_slot": slot})
        result = {"run_id": run_id, "downloaded": len(found), "errors": errors, "compliance_status": compliance}
        result.update(self.report(run_id))
        return result

    def score(self, run_id, reviews):
        candidates = {c["candidate_id"]: c for c in self.storage.candidates(run_id)}
        passed, cards = [], []
        # Resolve and validate the whole review batch before committing score state.
        prepared = []
        reviewed_ids = [review["candidate_id"] for review in reviews]
        if len(reviewed_ids) != len(set(reviewed_ids)):
            raise ValueError("Duplicate candidate reviews in one batch")
        for review in reviews:
            candidate = candidates[review["candidate_id"]]
            self.search_index.validate_item({"id": candidate["candidate_id"], "total_score": 0, "facets": review.get("facets", {})})
            card = score_candidate(candidate, review, self.config)
            prepared.append((candidate, card, review))
        for candidate, card, review in prepared:
            self.storage.save_record("scorecards", card["score_id"], card)
            self.storage.save_candidate(candidate)
            if card["decision"] == "pass":
                if review.get("variant_reason"):
                    candidate["dedupe_and_variant"]["variant_reason"] = review["variant_reason"]
                if review.get("artwork_id"):
                    candidate["dedupe_and_variant"]["variant_group_id"] = review["artwork_id"]
                passed.append(candidate)
            elif card["decision"] == "reject":
                candidate["state"] = "rejected"
                candidate["rejection_reasons"] = card["hard_reject_flags"] or [card["decision_reason"]]
                self.storage.save_candidate(candidate)
            # vlm_pre_score stays scored until an explicit hybrid_verified rescore.
            cards.append(card)
        if passed:
            threshold = EvolutionEngine(self.config).status()["overrides"].get("phash_max_hamming_distance", self.config.pipeline["dedupe_and_variants"]["phash_max_hamming_distance"])
            collapse_variants(passed, threshold)
            for candidate in passed:
                validate(candidate, self.config.runtime_schema("candidate"))
                self.storage.save_candidate(candidate)
        for candidate, card, review in prepared:
            if candidate["state"] == "variant_resolved":
                self.search_index.index({"id": candidate["candidate_id"], "name": candidate.get("title", ""), "source_url": candidate["source_url"], "local_path": candidate["download"]["local_path"], "total_score": card["total_score"], "facets": review.get("facets", {})})
        return {"run_id": run_id, "scorecards": cards, "passed": sum(c["decision"] == "pass" for c in cards)}

    def ingest_local(self, path, review, source_url="", author=None):
        run_id = new_run_id()
        metadata, _ = inspect_image(path)
        candidate = normalize_capture({"platform": "manual", "source_url": source_url, "author": author or {}, "local_path": str(Path(path).resolve()), "content_sha256": metadata["sha256"], "is_original_res": True}, run_id)
        if any(i["candidate_id"] == candidate["candidate_id"] for i in self.storage.candidates()):
            raise ValueError("Local candidate already exists; use its run ID")
        self.storage.save_candidate(candidate)
        destination = self.config.data_dir / "staging" / run_id / (candidate["candidate_id"] + Path(path).suffix)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        metadata["local_path"] = str(destination.resolve())
        candidate["download"] = dict(metadata, status="downloaded", is_original_res=True)
        candidate["state"] = "downloaded"
        mark_duplicate_urls([candidate], self.storage.url_history)
        self.storage.save_candidate(candidate)
        result = self.score(run_id, [dict(review, candidate_id=candidate["candidate_id"])])
        result["import"] = self.import_run(run_id)
        result.update(self.report(run_id))
        return result

    def import_run(self, run_id, dry_run=False):
        candidates = [c for c in self.storage.candidates(run_id) if c["state"] in ("variant_resolved", "pending")]
        mapping_path = self.config.data_dir / "eagle_mapping.json"
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))["folders"] if mapping_path.exists() else {}
        status_path = self.config.data_dir / 'runs' / (run_id + '.json')
        run_status = json.loads(status_path.read_text(encoding='utf-8')) if status_path.exists() else {}
        target_folder_id = run_status.get('target_folder_id', '')
        if dry_run:
            return {"dry_run": True, "candidates": [c["candidate_id"] for c in candidates]}
        for candidate in candidates:
            row = self.storage.db.execute("SELECT payload FROM scorecards WHERE id=?", (candidate.get("score_id"),)).fetchone()
            if not row:
                raise ValueError("Missing scorecard")
            card = json.loads(row[0])
            validate(card, self.config.schemas["score"])
            if card["decision"] != "pass":
                raise ValueError("Only passed items can be imported")
            code = candidate["target_folder"]["folder_code"]
            queue_entry = self.queue.enqueue(candidate, target_folder_id or mapping.get(code))
            if candidate["state"] == "variant_resolved":
                candidate["state"] = "pending"
                self.storage.save_candidate(candidate)
        result = self.replay_pending()
        return result

    def replay_pending(self, limit=100, dry_run=False):
        try:
            result = self.queue.replay_pending(limit, dry_run)
        except ImportVerificationError as error:
            self._record_verification(error.verification)
            raise
        if not dry_run:
            self.reconcile_queue_states()
            if result.get("import_verification"):
                self._record_verification(result["import_verification"], result["replayed_queue_ids"])
        return result

    def _record_verification(self, verification, queue_ids=None):
        candidates = {c["candidate_id"]: c for c in self.storage.candidates()}
        affected = {candidates[e["candidate_id"]]["run_id"] for e in self.queue.entries() if e["candidate_id"] in candidates and (e["queue_id"] in queue_ids if queue_ids is not None else e["status"] == "replayed_imported")}
        for run_id in affected:
            path = self.config.data_dir / "runs" / (run_id + ".json")
            status = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            status["verification"] = verification
            status["replayed_queue_ids"] = queue_ids or []
            atomic_json(path, status)

    def reconcile_queue_states(self):
        by_id = {c["candidate_id"]: c for c in self.storage.candidates()}
        for entry in self.queue.entries():
            candidate = by_id.get(entry["candidate_id"])
            if entry["status"] == "replayed_verified" and candidate:
                if candidate["state"] == "pending":
                    candidate["state"] = "imported"
                    self.storage.save_candidate(candidate)
                if candidate["state"] == "imported":
                    candidate["state"] = "verified"
                    self.storage.save_candidate(candidate)

    def auto_run(self, platforms=None, query="", limit=10, slot="manual", dry_run=False, clients=None, downloader_client=None, vlm_reviewer=None, target_folder_id="", candidate_budget=None, strategy="balanced", run_id=None, cancel_event=None, progress_callback=None, _lock_acquired=False):
        run_id = run_id or new_run_id()
        if not re.fullmatch(r'[\w-]{1,100}', run_id):
            raise ValueError('自动采集运行 ID 无效')
        progress_path = self.config.data_dir / 'runs' / (run_id + '.progress.json')
        progress_path.parent.mkdir(parents=True, exist_ok=True)
        progress_lock = threading.Lock()
        started = now()
        initial = {'run_id':run_id,'state':'running','stage':'replay','current_platform':None,
            'funnel':{'discovered':0,'downloaded':0,'inspected':0,'passed':0,'imported_verified':0,
                      'deduped_known':0,'pending_import':0,'replayed_from_pending':0},
            'platform_breakdown':[],'started_at':started,'updated_at':started,'finished_at':None,
            'cancel_requested':False,'result':None}
        def persist(delta):
            if progress_callback:
                progress_callback(delta)
            else:
                with progress_lock:
                    current = json.loads(progress_path.read_text(encoding='utf-8')) if progress_path.is_file() else {}
                    current.update(delta)
                    current.update(run_id=run_id, updated_at=now())
                    atomic_json(progress_path, current)
        def invoke():
            try:
                if not progress_path.is_file():
                    atomic_json(progress_path, initial)
                heartbeat_stop = threading.Event()
                def heartbeat():
                    while not heartbeat_stop.wait(3):
                        try:
                            persist({})
                        except Exception:
                            continue
                heartbeat_thread = threading.Thread(target=heartbeat, name='auto-run-progress-heartbeat', daemon=True)
                heartbeat_thread.start()
                try:
                    result = self._auto_run_impl(platforms, query, limit, slot, dry_run, clients, downloader_client,
                                                vlm_reviewer, target_folder_id, candidate_budget, strategy, run_id,
                                                cancel_event, persist)
                    if progress_callback is None:
                        persist({'state':'completed','stage':'report','finished_at':now(),'result':result,
                                 'funnel':result.get('funnel'),'platform_breakdown':result.get('platform_breakdown',[])})
                    return result
                except RunCancelled:
                    if progress_callback is None:
                        persist({'state':'cancelled','stage':'report','finished_at':now()})
                    raise
                except Exception:
                    if progress_callback is None:
                        persist({'state':'failed','stage':'report','finished_at':now()})
                    raise
                finally:
                    heartbeat_stop.set()
                    heartbeat_thread.join(timeout=1)
            except Exception:
                raise
        if _lock_acquired:
            return invoke()
        try:
            with FileLock(self.config.data_dir / '.auto_run.lock'):
                return invoke()
        except RuntimeError as exc:
            if 'Another process holds' in str(exc):
                raise AlreadyRunningError('已有自动采集任务正在运行') from None
            raise

    def _auto_run_impl(self, platforms, query, limit, slot, dry_run, clients, downloader_client,
                       vlm_reviewer, target_folder_id, candidate_budget, strategy, run_id,
                       cancel_event, progress_callback):
        """Autonomous end-to-end daily run: replay pending, discover, download, screen/classify, and import to Eagle."""
        deadline = time.monotonic() + 180
        def stage(name, current_platform=None, extra=None):
            if cancel_event is not None and cancel_event.is_set():
                raise RunCancelled('自动采集已按请求停止')
            if time.monotonic() >= deadline:
                raise TimeoutError('自动采集超过整体运行时限')
            if progress_callback:
                progress_callback({'run_id': run_id, 'state': 'running', 'stage': name,
                                   'current_platform': current_platform, 'updated_at': now(), **(extra or {})})
        stage('replay')
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('每次收图数量应为 1 到 100')
        if candidate_budget is None:
            candidate_budget = limit
        if isinstance(candidate_budget, bool) or not isinstance(candidate_budget, int) or not limit <= candidate_budget <= 100:
            raise ValueError('候选预算应不小于目标数量且不超过 100')
        if strategy not in {'balanced', 'priority_fill'}:
            raise ValueError('未知的平台发现策略')
        target_folder_id = target_folder_id.strip()
        if target_folder_id and not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', target_folder_id):
            raise ValueError('指定的 Eagle 文件夹 ID 无效')
        target_folder_name = target_folder_id
        health = self.eagle.healthcheck()
        if target_folder_id and health.get('online'):
            folder = next((f for f in flatten_folders(self.eagle.list_folders()) if f.get('id') == target_folder_id), None)
            if folder is None:
                raise ValueError('指定的 Eagle 文件夹不存在')
            target_folder_name = folder['name']
        replayed_prior = []
        if health.get("online"):
            mapping_path = self.config.data_dir / "eagle_mapping.json"
            if not mapping_path.is_file() and not target_folder_id:
                self.init_eagle(dry_run=False)
            if any(e.get("status") != "replayed_verified" for e in self.queue.entries()):
                try:
                    prior = self.replay_pending(limit=100, dry_run=False)
                    replayed_prior = list(prior.get("replayed_queue_ids", []))
                except ImportVerificationError:
                    raise
                except Exception:
                    pass

        stage('discovery')
        existing = self.storage.candidates()
        known_ids = {c["candidate_id"] for c in existing}
        known_urls = {(c.get("source_url", ""), c.get("image_url", "")) for c in existing}
        discovery = discover_from_sources(
            self.config,
            platforms=platforms,
            query=query,
            limit=limit,
            candidate_budget=candidate_budget,
            strategy=strategy,
            known_candidate_ids=known_ids,
            known_url_pairs=known_urls,
            clients=clients,
            cancel_event=cancel_event,
            deadline=deadline,
            progress_callback=lambda platform: progress_callback({'run_id': run_id, 'state': 'running',
                'stage': 'discovery', 'current_platform': platform, 'updated_at': now()}) if progress_callback else None,
        )
        deduped_known = int(discovery.get('deduped_known', 0))

        def progress_snapshot(stage_name):
            candidates = self.storage.candidates(run_id)
            ids = {candidate['candidate_id'] for candidate in candidates}
            cards = [card for card in self.storage.scorecards() if card.get('candidate_id') in ids]
            card_map = {card.get('candidate_id'): card for card in cards}
            breakdown = []
            for row in discovery.get('platform_statuses', []):
                source = [candidate for candidate in candidates if candidate.get('platform') == row.get('platform')]
                source_cards = [card_map.get(candidate['candidate_id'], {}) for candidate in source]
                breakdown.append({'platform':row.get('platform'),'label':row.get('label'),
                    'attempt_state':row.get('attempt_state','not_reached'),'quota':row.get('quota',0),
                    'discovered':row.get('found',0),
                    'downloaded':sum(c.get('download',{}).get('status') == 'downloaded' for c in source),
                    'inspected':sum(bool(card) for card in source_cards),
                    'passed':sum(card.get('decision') == 'pass' for card in source_cards),
                    'imported_verified':sum(c.get('state') == 'verified' for c in source),
                    'error_code':row.get('reason_code'), 'next_action':None})
            funnel = {'discovered':len(discovery.get('entries', [])),
                'downloaded':sum(c.get('download',{}).get('status') == 'downloaded' for c in candidates),
                'inspected':sum(bool(card_map.get(c['candidate_id'])) for c in candidates),
                'passed':sum(card_map.get(c['candidate_id'], {}).get('decision') == 'pass' for c in candidates),
                'imported_verified':sum(c.get('state') == 'verified' for c in candidates),
                'deduped_known':deduped_known,
                'pending_import':sum(c.get('state') == 'pending' for c in candidates),
                'replayed_from_pending':len(replayed_prior)}
            if progress_callback:
                progress_callback({'run_id':run_id,'state':'running','stage':stage_name,
                    'current_platform':None,'funnel':funnel,'platform_breakdown':breakdown,'updated_at':now()})
            return funnel, breakdown

        stage('download', extra={'funnel':{'discovered':len(discovery.get('entries',[])),
            'downloaded':0,'inspected':0,'passed':0,'imported_verified':0,
            'deduped_known':deduped_known,'pending_import':0,'replayed_from_pending':len(replayed_prior)},
            'platform_breakdown':[{'platform':r.get('platform'),'label':r.get('label'),
                'attempt_state':r.get('attempt_state','not_reached'),'quota':r.get('quota',0),
                'discovered':r.get('found',0),'downloaded':0,'inspected':0,'passed':0,
                'imported_verified':0,'error_code':r.get('reason_code'),'next_action':None}
                for r in discovery.get('platform_statuses',[])]})
        breaker = PlatformCircuitBreaker()
        downloader = Downloader(self.config.data_dir / "staging" / run_id, breaker, client=downloader_client)
        found, errors = [], []
        with FileLock(self.config.data_dir / ".collect.lock"):
            for entry in discovery["entries"]:
                if cancel_event is not None and cancel_event.is_set():
                    raise RunCancelled('自动采集已按请求停止')
                if time.monotonic() >= deadline:
                    raise TimeoutError('自动采集超过整体运行时限')
                p = entry.get("platform", "manual")
                if p in breaker.halted_platforms:
                    continue
                candidate = None
                try:
                    breaker.observe(p, entry.get("status", 200), entry.get("page_text", ""))
                    candidate = normalize_capture(entry, run_id)
                    validate(candidate, self.config.runtime_schema("candidate"))
                    if candidate["candidate_id"] in known_ids:
                        deduped_known += 1
                        continue
                    known_ids.add(candidate["candidate_id"])
                    # `limit` caps actual downloads and downstream accepted items;
                    # discovery can still use the larger, explicit candidate pool.
                    if len(found) >= limit:
                        continue
                    self.storage.save_candidate(candidate)
                    downloader.download(candidate)
                    validate(candidate, self.config.runtime_schema("candidate"))
                    self.storage.save_candidate(candidate)
                    found.append(candidate)
                except ComplianceError:
                    if candidate:
                        candidate["state"] = "failed"
                        candidate["download"].update(status="blocked_captcha")
                        self.storage.save_candidate(candidate)
                except (ValueError, OSError, RuntimeError) as error:
                    if candidate:
                        candidate["state"] = "failed"
                        candidate["download"]["status"] = "failed"
                        self.storage.save_candidate(candidate)
                    if getattr(error, 'error', None):
                        errors.append({**error.error, "platform": p})
                    else:
                        errors.append({"error_code": "candidate_processing_error", "failed_stage": "download", "platform": p,
                                       "user_message": "候选图片未能完成下载处理。", "recoverable": True,
                                       "next_action": "检查来源地址和网络后重试。", "run_id": run_id,
                                       "technical_detail": type(error).__name__})
                except Exception as error:
                    if candidate:
                        candidate["state"] = "failed"
                        self.storage.save_candidate(candidate)
                    errors.append({"error_code": "candidate_processing_error", "failed_stage": "download", "platform": p,
                                   "user_message": "候选图片未能完成下载处理。", "recoverable": True,
                                   "next_action": "检查来源地址和网络后重试。", "run_id": run_id,
                                   "technical_detail": type(error).__name__})

            if discovery.get("inbox_consumed") and not dry_run:
                inbox_path = Path(discovery["inbox_path"])
                if inbox_path.is_file():
                    inbox_path.rename(inbox_path.with_name(f"session.processed.{run_id}.json"))

            mark_duplicate_urls(found, self.storage.url_history)
            for candidate in found:
                self.storage.save_candidate(candidate)
            compliance = breaker.compliance_status()
            platform_statuses = discovery.get('platform_statuses', [])
            for row in platform_statuses:
                if not row.get('attempted'):
                    continue
                source_candidates = [c for c in self.storage.candidates(run_id) if c.get('platform') == row.get('platform')]
                row['downloaded'] = sum(c.get('download', {}).get('status') == 'downloaded' for c in source_candidates)
                row['imported'] = 0
                failed_downloads = sum(c.get('download', {}).get('status') == 'failed' for c in source_candidates)
                if failed_downloads and row['status'] == 'ok':
                    row['status'] = 'error'
                    row['reason_code'] = 'download_failed'
                    row['attempt_state'] = 'attempted_failed'
                    row['note'] = '部分候选图片未能下载' if row['downloaded'] else '该来源发现候选，但下载未成功'
            for row in platform_statuses:
                if row.get('attempted') and row.get('status') in {'network_error', 'skipped_auth', 'rate_limited', 'error'}:
                    if not any(e.get('error_code') == row.get('reason_code') and e.get('failed_stage') == 'discovery' and e.get('platform') == row.get('platform') for e in errors):
                        errors.append({"error_code": row.get('reason_code') or row['status'], "failed_stage": "discovery",
                                       "user_message": str(row.get('note') or '平台来源暂时无法访问')[:240],
                                       "recoverable": True,
                                       "next_action": "检查平台登录、服务状态或网络后重试。",
                                       "run_id": run_id, "platform": row.get('platform'),
                                       "technical_detail": row.get('reason_code') or row['status']})
            atomic_json(
                self.config.data_dir / "runs" / (run_id + ".json"),
                {
                    "compliance": compliance,
                    "errors": errors,
                    "schedule_slot": slot,
                    "platform_statuses": platform_statuses,
                    "target_folder_id": target_folder_id,
                    "target_folder_name": target_folder_name,
                    "candidate_budget": candidate_budget,
                    "strategy": strategy,
                    "dry_run": dry_run,
                },
            )

        progress_snapshot('screening')
        stage('screening')
        reviews = []
        meta_by_id = discovery["meta_by_id"]
        for candidate in found:
            if cancel_event is not None and cancel_event.is_set():
                raise RunCancelled('自动采集已按请求停止')
            if time.monotonic() >= deadline:
                raise TimeoutError('自动采集超过整体运行时限')
            try:
                reviews.append(auto_screen_candidate(candidate, self.config,
                                                     meta=meta_by_id.get(candidate["candidate_id"]),
                                                     vlm_reviewer=vlm_reviewer))
            except Exception as error:
                candidate['state'] = 'failed'
                self.storage.save_candidate(candidate)
                errors.append({"error_code": "screen_failed", "failed_stage": "screen", "platform": candidate.get('platform'),
                               "user_message": "已下载图片未能完成自动筛选。", "recoverable": True,
                               "next_action": "保留本地原图后，可检查筛选器并重新运行。", "run_id": run_id,
                               "technical_detail": type(error).__name__})
        review_by_id = {r["candidate_id"]: r for r in reviews}
        try:
            score_res = self.score(run_id, reviews) if reviews else {"run_id": run_id, "scorecards": [], "passed": 0}
        except Exception as error:
            score_res = {"run_id": run_id, "scorecards": [], "passed": 0}
            errors.append({"error_code": "screen_failed", "failed_stage": "screen",
                           "user_message": "图片检查结果无法写入筛选记录。", "recoverable": True,
                           "next_action": "检查本机数据目录权限和筛选配置后重试。", "run_id": run_id,
                           "technical_detail": type(error).__name__})
        card_by_id = {c["candidate_id"]: c for c in score_res.get("scorecards", [])}
        if target_folder_id:
            for candidate in self.storage.candidates(run_id):
                card = card_by_id.get(candidate['candidate_id'], {})
                candidate['target_folder'] = {'folder_code': '00', 'folder_id': target_folder_id, 'folder_name': target_folder_name}
                if card.get('decision') == 'pass' and isinstance(card.get('classification'), dict):
                    card['classification'].update(primary_folder_code='00', primary_folder_id=target_folder_id)
                    validate(card, self.config.schemas['score'])
                    self.storage.save_record('scorecards', card['score_id'], card)
                validate(candidate, self.config.runtime_schema('candidate'))
                self.storage.save_candidate(candidate)

        progress_snapshot('import')
        stage('import')
        import_res = {"status": "skipped", "replayed_queue_ids": []}
        if not dry_run and any(c["state"] in ("variant_resolved", "pending") for c in self.storage.candidates(run_id)):
            try:
                import_res = self.import_run(run_id)
            except ImportVerificationError as error:
                errors.append({"error_code": "import_verification_failed", "failed_stage": "import",
                               "user_message": "Eagle 入库数量核验未通过。", "recoverable": True,
                               "next_action": "检查 Eagle 连接和目标合集后重试补导。", "run_id": run_id,
                               "technical_detail": "count_verification_mismatch"})
                import_res = {"status": "failed", "replayed_queue_ids": []}
            except Exception as error:
                errors.append({"error_code": "import_failed", "failed_stage": "import",
                               "user_message": "筛选通过的图片未能写入 Eagle。", "recoverable": True,
                               "next_action": "检查 Eagle 是否运行以及目标合集是否可用。", "run_id": run_id,
                               "technical_detail": type(error).__name__})
                import_res = {"status": "failed", "replayed_queue_ids": []}

        run_status_path = self.config.data_dir / "runs" / (run_id + ".json")
        run_status = json.loads(run_status_path.read_text(encoding="utf-8")) if run_status_path.exists() else {}
        run_candidates = self.storage.candidates(run_id)
        platform_statuses = run_status.get('platform_statuses', [])
        global_screen_failure = any(e.get('failed_stage') == 'screen' and not e.get('platform') for e in errors)
        for row in platform_statuses:
            if not row.get('attempted'):
                continue
            source_candidates = [c for c in run_candidates if c.get('platform') == row.get('platform')]
            row['downloaded'] = sum(c.get('download', {}).get('status') == 'downloaded' for c in source_candidates)
            row['imported'] = sum(c.get('state') == 'verified' for c in source_candidates)
            if (global_screen_failure and row['downloaded']) or any(e.get('failed_stage') == 'screen' and e.get('platform') == row.get('platform') for e in errors):
                row['status'] = 'error'
                row['reason_code'] = 'screen_failed'
                row['attempt_state'] = 'attempted_failed'
                row['note'] = '图片下载成功，但筛选阶段失败'
        run_status.update(errors=errors, platform_statuses=platform_statuses, deduped_known=deduped_known,
                          candidate_budget=candidate_budget, strategy=strategy, dry_run=dry_run)
        atomic_json(run_status_path, run_status)

        progress_snapshot('verification')
        stage('verification')
        report_res = self.report(run_id)
        manifest_path = Path(report_res["manifest_path"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        run_candidates = self.storage.candidates(run_id)
        imported_items = []
        folder_deltas = {}
        for c in run_candidates:
            if c["state"] not in ("imported", "verified", "pending", "variant_resolved"):
                continue
            tf = c.get("target_folder") or {}
            code = tf.get("folder_code", "00")
            fname = tf.get("folder_name", code)
            fid = tf.get("folder_id", "")
            card = card_by_id.get(c["candidate_id"], {})
            review = review_by_id.get(c["candidate_id"], {})
            imported_items.append(
                {
                    "candidate_id": c["candidate_id"],
                    "title": c.get("title") or Path(c["download"]["local_path"]).stem,
                    "author": (c.get("author") or {}).get("name", ""),
                    "platform": c.get("platform"),
                    "source_url": c.get("source_url", ""),
                    "local_path": c["download"].get("local_path"),
                    "state": c["state"],
                    "folder_code": code,
                    "folder_name": fname,
                    "folder_id": fid,
                    "total_score": card.get("total_score"),
                    "facets": review.get("facets", {}),
                }
            )
            bucket = folder_deltas.setdefault(code, {"folder_code": code, "folder_id": fid, "folder_name": fname, "count": 0})
            bucket["count"] += 1

        eagle_counts = {}
        if self.eagle.healthcheck().get("online"):
            try:
                mapping_path = self.config.data_dir / "eagle_mapping.json"
                mapping = json.loads(mapping_path.read_text(encoding="utf-8"))["folders"] if mapping_path.exists() else {}
                daily_fids = [mapping.get(folder["code"], folder["id"]) for folder in self.config.folders["folders"]]
                try:
                    raw_counts = self.eagle.counts(daily_fids)
                except TypeError:
                    raw_counts = self.eagle.counts()
                for folder in self.config.folders["folders"]:
                    fid = mapping.get(folder["code"], folder["id"])
                    eagle_counts[folder["code"]] = {
                        "folder_id": fid,
                        "folder_name": folder["name"],
                        "count": int(raw_counts.get(fid, 0)),
                    }
            except Exception:
                pass

        stage('report')
        return {
            "run_id": run_id,
            "target_folder_id": target_folder_id,
            "target_folder_name": target_folder_name,
            "target_folder": {"folder_id": target_folder_id, "folder_name": target_folder_name},
            "status": manifest["status"],
            "totals": manifest["totals"],
            "replayed_prior_ids": replayed_prior,
            "platform_statuses": manifest.get("platform_statuses", []),
            "folder_deltas": list(folder_deltas.values()),
            "imported_items": imported_items,
            "eagle_counts": eagle_counts,
            "import_status": import_res.get("status"),
            "import_verification": manifest.get("import_verification", {}),
            "errors": errors,
            "outcome": manifest.get("outcome"),
            "no_new_reason": manifest.get("no_new_reason"),
            "platform_breakdown": manifest.get("platform_breakdown", []),
            "structured_errors": manifest.get("structured_errors", []),
            "degraded": manifest.get("degraded", False),
            "empty_reason": manifest.get("no_new_reason"),
            "funnel": manifest.get("funnel"),
            "candidate_budget": candidate_budget,
            "strategy": strategy,
            "compliance_status": compliance,
            "manifest_path": report_res["manifest_path"],
            "report_path": report_res["report_path"],
        }

    def report(self, run_id, output=None):
        status_path = self.config.data_dir / "runs" / (run_id + ".json")
        status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
        manifest = build_manifest(self.config, self.storage, run_id, status.get("compliance"), health=self.eagle.healthcheck(), verification=status.get("verification"), replayed=status.get("replayed_queue_ids"))
        manifest["schedule_slot"] = status.get("schedule_slot", "manual")
        if status.get("errors") and manifest["status"] != "halted_compliance":
            manifest["status"] = "aborted_error"
        return write_report(self.config, self.storage, manifest, output)
