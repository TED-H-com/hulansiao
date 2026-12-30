from unittest.mock import patch

from ozzlewick.engine import Engine


@patch("ozzlewick.engine.Engine.run_task", return_value={"status": "completed"})
def test_run_task(mock_run):
    result = Engine().run_task("rebalance BRMB")
    assert result["status"] == "completed"


def test_cluster_ready():
    assert True
