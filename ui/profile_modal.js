/* PrismDock Profile Create/Edit Modal, Unified Proxy ComboBox & Cookie Migration */

let cookiePreviewTimer = null;

// ---------------- Create / Edit Profile Modal ----------------

const COMMON_TIMEZONES = [
  { value: 'America/Los_Angeles', label: '美西 · 洛杉矶/旧金山 (America/Los_Angeles)' },
  { value: 'America/New_York', label: '美东 · 纽约 (America/New_York)' },
  { value: 'America/Chicago', label: '美中 · 芝加哥 (America/Chicago)' },
  { value: 'America/Denver', label: '美国山地 · 丹佛 (America/Denver)' },
  { value: 'America/Toronto', label: '加拿大 · 多伦多 (America/Toronto)' },
  { value: 'America/Vancouver', label: '加拿大 · 温哥华 (America/Vancouver)' },
  { value: 'Asia/Tokyo', label: '日本 · 东京 (Asia/Tokyo)' },
  { value: 'Asia/Singapore', label: '新加坡 (Asia/Singapore)' },
  { value: 'Asia/Hong_Kong', label: '中国香港 (Asia/Hong_Kong)' },
  { value: 'Asia/Taipei', label: '中国台北 (Asia/Taipei)' },
  { value: 'Asia/Shanghai', label: '中国大陆 · 上海 (Asia/Shanghai)' },
  { value: 'Asia/Seoul', label: '韩国 · 首尔 (Asia/Seoul)' },
  { value: 'Australia/Sydney', label: '澳大利亚 · 悉尼 (Australia/Sydney)' },
  { value: 'Europe/London', label: '英国 · 伦敦 (Europe/London)' },
  { value: 'Europe/Berlin', label: '德国 · 柏林/法兰克福 (Europe/Berlin)' },
  { value: 'Europe/Amsterdam', label: '荷兰 · 阿姆斯特丹 (Europe/Amsterdam)' },
  { value: 'Europe/Paris', label: '法国 · 巴黎 (Europe/Paris)' },
  { value: 'UTC', label: '协调世界时 (UTC)' },
];

async function openProfileModal(editId = null, seedCopy = null) {
  // Backstop for every entry point (sidebar, card menu, workbench, palette, F2, plugins)
  const lockedTarget = editId ? state.profiles.find((p) => p.id === editId) : null;
  if (lockedTarget && typeof isProfileEditLocked === 'function' && isProfileEditLocked(lockedTarget)) {
    toast(`该身份运行中，${PROFILE_EDIT_LOCK_TIP}`, true);
    return;
  }
  if (state.embedded.visible) {
    state.restoreEmbeddedAfterModal = true;
    await setEmbeddedViewVisible(false);
  }
  state.editingProfileId = editId || null;
  const editing = editId ? state.profiles.find((p) => p.id === editId) : null;
  const draft = editing || (seedCopy
    ? {
        ...seedCopy,
        id: '',
        name: seedCopy.id ? `${seedCopy.name || ''} 副本`.trim() : '',
      }
    : null);

  document.getElementById('profileModalTitle').textContent = editing
    ? `账号设置与配置 · ${editing.name}`
    : seedCopy?.id
      ? `复制创建身份档案 · ${seedCopy.name || ''}`
      : '新建隔离身份档案';

  const hasProxyPool = Boolean(state.capabilities?.proxy_pool);
  const initRelayId = draft?.relay_id || '';
  const initCustomProxy = (draft?.custom_proxy || '').trim();
  const matchedPoolNode = hasProxyPool && initRelayId && !initCustomProxy
    ? state.relays.nodes.find((n) => n.id === initRelayId) || null
    : null;
  const initProxyDisplay = initCustomProxy
    ? initCustomProxy
    : matchedPoolNode
      ? `${matchedPoolNode.name} (${matchedPoolNode.url})`
      : '';

  const proxyFieldHtml = hasProxyPool
    ? `
    <div class="form-field">
      <label>代理出口（选填 · 可下拉选择代理池节点，或直接输入独立地址）</label>
      <input type="hidden" id="pfRelay" value="${escapeHtml(matchedPoolNode ? matchedPoolNode.id : '')}" />
      <input type="hidden" id="pfCustomProxy" value="${escapeHtml(initCustomProxy)}" />
      <div class="inline-action-row">
        <div class="proxy-combo-wrap" id="pfProxyComboWrap">
          <div class="proxy-combo-input-wrap">
            <input
              id="pfProxyInput"
              value="${escapeHtml(initProxyDisplay)}"
              autocomplete="off"
              placeholder="留空直连 · 点击下拉选择代理池节点，或直接输入 http:// / socks5://..."
              onfocus="openProxyComboMenu(false)"
              oninput="onModalProxyInput()"
            />
            <button type="button" class="proxy-combo-caret" onclick="toggleProxyComboMenu(event)" title="展开或收起代理池列表">▾</button>
          </div>
          <div class="proxy-combo-menu" id="pfProxyComboMenu"></div>
        </div>
        <button type="button" class="btn btn-sm" id="btnTestModalProxy" onclick="testModalProxy()">测试连接</button>
      </div>
      <div id="pfProxyTestResult" style="display:none;"></div>
    </div>
    `
    : `
    <div class="form-field">
      <label>独立代理地址（选填，支持 HTTP / SOCKS5）</label>
      <input type="hidden" id="pfRelay" value="${escapeHtml(initCustomProxy ? '' : initRelayId)}" />
      <input type="hidden" id="pfCustomProxy" value="${escapeHtml(initCustomProxy)}" />
      <div class="inline-action-row">
        <input
          id="pfProxyInput"
          value="${escapeHtml(initCustomProxy)}"
          placeholder="例如 http://127.0.0.1:7897 或 socks5://127.0.0.1:7897"
          oninput="onModalProxyInput()"
        />
        <button type="button" class="btn btn-sm" id="btnTestModalProxy" onclick="testModalProxy()">测试连接</button>
      </div>
      ${
        editing?.relay_plugin_missing
          ? `<div class="proxy-missing-hint" id="pfRelayMissingHint">
               <span>⚠ 该档案原绑定了代理池节点（未安装「代理配置与巡检」插件，已保留原绑定）。</span>
               <button type="button" class="btn btn-xs" onclick="clearMissingRelayBinding()">切换为直连</button>
             </div>`
          : ''
      }
      <div id="pfProxyTestResult" style="display:none;"></div>
    </div>
    `;

  const curEngine = draft?.engine_id || 'webview2-embedded';
  const defaultApp = state.apps[0]?.target_app || '';
  const curAppId = draft && draft.app_id !== undefined
    ? (draft.app_id || '').toLowerCase()
    : defaultApp;
  const hasCurInApps = !curAppId || state.apps.some((a) => a.target_app === curAppId);

  const appOpts = [
    `<option value="" ${curAppId === '' ? 'selected' : ''}>通用网站容器（自定义入口网址）</option>`,
    ...(!hasCurInApps
      ? [`<option value="${escapeHtml(curAppId)}" selected>⚠ ${escapeHtml(curAppId)}（插件未安装，保留原绑定）</option>`]
      : []),
    ...state.apps.map(
      (a) =>
        `<option value="${escapeHtml(a.target_app)}" ${curAppId === a.target_app ? 'selected' : ''}>${escapeHtml(a.name)} (${escapeHtml((a.home_url || '').replace(/^https?:\/\//, ''))})</option>`
    ),
  ].join('');

  const curTz = (draft?.custom_timezone || '').trim();
  const isPresetTz = !curTz || COMMON_TIMEZONES.some((z) => z.value === curTz);
  const tzPresetOpts = [
    `<option value="" ${!curTz ? 'selected' : ''}>自动按出口 IP 对齐（留空 · 推荐）</option>`,
    ...COMMON_TIMEZONES.map(
      (z) => `<option value="${escapeHtml(z.value)}" ${curTz === z.value ? 'selected' : ''}>${escapeHtml(z.label)}</option>`
    ),
    `<option value="__custom__" ${curTz && !isPresetTz ? 'selected' : ''}>自定义其他 IANA 时区...</option>`,
  ].join('');

  document.getElementById('profileModalBody').innerHTML = `
    <div class="notice-bar warn pf-run-lock-notice" id="pfRunLockNotice" style="display:none;">
      <svg class="i"><use href="#i-lock"/></svg><span>该身份已启动，配置已转为只读。请先停止该身份再编辑。</span>
    </div>
    <div class="form-grid">
      <div class="form-field">
        <label>隔离运行模式</label>
        <select id="pfEngine" onchange="onModalEngineChange()">
          <option value="webview2-embedded" ${curEngine === 'webview2-embedded' ? 'selected' : ''}>内置单窗（独立容器 · 秒切与休眠保活）</option>
          <option value="fingerprint-chromium" ${curEngine === 'fingerprint-chromium' ? 'selected' : ''}>独立防指纹浏览器（C++ 硬件隔离 · 自由多标签）</option>
        </select>
      </div>
      <div class="form-field" id="pfAppSelectWrap">
        <label>容器绑定类型（通用网站或已安装应用插件）</label>
        <select id="pfAppId" onchange="onModalAppChange()">${appOpts}</select>
      </div>
    </div>

    <div class="form-field" id="pfHomeUrlWrap" style="display:none;">
      <label>目标站点入口网址（通用网站容器必填，自动按根域名过滤 Cookie）</label>
      <input id="pfHomeUrl" value="${escapeHtml(draft?.home_url || '')}" oninput="onModalHomeUrlInput()" placeholder="例如：https://app.example.com" />
    </div>

    <div class="form-field" id="pfStartUrlsWrap" style="display:none;">
      <label>默认打开网址（选填，每行一个；留空则打开空白新标签自由浏览）</label>
      <textarea id="pfStartUrls" rows="2" placeholder="例如：\nhttps://example.com\nhttps://docs.example.com">${escapeHtml((draft?.start_urls || []).join('\n'))}</textarea>
    </div>

    <div class="form-grid">
      <div class="form-field">
        <label>账号名称 / 备注名 *</label>
        <input id="pfName" value="${escapeHtml(draft?.name || '')}" placeholder="例如：主力号 01 · 美西" />
      </div>
      <div class="form-field">
        <label>登录关联邮箱（仅本地备注）</label>
        <input id="pfEmail" value="${escapeHtml(draft?.email || '')}" placeholder="account@example.com" />
      </div>
    </div>

    <div class="form-grid">
      <div class="form-field">
        <label>备注说明（选填）</label>
        <input id="pfNotes" value="${escapeHtml(draft?.notes || '')}" placeholder="如：Pro 订阅 / 备用号" />
      </div>
      <div class="form-field">
        <label>分组标签（选填，多个标签用逗号分隔）</label>
        <input id="pfTags" value="${escapeHtml((draft?.tags || []).join(', '))}" placeholder="例如：主力, 调研, 免费备用" />
      </div>
    </div>

    <hr class="modal-section-divider" />

    ${proxyFieldHtml}

    <div class="form-grid">
      <div class="form-field">
        <label>浏览器界面语言</label>
        <select id="pfLang">
          <option value="en-US" ${(draft?.lang || 'en-US') === 'en-US' ? 'selected' : ''}>English (en-US · 推荐)</option>
          <option value="zh-CN" ${draft?.lang === 'zh-CN' ? 'selected' : ''}>简体中文 (zh-CN)</option>
          <option value="ja-JP" ${draft?.lang === 'ja-JP' ? 'selected' : ''}>日本語 (ja-JP)</option>
        </select>
      </div>
      <div class="form-field">
        <label>自定义时区（选填，留空则自动按出口 IP 对齐）</label>
        <select id="pfTzPreset" onchange="onModalTzPresetChange()">${tzPresetOpts}</select>
        <input
          id="pfTz"
          value="${escapeHtml(curTz)}"
          placeholder="输入 IANA 时区，如 America/Phoenix、Europe/Zurich"
          style="display:${curTz && !isPresetTz ? 'block' : 'none'};margin-top:6px;"
        />
      </div>
    </div>

    <div id="pfCustomFieldsWrap"></div>

    ${
      editing
        ? `
      <div class="form-field" id="pfCookieExportSection">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <label style="margin:0;"><svg class="i"><use href="#i-copy"/></svg>当前容器 Cookie（迁移导出 · 点击按需读取）</label>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <select id="pfExportCookieScope" style="width:auto;padding:3px 7px;font-size:var(--fs-xs);">
              <option value="app">仅当前应用/站点域名</option>
              <option value="all">容器内全部域名</option>
            </select>
            <button type="button" class="btn btn-xs" id="btnLoadExportCookies" onclick="loadCurrentProfileCookies('${escapeHtml(editing.id)}')"><svg class="i"><use href="#i-search"/></svg>读取当前 Cookie</button>
          </div>
        </div>
        <div id="pfExportCookiesBox" style="display:none;flex-direction:column;gap:6px;margin-top:4px;">
          <div id="pfExportCookiesMeta" class="field-hint"></div>
          <textarea id="pfExportCookiesText" rows="4" readonly style="font-family:var(--font-mono);font-size:var(--fs-xs);"></textarea>
          <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
            <button type="button" class="btn btn-xs btn-primary" onclick="copyExportedCookies('json')"><svg class="i"><use href="#i-copy"/></svg>一键复制 JSON（直接迁移导入）</button>
            <button type="button" class="btn btn-xs" onclick="copyExportedCookies('header')"><svg class="i"><use href="#i-copy"/></svg>复制 Cookie 请求头</button>
            <button type="button" class="btn btn-xs" onclick="hideExportedCookies()">隐藏</button>
          </div>
        </div>
      </div>
      `
        : ''
    }

    <div class="form-field" id="pfCookieSection">
      <label>导入 Cookie（可选，支持 JSON 数组 / Netscape cookies.txt / HTTP Cookie 请求头）</label>
      <textarea id="pfRawCookies" rows="4" oninput="scheduleCookiePreview()" placeholder="粘贴 Cookie，系统将根据所选应用自动过滤无关域名..."></textarea>
      <div class="field-hint" id="pfCookieDomainHint"></div>
      <div id="pfCookiePreviewBar" style="display:none;"></div>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;">
      ${
        editing
          ? `<button class="btn btn-danger btn-sm" id="pfDeleteBtn" onclick="deleteProfile('${escapeHtml(editing.id)}')"><svg class="i"><use href="#i-trash"/></svg>删除档案记录</button>`
          : '<span style="font-size:var(--fs-xs);color:var(--text-muted);">新建时自动生成独立隔离沙箱与锁定指纹种子</span>'
      }
      <div style="display:flex;gap:8px;">
        <button class="btn" data-run-lock-keep="1" onclick="closeModal('profileModal')">取消</button>
        <button class="btn btn-primary" id="pfSaveBtn" onclick="saveProfile('${escapeHtml(editing?.id || '')}')">${editing ? '保存修改' : '创建身份档案'}</button>
      </div>
    </div>
  `;

  onModalEngineChange();
  document.getElementById('profileModal').classList.add('open');
  startProfileModalRunWatch();
}

// ---------------- P-11 #3: an open edit modal turns read-only once its profile starts ----------------

let profileModalRunTimer = null;

function setProfileModalRunLock(locked) {
  const body = document.getElementById('profileModalBody');
  if (!body) return;
  const notice = document.getElementById('pfRunLockNotice');
  if (notice) notice.style.display = locked ? 'flex' : 'none';
  body.classList.toggle('pf-run-locked', locked);
  body.querySelectorAll('input, select, textarea, button').forEach((el) => {
    if (el.dataset.runLockKeep) return;
    if (locked) {
      if (!el.disabled) {
        el.disabled = true;
        el.dataset.runLocked = '1';
      }
    } else if (el.dataset.runLocked) {
      el.disabled = false;
      delete el.dataset.runLocked;
    }
  });
}

// Called after every bootstrap refresh and by the poll below
function syncProfileModalRunLock(runningOverride) {
  const modal = document.getElementById('profileModal');
  const pid = state.editingProfileId;
  if (!pid || !modal?.classList.contains('open')) return;
  const p = state.profiles.find((x) => x.id === pid);
  const locked = typeof runningOverride === 'boolean' ? runningOverride : isProfileEditLocked(p);
  setProfileModalRunLock(locked);
}

function startProfileModalRunWatch() {
  if (profileModalRunTimer) clearInterval(profileModalRunTimer);
  profileModalRunTimer = null;
  if (!state.editingProfileId) return;
  // Launches can also come from the tray, plugins or the embedded topbar; poll a cheap endpoint
  profileModalRunTimer = setInterval(async () => {
    const modal = document.getElementById('profileModal');
    const pid = state.editingProfileId;
    if (!pid || !modal?.classList.contains('open')) {
      clearInterval(profileModalRunTimer);
      profileModalRunTimer = null;
      return;
    }
    try {
      const st = await api('GET', `/api/profiles/${encodeURIComponent(pid)}/run-state`);
      if (pid === state.editingProfileId) syncProfileModalRunLock(Boolean(st.running));
    } catch {}
  }, 2000);
}

function onModalTzPresetChange() {
  const sel = document.getElementById('pfTzPreset');
  const inp = document.getElementById('pfTz');
  if (!sel || !inp) return;
  if (sel.value === '__custom__') {
    inp.style.display = 'block';
    inp.focus();
  } else {
    inp.style.display = 'none';
    inp.value = sel.value;
  }
}

function applyModalTimezone(tz) {
  const clean = String(tz || '').trim();
  const sel = document.getElementById('pfTzPreset');
  const inp = document.getElementById('pfTz');
  if (!sel || !inp) return;
  inp.value = clean;
  if (!clean || COMMON_TIMEZONES.some((z) => z.value === clean)) {
    sel.value = clean;
    inp.style.display = 'none';
  } else {
    sel.value = '__custom__';
    inp.style.display = 'block';
  }
  toast(`已填入时区 ${clean}`);
}

function onModalEngineChange() {
  const engine = document.getElementById('pfEngine')?.value || 'webview2-embedded';
  const isEmb = engine === 'webview2-embedded';

  const appWrap = document.getElementById('pfAppSelectWrap');
  const homeWrap = document.getElementById('pfHomeUrlWrap');
  const startWrap = document.getElementById('pfStartUrlsWrap');
  const cookieExportSec = document.getElementById('pfCookieExportSection');
  const cookieSec = document.getElementById('pfCookieSection');
  const customWrap = document.getElementById('pfCustomFieldsWrap');

  if (appWrap) appWrap.style.display = isEmb ? 'flex' : 'none';
  if (homeWrap && !isEmb) homeWrap.style.display = 'none';
  if (startWrap) startWrap.style.display = isEmb ? 'none' : 'flex';
  if (cookieExportSec) cookieExportSec.style.display = isEmb ? 'flex' : 'none';
  if (cookieSec) cookieSec.style.display = isEmb ? 'flex' : 'none';
  if (customWrap) customWrap.style.display = isEmb ? 'block' : 'none';

  if (isEmb) {
    onModalAppChange();
  }
}

function onModalHomeUrlInput() {
  onModalAppChange();
}

function onModalAppChange() {
  const appId = (document.getElementById('pfAppId')?.value || '').toLowerCase();
  const isGenericWeb = appId === '';
  const homeWrap = document.getElementById('pfHomeUrlWrap');
  if (homeWrap) {
    const engine = document.getElementById('pfEngine')?.value || 'webview2-embedded';
    homeWrap.style.display = engine === 'webview2-embedded' && isGenericWeb ? 'flex' : 'none';
  }

  const appMeta = appId ? getAppMeta(appId) : null;
  const editing = state.editingProfileId ? state.profiles.find((p) => p.id === state.editingProfileId) : null;

  // Render dynamic plugin custom fields (if declared by the selected app plugin)
  const wrap = document.getElementById('pfCustomFieldsWrap');
  if (wrap) {
    const fields = appMeta?.custom_fields || [];
    if (fields.length === 0) {
      wrap.innerHTML = '';
    } else {
      wrap.innerHTML = fields
        .map((f) => {
          const fkey = f.key || '';
          const meta = editing?.secrets_meta?.[fkey];
          const placeholder = meta?.has_value
            ? `已加密保存 (${meta.masked})，输入新值可覆盖`
            : (f.placeholder || '');
          return `
            <div class="form-field">
              <label>${escapeHtml(f.label || fkey)}</label>
              <input type="${f.type === 'secret' ? 'password' : 'text'}" data-plugin-secret="${escapeHtml(fkey)}" placeholder="${escapeHtml(placeholder)}" />
            </div>
          `;
        })
        .join('');
    }
  }

  // Update Cookie domain auto-filter placeholder & hint
  const domains = appMeta?.cookie_domains || [];
  const homeUrlVal = (document.getElementById('pfHomeUrl')?.value || '').trim();
  const genericHost = isGenericWeb ? shortHostFromUrl(homeUrlVal) : '';
  const rawEl = document.getElementById('pfRawCookies');
  const hintEl = document.getElementById('pfCookieDomainHint');
  const domText = domains.length > 0 ? domains.join('、') : (genericHost || (appId || '目标站点'));
  if (rawEl) {
    rawEl.placeholder = `粘贴 ${domText} 的 Cookie（JSON / cookies.txt / Cookie 请求头），系统将自动过滤其他无关域名...`;
  }
  if (hintEl) {
    const pendingNote = editing?.has_pending_cookies ? '（当前已有待注入 Cookie，重新粘贴可覆盖）' : '';
    hintEl.textContent = isGenericWeb && !genericHost
      ? `填写上方入口网址后，系统将自动按该站点的根域名过滤 Cookie；导入后通过 Windows DPAPI 加密并在打开该会话时自动注入。${pendingNote}`
      : `自动识别规则：仅保留 ${domText} 域名下的 Cookie，其余无关域名会自动剔除；导入后通过 Windows DPAPI 加密并在打开该会话时自动注入。${pendingNote}`;
  }

  if (rawEl?.value?.trim()) {
    scheduleCookiePreview();
  }
}

let lastExportedCookiesCache = { json: '', header: '' };

async function loadCurrentProfileCookies(profileId) {
  const btn = document.getElementById('btnLoadExportCookies');
  const box = document.getElementById('pfExportCookiesBox');
  const meta = document.getElementById('pfExportCookiesMeta');
  const ta = document.getElementById('pfExportCookiesText');
  const scope = document.getElementById('pfExportCookieScope')?.value || 'app';
  if (!profileId || !box || !meta || !ta) return;

  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner spinner-sm"></span> 读取中...';
  }
  try {
    const res = await api('POST', `/api/profiles/${encodeURIComponent(profileId)}/cookies/export`, { scope });
    lastExportedCookiesCache = {
      json: res.cookies_json || '',
      header: res.header_str || '',
    };
    box.style.display = 'flex';
    const srcMap = {
      live_session: '当前运行中的 WebView2 容器',
      offline_webview2: '离线 WebView2 本地沙箱',
      pending_dpapi: 'DPAPI 待注入队列',
      empty: '空容器（尚未登录或无 Cookie）',
    };
    const srcText = srcMap[res.source] || res.source;
    if (res.error) {
      meta.textContent = `⚠ 读取异常：${res.error}`;
      ta.value = '';
    } else if (res.count > 0) {
      const domHint = res.allowed_domains?.length && res.scope === 'app'
        ? `（按 ${res.allowed_domains.join(', ')} 过滤，容器总计 ${res.total_count} 条）`
        : `（容器内全部域名，共 ${res.total_count} 条）`;
      meta.textContent = `✓ 已读取 ${res.count} 条 Cookie · 来源：${srcText}${domHint}。可直接复制 JSON 粘贴到新版本的「导入 Cookie」框中。`;
      ta.value = res.cookies_json || '';
    } else {
      meta.textContent = `当前未找到匹配的 Cookie（来源：${srcText}，容器总计 ${res.total_count || 0} 条；若需查看全部可切换为「容器内全部域名」重读）。`;
      ta.value = '';
    }
  } catch (err) {
    box.style.display = 'flex';
    meta.textContent = `✕ 读取失败：${err.message}`;
    ta.value = '';
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '重新读取 Cookie';
    }
  }
}

async function copyExportedCookies(fmt = 'json') {
  const txt = fmt === 'header' ? lastExportedCookiesCache.header : lastExportedCookiesCache.json;
  if (!txt) {
    toast('当前没有可复制的 Cookie 内容');
    return;
  }
  try {
    await navigator.clipboard.writeText(txt);
    toast(fmt === 'header' ? '📋 已复制 HTTP Cookie 请求头' : '📋 已复制标准 JSON Cookie（可直接粘到目标身份的「导入 Cookie」框）');
  } catch {
    const ta = document.getElementById('pfExportCookiesText');
    if (ta) {
      ta.focus();
      ta.select();
      document.execCommand('copy');
      toast('📋 已复制当前 Cookie');
    }
  }
}

function hideExportedCookies() {
  const box = document.getElementById('pfExportCookiesBox');
  const ta = document.getElementById('pfExportCookiesText');
  if (ta) ta.value = '';
  if (box) box.style.display = 'none';
  lastExportedCookiesCache = { json: '', header: '' };
}

function scheduleCookiePreview() {
  if (cookiePreviewTimer) clearTimeout(cookiePreviewTimer);
  cookiePreviewTimer = setTimeout(runCookiePreview, 250);
}

async function runCookiePreview() {
  const raw = document.getElementById('pfRawCookies')?.value || '';
  const bar = document.getElementById('pfCookiePreviewBar');
  if (!bar) return;
  if (!raw.trim()) {
    bar.style.display = 'none';
    return;
  }
  const appId = (document.getElementById('pfAppId')?.value || '').toLowerCase();
  const homeUrl = appId === '' ? (document.getElementById('pfHomeUrl')?.value || '').trim() : '';
  try {
    const res = await api('POST', '/api/cookies/preview', {
      app_id: appId,
      home_url: homeUrl,
      raw_cookies: raw,
    });
    const domStr = (res.allowed_domains || []).join(', ') || (appId || '全部域名');
    bar.style.display = 'block';
    if (res.matched_count > 0) {
      bar.className = 'cookie-preview-bar ok';
      bar.textContent = `✓ 已识别为 ${res.format.toUpperCase()} 格式：共解析 ${res.total_parsed} 条，匹配 ${domStr} 共 ${res.matched_count} 条，已自动过滤 ${res.skipped_count} 条无关域名 Cookie。`;
    } else {
      bar.className = 'cookie-preview-bar warn';
      bar.textContent = `⚠ 已解析 ${res.total_parsed} 条（${res.format.toUpperCase()}），但未发现属于 ${domStr} 域名的 Cookie（已全部过滤）。`;
    }
  } catch (err) {
    bar.style.display = 'block';
    bar.className = 'cookie-preview-bar warn';
    bar.textContent = `解析预览失败：${err.message}`;
  }
}

function renderProxyComboMenuItems(filterText = '') {
  const menu = document.getElementById('pfProxyComboMenu');
  if (!menu) return;
  const curRelayId = (document.getElementById('pfRelay')?.value || '').trim();
  const q = String(filterText || '').trim().toLowerCase();
  const nodes = state.relays.nodes || [];
  const filtered = q
    ? nodes.filter((n) => `${n.name} ${n.url} ${n.region || ''} ${n.exit_ip || ''}`.toLowerCase().includes(q))
    : nodes;

  const itemsHtml = [
    `
      <button type="button" class="proxy-combo-item ${!curRelayId && !(document.getElementById('pfCustomProxy')?.value || '').trim() ? 'selected' : ''}" onclick="selectProxyPoolNode('')">
        <span class="proxy-combo-item-left">
          <span class="proxy-combo-dot"></span>
          <span class="proxy-combo-name">直连 / 不使用代理</span>
        </span>
        <span class="proxy-combo-right">系统默认</span>
      </button>
    `,
    ...filtered.map((n) => {
      const dotCls = n.healthy ? 'ok' : n.last_checked_at ? 'err' : '';
      const rightMeta = [n.region, n.healthy && n.latency_ms ? `${n.latency_ms}ms` : ''].filter(Boolean).join(' · ') || (n.last_checked_at ? '异常' : '未检');
      return `
        <button type="button" class="proxy-combo-item ${curRelayId === n.id ? 'selected' : ''}" onclick="selectProxyPoolNode('${escapeHtml(n.id)}')">
          <span class="proxy-combo-item-left">
            <span class="proxy-combo-dot ${dotCls}"></span>
            <span class="proxy-combo-name">${escapeHtml(n.name)}</span>
            <span class="proxy-combo-url">${escapeHtml(n.url)}</span>
          </span>
          <span class="proxy-combo-right">${escapeHtml(rightMeta)}</span>
        </button>
      `;
    }),
    filtered.length === 0
      ? `<div style="padding:7px 9px;font-size:var(--fs-xs);color:var(--text-muted);">${nodes.length ? '未匹配代理池节点，按当前输入作为独立代理地址使用' : '代理池为空，可直接输入代理地址或点击下方管理代理池'}</div>`
      : '',
    `<div class="proxy-combo-foot">
       <button type="button" class="proxy-combo-item" onclick="closeProxyComboMenu();closeModal('profileModal').then(()=>openPluginWorkbench('proxy-pool'))">
         <span class="proxy-combo-item-left"><span style="color:var(--accent-text);font-weight:600;"><svg class="i"><use href="#i-globe"/></svg>打开「代理配置与巡检」管理代理池 →</span></span>
       </button>
     </div>`,
  ].join('');
  menu.innerHTML = itemsHtml;
}

function openProxyComboMenu(applyFilter = false) {
  const menu = document.getElementById('pfProxyComboMenu');
  if (!menu) return;
  const val = applyFilter ? (document.getElementById('pfProxyInput')?.value || '') : '';
  renderProxyComboMenuItems(val);
  menu.classList.add('open');
}

function closeProxyComboMenu() {
  document.getElementById('pfProxyComboMenu')?.classList.remove('open');
}

function toggleProxyComboMenu(ev) {
  if (ev) ev.stopPropagation();
  const menu = document.getElementById('pfProxyComboMenu');
  if (!menu) return;
  if (menu.classList.contains('open')) {
    menu.classList.remove('open');
  } else {
    openProxyComboMenu(false);
    document.getElementById('pfProxyInput')?.focus();
  }
}

function selectProxyPoolNode(relayId) {
  const relEl = document.getElementById('pfRelay');
  const custEl = document.getElementById('pfCustomProxy');
  const inpEl = document.getElementById('pfProxyInput');
  if (!relEl || !custEl || !inpEl) return;
  if (!relayId) {
    relEl.value = '';
    custEl.value = '';
    inpEl.value = '';
  } else {
    const node = state.relays.nodes.find((n) => n.id === relayId);
    relEl.value = relayId;
    custEl.value = '';
    inpEl.value = node ? `${node.name} (${node.url})` : relayId;
  }
  closeProxyComboMenu();
}

function onModalProxyInput() {
  const inp = document.getElementById('pfProxyInput');
  const relEl = document.getElementById('pfRelay');
  const custEl = document.getElementById('pfCustomProxy');
  if (!inp || !relEl || !custEl) return;
  const val = inp.value.trim();
  custEl.value = val;
  if (state.capabilities?.proxy_pool) {
    relEl.value = '';
    openProxyComboMenu(true);
  } else if (val) {
    relEl.value = '';
    const hint = document.getElementById('pfRelayMissingHint');
    if (hint) hint.style.display = 'none';
  }
}

function clearMissingRelayBinding() {
  const relEl = document.getElementById('pfRelay');
  const hint = document.getElementById('pfRelayMissingHint');
  if (relEl) relEl.value = '';
  if (hint) hint.remove();
  toast('已切换为直连（点击保存生效）');
}

document.addEventListener('click', (e) => {
  const wrap = document.getElementById('pfProxyComboWrap');
  if (wrap && !wrap.contains(e.target)) {
    closeProxyComboMenu();
  }
});

async function testModalProxy() {
  const customProxy = (document.getElementById('pfCustomProxy')?.value || '').trim();
  const relayId = (document.getElementById('pfRelay')?.value || '').trim();
  const btn = document.getElementById('btnTestModalProxy');
  const box = document.getElementById('pfProxyTestResult');

  if (!customProxy && !relayId) {
    toast(state.capabilities?.proxy_pool ? '请先选择代理池节点或填写独立代理地址' : '请先填写独立代理地址');
    return;
  }

  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner spinner-sm"></span> 测试中...';
  }
  if (box) {
    box.style.display = 'flex';
    box.className = 'proxy-probe-result';
    box.innerHTML =
      '<span style="display:inline-flex;align-items:center;gap:6px;"><span class="spinner spinner-sm"></span><span>正在通过代理探测出口 IP 与延迟...</span></span>';
  }

  try {
    const data = await api('POST', '/api/relays/test-url', {
      relay_id: customProxy ? '' : relayId,
      custom_proxy: customProxy,
      timeout: 8,
    });
    const r = data.result;
    if (r && r.healthy) {
      box.className = 'proxy-probe-result ok';
      const tzBtn = r.timezone
        ? `<button type="button" class="btn btn-xs" onclick="applyModalTimezone('${escapeHtml(r.timezone)}')">填入时区 ${escapeHtml(r.timezone)}</button>`
        : '';
      box.innerHTML = `
        <span>✓ 连接通畅 · ${r.latency_ms}ms · IP: ${escapeHtml(r.exit_ip || '-')} · ${escapeHtml(r.region || '-')}</span>
        ${tzBtn}
      `;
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

async function saveProfile(editId) {
  const name = document.getElementById('pfName').value.trim();
  if (!name) {
    toast('请填写账号名称 / 备注名');
    return;
  }

  const engineId = document.getElementById('pfEngine').value;
  const isEmb = engineId === 'webview2-embedded';
  const appId = isEmb ? (document.getElementById('pfAppId')?.value || '') : '';
  const homeUrl = isEmb && !appId ? (document.getElementById('pfHomeUrl')?.value || '').trim() : '';
  if (isEmb && !appId && !homeUrl) {
    toast('通用网站容器请填写目标站点入口网址（例如 https://example.com）');
    return;
  }
  const startUrlsRaw = !isEmb ? (document.getElementById('pfStartUrls')?.value || '') : '';
  const rawCookies = isEmb ? (document.getElementById('pfRawCookies')?.value || '').trim() : '';

  const secretsMap = {};
  document.querySelectorAll('#pfCustomFieldsWrap [data-plugin-secret]').forEach((inp) => {
    const key = inp.dataset.pluginSecret;
    const val = inp.value.trim();
    if (key && val) {
      secretsMap[key] = val;
    }
  });

  const payload = {
    name,
    engine_id: engineId,
    app_id: appId,
    home_url: homeUrl,
    email: document.getElementById('pfEmail').value.trim(),
    notes: document.getElementById('pfNotes').value.trim(),
    tags: document.getElementById('pfTags').value.trim(),
    relay_id: document.getElementById('pfRelay').value,
    custom_proxy: document.getElementById('pfCustomProxy').value.trim(),
    start_urls: startUrlsRaw,
    lang: document.getElementById('pfLang').value,
    custom_timezone: document.getElementById('pfTz').value.trim(),
    secrets: secretsMap,
  };
  if (rawCookies) {
    payload.raw_cookies = rawCookies;
  }

  const existing = editId ? state.profiles.find((p) => p.id === editId) : null;
  const coreChangedWhileRunning =
    existing &&
    existing.running &&
    (existing.engine_id !== payload.engine_id ||
      existing.app_id !== payload.app_id ||
      existing.relay_id !== payload.relay_id ||
      (existing.custom_proxy || '') !== payload.custom_proxy ||
      existing.lang !== payload.lang ||
      (existing.custom_timezone || '') !== payload.custom_timezone);

  try {
    let res;
    let pid = editId;
    if (editId) {
      res = await api('PUT', `/api/profiles/${encodeURIComponent(editId)}`, payload);
    } else {
      res = await api('POST', '/api/profiles', payload);
      pid = res.profile.id;
    }

    const cRes = res.cookie_import;
    if (cRes && rawCookies) {
      if (cRes.matched_count > 0) {
        toast(
          cRes.applied_immediately
            ? `✅ 已保存并立即注入 ${cRes.matched_count} 条 Cookie（自动过滤 ${cRes.skipped_count} 条无关域名）`
            : `✅ 已保存并加密暂存 ${cRes.matched_count} 条 Cookie（过滤 ${cRes.skipped_count} 条），打开会话时自动生效`
        );
      } else {
        toast(`⚠️ 档案已保存，但粘贴的 Cookie 未匹配当前应用域名（已过滤 ${cRes.skipped_count} 条）`);
      }
    } else if (coreChangedWhileRunning) {
      toast('✅ 配置已保存；代理/引擎改动将在重启该会话后生效');
    } else {
      toast(editId ? '✅ 账号设置已更新' : `✅ 已创建 ${name}`);
    }

    state.selectedProfileId = pid;
    if (!editId) {
      state.restoreEmbeddedAfterModal = false;
    }
    await closeModal('profileModal');
    await refreshBootstrap(true);
  } catch (err) {
    toast(`保存失败: ${err.message}`, true);
    if (editId && /运行|启动/.test(String(err.message || ''))) syncProfileModalRunLock(true);
  }
}

async function deleteProfile(profileId) {
  const target = state.profiles.find((p) => p.id === profileId);
  if (isProfileEditLocked(target)) {
    toast('该身份运行中，请先停止该身份再删除', true);
    return;
  }
  if (!confirm('确定从 PrismDock 移除此档案记录？（本地浏览器目录默认保留防误删）')) return;
  try {
    await api('DELETE', `/api/profiles/${encodeURIComponent(profileId)}?delete_files=false`);
    toast('🗑 已移除档案记录');
    state.restoreEmbeddedAfterModal = false;
    await closeModal('profileModal');
    await refreshBootstrap(true);
  } catch (err) {
    toast(`删除失败: ${err.message}`);
  }
}

