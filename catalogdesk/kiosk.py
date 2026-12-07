"""借出机（LendingKiosk）与离线联络轮。

借出机是纸本配套电子展册的离线搬运点：编录服务把某发行版的签收凭件、
整卷字节和按章导出件发布成一个机内包；阅览终端通过联络轮拉取。

约束（题目设定）：**借出机每天只接得上一轮联络**。:class:`ContactSchedule`
把这一约束做成硬边界——同一天第二次 ``begin_round`` 直接抛
:class:`NoContactRoundToday`；中断后的重领必须等下一天的新一轮，
而传输检查点保证续传不重发已落盘的块。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import append_jsonl, ensure_dir, now_iso, read_json, sha256_hex, write_json_atomic


class NoContactRoundToday(RuntimeError):
    pass


class TransferInterrupted(RuntimeError):
    """模拟一次正常的联络中断（连接断开，不是字节损坏）。"""


@dataclass
class ContactSchedule:
    rounds_per_day: int = 1
    day: int = 1
    rounds_used_today: int = 0
    log: list[dict[str, Any]] = field(default_factory=list)

    def begin_round(self, *, purpose: str = "pull") -> dict[str, Any]:
        if self.rounds_used_today >= self.rounds_per_day:
            raise NoContactRoundToday(
                f"第 {self.day} 天的联络轮次（每天 {self.rounds_per_day} 轮）已经用完；"
                "中断重领需等到下一天的新一轮"
            )
        self.rounds_used_today += 1
        round_info = {"day": self.day, "round": self.rounds_used_today, "at": now_iso(), "purpose": purpose}
        self.log.append(round_info)
        return round_info

    def advance_day(self) -> dict[str, Any]:
        self.day += 1
        self.rounds_used_today = 0
        return {"day": self.day, "at": now_iso()}

    def snapshot(self) -> dict[str, Any]:
        return {"day": self.day, "rounds_per_day": self.rounds_per_day,
                "rounds_used_today": self.rounds_used_today}


@dataclass
class KioskPackage:
    kiosk_id: str
    release_id: str
    directory: Path
    manifest: dict[str, Any]

    @property
    def receipt_path(self) -> Path:
        return self.directory / "signoff-receipt.json"

    @property
    def bundle_path(self) -> Path:
        return self.directory / "catalog.bin"

    def chunk_path(self, index: int) -> Path:
        return self.directory / "chunks" / f"chunk-{index:05d}.bin"

    def chapter_path(self, chapter_id: str) -> Path:
        return self.directory / "chapters" / f"{chapter_id}.bin"

    def chapter_meta_path(self, chapter_id: str) -> Path:
        return self.directory / "chapters" / f"{chapter_id}.json"


class LendingKiosk:
    def __init__(self, root: Path | str, service: Any, *, kiosk_id: str = "kiosk-old-01"):
        self.root = ensure_dir(root)
        self.service = service
        self.kiosk_id = kiosk_id
        self.packages_root = ensure_dir(self.root / "packages")
        self.audit_path = self.root / "kiosk-audit.jsonl"

    def _audit(self, action: str, **fields: Any) -> None:
        append_jsonl(self.audit_path, {"at": now_iso(), "actor": self.kiosk_id,
                                       "action": action, **fields})

    def publish_package(self, release_id: str, *, chunk_size: int = 4096) -> KioskPackage:
        """Build the kiosk package from the service's formally signed bytes."""
        record = self.service.get_release(release_id)
        package_dir = ensure_dir(self.packages_root / release_id)
        chunks_dir = ensure_dir(package_dir / "chunks")
        chapters_dir = ensure_dir(package_dir / "chapters")

        receipt = record["receipt"]
        receipt_id = receipt["receipt_id"]
        write_json_atomic(package_dir / "signoff-receipt.json", receipt)

        bundle_path = Path(record["bundle_path"])
        bundle = bundle_path.read_bytes()
        if sha256_hex(bundle) != receipt["bytes"]["bundle_sha256"]:
            raise ValueError("服务侧正式正文与签收凭件指纹不符，拒绝发布")
        shutil.copyfile(bundle_path, package_dir / "catalog.bin")

        chunk_descriptors: list[dict[str, Any]] = []
        for index, start in enumerate(range(0, len(bundle), chunk_size)):
            part = bundle[start : start + chunk_size]
            chunk_path = chunks_dir / f"chunk-{index:05d}.bin"
            chunk_path.write_bytes(part)
            chunk_descriptors.append({
                "index": index,
                "offset": start,
                "length": len(part),
                "sha256": sha256_hex(part),
            })

        chapter_descriptors: list[dict[str, Any]] = []
        for claim in receipt["chapters"]:
            cid = claim["id"]
            export = record["exports"][cid]
            payload = Path(export["payload_path"]).read_bytes()
            if sha256_hex(payload) != claim["sha256"]:
                raise ValueError(f"导出章 {cid} 与凭件章指纹不符")
            (chapters_dir / f"{cid}.bin").write_bytes(payload)
            meta = {
                "chapter_id": cid,
                "release_id": release_id,
                "signoff_receipt_id": receipt_id,
                "payload_sha256": claim["sha256"],
                "length": len(payload),
                "boundary": {
                    "absolute_offset": claim["absolute_offset"],
                    "length": claim["length"],
                },
                "source_bundle_sha256": receipt["bytes"]["bundle_sha256"],
            }
            write_json_atomic(chapters_dir / f"{cid}.json", meta)
            chapter_descriptors.append(meta)

        manifest = {
            "kind": "kiosk_package",
            "schema": 1,
            "kiosk_id": self.kiosk_id,
            "release_id": release_id,
            "catalog": receipt["catalog"],
            "signoff_receipt_id": receipt_id,
            "bundle_sha256": receipt["bytes"]["bundle_sha256"],
            "bundle_length": len(bundle),
            "chunk_size": chunk_size,
            "chunks": chunk_descriptors,
            "chapters": chapter_descriptors,
            "published_at": now_iso(),
        }
        write_json_atomic(package_dir / "package-manifest.json", manifest)
        self._audit("package_published", release_id=release_id, receipt_id=receipt_id,
                     chunks=len(chunk_descriptors), chapters=len(chapter_descriptors),
                     bundle_bytes=len(bundle))
        return KioskPackage(self.kiosk_id, release_id, package_dir, manifest)

    def package(self, release_id: str) -> KioskPackage:
        directory = self.packages_root / release_id
        manifest_path = directory / "package-manifest.json"
        if not manifest_path.exists():
            raise KeyError(f"借出机上没有发行版包：{release_id}（先 publish_package）")
        return KioskPackage(self.kiosk_id, release_id, directory, read_json(manifest_path))
