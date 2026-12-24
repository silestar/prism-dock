/* PrismDock Settings, Download Channel, Engine Installer, Online Updater & PIN Lock */

// ---------------- Settings & Maintenance Modal ----------------

function formatBytesMb(b) {
  return `${(Number(b || 0) / (1024 * 1024)).toFixed(1)} MB`;
}

function formatSpeed(bps) {
  const v = Number(bps || 0);
  if (v <= 0) return '';
  if (v >= 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(2)} MB/s`;
  return `${(v / 1024).toFixed(0)} KB/s`;
}

function getActiveDownloadChannelLabel(proxyId = state.updateProxyId) {
  const hasPool = Boolean(state.capabilities?.proxy_pool);
  if (proxyId === 'direct') return '仅直连 GitHub';
  if (proxyId === 'custom') {
    const u = (state.updateCustomProxy || '').trim();
    return u ? `自定义代理 (${u})` : '自定义代理（未填写地址）';
  }
  if (proxyId === 'auto' || !proxyId) {
    return hasPool ? '自动（直连优先，失败走代理池）' : '自动（直连优先）';
  }
  const activeProxyNode = hasPool ? state.relays.nodes.find((n) => n.id === proxyId) : null;
  if (activeProxyNode) return `代理池：${activeProxyNode.name}`;
  return hasPool ? '自动（直连优先，失败走代理池）' : '原代理池节点（未安装插件，回退直连）';
}

function renderDownloadChannelCustomRow() {
  if (state.updateProxyId !== 'custom') return '';
  return `
    <div class="setting-custom-proxy-row">
      <div class="inline-action-row">
        <input
          id="updateCustomProxyInput"
          value="${escapeHtml(state.updateCustomProxy || '')}"
          placeholder="填写下载专用代理，如 http://127.0.0.1:7897 或 socks5://127.0.0.1:7897"
          onkeydown="if(event.key==='Enter') saveSettingsCustomProxy()"
        />
        <button type="button" class="btn btn-sm" id="btnTestUpdateCustomProxy" onclick="testSettingsCustomProxy()">测试连接</button>
        <button type="button" class="btn btn-primary btn-sm" onclick="saveSettingsCustomProxy()">保存地址</button>
      </div>
      <div id="updateCustomProxyTestRes" style="display:none;"></div>
    </div>
  `;
}

async function saveSettingsCustomProxy() {
  const inp = document.getElementById('updateCustomProxyInput');
  const val = (inp?.value || '').trim();
  state.updateCustomProxy = val;
  await updateSettingLive('update_custom_proxy', val);
}

async function testSettingsCustomProxy() {
  const val = (document.getElementById('updateCustomProxyInput')?.value || '').trim();
  const btn = document.getElementById('btnTestUpdateCustomProxy');
  const box = document.getElementById('updateCustomProxyTestRes');
  if (!val) {
    toast('请先填写自定义代理地址');
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner spinner-sm"></span> 测试中...';
  }
  if (box) {
    box.style.display = 'flex';
    box.className = 'proxy-probe-result';
    box.innerHTML = '<span style="display:inline-flex;align-items:center;gap:6px;"><span class="spinner spinner-sm"></span><span>正在探测下载代理出口...</span></span>';
  }
  try {
    const data = await api('POST', '/api/relays/test-url', { custom_proxy: val, timeout: 8 });
    const r = data.result;
    if (r && r.healthy) {
      box.className = 'proxy-probe-result ok';
      box.textContent = `✓ 连接通畅 · ${r.latency_ms}ms · IP: ${r.exit_ip || '-'} · ${r.region || '-'}`;
    } else {
      box.className = 'proxy-probe-result err';
      box.textContent = `✕ 连接失败：${r?.error || '代理不可达'}`;
    }
  } catch (err) {
    if (box) {
      box.className = 'proxy-probe-result err';
      box.textContent = `✕ 测试失败：${err.message}`;
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '测试连接';
    }
  }
}

function setSettingsTab(tab) {
  state.settingsTab = tab || 'general';
  renderSettingsModal();
}

function renderSettingsModal() {
  const body = document.getElementById('settingsModalBody');
  if (!body) return;
  const eng = state.engines.find((e) => (e.engine_id || e.id) === 'fingerprint-chromium') || state.engines[0];
  const embRunning = (state.embedded.running_ids || []).length;
  const bgCount = Math.max(0, embRunning - (state.embedded.active_profile_id ? 1 : 0));
  const pinEnabled = Boolean(state.pinLock?.enabled);
  const tab = state.settingsTab || 'general';

  let pinSubPanel = '';
  if (state.pinFormMode === 'set') {
    pinSubPanel = `
      <div style="padding:12px 14px;background:var(--bg-elevated);border-top:1px solid var(--border);display:flex;flex-direction:column;gap:8px;">
        <div class="form-grid">
          ${
            pinEnabled
              ? `<div class="form-field"><label>当前 PIN 密码</label><input id="pinOld" type="password" inputmode="numeric" maxlength="8" placeholder="输入旧密码" /></div>`
              : ''
          }
          <div class="form-field">
            <label>${pinEnabled ? '新 PIN 密码（4–8 位数字）' : '设置 PIN 密码（4–8 位数字）'}</label>
            <input id="pinNew" type="password" inputmode="numeric" maxlength="8" placeholder="例如 4–8 位数字" />
          </div>
          <div class="form-field">
            <label>确认 PIN 密码</label>
            <input id="pinConfirm" type="password" inputmode="numeric" maxlength="8" placeholder="再次输入确认" />
          </div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;">
          <button class="btn btn-xs" onclick="state.pinFormMode='none';renderSettingsModal()">取消</button>
          <button class="btn btn-primary btn-xs" onclick="submitSetPin()">确认保存 PIN</button>
        </div>
      </div>
    `;
  } else if (state.pinFormMode === 'disable') {
    pinSubPanel = `
      <div style="padding:12px 14px;background:var(--bg-elevated);border-top:1px solid var(--border);display:flex;align-items:flex-end;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <div class="form-field" style="flex:1;min-width:180px;">
          <label>输入当前 PIN 密码以关闭隐私锁</label>
          <input id="pinDisableCur" type="password" inputmode="numeric" maxlength="8" placeholder="输入当前 PIN" />
        </div>
        <div style="display:flex;gap:8px;">
          <button class="btn btn-xs" onclick="state.pinFormMode='none';renderSettingsModal()">取消</button>
          <button class="btn btn-danger btn-xs" onclick="submitDisablePin()">确认关闭</button>
        </div>
      </div>
    `;
  }

  const closeActionDescMap = {
    tray: '点击右上角 × 收进右下角系统托盘并自动休眠后台容器，双击托盘随时恢复，右键托盘可彻底退出。',
    taskbar: '点击右上角 × 最小化到 Windows 任务栏并休眠后台容器，点击任务栏图标一键恢复。',
    exit: '点击右上角 × 直接退出 PrismDock 并安全关闭内置容器与本地服务。',
  };
  const closeDesc = closeActionDescMap[state.closeAction] || closeActionDescMap.tray;

  const u = state.updater || {};
  const isCheckingUpd = state.checkingUpdate || u.state === 'checking';
  const modeLabelMap = {
    installed: '安装版 (Setup)',
    portable: '绿色便携版 (Portable)',
    source: '源码开发版',
  };
  const modeLabel = modeLabelMap[u.install_mode] || '桌面版';

  let updateDetailHtml = '';
  if (u.state === 'error' && u.error) {
    updateDetailHtml = `
      <div class="update-panel-detail">
        <div class="notice-bar err" style="margin:0;">✕ ${escapeHtml(u.error)}</div>
        <div class="setting-desc">提示：若直连 GitHub 超时，可在上方「全局下载网络通道」保持「自动」或指定一条可用代理出口后重试。</div>
      </div>
    `;
  } else if (u.state === 'up_to_date' && u.last_checked_at) {
    updateDetailHtml = `
      <div class="update-panel-detail">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:12px;">
          <span style="color:var(--green);font-weight:600;">✓ ${escapeHtml(u.message || `当前已是最新版本 v${state.version}`)}</span>
          <span style="font-size:var(--fs-xs);color:var(--text-muted);font-family:var(--font-mono);">检查于 ${escapeHtml(formatUtcShort(u.last_checked_at))}</span>
        </div>
      </div>
    `;
  } else if (u.has_update || u.state === 'downloading' || u.state === 'ready' || u.state === 'applying') {
    const kindLabel = u.asset_kind === 'setup' ? '安装引导包 (.exe)' : u.asset_kind === 'portable' ? '绿色便携包 (.zip)' : '更新包';
    const shaBadge =
      u.sha256_verified === true
        ? '<span class="meta-tag ok">SHA-256 已校验</span>'
        : u.sha256
          ? '<span class="meta-tag">下载完成</span>'
          : '';
    const notesBlock = u.release_notes
      ? `<div class="update-notes-box">${escapeHtml(u.release_notes)}</div>`
      : '';

    let progressAndActions = '';
    if (u.state === 'downloading') {
      const pct = Math.max(0, Math.min(100, Number(u.percent || 0)));
      const spd = formatSpeed(u.speed_bps);
      const routeSuffix = u.route_used ? ` (${u.route_used})` : '';
      const statsText = `${formatBytesMb(u.downloaded_bytes)} / ${formatBytesMb(u.total_bytes)} · ${pct.toFixed(1)}%${spd ? ` · ${spd}` : ''}`;
      progressAndActions = `
        <div class="update-progress-track">
          <div id="updProgressFill" class="update-progress-fill" style="width:${pct}%;"></div>
        </div>
        <div class="update-meta-row">
          <span id="updProgressLabel">正在下载 ${escapeHtml(u.asset_name || '')}${escapeHtml(routeSuffix)}</span>
          <span id="updProgressStats">${escapeHtml(statsText)}</span>
        </div>
        <div class="update-actions-row">
          <span style="font-size:var(--fs-xs);color:var(--text-muted);">下载完成后自动校验完整性，不会影响 data/ 目录下的任何账号数据。</span>
          <button id="btnCancelUpdate" class="btn btn-xs btn-danger" onclick="cancelUpdateDownload()">取消下载</button>
        </div>
      `;
    } else if (u.state === 'applying') {
      progressAndActions = `
        <div class="probe-banner" style="margin:0;">
          <span class="spinner"></span>
          <span>${escapeHtml(u.message || '正在应用更新并自动重启 PrismDock...')}</span>
        </div>
      `;
    } else if (u.state === 'ready') {
      progressAndActions = `
        <div style="font-size:var(--fs-xs);color:var(--green);">${escapeHtml(u.message || '更新包已就绪')}</div>
        <div class="update-actions-row">
          <span style="font-size:var(--fs-xs);color:var(--text-muted);font-family:var(--font-mono);">${escapeHtml(u.asset_name || '')} · ${formatBytesMb(u.asset_size)}</span>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button class="btn btn-sm" onclick="openUpdatesFolder()"><svg class="i"><use href="#i-database"/></svg>查看更新包</button>
            ${
              u.install_mode === 'source'
                ? `<button class="btn btn-primary btn-sm" onclick="openReleasePage()"><svg class="i"><use href="#i-arrow"/></svg>前往 GitHub Release</button>`
                : `<button class="btn btn-primary btn-sm" onclick="applyDownloadedUpdate()"><svg class="i"><use href="#i-play"/></svg>重启并安装更新</button>`
            }
          </div>
        </div>
      `;
    } else {
      const hasAsset = Boolean(u.asset_url && u.asset_name);
      const hasSetup = Boolean(u.all_assets?.setup);
      const hasPortable = Boolean(u.all_assets?.portable);
      const altBtn =
        u.install_mode === 'source' && hasSetup && hasPortable
          ? `<button class="btn btn-sm" onclick="startUpdateDownload('setup')"><svg class="i"><use href="#i-download"/></svg>下载安装版 EXE</button>`
          : '';
      progressAndActions = `
        <div class="update-actions-row">
          <span style="font-size:var(--fs-xs);color:var(--text-muted);">
            ${
              hasAsset
                ? `自动匹配 ${kindLabel}：<code>${escapeHtml(u.asset_name)}</code>（${formatBytesMb(u.asset_size)}）`
                : '该 Release 暂未附带 Windows 预编译安装包，请前往 GitHub 页面查看。'
            }
          </span>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            ${altBtn}
            ${
              hasAsset
                ? `<button class="btn btn-primary btn-sm" onclick="startUpdateDownload()"><svg class="i"><use href="#i-download"/></svg>立即下载更新</button>`
                : `<button class="btn btn-primary btn-sm" onclick="openReleasePage()"><svg class="i"><use href="#i-arrow"/></svg>前往 GitHub 下载</button>`
            }
          </div>
        </div>
      `;
    }

    updateDetailHtml = `
      <div class="update-panel-detail">
        <div class="update-panel-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong style="font-size:12.8px;">发现新版本 v${escapeHtml(u.latest_version || '')}</strong>
            <span class="meta-tag ok">${escapeHtml(u.release_name || `v${u.latest_version}`)}</span>
            ${shaBadge}
          </div>
          ${u.published_at ? `<span style="font-size:var(--fs-xs);color:var(--text-muted);font-family:var(--font-mono);">发布于 ${escapeHtml(formatUtcShort(u.published_at))}</span>` : ''}
        </div>
        ${notesBlock}
        ${progressAndActions}
      </div>
    `;
  }

  const hasPool = Boolean(state.capabilities?.proxy_pool);
  const activeChannelLabel = getActiveDownloadChannelLabel(state.updateProxyId);
  const isCustomOrBuiltIn = ['auto', 'direct', 'custom'].includes(state.updateProxyId);
  const hasSavedPoolChoice = hasPool && state.relays.nodes.some((n) => n.id === state.updateProxyId);
  const orphanPoolOpt =
    !isCustomOrBuiltIn && !hasSavedPoolChoice && state.updateProxyId
      ? `<option value="${escapeHtml(state.updateProxyId)}" selected>⚠ 原代理池节点（需安装代理池插件，当前回退直连）</option>`
      : '';

  const updateProxyOptions = [
    `<option value="auto" ${state.updateProxyId === 'auto' ? 'selected' : ''}>${hasPool ? '自动（直连优先，失败自动走代理池）' : '自动（直连优先）'}</option>`,
    `<option value="direct" ${state.updateProxyId === 'direct' ? 'selected' : ''}>仅直连 GitHub</option>`,
    `<option value="custom" ${state.updateProxyId === 'custom' ? 'selected' : ''}>自定义代理地址（手动填写）</option>`,
    orphanPoolOpt,
    ...(hasPool
      ? state.relays.nodes.map(
          (n) =>
            `<option value="${escapeHtml(n.id)}" ${state.updateProxyId === n.id ? 'selected' : ''}>代理池：${escapeHtml(n.name)} (${escapeHtml(n.url)})</option>`
        )
      : []),
  ].join('');

  const categories = [
    { id: 'general', label: '常规', icon: '#i-settings', title: '常规' },
    { id: 'performance', label: '性能与并发', icon: '#i-zap', title: '并发防风控与内存存储' },
    { id: 'window', label: '窗口与内核', icon: '#i-window', title: '窗口托盘与防指纹浏览器内核' },
    { id: 'security', label: '隐私与安全', icon: '#i-lock', title: 'PIN 隐私锁与加密存储' },
    { id: 'network', label: '网络与更新', icon: '#i-download', title: '全局下载通道与在线升级', dot: Boolean(u.has_update) },
    { id: 'about', label: '关于', icon: '#i-info', title: '关于 PrismDock' },
  ];
  const curCat = categories.find((c) => c.id === tab) || categories[0];

  const stepDownSame = Math.max(1, Number(state.sameNetworkMax || 1) - 1);
  const stepUpSame = Math.min(4, Number(state.sameNetworkMax || 1) + 1);
  const stepDownGlobal = Math.max(1, Number(state.maxConcurrent || 2) - 1);
  const stepUpGlobal = Math.min(12, Number(state.maxConcurrent || 2) + 1);

  let mainContentHtml = '';
  if (curCat.id === 'general') {
    mainContentHtml = `
      <div class="settings-group">
        <div class="settings-group-title">外观与交互偏好</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">界面主题</div>
            <div class="setting-desc">跟随 Windows 系统外观，或手动固定浅色 / 深色模式（原生标题栏与内置控件实时联动）。</div>
          </div>
          <div class="setting-ctrl">
            <div class="seg-ctrl">
              <button type="button" class="${state.themePref === 'light' ? 'active' : ''}" onclick="setThemePreference('light');renderSettingsModal()">浅色</button>
              <button type="button" class="${state.themePref === 'dark' ? 'active' : ''}" onclick="setThemePreference('dark');renderSettingsModal()">深色</button>
              <button type="button" class="${state.themePref === 'system' ? 'active' : ''}" onclick="setThemePreference('system');renderSettingsModal()">跟随系统</button>
            </div>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">打开内置浏览器时固定展开右侧插件抽屉</div>
            <div class="setting-desc">开启后，进入内置单窗浏览器时右侧插件抽屉将自动固定展开（随时也可按 Alt+P 切换）。</div>
          </div>
          <div class="setting-ctrl">
            <div class="switch ${state.embeddedDrawerPinned ? 'on' : ''}" onclick="updateSettingLive('embedded_drawer_pinned', ${!state.embeddedDrawerPinned})"></div>
          </div>
        </div>
      </div>

      <div class="settings-group">
        <div class="settings-group-title" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span>整机加密备份与换机恢复（.pdbackup）</span>
          <span class="meta-tag ok">AES-256-GCM 端到端加密</span>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">一键打包或换机还原全部工作台数据</div>
            <div class="setting-desc">使用主密码加密打包身份档案、标签、凭据、已安装插件及 Cookie（自动排除缓存体积与本机 PIN 锁）。</div>
          </div>
          <div class="setting-ctrl">
            <button type="button" class="btn btn-sm" onclick="openBackupFolder()" title="打开 data/backups/">备份目录</button>
            <button type="button" class="btn btn-primary btn-sm" onclick="toggleBackupForm('export')"><svg class="i"><use href="#i-download"/></svg>导出备份</button>
            <button type="button" class="btn btn-sm" onclick="toggleBackupForm('restore')"><svg class="i"><use href="#i-download"/></svg>导入恢复</button>
          </div>
        </div>
        ${renderBackupSubPanel()}
      </div>
    `;
  } else if (curCat.id === 'performance') {
    mainContentHtml = `
      <div class="settings-group">
        <div class="settings-group-title">并发防风控与休眠保活</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">同出口 / 同网络最大并发数</div>
            <div class="setting-desc">共用同一出口 IP（或未绑代理）的账号受此限制，防止同 IP 多开关联风控；不同独立出口互不冲突。</div>
          </div>
          <div class="setting-ctrl">
            <div class="stepper">
              <button type="button" ${state.sameNetworkMax <= 1 ? 'disabled' : ''} onclick="updateSettingLive('same_network_max_concurrent', ${stepDownSame})">−</button>
              <span>${state.sameNetworkMax}</span>
              <button type="button" ${state.sameNetworkMax >= 4 ? 'disabled' : ''} onclick="updateSettingLive('same_network_max_concurrent', ${stepUpSame})">+</button>
            </div>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">全局最大同时活跃会话数</div>
            <div class="setting-desc">所有账号合计的同时运行上限，兼顾多号秒切与本机内存占用（推荐 2–4）。</div>
          </div>
          <div class="setting-ctrl">
            <div class="stepper">
              <button type="button" ${state.maxConcurrent <= 1 ? 'disabled' : ''} onclick="updateSettingLive('max_concurrent', ${stepDownGlobal})">−</button>
              <span>${state.maxConcurrent}</span>
              <button type="button" ${state.maxConcurrent >= 12 ? 'disabled' : ''} onclick="updateSettingLive('max_concurrent', ${stepUpGlobal})">+</button>
            </div>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">后台账号静默休眠（降低风控 &amp; 省内存）</div>
            <div class="setting-desc">切走或返回管理台后，自动调用 WebView2 原生休眠暂停隐藏账号的心跳与定时器；切回时秒级恢复。</div>
          </div>
          <div class="setting-ctrl">
            <div class="switch ${state.bgSuspendEnabled ? 'on' : ''}" onclick="updateSettingLive('bg_suspend_enabled', ${!state.bgSuspendEnabled})"></div>
          </div>
        </div>
      </div>

      <div class="settings-group">
        <div class="settings-group-title">内存与缓存维护</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">立即释放后台内存</div>
            <div class="setting-desc">卸载所有非当前展示的后台内置容器（当前后台常驻 <strong>${bgCount}</strong> 个），登录态完整保留在磁盘。</div>
          </div>
          <div class="setting-ctrl">
            <button type="button" class="btn btn-sm" onclick="releaseBackgroundMemory()" ${bgCount === 0 ? 'disabled' : ''}><svg class="i"><use href="#i-zap"/></svg>释放后台 (${bgCount})</button>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">一键全量安全瘦身缓存</div>
            <div class="setting-desc">清理所有离线身份的可再生缓存（当前可释放约 <strong>${state.totalReclaimableMb} MB</strong>），100% 不碰 Cookie 与登录态。</div>
          </div>
          <div class="setting-ctrl">
            <button type="button" class="btn btn-sm" onclick="pruneAllIdleCaches()"><svg class="i"><use href="#i-trash"/></svg>立即瘦身</button>
          </div>
        </div>
      </div>
    `;
  } else if (curCat.id === 'window') {
    mainContentHtml = `
      <div class="settings-group">
        <div class="settings-group-title">关闭窗口与系统托盘行为</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">点击窗口关闭按钮（×）时</div>
            <div class="setting-desc">${escapeHtml(closeDesc)}</div>
          </div>
          <div class="setting-ctrl">
            <div class="seg-ctrl">
              <button type="button" class="${state.closeAction === 'tray' ? 'active' : ''}" onclick="updateSettingLive('close_action', 'tray')">系统托盘</button>
              <button type="button" class="${state.closeAction === 'taskbar' ? 'active' : ''}" onclick="updateSettingLive('close_action', 'taskbar')">任务栏</button>
              <button type="button" class="${state.closeAction === 'exit' ? 'active' : ''}" onclick="updateSettingLive('close_action', 'exit')">直接退出</button>
            </div>
          </div>
        </div>
      </div>

      <div class="settings-group" id="settingsEngineSection">
        <div class="settings-group-title">独立防指纹浏览器内核</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">
              Chromium 防指纹内核状态
              <span class="meta-tag ${eng?.available ? 'ok' : 'warn'}">${eng?.available ? '已安装' : '未安装'}</span>
              <span class="meta-tag" id="engineChannelBadge" title="复用「网络与更新」中选择的下载通道">${escapeHtml(activeChannelLabel)}</span>
            </div>
            <div class="setting-desc" style="font-family:var(--font-mono);font-size:var(--fs-xs);word-break:break-all;">${escapeHtml(eng?.executable_path || '未检测到 chrome.exe（仅使用内置单窗模式可不安装；如需独立防指纹浏览器可一键在线安装约 120 MB）')}</div>
          </div>
          <div class="setting-ctrl">
            ${
              ['resolving', 'downloading', 'extracting'].includes(state.engineInstaller?.state)
                ? `<button type="button" class="btn btn-sm" disabled><span class="spinner spinner-sm"></span> ${state.engineInstaller.state === 'extracting' ? '解压中...' : '安装中...'}</button>`
                : eng?.available
                  ? `<button type="button" class="btn btn-sm" onclick="promptBindLocalEngine()"><svg class="i"><use href="#i-database"/></svg>更换路径</button>
                     <button type="button" class="btn btn-danger btn-sm" onclick="closeAllSessions()"><svg class="i"><use href="#i-stop"/></svg>关闭全部会话</button>`
                  : `<button type="button" class="btn btn-sm" onclick="promptBindLocalEngine()"><svg class="i"><use href="#i-database"/></svg>绑定已有</button>
                     <button type="button" class="btn btn-primary btn-sm" onclick="startEngineInstall()"><svg class="i"><use href="#i-download"/></svg>一键在线安装</button>`
            }
          </div>
        </div>
        ${renderEngineInstallerDetail()}
      </div>
    `;
  } else if (curCat.id === 'security') {
    mainContentHtml = `
      <div class="settings-group">
        <div class="settings-group-title">工作台访问保护</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">应用隐私锁（PIN 密码） ${pinEnabled ? '<span class="meta-tag ok">已开启</span>' : ''}</div>
            <div class="setting-desc">设置 4–8 位本地数字密码（PBKDF2 加密哈希，零明文），离开电脑时一键锁屏保护多账号工作台。</div>
          </div>
          <div class="setting-ctrl">
            ${
              pinEnabled
                ? `<button type="button" class="btn btn-sm" onclick="lockWorkspaceNow()"><svg class="i"><use href="#i-lock"/></svg>立即锁屏</button>
                   <button type="button" class="btn btn-sm" onclick="state.pinFormMode='set';renderSettingsModal()">修改 PIN</button>
                   <button type="button" class="btn btn-danger btn-sm" onclick="state.pinFormMode='disable';renderSettingsModal()">关闭</button>`
                : `<button type="button" class="btn btn-sm btn-primary" onclick="state.pinFormMode='set';renderSettingsModal()"><svg class="i"><use href="#i-lock"/></svg>设置 PIN</button>`
            }
          </div>
        </div>
        ${pinSubPanel}
      </div>

      <div class="settings-group">
        <div class="settings-group-title">隔离与凭据安全说明</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">Windows DPAPI 硬件绑定密库 + 独立沙箱目录</div>
            <div class="setting-desc">所有身份的 Cookie、LocalStorage、IndexedDB 与自定义密钥严格隔离在各自 data/profiles/&lt;id&gt;/ 目录与 DPAPI 密库中；内置窗口禁止任意外部网页访问宿主本地 API（强制随机 X-Prism-Token 校验）。</div>
          </div>
        </div>
      </div>
    `;
  } else if (curCat.id === 'network') {
    mainContentHtml = `
      <div class="settings-group" id="settingsDownloadNetworkSection">
        <div class="settings-group-title" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span>下载与在线更新网络通道</span>
          <span class="meta-tag">在线更新 · 内核安装 · 扩展下载共用</span>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">全局下载网络通道</div>
            <div class="setting-desc">检查与下载 PrismDock 更新、安装浏览器内核以及拉取在线插件商店统一复用此出口；支持直连或自定义代理${hasPool ? '或代理池节点' : ''}。</div>
          </div>
          <div class="setting-ctrl">
            <select id="updateProxySelect" style="max-width:250px;" onchange="updateSettingLive('update_proxy_id', this.value)">
              ${updateProxyOptions}
            </select>
          </div>
        </div>
        ${renderDownloadChannelCustomRow()}
      </div>

      <div class="settings-group" id="settingsUpdateSection">
        <div class="settings-group-title" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span>在线更新与开源版本</span>
          <span style="display:inline-flex;align-items:center;gap:6px;font-weight:500;">
            <span class="meta-tag">v${escapeHtml(state.version || u.current_version || '1.5.1')}</span>
            <span class="meta-tag">${escapeHtml(modeLabel)}</span>
          </span>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">检查 GitHub 开源仓库新版本</div>
            <div class="setting-desc">开源仓库：<code>github.com/${escapeHtml(u.repo || 'silestar/prism-dock')}</code> · 升级过程自动保留 <code>data/</code> 下所有身份数据。</div>
          </div>
          <div class="setting-ctrl">
            <button type="button" class="btn btn-sm" onclick="openReleasePage()"><svg class="i"><use href="#i-arrow"/></svg>Releases</button>
            <button type="button" class="btn btn-primary btn-sm" ${isCheckingUpd || u.state === 'downloading' || u.state === 'applying' ? 'disabled' : ''} onclick="checkForUpdates(false)">
              ${isCheckingUpd ? '<span class="spinner spinner-sm"></span> 检查中...' : '<svg class="i"><use href="#i-refresh"/></svg>检查更新'}
            </button>
          </div>
        </div>
        ${updateDetailHtml}
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">启动时自动检查新版本</div>
            <div class="setting-desc">应用启动后静默检测 GitHub Releases，若有新版本则在顶栏与设置按钮上显示提醒。</div>
          </div>
          <div class="setting-ctrl">
            <div class="switch ${state.autoCheckUpdate ? 'on' : ''}" onclick="updateSettingLive('auto_check_update', ${!state.autoCheckUpdate})"></div>
          </div>
        </div>
      </div>
    `;
  } else {
    mainContentHtml = `
      <div class="about-hero">
        <div class="brand-icon" style="width:48px;height:48px;border-radius:12px;"><svg class="i lg"><use href="#i-prism"/></svg></div>
        <div style="flex:1;min-width:0;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong style="font-size:var(--fs-lg);">PrismDock</strong>
            <span class="meta-tag ok">v${escapeHtml(state.version || '1.5.1')}</span>
            <span class="meta-tag">${escapeHtml(modeLabel)}</span>
          </div>
          <div style="font-size:var(--fs-sm);color:var(--text-2);margin-top:4px;">
            开源、可插件化扩展的 Windows 混合双引擎多身份容器管理工作台
          </div>
        </div>
        <button type="button" class="btn btn-sm" onclick="openReleasePage()">GitHub 仓库 →</button>
      </div>

      <div class="settings-group">
        <div class="settings-group-title">核心架构与扩展生态</div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">双引擎隔离底座</div>
            <div class="setting-desc">结合内置多容器 Edge WebView2（秒切与静默休眠）与独立 C++ 防指纹 Chromium 引擎，兼顾轻量低内存与硬件级隔离。</div>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <div class="setting-title">开放插件契约（Ed25519 签名市场）</div>
            <div class="setting-desc">支持 App Provider、声明式概览卡片、Rail 导航挂载、独立抽屉面板与在线商店一键热更新。</div>
          </div>
        </div>
      </div>
    `;
  }

  const navHtml = categories
    .map(
      (c) => `
      <button type="button" class="settings-v2-tab ${curCat.id === c.id ? 'active' : ''}" onclick="setSettingsTab('${c.id}')">
        <svg class="i"><use href="${c.icon}"/></svg>
        <span>${c.label}</span>
        ${c.dot ? '<span class="s-dot" title="有可用更新"></span>' : ''}
      </button>
    `
    )
    .join('');

  body.innerHTML = `
    <nav class="settings-v2-nav">
      <div class="settings-v2-brand">
        <span><svg class="i"><use href="#i-settings"/></svg>系统设置</span>
        <span class="ver-pill">v${escapeHtml(state.version || '1.5.1')}</span>
      </div>
      ${navHtml}
    </nav>
    <div class="settings-v2-main">
      <header class="settings-v2-head">
        <h3>${escapeHtml(curCat.title)}</h3>
        <button type="button" class="icon-btn" onclick="closeModal('settingsModal')" title="关闭 (Esc)">
          <svg class="i"><use href="#i-x"/></svg>
        </button>
      </header>
      <div class="settings-v2-scroll">
        ${mainContentHtml}
      </div>
    </div>
  `;
}

function renderEngineInstallerDetail() {
  const ei = state.engineInstaller || {};
  if (ei.state === 'resolving' || ei.state === 'downloading' || ei.state === 'extracting') {
    const pct = Math.max(0, Math.min(100, Number(ei.percent || 0)));
    const spd = formatSpeed(ei.speed_bps);
    const metaRight =
      ei.state === 'extracting'
        ? '正在解压初始化...'
        : ei.total_bytes > 0
          ? `${formatBytesMb(ei.downloaded_bytes)} / ${formatBytesMb(ei.total_bytes)} · ${pct.toFixed(1)}%${spd ? ` · ${spd}` : ''}`
          : `${formatBytesMb(ei.downloaded_bytes)}${spd ? ` · ${spd}` : ''}`;
    const labelText = `${ei.message || `正在安装 fingerprint-chromium ${ei.version || ''}`}${ei.route_used ? ` (${ei.route_used})` : ''}`;
    return `
      <div class="update-panel-detail">
        <div class="update-progress-track">
          <div id="engProgressFill" class="update-progress-fill" style="width:${pct}%;"></div>
        </div>
        <div class="update-meta-row">
          <span id="engProgressLabel">${escapeHtml(labelText)}</span>
          <span id="engProgressStats">${escapeHtml(metaRight)}</span>
        </div>
        <div class="update-actions-row">
          <span style="font-size:var(--fs-xs);color:var(--text-muted);">安装至程序同级 <code>engines/</code> 目录，完成后自动清理压缩包且无需重启 PrismDock。</span>
          ${ei.state !== 'extracting' ? '<button id="btnCancelEngine" class="btn btn-xs btn-danger" onclick="cancelEngineInstall()">取消下载</button>' : ''}
        </div>
      </div>
    `;
  }
  if (ei.state === 'error' && ei.error) {
    return `
      <div class="update-panel-detail">
        <div class="notice-bar err" style="margin:0;">✕ ${escapeHtml(ei.error)}</div>
        <div class="setting-desc">提示：若直连 GitHub 较慢或超时，可在上方「下载与在线更新网络通道」中选择一条可用代理后再点重试。</div>
      </div>
    `;
  }
  return '';
}

function patchUpdaterProgressDom(u) {
  const fill = document.getElementById('updProgressFill');
  const label = document.getElementById('updProgressLabel');
  const stats = document.getElementById('updProgressStats');
  if (!fill || !label || !stats) return false;
  const pct = Math.max(0, Math.min(100, Number(u.percent || 0)));
  const spd = formatSpeed(u.speed_bps);
  const routeSuffix = u.route_used ? ` (${u.route_used})` : '';
  fill.style.width = `${pct}%`;
  label.textContent = `正在下载 ${u.asset_name || ''}${routeSuffix}`;
  stats.textContent = `${formatBytesMb(u.downloaded_bytes)} / ${formatBytesMb(u.total_bytes)} · ${pct.toFixed(1)}%${spd ? ` · ${spd}` : ''}`;
  return true;
}

function patchEngineProgressDom(ei) {
  const fill = document.getElementById('engProgressFill');
  const label = document.getElementById('engProgressLabel');
  const stats = document.getElementById('engProgressStats');
  if (!fill || !label || !stats) return false;
  const pct = Math.max(0, Math.min(100, Number(ei.percent || 0)));
  const spd = formatSpeed(ei.speed_bps);
  const metaRight =
    ei.state === 'extracting'
      ? '正在解压初始化...'
      : ei.total_bytes > 0
        ? `${formatBytesMb(ei.downloaded_bytes)} / ${formatBytesMb(ei.total_bytes)} · ${pct.toFixed(1)}%${spd ? ` · ${spd}` : ''}`
        : `${formatBytesMb(ei.downloaded_bytes)}${spd ? ` · ${spd}` : ''}`;
  fill.style.width = `${pct}%`;
  label.textContent = `${ei.message || `正在安装 fingerprint-chromium ${ei.version || ''}`}${ei.route_used ? ` (${ei.route_used})` : ''}`;
  stats.textContent = metaRight;
  return true;
}

function ensureEngineInstallPolling() {
  if (state.enginePollTimer) return;
  state.enginePollTimer = setInterval(async () => {
    if (state.enginePollInFlight) return;
    state.enginePollInFlight = true;
    try {
      const prevState = state.engineInstaller?.state;
      const st = await api('GET', '/api/engines/install/status');
      if (!state.enginePollTimer) return;
      state.engineInstaller = st;
      const modalOpen = document.getElementById('settingsModal')?.classList.contains('open');
      const inProgress = ['resolving', 'downloading', 'extracting'].includes(st.state);
      if (modalOpen) {
        if (inProgress && st.state === prevState) {
          if (!patchEngineProgressDom(st)) {
            renderSettingsModal();
          }
        } else {
          renderSettingsModal();
        }
      }
      if (!inProgress) {
        clearInterval(state.enginePollTimer);
        state.enginePollTimer = null;
        if (st.state === 'installed') {
          toast(`✅ ${st.message || '独立防指纹浏览器内核安装完成！'}`);
          await refreshBootstrap(true);
          if (document.getElementById('settingsModal')?.classList.contains('open')) {
            renderSettingsModal();
          }
        } else if (st.state === 'error' && st.error) {
          toast(`内核安装失败: ${st.error}`);
        }
      }
    } catch {
      clearInterval(state.enginePollTimer);
      state.enginePollTimer = null;
    } finally {
      state.enginePollInFlight = false;
    }
  }, 500);
}

async function startEngineInstall() {
  try {
    const st = await api('POST', '/api/engines/install', {});
    state.engineInstaller = st;
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      renderSettingsModal();
    }
    ensureEngineInstallPolling();
    toast('⬇ 开始在线下载独立防指纹浏览器内核 (v148.0.7778.215)...');
  } catch (err) {
    toast(`启动安装失败: ${err.message}`);
  }
}

async function cancelEngineInstall() {
  if (state.cancellingEngine) return;
  state.cancellingEngine = true;
  const btn = document.getElementById('btnCancelEngine');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner spinner-sm"></span> 取消中...';
  }
  if (state.enginePollTimer) {
    clearInterval(state.enginePollTimer);
    state.enginePollTimer = null;
  }
  try {
    const st = await api('POST', '/api/engines/install/cancel', {});
    state.engineInstaller = st;
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      renderSettingsModal();
    }
    toast('已取消内核下载');
  } catch (err) {
    toast(`取消失败: ${err.message}`);
  } finally {
    state.cancellingEngine = false;
  }
}

async function promptBindLocalEngine() {
  const path = prompt('请输入本机已有的 chrome.exe 完整路径（或所在文件夹路径）：');
  if (!path || !path.trim()) return;
  try {
    const st = await api('POST', '/api/engines/register-path', { path: path.trim() });
    state.engineInstaller = st;
    toast(`✅ ${st.message || '已绑定本地内核'}`);
    await refreshBootstrap(true);
    renderSettingsModal();
  } catch (err) {
    toast(`绑定失败: ${err.message}`);
  }
}

// ---------------- Online Updater Actions ----------------

function ensureUpdaterPolling() {
  if (state.updaterPollTimer) return;
  state.updaterPollTimer = setInterval(async () => {
    if (state.updaterPollInFlight) return;
    state.updaterPollInFlight = true;
    try {
      const prevState = state.updater?.state;
      const st = await api('GET', '/api/updater/status');
      if (!state.updaterPollTimer) return;
      state.updater = st;
      const modalOpen = document.getElementById('settingsModal')?.classList.contains('open');
      if (st.state !== prevState) {
        renderHeaderStatus();
      }
      if (modalOpen) {
        if (st.state === 'downloading' && prevState === 'downloading') {
          if (!patchUpdaterProgressDom(st)) {
            renderSettingsModal();
          }
        } else {
          renderSettingsModal();
        }
      }
      if (st.state !== 'downloading') {
        clearInterval(state.updaterPollTimer);
        state.updaterPollTimer = null;
        if (st.state === 'ready') {
          toast(`✅ PrismDock v${st.latest_version} 更新包已下载完成！`);
        } else if (st.state === 'error' && st.error) {
          toast(`更新下载失败: ${st.error}`);
        }
      }
    } catch {
      clearInterval(state.updaterPollTimer);
      state.updaterPollTimer = null;
    } finally {
      state.updaterPollInFlight = false;
    }
  }, 500);
}

async function openSettingsToUpdater() {
  state.settingsTab = 'network';
  await openModal('settingsModal');
  requestAnimationFrame(() => {
    document.getElementById('settingsUpdateSection')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  });
}

async function openSettingsToEngine() {
  state.settingsTab = 'window';
  await openModal('settingsModal');
  requestAnimationFrame(() => {
    document.getElementById('settingsEngineSection')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  });
}

async function checkForUpdates(silent = false) {
  if (state.checkingUpdate) return;
  state.checkingUpdate = true;
  if (document.getElementById('settingsModal')?.classList.contains('open')) {
    renderSettingsModal();
  }
  try {
    const st = await api('POST', '/api/updater/check', { timeout: 8 });
    state.updater = st;
    renderHeaderStatus();
    if (!silent) {
      if (st.state === 'error') {
        toast(`检查更新失败: ${st.error || '网络异常'}`);
      } else if (st.has_update) {
        toast(`🎉 发现新版本 v${st.latest_version}！`);
      } else {
        toast(`✓ ${st.message || `当前已是最新版本 v${state.version}`}`);
      }
    } else if (st.has_update) {
      addLog('ok', `发现新版本 PrismDock v${st.latest_version}（可在系统设置中在线升级）`);
    }
  } catch (err) {
    if (!silent) toast(`检查更新失败: ${err.message}`);
  } finally {
    state.checkingUpdate = false;
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      renderSettingsModal();
    }
  }
}

async function startUpdateDownload(kind = null) {
  try {
    const payload = kind ? { kind } : {};
    const st = await api('POST', '/api/updater/download', payload);
    state.updater = st;
    renderHeaderStatus();
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      renderSettingsModal();
    }
    if (st.state === 'downloading') {
      ensureUpdaterPolling();
    }
  } catch (err) {
    toast(`启动下载失败: ${err.message}`);
  }
}

async function cancelUpdateDownload() {
  if (state.cancellingUpdate) return;
  state.cancellingUpdate = true;
  const btn = document.getElementById('btnCancelUpdate');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner spinner-sm"></span> 取消中...';
  }
  if (state.updaterPollTimer) {
    clearInterval(state.updaterPollTimer);
    state.updaterPollTimer = null;
  }
  try {
    const st = await api('POST', '/api/updater/cancel', {});
    state.updater = st;
    renderHeaderStatus();
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      renderSettingsModal();
    }
    toast('已取消下载更新');
  } catch (err) {
    toast(`取消失败: ${err.message}`);
  } finally {
    state.cancellingUpdate = false;
  }
}

async function applyDownloadedUpdate() {
  const ver = state.updater?.latest_version || '';
  if (!confirm(`确定立即关闭 PrismDock 并升级到 v${ver}？（你的账号数据、Cookie 和配置将 100% 保留，升级后自动重启）`)) {
    return;
  }
  try {
    const res = await api('POST', '/api/updater/apply', {});
    if (res.restarting) {
      if (state.updaterPollTimer) {
        clearInterval(state.updaterPollTimer);
        state.updaterPollTimer = null;
      }
      if (window.__bootstrapPollTimer) {
        clearInterval(window.__bootstrapPollTimer);
        window.__bootstrapPollTimer = null;
      }
      state.updater = {
        ...state.updater,
        state: 'applying',
        message: res.message || '正在关闭并应用更新，完成后自动重启...',
      };
      if (document.getElementById('settingsModal')?.classList.contains('open')) {
        renderSettingsModal();
      }
      toast(res.message || '正在应用更新...');
      return;
    }
    toast(res.message || '更新包已准备就绪');
  } catch (err) {
    toast(`应用更新失败: ${err.message}`);
  }
}

async function openReleasePage() {
  try {
    await api('POST', '/api/updater/open-release', {});
  } catch (err) {
    toast(`打开页面失败: ${err.message}`);
  }
}

async function openUpdatesFolder() {
  try {
    await api('POST', '/api/updater/open-folder', {});
  } catch (err) {
    toast(`打开目录失败: ${err.message}`);
  }
}

async function updateSettingLive(key, value) {
  try {
    await api('PUT', '/api/settings', { [key]: value });
    if (key === 'update_proxy_id' || key === 'update_custom_proxy') {
      if (key === 'update_proxy_id') state.updateProxyId = value;
      if (key === 'update_custom_proxy') state.updateCustomProxy = value;
      const badge = document.getElementById('engineChannelBadge');
      if (badge) {
        badge.textContent = `${getActiveDownloadChannelLabel(state.updateProxyId)}`;
      }
      const isDownloading =
        state.updater?.state === 'downloading' ||
        ['resolving', 'downloading'].includes(state.engineInstaller?.state);
      if (isDownloading) {
        if (key === 'update_proxy_id') renderSettingsModal();
        toast('✅ 下载与更新网络通道已切换（如需对当前下载立即生效，请点「取消下载」后重新下载）');
        return;
      }
    }
    await refreshBootstrap(true);
    renderSettingsModal();
    toast('✅ 设置已即时生效');
  } catch (err) {
    toast(`保存设置失败: ${err.message}`);
  }
}

async function releaseBackgroundMemory() {
  try {
    const res = await api('POST', '/api/embedded/release-background', {});
    toast(
      res.released_count > 0
        ? `已释放 ${res.released_count} 个后台内置容器内存（登录态 100% 保留）`
        : '当前没有隐藏的后台容器需要释放'
    );
    await refreshBootstrap(true);
    renderSettingsModal();
  } catch (err) {
    toast(`释放失败: ${err.message}`);
  }
}

async function pruneAllIdleCaches() {
  try {
    const res = await api('POST', '/api/storage/prune-all', {});
    toast(`🧹 已瘦身 ${res.pruned_profiles} 个离线身份，共释放 ${res.freed_mb} MB（跳过 ${res.skipped_running} 个运行中会话）`);
    await refreshBootstrap(true);
    renderSettingsModal();
  } catch (err) {
    toast(`瘦身失败: ${err.message}`);
  }
}

async function closeAllSessions() {
  try {
    const res = await api('POST', '/api/sessions/close-all', {});
    toast(`⏹ 已关闭 ${res.closed} 个运行中会话`);
    await refreshBootstrap(true);
    if (document.getElementById('settingsModal')?.classList.contains('open')) {
      renderSettingsModal();
    }
  } catch (err) {
    toast(`操作失败: ${err.message}`);
  }
}

// ---------------- PIN Privacy Lock ----------------

function renderPinLockOverlay() {
  const overlay = document.getElementById('pinLockOverlay');
  if (!overlay) return;
  const shouldShow = Boolean(state.pinLock?.enabled && state.pinLock?.locked);
  // P-11 #2: locking wipes the command palette's recent list
  if (shouldShow && window.PrismCommandPalette) window.PrismCommandPalette.onPinLocked();
  const wasOpen = overlay.classList.contains('open');
  overlay.classList.toggle('open', shouldShow);
  if (shouldShow && !wasOpen) {
    const inp = document.getElementById('pinUnlockInput');
    const err = document.getElementById('pinUnlockError');
    if (inp) {
      inp.value = '';
      setTimeout(() => inp.focus(), 60);
    }
    if (err) err.textContent = '';
  }
}

async function submitSetPin() {
  const oldPin = document.getElementById('pinOld')?.value.trim() || '';
  const newPin = document.getElementById('pinNew')?.value.trim() || '';
  const confirmPin = document.getElementById('pinConfirm')?.value.trim() || '';
  if (!/^\d{4,8}$/.test(newPin)) {
    toast('PIN 密码必须为 4–8 位纯数字');
    return;
  }
  if (newPin !== confirmPin) {
    toast('两次输入的 PIN 密码不一致');
    return;
  }
  try {
    await api('POST', '/api/pin/set', { new_pin: newPin, current_pin: oldPin });
    state.pinFormMode = 'none';
    toast('🔐 应用隐私锁 PIN 已保存');
    await refreshBootstrap(true);
    renderSettingsModal();
  } catch (err) {
    toast(`设置失败: ${err.message}`);
  }
}

async function submitDisablePin() {
  const cur = document.getElementById('pinDisableCur')?.value.trim() || '';
  try {
    await api('POST', '/api/pin/disable', { current_pin: cur });
    state.pinFormMode = 'none';
    toast('🔓 已关闭应用隐私锁');
    await refreshBootstrap(true);
    renderSettingsModal();
  } catch (err) {
    toast(`关闭失败: ${err.message}`);
  }
}

async function lockWorkspaceNow() {
  try {
    state.restoreEmbeddedAfterModal = false;
    document.querySelectorAll('.modal-backdrop.open').forEach((m) => m.classList.remove('open'));
    const st = await api('POST', '/api/pin/lock', {});
    state.pinLock = st;
    renderPinLockOverlay();
  } catch (err) {
    toast(`锁屏失败: ${err.message}`);
  }
}

async function unlockWorkspacePin() {
  const inp = document.getElementById('pinUnlockInput');
  const errEl = document.getElementById('pinUnlockError');
  const pin = (inp?.value || '').trim();
  if (!pin) {
    if (errEl) errEl.textContent = '请输入 PIN 密码';
    return;
  }
  try {
    const res = await api('POST', '/api/pin/unlock', { pin });
    state.pinLock = { enabled: res.enabled, locked: res.locked };
    if (errEl) errEl.textContent = '';
    if (inp) inp.value = '';
    renderPinLockOverlay();
    toast('🔓 已解锁 PrismDock 工作台');
    await refreshBootstrap(true);
  } catch (err) {
    if (errEl) errEl.textContent = err.message || 'PIN 密码错误';
    if (inp) {
      inp.value = '';
      inp.focus();
    }
  }
}

// ---------------- End-to-End Encrypted Backup & Restore (.pdbackup) ----------------

function toggleBackupForm(mode) {
  state.backupFormMode = state.backupFormMode === mode ? 'none' : mode;
  state.backupInspectResult = null;
  state.backupRestoreB64 = '';
  state.backupRestoreName = '';
  renderSettingsModal();
}

function renderBackupSubPanel() {
  const mode = state.backupFormMode || 'none';
  if (mode === 'export') {
    const busy = Boolean(state.backupBusy);
    const last = state.lastBackupExport || null;
    const lastHtml = last
      ? `<div class="notice-bar" style="margin:0;">
           ✅ 已生成加密备份 <code>${escapeHtml(last.filename)}</code>（${(last.size_bytes / 1024).toFixed(1)} KB）·
           含 ${last.summary.profiles} 身份 / ${last.summary.relays} 代理 / ${last.summary.plugins} 插件 / ${last.summary.cookie_profiles} 份 Cookie。
           <button class="btn btn-xs" style="margin-left:8px;" onclick="openBackupFolder()"><svg class="i"><use href="#i-database"/></svg>打开目录</button>
         </div>`
      : '';
    return `
      <div class="update-panel-detail">
        <div class="form-grid">
          <div class="form-field">
            <label>设置备份主密码（至少 6 位，用于 AES-256-GCM 加密）</label>
            <input id="bkpExportPwd" type="password" placeholder="请输入高强度主密码（请牢记，丢失无法找回）" />
          </div>
          <div class="form-field">
            <label>确认备份主密码</label>
            <input id="bkpExportPwd2" type="password" placeholder="再次输入主密码" />
          </div>
        </div>
        <div style="display:flex;gap:14px;flex-wrap:wrap;font-size:var(--fs-xs);color:var(--text-secondary);">
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
            <input id="bkpIncCookies" type="checkbox" checked /> 包含各身份登录 Cookie（换机免重登）
          </label>
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
            <input id="bkpIncPlugins" type="checkbox" checked /> 包含已安装插件与私有插件（data/plugins/）
          </label>
          <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
            <input id="bkpIncSkills" type="checkbox" checked /> 包含用户 SKILL.md 模板
          </label>
        </div>
        ${lastHtml}
        <div style="display:flex;justify-content:flex-end;gap:8px;">
          <button class="btn btn-xs" onclick="toggleBackupForm('none')">收起</button>
          <button class="btn btn-primary btn-sm" ${busy ? 'disabled' : ''} onclick="submitExportBackup()">
            ${busy ? '<span class="spinner spinner-sm"></span> 加密打包中...' : '<svg class="i"><use href="#i-lock"/></svg>立即导出 .pdbackup'}
          </button>
        </div>
      </div>
    `;
  }

  if (mode === 'restore') {
    const busy = Boolean(state.backupBusy);
    const insp = state.backupInspectResult || null;
    const previewHtml = insp
      ? `<div class="notice-bar" style="margin:0;">
           <svg class="i"><use href="#i-lock"/></svg><strong>解密验证通过</strong>（来自 PrismDock v${escapeHtml(insp.app_version || '?')} · ${escapeHtml(formatUtcShort(insp.created_at))}）<br/>
           内含：<strong>${insp.summary.profiles}</strong> 个身份档案 · <strong>${insp.summary.relays}</strong> 条代理节点 ·
           <strong>${insp.summary.plugins}</strong> 个已安装插件 · <strong>${insp.summary.cookie_profiles}</strong> 份账号 Cookie ·
           <strong>${insp.summary.secrets}</strong> 条加密凭据 · <strong>${insp.summary.skills}</strong> 个技能模板。
         </div>
         <div class="form-field">
           <label>选择还原策略</label>
           <select id="bkpRestoreMode">
             <option value="merge">合并还原（推荐：保留本机已有身份与插件，合并更新同 ID 项）</option>
             <option value="replace">完全覆盖还原（清空本机现有身份/代理/插件后完整覆盖，保留本机 PIN 锁）</option>
           </select>
         </div>`
      : '';
    return `
      <div class="update-panel-detail">
        <div class="form-grid">
          <div class="form-field">
            <label>选择 .pdbackup 加密备份文件</label>
            <input id="bkpRestoreFile" type="file" accept=".pdbackup" onchange="onBackupFileSelected()" />
          </div>
          <div class="form-field">
            <label>输入导出时设置的主密码</label>
            <input id="bkpRestorePwd" type="password" placeholder="输入备份主密码" value="${escapeHtml(state.backupRestorePwdCache || '')}" />
          </div>
        </div>
        ${state.backupRestoreName ? `<div style="font-size:var(--fs-xs);color:var(--text-muted);">已选择文件：<code>${escapeHtml(state.backupRestoreName)}</code></div>` : ''}
        ${previewHtml}
        <div style="display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-xs" onclick="toggleBackupForm('none')">收起</button>
          <button class="btn btn-sm" ${busy ? 'disabled' : ''} onclick="inspectSelectedBackup()">
            ${busy ? '<span class="spinner spinner-sm"></span> 验证中...' : '<svg class="i"><use href="#i-search"/></svg>解密预览内容'}
          </button>
          ${
            insp
              ? `<button class="btn btn-primary btn-sm" ${busy ? 'disabled' : ''} onclick="submitRestoreBackup()"><svg class="i"><use href="#i-zap"/></svg>确认执行还原</button>`
              : ''
          }
        </div>
      </div>
    `;
  }

  return '';
}

async function openBackupFolder() {
  try {
    await api('POST', '/api/backup/open-folder', {});
  } catch (err) {
    toast(`打开目录失败: ${err.message}`);
  }
}

async function submitExportBackup() {
  const pwd = document.getElementById('bkpExportPwd')?.value || '';
  const pwd2 = document.getElementById('bkpExportPwd2')?.value || '';
  if (pwd.length < 6) {
    toast('备份主密码至少需要 6 位字符');
    return;
  }
  if (pwd !== pwd2) {
    toast('两次输入的备份主密码不一致');
    return;
  }
  const includeCookies = Boolean(document.getElementById('bkpIncCookies')?.checked);
  const includePlugins = Boolean(document.getElementById('bkpIncPlugins')?.checked);
  const includeSkills = Boolean(document.getElementById('bkpIncSkills')?.checked);
  state.backupBusy = true;
  renderSettingsModal();
  try {
    const res = await api('POST', '/api/backup/export', {
      password: pwd,
      include_cookies: includeCookies,
      include_plugins: includePlugins,
      include_skills: includeSkills,
    });
    state.lastBackupExport = res;
    toast(`🔐 加密备份已保存：${res.filename}`);
  } catch (err) {
    toast(`导出备份失败: ${err.message}`);
  } finally {
    state.backupBusy = false;
    renderSettingsModal();
  }
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取备份文件失败'));
    reader.readAsDataURL(file);
  });
}

async function onBackupFileSelected() {
  const inp = document.getElementById('bkpRestoreFile');
  const file = inp?.files?.[0];
  if (!file) return;
  try {
    state.backupRestorePwdCache =
      document.getElementById('bkpRestorePwd')?.value || state.backupRestorePwdCache || '';
    state.backupRestoreB64 = await readFileAsBase64(file);
    state.backupRestoreName = file.name;
    state.backupInspectResult = null;
    renderSettingsModal();
  } catch (err) {
    toast(err.message);
  }
}

async function inspectSelectedBackup() {
  const inp = document.getElementById('bkpRestoreFile');
  const pwd = document.getElementById('bkpRestorePwd')?.value || '';
  if (!state.backupRestoreB64 && inp?.files?.[0]) {
    state.backupRestoreB64 = await readFileAsBase64(inp.files[0]);
    state.backupRestoreName = inp.files[0].name;
  }
  if (!state.backupRestoreB64) {
    toast('请先选择一个 .pdbackup 备份文件');
    return;
  }
  if (!pwd) {
    toast('请输入导出时设置的主密码');
    return;
  }
  state.backupRestorePwdCache = pwd;
  state.backupBusy = true;
  renderSettingsModal();
  try {
    const res = await api('POST', '/api/backup/inspect', {
      data_base64: state.backupRestoreB64,
      password: pwd,
    });
    state.backupInspectResult = res;
    toast('✅ 备份解密验证成功，请核对内容后确认还原');
  } catch (err) {
    state.backupInspectResult = null;
    toast(`解密失败: ${err.message}`);
  } finally {
    state.backupBusy = false;
    renderSettingsModal();
  }
}

async function submitRestoreBackup() {
  const mode = document.getElementById('bkpRestoreMode')?.value || 'merge';
  const pwd = document.getElementById('bkpRestorePwd')?.value || state.backupRestorePwdCache || '';
  if (!state.backupRestoreB64 || !pwd) {
    toast('请先选择备份文件并输入主密码');
    return;
  }
  if (
    mode === 'replace' &&
    !confirm('确定使用「完全覆盖还原」？这将清空当前机器上现有的身份档案、代理节点与已安装插件（保留本机 PIN 锁）。需要所有身份均已停止，恢复期间不能启动身份。')
  ) {
    return;
  }
  state.backupBusy = true;
  renderSettingsModal();
  try {
    const res = await api('POST', '/api/backup/restore', {
      data_base64: state.backupRestoreB64,
      password: pwd,
      mode,
    });
    const r = res.restored || {};
    state.backupFormMode = 'none';
    state.backupInspectResult = null;
    state.backupRestoreB64 = '';
    state.backupRestorePwdCache = '';
    const skipped = Array.isArray(res.skipped) ? res.skipped : [];
    toast(
      `✅ 换机还原完成：${r.profiles || 0} 身份 · ${r.relays || 0} 代理 · ${r.plugins || 0} 插件 · ${r.cookie_profiles || 0} 份 Cookie${skipped.length ? ` · 跳过 ${skipped.length} 项` : ''}`
    );
    for (const sk of skipped) {
      appendLog('warn', `还原时已跳过${sk.kind === 'relay' ? '代理节点' : '身份'}「${sk.name || sk.id}」：${sk.reason || '未说明原因'}`);
    }
    await refreshBootstrap(true);
    renderSettingsModal();
    if (skipped.length) showRestoreSkippedDetails(skipped);
  } catch (err) {
    toast(`还原失败: ${err.message}`);
  } finally {
    state.backupBusy = false;
    renderSettingsModal();
  }
}


// Merge restore skips running / starting profiles (and nodes they use); list them with reasons
function showRestoreSkippedDetails(skipped) {
  const rows = skipped
    .map(
      (sk) =>
        `<li><strong>${escapeHtml(`${sk.kind === 'relay' ? '代理节点' : '身份'} · ${sk.name || sk.id}`)}</strong><span>${escapeHtml(sk.reason || '未说明原因')}</span></li>`
    )
    .join('');
  document.getElementById('batchPromptTitle').textContent = '还原结果：部分项目已跳过';
  document.getElementById('batchPromptBody').innerHTML = `
    <div class="batch-result-sum">以下 <b>${skipped.length}</b> 项正在使用中，未被还原；停止后可再次执行合并还原。</div>
    <details class="batch-skip-details" open>
      <summary>查看跳过的项目与原因</summary>
      <ul class="batch-skip-list">${rows}</ul>
    </details>
    <div style="display:flex;justify-content:flex-end;margin-top:6px;">
      <button type="button" class="btn btn-sm btn-primary" onclick="closeModal('batchPromptModal')">知道了</button>
    </div>
  `;
  openModal('batchPromptModal');
}
