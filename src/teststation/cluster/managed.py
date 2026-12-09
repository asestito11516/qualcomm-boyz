"""Private stdin control for the cross-platform checkout launcher."""
import _thread
import sys
import threading

from ..__main__ import main


def run():
    # The normal launcher has its own stop event. The peer and recorded demo
    # already clean up in finally blocks when interrupted on their main thread.
    if sys.argv[1:2] != ["start"]:
        def read_stop():
            try:
                for line in sys.stdin:
                    if line.strip().lower() in ("stop", "quit", "exit"):
                        _thread.interrupt_main()
                        return
            except (OSError, ValueError):
                pass
        threading.Thread(target=read_stop, daemon=True).start()
    try:
        return main()
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(run())
