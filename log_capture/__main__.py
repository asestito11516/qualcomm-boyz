"""
  python -m log_capture dump   --run RUN_ID --node NODE_ID [--db PATH]
"""

import argparse
import sys

from .store import CaptureStore


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="log_capture")
    parser.add_argument("--db", default="data/capture.db")
    sub = parser.add_subparsers(dest="cmd", required=True)

    dump = sub.add_parser("dump", help="write a node's raw output for a run to stdout")
    dump.add_argument("--run", required=True)
    dump.add_argument("--node", required=True)

    args = parser.parse_args(argv)
    store = CaptureStore(args.db)

    if args.cmd == "dump":
        sys.stdout.buffer.write(store.raw_log(args.run, args.node))


if __name__ == "__main__":
    main()
