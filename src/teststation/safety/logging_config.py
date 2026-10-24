import logging
from pathlib import Path


def configure_logging(
    log_file: str = "logs/safety.log",
) -> None:
    path = Path(log_file)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    logger = logging.getLogger("teststation.safety")
    logger.setLevel(logging.INFO)

    if logger.handlers:
        return

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s"
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(
        path,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)

    logger.propagate = False
