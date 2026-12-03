from __future__ import annotations
import json
from collections import Counter
from .config import now
from .contracts import validate
from .storage import atomic_json, atomic_text

COUNTERS = ("discovered", "downloaded", "full_res_inspected", "passed", "rejected", "variant_collapsed", "duplicate_urls_kept", "imported", "queued_pending", "errors")


def build_manifest(config, storage, run_id, compliance=None, health=None, verification=None, replayed=None):
    items = storage.candidates(run_id)
    health = health or {"online": False}
    scores = {json.loads(r[0])["candidate_id"]: json.loads(r[0]) for r in storage.db.execute("SELECT payload FROM scorecards")}
    stats = {}
    for item in items:
        counter = stats.setdefault(item["platform"], dict.fromkeys(COUNTERS, 0))
        state = item["state"]
        counter["discovered"] += 1
        counter["downloaded"] += item["download"]["status"] == "downloaded"
        counter["full_res_inspected"] += item["candidate_id"] in scores
        counter["passed"] += scores.get(item["candidate_id"], {}).get("decision") == "pass"
        counter["rejected"] += state == "rejected"
        counter["variant_collapsed"] += state == "variant_collapsed"
        counter["duplicate_urls_kept"] += item["dedupe_and_variant"]["duplicate_url_detected"]
        counter["imported"] += state in ("imported", "verified")
        counter["queued_pending"] += state == "pending"
        counter["errors"] += state == "failed"
    total = {key: sum(s[key] for s in stats.values()) for key in COUNTERS}
    total["replayed_from_pending"] = len(replayed or [])
    from .collectors.base import PlatformCircuitBreaker
    compliance = compliance or PlatformCircuitBreaker().compliance_status()
    empty_verification = {"pre_import_counts_by_folder": {}, "expected_delta_by_folder": {}, "post_import_counts_by_folder": {}, "actual_delta_by_folder": {}, "verified_item_ids": [], "count_mismatch_detected": False, "mismatch_details": []}
    from .pending_queue import PendingQueue
    pending = PendingQueue(config.data_dir, None).entries()
    mapping_path = config.data_dir / "eagle_mapping.json"
    mapping = json.loads(mapping_path.read_text(encoding="utf-8")) if mapping_path.exists() else {}
    run_pending = [e for e in pending if e["candidate_id"] in {i["candidate_id"] for i in items}]
    root_id = mapping.get("root_folder_id") or config.folders["root_folder"]["id"]
    manifest = {"schema_version": "1.0.0", "run_id": run_id, "schedule_slot": "manual", "started_at": min((i["collected_at"] for i in items), default=now()), "finished_at": now(), "status": "halted_compliance" if compliance["captcha_or_ban_detected"] else "aborted_error" if total["errors"] or (verification or {}).get("count_mismatch_detected") else "completed_with_pending" if total["queued_pending"] else "completed", "environment": {"timezone": "Asia/Shanghai", "mac_online": True, "eagle_api_url": config.pipeline["eagle"]["endpoint"], "eagle_online": health["online"], "root_folder_id": root_id}, "compliance_status": compliance, "platform_stats": stats, "totals": total, "items": [{"candidate_id": i["candidate_id"], "state": i["state"], "source_url": i["source_url"], "duplicate_url_detected": i["dedupe_and_variant"]["duplicate_url_detected"], "score_id": i.get("score_id"), "local_path": i["download"].get("local_path"), "target_folder_id": i.get("target_folder", {}).get("folder_id")} for i in items], "pending_queue": {"pending_dir": str(config.data_dir / "pending"), "items_enqueued": run_pending, "replayed_queue_ids": replayed or []}, "import_verification": verification or empty_verification}
    validate(manifest, config.runtime_schema("manifest"))
    return manifest


def write_report(config, storage, manifest, output=None):
    validate(manifest, config.runtime_schema("manifest"))
    run_id = manifest["run_id"]
    manifest_path = config.data_dir / "manifests" / (run_id + ".json")
    report_path = output or config.data_dir / "reports" / (run_id + ".md")
    distribution = Counter(i.get("target_folder_id") or "unassigned" for i in manifest["items"])
    content = ["# Art Collector " + run_id, ""]
    values = {
        "run_summary": {"status": manifest["status"], "totals": manifest["totals"]},
        "health_and_compliance_status": {"environment": manifest["environment"], "compliance": manifest["compliance_status"]},
        "platform_funnel_metrics": manifest["platform_stats"], "folder_distribution_00_to_07": dict(distribution),
        "post_import_count_verification": manifest["import_verification"], "pending_queue_status": manifest["pending_queue"],
        "rejection_breakdown": {i["candidate_id"]: i.get("rejection_reasons", []) for i in storage.candidates(run_id) if i["state"] == "rejected"},
        "top_scored_highlights": sorted([json.loads(r[0]) for r in storage.db.execute("SELECT payload FROM scorecards") if json.loads(r[0])["run_id"] == run_id], key=lambda s: -s["total_score"])[:5],
        "self_evolution_updates": "See evolution/events.jsonl; no changes to rubric thresholds.",
        "alerts_and_manual_actions": manifest["compliance_status"]["halted_platforms"] + manifest["import_verification"]["mismatch_details"],
    }
    for section in config.pipeline["reporting"]["include_sections"]:
        content.extend(["## " + section, "", "```json", json.dumps(values[section], ensure_ascii=False, indent=2), "```", ""])
    atomic_text(report_path, "\n".join(content))
    manifest["report_path"] = str(report_path)
    atomic_json(manifest_path, manifest)
    storage.save_record("manifests", run_id, manifest)
    return {"manifest_path": str(manifest_path), "report_path": str(report_path)}
