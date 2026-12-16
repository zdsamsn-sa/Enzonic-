#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enzonic 免费实例自动保活脚本
- 访问面板，点击 "Keep online" 按钮，维持在线状态
- 集成 Patchright + Xvfb + Deflare/Peak 双方案处理 Turnstile
"""

import os, sys, re, json, subprocess, asyncio, traceback
from datetime import datetime
import requests

print(f"[*] Enzonic 保活脚本启动，时间: {datetime.now()}")

try:
    from patchright.async_api import async_playwright
    DRIVER_NAME = "Patchright (Async)"
except ImportError:
    from playwright.async_api import async_playwright
    DRIVER_NAME = "Playwright (Async)"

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
PROFILE_DIR = "./enzonic_profile"

def now_str():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")

def clean_and_ensure_dir(path):
    if os.path.exists(path):
        for f in os.listdir(path):
            fp = os.path.join(path, f)
            if os.path.isfile(fp):
                try: os.unlink(fp)
                except: pass
    else: os.makedirs(path)

def send_tg_message(text):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=30)
        if r.status_code == 200: return True
    except Exception: pass
    return False

def send_tg_photo(path, caption=""):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    if not os.path.exists(path): return send_tg_message(caption)
    try:
        with open(path, "rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
                              data={"chat_id": chat, "caption": caption[:1024], "parse_mode": "HTML"},
                              files={"photo": f}, timeout=30)
        if r.status_code == 200: return True
        return send_tg_message(caption)
    except Exception: return send_tg_message(caption)

# ==================== Turnstile 处理 ====================
async def safe_handle_turnstile(page):
    if HAS_DEFLARE:
        try:
            present = await Solver.is_challenge_present(page, backend="patchright")
            if not present: return False
        except Exception: pass
    return await handle_turnstile(page)

async def handle_turnstile(page):
    if await handle_turnstile_by_solver(page): return True
    return await handle_turnstile_local(page)

async def handle_turnstile_by_solver(page):
    peak_api_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not peak_api_key: return False
    sitekey = None
    try:
        el = page.locator("[data-sitekey]").first
        if await el.count() > 0: sitekey = await el.get_attribute("data-sitekey")
    except Exception: pass
    if not sitekey:
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                m = re.search(r"sitekey=([^&]+)", frame.url)
                if m: sitekey = m.group(1)
                break
    if not sitekey: return False
    try:
        print(f"[*] 发现 sitekey={sitekey}，调用 Peak 解算...")
        token = await asyncio.to_thread(
            solve_turnstile_sync, page, api_key=peak_api_key,
            sitekey=sitekey, proxy=os.environ.get("NODE_LINK"), timeout=120.0
        )
        if token:
            print("[✓] Peak Token 注入成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e: print(f"[!] Peak 解算异常: {e}")
    return False

async def handle_turnstile_local(page):
    if not HAS_DEFLARE: return False
    try:
        print("[*] deflare 本地尝试绕过 Turnstile...")
        success = await Solver.expectAndBypass(page, backend="patchright", wait_seconds=5, max_attempts=6)
        if success:
            print("[✓] deflare 本地绕过成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e: print(f"[!] deflare 异常: {e}")
    return False

# ==================== 保活逻辑 ====================
async def click_keep_online(page):
    """查找并点击 Keep online 按钮"""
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
        except Exception as e:
            continue
    return False

async def main_async():
    cookie = os.environ.get("ENZONIC_COOKIE", "").strip()
    if not cookie:
        print("[✗] 未设置 ENZONIC_COOKIE 环境变量")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")

    async with async_playwright() as p:
        browser = None
        try:
            print("[*] 启动浏览器...")
            if os.environ.get("DISPLAY"):
                browser = await p.chromium.launch_persistent_context(
                    user_data_dir=PROFILE_DIR, headless=False, no_viewport=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                )
                ctx = browser
            else:
                browser = await p.chromium.launch(
                    headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                ctx = await browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-US")

            # 注入登录 Cookie（格式: key1=val1; key2=val2）
            cookies = []
            for pair in cookie.split(";"):
                if "=" in pair:
                    k, v = pair.strip().split("=", 1)
                    cookies.append({
                        "name": k.strip(), "value": v.strip(),
                        "domain": ".enzonic.com", "path": "/",
                        "secure": True, "httpOnly": True, "sameSite": "Lax"
                    })
            if cookies:
                await ctx.add_cookies(cookies)
                print(f"[✓] 已注入 {len(cookies)} 个 Cookie")

            page = ctx.pages[0] if ctx.pages else await ctx.new_page()

            print(f"[*] 访问目标页面: {TARGET_URL}")
            try:
                await page.goto(TARGET_URL, wait_until="commit", timeout=45000)
            except Exception as e:
                print(f"[!] 导航异常: {e}")
            await page.wait_for_timeout(6000)
            await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

            await safe_handle_turnstile(page)

            clicked = await click_keep_online(page)

            await page.wait_for_timeout(5000)
            after_pic = f"{SCREENSHOT_DIR}/after.png"
            await page.screenshot(path=after_pic, full_page=True)

            if clicked:
                status = "✅ 保活操作已执行"
            else:
                status = "⚠️ 未找到 Keep online 按钮，可能需要手动检查页面"

            title = f"Enzonic 保活报告 ({now_str()})"
            content = f"<b>{title}</b>\n\n{status}"
            print(f"\n{title}\n{status}")

            if os.path.exists(after_pic):
                send_tg_photo(after_pic, content)
            else:
                send_tg_message(content)

            if not clicked:
                sys.exit(1)

        except Exception as global_e:
            print(f"[✗] 全局异常: {global_e}")
            traceback.print_exc()
        finally:
            if browser:
                await browser.close()
                print("[*] 浏览器已释放")

if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except Exception as e:
        print(f"[✗] 启动失败: {e}")
        traceback.print_exc()
        sys.exit(1)
