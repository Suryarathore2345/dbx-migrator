"""
src/utils/checkpoint.py
========================
Checkpoint manager for resumable migrations.

Saves the status of every migrated resource to a local JSON file.
On restart, the orchestrator skips already-succeeded resources.

File format: {checkpoint_dir}/{migration_id}.json
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Optional

from src.exceptions import CheckpointError
from src.utils.logging import get_logger

log = get_logger(__name__)


class CheckpointManager:
    """
    Persist and retrieve migration progress to/from disk.

    Usage::

        ck = CheckpointManager("logs/checkpoints", "run-20240101")
        ck.mark_done("cluster", "my-cluster", "clusterABCD")
        ck.mark_failed("catalog", "main", "Already exists – check manually")

        if ck.is_done("cluster", "my-cluster"):
            # skip re-migration
            ...
    """

    STATUS_DONE = "done"
    STATUS_FAILED = "failed"

    def __init__(self, checkpoint_dir: str, migration_id: str) -> None:
        self._dir = Path(checkpoint_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._path = self._dir / f"{migration_id}.json"
        self._state: Dict = self._load()

    def _load(self) -> Dict:
        if self._path.exists():
            try:
                with self._path.open() as f:
                    data = json.load(f)
                log.info(f"Loaded checkpoint: {self._path} ({len(data)} entries)")
                return data
            except Exception as exc:
                raise CheckpointError(f"Cannot read checkpoint {self._path}: {exc}") from exc
        return {}

    def _save(self) -> None:
        try:
            with self._path.open("w") as f:
                json.dump(self._state, f, indent=2)
        except Exception as exc:
            raise CheckpointError(f"Cannot write checkpoint {self._path}: {exc}") from exc

    def _key(self, resource_type: str, resource_name: str) -> str:
        return f"{resource_type}::{resource_name}"

    def is_done(self, resource_type: str, resource_name: str) -> bool:
        k = self._key(resource_type, resource_name)
        return self._state.get(k, {}).get("status") == self.STATUS_DONE

    def is_failed(self, resource_type: str, resource_name: str) -> bool:
        k = self._key(resource_type, resource_name)
        return self._state.get(k, {}).get("status") == self.STATUS_FAILED

    def mark_done(
        self,
        resource_type: str,
        resource_name: str,
        target_id: Optional[str] = None,
    ) -> None:
        k = self._key(resource_type, resource_name)
        self._state[k] = {"status": self.STATUS_DONE, "target_id": target_id}
        self._save()

    def mark_failed(
        self,
        resource_type: str,
        resource_name: str,
        error: Optional[str] = None,
    ) -> None:
        k = self._key(resource_type, resource_name)
        self._state[k] = {"status": self.STATUS_FAILED, "error": error}
        self._save()

    def clear(self) -> None:
        """Delete the checkpoint file and reset in-memory state."""
        self._state = {}
        if self._path.exists():
            self._path.unlink()
        log.info("Checkpoint cleared.")

    def summary(self) -> Dict[str, int]:
        done = sum(1 for v in self._state.values() if v.get("status") == self.STATUS_DONE)
        failed = sum(1 for v in self._state.values() if v.get("status") == self.STATUS_FAILED)
        return {"total": len(self._state), "done": done, "failed": failed}
