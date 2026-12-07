"""编录服务：编制正式馆册字节、验收签收、导出章节、发布借出机包。

服务侧状态（与阅览终端各自独立的目录）::

    <service-root>/
      service-keys.json              # 编录经办人/验收签收人/服务的 HMAC 密钥（模拟信任锚）
      service-audit.jsonl
      registry.json                  # release_id -> ReleaseRecord
      releases/<release_id>/
        catalog.bin                  # 正式签收的整卷精确字节
        manifest.json                # 章界/指纹清单
        compilation.json             # 编录经办人签名的编制 attestation
        signoff-receipt.json         # 馆方验收人签名的离线版签收凭件
        exports/<chapter_id>.bin     # 从正式正文按章界实际导出的章节字节
        exports/<chapter_id>.json    # 导出侧车（边界、指纹、来源整卷）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .bundle import build_bundle, parse_bundle
from .catalogs import ACCEPTOR, CATALOGER, CATALOG_SERVICE_ID, catalog_identity
from .receipts import build_compilation_attestation, build_signoff_receipt, new_id
from .trust import TrustStore
from .util import (
    append_jsonl,
    ensure_dir,
    now_iso,
    read_json,
    sha256_hex,
    write_json_atomic,
)


class CatalogService:
    def __init__(self, root: Path | str):
        self.root = ensure_dir(root)
        self.trust = TrustStore(self.root / "service-keys.json")
        self.audit_path = self.root / "service-audit.jsonl"
        self.registry_path = self.root / "registry.json"
        self.registry = read_json(self.registry_path, default={"releases": {}}) or {"releases": {}}

    def _audit(self, action: str, **fields: Any) -> dict[str, Any]:
        row = {"at": now_iso(), "actor": CATALOG_SERVICE_ID, "action": action, **fields}
        append_jsonl(self.audit_path, row)
        return row

    def anchor_set(self, key_ids: list[str] | None = None) -> dict[str, str]:
        ids = key_ids or [CATALOGER["id"], ACCEPTOR["id"], CATALOG_SERVICE_ID]
        return self.trust.anchor_set(ids)

    def accept_release(
        self,
        spec: dict[str, Any],
        *,
        receipt_id: str | None = None,
        accepted_at: str | None = None,
        cataloger: dict[str, str] = CATALOGER,
        acceptor: dict[str, str] = ACCEPTOR,
    ) -> dict[str, Any]:
        """Build the exact bundle, sign the receipt, export chapters, register."""
        identity = catalog_identity(spec)
        release_id = identity["release_id"]
        release_dir = ensure_dir(self.root / "releases" / release_id)
        exports_dir = ensure_dir(release_dir / "exports")

        bundle, manifest = build_bundle(
            designation_id=identity["designation_id"],
            title=identity["title"],
            issue_id=identity["issue_id"],
            issue_name=identity["issue_name"],
            release_id=release_id,
            chapters=spec["chapters"],
        )
        parsed = parse_bundle(bundle)  # validates framing and gives body start

        bundle_path = release_dir / "catalog.bin"
        bundle_path.write_bytes(bundle)
        write_json_atomic(release_dir / "manifest.json", manifest)

        chapter_hashes = [
            {"id": ch["id"], "sha256": ch["sha256"], "length": ch["length"]}
            for ch in manifest["chapters"]
        ]
        compilation = build_compilation_attestation(
            self.trust,
            cataloger=cataloger,
            release=identity,
            bundle_sha256=sha256_hex(bundle),
            bundle_length=len(bundle),
            manifest_sha256=parsed.manifest_sha256,
            chapter_hashes=chapter_hashes,
        )
        write_json_atomic(release_dir / "compilation.json", compilation)

        receipt = build_signoff_receipt(
            self.trust,
            receipt_id=receipt_id or new_id("signoff"),
            catalog=identity,
            bundle=bundle,
            manifest=manifest,
            manifest_bytes=parsed.manifest_bytes,
            parsed_body_start=parsed.body_start,
            cataloger=cataloger,
            acceptor=acceptor,
            compilation=compilation,
            accepted_at=accepted_at,
        )
        receipt_path = release_dir / "signoff-receipt.json"
        write_json_atomic(receipt_path, receipt)

        # Export the requested chapters straight from the signed body bytes.
        exports: dict[str, dict[str, Any]] = {}
        for slice_ in parsed.all_slices():
            payload_path = exports_dir / f"{slice_.chapter_id}.bin"
            payload_path.write_bytes(slice_.payload)
            meta = {
                **slice_.as_export(),
                "release_id": release_id,
                "signoff_receipt_id": receipt["receipt_id"],
                "manifest_sha256": parsed.manifest_sha256,
                "source_bundle_sha256": receipt["bytes"]["bundle_sha256"],
                "exported_at": now_iso(),
            }
            write_json_atomic(exports_dir / f"{slice_.chapter_id}.json", meta)
            exports[slice_.chapter_id] = {
                "payload_path": str(payload_path),
                "meta_path": str(exports_dir / f"{slice_.chapter_id}.json"),
                "meta": meta,
            }

        record = {
            "release_id": release_id,
            "catalog": identity,
            "edition": spec.get("edition"),
            "parent_release_id": spec.get("parent_release_id"),
            "single_change": spec.get("single_change"),
            "receipt_id": receipt["receipt_id"],
            "receipt": receipt,
            "bundle_path": str(bundle_path),
            "manifest_path": str(release_dir / "manifest.json"),
            "compilation_path": str(release_dir / "compilation.json"),
            "receipt_path": str(receipt_path),
            "bundle_sha256": receipt["bytes"]["bundle_sha256"],
            "bundle_length": len(bundle),
            "manifest_sha256": parsed.manifest_sha256,
            "chapter_sha256": {c["id"]: c["sha256"] for c in manifest["chapters"]},
            "exports": exports,
            "accepted_at": receipt["issued_at"],
        }
        self.registry.setdefault("releases", {})[release_id] = record
        write_json_atomic(self.registry_path, self.registry)
        self._audit("release_accepted", release_id=release_id, receipt_id=receipt["receipt_id"],
                    bundle_sha256=record["bundle_sha256"], bundle_bytes=len(bundle),
                    chapters=[c["id"] for c in manifest["chapters"]],
                    parent=spec.get("parent_release_id"))
        return record

    def get_release(self, release_id: str) -> dict[str, Any]:
        record = self.registry.get("releases", {}).get(release_id)
        if record is None:
            raise KeyError(f"编录服务没有该发行版：{release_id}")
        return record

    def export_chapter(self, release_id: str, chapter_id: str) -> tuple[bytes, dict[str, Any]]:
        record = self.get_release(release_id)
        exp = record["exports"][chapter_id]
        return Path(exp["payload_path"]).read_bytes(), read_json(exp["meta_path"])
