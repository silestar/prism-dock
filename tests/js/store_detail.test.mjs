// P-11 #1 / test category 1: malicious catalog rendering (description_md, links, icons, permissions).
import assert from 'node:assert/strict';
import { loadUi, test, done } from './_load.mjs';

const ctx = loadUi(['markdown_lite.js', 'store_detail.js']);
const md = ctx.PrismMarkdownLite;
const sd = ctx.PrismStoreDetail;

const CATALOG = {
  permissions: {
    'profiles:read': { label: '读取身份', risk: 'read' },
    'profiles:write': { label: '修改身份', risk: 'write' },
    'cookies:read': { label: '读取 Cookie', risk: 'sensitive' },
    'cookies:write': { label: '写入 Cookie', risk: 'sensitive' },
    network: { label: '联网', risk: 'sensitive' },
  },
  risk_levels: { read: { label: '只读' }, write: { label: '写入' }, sensitive: { label: '敏感' } },
  unknown: { label: '未知权限', risk: 'sensitive' },
};

function assertNoActiveContent(html) {
  // Everything external is escaped, so real tags can only come from the renderer itself
  const tags = html.match(/<[a-zA-Z][^>]*>/g) || [];
  for (const tag of tags) {
    const name = tag.slice(1).split(/[\s>/]/)[0].toLowerCase();
    assert.ok(!['script', 'iframe', 'object', 'embed', 'style', 'link', 'meta', 'form'].includes(name), tag);
    if (name === 'img') assert.match(tag, /src="\/(catalog-icon|plugin-ui)\//, `only local icon images: ${tag}`);
    if (name === 'a') assert.match(tag, /href="https:\/\//, `only https links: ${tag}`);
    const handlers = (tag.match(/\son[a-z]+=/gi) || []).length;
    const allowed = /onerror="this\.remove\(\)"/.test(tag) ? 1 : 0;
    assert.equal(handlers, allowed, `no injected event handlers: ${tag}`);
    assert.doesNotMatch(tag, /javascript:/i, tag);
  }
}

await test('markdown subset renders headings, lists, bold, code, https links', () => {
  const html = md.render('# 标题\n\n第一段 **粗体** 和 `code`\n\n- a\n- b\n\n1. x\n2. y\n\n[文档](https://example.com/docs?a=1&b=2)');
  assert.match(html, /<h4 class="md-h">标题<\/h4>/);
  assert.match(html, /<strong>粗体<\/strong>/);
  assert.match(html, /<code>code<\/code>/);
  assert.match(html, /<ul><li>a<\/li><li>b<\/li><\/ul>/);
  assert.match(html, /<ol><li>x<\/li><li>y<\/li><\/ol>/);
  assert.match(html, /<a class="md-link" href="https:\/\/example\.com\/docs\?a=1&amp;b=2" data-ext-url="[^"]+" target="_blank" rel="noopener noreferrer">文档<\/a>/);
});

await test('script tags, raw HTML and event handlers are escaped, never rendered', () => {
  const html = md.render('<script>alert(1)</script>\n<img src=x onerror=alert(1)>\n<a href="javascript:alert(1)">x</a>\n<svg onload=alert(1)>');
  assertNoActiveContent(html);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
});

await test('javascript:, data:, http: and protocol-relative links render as plain text', () => {
  for (const url of ['javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,<b>x</b>', 'http://example.com', '//evil.example', 'https://exa mple.com', 'vbscript:x']) {
    const html = md.render(`[点我](${url})`);
    assert.doesNotMatch(html, /<a /, url);
    assert.match(html, /点我/);
  }
  const tricky = md.render('[x](https://ok.example/"onmouseover="alert(1))');
  assert.doesNotMatch(tricky, /"onmouseover/);
  assertNoActiveContent(tricky);
});

await test('images are never rendered, only their alt text', () => {
  const html = md.render('![logo](https://cdn.example.com/a.png) ![t](javascript:alert(1))');
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /logo/);
});

await test('bold inside a URL cannot smuggle markup into href', () => {
  const html = md.render('[a](https://x.example/**b**)');
  assert.doesNotMatch(html, /href="[^"]*</);
});

await test('over-long description is truncated with a notice', () => {
  const html = md.render('长'.repeat(9000));
  assert.match(html, /已截断显示前 8000 字/);
  assert.equal((html.match(/长/g) || []).length, 8000 + 1, '8000 kept + the one in the notice');
  const flagged = md.render('短文本', { truncated: true });
  assert.match(flagged, /已截断/);
  assert.equal(md.render(undefined), '');
  assert.equal(md.render({ toString: () => '<script>' }), '');
});

await test('unknown permissions show as sensitive with the raw name and 未知权限', () => {
  const html = sd.renderPermissionSection(['profiles:read', 'evil:<b>root</b>', 'profiles:write'], [], CATALOG);
  assert.match(html, /evil:&lt;b&gt;root&lt;\/b&gt;/);
  assert.match(html, /未知权限/);
  const details = sd.permissionDetails(['profiles:read', 'evil:x', 'profiles:write', 7, 'evil:x'], CATALOG);
  assert.equal(JSON.stringify(details.map((d) => [d.name, d.risk])), JSON.stringify([['evil:x', 'sensitive'], ['profiles:write', 'write'], ['profiles:read', 'read']]));
  assert.equal(details[0].known, false);
  // Without a catalog (bootstrap not loaded yet) everything is treated as sensitive
  assert.ok(sd.permissionDetails(['profiles:read'], null).every((d) => d.risk === 'sensitive'));
});

await test('cookie_domains only for cookie permissions; empty list is called out', () => {
  assert.doesNotMatch(sd.renderPermissionSection(['profiles:read'], ['a.com'], CATALOG), /Cookie 读写范围/);
  assert.match(sd.renderPermissionSection(['cookies:read'], ['a.com', '<x>'], CATALOG), /<code>a\.com<\/code> <code>&lt;x&gt;<\/code>/);
  assert.match(sd.renderPermissionSection(['cookies:write'], [], CATALOG), /未声明域名（读写不到任何 Cookie）/);
  assert.match(sd.renderPermissionSection(['cookies:write'], undefined, CATALOG), /未声明域名/);
});

await test('icons: only local /catalog-icon/ or /plugin-ui/ URLs load, otherwise emoji fallback', () => {
  const local = sd.iconHtml({ icon_url: '/catalog-icon/0123456789abcdef0123456789abcdef', ui_icon: '' });
  assert.match(local, /<img src="\/catalog-icon\/0123456789abcdef0123456789abcdef"/);
  assert.match(local, /onerror="this\.remove\(\)"/);
  assert.match(local, /store-ico-emoji">\u{1F9E9}</u);
  for (const bad of ['https://evil.example/a.png', 'http://x/a.png', 'javascript:alert(1)', '/catalog-icon/x" onerror="alert(1)', '//evil/a.png', 'data:image/svg+xml,<svg>', 42, null]) {
    const html = sd.iconHtml({ icon_url: bad, ui_icon: '<img src=x>' });
    assert.doesNotMatch(html, /<img/, String(bad));
    assert.match(html, /&lt;img/);
  }
});

await test('incompatible plugin: banner with current version and update entry', () => {
  const html = sd.renderDetailHtml(
    { id: 'p', name: 'P', version: '2.0.0', compatible: false, min_prismdock_version: '9.0.0', permissions: [] },
    { currentVersion: '1.5.0', catalog: CATALOG, actionHtml: '<button disabled>x</button>' }
  );
  assert.match(html, /需要 PrismDock ≥ v9\.0\.0，当前 v1\.5\.0/);
  assert.match(html, /data-store-act="check-app-update"/);
  assert.equal(sd.compatNoticeHtml({ compatible: true }, '1.5.0'), '');
});

await test('full malicious catalog item renders without active content or errors', () => {
  const evil = {
    id: 'evil',
    name: '<img src=x onerror=alert(1)>',
    version: '1"><script>alert(1)</script>',
    author: '<b onclick=alert(1)>me</b>',
    registry_name: '"><svg onload=alert(1)>',
    description_md: '<script>alert(1)</script>\n[x](javascript:alert(1))\n' + 'a'.repeat(9000),
    changelog_history: [
      { version: '1.0', date: '<i>', notes: '<script>alert(2)</script>' },
      { version: 3, notes: 'bad' },
      null,
      'x',
    ],
    icon_url: 'https://evil.example/track.png',
    ui_icon: '<script>',
    permissions: ['network', 'evil:perm', { x: 1 }],
    cookie_domains: [{}, '<a>'],
    size_bytes: 'NaN',
    compatible: true,
  };
  const html = sd.renderDetailHtml(evil, { currentVersion: '1.5.0', catalog: CATALOG });
  assertNoActiveContent(html);
  assert.match(html, /已截断显示前 8000 字/);
  assert.doesNotMatch(html, /bad/);
  // Old catalog item: no optional fields at all
  const old = sd.renderDetailHtml({ id: 'old', name: '旧插件', version: '1.0.0', summary: '简介' }, { currentVersion: '1.5.0', catalog: CATALOG });
  assert.match(old, /简介/);
  assert.match(old, /暂无更新说明/);
});

// ---- Review round 1 ----

await test('F8: permission diff between installed version and update', () => {
  const d = sd.permissionDiff(['profiles:read', 'cookies:read'], ['profiles:read', 'cookies:read', 'network', 'evil:x'], ['a.example.com'], ['a.example.com', 'b.example.com']);
  assert.equal(JSON.stringify(d.added), JSON.stringify(['network', 'evil:x']));
  assert.equal(JSON.stringify(d.domainsAdded), JSON.stringify(['b.example.com']));
  assert.equal(d.changed, true);
  const html = sd.renderPermissionDiffHtml(d, CATALOG);
  assertNoActiveContent(html);
  assert.match(html, /新增权限/);
  assert.match(html, /network/);
  assert.match(html, /evil:x/);
  assert.match(html, /新增 Cookie 域名/);
  const fewer = sd.permissionDiff(['profiles:read', 'network'], ['profiles:read'], [], []);
  assert.equal(fewer.changed, false, 'dropping a permission needs no new confirmation');
  assert.equal(JSON.stringify(fewer.removed), JSON.stringify(['network']));
  assert.equal(sd.permissionDiff(['a'], ['a'], [], []).changed, false);
  assert.equal(sd.renderPermissionDiffHtml(sd.permissionDiff(['a'], ['a'], [], []), CATALOG), '');
  // domain scope only matters with a cookies:* permission
  assert.equal(sd.permissionDiff(['network'], ['network'], [], ['x.example.com']).changed, false);
  const evil = sd.renderPermissionDiffHtml(sd.permissionDiff([], ['<img src=x onerror=alert(1)>'], [], []), CATALOG);
  assertNoActiveContent(evil);
});

await test('F8: detail renders the diff block when given', () => {
  const item = { id: 'p', name: 'p', version: '2.0.0', installed: true, installed_version: '1.0.0', permissions: ['network'], compatible: true };
  const html = sd.renderDetailHtml(item, { currentVersion: '1.5.0', catalog: CATALOG, permissionDiff: sd.permissionDiff([], ['network'], [], []) });
  assert.match(html, /本次更新的权限变化/);
});

await test('F24: compat fact falls back to ? and cards open on Enter / Space', () => {
  const html = sd.renderDetailHtml({ id: 'x', name: 'x', version: '1', compatible: false }, { currentVersion: '1.5.0', catalog: CATALOG });
  assert.doesNotMatch(html, /≥ v</);
  assert.match(html, /需要 PrismDock ≥ v\?/);
  assert.equal(sd.isCardActivateKey({ key: 'Enter' }), true);
  assert.equal(sd.isCardActivateKey({ key: ' ' }), true);
  assert.equal(sd.isCardActivateKey({ key: 'Spacebar' }), true);
  assert.equal(sd.isCardActivateKey({ key: ' ', isComposing: true }), false);
  assert.equal(sd.isCardActivateKey({ key: 'Enter', ctrlKey: true }), false);
  assert.equal(sd.isCardActivateKey({ key: 'a' }), false);
});

done();
