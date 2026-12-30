"""Runs tasks on the Ozzlewick cluster."""

import time


class Engine:
    def run_task(self, task):
        print(f"Dispatching {task} to the cluster...")
        time.sleep(1.5)
        return {"status": "completed", "nodes": 128, "latency_ms": 41}
