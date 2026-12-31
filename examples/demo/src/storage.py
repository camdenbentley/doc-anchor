class Storage:
    def __init__(self):
        self.items = []

    def save(self, queue, job):
        self.items.append((queue, job))
