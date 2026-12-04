from __future__ import annotations
import json
from collections import Counter
from .config import now
from .contracts import validate
from .storage import atomic_json, atomic_text

COUNTERS = ("discovered", "downloaded", "full_res_inspected", "passed", "rejected", "variant_collapsed", "duplicate_urls_kept", "imported", "queued_pending", "errors")
ERROR_FIELDS = ("error_code", "failed_stage", "user_message", "recoverable", "next_action", "run_id", "technical_detail")


def _safe_errors(values, run_id):
    result = []
    for value in values if isinstance(values, list) else []:
        if not isinstance(value, dict):
            continue
        if all(key in value for key in ERROR_FIELDS):
            result.append({"error_code": str(value["error_code"])[:80], "failed_stage": str(value["failed_stage"])[:40],
                           "platform": str(value.get("platform") or "")[:40] or None,
                           "user_message": str(value["user_message"])[:240], "recoverable": bool(value["recoverable"]),
                           "next_action": str(value["next_action"])[:240], "run_id": str(value.get("run_id") or run_id),
                           "technical_detail": str(value["technical_detail"])[:120]})
        else:
            # Old reports kept only platform + exception class. Do not promote
            # arbitrary old values (which could contain signed URLs) to output.
            result.append({"error_code": "legacy_run_error", "failed_stage": "unknown",
                           "platform": str(value.get("platform") or "")[:40] or None,
                           "user_message": "本次运行有一项旧格式错误记录。", "recoverable": True,
                           "next_action": "查看对应运行编号并重新运行。", "run_id": run_id,
                           "technical_detail": "legacy_error_record"})
    return result


def _structured_errors(values, run_id):
    grouped = {}
    for row in _safe_errors(values, run_id):
        key = (row['error_code'], row.get('platform'))
        if key not in grouped:
            kind = "network_diagnostic" if row['error_code'] in {"network_error", "service_offline", "download_fake_ip_blocked", "dns_unresolvable", "media_host_non_public"} else "retry"
            grouped[key] = {"error_code": row["error_code"], "failed_stage": row["failed_stage"],
                            "platform": row.get("platform"), "message": row["user_message"],
                            "recoverable": row["recoverable"], "retryable": row["recoverable"],
                            "next_action": {"kind": kind, "label": row["next_action"], "zone": "D" if kind == "network_diagnostic" else "C"},
                            "count": 0, "run_id": run_id}
        grouped[key]['count'] += 1
    return list(grouped.values())[:50]


def _outcome(total, statuses, errors, compliance, health, verification=None, cancelled=False,
             imported_verified=None, deduped_known=0):
    imported = total["imported"]
    discovered = total["discovered"]
    downloaded = total["downloaded"]
    inspected = total["full_res_inspected"]
    passed = total["passed"]
    pending = total["queued_pending"]
    verification = verification or {}
    if compliance.get("captcha_or_ban_detected"):
        return "halted_compliance", None
    if verification.get("count_mismatch_detected"):
        return "import_verification_failed", None
    if cancelled:
        return "cancelled", None
    selected = statuses
    attempted_good = any(row.get("attempt_state") in {"attempted_ok", "attempted_empty"}
                         or (row.get("attempted") and row.get("status") in {"ok", "empty"}) for row in selected)
    if discovered == 0 and not attempted_good:
        return "access_failed", None
    if discovered and not downloaded:
        return "download_failed", None
    if downloaded and not inspected:
        return "screening_failed", None
    verified = (int(imported_verified) if imported_verified is not None else
                len(verification.get("verified_item_ids", [])) if verification else imported)
    if verified == 0 and pending:
        return "pending_import", None
    failed = any(row.get("attempt_state") in {"attempted_failed", "skipped_unavailable"}
                 or (row.get("attempted") and row.get("status") in {"skipped_auth", "network_error", "rate_limited", "error"})
                 for row in selected) or bool(errors) or pending > 0
    if verified > 0 and failed:
        return "partial_success", None
    if verified > 0:
        return "success", None
    return "no_new_items", ("all_known_duplicates" if deduped_known > 0 or any(row.get("reason_code") == "all_known_duplicates" for row in selected)
                             else "all_filtered_out" if inspected else "no_match")


def build_manifest(config, storage, run_id, compliance=None, health=None, verification=None, replayed=None):
    items = storage.candidates(run_id)
    health = health or {"online": False}
    status_path = config.data_dir / "runs" / (run_id + ".json")
    stored_status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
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
    stored = stored_status
    errors = _safe_errors(stored.get("errors", []), run_id)
    platform_statuses = stored.get("platform_statuses", []) if isinstance(stored.get("platform_statuses"), list) else []
    imported_verified = sum(item["state"] == "verified" for item in items)
    deduped_known = int(stored.get("deduped_known", 0))
    outcome, no_new_reason = _outcome(total, platform_statuses, errors, compliance, health, verification,
                                     imported_verified=imported_verified, deduped_known=deduped_known)
    funnel = {"discovered": total["discovered"], "downloaded": total["downloaded"],
              "inspected": total["full_res_inspected"], "passed": total["passed"],
              "imported_verified": imported_verified,
              "deduped_known": deduped_known,
              "pending_import": total["queued_pending"],
              "replayed_from_pending": total["replayed_from_pending"]}
    structured_errors = _structured_errors(errors, run_id)
    platform_breakdown = []
    for row in platform_statuses:
        pc = stats.get(row.get('platform'), {})
        platform_breakdown.append({"platform": row.get("platform"), "label": row.get("label", row.get("platform")),
                                   "attempt_state": row.get("attempt_state", "not_reached"), "quota": int(row.get("quota", 0)),
                                   "discovered": int(pc.get("discovered", 0)),
                                   "downloaded": int(pc.get("downloaded", 0)),
                                   "inspected": pc.get("full_res_inspected", 0), "passed": pc.get("passed", 0),
                                   "imported_verified": sum(i.get("state") == "verified" and i.get("platform") == row.get("platform") for i in items),
                                   "error_code": (next((e['error_code'] for e in structured_errors if e.get('platform') == row.get('platform') and e.get('failed_stage') == 'download'), None)
                                                  or row.get("reason_code") if row.get("attempt_state") in {"attempted_failed", "skipped_unavailable"} else None),
                                   "next_action": None})
    degraded = any(row.get("attempt_state") in {"attempted_failed", "skipped_unavailable"} for row in platform_statuses)
    if compliance["captcha_or_ban_detected"]:
        status = "halted_compliance"
    elif outcome in {"access_failed", "import_verification_failed", "download_failed", "screening_failed", "cancelled", "error"}:
        status = "aborted_error"
    elif outcome == "pending_import":
        status = "completed_with_pending"
    else:
        status = "completed"
    manifest = {"schema_version": "1.0.0", "run_id": run_id, "schedule_slot": "manual", "started_at": min((i["collected_at"] for i in items), default=now()), "finished_at": now(), "status": status, "outcome": outcome, "no_new_reason": no_new_reason, "funnel": funnel, "platform_breakdown": platform_breakdown, "structured_errors": structured_errors, "degraded": degraded, "errors": errors, "platform_statuses": platform_statuses, "candidate_budget": int(stored.get("candidate_budget", max(1, total["discovered"]))), "strategy": stored.get("strategy", "balanced"), "target_folder": {"folder_id": stored.get("target_folder_id", ""), "folder_name": stored.get("target_folder_name", "")}, "environment": {"timezone": "Asia/Shanghai", "mac_online": True, "eagle_api_url": config.pipeline["eagle"]["endpoint"], "eagle_online": health["online"], "root_folder_id": root_id}, "compliance_status": compliance, "platform_stats": stats, "totals": total, "items": [{"candidate_id": i["candidate_id"], "state": i["state"], "source_url": i["source_url"], "duplicate_url_detected": i["dedupe_and_variant"]["duplicate_url_detected"], "score_id": i.get("score_id"), "local_path": i["download"].get("local_path"), "target_folder_id": i.get("target_folder", {}).get("folder_id")} for i in items], "pending_queue": {"pending_dir": str(config.data_dir / "pending"), "items_enqueued": run_pending, "replayed_queue_ids": replayed or []}, "import_verification": verification or empty_verification}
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
        "run_summary": {"status": manifest["status"], "outcome": manifest["outcome"],
                        "no_new_reason": manifest["no_new_reason"], "totals": manifest["totals"],
                        "funnel": manifest["funnel"], "errors": manifest["errors"],
                        "platform_breakdown": manifest["platform_breakdown"], "structured_errors": manifest["structured_errors"],
                        "platform_statuses": manifest["platform_statuses"]},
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
