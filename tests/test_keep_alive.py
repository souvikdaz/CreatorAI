import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from scripts.keep_alive import find_wake_button, is_app_rendered, keep_app_alive


class TestKeepAlive(unittest.TestCase):
    def _make_fake_playwright(self, page):
        browser = MagicMock()
        context = MagicMock()
        context.new_page.return_value = page
        browser.new_context.return_value = context

        pw_instance = MagicMock()
        pw_instance.chromium.launch.return_value = browser

        pw_cm = MagicMock()
        pw_cm.__enter__.return_value = pw_instance
        pw_cm.__exit__.return_value = False

        sync_api_mod = types.ModuleType("playwright.sync_api")
        sync_api_mod.sync_playwright = MagicMock(return_value=pw_cm)
        pw_mod = types.ModuleType("playwright")
        pw_mod.sync_api = sync_api_mod
        return pw_mod, sync_api_mod, browser

    def test_find_wake_button_in_iframe(self):
        main_frame = MagicMock()
        child_frame = MagicMock()

        main_btn = MagicMock()
        main_btn.count.return_value = 0

        iframe_btn = MagicMock()
        iframe_btn.count.return_value = 1
        iframe_btn.first.is_visible.return_value = True

        page = MagicMock()
        page.main_frame = main_frame
        page.frames = [main_frame, child_frame]
        page.get_by_role.return_value = main_btn
        child_frame.get_by_role.return_value = iframe_btn

        found = find_wake_button(page)
        self.assertIs(found, iframe_btn.first)

    def test_is_app_rendered_detects_container_in_iframe(self):
        main_frame = MagicMock()
        child_frame = MagicMock()

        page = MagicMock()
        page.main_frame = main_frame
        page.frames = [main_frame, child_frame]
        page.locator.return_value.count.return_value = 0
        child_frame.locator.return_value.count.return_value = 1

        self.assertTrue(is_app_rendered(page))

    def test_keep_app_alive_wakes_sleeping_app(self):
        main_frame = MagicMock()
        page = MagicMock()
        page.main_frame = main_frame
        page.frames = [main_frame]
        page.url = "https://souviksaysai.streamlit.app/"
        page.title.return_value = "Creator Studio AI Agent"

        wake_btn = MagicMock()
        wake_btn.count.return_value = 1
        wake_btn.first.is_visible.return_value = True
        page.get_by_role.return_value = wake_btn

        # App container appears once wake_btn is clicked
        state = {"woken": False}

        def click_side_effect():
            state["woken"] = True

        wake_btn.first.click.side_effect = click_side_effect
        page.locator.return_value.count.side_effect = lambda: 1 if state["woken"] else 0

        pw_mod, sync_api_mod, browser = self._make_fake_playwright(page)
        with patch.dict(sys.modules, {"playwright": pw_mod, "playwright.sync_api": sync_api_mod}):
            status = keep_app_alive("https://souviksaysai.streamlit.app/", timeout_ms=4000, hold_ms=100)

        self.assertEqual(status, "woke_up")
        wake_btn.first.click.assert_called_once()
        browser.close.assert_called_once()

    def test_keep_app_alive_already_awake(self):
        main_frame = MagicMock()
        page = MagicMock()
        page.main_frame = main_frame
        page.frames = [main_frame]
        page.url = "https://souviksaysai.streamlit.app/"
        page.title.return_value = "Creator Studio AI Agent"

        no_btn = MagicMock()
        no_btn.count.return_value = 0
        page.get_by_role.return_value = no_btn
        page.locator.return_value.count.return_value = 1

        pw_mod, sync_api_mod, browser = self._make_fake_playwright(page)
        with patch.dict(sys.modules, {"playwright": pw_mod, "playwright.sync_api": sync_api_mod}):
            status = keep_app_alive("https://souviksaysai.streamlit.app/", timeout_ms=4000, hold_ms=100)

        self.assertEqual(status, "already_awake")
        browser.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
