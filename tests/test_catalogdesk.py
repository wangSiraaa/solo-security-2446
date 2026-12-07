from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from catalogdesk import catalogs as C
from catalogdesk.bundle import build_bundle, check_bundle, parse_bundle
from catalogdesk.demo import run_all
from catalogdesk.kiosk import ContactSchedule, LendingKiosk
from catalogdesk.receipts import (
    build_reading_license,
    verify_reading_license,
    verify_signoff_receipt,
)
from catalogdesk.service import CatalogService
from catalogdesk.terminal import ReaderTerminal, TerminalError
from catalogdesk.trust import TrustStore

ROOT = Path(__file__).resolve().parents[1]


def build_terminal_world(tmp: Path, *, terminal_id="term-test-01", hall=C.HALL_OLD,
                         authority=C.HALL_AUTHORITY_OLD, chapter_ids=None,
                         license_id="lic-test"):
    service = CatalogService(tmp / "service")
    hall_trust = TrustStore(tmp / "hall-keys.json")
    kiosk = LendingKiosk(tmp / "kiosk", service)
    terminal = ReaderTerminal(
        tmp / "terminal", terminal_id=terminal_id, name="测试终端", hall_id=hall["id"]
    )
    anchors = service.anchor_set()
    anchors.update(hall_trust.anchor_set([authority["id"]]))
    terminal.install_anchors(anchors)
    lic = build_reading_license(
        hall_trust, license_id=license_id, issuer_id=authority["id"],
        issuer_name=authority["name"], hall_id=hall["id"], hall_name=hall["name"],
        terminal_id=terminal_id, designation_id=C.DESIGNATION_ID,
        chapter_ids=chapter_ids or ["*"], release_ids=["*"], valid_days=36500,
    )
    terminal.install_license(lic)
    return service, hall_trust, kiosk, terminal, anchors, lic


class BundleByteTests(unittest.TestCase):
    def test_bundle_has_real_boundaries_and_fingerprints(self):
        bundle, manifest = build_bundle(
            designation_id=C.DESIGNATION_ID, title=C.TITLE,
            issue_id=C.RELEASE_ISS1["issue_id"], issue_name=C.RELEASE_ISS1["issue_name"],
            release_id=C.RELEASE_ISS1["release_id"], chapters=C.ISS1_CHAPTERS,
        )
        parsed = parse_bundle(bundle)
        check = check_bundle(bundle)
        self.assertTrue(check.ok, check.errors)
        self.assertEqual(len(parsed.all_slices()), 3)
        ch2 = parsed.chapter_slice("ch2")
        self.assertIn("人声顶沸", ch2.text)
        # Boundary is a real byte range inside the file.
        self.assertEqual(bundle[ch2.abs_offset:ch2.abs_offset + ch2.length], ch2.payload)

    def test_single_change_keeps_unchanged_chapter_fingerprints(self):
        b1, m1 = build_bundle(
            designation_id=C.DESIGNATION_ID, title=C.TITLE,
            issue_id="issue-1", issue_name="第壹期·春灯",
            release_id="r1", chapters=C.ISS1_CHAPTERS)
        b11, m11 = build_bundle(
            designation_id=C.DESIGNATION_ID, title=C.TITLE,
            issue_id="issue-1", issue_name="第壹期·春灯（单字订正正式版）",
            release_id="r11", chapters=C.ISS1_PATCH_CHAPTERS)
        self.assertEqual(m1["chapters"][0]["sha256"], m11["chapters"][0]["sha256"])
        self.assertEqual(m1["chapters"][2]["sha256"], m11["chapters"][2]["sha256"])
        self.assertNotEqual(m1["chapters"][1]["sha256"], m11["chapters"][1]["sha256"])
        self.assertNotEqual(check_bundle(b1).bundle_sha256, check_bundle(b11).bundle_sha256)

    def test_tampered_byte_is_detected(self):
        bundle, _ = build_bundle(
            designation_id=C.DESIGNATION_ID, title=C.TITLE, issue_id="i",
            issue_name="n", release_id="r", chapters=C.ISS1_CHAPTERS)
        bad = bytearray(bundle)
        bad[len(bad) // 2] ^= 0xFF
        check = check_bundle(bytes(bad))
        self.assertFalse(check.ok)


class ReceiptAndLicenseTests(unittest.TestCase):
    def test_signoff_receipt_binds_bytes_and_approval_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = CatalogService(Path(tmp) / "service")
            record = service.accept_release(C.RELEASE_ISS1, receipt_id="signoff-test-1")
            anchors = service.anchor_set()
            result = verify_signoff_receipt(record["receipt"], anchors)
            self.assertTrue(result["ok"], result["errors"])
            self.assertEqual(result["release_id"], C.RELEASE_ISS1["release_id"])
            # Tamper with a signed claim -> signature fails.
            tampered = dict(record["receipt"])
            tampered["bytes"] = dict(tampered["bytes"])
            tampered["bytes"]["bundle_sha256"] = "0" * 64
            self.assertFalse(verify_signoff_receipt(tampered, anchors)["ok"])
            # Unknown anchor -> fail.
            self.assertFalse(verify_signoff_receipt(record["receipt"], {"guheng": "wrong"})["ok"])

    def test_reading_license_scope_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            _svc, hall_trust, _kiosk, _term, _anchors, lic = build_terminal_world(
                Path(tmp), chapter_ids=["ch1", "ch2"])
            secrets = hall_trust.anchor_set([C.HALL_AUTHORITY_OLD["id"]])
            ok = verify_reading_license(
                lic, secrets, terminal_id="term-test-01", hall_id="hall-old",
                designation_id=C.DESIGNATION_ID, release_id="any-release", chapter_id="ch2")
            self.assertTrue(ok["ok"], ok["errors"])
            denied = verify_reading_license(
                lic, secrets, terminal_id="term-test-01", hall_id="hall-old",
                designation_id=C.DESIGNATION_ID, release_id="any", chapter_id="ch3")
            self.assertFalse(denied["ok"])
            self.assertIn("chapter_outside_grant", denied["errors"])
            wrong_hall = verify_reading_license(
                lic, secrets, terminal_id="term-test-01", hall_id="hall-main",
                designation_id=C.DESIGNATION_ID, release_id="any", chapter_id="ch1")
            self.assertIn("license_hall_mismatch", wrong_hall["errors"])
            # Expired license is rejected.
            expired = build_reading_license(
                hall_trust, license_id="lic-expired",
                issuer_id=C.HALL_AUTHORITY_OLD["id"], issuer_name=C.HALL_AUTHORITY_OLD["name"],
                hall_id="hall-old", hall_name="老馆阅览室", terminal_id="term-test-01",
                designation_id=C.DESIGNATION_ID, chapter_ids=["*"],
                expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds"))
            expired_check = verify_reading_license(
                expired, secrets, terminal_id="term-test-01", hall_id="hall-old",
                designation_id=C.DESIGNATION_ID, release_id="r", chapter_id="ch1")
            self.assertIn("license_expired", expired_check["errors"])


class TerminalFlowTests(unittest.TestCase):
    def test_progressive_chapter_open_receipt_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service, _ht, kiosk, term, _anchors, _lic = build_terminal_world(
                root, chapter_ids=["ch1", "ch2"])
            rid = C.RELEASE_ISS1["release_id"]
            service.accept_release(C.RELEASE_ISS1, receipt_id="signoff-flow-1")
            kiosk.publish_package(rid, chunk_size=512)
            schedule = ContactSchedule(1)
            # Chapters-only route: each chapter verifies on its own and opens.
            outcome = term.fetch_from_kiosk(
                kiosk, rid, schedule=schedule, mode="chapters",
                want_chapters=["ch1", "ch2"], round_byte_budget=8192)
            self.assertFalse(outcome["interrupted"])
            view = term.open_chapter(rid, "ch1")
            self.assertIn("春灯第一夜", view["chapter"]["text"])
            self.assertTrue(term.verify_own_read_receipt(view["read_receipt"]))
            # ch3 is neither fetched nor licensed.
            with self.assertRaises(TerminalError) as ctx:
                term.open_chapter(rid, "ch3")
            self.assertIn(ctx.exception.code, {"chapter_not_received", "permission_denied"})

            # Restart the terminal from disk: history and receipts persist.
            restarted = term.restart()
            self.assertEqual(len(restarted.opened_history()), 1)
            self.assertEqual(len(restarted.read_receipts()), 1)
            self.assertTrue(restarted.verify_own_read_receipt(restarted.read_receipts()[0]))
            overview = restarted.readable_overview()
            self.assertEqual(
                sorted(r["chapter_id"] for r in overview["openable"] if r["release_id"] == rid),
                ["ch1", "ch2"])

    def test_tampered_bundle_enters_pending_check_and_blocks_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service, _ht, kiosk, term, _anchors, _lic = build_terminal_world(root)
            rid = C.RELEASE_ISS1["release_id"]
            record = service.accept_release(C.RELEASE_ISS1, receipt_id="signoff-tamper-1")
            kiosk.publish_package(rid, chunk_size=4096)
            term.fetch_from_kiosk(kiosk, rid, schedule=ContactSchedule(1),
                                  mode="bundle", round_byte_budget=20_000_000)
            # Corrupt the stored complete bundle in place.
            bundle_path = term.bundles_dir / f"{rid}.bin"
            bad = bytearray(bundle_path.read_bytes())
            bad[60] ^= 0xFF
            bundle_path.write_bytes(bytes(bad))
            report = term.verify_release(rid)
            self.assertEqual(report["verdict"], "binding_mismatch_pending_check")
            self.assertTrue(term.pending_checks())
            with self.assertRaises(TerminalError) as ctx:
                term.open_chapter(rid, "ch1")
            self.assertEqual(ctx.exception.code, "chapter_pending_check")

    def test_interruption_resume_uses_checkpoint_next_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service, _ht, kiosk, term, _anchors, _lic = build_terminal_world(
                root, terminal_id="term-int", chapter_ids=["*"])
            rid = C.RELEASE_ISS1["release_id"]
            service.accept_release(C.RELEASE_ISS1, receipt_id="signoff-int-1")
            pkg = kiosk.publish_package(rid, chunk_size=128)
            schedule = ContactSchedule(1)
            from catalogdesk.kiosk import TransferInterrupted

            with self.assertRaises(TransferInterrupted):
                term.fetch_from_kiosk(kiosk, rid, schedule=schedule, mode="bundle",
                                      round_byte_budget=10_000_000, interrupt_after_items=4)
            cp = term.checkpoint_summary(rid, pkg)
            self.assertEqual(cp["chunk_count"], 3)
            # Same day second round is refused.
            from catalogdesk.kiosk import NoContactRoundToday

            with self.assertRaises(NoContactRoundToday):
                schedule.begin_round()
            schedule.advance_day()
            outcome = term.fetch_from_kiosk(kiosk, rid, schedule=schedule, mode="bundle",
                                            round_byte_budget=10_000_000)
            self.assertTrue(outcome["bundle_assembled"])
            self.assertEqual(outcome["verification"]["verdict"], "confirmed")
            resume_keys = [d["key"] for d in outcome["delivered"] if d["kind"] == "chunk"]
            self.assertEqual(resume_keys, [str(i) for i in range(3, len(pkg.manifest["chunks"]))])
            view = term.open_chapter(rid, "ch2")
            self.assertEqual(view["chapter_sha256"], record_sha(service, rid))


def record_sha(service: CatalogService, rid: str) -> str:
    return service.get_release(rid)["chapter_sha256"]["ch2"]


class FullDemoStoryTests(unittest.TestCase):
    def test_all_required_scenarios_pass_all_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_all(Path(tmp) / "catalogdesk-demo")
            failed = [c for c in result["checks"] if not c["ok"]]
            self.assertEqual(failed, [], [f"{c['name']}: {c['detail']}" for c in failed])
            self.assertGreaterEqual(len(result["checks"]), 30)
            # The old-cache terminal directory is usable directly by the CLI/status API.
            old_terminal = ReaderTerminal(
                Path(result["base_dir"]) / "04-old-terminal-cache" / "terminal")
            text = old_terminal.status_text()
            for phrase in ["现在即可查范围：['ch1', 'ch2']", "指纹=", "过往真实开放记录：3 条"]:
                self.assertIn(phrase, text)
            history = old_terminal.opened_history()
            self.assertEqual(len(history), 3)
            self.assertTrue(all(old_terminal.verify_own_read_receipt(r)
                                for r in old_terminal.read_receipts()))


class BaselineProbeTests(unittest.TestCase):
    """The two baseline short-tests must still pass in the main working tree."""

    def run_probe(self, script: str, expected: str) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "baseline_checks" / script)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(expected, proc.stdout)

    def test_pending_review_probe(self):
        self.run_probe("pending.py", "queued; the confirmed chapter stays intact.")

    def test_actor_attribution_probe(self):
        self.run_probe("actor.py", "retains its actual operator after restart.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
