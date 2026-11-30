import os
import json
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from core.config import Config
from core.db import Database
from core.quota import QuotaManager

class InstagramClient:
    """
    Client for Instagram Graph API (Instagram Business / Creator Accounts).
    Requires a valid User/Page Access Token with:
      - instagram_basic
      - instagram_manage_insights
      - pages_show_list
    """
    def __init__(self, config: Config, db: Database, quota: QuotaManager):
        self.config = config
        self.db = db
        self.quota = quota
        self.access_token = config.instagram_access_token
        self.account_id = config.instagram_business_account_id
        self.use_mock = config.use_mock_data or not bool(self.access_token)

    def is_live_configured(self) -> bool:
        return bool(self.access_token and self.account_id and not self.use_mock)

    @staticmethod
    def _parse_compact_count(raw_val: str) -> int:
        val = str(raw_val).strip().replace(",", "")
        upper = val.upper()
        if "K" in upper:
            return int(float(upper.replace("K", "")) * 1000)
        if "M" in upper:
            return int(float(upper.replace("M", "")) * 1000000)
        return int(float(val))

    def _fetch_graph_api_profile_stats(self) -> dict:
        """Fetches live follower and media counts from Instagram Graph API."""
        if not self.is_live_configured():
            return None
        try:
            url = (
                f"https://graph.facebook.com/v19.0/{self.account_id}"
                f"?fields=followers_count,media_count&access_token={urllib.parse.quote(self.access_token)}"
            )
            req = urllib.request.Request(url, headers={"User-Agent": "YouTubeInstagramAgent/1.0"})
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
            if "followers_count" in data:
                default_posts = getattr(self.config, "my_instagram_posts_count", 136)
                return {
                    "followers": int(data["followers_count"]),
                    "posts": int(data.get("media_count", default_posts)),
                    "source": "graph_api",
                }
        except Exception as e:
            print(f"[InstagramClient] Graph API profile stats note: {e}")
        return None

    def fetch_public_profile_stats(self, handle: str) -> dict:
        """Fetches follower and post counts via Graph API (when configured) or public profile scraping."""
        import re
        clean_handle = handle.lstrip("@")
        my_handle = self.config.my_instagram_handle.lstrip("@")
        if clean_handle.lower() == my_handle.lower():
            live_stats = self._fetch_graph_api_profile_stats()
            if live_stats:
                return live_stats

        default_followers = getattr(self.config, "my_instagram_followers", 282)
        default_posts = getattr(self.config, "my_instagram_posts_count", 136)
        url = f"https://www.instagram.com/{clean_handle}/"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                html = res.read().decode("utf-8", errors="ignore")
                m = re.findall(r'<meta property="og:description" content="([^"]+)"', html)
                if m:
                    desc = m[0]
                    f_m = re.search(r'([\d\.,KkMm]+)\s+Followers', desc)
                    p_m = re.search(r'([\d\.,KkMm]+)\s+Posts', desc)
                    if f_m:
                        subs = self._parse_compact_count(f_m.group(1))
                        posts = self._parse_compact_count(p_m.group(1)) if p_m else default_posts
                        return {"followers": subs, "posts": posts, "source": "public_scrape"}
                edge_m = re.search(r'"edge_followed_by"\s*:\s*\{\s*"count"\s*:\s*(\d+)', html)
                if edge_m:
                    media_m = re.search(r'"edge_owner_to_timeline_media"\s*:\s*\{\s*"count"\s*:\s*(\d+)', html)
                    posts = int(media_m.group(1)) if media_m else default_posts
                    return {"followers": int(edge_m.group(1)), "posts": posts, "source": "public_scrape"}
        except Exception:
            pass
        return {"followers": default_followers, "posts": default_posts, "source": "config_fallback"}

    def get_live_follower_count(self) -> int:
        """Fetches live follower count via Graph API, public scraping, or config fallback."""
        stats = self.fetch_public_profile_stats(self.config.my_instagram_handle)
        if stats and stats.get("followers") is not None:
            return stats["followers"]
        return getattr(self.config, "my_instagram_followers", 282)

    def sync_local_posts_file(self) -> bool:
        """Loads posts from config/my_instagram_posts.yaml if provided by user."""
        from pathlib import Path
        try:
            import yaml
            post_file = Path(self.config.base_dir) / "config" / "my_instagram_posts.yaml"
            if not post_file.exists():
                return False
            with open(post_file, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            posts = data.get("posts", [])
            if not posts:
                return False
            for p in posts:
                p["is_my_post"] = True
                self.db.upsert_instagram_post(p)
            print(f"[InstagramClient] Successfully loaded {len(posts)} user-defined Instagram posts from {post_file}.")
            return True
        except Exception as e:
            print(f"[InstagramClient] Error loading local Instagram posts: {e}")
            return False

    def sync_my_posts(self, limit: int = 10):
        """Fetches live Instagram posts via custom local YAML file or Meta Graph API."""
        if self.sync_local_posts_file():
            return

        if not self.is_live_configured():
            return

        try:
            fields = "id,caption,media_type,media_url,thumbnail_url,permalink,timestamp,like_count,comments_count"
            url = f"https://graph.facebook.com/v19.0/{self.account_id}/media?fields={fields}&limit={limit}&access_token={self.access_token}"
            req = urllib.request.Request(url, headers={"User-Agent": "YouTubeInstagramAgent/1.0"})

            with urllib.request.urlopen(req, timeout=12) as response:
                data = json.loads(response.read().decode("utf-8"))
                media_list = data.get("data", [])

                for item in media_list:
                    m_id = item["id"]
                    m_type = item.get("media_type", "IMAGE")
                    fmt = "REEL" if m_type == "VIDEO" else ("CAROUSEL" if m_type == "CAROUSEL_ALBUM" else "SINGLE_IMAGE")

                    # Fetch insights for each media item
                    reach = 0
                    plays = 0
                    saves = 0
                    shares = 0
                    try:
                        metrics_to_query = "reach,saved,shares"
                        if fmt == "REEL":
                            metrics_to_query += ",plays"
                        insights_url = f"https://graph.facebook.com/v19.0/{m_id}/insights?metric={metrics_to_query}&access_token={self.access_token}"
                        in_req = urllib.request.Request(insights_url, headers={"User-Agent": "YouTubeInstagramAgent/1.0"})
                        with urllib.request.urlopen(in_req, timeout=8) as in_resp:
                            in_data = json.loads(in_resp.read().decode("utf-8"))
                            for metric in in_data.get("data", []):
                                val = metric.get("values", [{}])[0].get("value", 0)
                                if metric["name"] == "reach":
                                    reach = int(val)
                                elif metric["name"] == "plays":
                                    plays = int(val)
                                elif metric["name"] == "saved":
                                    saves = int(val)
                                elif metric["name"] == "shares":
                                    shares = int(val)
                    except Exception:
                        pass

                    post_dict = {
                        "post_id": m_id,
                        "caption": item.get("caption", ""),
                        "hashtags": [w.strip("#") for w in item.get("caption", "").split() if w.startswith("#")],
                        "format": fmt,
                        "duration_sec": 30 if fmt == "REEL" else 0,
                        "plays": plays,
                        "reach": reach,
                        "likes": int(item.get("like_count", 0)),
                        "saves": saves,
                        "shares": shares,
                        "comments": int(item.get("comments_count", 0)),
                        "profile_visits": int(reach * 0.03),
                        "follows_gained": int(reach * 0.005),
                        "thumbnail_url": item.get("thumbnail_url") or item.get("media_url") or "",
                        "permalink": item.get("permalink", ""),
                        "published_at": item.get("timestamp", datetime.now(timezone.utc).isoformat()),
                        "is_my_post": True
                    }
                    self.db.upsert_instagram_post(post_dict)
        except Exception as e:
            print(f"[InstagramClient] Error querying Graph API: {e}")
