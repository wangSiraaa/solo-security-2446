"""The concrete bytes of an accepted exhibition catalog.

A :class:`CatalogBundle` is one deterministic file that travels offline and is
bound by the sign-off receipt.  Layout (all integers/offsets are explicit so
that ``章界`` are real byte ranges, not logical guesses)::

    +-----------------+--------------------------------------------------+
    | magic 8 bytes   | ``EXHCAT1\\n``                                    |
    | length field    | 20-digit decimal manifest length + ``\\n`` (21 B)    |
    | manifest bytes  | canonical JSON of the manifest (chapter boundaries)|
    | body region     | concatenated canonical-JSON chapter payloads        |
    +-----------------+--------------------------------------------------+

Each chapter payload is itself canonical JSON::

    {"v":1,"chapter_id":...,"ordinal":...,"title":...,"text":...}

It deliberately contains **no release/issue id**: an unchanged chapter in a
later official release produces byte-identical payloads and therefore the
same trusted fingerprint, which is what lets an old terminal reuse its cache.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .util import canonical_json, sha256_hex

MAGIC = b"EXHCAT1\n"
LEN_WIDTH = 20
LEN_FIELD_SIZE = LEN_WIDTH + 1  # digits + newline
FORMAT_ID = "EXHCAT/1"
PAYLOAD_VERSION = 1


class BundleError(ValueError):
    """The bundle is not a well-formed EXHCAT/1 file."""


class BundleIntegrityError(BundleError):
    """A byte range or fingerprint does not match the manifest."""


@dataclass(frozen=True)
class ChapterSlice:
    chapter_id: str
    ordinal: int
    title: str
    text: str
    rel_offset: int
    length: int
    abs_offset: int
    payload_sha256: str
    payload: bytes

    def as_export(self) -> dict[str, Any]:
        """The chapter export handed to a reader terminal."""
        return {
            "chapter_id": self.chapter_id,
            "ordinal": self.ordinal,
            "title": self.title,
            "text": self.text,
            "payload_sha256": self.payload_sha256,
            "boundary": {"offset": self.abs_offset, "length": self.length},
        }


@dataclass
class ParsedBundle:
    data: bytes
    manifest: dict[str, Any]
    manifest_bytes: bytes
    manifest_sha256: str
    body_start: int
    body: bytes

    def descriptor(self, chapter_id: str) -> dict[str, Any]:
        for ch in self.manifest.get("chapters", []):
            if ch["id"] == chapter_id:
                return ch
        raise KeyError(chapter_id)

    def chapter_slice(self, chapter_id: str) -> ChapterSlice:
        desc = self.descriptor(chapter_id)
        start = self.body_start + int(desc["body_offset"])
        end = start + int(desc["length"])
        if end > len(self.data):
            raise BundleIntegrityError(f"章界越界：{chapter_id}")
        payload = self.data[start:end]
        actual = sha256_hex(payload)
        if actual != desc["sha256"]:
            raise BundleIntegrityError(
                f"章节 {chapter_id} 字节指纹不符：manifest={desc['sha256']} actual={actual}"
            )
        record = json.loads(payload.decode("utf-8"))
        return ChapterSlice(
            chapter_id=desc["id"],
            ordinal=int(desc["ordinal"]),
            title=desc["title"],
            text=record["text"],
            rel_offset=int(desc["body_offset"]),
            length=int(desc["length"]),
            abs_offset=start,
            payload_sha256=actual,
            payload=payload,
        )

    def all_slices(self) -> list[ChapterSlice]:
        return [self.chapter_slice(ch["id"]) for ch in self.manifest["chapters"]]


@dataclass
class ChapterCheck:
    chapter_id: str
    expected_sha256: str
    actual_sha256: str | None
    boundary_ok: bool
    hash_ok: bool
    status: str  # verified | mismatch | missing


@dataclass
class BundleCheck:
    well_formed: bool
    manifest_sha256: str | None
    bundle_sha256: str
    length_ok: bool = False
    body_sha_ok: bool = False
    chapters: list[ChapterCheck] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (
            self.well_formed
            and self.length_ok
            and self.body_sha_ok
            and all(c.status == "verified" for c in self.chapters)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "well_formed": self.well_formed,
            "manifest_sha256": self.manifest_sha256,
            "bundle_sha256": self.bundle_sha256,
            "length_ok": self.length_ok,
            "body_sha_ok": self.body_sha_ok,
            "chapters": [c.__dict__ for c in self.chapters],
            "errors": self.errors,
            "ok": self.ok,
        }


def chapter_payload(chapter: dict[str, Any]) -> bytes:
    record = {
        "v": PAYLOAD_VERSION,
        "chapter_id": chapter["id"],
        "ordinal": int(chapter.get("ordinal", 0)),
        "title": chapter["title"],
        "text": chapter["text"],
    }
    return canonical_json(record)


def build_bundle(
    *,
    designation_id: str,
    title: str,
    issue_id: str,
    issue_name: str,
    release_id: str,
    chapters: list[dict[str, Any]],
) -> tuple[bytes, dict[str, Any]]:
    """Build the deterministic formal catalog bytes and its manifest."""
    if not chapters:
        raise BundleError("馆册至少要有一章")
    payloads: list[bytes] = []
    descriptors: list[dict[str, Any]] = []
    cursor = 0
    for index, chapter in enumerate(chapters, start=1):
        payload = chapter_payload(chapter)
        payloads.append(payload)
        descriptors.append(
            {
                "id": chapter["id"],
                "ordinal": int(chapter.get("ordinal", index)),
                "title": chapter["title"],
                "body_offset": cursor,
                "length": len(payload),
                "sha256": sha256_hex(payload),
                "audience_halls": list(chapter.get("audience_halls", ["hall-main", "hall-old"])),
            }
        )
        cursor += len(payload)

    body = b"".join(payloads)
    manifest: dict[str, Any] = {
        "format": FORMAT_ID,
        "schema": 1,
        "designation_id": designation_id,
        "title": title,
        "issue_id": issue_id,
        "issue_name": issue_name,
        "release_id": release_id,
        "chapter_count": len(chapters),
        "chapters": descriptors,
        "body": {"length": len(body), "sha256": sha256_hex(body)},
    }
    manifest_bytes = canonical_json(manifest)
    length_field = f"{len(manifest_bytes):0{LEN_WIDTH}d}".encode("ascii") + b"\n"
    if len(length_field) != LEN_FIELD_SIZE:  # pragma: no cover - defensive
        raise BundleError("manifest 长度字段宽度异常")
    bundle = MAGIC + length_field + manifest_bytes + body
    return bundle, manifest


def parse_bundle(data: bytes) -> ParsedBundle:
    if not isinstance(data, (bytes, bytearray)):
        raise BundleError("馆册字节必须是 bytes")
    data = bytes(data)
    if not data.startswith(MAGIC):
        raise BundleError("不是 EXHCAT/1 馆册：魔数不符")
    pos = len(MAGIC)
    length_field = data[pos : pos + LEN_FIELD_SIZE]
    if len(length_field) != LEN_FIELD_SIZE or not length_field.endswith(b"\n"):
        raise BundleError("manifest 长度字段缺失或损坏")
    try:
        manifest_len = int(length_field[:-1].decode("ascii"))
    except ValueError as exc:
        raise BundleError("manifest 长度字段不是十进制数") from exc
    manifest_start = pos + LEN_FIELD_SIZE
    manifest_end = manifest_start + manifest_len
    if manifest_end > len(data):
        raise BundleError("manifest 声明长度超出文件")
    manifest_bytes = data[manifest_start:manifest_end]
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError(f"manifest 不是合法 UTF-8 JSON：{exc}") from exc
    if manifest.get("format") != FORMAT_ID:
        raise BundleError("manifest format 标识不符")
    body_start = manifest_end
    body = data[body_start:]
    declared_body = manifest.get("body", {})
    if declared_body.get("length") != len(body):
        raise BundleIntegrityError(
            f"正文区长度不符：manifest={declared_body.get('length')} actual={len(body)}"
        )
    return ParsedBundle(
        data=data,
        manifest=manifest,
        manifest_bytes=manifest_bytes,
        manifest_sha256=sha256_hex(manifest_bytes),
        body_start=body_start,
        body=body,
    )


def check_bundle(data: bytes) -> BundleCheck:
    """Independently recompute every fingerprint and boundary."""
    bundle_sha = sha256_hex(data)
    try:
        parsed = parse_bundle(data)
    except BundleError as exc:
        return BundleCheck(
            well_formed=False,
            manifest_sha256=None,
            bundle_sha256=bundle_sha,
            errors=[str(exc)],
        )

    checks: list[ChapterCheck] = []
    for desc in parsed.manifest["chapters"]:
        start = parsed.body_start + int(desc["body_offset"])
        end = start + int(desc["length"])
        if end > len(parsed.data):
            checks.append(
                ChapterCheck(desc["id"], desc["sha256"], None, False, False, "missing")
            )
            continue
        payload = parsed.data[start:end]
        actual = sha256_hex(payload)
        boundary_ok = (
            end - start == int(desc["length"])
            and payload[:1] == b"{"  # payloads are canonical JSON objects
        )
        hash_ok = hmac_compare(actual, desc["sha256"])
        status = "verified" if boundary_ok and hash_ok else "mismatch"
        checks.append(
            ChapterCheck(desc["id"], desc["sha256"], actual, boundary_ok, hash_ok, status)
        )

    body_ok = hmac_compare(sha256_hex(parsed.body), parsed.manifest["body"]["sha256"])
    length_ok = len(data) == parsed.body_start + int(parsed.manifest["body"]["length"])
    return BundleCheck(
        well_formed=True,
        manifest_sha256=parsed.manifest_sha256,
        bundle_sha256=bundle_sha,
        length_ok=length_ok,
        body_sha_ok=body_ok,
        chapters=checks,
        errors=[] if all(c.status == "verified" for c in checks) and body_ok and length_ok
        else ["存在章界/指纹不一致"],
    )


def hmac_compare(a: str, b: str) -> bool:
    import hmac

    return hmac.compare_digest(a, b)
