from contextlib import contextmanager

from orchestration.checkpoint_manager import CheckpointManager
from .run_logger import RunLogger


class ObservedCheckpointManager(CheckpointManager):
    def __init__(self, root='runs'):
        super().__init__(root)
        self.logger = RunLogger()

    def observe_resume(self, state):
        self.logger.bind(self._directory(state['run_id']), state['phase'])
        self.logger.checkpoint(state)

    def save(self, state):
        super().save(state)
        self.logger.bind(self._directory(state['run_id']), state['phase'])
        self.logger.checkpoint(state)

    @contextmanager
    def exclusive(self):
        with super().exclusive():
            try:
                yield
            finally:
                self.logger.close()
