/* PrismDock Standalone Docked Right Plugin Drawer Controller */

const DR_TOKEN = document.querySelector('meta[name="prism-token"]')?.content || '';
const drMedia = window.matchMedia('(prefers-color-scheme: dark)');

const drState = {
  profileId: '',
  profileName: '',
  themePref: localStorage.getItem('prism_dock_theme') || 'system',
  effectiveTheme: 'dark',
  drawerPinned: false,
  panels: [],
};

let drToastTimer = null;

function drToast(msg) {
  const el = document.getElementById('drawerToast');
  if (!el) return;
  el.textContent = String(msg || '');
  el.classList.add('show');
  if (drToastTimer) clearTimeout(drToastTimer);
  drToastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}

async function drApi(method, path, body = null) {
  const opts = {
    method,
    headers: {
      'X-Prism-Token': DR_TOKEN,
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

function resolveEffectiveTheme(pref) {
  if (!pref || pref === 'system') {
    return drMedia.matches ? 'dark' : 'light';
  }
  return pref === 'light' ? 'light' : 'dark';
}

function applyDrawerTheme(effectiveOrPref) {
  const eff = resolveEffectiveTheme(effectiveOrPref);
  drState.effectiveTheme = eff;
  document.documentElement.setAttribute('data-theme', eff);
  const host = document.getElementById('dockedDrawerHost');
  if (host && window.PrismDrawerHost) {
    window.PrismDrawerHost.syncContext(host, { theme: eff });
  }
}
window.applyDrawerTheme = applyDrawerTheme;

drMedia.addEventListener('change', () => {
  if (drState.themePref === 'system') {
    applyDrawerTheme('system');
  }
});

function updateHeaderUi() {
  const badge = document.getElementById('drProfileBadge');
  if (badge) {
    badge.textContent = drState.profileName ? `· ${drState.profileName}` : '';
    badge.title = drState.profileName || '';
  }
  const pinBtn = document.getElementById('btnPinDrawer');
  if (pinBtn) {
    pinBtn.classList.toggle('active', Boolean(drState.drawerPinned));
    pinBtn.title = drState.drawerPinned
      ? '已固定：打开内置浏览器时自动展开（点击取消固定）'
      : '未固定：点击固定为打开内置浏览器时自动展开';
  }
}

async function refreshDrawer(forceRefresh = false) {
  try {
    const emb = await drApi('GET', '/api/embedded/state');
    if (emb.theme) {
      drState.themePref = emb.theme;
      drState.effectiveTheme = resolveEffectiveTheme(emb.theme);
      document.documentElement.setAttribute('data-theme', drState.effectiveTheme);
    }
    drState.drawerPinned = Boolean(emb.drawer_pinned);
    const pid = emb.active_profile_id || '';
    drState.profileId = pid;
    drState.profileName = emb.profile?.name || '';
    updateHeaderUi();

    const q = pid ? `?view_scope=profile&profile_id=${encodeURIComponent(pid)}` : '?view_scope=overview';
    const pData = await drApi('GET', `/api/plugins/panels${q}`);
    drState.panels = pData.panels || [];

    const host = document.getElementById('dockedDrawerHost');
    if (host && window.PrismDrawerHost) {
      window.PrismDrawerHost.render(host, {
        panels: drState.panels,
        profileId: drState.profileId,
        viewScope: pid ? 'profile' : 'overview',
        theme: drState.effectiveTheme,
        forceRefresh,
        onOpenWorkbench: openWorkbenchFromDrawer,
        onRunAction: runDrawerCardAction,
      });
    }
  } catch {}
}
window.refreshDrawer = refreshDrawer;

async function openWorkbenchFromDrawer(pluginId, params = {}) {
  try {
    await drApi('POST', '/api/plugins/open-workbench', {
      plugin_id: pluginId,
      params: params || {},
    });
  } catch (err) {
    drToast(`打开工作台失败: ${err.message}`);
  }
}

async function runDrawerCardAction(panel, act, btnEl = null) {
  if (!panel || !act?.action_id) return;
  const orig = btnEl ? btnEl.innerHTML : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.innerHTML = '<span class="spinner spinner-sm"></span> 处理中...';
  }
  try {
    const res = await drApi('POST', `/api/plugins/${encodeURIComponent(panel.plugin_id)}/action`, {
      action_id: act.action_id,
      profile_id: drState.profileId || undefined,
      payload: act.payload || {},
    });
    const out = res?.result || {};
    if (out.copy_text) {
      try {
        await navigator.clipboard.writeText(String(out.copy_text));
      } catch {}
    }
    drToast(out.message || act.toast || `${act.label || act.action_id} 已完成`);
    if (act.refresh !== false) {
      await refreshDrawer(true);
    }
  } catch (err) {
    drToast(`操作失败: ${err.message}`);
  } finally {
    if (btnEl && btnEl.isConnected) {
      btnEl.disabled = false;
      btnEl.innerHTML = orig;
    }
  }
}

async function togglePinDrawer() {
  const next = !drState.drawerPinned;
  try {
    const res = await drApi('POST', '/api/embedded/layout', {
      drawer_pinned: next,
      drawer_open: true,
    });
    drState.drawerPinned = Boolean(res.drawer_pinned);
    updateHeaderUi();
    drToast(drState.drawerPinned ? '📌 已固定：打开浏览器时自动展开插件抽屉' : '已取消自动固定（仍可随时手动展开）');
  } catch (err) {
    drToast(`设置失败: ${err.message}`);
  }
}

async function collapseDockedDrawer() {
  try {
    await drApi('POST', '/api/embedded/layout', { drawer_open: false });
  } catch {}
}

const drFilterChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('prismdock_filter') : null;

window.addEventListener('message', async (ev) => {
  const msg = ev.data;
  if (!msg || typeof msg !== 'object') return;
  if (msg.type === 'prismdock-toast' && (msg.text || msg.message)) {
    drToast(msg.text || msg.message);
  } else if (msg.type === 'prismdock-set-filter') {
    drFilterChannel?.postMessage(msg);
  } else if (msg.type === 'prismdock-open-workbench' && msg.plugin_id) {
    await openWorkbenchFromDrawer(msg.plugin_id, msg.params || {});
  } else if (msg.type === 'prismdock-open-profile' && msg.profile_id) {
    try {
      await drApi('POST', '/api/embedded/open', { profile_id: msg.profile_id, preflight: false });
      await refreshDrawer(true);
    } catch (err) {
      drToast(`切换账号失败: ${err.message}`);
    }
  } else if (msg.type === 'prismdock-refresh-panels') {
    await refreshDrawer(true);
  } else if (msg.type === 'prismdock-drawer-resize' && msg.plugin_id && msg.height) {
    const host = document.getElementById('dockedDrawerHost');
    if (host && window.PrismDrawerHost) {
      window.PrismDrawerHost.handleResize(host, msg.plugin_id, msg.height);
    }
  }
});

document.addEventListener('contextmenu', (e) => {
  const tag = String(e.target?.tagName || '').toUpperCase();
  const editable = tag === 'INPUT' || tag === 'TEXTAREA' || Boolean(e.target?.isContentEditable);
  const sel = window.getSelection ? String(window.getSelection()).trim() : '';
  if (editable || sel.length > 0) return;
  e.preventDefault();
});

document.addEventListener('keydown', (e) => {
  const k = (e.key || '').toLowerCase();
  if (k === 'f5' || ((e.ctrlKey || e.metaKey) && ['r', 'p', 's', 'u'].includes(k))) {
    e.preventDefault();
    return;
  }
  if (e.altKey && k === 'p') {
    e.preventDefault();
    collapseDockedDrawer();
  }
});

applyDrawerTheme(drState.themePref);
refreshDrawer(false);
setInterval(() => refreshDrawer(false), 6000);
