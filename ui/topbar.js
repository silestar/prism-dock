/* PrismDock Embedded 42px Modern Topbar Controller */

const TB_TOKEN = document.querySelector('meta[name="prism-token"]')?.content || '';
const tbMedia = window.matchMedia('(prefers-color-scheme: dark)');
const tbPopChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('prismdock_popover') : null;

const tbState = {
  activeProfileId: null,
  currentUrl: '',
  homeUrl: '',
  meterCount: 1,
  embeddedCount: 0,
  popoverOpen: false,
  popoverMode: 'quota',
  hoveringPill: false,
  hoveringPopover: false,
  sidebarOpen: true,
  drawerOpen: false,
  drawerPinned: false,
  themePref: localStorage.getItem('prism_dock_theme') || 'system',
};

let popShowTimer = null;
let popHideTimer = null;

async function tbApi(method, path, body = null) {
  const opts = {
    method,
    headers: {
      'X-Prism-Token': TB_TOKEN,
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

function applyTopbarTheme(effectiveOrPref) {
  let effective = effectiveOrPref;
  if (!effective || effective === 'system') {
    effective = tbMedia.matches ? 'dark' : 'light';
  }
  document.documentElement.setAttribute('data-theme', effective);
}
window.applyTopbarTheme = applyTopbarTheme;

tbMedia.addEventListener('change', () => {
  if (tbState.themePref === 'system') {
    applyTopbarTheme('system');
  }
});

function usedPctTone(usedPct) {
  if (usedPct === null || usedPct === undefined || Number.isNaN(Number(usedPct))) return 'muted';
  const n = Number(usedPct);
  if (n >= 85) return 'danger';
  if (n >= 60) return 'warn';
  return 'ok';
}

function shortHostFromUrl(rawUrl) {
  const s = String(rawUrl || '').trim();
  if (!s || s.startsWith('about:')) return '';
  try {
    const u = new URL(s.includes('://') ? s : `https://${s}`);
    return u.hostname || '';
  } catch {
    return '';
  }
}

// ---------------- Floating Quota Popover Hover & Click Bridge ----------------

async function showQuotaPopoverNow() {
  const pill = document.getElementById('tbQuotaPill');
  if (!pill || pill.style.display === 'none') return;
  const r = pill.getBoundingClientRect();
  tbState.popoverOpen = true;
  tbState.popoverMode = 'quota';
  try {
    await tbApi('POST', '/api/embedded/popover', {
      show: true,
      mode: 'quota',
      x: Math.round(r.left),
      width: Math.round(r.width),
      meter_count: Math.max(1, tbState.meterCount),
    });
  } catch {}
}

async function toggleSwitcherPopover(ev) {
  if (ev) ev.stopPropagation();
  if (tbState.popoverOpen && tbState.popoverMode === 'switcher') {
    await hideQuotaPopoverNow();
    return;
  }
  const btn = document.getElementById('tbProfileSwitchBtn');
  if (!btn || !tbState.activeProfileId) return;
  if (popShowTimer) { clearTimeout(popShowTimer); popShowTimer = null; }
  if (popHideTimer) { clearTimeout(popHideTimer); popHideTimer = null; }
  const r = btn.getBoundingClientRect();
  // Initial guess only; popover.js measures its content and fits the window exactly.
  const estH = Math.max(150, Math.min(460, 96 + Math.min(5, Math.max(1, tbState.embeddedCount)) * 62));
  tbState.popoverOpen = true;
  tbState.popoverMode = 'switcher';
  try {
    await tbApi('POST', '/api/embedded/popover', {
      show: true,
      mode: 'switcher',
      x: Math.round(r.left),
      width: Math.round(r.width),
      height: estH,
    });
  } catch {}
}

async function hideQuotaPopoverNow() {
  if (popShowTimer) { clearTimeout(popShowTimer); popShowTimer = null; }
  if (popHideTimer) { clearTimeout(popHideTimer); popHideTimer = null; }
  if (!tbState.popoverOpen) return;
  tbState.popoverOpen = false;
  try {
    await tbApi('POST', '/api/embedded/popover', { show: false });
  } catch {}
}

function scheduleHidePopover(delayMs = 240) {
  if (tbState.popoverMode === 'switcher') return;
  if (popHideTimer) clearTimeout(popHideTimer);
  popHideTimer = setTimeout(() => {
    if (!tbState.hoveringPill && !tbState.hoveringPopover && tbState.popoverMode !== 'switcher') {
      hideQuotaPopoverNow();
    }
  }, delayMs);
}

if (tbPopChannel) {
  tbPopChannel.onmessage = (ev) => {
    const msg = ev.data || {};
    if (msg.type === 'enter') {
      tbState.hoveringPopover = true;
      if (popHideTimer) { clearTimeout(popHideTimer); popHideTimer = null; }
    } else if (msg.type === 'leave') {
      tbState.hoveringPopover = false;
      scheduleHidePopover(180);
    } else if (msg.type === 'closed') {
      tbState.popoverOpen = false;
    }
  };
}

function bindPopoverEvents() {
  const pill = document.getElementById('tbQuotaPill');
  if (!pill) return;
  pill.removeAttribute('title');
  pill.style.cursor = 'pointer';

  pill.addEventListener('mouseenter', () => {
    tbState.hoveringPill = true;
    if (popHideTimer) { clearTimeout(popHideTimer); popHideTimer = null; }
    if (!tbState.popoverOpen) {
      if (popShowTimer) clearTimeout(popShowTimer);
      popShowTimer = setTimeout(showQuotaPopoverNow, 140);
    }
  });
  pill.addEventListener('mouseleave', () => {
    tbState.hoveringPill = false;
    if (popShowTimer) { clearTimeout(popShowTimer); popShowTimer = null; }
    scheduleHidePopover(260);
  });
  pill.addEventListener('click', (e) => {
    e.stopPropagation();
    if (tbState.popoverOpen) {
      hideQuotaPopoverNow();
    } else {
      showQuotaPopoverNow();
    }
  });
}

function renderTopbar(data) {
  if (data.theme) {
    tbState.themePref = data.theme;
    applyTopbarTheme(data.theme);
  }

  tbState.activeProfileId = data.active_profile_id || null;
  tbState.currentUrl = data.current_url || '';
  if (typeof data.sidebar_open === 'boolean') tbState.sidebarOpen = data.sidebar_open;
  if (typeof data.drawer_open === 'boolean') tbState.drawerOpen = data.drawer_open;
  if (typeof data.drawer_pinned === 'boolean') tbState.drawerPinned = data.drawer_pinned;

  const btnSidebar = document.getElementById('btnToggleSidebar');
  if (btnSidebar) {
    btnSidebar.classList.toggle('active', tbState.sidebarOpen);
    btnSidebar.title = tbState.sidebarOpen ? '收起左侧账号栏 (Alt+L)' : '展开左侧账号栏 (Alt+L)';
  }
  const btnDrawer = document.getElementById('btnToggleDrawer');
  if (btnDrawer) {
    btnDrawer.classList.toggle('active', tbState.drawerOpen);
    btnDrawer.title = tbState.drawerOpen ? '收起右侧插件抽屉 (Alt+P)' : '展开右侧插件抽屉 (Alt+P)';
  }

  const btnBack = document.getElementById('btnBack');
  const btnForward = document.getElementById('btnForward');
  if (btnBack) btnBack.disabled = !data.can_go_back;
  if (btnForward) btnForward.disabled = !data.can_go_forward;

  const badgeEl = document.getElementById('tbAppBadge');
  const nameEl = document.getElementById('tbProfileName');
  const caretEl = document.getElementById('tbSwitchCaret');
  const quotaPill = document.getElementById('tbQuotaPill');
  const quotaDot = document.getElementById('tbQuotaDot');
  const quotaText = document.getElementById('tbQuotaText');
  const quotaTrack = document.getElementById('tbQuotaTrack');
  const quotaFill = document.getElementById('tbQuotaFill');
  const relayChip = document.getElementById('tbRelayChip');

  tbState.embeddedCount = Array.isArray(data.embedded_profiles) ? data.embedded_profiles.length : 0;

  const prof = data.profile;
  if (!prof) {
    badgeEl.style.display = 'none';
    if (caretEl) caretEl.style.display = 'none';
    nameEl.textContent = '未打开内置会话';
    quotaPill.style.display = 'none';
    relayChip.style.display = 'none';
    return;
  }

  const plugin = prof.app_plugin;
  const fallbackHost = shortHostFromUrl(prof.home_url || data.current_url);
  const badgeText = plugin?.badge || (prof.app_id ? prof.app_id.toUpperCase() : (fallbackHost || 'WEB'));
  const badgeColor = plugin?.color || '#3b82f6';
  tbState.homeUrl = plugin?.home_url || prof.home_url || '';

  badgeEl.style.display = 'inline-flex';
  badgeEl.textContent = badgeText;
  if (plugin?.icon_url) {
    // Plugin image icon sits before the badge text; the emoji never shows here
    const img = document.createElement('img');
    img.className = 'plugin-ico';
    img.src = plugin.icon_url;
    img.alt = '';
    img.draggable = false;
    img.onerror = () => img.remove();
    badgeEl.prepend(img);
  }
  badgeEl.style.color = badgeColor;
  badgeEl.style.borderColor = `${badgeColor}55`;
  badgeEl.style.background = `${badgeColor}1f`;

  nameEl.textContent = prof.name || prof.id;
  if (caretEl) caretEl.style.display = tbState.embeddedCount > 1 ? 'inline' : 'none';
  const swBtn = document.getElementById('tbProfileSwitchBtn');
  if (swBtn) {
    const emailPart = prof.email ? ` (${prof.email})` : '';
    swBtn.title = `${prof.name}${emailPart} · 点击快速秒切其他内置账号 (Alt+S)`;
  }

  // Plugin-driven Status Pill (automatically hidden for generic web containers or non-metric plugins)
  const status = prof.presentation?.topbar_status || null;
  if (status && status.visible !== false) {
    const meters = Array.isArray(status.meters) ? status.meters : [];
    const kvRows = Array.isArray(status.kv_rows) ? status.kv_rows : [];
    tbState.meterCount = Math.max(1, meters.length || kvRows.length || 1);
    const tone = status.tone || (meters.length ? usedPctTone(Math.max(...meters.map((m) => Number(m.used_pct || 0)))) : 'muted');
    quotaPill.style.display = 'inline-flex';
    quotaPill.removeAttribute('title');
    quotaPill.className = `emb-quota-pill tone-${tone}`;
    quotaDot.className = `emb-quota-dot tone-${tone}`;
    quotaText.textContent = status.pill_text || '等待同步';
    if (status.primary_pct !== null && status.primary_pct !== undefined && !Number.isNaN(Number(status.primary_pct))) {
      quotaTrack.style.display = 'inline-block';
      quotaFill.style.width = `${Math.max(0, Math.min(100, Number(status.primary_pct)))}%`;
      quotaFill.className = `emb-quota-fill tone-${tone}`;
    } else {
      quotaTrack.style.display = 'none';
    }
  } else {
    quotaPill.style.display = 'none';
    if (tbState.popoverOpen) hideQuotaPopoverNow();
  }

  const relayLabel = data.relay_label || '';
  if (relayLabel) {
    relayChip.style.display = 'inline-flex';
    const tzPart = data.timezone_id ? ` · ${data.timezone_id}` : '';
    relayChip.textContent = relayLabel;
    relayChip.title = `${relayLabel}${tzPart}`;
  } else {
    relayChip.style.display = 'none';
  }
}

async function refreshTopbar() {
  try {
    const data = await tbApi('GET', '/api/embedded/state');
    renderTopbar(data);
  } catch {}
}
window.refreshTopbar = refreshTopbar;

function navReload(ev) {
  const isHard = Boolean(ev && (ev.shiftKey || ev.ctrlKey));
  navAction(isHard ? 'hard_reload' : 'reload');
}

async function openCurrentUrlExternal() {
  hideQuotaPopoverNow();
  const target = tbState.currentUrl || tbState.homeUrl;
  if (!target || (!target.startsWith('https://') && !target.startsWith('http://'))) return;
  try {
    await tbApi('POST', '/api/embedded/open-external', { url: target });
  } catch {}
}

async function navAction(action) {
  hideQuotaPopoverNow();
  try {
    await tbApi('POST', '/api/embedded/action', {
      action,
      profile_id: tbState.activeProfileId,
    });
    setTimeout(refreshTopbar, 150);
  } catch {}
}

async function copyCurrentUrl() {
  hideQuotaPopoverNow();
  const target = tbState.currentUrl || tbState.homeUrl;
  const labelEl = document.getElementById('copyUrlText');
  if (!target) return;
  try {
    await navigator.clipboard.writeText(target);
    if (labelEl) {
      labelEl.textContent = '已复制';
      setTimeout(() => { labelEl.textContent = '复制链接'; }, 1500);
    }
  } catch {
    try {
      const inp = document.createElement('input');
      inp.value = target;
      document.body.appendChild(inp);
      inp.select();
      document.execCommand('copy');
      inp.remove();
      if (labelEl) {
        labelEl.textContent = '已复制';
        setTimeout(() => { labelEl.textContent = '复制链接'; }, 1500);
      }
    } catch {}
  }
}

async function toggleSidebarPane() {
  hideQuotaPopoverNow();
  const next = !tbState.sidebarOpen;
  try {
    const res = await tbApi('POST', '/api/embedded/layout', { sidebar_open: next });
    if (typeof res.sidebar_open === 'boolean') tbState.sidebarOpen = res.sidebar_open;
    const btn = document.getElementById('btnToggleSidebar');
    if (btn) btn.classList.toggle('active', tbState.sidebarOpen);
  } catch {}
}

async function toggleDrawerPane() {
  hideQuotaPopoverNow();
  const next = !tbState.drawerOpen;
  try {
    const res = await tbApi('POST', '/api/embedded/layout', { drawer_open: next });
    if (typeof res.drawer_open === 'boolean') tbState.drawerOpen = res.drawer_open;
    const btn = document.getElementById('btnToggleDrawer');
    if (btn) btn.classList.toggle('active', tbState.drawerOpen);
  } catch {}
}

document.addEventListener('keydown', (e) => {
  if (e.altKey && (e.key === 'l' || e.key === 'L')) {
    e.preventDefault();
    toggleSidebarPane();
  } else if (e.altKey && (e.key === 'p' || e.key === 'P')) {
    e.preventDefault();
    toggleDrawerPane();
  } else if (e.altKey && (e.key === 's' || e.key === 'S')) {
    e.preventDefault();
    toggleSwitcherPopover();
  } else if (e.key === 'Escape' && tbState.popoverOpen) {
    e.preventDefault();
    hideQuotaPopoverNow();
  }
});

async function openWorkbench() {
  hideQuotaPopoverNow();
  try {
    await tbApi('POST', '/api/embedded/view', { show: false });
  } catch {}
}

async function closeActiveSession() {
  hideQuotaPopoverNow();
  if (!tbState.activeProfileId) return;
  try {
    await tbApi('POST', '/api/embedded/close', { profile_id: tbState.activeProfileId });
  } catch {}
}

bindPopoverEvents();
refreshTopbar();
setInterval(refreshTopbar, 6000);
