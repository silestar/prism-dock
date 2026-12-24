/* PrismDock command palette (Ctrl+Shift+P), P-11 #2.
 *
 * - Fuzzy search, Arrow keys + Enter to run, Esc to close (or back out of a sub-step).
 * - PIN locked: only "解锁" is listed; no identities, no recent list, nothing else runs.
 * - Recent list: localStorage, command ids only (identity commands store command id +
 *   identity id and are resolved to the current name when rendered; deleted identities are
 *   dropped), at most 10, cleared whenever the workspace is PIN-locked.
 * - Batch: run on checked identities (launch / stop directly; tags / proxy through a second
 *   step), select all identities matching the current filter, clear the selection. No batch delete.
 *
 * The top half is pure logic (exported for tests/js under node); the UI half only runs in a
 * browser and calls the app's existing functions (selectProfile, runBatchAction, ...).
 */
(function (root) {
  'use strict';

  const RECENT_KEY = 'prismdock.cmdPalette.recent.v1';
  const RECENT_MAX = 10;
  const UNLOCK_ID = 'pin.unlock';
  const PROFILE_LOCK_TIP = '运行中，请先停止该身份再编辑';

  // ---------------- Pure logic ----------------

  // Subsequence match; higher is better, -1 means no match. Rewards prefix and contiguous runs.
  function fuzzyScore(query, text) {
    const q = String(query || '').trim().toLowerCase();
    const t = String(text || '').toLowerCase();
    if (!q) return 0;
    if (!t) return -1;
    const direct = t.indexOf(q);
    if (direct >= 0) return 1000 - direct * 2 - (t.length - q.length) * 0.01 + (direct === 0 ? 200 : 0);
    let score = 0;
    let ti = 0;
    let run = 0;
    for (const ch of q) {
      if (ch === ' ') continue;
      const found = t.indexOf(ch, ti);
      if (found < 0) return -1;
      run = found === ti ? run + 1 : 0;
      score += 10 + run * 6 - Math.min(9, found - ti);
      ti = found + 1;
    }
    return score;
  }

  function sanitizeRecent(list) {
    const out = [];
    const seen = new Set();
    for (const e of Array.isArray(list) ? list : []) {
      if (!e || typeof e.c !== 'string' || !e.c || e.c.length > 160) continue;
      const entry = { c: e.c };
      if (typeof e.p === 'string' && e.p) entry.p = e.p.slice(0, 80);
      const key = entry.p ? `${entry.c}::${entry.p}` : entry.c;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(entry);
      if (out.length >= RECENT_MAX) break;
    }
    return out;
  }

  function createRecentStore(storage) {
    const read = () => {
      try {
        return sanitizeRecent(JSON.parse(storage.getItem(RECENT_KEY) || '[]'));
      } catch {
        return [];
      }
    };
    const write = (list) => {
      try {
        storage.setItem(RECENT_KEY, JSON.stringify(sanitizeRecent(list)));
      } catch {}
    };
    return {
      load: read,
      push(cmd) {
        if (!cmd || !cmd.baseId || cmd.baseId === UNLOCK_ID) return read();
        const entry = cmd.profileId ? { c: cmd.baseId, p: cmd.profileId } : { c: cmd.baseId };
        const key = entry.p ? `${entry.c}::${entry.p}` : entry.c;
        const rest = read().filter((e) => (e.p ? `${e.c}::${e.p}` : e.c) !== key);
        const next = [entry, ...rest].slice(0, RECENT_MAX);
        write(next);
        return next;
      },
      clear() {
        try {
          storage.removeItem(RECENT_KEY);
        } catch {}
      },
      prune(validProfileIds) {
        const valid = new Set(validProfileIds || []);
        const list = read();
        const next = list.filter((e) => !e.p || valid.has(e.p));
        if (next.length !== list.length) write(next);
        return next;
      },
    };
  }

  function unlockCommand() {
    return { id: UNLOCK_ID, baseId: UNLOCK_ID, action: UNLOCK_ID, label: '解锁', hint: '输入 PIN 解锁工作台', icon: 'lock', group: 'app' };
  }

  /* model: {
   *   profiles: [{id, name, email, tags, engine_id, running, starting, embedded_running}],
   *   plugins: [{id, name, ui_label, enabled, loaded, ui_entry}],
   *   selectedCount, filteredCount, viewMode, hasSelectedProfile, pinEnabled, themePref
   * } */
  function buildCommands(model) {
    const m = model || {};
    const cmds = [];
    const add = (c) => cmds.push({ group: 'app', ...c, id: c.profileId ? `${c.baseId}::${c.profileId}` : c.baseId });

    add({ baseId: 'profile.new', action: 'profile.new', label: '新建身份', icon: 'plus', keywords: 'new create xinjian' });
    add({ baseId: 'app.settings', action: 'app.settings', label: '打开设置', icon: 'settings', keywords: 'settings shezhi', shortcut: 'Ctrl+,' });
    add({ baseId: 'plugins.center', action: 'plugins.center', label: '打开插件中心', icon: 'puzzle', keywords: 'plugins store chajian' });
    add({ baseId: 'app.check-update', action: 'app.check-update', label: '检查更新', icon: 'refresh', keywords: 'update gengxin' });
    if (m.viewMode === 'workbench') {
      add({ baseId: 'view.overview', action: 'view.overview', label: '切换到总览', icon: 'grid', keywords: 'overview zonglan' });
    } else {
      add({ baseId: 'view.workbench', action: 'view.workbench', label: '切换到工作台', icon: 'panel', keywords: 'workbench gongzuotai' });
    }
    const themes = [
      ['light', '浅色', 'sun'],
      ['dark', '深色', 'moon'],
      ['system', '跟随系统', 'monitor'],
    ];
    for (const [val, label, icon] of themes) {
      if (m.themePref === val) continue;
      add({ baseId: `theme.${val}`, action: 'theme', arg: val, label: `切换主题：${label}`, icon, keywords: `theme zhuti ${val}` });
    }
    if (m.pinEnabled) {
      add({ baseId: 'pin.lock', action: 'pin.lock', label: 'PIN 锁定', icon: 'lock', keywords: 'lock pin suoding' });
    }

    const n = Number(m.selectedCount) || 0;
    const needSel = n > 0 ? '' : '请先在总览勾选身份';
    add({ baseId: 'batch.select-filtered', action: 'batch.select-filtered', group: 'batch', label: '全选当前筛选结果', hint: `共 ${Number(m.filteredCount) || 0} 个`, icon: 'check', keywords: 'select all quanxuan' });
    if (n > 0) {
      add({ baseId: 'batch.clear', action: 'batch.clear', group: 'batch', label: '清空勾选', hint: `已选 ${n} 个`, icon: 'x', keywords: 'clear qingkong' });
    }
    for (const [base, label, icon] of [
      ['batch.launch', '对已勾选身份：启动', 'play'],
      ['batch.close', '对已勾选身份：停止', 'stop'],
      ['batch.tag', '对已勾选身份：改标签', 'tag'],
      ['batch.relay', '对已勾选身份：换代理', 'globe'],
    ]) {
      add({ baseId: base, action: base, group: 'batch', label, hint: n ? `已选 ${n} 个` : '', icon, disabled: !n, disabledReason: needSel, keywords: 'batch piliang' });
    }

    for (const p of Array.isArray(m.profiles) ? m.profiles : []) {
      if (!p || !p.id) continue;
      const name = String(p.name || p.id);
      const kw = [p.email || '', ...(Array.isArray(p.tags) ? p.tags : [])].join(' ');
      const isRunning = Boolean(p.running || p.embedded_running);
      const editLocked = Boolean(p.running || p.starting || p.embedded_running);
      // weight: searching a name should land on "switch", never start a session by accident
      add({ baseId: 'profile.switch', profileId: p.id, action: 'profile.switch', group: 'profile', label: `切换到 ${name}`, icon: 'users', keywords: kw, hint: isRunning ? '运行中' : '', weight: 40 });
      if (isRunning) {
        add({ baseId: 'profile.stop', profileId: p.id, action: 'profile.stop', group: 'profile', label: `停止 ${name}`, icon: 'stop', keywords: kw });
      } else if (!p.starting) {
        add({ baseId: 'profile.start', profileId: p.id, action: 'profile.start', group: 'profile', label: `启动 ${name}`, icon: 'play', keywords: kw });
      }
      add({
        baseId: 'profile.edit',
        profileId: p.id,
        action: 'profile.edit',
        group: 'profile',
        label: `编辑 ${name}`,
        icon: 'edit',
        keywords: kw,
        hint: editLocked ? '运行中' : '',
        disabled: editLocked,
        disabledReason: PROFILE_LOCK_TIP,
      });
    }

    for (const pl of Array.isArray(m.plugins) ? m.plugins : []) {
      if (!pl || !pl.id || !pl.enabled || !pl.ui_entry || pl.loaded === false) continue;
      add({ baseId: `plugin.workbench:${pl.id}`, action: 'plugin.workbench', arg: pl.id, group: 'plugin', label: `打开插件工作台：${pl.ui_label || pl.name || pl.id}`, icon: 'window', keywords: `plugin ${pl.id}` });
    }
    return cmds;
  }

  function resolveRecent(recent, commands) {
    const byKey = new Map(commands.map((c) => [c.profileId ? `${c.baseId}::${c.profileId}` : c.baseId, c]));
    const out = [];
    for (const e of sanitizeRecent(recent)) {
      const c = byKey.get(e.p ? `${e.c}::${e.p}` : e.c);
      if (c) out.push(c);
    }
    return out;
  }

  /* -> [{ section, items }] ; PIN locked: only the unlock command, never identities or recents */
  function visibleCommands({ locked, commands, recent, query }) {
    if (locked) {
      // Whatever was typed, the locked palette offers exactly one command
      return [{ section: '已锁定', items: [unlockCommand()] }];
    }
    const all = Array.isArray(commands) ? commands : [];
    const recents = resolveRecent(recent, all);
    const q = String(query || '').trim();
    if (!q) {
      const recentIds = new Set(recents.map((c) => c.id));
      const rest = all.filter((c) => !recentIds.has(c.id));
      const sections = [];
      if (recents.length) sections.push({ section: '最近使用', items: recents });
      sections.push({ section: '全部命令', items: rest });
      return sections;
    }
    const recentRank = new Map(recents.map((c, i) => [c.id, i]));
    const scored = [];
    for (const c of all) {
      const s = Math.max(fuzzyScore(q, c.label), fuzzyScore(q, `${c.label} ${c.keywords || ''}`) - 50);
      if (s < 0) continue;
      const boost = recentRank.has(c.id) ? 120 - recentRank.get(c.id) * 10 : 0;
      scored.push({ c, s: s + boost + (Number(c.weight) || 0) - (c.disabled ? 30 : 0) });
    }
    scored.sort((a, b) => b.s - a.s);
    return [{ section: '搜索结果', items: scored.map((x) => x.c) }];
  }

  function cleanTag(raw) {
    return String(raw || '').trim().replace(/^#+/, '').slice(0, 40);
  }

  function buildTagItems(query, allTags, selectedCount) {
    const q = cleanTag(query);
    const n = Number(selectedCount) || 0;
    const items = [];
    if (q) {
      items.push({ id: `tag.add::${q}`, action: 'tag.add', arg: q, label: `添加标签 #${q}`, hint: `已选 ${n} 个`, icon: 'tag' });
      items.push({ id: `tag.remove::${q}`, action: 'tag.remove', arg: q, label: `移除标签 #${q}`, hint: `已选 ${n} 个`, icon: 'x' });
    }
    for (const t of Array.isArray(allTags) ? allTags : []) {
      const tag = cleanTag(t);
      if (!tag || tag === q || (q && fuzzyScore(q, tag) < 0)) continue;
      items.push({ id: `tag.add::${tag}`, action: 'tag.add', arg: tag, label: `添加标签 #${tag}`, icon: 'tag' });
      items.push({ id: `tag.remove::${tag}`, action: 'tag.remove', arg: tag, label: `移除标签 #${tag}`, icon: 'x' });
    }
    return items;
  }

  const PROXY_URL_RE = /^(https?|socks5h?|socks4):\/\/[^\s]+$/i;

  function buildRelayItems(query, nodes, selectedCount) {
    const q = String(query || '').trim();
    const n = Number(selectedCount) || 0;
    const items = [];
    if (PROXY_URL_RE.test(q)) {
      items.push({ id: `relay.custom::${q}`, action: 'relay.custom', arg: q, label: `使用独立代理 ${q}`, hint: `已选 ${n} 个`, icon: 'globe' });
    }
    const direct = { id: 'relay.direct', action: 'relay.direct', arg: '', label: '本机直连（清空代理绑定）', icon: 'globe' };
    if (!q || fuzzyScore(q, `${direct.label} direct zhilian`) >= 0) items.push(direct);
    for (const nd of Array.isArray(nodes) ? nodes : []) {
      if (!nd || !nd.id) continue;
      const label = `${nd.name || nd.id}`;
      if (q && !PROXY_URL_RE.test(q) && fuzzyScore(q, `${label} ${nd.url || ''} ${nd.region || ''}`) < 0) continue;
      items.push({ id: `relay.node::${nd.id}`, action: 'relay.node', arg: nd.id, label: `代理节点：${label}`, hint: nd.healthy === false ? '不健康' : nd.region || '', icon: 'globe' });
    }
    return items;
  }

  /* Dangerous batch actions ask first (shared by the palette and the overview batch bar).
   * Returns the confirmation text, or '' when the action needs none. */
  function batchConfirmMessage(action, count, extra) {
    const n = Number(count) || 0;
    if (action === 'close') return `确定停止已勾选的 ${n} 个身份？未保存的网页内容可能丢失。`;
    if (action === 'remove_tag') {
      const tag = cleanTag(extra && extra.tag);
      return `确定从已勾选的 ${n} 个身份移除标签 #${tag}？运行中的身份会被跳过。`;
    }
    return '';
  }

  /* Keyboard routing for the palette input. IME composition (isComposing / keyCode 229) is
   * always left to the input method: Enter picks the candidate, arrows move inside the
   * candidate list, Esc cancels the composition; none of them reaches the palette. */
  function classifyPaletteKey(ev) {
    if (!ev) return 'other';
    if (ev.isComposing || ev.keyCode === 229 || ev.key === 'Process') return 'compose';
    const key = ev.key;
    if ((ev.ctrlKey || ev.metaKey) && ev.shiftKey && !ev.altKey && (key === 'P' || key === 'p' || ev.code === 'KeyP')) return 'toggle';
    if (key === 'Tab') return 'trap';
    if (key === 'ArrowDown') return 'down';
    if (key === 'ArrowUp') return 'up';
    if (key === 'Enter') return 'run';
    if (key === 'Escape') return 'escape';
    if (key === 'Backspace') return 'backspace';
    return 'other';
  }

  /* The palette state after close / PIN lock: nothing typed, listed or remembered survives. */
  function blankPaletteState(open) {
    return { open: Boolean(open), mode: 'root', query: '', activeIndex: 0, flat: [], checking: false };
  }

  /* Everything the palette lists for one render. PIN locked: wipes the recent list and returns
   * only "解锁" (no identities, no recents, no sub-steps). `checking`: the lock state is being
   * re-read from the backend, nothing is listed until it is known. */
  function computePaletteView({ locked, checking, mode, query, model, store, tags, nodes }) {
    if (checking) return { mode: 'root', sections: [] };
    if (locked) {
      if (store) store.clear();
      return { mode: 'root', sections: visibleCommands({ locked: true, commands: [], recent: [], query }) };
    }
    const n = Number(model?.selectedCount) || 0;
    if (mode === 'tag') return { mode, sections: [{ section: `改标签 · 已选 ${n} 个`, items: buildTagItems(query, tags, n) }] };
    if (mode === 'relay') return { mode, sections: [{ section: `换代理 · 已选 ${n} 个`, items: buildRelayItems(query, nodes, n) }] };
    const recent = store ? store.prune((model?.profiles || []).map((p) => p.id)) : [];
    return { mode: 'root', sections: visibleCommands({ locked: false, commands: buildCommands(model), recent, query }) };
  }

  const coreApi = {
    computePaletteView,
    batchConfirmMessage,
    classifyPaletteKey,
    blankPaletteState,
    RECENT_KEY,
    RECENT_MAX,
    UNLOCK_ID,
    fuzzyScore,
    sanitizeRecent,
    createRecentStore,
    buildCommands,
    resolveRecent,
    visibleCommands,
    buildTagItems,
    buildRelayItems,
  };
  root.PrismCommandPaletteCore = coreApi;

  // ---------------- Browser UI ----------------

  if (typeof document === 'undefined' || typeof window === 'undefined') return;

  // mode: 'root' | 'tag' | 'relay'
  const ui = { ...blankPaletteState(false), restoreEmbedded: false };
  let store = null;

  function getStore() {
    if (!store) {
      let storage;
      try {
        storage = window.localStorage;
      } catch {
        storage = { getItem: () => null, setItem() {}, removeItem() {} };
      }
      store = createRecentStore(storage);
    }
    return store;
  }

  function esc(s) {
    return typeof escapeHtml === 'function' ? escapeHtml(s) : String(s ?? '').replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);
  }

  function isLocked() {
    return Boolean(state?.pinLock?.enabled && state?.pinLock?.locked);
  }

  function ensureDom() {
    let el = document.getElementById('cmdPalette');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'cmdPalette';
    el.className = 'cmdp-backdrop';
    el.innerHTML = `
      <div class="cmdp" role="dialog" aria-modal="true" aria-label="命令面板">
        <div class="cmdp-input-row">
          <svg class="i"><use href="#i-search"/></svg>
          <span class="cmdp-crumb" id="cmdpCrumb"></span>
          <input id="cmdpInput" class="cmdp-input" autocomplete="off" spellcheck="false" />
          <kbd>Esc</kbd>
        </div>
        <div class="cmdp-list" id="cmdpList" role="listbox"></div>
        <div class="cmdp-foot"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span><span><kbd>Enter</kbd> 执行</span><span><kbd>Esc</kbd> 关闭</span></div>
      </div>
    `;
    document.body.appendChild(el);
    el.addEventListener('mousedown', (ev) => {
      if (ev.target === el) {
        ev.preventDefault();
        close(true);
      }
    });
    // Focus trap: the input is the only focusable element; Tab never leaves the dialog
    el.addEventListener('keydown', (ev) => {
      if (ev.key === 'Tab') {
        ev.preventDefault();
        ev.stopPropagation();
        el.querySelector('#cmdpInput')?.focus();
      }
    });
    document.addEventListener('focusin', (ev) => {
      if (!ui.open) return;
      const t = ev.target;
      if (t instanceof Node && el.contains(t)) return;
      el.querySelector('#cmdpInput')?.focus();
    });
    const input = el.querySelector('#cmdpInput');
    input.addEventListener('input', () => {
      ui.query = input.value;
      ui.activeIndex = 0;
      render();
    });
    input.addEventListener('keydown', onInputKeydown);
    el.querySelector('#cmdpList').addEventListener('click', (ev) => {
      const row = ev.target instanceof Element ? ev.target.closest('[data-cmdp-idx]') : null;
      if (row) runAt(Number(row.getAttribute('data-cmdp-idx')));
    });
    el.querySelector('#cmdpList').addEventListener('mousemove', (ev) => {
      const row = ev.target instanceof Element ? ev.target.closest('[data-cmdp-idx]') : null;
      if (!row) return;
      const idx = Number(row.getAttribute('data-cmdp-idx'));
      if (idx !== ui.activeIndex) {
        ui.activeIndex = idx;
        highlight();
      }
    });
    return el;
  }

  function buildModel() {
    const filtered = typeof getVisibleFilteredProfiles === 'function' ? getVisibleFilteredProfiles() : [];
    return {
      profiles: state.profiles || [],
      plugins: state.plugins || [],
      selectedCount: state.selectedBatchIds ? state.selectedBatchIds.size : 0,
      filteredCount: filtered.length,
      viewMode: state.viewMode === 'workbench' && state.selectedProfileId ? 'workbench' : 'overview',
      pinEnabled: Boolean(state.pinLock?.enabled),
      themePref: state.themePref,
    };
  }

  function allTags() {
    const tags = [];
    for (const p of state.profiles || []) {
      for (const t of p.tags || []) if (t && !tags.includes(t)) tags.push(t);
    }
    return tags;
  }

  function computeSections() {
    const view = computePaletteView({
      locked: isLocked(),
      checking: ui.checking,
      mode: ui.mode,
      query: ui.query,
      model: buildModel(),
      store: getStore(),
      tags: allTags(),
      nodes: state.relays?.nodes || [],
    });
    ui.mode = view.mode;
    return view.sections;
  }

  function render() {
    const el = ensureDom();
    const input = el.querySelector('#cmdpInput');
    const crumb = el.querySelector('#cmdpCrumb');
    const locked = isLocked();
    input.placeholder = ui.checking
      ? '正在确认锁定状态…'
      : locked
      ? '工作台已锁定'
      : ui.mode === 'tag'
        ? '输入标签名，或选择下方现有标签（Esc 返回）'
        : ui.mode === 'relay'
          ? '搜索代理节点，或输入 http:// / socks5:// 独立代理（Esc 返回）'
          : '搜索命令、身份或插件…';
    crumb.textContent = ui.mode === 'tag' ? '改标签' : ui.mode === 'relay' ? '换代理' : '';
    crumb.style.display = ui.mode === 'root' ? 'none' : '';
    const sections = computeSections();
    ui.flat = [];
    const html = [];
    for (const sec of sections) {
      if (!sec.items.length) continue;
      html.push(`<div class="cmdp-sec">${esc(sec.section)}</div>`);
      for (const item of sec.items) {
        const idx = ui.flat.length;
        ui.flat.push(item);
        html.push(`
          <div class="cmdp-item ${item.disabled ? 'is-disabled' : ''}" role="option" data-cmdp-idx="${idx}" ${item.disabled ? `aria-disabled="true" title="${esc(item.disabledReason || '')}"` : ''}>
            <svg class="i"><use href="#i-${esc(item.icon || 'arrow')}"/></svg>
            <span class="cmdp-label">${esc(item.label)}</span>
            ${item.hint ? `<span class="cmdp-hint">${esc(item.hint)}</span>` : ''}
            ${item.shortcut ? `<kbd>${esc(item.shortcut)}</kbd>` : ''}
          </div>
        `);
      }
    }
    if (!ui.flat.length && !ui.checking) {
      html.push(`<div class="cmdp-empty">${ui.mode === 'tag' ? '输入标签名称后回车' : '没有匹配的命令'}</div>`);
    }
    el.querySelector('#cmdpList').innerHTML = html.join('');
    if (ui.activeIndex >= ui.flat.length) ui.activeIndex = Math.max(0, ui.flat.length - 1);
    highlight();
  }

  function highlight() {
    const list = document.getElementById('cmdpList');
    if (!list) return;
    list.querySelectorAll('.cmdp-item').forEach((row) => {
      const on = Number(row.getAttribute('data-cmdp-idx')) === ui.activeIndex;
      row.classList.toggle('active', on);
      if (on) row.scrollIntoView({ block: 'nearest' });
    });
  }

  function onInputKeydown(ev) {
    const kind = classifyPaletteKey({
      key: ev.key,
      code: ev.code,
      keyCode: ev.keyCode,
      isComposing: ev.isComposing,
      ctrlKey: ev.ctrlKey,
      metaKey: ev.metaKey,
      shiftKey: ev.shiftKey,
      altKey: ev.altKey,
    });
    if (kind === 'compose') {
      // Leave the key to the input method; only keep it away from the app's global shortcuts
      ev.stopPropagation();
      return;
    }
    if (kind === 'toggle') {
      ev.preventDefault();
      ev.stopPropagation();
      close(true);
      return;
    }
    if (kind === 'trap') {
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    if (kind === 'down' || kind === 'up') {
      ev.preventDefault();
      ev.stopPropagation();
      if (!ui.flat.length) return;
      const delta = kind === 'down' ? 1 : -1;
      ui.activeIndex = (ui.activeIndex + delta + ui.flat.length) % ui.flat.length;
      highlight();
      return;
    }
    if (kind === 'run') {
      ev.preventDefault();
      ev.stopPropagation();
      if (!ui.checking) runAt(ui.activeIndex);
      return;
    }
    if (kind === 'escape') {
      ev.preventDefault();
      ev.stopPropagation();
      handleEscape();
      return;
    }
    if (kind === 'backspace' && !ev.target.value && ui.mode !== 'root') {
      ev.preventDefault();
      setMode('root');
      return;
    }
    // Every other key stays inside the palette (no Ctrl+K / Ctrl+1..9 / F2 while it is open)
    ev.stopPropagation();
  }

  function handleEscape() {
    if (!ui.open) return;
    if (ui.mode !== 'root') setMode('root');
    else close(true);
  }

  function setMode(mode) {
    ui.mode = mode;
    ui.query = '';
    ui.activeIndex = 0;
    const input = document.getElementById('cmdpInput');
    if (input) input.value = '';
    render();
    input?.focus();
  }

  // Re-read the PIN state from the backend: it may have auto-locked without the UI knowing
  async function fetchPinState() {
    try {
      const st = await root.api('/api/pin/status');
      if (st && typeof st === 'object') state.pinLock = { enabled: Boolean(st.enabled), locked: Boolean(st.locked) };
    } catch {
      /* keep the last known state */
    }
  }

  async function open() {
    if (ui.open) return;
    const el = ensureDom();
    resetUi(true);
    ui.checking = true;
    el.querySelector('#cmdpInput').value = '';
    if (typeof dismissContextMenus === 'function') dismissContextMenus();
    // The embedded WebView2 is a native control above the HTML UI: hide it while the palette is up
    if (state.embedded?.visible && typeof setEmbeddedViewVisible === 'function') {
      ui.restoreEmbedded = true;
      setEmbeddedViewVisible(false);
    }
    render();
    el.classList.add('open');
    setTimeout(() => el.querySelector('#cmdpInput')?.focus(), 0);
    await fetchPinState();
    if (!ui.open) return;
    ui.checking = false;
    if (isLocked() && typeof renderPinLockOverlay === 'function') renderPinLockOverlay();
    render();
  }

  // Wipe everything the palette shows or holds: list, flat items, typed text, crumb
  function resetUi(open) {
    Object.assign(ui, blankPaletteState(open));
    const el = document.getElementById('cmdPalette');
    if (!el) return;
    const input = el.querySelector('#cmdpInput');
    if (input) input.value = '';
    const crumb = el.querySelector('#cmdpCrumb');
    if (crumb) {
      crumb.textContent = '';
      crumb.style.display = 'none';
    }
    const list = el.querySelector('#cmdpList');
    if (list) list.innerHTML = '';
  }

  function restoreEmbeddedIfIdle() {
    if (!ui.restoreEmbedded) return;
    ui.restoreEmbedded = false;
    if (document.querySelector('.modal-backdrop.open')) {
      state.restoreEmbeddedAfterModal = true; // the modal restores it when it closes
      return;
    }
    if (state.embedded?.active_profile_id && !isLocked() && typeof setEmbeddedViewVisible === 'function') {
      setEmbeddedViewVisible(true);
    }
  }

  // restore=false keeps the embedded-restore flag so runAt() can decide after the command ran
  function close(restore) {
    const el = document.getElementById('cmdPalette');
    if (el) el.classList.remove('open');
    resetUi(false);
    if (restore) restoreEmbeddedIfIdle();
  }

  function toggle() {
    if (ui.open) close(true);
    else open();
  }

  function selectedIds() {
    return [...(state.selectedBatchIds || [])];
  }

  async function runAt(idx) {
    const item = ui.flat[idx];
    if (!item) return;
    if (item.disabled) {
      toast(item.disabledReason || '该命令当前不可用', true);
      return;
    }
    if (isLocked() && item.action !== UNLOCK_ID) return; // defense in depth: nothing but unlock runs
    // Second steps stay inside the palette
    if (item.action === 'batch.tag' || item.action === 'batch.relay') {
      getStore().push(item);
      setMode(item.action === 'batch.tag' ? 'tag' : 'relay');
      return;
    }
    if (ui.mode === 'root') getStore().push(item);
    close(false);
    try {
      await execute(item);
    } catch (err) {
      toast(`执行失败：${err.message || err}`, true);
    } finally {
      // These commands decide the embedded view themselves; everything else gives the page back
      // (immediately, or when the modal the command opened is closed).
      if (DROP_EMBEDDED_RESTORE.has(item.action)) ui.restoreEmbedded = false;
      else restoreEmbeddedIfIdle();
    }
  }

  const DROP_EMBEDDED_RESTORE = new Set([UNLOCK_ID, 'view.overview', 'view.workbench', 'pin.lock', 'profile.switch', 'profile.start', 'profile.stop']);

  function profileById(id) {
    return (state.profiles || []).find((p) => p.id === id);
  }

  async function execute(item) {
    const pid = item.profileId;
    const p = pid ? profileById(pid) : null;
    switch (item.action) {
      case UNLOCK_ID: {
        const inp = document.getElementById('pinUnlockInput');
        if (typeof renderPinLockOverlay === 'function') renderPinLockOverlay();
        inp?.focus();
        return;
      }
      case 'profile.switch':
        if (p) await selectProfile(p.id);
        return;
      case 'profile.start':
        if (!p) return;
        if (p.engine_id === 'webview2-embedded') await openEmbeddedProfile(p.id);
        else await launchProfile(p.id);
        return;
      case 'profile.stop':
        if (!p) return;
        if (p.engine_id === 'webview2-embedded') await closeEmbeddedProfile(p.id);
        else await closeProfile(p.id);
        return;
      case 'profile.edit':
        if (p) requestEditProfile(p.id);
        return;
      case 'profile.new':
        await openProfileModal();
        return;
      case 'app.settings':
        await openModal('settingsModal');
        return;
      case 'plugins.center':
        openPluginCenterSmart();
        return;
      case 'plugin.workbench':
        await openPluginWorkbench(item.arg);
        return;
      case 'app.check-update':
        if (typeof openSettingsToUpdater === 'function') await openSettingsToUpdater();
        if (typeof checkForUpdates === 'function') checkForUpdates(false);
        return;
      case 'theme':
        await setThemePreference(item.arg);
        return;
      case 'pin.lock':
        await lockWorkspaceNow();
        return;
      case 'view.overview':
        await switchViewMode('overview');
        return;
      case 'view.workbench':
        await switchViewMode('workbench');
        return;
      case 'batch.launch':
        await runBatchAction('launch');
        return;
      case 'batch.close':
        await runBatchAction('close'); // runBatchAction asks for confirmation with the count
        return;
      case 'batch.select-filtered': {
        const ids = getVisibleFilteredProfiles().map((x) => x.id);
        state.selectedBatchIds = new Set(ids);
        if (state.viewMode !== 'overview') await switchViewMode('overview');
        else renderAll();
        toast(`已选 ${ids.length} 个`);
        return;
      }
      case 'batch.clear':
        clearBatchSelection();
        toast('已清空勾选');
        return;
      case 'tag.add':
      case 'tag.remove':
        if (!selectedIds().length) {
          toast('请先勾选至少一个身份卡片', true);
          return;
        }
        await runBatchAction(item.action === 'tag.add' ? 'assign_tag' : 'remove_tag', { tag: item.arg });
        return;
      case 'relay.direct':
      case 'relay.node':
      case 'relay.custom': {
        const n = selectedIds().length;
        if (!n) {
          toast('请先勾选至少一个身份卡片', true);
          return;
        }
        const target = item.action === 'relay.direct' ? '本机直连' : item.action === 'relay.custom' ? `独立代理 ${item.arg}` : item.label.replace(/^代理节点：/, '代理节点 ');
        if (!window.confirm(`将已选 ${n} 个身份的代理改为「${target}」？运行中的身份会被跳过。`)) {
            return;
        }
        await runBatchAction('assign_relay', {
          relay_id: item.action === 'relay.node' ? item.arg : '',
          custom_proxy: item.action === 'relay.custom' ? item.arg : '',
        });
        return;
      }
      default:
        return;
    }
  }

  function onPinLocked() {
    getStore().clear();
    if (!ui.open) {
      resetUi(false);
      return;
    }
    // Drop whatever was typed (a proxy URL with credentials, a searched name) and any sub-step
    resetUi(true);
    render();
    // The lock overlay focuses its PIN field; keep the keyboard in the palette while it is open
    setTimeout(() => {
      if (ui.open) document.getElementById('cmdpInput')?.focus();
    }, 90);
  }

  root.PrismCommandPalette = {
    open,
    close: () => close(true),
    toggle,
    isOpen: () => ui.open,
    handleEscape,
    refresh: () => {
      if (ui.open && !ui.checking) render();
    },
    onPinLocked,
    clearRecent: () => getStore().clear(),
  };
})(typeof window !== 'undefined' ? window : globalThis);
