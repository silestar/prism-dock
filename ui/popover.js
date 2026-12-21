/* PrismDock Modern Floating Plugin Status Popover Card */

const POP_TOKEN = document.querySelector('meta[name="prism-token"]')?.content || '';
const popMedia = window.matchMedia('(prefers-color-scheme: dark)');
const popChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('prismdock_popover') : null;

async function popApi(method, path, body = null) {
  const opts = {
    method,
    headers: {
      'X-Prism-Token': POP_TOKEN,
      'Content-Type': 'application/json',
    },
  };
  if (body !== null) opts.body = JSON.stringify(body);
  const resp = await fetch(path, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
  return data;
}

function escapePop(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function applyPopoverTheme(effectiveOrPref) {
  let effective = effectiveOrPref;
  if (!effective || effective === 'system') {
    effective = popMedia.matches ? 'dark' : 'light';
  }
  document.documentElement.setAttribute('data-theme', effective);
}
window.applyPopoverTheme = applyPopoverTheme;

function usedTone(usedPct) {
  const n = Number(usedPct || 0);
  if (n >= 85) return 'danger';
  if (n >= 60) return 'warn';
  return 'ok';
}

function formatLocalReset(isoStr, precision = 'datetime') {
  if (!isoStr) return '';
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

function renderSwitcherPopover(data) {
  const badgeEl = document.getElementById('popBadge');
  const titleEl = document.getElementById('popTitle');
  const planEl = document.getElementById('popPlan');
  const metersEl = document.getElementById('popMeters');
  const syncEl = document.getElementById('popSyncTime');
  const relayEl = document.getElementById('popRelay');

  const list = Array.isArray(data.embedded_profiles) ? [...data.embedded_profiles] : [];
  badgeEl.textContent = '秒切';
  badgeEl.style.color = 'var(--accent-text)';
  badgeEl.style.borderColor = 'var(--accent-border)';
  badgeEl.style.background = 'var(--accent-soft)';
  titleEl.textContent = '快速切换内置账号';
  planEl.textContent = `${list.length} 个`;
  planEl.style.display = 'inline-flex';

  list.sort((a, b) => {
    const ra = a.active ? 3 : a.running ? 2 : a.suspended ? 1 : 0;
    const rb = b.active ? 3 : b.running ? 2 : b.suspended ? 1 : 0;
    if (rb !== ra) return rb - ra;
    return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN');
  });

  if (list.length === 0) {
    metersEl.innerHTML = '<div class="pop-empty">暂无内置单窗身份档案</div>';
  } else {
    metersEl.innerHTML = `
      <div class="pop-switch-list">
        ${list
          .map((p) => {
            const color = p.color || '#3b82f6';
            const dotCls = p.active ? 'active' : p.running ? 'running' : '';
            const stateHint = p.active
              ? '<span class="pop-sw-cur">当前</span>'
              : p.suspended
                ? '<span class="pop-sw-sub" title="已休眠">休眠</span>'
                : p.running
                  ? '<span class="pop-sw-sub">●</span>'
                  : '';
            const quotaChip = p.pill_text
              ? `<span class="pop-sw-quota tone-${escapePop(p.tone || 'muted')}">${escapePop(p.pill_text)}</span>`
              : '';
            const disabledAttr = p.app_plugin_missing ? 'disabled title="对应应用插件未安装"' : '';
            return `
              <button class="pop-sw-item ${p.active ? 'is-active' : ''}" ${disabledAttr} onclick="switchToProfile('${escapePop(p.id)}')">
                <div class="pop-sw-row1">
                  <span class="pop-sw-dot ${dotCls}"></span>
                  <span class="pop-sw-badge" style="color:${escapePop(color)};border-color:${escapePop(color)}44;background:${escapePop(color)}18;">${escapePop(p.badge || 'WEB')}</span>
                  <span class="pop-sw-name">${escapePop(p.name)}</span>
                  ${stateHint}
                </div>
                ${quotaChip ? `<div class="pop-sw-row2">${quotaChip}</div>` : ''}
              </button>
            `;
          })
          .join('')}
      </div>
    `;
  }
  syncEl.textContent = '点击即可秒切 · Alt+S 呼出';
  relayEl.textContent = 'Esc 关闭';
  schedulePopoverFit();
}

// Show about five identities, scroll the rest; fewer than five → shrink to fit.
const SWITCHER_VISIBLE_ITEMS = 5;
// Quota / plugin status popover: grow with content up to this height (CSS px), then scroll inside.
// Keep in sync with HybridShell.resize_popover's clamp (spec 5.7).
const POPOVER_MAX_HEIGHT = 480;
let popCurrentMode = 'quota';

// Natural height of a flex column's children (independent of the current window size)
function naturalChildrenHeight(el) {
  const kids = [...el.children].filter((c) => c.offsetParent !== null);
  if (!kids.length) return 0;
  const gap = parseFloat(getComputedStyle(el).rowGap || getComputedStyle(el).gap) || 0;
  return kids.reduce((sum, c) => sum + c.offsetHeight, 0) + gap * (kids.length - 1);
}

async function fitPopoverHeight() {
  const card = document.getElementById('popCard');
  const meters = document.getElementById('popMeters');
  if (!card || !meters) return;
  const list = document.querySelector('.pop-switch-list');
  if (popCurrentMode === 'switcher' && list) {
    const items = list.querySelectorAll('.pop-sw-item');
    if (items.length > SWITCHER_VISIBLE_ITEMS) {
      const cut = items[SWITCHER_VISIBLE_ITEMS];
      // show five full rows plus a sliver of the sixth so it's obvious the list scrolls
      list.style.maxHeight = `${cut.offsetTop - list.offsetTop + 14}px`;
    } else {
      list.style.maxHeight = 'none';
    }
  }
  const style = getComputedStyle(card);
  const padY = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  const gap = parseFloat(style.rowGap || style.gap) || 0;
  const kids = [...card.children].filter((el) => el.offsetParent !== null);
  let h = padY + gap * Math.max(0, kids.length - 1) + 2;
  for (const el of kids) {
    if (el !== meters) {
      h += el.offsetHeight;
    } else if (popCurrentMode === 'switcher' && list) {
      // the list may be squeezed by the current window; use its natural (capped) height
      const cap = parseFloat(list.style.maxHeight) || Infinity;
      h += Math.min(list.scrollHeight, cap);
    } else {
      h += naturalChildrenHeight(meters);
    }
  }
  h = Math.ceil(Math.min(h, POPOVER_MAX_HEIGHT));
  if (Math.abs(h - window.innerHeight) < 2) return;
  try {
    await popApi('POST', '/api/embedded/popover/fit', { height: h });
  } catch {}
}

// Coalesce refits: content renders, late font/image loads, and plugin-requested refits
let popFitQueued = false;
function schedulePopoverFit() {
  if (popFitQueued) return;
  popFitQueued = true;
  requestAnimationFrame(() => {
    popFitQueued = false;
    fitPopoverHeight();
  });
}
// Kept for older callers
const fitSwitcherHeight = schedulePopoverFit;

// Plugin fit hook: anything rendered into the popover can ask for a refit with
// window.PrismPopover.fit(), postMessage({type: 'prismdock-popover-fit'}),
// or a BroadcastChannel('prismdock_popover') message {type: 'fit'}.
window.PrismPopover = { fit: schedulePopoverFit };
window.addEventListener('message', (e) => {
  if (e?.data && e.data.type === 'prismdock-popover-fit') schedulePopoverFit();
});
popChannel?.addEventListener('message', (e) => {
  if (e?.data && e.data.type === 'fit') schedulePopoverFit();
});
(() => {
  const meters = document.getElementById('popMeters');
  if (!meters) return;
  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(() => schedulePopoverFit());
    const observeKids = () => [...meters.children].forEach((c) => ro.observe(c));
    observeKids();
    new MutationObserver(() => {
      ro.disconnect();
      observeKids();
      schedulePopoverFit();
    }).observe(meters, { childList: true });
  }
})();

async function switchToProfile(profileId) {
  if (!profileId) return;
  await closePopover();
  try {
    await popApi('POST', '/api/embedded/open', { profile_id: profileId, preflight: false });
  } catch {}
}

function renderPopover(data) {
  if (data.theme) applyPopoverTheme(data.theme);
  popCurrentMode = data.popover_mode === 'switcher' ? 'switcher' : 'quota';
  if (data.popover_mode === 'switcher') {
    renderSwitcherPopover(data);
    return;
  }
  const prof = data.profile;
  const badgeEl = document.getElementById('popBadge');
  const titleEl = document.getElementById('popTitle');
  const planEl = document.getElementById('popPlan');
  const metersEl = document.getElementById('popMeters');
  const syncEl = document.getElementById('popSyncTime');
  const relayEl = document.getElementById('popRelay');

  if (!prof) {
    metersEl.innerHTML = '<div class="pop-empty">当前没有活跃的内置会话</div>';
    schedulePopoverFit();
    return;
  }

  const plugin = prof.app_plugin;
  const color = plugin?.color || '#3b82f6';
  badgeEl.textContent = plugin?.badge || (prof.app_id || 'WEB').toUpperCase();
  if (plugin?.icon_url) {
    const img = document.createElement('img');
    img.className = 'plugin-ico';
    img.src = plugin.icon_url;
    img.alt = '';
    img.onerror = () => img.remove();
    badgeEl.prepend(img);
  }
  badgeEl.style.color = color;
  badgeEl.style.borderColor = `${color}55`;
  badgeEl.style.background = `${color}1f`;

  titleEl.textContent = prof.name || prof.id;
  const status = prof.presentation?.topbar_status || null;
  if (status?.plan_name) {
    planEl.textContent = status.plan_name;
    planEl.style.display = 'inline-flex';
  } else {
    planEl.style.display = 'none';
  }

  const meters = Array.isArray(status?.meters) ? status.meters : [];
  const kvRows = Array.isArray(status?.kv_rows) ? status.kv_rows : [];
  if (meters.length === 0 && kvRows.length === 0) {
    metersEl.innerHTML = `<div class="pop-empty">${escapePop(status?.empty_text || '打开并登录后将自动被动同步状态数据')}</div>`;
    syncEl.textContent = '等待首次同步';
  } else {
    const metersHtml = meters
      .map((m) => {
        const pct = Math.max(0, Math.min(100, Number(m.used_pct || 0)));
        const tone = m.tone || usedTone(pct);
        let resetLine = '';
        if (m.sub_text) {
          resetLine = m.sub_text;
        } else if (m.never_expires) {
          resetLine = m.reset_prefix || '永久固定 · 不重置';
        } else if (m.resets_at) {
          resetLine = `${m.reset_prefix || '重置时间'}：${formatLocalReset(m.resets_at, 'datetime')}（本地时间）`;
        }
        return `
          <div class="pop-meter">
            <div class="pop-meter-head">
              <span class="pop-meter-label">${escapePop(m.label)}</span>
              <span class="pop-meter-val tone-${tone}">${escapePop(m.value_text)}</span>
            </div>
            <div class="quota-bar-track" style="height:6px;">
              <div class="quota-bar-fill ${tone}" style="width:${pct}%"></div>
            </div>
            ${m.detail_text ? `<div class="pop-meter-detail">${escapePop(m.detail_text)}</div>` : ''}
            ${resetLine ? `<div class="pop-meter-reset">${escapePop(resetLine)}</div>` : ''}
          </div>
        `;
      })
      .join('');
    const kvHtml = kvRows
      .map(
        (r) => `
          <div class="pop-meter">
            <div class="pop-meter-head">
              <span class="pop-meter-label">${escapePop(r.label)}</span>
              <span class="pop-meter-val tone-${escapePop(r.tone || 'ok')}">${escapePop(r.value)}</span>
            </div>
          </div>
        `
      )
      .join('');
    metersEl.innerHTML = metersHtml + kvHtml;
    syncEl.textContent = status?.captured_at
      ? `同步于 ${formatLocalReset(status.captured_at, 'datetime')}`
      : '已同步';
  }

  relayEl.textContent = data.relay_label || '';
  schedulePopoverFit();
}

async function refreshPopover() {
  try {
    const data = await popApi('GET', '/api/embedded/state');
    renderPopover(data);
  } catch {}
}
window.refreshPopover = refreshPopover;

async function closePopover() {
  popChannel?.postMessage({ type: 'closed' });
  try {
    await popApi('POST', '/api/embedded/popover', { show: false });
  } catch {}
}

document.addEventListener('mouseenter', () => {
  popChannel?.postMessage({ type: 'enter' });
});
document.addEventListener('mouseleave', () => {
  popChannel?.postMessage({ type: 'leave' });
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closePopover();
});

refreshPopover();
