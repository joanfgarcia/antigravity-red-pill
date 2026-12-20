import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from red_pill.core.paths import get_neon_link_db_path
from red_pill.swarm.agents.janitor_plugins.base import JanitorPlugin

logger = logging.getLogger(__name__)


class EventsDbPurgePlugin(JanitorPlugin):
	@property
	def name(self) -> str:
		return "events_db_purge"

	async def execute(self, janitor: Any, config_dict: dict, **kwargs) -> Dict[str, Any]:
		janitor.log("[Janitor] Running events_db_purge plugin...")
		plugin_cfg = config_dict.get("plugins", {}).get(self.name, {})
		days_to_keep = plugin_cfg.get("days_to_keep", 7)
		# Failed outbox rows back their dead_letter for `neon-link redrive`: both
		# live on a longer TTL than delivered traffic.
		dead_days = plugin_cfg.get("dead_letters_days_to_keep", 30)

		events_db_path = Path(get_neon_link_db_path())
		purged = 0

		if events_db_path.exists():
			try:
				from red_pill.core import activity_clocks as clocks

				conn = sqlite3.connect(events_db_path)
				cursor = conn.cursor()
				clock_name = clocks.resolve_system_ops_clock(plugin_cfg.get("clock"))
				now = time.time()
				keep_ts = clocks.cutoff_for(clock_name, float(days_to_keep), now)
				dead_ts = clocks.cutoff_for(clock_name, float(dead_days), now)
				if keep_ts is None or dead_ts is None:
					conn.close()
					janitor.log("[Janitor] events_db_purge: sin reloj system suficiente; purga omitida (fail-closed).")
					return {"db_events_purged": 0, "skipped_clock": True}
				cutoff_date = datetime.fromtimestamp(keep_ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
				dead_cutoff = datetime.fromtimestamp(dead_ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

				cursor.execute(
					"DELETE FROM inbox WHERE status IN ('PROCESSED', 'DEAD', 'DELIVERED_BACKGROUND') AND created_at < ?",
					(cutoff_date,),
				)
				inbox_deleted = cursor.rowcount

				cursor.execute("DELETE FROM outbox WHERE status = 'SENT' AND created_at < ?", (cutoff_date,))
				outbox_deleted = cursor.rowcount
				# neon-link marks undeliverable outbox rows FAILED (never DEAD). Dead
				# letters first, on their own clock; a FAILED row goes only once no
				# dead letter still points at it (its letter can be up to a day
				# younger than the row) — `neon-link redrive` keeps working meanwhile.
				cursor.execute("DELETE FROM dead_letters WHERE created_at < ?", (dead_cutoff,))
				dead_deleted = cursor.rowcount
				cursor.execute(
					"DELETE FROM outbox WHERE status = 'FAILED' AND created_at < ? AND id NOT IN "
					"(SELECT original_id FROM dead_letters WHERE original_table = 'outbox')",
					(dead_cutoff,),
				)
				outbox_deleted += cursor.rowcount

				cursor.execute("DELETE FROM processed_firebase_messages WHERE processed_at < ?", (cutoff_date,))
				processed_fb_deleted = cursor.rowcount

				conn.commit()
				conn.close()

				purged = inbox_deleted + outbox_deleted + dead_deleted + processed_fb_deleted
				janitor.log(f"[Janitor] Purged {purged} stale events from {events_db_path.name}")
			except Exception as e:
				logger.error(f"[Janitor] Failed to purge events.db: {e}")
				janitor.log(f"[Janitor] Error during events_db_purge execution: {e}")
		else:
			janitor.log(f"[Janitor] Database {events_db_path} not found. Skipping DB purge.")

		return {"db_events_purged": purged}
