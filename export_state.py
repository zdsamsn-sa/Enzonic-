#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Enzonic 登录状态导出脚本（修复版）
- 仅当 __client_uat 的值为正数时，才判定为已登录
- 增加实时日志，清晰展示当前页面和 Cookie 状态
"""

import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE_URL = "https://panel.enzonic.com"
LOGIN_URL = f"{BASE_URL}/auth/login"
DASH_URL = f"{BASE_URL}/dashboard"  # 登录后通常会跳转到的路径之一
STATE_FILE = "state.json"


def get_client_uat(context):
    """返回 __client_uat 的值（字符串），不存在则返回 None"""
    for c in context.cookies():
        if c.get("name") == "__client_uat":
            return str(c.get("value", ""))
    return None


def is_logged_in(context):
    """
    核心判定逻辑：
    1. 仅当 __client_uat 存在且值 > 0 时，才认为已登录
    2. 同时检查当前页面是否已离开登录路径（双重确认）
    """
    uat = get_client_uat(context)
    if uat is None:
        return False, None, "__client_uat Cookie 不存在"

    try:
        uat_val = int(uat)
    except ValueError:
        return False, None, f"__client_uat 值异常: {uat}"

    if uat_val <= 0:
        # __client_uat=0 是明确的未登录标志
        return False, None, f"__client_uat={uat}（未登录）"

    # uat > 0，说明 Cookie 层面已登录
    # 进一步确认页面是否已离开登录页
    pages = context.pages
    if not pages:
        return False, None, "无打开的页面"

    for pg in pages:
        url = (pg.url or "").lower()
        if "panel.enzonic.com" not in url:
            continue
        # 如果仍在登录路径，不判成功
        if any(k in url for k in ["/auth", "/sign-in", "/login"]):
            continue
        return True, pg, f"__client_uat={uat_val}（已登录），当前页: {pg.url}"

    # Cookie 已登录但页面还在登录路径，返回一个中间状态
    enz_pages = [p for p in pages if "panel.enzonic.com" in (p.url or "").lower()]
    if enz_pages:
        return True, enz_pages[-1], f"__client_uat={uat_val}（Cookie已登录），但页面仍在: {enz_pages[-1].url}"
    return False, None, f"__client_uat={uat_val}，但无Enzonic页面"


def main():
    print("[*] 打开浏览器，请手动完成 Google / 邮箱登录...")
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

        print("\n" + "=" * 62)
        print("请在浏览器中完成登录：")
        print("1. 点击 'Continue with Google' 或输入邮箱+密码")
        print("2. 完成 2FA / 设备确认（如有）")
        print("3. 等待页面自动跳转回 Enzonic 面板")
        print("=" * 62 + "\n")

        deadline = time.time() + 180
        logged_in = False
        target_page = None
        reason = ""

        while time.time() < deadline:
            time.sleep(2)
            ok, pg, msg = is_logged_in(context)
            reason = msg
            urls = [p.url for p in context.pages]
            print(f"[i] 当前页: {urls[-1] if urls else '无'} | {msg}")
            if ok:
                logged_in = True
                target_page = pg
                break

        if not logged_in:
            print(f"[✗] 未检测到登录成功（{reason}）")
            browser.close()
            sys.exit(1)

        print(f"[✓] 登录成功: {target_page.url}")

        # 确保页面已完全加载
        try:
            target_page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        target_page.wait_for_timeout(5000)

        # 保存状态
        context.storage_state(path=STATE_FILE)
        size = Path(STATE_FILE).stat().st_size if Path(STATE_FILE).exists() else 0
        print(f"[✓] 状态已保存到 {STATE_FILE}（{size} 字节）")
        if size < 500:
            print("[!] 文件偏小，可能未抓全，建议重试")

        browser.close()


if __name__ == "__main__":
    main()
