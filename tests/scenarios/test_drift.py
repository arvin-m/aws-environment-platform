"""Drift checks run beside the lifecycle: reported, never applied, and never in the way."""

from datetime import timedelta

from harness import ALICE, Platform

from envplat_backend.worker import ResultHandler
from envplat_contracts.states import EnvironmentState

S = EnvironmentState
CHANGED = [{"address": "aws_dynamodb_table.orders", "actions": ["update"]}]


def test_change_made_by_hand_is_reported_and_an_untouched_environment_is_not(
    platform: Platform,
) -> None:
    ready = platform.ready(hours=48)
    assert platform.reconciler().run() == {"drift_started": 1}
    platform.finish_drift_check([])
    clean = platform.environment()
    assert clean.drift is not None and not clean.drift.drifted
    platform.clock.now += timedelta(hours=1)
    platform.service.request_drift_check(ALICE, "demo-0001")
    assert platform.reconciler().run() == {"drift_started": 1}
    platform.finish_drift_check(CHANGED)
    drifted = platform.environment()
    assert drifted.drift is not None and drifted.drift.drifted
    assert (drifted.state, drifted.operation, drifted.outputs) == (
        S.READY,
        ready.operation,
        ready.outputs,
    )
    assert platform.reconciler().run() == {"drifted": 1}
    assert [r.workflow for r in platform.github.runs].count("drift.yml") == 2


def test_destroy_during_a_drift_check_goes_ahead(platform: Platform) -> None:
    platform.ready()
    platform.reconciler().run()
    platform.service.destroy(ALICE, "demo-0001")
    assert platform.deliver() == "dispatched"
    late_report = platform.finish_drift_check(CHANGED)
    assert ("pipeline", "drift-result", "refused") in platform.actions()
    platform.finish_run()
    assert platform.environment().state is S.DESTROYED
    assert ResultHandler(platform.store, platform.clock).receive(late_report) == "refused"
