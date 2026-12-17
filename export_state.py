#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enzonic 登录状态导出脚本（本地运行）
- 打开可见浏览器，手动完成 Google / 邮箱登录
- 遍历所有标签页，检测登录表单消失或 Clerk 会话 Cookie
- 登录成功后保存完整 storage_state 到 state.json
"""

import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE_URL = "https://panel.enzonic.com"
LOGIN_URL = f"{BASE_URL}/auth/login"
STATE_FILE = "state.json"


def find_enzonic_page(context):
    """返回当前处于 Enzonic 域名下的活动页面"""
    pages = context.pages
    # 优先选非 google 且非空白的 Enzonic 页面
    for pg in reversed(pages):
        try:
            url = pg.url or ""
            if "panel.enzonic.com" in url:
                return pg
        except Exception:
            continue
    return pages[-1] if pages else None


def is_logged_in(context):
    """多信号判断是否登录成功"""
    pages = context.pages
    if not pages:
        return False, None, "无打开页面"

    # 1. 检查是否存在有效的 Enzonic 非登录页
    for pg in pages:
        try:
            url = (pg.url or "").lower()
            if "panel.enzonic.com" not in url:
                continue
            # 仍在认证/登录路径，跳过
            if any(p in url for p in ["/auth", "/sign-in", "/login", "clerk"]):
                continue

            # 检查页面是否仍显示登录表单
            try:
                login_form_visible = pg.locator(
                    "button:has-text('Continue with Google'), "
                    "button:has-text('Sign in with a passkey'), "
                    "input[placeholder*='email'], "
                    "input[name='identifier']"
                ).count() > 0
            except Exception:
                login_form_visible = False

            if not login_form_visible:
                return True, pg, f"已离开登录页且无登录表单: {pg.url}"
        except Exception:
            continue

    # 2. 检查 Clerk 会话 Cookie
    try:
        cookies = context.cookies()
        cookie_names = {c.get("name", "") for c in cookies}
        has_clerk_session = (
            "__session" in cookie_names
            or "__client_uat" in cookie_names
            or any("clerk" in n.lower() for n in cookie_names)
        )
        if has_clerk_session:
            # 确认至少有一个 Enzonic 页面不在 google 域
            enz_pages = [p for p in pages if "enzonic.com" in (p.url or "").lower()]
            if enz_pages:
                return True, enz_pages[-1], f"检测到 Clerk 会话 Cookie: {sorted(cookie_names)}"
    except Exception:
        pass

    return False, None, "等待页面跳转或表单消失"


def cleanup_oauth_pages(context, keep_page=None):
    """关闭 Google / OAuth 临时页面，保留 Enzonic 页面"""
    for pg in list(context.pages):
        if keep_page is not None and pg == keep_page:
            continue
        try:
            url = (pg.url or "").lower()
            if "google.com" in url or "accounts.google.com" in url or url == "about:blank":
                pg.close()
        except Exception:
            pass


def main():
    print("[*] 打开浏览器，请手动完成 Google 登录...")
    with sync_playwright() as p:
        # 优先使用本机 Chrome，降低 Google 风控概率
        try:
            browser = p.chromium.launch(
                channel="chrome",
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
            print("[i] 使用本机 Google Chrome")
        except Exception:
            browser = p.chromium.launch(
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
            print("[i] 使用 Playwright 内置 Chromium")

        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        page = context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)

        print("\n" + "=" * 62)
        print("请在浏览器中完成以下操作：")
        print("1. 点击 'Continue with Google'（或使用邮箱+密码）")
        print("2. 完成 Google 账号登录（含 2FA / 设备确认）")
        print("3. 等待跳转回 Enzonic 面板并加载完成")
        print("=" * 62 + "\n")

        deadline = time.time() + 180
        logged_in = False
        target_page = None
        reason = ""

        while time.time() < deadline:
            time.sleep(2)
            ok, pg, msg = is_logged_in(context)
            reason = msg
            if ok:
                logged_in = True
                target_page = pg
                break
            # 打印当前所有页面 URL，便于排查
            urls = [p.url for p in context.pages]
            print(f"[i] 当前页面: {urls[-1] if urls else '无'} | 状态: {msg}")

        if not logged_in:
            print(f"[✗] 未检测到登录成功（最后状态: {reason}）")
            print("    请确认浏览器中已经进入 Enzonic 面板后再关闭，并重新运行")
            browser.close()
            sys.exit(1)

        print(f"[✓] 检测到登录成功: {target_page.url}")
        cleanup_oauth_pages(context, keep_page=target_page)

        # 等待前端将 localStorage / Cookie 完全写入
        try:
            target_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        target_page.wait_for_timeout(6000)

        # 再确认一次并保存
        context.storage_state(path=STATE_FILE)

        size = Path(STATE_FILE).stat().st_size if Path(STATE_FILE).exists() else 0
        print(f"[✓] 登录状态已保存到 {STATE_FILE}（{size} 字节）")
        if size < 500:
            print("[!] 警告：state.json 体积偏小，可能登录态未完整写入，建议重新运行")

        browser.close()


if __name__ == "__main__":
    main()
