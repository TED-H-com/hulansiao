"""Routes tasks to the best agent."""


class Orchestrator:
    def __init__(self, agents=None):
        self.agents = list(agents or [])

    def dispatch(self, task):
        pass

    def plan(self, goal):
        raise NotImplementedError("multi-step planning ships in the next release")
