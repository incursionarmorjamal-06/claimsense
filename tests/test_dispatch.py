from dataclasses import replace

import pytest

from mcp_server.dispatch import DeliveryState, Dispatcher, LeasedPayout, Lookup, Receipt, Refusal


class FakeOutbox:
    def __init__(self):
        self.payout = LeasedPayout("action-1", 0, 0, 5000, "destination-1")
        self.state = "PENDING"
        self.receipt = None
        self.retry_delay = None

    def claim_due(self):
        if self.state != "PENDING":
            return None
        self.payout = replace(
            self.payout,
            lease_epoch=self.payout.lease_epoch + 1,
            attempt_count=self.payout.attempt_count + 1,
        )
        self.state = "IN_FLIGHT"
        return self.payout

    def update_delivery(self, *, action_id, lease_epoch, expected_state, state,
                        receipt=None, retry_delay_seconds=None):
        if (action_id, lease_epoch, expected_state) != (
            self.payout.action_id, self.payout.lease_epoch, self.state,
        ):
            return False
        self.state = state
        self.receipt = receipt
        self.retry_delay = retry_delay_seconds
        return True


class SimulatedProcessExit(Exception):
    pass


class FakeSimulator:
    def __init__(self):
        self.effects = {}
        self.lose_worker = False
        self.refusal = None
        self.lookup_result = Lookup.ABSENT

    def send(self, *, action_id, lease_epoch, amount, destination_ref):
        assert lease_epoch >= 1
        assert (amount, destination_ref) == (5000, "destination-1")
        if self.refusal is not None:
            return self.refusal
        receipt = self.effects.setdefault(action_id, Receipt("receipt-1"))
        if self.lose_worker:
            raise SimulatedProcessExit
        return receipt

    def lookup(self, action_id):
        return self.effects.get(action_id, self.lookup_result)


def test_restart_reconciles_acceptance_and_rejects_late_writer():
    outbox, simulator = FakeOutbox(), FakeSimulator()
    simulator.lose_worker = True
    with pytest.raises(SimulatedProcessExit):
        Dispatcher(outbox, simulator).dispatch_once()
    assert outbox.state == "IN_FLIGHT"
    original_lease = outbox.payout

    # The persistence adapter expires the lease before recovery looks up the action.
    outbox.state = "UNKNOWN"
    assert Dispatcher(outbox, simulator).reconcile(outbox.payout)
    assert outbox.state == "SUCCEEDED"
    assert outbox.receipt == Receipt("receipt-1")
    assert not outbox.update_delivery(
        action_id=original_lease.action_id, lease_epoch=original_lease.lease_epoch,
        expected_state="IN_FLIGHT", state=DeliveryState.SUCCEEDED, receipt=Receipt("late"),
    )
    assert not Dispatcher(outbox, simulator).dispatch_once()
    assert simulator.effects == {"action-1": Receipt("receipt-1")}


def test_unknown_is_held_until_absence_is_confirmed():
    outbox, simulator = FakeOutbox(), FakeSimulator()
    outbox.claim_due()
    outbox.state = "UNKNOWN"
    simulator.lookup_result = Lookup.AMBIGUOUS
    dispatcher = Dispatcher(outbox, simulator)
    assert not dispatcher.reconcile(outbox.payout)
    assert not dispatcher.dispatch_once()
    assert outbox.state == "UNKNOWN"

    simulator.lookup_result = Lookup.ABSENT
    assert dispatcher.reconcile(outbox.payout)
    assert outbox.state == "PENDING"
    assert outbox.retry_delay == 1
    assert dispatcher.dispatch_once()
    assert outbox.payout.lease_epoch == 2


def test_send_timeout_requires_lookup_before_retry(monkeypatch):
    outbox, simulator = FakeOutbox(), FakeSimulator()

    def time_out(**kwargs):
        raise TimeoutError

    monkeypatch.setattr(simulator, "send", time_out)
    dispatcher = Dispatcher(outbox, simulator)
    assert dispatcher.dispatch_once()
    assert outbox.state == "UNKNOWN"
    assert not dispatcher.dispatch_once()
    assert outbox.payout.attempt_count == 1
    assert dispatcher.reconcile(outbox.payout)
    first_epoch = outbox.payout.lease_epoch
    assert outbox.claim_due().lease_epoch > first_epoch
    assert not outbox.update_delivery(
        action_id=outbox.payout.action_id, lease_epoch=first_epoch,
        expected_state="IN_FLIGHT", state=DeliveryState.SUCCEEDED, receipt=Receipt("late"),
    )


@pytest.mark.parametrize("refusal, retry_delays", [
    (Refusal.TRANSIENT, [1, 2, 4, 8]),
    (Refusal.PERMANENT, []),
])
def test_refusals_have_bounded_retries(refusal, retry_delays):
    outbox, simulator = FakeOutbox(), FakeSimulator()
    simulator.refusal = refusal
    dispatcher = Dispatcher(outbox, simulator)
    for delay in retry_delays:
        assert dispatcher.dispatch_once()
        assert outbox.state == "PENDING"
        assert outbox.retry_delay == delay
    assert dispatcher.dispatch_once()
    assert outbox.state == "FAILED"
    assert not dispatcher.dispatch_once()
