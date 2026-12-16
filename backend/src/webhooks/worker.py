"""
Retry sweep for webhook events that are still PENDING or FAILED (for example
after a crash between acknowledging and processing, or while a retailer was
missing). Run it alongside the API:

    .venv/bin/python -m src.webhooks.worker            # loop
    .venv/bin/python -m src.webhooks.worker --once     # single sweep (cron)
"""

import argparse
import logging
import time

from src.core.database import session_scope
from src.webhooks.service import process_pending


logger = logging.getLogger("webhook-worker")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=30.0)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    while True:
        with session_scope() as session:
            processed = process_pending(session)
        if processed:
            logger.info("Processed %d webhook events", processed)
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
