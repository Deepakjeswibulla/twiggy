"""Browser (Playwright) tests for the chat workspace.

They start the real backend (uvicorn) and the real Next.js production server, sign a
user in with an eval token, and drive the actual UI in headless Chromium.

Run:  cd backend && python -m pytest tests/test_ui_workspace.py -q
Skip: RUN_UI_TESTS=0 (or when the frontend has not been built)
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
FRONTEND = BACKEND.parent / "frontend"
API_PORT = int(os.getenv("UI_TEST_API_PORT", "8000"))
WEB_PORT = int(os.getenv("UI_TEST_WEB_PORT", "3137"))
BASE = f"http://127.0.0.1:{WEB_PORT}"
API = f"http://127.0.0.1:{API_PORT}"

CHROME_CANDIDATES = [
    os.getenv("CHROME_PATH", ""),
    "/usr/local/bin/chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    shutil.which("chromium") or "",
    shutil.which("google-chrome") or "",
]

RUN_UI = os.getenv("RUN_UI_TESTS", "1") != "0"
HAVE_APP = (FRONTEND / "node_modules").exists() and (FRONTEND / ".next").exists()

pytestmark = pytest.mark.skipif(
    not RUN_UI or not HAVE_APP,
    reason="UI tests need the built frontend (npm install && npm run build) and RUN_UI_TESTS!=0",
)


def _chrome() -> str | None:
    for candidate in CHROME_CANDIDATES:
        if candidate and pathlib.Path(candidate).exists():
            return candidate
    return None


def _port_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _wait_port_free(port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_free(port):
            return
        time.sleep(0.3)
    raise RuntimeError(f"port {port} is still in use - stop the stale server before running UI tests")


def _stop(proc: subprocess.Popen) -> None:
    """Terminate the whole process group (npx spawns a child next-server)."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:  # noqa: BLE001
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except Exception:  # noqa: BLE001
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:  # noqa: BLE001
            proc.kill()


def _wait_for(url: str, timeout: float = 90.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.5)
    raise RuntimeError(f"service did not start: {url} ({last})")


def _post_json(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode())


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    """Start the backend and the production frontend once for this module."""
    _wait_port_free(API_PORT)
    _wait_port_free(WEB_PORT)
    db = tmp_path_factory.mktemp("ui") / "ui.db"
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{db}", PYTHONUNBUFFERED="1")
    log_dir = tmp_path_factory.mktemp("ui-logs")
    backend_log = open(log_dir / "backend.log", "w")
    frontend_log = open(log_dir / "frontend.log", "w")
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(API_PORT),
         "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        _wait_for(f"{API}/health")
        web_env = dict(os.environ, BACKEND_URL=API)
        frontend = subprocess.Popen(
            ["npx", "next", "start", "-p", str(WEB_PORT)],
            cwd=str(FRONTEND), env=web_env, stdout=frontend_log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            _wait_for(BASE + "/")
            yield BASE
            print(f"\n[ui-tests] server logs: {log_dir}")
        finally:
            _stop(frontend)
            _wait_port_free(WEB_PORT)
            frontend_log.close()
    finally:
        _stop(backend)
        _wait_port_free(API_PORT)
        backend_log.close()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    executable = _chrome()
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=executable, args=["--no-sandbox"]) if executable else p.chromium.launch()
        yield b
        b.close()


def _signed_in_page(browser, viewport: dict):
    """A browser page already authenticated with a fresh eval token."""
    context = browser.new_context(viewport=viewport)
    token = _post_json(f"{API}/api/eval/token", {"diet": "veg", "allergens": [], "city": "Bengaluru"})["token"]
    context.add_init_script(f"window.localStorage.setItem('twiggy_token', {json.dumps(token)});")
    page = context.new_page()
    page.goto(BASE + "/", timeout=30000)
    try:
        page.wait_for_selector("[data-testid=chat-scroll]", timeout=30000)
    except Exception:
        print("\n[ui-tests] page text on failure:", page.inner_text("body")[:300].replace("\n", " | "))
        raise
    return context, page


@pytest.fixture()
def page(browser, servers):
    context, page = _signed_in_page(browser, {"width": 1280, "height": 800})
    yield page
    context.close()


def _send(page, text: str) -> None:
    """Type a message, send it, and wait until Genie's turn has finished."""
    before = page.locator(".animate-fade-up").count()
    page.fill("textarea", text)
    page.click("button[type=submit]")
    page.wait_for_function(
        "count => document.querySelectorAll('.animate-fade-up').length > count",
        arg=before,
        timeout=20000,
    )
    # the submit button shows "…" while the SSE stream is open and "Send" when it is done
    page.wait_for_function(
        "() => { const b = document.querySelector('button[type=submit]');"
        " return b && b.textContent.trim() === 'Send'; }",
        timeout=30000,
    )
    page.wait_for_timeout(200)


def _scroll_metrics(page) -> dict:
    return page.evaluate(
        """() => {
            const scroll = document.querySelector('[data-testid=chat-scroll]');
            return {
              pageScrollHeight: document.documentElement.scrollHeight,
              innerHeight: window.innerHeight,
              scrollTop: scroll.scrollTop,
              scrollHeight: scroll.scrollHeight,
              clientHeight: scroll.clientHeight,
              bodyOverflow: getComputedStyle(document.body).overflow,
            };
        }"""
    )


def _box(page, selector: str) -> dict:
    box = page.locator(selector).first.bounding_box()
    assert box is not None, f"{selector} is not visible"
    return box


# ------------------------------------------------------------------ layout tests

def test_workspace_is_fixed_height_and_page_does_not_scroll(page):
    metrics = _scroll_metrics(page)
    assert metrics["pageScrollHeight"] <= metrics["innerHeight"] + 1, "the document must not be taller than the viewport"


def test_chat_scrolls_independently_while_checkout_stays_visible(page):
    for message in ["Show me chikki", "show more", "show more", "show more", "show more", "show more"]:
        _send(page, message)
    metrics = _scroll_metrics(page)
    assert metrics["scrollHeight"] > metrics["clientHeight"], "the conversation should overflow its own scroll area"

    page.evaluate("document.querySelector('[data-testid=chat-scroll]').scrollTop = 0")
    page.evaluate("document.querySelector('[data-testid=chat-scroll]').scrollTop = 400")
    after = _scroll_metrics(page)
    assert after["scrollTop"] > 0, "the chat area must scroll on its own"
    assert after["pageScrollHeight"] <= after["innerHeight"] + 1, "the page itself must not scroll"

    composer = _box(page, "[data-testid=chat-composer]")
    cart = _box(page, "[data-testid=cart-panel]")
    viewport_height = after["innerHeight"]
    assert composer["y"] + composer["height"] <= viewport_height + 1, "the composer must stay on screen"
    assert cart["y"] + cart["height"] <= viewport_height + 1, "the checkout panel must stay on screen"
    assert cart["x"] > 0 and cart["height"] > 200, "the checkout panel stays visible beside the chat"


def test_composer_is_reachable_after_a_long_conversation(page):
    for _ in range(6):
        _send(page, "Show me paneer dishes")
    composer = _box(page, "[data-testid=chat-composer]")
    assert composer["y"] + composer["height"] <= 800 + 1
    assert page.evaluate("window.scrollY") == 0


# ------------------------------------------------------------------ cart sync tests

def test_cart_panel_matches_backend_after_add_and_remove(page):
    _send(page, "Show me chikki")
    _send(page, "add option 1")
    page.wait_for_selector("[data-testid=cart-items]", timeout=10000)
    assert page.locator("[data-testid=cart-items] li").count() == 1

    # a preview is shown for the cart
    page.wait_for_selector("text=Order preview", timeout=10000)

    _send(page, "remove it from the cart")
    page.wait_for_function(
        "() => !document.querySelector('[data-testid=cart-items]')", timeout=10000
    )
    panel = page.locator("[data-testid=cart-panel]").inner_text()
    assert "Empty" in panel, "the checkout panel must show the empty cart"
    assert "Order preview" not in panel, "the stale preview must disappear with the cart"
    # the old preview card in the conversation is marked superseded
    chat = page.locator("[data-testid=chat-scroll]").inner_text()
    assert "Superseded" in chat


def test_empty_cart_state_is_visible(page):
    page.wait_for_function(
        "() => { const p = document.querySelector('[data-testid=cart-panel]');"
        " return p && !p.innerText.includes('Loading'); }",
        timeout=10000,
    )
    panel = page.locator("[data-testid=cart-panel]").inner_text()
    assert "Empty" in panel


def test_quantity_change_updates_the_cart_panel(page):
    _send(page, "Show me chikki")
    _send(page, "add option 1")
    page.wait_for_selector("[data-testid=cart-items]", timeout=10000)
    _send(page, "make it two")
    page.wait_for_function(
        "() => (document.querySelector('[data-testid=cart-panel]').innerText || '').includes('2 items')",
        timeout=10000,
    )
    panel = page.locator("[data-testid=cart-panel]").inner_text()
    assert "2 items" in panel


# ------------------------------------------------------------------ responsive tests

def test_mobile_layout_has_a_cart_drawer(browser, servers):
    context, page = _signed_in_page(browser, {"width": 390, "height": 844})

    assert not page.locator("[data-testid=cart-panel]").is_visible(), "the desktop cart panel is hidden on mobile"
    toggle = page.locator("[data-testid=cart-toggle]")
    assert toggle.is_visible()
    toggle.click()
    page.wait_for_selector("[data-testid=cart-drawer]", timeout=5000)
    assert page.locator("[data-testid=cart-drawer]").is_visible()
    page.get_by_role("button", name="Close", exact=True).click()
    assert page.locator("[data-testid=cart-drawer]").count() == 0

    metrics = _scroll_metrics(page)
    assert metrics["pageScrollHeight"] <= metrics["innerHeight"] + 1
    context.close()


def test_desktop_layout_shows_chat_and_cart_together(page):
    assert page.locator("[data-testid=chat-scroll]").is_visible()
    assert page.locator("[data-testid=cart-panel]").is_visible()
    assert not page.locator("[data-testid=cart-toggle]").is_visible()


# ------------------------------------------------------------------ history tests

def test_history_sidebar_lists_and_resumes_a_conversation(page):
    _send(page, "Show me chikki")
    page.wait_for_selector("[data-testid=history-panel] [data-testid=conversation-item]", timeout=10000)

    # reload: the conversation must come back from the database, not from React state
    page.reload()
    page.wait_for_selector("[data-testid=chat-scroll]", timeout=20000)
    page.wait_for_selector("[data-testid=history-panel] [data-testid=conversation-item]", timeout=10000)
    items = page.locator("[data-testid=conversation-item]")
    assert items.count() >= 1

    items.first.click()
    page.wait_for_function(
        "() => (document.querySelector('[data-testid=chat-scroll]').innerText || '').includes('Chikki')",
        timeout=10000,
    )
    chat = page.locator("[data-testid=chat-scroll]").inner_text()
    assert "chikki" in chat.lower()


def test_new_conversation_clears_the_chat(page):
    _send(page, "Show me chikki")
    assert "chikki" in page.locator("[data-testid=chat-scroll]").inner_text().lower()
    page.get_by_role("button", name="New conversation").click()
    page.wait_for_function(
        "() => (document.querySelector('[data-testid=chat-scroll]').innerText || '').includes('What would you like to eat')",
        timeout=10000,
    )
    assert "chikki" not in page.locator("[data-testid=chat-scroll]").inner_text().lower()
