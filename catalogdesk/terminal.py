"""阅览终端：独立持有文件、馆别、权限与缓存，先核验后开放。

选择的核验路线是题目给出的第二种——**逐章核对、陆续进入已读范围**：

- 签收凭件先经信任锚验签，其章指纹/章界/批准链成为可信基准；
- 每一章用自己的字节指纹核对（来自已接收整卷切片，或来自内容寻址缓存），
  通过即进入该终端当前获准的可读范围，不必等齐整卷；
- 整卷字节到达后再做 ``bundle_sha256`` / ``manifest_sha256`` 端到端绑定，
  以及全章重组正文区哈希；
- 任何指纹不符的章节进入 ``pending_check``（待核查），绝不以已确认作品开放；
- 只有真正打开正文时才追加一条终端签名的读取回执和开放史，重启后仍在。

终端状态全部落在自己的目录里，与编录服务、借出机进程分离。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .bundle import check_bundle, parse_bundle
from .kiosk import KioskPackage, TransferInterrupted
from .receipts import (
    build_read_receipt,
    receipt_binding_errors,
    verify_reading_license,
    verify_signoff_receipt,
)
from .trust import TrustStore
from .util import (
    append_jsonl,
    ensure_dir,
    now_iso,
    read_json,
    read_jsonl,
    sha256_hex,
    write_bytes_atomic,
    write_json_atomic,
)

STATE_FILE = "terminal.json"
ANCHORS_FILE = "trust-anchors.json"
KEYS_FILE = "terminal-keys.json"


class TerminalError(RuntimeError):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ReaderTerminal:
    def __init__(
        self,
        root: Path | str,
        *,
        terminal_id: str | None = None,
        name: str | None = None,
        hall_id: str | None = None,
        cache_quota_bytes: int = 2_000_000,
    ):
        self.root = ensure_dir(root)
        self.receipts_dir = ensure_dir(self.root / "receipts")
        self.cache_dir = ensure_dir(self.root / "cache" / "blobs")
        self.transfers_dir = ensure_dir(self.root / "transfers")
        self.bundles_dir = ensure_dir(self.root / "bundles")
        self.verification_dir = ensure_dir(self.root / "verification")
        self.trust = TrustStore(self.root / KEYS_FILE)
        self.anchors_path = self.root / ANCHORS_FILE

        state_path = self.root / STATE_FILE
        if state_path.exists():
            self.state = read_json(state_path) or {}
        else:
            if not terminal_id or not hall_id:
                raise ValueError("首次初始化终端必须提供 terminal_id 与 hall_id")
            self.state = {
                "schema": 1,
                "terminal": {"id": terminal_id, "name": name or terminal_id, "hall_id": hall_id},
                "created_at": now_iso(),
                "cache_quota_bytes": cache_quota_bytes,
                "active_license_id": None,
                "licenses": {},
                "release_receipts": {},
                "cache_blobs": {},
                "opened_index": [],
            }
            self._save_state()

    # -- persistence / identity -------------------------------------------

    def _save_state(self) -> None:
        write_json_atomic(self.root / STATE_FILE, self.state)

    def restart(self) -> "ReaderTerminal":
        """A new process on the same terminal directory: all records survive."""
        return ReaderTerminal(self.root)

    @property
    def terminal_id(self) -> str:
        return self.state["terminal"]["id"]

    @property
    def terminal_name(self) -> str:
        return self.state["terminal"].get("name", self.terminal_id)

    @property
    def hall_id(self) -> str:
        return self.state["terminal"]["hall_id"]

    def record_event(self, action: str, **fields: Any) -> dict[str, Any]:
        row = {"at": now_iso(), "actor": self.terminal_id, "action": action, **fields}
        append_jsonl(self.root / "events.jsonl", row)
        return row

    def install_anchors(self, anchors: dict[str, str]) -> dict[str, str]:
        current = read_json(self.anchors_path, default={"anchors": {}}) or {"anchors": {}}
        current.setdefault("anchors", {}).update(anchors)
        write_json_atomic(self.anchors_path, current)
        self.record_event("trust_anchors_installed", signer_ids=sorted(anchors))
        return current["anchors"]

    def anchors(self) -> dict[str, str]:
        return (read_json(self.anchors_path, default={"anchors": {}}) or {"anchors": {}}).get(
            "anchors", {}
        )

    # -- reading license (获准馆别 + 阅读权限) ------------------------------

    def install_license(self, license_doc: dict[str, Any]) -> dict[str, Any]:
        if license_doc.get("kind") != "reading_license":
            raise TerminalError("bad_license", "不是阅读许可文档")
        if not TrustStore.verify_with(license_doc, self.anchors()):
            raise TerminalError("license_signature_invalid", "阅读许可签名不在终端信任锚内")
        if license_doc.get("terminal_id") != self.terminal_id:
            raise TerminalError("license_terminal_mismatch", "许可绑定的终端不是本机")
        if license_doc.get("hall_id") != self.hall_id:
            raise TerminalError("license_hall_mismatch", "许可馆别与终端获准馆别不一致")
        from .receipts import time_ok

        time_error = time_ok(license_doc)
        if time_error:
            raise TerminalError(f"license_{time_error}", f"阅读许可{time_error}")
        lid = license_doc["license_id"]
        self.state.setdefault("licenses", {})[lid] = license_doc
        self.state["active_license_id"] = lid
        self._save_state()
        self.record_event("reading_license_installed", license_id=lid,
                          hall_id=license_doc.get("hall_id"),
                          chapter_ids=license_doc.get("chapter_ids"),
                          release_ids=license_doc.get("release_ids"))
        return {"ok": True, "license_id": lid,
                "chapter_ids": license_doc.get("chapter_ids"),
                "hall_id": license_doc.get("hall_id")}

    def active_license(self) -> dict[str, Any] | None:
        lid = self.state.get("active_license_id")
        return self.state.get("licenses", {}).get(lid) if lid else None

    def check_license(self, release_id: str, chapter_id: str) -> dict[str, Any]:
        lic = self.active_license()
        if lic is None:
            return {"ok": False, "errors": ["no_reading_license"], "license_id": None}
        return verify_reading_license(
            lic,
            self.anchors(),
            terminal_id=self.terminal_id,
            hall_id=self.hall_id,
            designation_id=lic.get("designation_id", ""),
            release_id=release_id,
            chapter_id=chapter_id,
        )

    # -- receipts ----------------------------------------------------------

    def store_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        rid = receipt.get("receipt_id")
        path = self.receipts_dir / f"{rid}.json"
        write_json_atomic(path, receipt)
        release_id = receipt.get("catalog", {}).get("release_id")
        if release_id:
            self.state.setdefault("release_receipts", {})[release_id] = rid
            self._save_state()
        return verify_signoff_receipt(receipt, self.anchors())

    def receipt_for_release(self, release_id: str) -> dict[str, Any] | None:
        receipt_id = self.state.get("release_receipts", {}).get(release_id)
        if receipt_id:
            path = self.receipts_dir / f"{receipt_id}.json"
            if path.exists():
                return read_json(path)
        for path in sorted(self.receipts_dir.glob("*.json")):
            doc = read_json(path)
            if doc and doc.get("catalog", {}).get("release_id") == release_id:
                return doc
        return None

    # -- content-addressed cache (自己的缓存空间) ---------------------------

    def blob_path(self, sha: str) -> Path:
        return self.cache_dir / f"{sha}.bin"

    def put_blob(self, data: bytes, *, chapter_id: str | None = None,
                 release_id: str | None = None) -> tuple[str, bool]:
        sha = sha256_hex(data)
        path = self.blob_path(sha)
        written = not path.exists()
        if written:
            write_bytes_atomic(path, data)
        index = self.state.setdefault("cache_blobs", {})
        entry = index.get(sha)
        if entry is None:
            index[sha] = {
                "sha256": sha,
                "length": len(data),
                "file": f"blobs/{sha}.bin",
                "chapter_id": chapter_id,
                "first_release": release_id,
                "hit_count": 0,
                "first_cached_at": now_iso(),
            }
        else:
            entry["hit_count"] = int(entry.get("hit_count", 0)) + 1
            if chapter_id and not entry.get("chapter_id"):
                entry["chapter_id"] = chapter_id
        self._save_state()
        return sha, written

    def get_blob(self, sha: str) -> bytes | None:
        path = self.blob_path(sha)
        return path.read_bytes() if path.exists() else None

    def cache_stats(self) -> dict[str, Any]:
        blobs = self.state.get("cache_blobs", {})
        used = sum(int(b.get("length", 0)) for b in blobs.values())
        quota = int(self.state.get("cache_quota_bytes", 0))
        return {
            "blob_count": len(blobs),
            "used_bytes": used,
            "quota_bytes": quota,
            "within_quota": used <= quota if quota else True,
            "blobs": list(blobs.values()),
        }

    # -- transfer checkpoint / fetch --------------------------------------

    def checkpoint_path(self, release_id: str) -> Path:
        return self.transfers_dir / release_id / "checkpoint.json"

    def load_checkpoint(self, release_id: str) -> dict[str, Any]:
        path = self.checkpoint_path(release_id)
        if path.exists():
            return read_json(path) or {}
        return {
            "release_id": release_id,
            "receipt_id": None,
            "chunks": {},
            "chapter_pieces": {},
            "bundle_assembled": False,
            "rounds": [],
            "last_fetch": None,
        }

    def save_checkpoint(self, cp: dict[str, Any]) -> None:
        write_json_atomic(self.checkpoint_path(cp["release_id"]), cp)

    def _build_plan(
        self,
        pkg: KioskPackage,
        cp: dict[str, Any],
        mode: str,
        want_chapters: list[str] | None,
    ) -> list[dict[str, Any]]:
        plan: list[dict[str, Any]] = []
        receipt_id = pkg.manifest["signoff_receipt_id"]
        if not (self.receipts_dir / f"{receipt_id}.json").exists():
            plan.append({"kind": "receipt", "key": receipt_id, "size": pkg.receipt_path.stat().st_size,
                         "source": pkg.receipt_path})

        if mode in ("chapters", "both"):
            for meta in pkg.manifest.get("chapters", []):
                cid = meta["chapter_id"]
                if want_chapters is not None and cid not in want_chapters:
                    continue
                sha = meta["payload_sha256"]
                piece_cp = cp.get("chapter_pieces", {}).get(cid)
                if piece_cp and piece_cp.get("sha256") == sha and self.blob_path(sha).exists():
                    continue  # checkpoint already ingested
                if sha in self.state.get("cache_blobs", {}) and self.blob_path(sha).exists():
                    # Same trusted fingerprint from an earlier release: reuse, no write.
                    cp.setdefault("chapter_pieces", {})[cid] = {
                        "sha256": sha, "length": meta["length"], "source": "cache_reuse",
                        "cached_at": now_iso(),
                    }
                    self.save_checkpoint(cp)
                    self.record_event("chapter_fingerprint_reused", release_id=pkg.release_id,
                                      chapter_id=cid, sha256=sha)
                    continue
                plan.append({"kind": "chapter", "key": cid, "size": int(meta["length"]),
                             "sha256": sha, "source": pkg.chapter_path(cid)})

        if mode in ("bundle", "both"):
            for chunk in pkg.manifest.get("chunks", []):
                idx = int(chunk["index"])
                done = cp.get("chunks", {}).get(str(idx)) or cp.get("chunks", {}).get(idx)
                target = self.transfers_dir / pkg.release_id / "chunks" / f"chunk-{idx:05d}.bin"
                if done and done.get("sha256") == chunk["sha256"] and target.exists():
                    continue
                plan.append({"kind": "chunk", "key": idx, "size": int(chunk["length"]),
                             "sha256": chunk["sha256"], "source": pkg.chunk_path(idx),
                             "target": target})
        return plan

    def fetch_from_kiosk(
        self,
        kiosk: Any,
        release_id: str,
        *,
        schedule: Any,
        mode: str = "bundle",
        want_chapters: list[str] | None = None,
        round_byte_budget: int = 10 * 1024 * 1024,
        interrupt_after_items: int | None = None,
    ) -> dict[str, Any]:
        """Run one contact round against the kiosk with checkpointed resume."""
        if mode not in ("bundle", "chapters", "both"):
            raise ValueError(f"unknown fetch mode: {mode}")
        round_info = schedule.begin_round(purpose=f"fetch:{release_id}:{mode}")
        pkg = kiosk.package(release_id)
        cp = self.load_checkpoint(release_id)
        cp.setdefault("rounds", []).append(round_info)
        cp["receipt_id"] = pkg.manifest["signoff_receipt_id"]

        plan = self._build_plan(pkg, cp, mode, want_chapters)
        delivered: list[dict[str, Any]] = []
        content_bytes = 0
        new_cache_bytes = 0
        items_done = 0
        budget_stopped = False
        interrupted = False
        interrupt_error: TransferInterrupted | None = None

        try:
            for item in plan:
                if content_bytes + item["size"] > round_byte_budget and item["kind"] != "receipt":
                    # Receipt/metadata is small and always allowed; content budget gates body bytes.
                    budget_stopped = True
                    break
                self._ingest_item(item, pkg, cp)
                delivered.append({"kind": item["kind"], "key": str(item["key"]), "bytes": item["size"]})
                if item["kind"] in ("chapter", "chunk"):
                    content_bytes += item["size"]
                if item["kind"] == "chapter" and item.get("was_new_blob"):
                    new_cache_bytes += item["size"]
                items_done += 1
                self.save_checkpoint(cp)
                if interrupt_after_items is not None and items_done >= interrupt_after_items:
                    interrupted = True
                    raise TransferInterrupted(
                        f"第 {round_info['day']} 天第 {round_info['round']} 轮联络在交付 "
                        f"{items_done} 项后中断（模拟正常断线，已收块均落检查点）"
                    )
        except TransferInterrupted as exc:
            interrupt_error = exc
            self.save_checkpoint(cp)
            self.record_event("transfer_interrupted", release_id=release_id,
                              day=round_info["day"], round=round_info["round"],
                              items_delivered=items_done, content_bytes=content_bytes)

        assembled = False
        assembly_error: str | None = None
        if not interrupted and mode in ("bundle", "both") and self._chunks_complete(pkg, cp):
            try:
                self._assemble_bundle(pkg, cp)
                assembled = True
            except Exception as exc:  # noqa: BLE001 - recorded as verification failure
                assembly_error = str(exc)
                self.record_event("bundle_assembly_failed", release_id=release_id, error=str(exc))

        cp["last_fetch"] = {
            "round": round_info,
            "mode": mode,
            "want_chapters": want_chapters,
            "round_byte_budget": round_byte_budget,
            "delivered": delivered,
            "items_done": items_done,
            "content_bytes": content_bytes,
            "new_cache_bytes": new_cache_bytes,
            "budget_stopped": budget_stopped,
            "interrupted": interrupted,
            "assembly_error": assembly_error,
            "at": now_iso(),
        }
        self.save_checkpoint(cp)

        verification = self.verify_release(release_id)
        outcome = {
            "release_id": release_id,
            "round": round_info,
            "schedule": schedule.snapshot(),
            "mode": mode,
            "delivered": delivered,
            "items_done": items_done,
            "content_bytes_written": content_bytes,
            "new_cache_bytes_written": new_cache_bytes,
            "budget_stopped": budget_stopped,
            "interrupted": interrupted,
            "interrupt_message": str(interrupt_error) if interrupt_error else None,
            "bundle_assembled": assembled,
            "assembly_error": assembly_error,
            "checkpoint": self.checkpoint_summary(release_id, pkg),
            "verification": verification,
        }
        self.record_event("fetch_round_finished", release_id=release_id,
                          interrupted=interrupted, assembled=assembled,
                          content_bytes=content_bytes, items=items_done)
        if interrupt_error is not None:
            raise interrupt_error
        return outcome

    def _ingest_item(self, item: dict[str, Any], pkg: KioskPackage, cp: dict[str, Any]) -> None:
        kind = item["kind"]
        if kind == "receipt":
            receipt = read_json(item["source"])
            receipt_id = receipt["receipt_id"]
            write_json_atomic(self.receipts_dir / f"{receipt_id}.json", receipt)
            self.state.setdefault("release_receipts", {})[pkg.release_id] = receipt_id
            self._save_state()
            cp["receipt_id"] = receipt_id
        elif kind == "chapter":
            data = Path(item["source"]).read_bytes()
            if sha256_hex(data) != item["sha256"]:
                raise TerminalError("chapter_digest_mismatch_on_transfer",
                                    f"章节 {item['key']} 传输字节指纹不符")
            _sha, written = self.put_blob(data, chapter_id=item["key"], release_id=pkg.release_id)
            item["was_new_blob"] = written
            cp.setdefault("chapter_pieces", {})[item["key"]] = {
                "sha256": item["sha256"], "length": item["size"],
                "source": "transfer", "cached_at": now_iso(),
            }
        elif kind == "chunk":
            data = Path(item["source"]).read_bytes()
            if sha256_hex(data) != item["sha256"]:
                raise TerminalError("chunk_digest_mismatch_on_transfer",
                                    f"块 {item['key']} 传输字节指纹不符")
            target = Path(item["target"])
            write_bytes_atomic(target, data)
            cp.setdefault("chunks", {})[str(item["key"])] = {
                "index": item["key"], "sha256": item["sha256"],
                "length": item["size"], "path": str(target.relative_to(self.root)),
            }

    def _chunks_complete(self, pkg: KioskPackage, cp: dict[str, Any]) -> bool:
        for chunk in pkg.manifest.get("chunks", []):
            idx = str(int(chunk["index"]))
            done = cp.get("chunks", {}).get(idx)
            target = self.transfers_dir / pkg.release_id / "chunks" / f"chunk-{int(chunk['index']):05d}.bin"
            if not done or done.get("sha256") != chunk["sha256"] or not target.exists():
                return False
        return True

    def _assemble_bundle(self, pkg: KioskPackage, cp: dict[str, Any]) -> None:
        parts: list[bytes] = []
        for chunk in sorted(pkg.manifest["chunks"], key=lambda c: int(c["index"])):
            idx = int(chunk["index"])
            target = self.transfers_dir / pkg.release_id / "chunks" / f"chunk-{idx:05d}.bin"
            parts.append(target.read_bytes())
        data = b"".join(parts)
        if sha256_hex(data) != pkg.manifest["bundle_sha256"]:
            raise TerminalError("bundle_assembly_digest_mismatch", "重组整卷指纹与借出机包不符")
        write_bytes_atomic(self.bundles_dir / f"{pkg.release_id}.bin", data)
        cp["bundle_assembled"] = True
        cp["assembled_at"] = now_iso()

    def checkpoint_summary(self, release_id: str, pkg: KioskPackage | None = None) -> dict[str, Any]:
        cp = self.load_checkpoint(release_id)
        chunks = cp.get("chunks", {})
        chunk_count = len(chunks)
        received_chunk_bytes = sum(int(c.get("length", 0)) for c in chunks.values())
        total_bytes = None
        missing_chunks = None
        if pkg is not None:
            total_bytes = int(pkg.manifest.get("bundle_length", 0))
            missing_chunks = [
                int(c["index"]) for c in pkg.manifest.get("chunks", [])
                if str(int(c["index"])) not in chunks
            ]
        return {
            "release_id": release_id,
            "receipt_id": cp.get("receipt_id"),
            "chunk_count": chunk_count,
            "received_chunk_bytes": received_chunk_bytes,
            "total_bundle_bytes": total_bytes,
            "missing_chunk_indexes": missing_chunks,
            "chapter_pieces": sorted(cp.get("chapter_pieces", {}).keys()),
            "bundle_assembled": bool(cp.get("bundle_assembled")),
            "rounds_used": len(cp.get("rounds", [])),
        }

    # -- verification pipeline (逐章) --------------------------------------

    def verify_release(self, release_id: str) -> dict[str, Any]:
        receipt = self.receipt_for_release(release_id)
        report: dict[str, Any] = {
            "release_id": release_id,
            "verified_at": now_iso(),
            "receipt_present": receipt is not None,
            "receipt_ok": False,
            "receipt_errors": [],
            "receipt_id": None,
            "bundle_present": False,
            "bundle": None,
            "binding_errors": [],
            "body_reconstructed_ok": None,
            "chapters": [],
            "ok": False,
            "verdict": "unverified",
        }
        if receipt is None:
            report["verdict"] = "no_receipt"
            self._write_verification(release_id, report)
            return report

        rv = verify_signoff_receipt(receipt, self.anchors())
        report["receipt_id"] = receipt.get("receipt_id")
        report["receipt_ok"] = rv["ok"]
        report["receipt_errors"] = rv["errors"]

        bundle_path = self.bundles_dir / f"{release_id}.bin"
        bundle_check = None
        parsed_manifest_sha = None
        if bundle_path.exists():
            report["bundle_present"] = True
            data = bundle_path.read_bytes()
            bc = check_bundle(data)
            bundle_check = bc.to_dict()
            parsed_manifest_sha = bc.manifest_sha256
            report["bundle"] = bundle_check
            report["binding_errors"] = receipt_binding_errors(
                receipt, bundle_check=bundle_check, parsed_manifest_sha256=parsed_manifest_sha
            )

        cache_payloads: dict[str, bytes] = {}
        for claim in receipt.get("chapters", []):
            cid = claim["id"]
            chapter_report = {
                "id": cid,
                "title": claim.get("title"),
                "expected_sha256": claim["sha256"],
                "actual_sha256": None,
                "status": "missing",
                "source": None,
                "boundary_ok": False,
                "hash_ok": False,
            }
            if bundle_check is not None:
                got = next((c for c in bundle_check["chapters"] if c["chapter_id"] == cid), None)
                if got is not None and got["status"] == "verified":
                    chapter_report.update({
                        "actual_sha256": got["actual_sha256"],
                        "status": "verified",
                        "source": "bundle",
                        "boundary_ok": got["boundary_ok"],
                        "hash_ok": got["hash_ok"],
                    })
                elif got is not None:
                    chapter_report.update({
                        "actual_sha256": got["actual_sha256"],
                        "status": "mismatch",
                        "source": "bundle",
                        "boundary_ok": got["boundary_ok"],
                        "hash_ok": got["hash_ok"],
                    })
            if chapter_report["status"] != "verified":
                blob = self.get_blob(claim["sha256"])
                if blob is not None:
                    try:
                        record = json.loads(blob.decode("utf-8"))
                        actual = sha256_hex(blob)
                        if actual == claim["sha256"] and record.get("chapter_id") == cid:
                            chapter_report.update({
                                "actual_sha256": actual,
                                "status": "verified",
                                "source": "cache_reuse",
                                "boundary_ok": True,
                                "hash_ok": True,
                            })
                            cache_payloads[cid] = blob
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        chapter_report["status"] = "mismatch"
            report["chapters"].append(chapter_report)

        # When chapters came from cache pieces, reconstruct the signed body region.
        if all(c["status"] == "verified" for c in report["chapters"]):
            if bundle_check is None:
                ordered = []
                by_id = {c["id"]: c for c in report["chapters"]}
                for claim in receipt["chapters"]:
                    blob = cache_payloads.get(claim["id"]) or self.get_blob(claim["sha256"])
                    if blob is None:
                        ordered = []
                        break
                    ordered.append(blob)
                if ordered:
                    report["body_reconstructed_ok"] = (
                        sha256_hex(b"".join(ordered)) == receipt["bytes"]["body_sha256"]
                    )
            else:
                report["body_reconstructed_ok"] = bool(bundle_check.get("body_sha_ok"))

        all_chapters_ok = all(c["status"] == "verified" for c in report["chapters"])
        if not report["receipt_ok"]:
            report["verdict"] = "receipt_untrusted"
        elif report["binding_errors"]:
            report["verdict"] = "binding_mismatch_pending_check"
        elif any(c["status"] == "mismatch" for c in report["chapters"]):
            report["verdict"] = "chapter_mismatch_pending_check"
        elif all_chapters_ok:
            report["verdict"] = "confirmed"
            report["ok"] = True
        else:
            report["verdict"] = "partially_verified"
        self._write_verification(release_id, report)
        return report

    def _write_verification(self, release_id: str, report: dict[str, Any]) -> None:
        write_json_atomic(self.verification_dir / f"{release_id}.json", report)

    def inspect_bundle_against_receipt(
        self, receipt: dict[str, Any], bundle_data: bytes
    ) -> dict[str, Any]:
        """Verify arbitrary bytes against a (possibly frozen) receipt.

        Used to prove that a receipt is bound to concrete bytes: the same
        frozen receipt that accepted R1 must refuse the single-change R1.1
        bytes with digest/binding errors instead of opening them as R1.
        """
        rv = verify_signoff_receipt(receipt, self.anchors())
        bc = check_bundle(bundle_data).to_dict()
        errors = receipt_binding_errors(
            receipt, bundle_check=bc, parsed_manifest_sha256=bc.get("manifest_sha256")
        )
        return {
            "receipt_verification": rv,
            "bundle_check": bc,
            "binding_errors": errors,
            "accepted_as_receipt_release": rv["ok"] and not errors,
        }

    # -- opening + real read receipts --------------------------------------

    def open_chapter(self, release_id: str, chapter_id: str) -> dict[str, Any]:
        report = self.verify_release(release_id)
        receipt = self.receipt_for_release(release_id)
        if receipt is None or not report["receipt_ok"]:
            self.record_event("open_blocked", release_id=release_id, chapter_id=chapter_id,
                               code="receipt_not_trusted", errors=report["receipt_errors"])
            raise TerminalError("receipt_not_trusted", "签收凭件未通过信任锚核验，不能开册",
                                report["receipt_errors"])
        chapter = next((c for c in report["chapters"] if c["id"] == chapter_id), None)
        if chapter is None:
            raise TerminalError("unknown_chapter", f"凭件中没有章节 {chapter_id}")
        if chapter["status"] == "mismatch" or report["verdict"].endswith("pending_check"):
            self.record_event("open_blocked_pending_check", release_id=release_id,
                              chapter_id=chapter_id, expected=chapter["expected_sha256"],
                              actual=chapter["actual_sha256"],
                              binding_errors=report["binding_errors"])
            raise TerminalError("chapter_pending_check",
                                "内容一致性核验不符，该作品进入待核查，不作为已确认版本开放",
                                {"chapter": chapter, "binding_errors": report["binding_errors"]})
        if chapter["status"] != "verified":
            self.record_event("open_blocked_missing", release_id=release_id, chapter_id=chapter_id)
            raise TerminalError("chapter_not_received",
                                f"章节 {chapter_id} 尚未取得通过核对的字节")

        license_check = self.check_license(release_id, chapter_id)
        if not license_check["ok"]:
            self.record_event("open_blocked_permission", release_id=release_id,
                              chapter_id=chapter_id, errors=license_check["errors"])
            raise TerminalError("permission_denied", "该章不在本终端当前获准馆别/阅读权限内",
                                license_check)

        # Extract the exact verified text from the same bytes that were checked.
        text: str
        length: int
        source = chapter["source"]
        if source == "bundle":
            bundle_data = (self.bundles_dir / f"{release_id}.bin").read_bytes()
            slice_ = parse_bundle(bundle_data).chapter_slice(chapter_id)
            text = slice_.text
            length = slice_.length
            fingerprint = slice_.payload_sha256
        else:
            blob = self.get_blob(chapter["expected_sha256"])
            record = json.loads(blob.decode("utf-8"))
            text = record["text"]
            length = len(blob)
            fingerprint = sha256_hex(blob)

        claim = next(c for c in receipt["chapters"] if c["id"] == chapter_id)
        lic = self.active_license()
        verification_summary = {
            "receipt_id": receipt["receipt_id"],
            "receipt_signature_ok": report["receipt_ok"],
            "chapter_fingerprint_ok": chapter["hash_ok"],
            "chapter_boundary_ok": chapter["boundary_ok"],
            "byte_source": source,
            "bundle_binding_errors": report["binding_errors"],
            "body_reconstructed_ok": report.get("body_reconstructed_ok"),
            "license_check": license_check,
        }
        read_receipt = build_read_receipt(
            self.trust,
            terminal_id=self.terminal_id,
            terminal_name=self.terminal_name,
            hall_id=self.hall_id,
            license_id=lic["license_id"],
            grant_chapter_ids=list(lic.get("chapter_ids", [])),
            catalog=receipt["catalog"],
            signoff_receipt_id=receipt["receipt_id"],
            chapter={"id": chapter_id, "ordinal": claim.get("ordinal"), "title": claim["title"]},
            chapter_sha256=fingerprint,
            payload_length=length,
            source=source,
            verification=verification_summary,
        )
        append_jsonl(self.root / "read-receipts.jsonl", read_receipt)
        open_event = {
            "at": now_iso(),
            "terminal_id": self.terminal_id,
            "release_id": release_id,
            "catalog_title": receipt["catalog"]["title"],
            "issue_name": receipt["catalog"]["issue_name"],
            "chapter_id": chapter_id,
            "chapter_title": claim["title"],
            "chapter_sha256": fingerprint,
            "source": source,
            "license_id": lic["license_id"],
            "read_receipt_id": read_receipt["receipt_id"],
        }
        append_jsonl(self.root / "opens.jsonl", open_event)

        index = self.state.setdefault("opened_index", [])
        entry = next((e for e in index
                      if e["release_id"] == release_id and e["chapter_id"] == chapter_id), None)
        if entry is None:
            index.append({
                "release_id": release_id, "chapter_id": chapter_id,
                "title": claim["title"], "fingerprint": fingerprint,
                "first_opened_at": open_event["at"], "last_opened_at": open_event["at"],
                "open_count": 1,
            })
        else:
            entry["last_opened_at"] = open_event["at"]
            entry["open_count"] = int(entry.get("open_count", 1)) + 1
            entry["fingerprint"] = fingerprint
        self._save_state()
        self.record_event("chapter_opened", release_id=release_id, chapter_id=chapter_id,
                          read_receipt_id=read_receipt["receipt_id"], source=source,
                          fingerprint=fingerprint)
        return {
            "release_id": release_id,
            "catalog": receipt["catalog"],
            "chapter": {"id": chapter_id, "title": claim["title"], "text": text},
            "chapter_sha256": fingerprint,
            "byte_source": source,
            "read_receipt": read_receipt,
            "opened_at": open_event["at"],
        }

    # -- history / readable ranges / dashboard -----------------------------

    def opened_history(self) -> list[dict[str, Any]]:
        return read_jsonl(self.root / "opens.jsonl")

    def read_receipts(self) -> list[dict[str, Any]]:
        return read_jsonl(self.root / "read-receipts.jsonl")

    def verify_own_read_receipt(self, rr: dict[str, Any]) -> bool:
        return self.trust.verify(rr)

    def opened_before(self, release_id: str, chapter_id: str) -> dict[str, Any] | None:
        return next((e for e in self.state.get("opened_index", [])
                     if e["release_id"] == release_id and e["chapter_id"] == chapter_id), None)

    def readable_overview(self) -> dict[str, Any]:
        openable: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        for release_id in self.state.get("release_receipts", {}):
            report = self.verify_release(release_id)
            receipt = self.receipt_for_release(release_id) or {}
            catalog = receipt.get("catalog", {})
            for ch in report["chapters"]:
                row = {
                    "release_id": release_id,
                    "title": catalog.get("title"),
                    "issue_name": catalog.get("issue_name"),
                    "chapter_id": ch["id"],
                    "chapter_title": ch.get("title"),
                    "fingerprint": ch["expected_sha256"],
                    "source": ch["source"],
                    "status": ch["status"],
                    "opened_before": self.opened_before(release_id, ch["id"]) is not None,
                }
                if ch["status"] == "mismatch" or report["verdict"].endswith("pending_check"):
                    pending.append(row)
                    continue
                if ch["status"] != "verified":
                    missing.append(row)
                    continue
                lic_check = self.check_license(release_id, ch["id"])
                if lic_check["ok"]:
                    openable.append(row)
                else:
                    row["deny_reasons"] = lic_check["errors"]
                    blocked.append(row)
        return {"openable": openable, "blocked": blocked, "pending_check": pending,
                "missing": missing}

    def pending_checks(self) -> list[dict[str, Any]]:
        return self.readable_overview()["pending_check"]

    def status_report(self, kiosk: Any | None = None) -> dict[str, Any]:
        overview = self.readable_overview()
        lic = self.active_license()
        releases: list[dict[str, Any]] = []
        for release_id in self.state.get("release_receipts", {}):
            report = self.verify_release(release_id)
            receipt = self.receipt_for_release(release_id) or {}
            cp = self.load_checkpoint(release_id)
            pkg = None
            if kiosk is not None:
                try:
                    pkg = kiosk.package(release_id)
                except KeyError:
                    pkg = None
            progress = self.checkpoint_summary(release_id, pkg)
            last_fetch = cp.get("last_fetch") or {}
            budget = last_fetch.get("round_byte_budget")
            remaining_bytes = None
            rounds_needed = None
            if progress.get("total_bundle_bytes") is not None and budget:
                received = progress["received_chunk_bytes"]
                remaining_bytes = max(0, int(progress["total_bundle_bytes"]) - received)
                if remaining_bytes:
                    rounds_needed = (remaining_bytes + int(budget) - 1) // int(budget)
                else:
                    rounds_needed = 0
            queryable = [r["chapter_id"] for r in overview["openable"]
                         if r["release_id"] == release_id]
            releases.append({
                "release_id": release_id,
                "catalog": receipt.get("catalog", {}),
                "receipt_id": report.get("receipt_id"),
                "bundle_sha256": (report.get("bundle") or {}).get("bundle_sha256")
                                 or receipt.get("bytes", {}).get("bundle_sha256"),
                "verdict": report["verdict"],
                "receipt_ok": report["receipt_ok"],
                "binding_errors": report["binding_errors"],
                "chapters": report["chapters"],
                "queryable_now": queryable,
                "wait_cost": {
                    "bundle_assembled": progress["bundle_assembled"],
                    "missing_chunk_indexes": progress["missing_chunk_indexes"],
                    "remaining_bytes": remaining_bytes,
                    "round_budget": budget,
                    "additional_contact_rounds_estimate": rounds_needed,
                    "note": (
                        "章节级核验已开放的章可立即查；整卷补齐还需的联络轮数按每轮字节预算估算；"
                        "借出机每天只接一轮，中断重领至少跨到下一天。"
                    ),
                },
            })
        history = self.opened_history()
        return {
            "terminal": self.state["terminal"],
            "license": (
                {
                    "license_id": lic["license_id"],
                    "hall_id": lic.get("hall_id"),
                    "chapter_ids": lic.get("chapter_ids"),
                    "release_ids": lic.get("release_ids"),
                    "valid_from": lic.get("valid_from"),
                    "expires_at": lic.get("expires_at"),
                    "perpetual": lic.get("perpetual", False),
                } if lic else None
            ),
            "cache": self.cache_stats(),
            "releases": releases,
            "openable_count": len(overview["openable"]),
            "blocked_count": len(overview["blocked"]),
            "pending_check_count": len(overview["pending_check"]),
            "missing_count": len(overview["missing"]),
            "opened_total": len(history),
            "recent_opens": history[-10:],
            "overview": overview,
        }

    def status_text(self, kiosk: Any | None = None) -> str:
        r = self.status_report(kiosk)
        lines = [
            f"阅览终端 {r['terminal']['id']}（{r['terminal'].get('name','')}）"
            f" 获准馆别={r['terminal']['hall_id']}",
        ]
        lic = r["license"]
        if lic:
            lines.append(
                f"当前阅读许可 {lic['license_id']}：章节范围={lic['chapter_ids']}，"
                f"发行范围={lic['release_ids']}，有效期至 {lic['expires_at'] or '永久'}"
            )
        cache = r["cache"]
        lines.append(
            f"缓存空间：{cache['blob_count']} 个指纹块 / {cache['used_bytes']} 字节"
            f"（配额 {cache['quota_bytes']}）"
        )
        for rel in r["releases"]:
            cat = rel["catalog"]
            lines.append(
                f"  · 《{cat.get('title')}》{cat.get('issue_name')} "
                f"release={rel['release_id']} 凭件={rel['receipt_id']} 判定={rel['verdict']}"
            )
            lines.append(f"    整卷指纹={rel['bundle_sha256']}")
            for ch in rel["chapters"]:
                mark = {"verified": "✓", "mismatch": "✗待核查", "missing": "…未到"}.get(
                    ch["status"], ch["status"])
                lines.append(
                    f"    [{mark}] {ch['id']} {ch.get('title','')} "
                    f"来源={ch['source'] or '-'} 指纹={ch['expected_sha256'][:16]}…"
                )
            lines.append(f"    现在即可查范围：{rel['queryable_now'] or '（无）'}")
            wait = rel["wait_cost"]
            if wait["additional_contact_rounds_estimate"]:
                lines.append(
                    f"    补齐等待代价：尚缺 {wait['remaining_bytes']} 字节，"
                    f"按每轮 {wait['round_budget']} 字节估计还需 "
                    f"{wait['additional_contact_rounds_estimate']} 个联络轮（每天一轮）"
                )
        lines.append(f"过往真实开放记录：{r['opened_total']} 条（opens.jsonl，重启不丢）")
        return "\n".join(lines)
