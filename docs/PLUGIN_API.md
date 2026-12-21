# 插件上下文与权限（v1.5 起）

插件在 `on_load(context)` 拿到的 `PluginContext` 按 manifest 的 `permissions` 发放能力。插件跑在主进程里，所以这套机制是**护栏**而不是安全边界：它让插件用到的每项能力都写在清单上、越权调用可见，并可以在插件中心切换为直接拦截。

## 权限与能力

| 权限 | 可用能力 |
|---|---|
| `profiles:read` | `context.profiles.list_profiles()` / `get_profile()`、`context.get_enriched_profiles()`、`context.open_profile()`、`context.quotas.latest()` |
| `profiles:write` | `context.profiles.update_profile()`（`id`、`fingerprint_seed`、`browser_data_path`、`engine_id`、时间戳不可改，会被丢弃） |
| `profiles:write_tags` | 只能用 `update_profile(pid, {"tags": [...]})` |
| `cookies:read` | `context.cookies.read(pid)`，只返回 manifest `cookie_domains` 下的 Cookie |
| `cookies:write` | `context.cookies.write(pid, cookies)`，只写入 `cookie_domains` 下的 Cookie |
| `relays:read` | `context.relays.list_nodes()` / `get_node()` / `summarize_nodes()` |
| `relays:write` | 其余代理节点操作：保存、删除、导入配置、探测、扫描端口 |
| `metrics:write`（别名 `quota:write`） | `context.record_quota(snapshot)` / `context.quotas.record()` |
| `secrets:scoped` | `context.secrets.get/set/delete/list_keys`，只能访问 `plugin:<id>:*` |
| `filesystem:skills_dir` | 读写用户 SKILL.md 目录 `context.paths.user_skills_dir` |
| `quota:subscribe` | 接收 `on_quota_recorded` 广播 |
| `network` | 对外发起 HTTP(S) 请求；进程内无法强制，仅用于审核与展示 |

`profiles:write` 包含 `profiles:read`；`relays:write` 包含 `relays:read`。

## 不需要权限的能力

- `context.settings.get(key, default)` / `set(key, value)`：插件私有设置，存为 `plugin:<id>:<key>`。从旧的全局键迁移时用 `get(key, default, legacy_key="旧键名")`，读到旧值后下次 `set` 即写入新位置。
- `context.settings.get_core(key, default)`：只读核心设置，目前开放 `update_proxy_id`、`update_custom_proxy`、`theme`。
- `context.workspace_dir`：插件自己的工作目录 `data/plugins/<id>/workspace`。
- `context.paths`、`context.permissions`。

## 过渡期（v1.5.x）

- `context.db` 是兼容垫片：`get_setting` / `set_setting` / `get_latest_quotas` 照常可用但记为「旧接口」；读写不属于本插件的全局设置记为越权（`db:read_global` / `db:write_global`）。
- `context.profiles`、`context.relays` 上清单之外的属性会转发到原对象并记为「旧接口」，下个大版本移除。
- 插件中心「已安装」页右上角「越权调用」开关：
  - **仅记录**（默认）：越权调用照常执行，插件卡片显示「越权调用 N 项」「旧接口 N 项」，悬停看明细。
  - **拦截**：越权调用抛出 `PluginPermissionError`，不执行。
- 设置键 `plugin_permission_mode`，取值 `warn` / `enforce`。

## 兼容旧版本宿主

要同时支持 v1.4 及以下，用 `getattr` 判断新接口是否存在：

```python
settings = getattr(self.context, "settings", None)
if settings is not None:
    val = settings.get("disabled_skills", [], legacy_key="disabled_skills")
else:
    val = self.context.db.get_setting("disabled_skills", [])
```

只面向 v1.5+ 的插件可以在清单写 `"min_prismdock_version": "1.5.0"` 并直接使用新接口。
