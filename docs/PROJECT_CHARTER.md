# PrismDock 架构设计规范（Project Charter）

- **项目名称**：`PrismDock`（仓库：`silestar/prism-dock`）
- **目标平台**：Windows 10/11 优先（架构保留跨平台扩展能力）
- **核心技术栈**：Python 3.12（后端编排、双引擎隔离、插件系统与本地 API）+ 原生 WinForms / WebView2 混合壳 + 轻量现代三态主题 UI

---

## 1. 核心定位与设计原则

> **PrismDock = 100% 通用、零平台耦合的多身份隔离桌面底座 + 可插拔浏览器引擎抽象 + 5 大宿主展示插槽插件体系 + `SKILL.md` 技能引擎。**

1. **Local-First & Zero Telemetry**：纯本地运行，绝不采集或上传用户 Cookie、指纹档案、账号邮箱、密钥或浏览内容。
2. **Compliance & Human-in-the-Loop（严格合规边界）**：
   - 所有登录与人机验证（如 Turnstile 等）均由用户本人在前台可见窗口手动完成；
   - `PrismDock` 绝不实现任何自动登录、绕过验证码或对抗反自动化挑战的功能。
3. **Strict Core / Plugin Decoupling（彻底核心解耦）**：
   - 开源主仓库不内置、不硬编码任何第三方站点或平台名称；
   - 零插件状态下，内置单窗引擎提供开箱即用的「🌐 通用网站容器」（自定义入口网址 + 自动按根域名过滤 Cookie），独立引擎提供自由多标签硬件防指纹浏览；
   - 任何特定平台的适配（固定入口、多域名 Cookie 过滤、被动状态采集、动态排序与专属抽屉）均以独立插件形态按需安装与在线更新。
4. **Deterministic Profile Isolation**：每个身份档案创建时生成并固化不可变的硬件指纹种子与独立隔离存储目录。
5. **Plugin Security Isolation（插件最小权限边界）**：
   - 插件可读写 DPAPI 密钥严格由 `ScopedSecretsProxy` 限定在 `plugin:<id>:*` 命名空间内；
   - 插件热安装器强制校验 Zip Slip、禁止符号链接、支持 SHA-256 校验与 `min_prismdock_version` 兼容性检查，覆盖升级自动保留 `preserve_on_upgrade` 指定的用户配置。

---

## 2. 系统架构与核心模块

### 2.1 混合双引擎抽象层（`EngineAdapter`）

| 引擎 ID | 定位 | 核心隔离机制 |
| :--- | :--- | :--- |
| **`webview2-embedded`** | 日常高频单窗秒切 | 每身份独立 `CoreWebView2Environment` + 独立代理出口 + WebRTC 非代理 UDP 禁用 + CDP 时区/语言对齐 + 原生 `TrySuspendAsync()` 后台静默休眠 + 32 MB 缓存封顶 |
| **`fingerprint-chromium`** | 高风控重要账号（基线 `148.0.7778.215`） | 纯净原生 C++ 硬件指纹进程（`--fingerprint=<seed>`、零自动化标记、自由多标签浏览 + Win32 窗口贴齐调度）；支持设置页一键在线下载安装 |

> **上游版本避坑记录**：`fingerprint-chromium 150.0.7871.186` 命中上游 Issue #94（Canvas 伪装读像素崩溃），安装器默认锁定并验证稳定基线 `148.0.7778.215`；`--accept-lang` 仅传入纯逗号分隔标签（不带 `;q=` 权重）。

### 2.2 网络层：通用代理池与分出口防并发
- 不绑定任何特定代理软件，兼容 HTTP / SOCKS5、Clash、v2rayN、sing-box 或独立住宅代理；
- 支持本机端口自动扫描、单条/批量智能导入、一键并发测活与重复出口 IP 预警；
- **双维度防并发**：按真实出口 IP / 代理地址分桶控制同出口并发上限（默认 1），同时受全局最大活跃会话数保护。

### 2.3 开放插件架构与 5 大宿主展示插槽（`v1.1.0+`）

插件通过 `manifest.json` + `plugin.py` 注册，分为两类：`kind: "app"`（应用提供者）与 `kind: "extension"`（通用/按应用扩展）。

| 宿主展示位 | 底座默认表现（无插件） | 插件声明式扩展机制 |
| :--- | :--- | :--- |
| **1. 总览大屏卡片 & 左侧栏简卡** | 通用环境摘要（入口站点/Seed、出口/时区、最近使用） | 批量纯内存钩子 `get_profile_widgets(profiles)`：所属 `app` 插件独占中段主槽（`meters` / `kv_rows` / `placeholder`），`global` 扩展可附加最多 2 个紧凑 `badges` |
| **2. 总览页动态排序** | 5 种通用排序（默认 / 运行中 / 最近 / 磁盘 / 名称） | 插件在 `manifest.json` 声明 `sort_metrics` 并随卡片返回 `sort_values` 后自动追加排序项 |
| **3. 单身份详情页** | 快捷启动 + 隔离体检 + 存储 + 技能 | 自动渲染插件返回的 `detail_sections`（`meters` 网格 / `kv` 网格 / `notice` 卡） |
| **4. 内置单窗顶栏 + 悬浮详卡** | 自动隐藏状态胶囊，保持极简顶栏 | 所属 `app` 插件提供 `topbar_status` 时自动点亮胶囊与 Win11 圆角悬浮详卡 |
| **5. 右侧插件抽屉** | 展示内置示范 Box 插件或空态引导 | 自由选择 `drawer_mode: "tab"`（全高独立标签页）或 `"box"`（汇总在系统内置 `📦 概览` 页），支持 `postMessage` 双向通信与 `prismdock-set-filter` 联动筛选 |

### 2.4 多源插件市场与热升级闭环
- 底座支持配置一个或多个 `registry.json` 插件源（公开源或带 `Authorization` Header 的私有源），以及本地 `.zip` / HTTPS URL 直接安装；
- 下载通道与主程序在线更新、防指纹内核安装统一共用 `update_proxy_id` 网络配置；
- 已安装用户插件位于 `data/plugins/<id>/`，主程序升级时 100% 保留，支持检测新版本后一键配置无损热升级或彻底卸载。

---

## 3. 数据落盘架构与仓库结构

- **SQLite WAL（`data/prismdock.db`）**：`profiles`、`quota_snapshots`（通用指标快照表）、`relay_nodes`、`plugin_state`、`app_settings`；
- **Windows DPAPI（`data/secrets.dpapi`）**：所有凭据、待注入 Cookie 与插件密钥均由系统 `CryptProtectData` 加密，零明文落盘；
- **安全缓存瘦身**：32 MB 磁盘缓存封顶 + 一键清理可再生缓存目录，永久保护 `Cookies`、`Local Storage`、`IndexedDB` 与 `meta.json`。

```text
prism-dock/
├── .gitignore                 # 严格隔离 data/、profiles/、*.local.*、engines/、dist/、build/
├── README.md
├── requirements.txt
├── core/                      # 通用编排核心（身份档案、双引擎、代理巡检、SQLite/DPAPI、插件总线与热安装器）
├── desktop/                   # Windows 原生 WinForms + WebView2 混合桌面壳
├── plugins/                   # 内置通用示范与基础插件（tag-board、_example）
├── skills/                    # 内置通用 SKILL.md 模板
├── ui/                        # 轻量现代工作台前端（总览大屏、顶栏、悬浮卡、独立抽屉宿主）
├── scripts/                   # 打包脚本、内核下载器与本地测试工具
└── data/                      # [gitignored] 本机运行数据与用户安装插件（data/plugins/）
```
