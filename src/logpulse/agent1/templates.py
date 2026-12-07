"""Drain3 template mining over extracted messages. It does not parse log structure."""

from pathlib import Path

from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.template_miner_config import TemplateMinerConfig

CONFIG_PATH = Path(__file__).resolve().parents[3] / "configs" / "drain3.ini"


class Templates:
    """One independent miner per dataset run."""

    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config = TemplateMinerConfig()
        self.config.load(str(config_path))
        # No persistence while mining: Drain3 would rewrite its state on every new cluster.
        self.miner = TemplateMiner(config=self.config)

    def add(self, message: str):
        if not message.strip():
            return None
        return f"T{self.miner.add_log_message(message)['cluster_id']:05d}"

    def final(self) -> dict[str, str]:
        """Templates as they stand after all messages; they generalise while mining."""
        return {f"T{c.cluster_id:05d}": c.get_template() for c in self.miner.drain.clusters}

    def save(self, state_path: Path):
        state_path.parent.mkdir(parents=True, exist_ok=True)
        self.miner.persistence_handler = FilePersistence(str(state_path))
        self.miner.save_state("run complete")
