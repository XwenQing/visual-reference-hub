from __future__ import annotations
import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path
from .config import now
from .storage import atomic_json, FileLock
from .downloader import inspect_image
from .eagle_client import EagleError, ImportVerificationError, item_matches_queue


class PendingQueue:
    def __init__(self, data_dir, client):
        self.root = Path(data_dir) / "pending"
        self.client = client

    def enqueue(self, candidate, folder_id=None):
        if candidate["state"] not in ("variant_resolved", "pending") or not candidate.get("score_id"):
            raise ValueError("Only passed, variant-resolved candidates may be queued")
        path = Path(candidate["download"]["local_path"])
        metadata, _ = inspect_image(path)
        if metadata["sha256"] != candidate["download"]["sha256"]:
            raise ValueError("File changed before enqueue")
        folder = folder_id or candidate["target_folder"]["folder_id"]
        queue_id = "pq_" + hashlib.sha256((candidate["candidate_id"] + "|" + metadata["sha256"] + "|" + folder).encode()).hexdigest()[:24]
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(self.root / ".replay.lock"):
            record_path = self.root / (queue_id + ".json")
            if record_path.exists():
                return json.loads(record_path.read_text(encoding="utf-8"))
            files = self.root / "files"
            files.mkdir(exist_ok=True)
            destination = files / (queue_id + path.suffix)
            tmp = files / (queue_id + ".tmp")
            try:
                with path.open("rb") as source, tmp.open("wb") as target:
                    shutil.copyfileobj(source, target)
                    target.flush()
                    import os
                    os.fsync(target.fileno())
                tmp.replace(destination)
            finally:
                if tmp.exists():
                    tmp.unlink()
            record = {"queue_id": queue_id, "candidate_id": candidate["candidate_id"], "score_id": candidate["score_id"], "local_path": str(destination.resolve()), "sha256": metadata["sha256"], "folder_id": folder, "name": candidate.get("title") or path.stem, "tags": list(dict.fromkeys(candidate["tags"] + ["ac_queue:" + queue_id])), "annotation": candidate["annotation"], "source_url": candidate["source_url"], "queued_at": now(), "retry_count": 0, "status": "pending"}
            atomic_json(record_path, record)
            return record

    def entries(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.root.glob("pq_*.json"))]

    def replay_pending(self, limit=100, dry_run=False):
        if limit < 1:
            raise ValueError("Positive replay limit required")
        with FileLock(self.root / ".replay.lock"):
            entries = [e for e in self.entries() if e["status"] != "replayed_verified"][:limit]
            if dry_run or not entries:
                return {"status": "dry_run" if dry_run else "completed", "replayed_queue_ids": [], "remaining": len(entries)}
            if not self.client.healthcheck()["online"]:
                return {"status": "offline", "replayed_queue_ids": [], "remaining": len(entries)}
            existing = {}
            for folder in {e["folder_id"] for e in entries}:
                for item in self.client.list_items([folder]):
                    for tag in item.get("tags", []):
                        if tag.startswith("ac_queue:"):
                            queue_id = tag[9:]
                            if queue_id in existing and existing[queue_id]["id"] != item["id"]:
                                raise EagleError("Duplicate queue markers; manual reconciliation required")
                            existing[queue_id] = item
            recovered, fresh = [], []
            for entry in entries:
                metadata, _ = inspect_image(entry["local_path"])
                if metadata["sha256"] != entry["sha256"]:
                    raise ValueError("Pending file changed")
                if entry["queue_id"] in existing:
                    if not item_matches_queue(existing[entry["queue_id"]], entry):
                        raise EagleError("Recovered import metadata differs; manual reconciliation required")
                    entry["status"] = "replayed_verified"
                    atomic_json(self.root / (entry["queue_id"] + ".json"), entry)
                    recovered.append(entry["queue_id"])
                elif entry["status"] == "replayed_imported":
                    # An uncertain write is never blindly reissued. Reconcile manually.
                    raise EagleError("Uncertain prior import missing queue marker; manual reconciliation required")
                else:
                    fresh.append(entry)
            if not fresh:
                return {"status": "completed", "replayed_queue_ids": recovered, "recovered_by_marker": recovered}
            expected = dict(Counter(e["folder_id"] for e in fresh))
            try:
                before = self.client.counts(list(expected))
            except TypeError:
                before = self.client.counts()
            for entry in fresh:
                entry["status"] = "replayed_imported"
                entry["retry_count"] += 1
                atomic_json(self.root / (entry["queue_id"] + ".json"), entry)
            self.client.add_from_paths([{"path": e["local_path"], "name": e.get("name") or Path(e["local_path"]).stem, "website": e["source_url"], "annotation": e["annotation"], "tags": e["tags"], "folderId": e["folder_id"]} for e in fresh])
            try:
                verification = self.client.verify_import_counts(before, expected, [e["queue_id"] for e in fresh], {e["queue_id"]: e for e in fresh})
            except ImportVerificationError as error:
                atomic_json(self.root / "last_verification.json", error.verification)
                raise
            for entry in fresh:
                entry["status"] = "replayed_verified"
                atomic_json(self.root / (entry["queue_id"] + ".json"), entry)
            atomic_json(self.root / "last_verification.json", verification)
            return {"status": "completed", "replayed_queue_ids": recovered + [e["queue_id"] for e in fresh], "import_verification": verification}


def replay_pending(queue, limit=100, dry_run=False):
    return queue.replay_pending(limit, dry_run)
