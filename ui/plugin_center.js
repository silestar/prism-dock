/* PrismDock Plugin Center, Online Store (Ed25519 Verified), Hot Installer & Workbench Bridge */

const STORE_CATEGORIES = [
  { id: 'ALL', label: '全部' },
  { id: 'platform', label: '平台适配' },
  { id: 'monitoring', label: '监控告警' },
  { id: 'network', label: '网络代理' },
  { id: 'tools', label: '效率工具' },
];

// Permission explanations and risk levels come from the backend permission table
// (state.permissionCatalog, filled from /api/bootstrap); see ui/store_detail.js.

const API_AUDIT_LABELS = {
  'db:read_global': '读取全局设置',
  'db:write_global': '修改全局设置',
};

function describeAuditItem(name) {
  const key = String(name || '').trim();
  if (API_AUDIT_LABELS[key]) return API_AUDIT_LABELS[key];
  const meta = state.permissionCatalog?.permissions?.[key];
  return meta ? meta.label : key;
}

function pluginAuditTagsHtml(p) {
  const audit = p.api_audit || {};
  const violations = Array.isArray(audit.violations) ? audit.violations : [];
  const deprecated = Array.isArray(audit.deprecated) ? audit.deprecated : [];
  const out = [];
  if (violations.length) {
    const tip = `本次运行中调用了未声明的能力：\n${violations.map((v) => `· ${v}（${describeAuditItem(v)}）`).join('\n')}`;
    out.push(`<span class="meta-tag warn" title="${escapeHtml(tip)}">越权调用 ${violations.length} 项</span>`);
  }
  if (deprecated.length) {
    const tip = `使用了将在后续版本移除的旧接口：\n${deprecated.map((d) => `· ${d}`).join('\n')}`;
    out.push(`<span class="meta-tag" title="${escapeHtml(tip)}">旧接口 ${deprecated.length} 项</span>`);
  }
  return out.join('');
}

async function setPluginPermissionMode(mode) {
  const next = mode === 'enforce' ? 'enforce' : 'warn';
  try {
    await api('PUT', '/api/settings', { plugin_permission_mode: next });
    state.pluginPermissionMode = next;
    toast(next === 'enforce' ? '已开启越权拦截：插件调用未声明的能力将被拒绝' : '已改为仅记录：越权调用照常执行并在插件卡片上提示');
    renderPluginModal();
  } catch (err) {
    toast(`设置失败: ${err.message}`);
  }
}

function describePermission(pm) {
  return window.PrismStoreDetail.describePermission(pm, state.permissionCatalog);
}

function pluginPermissionTagsHtml(perms) {
  return window.PrismStoreDetail.permissionTagsHtml(perms, state.permissionCatalog);
}

function categoryBadgeLabel(cat) {
  const found = STORE_CATEGORIES.find((x) => x.id === cat);
  return found ? found.label : '效率工具';
}

// ---------------- Plugin Center Modal ----------------

function openPluginCenterSmart() {
  state.pendingPluginTrust = null;
  const updCnt = (state.pluginCatalog?.updates_available || []).length;
  if (updCnt > 0) {
    state.pluginModalTab = 'installed';
  }
  openModal('pluginModal');
}

function openPluginCenterToUpdates() {
  state.pendingPluginTrust = null;
  state.pluginModalTab = 'installed';
  openModal('pluginModal');
}

function openPluginCenterToStore() {
  state.pendingPluginTrust = null;
  state.pluginModalTab = 'store';
  openModal('pluginModal');
  if (!state.pluginCatalog && !state.checkingPluginUpdates) {
    checkPluginStoreUpdates(true);
  }
}

function setPluginModalTab(tab) {
  state.pendingPluginTrust = null;
  state.pluginModalTab = tab || 'installed';
  renderPluginModal();
  if (tab === 'store' && !state.pluginCatalog && !state.checkingPluginUpdates) {
    checkPluginStoreUpdates(true);
  }
}

function cancelPluginTrustPrompt() {
  state.pendingPluginTrust = null;
  renderPluginModal();
}

function renderPluginTrustPrompt() {
  const t = state.pendingPluginTrust;
  if (!t) return '';
  const perms = Array.isArray(t.permissions) ? t.permissions : [];
  const busy = state.installingPluginKey === (t.busyKey || t.id || '__confirm__');
  const sigBadge = t.signature_verified
    ? '<span class="meta-tag sig-ok"><svg class="i"><use href="#i-shield"/></svg>已通过官方 Ed25519 数字签名认证</span>'
    : '<span class="meta-tag sig-warn">⚠ 第三方未签名插件包</span>';
  const warnBox = t.signature_verified
    ? `<div class="notice-bar" style="margin:6px 0;">该插件包已通过内置官方公钥验签，安装包完整性与发布者身份均已确认。</div>`
    : `<div class="notice-bar err" style="margin:6px 0;">
        <strong>安全提示：</strong>该插件包未附带有效的 PrismDock 官方 Ed25519 数字签名。本地插件的 Python 代码将在 PrismDock 进程中运行，请仅在<strong>完全信任来源</strong>（如自研私有插件或已审计代码）时继续安装。
      </div>`;

  return `
    <div class="plugin-trust-panel">
      <div class="plugin-trust-head">
        <div>
          <div style="font-weight:700;font-size:13.5px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <span><svg class="i"><use href="#i-shield"/></svg>${t.permDiff ? '更新前权限变更确认' : '安装前安全与权限确认'} · ${escapeHtml(t.name || t.id || '外部插件包')}</span>
            ${t.version ? `<span class="meta-tag">v${escapeHtml(t.version)}</span>` : ''}
            ${sigBadge}
          </div>
          <div style="font-size:var(--fs-xs);color:var(--text-secondary);margin-top:3px;">
            ${t.id ? `插件 ID：<code>${escapeHtml(t.id)}</code>` : ''}
            ${t.sourceLabel ? ` · 来源：<span>${escapeHtml(t.sourceLabel)}</span>` : ''}
            ${t.sha256 ? ` · SHA-256：<code>${escapeHtml(t.sha256.slice(0, 16))}…</code>` : ''}
          </div>
        </div>
      </div>
      ${t.description ? `<div style="font-size:var(--fs-xs);color:var(--text-secondary);margin:4px 0;">${escapeHtml(t.description)}</div>` : ''}
      ${warnBox}
      ${t.permDiff ? window.PrismStoreDetail.renderPermissionDiffHtml(t.permDiff, state.permissionCatalog) : ''}
      <div class="plugin-trust-perms">
        ${
          t.mode === 'url' && !perms.length
            ? '<div class="perm-empty">远程链接安装在下载前无法读取权限清单，请只安装可信来源的插件包。</div>'
            : window.PrismStoreDetail.renderPermissionSection(perms, t.cookie_domains || [], state.permissionCatalog)
        }
      </div>
      ${window.PrismStoreDetail.compatNoticeHtml(t, state.version)}
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:8px;">
        <button class="btn btn-sm" onclick="cancelPluginTrustPrompt()" ${busy ? 'disabled' : ''}>取消安装</button>
        <button class="btn btn-sm btn-primary" onclick="confirmPendingPluginInstall()" ${busy || t.compatible === false ? 'disabled' : ''}>
          ${busy ? '<span class="spinner spinner-sm"></span> 安装中...' : t.signature_verified ? `<svg class="i"><use href="#i-zap"/></svg>${t.permDiff ? '确认权限变化并更新' : '确认安装'}` : '✓ 我信任该来源，继续安装'}
        </button>
      </div>
    </div>
  `;
}

function buildStoreCatalogCardsHtml() {
  const catalog = state.pluginCatalog?.catalog || [];
  if (state.checkingPluginUpdates) {
    return `<div class="probe-banner"><span class="spinner"></span><span>正在通过全局网络通道拉取在线插件目录并执行 Ed25519 签名验证...</span></div>`;
  }
  if (!catalog.length) {
    return `<div class="notice-bar">点击右上角「<svg class="i"><use href="#i-refresh"/></svg>检查市场与更新」拉取官方/自定义插件源目录；也可切换到「<svg class="i"><use href="#i-download"/></svg>本地 ZIP / URL 安装」直接导入离线插件包。</div>`;
  }

  const catFilter = state.storeCategoryFilter || 'ALL';
  const q = (state.storeSearchQuery || '').trim().toLowerCase();
  const filtered = catalog.filter((c) => {
    if (catFilter !== 'ALL' && (c.category || 'tools') !== catFilter) return false;
    if (q) {
      const hay = [
        c.name,
        c.id,
        c.summary,
        c.changelog,
        c.target_app,
        c.category,
        ...(c.permissions || []),
      ]
        .join(' ')
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    return `<div class="notice-bar">没有匹配「${escapeHtml(q || categoryBadgeLabel(catFilter))}」的插件，可尝试切换分类或清空搜索词。</div>`;
  }

  return filtered
    .map((c) => {
      const busy = state.installingPluginKey === c.id;
      const sigTag = c.signature_verified
        ? '<span class="meta-tag sig-ok" title="已通过内置 Ed25519 官方公钥签名验签">官方签名认证</span>'
        : '<span class="meta-tag sig-warn" title="未附带有效官方 Ed25519 签名，安装前将弹出安全确认">⚠ 第三方未签名</span>';
      const actionBtn = storeActionButtonHtml(c, busy);
      const badgeChip =
        c.kind === 'app' && c.badge
          ? `<span class="meta-tag" style="border-color:${escapeHtml(c.color || '#5b8cff')}55;color:${escapeHtml(c.color || '#5b8cff')};font-weight:700;">${escapeHtml(c.badge)}</span>`
          : '';
      return `
        <div class="plugin-row store-card" role="button" tabindex="0" title="查看详情、权限说明与历史更新"
          onclick="openPluginDetail('${escapeHtml(c.id)}', 'catalog')"
          onkeydown="onStoreCardKeydown(event, this, '${escapeHtml(c.id)}')">
          ${window.PrismStoreDetail.iconHtml(c)}
          <div style="min-width:0;flex:1;">
            <div style="font-weight:600;display:flex;align-items:center;gap:6px;margin-bottom:4px;flex-wrap:wrap;">
              <span>${escapeHtml(c.name)}</span>
              ${badgeChip}
              ${sigTag}
              <span class="meta-tag">${escapeHtml(categoryBadgeLabel(c.category))}</span>
              <span class="meta-tag">v${escapeHtml(c.version)}</span>
            </div>
            <div style="font-size:var(--fs-xs);color:var(--text-secondary);line-height:1.48;">${escapeHtml(c.summary)}</div>
            ${
              c.changelog
                ? `<div class="store-changelog"><strong>v${escapeHtml(c.version)} 更新说明：</strong>${escapeHtml(c.changelog)}</div>`
                : ''
            }
            <div style="margin-top:5px;display:flex;gap:5px;flex-wrap:wrap;">
              ${pluginPermissionTagsHtml(c.permissions)}
              ${c.size_bytes ? `<span class="meta-tag">${(c.size_bytes / 1024).toFixed(1)} KB</span>` : ''}
              <span class="meta-tag">${escapeHtml(c.registry_name || '')}</span>
            </div>
          </div>
          <div style="flex-shrink:0;" onclick="event.stopPropagation()">${actionBtn}</div>
        </div>
      `;
    })
    .join('');
}

function onStoreCardKeydown(ev, card, pluginId) {
  if (ev.target !== card || !window.PrismStoreDetail.isCardActivateKey(ev)) return;
  ev.preventDefault(); // Space must not scroll the list
  openPluginDetail(pluginId, 'catalog');
}

// Old catalogs have no `compatible` field: only an explicit false means "not compatible"
function storeActionButtonHtml(c, busy) {
  if (c.compatible === false) {
    const need = escapeHtml(c.min_prismdock_version || '?');
    return `<button class="btn btn-sm" disabled title="需要 PrismDock ≥ v${need}，当前 v${escapeHtml(state.version || '?')}">需 PrismDock ≥ v${need}</button>`;
  }
  if (c.has_update) {
    return `<button class="btn btn-sm btn-primary" ${busy ? 'disabled' : ''} onclick="event.stopPropagation(); requestInstallCatalogPlugin('${escapeHtml(c.id)}')">${busy ? '<span class="spinner spinner-sm"></span> 更新中...' : `<svg class="i"><use href="#i-download"/></svg>更新到 v${escapeHtml(c.version)}`}</button>`;
  }
  if (c.installed) {
    return `<span class="meta-tag ok"><svg class="i"><use href="#i-check"/></svg>已安装最新 (v${escapeHtml(c.installed_version)})</span>`;
  }
  return `<button class="btn btn-sm btn-primary" ${busy ? 'disabled' : ''} onclick="event.stopPropagation(); requestInstallCatalogPlugin('${escapeHtml(c.id)}')">${busy ? '<span class="spinner spinner-sm"></span> 安装中...' : '<svg class="i"><use href="#i-download"/></svg>一键安装'}</button>`;
}

// ---------------- Store Detail Drawer (P-11 #1) ----------------

function buildPluginDetailItem(pluginId, source) {
  const cat = (state.pluginCatalog?.catalog || []).find((c) => c.id === pluginId) || null;
  const inst = state.plugins.find((p) => p.id === pluginId) || null;
  if (source === 'catalog' && cat) return { item: cat, catalogItem: cat, installed: inst };
  if (!inst) return cat ? { item: cat, catalogItem: cat, installed: null } : null;
  // Installed plugin: local manifest facts, enriched with catalog text when the store knows it
  const item = {
    id: inst.id,
    name: inst.name,
    version: cat?.version || inst.version,
    installed: true,
    installed_version: inst.version,
    summary: inst.description,
    description_md: cat?.description_md || '',
    description_md_truncated: Boolean(cat?.description_md_truncated),
    changelog: cat?.changelog || '',
    changelog_history: cat?.changelog_history || [],
    icon_url: inst.icon_url || cat?.icon_url || '',
    ui_icon: inst.ui_icon || cat?.ui_icon || '',
    // With an update available the user reviews what will be installed: the NEW version's
    // permissions / Cookie scope from the catalog, plus the diff against the installed manifest
    permissions: cat?.has_update ? cat.permissions || [] : inst.permissions || [],
    cookie_domains: cat?.has_update ? cat.cookie_domains || [] : inst.cookie_domains || [],
    signature_verified: inst.source === 'builtin' ? true : Boolean(inst.signature_verified),
    compatible: cat ? cat.compatible !== false : true,
    min_prismdock_version: cat?.min_prismdock_version || inst.min_prismdock_version || '',
    author: cat?.author || inst.author || '',
    size_bytes: cat?.size_bytes || 0,
    registry_name: inst.source === 'builtin' ? '内置插件' : cat?.registry_name || '用户安装',
    has_update: Boolean(cat?.has_update),
  };
  return { item, catalogItem: cat, installed: inst };
}

// Permission change from the installed manifest to the catalog's update (null when no update)
function pluginUpdatePermissionDiff(cat, inst) {
  if (!cat || !inst || !cat.has_update) return null;
  return window.PrismStoreDetail.permissionDiff(inst.permissions, cat.permissions, inst.cookie_domains, cat.cookie_domains);
}

function openPluginDetail(pluginId, source = 'catalog') {
  state.pluginDetail = { id: pluginId, source };
  renderPluginDetail();
  document.getElementById('pluginDetailModal')?.classList.add('open');
}

function renderPluginDetail() {
  const body = document.getElementById('pluginDetailBody');
  const titleEl = document.getElementById('pluginDetailTitle');
  if (!body || !state.pluginDetail) return;
  const found = buildPluginDetailItem(state.pluginDetail.id, state.pluginDetail.source);
  if (!found) {
    body.innerHTML = '<div class="notice-bar">该插件已不在目录或本地列表中，请刷新插件市场后重试。</div>';
    return;
  }
  const { item, catalogItem, installed } = found;
  if (titleEl) titleEl.textContent = `插件详情 · ${item.name || item.id}`;
  const busy = state.installingPluginKey === item.id;
  const actionHtml = catalogItem ? storeActionButtonHtml(catalogItem, busy) : '';
  body.innerHTML = window.PrismStoreDetail.renderDetailHtml(item, {
    currentVersion: state.version,
    catalog: state.permissionCatalog,
    actionHtml,
    permissionDiff: pluginUpdatePermissionDiff(catalogItem, installed),
  });
}

// "检查 PrismDock 更新" lives in the detail drawer and in the install confirmation: one
// document-level handler serves every copy of the button
async function onStoreCheckAppUpdate() {
  closeModal('pluginDetailModal');
  closeModal('pluginModal');
  if (typeof openSettingsToUpdater === 'function') await openSettingsToUpdater();
  if (typeof checkForUpdates === 'function') checkForUpdates(false);
}

if (typeof document !== 'undefined') {
  document.addEventListener('click', (ev) => {
    const target = ev.target instanceof Element ? ev.target.closest('[data-store-act="check-app-update"]') : null;
    if (!target) return;
    ev.preventDefault();
    onStoreCheckAppUpdate();
  });
}

async function onPluginDetailClick(ev) {
  const target = ev.target instanceof Element ? ev.target : null;
  if (!target) return;
  const link = target.closest('a[data-ext-url]');
  if (link) {
    ev.preventDefault();
    const url = link.getAttribute('data-ext-url') || '';
    if (!/^https:\/\//.test(url)) return;
    try {
      await api('POST', '/api/embedded/open-external', { url });
    } catch (err) {
      toast(`打开链接失败: ${err.message}`, true);
    }
    return;
  }
  if (target.closest('[data-store-act]')) return; // handled by the document-level handler
  // Install / update from the drawer: unsigned packages need the trust prompt in the store tab
  if (target.closest('.store-detail-action button')) {
    closeModal('pluginDetailModal');
    state.pluginModalTab = 'store';
    renderPluginModal();
  }
}

function updateStoreSearch(val) {
  state.storeSearchQuery = String(val || '');
  const listEl = document.getElementById('storeCatalogList');
  if (listEl) {
    listEl.innerHTML = buildStoreCatalogCardsHtml();
  }
}

function setStoreCategory(cat) {
  state.storeCategoryFilter = cat || 'ALL';
  renderPluginModal();
}

function renderPluginModal() {
  const body = document.getElementById('pluginModalBody');
  if (!body) return;
  const tab = state.pluginModalTab || 'installed';
  const updatesList = state.pluginCatalog?.updates_available || [];
  const updatesById = new Map(updatesList.map((u) => [u.id, u]));

  const tabsHtml = `
    <div class="plugin-modal-tabs">
      <button class="plugin-modal-tab ${tab === 'installed' ? 'active' : ''}" onclick="setPluginModalTab('installed')">
        已安装 (${state.plugins.length})
        ${updatesList.length ? `<span class="meta-tag ok" style="margin-left:4px;">${updatesList.length} 可更新</span>` : ''}
      </button>
      <button class="plugin-modal-tab ${tab === 'store' ? 'active' : ''}" onclick="setPluginModalTab('store')">
        在线市场与更新
      </button>
      <button class="plugin-modal-tab ${tab === 'install' ? 'active' : ''}" onclick="setPluginModalTab('install')">
        本地 ZIP / URL 安装
      </button>
      <div style="margin-left:auto;">
        <button class="btn btn-xs" onclick="checkPluginStoreUpdates(false)" ${state.checkingPluginUpdates ? 'disabled' : ''}>
          ${state.checkingPluginUpdates ? '<span class="spinner spinner-sm"></span> 检查中...' : '<svg class="i"><use href="#i-refresh"/></svg>检查市场与更新'}
        </button>
      </div>
    </div>
  `;

  const trustHtml = renderPluginTrustPrompt();

  if (tab === 'store') {
    const errors = state.pluginCatalog?.errors || [];
    const catalog = state.pluginCatalog?.catalog || [];
    const regHtml = state.showRegistryEditor
      ? `
        <div class="plugin-install-box" style="margin-bottom:10px;">
          <div style="font-weight:600;font-size:12.4px;"><svg class="i"><use href="#i-settings"/></svg>已配置的插件市场 / 更新源（公开源 & 私有源 / R2 CDN）</div>
          ${
            state.pluginRegistries.length
              ? state.pluginRegistries
                  .map(
                    (r, i) => `
                  <div class="registry-row">
                    <div style="min-width:0;flex:1;">
                      <div style="font-weight:600;">${escapeHtml(r.name)} ${r.auth_header ? '<span class="meta-tag"><svg class="i"><use href="#i-lock"/></svg>Token</span>' : ''}</div>
                      <div style="font-family:var(--font-mono);font-size:var(--fs-xs);color:var(--text-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(r.url)}">${escapeHtml(r.url)}</div>
                    </div>
                    <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
                      <button class="btn btn-xs" onclick="togglePluginRegistry(${i})">${r.enabled ? '已启用' : '已停用'}</button>
                      <button class="btn btn-xs btn-danger" onclick="removePluginRegistry(${i})">移除</button>
                    </div>
                  </div>
                `
                  )
                  .join('')
              : '<div style="font-size:var(--fs-xs);color:var(--text-muted);">暂未配置在线插件源。</div>'
          }
          <div class="form-grid">
            <div class="form-field">
              <label>源名称</label>
              <input id="regAddName" placeholder="例如：R2 CDN 镜像 / 团队私有源" />
            </div>
            <div class="form-field">
              <label>registry.json 地址（https://）</label>
              <input id="regAddUrl" placeholder="https://plugins.yourdomain.com/registry.json" />
            </div>
          </div>
          <div class="form-field">
            <label>Authorization 请求头（可选，用于私有源鉴权，如 Bearer xxx）</label>
            <input id="regAddAuth" type="password" placeholder="公开源留空即可" />
          </div>
          <div style="display:flex;justify-content:flex-end;gap:6px;">
            <button class="btn btn-xs" onclick="state.showRegistryEditor=false;renderPluginModal()">收起</button>
            <button class="btn btn-xs btn-primary" onclick="addPluginRegistry()"><svg class="i"><use href="#i-plus"/></svg>添加插件源</button>
          </div>
        </div>
      `
      : '';

    const errHtml = errors.length
      ? errors
          .map(
            (e) =>
              `<div class="notice-bar err" style="margin-bottom:8px;">⚠ 插件源「${escapeHtml(e.name)}」连接失败：${escapeHtml(e.error)}（可在系统设置切换下载与更新网络通道）</div>`
          )
          .join('')
      : '';

    const catCounts = new Map();
    for (const c of catalog) {
      const k = c.category || 'tools';
      catCounts.set(k, (catCounts.get(k) || 0) + 1);
    }

    const filterBarHtml = `
      <div class="store-toolbar">
        <div class="store-search-wrap">
          <input
            id="storeSearchInput"
            class="store-search-input"
            placeholder="搜索插件名称、简介、平台或权限…"
            value="${escapeHtml(state.storeSearchQuery || '')}"
            oninput="updateStoreSearch(this.value)"
          />
        </div>
        <div class="filter-row" style="margin:0;">
          ${STORE_CATEGORIES.map((cat) => {
            const cnt = cat.id === 'ALL' ? catalog.length : catCounts.get(cat.id) || 0;
            return `<button class="chip ${state.storeCategoryFilter === cat.id ? 'active' : ''}" onclick="setStoreCategory('${cat.id}')">${cat.label}${catalog.length ? ` (${cnt})` : ''}</button>`;
          }).join('')}
        </div>
      </div>
    `;

    body.innerHTML = `
      ${tabsHtml}
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;font-size:var(--fs-xs);color:var(--text-secondary);">
        <span>当前已启用 ${state.pluginRegistries.filter((r) => r.enabled).length} 个插件源 · 官方包自动通过内置 <strong>Ed25519 公钥</strong> 验证完整性。</span>
        <button class="btn btn-xs" onclick="state.showRegistryEditor=!state.showRegistryEditor;renderPluginModal()"><svg class="i"><use href="#i-settings"/></svg>管理插件源</button>
      </div>
      ${regHtml}
      ${trustHtml}
      ${errHtml}
      ${filterBarHtml}
      <div id="storeCatalogList" style="display:flex;flex-direction:column;gap:8px;">${buildStoreCatalogCardsHtml()}</div>
    `;
    return;
  }

  if (tab === 'install') {
    const busyZip = state.installingPluginKey === '__zip__';
    const busyUrl = state.installingPluginKey === '__url__';
    body.innerHTML = `
      ${tabsHtml}
      ${trustHtml}
      <div class="plugin-install-box" style="margin-bottom:10px;">
        <div style="font-weight:600;font-size:12.6px;"><svg class="i"><use href="#i-download"/></svg>方式 1：本地 .zip 插件包安全预检与热安装</div>
        <div style="font-size:var(--fs-xs);color:var(--text-secondary);line-height:1.5;">
          选择 <code>.zip</code> 后会先<strong>静态读取 manifest 与权限清单</strong>（不执行任何代码），经您确认后解压至 <code>data/plugins/</code> 立即生效；覆盖升级自动保留 <code>settings.json</code> 与 <code>workspace/</code>。
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input id="plgZipFile" type="file" accept=".zip" style="font-size:12px;flex:1;" />
          <button class="btn btn-primary btn-sm" ${busyZip ? 'disabled' : ''} onclick="inspectAndPromptLocalZip()">
            ${busyZip ? '<span class="spinner spinner-sm"></span> 检测中...' : '<svg class="i"><use href="#i-shield"/></svg>安全预检并安装'}
          </button>
        </div>
      </div>

      <div class="plugin-install-box">
        <div style="font-weight:600;font-size:12.6px;"><svg class="i"><use href="#i-globe"/></svg>方式 2：通过 HTTPS 链接在线安装</div>
        <div class="form-field">
          <label>插件 .zip 下载地址（https://）</label>
          <input id="plgInstallUrl" placeholder="https://github.com/.../releases/download/.../plugin-1.1.0.zip" />
        </div>
        <div class="form-grid">
          <div class="form-field">
            <label>期望 SHA-256 校验值（选填）</label>
            <input id="plgInstallSha" placeholder="64 位十六进制 SHA-256" />
          </div>
          <div class="form-field">
            <label>官方 Ed25519 签名（选填，用于强验签）</label>
            <input id="plgInstallSig" placeholder="Base64 签名字符串" />
          </div>
        </div>
        <div style="display:flex;justify-content:flex-end;">
          <button class="btn btn-primary btn-sm" ${busyUrl ? 'disabled' : ''} onclick="promptInstallPluginFromUrl()">
            ${busyUrl ? '<span class="spinner spinner-sm"></span> 下载并安装中...' : '<svg class="i"><use href="#i-download"/></svg>下载并热安装'}
          </button>
        </div>
      </div>
    `;
    return;
  }

  // Default tab: Installed plugins
  const filterApps = [
    { id: 'ALL', label: '全部' },
    { id: 'global', label: '通用' },
    ...state.apps.map((a) => ({ id: a.target_app, label: a.name })),
  ];
  const filtered = state.plugins.filter(
    (p) => state.pluginFilter === 'ALL' || p.target_app === state.pluginFilter
  );
  body.innerHTML = `
    ${tabsHtml}
    ${trustHtml}
    <div class="plugin-list-head">
      <div class="filter-row">
        ${filterApps
          .map(
            (f) =>
              `<button class="chip ${state.pluginFilter === f.id ? 'active' : ''}" onclick="state.pluginFilter='${escapeHtml(f.id)}';renderPluginModal()">${escapeHtml(f.label)}</button>`
          )
          .join('')}
      </div>
      <div class="plugin-perm-mode">
        <span class="plugin-perm-mode-label" title="插件只能使用清单 permissions 中声明的能力。仅记录：越权调用照常执行并在卡片上提示；拦截：直接拒绝。">越权调用</span>
        <div class="seg-ctrl">
          <button type="button" class="${state.pluginPermissionMode !== 'enforce' ? 'active' : ''}" onclick="setPluginPermissionMode('warn')">仅记录</button>
          <button type="button" class="${state.pluginPermissionMode === 'enforce' ? 'active' : ''}" onclick="setPluginPermissionMode('enforce')">拦截</button>
        </div>
      </div>
    </div>
    ${filtered
      .map((p) => {
        const upd = updatesById.get(p.id);
        const busy = state.installingPluginKey === p.id;
        return `
        <div class="plugin-row">
          <div>
            <div style="font-weight:600;display:flex;align-items:center;gap:6px;margin-bottom:4px;flex-wrap:wrap;">
              ${p.icon_url ? window.prismPluginIconHtml(p.icon_url, '', 'plugin-ico plugin-ico-lg') : ''}
              <span>${escapeHtml(p.name)}</span>
              ${p.kind === 'app' ? '<span class="meta-tag ok">应用提供者</span>' : '<span class="meta-tag">功能扩展</span>'}
              ${p.source === 'builtin' ? '<span class="meta-tag">内置</span>' : p.signature_verified ? '<span class="meta-tag sig-ok"><svg class="i"><use href="#i-shield"/></svg>官方签名</span>' : '<span class="meta-tag">用户安装</span>'}
              ${p.is_private ? '<span class="meta-tag" style="color:var(--amber);"><svg class="i"><use href="#i-lock"/></svg>私有</span>' : ''}
              ${appPill(p.target_app)}
              <span class="meta-tag">v${escapeHtml(p.version)}</span>
            </div>
            <div style="font-size:var(--fs-xs);color:var(--text-secondary);line-height:1.48;">${escapeHtml(p.description)}</div>
            ${p.load_error ? `<div style="margin-top:5px;font-size:var(--fs-xs);color:var(--red);font-family:var(--font-mono);">⚠ 加载失败：${escapeHtml(p.load_error)}</div>` : ''}
            <div style="margin-top:5px;display:flex;gap:5px;flex-wrap:wrap;align-items:center;">
              ${p.home_url ? `<span class="meta-tag">${escapeHtml(p.home_url)}</span>` : ''}
              ${(p.cookie_domains || []).length ? `<span class="meta-tag">cookie: ${escapeHtml(p.cookie_domains.join(', '))}</span>` : ''}
              ${pluginPermissionTagsHtml(p.permissions)}
              ${(p.legacy_setting_keys || []).map((k) => `<span class="meta-tag" title="迁移期只读访问旧版全局设置键 ${escapeHtml(k)}">旧设置: ${escapeHtml(k)}</span>`).join('')}
              ${pluginAuditTagsHtml(p)}
              ${upd ? `<button class="btn btn-xs btn-primary" ${busy ? 'disabled' : ''} onclick="requestInstallCatalogPlugin('${escapeHtml(p.id)}')">${busy ? '更新中...' : `<svg class="i"><use href="#i-download"/></svg>在线更新到 v${escapeHtml(upd.version)}`}</button>` : ''}
              ${p.enabled && p.loaded && p.ui_entry ? `<button class="btn btn-xs btn-primary" onclick="closeModal('pluginModal').then(()=>openPluginWorkbench('${escapeHtml(p.id)}'))"><svg class="i"><use href="#i-play"/></svg>打开工作台</button>` : ''}
              <button class="btn btn-xs" onclick="openPluginDetail('${escapeHtml(p.id)}', 'installed')"><svg class="i"><use href="#i-info"/></svg>详情</button>
              ${p.can_uninstall ? `<button class="btn btn-xs btn-danger" onclick="uninstallUserPlugin('${escapeHtml(p.id)}', '${escapeHtml(p.name)}')"><svg class="i"><use href="#i-trash"/></svg>卸载</button>` : ''}
            </div>
          </div>
          <div class="switch ${p.enabled ? 'on' : ''}" onclick="togglePlugin('${escapeHtml(p.id)}', ${!p.enabled})"></div>
        </div>
      `;
      })
      .join('')}
    <div class="notice-bar">
      <strong>开放插件与安全隔离契约</strong>：内置基础插件位于 <code>plugins/</code>，市场/用户安装插件位于 <code>data/plugins/</code>（主程序升级 100% 保留）。所有插件 DPAPI 密钥严格按 <code>plugin:&lt;id&gt;:*</code> 命名空间隔离，官方商店包支持 Ed25519 数字签名校验。
    </div>
  `;
}

async function checkPluginStoreUpdates(silent = false) {
  if (state.checkingPluginUpdates) return;
  state.checkingPluginUpdates = true;
  if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
  try {
    const res = await api('POST', '/api/plugins/check-updates', { timeout: 12 });
    state.pluginCatalog = res;
    renderHeaderStatus();
    const updCnt = (res.updates_available || []).length;
    const catCnt = (res.catalog || []).length;
    if (!silent) {
      if (updCnt > 0) {
        toast(`🎉 发现 ${updCnt} 个插件有新版本可在线更新！`);
      } else if (catCnt > 0) {
        toast(`✓ 插件目录已刷新（共 ${catCnt} 个插件，已安装插件均为最新）`);
      } else if ((res.errors || []).length > 0) {
        toast(`⚠ 插件源拉取失败：${res.errors[0].error}`);
      } else {
        toast('当前未从已配置插件源获取到可用插件');
      }
    } else if (updCnt > 0) {
      const names = (res.updates_available || []).map((u) => `${u.name} v${u.version}`).join('、');
      addLog('ok', `发现 ${updCnt} 个插件可在线更新：${names}`);
    }
  } catch (err) {
    if (!silent) toast(`检查插件市场失败: ${err.message}`);
  } finally {
    state.checkingPluginUpdates = false;
    renderHeaderStatus();
    if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
  }
}

function requestInstallCatalogPlugin(pluginId) {
  if (state.installingPluginKey) return; // an install is already running (double click)
  const item = (state.pluginCatalog?.catalog || []).find((c) => c.id === pluginId);
  if (!item || !item.download_url) {
    toast('未找到该插件的下载地址，请重新刷新市场');
    return;
  }
  if (item.compatible === false) {
    toast(`需要 PrismDock ≥ v${item.min_prismdock_version || '?'}，请先升级主程序`, true);
    return;
  }
  // An update that adds permissions or changes the Cookie scope always goes through the
  // confirmation (even when signed), showing what changes
  const inst = state.plugins.find((p) => p.id === pluginId) || null;
  const permDiff = pluginUpdatePermissionDiff(item, inst);
  const needsPermConfirm = Boolean(permDiff && permDiff.changed);
  if (item.signature_verified && !needsPermConfirm) {
    installCatalogPlugin(pluginId);
    return;
  }
  state.pendingPluginTrust = {
    permDiff: needsPermConfirm ? permDiff : null,
    mode: 'catalog',
    id: item.id,
    name: item.name,
    version: item.version,
    description: item.summary,
    permissions: item.permissions || [],
    cookie_domains: item.cookie_domains || [],
    sha256: item.sha256 || '',
    signature_verified: Boolean(item.signature_verified),
    compatible: item.compatible !== false,
    min_prismdock_version: item.min_prismdock_version || '',
    sourceLabel: item.registry_name || '第三方插件源',
    busyKey: item.id,
  };
  // The trust prompt lives in the store tab; bring it to the front when asked from the detail drawer
  closeModal('pluginDetailModal');
  state.pluginModalTab = 'store';
  if (!document.getElementById('pluginModal')?.classList.contains('open')) openModal('pluginModal');
  renderPluginModal();
}

async function installCatalogPlugin(pluginId) {
  if (state.installingPluginKey) return;
  const item = (state.pluginCatalog?.catalog || []).find((c) => c.id === pluginId);
  if (!item || !item.download_url) {
    toast('未找到该插件的下载地址，请重新刷新市场');
    return;
  }
  if (item.compatible === false) return;
  state.installingPluginKey = pluginId;
  renderPluginModal();
  // The drawer's install button turns into "安装中" right away (no second POST from a re-click)
  if (document.getElementById('pluginDetailModal')?.classList.contains('open')) renderPluginDetail();
  try {
    const res = await api('POST', '/api/plugins/install', {
      url: item.download_url,
      sha256: item.sha256 || '',
      signature_ed25519: item.signature_ed25519 || '',
      registry_id: item.registry_id || '',
    });
    state.pendingPluginTrust = null;
    const verb = res.upgraded ? '在线升级' : '安装';
    const sigMsg = res.signature_verified ? '（Ed25519 验签通过）' : '';
    toast(`✅ 已完成${verb}：${res.plugin.name} v${res.plugin.version}${sigMsg}`);
    await refreshBootstrap(true);
    await checkPluginStoreUpdates(true);
  } catch (err) {
    toast(`安装失败: ${err.message}`);
  } finally {
    state.installingPluginKey = '';
    if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
    if (document.getElementById('pluginDetailModal')?.classList.contains('open')) renderPluginDetail();
  }
}

async function inspectAndPromptLocalZip() {
  const inp = document.getElementById('plgZipFile');
  const file = inp?.files?.[0];
  if (!file) {
    toast('请先选择一个 .zip 插件包');
    return;
  }
  state.installingPluginKey = '__zip__';
  renderPluginModal();
  try {
    const b64 = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('读取本地文件失败'));
      reader.readAsDataURL(file);
    });
    const info = await api('POST', '/api/plugins/inspect', { zip_base64: b64 });
    state.pendingPluginTrust = {
      mode: 'zip',
      id: info.id,
      name: info.name,
      version: info.version,
      description: info.description,
      permissions: info.permissions || [],
      cookie_domains: info.cookie_domains || [],
      sha256: info.sha256 || '',
      signature_verified: Boolean(info.signature_verified),
      compatible: info.compatible !== false,
      min_prismdock_version: info.min_prismdock_version || '',
      sourceLabel: `本地文件: ${file.name}`,
      zip_base64: b64,
      filename: file.name,
      busyKey: '__zip__',
    };
  } catch (err) {
    toast(`预检失败: ${err.message}`);
  } finally {
    state.installingPluginKey = '';
    if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
  }
}

function promptInstallPluginFromUrl() {
  const url = (document.getElementById('plgInstallUrl')?.value || '').trim();
  const sha = (document.getElementById('plgInstallSha')?.value || '').trim();
  const sig = (document.getElementById('plgInstallSig')?.value || '').trim();
  if (!url) {
    toast('请输入插件包下载地址');
    return;
  }
  state.pendingPluginTrust = {
    mode: 'url',
    id: '',
    name: '远程 HTTPS 插件包',
    version: '',
    description: `将从 ${url} 下载插件包并在本地加载。`,
    permissions: [],
    sha256: sha,
    signature_ed25519: sig,
    signature_verified: false,
    compatible: true,
    sourceLabel: url,
    url,
    busyKey: '__url__',
  };
  renderPluginModal();
}

async function confirmPendingPluginInstall() {
  const t = state.pendingPluginTrust;
  if (!t || state.installingPluginKey || t.compatible === false) return;
  if (t.mode === 'catalog') {
    await installCatalogPlugin(t.id);
    return;
  }
  if (t.mode === 'zip') {
    state.installingPluginKey = '__zip__';
    renderPluginModal();
    try {
      const res = await api('POST', '/api/plugins/install', {
        zip_base64: t.zip_base64,
        filename: t.filename || 'upload.zip',
        sha256: t.sha256 || '',
      });
      state.pendingPluginTrust = null;
      const verb = res.upgraded ? '热升级' : '热安装';
      toast(`✅ ${verb}成功：${res.plugin.name} v${res.plugin.version}`);
      state.pluginModalTab = 'installed';
      await refreshBootstrap(true);
      renderPluginModal();
    } catch (err) {
      toast(`安装失败: ${err.message}`);
    } finally {
      state.installingPluginKey = '';
      if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
    }
    return;
  }
  if (t.mode === 'url') {
    state.installingPluginKey = '__url__';
    renderPluginModal();
    try {
      const res = await api('POST', '/api/plugins/install', {
        url: t.url,
        sha256: t.sha256 || '',
        signature_ed25519: t.signature_ed25519 || '',
      });
      state.pendingPluginTrust = null;
      const verb = res.upgraded ? '热升级' : '热安装';
      toast(`✅ ${verb}成功：${res.plugin.name} v${res.plugin.version}`);
      state.pluginModalTab = 'installed';
      await refreshBootstrap(true);
      renderPluginModal();
    } catch (err) {
      toast(`安装失败: ${err.message}`);
    } finally {
      state.installingPluginKey = '';
      if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
    }
  }
}

async function uninstallUserPlugin(pluginId, name) {
  if (!confirm(`确定卸载插件「${name}」？（已绑定的身份档案与 Cookie 数据不会丢失，重新安装插件即可恢复）`)) return;
  try {
    await api('DELETE', `/api/plugins/${encodeURIComponent(pluginId)}`);
    toast(`🗑 已卸载插件：${name}`);
    await refreshBootstrap(true);
    if (state.pluginCatalog) {
      await checkPluginStoreUpdates(true);
    }
    renderPluginModal();
  } catch (err) {
    toast(`卸载失败: ${err.message}`);
  }
}

async function addPluginRegistry() {
  const name = (document.getElementById('regAddName')?.value || '').trim();
  const url = (document.getElementById('regAddUrl')?.value || '').trim();
  const authHeader = (document.getElementById('regAddAuth')?.value || '').trim();
  if (!url) {
    toast('请输入 registry.json 地址');
    return;
  }
  const next = [
    ...state.pluginRegistries,
    { id: `reg_${Date.now()}`, name: name || '自定义插件源', url, enabled: true, auth_header: authHeader },
  ];
  try {
    const res = await api('PUT', '/api/plugins/registries', { registries: next });
    state.pluginRegistries = res.registries || [];
    toast('✅ 插件源已添加');
    renderPluginModal();
    await checkPluginStoreUpdates(false);
  } catch (err) {
    toast(`添加失败: ${err.message}`);
  }
}

async function togglePluginRegistry(idx) {
  const next = state.pluginRegistries.map((r, i) => (i === idx ? { ...r, enabled: !r.enabled } : r));
  try {
    const res = await api('PUT', '/api/plugins/registries', { registries: next });
    state.pluginRegistries = res.registries || [];
    renderPluginModal();
  } catch (err) {
    toast(`更新失败: ${err.message}`);
  }
}

async function removePluginRegistry(idx) {
  const next = state.pluginRegistries.filter((_, i) => i !== idx);
  try {
    const res = await api('PUT', '/api/plugins/registries', { registries: next });
    state.pluginRegistries = res.registries || [];
    toast('🗑 已移除插件源');
    renderPluginModal();
  } catch (err) {
    toast(`移除失败: ${err.message}`);
  }
}

let activeWorkbenchPluginId = null;

async function openPluginWorkbench(pluginId, extraParams = {}) {
  const p = state.plugins.find((x) => x.id === pluginId);
  if (!p || !p.enabled || !p.ui_entry) {
    toast('该插件未启用或未声明工作台界面');
    return;
  }
  activeWorkbenchPluginId = pluginId;
  const titleEl = document.getElementById('pluginWorkbenchTitle');
  if (titleEl) {
    titleEl.innerHTML = `${window.prismPluginIconHtml(p.icon_url, p.ui_icon || '🧩')}<span>${escapeHtml(p.ui_label || p.name)} · v${escapeHtml(p.version)}</span>`;
  }
  const eff = state.themePref === 'system' ? (systemMedia.matches ? 'dark' : 'light') : state.themePref;
  const frame = document.getElementById('pluginWorkbenchFrame');
  if (frame) {
    const rel = String(p.ui_entry).replace(/^\/+/, '');
    const qs = new URLSearchParams({
      theme: eff,
      profile: state.selectedProfileId || '',
      ts: String(Date.now()),
    });
    if (extraParams && typeof extraParams === 'object') {
      for (const [k, v] of Object.entries(extraParams)) {
        if (v !== undefined && v !== null && String(v) !== '') {
          qs.set(k, String(v));
        }
      }
    }
    frame.src = `/plugin-ui/${encodeURIComponent(pluginId)}/${rel}?${qs.toString()}`;
  }
  await openModal('pluginWorkbenchModal');
}

function reloadPluginWorkbench() {
  if (activeWorkbenchPluginId) {
    openPluginWorkbench(activeWorkbenchPluginId);
  }
}

window.openPluginWorkbenchFromHost = async (pluginId, params = {}) => {
  state.restoreEmbeddedAfterModal = true;
  await openPluginWorkbench(pluginId, params || {});
};

const filterChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('prismdock_filter') : null;
if (filterChannel) {
  filterChannel.onmessage = (ev) => {
    const msg = ev.data;
    if (!msg || msg.type !== 'prismdock-set-filter') return;
    if (typeof msg.appFilter === 'string') state.appFilter = msg.appFilter;
    if (typeof msg.tagFilter === 'string') state.tagFilter = msg.tagFilter;
    if (typeof msg.query === 'string') {
      const inp = document.getElementById('searchInput');
      if (inp) inp.value = msg.query;
    }
    renderAll();
  };
}

window.addEventListener('message', async (ev) => {
  const msg = ev.data;
  if (!msg || typeof msg !== 'object') return;
  if (msg.type === 'prismdock-open-profile' && msg.profile_id) {
    await closeModal('pluginWorkbenchModal');
    const prof = state.profiles.find((p) => p.id === msg.profile_id);
    if (prof) {
      state.selectedProfileId = prof.id;
      if (prof.engine_id === 'webview2-embedded' && state.embedded.supported) {
        await openEmbeddedProfile(prof.id);
      } else {
        await selectProfile(prof.id);
      }
    }
  } else if (msg.type === 'prismdock-open-workbench' && msg.plugin_id) {
    await openPluginWorkbench(msg.plugin_id, msg.params || {});
  } else if (msg.type === 'prismdock-toast' && (msg.text || msg.message)) {
    toast(String(msg.text || msg.message));
  } else if (msg.type === 'prismdock-set-filter') {
    if (typeof msg.appFilter === 'string') {
      state.appFilter = msg.appFilter;
    }
    if (typeof msg.tagFilter === 'string') {
      state.tagFilter = msg.tagFilter;
    }
    if (typeof msg.query === 'string') {
      const inp = document.getElementById('searchInput');
      if (inp) inp.value = msg.query;
    }
    state.selectedProfileId = null;
    renderAll();
  } else if (msg.type === 'prismdock-refresh-panels') {
    if (msg.refresh_bootstrap) {
      await refreshBootstrap(true);
    } else {
      await refreshPanels();
      renderPluginDrawer(true);
    }
  } else if (msg.type === 'prismdock-close-modal') {
    const topId = typeof getTopOpenModalId === 'function' ? getTopOpenModalId() : 'pluginWorkbenchModal';
    if (topId) await closeModal(topId);
  } else if (msg.type === 'prismdock-drawer-resize' && msg.plugin_id && msg.height) {
    const body = document.getElementById('pluginDrawerBody');
    if (body && window.PrismDrawerHost) {
      window.PrismDrawerHost.handleResize(body, msg.plugin_id, msg.height);
    }
  }
});

async function togglePlugin(pluginId, enabled) {
  try {
    await api('POST', `/api/plugins/${encodeURIComponent(pluginId)}/toggle`, { enabled });
    addLog(enabled ? 'ok' : 'warn', `Plugin ${pluginId} → ${enabled ? 'ENABLED' : 'DISABLED'}`);
    await refreshBootstrap(true);
    renderPluginModal();
  } catch (err) {
    toast(`切换插件失败: ${err.message}`);
  }
}
