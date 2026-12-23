"""Smoke-test a disposable local storefront and capture a walkthrough."""
from pathlib import Path
import secrets
import subprocess

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

base = "http://127.0.0.1:5086"
tmp = Path("backend/.tmp")
out = Path("docs")
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome", headless=True)
    page = browser.new_page(viewport={"width": 1360, "height": 880})
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    credentials = dict(username="Alex", email="alex@example.com", password=secrets.token_urlsafe())
    assert page.request.post(base + "/api/auth/signup", data=credentials).ok
    login = page.request.post(base + "/api/auth/login", data=credentials).json()
    page.goto(base, wait_until="domcontentloaded")
    page.evaluate("data => {localStorage.setItem('token',data.token);localStorage.setItem('user',JSON.stringify(data.user))}", login)
    page.reload(wait_until="domcontentloaded")
    page.locator(".strip a").first.wait_for()
    page.wait_for_timeout(1800)
    page.screenshot(path=out / "storefront.png")
    page.get_by_role("link", name="Audio", exact=True).click()
    page.wait_for_url("**/dashboard/audio")
    page.locator(".product-grid a").first.wait_for()
    page.mouse.move(10, 10)
    page.wait_for_function("() => [...document.querySelectorAll('.product-grid img')].slice(0,4).every(img=>img.naturalWidth>0)")
    page.wait_for_timeout(900)
    page.screenshot(path=out / "audio.png")
    page.locator(".product-grid a").first.click()
    page.wait_for_url("**/product/*")
    page.wait_for_timeout(2400)
    page.screenshot(path=tmp / "item.png")
    page.goto(base + "/dashboard", wait_until="domcontentloaded")
    page.get_by_text("Why this pick?").first.wait_for()
    page.wait_for_timeout(900)
    page.screenshot(path=out / "dashboard.png")
    page.get_by_text("Why this pick?").first.click()
    page.get_by_text("Not interested").first.scroll_into_view_if_needed()
    page.wait_for_timeout(700)
    page.screenshot(path=tmp / "picks.png")
    prev = page.locator(".product-grid a").first.get_attribute("href")
    with page.expect_response("**/api/recommendations?limit=8"):
        page.get_by_text("Not interested").first.click()
    page.wait_for_timeout(500)
    assert prev not in page.locator(".product-grid").first.locator("a").evaluate_all("a=>a.map(x=>x.getAttribute('href'))")
    page.get_by_role("link", name="Computers", exact=True).click()
    page.wait_for_url("**/dashboard/computers")
    page.get_by_text("Picked for you in this section").wait_for()
    page.wait_for_timeout(1200)
    page.screenshot(path=out / "computers.png")
    page.get_by_label("Minimum rating").select_option("4")
    page.get_by_label("Maximum price").select_option("50")
    page.wait_for_timeout(1100)
    checks = page.get_by_role("checkbox")
    checks.nth(0).check()
    checks.nth(1).check()
    page.get_by_role("button", name="Compare (2/3)").click()
    page.wait_for_timeout(900)
    page.screenshot(path=tmp / "compare.png")
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
    page.get_by_role("link", name="Mobile", exact=True).click()
    page.get_by_text("Picked for you in this section").wait_for()
    page.wait_for_timeout(1800)
    page.screenshot(path=out / "mobile.png")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    browser.close()

frames = [out / "storefront.png", out / "audio.png", out / "dashboard.png", tmp / "picks.png", out / "computers.png", tmp / "compare.png"]
with (tmp / "frames.txt").open("w") as stream:
    for frame in frames:
        stream.write(f"file '{frame.resolve().as_posix()}'\nduration 3\n")
    stream.write(f"file '{frames[-1].resolve().as_posix()}'\n")
subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                "-i", str(tmp / "frames.txt"), "-r", "12", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(out / "walkthrough.mp4")], check=True)
