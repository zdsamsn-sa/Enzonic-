#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enzonic 自动保活 / 续期脚本
- 支持从 ENZONIC_STATE_JSON 或本地 state.json 加载 Clerk 登录状态
- 自动检测登录失效、Turnstile、确认弹窗
- 查找并点击 Keep online / Renew / Extend / Start 等保活按钮
"""

import os
import sys
import re
import json
import asyncio
import traceback
from datetime import datetime
import requests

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
TARGET_URL = os.environ.get(
    "ENZONIC_SERVER_URL",
    "https://panel.enzonic.com/server/9d802644/bot"
).strip()
SCREENSHOT_DIR = "./screenshots"
STATE_FILE = "state.json"


def now_str():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def clean_and_ensure_dir(path):
    if os.path.exists(path):
        for f in os.listdir(path):
            fp = os.path.join(path, f)
            if os.path.isfile(fp):
                try:
                    os.unlink(fp)
                except Exception:
                    pass
    else:
        os.makedirs(path)


def send_tg_message(text):
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TG_CHAT_ID") or "").strip()
    if not token or not chat:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text, "parse_mode": "HTML"},
            timeout=30,
        )
        if r.status_code == 200:
            print("[✓] TG 文本推送成功")
            return True
        print(f"[!] TG 文本失败: HTTP {r.status_code}")
    except Exception as e:
        print(f"[!] TG 文本异常: {e}")
    return False


def send_tg_photo(path, caption=""):
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TG_CHAT_ID") or "").strip()
    if not token or not chat:
        return False
    if not os.path.exists(path):
        return send_tg_message(caption)
    try:
        with open(path, "rb") as f:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data={"chat_id": chat, "caption": caption[:1024], "parse_mode": "HTML"},
                files={"photo": f},
                timeout=30,
            )
        if r.status_code == 200:
            print("[✓] TG 截图推送成功")
            return True
        return send_tg_message(caption)
    except Exception as e:
        print(f"[!] TG 截图异常: {e}")
        return send_tg_message(caption)


# ==================== Turnstile ====================

async def safe_handle_turnstile(page):
    if HAS_DEFLARE:
        try:
            present = await Solver.is_challenge_present(page, backend="patchright")
            if not present:
                return False
        except Exception:
            pass
    if await handle_turnstile_by_solver(page):
        return True
    return await handle_turnstile_local(page)


async def handle_turnstile_by_solver(page):
    peak_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not peak_key:
        return False
    sitekey = None
    try:
        el = page.locator("[data-sitekey]").first
        if await el.count() > 0:
            sitekey = await el.get_attribute("data-sitekey")
    except Exception:
        pass
    if not sitekey:
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                m = re.search(r"sitekey=([^&]+)", frame.url)
                if m:
                    sitekey = m.group(1)
                    break
    if not sitekey:
        print("[!] 未检测到 Turnstile sitekey，跳过外部解算")
        return False
    try:
        print(f"[*] 发现 sitekey={sitekey}，调用 Peak 解算...")
        token = await asyncio.to_thread(
            solve_turnstile_sync,
            page,
            api_key=peak_key,
            sitekey=sitekey,
            proxy=os.environ.get("NODE_LINK"),
            timeout=120.0,
        )
        if token:
            print("[✓] Peak Token 注入成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] Peak 解算异常: {e}")
    return False


async def handle_turnstile_local(page):
    if not HAS_DEFLARE:
        return False
    try:
        print("[*] deflare 本地尝试绕过 Turnstile...")
        success = await Solver.expectAndBypass(
            page, backend="patchright", wait_seconds=5, max_attempts=6
        )
        if success:
            print("[✓] deflare 本地绕过成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] deflare 异常: {e}")
    return False


# ==================== 保活逻辑 ====================

async def is_login_expired(page):
    """判断当前页面是否仍停留在登录页"""
    url = (page.url or "").lower()
    if any(k in url for k in ["/auth", "/sign-in", "/login"]):
        return True
    try:
        cnt = await page.locator(
            "button:has-text('Continue with Google'), "
            "button:has-text('Sign in with a passkey'), "
            "input[name='identifier']"
        ).count()
        return cnt > 0
    except Exception:
        return False


async def click_keep_online(page):
    """查找并点击保活 / 续期 / 启动按钮"""
    action_pat = re.compile(
        r"keep\s*online|保活|保持在线|check[\s-]*in|签到|续期|延长|延長|续订|"
        r"renew|extend|maintain|resume|start\s*(bot|server)?|启动|恢复",
        re.I,
    )
    exclude_pat = re.compile(
        r"delete|remove|stop|shutdown|terminate|kill|restart|reboot|"
        r"log\s*out|sign\s*out|删除|停止|关机|重启|退出",
        re.I,
    )

    candidates = page.locator("button, a, [role='button'], input[type='submit']")
    count = await candidates.count()
    print(f"[*] 页面共发现 {count} 个可点击元素")

    clicked_texts = []
    for i in range(count):
        btn = candidates.nth(i)
        try:
            if not await btn.is_visible():
                continue
            txt = ((await btn.inner_text()) or "").strip()
            if not txt:
                continue
            if action_pat.search(txt) and not exclude_pat.search(txt):
                print(f"    👆 发现可操作按钮: [{txt}]，点击...")
                await btn.click(force=True)
                await page.wait_for_timeout(3000)
                clicked_texts.append(txt)

                # 处理可能出现的 Turnstile
                await safe_handle_turnstile(page)

                # 处理二次确认弹窗
                confirm = page.locator(
                    "[role='dialog'] button:has-text('Confirm'), "
                    "[role='dialog'] button:has-text('Continue'), "
                    "[role='dialog'] button:has-text('Yes'), "
                    "[role='dialog'] button:has-text('OK'), "
                    "[role='dialog'] button:has-text('确认'), "
                    "[role='dialog'] button:has-text('确定'), "
                    "button:has-text('Confirm')"
                )
                if await confirm.count() > 0 and await confirm.first.is_visible():
                    print("    [*] 检测到确认弹窗，点击确认...")
                    await confirm.first.click(force=True)
                    await page.wait_for_timeout(3000)
                    await safe_handle_turnstile(page)

                await page.wait_for_timeout(2000)
        except Exception as e:
            print(f"    [!] 元素 {i} 处理异常: {e}")

    return clicked_texts


# ==================== 主流程 ====================

async def main_async():
    state_json = (os.environ.get("ENZONIC_STATE_JSON") or "").strip()

    # 本地测试回退：读取同目录 state.json
    if not state_json and os.path.exists(STATE_FILE):
        print(f"[i] 未设置 ENZONIC_STATE_JSON，读取本地 {STATE_FILE}")
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state_json = f.read().strip()

    if not state_json:
        print("[✗] 未找到登录状态。请先在本地运行 export_state.py 生成 state.json")
        sys.exit(1)

    try:
        state = json.loads(state_json)
    except Exception as e:
        print(f"[✗] ENZONIC_STATE_JSON 解析失败: {e}")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")
    print(f"[*] 目标 URL: {TARGET_URL}")

    async with async_playwright() as p:
        browser = None
        try:
            # Windows 本地有桌面 -> 有头；Actions 中由 xvfb-run 提供 DISPLAY -> 有头；否则无头
            has_display = bool(os.environ.get("DISPLAY")) or (sys.platform == "win32")
            use_headless = not has_display
            print(f"[*] 启动浏览器 (headless={use_headless})...")

            browser = await p.chromium.launch(
                headless=use_headless,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                storage_state=state,
            )
            page = await context.new_page()

            print(f"[*] 访问目标页面: {TARGET_URL}")
            try:
                await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                print(f"[!] 导航异常（继续尝试）: {e}")

            # 等待 SPA 渲染完成
            await page.wait_for_timeout(8000)
            await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

            # 检查登录态是否失效
            if await is_login_expired(page):
                msg = (
                    f"⚠️ <b>Enzonic 登录态已失效</b> ({now_str()})\n\n"
                    "请在本地重新运行 <code>python export_state.py</code> 完成登录，"
                    "并将新的 <code>state.json</code> 更新到 Secret <code>ENZONIC_STATE_JSON</code>。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)

            await safe_handle_turnstile(page)

            clicked = await click_keep_online(page)

            await page.wait_for_timeout(5000)
            after_pic = f"{SCREENSHOT_DIR}/after.png"
            await page.screenshot(path=after_pic, full_page=True)

            if clicked:
                status = f"✅ 保活操作已执行: {', '.join(clicked)}"
            else:
                status = "⚠️ 未找到 Keep online / Renew / Start 按钮，请查看截图确认页面状态"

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
            sys.exit(1)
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
