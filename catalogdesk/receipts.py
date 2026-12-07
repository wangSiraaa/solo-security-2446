"""Signed documents that turn bytes into provable, auditable facts.

Three documents:

1. ``catalog_signoff_receipt`` — 编录服务的**离线版签收凭件**。由馆方验收签收人
   签名，绑定整卷字节指纹、manifest 指纹、逐章指纹与真实章界，并内嵌编录经办人
   的编制 attestation 和可复核批准链。
2. ``reading_license`` — 终端所属馆别的阅读许可（获准馆别 + 章节范围 + 有效期），
   由馆方权限主体签名；阅览端独立保存并逐次校验。
3. ``chapter_read_receipt`` — 终端真正打开某章后出具的**真实读取回执**，绑定该章
   实际字节指纹与所依据的签收凭件，由终端自己签名，落盘进开放史。

这里的 HMAC 是模拟信任锚；生产环境可把同一组字段换成非对称签名与透明日志。
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any

from .util import now_iso, parse_iso
from .trust import TrustStore


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3)}"


def time_ok(doc: dict[str, Any], at: datetime | None = None) -> str | None:
    at = at or datetime.now(timezone.utc)
    valid_from = doc.get("valid_from")
    expires_at = doc.get("expires_at")
    if valid_from and at < parse_iso(valid_from):
        return "not_yet_valid"
    if expires_at and at >= parse_iso(expires_at):
        return "expired"
    return None


# ---------------------------------------------------------------------------
# 离线版签收凭件
# ---------------------------------------------------------------------------


def build_compilation_attestation(
    trust: TrustStore,
    *,
    cataloger: dict[str, str],
    release: dict[str, Any],
    bundle_sha256: str,
    bundle_length: int,
    manifest_sha256: str,
    chapter_hashes: list[dict[str, Any]],
) -> dict[str, Any]:
    doc = {
        "kind": "catalog_compilation_attestation",
        "id": new_id("compile"),
        "release_id": release["release_id"],
        "designation_id": release["designation_id"],
        "title": release["title"],
        "issue_id": release["issue_id"],
        "bundle_sha256": bundle_sha256,
        "bundle_length": bundle_length,
        "manifest_sha256": manifest_sha256,
        "chapter_hashes": chapter_hashes,
        "compiled_by": cataloger,
        "compiled_at": now_iso(),
        "statement": "编录经办人确认：以上章节由纸本配套正文编录，章界与指纹按实际导出字节计算。",
    }
    return trust.sign(cataloger["id"], doc)


def build_signoff_receipt(
    trust: TrustStore,
    *,
    receipt_id: str,
    catalog: dict[str, Any],
    bundle: bytes,
    manifest: dict[str, Any],
    manifest_bytes: bytes,
    parsed_body_start: int,
    cataloger: dict[str, str],
    acceptor: dict[str, str],
    compilation: dict[str, Any],
    accepted_at: str | None = None,
) -> dict[str, Any]:
    """Assemble and sign the offline sign-off receipt for exact bundle bytes."""
    from .util import sha256_hex

    chapter_claims: list[dict[str, Any]] = []
    for desc in manifest["chapters"]:
        abs_offset = parsed_body_start + int(desc["body_offset"])
        chapter_claims.append(
            {
                "id": desc["id"],
                "ordinal": desc["ordinal"],
                "title": desc["title"],
                "rel_offset": desc["body_offset"],
                "absolute_offset": abs_offset,
                "length": desc["length"],
                "sha256": desc["sha256"],
                "audience_halls": desc.get("audience_halls", []),
            }
        )

    accepted_at = accepted_at or now_iso()
    doc: dict[str, Any] = {
        "kind": "catalog_signoff_receipt",
        "schema": 1,
        "receipt_id": receipt_id,
        "status": "accepted",
        "catalog": {
            "designation_id": catalog["designation_id"],
            "title": catalog["title"],
            "issue_id": catalog["issue_id"],
            "issue_name": catalog["issue_name"],
            "release_id": catalog["release_id"],
            "edition": catalog.get("edition", "已验收正式底本"),
        },
        "bytes": {
            "bundle_format": manifest["format"],
            "bundle_sha256": sha256_hex(bundle),
            "bundle_length": len(bundle),
            "manifest_sha256": sha256_hex(manifest_bytes),
            "manifest_length": len(manifest_bytes),
            "body_sha256": manifest["body"]["sha256"],
            "body_length": manifest["body"]["length"],
            "body_start": parsed_body_start,
        },
        "chapters": chapter_claims,
        "approval": {
            "chain": [
                {
                    "order": 1,
                    "principal_id": cataloger["id"],
                    "name": cataloger["name"],
                    "role": cataloger.get("role", "编录经办人"),
                    "act": "据纸本展册编录电子正文，按实际字节计算章界与逐章指纹并自校",
                    "at": compilation["compiled_at"],
                    "attestation_id": compilation["id"],
                },
                {
                    "order": 2,
                    "principal_id": acceptor["id"],
                    "name": acceptor["name"],
                    "role": acceptor.get("role", "馆方验收签收人"),
                    "act": "逐章核对字节指纹与章界，确认该发行版为已验收正式底本并签署凭件",
                    "at": accepted_at,
                },
            ],
            "cataloger_attestation": compilation,
            "acceptor": acceptor,
        },
        "issued_at": accepted_at,
        "valid_from": accepted_at,
        "note": "本凭件只对上述精确字节负责；同名另一期或单字改动的正式版均需新凭件。",
    }
    return trust.sign(acceptor["id"], doc)


def verify_signoff_receipt(
    receipt: dict[str, Any],
    anchors: dict[str, str],
    *,
    at: datetime | None = None,
) -> dict[str, Any]:
    """Verify the receipt signature and the internal approval chain.

    Byte binding against an actual bundle is performed by the terminal via
    :func:`catalogdesk.bundle.check_bundle` plus :func:`receipt_binding_errors`.
    """
    errors: list[str] = []
    if receipt.get("kind") != "catalog_signoff_receipt":
        errors.append("not_a_signoff_receipt")
    if receipt.get("status") != "accepted":
        errors.append("receipt_not_accepted")
    signer = receipt.get("signature_key")
    acceptor_id = receipt.get("approval", {}).get("acceptor", {}).get("id")
    if signer != acceptor_id:
        errors.append("receipt_signer_is_not_acceptor")
    if not TrustStore.verify_with(receipt, anchors):
        errors.append("receipt_signature_invalid")

    attestation = receipt.get("approval", {}).get("cataloger_attestation") or {}
    cataloger_id = attestation.get("compiled_by", {}).get("id")
    if not attestation:
        errors.append("missing_cataloger_attestation")
    elif not TrustStore.verify_with(attestation, anchors):
        errors.append("cataloger_attestation_signature_invalid")
    else:
        claims = {c["id"]: c["sha256"] for c in receipt.get("chapters", [])}
        att_hashes = {h["id"]: h["sha256"] for h in attestation.get("chapter_hashes", [])}
        if claims != att_hashes:
            errors.append("attestation_chapter_hashes_disagree")
        if attestation.get("bundle_sha256") != receipt.get("bytes", {}).get("bundle_sha256"):
            errors.append("attestation_bundle_hash_disagree")

    chain = receipt.get("approval", {}).get("chain", [])
    orders = [step.get("order") for step in chain]
    if orders != list(range(1, len(chain) + 1)) or len(chain) < 2:
        errors.append("approval_chain_incomplete")
    elif chain[-1].get("principal_id") != acceptor_id:
        errors.append("approval_chain_not_closed_by_acceptor")

    time_error = time_ok(receipt, at)
    if time_error:
        errors.append(f"receipt_{time_error}")

    return {
        "ok": not errors,
        "errors": errors,
        "receipt_id": receipt.get("receipt_id"),
        "signer": signer,
        "release_id": receipt.get("catalog", {}).get("release_id"),
    }


def receipt_binding_errors(
    receipt: dict[str, Any],
    *,
    bundle_check: dict[str, Any],
    parsed_manifest_sha256: str | None,
) -> list[str]:
    """Compare a receipt's claims against the bytes actually received."""
    errors: list[str] = []
    claimed = receipt.get("bytes", {})
    if bundle_check.get("bundle_sha256") != claimed.get("bundle_sha256"):
        errors.append("bundle_digest_mismatch")
    if parsed_manifest_sha256 != claimed.get("manifest_sha256"):
        errors.append("manifest_digest_mismatch")
    if not bundle_check.get("well_formed"):
        errors.append("bundle_malformed")
    if not bundle_check.get("length_ok"):
        errors.append("bundle_length_mismatch")
    if not bundle_check.get("body_sha_ok"):
        errors.append("body_digest_mismatch")
    actual = {c["chapter_id"]: c for c in bundle_check.get("chapters", [])}
    for claim in receipt.get("chapters", []):
        got = actual.get(claim["id"])
        if got is None:
            errors.append(f"chapter_missing:{claim['id']}")
            continue
        if got["expected_sha256"] != claim["sha256"]:
            errors.append(f"receipt_chapter_claim_mismatch:{claim['id']}")
        if got["status"] != "verified":
            errors.append(f"chapter_not_verified:{claim['id']}")
    return errors


# ---------------------------------------------------------------------------
# 阅读许可（获准馆别 + 章节权限）
# ---------------------------------------------------------------------------


def build_reading_license(
    trust: TrustStore,
    *,
    license_id: str,
    issuer_id: str,
    issuer_name: str,
    hall_id: str,
    hall_name: str,
    terminal_id: str,
    designation_id: str,
    chapter_ids: list[str],
    release_ids: list[str] | None = None,
    valid_days: int | None = 36500,
    expires_at: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    from datetime import timedelta

    start = datetime.now().astimezone()
    if expires_at is None:
        if valid_days is None:
            expires = None
        else:
            expires = (start + timedelta(days=valid_days)).isoformat(timespec="seconds")
    else:
        expires = expires_at
    doc: dict[str, Any] = {
        "kind": "reading_license",
        "schema": 1,
        "license_id": license_id,
        "issuer": {"id": issuer_id, "name": issuer_name, "role": "馆方阅读许可主体"},
        "hall_id": hall_id,
        "hall_name": hall_name,
        "terminal_id": terminal_id,
        "designation_id": designation_id,
        "release_ids": release_ids or ["*"],
        "chapter_ids": chapter_ids,
        "valid_from": start.isoformat(timespec="seconds"),
        "expires_at": expires,
        "perpetual": expires is None,
        "issued_at": now_iso(),
        "note": note,
    }
    return trust.sign(issuer_id, doc)


def verify_reading_license(
    license_doc: dict[str, Any],
    anchors: dict[str, str],
    *,
    terminal_id: str,
    hall_id: str,
    designation_id: str,
    release_id: str,
    chapter_id: str,
    at: datetime | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    if license_doc.get("kind") != "reading_license":
        errors.append("not_reading_license")
    if not TrustStore.verify_with(license_doc, anchors):
        errors.append("license_signature_invalid")
    if license_doc.get("terminal_id") != terminal_id:
        errors.append("license_terminal_mismatch")
    if license_doc.get("hall_id") != hall_id:
        errors.append("license_hall_mismatch")
    if license_doc.get("designation_id") != designation_id:
        errors.append("license_designation_mismatch")
    releases = license_doc.get("release_ids", [])
    if "*" not in releases and release_id not in releases:
        errors.append("release_outside_license")
    chapters = license_doc.get("chapter_ids", [])
    if "*" not in chapters and chapter_id not in chapters:
        errors.append("chapter_outside_grant")
    time_error = time_ok(license_doc, at)
    if time_error:
        errors.append(f"license_{time_error}")
    return {"ok": not errors, "errors": errors, "license_id": license_doc.get("license_id")}


# ---------------------------------------------------------------------------
# 真实读取回执
# ---------------------------------------------------------------------------


def build_read_receipt(
    terminal_trust: TrustStore,
    *,
    terminal_id: str,
    terminal_name: str,
    hall_id: str,
    license_id: str,
    grant_chapter_ids: list[str],
    catalog: dict[str, Any],
    signoff_receipt_id: str,
    chapter: dict[str, Any],
    chapter_sha256: str,
    payload_length: int,
    source: str,
    verification: dict[str, Any],
) -> dict[str, Any]:
    doc = {
        "kind": "chapter_read_receipt",
        "schema": 1,
        "receipt_id": new_id("read"),
        "terminal": {"id": terminal_id, "name": terminal_name, "hall_id": hall_id},
        "license_id": license_id,
        "grant_chapter_ids": grant_chapter_ids,
        "catalog": catalog,
        "signoff_receipt_id": signoff_receipt_id,
        "chapter": {
            "id": chapter["id"],
            "ordinal": chapter.get("ordinal"),
            "title": chapter["title"],
        },
        "chapter_sha256": chapter_sha256,
        "payload_length": payload_length,
        "byte_source": source,
        "verification": verification,
        "opened_at": now_iso(),
        "statement": "本回执由终端在逐章一致性核验通过、且章节处于当前获准范围后实际打开正文时出具。",
    }
    return terminal_trust.sign(f"terminal-{terminal_id}", doc)


def verify_read_receipt(
    receipt: dict[str, Any], terminal_secrets: dict[str, str]
) -> bool:
    return TrustStore.verify_with(receipt, terminal_secrets)
