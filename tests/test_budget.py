import pytest

from datasheet_parser.budget import BudgetExceeded, VisionBudgetLedger


def test_budget_ledger_reserves_across_process_clients_and_settles(tmp_path):
    path = tmp_path / "shared-budget.sqlite"
    worker = VisionBudgetLedger(path, "e2e", 0.01)
    benchmark = VisionBudgetLedger(path, "e2e", 0.01)

    first = worker.reserve(0.006)
    with pytest.raises(BudgetExceeded):
        benchmark.reserve(0.005)

    worker.settle(first, 0.0042, "generation-1")
    second = benchmark.reserve(0.005)
    benchmark.release(second)

    assert worker.summary() == {
        "run_id": "e2e",
        "budget_usd": 0.01,
        "settled_usd": 0.0042,
        "reserved_usd": 0.0,
        "remaining_usd": pytest.approx(0.0058),
    }


def test_uncertain_charge_keeps_reservation_and_budget_cannot_be_reset(tmp_path):
    path = tmp_path / "shared-budget.sqlite"
    ledger = VisionBudgetLedger(path, "e2e", 0.01)
    request_id = ledger.reserve(0.006)
    ledger.mark_uncertain(request_id)

    with pytest.raises(ValueError, match="different budget"):
        VisionBudgetLedger(path, "e2e", 0.02)
    with pytest.raises(BudgetExceeded):
        ledger.reserve(0.005)

    assert ledger.summary()["reserved_usd"] == 0.006
