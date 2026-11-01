"""
  teststation capture dump   --run RUN_ID --node NODE_ID [--db PATH]
  teststation capture errors --run RUN_ID [--db PATH]
"""

import argparse
import sys

from .normalize import Normalizer
from .store import CaptureStore


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="teststation capture")
    parser.add_argument("--db", default="data/capture.db")
    sub = parser.add_subparsers(dest="cmd", required=True)

    dump = sub.add_parser("dump", help="write a node's raw output for a run to stdout")
    dump.add_argument("--run", required=True)
    dump.add_argument("--node", required=True)

    errors = sub.add_parser("errors", help="normalize a run and show its ingestion errors")
    errors.add_argument("--run", required=True)

    args = parser.parse_args(argv)
    store = CaptureStore(args.db)

    if args.cmd == "dump":
        sys.stdout.buffer.write(store.raw_log(args.run, args.node))

    elif args.cmd == "errors":
        normalizer = Normalizer(store)
        rate = normalizer.normalize_run(args.run)
        quarantined = normalizer.quarantined(args.run)
        print(f"Run {args.run}: ingestion error rate {rate:.1%} ({len(quarantined)} quarantined)")
        for q in quarantined:
            print(f"  {q.node} line {q.line_no}: {q.reason}  raw={q.raw!r}")


if __name__ == "__main__":
    main()
