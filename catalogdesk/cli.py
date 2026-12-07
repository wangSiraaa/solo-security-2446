from __future__ import annotations

import argparse
import shutil
import sys
import unittest
from pathlib import Path

from .demo import format_demo, run_all
from .terminal import ReaderTerminal


def cmd_demo(args: argparse.Namespace) -> int:
    state = Path(args.state)
    if args.fresh and state.exists():
        shutil.rmtree(state)
    result = run_all(state)
    text = format_demo(result)
    print(text)
    report_path = state / "CATALOGDESK-DEMO-REPORT.txt"
    report_path.write_text(text + "\n", encoding="utf-8")
    passed = sum(1 for c in result["checks"] if c["ok"])
    print(f"\n报告已写入：{report_path}")
    print(f"检查 {passed}/{len(result['checks'])} 通过。")
    return 0 if passed == len(result["checks"]) else 1


def cmd_status(args: argparse.Namespace) -> int:
    terminal = ReaderTerminal(Path(args.terminal))
    print(terminal.status_text())
    if args.json:
        import json

        print("\n--- JSON ---")
        print(json.dumps(terminal.status_report(), ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    terminal = ReaderTerminal(Path(args.terminal))
    history = terminal.opened_history()
    if not history:
        print("（该终端还没有真实开放记录）")
        return 0
    for row in history:
        print(
            f"{row['at']}  {row['release_id']}  {row['chapter_id']} {row['chapter_title']}"
            f"  指纹={row['chapter_sha256'][:16]}… 来源={row['source']}"
            f"  读取回执={row['read_receipt_id']}"
        )
    print(f"\n共 {len(history)} 条真实开放记录（opens.jsonl）。")
    return 0


def cmd_receipts(args: argparse.Namespace) -> int:
    terminal = ReaderTerminal(Path(args.terminal))
    for rr in terminal.read_receipts():
        ok = terminal.verify_own_read_receipt(rr)
        print(
            f"{rr['receipt_id']}  {rr['opened_at']}  {rr['catalog']['release_id']}"
            f"  {rr['chapter']['id']}  签名验真={ok}  许可={rr['license_id']}"
        )
    return 0


def cmd_test(_args: argparse.Namespace) -> int:
    loader = unittest.TestLoader()
    suite = loader.discover(str(Path(__file__).resolve().parent.parent / "tests"),
                            pattern="test_catalogdesk*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="catalogdesk",
        description="离线展册签收凭件、字节核验与阅览终端模拟（Python 标准库）",
    )
    sub = parser.add_subparsers(dest="command")

    demo = sub.add_parser("demo", help="运行同名两册/中断重领/换权/旧终端缓存全故事")
    demo.add_argument("--state", default="catalogdesk-demo")
    demo.add_argument("--fresh", action="store_true")
    demo.set_defaults(func=cmd_demo)

    status = sub.add_parser("status", help="查看某阅览终端的核验状态、可查范围与等待代价")
    status.add_argument("--terminal", required=True, help="终端状态目录（含 terminal.json）")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    history = sub.add_parser("history", help="查看终端过往真实开放记录")
    history.add_argument("--terminal", required=True)
    history.set_defaults(func=cmd_history)

    receipts = sub.add_parser("receipts", help="列出终端出具的真实读取回执并验签")
    receipts.add_argument("--terminal", required=True)
    receipts.set_defaults(func=cmd_receipts)

    test = sub.add_parser("test", help="运行 catalogdesk 内置 unittest")
    test.set_defaults(func=cmd_test)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["demo", "--state", "catalogdesk-demo", "--fresh"])
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
