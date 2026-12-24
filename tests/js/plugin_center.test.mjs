// P-11 review round 1: store action button (old catalogs), update details show the NEW permissions.
import assert from 'node:assert/strict';
import { loadUi, test, done } from './_load.mjs';

const state = { version: '1.5.0', plugins: [], pluginCatalog: { catalog: [] }, permissionCatalog: null, installingPluginKey: '' };
const escapeHtml = (s) => String(s ?? '').replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);
const toasts = [];
const sdCtx = loadUi(['markdown_lite.js', 'store_detail.js']);
const ctx = loadUi(['plugin_center.js'], {
  state,
  escapeHtml,
  toast: (m) => toasts.push(m),
  window: { PrismStoreDetail: sdCtx.PrismStoreDetail, addEventListener() {} },
});

await test('F6: old catalog entries without `compatible` are installable', () => {
  const html = ctx.storeActionButtonHtml({ id: 'old', version: '1.0.0' }, false);
  assert.match(html, /一键安装/);
  assert.doesNotMatch(html, /disabled/);
  assert.doesNotMatch(html, /undefined/);
  const bad = ctx.storeActionButtonHtml({ id: 'n', version: '2', compatible: false }, false);
  assert.match(bad, /disabled/);
  assert.match(bad, /≥ v\?/);
  assert.doesNotMatch(bad, /undefined/);
});

await test('F8: installed + update available shows the catalog (new) permissions and the diff', () => {
  state.plugins = [{ id: 'q', name: 'Q', version: '1.0.0', permissions: ['profiles:read'], cookie_domains: [] }];
  state.pluginCatalog = {
    catalog: [{ id: 'q', name: 'Q', version: '2.0.0', has_update: true, installed: true, installed_version: '1.0.0', compatible: true,
      permissions: ['profiles:read', 'cookies:read'], cookie_domains: ['auth.example.com'], download_url: 'https://x/q.zip', signature_verified: true }],
  };
  const found = ctx.buildPluginDetailItem('q', 'installed');
  assert.equal(JSON.stringify(found.item.permissions), JSON.stringify(['profiles:read', 'cookies:read']));
  assert.equal(JSON.stringify(found.item.cookie_domains), JSON.stringify(['auth.example.com']));
  const diff = ctx.pluginUpdatePermissionDiff(found.catalogItem, found.installed);
  assert.equal(JSON.stringify(diff.added), JSON.stringify(['cookies:read']));
  assert.equal(diff.changed, true);
  // no update: the installed manifest is what the user reviews
  state.pluginCatalog.catalog[0].has_update = false;
  const same = ctx.buildPluginDetailItem('q', 'installed');
  assert.equal(JSON.stringify(same.item.permissions), JSON.stringify(['profiles:read']));
  assert.equal(ctx.pluginUpdatePermissionDiff(same.catalogItem, same.installed), null);
});

await test('F20: install requests are refused while one runs or when incompatible', () => {
  let installs = 0;
  ctx.installCatalogPlugin = () => {
    installs += 1;
  };
  state.pluginCatalog = { catalog: [{ id: 'z', version: '1', download_url: 'https://x/z.zip', signature_verified: true }] };
  state.plugins = [];
  state.installingPluginKey = 'other';
  ctx.requestInstallCatalogPlugin('z');
  assert.equal(installs, 0, 'busy: second click ignored');
  state.installingPluginKey = '';
  state.pluginCatalog.catalog[0].compatible = false;
  ctx.requestInstallCatalogPlugin('z');
  assert.equal(installs, 0, 'incompatible: refused even without the disabled attribute');
  delete state.pluginCatalog.catalog[0].compatible;
  ctx.requestInstallCatalogPlugin('z');
  assert.equal(installs, 1, 'old catalog entry, signed, no update: installs directly');
});

done();
