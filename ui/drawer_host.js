/* PrismDock Shared Plugin Drawer Host
 *
 * Supports both:
 *  - Custom plugin views (`drawer_entry` HTML/JS mounted in isolated iframe with live postMessage bridge)
 *  - Lightweight declarative cards + actions (`cards`, `actions`)
 *
 * Multi-plugin layout modes (each plugin chooses its own `drawer_mode`):
 *  - "box": stacks vertically inside the system built-in Overview tab (`📦 概览`),
 *           or directly in the drawer if no plugin requests a dedicated tab.
 *  - "tab": gets its own full-height tab alongside the system built-in `📦 概览` tab.
 *
 * Preserves mounted custom iframes across background polls so inputs & scroll never reset,
 * and auto-fits box iframe heights via same-origin ResizeObserver + visibility re-measurement.
 */

(() => {
  const TAB_STORAGE_KEY = 'prism_dock_drawer_tab';
  const MIN_BOX_H = 80;
  const MAX_BOX_H = 1400;

  function escHtml(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // Plugin icon: an in-package image when the manifest declares a valid one, else the emoji
  function pluginIconHtml(url, emoji, cls = 'plugin-ico') {
    if (url) {
      return `<img class="${escHtml(cls)}" src="${escHtml(url)}" alt="" draggable="false" onerror="this.style.display='none'">`;
    }
    return emoji ? `<span class="${escHtml(cls)} plugin-ico-emoji">${escHtml(emoji)}</span>` : '';
  }
  window.prismPluginIconHtml = pluginIconHtml;

  function defaultAppPill(appId) {
    const key = String(appId || '').trim().toLowerCase();
    if (!key || key === 'global') return '<span class="app-pill app-global">通用</span>';
    return `<span class="app-pill app-global">${escHtml(key.toUpperCase())}</span>`;
  }

  function buildDrawerIframeUrl(panel, profileId, theme, viewScope = 'overview') {
    const rel = String(panel.drawer_entry || '').replace(/^\/+/, '');
    const qs = new URLSearchParams({
      theme: theme || 'dark',
      profile: profileId || '',
      mode: panel.drawer_mode || 'tab',
      scope: viewScope || (profileId ? 'profile' : 'overview'),
    });
    return `/plugin-ui/${encodeURIComponent(panel.plugin_id)}/${rel}?${qs.toString()}`;
  }

  function postContextToIframe(
    iframe,
    profileId,
    theme,
    forceRefresh = false,
    tagFilter = undefined,
    viewScope = undefined
  ) {
    try {
      if (!iframe || !iframe.contentWindow) return;
      const scope = viewScope || (profileId ? 'profile' : 'overview');
      const payload = {
        type: 'prismdock-context',
        profile_id: profileId || '',
        view_scope: scope,
        theme: theme || 'dark',
        refresh: Boolean(forceRefresh),
      };
      if (typeof tagFilter === 'string') {
        payload.tagFilter = tagFilter;
      }
      iframe.contentWindow.postMessage(payload, '*');
      iframe.contentWindow.postMessage(
        { type: 'prismdock-theme', theme: theme || 'dark' },
        '*'
      );
    } catch {}
  }

  function isElementVisible(el) {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    return r.width > 10;
  }

  function measureIframeContentHeight(iframe) {
    try {
      if (!iframe || !isElementVisible(iframe)) return 0;
      const doc = iframe.contentDocument;
      if (!doc || !doc.body) return 0;
      const win = doc.defaultView;
      const bodyRectH = Math.ceil(doc.body.getBoundingClientRect().height || 0);
      const bodyOffH = doc.body.offsetHeight || 0;
      let maxBottom = Math.max(bodyRectH, bodyOffH);
      for (const ch of doc.body.children) {
        if (!ch || ch.tagName === 'SCRIPT' || ch.tagName === 'STYLE') continue;
        const cs = win ? win.getComputedStyle(ch) : null;
        if (cs && (cs.display === 'none' || cs.position === 'fixed')) continue;
        const r = ch.getBoundingClientRect();
        if (r.height <= 0 && r.bottom <= 0) continue;
        const mb = cs ? parseFloat(cs.marginBottom || '0') || 0 : 0;
        maxBottom = Math.max(maxBottom, Math.ceil(r.bottom + mb));
      }
      const padBottom = win ? parseFloat(win.getComputedStyle(doc.body).paddingBottom || '0') || 0 : 0;
      const measured = Math.max(bodyRectH, bodyOffH, maxBottom + Math.ceil(padBottom));
      return measured > 0 ? measured + 4 : 0;
    } catch {
      return 0;
    }
  }

  function applyBoxHeight(rec, hintHeight = 0) {
    if (!rec?.iframe) return;
    if (!isElementVisible(rec.wrap)) return;
    const measured = measureIframeContentHeight(rec.iframe);
    const target = measured > 0 ? measured : Number(hintHeight || 0);
    if (!target || target <= 0) return;
    const clamped = Math.max(MIN_BOX_H, Math.min(MAX_BOX_H, Math.round(target)));
    if (rec.lastAppliedHeight !== clamped) {
      rec.lastAppliedHeight = clamped;
      rec.iframe.style.height = `${clamped}px`;
    }
  }

  function cleanupBoxObservers(rec) {
    if (!rec) return;
    try { rec.resizeObserver?.disconnect(); } catch {}
    try { rec.mutationObserver?.disconnect(); } catch {}
    rec.resizeObserver = null;
    rec.mutationObserver = null;
  }

  function attachBoxAutoMeasure(rec) {
    cleanupBoxObservers(rec);
    const iframe = rec?.iframe;
    if (!iframe) return;
    try {
      const doc = iframe.contentDocument;
      if (!doc || !doc.body) return;
      const schedule = () => {
        if (rec.measureRaf) cancelAnimationFrame(rec.measureRaf);
        rec.measureRaf = requestAnimationFrame(() => {
          rec.measureRaf = 0;
          applyBoxHeight(rec);
        });
      };
      if (typeof ResizeObserver !== 'undefined') {
        const ro = new ResizeObserver(schedule);
        ro.observe(doc.body);
        rec.resizeObserver = ro;
      }
      if (typeof MutationObserver !== 'undefined') {
        const mo = new MutationObserver(schedule);
        mo.observe(doc.body, { childList: true, subtree: true, attributes: true });
        rec.mutationObserver = mo;
      }
      // Re-measure right away and after async fonts/fetch paint
      schedule();
      setTimeout(schedule, 120);
      setTimeout(schedule, 420);
    } catch {}
  }

  function remeasureAllVisibleBoxes(shell) {
    if (!shell) return;
    if (!isElementVisible(shell.overviewPane)) return;
    for (const rec of shell.boxIframes.values()) {
      applyBoxHeight(rec);
    }
  }

  function renderCardHtml(panel, panelIdx, opts) {
    const pillFn = opts.renderAppPill || defaultAppPill;
    const actions = Array.isArray(panel.actions) ? panel.actions : [];
    const actionsHtml = actions.length
      ? `<div class="drawer-actions-grid">${actions
          .map((a, aIdx) => {
            const v = a.variant || 'default';
            const vCls =
              v === 'primary'
                ? 'btn-primary'
                : v === 'success'
                  ? 'btn-success'
                  : v === 'purple'
                    ? 'btn-purple'
                    : v === 'danger'
                      ? 'btn-danger'
                      : '';
            const spanCls = a.full_width ? ' drawer-action-full' : '';
            return `<button class="btn btn-sm ${vCls}${spanCls}" data-drawer-act-p="${panelIdx}" data-drawer-act-a="${aIdx}" title="${escHtml(a.title || a.label || '')}">${escHtml(a.label || '执行')}</button>`;
          })
          .join('')}</div>`
      : '';

    const hasWb = Boolean(panel.ui_entry) && !panel.hide_default_workbench_btn;
    const wbBtnCls =
      actions.length && panel.workbench_btn_variant !== 'primary'
        ? 'btn btn-sm'
        : 'btn btn-sm btn-primary';
    const wbBtn = hasWb
      ? `<button class="${wbBtnCls}" style="width:100%;" data-drawer-open-wb="${escHtml(panel.plugin_id)}">${pluginIconHtml(panel.ui_icon_url, panel.ui_icon || '🚀')}<span>打开 ${escHtml(panel.ui_label || panel.title || panel.plugin_id)}</span></button>`
      : '';

    const errBlock = panel.error
      ? `<div style="font-size:var(--fs-xs);color:var(--red);font-family:var(--font-mono);">⚠ ${escHtml(panel.error)}</div>`
      : '';

    const exampleBtn =
      panel.plugin_id === 'example-reference' && opts.onPingExample
        ? `<button class="btn btn-sm btn-primary" data-drawer-ping-example="1">测试插件 Action 回调</button>`
        : '';

    return `
      <div class="section-card" style="padding:12px;">
        <div class="section-title">
          <span>${escHtml(panel.title || panel.plugin_id)}</span>
          ${pillFn(panel.target_app || 'global')}
        </div>
        ${errBlock}
        ${(panel.cards || [])
          .map(
            (c) => `
            <div style="font-size:12px;line-height:1.55;white-space:pre-line;">
              <div style="font-weight:600;margin-bottom:3px;">${escHtml(c.title)}</div>
              <div style="color:var(--text-secondary);">${escHtml(c.body)}</div>
            </div>
          `
          )
          .join('')}
        ${actionsHtml}
        ${wbBtn}
        ${exampleBtn}
      </div>
    `;
  }

  function ensureShell(container) {
    if (container.__drawerShell) return container.__drawerShell;
    container.innerHTML = '';
    const tabBar = document.createElement('div');
    tabBar.className = 'drawer-tab-bar';
    tabBar.style.display = 'none';

    const panesWrap = document.createElement('div');
    panesWrap.className = 'drawer-panes-wrap';

    const overviewPane = document.createElement('div');
    overviewPane.className = 'drawer-pane drawer-pane-overview';

    panesWrap.appendChild(overviewPane);
    container.appendChild(tabBar);
    container.appendChild(panesWrap);

    const shell = {
      tabBar,
      panesWrap,
      overviewPane,
      tabPanes: new Map(), // plugin_id -> { pane, iframe, entry, lastProfile, lastTheme }
      boxIframes: new Map(), // plugin_id -> { wrap, iframe, entry, lastProfile, lastTheme, lastTagFilter, lastAppliedHeight, resizeObserver, mutationObserver, measureRaf }
      boxCards: new Map(), // plugin_id -> { wrap, lastHtml }
      emptyBoxEl: null,
      activeTab: localStorage.getItem(TAB_STORAGE_KEY) || '',
      lastPanels: [],
      lastOpts: null,
      paneResizeObserver: null,
    };

    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(() => {
        if (isElementVisible(overviewPane)) {
          requestAnimationFrame(() => remeasureAllVisibleBoxes(shell));
        }
      });
      ro.observe(overviewPane);
      shell.paneResizeObserver = ro;
    }

    container.__drawerShell = shell;
    return shell;
  }

  function bindCardEvents(rootEl, shell) {
    rootEl.querySelectorAll('[data-drawer-open-wb]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const pid = btn.getAttribute('data-drawer-open-wb');
        shell.lastOpts?.onOpenWorkbench?.(pid, {});
      });
    });
    rootEl.querySelectorAll('[data-drawer-act-p]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const pIdx = Number(btn.getAttribute('data-drawer-act-p'));
        const aIdx = Number(btn.getAttribute('data-drawer-act-a'));
        const panel = shell.lastPanels[pIdx];
        const act = panel?.actions?.[aIdx];
        if (!panel || !act) return;
        if (act.kind === 'workbench') {
          shell.lastOpts?.onOpenWorkbench?.(panel.plugin_id, act.params || {});
        } else {
          shell.lastOpts?.onRunAction?.(panel, act, btn);
        }
      });
    });
    rootEl.querySelectorAll('[data-drawer-ping-example]').forEach((btn) => {
      btn.addEventListener('click', () => {
        shell.lastOpts?.onPingExample?.();
      });
    });
    rootEl.querySelectorAll('[data-drawer-open-center]').forEach((btn) => {
      btn.addEventListener('click', () => {
        shell.lastOpts?.onOpenPluginCenter?.();
      });
    });
  }

  function render(container, opts) {
    if (!container) return;
    const shell = ensureShell(container);
    const panels = Array.isArray(opts.panels) ? opts.panels : [];
    const profileId = opts.profileId || '';
    const viewScope = opts.viewScope || (profileId ? 'profile' : 'overview');
    const theme = opts.theme || 'dark';
    const forceRefresh = Boolean(opts.forceRefresh);
    const scopeStorageKey = `${TAB_STORAGE_KEY}_${viewScope}`;
    shell.lastPanels = panels;
    shell.lastOpts = { ...opts, viewScope };

    const indexed = panels.map((p, idx) => ({ panel: p, idx }));
    const tabItems = indexed.filter((x) => x.panel.drawer_mode === 'tab');
    const boxItems = indexed.filter((x) => x.panel.drawer_mode !== 'tab');
    const multiTab = tabItems.length > 0;

    // 1. Determine active tab independently per viewScope
    const validTabIds = new Set(['__overview__', ...tabItems.map((x) => x.panel.plugin_id)]);
    if (!multiTab) {
      shell.activeTab = '__overview__';
    } else if (shell.lastViewScope !== viewScope || !validTabIds.has(shell.activeTab)) {
      const saved = localStorage.getItem(scopeStorageKey) || '';
      if (validTabIds.has(saved)) {
        shell.activeTab = saved;
      } else {
        shell.activeTab = tabItems[0].panel.plugin_id;
      }
    }
    shell.lastViewScope = viewScope;

    // 2. Render tab bar (only in multi-tab mode; always includes built-in Overview tab for all box plugins)
    if (multiTab) {
      shell.tabBar.style.display = 'flex';
      const tabsDef = [
        {
          id: '__overview__',
          labelHtml: escHtml(boxItems.length > 0 ? `概览 (${boxItems.length})` : '概览'),
          title: '系统内置主标签页（汇总所有平铺卡片与轻量插件）',
        },
        ...tabItems.map((x) => ({
          id: x.panel.plugin_id,
          labelHtml: `${pluginIconHtml(x.panel.drawer_icon_url, x.panel.drawer_icon || '🧩')}<span>${escHtml(x.panel.drawer_label || x.panel.title || x.panel.plugin_id)}</span>`,
          title: x.panel.title || x.panel.plugin_id,
        })),
      ];
      shell.tabBar.innerHTML = tabsDef
        .map(
          (t) =>
            `<button class="drawer-tab ${shell.activeTab === t.id ? 'active' : ''}" data-dtab="${escHtml(t.id)}" title="${escHtml(t.title)}">${t.labelHtml}</button>`
        )
        .join('');
      shell.tabBar.querySelectorAll('.drawer-tab').forEach((btn) => {
        btn.addEventListener('click', () => {
          const next = btn.getAttribute('data-dtab') || '__overview__';
          shell.activeTab = next;
          try {
            localStorage.setItem(scopeStorageKey, next);
          } catch {}
          render(container, { ...shell.lastOpts, forceRefresh: false });
          if (next === '__overview__') {
            requestAnimationFrame(() => remeasureAllVisibleBoxes(shell));
            setTimeout(() => remeasureAllVisibleBoxes(shell), 120);
          }
        });
      });
    } else {
      shell.tabBar.style.display = 'none';
      shell.tabBar.innerHTML = '';
    }

    // 3. Reconcile box-mode plugins inside the built-in Overview pane IN-PLACE
    //    (NEVER detach/re-append mounted iframes — moving an iframe in DOM reloads it!)
    const activeBoxCustomIds = new Set(
      boxItems.filter((x) => Boolean(x.panel.drawer_entry)).map((x) => x.panel.plugin_id)
    );
    const activeBoxCardIds = new Set(
      boxItems.filter((x) => !x.panel.drawer_entry).map((x) => x.panel.plugin_id)
    );
    for (const [pid, rec] of shell.boxIframes.entries()) {
      if (!activeBoxCustomIds.has(pid)) {
        cleanupBoxObservers(rec);
        rec.wrap.remove();
        shell.boxIframes.delete(pid);
      }
    }
    for (const [pid, rec] of shell.boxCards.entries()) {
      if (!activeBoxCardIds.has(pid)) {
        rec.wrap.remove();
        shell.boxCards.delete(pid);
      }
    }

    if (boxItems.length === 0) {
      const emptyHtml = `
        <div class="section-title"><span>${multiTab ? '概览' : '插件面板'}</span></div>
        <div style="font-size:var(--fs-xs);color:var(--text-secondary);line-height:1.55;margin-bottom:10px;">
          ${
            multiTab
              ? '已安装插件的小面板会汇总在这里，上方标签可切换到各插件的独立页面。'
              : '这里会显示插件提供的面板。安装网站适配或效率插件后，相关信息会出现在这里。'
          }
        </div>
        ${opts.onOpenPluginCenter ? '<button class="btn btn-sm" data-drawer-open-center="1">浏览插件中心</button>' : ''}
      `;
      if (!shell.emptyBoxEl) {
        const emptyBox = document.createElement('div');
        emptyBox.className = 'section-card';
        emptyBox.style.padding = '12px';
        shell.emptyBoxEl = emptyBox;
        shell.overviewPane.appendChild(emptyBox);
      }
      if (shell.emptyBoxEl.dataset.lastHtml !== emptyHtml) {
        shell.emptyBoxEl.innerHTML = emptyHtml;
        shell.emptyBoxEl.dataset.lastHtml = emptyHtml;
        bindCardEvents(shell.emptyBoxEl, shell);
      }
    } else {
      if (shell.emptyBoxEl) {
        shell.emptyBoxEl.remove();
        shell.emptyBoxEl = null;
      }
      for (const { panel, idx } of boxItems) {
        if (panel.drawer_entry) {
          let rec = shell.boxIframes.get(panel.plugin_id);
          if (!rec || rec.entry !== panel.drawer_entry || rec.viewScope !== viewScope) {
            if (rec) {
              cleanupBoxObservers(rec);
              rec.wrap.remove();
            }
            const wrap = document.createElement('div');
            wrap.className = 'drawer-custom-box';
            const iframe = document.createElement('iframe');
            iframe.className = 'drawer-iframe-box';
            iframe.setAttribute('data-plugin-drawer-id', panel.plugin_id);
            const initH = Number(panel.drawer_height || 0);
            iframe.style.height = `${initH >= MIN_BOX_H ? initH : 240}px`;
            iframe.src = buildDrawerIframeUrl(panel, profileId, theme, viewScope);
            rec = {
              wrap,
              iframe,
              entry: panel.drawer_entry,
              viewScope,
              lastProfile: profileId,
              lastTheme: theme,
              lastTagFilter: opts.tagFilter,
              lastAppliedHeight: initH >= MIN_BOX_H ? initH : 240,
              resizeObserver: null,
              mutationObserver: null,
              measureRaf: 0,
            };
            const currentRec = rec;
            iframe.addEventListener('load', () => {
              postContextToIframe(
                iframe,
                shell.lastOpts?.profileId || '',
                shell.lastOpts?.theme || 'dark',
                false,
                shell.lastOpts?.tagFilter,
                shell.lastOpts?.viewScope || viewScope
              );
              attachBoxAutoMeasure(currentRec);
            });
            wrap.appendChild(iframe);
            shell.overviewPane.appendChild(wrap);
            shell.boxIframes.set(panel.plugin_id, rec);
          } else if (rec.lastProfile !== profileId || rec.lastTheme !== theme || rec.lastTagFilter !== opts.tagFilter || forceRefresh) {
            rec.lastProfile = profileId;
            rec.lastTheme = theme;
            rec.lastTagFilter = opts.tagFilter;
            postContextToIframe(rec.iframe, profileId, theme, forceRefresh, opts.tagFilter, viewScope);
            requestAnimationFrame(() => applyBoxHeight(rec));
          }
        } else {
          const cardHtml = renderCardHtml(panel, idx, opts);
          let rec = shell.boxCards.get(panel.plugin_id);
          if (!rec) {
            const wrap = document.createElement('div');
            wrap.innerHTML = cardHtml;
            bindCardEvents(wrap, shell);
            shell.overviewPane.appendChild(wrap);
            shell.boxCards.set(panel.plugin_id, { wrap, lastHtml: cardHtml });
          } else if (rec.lastHtml !== cardHtml) {
            rec.wrap.innerHTML = cardHtml;
            rec.lastHtml = cardHtml;
            bindCardEvents(rec.wrap, shell);
          }
        }
      }
    }

    // 4. Reconcile tab-mode plugins (persistent full-height panes — zero reload on poll!)
    const activeTabIds = new Set(tabItems.map((x) => x.panel.plugin_id));
    for (const [pid, rec] of shell.tabPanes.entries()) {
      if (!activeTabIds.has(pid)) {
        rec.pane.remove();
        shell.tabPanes.delete(pid);
      }
    }

    for (const { panel, idx } of tabItems) {
      let rec = shell.tabPanes.get(panel.plugin_id);
      if (panel.drawer_entry) {
        if (!rec || !rec.iframe || rec.entry !== panel.drawer_entry || rec.viewScope !== viewScope) {
          if (rec) rec.pane.remove();
          const pane = document.createElement('div');
          pane.className = 'drawer-pane drawer-pane-tab-iframe';
          const iframe = document.createElement('iframe');
          iframe.className = 'drawer-iframe-full';
          iframe.setAttribute('data-plugin-drawer-id', panel.plugin_id);
          iframe.src = buildDrawerIframeUrl(panel, profileId, theme, viewScope);
          iframe.addEventListener('load', () => {
            postContextToIframe(
              iframe,
              shell.lastOpts?.profileId || '',
              shell.lastOpts?.theme || 'dark',
              false,
              shell.lastOpts?.tagFilter,
              shell.lastOpts?.viewScope || viewScope
            );
          });
          pane.appendChild(iframe);
          shell.panesWrap.appendChild(pane);
          rec = { pane, iframe, entry: panel.drawer_entry, viewScope, lastProfile: profileId, lastTheme: theme };
          shell.tabPanes.set(panel.plugin_id, rec);
        } else if (rec.lastProfile !== profileId || rec.lastTheme !== theme || forceRefresh) {
          rec.lastProfile = profileId;
          rec.lastTheme = theme;
          postContextToIframe(rec.iframe, profileId, theme, forceRefresh, opts.tagFilter, viewScope);
        }
      } else {
        if (!rec || rec.iframe) {
          if (rec) rec.pane.remove();
          const pane = document.createElement('div');
          pane.className = 'drawer-pane drawer-pane-overview';
          shell.panesWrap.appendChild(pane);
          rec = { pane, iframe: null, entry: '', lastProfile: profileId, lastTheme: theme };
          shell.tabPanes.set(panel.plugin_id, rec);
        }
        rec.pane.innerHTML = renderCardHtml(panel, idx, opts);
        bindCardEvents(rec.pane, shell);
      }
    }

    // 5. Show only active pane & immediately re-fit visible boxes
    const showOverview = shell.activeTab === '__overview__';
    shell.overviewPane.style.display = showOverview ? 'flex' : 'none';
    for (const [pid, rec] of shell.tabPanes.entries()) {
      rec.pane.style.display = shell.activeTab === pid ? 'flex' : 'none';
    }
    if (showOverview) {
      requestAnimationFrame(() => remeasureAllVisibleBoxes(shell));
    }
  }

  function syncContext(container, { profileId, theme, tagFilter, viewScope, forceRefresh = false } = {}) {
    const shell = container?.__drawerShell;
    if (!shell) return;
    if (shell.lastOpts) {
      if (profileId !== undefined) shell.lastOpts.profileId = profileId;
      if (theme !== undefined) shell.lastOpts.theme = theme;
      if (tagFilter !== undefined) shell.lastOpts.tagFilter = tagFilter;
      if (viewScope !== undefined) shell.lastOpts.viewScope = viewScope;
    }
    const effProfile = profileId !== undefined ? profileId : shell.lastOpts?.profileId || '';
    const effTheme = theme !== undefined ? theme : shell.lastOpts?.theme || 'dark';
    const effTag = tagFilter !== undefined ? tagFilter : shell.lastOpts?.tagFilter;
    const effScope = viewScope !== undefined ? viewScope : shell.lastOpts?.viewScope || (effProfile ? 'profile' : 'overview');
    for (const rec of shell.tabPanes.values()) {
      if (rec.iframe) {
        rec.lastProfile = effProfile;
        rec.lastTheme = effTheme;
        postContextToIframe(rec.iframe, effProfile, effTheme, forceRefresh, effTag, effScope);
      }
    }
    for (const rec of shell.boxIframes.values()) {
      if (rec.iframe) {
        rec.lastProfile = effProfile;
        rec.lastTheme = effTheme;
        rec.lastTagFilter = effTag;
        postContextToIframe(rec.iframe, effProfile, effTheme, forceRefresh, effTag, effScope);
      }
    }
    requestAnimationFrame(() => remeasureAllVisibleBoxes(shell));
  }

  function handleResize(container, pluginId, height) {
    const shell = container?.__drawerShell;
    if (!shell || !pluginId) return;
    const rec = shell.boxIframes.get(pluginId);
    if (!rec?.iframe) return;
    applyBoxHeight(rec, height);
  }

  function remeasure(container) {
    const shell = container?.__drawerShell;
    if (!shell) return;
    remeasureAllVisibleBoxes(shell);
  }

  window.PrismDrawerHost = { render, syncContext, handleResize, remeasure };
})();
