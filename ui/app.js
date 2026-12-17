/* PrismDock Production Frontend — Decoupled Local HTTP API Client */

const SESSION_TOKEN = document.querySelector('meta[name="prism-token"]')?.content || '';
const systemMedia = window.matchMedia('(prefers-color-scheme: dark)');

const state = {
  version: '',
  windowMode: 'workbench',
  embedded: { supported: false, visible: false, active_profile_id: null, running_ids: [], suspended_ids: [] },
  restoreEmbeddedAfterModal: false,
  themePref: localStorage.getItem('prism_dock_theme') || 'system',
  maxConcurrent: 4,
  sameNetworkMax: 1,
  bgSuspendEnabled: true,
  minimizeToTray: true,
  closeAction: 'tray', // 'tray' | 'taskbar' | 'exit'
  embeddedDrawerPinned: false,
  autoCheckUpdate: true,
  updateProxyId: 'auto',
  updateCustomProxy: '',
  capabilities: { proxy_pool: false, skill_studio: false },
  updater: {
    state: 'idle',
    current_version: '',
    install_mode: 'source',
    repo: 'silestar/prism-dock',
    has_update: false,
    latest_version: '',
    all_assets: { setup: null, portable: null },
  },
  checkingUpdate: false,
  updaterPollTimer: null,
  engineInstaller: {
    state: 'idle',
    recommended_version: '148.0.7778.215',
    version: '148.0.7778.215',
    downloaded_bytes: 0,
    total_bytes: 0,
    percent: 0,
    speed_bps: 0,
    route_used: '',
    message: '',
    error: '',
  },
  enginePollTimer: null,
  totalReclaimableMb: 0,
  pinLock: { enabled: false, locked: false },
  runningCount: 0,
  apps: [],
  sortMetrics: [],
  profiles: [],
  relays: { nodes: [], summary: { total_nodes: 0, healthy_nodes: 0, total_vps: 0, healthy_vps: 0, unique_exit_ips: 0, duplicate_ips: [] } },
  pinFormMode: 'none', // 'none' | 'set' | 'disable'
  engines: [],
  plugins: [],
  pluginRegistries: [],
  pluginCatalog: null,
  pluginModalTab: 'installed', // 'installed' | 'store' | 'install'
  checkingPluginUpdates: false,
  installingPluginKey: '',
  showRegistryEditor: false,
  storeSearchQuery: '',
  storeCategoryFilter: 'ALL',
  pendingPluginTrust: null,
  panels: [],
  selectedProfileId: null,
  editingProfileId: null,
  appFilter: 'ALL',
  tagFilter: '',
  overviewSort: localStorage.getItem('prism_dock_overview_sort') || 'default',
  pluginFilter: 'ALL',
  pluginDrawerOpen: true,
  busyAction: false,
  logs: [],
};

// ---------------- HTTP Helper ----------------

async function api(method, path, body = null) {
  const opts = {
    method,
    headers: {
      'X-Prism-Token': SESSION_TOKEN,
      'Content-Type': 'application/json',
    },
  };
  if (body !== null) {
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function nowTime() {
  return new Date().toTimeString().slice(0, 8);
}

function addLog(cls, msg) {
  state.logs.unshift({ time: nowTime(), cls, msg });
  if (state.logs.length > 80) state.logs.pop();
  renderLogs();
}

function clearLogs() {
  state.logs = [];
  renderLogs();
}

function toast(msg) {
  const wrap = document.getElementById('toastWrap');
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 220);
  }, 2800);
}

// ---------------- Theme Engine ----------------

function applyTheme(pref) {
  const effective = pref === 'system' ? (systemMedia.matches ? 'dark' : 'light') : pref;
  document.documentElement.setAttribute('data-theme', effective);
  document.querySelectorAll('.theme-opt').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.themePref === pref);
  });
  const wbFrame = document.getElementById('pluginWorkbenchFrame');
  if (wbFrame && wbFrame.contentWindow) {
    try {
      wbFrame.contentWindow.postMessage({ type: 'prismdock-theme', theme: effective }, '*');
    } catch {}
  }
  const drawerBody = document.getElementById('pluginDrawerBody');
  if (drawerBody && window.PrismDrawerHost) {
    window.PrismDrawerHost.syncContext(drawerBody, { theme: effective });
  }
  if (SESSION_TOKEN) {
    api('POST', '/api/embedded/theme', { theme: effective }).catch(() => {});
  }
}

async function setThemePreference(pref) {
  state.themePref = pref;
  try {
    localStorage.setItem('prism_dock_theme', pref);
  } catch {}
  applyTheme(pref);
  try {
    await api('PUT', '/api/settings', { theme: pref });
  } catch {}
  const labels = {
    light: '☀ 浅色模式',
    dark: '🌙 深色模式',
    system: `💻 跟随系统（当前：${systemMedia.matches ? '深色' : '浅色'}）`,
  };
  toast(`已切换为 ${labels[pref]}`);
}

systemMedia.addEventListener('change', () => {
  if (state.themePref === 'system') applyTheme('system');
});

// ---------------- Bootstrap & Polling ----------------

async function refreshBootstrap(silent = false) {
  try {
    const data = await api('GET', '/api/bootstrap');
    state.version = data.version || '';
    state.windowMode = data.window_mode || 'workbench';
    state.embedded = data.embedded || state.embedded;
    state.maxConcurrent = data.max_concurrent || 4;
    state.sameNetworkMax = data.same_network_max_concurrent || 1;
    state.bgSuspendEnabled = data.settings?.bg_suspend_enabled !== false;
    state.closeAction =
      data.settings?.close_action || (data.settings?.minimize_to_tray === false ? 'exit' : 'tray');
    state.minimizeToTray = state.closeAction === 'tray';
    state.embeddedDrawerPinned = Boolean(data.settings?.embedded_drawer_pinned);
    state.autoCheckUpdate = data.settings?.auto_check_update !== false;
    state.updateProxyId = data.settings?.update_proxy_id || 'auto';
    state.updateCustomProxy = data.settings?.update_custom_proxy || '';
    state.capabilities = data.capabilities || { proxy_pool: false, skill_studio: false };
    if (data.updater) {
      state.updater = data.updater;
    }
    if (data.engine_installer) {
      state.engineInstaller = data.engine_installer;
    }
    state.totalReclaimableMb = Number(data.total_reclaimable_mb || 0);
    state.pinLock = data.pin_lock || { enabled: false, locked: false };
    state.runningCount = data.running_count || 0;
    state.apps = data.apps || [];
    state.sortMetrics = data.sort_metrics || [];
    state.profiles = data.profiles || [];
    state.relays = data.relays || state.relays;
    state.engines = data.engines || [];
    state.plugins = data.plugins || [];
    state.pluginRegistries = data.plugin_registries || [];

    if (
      state.overviewSort.startsWith('metric:') &&
      !state.sortMetrics.some((m) => `metric:${m.id}` === state.overviewSort)
    ) {
      state.overviewSort = 'default';
    }
    if (state.overviewSort === 'quota_desc') {
      state.overviewSort = state.sortMetrics.some((m) => m.id === 'remaining_quota')
        ? 'metric:remaining_quota'
        : 'default';
    }

    if (data.settings?.theme && data.settings.theme !== state.themePref) {
      state.themePref = data.settings.theme;
      try { localStorage.setItem('prism_dock_theme', state.themePref); } catch {}
      applyTheme(state.themePref);
    }

    if (state.selectedProfileId && !state.profiles.some((p) => p.id === state.selectedProfileId)) {
      state.selectedProfileId = null;
    }
    if (state.tagFilter && !state.profiles.some((p) => (p.tags || []).includes(state.tagFilter))) {
      state.tagFilter = '';
    }

    document.body.classList.toggle('dock-mode', state.windowMode === 'dock' && !state.embedded.visible);
    document.body.classList.toggle('embedded-split', Boolean(state.embedded.visible));
    renderPinLockOverlay();
    await refreshPanels();
    renderAll();
    if (!silent) {
      const totalProxies = state.relays.summary.total_nodes ?? state.relays.nodes.length;
      const proxySuffix = state.capabilities.proxy_pool ? ` · ${totalProxies} 条代理节点` : '';
      addLog('ok', `PrismDock ${state.version} 就绪 · ${state.profiles.length} 个身份档案 · ${state.apps.length} 个应用插件${proxySuffix}`);
    }
  } catch (err) {
    addLog('err', `加载本地服务失败: ${err.message}`);
    toast(`加载失败: ${err.message}`);
  }
}

window.refreshBootstrap = refreshBootstrap;

async function refreshPanels() {
  try {
    let q = '';
    if (state.selectedProfileId) {
      q = `?profile_id=${encodeURIComponent(state.selectedProfileId)}`;
    } else if (state.appFilter && state.appFilter.startsWith('app:')) {
      const appId = state.appFilter.slice(4).trim();
      if (appId) q = `?app_id=${encodeURIComponent(appId)}`;
    }
    const data = await api('GET', `/api/plugins/panels${q}`);
    state.panels = data.panels || [];
  } catch {
    state.panels = [];
  }
}

function getSelectedProfile() {
  return state.profiles.find((p) => p.id === state.selectedProfileId) || null;
}

function getAppMeta(appId) {
  const key = String(appId || '').trim().toLowerCase();
  return state.apps.find((a) => a.target_app === key) || null;
}

// ---------------- Formatting & Badges ----------------

function shortHostFromUrl(rawUrl) {
  const s = String(rawUrl || '').trim();
  if (!s || s.startsWith('about:')) return '';
  try {
    const u = new URL(s.includes('://') ? s : `https://${s}`);
    return u.hostname || '';
  } catch {
    return s;
  }
}

function getProfileDisplayTarget(p) {
  if (p.engine_id !== 'webview2-embedded') return '独立真指纹';
  if (p.app_plugin?.name) return p.app_plugin.name;
  if (p.app_id) return p.app_id.toUpperCase();
  const host = shortHostFromUrl(p.home_url);
  return host || '通用网站';
}

function appPill(appId, opts = {}) {
  const key = String(appId || '').trim().toLowerCase();
  if (!key) {
    if (opts.forEmbedded) {
      const host = shortHostFromUrl(opts.homeUrl);
      return `<span class="app-pill app-web" title="${escapeHtml(opts.homeUrl || '通用网站容器')}">🌐 ${escapeHtml(host || '通用网站')}</span>`;
    }
    return '<span class="app-pill app-global">通用</span>';
  }
  if (key === 'global') {
    return '<span class="app-pill app-global">通用</span>';
  }
  const meta = getAppMeta(key);
  if (meta) {
    const color = meta.color || '#3b82f6';
    const badge = meta.badge || key.toUpperCase();
    return `<span class="app-pill" style="color:${escapeHtml(color)};background:${escapeHtml(color)}1f;border:1px solid ${escapeHtml(color)}44;">${escapeHtml(badge)}</span>`;
  }
  if (opts.missing) {
    return `<span class="app-pill app-missing" title="该身份绑定的应用插件尚未安装或已停用">⚠ 缺少插件: ${escapeHtml(key)}</span>`;
  }
  return `<span class="app-pill app-global">${escapeHtml(key.toUpperCase())}</span>`;
}

function engineBadge(engineId) {
  if (engineId === 'webview2-embedded') {
    return '<span class="engine-tag engine-embedded">⚡ 内置单窗</span>';
  }
  return '<span class="engine-tag engine-fp">🛡️ 真指纹</span>';
}

function usedToneClass(usedPct) {
  if (usedPct === null || usedPct === undefined || Number.isNaN(Number(usedPct))) return 'ok';
  const n = Number(usedPct);
  if (n >= 85) return 'danger';
  if (n >= 60) return 'warn';
  return 'ok';
}

function formatLocalReset(isoStr, precision = 'date') {
  if (!isoStr) return '-';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  const now = new Date();
  const yPrefix = d.getFullYear() !== now.getFullYear() ? `${d.getFullYear()}年` : '';
  const m = d.getMonth() + 1;
  const day = d.getDate();
  if (precision === 'datetime') {
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    return `${yPrefix}${m}月${day}日 ${hh}:${mm}`;
  }
  return `${yPrefix}${m}月${day}日`;
}

function formatUtcShort(isoStr) {
  return formatLocalReset(isoStr, 'datetime');
}

function renderMetersBoxHtml(meters) {
  if (!Array.isArray(meters) || meters.length === 0) return '';
  return `
    <div class="quota-box">
      ${meters
        .map((m) => {
          const usedPct = Math.max(0, Math.min(100, Number(m.used_pct || 0)));
          const tone = m.tone || usedToneClass(usedPct);
          let subText = '';
          if (m.sub_text) {
            subText = m.sub_text;
          } else if (m.never_expires) {
            subText = m.reset_prefix || '永久固定 · 不重置';
          } else if (m.resets_at) {
            subText = `${m.reset_prefix || '重置时间'}: ${formatLocalReset(m.resets_at, m.reset_precision || 'date')}`;
          }
          return `
            <div class="quota-meter-item" title="${escapeHtml(m.detail_text || m.value_text)}">
              <div class="quota-meter-head">
                <span class="quota-meter-label">${escapeHtml(m.label)}</span>
                <span class="quota-meter-val">${escapeHtml(m.value_text)}</span>
              </div>
              <div class="quota-bar-track"><div class="quota-bar-fill ${tone}" style="width:${usedPct}%"></div></div>
              ${subText ? `<div class="quota-meter-sub">${escapeHtml(subText)}</div>` : ''}
            </div>
          `;
        })
        .join('')}
    </div>
  `;
}

function renderKvRowsBoxHtml(kvRows) {
  if (!Array.isArray(kvRows) || kvRows.length === 0) return '';
  return `
    <div class="ov-kv-box">
      ${kvRows
        .map(
          (r) => `
          <div class="ov-kv-row" title="${escapeHtml(r.title || '')}">
            <span class="ov-kv-key">${escapeHtml(r.label)}</span>
            <span class="ov-kv-val ${r.tone ? `tone-${escapeHtml(r.tone)}` : ''}">${escapeHtml(r.value)}</span>
          </div>
        `
        )
        .join('')}
    </div>
  `;
}

function renderPluginBadgesHtml(p) {
  const badges = p.presentation?.card_badges || [];
  if (!Array.isArray(badges) || badges.length === 0) return '';
  return badges
    .slice(0, 2)
    .map(
      (b) =>
        `<span class="ov-plugin-badge tone-${escapeHtml(b.tone || 'default')}" title="${escapeHtml(b.title || '')}">${escapeHtml(b.text)}</span>`
    )
    .join('');
}

function renderDefaultCardSummary(p) {
  const isEmb = p.engine_id === 'webview2-embedded';
  const relay = p.relay;
  let exitText = '默认直连';
  if (relay) {
    const parts = [relay.exit_ip || relay.name, relay.region].filter(Boolean);
    exitText = parts.join(' · ');
  } else if (p.custom_proxy) {
    exitText = p.custom_proxy.replace(/^https?:\/\//, '');
  }
  const lastText = p.last_launched_at ? formatLocalReset(p.last_launched_at, 'datetime') : '尚未启动';

  if (isEmb) {
    const siteHost = shortHostFromUrl(p.app_plugin?.home_url || p.home_url) || '未配置入口网址';
    return `
      <div class="ov-default-summary">
        <div class="ov-summary-line">
          <span class="ov-summary-label">🌐 入口站点</span>
          <span class="ov-summary-val" title="${escapeHtml(p.app_plugin?.home_url || p.home_url || '')}">${escapeHtml(siteHost)}</span>
        </div>
        <div class="ov-summary-line">
          <span class="ov-summary-label">📡 网络出口</span>
          <span class="ov-summary-val" title="${escapeHtml(exitText)}">${escapeHtml(exitText)}</span>
        </div>
        <div class="ov-summary-line">
          <span class="ov-summary-label">🕒 上次使用</span>
          <span class="ov-summary-val">${escapeHtml(lastText)}</span>
        </div>
      </div>
    `;
  }

  const startDesc = p.start_urls?.length ? `${p.start_urls.length} 个启动页` : '自由多标签';
  return `
    <div class="ov-default-summary">
      <div class="ov-summary-line">
        <span class="ov-summary-label">🛡️ 指纹种子</span>
        <span class="ov-summary-val">Seed #${p.fingerprint_seed} · ${escapeHtml(startDesc)}</span>
      </div>
      <div class="ov-summary-line">
        <span class="ov-summary-label">📡 网络出口</span>
        <span class="ov-summary-val" title="${escapeHtml(exitText)}">${escapeHtml(exitText)}</span>
      </div>
      <div class="ov-summary-line">
        <span class="ov-summary-label">🕒 上次使用</span>
        <span class="ov-summary-val">${escapeHtml(lastText)}</span>
      </div>
    </div>
  `;
}

function renderCardSlotHtml(p, { isOverview = false } = {}) {
  if (p.app_plugin_missing) {
    if (!isOverview) return '';
    return `
      <div class="ov-missing-box" onclick="event.stopPropagation()">
        <div>⚠ 绑定插件 <code>${escapeHtml(p.app_id)}</code> 未安装或已停用，Cookie 与配置均完整保留。</div>
        <div><button class="btn btn-xs" onclick="openPluginCenterToStore()">🛒 前往插件中心安装</button></div>
      </div>
    `;
  }
  const slot = p.presentation?.card_slot || null;
  if (slot) {
    if (Array.isArray(slot.meters) && slot.meters.length > 0) {
      return renderMetersBoxHtml(slot.meters);
    }
    if (Array.isArray(slot.kv_rows) && slot.kv_rows.length > 0) {
      return renderKvRowsBoxHtml(slot.kv_rows);
    }
    if (slot.placeholder) {
      return isOverview ? `<div class="ov-quota-placeholder">${escapeHtml(slot.placeholder)}</div>` : '';
    }
  }
  return isOverview ? renderDefaultCardSummary(p) : '';
}

function renderFilterRow() {
  const row = document.getElementById('appFilterRow');
  if (!row) return;
  const items = [
    { id: 'ALL', label: '全部' },
    { id: 'embedded', label: '⚡ 内置单窗' },
    { id: 'fp', label: '🛡️ 真指纹' },
    ...state.apps.map((a) => ({
      id: `app:${a.target_app}`,
      label: a.name,
      color: a.color,
    })),
  ];
  row.innerHTML = items
    .map((it) => {
      const dot = it.color
        ? `<span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:${escapeHtml(it.color)};margin-right:4px;"></span>`
        : '';
      return `<button class="chip ${state.appFilter === it.id ? 'active' : ''}" data-filter="${escapeHtml(it.id)}" onclick="setAppFilter('${escapeHtml(it.id)}')">${dot}${escapeHtml(it.label)}</button>`;
    })
    .join('');
}

// ---------------- Rendering ----------------

function renderAll() {
  renderHeaderStatus();
  renderFilterRow();
  renderSidebar();
  renderWorkspace();
  renderPluginDrawer();
  renderLogs();
}

function renderHeaderStatus() {
  const pill = document.getElementById('engineStatusPill');
  const fpEngine = state.engines.find((e) => e.engine_id === 'fingerprint-chromium');
  if (fpEngine?.available && state.embedded.supported) {
    pill.textContent = '✓ 双引擎就绪（内置单窗 + 真指纹）';
    pill.className = 'engine-status-pill';
  } else if (fpEngine?.available) {
    pill.textContent = '✓ Chromium 真指纹内核就绪';
    pill.className = 'engine-status-pill';
  } else if (state.embedded.supported) {
    pill.textContent = '✓ 内置单窗就绪 · 点击安装真指纹内核';
    pill.className = 'engine-status-pill';
    pill.style.cursor = 'pointer';
    pill.title = '点击打开系统设置一键在线安装独立防指纹浏览器内核';
    pill.onclick = () => openSettingsToEngine();
  } else {
    pill.textContent = '⚠ 未检测到内核，请运行 download_engine.py';
    pill.className = 'engine-status-pill err';
  }

  const updBtn = document.getElementById('btnUpdateBadge');
  const updSide = document.getElementById('settingsUpdateBadge');
  const hasUpd = Boolean(state.updater?.has_update && state.updater?.latest_version);
  if (updBtn) {
    updBtn.style.display = hasUpd ? 'inline-flex' : 'none';
    if (hasUpd) {
      updBtn.textContent =
        state.updater.state === 'ready'
          ? `🚀 安装 v${state.updater.latest_version}`
          : `⬆ 新版本 v${state.updater.latest_version}`;
    }
  }
  if (updSide) {
    updSide.style.display = hasUpd ? 'inline-block' : 'none';
    if (hasUpd) updSide.textContent = `v${state.updater.latest_version}`;
  }

  const lockBtn = document.getElementById('btnLockPin');
  if (lockBtn) {
    lockBtn.style.display = state.pinLock?.enabled ? 'inline-flex' : 'none';
  }

  const retBtn = document.getElementById('btnReturnWorkbench');
  if (retBtn) {
    retBtn.style.display = state.embedded.visible ? 'inline-flex' : 'none';
  }

  const modeBtn = document.getElementById('btnWindowMode');
  modeBtn.style.display = state.embedded.visible ? 'none' : 'inline-flex';
  modeBtn.textContent = state.windowMode === 'dock' ? '🧱 展开工作台' : '📌 左侧停靠';

  const pool = document.getElementById('poolPill');
  pool.textContent = `运行 ${state.runningCount} / ${state.maxConcurrent} · 同IP≤${state.sameNetworkMax}`;
  pool.className = 'pool-pill' + (state.runningCount >= state.maxConcurrent ? ' warn' : '');

  const sum = state.relays.summary || {};
  const totalN = sum.total_nodes ?? state.relays.nodes.length;
  const okN = sum.healthy_nodes ?? sum.healthy_vps ?? 0;

  const plgUpdList = state.pluginCatalog?.updates_available || [];
  const plgUpdCnt = plgUpdList.length;
  const plgTopBtn = document.getElementById('btnPluginUpdateBadge');
  if (plgTopBtn) {
    plgTopBtn.style.display = plgUpdCnt > 0 ? 'inline-flex' : 'none';
    if (plgUpdCnt > 0) {
      plgTopBtn.textContent = `🧩 ${plgUpdCnt} 插件可更新`;
      plgTopBtn.title = `可更新插件：${plgUpdList.map((u) => `${u.name} v${u.version}`).join('、')}`;
    }
  }

  const plgUpdSide = document.getElementById('pluginUpdateBadge');
  const plgBadge = document.getElementById('pluginBadge');
  if (plgUpdSide) {
    plgUpdSide.style.display = plgUpdCnt > 0 ? 'inline-block' : 'none';
    if (plgUpdCnt > 0) {
      plgUpdSide.textContent = `⬆ ${plgUpdCnt} 更新`;
      plgUpdSide.title = `可更新插件：${plgUpdList.map((u) => `${u.name} v${u.version}`).join('、')}`;
    }
  }
  if (plgBadge) {
    plgBadge.style.display = plgUpdCnt > 0 ? 'none' : 'inline-block';
    plgBadge.textContent = `${state.plugins.filter((p) => p.enabled).length} 启用`;
  }

  const mountEl = document.getElementById('pluginUiMounts');
  if (mountEl) {
    const uiPlugins = state.plugins.filter((p) => p.enabled && p.ui_entry);
    mountEl.innerHTML = uiPlugins
      .map((p) => {
        let badgeHtml = '';
        if (Array.isArray(p.capabilities) && p.capabilities.includes('proxy_provider')) {
          const okColor = totalN > 0 && okN === totalN ? 'var(--green)' : 'var(--accent-text)';
          badgeHtml = `<span class="badge-count" style="color:${okColor};">${okN}/${totalN}</span>`;
        } else if (p.is_private) {
          badgeHtml = '<span class="badge-count">私有</span>';
        }
        return `
        <button class="footer-btn" onclick="openPluginWorkbench('${escapeHtml(p.id)}')">
          <span>${escapeHtml(p.ui_icon || '🧩')}</span>
          <span>${escapeHtml(p.ui_label || p.name)}</span>
          ${badgeHtml}
        </button>
      `;
      })
      .join('');
  }

  const drawer = document.getElementById('pluginDrawer');
  drawer.classList.toggle('hidden', !state.pluginDrawerOpen);
}

function getFilteredProfiles({ includeTag = true } = {}) {
  const q = (document.getElementById('searchInput')?.value || '').trim().toLowerCase();
  return state.profiles.filter((p) => {
    if (state.appFilter === 'embedded' && p.engine_id !== 'webview2-embedded') return false;
    if (state.appFilter === 'fp' && p.engine_id === 'webview2-embedded') return false;
    if (state.appFilter.startsWith('app:')) {
      const target = state.appFilter.slice(4);
      const bound = (p.app_id || '').toLowerCase();
      if (bound !== target && !(p.apps || []).includes(target)) return false;
    }
    if (includeTag && state.tagFilter) {
      if (!(p.tags || []).includes(state.tagFilter)) return false;
    }
    if (q) {
      const hay = `${p.name} ${p.email} ${p.project} ${p.notes} ${p.id} ${p.app_id || ''} ${(p.tags || []).join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function getProfileMetricSortValue(p, metricId) {
  const vals = p?.presentation?.sort_values;
  if (vals && vals[metricId] !== undefined && vals[metricId] !== null && !Number.isNaN(Number(vals[metricId]))) {
    return Number(vals[metricId]);
  }
  return null;
}

function sortOverviewProfiles(list) {
  const arr = [...list];
  const mode = state.overviewSort || 'default';
  if (mode.startsWith('metric:')) {
    const metricId = mode.slice('metric:'.length);
    const meta = state.sortMetrics.find((m) => m.id === metricId);
    const asc = meta?.direction === 'asc';
    arr.sort((a, b) => {
      const sa = getProfileMetricSortValue(a, metricId);
      const sb = getProfileMetricSortValue(b, metricId);
      if (sa === null && sb === null) return (b.running ? 1 : 0) - (a.running ? 1 : 0);
      if (sa === null) return 1;
      if (sb === null) return -1;
      if (sa !== sb) return asc ? sa - sb : sb - sa;
      return (b.running ? 1 : 0) - (a.running ? 1 : 0);
    });
  } else if (mode === 'running_first') {
    arr.sort((a, b) => {
      const ra = (a.embedded_active ? 3 : a.running ? 2 : a.embedded_suspended ? 1 : 0);
      const rb = (b.embedded_active ? 3 : b.running ? 2 : b.embedded_suspended ? 1 : 0);
      if (rb !== ra) return rb - ra;
      return String(b.last_launched_at || '').localeCompare(String(a.last_launched_at || ''));
    });
  } else if (mode === 'recent') {
    arr.sort((a, b) => String(b.last_launched_at || '').localeCompare(String(a.last_launched_at || '')));
  } else if (mode === 'storage_desc') {
    arr.sort((a, b) => Number(b.storage?.total_mb || 0) - Number(a.storage?.total_mb || 0));
  } else if (mode === 'name_asc') {
    arr.sort((a, b) => String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN'));
  }
  return arr;
}

function getCurrentFilterTitle() {
  if (state.appFilter === 'ALL') return '全部身份总览';
  if (state.appFilter === 'embedded') return '⚡ 内置单窗身份';
  if (state.appFilter === 'fp') return '🛡️ 独立防指纹身份';
  if (state.appFilter.startsWith('app:')) {
    const appId = state.appFilter.slice(4);
    const meta = getAppMeta(appId);
    return `${meta?.name || appId.toUpperCase()} 身份总览`;
  }
  return '身份总览';
}

function onSearchInput() {
  renderSidebar();
  if (!state.selectedProfileId) {
    renderWorkspace();
  }
}

function setOverviewSort(mode) {
  state.overviewSort = mode || 'default';
  try {
    localStorage.setItem('prism_dock_overview_sort', state.overviewSort);
  } catch {}
  renderWorkspace();
}

function setTagFilter(tag) {
  state.tagFilter = state.tagFilter === tag ? '' : (tag || '');
  renderSidebar();
  renderWorkspace();
  const drawerBody = document.getElementById('pluginDrawerBody');
  if (drawerBody && window.PrismDrawerHost) {
    window.PrismDrawerHost.syncContext(drawerBody, { tagFilter: state.tagFilter });
  }
}

async function clearProfileSelection() {
  state.selectedProfileId = null;
  await refreshPanels();
  renderAll();
}

async function inspectProfileDetail(id) {
  state.selectedProfileId = id;
  if (state.embedded.visible) {
    await setEmbeddedViewVisible(false);
  }
  await refreshPanels();
  renderAll();
}

function renderSidebar() {
  const list = document.getElementById('profileList');
  const filtered = getFilteredProfiles();

  if (filtered.length === 0) {
    list.innerHTML = `
      <div style="padding:26px 12px;text-align:center;color:var(--text-muted);font-size:12px;">
        暂无匹配身份档案<br/>
        <button class="btn btn-primary btn-sm" style="margin-top:10px;" onclick="openProfileModal()">➕ 新建第一个身份</button>
      </div>
    `;
    return;
  }

  list.innerHTML = filtered
    .map((p, idx) => {
      const isEmb = p.engine_id === 'webview2-embedded';
      const relay = p.relay;
      let proxyTag = '<span class="meta-tag">直连/默认</span>';
      if (relay) {
        proxyTag = `<span class="meta-tag ${relay.healthy ? 'ok' : ''}">${escapeHtml(relay.name)}</span>`;
      } else if (p.custom_proxy) {
        proxyTag = `<span class="meta-tag ok" title="${escapeHtml(p.custom_proxy)}">独立代理</span>`;
      } else if (p.relay_plugin_missing) {
        proxyTag = '<span class="meta-tag" style="color:var(--amber);" title="原绑定代理池节点待恢复：请安装「代理配置与巡检」插件">⚠ 需代理插件</span>';
      }

      const appBadgeHtml = isEmb
        ? appPill(p.app_id, { forEmbedded: true, homeUrl: p.home_url, missing: p.app_plugin_missing })
        : '';
      const pluginBadgesHtml = renderPluginBadgesHtml(p);
      const userTagsHtml = (p.tags || [])
        .slice(0, 3)
        .map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`)
        .join('');
      const pendingCookieHtml = p.has_pending_cookies
        ? '<span class="meta-tag ok" title="已导入 Cookie，下次打开内置会话自动注入">🍪 待注入</span>'
        : '';
      const suspendedHtml = p.embedded_suspended
        ? '<span class="meta-tag" title="后台 WebView2 已原生静默休眠（零心跳/省内存），点击秒恢复">💤 休眠保活</span>'
        : '';

      const storageMb = p.storage?.total_mb ?? 0;

      // Plugin-driven compact card slot for sidebar (meters / kv_rows if provided)
      const slotHtml = renderCardSlotHtml(p, { isOverview: false });

      const appDisplayName = getProfileDisplayTarget(p);
      let quickBtns = '';
      if (isEmb) {
        if (p.app_plugin_missing) {
          quickBtns = `<button class="btn btn-xs" onclick="openPluginCenterToStore()">🛒 安装插件</button>`;
        } else {
          quickBtns = p.embedded_running
            ? `<button class="btn btn-xs btn-green" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">${p.embedded_active && state.embedded.visible ? '● 当前会话中' : '⚡ 秒切进入'}</button>
               <button class="btn btn-xs btn-danger" onclick="closeEmbeddedProfile('${escapeHtml(p.id)}')">⏹ 释放</button>`
            : `<button class="btn btn-xs btn-primary" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">⚡ 打开 ${escapeHtml(appDisplayName)}</button>`;
        }
      } else {
        quickBtns = p.running
          ? `<button class="btn btn-xs btn-green" onclick="focusProfile('${escapeHtml(p.id)}')">🎯 置顶贴齐</button>
             <button class="btn btn-xs btn-danger" onclick="closeProfile('${escapeHtml(p.id)}')">⏹ 关闭</button>`
          : `<button class="btn btn-xs btn-primary" onclick="launchProfile('${escapeHtml(p.id)}')">🛡️ 启动真指纹</button>`;
      }

      const editBtn = `<button class="btn btn-xs card-config-btn" title="编辑此身份配置、代理与 Cookie 导入" onclick="openProfileModal('${escapeHtml(p.id)}')">⚙ 配置</button>`;

      return `
        <div class="acc-card ${p.id === state.selectedProfileId ? 'selected' : ''}" onclick="selectProfile('${escapeHtml(p.id)}')">
          <div class="acc-top">
            <div class="acc-name-wrap">
              <span class="status-dot ${p.running ? 'running' : ''}"></span>
              <span class="acc-name" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</span>
            </div>
            <span style="font-family:var(--font-mono);font-size:10px;color:var(--text-muted);">Alt+${idx + 1}</span>
          </div>
          <div class="acc-meta">
            <div class="acc-tags">
              ${engineBadge(p.engine_id)}
              ${appBadgeHtml}
              ${proxyTag}
              ${pluginBadgesHtml}
              ${suspendedHtml}
              ${pendingCookieHtml}
              ${userTagsHtml}
            </div>
            <span>${storageMb} MB</span>
          </div>
          ${slotHtml}
          <div class="acc-quick-row" onclick="event.stopPropagation()">
            <div class="acc-quick-left">${quickBtns}</div>
            ${editBtn}
          </div>
        </div>
      `;
    })
    .join('');
}

function renderPluginDetailSections(p) {
  window.__detailChipActions = [];
  const parts = [];
  if (p.app_plugin_missing) {
    parts.push(`
      <div class="section-card" style="border-color:rgba(245,158,11,0.45);">
        <div class="section-title">
          <span style="color:var(--amber);">⚠ 绑定的应用插件尚未安装或已停用（${escapeHtml(p.app_id)}）</span>
          <button class="btn btn-xs btn-primary" onclick="openPluginCenterToStore()">🛒 前往插件中心安装</button>
        </div>
        <div style="font-size:12px;color:var(--text-secondary);line-height:1.55;">
          该身份原有的浏览器沙箱、Cookie、代理绑定与分组标签均完整保存在本地 <code>data/</code> 目录中。通过插件中心（在线商店或本地 .zip）安装并启用对应插件后即可立即恢复完整功能。
        </div>
      </div>
    `);
  }

  const sections = p.presentation?.detail_sections || [];
  for (const sec of sections) {
    let rightMeta = '';
    if (sec.workbench_plugin_id) {
      rightMeta = `<button style="font-size:11px;color:var(--accent-text);" onclick="openPluginWorkbench('${escapeHtml(sec.workbench_plugin_id)}')">${escapeHtml(sec.workbench_label || '管理 →')}</button>`;
    } else if (sec.captured_at) {
      rightMeta = `<span>同步于 ${escapeHtml(formatLocalReset(sec.captured_at, 'datetime'))}</span>`;
    } else if (sec.badge) {
      rightMeta = `<span class="meta-tag">${escapeHtml(sec.badge)}</span>`;
    } else if (sec.subtitle) {
      rightMeta = `<span>${escapeHtml(sec.subtitle)}</span>`;
    }

    if (sec.type === 'meters' && Array.isArray(sec.meters) && sec.meters.length > 0) {
      parts.push(`
        <div class="section-card">
          <div class="section-title">
            <span>${escapeHtml(sec.title)}</span>
            ${rightMeta}
          </div>
          <div class="info-grid" style="grid-template-columns:repeat(${Math.min(sec.meters.length, 2)}, minmax(0,1fr));">
            ${sec.meters
              .map((m) => {
                const usedPct = Math.max(0, Math.min(100, Number(m.used_pct || 0)));
                const tone = m.tone || usedToneClass(usedPct);
                let subLine = '';
                if (m.sub_text) {
                  subLine = m.sub_text;
                } else if (m.never_expires) {
                  subLine = m.reset_prefix || '永久固定 · 不重置';
                } else if (m.resets_at) {
                  subLine = `${m.reset_prefix || '重置时间'}：${formatLocalReset(m.resets_at, m.reset_precision || 'datetime')}`;
                }
                const exactLine =
                  m.limit > 0
                    ? `${Number(m.used || 0).toLocaleString()} / ${Number(m.limit).toLocaleString()}`
                    : (m.detail_text || '');
                return `
                  <div class="stat-box" style="gap:7px;">
                    <div class="stat-label">
                      <span style="font-weight:600;color:var(--text-primary);">${escapeHtml(m.label)}</span>
                      <span class="meta-tag ${tone === 'danger' ? 'err' : tone === 'ok' ? 'ok' : ''}">${escapeHtml(m.value_text)}</span>
                    </div>
                    <div class="quota-bar-track" style="height:7px;">
                      <div class="quota-bar-fill ${tone}" style="width:${usedPct}%"></div>
                    </div>
                    ${exactLine ? `<div class="stat-val" style="font-size:11.6px;">${escapeHtml(exactLine)}</div>` : ''}
                    ${subLine ? `<div class="stat-sub">${escapeHtml(subLine)}</div>` : ''}
                  </div>
                `;
              })
              .join('')}
          </div>
        </div>
      `);
    } else if (sec.type === 'kv' && Array.isArray(sec.kv_rows) && sec.kv_rows.length > 0) {
      parts.push(`
        <div class="section-card">
          <div class="section-title">
            <span>${escapeHtml(sec.title)}</span>
            ${rightMeta}
          </div>
          <div class="info-grid">
            ${sec.kv_rows
              .map(
                (r) => `
                <div class="stat-box">
                  <div class="stat-label"><span>${escapeHtml(r.label)}</span></div>
                  <div class="stat-val">${escapeHtml(r.value)}</div>
                  ${r.sub ? `<div class="stat-sub">${escapeHtml(r.sub)}</div>` : ''}
                </div>
              `
              )
              .join('')}
          </div>
        </div>
      `);
    } else if (sec.type === 'chips') {
      const items = Array.isArray(sec.items) ? sec.items : [];
      const chipsHtml =
        items.length > 0
          ? items
              .map((it) => {
                const idx = window.__detailChipActions.length;
                window.__detailChipActions.push({
                  plugin_id: sec.plugin_id,
                  copy_text: it.copy_text ?? '',
                  toast: it.toast || '',
                  action_id: it.action_id || '',
                  payload: it.payload || {},
                  label: it.label || '',
                });
                return `<button class="skill-cap" onclick="onDetailChipClick(${idx})" title="${escapeHtml(it.title || it.label || '')}">${escapeHtml(it.label || '')}</button>`;
              })
              .join('')
          : `<span style="font-size:12px;color:var(--text-muted);">${escapeHtml(sec.empty_text || '暂无内容')}</span>`;
      parts.push(`
        <div class="section-card">
          <div class="section-title">
            <span>${escapeHtml(sec.title)}</span>
            ${rightMeta}
          </div>
          <div class="skill-capsules">${chipsHtml}</div>
        </div>
      `);
    } else if (sec.body) {
      parts.push(`
        <div class="section-card">
          <div class="section-title">
            <span>${escapeHtml(sec.title)}</span>
            ${rightMeta}
          </div>
          <div style="font-size:12px;color:var(--text-secondary);line-height:1.55;">${escapeHtml(sec.body)}</div>
        </div>
      `);
    }
  }
  return parts.join('');
}

function renderOverviewWorkspace(topbar, body) {
  const baseList = getFilteredProfiles({ includeTag: false });
  const filtered = sortOverviewProfiles(getFilteredProfiles({ includeTag: true }));
  const runningInView = filtered.filter((p) => p.running).length;
  const title = getCurrentFilterTitle();

  // Aggregate tag counts across current category filter
  const tagCounts = new Map();
  for (const p of baseList) {
    for (const t of p.tags || []) {
      const clean = String(t || '').trim();
      if (!clean) continue;
      tagCounts.set(clean, (tagCounts.get(clean) || 0) + 1);
    }
  }
  const tagEntries = [...tagCounts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'));

  const pluginSortOptions = state.sortMetrics
    .map(
      (m) =>
        `<option value="metric:${escapeHtml(m.id)}" ${state.overviewSort === `metric:${m.id}` ? 'selected' : ''}>${escapeHtml(m.label)}</option>`
    )
    .join('');

  topbar.innerHTML = `
    <div class="active-identity">
      <div class="active-identity-row1">
        <span>${escapeHtml(title)}</span>
        <span class="meta-tag">${filtered.length} 个身份</span>
        ${runningInView > 0 ? `<span class="meta-tag ok">● 运行中 ${runningInView}</span>` : ''}
        ${state.tagFilter ? `<span class="meta-tag" style="color:var(--accent-text);border-color:var(--accent-border);">🏷 ${escapeHtml(state.tagFilter)}</span>` : ''}
      </div>
      <div class="active-identity-row2">
        <span>点击卡片按钮可直接启动或秒切会话，点击卡片本体查看完整隔离体检与插件状态；点击左侧分类或标签可快速筛选。</span>
      </div>
    </div>
    <div class="topbar-actions">
      <select class="overview-sort-select" onchange="setOverviewSort(this.value)" title="总览卡片排序方式">
        <option value="default" ${state.overviewSort === 'default' ? 'selected' : ''}>默认排序</option>
        ${pluginSortOptions}
        <option value="running_first" ${state.overviewSort === 'running_first' ? 'selected' : ''}>🟢 运行中优先</option>
        <option value="recent" ${state.overviewSort === 'recent' ? 'selected' : ''}>🕒 最近使用优先</option>
        <option value="storage_desc" ${state.overviewSort === 'storage_desc' ? 'selected' : ''}>📦 磁盘占用高 → 低</option>
        <option value="name_asc" ${state.overviewSort === 'name_asc' ? 'selected' : ''}>🔤 名称 A → Z</option>
      </select>
      <button class="btn btn-sm btn-primary" onclick="openProfileModal()">➕ 新建身份</button>
      <button class="btn btn-sm ${state.pluginDrawerOpen ? 'active-toggle' : ''}" onclick="togglePluginDrawer()">🧩 插件抽屉</button>
    </div>
  `;

  if (state.profiles.length === 0) {
    body.innerHTML = `
      <div class="empty-state">
        <div style="font-size:34px;">◈</div>
        <h3>尚未创建身份档案</h3>
        <p style="color:var(--text-secondary);max-width:480px;line-height:1.6;">
          日常高频站点可选择「⚡ 内置单窗」（支持通用网站容器或按需安装的应用插件）；高风控重要账号可选择「🛡️ 独立防指纹浏览器」获得 C++ 硬件隔离与自由多标签浏览。
        </p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center;">
          <button class="btn btn-primary" onclick="openProfileModal()">➕ 创建首个身份档案</button>
          <button class="btn" onclick="openPluginCenterToStore()">🛒 浏览插件中心</button>
        </div>
      </div>
    `;
    return;
  }

  const tagBarHtml =
    tagEntries.length > 0
      ? `
      <div class="overview-tag-bar">
        <span class="overview-tag-label">🏷 分组标签：</span>
        <button class="ov-tag-chip ${!state.tagFilter ? 'active' : ''}" onclick="setTagFilter('')">全部 (${baseList.length})</button>
        ${tagEntries
          .map(
            ([tag, cnt]) =>
              `<button class="ov-tag-chip ${state.tagFilter === tag ? 'active' : ''}" data-tag="${escapeHtml(tag)}" onclick="setTagFilter(this.dataset.tag)">#${escapeHtml(tag)} <span class="ov-tag-cnt">${cnt}</span></button>`
          )
          .join('')}
      </div>
    `
      : '';

  if (filtered.length === 0) {
    body.innerHTML = `
      ${tagBarHtml}
      <div class="empty-state">
        <div style="font-size:28px;">🔍</div>
        <h3>当前筛选条件下暂无匹配身份</h3>
        <p style="color:var(--text-secondary);">可以清空左侧搜索词、切换分类或重置标签筛选。</p>
        <div style="display:flex;gap:8px;">
          ${state.tagFilter ? '<button class="btn btn-sm" onclick="setTagFilter(\'\')">清除标签筛选</button>' : ''}
          ${state.appFilter !== 'ALL' ? '<button class="btn btn-sm" onclick="setAppFilter(\'ALL\')">查看全部身份</button>' : ''}
          <button class="btn btn-sm btn-primary" onclick="openProfileModal()">➕ 新建身份</button>
        </div>
      </div>
    `;
    return;
  }

  const cardsHtml = filtered
    .map((p) => {
      const isEmb = p.engine_id === 'webview2-embedded';
      const relay = p.relay;
      let proxyTag = '<span class="meta-tag">默认直连</span>';
      if (relay) {
        proxyTag = `<span class="meta-tag ${relay.healthy ? 'ok' : ''}" title="${escapeHtml(relay.url)}">${escapeHtml(relay.name)}</span>`;
      } else if (p.custom_proxy) {
        proxyTag = `<span class="meta-tag ok" title="${escapeHtml(p.custom_proxy)}">独立代理</span>`;
      } else if (p.relay_plugin_missing) {
        proxyTag = '<span class="meta-tag" style="color:var(--amber);" title="原绑定代理池节点待恢复：请安装「代理配置与巡检」插件">⚠ 需代理插件</span>';
      }

      const appBadgeHtml = isEmb
        ? appPill(p.app_id, { forEmbedded: true, homeUrl: p.home_url, missing: p.app_plugin_missing })
        : '';
      const pluginBadgesHtml = renderPluginBadgesHtml(p);
      const appDisplayName = getProfileDisplayTarget(p);
      const userTagsHtml = (p.tags || [])
        .map(
          (t) =>
            `<span class="tag-chip ov-inline-tag ${state.tagFilter === t ? 'active' : ''}" data-tag="${escapeHtml(t)}" onclick="event.stopPropagation();setTagFilter(this.dataset.tag)" title="点击按此标签筛选">#${escapeHtml(t)}</span>`
        )
        .join('');

      const suspendedHtml = p.embedded_suspended ? '<span class="meta-tag">💤 休眠</span>' : '';
      const cookieHtml = p.has_pending_cookies ? '<span class="meta-tag ok">🍪 待注入</span>' : '';
      const storageMb = p.storage?.total_mb ?? 0;

      const cardSlotBlock = renderCardSlotHtml(p, { isOverview: true });

      let actionBtns = '';
      if (isEmb) {
        if (p.app_plugin_missing) {
          actionBtns = `<button class="btn btn-xs" onclick="openPluginCenterToStore()">🛒 安装插件</button>`;
        } else {
          actionBtns = p.embedded_running
            ? `<button class="btn btn-xs btn-green" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">${p.embedded_active && state.embedded.visible ? '● 会话中' : '⚡ 秒切进入'}</button>
               <button class="btn btn-xs btn-danger" onclick="closeEmbeddedProfile('${escapeHtml(p.id)}')">⏹ 释放</button>`
            : `<button class="btn btn-xs btn-primary" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">⚡ 打开 ${escapeHtml(appDisplayName)}</button>`;
        }
      } else {
        actionBtns = p.running
          ? `<button class="btn btn-xs btn-green" onclick="focusProfile('${escapeHtml(p.id)}')">🎯 置顶贴齐</button>
             <button class="btn btn-xs btn-danger" onclick="closeProfile('${escapeHtml(p.id)}')">⏹ 关闭</button>`
          : `<button class="btn btn-xs btn-primary" onclick="launchProfile('${escapeHtml(p.id)}')">🛡️ 启动真指纹</button>`;
      }

      const subLine = [p.email, p.notes].filter(Boolean).join(' · ');

      return `
        <div class="ov-card ${p.running ? 'is-running' : ''}" onclick="inspectProfileDetail('${escapeHtml(p.id)}')">
          <div class="ov-card-head">
            <div class="ov-card-title-wrap">
              <span class="status-dot ${p.running ? 'running' : ''}"></span>
              <span class="ov-card-name" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</span>
            </div>
            <span class="ov-card-size">${storageMb} MB</span>
          </div>
          ${subLine ? `<div class="ov-card-sub" title="${escapeHtml(subLine)}">${escapeHtml(subLine)}</div>` : ''}
          <div class="ov-card-meta">
            ${engineBadge(p.engine_id)}
            ${appBadgeHtml}
            ${proxyTag}
            ${pluginBadgesHtml}
            ${suspendedHtml}
            ${cookieHtml}
            ${userTagsHtml}
          </div>
          <div class="ov-card-quota">${cardSlotBlock}</div>
          <div class="ov-card-foot" onclick="event.stopPropagation()">
            <div class="ov-card-foot-left">${actionBtns}</div>
            <div class="ov-card-foot-right">
              <button class="btn btn-xs" onclick="openProfileModal('${escapeHtml(p.id)}')" title="编辑身份配置与 Cookie">⚙ 配置</button>
            </div>
          </div>
        </div>
      `;
    })
    .join('');

  body.innerHTML = `
    ${tagBarHtml}
    <div class="overview-grid">${cardsHtml}</div>
  `;
}

function renderWorkspace() {
  const topbar = document.getElementById('workspaceTopbar');
  const body = document.getElementById('workspaceBody');
  const p = getSelectedProfile();

  if (!p) {
    renderOverviewWorkspace(topbar, body);
    return;
  }

  const isEmb = p.engine_id === 'webview2-embedded';
  const appMeta = isEmb ? (p.app_plugin || getAppMeta(p.app_id)) : null;
  const appDisplayName = getProfileDisplayTarget(p);
  const relay = p.relay;

  let relayLabel = '未绑定独立出口（走系统默认）';
  let proxyBoxTitle = '未绑定（系统默认）';
  let proxyBoxSub = state.capabilities.proxy_pool
    ? '可在「⚙ 编辑配置」中选择代理池节点或填写独立代理'
    : '可在「⚙ 编辑配置」中填写独立代理地址';
  if (relay) {
    relayLabel = `${relay.name} (${relay.exit_ip || relay.url}${relay.healthy ? ` · ${relay.latency_ms}ms` : ''})`;
    proxyBoxTitle = `${relay.name} · ${relay.url}`;
    proxyBoxSub = relay.exit_ip ? `${relay.exit_ip} (${relay.region || '-'})` : (relay.region || '待测活');
  } else if (p.custom_proxy) {
    relayLabel = `独立代理 (${p.custom_proxy})`;
    proxyBoxTitle = p.custom_proxy;
    proxyBoxSub = '独立手动代理地址（可在编辑弹窗测试连接）';
  } else if (p.relay_plugin_missing) {
    relayLabel = '原绑定代理池节点待恢复（需安装代理插件）';
    proxyBoxTitle = '⚠ 原绑代理池节点待恢复';
    proxyBoxSub = '原绑定记录已保留：请前往插件中心安装「代理配置与巡检」插件，或在配置中改填独立代理';
  }

  const primaryActionBtns = isEmb
    ? p.app_plugin_missing
      ? `<button class="btn btn-sm btn-primary" onclick="openPluginCenterToStore()">🛒 安装 ${escapeHtml(p.app_id)} 插件</button>`
      : p.embedded_running
        ? `<button class="btn btn-sm btn-green" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">⚡ 进入 ${escapeHtml(appDisplayName)}</button>
           <button class="btn btn-sm btn-danger" onclick="closeEmbeddedProfile('${escapeHtml(p.id)}')">⏹ 关闭内置会话</button>`
        : `<button class="btn btn-sm btn-primary" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">⚡ 内置打开 ${escapeHtml(appDisplayName)}</button>`
    : p.running
      ? `<button class="btn btn-sm btn-green" onclick="focusProfile('${escapeHtml(p.id)}')">🎯 置顶并贴齐右侧</button>
         <button class="btn btn-sm btn-danger" onclick="closeProfile('${escapeHtml(p.id)}')">⏹ 关闭窗口</button>`
      : `<button class="btn btn-sm btn-primary" onclick="launchProfile('${escapeHtml(p.id)}')">🛡️ 启动独立防指纹浏览器</button>`;

  const tagsRow = (p.tags || []).map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`).join('');

  topbar.innerHTML = `
    <div class="active-identity">
      <div class="active-identity-row1">
        <button class="btn btn-xs" onclick="clearProfileSelection()" title="返回身份总览卡片网格">← 总览</button>
        ${engineBadge(p.engine_id)}
        ${isEmb ? appPill(p.app_id, { forEmbedded: true, homeUrl: p.home_url, missing: p.app_plugin_missing }) : ''}
        <span>${escapeHtml(p.name)}</span>
        ${renderPluginBadgesHtml(p)}
        ${tagsRow}
        ${p.running ? '<span class="meta-tag ok">● 运行中</span>' : '<span class="meta-tag">休眠 · 零内存</span>'}
      </div>
      <div class="active-identity-row2">
        <span>${escapeHtml(p.email || '未填写邮箱备注')}</span>
        <span>·</span>
        <span>${isEmb ? `${escapeHtml(appDisplayName)} 专属容器` : `Seed #${p.fingerprint_seed}`}</span>
        <span>·</span>
        <span>${escapeHtml(relayLabel)}</span>
      </div>
    </div>
    <div class="topbar-actions">
      ${primaryActionBtns}
      <button class="btn btn-sm" onclick="pruneProfileCache('${escapeHtml(p.id)}')" ${p.running ? 'disabled title="请先关闭会话再瘦身"' : ''}>
        🧹 缓存瘦身 (${p.storage?.reclaimable_mb ?? 0} MB)
      </button>
      <button class="btn btn-sm" onclick="openProfileModal('${escapeHtml(p.id)}')">⚙ 编辑配置</button>
      <button class="btn btn-sm ${state.pluginDrawerOpen ? 'active-toggle' : ''}" onclick="togglePluginDrawer()">🧩 插件抽屉</button>
    </div>
  `;

  const tzDisplay = p.custom_timezone || relay?.timezone || '自动按出口 IP 对齐';

  // Custom fields / secrets box (only shown if relevant)
  const declaredSecretFields = (appMeta?.custom_fields || []).filter((f) => f.type === 'secret');
  const showSecretStat = isEmb ? declaredSecretFields.length > 0 : p.has_api_key;
  const secretStatHtml = showSecretStat
    ? `<div class="stat-box">
         <div class="stat-label"><span>DPAPI 加密凭据</span><span class="meta-tag ${p.has_api_key ? 'ok' : ''}">${p.has_api_key ? '已加密' : '未设置'}</span></div>
         <div class="stat-val">${escapeHtml(p.has_api_key ? p.api_key_masked : '未绑定专属 Key')}</div>
         <div class="stat-sub">Windows CryptProtectData 零明文落盘</div>
       </div>`
    : `<div class="stat-box">
         <div class="stat-label"><span>${isEmb ? '专属入口网址' : '默认启动页'}</span><span class="meta-tag">${isEmb ? escapeHtml(p.app_id || '通用网站') : '自由多标签'}</span></div>
         <div class="stat-val">${escapeHtml(isEmb ? (appMeta?.home_url || p.home_url || '未设置') : ((p.start_urls || []).join(', ') || '空白新标签页'))}</div>
         <div class="stat-sub">${isEmb ? 'Cookie 导入自动按该站点根域名过滤' : '打开后可在浏览器内自由新建标签访问任意网站'}</div>
       </div>`;

  const actionCardHtml = isEmb
    ? `
      <div class="section-card">
        <div class="section-title">
          <span>快捷启动 · ${escapeHtml(appDisplayName)}</span>
          <span>内置单窗专属容器</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <button class="btn btn-primary btn-sm" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">⚡ 内置打开 ${escapeHtml(appDisplayName)}</button>
          <button class="btn btn-sm" onclick="openProfileModal('${escapeHtml(p.id)}')">⚙ 编辑配置 / 导入 Cookie</button>
        </div>
      </div>
    `
    : `
      <div class="section-card">
        <div class="section-title">
          <span>独立防指纹浏览器启动</span>
          <span>自由多标签 · 无网址限制</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <button class="btn btn-primary btn-sm" onclick="launchProfile('${escapeHtml(p.id)}')">🛡️ 启动独立防指纹浏览器</button>
          <button class="btn btn-sm" onclick="openProfileModal('${escapeHtml(p.id)}')">⚙ 编辑启动页 / 代理配置</button>
        </div>
      </div>
    `;

  body.innerHTML = `
    <div class="notice-bar">
      ${
        isEmb
          ? `⚡ <strong>${escapeHtml(appDisplayName)} 内置单窗工作区</strong>：本身份运行在独立的 <code>CoreWebView2Environment</code> 容器内（独立存储/Cookie + 独立代理出口 + WebRTC 防泄漏 + 后台休眠保活）；安装对应应用插件后可自动增强实时状态与扩展面板。`
          : '🛡️ <strong>独立防指纹浏览器模式</strong>：本身份以纯净原生 <code>fingerprint-chromium</code> 进程运行（C++ 硬件指纹隔离 + 独立代理出口 + 无自动化标记），打开后支持自由新建任意标签页；所有登录与人机验证均由你在前台手动完成。'
      }
    </div>

    ${renderPluginDetailSections(p)}

    <div class="section-card">
      <div class="section-title">
        <span>身份隔离与本地落盘体检</span>
        <span>Engine: ${escapeHtml(p.engine_id)}</span>
      </div>
      <div class="info-grid">
        <div class="stat-box">
          <div class="stat-label"><span>隔离引擎与特征</span><span class="meta-tag ok">${isEmb ? '原生 WebView2' : 'C++ 硬件隔离'}</span></div>
          <div class="stat-val">${isEmb ? 'CoreWebView2Environment' : `--fingerprint=${p.fingerprint_seed}`}</div>
          <div class="stat-sub">ID: ${escapeHtml(p.id)}${p.notes ? ` · ${escapeHtml(p.notes)}` : ''}</div>
        </div>
        <div class="stat-box">
          <div class="stat-label"><span>出口代理路由</span><span class="meta-tag ${relay?.healthy || p.custom_proxy ? 'ok' : ''}">${relay ? (relay.healthy ? '通畅' : '待检') : (p.custom_proxy ? '手动代理' : '默认')}</span></div>
          <div class="stat-val">${escapeHtml(proxyBoxTitle)}</div>
          <div class="stat-sub">${escapeHtml(proxyBoxSub)}</div>
        </div>
        <div class="stat-box">
          <div class="stat-label"><span>时区 / 语言 / WebRTC</span><span class="meta-tag ok">已防泄漏</span></div>
          <div class="stat-val">${escapeHtml(tzDisplay)}</div>
          <div class="stat-sub">${escapeHtml(p.lang)} · ${escapeHtml(p.accept_lang)} · Non-Proxied UDP 禁用</div>
        </div>
        <div class="stat-box">
          <div class="stat-label"><span>本地磁盘体积（上限 32MB 缓存）</span><span>SQLite WAL</span></div>
          <div class="stat-val">总计 ${p.storage?.total_mb ?? 0} MB</div>
          <div class="stat-sub">可安全瘦身缓存：<strong>${p.storage?.reclaimable_mb ?? 0} MB</strong>（不碰 Cookie）</div>
        </div>
        ${secretStatHtml}
        <div class="stat-box">
          <div class="stat-label"><span>上次启动时间</span>${p.has_pending_cookies ? '<span class="meta-tag ok">🍪 待注入 Cookie</span>' : ''}</div>
          <div class="stat-val">${escapeHtml(p.last_launched_at ? formatUtcShort(p.last_launched_at) : '尚未启动')}</div>
          <div class="stat-sub">归属空间：${escapeHtml(p.project || '默认空间')}</div>
        </div>
      </div>
    </div>

    ${actionCardHtml}
  `;
}

async function onDetailChipClick(idx) {
  const item = (window.__detailChipActions || [])[idx];
  if (!item) return;
  if (item.copy_text) {
    try {
      await navigator.clipboard.writeText(String(item.copy_text));
      addLog('ok', `Copied chip: ${item.label}`);
      toast(item.toast || `📋 已复制 ${item.label}`);
    } catch {
      toast('复制失败，请前往对应插件工作台手动复制');
    }
    return;
  }
  if (item.plugin_id && item.action_id) {
    try {
      const res = await api('POST', `/api/plugins/${encodeURIComponent(item.plugin_id)}/action`, {
        action_id: item.action_id,
        profile_id: state.selectedProfileId,
        payload: item.payload || {},
      });
      const out = res?.result || {};
      if (out.copy_text) {
        try {
          await navigator.clipboard.writeText(String(out.copy_text));
        } catch {}
      }
      toast(out.message || item.toast || `${item.label} 已执行`);
    } catch (err) {
      toast(`操作失败: ${err.message}`);
    }
  }
}

function renderPluginDrawer(forceRefresh = false) {
  const body = document.getElementById('pluginDrawerBody');
  if (!body || !window.PrismDrawerHost) return;
  const eff = state.themePref === 'system' ? (systemMedia.matches ? 'dark' : 'light') : state.themePref;
  window.PrismDrawerHost.render(body, {
    panels: state.panels,
    plugins: state.plugins,
    profileId: state.selectedProfileId || '',
    tagFilter: state.tagFilter || '',
    theme: eff,
    forceRefresh,
    renderAppPill: appPill,
    onOpenWorkbench: (pluginId, params) => openPluginWorkbench(pluginId, params || {}),
    onRunAction: (panel, act, btnEl) => runDrawerPluginAction(panel, act, btnEl),
    onOpenPluginCenter: () => openModal('pluginModal'),
    onPingExample: () => pingExamplePlugin(),
  });
}

async function runDrawerPluginAction(panel, act, btnEl = null) {
  if (!panel || !act?.action_id) return;
  const origHtml = btnEl ? btnEl.innerHTML : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.innerHTML = '<span class="spinner spinner-sm"></span> 处理中...';
  }
  try {
    const res = await api('POST', `/api/plugins/${encodeURIComponent(panel.plugin_id)}/action`, {
      action_id: act.action_id,
      profile_id: state.selectedProfileId,
      payload: act.payload || {},
    });
    const out = res?.result || {};
    if (out.copy_text) {
      try {
        await navigator.clipboard.writeText(String(out.copy_text));
      } catch {}
    }
    const msg = out.message || act.toast || `${act.label || act.action_id} 已完成`;
    toast(msg);
    if (act.refresh !== false) {
      await refreshPanels();
      renderPluginDrawer(true);
    }
  } catch (err) {
    toast(`操作失败: ${err.message}`);
  } finally {
    if (btnEl && btnEl.isConnected) {
      btnEl.disabled = false;
      btnEl.innerHTML = origHtml;
    }
  }
}

function renderLogs() {
  const el = document.getElementById('logLines');
  el.innerHTML = state.logs
    .map(
      (l) =>
        `<div class="log-line"><span style="color:var(--text-muted)">[${l.time}]</span> <span class="${l.cls}">${escapeHtml(l.msg)}</span></div>`
    )
    .join('');
}

// ---------------- Core Interactions ----------------

async function selectProfile(id) {
  state.selectedProfileId = id;
  const prof = getSelectedProfile();
  if (prof?.engine_id === 'webview2-embedded' && prof.embedded_running && state.embedded.supported) {
    await openEmbeddedProfile(id, null, false);
    return;
  }
  if (state.embedded.visible) {
    await setEmbeddedViewVisible(false);
  }
  await refreshPanels();
  renderAll();
}

async function setEmbeddedViewVisible(show) {
  try {
    const res = await api('POST', '/api/embedded/view', { show });
    state.embedded.visible = Boolean(res.visible);
    document.body.classList.toggle('embedded-split', state.embedded.visible);
    renderHeaderStatus();
  } catch {}
}

async function openEmbeddedProfile(profileId, url = null, preflight = true) {
  if (state.busyAction) return;
  if (!state.embedded.supported) {
    toast('当前非 Windows 混合单窗壳，请双击 PrismDock.pyw 启动');
    return;
  }
  state.busyAction = true;
  state.selectedProfileId = profileId;
  const prof = state.profiles.find((p) => p.id === profileId);
  if (!prof?.embedded_running) {
    toast(`⚡ 正在${preflight ? '测活并' : ''}内置打开 ${prof?.name || profileId}...`);
  }
  try {
    const res = await api('POST', '/api/embedded/open', {
      profile_id: profileId,
      preflight,
      url,
    });
    if (res.blocked) {
      addLog('warn', `Blocked embedded open: ${res.reason}`);
      toast(`⚠️ 已拦截：${res.reason}`);
      if (res.missing_plugin || String(res.reason || '').includes('插件')) {
        openPluginCenterToStore();
      } else if (state.capabilities.proxy_pool) {
        openPluginWorkbench('proxy-pool');
      } else {
        openProfileModal(profileId);
      }
    } else {
      addLog('ok', `Embedded WebView2 active: ${prof?.name || profileId}${res.evicted ? ` (evicted ${res.evicted})` : ''}`);
    }
    await refreshBootstrap(true);
  } catch (err) {
    addLog('err', `Embedded open failed: ${err.message}`);
    toast(`❌ 内置打开失败: ${err.message}`);
  } finally {
    state.busyAction = false;
  }
}

async function closeEmbeddedProfile(profileId) {
  try {
    await api('POST', '/api/embedded/close', { profile_id: profileId });
    addLog('info', `Closed embedded WebView2 session: ${profileId}`);
    toast('⏹ 已关闭内置会话并释放内存');
    await refreshBootstrap(true);
  } catch (err) {
    toast(`关闭失败: ${err.message}`);
  }
}

async function setAppFilter(f) {
  state.appFilter = f;
  if (!state.embedded.visible) {
    state.selectedProfileId = null;
    await refreshPanels();
  }
  renderFilterRow();
  renderSidebar();
  renderWorkspace();
  renderPluginDrawer();
}

function togglePluginDrawer() {
  state.pluginDrawerOpen = !state.pluginDrawerOpen;
  renderHeaderStatus();
  renderWorkspace();
  if (state.pluginDrawerOpen) {
    const body = document.getElementById('pluginDrawerBody');
    if (body && window.PrismDrawerHost?.remeasure) {
      requestAnimationFrame(() => window.PrismDrawerHost.remeasure(body));
      setTimeout(() => window.PrismDrawerHost.remeasure(body), 120);
    }
  }
}

async function refreshDrawerNow() {
  const btn = document.getElementById('btnRefreshDrawer');
  if (btn) btn.classList.add('is-spinning');
  try {
    await refreshPanels();
    renderPluginDrawer(true);
    const body = document.getElementById('pluginDrawerBody');
    if (body && window.PrismDrawerHost?.remeasure) {
      requestAnimationFrame(() => window.PrismDrawerHost.remeasure(body));
      setTimeout(() => window.PrismDrawerHost.remeasure(body), 240);
    }
    toast('↻ 抽屉插件已刷新');
  } catch (err) {
    toast(`刷新抽屉失败: ${err.message}`);
  } finally {
    if (btn) setTimeout(() => btn.classList.remove('is-spinning'), 320);
  }
}

async function toggleWindowMode() {
  const next = state.windowMode === 'dock' ? 'workbench' : 'dock';
  try {
    await api('POST', '/api/window/mode', { mode: next });
    state.windowMode = next;
    document.body.classList.toggle('dock-mode', next === 'dock');
    renderHeaderStatus();
    addLog('info', `Window layout switched → ${next}`);
  } catch (err) {
    toast(`切换窗口模式失败: ${err.message}`);
  }
}

async function launchProfile(profileId, startUrls = null, preflight = true) {
  if (state.busyAction) return;
  state.busyAction = true;
  const prof = state.profiles.find((p) => p.id === profileId);
  addLog('info', `Launching [${prof?.name || profileId}] (preflight=${preflight})...`);
  toast(`🛡️ 正在${preflight ? '测活并' : ''}启动 ${prof?.name || profileId}...`);
  try {
    const res = await api('POST', `/api/profiles/${encodeURIComponent(profileId)}/launch`, {
      preflight,
      dock_right: state.windowMode === 'dock',
      sidebar_width: 332,
      start_urls: startUrls,
    });
    if (res.blocked) {
      addLog('warn', `Blocked launch: ${res.reason}`);
      toast(`⚠️ 启动已拦截：${res.reason}`);
      if (res.missing_plugin || String(res.reason || '').includes('插件')) {
        openPluginCenterToStore();
      } else if (state.capabilities.proxy_pool) {
        openPluginWorkbench('proxy-pool');
      } else {
        openProfileModal(profileId);
      }
    } else {
      addLog('ok', `Browser started PID=${res.session?.pid}${res.evicted ? ` (auto-closed ${res.evicted})` : ''}`);
      toast(`✅ 已启动 ${prof?.name || profileId}${res.evicted ? '（防并发已关闭旧窗）' : ''}`);
    }
    await refreshBootstrap(true);
  } catch (err) {
    addLog('err', `Launch failed: ${err.message}`);
    toast(`❌ 启动失败: ${err.message}`);
  } finally {
    state.busyAction = false;
  }
}

async function focusProfile(profileId) {
  try {
    const res = await api('POST', `/api/profiles/${encodeURIComponent(profileId)}/focus`, {
      dock_right: true,
      sidebar_width: state.windowMode === 'dock' ? 332 : 310,
      minimize_others: true,
    });
    if (res.ok) {
      addLog('ok', `Focused & docked window for ${profileId}`);
    } else {
      toast(`未找到窗口 (${res.reason || '可能已手动关闭'})`);
      await refreshBootstrap(true);
    }
  } catch (err) {
    toast(`切窗失败: ${err.message}`);
    await refreshBootstrap(true);
  }
}

async function closeProfile(profileId) {
  try {
    await api('POST', `/api/profiles/${encodeURIComponent(profileId)}/close`, {});
    addLog('info', `Closed browser session: ${profileId}`);
    toast('⏹ 已关闭浏览器窗口');
    await refreshBootstrap(true);
  } catch (err) {
    toast(`关闭失败: ${err.message}`);
  }
}

async function pruneProfileCache(profileId) {
  try {
    const res = await api('POST', `/api/profiles/${encodeURIComponent(profileId)}/prune-cache`, {});
    addLog('ok', `Pruned ${res.freed_mb} MB regenerable cache for ${profileId} (cookies untouched)`);
    toast(`🧹 瘦身完成，释放 ${res.freed_mb} MB（Cookie/登录态 100% 保留）`);
    await refreshBootstrap(true);
  } catch (err) {
    toast(`瘦身失败: ${err.message}`);
  }
}

async function pingExamplePlugin() {
  try {
    const res = await api('POST', '/api/plugins/example-reference/action', {
      action_id: 'ping',
      profile_id: state.selectedProfileId,
      payload: { ts: nowTime() },
    });
    addLog('ok', `Plugin action ok: ${JSON.stringify(res.result)}`);
    toast('✅ 参考插件 Action 回调测试通过');
  } catch (err) {
    toast(`插件调用失败: ${err.message}`);
  }
}

// ---------------- Modals ----------------

async function openModal(id) {
  if (state.embedded.visible) {
    state.restoreEmbeddedAfterModal = true;
    await setEmbeddedViewVisible(false);
  }
  if (id === 'pluginModal') renderPluginModal();
  if (id === 'settingsModal') {
    state.pinFormMode = 'none';
    renderSettingsModal();
    if (state.updater?.state === 'downloading') {
      ensureUpdaterPolling();
    }
    if (['resolving', 'downloading', 'extracting'].includes(state.engineInstaller?.state)) {
      ensureEngineInstallPolling();
    }
  }
  document.getElementById(id)?.classList.add('open');
}

async function closeModal(id) {
  document.getElementById(id)?.classList.remove('open');
  if (id === 'pluginWorkbenchModal') {
    await refreshBootstrap(true);
  }
  if (state.restoreEmbeddedAfterModal) {
    state.restoreEmbeddedAfterModal = false;
    await setEmbeddedViewVisible(true);
  }
}

function closeBackdrop(e, id) {
  if (e.target.id !== id) return;
  const backdrop = document.getElementById(id);
  const mode = backdrop?.dataset?.dismiss || 'backdrop';
  if (mode === 'manual') {
    // Functional / form modals ignore accidental outside clicks; give a gentle tactile nudge.
    const dlg = backdrop?.querySelector('.modal');
    if (dlg) {
      dlg.classList.remove('modal-nudge');
      void dlg.offsetWidth;
      dlg.classList.add('modal-nudge');
      setTimeout(() => dlg.classList.remove('modal-nudge'), 260);
    }
    return;
  }
  closeModal(id);
}

function getTopOpenModalId() {
  const order = ['pluginWorkbenchModal', 'profileModal', 'pluginModal', 'settingsModal'];
  for (const id of order) {
    if (document.getElementById(id)?.classList.contains('open')) return id;
  }
  return null;
}

// ---------------- Native App Input / Context Guard & Keyboard Shortcuts ----------------

function isEditableTarget(el) {
  if (!el) return false;
  const tag = String(el.tagName || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA') return !el.readOnly && !el.disabled;
  return Boolean(el.isContentEditable);
}

document.addEventListener('contextmenu', (e) => {
  const sel = window.getSelection ? String(window.getSelection()).trim() : '';
  if (isEditableTarget(e.target) || sel.length > 0) return;
  e.preventDefault();
});

document.addEventListener('keydown', (e) => {
  const k = (e.key || '').toLowerCase();
  // Block browser-like reload/print/save/view-source shortcuts on PrismDock UI chrome
  if (k === 'f5' || ((e.ctrlKey || e.metaKey) && ['r', 'p', 's', 'u'].includes(k))) {
    e.preventDefault();
    return;
  }
  if (k === 'escape') {
    const comboMenu = document.getElementById('proxyComboMenu');
    if (comboMenu?.classList.contains('open')) {
      e.preventDefault();
      comboMenu.classList.remove('open');
      return;
    }
    const topModal = getTopOpenModalId();
    if (topModal) {
      e.preventDefault();
      closeModal(topModal);
      return;
    }
  }
  if (e.ctrlKey && k === 'k') {
    e.preventDefault();
    document.getElementById('searchInput')?.focus();
    return;
  }
  if (!e.altKey) return;
  if (k === 'p') {
    e.preventDefault();
    togglePluginDrawer();
  } else if (/^[1-9]$/.test(e.key)) {
    const idx = parseInt(e.key, 10) - 1;
    const list = getFilteredProfiles();
    if (list[idx]) {
      e.preventDefault();
      const target = list[idx];
      if (target.engine_id === 'webview2-embedded' && target.embedded_running) {
        openEmbeddedProfile(target.id, null, false);
      } else {
        selectProfile(target.id);
        if (target.running && target.engine_id !== 'webview2-embedded') focusProfile(target.id);
      }
    }
  }
});

// ---------------- Boot ----------------

function bootPrismDock() {
  applyTheme(state.themePref);
  refreshBootstrap(false).then(() => {
    if (state.autoCheckUpdate) {
      setTimeout(() => {
        if (typeof checkForUpdates === 'function') checkForUpdates(true);
      }, 3500);
      setTimeout(() => {
        if (typeof checkPluginStoreUpdates === 'function') checkPluginStoreUpdates(true);
      }, 5000);
    }
  });
  window.__bootstrapPollTimer = setInterval(() => refreshBootstrap(true), 6000);
  window.__pluginUpdatePollTimer = setInterval(() => {
    if (state.autoCheckUpdate && typeof checkPluginStoreUpdates === 'function') {
      checkPluginStoreUpdates(true);
    }
  }, 6 * 60 * 60 * 1000);
}

if (document.readyState === 'loading') {
  window.addEventListener('DOMContentLoaded', bootPrismDock);
} else {
  bootPrismDock();
}
