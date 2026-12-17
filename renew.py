#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enzonic 自动保活脚本
- 精确点击页面上的 Keep online 按钮，绝不误点 Start / Startup
- 保活后重新保存 storage_state 并调用 gh secret set 自动更新 ENZONIC_STATE_JSON
"""

import os
import sys
import re
import json
import asyncio
import subprocess
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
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
TARGET_URL = (os.environ.get("ENZONIC_SERVER_URL") or "https://panel.enzonic.com/server/9d802644").strip()
SCREENSHOT_DIR = "./screenshots"
LOCAL_STATE_FILE = "state.json"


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
        return r.status_code == 200
    except Exception:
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
        return r.status_code == 200 or send_tg_message(caption)
    except Exception:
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
        return False
    try:
        token = await asyncio.to_thread(
            solve_turnstile_sync,
            page,
            api_key=peak_key,
            sitekey=sitekey,
            proxy=os.environ.get("NODE_LINK"),
            timeout=120.0,
        )
        if token:
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] Peak 解算异常: {e}")
    return False


async def handle_turnstile_local(page):
    if not HAS_DEFLARE:
        return False
    try:
        success = await Solver.expectAndBypass(
            page, backend="patchright", wait_seconds=5, max_attempts=6
        )
        if success:
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] deflare 异常: {e}")
    return False


# ==================== 保活核心 ====================

async def is_login_expired(page):
    url = (page.url or "").lower()
    if any(k in url for k in ["/auth", "/sign-in", "/login"]):
        return True
    try:
        cnt = await page.locator("text=Sign in to Enzonic").count()
        return cnt > 0
    except Exception:
        return False


def extract_base_server_url(url):
    m = re.search(r"(https://panel\.enzonic\.com/server/[0-9a-zA-Z]+)", url or "")
    return m.group(1) if m else None


async def find_keep_online_button(page):
    """
    精确查找 Keep online 按钮：
    1. 优先 get_by_role button 精确文本
    2. 再回退到 locator 包含 Keep online 文本的可点击元素
    """
    exact_pat = re.compile(r"^\s*keep\s*online\s*$", re.I)

    # 方式1: role=button 精确匹配
    try:
        btn = page.get_by_role("button", name=exact_pat).first
        if await btn.count() > 0 and await btn.is_visible():
            return btn
    except Exception:
        pass

    # 方式2: button / a / [role=button] 且文本严格只含 Keep online
    try:
        loc = page.locator("button, a, [role='button']").filter(has_text=exact_pat).first
        if await loc.count() > 0 and await loc.is_visible():
            return loc
    except Exception:
        pass

    return None


async def click_keep_online(page):
    """查找并点击 Keep online；如不在概览页则先切到 Overview / 基础 server 页"""
    btn = await find_keep_online_button(page)

    if btn is None:
        print("[i] 当前页未直接找到 Keep online，尝试切换到 Overview / 服务器基础页...")
        # 1. 尝试点击左侧 Overview 链接
        try:
            ov = page.locator("a:has-text('Overview'), button:has-text('Overview'), [href*='/overview']").first
            if await ov.count() > 0 and await ov.is_visible():
                print("    -> 点击侧边栏 Overview")
                await ov.click(force=True)
                await page.wait_for_timeout(5000)
        except Exception:
            pass

        btn = await find_keep_online_button(page)

    if btn is None:
        # 2. 尝试直接导航到 /server/<id>
        base_url = extract_base_server_url(TARGET_URL) or extract_base_server_url(page.url)
        if base_url:
            print(f"    -> 直接导航到服务器基础页: {base_url}")
            try:
                await page.goto(base_url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            try:
                await page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            await page.wait_for_timeout(6000)
            btn = await find_keep_online_button(page)

    if btn is None:
        print("[!] 仍未找到 Keep online 按钮，请查看 before.png")
        return False, "未找到 Keep online 按钮"

    try:
        await btn.scroll_into_view_if_needed()
        await page.wait_for_timeout(800)
        print("    👆 找到 Keep online 按钮，点击...")
        await btn.click(force=True)
        await page.wait_for_timeout(5000)

        # 处理可能的 Turnstile 或确认弹窗
        await safe_handle_turnstile(page)
        confirm = page.locator(
            "[role='dialog'] button:has-text('Confirm'), "
            "[role='dialog'] button:has-text('Continue'), "
            "[role='dialog'] button:has-text('Yes'), "
            "[role='dialog'] button:has-text('OK')"
        )
        if await confirm.count() > 0 and await confirm.first.is_visible():
            print("    [*] 检测到确认弹窗，点击确认...")
            await confirm.first.click(force=True)
            await page.wait_for_timeout(4000)

        # 再次检查：通常点击后按钮消失或 disabled / 提示刷新
        await page.wait_for_timeout(3000)
        still = await find_keep_online_button(page)
        if still is None:
            print("[✓] Keep online 按钮已消失，保活点击成功")
            return True, "Keep online 已点击且按钮消失"
        else:
            # 检查按钮是否 disabled
            try:
                disabled = await still.is_disabled()
                if disabled:
                    print("[✓] Keep online 按钮已变为禁用状态，保活成功")
                    return True, "Keep online 已点击且按钮禁用"
            except Exception:
                pass
            print("[i] Keep online 按钮仍在，请通过 after.png 确认是否已刷新为 7 天倒计时")
            return True, "已点击 Keep online，但按钮仍可见，请结合截图确认"
    except Exception as e:
        print(f"[!] 点击 Keep online 异常: {e}")
        return False, f"点击异常: {e}"


def compact_state(state):
    compact = {"cookies": [], "origins": []}
    for c in state.get("cookies", []):
        domain = (c.get("domain") or "").lower()
        name = (c.get("name") or "").lower()
        if "enzonic.com" in domain or name.startswith(("__client", "__session", "clerk")):
            compact["cookies"].append(c)
    for o in state.get("origins", []):
        origin = (o.get("origin") or "").lower()
        if "enzonic.com" in origin:
            compact["origins"].append(o)
    return compact


def update_github_secret_from_state(state_dict):
    """调用 gh secret set 自动更新 ENZONIC_STATE_JSON"""
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat:
        return False, "未配置 GH_PAT，无法自动更新 Secret"

    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if not repo:
        return False, "缺少 GITHUB_REPOSITORY 环境变量"

    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as tf:
            json.dump(state_dict, tf, ensure_ascii=False, indent=2)
            temp_path = tf.name

        env = os.environ.copy()
        env["GH_TOKEN"] = pat

        # 使用 stdin 重定向，避免命令行参数长度限制
        with open(temp_path, "rb") as f:
            result = subprocess.run(
                ["gh", "secret", "set", "ENZONIC_STATE_JSON", "--repo", repo],
                stdin=f,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )

        try:
            os.unlink(temp_path)
        except Exception:
            pass

        if result.returncode == 0:
            return True, "ENZONIC_STATE_JSON 已自动更新"
        err = (result.stderr or result.stdout or "").strip()
        return False, f"gh secret set 失败: {err}"
    except Exception as e:
        return False, f"更新 Secret 异常: {e}"


# ==================== 主流程 ====================

async def main_async():
    state_json = (os.environ.get("ENZONIC_STATE_JSON") or "").strip()
    if not state_json and os.path.exists(LOCAL_STATE_FILE):
        print(f"[i] 读取本地 {LOCAL_STATE_FILE}")
        state_json = Path(LOCAL_STATE_FILE).read_text(encoding="utf-8").strip()

    if not state_json:
        print("[✗] 未提供 ENZONIC_STATE_JSON，且本地无 state.json")
        sys.exit(1)

    try:
        state = json.loads(state_json)
    except Exception as e:
        print(f"[✗] state JSON 解析失败: {e}")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")
    print(f"[*] 目标 URL: {TARGET_URL}")

    async with async_playwright() as p:
        browser = None
        try:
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

            print(f"[*] 访问目标页面...")
            try:
                await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                print(f"[!] 导航异常: {e}")

            try:
                await page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            await page.wait_for_timeout(6000)
            await page.screenshot(path=f"{SCREENSHOT_DIR}/before.png", full_page=True)

            if await is_login_expired(page):
                msg = (
                    f"⚠️ <b>Enzonic 登录态已失效</b> ({now_str()})\n\n"
                    "请在本地重新运行 <code>export_state.py</code>，"
                    "并把新 <code>state.json</code> 更新到 Secret <code>ENZONIC_STATE_JSON</code>。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)

            await safe_handle_turnstile(page)

            clicked, detail = await click_keep_online(page)

            await page.wait_for_timeout(4000)
            after_pic = f"{SCREENSHOT_DIR}/after.png"
            await page.screenshot(path=after_pic, full_page=True)

            # 保活后刷新保存 storage_state，并自动更新 Secret
            secret_msg = "未更新 Secret"
            if clicked:
                try:
                    raw_new_state = await context.storage_state()
                    compact_new = compact_state(raw_new_state)

                    # 本地也写一份（方便查看）
                    with open(LOCAL_STATE_FILE, "w", encoding="utf-8") as f:
                        json.dump(compact_new, f, ensure_ascii=False, indent=2)

                    ok_sec, secret_msg = update_github_secret_from_state(compact_new)
                    print(f"[i] Secret 自动更新: {secret_msg}")
                except Exception as e:
                    secret_msg = f"保存/更新状态异常: {e}"
                    print(f"[!] {secret_msg}")

            status_line = f"✅ 保活已执行: {detail}" if clicked else f"❌ 保活失败: {detail}"
            title = f"Enzonic 保活报告 ({now_str()})"
            content = f"<b>{title}</b>\n\n{status_line}\n{secret_msg}"

            print("\n" + title)
            print(status_line)
            print(secret_msg)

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
