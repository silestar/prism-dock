# PrismDock

> 通用多身份隔离与插件化桌面工作台 — **Hybrid Dual-Engine Isolation × Extensible Plugin Slots × Online Plugin Store**

`PrismDock` 是一个**纯本地运行、零遥测、零平台耦合、源码完全透明**的 Windows 多身份隔离桌面工作台。采用**混合双引擎架构**（无 Electron 臃肿体积，独立便携打包仅约 27 MB）：
  - **⚡ 内置单窗引擎（Edge WebView2 多容器）**：支持「🌐 通用网站容器」及按需安装的任意应用适配插件；每个身份拥有独立 `CoreWebView2Environment` 存储沙箱、独立代理出口、WebRTC 防泄漏、CDP 时区/语言对齐、原生后台静默休眠（`TrySuspendAsync`）、按根域名自动过滤的 Cookie 导入与迁移导出、以及三栏可收缩工作区；
- **🛡️ 独立防指纹浏览器引擎（`adryfish/fingerprint-chromium`）**：重要高风控账号以纯净原生进程运行（确定性 C++ 硬件指纹种子 `--fingerprint`、零自动化标记、32 MB 缓存封顶、自由多标签浏览），支持设置页一键在线安装内核。

---

## 核心特性

- **混合双引擎隔离（按账号重要程度自由选用）**
  - **内置单窗（WebView2）**：42px 现代 HTML 顶栏 + 可收缩左侧身份栏与可停靠/固定右侧插件抽屉 + Windows 11 原生圆角悬浮状态卡片与圆角系统托盘菜单 + 后台原生 `TrySuspendAsync` 静默休眠 + 一键释放后台内存。
  - **独立防指纹浏览器（`fingerprint-chromium 148.0.7778.215`）**：C++ 级确定性硬件指纹隔离与 Win32 窗口贴齐调度，预留 `EngineAdapter` 接口支持扩展更多内核。
- **彻底解耦的插件生态与 5 大宿主展示插槽（`v1.1.0+`）**
  - 核心底座完全通用，不内置、不绑定任何第三方平台；所有应用适配与业务扩展均通过统一插件协议即插即用。
  - **5 大声明式 UI 插槽**：插件可通过纯内存批量钩子 `get_profile_widgets(profiles)` 向**总览大屏卡片 / 侧栏简卡**、**总览动态排序**、**单身份详情页**、**内置顶栏状态胶囊与悬浮详卡**、**右侧自由抽屉（`tab` 全高页 / `box` 平铺卡片）**安全注入进度条（`meters`）、键值状态（`kv_rows`）或微章（`badges`）。
  - **插件中心、多源在线市场与热升级**：内置「📦 已安装 / 🛒 在线市场与更新 / 📥 本地 ZIP & URL 安装」三合一插件中心，支持官方源、自定义/私有 `registry.json` 源及本地 `.zip` 热安装；升级自动校验 SHA-256、防 Zip Slip 路径穿越并保留插件内 `settings.json` 与 `workspace/`；所有插件 DPAPI 密钥严格按 `plugin:<id>:*` 命名空间强隔离（`ScopedSecretsProxy`）。
  - **官方扩展插件生态**：所有扩展（代理配置与巡检 `proxy-pool`、标签与分组看板 `tag-board`、SKILL.md 技能库 `skill-studio` 及各类应用适配插件）均可通过在线插件市场按需一键安装与独立热更新。
- **身份总览大屏、独立代理与可插拔扩展能力**
  - 支持身份卡片网格总览、左侧分类筛选、顶部 `#分组标签` 筛选与多维度动态排序。
  - 核心原生支持每个身份填写独立 HTTP / SOCKS5 代理并测试连通性；安装官方商店插件「🌐 代理配置与出口巡检（`proxy-pool`）」后，身份代理栏自动升级为可下拉/可输入的混合选择框，同时解锁本机端口扫描、智能批量导入/导出迁移、一键并发测活、同 IP 撞车预警与代理池下载通道；安装「⚡ SKILL.md 技能库（`skill-studio`）」后，自动按应用作用域提供一键复制提示词胶囊。
- **分出口防并发、托盘/任务栏、单实例防多开与本地隐私安全**
  - **双维度防并发**：按出口 IP / 网络分桶限制同出口最大并发数（默认 1），同时支持不同独立出口多账号并行秒切。
  - **灵活窗口关闭与单实例唤醒**：支持自由配置关闭窗口行为（最小化到托盘 / 最小化到任务栏 / 直接退出）；Windows 内核级单实例防多开与前台唤醒。
  - **共用下载与在线更新网络通道**：GitHub Releases 主程序自动更新、防指纹内核在线安装与插件在线安装/升级统一复用同一套网络通道配置（支持自动回退与 SHA-256 校验，升级全程保留 `data/` 目录）。
  - **本地零明文安全**：敏感凭据与待注入 Cookie 走 Windows **DPAPI (`CryptProtectData`)** 加密；内置可选 **4–8 位应用隐私锁（PIN）**（`PBKDF2-HMAC-SHA256` 20 万轮加盐哈希）；SQLite WAL 单库落盘 + 一键安全瘦身 32 MB 缓存（100% 不碰 Cookie 与登录态）。
- **三态主题与极致纯净底座**
  - 浅色 / 深色 / 跟随系统三态主题实时同步主窗口、顶栏、悬浮卡、托盘菜单与所有插件工作台/抽屉 iframe。

---

## 整体架构概览

```mermaid
flowchart LR
    UI["PrismDock 桌面壳 (WinForms + WebView2)<br/>身份总览大屏 · 三栏可收缩 · 42px 顶栏 · 悬浮状态卡 · 托盘 · PIN 锁"]
    API["LocalApiServer (127.0.0.1 + 一次性 Session Token)"]
    Core["Core Runtime (Python 3.12)<br/>SQLite WAL · DPAPI ScopedVault · 分出口并发池 · 代理巡检 · 插件热安装器"]
    WV2["内置单窗引擎<br/>独立 CoreWebView2Environment + 通用网站容器 + TrySuspendAsync"]
    FP["独立防指纹引擎<br/>fingerprint-chromium (C++ 硬件指纹)"]
    Plugins["开放插件总线 (5 大展示插槽 + tab/box 抽屉)<br/>内置 tag-board · 在线插件市场 · 用户/私有 data/plugins/"]
    Skills["SKILL.md 技能引擎<br/>global / per-app"]

    UI <--> API
    API <--> Core
    Core --> Plugins
    Core --> Skills
    Core --> WV2
    Core --> FP
```

---

## 快速开始（Windows）

### 1. 直接下载正式版（推荐，零依赖开箱即用）
前往 [GitHub Releases](https://github.com/silestar/prism-dock/releases) 下载最新版本（均内置在线检查与一键更新）：
- **安装引导包（`PrismDock-<ver>-win64-setup.exe`）**：标准 Windows 安装向导，支持自选安装目录、桌面与开始菜单快捷方式以及标准卸载程序（默认用户目录安装，免管理员权限）。
- **绿色便携包（`PrismDock-<ver>-win64-portable.zip`）**：解压即用、不写注册表，所有本地数据与已安装插件集中保存在程序同级 `data/` 目录，方便拷盘迁移。

### 2. 源码运行
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# （可选）若需使用独立防指纹浏览器模式，也可直接在软件「系统设置」中一键在线安装
.\.venv\Scripts\python.exe scripts\download_engine.py

# 启动桌面工作台（也可直接双击根目录 PrismDock.pyw）
.\.venv\Scripts\pythonw.exe desktop\app.py
```

### 3. 本地自行构建双发行包（便携 ZIP + 安装引导 EXE）
```powershell
.\.venv\Scripts\pip.exe install pyinstaller
# 可选：构建安装引导包需要 Inno Setup 6（winget install JRSoftware.InnoSetup）

# 仅构建 dist/PrismDock/PrismDock.exe 并运行无头自检
.\.venv\Scripts\python.exe scripts\build_exe.py

# 一键构建 release/ 下绿色便携 ZIP、Windows 安装引导 EXE 与 SHA256SUMS.txt
.\.venv\Scripts\python.exe scripts\build_exe.py --release
```

### 4. 运行全量测试
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## 安全与合规原则

1. **零遥测 / 零云端上报**：所有身份档案、锁定指纹种子、加密凭据与本地指标均仅保存在本机磁盘，核心底座绝不向任何未授权后台上报数据。
2. **源码仓库零敏感信息**：`.gitignore` 默认排除 `data/`、`profiles/`、`*.local.*`、`.env*`、`engines/`、`runtime/`、`dist/`、`build/`、`*.dpapi` 与 `*.exe`。
3. **纯净合规交互**：所有登录与人机验证均由用户本人在前台可见窗口手动完成，不提供任何绕过或对抗人机验证的功能；插件数据采集严格限定在白名单被动响应，零额外轮询、零页面脚本注入。

---

## 推进路线（Roadmap）

- [x] **M0 · 底层技术验证**：锁定稳定版 `fingerprint-chromium 148.0.7778.215`、双种子硬件指纹隔离验证、多出口代理巡检验证，定稿 SQLite WAL + 缓存封顶瘦身 + Windows DPAPI 落盘方案。
- [x] **v1.0.x · 混合双引擎桌面工作台 + 三栏可收缩布局 + 在线自动更新**：完成 WebView2 内置单窗 + `fingerprint-chromium` 双引擎、身份总览大屏、自由插件抽屉钩子（`tab`/`box`）、通用代理池与巡检、单实例防多开、PIN 隐私锁、在线自动更新与防指纹内核一键在线安装。
- [x] **v1.1.0 · 纯净通用底座 + 5 大插件展示插槽 + 插件安全沙箱与在线热安装/更新**：彻底解耦所有特定平台插件，新增通用网站容器、`ScopedSecretsProxy` 密钥命名空间强隔离、声明式 5 大宿主展示插槽、官方示范 `tag-board` Box 插件、以及多源在线插件市场与本地 ZIP/URL 热安装与配置无损热升级。
- [ ] **v1.2.0+ · 开放插件市场生态演进**：数字签名认证、更多社区/官方应用与效率扩展插件、以及跨设备端到端加密同步等高级扩展。

---

## 架构文档

- **立项与架构规范**：[`docs/PROJECT_CHARTER.md`](docs/PROJECT_CHARTER.md)
