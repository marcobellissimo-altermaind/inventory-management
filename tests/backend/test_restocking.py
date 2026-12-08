"""
Tests for restocking API endpoints (budget-based recommendations and submitted orders).
"""
from datetime import datetime, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def reset_restocking_orders():
    """Submitted orders are kept in memory, so isolate every test."""
    main.restocking_orders.clear()
    yield
    main.restocking_orders.clear()


# Priority order derived from server/data/demand_forecasts.json:
# increasing trend by growth %, then stable by growth %, then decreasing.
# PSU-501 is excluded because 420 units on hand already cover its forecast of 252.
EXPECTED_PRIORITY = [
    "WDG-001", "GSK-203", "FLT-405",
    "BRG-102", "SNR-420", "CTL-330", "VLV-506",
    "MTR-304",
]
FULL_NEED_COST = 63837.3


class TestRestockingRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_default_plan_covers_full_need(self, client):
        """Without a budget the plan funds every recommended item."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 200

        plan = response.json()
        for key in ["budget", "max_budget", "total_cost", "remaining_budget", "lead_time_days", "items"]:
            assert key in plan

        assert plan["max_budget"] == pytest.approx(FULL_NEED_COST)
        assert plan["budget"] == pytest.approx(plan["max_budget"])
        assert plan["total_cost"] == pytest.approx(plan["max_budget"])
        assert plan["remaining_budget"] == pytest.approx(0)
        assert all(item["status"] == "included" for item in plan["items"])
        # Slowest item in the full plan is the 5HP motor (21 days).
        assert plan["lead_time_days"] == 21

    def test_item_structure(self, client):
        """Each plan item exposes the fields the UI needs."""
        plan = client.get("/api/restocking/recommendations").json()
        item = plan["items"][0]
        for key in [
            "priority", "sku", "name", "trend", "current_demand", "forecasted_demand",
            "on_hand", "recommended_qty", "order_qty", "unit_cost", "line_total",
            "lead_time_days", "status",
        ]:
            assert key in item

    def test_priority_order(self, client):
        """Items are ranked by trend, then growth percentage."""
        plan = client.get("/api/restocking/recommendations").json()
        assert [i["sku"] for i in plan["items"]] == EXPECTED_PRIORITY
        assert [i["priority"] for i in plan["items"]] == list(range(1, len(EXPECTED_PRIORITY) + 1))

    def test_items_covered_by_stock_are_excluded(self, client):
        """SKUs whose stock already covers the forecast are not recommended."""
        plan = client.get("/api/restocking/recommendations").json()
        assert "PSU-501" not in [i["sku"] for i in plan["items"]]

    def test_recommended_qty_is_forecast_minus_stock(self, client):
        """Recommended quantity equals forecasted demand minus stock on hand."""
        plan = client.get("/api/restocking/recommendations").json()
        for item in plan["items"]:
            assert item["recommended_qty"] == max(0, item["forecasted_demand"] - item["on_hand"])
            assert item["recommended_qty"] > 0

    def test_zero_budget_funds_nothing(self, client):
        """A zero budget yields no funded items."""
        plan = client.get("/api/restocking/recommendations?budget=0").json()
        assert plan["total_cost"] == 0
        assert plan["lead_time_days"] == 0
        assert all(i["order_qty"] == 0 and i["status"] == "not_funded" for i in plan["items"])

    def test_partial_allocation(self, client):
        """The first item that does not fit gets a partial quantity and allocation stops."""
        plan = client.get("/api/restocking/recommendations?budget=10000").json()
        by_sku = {i["sku"]: i for i in plan["items"]}

        assert by_sku["WDG-001"]["status"] == "included"
        assert by_sku["GSK-203"]["status"] == "included"
        # 10000 - 5625 - 2850 = 1525 left -> floor(1525 / 8.20) = 185 filters
        assert by_sku["FLT-405"]["status"] == "partial"
        assert by_sku["FLT-405"]["order_qty"] == 185
        for sku in EXPECTED_PRIORITY[3:]:
            assert by_sku[sku]["status"] == "not_funded"
            assert by_sku[sku]["order_qty"] == 0

        assert plan["total_cost"] == pytest.approx(9992.0)
        assert plan["remaining_budget"] == pytest.approx(8.0)
        assert plan["lead_time_days"] == 7

    def test_total_never_exceeds_budget(self, client):
        """Planned cost stays within the budget for a range of values."""
        for budget in [1, 500, 4999.99, 12345.67, 40000, 63837.29]:
            plan = client.get(f"/api/restocking/recommendations?budget={budget}").json()
            assert plan["total_cost"] <= budget + 1e-6
            assert plan["total_cost"] == pytest.approx(sum(i["line_total"] for i in plan["items"]))

    def test_negative_budget_rejected(self, client):
        """Negative budgets fail validation."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 422


class TestRestockingOrders:
    """Test suite for /api/restocking/orders."""

    def test_no_orders_initially(self, client):
        """The order list starts empty."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_order(self, client):
        """Submitting a budget creates an order matching the server-side plan."""
        response = client.post("/api/restocking/orders", json={"budget": 10000})
        assert response.status_code == 201

        order = response.json()
        assert order["order_number"].startswith("RST-")
        assert order["status"] == "Submitted"
        assert order["budget"] == pytest.approx(10000)
        assert order["total_cost"] == pytest.approx(9992.0)
        assert [i["sku"] for i in order["items"]] == ["WDG-001", "GSK-203", "FLT-405"]
        assert order["items"][2]["quantity"] == 185
        assert order["lead_time_days"] == 7

        created = datetime.fromisoformat(order["created_at"])
        expected = datetime.fromisoformat(order["expected_delivery"])
        assert expected - created == timedelta(days=7)

    def test_created_order_is_listed_newest_first(self, client):
        """Submitted orders appear in the list, most recent first."""
        first = client.post("/api/restocking/orders", json={"budget": 5000}).json()
        second = client.post("/api/restocking/orders", json={"budget": 20000}).json()

        listed = client.get("/api/restocking/orders").json()
        assert [o["id"] for o in listed] == [second["id"], first["id"]]
        assert first["order_number"] != second["order_number"]

    def test_budget_too_low_rejected(self, client):
        """A budget that cannot buy a single unit returns 400."""
        response = client.post("/api/restocking/orders", json={"budget": 0})
        assert response.status_code == 400
        assert client.get("/api/restocking/orders").json() == []

    def test_invalid_payload_rejected(self, client):
        """Missing or negative budgets fail validation."""
        assert client.post("/api/restocking/orders", json={}).status_code == 422
        assert client.post("/api/restocking/orders", json={"budget": -10}).status_code == 422
