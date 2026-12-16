/**
 * PrismDock — Clash Verge Rev 全局扩展脚本（Global Extension Script）推荐模板
 *
 * 相比静态 Merge YAML，全局扩展脚本（JS）在订阅更新时具备三大优势：
 * 1. 安全追加 listeners，不覆盖原配置中的其他监听端口；
 * 2. 自动为指定的 3 台落地 VPS 节点统一绑定 `dialer-proxy`（可选，防手改漏配）；
 * 3. 若订阅更新导致某个节点名缺失，不会拖垮整个 Clash 内核导致全部断网（会自动跳过缺失项）。
 *
 * 使用步骤：
 * 1. 打开 Clash Verge Rev →「订阅 (Profiles)」→「全局扩展脚本 (Global Script)」
 * 2. 填好下方 `FRONT_PROXY` 和 `EXIT_VPS_ROUTES` 中与 Clash 面板完全一致的节点/代理组名称
 * 3. 保存并重载配置，然后运行 `.venv\Scripts\python.exe scripts\m0_relay_check.py` 验证
 */

// 统一前置代理（节点名或代理组名）；如果落地节点自身已写好 dialer-proxy，设为 null 即可不改动
const FRONT_PROXY = null; // 例如: "前置中转组" 或 "HK-Entry-01"

// 3 个独立落地 VPS 与固定本地端口的映射
const EXIT_VPS_ROUTES = [
  { name: "prism-vps-1", port: 20001, proxy: "替换为你的落地VPS节点1名称" },
  { name: "prism-vps-2", port: 20002, proxy: "替换为你的落地VPS节点2名称" },
  { name: "prism-vps-3", port: 20003, proxy: "替换为你的落地VPS节点3名称" },
];

function main(config) {
  const proxies = Array.isArray(config.proxies) ? config.proxies : [];
  const groups = Array.isArray(config["proxy-groups"]) ? config["proxy-groups"] : [];
  const validTargets = new Set([
    ...proxies.map((p) => p && p.name).filter(Boolean),
    ...groups.map((g) => g && g.name).filter(Boolean),
  ]);

  // 1) 可选：自动为 3 台落地 VPS 统一绑定前置 dialer-proxy
  if (FRONT_PROXY && validTargets.has(FRONT_PROXY)) {
    const exitNames = new Set(EXIT_VPS_ROUTES.map((r) => r.proxy));
    for (const p of proxies) {
      if (p && exitNames.has(p.name)) {
        p["dialer-proxy"] = FRONT_PROXY;
      }
    }
  }

  // 2) 安全追加固定端口 listeners（去重并校验目标节点存在，避免内核加载失败全断网）
  const existing = Array.isArray(config.listeners) ? config.listeners : [];
  const managedNames = new Set(EXIT_VPS_ROUTES.map((r) => r.name));
  const managedPorts = new Set(EXIT_VPS_ROUTES.map((r) => r.port));

  const kept = existing.filter(
    (l) => l && !managedNames.has(l.name) && !managedPorts.has(l.port)
  );

  for (const route of EXIT_VPS_ROUTES) {
    if (!validTargets.has(route.proxy)) {
      // 目标节点名不存在时跳过，避免整个 Clash 配置校验失败
      continue;
    }
    kept.push({
      name: route.name,
      type: "mixed",
      listen: "127.0.0.1",
      port: route.port,
      udp: true,
      proxy: route.proxy,
    });
  }

  config.listeners = kept;
  return config;
}
