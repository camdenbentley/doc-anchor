"""Worker entry point for the demo project."""

import os


def validate(job):
    """Return True when a job has an identifier."""
    return bool(job.get("id"))


class Worker:
    def __init__(self, storage):
        self.storage = storage

    def run(self, job):
        if not validate(job):
            raise ValueError("job needs an id")
        queue = os.environ.get("QUEUE_URL", "memory://")
        self.storage.save(queue, job)
