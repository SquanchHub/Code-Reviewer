"""Ingestion worker: `python -m app.worker`, same image as the backend.

Placeholder loop. Ben replaces the body in B-4 with the queue poll (F7):
`repos.status = 'queued'`, `SELECT ... FOR UPDATE SKIP LOCKED`, every 2 s.
"""

import logging
import time

POLL_INTERVAL_S = 2.0

log = logging.getLogger("viva.worker")


def run_once() -> None:
    """Process at most one queued repo. Does nothing yet."""


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    log.info("worker started (placeholder), polling every %.0f s", POLL_INTERVAL_S)
    while True:
        run_once()
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
