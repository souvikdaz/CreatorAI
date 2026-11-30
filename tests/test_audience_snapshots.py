import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
import sys

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from core.config import Config
from core.db import Database
from core.instagram_client import InstagramClient
from core.quota import QuotaManager
from core.youtube_client import YouTubeClient
from modules.dashboard import DashboardModule

class TestAudienceSnapshots(unittest.TestCase):
    def setUp(self):
        self.config = Config()
        self.config.use_mock_data = True
        self.db = Database(":memory:")
        self.quota = QuotaManager(":memory:")

    def test_record_and_retrieve_snapshots(self):
        """Verifies recording snapshots and chronological retrieval."""
        self.db.record_audience_snapshot("2026-10-01", 800, 240, source="test")
        self.db.record_audience_snapshot("2026-10-08", 820, 250, source="test")
        self.db.record_audience_snapshot("2026-10-15", 845, 260, source="test")

        snapshots = self.db.get_audience_snapshots()
        self.assertEqual(len(snapshots), 3)
        self.assertEqual(snapshots[0]["date"], "2026-10-01")
        self.assertEqual(snapshots[0]["total_audience"], 1040)
        self.assertEqual(snapshots[2]["date"], "2026-10-15")
        self.assertEqual(snapshots[2]["total_audience"], 1105)

    def test_conflict_resolution_same_date(self):
        """Verifies that recording on the same calendar date updates instead of duplicating."""
        self.db.record_audience_snapshot("2026-11-06", 880, 280, source="run1")
        self.db.record_audience_snapshot("2026-11-06", 887, 282, source="run2")

        snapshots = self.db.get_audience_snapshots()
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["youtube_subscribers"], 887)
        self.assertEqual(snapshots[0]["instagram_followers"], 282)
        self.assertEqual(snapshots[0]["total_audience"], 1169)
        self.assertEqual(snapshots[0]["source"], "run2")

    def test_seeding_snapshots(self):
        """Verifies seeding baseline milestones into an empty table."""
        history = [
            {"date": "2026-08-14", "youtube_subs": 740, "instagram_followers": 230},
            {"date": "2026-09-01", "youtube_subs": 775, "instagram_followers": 242}
        ]
        inserted = self.db.seed_audience_snapshots_if_empty(history)
        self.assertEqual(inserted, 2)
        snapshots = self.db.get_audience_snapshots()
        self.assertEqual(len(snapshots), 2)

        # Calling again should not re-insert because table has >= 2 records
        inserted2 = self.db.seed_audience_snapshots_if_empty(history)
        self.assertEqual(inserted2, 0)

    def test_dashboard_uses_snapshots(self):
        """Verifies that DashboardModule leverages audience snapshots for timeline and delta."""
        self.db.record_audience_snapshot("2026-10-01", 800, 240, source="test")
        self.db.record_audience_snapshot("2026-11-06", 887, 282, source="test")

        dash = DashboardModule(self.config, self.db, self.quota)
        res = dash.run()

        self.assertIn("audience_snapshots", res)
        self.assertEqual(len(res["audience_snapshots"]), 2)
        timeline = res["growth_timeline"]
        self.assertEqual(len(timeline), 2)
        self.assertEqual(timeline[0]["date"], "2026-10-01")
        self.assertEqual(timeline[1]["date"], "2026-11-06")
        self.assertEqual(timeline[1]["total_followers"], 1169)

    def test_sync_snapshots_from_json_preserves_history(self):
        """Verifies fresh DB restores prior snapshots from JSON without overwriting timestamps."""
        with tempfile.TemporaryDirectory() as tmpdir:
            json_path = Path(tmpdir) / "audience_snapshots.json"
            existing_history = [
                {
                    "date": "2026-11-15",
                    "youtube_subscribers": 887,
                    "instagram_followers": 282,
                    "youtube_views": 82400,
                    "instagram_posts": 136,
                    "notes": "Weekly audience snapshot",
                    "source": "weekly_snapshot",
                    "recorded_at": "2026-11-15T19:55:23+00:00",
                },
                {
                    "date": "2026-11-22",
                    "youtube_subscribers": 888,
                    "instagram_followers": 290,
                    "youtube_views": 83000,
                    "instagram_posts": 138,
                    "notes": "Weekly audience snapshot",
                    "source": "weekly_snapshot",
                    "recorded_at": "2026-11-22T20:48:30+00:00",
                },
            ]
            json_path.write_text(json.dumps(existing_history), encoding="utf-8")

            fresh_db = Database(":memory:")
            restored = fresh_db.sync_snapshots_from_json(json_path)
            self.assertEqual(restored, 2)

            fresh_db.record_audience_snapshot("2026-11-29", 895, 295, source="weekly_snapshot")
            snaps = fresh_db.get_audience_snapshots()
            self.assertEqual([s["date"] for s in snaps], ["2026-11-15", "2026-11-22", "2026-11-29"])
            self.assertEqual(snaps[0]["recorded_at"], "2026-11-15T19:55:23+00:00")
            # Re-syncing should not duplicate or overwrite existing dates
            self.assertEqual(fresh_db.sync_snapshots_from_json(json_path), 0)

    def test_instagram_live_follower_uses_graph_api_when_configured(self):
        """Verifies InstagramClient queries Graph API followers_count when token & account ID are set."""
        cfg = Config()
        cfg.use_mock_data = False
        cfg.instagram_access_token = "test_token"
        cfg.instagram_business_account_id = "17841400000099999"
        ig = InstagramClient(cfg, self.db, self.quota)

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"followers_count": 345, "media_count": 142}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp

        with patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
            stats = ig.fetch_public_profile_stats(cfg.my_instagram_handle)
            self.assertEqual(stats["followers"], 345)
            self.assertEqual(stats["posts"], 142)
            self.assertEqual(stats["source"], "graph_api")
            self.assertEqual(ig.get_live_follower_count(), 345)
            called_url = mock_open.call_args[0][0].full_url
            self.assertIn("fields=followers_count,media_count", called_url)

    def test_youtube_live_subscriber_prefers_api_db_when_live(self):
        """Verifies YouTubeClient prefers synced API DB subscriber_count when API key is configured."""
        cfg = Config()
        cfg.use_mock_data = False
        cfg.youtube_api_key = "fake_yt_key"
        self.db.upsert_channel({
            "channel_id": cfg.my_channel_id,
            "title": cfg.my_channel_title,
            "custom_url": cfg.my_channel_handle,
            "subscriber_count": 912,
            "view_count": 85000,
            "video_count": 40,
            "is_my_channel": True,
        })
        yt = YouTubeClient(cfg, self.db, self.quota)
        with patch.object(yt, "_fetch_public_subscriber_count", return_value=888):
            self.assertEqual(yt.get_live_subscriber_count(), 912)

if __name__ == "__main__":
    unittest.main()
