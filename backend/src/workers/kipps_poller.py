"""
Reads incoming WhatsApp messages from Kipps.AI and passes them to the sales
flow (see integrations.kipps.inbound). It only reads from Kipps. Run one
instance, next to the API and the other workers; src.webhooks.worker retries
messages that could not be processed.

    cd backend
    .venv/bin/python -m src.workers.kipps_poller          # run until SIGINT/SIGTERM
    .venv/bin/python -m src.workers.kipps_poller --once   # one check, then exit

Every connected WhatsApp channel is read (services.whatsapp_channel_service),
and a message belongs to the distributor of the agent it was read from (if
several share it, see services.shared_number_service). New
channels are picked up without a restart.

Settings (env): KIPPS_API_KEY (required), KIPPS_POLL_INTERVAL_SECONDS,
KIPPS_POLL_MAX_AGE_MINUTES.
"""

import argparse
import logging
import signal
import sys
import threading
import time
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
from src.services import whatsapp_channel_service

logger = logging.getLogger("kipps-poller")

MAX_BACKOFF_SECONDS = 300.0


class KippsPoller:
    """Reads every connected channel, or only the given one."""

    def __init__(self, client: KippsClient, *, distributor_id: UUID | None = None, agent_uuid: UUID | None = None,
                 session_factory: Callable[[], AbstractContextManager[Session]] = session_scope) -> None:
        self.client = client
        self.distributor_id = distributor_id
        self.agent_uuid = agent_uuid
        self.session_factory = session_factory
        self.failures = 0
        self._stop = threading.Event()

    def run_once(self) -> PollResult:
        total, error = PollResult(), None
        for distributor_id, agent_uuid, shared_by in self._channels():
            try:
                result = poll_once(self.session_factory, self.client, distributor_id=distributor_id,
                                   agent_uuid=agent_uuid, shared_by=shared_by)
            except ProviderError as exc:  # one distributor's agent must not hold up the others
                logger.warning("Channel of distributor %s could not be read: %s", distributor_id or "(shared)", exc.code)
                error = error or exc
                continue
            for name, value in vars(result).items():
                setattr(total, name, getattr(total, name) + value)
        result = total
        if result.accepted or result.ignored or result.failed:
            logger.info("Kipps messages: %d accepted, %d ignored, %d failed",
                        result.accepted, result.ignored, result.failed)
        if error is not None:
            raise error
        return result

    def _channels(self) -> list[tuple[UUID | None, UUID, list[UUID]]]:
        """(distributor, agent, []) or, once per shared agent, (None, agent, its distributors)."""
        if self.distributor_id is not None and self.agent_uuid is not None:
            return [(self.distributor_id, self.agent_uuid, [])]
        with self.session_factory() as session:
            shared = whatsapp_channel_service.shared_agents(session)
            own = [(d, a, []) for d, a in whatsapp_channel_service.connected(session) if a not in shared]
            return own + [(None, agent, members) for agent, members in shared.items()]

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
            started = time.monotonic()
            delay = self.step()
            if self.failures == 0:
                # The interval runs from the start of a check: Kipps takes ~2 s to answer one.
                delay = max(0.0, delay - (time.monotonic() - started))
            self._stop.wait(delay)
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

    if not settings.KIPPS_API_KEY or not settings.KIPPS_API_KEY.get_secret_value():
        sys.exit("KIPPS_API_KEY is not set: polling is off")
    client = KippsClient.from_settings()
    poller = KippsPoller(client)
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
