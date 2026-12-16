#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys, time, json
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE_URL = "https://panel.enzonic.com"
LOGIN_URL = f"{BASE_URL}/auth/login"
STATE_FILE = "state.json"

def main():
    print("[*] 打开浏览器，请手动完成 Google 登录...")
    with sync_playwright() as p:
        # 使用本机 Chrome，降低 Google 风控概率
        try:
            browser = p.chromium.launch(channel="chrome", headless=False, args=["--disable-blink-features=AutomationControlled"])
        except Exception:
            browser = p.chromium.launch(headless=False, args=["--disable-blink-features=AutomationControlled"])

        context = browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-US")
        page = context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)

        print("\n" + "="*60)
        print("1. 点击 'Continue with Google'")
        print("2. 完成 Google 账号登录（含 2FA）")
        print("3. 登录成功后，浏览器会跳转回 Enzonic 面板")
        print("="*60 + "\n")

        deadline = time.time() + 180
        logged_in = False
        while time.time() < deadline:
            time.sleep(2)
            try:
                url = page.url
                if "/auth" not in url and "/sign-in" not in url:
                    if any(k in url for k in ["/server", "/dashboard", "/home"]):
                        logged_in = True
                        break
            except Exception:
                pass

        if not logged_in:
            try:
                if page.locator("[data-clerk-user-button], .cl-userButtonBox").count() > 0:
                    logged_in = True
            except Exception:
                pass

        if not logged_in:
            print("[✗] 未检测到登录成功，请重试")
            browser.close()
            sys.exit(1)

        print(f"[✓] 登录成功: {page.url}")
        page.wait_for_timeout(5000)

        context.storage_state(path=STATE_FILE)
        size = Path(STATE_FILE).stat().st_size if Path(STATE_FILE).exists() else 0
        print(f"[✓] 状态已保存到 {STATE_FILE} ({size} 字节)")
        browser.close()

if __name__ == "__main__":
    main()
