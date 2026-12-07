"""可复现的端到端验证故事，覆盖题目全部验证点。

四个独立状态目录，避免时间线互相污染：

01-same-name-two-catalogs  同名两期完整馆册 + 取件核验 + 真实读取回执 + 调包/篡改负例
02-interrupt-resume         正常中断、检查点、跨天一轮重领续传
03-byte-binding-and-grant   单变正式版改变核验内容；冻结同份凭件拒新字节；换获准章节得不同范围
04-old-terminal-cache       旧终端小落盘、未变章同指纹重用、老馆许可有效、借出机每天一轮
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import catalogs as C
from .kiosk import ContactSchedule, LendingKiosk, NoContactRoundToday, TransferInterrupted
from .receipts import time_ok
from .service import CatalogService
from .terminal import ReaderTerminal, TerminalError
from .trust import TrustStore
from .util import read_jsonl, sha256_hex


class CheckBook:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    def expect(self, name: str, condition: bool, detail: Any = "") -> bool:
        self.checks.append({"name": name, "ok": bool(condition), "detail": detail})
        return bool(condition)


def _make_terminal_world(
    root: Path,
    *,
    terminal_id: str,
    terminal_name: str,
    hall: dict[str, str],
    authority: dict[str, str],
    license_id: str,
    chapter_ids: list[str],
    note: str,
    cache_quota_bytes: int = 20_000_000,
):
    root.mkdir(parents=True, exist_ok=True)
    service = CatalogService(root / "service")
    hall_trust = TrustStore(root / "hall-keys.json")
    kiosk = LendingKiosk(root / "kiosk", service)
    terminal = ReaderTerminal(
        root / "terminal",
        terminal_id=terminal_id,
        name=terminal_name,
        hall_id=hall["id"],
        cache_quota_bytes=cache_quota_bytes,
    )
    anchors = service.anchor_set()
    anchors.update(hall_trust.anchor_set([authority["id"]]))
    terminal.install_anchors(anchors)
    from .receipts import build_reading_license

    license_doc = build_reading_license(
        hall_trust,
        license_id=license_id,
        issuer_id=authority["id"],
        issuer_name=authority["name"],
        hall_id=hall["id"],
        hall_name=hall["name"],
        terminal_id=terminal_id,
        designation_id=C.DESIGNATION_ID,
        chapter_ids=chapter_ids,
        release_ids=["*"],
        valid_days=36500,
        note=note,
    )
    terminal.install_license(license_doc)
    return service, hall_trust, kiosk, terminal, anchors, license_doc


def _open_all(terminal: ReaderTerminal, release_id: str, chapter_ids: list[str]) -> list[dict]:
    views = []
    for cid in chapter_ids:
        view = terminal.open_chapter(release_id, cid)
        assert terminal.verify_own_read_receipt(view["read_receipt"]), "读取回执自身签名失效"
        views.append({
            "chapter_id": cid,
            "title": view["chapter"]["title"],
            "text": view["chapter"]["text"],
            "sha256": view["chapter_sha256"],
            "source": view["byte_source"],
            "read_receipt_id": view["read_receipt"]["receipt_id"],
            "read_receipt_sig_ok": True,
            "opened_at": view["opened_at"],
        })
    return views


# ---------------------------------------------------------------------------
# 场景 1：同名两册 + 核验 + 回执 + 调包/篡改
# ---------------------------------------------------------------------------

def scenario_identity(base: Path, cb: CheckBook) -> dict[str, Any]:
    root = base / "01-same-name-two-catalogs"
    svc, hall_trust, kiosk, term, anchors, _lic = _make_terminal_world(
        root,
        terminal_id=C.TERMINAL_CLASS["id"],
        terminal_name=C.TERMINAL_CLASS["name"],
        hall=C.HALL_MAIN,
        authority=C.HALL_AUTHORITY_MAIN,
        license_id="lic-main-all",
        chapter_ids=["*"],
        note="合成教室二号终端：同名两期完整馆册、全章阅读",
    )
    r1 = svc.accept_release(C.RELEASE_ISS1, receipt_id="signoff-dengshi-iss1")
    r2 = svc.accept_release(C.RELEASE_ISS2, receipt_id="signoff-dengshi-iss2")
    kiosk.publish_package(C.RELEASE_ISS1["release_id"], chunk_size=2048)
    kiosk.publish_package(C.RELEASE_ISS2["release_id"], chunk_size=2048)

    schedule = ContactSchedule(rounds_per_day=1)
    o1 = term.fetch_from_kiosk(
        kiosk, C.RELEASE_ISS1["release_id"], schedule=schedule, mode="both",
        round_byte_budget=20_000_000,
    )
    schedule.advance_day()
    o2 = term.fetch_from_kiosk(
        kiosk, C.RELEASE_ISS2["release_id"], schedule=schedule, mode="both",
        round_byte_budget=20_000_000,
    )

    opens1 = _open_all(term, C.RELEASE_ISS1["release_id"], ["ch1", "ch2", "ch3"])
    opens2 = _open_all(term, C.RELEASE_ISS2["release_id"], ["ch1", "ch2", "ch3"])

    # Restart from disk: history and receipts survive; a re-read increments.
    restarted = term.restart()
    history_before = restarted.opened_history()
    receipts_before = restarted.read_receipts()
    reread = restarted.open_chapter(C.RELEASE_ISS1["release_id"], "ch1")
    index_entry = restarted.opened_before(C.RELEASE_ISS1["release_id"], "ch1")

    # End-to-end swap terminal: R2 bytes placed under the R1 receipt/release.
    swap = ReaderTerminal(root / "swap-terminal", terminal_id="term-swap-01",
                          name="同名调包核验终端", hall_id=C.HALL_MAIN["id"])
    swap.install_anchors(anchors)
    from .receipts import build_reading_license

    swap_lic = build_reading_license(
        hall_trust,
        license_id="lic-swap-all", issuer_id=C.HALL_AUTHORITY_MAIN["id"],
        issuer_name=C.HALL_AUTHORITY_MAIN["name"], hall_id=C.HALL_MAIN["id"],
        hall_name=C.HALL_MAIN["name"], terminal_id="term-swap-01",
        designation_id=C.DESIGNATION_ID, chapter_ids=["*"], release_ids=["*"],
        valid_days=36500,
    )
    swap.install_license(swap_lic)
    swap.store_receipt(r1["receipt"])
    (swap.bundles_dir / f"{C.RELEASE_ISS1['release_id']}.bin").write_bytes(
        Path(r2["bundle_path"]).read_bytes()
    )
    swap_report = swap.verify_release(C.RELEASE_ISS1["release_id"])
    pending = swap.pending_checks()
    swap_open_code = None
    try:
        swap.open_chapter(C.RELEASE_ISS1["release_id"], "ch1")
    except TerminalError as exc:
        swap_open_code = exc.code

    cross_12 = term.inspect_bundle_against_receipt(
        r1["receipt"], Path(r2["bundle_path"]).read_bytes())
    cross_21 = term.inspect_bundle_against_receipt(
        r2["receipt"], Path(r1["bundle_path"]).read_bytes())
    tampered = bytearray(Path(r1["bundle_path"]).read_bytes())
    tampered[100] ^= 0xFF
    tamper_check = term.inspect_bundle_against_receipt(r1["receipt"], bytes(tampered))
    control = term.inspect_bundle_against_receipt(
        r1["receipt"], Path(r1["bundle_path"]).read_bytes())

    cb.expect("同名两册：书名与称号完全相同",
              r1["catalog"]["title"] == r2["catalog"]["title"] == C.TITLE
              and r1["catalog"]["designation_id"] == r2["catalog"]["designation_id"] == C.DESIGNATION_ID,
              f"{r1['catalog']['title']} / {r1['catalog']['designation_id']}")
    cb.expect("同名两册是合法不同版本：release/凭件/整卷指纹均不同",
              r1["release_id"] != r2["release_id"]
              and r1["receipt_id"] != r2["receipt_id"]
              and r1["bundle_sha256"] != r2["bundle_sha256"]
              and r1["manifest_sha256"] != r2["manifest_sha256"],
              f"R1={r1['bundle_sha256'][:16]} R2={r2['bundle_sha256'][:16]}")
    cb.expect("第壹期三章核验通过并出具可验真读取回执",
              o1["verification"]["verdict"] == "confirmed"
              and all(o["read_receipt_sig_ok"] for o in opens1)
              and "春灯第一夜" in opens1[0]["text"]
              and "人声顶沸" in opens1[1]["text"],
              o1["verification"]["verdict"])
    cb.expect("第贰期三章核验通过，正文确为秋灯版而非春灯版",
              o2["verification"]["verdict"] == "confirmed"
              and all(o["read_receipt_sig_ok"] for o in opens2)
              and "秋灯开坊" in opens2[0]["title"]
              and "扎秋灯" in opens2[0]["text"]
              and "十二道手" in opens2[1]["text"]
              and "春灯第一夜" not in "".join(o["text"] for o in opens2),
              o2["verification"]["verdict"])
    cb.expect("重启后开放史/读取回执持久，重复打开计数累加",
              len(history_before) == 6 and len(receipts_before) == 6
              and index_entry is not None and index_entry["open_count"] == 2
              and restarted.verify_own_read_receipt(reread["read_receipt"]),
              f"opens={len(history_before)} receipts={len(receipts_before)} count={index_entry and index_entry['open_count']}")
    cb.expect("同名调包：R2 字节对 R1 冻结凭件被拒，章节进入待核查且不能开读",
              not cross_12["accepted_as_receipt_release"]
              and "bundle_digest_mismatch" in cross_12["binding_errors"]
              and "manifest_digest_mismatch" in cross_12["binding_errors"]
              and swap_report["verdict"] == "binding_mismatch_pending_check"
              and len(pending) >= 1 and swap_open_code == "chapter_pending_check",
              cross_12["binding_errors"][:4])
    cb.expect("反向调包同样被拒",
              not cross_21["accepted_as_receipt_release"]
              and "bundle_digest_mismatch" in cross_21["binding_errors"])
    cb.expect("单字节篡改被内容指纹核验捕获",
              not tamper_check["accepted_as_receipt_release"]
              and bool(tamper_check["binding_errors"] or not tamper_check["bundle_check"]["well_formed"]))
    cb.expect("对照：同份凭件对同份字节核验通过", control["accepted_as_receipt_release"])

    return {
        "state_dir": str(root),
        "r1": {"release_id": r1["release_id"], "receipt_id": r1["receipt_id"],
               "bundle_sha256": r1["bundle_sha256"], "manifest_sha256": r1["manifest_sha256"]},
        "r2": {"release_id": r2["release_id"], "receipt_id": r2["receipt_id"],
               "bundle_sha256": r2["bundle_sha256"], "manifest_sha256": r2["manifest_sha256"]},
        "fetch_r1": {"items": o1["items_done"], "assembled": o1["bundle_assembled"],
                     "verdict": o1["verification"]["verdict"], "round": o1["round"]},
        "fetch_r2": {"items": o2["items_done"], "assembled": o2["bundle_assembled"],
                     "verdict": o2["verification"]["verdict"], "round": o2["round"]},
        "opens_issue1": opens1,
        "opens_issue2": opens2,
        "restart": {"history_count": len(history_before), "receipt_count": len(receipts_before),
                    "reread_receipt": reread["read_receipt"]["receipt_id"],
                    "ch1_open_count": index_entry["open_count"]},
        "swap": {"verdict": swap_report["verdict"], "pending_chapters": len(pending),
                 "open_block_code": swap_open_code,
                 "cross_errors": cross_12["binding_errors"]},
        "tamper_errors": tamper_check["binding_errors"] or tamper_check["bundle_check"]["errors"],
        "terminal_status": term.status_text(kiosk),
    }


# ---------------------------------------------------------------------------
# 场景 2：正常中断 + 跨天重领续传
# ---------------------------------------------------------------------------

def scenario_interrupt(base: Path, cb: CheckBook) -> dict[str, Any]:
    root = base / "02-interrupt-resume"
    svc, _ht, kiosk, term, _anchors, _lic = _make_terminal_world(
        root,
        terminal_id="term-interrupt-01",
        terminal_name="中断重领验证终端",
        hall=C.HALL_OLD,
        authority=C.HALL_AUTHORITY_OLD,
        license_id="lic-interrupt-old",
        chapter_ids=["*"],
        note="老馆终端：整卷分块传输，模拟一次正常断线后次日重领",
    )
    rid = C.RELEASE_ISS1["release_id"]
    r1 = svc.accept_release(C.RELEASE_ISS1, receipt_id="signoff-interrupt-iss1")
    pkg = kiosk.publish_package(rid, chunk_size=128)
    total_chunks = len(pkg.manifest["chunks"])
    schedule = ContactSchedule(rounds_per_day=1)

    interrupt_message = None
    try:
        term.fetch_from_kiosk(
            kiosk, rid, schedule=schedule, mode="bundle",
            round_byte_budget=10_000_000, interrupt_after_items=4,
        )
    except TransferInterrupted as exc:
        interrupt_message = str(exc)

    cp_after_interrupt = term.checkpoint_summary(rid, pkg)
    chunks_on_disk_after_interrupt = len(
        list((term.transfers_dir / rid / "chunks").glob("chunk-*.bin")))
    report_after_interrupt = term.verify_release(rid)
    queryable_after_interrupt = [
        r["chapter_id"] for r in term.readable_overview()["openable"] if r["release_id"] == rid
    ]
    same_day_blocked = False
    try:
        schedule.begin_round(purpose="same-day-retry-should-be-refused")
    except NoContactRoundToday:
        same_day_blocked = True

    day2 = schedule.advance_day()
    o2 = term.fetch_from_kiosk(
        kiosk, rid, schedule=schedule, mode="bundle", round_byte_budget=10_000_000,
    )
    opened = term.open_chapter(rid, "ch2")

    second_keys = [d["key"] for d in o2["delivered"] if d["kind"] == "chunk"]
    expected_resume_keys = [str(i) for i in range(3, total_chunks)]
    chunk_files_on_disk = len(list((term.transfers_dir / rid / "chunks").glob("chunk-*.bin")))

    cb.expect("中断发生且已收 3 个块落检查点（收据+3块共4项后断线）",
              interrupt_message is not None and cp_after_interrupt["chunk_count"] == 3
              and chunks_on_disk_after_interrupt == 3,
              f"msg={interrupt_message}; chunks={cp_after_interrupt['chunk_count']}; "
              f"files={chunks_on_disk_after_interrupt}")
    cb.expect("中断时整卷未齐、章节尚不可开（等待代价可见）",
              not cp_after_interrupt["bundle_assembled"]
              and report_after_interrupt["verdict"] == "partially_verified"
              and queryable_after_interrupt == [],
              report_after_interrupt["verdict"])
    cb.expect("借出机每天只接一轮：当天第二轮被拒", same_day_blocked, schedule.snapshot())
    cb.expect("次日新一轮重领只补缺失块、不重发已落盘块",
              day2["day"] == 2 and o2["round"]["day"] == 2
              and second_keys == expected_resume_keys
              and o2["bundle_assembled"]
              and o2["verification"]["verdict"] == "confirmed",
              f"resume_keys={second_keys[:3]}...{second_keys[-2:]} total={total_chunks}")
    cb.expect("重领完成后整卷指纹核验通过并能真实打开第二章（含原错字版）",
              opened["chapter_sha256"] == r1["chapter_sha256"]["ch2"]
              and "人声顶沸" in opened["chapter"]["text"]
              and term.verify_own_read_receipt(opened["read_receipt"]),
              opened["read_receipt"]["receipt_id"])

    status = term.status_report(kiosk)
    wait = next(r["wait_cost"] for r in status["releases"] if r["release_id"] == rid)
    return {
        "state_dir": str(root),
        "total_chunks": total_chunks,
        "interrupt_message": interrupt_message,
        "checkpoint_after_interrupt": cp_after_interrupt,
        "verdict_after_interrupt": report_after_interrupt["verdict"],
        "same_day_second_round_blocked": same_day_blocked,
        "resume_outcome": {
            "day": o2["round"]["day"], "delivered_items": o2["items_done"],
            "resume_chunk_keys": second_keys, "assembled": o2["bundle_assembled"],
            "verdict": o2["verification"]["verdict"],
        },
        "opened_ch2_receipt": opened["read_receipt"]["receipt_id"],
        "wait_cost_after_completion": wait,
        "terminal_status_after_resume": term.status_text(kiosk),
    }


# ---------------------------------------------------------------------------
# 场景 3：单变正式版 / 冻结凭件 / 换获准章节
# ---------------------------------------------------------------------------

def scenario_byte_bound(base: Path, cb: CheckBook) -> dict[str, Any]:
    root = base / "03-byte-binding-and-grant"
    svc, hall_trust, kiosk, term, _anchors, _lic = _make_terminal_world(
        root,
        terminal_id=C.TERMINAL_OLD["id"],
        terminal_name=C.TERMINAL_OLD["name"],
        hall=C.HALL_OLD,
        authority=C.HALL_AUTHORITY_OLD,
        license_id="lic-old-ch12",
        chapter_ids=["ch1", "ch2"],
        note="老馆旧终端：先持 ch1/ch2 许可",
    )
    r1 = svc.accept_release(C.RELEASE_ISS1, receipt_id="signoff-frozen-iss1")
    r11 = svc.accept_release(C.RELEASE_ISS1_PATCH, receipt_id="signoff-frozen-iss1-r11")
    kiosk.publish_package(C.RELEASE_ISS1["release_id"], chunk_size=4096)
    rid1 = C.RELEASE_ISS1["release_id"]
    rid11 = C.RELEASE_ISS1_PATCH["release_id"]

    schedule = ContactSchedule(1)
    fetch = term.fetch_from_kiosk(
        kiosk, rid1, schedule=schedule, mode="bundle", round_byte_budget=20_000_000)
    open_ch1 = term.open_chapter(rid1, "ch1")
    open_ch2 = term.open_chapter(rid1, "ch2")
    ch3_denied_g1 = None
    try:
        term.open_chapter(rid1, "ch3")
    except TerminalError as exc:
        ch3_denied_g1 = exc.code
    range_g1 = sorted(r["chapter_id"] for r in term.readable_overview()["openable"]
                      if r["release_id"] == rid1)

    frozen_path = Path(r1["receipt_path"])
    frozen_bytes_before = sha256_hex(frozen_path.read_bytes())
    frozen_receipt = r1["receipt"]

    r11_bytes = Path(r11["bundle_path"]).read_bytes()
    against_changed = term.inspect_bundle_against_receipt(frozen_receipt, r11_bytes)
    control_same = term.inspect_bundle_against_receipt(
        frozen_receipt, Path(r1["bundle_path"]).read_bytes())
    control_new = term.inspect_bundle_against_receipt(
        r11["receipt"], r11_bytes)
    frozen_bytes_after = sha256_hex(frozen_path.read_bytes())

    # Switch the terminal's OWN permitted chapters (same receipt + same bytes).
    from .receipts import build_reading_license

    lic_g2 = build_reading_license(
        hall_trust,
        license_id="lic-old-ch23",
        issuer_id=C.HALL_AUTHORITY_OLD["id"],
        issuer_name=C.HALL_AUTHORITY_OLD["name"],
        hall_id=C.HALL_OLD["id"], hall_name=C.HALL_OLD["name"],
        terminal_id=C.TERMINAL_OLD["id"], designation_id=C.DESIGNATION_ID,
        chapter_ids=["ch2", "ch3"], release_ids=["*"], valid_days=36500,
        note="老馆换发阅读许可：本终端获准章节改为 ch2/ch3",
    )
    term.install_license(lic_g2)
    range_g2 = sorted(r["chapter_id"] for r in term.readable_overview()["openable"]
                      if r["release_id"] == rid1)
    ch1_denied_g2 = None
    try:
        term.open_chapter(rid1, "ch1")
    except TerminalError as exc:
        ch1_denied_g2 = exc.code
    open_ch3_g2 = term.open_chapter(rid1, "ch3")
    open_ch2_g2 = term.open_chapter(rid1, "ch2")
    hist_ch1 = term.opened_before(rid1, "ch1")
    old_license_still_time_valid = time_ok(term.state["licenses"]["lic-old-ch12"]) is None

    same_ch1 = r1["chapter_sha256"]["ch1"] == r11["chapter_sha256"]["ch1"]
    same_ch3 = r1["chapter_sha256"]["ch3"] == r11["chapter_sha256"]["ch3"]
    diff_ch2 = r1["chapter_sha256"]["ch2"] != r11["chapter_sha256"]["ch2"]

    cb.expect("单变正式版只改 ch2：ch1/ch3 指纹逐字相同，ch2 改变",
              same_ch1 and same_ch3 and diff_ch2
              and "人声顶沸" in open_ch2["chapter"]["text"]
              and "人声鼎沸" in C.RELEASE_ISS1_PATCH["chapters"][1]["text"],
              {"ch1_equal": same_ch1, "ch3_equal": same_ch3, "ch2_changed": diff_ch2})
    cb.expect("冻结的同份签收凭件在全过程中字节未变",
              frozen_bytes_before == frozen_bytes_after,
              frozen_bytes_before[:16])
    cb.expect("冻结 R1 凭件拒绝单变 R1.1 字节（该验的内容随正式版改变）",
              not against_changed["accepted_as_receipt_release"]
              and "bundle_digest_mismatch" in against_changed["binding_errors"]
              and "manifest_digest_mismatch" in against_changed["binding_errors"]
              and any("receipt_chapter_claim_mismatch:ch2" in e
                      for e in against_changed["binding_errors"]),
              against_changed["binding_errors"])
    cb.expect("对照通过：R1 凭件配 R1 字节、R1.1 凭件配 R1.1 字节",
              control_same["accepted_as_receipt_release"]
              and control_new["accepted_as_receipt_release"])
    cb.expect("换权限前实际可读范围恰为获准的 ch1/ch2，ch3 被许可拒绝",
              range_g1 == ["ch1", "ch2"] and ch3_denied_g1 == "permission_denied",
              {"range_g1": range_g1, "ch3_code": ch3_denied_g1})
    cb.expect("同一冻结凭件/同一馆册字节，接入端换获准章节后实际可读范围变为 ch2/ch3",
              range_g2 == ["ch2", "ch3"] and ch1_denied_g2 == "permission_denied"
              and "另一串灯" in open_ch3_g2["chapter"]["text"]
              and term.verify_own_read_receipt(open_ch3_g2["read_receipt"])
              and term.verify_own_read_receipt(open_ch2_g2["read_receipt"]),
              {"range_g2": range_g2, "ch1_code": ch1_denied_g2})
    cb.expect("换权限后过往 ch1 开放记录仍在；老馆旧许可在有效期内",
              hist_ch1 is not None and hist_ch1["open_count"] >= 1
              and old_license_still_time_valid,
              {"hist_ch1": hist_ch1 and hist_ch1["first_opened_at"],
               "old_license_valid": old_license_still_time_valid})

    return {
        "state_dir": str(root),
        "release_r1": {"id": rid1, "receipt": r1["receipt_id"], "bundle_sha": r1["bundle_sha256"],
                       "chapter_sha": r1["chapter_sha256"]},
        "release_r11": {"id": rid11, "receipt": r11["receipt_id"], "bundle_sha": r11["bundle_sha256"],
                        "chapter_sha": r11["chapter_sha256"]},
        "frozen_receipt_file_sha_before": frozen_bytes_before,
        "frozen_receipt_file_sha_after": frozen_bytes_after,
        "inspect_frozen_vs_single_change": against_changed["binding_errors"],
        "control_r1_match": control_same["accepted_as_receipt_release"],
        "control_r11_match": control_new["accepted_as_receipt_release"],
        "readable_range_under_ch12": range_g1,
        "ch3_denied_code_g1": ch3_denied_g1,
        "readable_range_under_ch23": range_g2,
        "ch1_denied_code_g2": ch1_denied_g2,
        "opened_history_ch1": hist_ch1,
        "old_license_still_valid": old_license_still_time_valid,
        "terminal_status": term.status_text(kiosk),
    }


# ---------------------------------------------------------------------------
# 场景 4：旧终端增量落盘 + 指纹重用 + 老馆许可 + 每天一轮
# ---------------------------------------------------------------------------

def scenario_old_cache(base: Path, cb: CheckBook) -> dict[str, Any]:
    root = base / "04-old-terminal-cache"
    svc, _ht, kiosk, term, _anchors, lic = _make_terminal_world(
        root,
        terminal_id=C.TERMINAL_OLD["id"],
        terminal_name=C.TERMINAL_OLD["name"],
        hall=C.HALL_OLD,
        authority=C.HALL_AUTHORITY_OLD,
        license_id="lic-old-forever-ch12",
        chapter_ids=["ch1", "ch2"],
        note="老馆阅读许可长期有效，覆盖《灯市图录》称号各期；旧终端缓存空间小",
        cache_quota_bytes=64 * 1024,
    )
    rid1 = C.RELEASE_ISS1["release_id"]
    rid11 = C.RELEASE_ISS1_PATCH["release_id"]
    r1 = svc.accept_release(C.RELEASE_ISS1, receipt_id="signoff-old-iss1")
    r11 = svc.accept_release(C.RELEASE_ISS1_PATCH, receipt_id="signoff-old-r11")
    kiosk.publish_package(rid1, chunk_size=512)
    kiosk.publish_package(rid11, chunk_size=512)

    schedule = ContactSchedule(rounds_per_day=1)
    # 第 1 天：旧终端已领第壹期获准的 ch1/ch2（章节导出件路线），并确实开放过 ch1。
    o_day1 = term.fetch_from_kiosk(
        kiosk, rid1, schedule=schedule, mode="chapters",
        want_chapters=["ch1", "ch2"], round_byte_budget=8192)
    open_r1_ch1 = term.open_chapter(rid1, "ch1")
    r1_ch1_fp = open_r1_ch1["chapter_sha256"]

    same_day_blocked = False
    try:
        schedule.begin_round(purpose="same-day-second-round")
    except NoContactRoundToday:
        same_day_blocked = True
    schedule.advance_day()  # 第 2 天：单变正式版到达

    o_day2 = term.fetch_from_kiosk(
        kiosk, rid11, schedule=schedule, mode="chapters",
        want_chapters=["ch1", "ch2"], round_byte_budget=8192)
    open_r11_ch1 = term.open_chapter(rid11, "ch1")
    open_r11_ch2 = term.open_chapter(rid11, "ch2")

    events = read_jsonl(term.root / "events.jsonl")
    reuse_events = [e for e in events if e.get("action") == "chapter_fingerprint_reused"]
    day2_chapter_deliveries = [d["key"] for d in o_day2["delivered"] if d["kind"] == "chapter"]
    cache_stats = term.cache_stats()
    history = term.opened_history()
    schedule_blocked_day2 = False
    try:
        schedule.begin_round(purpose="same-day-second-round-again")
    except NoContactRoundToday:
        schedule_blocked_day2 = True

    delta_ch2_length = int(r11["exports"]["ch2"]["meta"]["boundary"]["length"])
    ch1_fp_equal = (
        r1_ch1_fp == open_r11_ch1["chapter_sha256"]
        == r1["chapter_sha256"]["ch1"] == r11["chapter_sha256"]["ch1"]
    )
    ch1_text_identical = open_r1_ch1["chapter"]["text"] == open_r11_ch1["chapter"]["text"]
    lic_check_r11 = term.check_license(rid11, "ch1")
    status = term.status_report(kiosk)
    r11_status = next(r for r in status["releases"] if r["release_id"] == rid11)

    cb.expect("第1天旧终端只领获准的 ch1/ch2 并真实开放 ch1",
              [d["key"] for d in o_day1["delivered"] if d["kind"] == "chapter"] == ["ch1", "ch2"]
              and "春灯第一夜" in open_r1_ch1["chapter"]["text"],
              o_day1["items_done"])
    cb.expect("每天只接一轮：第1天当天第二轮被拒", same_day_blocked)
    cb.expect("第2天升级单变版：本轮只新落盘变化的 ch2 一小部分，ch1 走指纹重用",
              day2_chapter_deliveries == ["ch2"]
              and o_day2["content_bytes_written"] == delta_ch2_length
              and o_day2["new_cache_bytes_written"] == delta_ch2_length
              and any(e.get("release_id") == rid11 and e.get("chapter_id") == "ch1"
                      for e in reuse_events),
              {"delivered_chapters": day2_chapter_deliveries,
               "content_bytes": o_day2["content_bytes_written"],
               "delta_ch2_bytes": delta_ch2_length,
               "reuse_events": [(e["release_id"], e["chapter_id"]) for e in reuse_events]})
    cb.expect("未变章 ch1 跨版本同指纹、同正文，按同一可信指纹重用",
              ch1_fp_equal and ch1_text_identical
              and open_r11_ch1["byte_source"] == "cache_reuse"
              and term.verify_own_read_receipt(open_r11_ch1["read_receipt"]),
              r11["chapter_sha256"]["ch1"][:16])
    cb.expect("变化章 ch2 取到新字节并核验开放，正文为鼎沸订正版",
              open_r11_ch2["chapter_sha256"] == r11["chapter_sha256"]["ch2"]
              and "人声鼎沸" in open_r11_ch2["chapter"]["text"]
              and "人声顶沸" not in open_r11_ch2["chapter"]["text"]
              and term.verify_own_read_receipt(open_r11_ch2["read_receipt"]),
              open_r11_ch2["chapter_sha256"][:16])
    cb.expect("缓存按指纹去重：旧 ch1/旧 ch2/新 ch2 共 3 个块，配额内",
              cache_stats["blob_count"] == 3 and cache_stats["within_quota"],
              {"blobs": cache_stats["blob_count"], "used": cache_stats["used_bytes"],
               "quota": cache_stats["quota_bytes"]})
    cb.expect("老馆阅读许可在当前日期仍有效，覆盖新发行版 ch1",
              lic_check_r11["ok"] and lic["expires_at"] and lic["expires_at"].startswith("21"),
              lic["expires_at"])
    cb.expect("第2天用满一轮后当天再联络仍被拒；开放史完整保留 3 次真实打开",
              schedule_blocked_day2 and schedule.snapshot()["day"] == 2
              and len(history) == 3
              and {(h["release_id"], h["chapter_id"]) for h in history}
              == {(rid1, "ch1"), (rid11, "ch1"), (rid11, "ch2")},
              {"schedule": schedule.snapshot(), "history": [(h["release_id"][-12:], h["chapter_id"]) for h in history]})
    cb.expect("系统给出先可查范围与补齐等待代价：R1.1 获准 ch1/ch2 立即在列",
              r11_status["queryable_now"] == ["ch1", "ch2"]
              and r11_status["wait_cost"]["additional_contact_rounds_estimate"] is not None,
              {"queryable_now": r11_status["queryable_now"], "wait": r11_status["wait_cost"]})

    return {
        "state_dir": str(root),
        "day1_fetch": {"delivered": o_day1["delivered"], "round": o_day1["round"]},
        "day2_fetch": {"delivered": o_day2["delivered"], "round": o_day2["round"],
                       "content_bytes_written": o_day2["content_bytes_written"],
                       "new_cache_bytes_written": o_day2["new_cache_bytes_written"]},
        "delta_ch2_payload_bytes": delta_ch2_length,
        "fingerprint_reuse_events": reuse_events,
        "ch1_fingerprint_cross_release": r1["chapter_sha256"]["ch1"],
        "ch2_fingerprint_r1": r1["chapter_sha256"]["ch2"],
        "ch2_fingerprint_r11": r11["chapter_sha256"]["ch2"],
        "cache_stats": {k: v for k, v in cache_stats.items() if k != "blobs"},
        "opened_history": history,
        "schedule_final": schedule.snapshot(),
        "r11_queryable_now": r11_status["queryable_now"],
        "r11_wait_cost": r11_status["wait_cost"],
        "terminal_status": term.status_text(kiosk),
    }


SCENARIOS = [
    ("same-name-two-catalogs", scenario_identity),
    ("interrupt-resume", scenario_interrupt),
    ("byte-binding-and-grant", scenario_byte_bound),
    ("old-terminal-cache", scenario_old_cache),
]


def run_all(base_dir: str | Path) -> dict[str, Any]:
    base = Path(base_dir)
    base.mkdir(parents=True, exist_ok=True)
    cb = CheckBook()
    scenarios: dict[str, Any] = {}
    for name, func in SCENARIOS:
        scenarios[name] = func(base, cb)
    return {"base_dir": str(base), "checks": cb.checks, "scenarios": scenarios}


def format_demo(result: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("离线展册签收凭件与阅览终端核验演示（catalogdesk，仅标准库）")
    lines.append("=" * 78)
    lines.append(f"状态根目录：{result['base_dir']}")
    lines.append("核心问题：两份同名《灯市图录》（第壹期/第贰期），终端凭签名签收凭件 +")
    lines.append("逐字节指纹 + 章界 + 批准来路证明打开的是已验收版本；逐章核验、陆续开放。")
    lines.append("")

    def check_line(c: dict[str, Any]) -> str:
        detail = c["detail"]
        detail_text = "" if isinstance(detail, (dict, list)) else f"  —— {detail}"
        return f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}{detail_text}"

    titles = {
        "same-name-two-catalogs": "场景一　同名两册完整馆册 · 核验 · 真实读取回执 · 调包/篡改",
        "interrupt-resume": "场景二　正常中断与跨天重领续传（借出机每天一轮）",
        "byte-binding-and-grant": "场景三　单变正式版改变核验内容 · 冻结凭件 · 换获准章节",
        "old-terminal-cache": "场景四　旧终端小落盘 · 未变章同指纹重用 · 老馆许可有效",
    }
    # Detailed evidence blocks per scenario.
    for name in ("same-name-two-catalogs", "interrupt-resume", "byte-binding-and-grant", "old-terminal-cache"):
        sc = result["scenarios"][name]
        lines.append("")
        lines.append(titles[name])
        lines.append("-" * 78)
        if name == "same-name-two-catalogs":
            s = sc
            lines.append(
                f"  R1《{s['r1']['release_id']}》 receipt={s['r1']['receipt_id']}\n"
                f"    bundle_sha256={s['r1']['bundle_sha256']}\n"
                f"  R2《{s['r2']['release_id']}》 receipt={s['r2']['receipt_id']}\n"
                f"    bundle_sha256={s['r2']['bundle_sha256']}"
            )
            lines.append(f"  取件：R1 {s['fetch_r1']}；R2 {s['fetch_r2']}")
            lines.append("  R1 读取回执：")
            for o in s["opens_issue1"]:
                lines.append(f"    {o['chapter_id']} {o['title']} 指纹={o['sha256'][:20]}… "
                             f"来源={o['source']} 回执={o['read_receipt_id']} 签名验真={o['read_receipt_sig_ok']}")
            lines.append("  R2 读取回执：")
            for o in s["opens_issue2"]:
                lines.append(f"    {o['chapter_id']} {o['title']} 指纹={o['sha256'][:20]}… "
                             f"来源={o['source']} 回执={o['read_receipt_id']} 签名验真={o['read_receipt_sig_ok']}")
            lines.append(f"  重启持久化：{s['restart']}")
            lines.append(f"  调包终端：{s['swap']}")
            lines.append(f"  篡改核验错误：{s['tamper_errors']}")
        elif name == "interrupt-resume":
            s = sc
            lines.append(f"  整卷分块数={s['total_chunks']}；中断信息：{s['interrupt_message']}")
            lines.append(f"  中断后检查点：{s['checkpoint_after_interrupt']}")
            lines.append(f"  中断后判定={s['verdict_after_interrupt']}；当天二轮被拒={s['same_day_second_round_blocked']}")
            lines.append(f"  次日续传：{s['resume_outcome']}")
            lines.append(f"  重领后开 ch2 回执={s['opened_ch2_receipt']}")
            lines.append("  终端状态（重领完成后）：")
            lines.extend("    " + ln for ln in s["terminal_status_after_resume"].splitlines())
        elif name == "byte-binding-and-grant":
            s = sc
            lines.append(f"  R1  章指纹：{s['release_r1']['chapter_sha']}")
            lines.append(f"  R1.1章指纹：{s['release_r11']['chapter_sha']}")
            lines.append(f"  冻结凭件文件 sha 前后一致：{s['frozen_receipt_file_sha_before'] == s['frozen_receipt_file_sha_after']}")
            lines.append(f"  冻结凭件验单变字节的错误：{s['inspect_frozen_vs_single_change']}")
            lines.append(f"  对照通过：R1={s['control_r1_match']} R1.1={s['control_r11_match']}")
            lines.append(f"  许可 ch1/ch2 时可读范围={s['readable_range_under_ch12']}，ch3 拒绝码={s['ch3_denied_code_g1']}")
            lines.append(f"  换许可 ch2/ch3 后可读范围={s['readable_range_under_ch23']}，ch1 拒绝码={s['ch1_denied_code_g2']}")
            lines.append(f"  换权后 ch1 过往记录={s['opened_history_ch1'] and s['opened_history_ch1']['first_opened_at']}")
            lines.append(f"  老馆旧许可仍有效={s['old_license_still_valid']}")
            lines.append("  终端状态（换权后）：")
            lines.extend("    " + ln for ln in s["terminal_status"].splitlines())
        else:
            s = sc
            lines.append(f"  第1天：{s['day1_fetch']}")
            lines.append(f"  第2天：{s['day2_fetch']}（变化章载荷 {s['delta_ch2_payload_bytes']} 字节）")
            lines.append(f"  指纹重用事件：{[(e['release_id'][-6:], e['chapter_id']) for e in s['fingerprint_reuse_events']]}")
            lines.append(f"  ch1 跨版本同一指纹：{s['ch1_fingerprint_cross_release']}")
            lines.append(f"  ch2 指纹 R1={s['ch2_fingerprint_r1'][:16]} → R1.1={s['ch2_fingerprint_r11'][:16]}")
            lines.append(f"  缓存统计：{s['cache_stats']}")
            lines.append(f"  开放史：{[(h['release_id'][-6:], h['chapter_id'], h['read_receipt_id']) for h in s['opened_history']]}")
            lines.append(f"  联络轮日程：{s['schedule_final']}")
            lines.append(f"  R1.1 现在即可查范围={s['r11_queryable_now']}；等待代价={s['r11_wait_cost']}")
            lines.append("  终端状态（第2天升级后）：")
            lines.extend("    " + ln for ln in s["terminal_status"].splitlines())

    lines.append("")
    lines.append("=" * 78)
    lines.append("检查清单（%d 项）" % len(result["checks"]))
    lines.append("=" * 78)
    for c in result["checks"]:
        lines.append(check_line(c))
    passed = sum(1 for c in result["checks"] if c["ok"])
    lines.append("")
    lines.append(f"结果：{passed}/{len(result['checks'])} 项检查通过。")
    if passed != len(result["checks"]):
        lines.append("存在失败项，请查看上面的 FAIL 行。")
    return "\n".join(lines)
