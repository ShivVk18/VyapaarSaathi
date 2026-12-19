"""
Reads incoming WhatsApp messages from Kipps.AI and passes them to the sales
flow (see integrations.kipps.inbound). It only reads from Kipps. Run one
instance, next to the API and the other workers; src.webhooks.worker retries
messages that could not be processed.

    cd backend
    .venv/bin/python -m src.workers.kipps_poller          # run until SIGINT/SIGTERM
    .venv/bin/python -m src.workers.kipps_poller --once   # one check, then exit

Settings (env): KIPPS_POLL_DISTRIBUTOR_ID (required), KIPPS_API_KEY,
KIPPS_WHATSAPP_AGENT_UUID, KIPPS_POLL_INTERVAL_SECONDS, KIPPS_POLL_MAX_AGE_MINUTES.
"""

import argparse
import logging
import signal
import sys
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from uuid import UUID

from sqlmodel import Session

import src.models  # noqa: F401  (registers every table)
from src.core.config import settings
from src.core.database import session_scope
from src.integrations.kipps.client import KippsClient
from src.integrations.kipps.inbound import PollResult, poll_once
from src.integrations.messaging import ProviderError
from src.models.distributor import Distributor

logger = logging.getLogger("kipps-poller")

MAX_BACKOFF_SECONDS = 300.0


class KippsPoller:
    def __init__(self, client: KippsClient, *, distributor_id: UUID, agent_uuid: UUID,
                 session_factory: Callable[[], AbstractContextManager[Session]] = session_scope) -> None:
        self.client = client
        self.distributor_id = distributor_id
        self.agent_uuid = agent_uuid
        self.session_factory = session_factory
        self.failures = 0
        self._stop = threading.Event()

    def run_once(self) -> PollResult:
        result = poll_once(self.session_factory, self.client, distributor_id=self.distributor_id,
                           agent_uuid=self.agent_uuid)
        if result.accepted or result.ignored or result.failed:
            logger.info("Kipps messages: %d accepted, %d ignored, %d failed",
                        result.accepted, result.ignored, result.failed)
        return result

    def step(self) -> float:
        """One check that never raises. Returns the seconds to wait before the next."""
        try:
            self.run_once()
            self.failures = 0
        except ProviderError as exc:
            self.failures += 1
            logger.warning("Kipps could not be read: %s: %s", exc.code, exc.message)
        except Exception:  # noqa: BLE001 - e.g. database unavailable; keep running
            self.failures += 1
            logger.exception("Kipps check failed")
        delay = settings.KIPPS_POLL_INTERVAL_SECONDS * 2 ** min(self.failures, 10)
        return min(delay, MAX_BACKOFF_SECONDS)

    def run_forever(self) -> None:
        logger.info("Kipps poller started")
        while not self._stop.is_set():
            self._stop.wait(self.step())
        logger.info("Kipps poller stopped")

    def stop(self, *_args) -> None:
        self._stop.set()


def main() -> None:
    parser = argparse.ArgumentParser(description="Receive WhatsApp messages from Kipps.AI.")
    parser.add_argument("--once", action="store_true", help="check once and exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per check otherwise

    distributor_id = settings.KIPPS_POLL_DISTRIBUTOR_ID
    if distributor_id is None:
        sys.exit("KIPPS_POLL_DISTRIBUTOR_ID is not set: polling is off")
    with session_scope() as session:
        distributor = session.get(Distributor, distributor_id)
        if distributor is None or not distributor.is_active:
            sys.exit("KIPPS_POLL_DISTRIBUTOR_ID is not an active distributor")

    client = KippsClient.from_settings()
    poller = KippsPoller(client, distributor_id=distributor_id, agent_uuid=UUID(settings.KIPPS_WHATSAPP_AGENT_UUID))
    try:
        if args.once:
            try:
                result = poller.run_once()
            except ProviderError as exc:
                sys.exit(f"{exc.code}: {exc.message}")
            logger.info("Checked: %s", result)
            return
        signal.signal(signal.SIGTERM, poller.stop)
        signal.signal(signal.SIGINT, poller.stop)
        poller.run_forever()
    finally:
        client.close()


if __name__ == "__main__":
    main()
