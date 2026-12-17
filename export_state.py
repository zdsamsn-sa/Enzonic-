#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enzonic 登录状态导出脚本（本地运行）
- 严格校验：必须离开登录页 + __client_uat > 0 + 进入 /server/ 面板
- 自动清理无关 Google Cookie，压缩保存 state.json
"""

import sys
import time
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE_URL = "https://panel.enzonic.com"
LOGIN_URL = f"{BASE_URL}/auth/login"
TARGET_SERVER_URL = "https://panel.enzonic.com/server/9d802644"
STATE_FILE = "state.json"


def get_cookie(context, name):
    for c in context.cookies():
        if c.get("name") == name:
            return str(c.get("value", ""))
    return None


def is_really_logged_in(context, page):
    url = (page.url or "").lower()

    # 1. 必须还在 enzonic 域名，且不能在登录/认证路径
    if "panel.enzonic.com" not in url:
        return False, f"当前不在 Enzonic 域名: {url}"
    if any(k in url for k in ["/auth", "/sign-in", "/login", "clerk"]):
        return False, f"仍在登录路径: {url}"

    # 2. __client_uat 必须为正数（0 表示未登录）
    uat = get_cookie(context, "__client_uat")
    if uat is None:
        return False, "__client_uat 不存在"
    try:
        uat_val = int(uat)
    except Exception:
        return False, f"__client_uat 非数字: {uat}"
    if uat_val <= 0:
        return False, f"__client_uat={uat_val}（未登录）"

    # 3. 必须存在 Clerk 的 __client Cookie
    client_cookie = get_cookie(context, "__client")
    if not client_cookie:
        return False, "__client Cookie 不存在"

    # 4. 页面不应再出现登录标题
    try:
        if page.locator("text=Sign in to Enzonic").count() > 0:
            return False, "页面仍显示登录标题"
    except Exception:
        pass

    return True, f"已登录 (__client_uat={uat_val}, url={page.url})"


def compact_storage_state(state):
    """只保留 enzonic 相关的 cookies 和 origins，控制大小并去掉 Google 临时 Cookie"""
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


def main():
    print("[*] 打开浏览器，请手动完成 Google 或邮箱登录...")
    with sync_playwright() as p:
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

        print("\n" + "=" * 64)
        print("请在浏览器中完整完成登录：")
        print("1. 点击 Continue with Google 或输入邮箱/用户名")
        print("2. 完成 Google 选择账号 / 密码 / 2FA")
        print("3. 等待浏览器跳转回 Enzonic 面板，并看到服务器页面")
        print("=" * 64 + "\n")

        deadline = time.time() + 240
        ok = False
        last_msg = ""

        while time.time() < deadline:
            time.sleep(2)
            # 取最后一个 Enzonic 页面
            enz_pages = [pg for pg in context.pages if "panel.enzonic.com" in (pg.url or "")]
            check_page = enz_pages[-1] if enz_pages else page
            ok, last_msg = is_really_logged_in(context, check_page)
            print(f"[i] 当前页: {check_page.url} | {last_msg}")
            if ok:
                break

        if not ok:
            print(f"[✗] 未检测到真正登录成功: {last_msg}")
            browser.close()
            sys.exit(1)

        # 登录成功后，主动进入服务器面板确保 localStorage / Clerk 状态完整写入
        print(f"[*] 登录确认成功，进入服务器页面: {TARGET_SERVER_URL}")
        try:
            check_page.goto(TARGET_SERVER_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"[!] 进入服务器页异常: {e}")

        try:
            check_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        check_page.wait_for_timeout(6000)

        # 再次校验
        ok2, msg2 = is_really_logged_in(context, check_page)
        if not ok2:
            print(f"[✗] 进入服务器页后校验失败: {msg2}")
            browser.close()
            sys.exit(1)

        # 确认页面能加载出 Overview / Keep online 相关元素
        try:
            body_text = check_page.inner_text("body")
            if "Keep online" not in body_text and "Stays online for" not in body_text:
                print("[!] 提示：当前页面未直接看到 Keep online 文案，请确认服务器页面已加载")
        except Exception:
            pass

        raw_state = context.storage_state()
        compact = compact_storage_state(raw_state)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(compact, f, ensure_ascii=False, indent=2)

        size = Path(STATE_FILE).stat().st_size
        print(f"[✓] 状态已保存到 {STATE_FILE}（{size} 字节）")
        print(f"[i] 保存的 Cookie 数量: {len(compact['cookies'])}, localStorage origins: {len(compact['origins'])}")
        if size < 500:
            print("[!] 文件过小，可能状态不完整，请重试")

        browser.close()


if __name__ == "__main__":
    main()
