import logging
import shutil
from typing import Any, Dict

from red_pill.swarm.agents.janitor_plugins.base import JanitorPlugin

logger = logging.getLogger(__name__)


class ScratchPurgePlugin(JanitorPlugin):
	@property
	def name(self) -> str:
		return "scratch_purge"

	async def execute(self, janitor: Any, config_dict: dict, **kwargs) -> Dict[str, Any]:
		import time as _time

		from red_pill.core import activity_clocks as clocks

		janitor.log("[Janitor] Running scratch_purge plugin...")
		plugin_cfg = config_dict.get("plugins", {}).get(self.name, {})
		days_to_keep = plugin_cfg.get("days_to_keep", 7)

		from red_pill.core.paths import get_tmp_dir

		scratch_path = get_tmp_dir() / "scratch"
		purged_files = 0
		clock_name = clocks.resolve_agent_ops_clock(plugin_cfg.get("clock"))
		cutoff_time = clocks.cutoff_for(clock_name, float(days_to_keep), _time.time())
		if cutoff_time is None:
			janitor.log("[Janitor] scratch_purge: sin reloj agent suficiente; purga omitida (fail-closed).")
			return {"scratch_files_purged": 0, "skipped_clock": True}

		if scratch_path.exists() and scratch_path.is_dir():
			try:
				for item in scratch_path.iterdir():
					try:
						if item.stat().st_mtime < cutoff_time:
							if item.is_file():
								item.unlink()
							elif item.is_dir():
								shutil.rmtree(item)
							purged_files += 1
							janitor.log(f"[Janitor] Purged scratch item: {item.name}")
					except Exception as e:
						logger.error(f"[Janitor] Failed to delete {item}: {e}")
						janitor.log(f"[Janitor] Error deleting {item.name}: {e}")
			except Exception as e:
				logger.error(f"[Janitor] Failed to read scratch folder {scratch_path}: {e}")
				janitor.log(f"[Janitor] Error reading scratch folder: {e}")
		else:
			janitor.log(f"[Janitor] Scratch folder {scratch_path} not found. Skipping scratch purge.")

		return {"scratch_files_purged": purged_files}
