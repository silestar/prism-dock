/* PrismDock Frontend Application — v1.4.0 4-Column Hybrid Workbench */

const TOKEN = document.querySelector('meta[name="prism-token"]')?.content || '';

const state = {
  version: '1.5.0',
  windowMode: 'workbench',
  drawerVisible: true,
  drawerMode: 'plugins', // 'plugins' | 'inspector'
  logDrawerOpen: false,
  viewMode: 'overview', // 'overview' | 'workbench'
  selectedBatchIds: new Set(),
  collapsedGroups: { embedded: false, fp: false },
  pinnedProfileIds: [],
  settingsTab: 'general',
  profiles: [],
  selectedProfileId: null,
  apps: [],
  sortMetrics: [],
  plugins: [],
  pluginRegistries: [],
  pluginCatalog: null,
  pluginModalTab: 'installed', // 'installed' | 'store'
  storeSearchQuery: '',
  storeCategoryFilter: 'ALL',
  checkingPluginUpdates: false,
  installingPluginKey: null,
  pendingPluginTrust: null,
  pluginDetail: null, // { id, source: 'catalog' | 'installed' } for the store detail drawer
  permissionCatalog: null, // backend permission table (plugin_permission_catalog)
  showRegistryEditor: false,
  relays: { total: 0, healthy: 0, degraded: 0, nodes: [], duplicate_exit_groups: [] },
  engines: [],
  skills: [],
  capabilities: { proxy_pool: false, skill_studio: false },
  maxConcurrent: 2,
  sameNetworkMax: 1,
  runningCount: 0,
  totalReclaimableMb: 0,
  closeAction: 'tray',
  bgSuspendEnabled: true,
  autoCheckUpdate: true,
  updater: null,
  engineInstaller: null,
  pinLock: { enabled: false, locked: false, min_length: 4, max_length: 8 },
  updaterPollTimer: null,
  updaterPollInFlight: false,
  enginePollTimer: null,
  enginePollInFlight: false,
  checkingUpdate: false,
  cancellingUpdate: false,
  cancellingEngine: false,
  pinFormMode: null,
  backupFormMode: null,
  backupBusy: false,
  lastBackupExport: null,
  backupRestoreName: '',
  backupRestoreB64: '',
  backupInspectResult: null,
  backupRestorePwdCache: '',
  updateProxyId: '',
  updateCustomProxy: '',
  embedded: {
    supported: false,
    visible: false,
    active_profile_id: null,
    running_ids: [],
    suspended_ids: [],
    sidebar_open: true,
    drawer_open: false,
    drawer_pinned: false,
  },
  embeddedDrawerPinned: false,
  panels: [],
  activeDrawerTab: 'overview',
  drawerCustomBoxes: [],
  logs: [],
  editingProfileId: null,
  appFilter: 'ALL',
  tagFilter: 'ALL',
  overviewSort: 'default',
  pluginFilter: 'ALL',
  searchQuery: '',
  themePref: 'system',
  restoreEmbeddedAfterModal: false,
  booted: false,
};

const AVATAR_PALETTE = [
  '#2563eb',
  '#7c3aed',
  '#0d9488',
  '#d97706',
  '#db2777',
  '#4f46e5',
  '#059669',
];

function avatarColor(str) {
  const s = String(str || 'P');
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return AVATAR_PALETTE[h % AVATAR_PALETTE.length];
}

function avatarLetters(name) {
  // P1-5: one glyph for CJK names (two don't fit a 28-34px tile); up to two initials for Latin names
  const clean = String(name || 'PD').trim();
  if (!clean) return 'PD';
  const first = Array.from(clean)[0];
  if (/[^\x00-\x7F]/.test(first)) return first;
  const ascii = clean.match(/[A-Za-z0-9]+/g);
  if (ascii && ascii.length >= 2) {
    return (ascii[0][0] + ascii[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase();
}

function profileAvatarColor(p) {
  // P1-5: color per identity (not per app) so two similar names stay distinguishable
  return avatarColor(p?.id || p?.name);
}

function formatRelativeTime(iso) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const sec = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (sec < 60) return '刚刚';
  const min = Math.round(sec / 60);
  if (min < 60) return `${min} 分钟前`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr} 小时前`;
  const day = Math.round(hr / 24);
  if (day < 30) return `${day} 天前`;
  return new Date(t).toLocaleDateString();
}

function profileSubtitleHtml(p) {
  // P1-2: "<email or exit> · <last used>". The time never truncates; the left part does.
  // Direct connections without an email show only the time. Running rows skip the time
  // (the green 运行中 pill already says it).
  const hasRelay = Boolean(p.custom_proxy || p.relay_id);
  const main = p.email || (hasRelay ? getProfileRelayLabel(p) : '');
  const used = p.running ? '' : formatRelativeTime(p.last_launched_at) || '未使用过';
  const parts = [];
  if (main) parts.push(`<span class="id-sub-main">${escapeHtml(main)}</span>`);
  if (used) parts.push(`<span class="id-sub-time">${main ? '· ' : ''}${escapeHtml(used)}</span>`);
  return parts.join('');
}

// ---------------- Theme Engine ----------------

const systemMedia = window.matchMedia('(prefers-color-scheme: dark)');

function resolveEffectiveTheme(pref) {
  if (pref === 'light' || pref === 'dark') return pref;
  return systemMedia.matches ? 'dark' : 'light';
}

function syncThemeSwitcherUi() {
  document.querySelectorAll('.theme-opt').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.themePref === state.themePref);
  });
}

function applyTheme(pref) {
  state.themePref = ['light', 'dark', 'system'].includes(pref) ? pref : 'system';
  const effective = resolveEffectiveTheme(state.themePref);
  document.documentElement.setAttribute('data-theme', effective);
  try {
    localStorage.setItem('prism_dock_theme', state.themePref);
  } catch {}
  syncThemeSwitcherUi();
  const wbFrame = document.getElementById('pluginWorkbenchFrame');
  if (wbFrame && wbFrame.contentWindow) {
    try {
      wbFrame.contentWindow.postMessage({ type: 'prismdock-theme-changed', theme: effective }, '*');
    } catch {}
  }
  if (window.PrismDrawerHost) {
    const scope = getActiveViewScope();
    PrismDrawerHost.syncContext(document.getElementById('pluginDrawerBody'), {
      profileId: scope === 'profile' ? (state.selectedProfileId || '') : '',
      viewScope: scope,
      theme: effective,
      tagFilter: state.tagFilter && state.tagFilter !== 'ALL' ? state.tagFilter : '',
    });
  }
}

async function setThemePreference(pref) {
  applyTheme(pref);
  try {
    await api('/api/embedded/theme', {
      method: 'POST',
      body: { theme: state.themePref },
    });
  } catch {}
}

systemMedia.addEventListener('change', () => {
  if (state.themePref === 'system') applyTheme('system');
});

// ---------------- HTTP & Utility Helpers ----------------

async function api(methodOrPath, pathOrOpts = null, body = null) {
  let method = 'GET';
  let path = String(methodOrPath || '');
  let payload = body;
  if (!path.startsWith('/')) {
    method = path.toUpperCase();
    path = String(pathOrOpts || '');
  } else if (pathOrOpts && typeof pathOrOpts === 'object') {
    method = String(pathOrOpts.method || 'GET').toUpperCase();
    payload = pathOrOpts.body ?? null;
  }
  const res = await fetch(path, {
    method,
    headers: {
      'Content-Type': 'application/json',
      'X-Prism-Token': TOKEN,
    },
    body: payload != null ? JSON.stringify(payload) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    // A "workspace locked" answer from any endpoint locks the UI at once (command palette included)
    if (res.status === 423 || data.code === 'pin_locked') {
      state.pinLock = { ...(state.pinLock || {}), enabled: true, locked: true };
      if (typeof renderPinLockOverlay === 'function') renderPinLockOverlay();
    }
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function toast(msg, isErr = false) {
  const wrap = document.getElementById('toastWrap');
  if (!wrap) return;
  const el = document.createElement('div');
  el.className = 'toast';
  if (isErr) el.style.borderLeftColor = 'var(--red)';
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

function appendLog(level, msg) {
  const now = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  state.logs.unshift({ time: now, level, msg });
  if (state.logs.length > 80) state.logs.pop();
  renderLogs();
}

function addLog(cls, msg) {
  appendLog(cls, msg);
}

function clearLogs() {
  state.logs = [];
  renderLogs();
}

function toggleLogDrawer() {
  state.logDrawerOpen = !state.logDrawerOpen;
  renderLogs();
}

function escapeHtml(s) {
  return String(s ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

async function openModal(id) {
  if (state.embedded.visible) {
    state.restoreEmbeddedAfterModal = true;
    await setEmbeddedViewVisible(false);
  }
  if (id === 'pluginModal' && typeof renderPluginModal === 'function') {
    renderPluginModal();
  }
  if (id === 'settingsModal' && typeof renderSettingsModal === 'function') {
    state.pinFormMode = 'none';
    renderSettingsModal();
    if (state.updater?.state === 'downloading' && typeof ensureUpdaterPolling === 'function') {
      ensureUpdaterPolling();
    }
    if (
      ['resolving', 'downloading', 'extracting'].includes(state.engineInstaller?.state) &&
      typeof ensureEngineInstallPolling === 'function'
    ) {
      ensureEngineInstallPolling();
    }
  }
  document.getElementById(id)?.classList.add('open');
}

function getTopOpenModalId() {
  const order = ['batchPromptModal', 'pluginWorkbenchModal', 'profileModal', 'pluginDetailModal', 'pluginModal', 'settingsModal'];
  for (const id of order) {
    if (document.getElementById(id)?.classList.contains('open')) return id;
  }
  return null;
}

function closeModal(id) {
  document.getElementById(id)?.classList.remove('open');
  if (id === 'pluginWorkbenchModal') {
    const frame = document.getElementById('pluginWorkbenchFrame');
    if (frame) frame.src = 'about:blank';
  }
  if (
    state.restoreEmbeddedAfterModal &&
    !document.querySelector('.modal-backdrop.open')
  ) {
    state.restoreEmbeddedAfterModal = false;
    if (state.embedded.active_profile_id) {
      setEmbeddedViewVisible(true);
    }
  }
}

function nudgeModalBackdrop(backdropEl) {
  const modalBox = backdropEl?.querySelector('.modal');
  if (!modalBox) return;
  modalBox.classList.remove('modal-nudge');
  void modalBox.offsetWidth;
  modalBox.classList.add('modal-nudge');
  clearTimeout(modalBox._nudgeTimer);
  modalBox._nudgeTimer = setTimeout(() => {
    modalBox.classList.remove('modal-nudge');
  }, 280);
}

function closeBackdrop(ev, id) {
  const backdropEl = document.getElementById(id);
  if (ev.target !== backdropEl) return;
  if (backdropEl?.dataset?.dismiss === 'manual') {
    nudgeModalBackdrop(backdropEl);
    return;
  }
  closeModal(id);
}

function dismissContextMenus() {
  document.getElementById('profileCtxMenu')?.classList.remove('open');
  document.querySelectorAll('.ctx-target').forEach((el) => el.classList.remove('ctx-target'));
}

// ---------------- Presentation & Data Helpers ----------------

function getAppMeta(appId) {
  const key = String(appId || '').trim().toLowerCase();
  return state.apps.find((a) => (a.target_app || a.id) === key) || null;
}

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

function usedToneClass(usedPct) {
  if (usedPct === null || usedPct === undefined || Number.isNaN(Number(usedPct))) return 'ok';
  const n = Number(usedPct);
  return n >= 90 ? 'danger' : n >= 70 ? 'warn' : 'ok';
}

function appPill(appId, opts = {}) {
  const key = String(appId || '').trim().toLowerCase();
  if (!key) {
    // P1-3: only identities bound to a concrete app plugin get an app pill
    return '';
  }
  if (key === 'global') {
    return '';
  }
  const meta = getAppMeta(key);
  if (meta) {
    const color = meta.color || '#3b82f6';
    const badge = meta.badge || key.toUpperCase();
    return `<span class="app-pill" style="color:${escapeHtml(color)};background:${escapeHtml(color)}1f;border:1px solid ${escapeHtml(color)}44;">${escapeHtml(badge)}</span>`;
  }
  if (opts.missing) {
    return `<span class="app-pill app-missing" title="未安装 ${escapeHtml(key)} 应用插件，已保留身份配置与隔离数据">⚠ ${escapeHtml(key.toUpperCase())}</span>`;
  }
  return `<span class="app-pill app-global">${escapeHtml(key.toUpperCase())}</span>`;
}

function getAppBadgeHtml(p) {
  return appPill(p?.app_id, {
    missing: Boolean(p?.app_plugin_missing),
    homeUrl: p?.home_url || '',
  });
}

function getProfilePresentation(p) {
  return p?.presentation || p?.plugin_presentation || {};
}

function getProfileRelayLabel(p) {
  if (!p) return '本机直连';
  if (p.custom_proxy) return p.custom_proxy;
  if (p.relay?.name) return p.relay.region ? `${p.relay.name} · ${p.relay.region}` : p.relay.name;
  if (p.relay_plugin_missing) return '⚠ 代理插件缺失';
  if (p.relay_id) return p.relay_id;
  return '本机直连';
}

function isFpKernelReady() {
  const fp = state.engines.find((e) => (e.engine_id || e.id) === 'fingerprint-chromium');
  return Boolean(fp && fp.available);
}

const FP_KERNEL_MISSING_TIP = '需先安装防指纹内核';

function fpLaunchButtonsHtml(p, size, launchLabel, opts = {}) {
  // P0-3: external fingerprint-chromium identities can't launch until the kernel is installed.
  // opts.compact: short labels for the workspace header; the full wording goes into the tooltip.
  const id = escapeHtml(p.id);
  const fullLaunch = opts.fullLabel || launchLabel;
  if (isFpKernelReady()) {
    return `<button type="button" class="btn btn-primary ${size}" onclick="launchProfile('${id}')" title="${fullLaunch}">
        <svg class="i"><use href="#i-play"/></svg><span>${launchLabel}</span>
      </button>`;
  }
  const installLabel = opts.compact ? '安装内核' : '安装防指纹内核';
  return `<button type="button" class="btn btn-primary ${size}" onclick="openSettingsToEngine()" title="${FP_KERNEL_MISSING_TIP}，点击打开安装引导">
        <svg class="i"><use href="#i-download"/></svg><span>${installLabel}</span>
      </button>
      <span class="btn-disabled-wrap" title="${FP_KERNEL_MISSING_TIP}">
        <button type="button" class="btn ${size}" disabled>${launchLabel}</button>
      </span>`;
}

function getEngineLabel(engineId) {
  return engineId === 'webview2-embedded' ? '内置单窗' : '独立浏览器';
}

function formatQuotaNum(n) {
  const num = Number(n || 0);
  if (num >= 10000) {
    const w = num / 10000;
    return `${w >= 100 ? w.toFixed(0) : w.toFixed(1).replace(/\.0$/, '')} 万`;
  }
  return num.toLocaleString('zh-CN');
}

function getProfileBadges(p) {
  const pres = getProfilePresentation(p);
  return Array.isArray(pres.card_badges) ? pres.card_badges : [];
}

function profileNeedsAttention(p) {
  if (!p) return false;
  if (p.app_plugin_missing || p.relay_plugin_missing) return true;
  if (getProfileBadges(p).some((b) => b.tone === 'danger' || b.tone === 'warn')) return true;
  return false;
}

function sortProfilesWithPins(list) {
  const pinIdx = new Map();
  (state.pinnedProfileIds || []).forEach((id, i) => pinIdx.set(id, i));
  return [...list].sort((a, b) => {
    const ap = pinIdx.has(a.id) ? pinIdx.get(a.id) : 1e9;
    const bp = pinIdx.has(b.id) ? pinIdx.get(b.id) : 1e9;
    if (ap !== bp) return ap - bp;
    return 0;
  });
}

function getVisibleFilteredProfiles() {
  const q = state.searchQuery.trim().toLowerCase();
  const list = state.profiles.filter((p) => {
    const matchesApp =
      state.appFilter === 'ALL' ||
      (state.appFilter === 'RUNNING' && p.running) ||
      (state.appFilter === 'GLOBAL' && !p.app_id) ||
      p.app_id === state.appFilter;
    if (!matchesApp) return false;
    if (state.tagFilter && state.tagFilter !== 'ALL') {
      const tags = Array.isArray(p.tags) ? p.tags : [];
      if (!tags.includes(state.tagFilter)) return false;
    }
    if (!q) return true;
    return (
      p.name.toLowerCase().includes(q) ||
      (p.email || '').toLowerCase().includes(q) ||
      (p.app_id || '').toLowerCase().includes(q) ||
      (p.relay?.name || '').toLowerCase().includes(q) ||
      (p.relay?.region || '').toLowerCase().includes(q) ||
      (p.custom_proxy || '').toLowerCase().includes(q) ||
      (p.notes || '').toLowerCase().includes(q) ||
      (p.tags || []).some((t) => t.toLowerCase().includes(q))
    );
  });
  return sortProfilesWithPins(list);
}

function renderCardSlotHtml(p) {
  if (p.app_plugin_missing) {
    return `
      <div class="ov-missing-box" onclick="event.stopPropagation()">
        <div>未安装应用插件「<b>${escapeHtml(p.app_id)}</b>」</div>
        <div style="color:var(--text-3);font-size:var(--fs-xs);">已有配置与本地沙箱完整保留，仍可用通用模式打开。</div>
      </div>
    `;
  }

  const slot = getProfilePresentation(p).card_slot;
  if (slot) {
    if (Array.isArray(slot.meters) && slot.meters.length > 0) {
      const rows = slot.meters
        .map((m) => {
          const pct = Math.max(0, Math.min(100, Number(m.used_pct ?? m.pct ?? 0)));
          const tone =
            m.tone === 'danger' || m.tone === 'warn' || m.tone === 'ok'
              ? m.tone
              : usedToneClass(pct);
          const valueText =
            m.value_text ||
            (m.limit ? `${formatQuotaNum(m.used || 0)} / ${formatQuotaNum(m.limit)}` : `${pct.toFixed(1)}%`);
          let subText = '';
          if (m.sub_text) {
            subText = m.sub_text;
          } else if (m.never_expires) {
            subText = m.reset_prefix || '永久固定 · 不重置';
          } else if (m.resets_at) {
            subText = `${m.reset_prefix || '重置时间'}: ${formatLocalReset(m.resets_at, m.reset_precision || 'date')}`;
          }
          return `
            <div class="quota-meter-item" title="${escapeHtml(m.detail_text || valueText)}">
              <div class="quota-meter-head">
                <span class="quota-meter-label">${escapeHtml(m.label || '')}</span>
                <span class="quota-meter-val">${escapeHtml(valueText)}</span>
              </div>
              <div class="quota-bar-track"><div class="quota-bar-fill ${tone}" style="width:${pct}%"></div></div>
              ${subText ? `<div class="quota-meter-sub">${escapeHtml(subText)}</div>` : ''}
            </div>
          `;
        })
        .join('');
      return `<div class="quota-box">${rows}</div>`;
    }

    if (Array.isArray(slot.kv_rows) && slot.kv_rows.length > 0) {
      const kvs = slot.kv_rows
        .map((r) => {
          const toneCls =
            r.tone === 'danger'
              ? 'tone-danger'
              : r.tone === 'warn'
                ? 'tone-warn'
                : r.tone === 'ok'
                  ? 'tone-ok'
                  : '';
          return `<div class="ov-kv-row" title="${escapeHtml(r.title || '')}"><span class="ov-kv-key">${escapeHtml(r.label || r.key || '')}</span><span class="ov-kv-val ${toneCls}">${escapeHtml(r.value || '')}</span></div>`;
        })
        .join('');
      return `<div class="ov-kv-box">${kvs}</div>`;
    }

    if (slot.placeholder) {
      return `<div class="ov-quota-placeholder">${escapeHtml(slot.placeholder)}</div>`;
    }
  }

  const hostText = shortHostFromUrl(p.app_plugin?.home_url || p.home_url || p.start_urls?.[0]) || '通用网页容器';
  const netText = getProfileRelayLabel(p);
  return `
    <div class="ov-default-summary">
      <div class="ov-summary-line"><span class="ov-summary-label">目标入口</span><span class="ov-summary-val">${escapeHtml(hostText)}</span></div>
      <div class="ov-summary-line"><span class="ov-summary-label">网络出口</span><span class="ov-summary-val">${escapeHtml(netText)}</span></div>
    </div>
  `;
}

function getProfileMetricValue(p, key) {
  const sv = getProfilePresentation(p).sort_values;
  if (!sv || sv[key] === undefined || sv[key] === null) return null;
  const val = Number(sv[key]);
  return Number.isFinite(val) ? val : null;
}

function sortOverviewProfiles(list) {
  const arr = [...list];
  const sortMode = state.overviewSort || 'default';
  if (sortMode === 'default') return arr;
  if (sortMode === 'name_asc') return arr.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
  if (sortMode === 'size_desc') {
    return arr.sort(
      (a, b) => Number(b.storage?.reclaimable_mb || 0) - Number(a.storage?.reclaimable_mb || 0)
    );
  }
  if (sortMode === 'running_first') {
    return arr.sort((a, b) => (b.running ? 1 : 0) - (a.running ? 1 : 0));
  }
  if (sortMode.startsWith('metric:')) {
    const metricId = sortMode.slice('metric:'.length);
    const meta = state.sortMetrics.find((m) => m.id === metricId);
    const asc = meta?.direction === 'asc';
    return arr.sort((a, b) => {
      const av = getProfileMetricValue(a, metricId);
      const bv = getProfileMetricValue(b, metricId);
      if (av === null && bv === null) return (b.running ? 1 : 0) - (a.running ? 1 : 0);
      if (av === null) return 1;
      if (bv === null) return -1;
      return asc ? av - bv : bv - av;
    });
  }
  return arr;
}

// ---------------- Bootstrap & Panels ----------------

async function refreshBootstrap(silent = false) {
  const data = await api('/api/bootstrap');
  state.version = data.version || state.version;
  state.windowMode = data.window_mode || 'workbench';
  state.embedded = data.embedded || state.embedded;
  state.embeddedDrawerPinned = Boolean(state.embedded?.drawer_pinned);
  state.capabilities = data.capabilities || { proxy_pool: false, skill_studio: false };
  state.maxConcurrent = data.max_concurrent;
  state.sameNetworkMax = data.same_network_max_concurrent || 1;
  state.runningCount = data.running_count || 0;
  state.totalReclaimableMb = data.total_reclaimable_mb || 0;
  state.closeAction = data.settings?.close_action || 'tray';
  state.bgSuspendEnabled = data.settings?.bg_suspend_enabled !== false;
  state.autoCheckUpdate = data.settings?.auto_check_update !== false;
  state.updateProxyId = data.settings?.update_proxy_id || '';
  state.updateCustomProxy = data.settings?.update_custom_proxy || '';
  state.pluginPermissionMode = data.settings?.plugin_permission_mode === 'enforce' ? 'enforce' : 'warn';
  state.pinnedProfileIds = Array.isArray(data.settings?.pinned_profile_ids)
    ? data.settings.pinned_profile_ids.map(String)
    : [];
  state.updater = data.updater || state.updater;
  state.engineInstaller = data.engine_installer || state.engineInstaller;
  state.pinLock = data.pin_lock || state.pinLock;
  state.apps = data.apps || [];
  state.sortMetrics = data.sort_metrics || [];
  state.profiles = data.profiles || [];
  state.relays = data.relays || state.relays;
  state.engines = data.engines || [];
  state.plugins = data.plugins || [];
  state.permissionCatalog = data.plugin_permission_catalog || state.permissionCatalog;
  state.pluginRegistries = data.plugin_registries || [];
  state.skills = data.skills || [];

  const validIds = new Set(state.profiles.map((p) => p.id));
  for (const bid of [...state.selectedBatchIds]) {
    if (!validIds.has(bid)) state.selectedBatchIds.delete(bid);
  }
  if (state.selectedProfileId && !validIds.has(state.selectedProfileId)) {
    state.selectedProfileId = null;
    state.viewMode = 'overview';
  }
  if (!state.booted) {
    state.booted = true;
    state.viewMode = state.selectedProfileId ? 'workbench' : 'overview';
  }

  document.body.classList.toggle('dock-mode', state.windowMode === 'dock');
  document.body.classList.toggle(
    'embedded-split',
    Boolean(state.embedded.supported && state.embedded.visible)
  );

  await refreshPanels();
  renderAll();
  if (typeof syncProfileModalRunLock === 'function') syncProfileModalRunLock();
  if (typeof renderPinLockOverlay === 'function') renderPinLockOverlay();

  if (document.getElementById('settingsModal')?.classList.contains('open')) {
    if (typeof renderSettingsModal === 'function') renderSettingsModal();
  }
  if (document.getElementById('pluginModal')?.classList.contains('open')) {
    if (typeof renderPluginModal === 'function') renderPluginModal();
  }
  // An open command palette re-renders with the fresh selection count, filter total and run state
  if (window.PrismCommandPalette?.isOpen()) window.PrismCommandPalette.refresh();
  if (!silent) appendLog('info', `状态已同步：共 ${state.profiles.length} 个隔离身份`);
}

function getActiveViewScope() {
  return state.viewMode === 'overview' || !state.selectedProfileId ? 'overview' : 'profile';
}

function getRunningProfileTarget() {
  const activeEmbId = state.embedded?.active_profile_id;
  if (activeEmbId) {
    const ep = state.profiles.find((p) => p.id === activeEmbId && p.running);
    if (ep) return ep;
  }
  return state.profiles.find((p) => p.running) || null;
}

async function refreshPanels(forceRefresh = false) {
  const scope = getActiveViewScope();
  const qp = new URLSearchParams({ view_scope: scope });
  if (scope === 'profile' && state.selectedProfileId) {
    qp.set('profile_id', state.selectedProfileId);
  } else if (state.appFilter && !['ALL', 'RUNNING', 'GLOBAL'].includes(state.appFilter)) {
    qp.set('app_id', state.appFilter);
  }
  const data = await api(`/api/plugins/panels?${qp.toString()}`);
  state.panels = data.panels || [];
  if (typeof PrismDrawerHost !== 'undefined') {
    PrismDrawerHost.syncContext(document.getElementById('pluginDrawerBody'), {
      profileId: scope === 'profile' ? (state.selectedProfileId || '') : '',
      viewScope: scope,
      theme: resolveEffectiveTheme(state.themePref),
      tagFilter: state.tagFilter && state.tagFilter !== 'ALL' ? state.tagFilter : '',
      forceRefresh,
    });
  }
}

// ---------------- Rendering ----------------

function renderAll() {
  renderHeaderStatus();
  renderSidebar();
  renderWorkspace();
  renderPluginDrawer();
  renderLogs();
}

async function switchViewMode(mode) {
  if (mode === 'overview') {
    state.viewMode = 'overview';
    const runningTarget = getRunningProfileTarget();
    if (!runningTarget) {
      state.selectedProfileId = null;
    }
    if (state.embedded.supported && state.embedded.visible) {
      await setEmbeddedViewVisible(false);
    }
    await refreshPanels();
    renderAll();
    return;
  }
  if (!state.selectedProfileId) {
    const target = getRunningProfileTarget() || state.profiles[0];
    if (!target) {
      state.viewMode = 'overview';
      renderAll();
      return;
    }
    state.selectedProfileId = target.id;
  }
  state.viewMode = 'workbench';
  await refreshPanels();
  renderAll();
}

function clearProfileSelection() {
  switchViewMode('overview');
}

function setMainDrawerMode(mode) {
  state.drawerMode = mode === 'inspector' ? 'inspector' : 'plugins';
  renderPluginDrawer();
}

function railIconForPlugin(p) {
  const id = String(p.id || '').toLowerCase();
  if (id.includes('proxy')) return '#i-globe';
  if (id.includes('skill')) return '#i-terminal';
  if (id.includes('tag')) return '#i-tag';
  if (p.kind === 'app') return '#i-window';
  return '#i-puzzle';
}

function renderHeaderStatus() {
  const fp = state.engines.find((e) => (e.engine_id || e.id) === 'fingerprint-chromium');
  const pill = document.getElementById('engineStatusPill');
  const pillTxt = document.getElementById('engineStatusText');
  const verPill = document.getElementById('appVersionPill');
  if (verPill) verPill.textContent = `v${state.version || '1.5.0'}`;

  if (pill && pillTxt) {
    if (fp && fp.available) {
      pill.classList.remove('warn');
      pill.title = `已绑定独立防指纹浏览器 (${fp.source || '已就绪'})`;
      pillTxt.textContent = '防指纹内核就绪';
      pill.onclick = () => openSettingsToEngine();
    } else {
      pill.classList.add('warn');
      pill.title = '未检测到防指纹浏览器，点击前往设置一键安装（内置单窗仍可正常使用）';
      pillTxt.textContent = '防指纹内核未安装';
      pill.onclick = () => openSettingsToEngine();
    }
  }

  // Topbar mode segmented switch & attention count (Overview first; Workbench auto-hidden in Overview when nothing runs)
  const segWb = document.getElementById('segBtnWorkbench');
  const segOv = document.getElementById('segBtnOverview');
  const isOv = getActiveViewScope() === 'overview';
  const hasRunning = Boolean(getRunningProfileTarget());
  if (segWb) {
    segWb.style.display = !isOv || hasRunning ? 'inline-flex' : 'none';
    segWb.classList.toggle('active', !isOv);
  }
  segOv?.classList.toggle('active', isOv);

  const attnProfiles = state.profiles.filter(profileNeedsAttention);
  const segAttnEl = document.getElementById('segAttnCount');
  if (segAttnEl) {
    segAttnEl.style.display = attnProfiles.length > 0 ? 'inline-block' : 'none';
    segAttnEl.textContent = String(attnProfiles.length);
  }

  const returnBtn = document.getElementById('btnReturnWorkbench');
  if (returnBtn) {
    returnBtn.style.display = state.embedded.visible ? 'inline-flex' : 'none';
  }

  const lockBtn = document.getElementById('btnLockPin');
  if (lockBtn) {
    lockBtn.style.display = state.pinLock?.enabled ? 'inline-flex' : 'none';
  }

  const modeBtn = document.getElementById('btnWindowMode');
  if (modeBtn) {
    modeBtn.title =
      state.windowMode === 'dock'
        ? '展开为完整工作台'
        : '切换为左侧停靠条 (适合多开独立浏览器窗口)';
  }

  const pluginUpdates =
    (state.pluginCatalog?.updates_available || []).length ||
    state.plugins.filter((p) => p.update_available).length;

  // Rail badge on「插件」shows ONLY updatable plugin count (no count badge when all up-to-date)
  const badge = document.getElementById('pluginBadge');
  if (badge) {
    badge.style.display = 'none';
  }
  const pluginUpBadge = document.getElementById('pluginUpdateBadge');
  if (pluginUpBadge) {
    pluginUpBadge.style.display = pluginUpdates > 0 ? 'inline-flex' : 'none';
    pluginUpBadge.textContent = String(pluginUpdates);
  }
  const topPluginUpBtn = document.getElementById('btnPluginUpdateBadge');
  if (topPluginUpBtn) {
    topPluginUpBtn.style.display = pluginUpdates > 0 ? 'inline-flex' : 'none';
    topPluginUpBtn.textContent = `${pluginUpdates} 个插件可更新`;
  }

  const hasAppUpdate = Boolean(state.updater?.has_update);
  const topUpBtn = document.getElementById('btnUpdateBadge');
  if (topUpBtn) {
    topUpBtn.style.display = hasAppUpdate ? 'inline-flex' : 'none';
    topUpBtn.textContent = hasAppUpdate
      ? `新版本 v${state.updater.latest_version}`
      : '新版本';
  }
  const settingsDot = document.getElementById('settingsUpdateBadge');
  if (settingsDot) {
    settingsDot.style.display = hasAppUpdate ? 'block' : 'none';
  }

  // Dynamic Plugin-Driven Rail Items (#pluginUiMounts)
  const mountsEl = document.getElementById('pluginUiMounts');
  if (mountsEl) {
    const railIdentBtn = document.getElementById('railIdentitiesBtn');
    railIdentBtn?.classList.toggle('active', true);

    const uiPlugins = state.plugins.filter((p) => p.enabled && p.ui_entry);
    mountsEl.innerHTML = uiPlugins
      .map((p) => {
        const shortName = String(p.ui_label || p.name || p.id).slice(0, 4);
        const icoSym = railIconForPlugin(p);
        let badgeHtml = '';
        if (p.id === 'proxy-pool' && state.relays?.total > 0) {
          badgeHtml = `<span class="rail-badge info">${state.relays.healthy}/${state.relays.total}</span>`;
        } else if (p.id === 'skill-studio' && state.skills?.length > 0) {
          badgeHtml = `<span class="rail-badge info">${state.skills.length}</span>`;
        }
        return `
          <button type="button" class="rail-item" onclick="openPluginWorkbench('${escapeHtml(p.id)}')" title="${escapeHtml(p.ui_label || p.name)}">
            ${p.icon_url ? window.prismPluginIconHtml(p.icon_url, '', 'rail-ico-img') : `<svg class="i lg"><use href="${icoSym}"/></svg>`}
            <span>${escapeHtml(shortName)}</span>
            ${badgeHtml}
          </button>
        `;
      })
      .join('');
  }

  // Bottom StatusBar
  const sbEngine = document.getElementById('sbEngineInfo');
  if (sbEngine) {
    const fpReady = Boolean(fp && fp.available);
    sbEngine.textContent = fpReady
      ? `WebView2 + 防指纹内核就绪 · 活跃 ${state.runningCount}/${state.maxConcurrent}`
      : `WebView2 容器就绪 · 活跃 ${state.runningCount}/${state.maxConcurrent}`;
  }
  const sbReclaim = document.getElementById('sbReclaimInfo');
  if (sbReclaim) {
    sbReclaim.textContent = `可清理缓存 ${Number(state.totalReclaimableMb || 0).toFixed(1)} MB`;
  }
  const sbReady = document.getElementById('sbReadyText');
  if (sbReady) {
    sbReady.textContent = state.runningCount > 0 ? `运行中 (${state.runningCount})` : '就绪';
  }
  syncThemeSwitcherUi();
}

function toggleEngineGroup(groupKey) {
  state.collapsedGroups[groupKey] = !state.collapsedGroups[groupKey];
  renderSidebar();
}

function renderSidebarRow(p, shortcutIndex) {
  const sel = p.id === state.selectedProfileId;
  const pinned = state.pinnedProfileIds.includes(p.id);
  const needsAttn = profileNeedsAttention(p);
  const avBg = profileAvatarColor(p);
  const avTxt = avatarLetters(p.name);
  const stCls = p.running ? 'on' : needsAttn ? 'warn' : '';

  const netLabel = getProfileRelayLabel(p);
  const badge = getProfileBadges(p)[0] || null;
  const rightStatus = p.running
    ? `<span class="id-pill run">运行中</span>`
    : badge
      ? `<span class="id-pill ${badge.tone === 'danger' ? 'danger' : 'warn'}">${escapeHtml(badge.text)}</span>`
      : needsAttn
        ? `<span class="id-pill warn">需检查</span>`
        : '';
  const kbdHtml =
    shortcutIndex >= 1 && shortcutIndex <= 9
      ? `<span class="id-kbd" title="Ctrl+${shortcutIndex} 切换">Ctrl+${shortcutIndex}</span>`
      : '';

  const detailHtml = sel
    ? `
      <div class="id-row-detail" onclick="event.stopPropagation()">
        ${profileNotesHtml(p, 'id-detail-notes')}
        <div class="id-detail-meta">
          <span>${p.app_id ? `${escapeHtml(p.app_id.toUpperCase())} · ` : ''}${escapeHtml(netLabel)}</span>
          ${Number(p.storage?.reclaimable_mb || 0) > 0 ? `<span>${Number(p.storage.reclaimable_mb).toFixed(1)} MB</span>` : ''}
        </div>
        <div class="id-detail-actions">
          <!-- P1-1: launch / switch / close live in the workspace (header + launch card); the row only edits -->
          <button type="button" class="btn btn-xs" onclick="requestEditProfile('${escapeHtml(p.id)}')"${editLockAttrs(p)}>
            <svg class="i"><use href="#i-edit"/></svg><span>编辑</span>
          </button>
          <button type="button" class="btn btn-xs" onclick="openProfileContextMenu(event, '${escapeHtml(p.id)}')" title="更多操作">
            <svg class="i"><use href="#i-more"/></svg><span>更多</span>
          </button>
        </div>
      </div>
    `
    : '';

  return `
    <div
      class="id-row ${sel ? 'selected' : ''}"
      data-profile-id="${escapeHtml(p.id)}"
      ${profileNotesText(p) ? `title="${escapeHtml(`备注：${profileNotesText(p)}`)}"` : ''}
      onclick="selectProfile('${escapeHtml(p.id)}')"
      oncontextmenu="openProfileContextMenu(event, '${escapeHtml(p.id)}')"
    >
      <div class="id-row-top">
        <div class="id-av" style="background:${avBg}">
          ${escapeHtml(avTxt)}
          <span class="id-st ${stCls}"></span>
        </div>
        <div class="id-mid">
          <div class="id-name-row">
            <span class="id-name">${escapeHtml(p.name)}</span>
            ${pinned ? '<span class="id-pin-mark" title="已置顶">★</span>' : ''}
          </div>
          <div class="id-sub">${profileSubtitleHtml(p)}</div>
        </div>
        <div class="id-right">
          ${rightStatus}
          ${kbdHtml}
        </div>
      </div>
      ${detailHtml}
    </div>
  `;
}

function profileNotesText(p) {
  return String(p?.notes || '').trim();
}

// Identity notes: one muted line (cards) or up to three lines (workspace), full text on hover
function profileNotesHtml(p, cls) {
  const notes = profileNotesText(p);
  if (!notes) return '';
  return `<div class="${cls}" title="${escapeHtml(notes)}">${escapeHtml(notes)}</div>`;
}

// ---------------- P-11 #3: running profiles cannot be edited or deleted ----------------

const PROFILE_EDIT_LOCK_TIP = '请先停止该身份再编辑';

function isProfileEditLocked(p) {
  return Boolean(p && (p.running || p.starting || p.embedded_running));
}

// Greyed-out but still focusable/hoverable so the tooltip explains why (disabled buttons swallow hover)
function editLockAttrs(p, normalTitle = '') {
  if (isProfileEditLocked(p)) return ` aria-disabled="true" title="运行中 · ${PROFILE_EDIT_LOCK_TIP}"`;
  return normalTitle ? ` title="${escapeHtml(normalTitle)}"` : '';
}

// Cache pruning follows the same rule as editing: not while running or starting
function pruneLockAttrs(p) {
  return isProfileEditLocked(p) ? ' aria-disabled="true" title="运行中 · 请先停止该身份再清理缓存"' : '';
}

function requestEditProfile(profileId) {
  const p = state.profiles.find((x) => x.id === profileId);
  if (isProfileEditLocked(p)) {
    toast(`该身份运行中，${PROFILE_EDIT_LOCK_TIP}`, true);
    return;
  }
  if (typeof openProfileModal === 'function') openProfileModal(profileId);
}

function requestDeleteProfile(profileId) {
  const p = state.profiles.find((x) => x.id === profileId);
  if (isProfileEditLocked(p)) {
    toast(`该身份运行中，请先停止该身份再删除`, true);
    return;
  }
  if (typeof deleteProfile === 'function') deleteProfile(profileId);
}

function renderSidebar() {
  const filterRow = document.getElementById('appFilterRow');
  if (filterRow) {
    const runningTotal = state.profiles.filter((p) => p.running).length;
    const chips = [
      { id: 'ALL', label: `全部 (${state.profiles.length})` },
      { id: 'RUNNING', label: `运行 (${runningTotal})` },
      ...state.apps.map((a) => ({
        id: a.target_app || a.id,
        label: a.name,
      })),
      { id: 'GLOBAL', label: '通用网页' },
    ];
    // P2: one filter system. Status/app chips and tag chips both live here; the
    // overview no longer has its own tag bar (card tags still toggle the same filter).
    const tagCounts = new Map();
    for (const p of state.profiles) {
      for (const rawTag of p.tags || []) {
        const t = String(rawTag || '').trim();
        if (t) tagCounts.set(t, (tagCounts.get(t) || 0) + 1);
      }
    }
    const tagChips = [...tagCounts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(
        ([t, cnt]) => `
          <button
            type="button"
            class="chip chip-tag ${state.tagFilter === t ? 'active' : ''}"
            onclick="setTagFilter('${escapeHtml(t)}')"
            title="按标签筛选（再次点击取消）"
          >#${escapeHtml(t)} <span class="chip-cnt">${cnt}</span></button>
        `
      )
      .join('');
    filterRow.innerHTML =
      chips
        .map(
          (c) => `
          <button
            type="button"
            class="chip ${state.appFilter === c.id ? 'active' : ''}"
            onclick="setAppFilter('${escapeHtml(c.id)}')"
          >${escapeHtml(c.label)}</button>
        `
        )
        .join('') + (tagChips ? `<span class="filter-sep"></span>${tagChips}` : '');
  }

  // Attention banner
  const attnList = state.profiles.filter(profileNeedsAttention);
  const banner = document.getElementById('attnBanner');
  const bannerTxt = document.getElementById('attnBannerText');
  if (banner && bannerTxt) {
    if (attnList.length > 0) {
      banner.style.display = 'flex';
      bannerTxt.textContent = `${attnList.length} 个身份需要关注（插件缺失或状态预警）`;
    } else {
      banner.style.display = 'none';
    }
  }

  const listEl = document.getElementById('profileList');
  if (listEl) {
    const filtered = getVisibleFilteredProfiles();
    if (filtered.length === 0) {
      listEl.innerHTML = `
        <div style="padding:28px 14px;text-align:center;color:var(--text-3);font-size:var(--fs-xs);">
          暂无匹配的隔离身份<br/>点击右上角「新建身份」开始创建
        </div>
      `;
    } else {
      const embList = filtered.filter((p) => p.engine_id === 'webview2-embedded');
      const fpList = filtered.filter((p) => p.engine_id !== 'webview2-embedded');
      let shortcutIdx = 0;
      const chunks = [];

      const renderGroup = (key, label, engineVal, items) => {
        if (items.length === 0 && state.searchQuery.trim()) return;
        const collapsed = Boolean(state.collapsedGroups[key]);
        chunks.push(`
          <div class="eng-group-head">
            <button type="button" class="eng-group-toggle ${collapsed ? 'collapsed' : ''}" onclick="toggleEngineGroup('${key}')">
              <svg class="i chev" style="width:12px;height:12px;"><use href="#i-chev"/></svg>
              <span>${label} · ${items.length}</span>
            </button>
            <button type="button" class="eng-group-add" onclick="openProfileModalWithEngine('${engineVal}')" title="新建${label}身份">
              <svg class="i" style="width:13px;height:13px;"><use href="#i-plus"/></svg>
            </button>
          </div>
        `);
        if (!collapsed) {
          for (const item of items) {
            shortcutIdx += 1;
            chunks.push(renderSidebarRow(item, shortcutIdx));
          }
        }
      };

      renderGroup('embedded', '内置单窗', 'webview2-embedded', embList);
      renderGroup('fp', '独立防指纹浏览器', 'fingerprint-chromium', fpList);
      listEl.innerHTML = chunks.join('');
    }
  }

  // Concurrency meter in footer
  const poolPill = document.getElementById('poolPill');
  const poolFill = document.getElementById('poolBarFill');
  const countLine = document.getElementById('sidebarCountLine');
  const pct =
    state.maxConcurrent > 0
      ? Math.min(100, Math.round((state.runningCount / state.maxConcurrent) * 100))
      : 0;
  if (poolPill) {
    poolPill.textContent = `${state.runningCount} / ${state.maxConcurrent} · 同IP≤${state.sameNetworkMax}`;
    poolPill.classList.toggle('warn', state.runningCount >= state.maxConcurrent);
  }
  if (poolFill) {
    poolFill.style.width = `${pct}%`;
    poolFill.classList.toggle('warn', pct >= 70 && pct < 100);
    poolFill.classList.toggle('full', pct >= 100);
  }
  if (countLine) {
    countLine.textContent = `${state.profiles.length} 个身份 · ${state.runningCount} 运行中`;
  }
}

function jumpToAttentionProfile() {
  const first = state.profiles.find(profileNeedsAttention);
  if (first) selectProfile(first.id);
}

// ---------------- Overview Grid & Batch Action Bar ----------------

function toggleBatchProfile(profileId, ev) {
  if (ev) ev.stopPropagation();
  if (state.selectedBatchIds.has(profileId)) {
    state.selectedBatchIds.delete(profileId);
  } else {
    state.selectedBatchIds.add(profileId);
  }
  renderWorkspace();
}

function clearBatchSelection() {
  state.selectedBatchIds.clear();
  renderBatchBar();
  renderOverviewWorkspace();
}

function renderBatchBar() {
  const bar = document.getElementById('overviewBatchBar');
  const cntEl = document.getElementById('batchSelectedCount');
  if (!bar) return;
  const isOverview = state.viewMode === 'overview' || !state.selectedProfileId;
  const n = state.selectedBatchIds.size;
  if (isOverview && n > 0) {
    bar.style.display = 'flex';
    if (cntEl) cntEl.textContent = `已选 ${n} 个`;
  } else {
    bar.style.display = 'none';
  }
}

async function runBatchAction(action, extraBody = {}) {
  const ids = [...state.selectedBatchIds];
  if (ids.length === 0) {
    toast('请先勾选至少一个身份卡片', true);
    return;
  }
  // Dangerous batch actions (stop all checked, remove a tag) ask first, with the count
  const confirmText = window.PrismCommandPaletteCore?.batchConfirmMessage(action, ids.length, extraBody) || '';
  if (confirmText && !window.confirm(confirmText)) return;
  try {
    const res = await api('/api/profiles/batch', {
      method: 'POST',
      body: { action, profile_ids: ids, ...extraBody },
    });
    const skipped = res.skipped || [];
    const skippedCount = skipped.length;
    const msg =
      skippedCount > 0
        ? `批量执行完成：成功 ${res.updated_count} 个，拦截/跳过 ${skippedCount} 个`
        : `批量执行完成：已处理 ${res.updated_count} 个身份`;
    toast(msg);
    appendLog(skippedCount > 0 ? 'warn' : 'ok', msg);
    for (const sk of skipped) {
      const name = state.profiles.find((x) => x.id === sk.id)?.name || sk.id;
      appendLog('warn', `已跳过「${name}」：${sk.reason || '未说明原因'}`);
    }
    if (skippedCount > 0) showBatchSkippedDetails(res);
    if (action === 'close' || action === 'assign_tag' || action === 'remove_tag' || action === 'assign_relay') {
      state.selectedBatchIds.clear();
    }
    await refreshBootstrap(true);
  } catch (err) {
    toast(`批量操作失败：${err.message}`, true);
  }
}

// Skipped identities and reasons (e.g. 运行中) stay viewable after the toast fades
function showBatchSkippedDetails(res) {
  const skipped = res.skipped || [];
  const rows = skipped
    .map((sk) => {
      const name = state.profiles.find((x) => x.id === sk.id)?.name || sk.id;
      return `<li><strong>${escapeHtml(name)}</strong><span>${escapeHtml(sk.reason || '未说明原因')}</span></li>`;
    })
    .join('');
  document.getElementById('batchPromptTitle').textContent = '批量操作结果';
  document.getElementById('batchPromptBody').innerHTML = `
    <div class="batch-result-sum">成功 <b>${Number(res.updated_count) || 0}</b> 个 · 跳过 <b>${skipped.length}</b> 个</div>
    <details class="batch-skip-details" open>
      <summary>查看跳过的身份与原因</summary>
      <ul class="batch-skip-list">${rows}</ul>
    </details>
    <div style="display:flex;justify-content:flex-end;margin-top:6px;">
      <button type="button" class="btn btn-sm btn-primary" onclick="closeModal('batchPromptModal')">知道了</button>
    </div>
  `;
  openModal('batchPromptModal');
}

function promptBatchTag() {
  const n = state.selectedBatchIds.size;
  if (n === 0) return;
  const allTags = [];
  for (const p of state.profiles) {
    for (const t of p.tags || []) {
      if (t && !allTags.includes(t)) allTags.push(t);
    }
  }
  document.getElementById('batchPromptTitle').textContent = `批量设置分组标签（已选 ${n} 个）`;
  document.getElementById('batchPromptBody').innerHTML = `
    <div class="form-field">
      <label>标签名称（输入新标签或点击下方现有标签快速填入）</label>
      <input id="bpTagInput" placeholder="例如：主力、调研、轮换" />
    </div>
    ${
      allTags.length > 0
        ? `<div class="filter-row">${allTags
            .map(
              (t) =>
                `<button type="button" class="ov-tag-chip" onclick="document.getElementById('bpTagInput').value='${escapeHtml(t)}'">#${escapeHtml(t)}</button>`
            )
            .join('')}</div>`
        : ''
    }
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px;">
      <button type="button" class="btn btn-sm" onclick="closeModal('batchPromptModal')">取消</button>
      <button type="button" class="btn btn-sm btn-danger" onclick="submitBatchTagModal('remove_tag')">移除此标签</button>
      <button type="button" class="btn btn-sm btn-primary" onclick="submitBatchTagModal('assign_tag')">添加此标签</button>
    </div>
  `;
  openModal('batchPromptModal');
  setTimeout(() => document.getElementById('bpTagInput')?.focus(), 40);
}

async function submitBatchTagModal(action) {
  const tag = (document.getElementById('bpTagInput')?.value || '').trim().replace(/^#/, '');
  if (!tag) {
    toast('请输入标签名称', true);
    return;
  }
  closeModal('batchPromptModal');
  await runBatchAction(action, { tag });
}

function promptBatchRelay() {
  const n = state.selectedBatchIds.size;
  if (n === 0) return;
  const nodes = state.relays?.nodes || [];
  const opts = [
    `<option value="__direct__">本机直连（清空代理绑定）</option>`,
    ...nodes.map(
      (nd) =>
        `<option value="${escapeHtml(nd.id)}">${escapeHtml(nd.name)} (${escapeHtml(nd.url)})</option>`
    ),
  ].join('');
  document.getElementById('batchPromptTitle').textContent = `批量更换代理出口（已选 ${n} 个）`;
  document.getElementById('batchPromptBody').innerHTML = `
    <div class="form-field">
      <label>选择代理池节点</label>
      <select id="bpRelaySelect">${opts}</select>
    </div>
    <div class="form-field">
      <label>或手动输入独立代理地址（优先于上方节点）</label>
      <input id="bpCustomProxyInput" placeholder="例如：http://127.0.0.1:7897 或 socks5://127.0.0.1:1080" />
    </div>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px;">
      <button type="button" class="btn btn-sm" onclick="closeModal('batchPromptModal')">取消</button>
      <button type="button" class="btn btn-sm btn-primary" onclick="submitBatchRelayModal()">应用至所选身份</button>
    </div>
  `;
  openModal('batchPromptModal');
}

async function submitBatchRelayModal() {
  const custom = (document.getElementById('bpCustomProxyInput')?.value || '').trim();
  const selVal = document.getElementById('bpRelaySelect')?.value || '__direct__';
  const relay_id = custom ? '' : selVal === '__direct__' ? '' : selVal;
  closeModal('batchPromptModal');
  await runBatchAction('assign_relay', { relay_id, custom_proxy: custom });
}

function renderOverviewWorkspace() {
  const topbar = document.getElementById('workspaceTopbar');
  const body = document.getElementById('workspaceBody');
  const filtered = sortOverviewProfiles(getVisibleFilteredProfiles());

  const appObj =
    state.appFilter && !['ALL', 'RUNNING', 'GLOBAL'].includes(state.appFilter)
      ? getAppMeta(state.appFilter)
      : null;
  const scopeLabel =
    state.appFilter === 'ALL'
      ? '全部隔离身份总览'
      : state.appFilter === 'RUNNING'
        ? '运行中身份总览'
        : state.appFilter === 'GLOBAL'
          ? '通用网页容器总览'
          : `${appObj ? appObj.name : state.appFilter.toUpperCase()} 身份总览`;

  const tagCounts = new Map();
  for (const p of state.profiles) {
    for (const rawTag of p.tags || []) {
      const t = String(rawTag || '').trim();
      if (!t) continue;
      tagCounts.set(t, (tagCounts.get(t) || 0) + 1);
    }
  }
  const allTags = [...tagCounts.entries()].sort((a, b) => b[1] - a[1]);

  if (state.overviewSort.startsWith('metric:')) {
    const metricId = state.overviewSort.slice('metric:'.length);
    const stillExists = state.sortMetrics.some((m) => m.id === metricId);
    if (!stillExists) state.overviewSort = 'default';
  }

  const metricOpts = state.sortMetrics
    .map((m) => {
      const val = `metric:${m.id}`;
      return `<option value="${escapeHtml(val)}" ${state.overviewSort === val ? 'selected' : ''}>${escapeHtml(m.label)}</option>`;
    })
    .join('');

  topbar.innerHTML = `
    <div class="ws-left">
      <div class="active-identity-row1 ws-title">
        <svg class="i" style="color:var(--accent);flex:none;"><use href="#i-grid"/></svg>
        <span class="ws-title-text" title="${escapeHtml(scopeLabel)}">${escapeHtml(scopeLabel)}</span>
        <span class="meta-tag" style="flex:none;">${filtered.length} / ${state.profiles.length}</span>
      </div>
      <span class="ws-meta-inline">卡片左上角勾选可批量启动、停止、改标签或换代理</span>
    </div>
    <div class="topbar-actions">
      <select class="overview-sort-select" onchange="setOverviewSort(this.value)" title="卡片排序方式">
        <option value="default" ${state.overviewSort === 'default' ? 'selected' : ''}>默认排序（置顶优先）</option>
        <option value="running_first" ${state.overviewSort === 'running_first' ? 'selected' : ''}>运行中优先</option>
        ${metricOpts}
        <option value="size_desc" ${state.overviewSort === 'size_desc' ? 'selected' : ''}>缓存占用由高到低</option>
        <option value="name_asc" ${state.overviewSort === 'name_asc' ? 'selected' : ''}>名称 A-Z</option>
      </select>
      <button type="button" class="btn btn-sm ws-refresh-btn" onclick="refreshBootstrap(false)" title="刷新">
        <svg class="i"><use href="#i-refresh"/></svg><span>刷新</span>
      </button>
    </div>
  `;

  if (state.profiles.length === 0) {
    body.innerHTML = `
      <div class="empty-state">
        <div class="brand-icon" style="width:52px;height:52px;border-radius:14px;"><svg class="i lg"><use href="#i-prism"/></svg></div>
        <h3>欢迎使用 PrismDock v${escapeHtml(state.version)}</h3>
        <p style="max-width:440px;color:var(--text-2);font-size:var(--fs-sm);line-height:1.65;">
          点击上方 <b>+ 新建身份</b> 即可创建全隔离多账号容器；也可在左侧「插件」中心一键安装网站适配或效率增强插件。
        </p>
        <button type="button" class="btn btn-primary btn-lg" onclick="openProfileModal()"><svg class="i"><use href="#i-plus"/></svg>新建第一个隔离身份</button>
      </div>
    `;
    renderBatchBar();
    return;
  }

  const tagBarHtml = ''; // P2: tag filtering moved into the sidebar filter row

  if (filtered.length === 0) {
    body.innerHTML = `
      ${tagBarHtml}
      <div class="empty-state" style="padding:48px 20px;">
        <div><svg class="i" style="width:26px;height:26px;opacity:.5;"><use href="#i-search"/></svg></div>
        <div style="font-size:var(--fs-md);font-weight:600;">当前筛选条件下暂无匹配身份</div>
        <button type="button" class="btn btn-sm" onclick="resetOverviewFilters()">重置所有筛选</button>
      </div>
    `;
    renderBatchBar();
    return;
  }

  const cardsHtml = filtered
    .map((p) => {
      const isEmb = p.engine_id === 'webview2-embedded';
      const checked = state.selectedBatchIds.has(p.id);
      const pinned = state.pinnedProfileIds.includes(p.id);
      const needsAttn = profileNeedsAttention(p);
      const avBg = profileAvatarColor(p);
      const avTxt = avatarLetters(p.name);
      const mb = Number(p.storage?.reclaimable_mb || 0).toFixed(1);
      const relayText = getProfileRelayLabel(p);
      const tagsHtml = (p.tags || [])
        .map(
          (t) =>
            `<span class="meta-tag ov-inline-tag ${state.tagFilter === t ? 'active' : ''}" onclick="event.stopPropagation(); setTagFilter('${escapeHtml(t)}')">#${escapeHtml(t)}</span>`
        )
        .join('');
      const pluginBadges = getProfileBadges(p)
        .map((b) => {
          const toneCls =
            b.tone === 'danger'
              ? 'tone-danger'
              : b.tone === 'warn'
                ? 'tone-warn'
                : b.tone === 'ok'
                  ? 'tone-ok'
                  : b.tone === 'accent'
                    ? 'tone-accent'
                    : '';
          return `<span class="ov-plugin-badge ${toneCls}" title="${escapeHtml(b.title || '')}">${escapeHtml(b.text)}</span>`;
        })
        .join('');

      const actionHtml = isEmb
        ? p.embedded_running
          ? `
              <button type="button" class="btn btn-xs btn-primary" onclick="event.stopPropagation(); openEmbeddedProfile('${escapeHtml(p.id)}')">切入窗口</button>
              <button type="button" class="btn btn-xs btn-danger" onclick="event.stopPropagation(); closeEmbeddedProfile('${escapeHtml(p.id)}')">关闭</button>
            `
          : `<button type="button" class="btn btn-xs btn-primary" onclick="event.stopPropagation(); openEmbeddedProfile('${escapeHtml(p.id)}')">启动会话</button>`
        : p.running
          ? `
              <button type="button" class="btn btn-xs btn-green" onclick="event.stopPropagation(); focusProfile('${escapeHtml(p.id)}')">置顶</button>
              <button type="button" class="btn btn-xs btn-danger" onclick="event.stopPropagation(); closeProfile('${escapeHtml(p.id)}')">关闭</button>
            `
          : isFpKernelReady()
            ? `<button type="button" class="btn btn-xs btn-primary" onclick="event.stopPropagation(); launchProfile('${escapeHtml(p.id)}')">启动窗口</button>`
            : `<button type="button" class="btn btn-xs btn-primary" onclick="event.stopPropagation(); openSettingsToEngine()" title="${FP_KERNEL_MISSING_TIP}">安装防指纹内核</button>`;

      return `
        <div
          class="ov-card ${p.running ? 'is-running' : ''} ${checked ? 'checked' : ''}"
          data-profile-id="${escapeHtml(p.id)}"
          onclick="selectProfile('${escapeHtml(p.id)}')"
          oncontextmenu="openProfileContextMenu(event, '${escapeHtml(p.id)}')"
        >
          <div class="ov-card-head">
            <div class="ov-card-title-wrap">
              <button
                type="button"
                class="ov-card-ck"
                onclick="toggleBatchProfile('${escapeHtml(p.id)}', event)"
                title="勾选进行批量操作"
              >
                <svg class="i" style="width:12px;height:12px;"><use href="#i-check"/></svg>
              </button>
              <div class="id-av" style="width:30px;height:30px;border-radius:8px;font-size:var(--fs-xs);background:${avBg}">
                ${escapeHtml(avTxt)}
                <span class="id-st ${p.running ? 'on' : needsAttn ? 'warn' : ''}"></span>
              </div>
              <div style="min-width:0;">
                <div class="ov-card-name">${escapeHtml(p.name)} ${pinned ? '<span style="color:var(--accent-text);font-size:var(--fs-xs);">★</span>' : ''}</div>
                <div class="ov-card-sub">${escapeHtml(p.email || relayText)}</div>
                ${profileNotesHtml(p, 'ov-card-notes')}
              </div>
            </div>
            ${Number(mb) > 0 ? `<span class="ov-card-size">${mb} MB</span>` : ''}
          </div>

          <div class="ov-card-meta">
            ${getAppBadgeHtml(p)}
            <span class="engine-tag ${isEmb ? 'engine-embedded' : 'engine-fp'}">${getEngineLabel(p.engine_id)}</span>
            ${pluginBadges}
            ${tagsHtml}
          </div>

          <div class="ov-card-quota">${renderCardSlotHtml(p)}</div>

          <div class="ov-card-foot">
            <div class="ov-card-foot-left">${actionHtml}</div>
            <div class="ov-card-foot-right">
              <!-- P1-10: click the card for details; edit / copy / delete live in the More menu -->
              <button type="button" class="icon-btn" onclick="openProfileContextMenu(event, '${escapeHtml(p.id)}')" title="更多操作">
                <svg class="i"><use href="#i-more"/></svg>
              </button>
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
  renderBatchBar();
}

// ---------------- Center Workbench View ----------------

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
      toast(`操作失败: ${err.message}`, true);
    }
  }
}

function renderPluginDetailSections(p) {
  window.__detailChipActions = [];
  const sections = getProfilePresentation(p).detail_sections;
  if (!Array.isArray(sections) || sections.length === 0) return '';
  return sections
    .map((sec) => {
      let rightMeta = '';
      if (sec.workbench_plugin_id) {
        rightMeta = `<button type="button" style="font-size:var(--fs-xs);color:var(--accent-text);" onclick="openPluginWorkbench('${escapeHtml(sec.workbench_plugin_id)}')">${escapeHtml(sec.workbench_label || '管理 →')}</button>`;
      } else if (sec.captured_at) {
        rightMeta = `<span>同步于 ${escapeHtml(formatLocalReset(sec.captured_at, 'datetime'))}</span>`;
      } else if (sec.badge || sec.right_badge) {
        rightMeta = `<span class="meta-tag">${escapeHtml(sec.badge || sec.right_badge)}</span>`;
      } else if (sec.subtitle) {
        rightMeta = `<span>${escapeHtml(sec.subtitle)}</span>`;
      }

      let innerHtml = '';
      if (Array.isArray(sec.meters) && sec.meters.length > 0) {
        const items = sec.meters
          .map((m) => {
            const pct = Math.max(0, Math.min(100, Number(m.used_pct ?? m.pct ?? 0)));
            const tone =
              m.tone === 'danger' || m.tone === 'warn' || m.tone === 'ok'
                ? m.tone
                : usedToneClass(pct);
            const valueText =
              m.value_text ||
              (m.limit ? `${formatQuotaNum(m.used || 0)} / ${formatQuotaNum(m.limit)}` : `${pct.toFixed(1)}%`);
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
                  <span style="font-weight:600;color:var(--text);">${escapeHtml(m.label || '')}</span>
                  <span class="meta-tag ${tone === 'danger' ? 'err' : tone === 'ok' ? 'ok' : ''}">${escapeHtml(valueText)}</span>
                </div>
                <div class="quota-bar-track" style="height:7px;">
                  <div class="quota-bar-fill ${tone}" style="width:${pct}%"></div>
                </div>
                ${exactLine ? `<div class="stat-val" style="font-size:var(--fs-xs);">${escapeHtml(exactLine)}</div>` : ''}
                ${subLine ? `<div class="stat-sub">${escapeHtml(subLine)}</div>` : ''}
              </div>
            `;
          })
          .join('');
        innerHtml += `<div class="info-grid" style="grid-template-columns:repeat(${Math.min(sec.meters.length, 2)}, minmax(0,1fr));">${items}</div>`;
      } else if (Array.isArray(sec.kv_rows || sec.kv_items) && (sec.kv_rows || sec.kv_items).length > 0) {
        const kvs = (sec.kv_rows || sec.kv_items)
          .map(
            (r) => `
            <div class="stat-box">
              <div class="stat-label"><span>${escapeHtml(r.label || '')}</span></div>
              <div class="stat-val">${escapeHtml(r.value || '')}</div>
              ${r.sub ? `<div class="stat-sub">${escapeHtml(r.sub)}</div>` : ''}
            </div>
          `
          )
          .join('');
        innerHtml += `<div class="info-grid">${kvs}</div>`;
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
                  return `<button type="button" class="skill-cap" onclick="onDetailChipClick(${idx})" title="${escapeHtml(it.title || it.label || '')}">${escapeHtml(it.label || '')}</button>`;
                })
                .join('')
            : `<span style="font-size:var(--fs-xs);color:var(--text-3);">${escapeHtml(sec.empty_text || '暂无内容')}</span>`;
        innerHtml += `<div class="skill-capsules">${chipsHtml}</div>`;
      } else if (sec.body) {
        innerHtml += `<div style="font-size:var(--fs-xs);color:var(--text-2);line-height:1.55;">${escapeHtml(sec.body)}</div>`;
      }
      if (sec.note) {
        innerHtml += `<div class="notice-bar" style="margin-top:6px;">${escapeHtml(sec.note)}</div>`;
      }
      return `
        <div class="section-card">
          <div class="section-title">
            <span>${escapeHtml(sec.title)}</span>
            ${rightMeta}
          </div>
          ${innerHtml}
        </div>
      `;
    })
    .join('');
}

function renderWorkspace() {
  const p = state.profiles.find((x) => x.id === state.selectedProfileId);
  if (!p || state.viewMode === 'overview') {
    renderOverviewWorkspace();
    return;
  }

  renderBatchBar();
  const topbar = document.getElementById('workspaceTopbar');
  const body = document.getElementById('workspaceBody');
  const isEmb = p.engine_id === 'webview2-embedded';
  const avBg = profileAvatarColor(p);
  const avTxt = avatarLetters(p.name);
  const targetUrl =
    p.app_plugin?.home_url || p.home_url || (p.start_urls && p.start_urls[0]) || '通用隔离浏览器会话';
  const relayDesc = getProfileRelayLabel(p);

  topbar.innerHTML = `
    <div class="ws-left">
      <div class="id-av" style="width:28px;height:28px;border-radius:7px;font-size:var(--fs-xs);background:${avBg}">
        ${escapeHtml(avTxt)}
      </div>
      <strong class="ws-name" title="${escapeHtml(profileNotesText(p) ? `${p.name}\n备注：${profileNotesText(p)}` : p.name)}">${escapeHtml(p.name)}</strong>
      <span class="ws-addr-pill" title="${escapeHtml(targetUrl)}">
        <svg class="i" style="width:12px;height:12px;opacity:.7;"><use href="#i-globe"/></svg>
        <span>${escapeHtml(targetUrl)}</span>
      </span>
      ${getAppBadgeHtml(p)}
    </div>
    <div class="topbar-actions">
      ${
        isEmb
          ? p.embedded_running
            ? `
                <button type="button" class="btn btn-primary btn-sm" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')" title="切入内置窗口">
                  <svg class="i"><use href="#i-zap"/></svg><span>切入</span>
                </button>
                <button type="button" class="btn btn-danger btn-sm" onclick="closeEmbeddedProfile('${escapeHtml(p.id)}')" title="关闭内置会话">
                  <svg class="i"><use href="#i-stop"/></svg><span>关闭</span>
                </button>
              `
            : `<button type="button" class="btn btn-primary btn-sm" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')" title="启动会话并进入网页">
                <svg class="i"><use href="#i-play"/></svg><span>启动</span>
              </button>`
          : p.running
            ? `
                <button type="button" class="btn btn-green btn-sm" onclick="focusProfile('${escapeHtml(p.id)}')" title="置顶并右半屏贴齐">
                  <svg class="i"><use href="#i-focus"/></svg><span>置顶</span>
                </button>
                <button type="button" class="btn btn-danger btn-sm" onclick="closeProfile('${escapeHtml(p.id)}')" title="关闭浏览器进程">
                  <svg class="i"><use href="#i-stop"/></svg><span>关闭</span>
                </button>
              `
            : fpLaunchButtonsHtml(p, 'btn-sm', '启动', { compact: true, fullLabel: '启动独立防指纹浏览器' })
      }
      <button type="button" class="btn btn-sm ws-secondary" onclick="duplicateProfile('${escapeHtml(p.id)}')" title="以此档案为模板复制创建新身份">
        <svg class="i"><use href="#i-copy"/></svg><span>复制</span>
      </button>
      <button type="button" class="btn btn-sm ws-secondary" onclick="requestEditProfile('${escapeHtml(p.id)}')"${editLockAttrs(p, '编辑身份档案 (F2)')}>
        <svg class="i"><use href="#i-edit"/></svg><span>编辑</span>
      </button>
      <button type="button" class="icon-btn ws-more-btn" onclick="openProfileContextMenu(event, '${escapeHtml(p.id)}')" title="更多操作">
        <svg class="i"><use href="#i-more"/></svg>
      </button>
      <button type="button" class="icon-btn" onclick="togglePluginDrawer()" title="展开/收起右侧面板 (Alt+P)">
        <svg class="i"><use href="#i-panel"/></svg>
      </button>
    </div>
  `;

  const missingPluginNotice = p.app_plugin_missing
    ? `
      <div class="notice-bar warn" style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <span>⚠ 未安装应用插件「<b>${escapeHtml(p.app_id)}</b>」，但您的登录态、隔离目录与代理配置完整保留，仍可通用模式正常访问。</span>
        <button type="button" class="btn btn-xs btn-primary" onclick="openPluginCenterToStore('${escapeHtml(p.app_id)}')"><svg class="i"><use href="#i-download"/></svg>去在线商店安装</button>
      </div>
    `
    : '';

  // Primary Hero / Status Card
  let heroHtml = '';
  if (!p.running) {
    heroHtml = `
      <div class="launch-card">
        <div class="launch-av" style="background:${avBg}">${escapeHtml(avTxt)}</div>
        <div class="launch-title">${escapeHtml(p.name)}</div>
        <div class="launch-sub">${escapeHtml(p.email || targetUrl)}</div>
        ${profileNotesHtml(p, 'launch-notes')}
        <div class="launch-kv">
          <div class="launch-kv-cell"><span>隔离模式</span><b>${getEngineLabel(p.engine_id)}</b></div>
          <div class="launch-kv-cell"><span>网络出口</span><b>${escapeHtml(relayDesc)}</b></div>
          <div class="launch-kv-cell"><span>缓存占用</span><b>${Number(p.storage?.reclaimable_mb || 0).toFixed(1)} MB</b></div>
          <div class="launch-kv-cell"><span>指纹与时区</span><b>${escapeHtml(p.custom_timezone || '按出口 IP 自动对齐')}</b></div>
        </div>
        <div class="launch-cta-row">
          ${
            isEmb
              ? `<button type="button" class="btn btn-primary btn-lg" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')">
                  <svg class="i"><use href="#i-play"/></svg><span>启动会话并进入网页</span>
                </button>`
              : fpLaunchButtonsHtml(p, 'btn-lg', '启动独立防指纹浏览器')
          }
          <button type="button" class="btn btn-lg" onclick="requestEditProfile('${escapeHtml(p.id)}')"${editLockAttrs(p)}>编辑配置</button>
        </div>
      </div>
    `;
  } else if (isEmb) {
    heroHtml = `
      <div class="launch-card" style="border-color:var(--green-border);">
        <div class="launch-av" style="background:${avBg}">${escapeHtml(avTxt)}</div>
        <div class="launch-title">${escapeHtml(p.name)} · 内置容器运行中</div>
        <div class="launch-sub">独立 WebView2 Cookie 与指纹容器已激活 · 支持秒切与静默休眠</div>
        ${profileNotesHtml(p, 'launch-notes')}
        <div class="launch-cta-row">
          <button type="button" class="btn btn-primary btn-lg" onclick="openEmbeddedProfile('${escapeHtml(p.id)}')"><svg class="i"><use href="#i-zap"/></svg>切入实时内置窗口</button>
          <button type="button" class="btn btn-lg" onclick="refreshPanels(true)">↻ 同步插件状态</button>
          <button type="button" class="btn btn-danger btn-lg" onclick="closeEmbeddedProfile('${escapeHtml(p.id)}')">关闭会话</button>
        </div>
      </div>
    `;
  } else {
    const startUrlsList =
      Array.isArray(p.start_urls) && p.start_urls.length > 0
        ? p.start_urls
        : ['默认新标签页（自由多标签浏览）'];
    heroHtml = `
      <div class="launch-card" style="border-color:var(--green-border);">
        <div class="launch-av" style="background:${avBg}">${escapeHtml(avTxt)}</div>
        <div class="launch-title">${escapeHtml(p.name)} · 独立浏览器运行中</div>
        <div class="launch-sub">已通过独立 C++ 防指纹 Chromium 进程隔离运行（启动页：${escapeHtml(startUrlsList.join(', '))}）</div>
        ${profileNotesHtml(p, 'launch-notes')}
        <div class="launch-cta-row">
          <button type="button" class="btn btn-green btn-lg" onclick="focusProfile('${escapeHtml(p.id)}')"><svg class="i"><use href="#i-focus"/></svg>置顶并右半屏贴齐</button>
          <button type="button" class="btn btn-lg" onclick="requestEditProfile('${escapeHtml(p.id)}')"${editLockAttrs(p)}>编辑配置</button>
          <button type="button" class="btn btn-danger btn-lg" onclick="closeProfile('${escapeHtml(p.id)}')"><svg class="i"><use href="#i-stop"/></svg>关闭浏览器进程</button>
        </div>
      </div>
    `;
  }

  const pluginSectionsHtml = renderPluginDetailSections(p);
  const storage = p.storage || { reclaimable_mb: 0, total_mb: 0, cache_bytes: 0 };

  body.innerHTML = `
    ${missingPluginNotice}
    ${heroHtml}
    ${pluginSectionsHtml}
    <div class="section-card">
      <div class="section-title">
        <span>隔离容器与存储状态</span>
        <span class="id-info-hint" title="身份 ID：${escapeHtml(p.id)}（点击复制）" onclick="navigator.clipboard?.writeText('${escapeHtml(p.id)}').then(() => toast('已复制身份 ID'))">
          <svg class="i"><use href="#i-info"/></svg>
        </span>
      </div>
      <div class="info-grid">
        <div class="stat-box">
          <div class="stat-label">网络与并发策略</div>
          <div class="stat-val">${escapeHtml(relayDesc)}</div>
          <div class="stat-sub">同出口上限 ${state.sameNetworkMax} · 全局上限 ${state.maxConcurrent}</div>
        </div>
        <div class="stat-box">
          <div class="stat-label">独立数据目录</div>
          <div class="stat-val" style="font-size:var(--fs-xs);">${escapeHtml(p.user_data_dir || '首次启动后创建')}</div>
          <div class="stat-sub">语言：${escapeHtml(p.lang || 'en-US')} · 种子：#${escapeHtml(String(p.fingerprint_seed || ''))}</div>
        </div>
        <div class="stat-box">
          <div class="stat-label">可瘦身缓存占用</div>
          <div class="stat-val">${Number(storage.reclaimable_mb || 0).toFixed(2)} MB</div>
          <div class="stat-sub" style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span>Cookie 100% 免疫</span>
            <button type="button" class="btn btn-xs" onclick="pruneProfileCache('${escapeHtml(p.id)}')"${pruneLockAttrs(p)}><svg class="i"><use href="#i-trash"/></svg>瘦身缓存</button>
          </div>
        </div>
      </div>
    </div>
  `;
}

// ---------------- Right Drawer (Plugins + Profile Inspector) ----------------

function renderProfileInspector() {
  const host = document.getElementById('profileInspectorBody');
  if (!host) return;
  const p = state.profiles.find((x) => x.id === state.selectedProfileId);
  if (!p) {
    host.innerHTML = `
      <div class="dbox">
        <div class="dbox-head"><span>工作台统计</span></div>
        <div class="kvr"><span>身份总数</span><b>${state.profiles.length}</b></div>
        <div class="kvr"><span>活跃会话</span><b>${state.runningCount} / ${state.maxConcurrent}</b></div>
        <div class="kvr"><span>代理池健康</span><b>${state.relays?.healthy || 0} / ${state.relays?.total || 0}</b></div>
        <div class="kvr"><span>总可瘦身缓存</span><b>${Number(state.totalReclaimableMb || 0).toFixed(1)} MB</b></div>
      </div>
      <div class="dbox">
        <div class="dbox-head"><span>快捷键速查</span></div>
        <div class="kvr"><span>快速切换身份</span><b>Ctrl + 1–9</b></div>
        <div class="kvr"><span>命令面板</span><b>Ctrl + Shift + P</b></div>
        <div class="kvr"><span>搜索身份</span><b>Ctrl + K</b></div>
        <div class="kvr"><span>系统设置</span><b>Ctrl + ,</b></div>
        <div class="kvr"><span>收起/展开右侧</span><b>Alt + P</b></div>
      </div>
    `;
    return;
  }

  const relayDesc = getProfileRelayLabel(p);
  const relayUrl = p.custom_proxy || p.relay?.url || '直连出口';
  const storage = p.storage || { total_mb: 0, reclaimable_mb: 0 };

  host.innerHTML = `
    <div class="dbox">
      <div class="dbox-head">
        <span><svg class="i"><use href="#i-globe"/></svg>网络出口</span>
        <span class="meta-tag ${p.running ? 'ok' : ''}">${p.running ? '活跃' : '离线'}</span>
      </div>
      <div class="kvr"><span>代理方案</span><b>${escapeHtml(relayDesc)}</b></div>
      <div class="kvr"><span>通道地址</span><b>${escapeHtml(relayUrl)}</b></div>
      <div class="kvr"><span>WebRTC</span><b>${p.relay_id || p.custom_proxy ? '禁用非代理 UDP' : '默认策略'}</b></div>
      <div class="kvr"><span>时区对齐</span><b>${escapeHtml(p.custom_timezone || '按出口 IP 对齐')}</b></div>
    </div>

    <div class="dbox">
      <div class="dbox-head">
        <span><svg class="i"><use href="#i-download"/></svg>隔离存储与指纹</span>
        <span class="meta-tag">${escapeHtml(getEngineLabel(p.engine_id))}</span>
      </div>
      <div class="kvr"><span>绑定类型</span><b>${escapeHtml(p.app_id || '通用网页')}</b></div>
      <div class="kvr"><span>界面语言</span><b>${escapeHtml(p.lang || 'en-US')}</b></div>
      <div class="kvr"><span>指纹种子</span><b>#${escapeHtml(String(p.fingerprint_seed || ''))}</b></div>
      <div class="kvr"><span>可清理缓存</span><b>${Number(storage.reclaimable_mb || 0).toFixed(2)} MB</b></div>
      <div style="display:flex;gap:6px;margin-top:2px;">
        <button type="button" class="btn btn-xs" style="flex:1;justify-content:center;" onclick="pruneProfileCache('${escapeHtml(p.id)}')"${pruneLockAttrs(p)}><svg class="i"><use href="#i-trash"/></svg>清理缓存</button>
        <button type="button" class="btn btn-xs" style="flex:1;justify-content:center;" onclick="requestEditProfile('${escapeHtml(p.id)}')"${editLockAttrs(p)}><svg class="i"><use href="#i-settings"/></svg>配置</button>
      </div>
    </div>

    <div class="dbox">
      <div class="dbox-head"><span><svg class="i"><use href="#i-puzzle"/></svg>插件视图</span></div>
      <div style="font-size:var(--fs-xs);color:var(--text-2);line-height:1.5;">
        当前已启用 <b>${state.panels.length}</b> 个适用插件面板，可点击「插件扩展」标签查看与执行快捷操作。
      </div>
      <button type="button" class="btn btn-sm btn-primary" style="justify-content:center;" onclick="setMainDrawerMode('plugins')">切回插件扩展面板</button>
    </div>
  `;
}

function renderPluginDrawer(forceRefresh = false) {
  const drawer = document.getElementById('pluginDrawer');
  if (drawer) {
    drawer.classList.toggle('hidden', !state.drawerVisible);
  }
  const scope = getActiveViewScope();
  const activeProfile =
    scope === 'profile' ? state.profiles.find((x) => x.id === state.selectedProfileId) || null : null;
  const allowInspector = scope === 'profile' && Boolean(activeProfile);
  if (!allowInspector && state.drawerMode === 'inspector') {
    state.drawerMode = 'plugins';
  }

  const tabPlugins = document.getElementById('drModeTabPlugins');
  const tabInsp = document.getElementById('drModeTabInspector');
  const pluginsBody = document.getElementById('pluginDrawerBody');
  const inspBody = document.getElementById('profileInspectorBody');
  const isInsp = allowInspector && state.drawerMode === 'inspector';
  if (tabInsp) {
    tabInsp.style.display = allowInspector ? 'inline-flex' : 'none';
    tabInsp.classList.toggle('active', isInsp);
  }
  tabPlugins?.classList.toggle('active', !isInsp);
  if (pluginsBody) pluginsBody.style.display = isInsp ? 'none' : 'flex';
  if (inspBody) inspBody.style.display = isInsp ? 'flex' : 'none';

  renderProfileInspector();

  const body = document.getElementById('pluginDrawerBody');
  if (!body || typeof PrismDrawerHost === 'undefined') return;
  PrismDrawerHost.render(body, {
    panels: state.panels || [],
    plugins: state.plugins || [],
    profileId: allowInspector ? activeProfile.id : '',
    viewScope: scope,
    tagFilter: state.tagFilter && state.tagFilter !== 'ALL' ? state.tagFilter : '',
    theme: resolveEffectiveTheme(state.themePref),
    forceRefresh: Boolean(forceRefresh),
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
    appendLog('ok', `插件 [${panel.plugin_id}] 执行动作 ${act.action_id}`);
    if (act.refresh !== false) {
      await refreshPanels(true);
      renderPluginDrawer(true);
    }
  } catch (err) {
    toast(`操作失败: ${err.message}`, true);
  } finally {
    if (btnEl && btnEl.isConnected) {
      btnEl.disabled = false;
      btnEl.innerHTML = origHtml;
    }
  }
}

async function pingExamplePlugin() {
  try {
    const res = await api('POST', '/api/plugins/example-reference/action', {
      action_id: 'ping',
      profile_id: state.selectedProfileId,
      payload: { ts: new Date().toLocaleTimeString('zh-CN', { hour12: false }) },
    });
    addLog('ok', `Plugin action ok: ${JSON.stringify(res.result)}`);
    toast('✅ 参考插件 Action 回调测试通过');
  } catch (err) {
    toast(`插件调用失败: ${err.message}`, true);
  }
}

function renderLogs() {
  const drawerEl = document.getElementById('logDrawer');
  const toggleBtn = document.getElementById('sbLogToggle');
  const labelEl = document.getElementById('sbLogLabel');
  if (labelEl) labelEl.textContent = `运行日志 (${state.logs.length})`;
  if (drawerEl) drawerEl.style.display = state.logDrawerOpen ? 'flex' : 'none';
  toggleBtn?.classList.toggle('active', state.logDrawerOpen);

  const el = document.getElementById('logLines');
  if (!el) return;
  el.innerHTML = state.logs
    .map(
      (l) =>
        `<div class="log-line"><span class="info">[${escapeHtml(l.time)}]</span> <span class="${escapeHtml(l.level)}">${escapeHtml(l.msg)}</span></div>`
    )
    .join('');
}

// ---------------- Profile Actions & Context Menu ----------------

async function togglePluginDrawer() {
  state.drawerVisible = !state.drawerVisible;
  renderPluginDrawer();
}

async function refreshDrawerNow() {
  const btn = document.getElementById('btnRefreshDrawer');
  btn?.classList.add('is-spinning');
  try {
    await refreshBootstrap(true);
    await refreshPanels(true);
    renderPluginDrawer(true);
    toast('面板状态已刷新');
  } catch (err) {
    toast(`刷新失败：${err.message}`, true);
  } finally {
    setTimeout(() => btn?.classList.remove('is-spinning'), 320);
  }
}

async function setEmbeddedViewVisible(show) {
  try {
    const res = await api('/api/embedded/view', { method: 'POST', body: { show } });
    state.embedded.visible = Boolean(res.visible);
    document.body.classList.toggle(
      'embedded-split',
      Boolean(state.embedded.supported && state.embedded.visible)
    );
    renderHeaderStatus();
  } catch {}
}

async function selectProfile(id) {
  state.selectedProfileId = id;
  state.viewMode = 'workbench';
  const p = state.profiles.find((x) => x.id === id);
  if (p && p.engine_id === 'webview2-embedded' && p.embedded_running && state.embedded.supported) {
    await openEmbeddedProfile(id);
    return;
  }
  if (state.embedded.visible) {
    await setEmbeddedViewVisible(false);
  }
  await refreshPanels();
  renderAll();
}

function openProfileContextMenu(ev, profileId) {
  ev.preventDefault();
  ev.stopPropagation();
  const p = state.profiles.find((x) => x.id === profileId);
  const menu = document.getElementById('profileCtxMenu');
  if (!p || !menu) return;
  // P1-11: mark which identity the menu acts on
  document.querySelectorAll('.ctx-target').forEach((el) => el.classList.remove('ctx-target'));
  document
    .querySelectorAll(`[data-profile-id="${CSS.escape(p.id)}"]`)
    .forEach((el) => el.classList.add('ctx-target'));
  const isEmb = p.engine_id === 'webview2-embedded';
  const pinned = state.pinnedProfileIds.includes(p.id);
  const needsKernel = !isEmb && !p.running && !isFpKernelReady();

  menu.innerHTML = `
    <button type="button" class="ctx-item" onclick="dismissContextMenus(); ${
      isEmb
        ? `openEmbeddedProfile('${escapeHtml(p.id)}')`
        : p.running
          ? `focusProfile('${escapeHtml(p.id)}')`
          : needsKernel
            ? 'openSettingsToEngine()'
            : `launchProfile('${escapeHtml(p.id)}')`
    }"${needsKernel ? ` title="${FP_KERNEL_MISSING_TIP}"` : ''}>
      <span class="ctx-item-left"><svg class="i"><use href="#i-${needsKernel ? 'download' : 'play'}"/></svg><span>${
        p.running ? (isEmb ? '切入内置窗口' : '置顶贴齐窗口') : needsKernel ? '安装防指纹内核' : '启动会话'
      }</span></span>
      <kbd>Enter</kbd>
    </button>
    ${
      p.running
        ? `<button type="button" class="ctx-item" onclick="dismissContextMenus(); ${
            isEmb ? `closeEmbeddedProfile('${escapeHtml(p.id)}')` : `closeProfile('${escapeHtml(p.id)}')`
          }">
            <span class="ctx-item-left"><svg class="i"><use href="#i-stop"/></svg><span>关闭运行窗口</span></span>
          </button>`
        : ''
    }
    <div class="ctx-div"></div>
    <button type="button" class="ctx-item" onclick="dismissContextMenus(); togglePinProfile('${escapeHtml(p.id)}')">
      <span class="ctx-item-left"><svg class="i"><use href="#i-pin"/></svg><span>${pinned ? '取消置顶' : '置顶身份'}</span></span>
    </button>
    <button type="button" class="ctx-item" onclick="dismissContextMenus(); duplicateProfile('${escapeHtml(p.id)}')">
      <span class="ctx-item-left"><svg class="i"><use href="#i-copy"/></svg><span>复制为新身份</span></span>
    </button>
    <button type="button" class="ctx-item" onclick="dismissContextMenus(); requestEditProfile('${escapeHtml(p.id)}')"${editLockAttrs(p)}>
      <span class="ctx-item-left"><svg class="i"><use href="#i-edit"/></svg><span>编辑档案配置</span></span>
      ${isProfileEditLocked(p) ? '<span class="ctx-hint">运行中</span>' : '<kbd>F2</kbd>'}
    </button>
    <div class="ctx-div"></div>
    <button type="button" class="ctx-item danger" onclick="dismissContextMenus(); requestDeleteProfile('${escapeHtml(p.id)}')"${editLockAttrs(p)}>
      <span class="ctx-item-left"><svg class="i"><use href="#i-trash"/></svg><span>删除身份档案</span></span>
      ${isProfileEditLocked(p) ? '<span class="ctx-hint">运行中</span>' : '<kbd>Del</kbd>'}
    </button>
  `;

  menu.classList.add('open');
  const mw = 200;
  const mh = 240;
  const x = Math.min(ev.clientX, window.innerWidth - mw - 10);
  const y = Math.min(ev.clientY, window.innerHeight - mh - 10);
  menu.style.left = `${Math.max(8, x)}px`;
  menu.style.top = `${Math.max(8, y)}px`;
}

async function togglePinProfile(profileId) {
  const idx = state.pinnedProfileIds.indexOf(profileId);
  const next =
    idx >= 0
      ? state.pinnedProfileIds.filter((id) => id !== profileId)
      : [profileId, ...state.pinnedProfileIds];
  try {
    await api('/api/settings', {
      method: 'PUT',
      body: { pinned_profile_ids: next },
    });
    state.pinnedProfileIds = next;
    renderAll();
    toast(idx >= 0 ? '已取消置顶' : '已置顶至分组顶部');
  } catch (err) {
    toast(`更新置顶失败：${err.message}`, true);
  }
}

function duplicateProfile(profileId) {
  const src = state.profiles.find((p) => p.id === profileId);
  if (!src) return;
  if (typeof openProfileModal === 'function') {
    openProfileModal(null, src);
  }
}

function openProfileModalWithEngine(engineId) {
  if (typeof openProfileModal === 'function') {
    openProfileModal(null, { engine_id: engineId });
  }
}

async function openEmbeddedProfile(id) {
  try {
    toast('正在唤醒独立隔离容器...');
    const res = await api('/api/embedded/open', {
      method: 'POST',
      body: { profile_id: id, preflight: true },
    });
    if (res.blocked) {
      toast(res.reason || '操作被规则拦截', true);
      appendLog('warn', res.reason || '内置会话启动被拦截');
      return;
    }
    state.selectedProfileId = id;
    state.viewMode = 'workbench';
    appendLog('ok', `已进入内置容器：${id} (${res.relay ? res.relay.name : '直连'})`);
    await refreshBootstrap(true);
  } catch (err) {
    toast(`打开内置容器失败：${err.message}`, true);
    appendLog('err', `内置容器打开失败：${err.message}`);
  }
}

async function closeEmbeddedProfile(id) {
  try {
    await api('/api/embedded/close', { method: 'POST', body: { profile_id: id } });
    toast('已关闭内置会话并释放内存');
    appendLog('info', `已关闭内置会话：${id}`);
    await refreshBootstrap(true);
  } catch (err) {
    toast(`关闭失败：${err.message}`, true);
  }
}

async function launchProfile(id) {
  const target = state.profiles.find((x) => x.id === id);
  if (target && target.engine_id !== 'webview2-embedded' && !target.running && !isFpKernelReady()) {
    toast(`${FP_KERNEL_MISSING_TIP}，已为你打开安装引导`, true);
    openSettingsToEngine();
    return;
  }
  try {
    toast('正在执行启动前节点测活与启动...');
    const res = await api(`/api/profiles/${encodeURIComponent(id)}/launch`, {
      method: 'POST',
      body: { preflight: true, dock_right: true, sidebar_width: 332 },
    });
    if (res.blocked) {
      toast(res.reason || '启动被风控规则拦截', true);
      appendLog('warn', res.reason || '启动被拦截');
      return;
    }
    state.selectedProfileId = id;
    state.viewMode = 'workbench';
    toast(res.already_running ? '已将运行中的窗口置顶贴齐' : '独立防指纹窗口已启动');
    appendLog('ok', `独立浏览器就绪：${id} (PID ${res.pid || '?'})`);
    await refreshBootstrap(true);
  } catch (err) {
    toast(`启动失败：${err.message}`, true);
    appendLog('err', `启动失败：${err.message}`);
  }
}

async function focusProfile(id) {
  try {
    await api(`/api/profiles/${encodeURIComponent(id)}/focus`, {
      method: 'POST',
      body: { dock_right: state.windowMode === 'dock', sidebar_width: 332, minimize_others: true },
    });
    toast('窗口已置顶并贴齐工作区');
  } catch (err) {
    toast(`置顶失败：${err.message}`, true);
  }
}

async function closeProfile(id) {
  try {
    await api(`/api/profiles/${encodeURIComponent(id)}/close`, { method: 'POST', body: {} });
    toast('窗口会话已安全结束');
    appendLog('info', `会话已关闭：${id}`);
    await refreshBootstrap(true);
  } catch (err) {
    toast(`关闭失败：${err.message}`, true);
  }
}

async function pruneProfileCache(id) {
  const p = state.profiles.find((x) => x.id === id);
  if (isProfileEditLocked(p)) {
    toast('该身份运行中，请先停止该身份再清理缓存', true);
    return;
  }
  try {
    const res = await api(`/api/profiles/${encodeURIComponent(id)}/prune-cache`, {
      method: 'POST',
      body: {},
    });
    toast(`瘦身完成：释放 ${res.freed_mb} MB（Cookie 未受影响）`);
    appendLog('ok', `缓存瘦身：${id} 释放 ${res.freed_mb} MB`);
    await refreshBootstrap(true);
  } catch (err) {
    toast(err.message, true);
  }
}

function setAppFilter(f) {
  state.appFilter = f;
  renderSidebar();
  renderOverviewWorkspace();
  if (getActiveViewScope() === 'overview') {
    refreshPanels().then(() => renderPluginDrawer());
  }
}

function setTagFilter(tag) {
  const clean = String(tag || 'ALL').trim() || 'ALL';
  state.tagFilter = state.tagFilter === clean && clean !== 'ALL' ? 'ALL' : clean;
  renderSidebar();
  renderOverviewWorkspace();
  if (typeof PrismDrawerHost !== 'undefined') {
    const scope = getActiveViewScope();
    PrismDrawerHost.syncContext(document.getElementById('pluginDrawerBody'), {
      profileId: scope === 'profile' ? (state.selectedProfileId || '') : '',
      viewScope: scope,
      theme: resolveEffectiveTheme(state.themePref),
      tagFilter: state.tagFilter && state.tagFilter !== 'ALL' ? state.tagFilter : '',
    });
  }
}

function setOverviewSort(val) {
  state.overviewSort = String(val || 'default');
  renderOverviewWorkspace();
}

function resetOverviewFilters() {
  state.appFilter = 'ALL';
  state.tagFilter = 'ALL';
  state.searchQuery = '';
  const inp = document.getElementById('searchInput');
  if (inp) inp.value = '';
  renderAll();
}

function onSearchInput() {
  state.searchQuery = document.getElementById('searchInput')?.value || '';
  renderSidebar();
  if (state.viewMode === 'overview' || !state.selectedProfileId) {
    renderOverviewWorkspace();
  }
}

async function toggleWindowMode() {
  const next = state.windowMode === 'dock' ? 'workbench' : 'dock';
  try {
    await api('/api/window/mode', { method: 'POST', body: { mode: next } });
    state.windowMode = next;
    document.body.classList.toggle('dock-mode', next === 'dock');
    renderHeaderStatus();
    toast(next === 'dock' ? '已收缩为左侧停靠控制条' : '已展开完整工作台');
  } catch (err) {
    toast(`窗口模式切换失败：${err.message}`, true);
  }
}

// ---------------- Native Desktop Guards & Global Shortcuts ----------------

function isEditableTarget(el) {
  if (!el || !(el instanceof HTMLElement)) return false;
  if (el.isContentEditable) return true;
  const tag = el.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (tag === 'INPUT') {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    return !['button', 'submit', 'reset', 'checkbox', 'radio'].includes(t);
  }
  return false;
}

function installCoreContextGuard() {
  document.addEventListener('contextmenu', (e) => {
    const target = e.target;
    if (isEditableTarget(target)) return;
    if (target instanceof HTMLElement && target.closest('.id-row, .ov-card')) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return;
    e.preventDefault();
  });

  document.addEventListener('dragstart', (e) => {
    const t = e.target;
    if (t instanceof HTMLElement && !t.closest('.allow-drag')) {
      e.preventDefault();
    }
  });

  document.addEventListener('click', (e) => {
    const menu = document.getElementById('profileCtxMenu');
    if (menu?.classList.contains('open') && !(e.target instanceof HTMLElement && e.target.closest('#profileCtxMenu'))) {
      menu.classList.remove('open');
    }
  });
}

document.addEventListener('keydown', (e) => {
  // Ctrl+Shift+P command palette. Works inside inputs too (the chord never types text); plugin
  // workbench iframes and embedded web sessions keep their own focus and do not trigger it.
  if (e.ctrlKey && e.shiftKey && !e.altKey && (e.key === 'P' || e.key === 'p' || e.code === 'KeyP')) {
    e.preventDefault();
    if (window.PrismCommandPalette) window.PrismCommandPalette.toggle();
    return;
  }
  if (window.PrismCommandPalette?.isOpen()) {
    // Focus somehow left the palette input: Esc still closes it (never while an IME composes)
    if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      window.PrismCommandPalette.handleEscape();
    }
    return;
  }

  if (e.key === 'Escape') {
    const ctx = document.getElementById('profileCtxMenu');
    if (ctx?.classList.contains('open')) {
      ctx.classList.remove('open');
      return;
    }
    const proxyMenu = document.getElementById('pfProxyComboMenu');
    if (proxyMenu?.classList.contains('open')) {
      if (typeof closeProxyComboMenu === 'function') closeProxyComboMenu();
      return;
    }
    const openModals = [...document.querySelectorAll('.modal-backdrop.open')];
    if (openModals.length > 0) {
      closeModal(openModals[openModals.length - 1].id);
    }
    return;
  }

  // Ctrl+K / Alt+L search focus
  if ((e.ctrlKey && e.key.toLowerCase() === 'k') && !e.altKey) {
    e.preventDefault();
    const inp = document.getElementById('searchInput');
    inp?.focus();
    inp?.select();
    return;
  }

  // Ctrl+, open settings
  if (e.ctrlKey && e.key === ',') {
    e.preventDefault();
    if (!document.querySelector('.modal-backdrop.open')) {
      openModal('settingsModal');
      if (typeof renderSettingsModal === 'function') renderSettingsModal();
    }
    return;
  }

  // Alt+P toggle right drawer
  if (e.altKey && (e.key === 'p' || e.key === 'P')) {
    e.preventDefault();
    togglePluginDrawer();
    return;
  }

  // Ctrl+1..9 or Alt+1..9 quick profile activation
  if ((e.ctrlKey || e.altKey) && !e.shiftKey && e.key >= '1' && e.key <= '9') {
    const idx = Number(e.key) - 1;
    const rows = [...document.querySelectorAll('#profileList .id-row[data-profile-id]')];
    if (idx < rows.length) {
      e.preventDefault();
      const pid = rows[idx].dataset.profileId;
      if (pid) selectProfile(pid);
    }
    return;
  }

  if (document.querySelector('.modal-backdrop.open') || isEditableTarget(e.target)) return;

  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    const rows = [...document.querySelectorAll('#profileList .id-row[data-profile-id]')];
    if (rows.length === 0) return;
    e.preventDefault();
    const curIdx = rows.findIndex((r) => r.dataset.profileId === state.selectedProfileId);
    const nextIdx =
      e.key === 'ArrowDown'
        ? Math.min(rows.length - 1, curIdx + 1)
        : Math.max(0, curIdx <= 0 ? 0 : curIdx - 1);
    const nextId = rows[nextIdx]?.dataset?.profileId;
    if (nextId) {
      state.selectedProfileId = nextId;
      state.viewMode = 'workbench';
      renderAll();
    }
    return;
  }

  if (e.key === 'Enter' && state.selectedProfileId && !(e.target instanceof HTMLButtonElement)) {
    const p = state.profiles.find((x) => x.id === state.selectedProfileId);
    if (p) {
      e.preventDefault();
      if (p.engine_id === 'webview2-embedded') openEmbeddedProfile(p.id);
      else if (p.running) focusProfile(p.id);
      else launchProfile(p.id);
    }
    return;
  }

  if (e.key === 'F2' && state.selectedProfileId) {
    e.preventDefault();
    requestEditProfile(state.selectedProfileId);
    return;
  }

  if (e.key === 'Delete' && state.selectedProfileId) {
    e.preventDefault();
    requestDeleteProfile(state.selectedProfileId);
  }
});

// ---------------- Boot Sequence ----------------

async function bootPrismDock() {
  installCoreContextGuard();
  try {
    const pref = localStorage.getItem('prism_dock_theme') || 'system';
    applyTheme(pref);
  } catch {
    applyTheme('system');
  }

  // Responsive drawer visibility on smaller screens
  if (window.innerWidth < 1100) {
    state.drawerVisible = false;
  }

  try {
    const settingRes = await api('/api/settings');
    if (settingRes.theme) applyTheme(settingRes.theme);
  } catch {}

  try {
    await refreshBootstrap(false);
    setTimeout(() => {
      if (state.autoCheckUpdate && typeof checkForUpdates === 'function') {
        checkForUpdates(true);
      }
      if (typeof checkPluginStoreUpdates === 'function') {
        checkPluginStoreUpdates(true);
      }
    }, 2500);
  } catch (err) {
    toast(`初始化失败：${err.message}`, true);
    appendLog('err', `初始化失败：${err.message}`);
  }
}

window.refreshBootstrap = refreshBootstrap;
window.bootPrismDock = bootPrismDock;

bootPrismDock();
