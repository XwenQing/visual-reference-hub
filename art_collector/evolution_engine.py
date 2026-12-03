from __future__ import annotations
import copy
import json
import re
import statistics
import uuid
from pathlib import Path
from .config import now
from .storage import atomic_json, append_jsonl, FileLock

CONSTRAINTS = ["no_captcha_bypass", "no_proxy", "no_cookie_scraping", "no_private_api", "no_author_fabrication", "pass_gate_invariant", "full_res_required", "keep_duplicate_urls", "no_eagle_add_from_url"]
SEED_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")
PLATFORM_LABELS_ZH = {
    "artstation": "ArtStation",
    "pinterest": "Pinterest",
    "x_twitter": "X / Twitter",
    "pixiv": "Pixiv",
    "xiaohongshu": "小红书",
    "weibo": "微博",
    "manual": "人工采集",
}
_SECRET_RE = re.compile(r"(?i)(?:cookie|set-cookie|authorization|bearer|token|api[_-]?key|password|secret|csrftoken|xsrf|sessdata|phpsessid|sub)\s*[=:]\s*[^\s;,&,\"<>]+")
_PATH_RE = re.compile(r"(?:/Users/|/home/|/tmp/|[A-Za-z]:\\)[^\s,，;；]+")


def _clean_text(value: str, limit: int = 80) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ch.isprintable() and ch not in "\r\n\t")
    cleaned = _SECRET_RE.sub("", cleaned)
    cleaned = _PATH_RE.sub("", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _extract_cues(reason: str = "", category: str = "") -> list[str]:
    cues: list[str] = []
    for raw in (category, reason):
        cleaned = _clean_text(raw, limit=120)
        if not cleaned:
            continue
        for part in re.split(r"[,，;；、/|]+", cleaned):
            token = part.strip(" .。!！?？:：")
            if 1 <= len(token) <= 32 and token not in cues:
                cues.append(token)
            if len(cues) >= 6:
                return cues
    return cues


def _normalize_seed_query(term: str) -> str:
    if not isinstance(term, str):
        return ""
    cleaned = re.sub(r"(?i)(?:^|\s)-?filter:\S+", " ", term)
    cleaned = re.sub(r"(?i)\bmin_faves:\d+", " ", cleaned)
    cleaned = re.sub(r'[()"“”\'`]+', " ", cleaned)
    parts = [p.strip() for p in re.split(r"\s+OR\s+", cleaned, flags=re.I) if p.strip()]
    picked = parts[0] if parts else cleaned
    picked = _clean_text(picked, limit=80)
    return picked if len(picked) >= 2 else ""


class GuardrailValidator:
    """Allowlist safe auto mutations; arbitrary nested config edits never auto-apply."""
    def is_safe(self, event):
        mutation = event["mutation"]
        before, after = mutation["before"], mutation["after"]
        target = event["target"]["target_id"]
        size = event["source_signals"]["sample_size"]
        if mutation["mode"] != "auto_applied":
            return True
        if not mutation["bounded_delta_check"]["within_bounds"]:
            return False
        if event["target"]["target_type"] == "source_query" and target.endswith(".weight"):
            return type(before) in (int, float) and type(after) in (int, float) and size >= 20 and .1 <= after <= 3 and abs(after - before) <= .150000001
        if event["target"]["target_type"] == "variant_rule" and target == "phash_max_hamming_distance":
            return type(before) is int and type(after) is int and size >= 10 and 4 <= after <= 10 and abs(after - before) <= 1
        return False

    def validate(self, event):
        event = copy.deepcopy(event)
        safe = self.is_safe(event)
        event["guardrail_check"] = {"immutable_rules_intact": safe, "checked_constraints": CONSTRAINTS[:], "human_approval_required": event["mutation"]["mode"] == "proposed_for_human_review"}
        if not safe:
            event["mutation"]["mode"] = "blocked_by_guardrail"
            event["mutation"]["bounded_delta_check"]["within_bounds"] = False
            event["event_type"] = "guardrail_blocked_mutation"
        return event


def make_event(event_type, target_id, before, after, sample_size=0, mode="logged_only", target_type="rubric_calibration", rationale="Feedback audit", actor="evolution_engine", trigger="manual_cli"):
    return {"schema_version": "1.0.0", "event_id": "evo_" + now()[:10].replace("-", "") + "_" + uuid.uuid4().hex, "timestamp": now(), "event_type": event_type, "actor": actor, "trigger": trigger, "source_signals": {"run_ids": [], "sample_size": sample_size}, "target": {"target_type": target_type, "target_id": target_id, "file_path": "evolution/overrides.json"}, "mutation": {"mode": mode, "before": before, "after": after, "rationale": rationale, "bounded_delta_check": {"within_bounds": True, "bound_rule": "Allowlisted immutable guardrails and bounded deltas"}}, "guardrail_check": {"immutable_rules_intact": True, "checked_constraints": CONSTRAINTS[:], "human_approval_required": False}}


def eagle_diff(before, after):
    old, new = {i["id"]: i for i in before}, {i["id"]: i for i in after}
    common = old.keys() & new.keys()
    return {"moved_folder_count": sum(set(old[k].get("folders", [])) != set(new[k].get("folders", [])) for k in common), "deleted_or_trashed_count": len(old.keys() - new.keys()) + sum(not old[k].get("isDeleted", False) and new[k].get("isDeleted", False) for k in common), "star_rated_count": sum(new[k].get("star", 0) in range(1, 6) and old[k].get("star") != new[k].get("star") for k in common), "manual_user_added_count": sum(not any(t.startswith("ac_queue:") for t in new[k].get("tags", [])) for k in new.keys() - old.keys())}


def bounded_weight(weight, reward, median_reward, sample_size):
    if sample_size < 20:
        return weight
    delta = max(-.15, min(.15, (reward - median_reward) * .3))
    return round(max(.1, min(3., weight + delta)), 6)


def drift_alerts(metrics):
    alerts = []
    if metrics.get("false_positive_rate", 0) > .15:
        alerts.append("User deletion rate exceeds 15%")
    if abs(metrics.get("pass_rate", 0) - metrics.get("baseline_pass_rate", metrics.get("pass_rate", 0))) > .2 and not metrics.get("sources_changed"):
        alerts.append("Pass rate shifted by more than 20%")
    if metrics.get("non_triage_move_rate", 0) > .2:
        alerts.append("Non-triage folder move rate exceeds 20%")
    if metrics.get("golden_agreement", 1) < .85:
        alerts.append("Golden calibration agreement below 85%")
    return alerts


class EvolutionEngine:
    def __init__(self, config):
        self.config = config
        self.root = config.data_dir / "evolution"

    def run(self, items, query_stats=None, metrics=None, variant_feedback=None, lessons=None, apply=False, dry_run=False):
        from .contracts import validate
        with FileLock(self.root / ".engine.lock"):
            snapshot = self.root / "eagle_snapshot.json"
            previous = json.loads(snapshot.read_text(encoding="utf-8")) if snapshot.exists() else None
            diff = eagle_diff(previous if previous is not None else items, items)
            event = make_event("eagle_feedback_sync", "eagle_snapshot", previous, items, len(previous or []))
            event["source_signals"]["eagle_diff"] = diff
            events = [event]
            overrides_path = self.root / "overrides.json"
            overrides = json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.exists() else {}
            pending_overrides = dict(overrides)
            for query, stats in (query_stats or {}).items():
                old = overrides.get(query + ".weight", stats["weight"])
                reward = .6 * stats.get("retention_rate", 0) + .4 * stats.get("full_res_pass_rate", 0) - .5 * stats.get("ai_slop_rate", 0) - .8 * stats.get("captcha_rate", 0)
                new = bounded_weight(old, reward, stats.get("median_reward", .5), stats["sample_size"])
                if new != old:
                    events.append(make_event("query_weight_update", query + ".weight", old, new, stats["sample_size"], "auto_applied" if apply else "proposed_for_human_review", "source_query"))
            feedback = variant_feedback or {}
            if feedback.get("sample_size", 0) >= 10:
                old = overrides.get("phash_max_hamming_distance", self.config.pipeline["dedupe_and_variants"]["phash_max_hamming_distance"])
                delta = 1 if feedback.get("missed_variant", 0) > feedback.get("false_collapse", 0) else -1
                new = max(4, min(10, old + delta))
                events.append(make_event("variant_rule_update", "phash_max_hamming_distance", old, new, feedback["sample_size"], "auto_applied" if apply else "proposed_for_human_review", "variant_rule"))
            alerts = drift_alerts(metrics or {})
            for alert in alerts:
                events.append(make_event("drift_alert", "calibration", None, alert, rationale=alert))
            for lesson in lessons or []:
                events.append(make_event("platform_lesson_recorded", "platform_lesson", None, lesson, target_type="platform_playbook"))
            checked = [GuardrailValidator().validate(e) for e in events]
            for event in checked:
                validate(event, self.config.schemas["evolution_event"])
                if event["mutation"]["mode"] == "auto_applied":
                    pending_overrides[event["target"]["target_id"]] = event["mutation"]["after"]
            if not dry_run:
                snapshot_ref = self.root / "snapshots" / (uuid.uuid4().hex + ".json")
                atomic_json(snapshot_ref, overrides)
                for event in checked:
                    if event["mutation"]["mode"] == "auto_applied":
                        event["rollback_ref"] = str(snapshot_ref)
                    append_jsonl(self.root / "events.jsonl", event)
                for lesson in lessons or []:
                    append_jsonl(self.root / "lessons.jsonl", {"timestamp": now(), "lesson": lesson})
                atomic_json(overrides_path, pending_overrides)
                atomic_json(snapshot, items)
            return {"events": checked, "alerts": alerts, "feedback": diff, "baseline_initialized": previous is None, "overrides": pending_overrides}

    def status(self):
        path = self.root / "overrides.json"
        return {"overrides": json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}, "events_path": str(self.root / "events.jsonl")}

    def _read_overrides(self):
        path = self.root / "overrides.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _read_events(self):
        path = self.root / "events.jsonl"
        if not path.is_file():
            return []
        events = []
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        events.append(event)
                except ValueError:
                    continue
        except OSError:
            return []
        return events

    def _read_preferences_doc(self):
        path = self.root / "preferences.json"
        empty = {"updated_at": None, "history": [], "liked_cues": {}, "disliked_cues": {}, "platform_affinity": {}}
        if not path.is_file():
            return empty
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return empty
            history = data.get("history")
            if not isinstance(history, list):
                history = []
            return {
                "updated_at": data.get("updated_at"),
                "history": [h for h in history if isinstance(h, dict)][-200:],
                "liked_cues": data.get("liked_cues") if isinstance(data.get("liked_cues"), dict) else {},
                "disliked_cues": data.get("disliked_cues") if isinstance(data.get("disliked_cues"), dict) else {},
                "platform_affinity": data.get("platform_affinity") if isinstance(data.get("platform_affinity"), dict) else {},
            }
        except (OSError, ValueError):
            return empty

    def _recompute_preferences(self, history):
        liked_cues = {}
        disliked_cues = {}
        platform_affinity = {}
        for item in history[-200:]:
            vote = item.get("vote")
            platform = str(item.get("platform") or "unknown")[:40]
            if vote not in ("like", "dislike"):
                continue
            bucket = platform_affinity.setdefault(platform, {"likes": 0, "dislikes": 0, "net": 0})
            if vote == "like":
                bucket["likes"] += 1
                bucket["net"] += 1
                target = liked_cues
            else:
                bucket["dislikes"] += 1
                bucket["net"] -= 1
                target = disliked_cues
            for cue in item.get("cues") or []:
                cleaned = _clean_text(str(cue), limit=40)
                if cleaned:
                    target[cleaned] = target.get(cleaned, 0) + 1
        return {
            "updated_at": now(),
            "history": history[-200:],
            "liked_cues": liked_cues,
            "disliked_cues": disliked_cues,
            "platform_affinity": platform_affinity,
        }

    def _append_preference_entry(self, vote: str, platform: str, cues: list[str], reason: str):
        safe_platform = re.sub(r"[^A-Za-z0-9_-]", "", str(platform or "unknown"))[:40] or "unknown"
        safe_cues = [
            c for c in (_clean_text(str(item), limit=32) for item in cues)
            if 1 <= len(c) <= 32 and not c.startswith("ac_")
        ][:8]
        safe_reason = _clean_text(reason, limit=120)
        with FileLock(self.root / ".preferences.lock"):
            doc = self._read_preferences_doc()
            history = list(doc.get("history", []))
            history.append({
                "timestamp": now(),
                "vote": vote,
                "platform": safe_platform,
                "cues": safe_cues,
                "reason": safe_reason,
            })
            updated = self._recompute_preferences(history)
            atomic_json(self.root / "preferences.json", updated, mode=0o600)
        return self.summarize_preferences()

    def record_visual_feedback(self, platform: str, vote: str, reason: str = "", category: str = ""):
        if vote not in ("like", "dislike"):
            return self.summarize_preferences()
        cues = _extract_cues(reason=reason, category=category)
        return self._append_preference_entry(vote, platform, cues, reason)

    def record_curation_feedback(self, source: str, action: str, category: str = "", tags: list[str] | None = None, title: str = ""):
        vote = "dislike" if action == "dislike" else "like" if action in ("like", "star", "curate", "categorize") else ""
        if not vote:
            return self.summarize_preferences()
        cues: list[str] = []
        for raw in [category, *(tags or []), title]:
            if not isinstance(raw, str) or raw.strip().startswith("ac_"):
                continue
            for token in _extract_cues(reason=raw):
                if token not in cues and not token.startswith("ac_"):
                    cues.append(token)
                if len(cues) >= 6:
                    break
            if len(cues) >= 6:
                break
        return self._append_preference_entry(vote, source or "eagle", cues, title or category)

    def clear_preferences(self):
        with FileLock(self.root / ".preferences.lock"):
            empty = {"updated_at": now(), "history": [], "liked_cues": {}, "disliked_cues": {}, "platform_affinity": {}}
            atomic_json(self.root / "preferences.json", empty, mode=0o600)
        return {"cleared": True, "preferences": self.summarize_preferences()}

    def summarize_preferences(self):
        doc = self._read_preferences_doc()
        liked = sorted(doc["liked_cues"].items(), key=lambda kv: (-int(kv[1]), kv[0]))[:12]
        disliked = sorted(doc["disliked_cues"].items(), key=lambda kv: (-int(kv[1]), kv[0]))[:12]
        return {
            "total_feedback": len(doc["history"]),
            "liked_cues": [{"cue": k, "count": int(v)} for k, v in liked],
            "disliked_cues": [{"cue": k, "count": int(v)} for k, v in disliked],
            "platform_affinity": doc["platform_affinity"],
        }

    def _find_seed(self, seed_id: str):
        if not isinstance(seed_id, str) or not SEED_ID_RE.fullmatch(seed_id):
            raise ValueError("无效的种子 ID")
        for platform, p_cfg in self.config.sources.get("platforms", {}).items():
            for seed in p_cfg.get("seeds", []):
                if seed.get("id") == seed_id:
                    return platform, seed
        raise ValueError("未找到指定的采集种子")

    def mutate_seed(self, seed_id: str, action: str):
        from .contracts import validate
        if action not in ("boost", "demote", "cooldown", "activate", "reset"):
            raise ValueError("不支持的种子操作")
        platform, seed = self._find_seed(seed_id)
        with FileLock(self.root / ".engine.lock"):
            overrides_path = self.root / "overrides.json"
            overrides = self._read_overrides()
            pending = dict(overrides)
            w_key = f"seed.{seed_id}.weight"
            s_key = f"seed.{seed_id}.status"
            base_weight = float(seed.get("weight", 1.0))
            base_status = str(seed.get("status", "active"))
            cur_weight = float(overrides.get(w_key, base_weight))
            cur_status = str(overrides.get(s_key, base_status))
            new_weight, new_status = cur_weight, cur_status
            events = []
            snapshot_ref = self.root / "snapshots" / (uuid.uuid4().hex + ".json")
            atomic_json(snapshot_ref, overrides)
            if action == "boost":
                new_weight = round(min(3.0, cur_weight + 0.15), 6)
                pending[w_key] = new_weight
                events.append(make_event("query_weight_update", w_key, cur_weight, new_weight, 0, "logged_only", "source_query", f"人工上调 {platform} 种子权重", actor="human_reviewer", trigger="manual_cli"))
            elif action == "demote":
                new_weight = round(max(0.1, cur_weight - 0.15), 6)
                pending[w_key] = new_weight
                events.append(make_event("query_weight_update", w_key, cur_weight, new_weight, 0, "logged_only", "source_query", f"人工下调 {platform} 种子权重", actor="human_reviewer", trigger="manual_cli"))
            elif action == "cooldown":
                new_status = "cooldown"
                pending[s_key] = new_status
                events.append(make_event("query_retired", s_key, cur_status, new_status, 0, "logged_only", "source_query", f"人工冷却 {platform} 种子", actor="human_reviewer", trigger="manual_cli"))
            elif action == "activate":
                new_status = "active"
                pending[s_key] = new_status
                events.append(make_event("query_explored", s_key, cur_status, new_status, 0, "logged_only", "source_query", f"人工恢复 {platform} 种子", actor="human_reviewer", trigger="manual_cli"))
            elif action == "reset":
                new_weight, new_status = base_weight, base_status
                pending.pop(w_key, None)
                pending.pop(s_key, None)
                events.append(make_event("query_weight_update", w_key, cur_weight, new_weight, 0, "logged_only", "source_query", f"重置 {platform} 种子默认配置", actor="human_reviewer", trigger="manual_cli"))
            checked = [GuardrailValidator().validate(e) for e in events]
            for ev in checked:
                ev["rollback_ref"] = str(snapshot_ref)
                validate(ev, self.config.schemas["evolution_event"])
                append_jsonl(self.root / "events.jsonl", ev)
            atomic_json(overrides_path, pending)
        return {"seed_id": seed_id, "weight": new_weight, "status": new_status}

    def collect_run_signals(self, storage, eagle_items):
        candidates = storage.candidates()
        scorecards = {card.get("score_id"): card for card in storage.scorecards() if isinstance(card, dict)}
        snapshot = self.root / "eagle_snapshot.json"
        previous = []
        if snapshot.is_file():
            try:
                loaded = json.loads(snapshot.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    previous = loaded
            except (OSError, ValueError):
                previous = []
        diff = eagle_diff(previous, eagle_items) if previous else {"moved_folder_count": 0, "deleted_or_trashed_count": 0, "star_rated_count": 0, "manual_user_added_count": 0}
        eagle_urls = {str(i.get("url") or "") for i in eagle_items if isinstance(i, dict) and i.get("url")}
        seed_buckets = {}
        total_passed, total_scored = 0, 0
        for cand in candidates:
            card = scorecards.get(cand.get("score_id"), {})
            decision = card.get("decision")
            state = cand.get("state")
            is_pass = decision == "pass" or state in ("variant_resolved", "pending", "imported", "verified")
            is_reject = decision == "reject" or state == "rejected"
            if is_pass:
                total_passed += 1
            if is_pass or is_reject:
                total_scored += 1
            qid = (cand.get("discovery_source") or {}).get("query_id")
            if qid:
                seed_buckets.setdefault(qid, []).append((cand, card, is_pass, is_reject))
        query_stats = {}
        rewards = []
        for platform, p_cfg in self.config.sources.get("platforms", {}).items():
            for seed in p_cfg.get("seeds", []):
                sid = seed["id"]
                rows = seed_buckets.get(sid, [])
                if not rows:
                    continue
                n = len(rows)
                passed = sum(1 for _, _, p, _ in rows if p)
                retained = sum(1 for c, _, p, _ in rows if (c.get("source_url") in eagle_urls) or (p and not eagle_urls))
                captcha = sum(1 for c, _, _, _ in rows if (c.get("download") or {}).get("status") == "blocked_captcha")
                ai_slop = sum(1 for c, card, _, _ in rows if any("ai" in str(r).lower() for r in (c.get("rejection_reasons") or []) + (card.get("hard_reject_flags") or [])))
                ret_rate = retained / n
                pass_rate = passed / n
                ai_rate = ai_slop / n
                cap_rate = captcha / n
                rewards.append(0.6 * ret_rate + 0.4 * pass_rate - 0.5 * ai_rate - 0.8 * cap_rate)
                query_stats[f"seed.{sid}"] = {
                    "weight": float(seed.get("weight", 1.0)),
                    "sample_size": n,
                    "retention_rate": round(ret_rate, 4),
                    "full_res_pass_rate": round(pass_rate, 4),
                    "ai_slop_rate": round(ai_rate, 4),
                    "captcha_rate": round(cap_rate, 4),
                }
        median_reward = statistics.median(rewards) if len(rewards) >= 2 else 0.5
        for stats in query_stats.values():
            stats["median_reward"] = median_reward
        prev_len = len(previous)
        pass_rate = round(total_passed / total_scored, 4) if total_scored else 1.0
        metrics = {
            "pass_rate": pass_rate,
            "baseline_pass_rate": pass_rate,
            "false_positive_rate": round(min(1.0, diff["deleted_or_trashed_count"] / prev_len), 4) if prev_len else 0.0,
            "non_triage_move_rate": round(min(1.0, diff["moved_folder_count"] / prev_len), 4) if prev_len else 0.0,
        }
        return query_stats, metrics

    def build_observatory(self, storage, eagle_items=None):
        overrides = self._read_overrides()
        events = self._read_events()
        candidates = storage.candidates()
        scorecards = {card.get("score_id"): card for card in storage.scorecards() if isinstance(card, dict)}
        manifests_dir = self.config.data_dir / "manifests"
        manifest_runs_by_platform = {}
        if manifests_dir.is_dir():
            for mf_path in manifests_dir.glob("*.json"):
                if not mf_path.resolve().is_relative_to(manifests_dir.resolve()):
                    continue
                try:
                    mf = json.loads(mf_path.read_text(encoding="utf-8"))
                    if isinstance(mf, dict):
                        rid = mf.get("run_id")
                        for plat in (mf.get("by_platform") or {}):
                            manifest_runs_by_platform.setdefault(plat, set()).add(rid)
                except (OSError, ValueError):
                    continue

        plat_stats = {}
        for plat in self.config.sources.get("platforms", {}):
            plat_stats[plat] = {"runs": set(manifest_runs_by_platform.get(plat, ())), "discovered": 0, "passed": 0, "rejected": 0, "imported": 0, "scores": []}
        seed_stats = {}
        total_passed, total_scored = 0, 0
        for cand in candidates:
            plat = cand.get("platform") or "manual"
            if plat not in plat_stats:
                plat_stats[plat] = {"runs": set(manifest_runs_by_platform.get(plat, ())), "discovered": 0, "passed": 0, "rejected": 0, "imported": 0, "scores": []}
            bucket = plat_stats[plat]
            bucket["discovered"] += 1
            if cand.get("run_id"):
                bucket["runs"].add(cand["run_id"])
            card = scorecards.get(cand.get("score_id"), {})
            decision = card.get("decision")
            state = cand.get("state")
            is_pass = decision == "pass" or state in ("variant_resolved", "pending", "imported", "verified")
            is_reject = decision == "reject" or state == "rejected"
            if is_pass:
                bucket["passed"] += 1
                total_passed += 1
            if is_reject:
                bucket["rejected"] += 1
            if is_pass or is_reject:
                total_scored += 1
            if state in ("imported", "verified"):
                bucket["imported"] += 1
            if isinstance(card.get("total_score"), (int, float)):
                bucket["scores"].append(float(card["total_score"]))
            qid = (cand.get("discovery_source") or {}).get("query_id")
            if qid:
                sb = seed_stats.setdefault(qid, {"runs": set(), "candidates_found": 0, "passed": 0, "rejected": 0, "scores": []})
                sb["candidates_found"] += 1
                if cand.get("run_id"):
                    sb["runs"].add(cand["run_id"])
                if is_pass:
                    sb["passed"] += 1
                if is_reject:
                    sb["rejected"] += 1
                if isinstance(card.get("total_score"), (int, float)):
                    sb["scores"].append(float(card["total_score"]))

        platform_yield = []
        for plat, b in plat_stats.items():
            scored = b["passed"] + b["rejected"]
            platform_yield.append({
                "platform": plat,
                "label": PLATFORM_LABELS_ZH.get(plat, plat),
                "runs": len(b["runs"]),
                "discovered": b["discovered"],
                "passed": b["passed"],
                "rejected": b["rejected"],
                "imported": b["imported"],
                "pass_rate": round(b["passed"] / scored, 4) if scored else 0.0,
                "avg_score": round(sum(b["scores"]) / len(b["scores"]), 2) if b["scores"] else 0.0,
            })
        platform_yield.sort(key=lambda row: (-row["discovered"], -row["pass_rate"], row["platform"]))

        seed_leaderboard = self._compute_seed_leaderboard(seed_stats, overrides)

        last_diff = {"moved_folder_count": 0, "deleted_or_trashed_count": 0, "star_rated_count": 0, "manual_user_added_count": 0}
        last_sample = 0
        alerts = []
        for ev in events:
            if ev.get("event_type") == "eagle_feedback_sync":
                sig = ev.get("source_signals") or {}
                if isinstance(sig.get("eagle_diff"), dict):
                    last_diff = {
                        "moved_folder_count": int(sig["eagle_diff"].get("moved_folder_count", 0)),
                        "deleted_or_trashed_count": int(sig["eagle_diff"].get("deleted_or_trashed_count", 0)),
                        "star_rated_count": int(sig["eagle_diff"].get("star_rated_count", 0)),
                        "manual_user_added_count": int(sig["eagle_diff"].get("manual_user_added_count", 0)),
                    }
                    last_sample = int(sig.get("sample_size") or 0)
            elif ev.get("event_type") == "drift_alert":
                msg = (ev.get("mutation") or {}).get("after")
                if isinstance(msg, str) and msg:
                    alerts.append(msg)

        recent_events = []
        for ev in reversed(events[-12:]):
            mut = ev.get("mutation") or {}
            before, after = mut.get("before"), mut.get("after")
            if ev.get("event_type") == "eagle_feedback_sync":
                before = f"{len(before)} items" if isinstance(before, list) else ("none" if before is None else before)
                after = f"{len(after)} items" if isinstance(after, list) else ("none" if after is None else after)
            recent_events.append({
                "event_id": ev.get("event_id"),
                "timestamp": ev.get("timestamp"),
                "event_type": ev.get("event_type"),
                "actor": ev.get("actor"),
                "target_id": (ev.get("target") or {}).get("target_id"),
                "mode": mut.get("mode"),
                "before": before,
                "after": after,
                "rationale": mut.get("rationale"),
            })

        return {
            "platform_yield": platform_yield,
            "seed_leaderboard": seed_leaderboard,
            "drift": {
                "pass_rate": round(total_passed / total_scored, 4) if total_scored else 0.0,
                "false_positive_rate": round(min(1.0, last_diff["deleted_or_trashed_count"] / last_sample), 4) if last_sample else 0.0,
                "non_triage_move_rate": round(min(1.0, last_diff["moved_folder_count"] / last_sample), 4) if last_sample else 0.0,
                "alerts": alerts[-10:],
                "last_diff": last_diff,
            },
            "preferences": self.summarize_preferences(),
            "recommended_queries": self.recommend_queries(storage, limit=6, _seed_leaderboard=seed_leaderboard),
            "recent_events": recent_events,
            "overrides": overrides,
        }

    def _compute_seed_leaderboard(self, seed_stats: dict, overrides: dict):
        if not hasattr(self.config, "sources"):
            return []
        seed_leaderboard = []
        for plat, p_cfg in self.config.sources.get("platforms", {}).items():
            for seed in p_cfg.get("seeds", []):
                sid = seed["id"]
                sb = seed_stats.get(sid, {"runs": set(), "candidates_found": 0, "passed": 0, "rejected": 0, "scores": []})
                scored = sb["passed"] + sb["rejected"]
                weight = float(overrides.get(f"seed.{sid}.weight", seed.get("weight", 1.0)))
                status = str(overrides.get(f"seed.{sid}.status", seed.get("status", "active")))
                seed_leaderboard.append({
                    "seed_id": sid,
                    "platform": plat,
                    "platform_label": PLATFORM_LABELS_ZH.get(plat, plat),
                    "term": seed.get("term", ""),
                    "type": seed.get("type", "query"),
                    "weight": round(weight, 4),
                    "base_weight": float(seed.get("weight", 1.0)),
                    "status": status,
                    "runs": len(sb["runs"]),
                    "candidates_found": sb["candidates_found"],
                    "passed": sb["passed"],
                    "rejected": sb["rejected"],
                    "pass_rate": round(sb["passed"] / scored, 4) if scored else 0.0,
                    "avg_score": round(sum(sb["scores"]) / len(sb["scores"]), 2) if sb["scores"] else 0.0,
                })
        seed_leaderboard.sort(key=lambda row: (-row["weight"], -row["pass_rate"], -row["candidates_found"], row["seed_id"]))
        return seed_leaderboard

    def recommend_queries(self, storage=None, limit: int = 6, _seed_leaderboard=None):
        """Synthesize bounded, sanitized search chips from liked preferences and top active seeds."""
        clamped = max(1, min(12, int(limit)))
        prefs = self.summarize_preferences()
        affinity = prefs.get("platform_affinity") or {}
        top_platform = max(
            affinity.items(),
            key=lambda kv: (int(kv[1].get("net", 0)), int(kv[1].get("likes", 0)), kv[0]),
            default=("all", {}),
        )[0] if affinity else "all"

        results: list[dict[str, str]] = []
        seen: set[str] = set()

        def _add(query: str, source: str, label: str, platform: str):
            if len(results) >= clamped or source not in ("preference", "seed"):
                return
            cleaned = _clean_text(query, limit=80)
            if not (2 <= len(cleaned) <= 80):
                return
            key = cleaned.casefold()
            if key in seen:
                return
            seen.add(key)
            results.append({
                "query": cleaned,
                "source": source,
                "label": _clean_text(label, limit=32) or "推荐",
                "platform": re.sub(r"[^A-Za-z0-9_-]", "", str(platform or "all"))[:32] or "all",
            })

        liked = [
            _clean_text(str(item.get("cue") or ""), limit=40)
            for item in prefs.get("liked_cues") or []
            if isinstance(item, dict) and item.get("cue")
        ]
        liked = [c for c in liked if 2 <= len(c) <= 80 and not c.startswith("ac_")]
        pref_cap = min(3, clamped)
        if len(liked) >= 2:
            _add(f"{liked[0]} {liked[1]}", "preference", "偏好组合", top_platform)
        for cue in liked:
            if len(results) >= pref_cap:
                break
            _add(cue, "preference", "高频偏好", top_platform)

        leaderboard = _seed_leaderboard
        if leaderboard is None and hasattr(self.config, "sources"):
            seed_stats = {}
            if storage is not None:
                scorecards = {card.get("score_id"): card for card in storage.scorecards() if isinstance(card, dict)}
                for cand in storage.candidates():
                    qid = (cand.get("discovery_source") or {}).get("query_id")
                    if not qid:
                        continue
                    card = scorecards.get(cand.get("score_id"), {})
                    decision = card.get("decision")
                    state = cand.get("state")
                    is_pass = decision == "pass" or state in ("variant_resolved", "pending", "imported", "verified")
                    is_reject = decision == "reject" or state == "rejected"
                    sb = seed_stats.setdefault(qid, {"runs": set(), "candidates_found": 0, "passed": 0, "rejected": 0, "scores": []})
                    sb["candidates_found"] += 1
                    if cand.get("run_id"):
                        sb["runs"].add(cand["run_id"])
                    if is_pass:
                        sb["passed"] += 1
                    if is_reject:
                        sb["rejected"] += 1
            leaderboard = self._compute_seed_leaderboard(seed_stats, self._read_overrides())

        active_seeds = [row for row in (leaderboard or []) if row.get("status") == "active"]
        # First pass: 1 top active seed per platform for diverse inspiration.
        used_platforms: set[str] = set()
        for pass_idx in (0, 1):
            for row in active_seeds:
                if len(results) >= clamped:
                    break
                plat = row.get("platform") or "all"
                if pass_idx == 0 and plat in used_platforms:
                    continue
                q = _normalize_seed_query(row.get("term", ""))
                if not q:
                    continue
                high_yield = float(row.get("weight", 1.0)) > float(row.get("base_weight", 1.0)) or float(row.get("pass_rate", 0.0)) >= 0.7
                label = "高权重种子" if high_yield else f"{row.get('platform_label') or plat} 推荐"
                before_len = len(results)
                _add(q, "seed", label, plat)
                if len(results) > before_len:
                    used_platforms.add(plat)
        return results
