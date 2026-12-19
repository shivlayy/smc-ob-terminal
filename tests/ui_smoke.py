"""Manual browser smoke test (not part of the app). Boots the REAL server with a test-only
random-walk feed, opens the page in headless Chromium and checks that zones are drawn."""
import asyncio, math, os, random, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server.providers.base import Provider

PORT = 8765
T_NOW = int(time.time()) // 900 * 900


def walk(n, seed=7):
    rnd, price, out = random.Random(seed), 2500.0, []
    for i in range(n):
        t = T_NOW - (n - i) * 900
        o = price
        c = o * (1 + rnd.gauss(0, 0.0016))
        h = max(o, c) * (1 + abs(rnd.gauss(0, 0.0007)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, 0.0007)))
        out.append({"time": t, "open": o, "high": h, "low": l, "close": c, "volume": 100})
        price = c
    return out


class TestFeed(Provider):
    id, label, timeframes, symbols = "testfeed", "Test feed", ["15m", "1h"], ["TESTSYM"]
    timezone = "Asia/Kolkata"
    async def history(self, symbol, tf, limit):
        return walk(600), None
    async def stream(self, symbol, tf, seed=None):
        yield None, False
        hist = walk(600)
        rnd, price = random.Random(99), hist[-1]["close"]
        data = []
        for i in range(100):                       # continue FORWARD in time from the history
            o = price; c = o * (1 + rnd.gauss(0, 0.0016))
            data.append({"time": T_NOW + i * 900, "open": o, "high": max(o, c) * 1.0005,
                         "low": min(o, c) * 0.9995, "close": c, "volume": 100})
            price = c
        for i, c in enumerate(data):
            for k in range(3):
                yield {**c, "close": c["open"] + (c["close"] - c["open"]) * (k + 1) / 4}, False
                await asyncio.sleep(0.3)
            yield c, True
            await asyncio.sleep(0.3)
        await asyncio.sleep(3600)


def serve():
    import uvicorn
    from server.main import create_app
    uvicorn.run(create_app({"testfeed": TestFeed()}), host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        serve(); sys.exit()
    srv = subprocess.Popen([sys.executable, __file__, "serve"])
    try:
        time.sleep(2.5)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(viewport={"width": 1440, "height": 860})
            errs = []
            pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(f"http://127.0.0.1:{PORT}/")
            pg.wait_for_function("document.querySelector('#roC').textContent !== '—'", timeout=15000)
            time.sleep(1.0)
            g = lambda s: pg.inner_text(s)
            print("symbol:", g("#roSymbol"), "| status:", g("#statusText"))
            print("bull/bear total:", g("#stBull"), g("#stBear"), "| active:", g("#stBullA"), g("#stBearA"), "| tf:", g("#stTf"), "| n:", g("#stN"))
            print("latest:", g("#latest").replace("\n", " "))
            print("list rows:", pg.locator("#obList li[data-t]").count())
            pg.screenshot(path="/tmp/ui_desktop.png")
            # controls
            pg.click("label.switch:has(#optBear)"); pg.fill("#optMax", "3"); pg.dispatch_event("#optMax", "change"); time.sleep(0.3)
            pg.screenshot(path="/tmp/ui_controls.png")
            pg.click("label.switch:has(#optBear)"); pg.fill("#optMax", "10"); pg.dispatch_event("#optMax", "change")
            # timeframe switch
            pg.click("button[data-tf='1h']"); time.sleep(1.2)
            print("after tf switch:", g("#stTf"))
            # mobile
            m = br.new_page(viewport={"width": 390, "height": 800}, device_scale_factor=2)
            m.goto(f"http://127.0.0.1:{PORT}/"); m.wait_for_function("document.querySelector('#roC').textContent !== '—'", timeout=15000)
            time.sleep(0.8); m.screenshot(path="/tmp/ui_mobile.png")
            m.click("#panelBtn"); time.sleep(0.5); m.screenshot(path="/tmp/ui_mobile_panel.png")
            print("JS errors:", errs or "none")
            br.close()
    finally:
        srv.terminate()
