# PrismDock

> Windows 多身份隔离桌面工作台：每个账号一个独立的浏览器环境、独立代理出口，功能靠插件按需扩展。纯本地运行，零遥测。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img alt="PrismDock 身份总览（示例数据）" src="docs/images/overview-light.png">
</picture>

<sub>截图为 v1.4.0 身份总览，使用示例数据生成；浅色 / 深色跟随系统主题显示。</sub>

**最新版本：v1.4.0** · [下载](https://github.com/silestar/prism-dock/releases/latest) · [更新记录](https://github.com/silestar/prism-dock/releases) · [UI 设计规范](docs/UI_DESIGN_SPEC.md) · [立项与架构](docs/PROJECT_CHARTER.md)

---

## 核心特性

- **双引擎隔离，按账号重要程度选用**
  - **内置单窗（Edge WebView2）**：每个身份独立 `CoreWebView2Environment` 存储沙箱、独立代理、WebRTC 防泄漏、时区/语言对齐、后台 `TrySuspendAsync` 休眠；顶栏 `Alt+S` 秒切。
  - **独立防指纹浏览器（`fingerprint-chromium`）**：C++ 级确定性硬件指纹、零自动化标记、多标签自由浏览；内核可在设置里一键在线安装。
- **四栏工作台界面（v1.4）**：Rail · 身份侧栏 · 中央工作区 · 右侧插件抽屉；`Ctrl+K` 搜索，状态 / 应用 / `#标签` 筛选，`Ctrl+1–9` 快速切换，浅色 / 深色 / 跟随系统三态主题。
- **插件生态与 Ed25519 签名（v1.3）**：插件中心集「已安装 / 在线市场与更新 / 本地 ZIP 与 URL 安装」于一处；官方插件带 Ed25519 签名与 SHA-256 校验，第三方包安装前先做权限预检；插件密钥按 `plugin:<id>:*` 命名空间隔离。
- **插件 UI 插槽**：总览卡片、侧栏、排序指标、单身份详情、顶栏状态胶囊、右侧抽屉（总览 / 单身份双作用域）都可由插件声明式注入进度条、键值行与徽章。
- **整机加密备份与换机恢复（v1.2）**：`.pdbackup` 采用 PBKDF2 + AES-256-GCM，可选打包身份、标签、代理、凭据、插件、技能模板与登录 Cookie，恢复前先解密预览，支持合并或覆盖。
- **本地安全**：凭据与待注入 Cookie 走 Windows DPAPI 加密；可选 4–8 位 PIN 隐私锁；按出口 IP 分桶限制并发；单实例防多开；SQLite WAL 单库，一键清理缓存不碰登录态。

## 下载与安装

前往 [GitHub Releases](https://github.com/silestar/prism-dock/releases/latest) 下载，两种包任选其一：

| 包 | 适合 | 数据位置 | 更新方式 |
|---|---|---|---|
| `PrismDock-<版本>-win64-setup.exe` | 常规使用，带开始菜单与卸载程序，免管理员权限 | `%LOCALAPPDATA%\PrismDock` | 应用内「检查更新」下载安装包并静默覆盖安装 |
| `PrismDock-<版本>-win64-portable.zip` | 放 U 盘或想集中管理 | 程序同级 `data/` | 应用内「检查更新」下载 ZIP 覆盖，保留 `data/` |

- 两种模式之间切换不会自动迁移数据，请先用「整机加密备份」导出再在新环境恢复。
- 每个版本附带 `SHA256SUMS.txt`，应用内更新会自动校验。
- 首次运行若出现 Windows SmartScreen 提示，点「更多信息 → 仍要运行」。

## 源码运行与测试

需要 Windows 10/11、Python 3.12 与 Edge WebView2 Runtime。

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 可选：下载防指纹内核（也可在软件设置里一键在线安装）
.\.venv\Scripts\python.exe scripts\download_engine.py

# 启动（也可双击根目录 PrismDock.pyw）
.\.venv\Scripts\pythonw.exe desktop\app.py

# 全量测试
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

本地构建发行包：

```powershell
.\.venv\Scripts\pip.exe install pyinstaller
# 构建安装包需要 Inno Setup 6：winget install JRSoftware.InnoSetup
.\.venv\Scripts\python.exe scripts\build_exe.py            # 只构建 exe 并运行自检
.\.venv\Scripts\python.exe scripts\build_exe.py --release  # 生成 release/ 下 ZIP、安装包与 SHA256SUMS.txt
```

## 发版流程

1. 功能分支提 PR，CI（单元测试、前端语法检查、UI 规范检查、隐私审计）通过后合并到 `main`。
2. 修改 `core/__init__.py` 里的 `__version__`。
3. 新增发布说明 `docs/release-notes/v<版本>.md`（中文，沿用已有版本的格式）。
4. 推送标签 `v<版本>`：CI 在 Windows 上构建便携 ZIP 与安装包，自动创建标题为「PrismDock v<版本>」的 Release，正文取自上一步的发布说明。

## 架构概览

```mermaid
flowchart LR
    UI["桌面壳 (WinForms + WebView2)<br/>四栏工作台 · 顶栏 · 悬浮卡 · 托盘 · PIN 锁"]
    API["LocalApiServer<br/>127.0.0.1 + 一次性会话 Token"]
    Core["Core Runtime (Python 3.12)<br/>SQLite WAL · DPAPI · 并发池 · 备份 · 更新器"]
    WV2["内置单窗引擎<br/>独立 CoreWebView2Environment"]
    FP["独立防指纹引擎<br/>fingerprint-chromium"]
    Plugins["插件总线<br/>签名市场 · UI 插槽 · 双作用域抽屉"]

    UI <--> API
    API <--> Core
    Core --> Plugins
    Core --> WV2
    Core --> FP
```

## 路线图

- [x] **v1.1** 纯净通用底座、插件 UI 插槽、插件密钥隔离、在线插件市场与热安装
- [x] **v1.2** 整机加密备份与换机恢复、顶栏秒切浮卡
- [x] **v1.3** Ed25519 插件签名、市场检索与权限预检、桌面壳模块化、CI 自动发布
- [x] **v1.4** 四栏工作台界面、双作用域插件抽屉、UI 设计规范与 CI 规范检查
- [ ] **v1.4.x** 插件自定义图片图标、顶栏插件弹层高度自适应、身份备注展示
- [ ] **官网** 中英文介绍、下载与插件开发文档
- [ ] **v1.5** 插件上下文收窄与权限拦截、插件详情与命令面板
- [ ] **之后** 软件多语言、云同步（自带存储）

## 安全与合规

1. **零遥测**：身份档案、指纹种子、加密凭据与本地指标只存在本机，不向任何后台上报。
2. **仓库不含敏感信息**：`data/`、`profiles/`、`engines/`、`.env*`、`*.dpapi`、构建产物等均被忽略，CI 每次检查。
3. **合规使用**：登录与人机验证都由用户本人在可见窗口中完成，不提供绕过或对抗验证的功能；插件只被动读取白名单响应，不注入页面脚本。
