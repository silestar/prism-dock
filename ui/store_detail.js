/* PrismDock plugin store detail: permission section, icon fallback, compatibility, detail body.
 *
 * Pure HTML builders (no DOM access) shared by the store detail drawer and the install
 * confirmation, so both show the same permission section. Every external value is escaped.
 * Risk levels and explanations come from the backend permission table
 * (`plugin_permission_catalog` in /api/bootstrap); permissions outside it are "sensitive /
 * unknown". Works as a classic browser script and under node (tests/js).
 */
(function (root) {
  'use strict';

  const FALLBACK_ICON = '\u{1F9E9}';
  const RISK_ORDER = { sensitive: 0, write: 1, read: 2 };
  const RISK_LABELS_FALLBACK = { sensitive: '敏感', write: '写入', read: '只读' };
  const COOKIE_PERMS = ['cookies:read', 'cookies:write'];
  const LOCAL_ICON_RE = /^\/(catalog-icon|plugin-ui)\/[A-Za-z0-9._~\-/%]+(\?[A-Za-z0-9._=&%-]*)?$/;

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function riskLabel(risk, catalog) {
    const lv = catalog && catalog.risk_levels && catalog.risk_levels[risk];
    return (lv && lv.label) || RISK_LABELS_FALLBACK[risk] || RISK_LABELS_FALLBACK.sensitive;
  }

  function permissionDetails(perms, catalog) {
    const table = (catalog && catalog.permissions) || {};
    const unknownLabel = (catalog && catalog.unknown && catalog.unknown.label) || '未知权限';
    const seen = new Set();
    const out = [];
    for (const raw of Array.isArray(perms) ? perms : []) {
      if (typeof raw !== 'string') continue;
      const name = raw.trim();
      if (!name || seen.has(name)) continue;
      seen.add(name);
      const meta = Object.prototype.hasOwnProperty.call(table, name) ? table[name] : null;
      const risk = meta && RISK_ORDER[meta.risk] !== undefined ? meta.risk : 'sensitive';
      out.push({ name, label: meta ? String(meta.label || '') : unknownLabel, risk, known: Boolean(meta) });
    }
    out.sort((a, b) => RISK_ORDER[a.risk] - RISK_ORDER[b.risk]);
    return out;
  }

  function describePermission(name, catalog) {
    const d = permissionDetails([name], catalog)[0];
    if (!d) return '';
    return d.known ? `${d.name}（${riskLabel(d.risk, catalog)}）— ${d.label}` : `${d.name} — ${d.label}，按敏感权限对待`;
  }

  function permissionTagsHtml(perms, catalog) {
    return permissionDetails(perms, catalog)
      .map(
        (d) =>
          `<span class="meta-tag perm-tag risk-${d.risk}" title="${esc(describePermission(d.name, catalog))}">${esc(d.name)}</span>`
      )
      .join('');
  }

  function renderPermissionSection(perms, cookieDomains, catalog) {
    const details = permissionDetails(perms, catalog);
    let body;
    if (!details.length) {
      body = '<div class="perm-empty">未声明特殊权限（插件代码仍在 PrismDock 进程内运行，请只安装可信来源的插件）。</div>';
    } else {
      body = `<ul class="perm-list">${details
        .map(
          (d) => `
          <li class="perm-row risk-${d.risk}">
            <span class="perm-risk risk-${d.risk}">${esc(riskLabel(d.risk, catalog))}</span>
            <code class="perm-name">${esc(d.name)}</code>
            <span class="perm-desc">${d.known ? esc(d.label) : `<strong>${esc(d.label)}</strong>：权限表外的声明，按敏感权限对待`}</span>
          </li>`
        )
        .join('')}</ul>`;
    }
    const names = details.map((d) => d.name);
    let cookieHtml = '';
    if (names.some((n) => COOKIE_PERMS.includes(n))) {
      const domains = (Array.isArray(cookieDomains) ? cookieDomains : []).filter((x) => typeof x === 'string' && x.trim());
      cookieHtml = domains.length
        ? `<div class="perm-cookie"><span>Cookie 读写范围：</span>${domains.map((d) => `<code>${esc(d)}</code>`).join(' ')}</div>`
        : '<div class="perm-cookie perm-cookie-empty">Cookie 读写范围：未声明域名（读写不到任何 Cookie）</div>';
    }
    const counts = { sensitive: 0, write: 0, read: 0 };
    details.forEach((d) => {
      counts[d.risk] += 1;
    });
    const summary = details.length
      ? `<span class="perm-summary">${['sensitive', 'write', 'read']
          .filter((k) => counts[k])
          .map((k) => `<span class="perm-risk risk-${k}">${esc(riskLabel(k, catalog))} ${counts[k]}</span>`)
          .join('')}</span>`
      : '';
    return `
      <div class="perm-section">
        <div class="perm-head"><svg class="i"><use href="#i-shield"/></svg><span>插件声明权限</span>${summary}</div>
        ${body}
        ${cookieHtml}
      </div>
    `;
  }

  function cleanList(list) {
    const out = [];
    for (const raw of Array.isArray(list) ? list : []) {
      if (typeof raw !== 'string') continue;
      const v = raw.trim();
      if (v && !out.includes(v)) out.push(v);
    }
    return out;
  }

  /* Permission change between the installed version and an update.
   * changed = true when the update adds permissions or changes the Cookie domain scope
   * (fewer permissions alone does not need a new confirmation). */
  function permissionDiff(oldPerms, newPerms, oldDomains, newDomains) {
    const op = cleanList(oldPerms);
    const np = cleanList(newPerms);
    const od = cleanList(oldDomains).map((d) => d.toLowerCase());
    const nd = cleanList(newDomains).map((d) => d.toLowerCase());
    const added = np.filter((x) => !op.includes(x));
    const removed = op.filter((x) => !np.includes(x));
    const cookieScoped = np.some((n) => COOKIE_PERMS.includes(n));
    const domainsAdded = cookieScoped ? nd.filter((x) => !od.includes(x)) : [];
    const domainsRemoved = cookieScoped ? od.filter((x) => !nd.includes(x)) : [];
    return { added, removed, domainsAdded, domainsRemoved, changed: Boolean(added.length || domainsAdded.length || domainsRemoved.length) };
  }

  function renderPermissionDiffHtml(diff, catalog) {
    if (!diff || (!diff.added.length && !diff.removed.length && !diff.domainsAdded.length && !diff.domainsRemoved.length)) return '';
    const rows = [];
    if (diff.added.length) {
      rows.push(
        `<div class="perm-diff-row"><span>新增权限：</span>${permissionDetails(diff.added, catalog)
          .map((d) => `<span class="perm-risk risk-${d.risk}">${esc(riskLabel(d.risk, catalog))}</span><code>${esc(d.name)}</code>`)
          .join(' ')}</div>`
      );
    }
    if (diff.domainsAdded.length) {
      rows.push(`<div class="perm-diff-row"><span>新增 Cookie 域名：</span>${diff.domainsAdded.map((d) => `<code>${esc(d)}</code>`).join(' ')}</div>`);
    }
    if (diff.domainsRemoved.length) {
      rows.push(`<div class="perm-diff-row"><span>移除 Cookie 域名：</span>${diff.domainsRemoved.map((d) => `<code>${esc(d)}</code>`).join(' ')}</div>`);
    }
    if (diff.removed.length) {
      rows.push(`<div class="perm-diff-row"><span>不再需要：</span>${diff.removed.map((d) => `<code>${esc(d)}</code>`).join(' ')}</div>`);
    }
    return `<div class="notice-bar ${diff.changed ? 'err' : ''} perm-diff"><strong>本次更新的权限变化</strong>${rows.join('')}</div>`;
  }

  /* role=button cards open on Enter and Space, like native buttons (never while an IME composes). */
  function isCardActivateKey(ev) {
    if (!ev || ev.isComposing || ev.keyCode === 229 || ev.ctrlKey || ev.metaKey || ev.altKey) return false;
    return ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar';
  }

  function iconHtml(item, cls = 'store-ico') {
    const emojiRaw = typeof item?.ui_icon === 'string' && item.ui_icon.trim() ? item.ui_icon.trim() : FALLBACK_ICON;
    const emoji = Array.from(emojiRaw).slice(0, 4).join('');
    const url = typeof item?.icon_url === 'string' ? item.icon_url : '';
    const img = LOCAL_ICON_RE.test(url)
      ? `<img src="${esc(url)}" alt="" draggable="false" onerror="this.remove()">`
      : '';
    return `<span class="${esc(cls)}"><span class="store-ico-emoji">${esc(emoji)}</span>${img}</span>`;
  }

  function compatNoticeHtml(item, currentVersion) {
    if (!item || item.compatible !== false) return '';
    return `
      <div class="notice-bar err store-compat">
        <span>需要 PrismDock ≥ v${esc(item.min_prismdock_version || '?')}，当前 v${esc(currentVersion || '?')}。升级主程序后才能安装。</span>
        <button type="button" class="btn btn-xs btn-primary" data-store-act="check-app-update"><svg class="i"><use href="#i-refresh"/></svg>检查 PrismDock 更新</button>
      </div>
    `;
  }

  function changelogHtml(item) {
    const hist = Array.isArray(item?.changelog_history) ? item.changelog_history.slice(0, 10) : [];
    const rows = hist
      .filter((h) => h && typeof h.version === 'string' && typeof h.notes === 'string')
      .map(
        (h) => `
        <li>
          <div class="store-cl-head"><strong>v${esc(h.version)}</strong>${h.date ? `<span>${esc(h.date)}</span>` : ''}</div>
          <div class="store-cl-notes">${esc(String(h.notes).slice(0, 2000))}</div>
        </li>`
      );
    if (rows.length) return `<ul class="store-cl">${rows.join('')}</ul>`;
    if (item?.changelog) {
      return `<ul class="store-cl"><li><div class="store-cl-head"><strong>v${esc(item.version)}</strong></div><div class="store-cl-notes">${esc(item.changelog)}</div></li></ul>`;
    }
    return '<div class="perm-empty">暂无更新说明。</div>';
  }

  function sizeText(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '';
    return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${(n / 1024).toFixed(1)} KB`;
  }

  /* ctx: { currentVersion, catalog, actionHtml, sourceLabel, markdown, permissionDiff } */
  function renderDetailHtml(item, ctx = {}) {
    if (!item) return '';
    const md = ctx.markdown || root.PrismMarkdownLite;
    const desc =
      typeof item.description_md === 'string' && item.description_md.trim() && md
        ? `<div class="store-md">${md.render(item.description_md, { truncated: Boolean(item.description_md_truncated) })}</div>`
        : `<div class="store-md"><p>${esc(item.summary || item.description || '作者未提供详细介绍。')}</p></div>`;
    const sig = item.signature_verified
      ? '<span class="meta-tag sig-ok"><svg class="i"><use href="#i-shield"/></svg>官方签名认证</span>'
      : '<span class="meta-tag sig-warn">第三方未签名</span>';
    const facts = [
      ['版本', `v${esc(item.version || '?')}${item.installed && item.installed_version && item.installed_version !== item.version ? `（已安装 v${esc(item.installed_version)}）` : ''}`],
      ['兼容性', item.compatible === false ? `需要 PrismDock ≥ v${esc(item.min_prismdock_version || '?')}` : item.min_prismdock_version ? `PrismDock ≥ v${esc(item.min_prismdock_version)}` : '无版本要求'],
      ['作者', esc(item.author || '未注明')],
      ['来源', esc(ctx.sourceLabel || item.registry_name || '本地安装')],
      ['大小', esc(sizeText(item.size_bytes) || '未注明')],
    ];
    return `
      <div class="store-detail">
        ${compatNoticeHtml(item, ctx.currentVersion)}
        <div class="store-detail-head">
          ${iconHtml(item, 'store-ico store-ico-xl')}
          <div class="store-detail-title">
            <div class="store-detail-name">${esc(item.name || item.id)}</div>
            <div class="store-detail-tags">${sig}<span class="meta-tag">v${esc(item.version || '?')}</span></div>
          </div>
          <div class="store-detail-action">${ctx.actionHtml || ''}</div>
        </div>
        <div class="store-facts">${facts.map(([k, v]) => `<div class="store-fact"><span>${k}</span><b>${v}</b></div>`).join('')}</div>
        <div class="store-sec-title">介绍</div>
        ${desc}
        ${ctx.permissionDiff ? renderPermissionDiffHtml(ctx.permissionDiff, ctx.catalog) : ''}
        ${renderPermissionSection(item.permissions, item.cookie_domains, ctx.catalog)}
        <div class="store-sec-title">更新说明</div>
        ${changelogHtml(item)}
      </div>
    `;
  }

  root.PrismStoreDetail = {
    FALLBACK_ICON,
    permissionDetails,
    permissionDiff,
    renderPermissionDiffHtml,
    isCardActivateKey,
    describePermission,
    permissionTagsHtml,
    renderPermissionSection,
    iconHtml,
    compatNoticeHtml,
    renderDetailHtml,
  };
})(typeof window !== 'undefined' ? window : globalThis);
