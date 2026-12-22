"""Dispatch and reconcile payout intents claimed by the durable outbox."""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class DeliveryState(str, Enum):
    PENDING = "PENDING"
    UNKNOWN = "UNKNOWN"
    FAILED = "FAILED"
    SUCCEEDED = "SUCCEEDED"


@dataclass(frozen=True)
class LeasedPayout:
    action_id: str
    lease_epoch: int
    attempt_count: int
    amount: int
    destination_ref: str


@dataclass(frozen=True)
class Receipt:
    reference: str


class Refusal(Enum):
    TRANSIENT = "transient"
    PERMANENT = "permanent"
    STALE_LEASE = "stale_lease"


class Lookup(Enum):
    ABSENT = "absent"
    AMBIGUOUS = "ambiguous"


class Simulator(Protocol):
    def send(
        self, *, action_id: str, lease_epoch: int, amount: int, destination_ref: str,
    ) -> Receipt | Refusal:
        """Use action_id as the stable downstream idempotency key."""
        ...

    def lookup(self, action_id: str) -> Receipt | Lookup: ...


class Outbox(Protocol):
    def claim_due(self) -> LeasedPayout | None:
        """Commit the new epoch, lease and attempt before returning a due intent."""
        ...

    def update_delivery(
        self,
        *,
        action_id: str,
        lease_epoch: int,
        expected_state: str,
        state: DeliveryState,
        receipt: Receipt | None = None,
        retry_delay_seconds: int | None = None,
    ) -> bool:
        """Fence by epoch and state, reject expired sends, and commit audit/event together."""
        ...


class Dispatcher:
    def __init__(self, outbox: Outbox, simulator: Simulator) -> None:
        self.outbox = outbox
        self.simulator = simulator

    def dispatch_once(self) -> bool:
        payout = self.outbox.claim_due()
        if payout is None:
            return False
        return self.deliver(payout) is not None

    def deliver(self, payout: LeasedPayout) -> DeliveryState | None:
        try:
            result = self.simulator.send(
                action_id=payout.action_id,
                lease_epoch=payout.lease_epoch,
                amount=payout.amount,
                destination_ref=payout.destination_ref,
            )
        except TimeoutError:
            return self._update(payout, "IN_FLIGHT", DeliveryState.UNKNOWN)
        if isinstance(result, Receipt):
            return self._update(payout, "IN_FLIGHT", DeliveryState.SUCCEEDED, result)
        if result is Refusal.STALE_LEASE:
            return None
        if result is Refusal.PERMANENT:
            return self._update(payout, "IN_FLIGHT", DeliveryState.FAILED)
        return self._retry(payout, "IN_FLIGHT")

    def reconcile(self, payout: LeasedPayout) -> bool:
        """Reconcile an UNKNOWN intent. Ambiguity leaves it held."""
        try:
            result = self.simulator.lookup(payout.action_id)
        except TimeoutError:
            return False
        if isinstance(result, Receipt):
            return self._update(payout, "UNKNOWN", DeliveryState.SUCCEEDED, result) is not None
        if result is Lookup.ABSENT:
            return self._retry(payout, "UNKNOWN") is not None
        return False

    def _retry(self, payout: LeasedPayout, expected_state: str) -> DeliveryState | None:
        # Attempt counts are incremented on claim, with the first attempt numbered one.
        delays = (1, 2, 4, 8)
        if payout.attempt_count > len(delays):
            return self._update(payout, expected_state, DeliveryState.FAILED)
        return self._update(
            payout, expected_state, DeliveryState.PENDING,
            retry_delay_seconds=delays[payout.attempt_count - 1],
        )

    def _update(
        self, payout: LeasedPayout, expected_state: str, state: DeliveryState,
        receipt: Receipt | None = None, *, retry_delay_seconds: int | None = None,
    ) -> DeliveryState | None:
        committed = self.outbox.update_delivery(
            action_id=payout.action_id,
            lease_epoch=payout.lease_epoch,
            expected_state=expected_state,
            state=state,
            receipt=receipt,
            retry_delay_seconds=retry_delay_seconds,
        )
        return state if committed else None
