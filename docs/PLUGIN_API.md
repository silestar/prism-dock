# 插件上下文与权限（v1.5 起）

插件在 `on_load(context)` 拿到的 `PluginContext` 按 manifest 的 `permissions` 发放能力。插件跑在主进程里，所以这套机制是**护栏**而不是安全边界：它让插件用到的每项能力都写在清单上、越权调用可见，并可以在插件中心切换为直接拦截。

## 权限与能力

| 权限 | 可用能力 |
|---|---|
| `profiles:read` | `context.profiles.list_profiles()` / `get_profile()`、`context.get_enriched_profiles()`、`context.open_profile()`、`context.quotas.latest()` |
| `profiles:write` | `context.profiles.update_profile()`（`id`、`fingerprint_seed`、`browser_data_path`、`engine_id`、时间戳不可改，会被丢弃） |
| `profiles:write_tags` | 只能用 `update_profile(pid, {"tags": [...]})` |
| `cookies:read` | `context.cookies.read(pid)`，只返回 manifest `cookie_domains` 下的 Cookie；未声明 `cookie_domains` 时返回空 |
| `cookies:write` | `context.cookies.write(pid, cookies)`，只写入 `cookie_domains` 下的 Cookie；未声明时不写入 |
| `relays:read` | `context.relays.list_nodes()` / `get_node()` / `summarize_nodes()` |
| `relays:write` | 其余代理节点操作：保存、删除、导入配置、探测、扫描端口 |
| `metrics:write`（别名 `quota:write`） | `context.record_quota(snapshot)` / `context.quotas.record()` |
| `secrets:scoped` | `context.secrets.get/set/delete/list_keys`，只能访问 `plugin:<id>:*` |
| `filesystem:skills_dir` | 访问 `context.paths.user_skills_dir`（用户 SKILL.md 目录） |
| `relays:write` 另含 | 访问 `context.paths.relay_local_config` |
| `quota:subscribe` | 接收 `on_quota_recorded` 广播 |
| `network` | 对外发起 HTTP(S) 请求；进程内无法强制，仅用于审核与展示 |

`profiles:write` 包含 `profiles:read`；`relays:write` 包含 `relays:read`。

### 身份运行中的写入规则（v1.5.1 起）

身份运行中（独立浏览器会话含启动中，或内置 WebView2 会话存在）时，`context.profiles.update_profile()` **只允许改 `tags`、`notes`**；其他任何字段（名称、代理、语言、时区、入口网址等）一律抛出 `ProfileRunningError`（`ValueError` 子类，`code = "profile_running"`），整次更新不生效，停止该身份后再写即可。这是闭合白名单，新字段默认也受限。与存储值相同的字段（例如把读出的档案原样回写，或只差首尾空格 / 网址缺 `https://` / 标签写成逗号串这类规范化后相同的值）不算改动。运行中允许的写入只落 `tags` / `notes` 本身，不会重算任何派生字段（`apps`、`accept_lang`、`project` 等保持原样）。

- 标签、备注只影响展示、不参与启动，所以自动打标 / 计数类插件运行中照常可用。
- 用户在界面或 API 上的编辑、删除与批量改标签 / 换代理更严格：运行中一律拒绝（批量跳过并给出原因）。
- 判定与写入在同一把按身份的锁里完成，启动时先登记「启动中」，不存在先查后写的竞态。

### 权限分级（插件商店与安装确认）

插件中心按下表给每条权限显示中文说明和风险等级（数据源是 `core/plugin_api.py` 的 `PERMISSION_CATALOG`，前端经 `/api/bootstrap` 的 `plugin_permission_catalog` 读取，不另存副本）：

| 等级 | 权限 |
|---|---|
| 只读 | `profiles:read`、`relays:read`（`proxy:read`）、`quota:subscribe` |
| 写入 | `profiles:write`、`profiles:write_tags`、`metrics:write`（`quota:write`） |
| 敏感 | `cookies:read`、`cookies:write`、`secrets:scoped`、`relays:write`（`proxy:write`）、`filesystem:skills_dir`（`skills:write`）、`network` |

表外的权限名一律按「敏感」显示，原样展示权限名并标「未知权限」。声明了 `cookies:read` / `cookies:write` 时会同时列出 manifest 的 `cookie_domains`；为空时显示「未声明域名（读写不到任何 Cookie）」。

只有上表里的权限能通过清单申请。`db:read_global`、`db:write_global`、`core:internal` 是审计标记，写进清单也不生效。

## 不需要权限的能力

- `context.settings.get(key, default)` / `set(key, value)`：插件私有设置，存为 `plugin:<id>:<key>`。
- 迁移旧的全局键（只读）：在清单写 `"legacy_setting_keys": ["旧键名"]`，然后 `get(key, default, legacy_key="旧键名")` 或 `read_legacy("旧键名")`，读到旧值后用 `set` 写入私有命名空间。旧键只能读不能写；宿主自有的全局键（`core/plugin_api.py` 的 `HOST_SETTINGS`，如插件源、并发、关闭行为、更新通道）声明了也无效。声明的旧键会显示在插件中心卡片上，每次读取记为「旧接口」。
- `context.settings.get_host(key)` / `set_host(key, value)`：与宿主共享的设置，需对应权限。目前只有 `disabled_skills`（需 `filesystem:skills_dir`），由宿主技能引擎与技能库插件共用。
- `context.settings.get_core(key, default)`：只读核心设置，目前开放 `update_proxy_id`、`update_custom_proxy`、`theme`。
- `context.workspace_dir`：插件自己的工作目录 `data/plugins/<id>/workspace`。
- `context.permissions`：清单声明的权限。
- `context.paths` 是窄视图：`user_skills_dir`、`relay_local_config` 需要对应权限，`data_plugins_dir` 为旧接口（改用 `workspace_dir`），其余路径（数据库、密钥库、身份目录等）按越权处理。

## 过渡期（v1.5.x）

- `context.db` 是兼容垫片：`get_setting` / `set_setting` / `get_latest_quotas` 照常可用但记为「旧接口」；读写不属于本插件的全局设置记为越权（`db:read_global` / `db:write_global`）。
- `context.profiles`、`context.relays`、`context.db` 上门面之外的属性会转发到原对象并记为「旧接口」，同时按方法所需能力检查；没有对应能力的内部方法（如删除身份、读身份秘密、原始数据库连接）记为越权 `core:internal`，拦截模式下拒绝。下个大版本移除转发。
- `plugin_permission_mode`、PIN 记录、插件源注册表与其他插件的设置任何模式下都不允许插件写入。
- 插件中心「已安装」页右上角「越权调用」开关：
  - **仅记录**（默认）：越权调用照常执行，插件卡片显示「越权调用 N 项」「旧接口 N 项」，悬停看明细。
  - **拦截**：越权调用抛出 `PluginPermissionError`，不执行。
- 设置键 `plugin_permission_mode`，取值 `warn` / `enforce`。

## 插件目录（registry.json）字段

插件源的 `registry.json` 根节点为对象，`plugins` 为数组，每项：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` / `name` / `version` | 是 | `id` 须符合 `^[a-z0-9][a-z0-9._-]{0,63}$` |
| `download_url`（或相对路径 `archive`） | 是 | 插件 zip，https |
| `sha256` / `signature_ed25519` | 否 | 官方签名验签 |
| `min_prismdock_version` | 否 | 不满足时商店与详情页提示「需要 PrismDock ≥ vX，当前 vY」并禁止安装 |
| `summary` / `changelog` / `category` / `kind` / `target_app` / `badge` / `color` / `size_bytes` / `permissions` | 否 | 卡片信息；`color` 只接受 `#rgb`～`#rrggbbaa`，`size_bytes` 非整数按 0 |
| `cookie_domains` | 否 | 字符串数组，与 manifest 一致，用于详情页权限区 |
| `author` / `ui_icon` | 否 | 作者名（≤80 字）、回退 Emoji（≤8 字符） |
| `icon_url` | 否 | 见下 |
| `description_md` | 否 | 见下 |
| `changelog_history` | 否 | 见下 |

v1.5.1 新增的 `icon_url`、`description_md`、`changelog_history`、`cookie_domains`、`author`、`ui_icon` 全部可选，旧目录不受影响。目录内容一律按不可信数据处理：

- `icon_url`：只收 `https://`、端口 443，不得含用户信息（`user@`）、反斜杠、空白或控制字符，且必须与**该插件源的目录地址同源**（协议 + 主机 + 端口；主机按 IDNA 规范化、去掉末尾的点后比较；插件自有更新源以其 `update_url` 为目录地址）。`download_url` 不作为图标的可信来源。主机是 IP 字面量时必须是公网地址。宿主后端在首次显示时经「下载与更新网络通道」（`update_proxy_id` / `update_custom_proxy`）下载：配置了代理时依次尝试各代理（非 200 / 超限换下一个），不回退直连；直连仅在用户选择直连或没有任何代理时使用，此时先解析域名，所有地址都必须是公网地址（拒绝回环 / 私网 / 链路本地 / 保留段），并把连接固定到校验过的地址（TLS 仍按域名校验证书），防 DNS 重绑定。不跟随重定向，按魔数校验 png / webp / svg（允许 XML 声明、注释和不带内部子集的 DOCTYPE 开头）且不超过 64 KB 后缓存到 `data/cache/catalog_icons/`；界面只加载本地 `/catalog-icon/<token>`，SVG 带与插件图标相同的 CSP 沙箱响应头。打开详情不会直连第三方。任何一步不合规或失败都回退 `ui_icon` → 🧩；失败记 10 分钟后再试，成功的缓存 7 天后刷新（刷新失败继续用旧图），登记表与磁盘缓存均有上限。
- `description_md`：超过 8000 字截断并提示。界面先整体转义 HTML，再只渲染标题、段落、列表、粗体、行内代码和链接；链接只允许 `https://`，由宿主交给系统浏览器打开；不渲染图片与原始 HTML。
- `changelog_history`：`[{"version": "1.2.0", "date": "2026-12-20", "notes": "纯文本"}]`，最多展示 10 条，`notes` 不超过 2000 字；`version` / `notes` 缺失或类型不对、`date` 不是字符串的条目忽略。

```json
{
  "plugins": [
    {
      "id": "quota-board",
      "name": "额度看板",
      "version": "1.2.0",
      "download_url": "https://plugins.example.com/quota-board-1.2.0.zip",
      "min_prismdock_version": "1.5.1",
      "permissions": ["profiles:read", "cookies:read"],
      "cookie_domains": ["example.com"],
      "icon_url": "https://plugins.example.com/icons/quota-board.svg",
      "description_md": "## 功能\n- 汇总各身份额度\n- [使用说明](https://plugins.example.com/docs/quota-board)",
      "changelog_history": [{ "version": "1.2.0", "date": "2026-12-20", "notes": "新增按标签筛选" }]
    }
  ]
}
```

## 兼容旧版本宿主

要同时支持 v1.4 及以下，用 `getattr` 判断新接口是否存在：

```python
settings = getattr(self.context, "settings", None)
if settings is not None:
    val = settings.get_host("disabled_skills", [])
else:
    val = self.context.db.get_setting("disabled_skills", [])
```

只面向 v1.5+ 的插件可以在清单写 `"min_prismdock_version": "1.5.0"` 并直接使用新接口。
