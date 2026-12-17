/* PrismDock Plugin Center, Online Store, Hot Installer & Workbench Bridge */

// ---------------- Plugin Center Modal ----------------

function openPluginCenterSmart() {
  const updCnt = (state.pluginCatalog?.updates_available || []).length;
  if (updCnt > 0) {
    state.pluginModalTab = 'installed';
  }
  openModal('pluginModal');
}

function openPluginCenterToUpdates() {
  state.pluginModalTab = 'installed';
  openModal('pluginModal');
}

function openPluginCenterToStore() {
  state.pluginModalTab = 'store';
  openModal('pluginModal');
  if (!state.pluginCatalog && !state.checkingPluginUpdates) {
    checkPluginStoreUpdates(true);
  }
}

function setPluginModalTab(tab) {
  state.pluginModalTab = tab || 'installed';
  renderPluginModal();
  if (tab === 'store' && !state.pluginCatalog && !state.checkingPluginUpdates) {
    checkPluginStoreUpdates(true);
  }
}

function renderPluginModal() {
  const body = document.getElementById('pluginModalBody');
  const tab = state.pluginModalTab || 'installed';
  const updatesList = state.pluginCatalog?.updates_available || [];
  const updatesById = new Map(updatesList.map((u) => [u.id, u]));

  const tabsHtml = `
    <div class="plugin-modal-tabs">
      <button class="plugin-modal-tab ${tab === 'installed' ? 'active' : ''}" onclick="setPluginModalTab('installed')">
        📦 已安装 (${state.plugins.length})
        ${updatesList.length ? `<span class="meta-tag ok" style="margin-left:4px;">⬆ ${updatesList.length} 可更新</span>` : ''}
      </button>
      <button class="plugin-modal-tab ${tab === 'store' ? 'active' : ''}" onclick="setPluginModalTab('store')">
        🛒 在线市场与更新
      </button>
      <button class="plugin-modal-tab ${tab === 'install' ? 'active' : ''}" onclick="setPluginModalTab('install')">
        📥 本地 ZIP / URL 安装
      </button>
      <div style="margin-left:auto;">
        <button class="btn btn-xs" onclick="checkPluginStoreUpdates(false)" ${state.checkingPluginUpdates ? 'disabled' : ''}>
          ${state.checkingPluginUpdates ? '<span class="spinner spinner-sm"></span> 检查中...' : '🔄 检查市场与更新'}
        </button>
      </div>
    </div>
  `;

  if (tab === 'store') {
    const catalog = state.pluginCatalog?.catalog || [];
    const errors = state.pluginCatalog?.errors || [];
    const regHtml = state.showRegistryEditor
      ? `
        <div class="plugin-install-box" style="margin-bottom:10px;">
          <div style="font-weight:600;font-size:12.4px;">⚙ 已配置的插件市场 / 更新源（公开源 & 私有源）</div>
          ${
            state.pluginRegistries.length
              ? state.pluginRegistries
                  .map(
                    (r, i) => `
                  <div class="registry-row">
                    <div style="min-width:0;flex:1;">
                      <div style="font-weight:600;">${escapeHtml(r.name)} ${r.auth_header ? '<span class="meta-tag">🔒 Token</span>' : ''}</div>
                      <div style="font-family:var(--font-mono);font-size:10.6px;color:var(--text-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(r.url)}">${escapeHtml(r.url)}</div>
                    </div>
                    <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
                      <button class="btn btn-xs" onclick="togglePluginRegistry(${i})">${r.enabled ? '已启用' : '已停用'}</button>
                      <button class="btn btn-xs btn-danger" onclick="removePluginRegistry(${i})">移除</button>
                    </div>
                  </div>
                `
                  )
                  .join('')
              : '<div style="font-size:11.5px;color:var(--text-muted);">暂未配置在线插件源。</div>'
          }
          <div class="form-grid">
            <div class="form-field">
              <label>源名称</label>
              <input id="regAddName" placeholder="例如：团队私有插件源" />
            </div>
            <div class="form-field">
              <label>registry.json 地址（https://）</label>
              <input id="regAddUrl" placeholder="https://example.com/registry.json" />
            </div>
          </div>
          <div class="form-field">
            <label>Authorization 请求头（可选，用于私有源鉴权，如 Bearer xxx）</label>
            <input id="regAddAuth" type="password" placeholder="公开源留空即可" />
          </div>
          <div style="display:flex;justify-content:flex-end;gap:6px;">
            <button class="btn btn-xs" onclick="state.showRegistryEditor=false;renderPluginModal()">收起</button>
            <button class="btn btn-xs btn-primary" onclick="addPluginRegistry()">➕ 添加插件源</button>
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

    const catalogHtml = state.checkingPluginUpdates
      ? `<div class="probe-banner"><span class="spinner"></span><span>正在通过全局网络通道拉取在线插件目录与更新信息...</span></div>`
      : catalog.length
        ? catalog
            .map((c) => {
              const busy = state.installingPluginKey === c.id;
              let actionBtn = '';
              if (!c.compatible) {
                actionBtn = `<span class="meta-tag err">需 PrismDock ≥ v${escapeHtml(c.min_prismdock_version)}</span>`;
              } else if (c.has_update) {
                actionBtn = `<button class="btn btn-sm btn-primary" ${busy ? 'disabled' : ''} onclick="installCatalogPlugin('${escapeHtml(c.id)}')">${busy ? '<span class="spinner spinner-sm"></span> 更新中...' : `⬆ 更新到 v${escapeHtml(c.version)}`}</button>`;
              } else if (c.installed) {
                actionBtn = `<span class="meta-tag ok">✓ 已安装最新 (v${escapeHtml(c.installed_version)})</span>`;
              } else {
                actionBtn = `<button class="btn btn-sm btn-primary" ${busy ? 'disabled' : ''} onclick="installCatalogPlugin('${escapeHtml(c.id)}')">${busy ? '<span class="spinner spinner-sm"></span> 安装中...' : '⬇ 一键安装'}</button>`;
              }
              return `
                <div class="plugin-row">
                  <div>
                    <div style="font-weight:600;display:flex;align-items:center;gap:6px;margin-bottom:4px;flex-wrap:wrap;">
                      <span>${escapeHtml(c.name)}</span>
                      ${c.kind === 'app' ? '<span class="meta-tag ok">应用提供者</span>' : '<span class="meta-tag">功能扩展</span>'}
                      ${c.verified ? '<span class="meta-tag ok">✓ 官方认证</span>' : ''}
                      <span class="meta-tag">v${escapeHtml(c.version)}</span>
                      <span class="meta-tag">${escapeHtml(c.registry_name || '')}</span>
                    </div>
                    <div style="font-size:11.6px;color:var(--text-secondary);line-height:1.48;">${escapeHtml(c.summary)}</div>
                    <div style="margin-top:5px;display:flex;gap:5px;flex-wrap:wrap;">
                      ${(c.permissions || []).map((pm) => `<span class="meta-tag">权限: ${escapeHtml(pm)}</span>`).join('')}
                      ${c.size_bytes ? `<span class="meta-tag">${(c.size_bytes / 1024).toFixed(1)} KB</span>` : ''}
                    </div>
                  </div>
                  <div style="flex-shrink:0;">${actionBtn}</div>
                </div>
              `;
            })
            .join('')
        : `<div class="notice-bar">点击右上角「🔄 检查市场与更新」拉取官方/自定义插件源目录；也可切换到「📥 本地 ZIP / URL 安装」直接导入离线插件包。</div>`;

    body.innerHTML = `
      ${tabsHtml}
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;font-size:11.5px;color:var(--text-secondary);">
        <span>当前已配置 ${state.pluginRegistries.filter((r) => r.enabled).length} 个启用中的插件源（复用系统设置中的下载网络通道）。</span>
        <button class="btn btn-xs" onclick="state.showRegistryEditor=!state.showRegistryEditor;renderPluginModal()">⚙ 管理插件源</button>
      </div>
      ${regHtml}
      ${errHtml}
      ${catalogHtml}
    `;
    return;
  }

  if (tab === 'install') {
    const busyZip = state.installingPluginKey === '__zip__';
    const busyUrl = state.installingPluginKey === '__url__';
    body.innerHTML = `
      ${tabsHtml}
      <div class="plugin-install-box" style="margin-bottom:10px;">
        <div style="font-weight:600;font-size:12.6px;">📦 方式 1：本地 .zip 插件包热安装 / 覆盖升级</div>
        <div style="font-size:11.5px;color:var(--text-secondary);line-height:1.5;">
          支持官方发行包或自研私有插件 <code>.zip</code>。安装至 <code>data/plugins/</code> 后<strong>无需重启立即生效</strong>；覆盖升级时自动保留插件内的 <code>settings.json</code> 与 <code>workspace/</code>。
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input id="plgZipFile" type="file" accept=".zip" style="font-size:12px;flex:1;" />
          <button class="btn btn-primary btn-sm" ${busyZip ? 'disabled' : ''} onclick="installPluginFromZipFile()">
            ${busyZip ? '<span class="spinner spinner-sm"></span> 安装中...' : '⚡ 立即安装 / 升级'}
          </button>
        </div>
      </div>

      <div class="plugin-install-box">
        <div style="font-weight:600;font-size:12.6px;">🌐 方式 2：通过 HTTPS 链接在线安装</div>
        <div class="form-field">
          <label>插件 .zip 下载地址（https://）</label>
          <input id="plgInstallUrl" placeholder="https://github.com/.../releases/download/.../plugin-1.1.0.zip" />
        </div>
        <div class="form-field">
          <label>期望 SHA-256 校验值（选填，留空跳过强校验）</label>
          <input id="plgInstallSha" placeholder="64 位十六进制 SHA-256" />
        </div>
        <div style="display:flex;justify-content:flex-end;">
          <button class="btn btn-primary btn-sm" ${busyUrl ? 'disabled' : ''} onclick="installPluginFromUrlInput()">
            ${busyUrl ? '<span class="spinner spinner-sm"></span> 下载并安装中...' : '⬇ 下载并热安装'}
          </button>
        </div>
      </div>
    `;
    return;
  }

  // Default tab: Installed plugins
  const filterApps = [
    { id: 'ALL', label: '全部' },
    { id: 'global', label: '🌐 通用' },
    ...state.apps.map((a) => ({ id: a.target_app, label: a.name })),
  ];
  const filtered = state.plugins.filter(
    (p) => state.pluginFilter === 'ALL' || p.target_app === state.pluginFilter
  );
  body.innerHTML = `
    ${tabsHtml}
    <div class="filter-row">
      ${filterApps
        .map(
          (f) =>
            `<button class="chip ${state.pluginFilter === f.id ? 'active' : ''}" onclick="state.pluginFilter='${escapeHtml(f.id)}';renderPluginModal()">${escapeHtml(f.label)}</button>`
        )
        .join('')}
    </div>
    ${filtered
      .map((p) => {
        const upd = updatesById.get(p.id);
        const busy = state.installingPluginKey === p.id;
        return `
        <div class="plugin-row">
          <div>
            <div style="font-weight:600;display:flex;align-items:center;gap:6px;margin-bottom:4px;flex-wrap:wrap;">
              <span>${escapeHtml(p.name)}</span>
              ${p.kind === 'app' ? '<span class="meta-tag ok">应用提供者</span>' : '<span class="meta-tag">功能扩展</span>'}
              ${p.source === 'builtin' ? '<span class="meta-tag">内置</span>' : '<span class="meta-tag">用户安装</span>'}
              ${p.is_private ? '<span class="meta-tag" style="color:var(--amber);">🔒 私有</span>' : ''}
              ${appPill(p.target_app)}
              <span class="meta-tag">v${escapeHtml(p.version)}</span>
            </div>
            <div style="font-size:11.6px;color:var(--text-secondary);line-height:1.48;">${escapeHtml(p.description)}</div>
            ${p.load_error ? `<div style="margin-top:5px;font-size:11.3px;color:var(--red);font-family:var(--font-mono);">⚠ 加载失败：${escapeHtml(p.load_error)}</div>` : ''}
            <div style="margin-top:5px;display:flex;gap:5px;flex-wrap:wrap;align-items:center;">
              ${p.home_url ? `<span class="meta-tag">${escapeHtml(p.home_url)}</span>` : ''}
              ${(p.cookie_domains || []).length ? `<span class="meta-tag">cookie: ${escapeHtml(p.cookie_domains.join(', '))}</span>` : ''}
              ${(p.permissions || []).map((pm) => `<span class="meta-tag">权限: ${escapeHtml(pm)}</span>`).join('')}
              ${upd ? `<button class="btn btn-xs btn-primary" ${busy ? 'disabled' : ''} onclick="installCatalogPlugin('${escapeHtml(p.id)}')">${busy ? '更新中...' : `⬆ 在线更新到 v${escapeHtml(upd.version)}`}</button>` : ''}
              ${p.enabled && p.loaded && p.ui_entry ? `<button class="btn btn-xs btn-primary" onclick="closeModal('pluginModal').then(()=>openPluginWorkbench('${escapeHtml(p.id)}'))">🚀 打开工作台</button>` : ''}
              ${p.can_uninstall ? `<button class="btn btn-xs btn-danger" onclick="uninstallUserPlugin('${escapeHtml(p.id)}', '${escapeHtml(p.name)}')">🗑 卸载</button>` : ''}
            </div>
          </div>
          <div class="switch ${p.enabled ? 'on' : ''}" onclick="togglePlugin('${escapeHtml(p.id)}', ${!p.enabled})"></div>
        </div>
      `;
      })
      .join('')}
    <div class="notice-bar">
      📐 <strong>开放插件与安全隔离契约</strong>：内置基础插件位于 <code>plugins/</code>，市场/用户安装插件位于 <code>data/plugins/</code>（主程序升级 100% 保留）。所有插件 DPAPI 密钥严格按 <code>plugin:&lt;id&gt;:*</code> 命名空间隔离。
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

async function installCatalogPlugin(pluginId) {
  const item = (state.pluginCatalog?.catalog || []).find((c) => c.id === pluginId);
  if (!item || !item.download_url) {
    toast('未找到该插件的下载地址，请重新刷新市场');
    return;
  }
  state.installingPluginKey = pluginId;
  renderPluginModal();
  try {
    const res = await api('POST', '/api/plugins/install', {
      url: item.download_url,
      sha256: item.sha256 || '',
      registry_id: item.registry_id || '',
    });
    const verb = res.upgraded ? '在线升级' : '安装';
    toast(`✅ 已完成${verb}：${res.plugin.name} v${res.plugin.version}`);
    await refreshBootstrap(true);
    await checkPluginStoreUpdates(true);
  } catch (err) {
    toast(`安装失败: ${err.message}`);
  } finally {
    state.installingPluginKey = '';
    if (document.getElementById('pluginModal')?.classList.contains('open')) renderPluginModal();
  }
}

async function installPluginFromZipFile() {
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
    const res = await api('POST', '/api/plugins/install', {
      zip_base64: b64,
      filename: file.name,
    });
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

async function installPluginFromUrlInput() {
  const url = (document.getElementById('plgInstallUrl')?.value || '').trim();
  const sha = (document.getElementById('plgInstallSha')?.value || '').trim();
  if (!url) {
    toast('请输入插件包下载地址');
    return;
  }
  state.installingPluginKey = '__url__';
  renderPluginModal();
  try {
    const res = await api('POST', '/api/plugins/install', { url, sha256: sha });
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
    titleEl.textContent = `${p.ui_icon || '🧩'} ${p.ui_label || p.name} · v${p.version}`;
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

