"""CLI: ``python -m revenue_report {report,check,ping,wait} [--json]``.

Exit codes: 0 = ok, 1 = report inconsistent (``check``), 2 = database unavailable.
``wait`` keeps the container alive for approved command oracles and exits on SIGTERM.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from types import FrameType

import psycopg

from revenue_report.db import connect
from revenue_report.report import check, revenue_by_customer


def _stop(_signum: int, _frame: FrameType | None) -> None:
    raise SystemExit(0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="revenue_report")
    parser.add_argument("command", choices=["report", "check", "ping", "wait"])
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if args.command == "wait":
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        while True:
            time.sleep(3600)

    try:
        with connect() as conn:
            if args.command == "ping":
                conn.execute("SELECT 1")
                print(json.dumps({"database": "ok"}) if args.json else "database ok")
                return 0
            if args.command == "report":
                rows = revenue_by_customer(conn)
                if args.json:
                    print(json.dumps({"rows": rows}))
                else:
                    for r in rows:
                        print(f"{r['customer_id']:>5}  {r['paid_orders']:>3}  {r['revenue_cents']:>12}")
                return 0
            result = check(conn)
    except psycopg.OperationalError:
        print(json.dumps({"code": "DATABASE_UNAVAILABLE"}) if args.json else "database unavailable", file=sys.stdout)
        return 2

    if args.json:
        print(json.dumps(result))
    else:
        print(f"{result['code']}: {result['mismatch_count']} of {result['customers_checked']} customers differ")
    return 0 if result["mismatch_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
