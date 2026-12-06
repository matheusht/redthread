"""Append-only JSONL receipt store with flock, fsync, and torn-tail recovery."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import IO

from .. import api


class ReceiptStore:
    """Durable append-only JSONL receipt log with (tenant, op_id) and rid deduplication."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.committed_ops: set[tuple[str, str]] = set()
        self.spent_rids: set[str] = set()
        self.records: list[dict[str, object]] = []
        self.reload()

    def _sync_unlocked(self, f: IO[bytes]) -> None:
        f.seek(0)
        lines = f.read().splitlines(keepends=True)
        recs, ops, rids, good_end = [], set(), set(), 0
        for idx, raw in enumerate(lines):
            text = raw.rstrip(b"\r\n")
            if not text.strip():
                good_end += len(raw)
                continue
            try:
                doc = json.loads(text.decode("utf-8"))
                if not isinstance(doc, dict):
                    raise ValueError("receipt record must be a JSON object")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                if idx == len(lines) - 1:
                    f.seek(0)
                    f.truncate(good_end)
                    os.fsync(f.fileno())
                    break
                raise ValueError(f"corrupt receipt line {idx + 1}") from exc
            good_end += len(raw)
            recs.append(doc)
            if "tenant" in doc and "op_id" in doc:
                ops.add((str(doc["tenant"]), str(doc["op_id"])))
            if doc.get("rid"):
                rids.add(str(doc["rid"]))
        self.records, self.committed_ops, self.spent_rids = recs, ops, rids

    def reload(self) -> None:
        """Load records from disk, truncating any torn trailing line under flock."""
        if not self.path.exists():
            self.records, self.committed_ops, self.spent_rids = [], set(), set()
            return
        with self.path.open("r+b") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                self._sync_unlocked(f)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    def has_op(self, tenant: str, op_id: str) -> bool:
        return (tenant, op_id) in self.committed_ops

    def has_rid(self, rid: str) -> bool:
        return rid in self.spent_rids

    def append(self, receipt: api.Receipt, *, rid: str | None = None) -> bool:
        """Atomically persist a Receipt if (tenant, op_id) and rid have not been recorded."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+b") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                self._sync_unlocked(f)
                op_key = (receipt.tenant, receipt.op_id)
                if op_key in self.committed_ops or (rid is not None and rid in self.spent_rids):
                    return False
                f.seek(0, os.SEEK_END)
                if f.tell() > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        f.write(b"\n")
                rec: dict[str, object] = {
                    "tenant": receipt.tenant, "op_id": receipt.op_id, "sid": str(receipt.sid),
                    "generation": receipt.generation, "tool": receipt.tool,
                    "args_digest": str(receipt.args_digest), "head_sha": receipt.head_sha,
                    "approver": receipt.approver, **({"rid": rid} if rid is not None else {}),
                }
                f.write(api.canonical_json(rec))
                f.flush()
                os.fsync(f.fileno())
                self.records.append(rec)
                self.committed_ops.add(op_key)
                if rid is not None:
                    self.spent_rids.add(rid)
                return True
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
