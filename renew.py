#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os, sys, re, json, asyncio, traceback
from datetime import datetime
import requests

try:
    from patchright.async_api import async_playwright
except ImportError:
    from playwright.async_api import async_playwright

try:
    from patchright_turnstile import solve_turnstile_sync
    HAS_SOLVER = True
except ImportError:
    HAS_SOLVER = False

try:
    from deflare import Solver
    HAS_DEFLARE = True
except ImportError:
    HAS_DEFLARE = False

BASE_URL = "https://panel.enzonic.com"
TARGET_URL = os.environ.get("ENZONIC_SERVER_URL", "https://panel.enzonic.com/server/9d802644/bot")
SCREENSHOT_DIR = "./screenshots"

def now_str():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")

def clean_and_ensure_dir(path):
    if os.path.exists(path):
        for f in os.listdir(path):
            if os.path.isfile(os.path.join(path, f)):
                try: os.unlink(os.path.join(path, f))
                except: pass
    else: os.makedirs(path)

def send_tg_message(text):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=30)
        return r.status_code == 200
    except Exception: return False

def send_tg_photo(path, caption=""):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    if not os.path.exists(path): return send_tg_message(caption)
    try:
        with open(path, "rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
                              data={"chat_id": chat, "caption": caption[:1024], "parse_mode": "HTML"},
                              files={"photo": f}, timeout=30)
        return r.status_code == 200 or send_tg_message(caption)
    except Exception: return send_tg_message(caption)

# ==================== Turnstile ====================
async def safe_handle_turnstile(page):
    if HAS_DEFLARE:
        try:
            if not await Solver.is_challenge_present(page, backend="patchright"):
                return False
        except Exception: pass
    if await handle_turnstile_by_solver(page): return True
    return await handle_turnstile_local(page)

async def handle_turnstile_by_solver(page):
    key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not key: return False
    sitekey = None
    try:
        el = page.locator("[data-sitekey]").first
        if await el.count() > 0: sitekey = await el.get_attribute("data-sitekey")
    except Exception: pass
    if not sitekey:
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                m = re.search(r"sitekey=([^&]+)", frame.url)
                if m: sitekey = m.group(1); break
    if not sitekey: return False
    try:
        token = await asyncio.to_thread(solve_turnstile_sync, page, api_key=key,
                                        sitekey=sitekey, proxy=os.environ.get("NODE_LINK"), timeout=120.0)
        if token:
            await page.wait_for_timeout(3000)
            return True
    except Exception as e: print(f"[!] Peak 解算异常: {e}")
    return False

async def handle_turnstile_local(page):
    if not HAS_DEFLARE: return False
    try:
        success = await Solver.expectAndBypass(page, backend="patchright", wait_seconds=5, max_attempts=6)
        if success:
            await page.wait_for_timeout(3000)
            return True
    except Exception as e: print(f"[!] deflare 异常: {e}")
    return False

# ==================== 保活 ====================
async def click_keep_online(page):
    pat = re.compile(r"keep\s*online|保活|保持在线|check\s*in|签到|续期", re.I)
    exclude = re.compile(r"delete|删除|stop|停止|restart|重启", re.I)
    candidates = page.locator("button, a, [role='button'], input[type='submit']")
    count = await candidates.count()
    print(f"[*] 页面共发现 {count} 个可点击元素")
    for i in range(count):
        btn = candidates.nth(i)
        try:
            if not await btn.is_visible(): continue
            txt = (await btn.inner_text()).strip()
            if pat.search(txt) and not exclude.search(txt):
                print(f"    👆 发现保活按钮: [{txt}]，点击...")
                await btn.click(force=True)
                await page.wait_for_timeout(3000)
                await safe_handle_turnstile(page)
                await page.wait_for_timeout(3000)
                return True
        except Exception: continue
    return False

async def main_async():
    state_json = os.environ.get("ENZONIC_STATE_JSON", "").strip()
    if not state_json:
        print("[✗] 未设置 ENZONIC_STATE_JSON")
        sys.exit(1)
    try:
        state = json.loads(state_json)
    except Exception as e:
        print(f"[✗] ENZONIC_STATE_JSON 解析失败: {e}")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = await browser.new_context(viewport={"width": 1366, "height": 900},
                                            locale="en-US", storage_state=state)
        page = await context.new_page()

        print(f"[*] 访问目标页面: {TARGET_URL}")
        try:
            await page.goto(TARGET_URL, wait_until="commit", timeout=45000)
        except Exception as e: print(f"[!] 导航异常: {e}")

        await page.wait_for_timeout(6000)
        await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

        if "/auth" in page.url or "/sign-in" in page.url:
            msg = f"⚠️ <b>Enzonic 登录态已失效</b> ({now_str()})\n\n请重新运行 <code>export_state.py</code> 并更新 Secret。"
            print(msg); send_tg_message(msg); sys.exit(1)

        await safe_handle_turnstile(page)
        clicked = await click_keep_online(page)

        await page.wait_for_timeout(5000)
        after_pic = f"{SCREENSHOT_DIR}/after.png"
        await page.screenshot(path=after_pic, full_page=True)

        status = "✅ 保活操作已执行" if clicked else "⚠️ 未找到 Keep online 按钮，请检查 after.png"
        content = f"<b>Enzonic 保活报告 ({now_str()})</b>\n\n{status}"
        print(f"\n{content}")
        if os.path.exists(after_pic): send_tg_photo(after_pic, content)
        else: send_tg_message(content)
        if not clicked: sys.exit(1)
        await browser.close()

if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except Exception as e:
        print(f"[✗] 启动失败: {e}")
        traceback.print_exc()
        sys.exit(1)
