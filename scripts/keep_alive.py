#!/usr/bin/env python3
"""Keep-alive script for Streamlit Community Cloud apps using Playwright.

Opens the target Streamlit app in headless Chromium so JavaScript executes and a
real WebSocket session is established, waking the app if it has gone to sleep.
"""
import argparse
import os
import re
import sys

DEFAULT_APP_URL = "https://souviksaysai.streamlit.app/"
WAKE_BUTTON_PATTERN = re.compile(r"yes,\s*get this app back up|get this app back up", re.I)


def find_wake_button(page):
    """Searches the page and all iframes for Streamlit Cloud's wake-up button."""
    targets = [page] + [f for f in page.frames if f != page.main_frame]
    for target in targets:
        try:
            btn = target.get_by_role("button", name=WAKE_BUTTON_PATTERN)
            if btn.count() > 0 and btn.first.is_visible():
                return btn.first
        except Exception:
            continue
    return None


def is_app_rendered(page) -> bool:
    """Returns True if Streamlit's main app container is present in the page or any iframe."""
    targets = [page] + [f for f in page.frames if f != page.main_frame]
    for target in targets:
        try:
            if target.locator('[data-testid="stAppViewContainer"], .stApp').count() > 0:
                return True
        except Exception:
            continue
    return False


def keep_app_alive(url: str, timeout_ms: int = 90000, hold_ms: int = 10000) -> str:
    """Visits the Streamlit Cloud URL, wakes it if sleeping, and holds an active session."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()
        try:
            print(f"[KeepAlive] Navigating to {url} ...")
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            # Allow Streamlit Cloud auth redirect + initial JS/WebSocket boot
            page.wait_for_timeout(6000)

            wake_btn = find_wake_button(page)
            status = "already_awake"
            if wake_btn is not None:
                print("[KeepAlive] App is sleeping. Clicking wake-up button...")
                wake_btn.click()
                status = "woke_up"
                page.wait_for_timeout(5000)

            # Wait up to timeout_ms for the Streamlit app container to render
            elapsed = 0
            poll_ms = 2000
            while elapsed < timeout_ms:
                if is_app_rendered(page):
                    break
                # Re-check wake button in case the sleep screen appeared after redirect
                if status == "already_awake":
                    late_btn = find_wake_button(page)
                    if late_btn is not None:
                        print("[KeepAlive] Detected sleep screen after redirect. Waking app...")
                        late_btn.click()
                        status = "woke_up"
                page.wait_for_timeout(poll_ms)
                elapsed += poll_ms

            if not is_app_rendered(page):
                raise RuntimeError(
                    f"Streamlit app container did not render within {timeout_ms // 1000}s "
                    f"(final URL: {page.url}, title: {page.title()!r})."
                )

            # Keep WebSocket session open briefly so Streamlit registers active usage
            page.wait_for_timeout(hold_ms)
            print(f"[KeepAlive] Success ({status}): {page.title()!r} is active at {page.url}")
            return status
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="Keep a Streamlit Community Cloud app awake.")
    parser.add_argument(
        "--url",
        default=os.environ.get("STREAMLIT_APP_URL", DEFAULT_APP_URL),
        help=f"Target Streamlit app URL (default: {DEFAULT_APP_URL})",
    )
    parser.add_argument(
        "--timeout-sec",
        type=int,
        default=90,
        help="Max seconds to wait for app load/wake-up (default: 90)",
    )
    parser.add_argument(
        "--hold-sec",
        type=int,
        default=10,
        help="Seconds to keep the session open after render (default: 10)",
    )
    args = parser.parse_args()

    try:
        keep_app_alive(
            url=args.url,
            timeout_ms=args.timeout_sec * 1000,
            hold_ms=args.hold_sec * 1000,
        )
    except Exception as exc:
        print(f"[KeepAlive] Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
