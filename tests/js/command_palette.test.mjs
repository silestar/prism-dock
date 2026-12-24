// P-11 #2 / test category 2: PIN-locked command palette (only "解锁", recents cleared) + recents + batch steps.
import assert from 'node:assert/strict';
import { loadUi, test, done } from './_load.mjs';

const ctx = loadUi(['command_palette.js']);
const core = ctx.PrismCommandPaletteCore;
assert.ok(core, 'core exported');
assert.equal(ctx.PrismCommandPalette, undefined, 'UI half does not run without a DOM');

function memStorage() {
  const m = new Map();
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
    dump: () => Object.fromEntries(m),
  };
}

const PROFILES = [
  { id: 'p_alpha', name: '主力号 Alpha', email: 'alpha@example.com', tags: ['主力'], engine_id: 'webview2-embedded', running: false },
  { id: 'p_beta', name: '备用号 Beta', email: 'beta@example.com', tags: [], engine_id: 'fingerprint-chromium', running: true },
  { id: 'p_gamma', name: '调研号 Gamma', tags: [], engine_id: 'fingerprint-chromium', starting: true },
];
const PLUGINS = [
  { id: 'quota-board', name: '额度看板', ui_label: '额度看板', enabled: true, loaded: true, ui_entry: 'ui/index.html' },
  { id: 'disabled-one', name: 'X', enabled: false, ui_entry: 'ui/index.html' },
];
const model = (over = {}) => ({ profiles: PROFILES, plugins: PLUGINS, selectedCount: 0, filteredCount: 3, viewMode: 'overview', pinEnabled: true, themePref: 'dark', ...over });
const flat = (view) => view.sections.flatMap((s) => s.items);
const labels = (view) => flat(view).map((i) => i.label);

await test('locked: only 解锁, no identities, no recents, whatever is typed', () => {
  const storage = memStorage();
  const store = core.createRecentStore(storage);
  const cmds = core.buildCommands(model());
  store.push(cmds.find((c) => c.baseId === 'profile.switch'));
  store.push(cmds.find((c) => c.baseId === 'app.settings'));
  assert.equal(store.load().length, 2);
  for (const query of ['', 'Alpha', '主力', 'settings', 'p_beta', '解锁']) {
    for (const mode of ['root', 'tag', 'relay']) {
      const view = core.computePaletteView({ locked: true, mode, query, model: model({ selectedCount: 2 }), store, tags: ['主力'], nodes: [{ id: 'n1', name: 'JP' }] });
      assert.equal(view.mode, 'root');
      assert.equal(JSON.stringify(labels(view)), JSON.stringify(['解锁']), `${mode}/${query}`);
      assert.equal(flat(view)[0].action, core.UNLOCK_ID);
      const text = JSON.stringify(view);
      for (const p of PROFILES) {
        assert.ok(!text.includes(p.name) && !text.includes(p.id), 'no identity leaks while locked');
      }
      assert.ok(!view.sections.some((s) => s.section === '最近使用'));
    }
  }
  assert.equal(store.load().length, 0, 'locking cleared the recent list');
  assert.equal(storage.getItem(core.RECENT_KEY), null);
});

await test('unlock is never written to the recent list', () => {
  const store = core.createRecentStore(memStorage());
  store.push({ baseId: core.UNLOCK_ID, id: core.UNLOCK_ID });
  assert.equal(store.load().length, 0);
});

await test('recent list stores ids only (no names), max 10, newest first, deduped', () => {
  const storage = memStorage();
  const store = core.createRecentStore(storage);
  const cmds = core.buildCommands(model());
  for (const c of cmds.slice(0, 15)) store.push(c);
  const switchAlpha = cmds.find((c) => c.baseId === 'profile.switch' && c.profileId === 'p_alpha');
  store.push(switchAlpha);
  store.push(switchAlpha);
  const list = store.load();
  assert.equal(list.length, core.RECENT_MAX);
  assert.equal(JSON.stringify(list[0]), JSON.stringify({ c: 'profile.switch', p: 'p_alpha' }));
  const raw = storage.getItem(core.RECENT_KEY);
  for (const p of PROFILES) {
    assert.ok(!raw.includes(p.name), 'identity names never reach localStorage');
    assert.ok(!raw.includes(p.email || '@@none'), 'emails never reach localStorage');
  }
  for (const e of JSON.parse(raw)) assert.deepEqual(Object.keys(e).filter((k) => !['c', 'p'].includes(k)), []);
});

await test('recents render first with current names; deleted identities are dropped', () => {
  const storage = memStorage();
  const store = core.createRecentStore(storage);
  const cmds = core.buildCommands(model());
  store.push(cmds.find((c) => c.baseId === 'profile.switch' && c.profileId === 'p_beta'));
  store.push(cmds.find((c) => c.baseId === 'profile.switch' && c.profileId === 'p_alpha'));
  const renamed = PROFILES.map((p) => (p.id === 'p_alpha' ? { ...p, name: '改名后的 Alpha' } : p)).filter((p) => p.id !== 'p_beta');
  const view = core.computePaletteView({ locked: false, mode: 'root', query: '', model: model({ profiles: renamed }), store });
  assert.equal(view.sections[0].section, '最近使用');
  assert.equal(JSON.stringify(view.sections[0].items.map((i) => i.label)), JSON.stringify(['切换到 改名后的 Alpha']));
  assert.equal(JSON.stringify(store.load()), JSON.stringify([{ c: 'profile.switch', p: 'p_alpha' }]), 'deleted identity pruned from storage');
});

await test('corrupted localStorage never breaks the palette', () => {
  const storage = memStorage();
  storage.setItem(core.RECENT_KEY, '{not json');
  assert.equal(core.createRecentStore(storage).load().length, 0);
  storage.setItem(core.RECENT_KEY, JSON.stringify([{ c: 1 }, null, 'x', { c: 'app.settings', p: 5 }, { c: 'app.settings' }]));
  assert.equal(JSON.stringify(core.createRecentStore(storage).load()), JSON.stringify([{ c: 'app.settings' }]));
});

await test('first batch of commands is present; running identities: edit disabled with 运行中', () => {
  const cmds = core.buildCommands(model({ selectedCount: 2, viewMode: 'workbench' }));
  const ids = new Set(cmds.map((c) => c.baseId));
  for (const id of ['profile.new', 'app.settings', 'plugins.center', 'app.check-update', 'view.overview', 'theme.light', 'theme.system', 'pin.lock',
    'batch.select-filtered', 'batch.clear', 'batch.launch', 'batch.close', 'batch.tag', 'batch.relay',
    'profile.switch', 'profile.start', 'profile.stop', 'profile.edit', 'plugin.workbench:quota-board']) {
    assert.ok(ids.has(id), id);
  }
  assert.ok(!ids.has('plugin.workbench:disabled-one'));
  assert.ok(!ids.has('batch.delete'), 'no batch delete');
  assert.ok(!ids.has('theme.dark'), 'current theme not offered');
  const editBeta = cmds.find((c) => c.baseId === 'profile.edit' && c.profileId === 'p_beta');
  assert.equal(editBeta.disabled, true);
  assert.equal(editBeta.hint, '运行中');
  const editGamma = cmds.find((c) => c.baseId === 'profile.edit' && c.profileId === 'p_gamma');
  assert.equal(editGamma.disabled, true, 'starting counts as running');
  assert.equal(cmds.find((c) => c.baseId === 'profile.edit' && c.profileId === 'p_alpha').disabled, false);
  assert.ok(cmds.some((c) => c.baseId === 'profile.stop' && c.profileId === 'p_beta'));
  assert.ok(!cmds.some((c) => c.baseId === 'profile.start' && c.profileId === 'p_beta'));
  const noPin = core.buildCommands(model({ pinEnabled: false }));
  assert.ok(!noPin.some((c) => c.baseId === 'pin.lock'));
  const noSel = core.buildCommands(model({ selectedCount: 0 }));
  assert.equal(noSel.find((c) => c.baseId === 'batch.launch').disabled, true);
  assert.ok(!noSel.some((c) => c.baseId === 'batch.clear'));
  assert.equal(noSel.find((c) => c.baseId === 'batch.select-filtered').hint, '共 3 个');
});

await test('fuzzy search finds commands and identities by name, email, tag', () => {
  const store = core.createRecentStore(memStorage());
  const q = (query) => labels(core.computePaletteView({ locked: false, mode: 'root', query, model: model(), store }));
  assert.equal(q('设置')[0], '打开设置');
  assert.ok(q('alpha').some((l) => l.includes('主力号 Alpha')));
  assert.equal(q('alpha')[0], '切换到 主力号 Alpha', 'a name search lands on switch, not start');
  assert.ok(q('beta@ex').some((l) => l.includes('备用号 Beta')));
  assert.ok(q('主力').some((l) => l.includes('主力号 Alpha')));
  assert.equal(q('zzzzqqq').length, 0);
  assert.ok(q('chajian').some((l) => l === '打开插件中心'), 'pinyin keywords');
  assert.ok(core.fuzzyScore('plg', 'plugins') > 0);
  assert.equal(core.fuzzyScore('xyz', 'plugins'), -1);
});

await test('second step: tags and proxies', () => {
  const tagItems = core.buildTagItems('#新标签', ['主力', '调研'], 3);
  assert.equal(tagItems[0].action, 'tag.add');
  assert.equal(tagItems[0].arg, '新标签');
  assert.equal(tagItems[1].action, 'tag.remove');
  assert.ok(!tagItems.some((i) => i.arg === '主力'), 'existing tags are filtered by what was typed');
  assert.ok(core.buildTagItems('', ['主力', '调研'], 3).some((i) => i.arg === '主力'), 'empty input lists existing tags');
  assert.equal(core.buildTagItems('主', ['主力', '调研'], 1).filter((i) => i.arg === '调研').length, 0);
  const nodes = [{ id: 'n1', name: '东京', url: 'http://1.2.3.4:80', region: 'JP' }, { id: 'n2', name: '洛杉矶', url: 'http://5.6.7.8:80', healthy: false }];
  const all = core.buildRelayItems('', nodes, 2);
  assert.equal(JSON.stringify(all.map((i) => i.action)), JSON.stringify(['relay.direct', 'relay.node', 'relay.node']));
  assert.equal(core.buildRelayItems('东京', nodes, 2).filter((i) => i.action === 'relay.node').length, 1);
  const custom = core.buildRelayItems('socks5://127.0.0.1:1080', nodes, 2);
  assert.equal(custom[0].action, 'relay.custom');
  assert.equal(custom[0].arg, 'socks5://127.0.0.1:1080');
  const view = core.computePaletteView({ locked: false, mode: 'relay', query: '', model: model({ selectedCount: 2 }), store: null, nodes });
  assert.equal(view.sections[0].section, '换代理 · 已选 2 个');
});

// ---- Review round 1 ----

await test('F18: IME composition never reaches the palette; Tab is trapped', () => {
  const k = core.classifyPaletteKey;
  assert.equal(k({ key: 'Enter', isComposing: true }), 'compose', 'Enter picks the IME candidate');
  assert.equal(k({ key: 'ArrowDown', keyCode: 229 }), 'compose', 'arrows move inside the candidate list');
  assert.equal(k({ key: 'Escape', isComposing: true }), 'compose', 'Esc cancels the composition, not the palette');
  assert.equal(k({ key: 'Process' }), 'compose');
  assert.equal(k({ key: 'Enter' }), 'run');
  assert.equal(k({ key: 'ArrowUp' }), 'up');
  assert.equal(k({ key: 'ArrowDown' }), 'down');
  assert.equal(k({ key: 'Escape' }), 'escape');
  assert.equal(k({ key: 'Tab' }), 'trap');
  assert.equal(k({ key: 'Tab', shiftKey: true }), 'trap');
  assert.equal(k({ key: 'P', ctrlKey: true, shiftKey: true }), 'toggle');
  assert.equal(k({ key: 'p', code: 'KeyP', ctrlKey: true, shiftKey: true, altKey: true }), 'other');
  assert.equal(k({ key: 'a' }), 'other');
  assert.equal(k(null), 'other');
});

await test('F7: dangerous batch actions need a confirmation that states the count', () => {
  const close = core.batchConfirmMessage('close', 7);
  assert.match(close, /停止/);
  assert.match(close, /7 个/);
  const rm = core.batchConfirmMessage('remove_tag', 3, { tag: '#主力' });
  assert.match(rm, /移除标签 #主力/);
  assert.match(rm, /3 个/);
  for (const a of ['launch', 'assign_tag', 'assign_relay', 'select']) assert.equal(core.batchConfirmMessage(a, 3, { tag: 'x' }), '');
});

await test('F5: closing / locking leaves nothing typed, listed or remembered', () => {
  const blank = core.blankPaletteState(true);
  assert.equal(JSON.stringify(blank), JSON.stringify({ open: true, mode: 'root', query: '', activeIndex: 0, flat: [], checking: false }));
  assert.equal(core.blankPaletteState(false).open, false);
  // A second blank state is a fresh object (no shared flat array between renders)
  assert.notEqual(core.blankPaletteState(true).flat, blank.flat);
});

await test('F21: while the lock state is being re-read nothing is listed', () => {
  const store = core.createRecentStore(memStorage());
  store.push(core.buildCommands(model()).find((c) => c.baseId === 'profile.switch'));
  const view = core.computePaletteView({ locked: false, checking: true, mode: 'root', query: '', model: model(), store });
  assert.equal(view.sections.length, 0);
  const text = JSON.stringify(view);
  for (const p of PROFILES) assert.ok(!text.includes(p.name));
  assert.equal(store.load().length, 1, 'checking does not wipe the recents (locking does)');
});

done();
