"""Log setup. Lines carry our own ISO timestamps: `nasiko logs` stamps lines
with the time it fetched them, not when they were written."""

import logging
import os


def setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
