# 🚀 Enzonic 自动保活 (Keep Online)

基于 **GitHub Actions** + **Patchright (内核级反检测)** + **Xvfb (虚拟有头模式)** 的 Enzonic 免费服务器自动保活脚本。

针对 Enzonic 免费套餐“每 7 天需访问面板或点击 Keep online”的机制，本方案通过本地导出一次 Clerk/Google 登录状态，随后在 GitHub Actions 中定时注入该状态，精确点击 **Keep online** 按钮，并自动将刷新后的会话状态写回 GitHub Secrets，实现长期无人值守闭环保活。

---

## ✨ 核心特性

- **🎯 精确按钮匹配**：仅点击 `Keep online`，自动排除 `Start` / `Restart` / `Stop` 等干扰按钮，自动切换 Overview 页。
- **🛡️ 内核级反检测**：使用 `Patchright` + `Xvfb` 有头模式，降低 Cloudflare / Clerk 风控概率。
- **🧩 双重 Turnstile 处理**：
  - 优先使用 `Deflare` 本地穿透 Shadow DOM 点击（零成本）。
  - 备用 `Peak` 外部打码服务（需配置 `PEAK_API_KEY`）兜底。
- **🔄 Secret 自动闭环**：每次保活成功后自动提取最新 `storage_state`，调用 `gh secret set` 写回 `ENZONIC_STATE_JSON`，无需再从本地导出。
- **📱 TG 图文通知**：运行后可选通过 Telegram Bot 推送报告与页面截图。
- **🛡️ 严格登录态校验**：基于 `__client_uat > 0`、`__client` Cookie 及页面路径综合判断，避免未登录误判。

---

## 📦 项目文件结构

```text
enzonic-keepalive/
├── export_state.py                  # 本地运行：手动登录并导出 state.json
├── renew.py                         # GitHub Actions / 本地：保活并回写 Secret
├── .gitignore
└── .github/
    └── workflows/
        └── renew.yml                # GitHub Actions 定时任务
