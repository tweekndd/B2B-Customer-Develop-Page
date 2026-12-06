/* ============================================
   AI Trade Customer Analyzer V4.6 - AI 与 API 设置页
   ============================================ */
(function() {
'use strict';

// ── Provider 默认值 ──
let PROVIDER_DEFAULTS = {
    glm: {
        base_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions',
        model: 'glm-4.7-flash',
        fallbacks: ['glm-4.6v-flash', 'glm-4-flash-250414'],
    },
    deepseek: {
        base_url: 'https://api.deepseek.com/v1/chat/completions',
        model: 'deepseek-chat',
        fallbacks: ['deepseek-reasoner'],
    },
    qwen: {
        base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        model: 'qwen-plus',
        fallbacks: ['qwen-turbo'],
    },
    moonshot: {
        base_url: 'https://api.moonshot.cn/v1',
        model: 'moonshot-v1-8k',
        fallbacks: ['moonshot-v1-32k'],
    },
    openai: {
        base_url: 'https://api.openai.com/v1/chat/completions',
        model: 'gpt-4o-mini',
        fallbacks: ['gpt-4o'],
    },
    custom: { base_url: '', model: '', fallbacks: [] },
};
let _remoteModels = [];

// ── 邮箱服务字段定义 ──
const EMAIL_SERVICES = [
    {
        service: 'hunter',
        name: 'Hunter.io',
        desc: '域名邮箱搜索',
        fields: [
            { id: 'hunterApiKey', label: 'API Key', type: 'password', key: 'api_key' },
        ],
    },
    {
        service: 'tomba',
        name: 'Tomba.io',
        desc: '更丰富的联系人数据',
        fields: [
            { id: 'tombaApiKey', label: 'API Key', type: 'password', key: 'api_key' },
            { id: 'tombaSecret', label: 'API Secret', type: 'password', key: 'api_secret' },
        ],
    },
    {
        service: 'prospeo',
        name: 'Prospeo.io',
        desc: '搜索 + 数据补全',
        fields: [
            { id: 'prospeoApiKey', label: 'API Key', type: 'password', key: 'api_key' },
        ],
    },
];

// ── 搜索服务字段定义 ──
const SEARCH_SERVICES = [
    {
        service: 'tavily',
        name: 'Tavily',
        desc: '1000次/月免费',
        fields: [
            { id: 'tavilyApiKey', label: 'API Key', type: 'password', key: 'api_key' },
        ],
    },
    {
        service: 'serpapi',
        name: 'SerpAPI',
        desc: '250次/月免费',
        fields: [
            { id: 'serpapiApiKey', label: 'API Key', type: 'password', key: 'api_key' },
        ],
    },
    {
        service: 'searxng',
        name: 'SearXNG',
        desc: '自部署搜索引擎',
        fields: [
            { id: 'searxngUrl', label: 'Base URL', type: 'text', key: 'base_url' },
        ],
    },
];
const MAP_SERVICES = [{
    service: 'mapbox', name: 'Mapbox Geocoding v6',
    desc: '永久坐标存储及地图底图',
    fields: [{ id: 'mapboxApiKey', label: 'Access Token', type: 'password', key: 'api_key' }],
}];

// ═══════════════════════════════════════════
// 工具函数
// ═══════════════════════════════════════════

function statusBadge(source, configured) {
    if (!configured) {
        return '<span class="badge rounded-pill bg-secondary">未配置</span>';
    }
    return source === 'user'
        ? '<span class="badge rounded-pill bg-success">已配置（用户）</span>'
        : '<span class="badge rounded-pill bg-info text-dark">服务器默认</span>';
}

function toggleKey(inputId, btn) {
    const input = document.getElementById(inputId);
    if (input.type === 'password') {
        input.type = 'text';
        btn.innerHTML = '<i class="bi bi-eye-slash"></i>';
    } else {
        input.type = 'password';
        btn.innerHTML = '<i class="bi bi-eye"></i>';
    }
}

function parseModels(value) {
    return value.split(/[,，]/).map(s => s.trim()).filter(Boolean);
}

async function saveService(service, payload) {
    return _fetchWithTimeout(`/api/user-config/${service}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }, 15000);
}

// ═══════════════════════════════════════════
// LLM 配置
// ═══════════════════════════════════════════

function onProviderChange() {
    const provider = document.getElementById('llmProvider').value;
    const def = PROVIDER_DEFAULTS[provider] || PROVIDER_DEFAULTS.custom;
    const baseUrlEl = document.getElementById('llmBaseUrl');
    const modelEl = document.getElementById('llmDefaultModel');
    const fallbackEl = document.getElementById('llmFallbackModels');
    if (!baseUrlEl.value) baseUrlEl.value = def.base_url;
    if (!modelEl.value) modelEl.value = def.model;
    if (!fallbackEl.value) fallbackEl.value = def.fallbacks.join(', ');

    // 更新模型建议
    const dl = document.getElementById('modelSuggest');
    dl.innerHTML = '';
    (def.fallbacks.concat([def.model])).forEach(m => {
        if (!m) return;
        const opt = document.createElement('option');
        opt.value = m;
        dl.appendChild(opt);
    });
}

async function loadLlmProviders() {
    try {
        const data = await _fetchWithTimeout('/api/user-config/llm/providers', {}, 15000);
        (data.providers || []).forEach(p => {
            PROVIDER_DEFAULTS[p.id] = { base_url: p.base_url || '', model: p.default_model || '', fallbacks: (p.models || []).filter(m => m !== p.default_model) };
            const sel = document.getElementById('llmProvider');
            if (sel && ![...sel.options].some(o => o.value === p.id)) {
                const opt = document.createElement('option'); opt.value = p.id; opt.textContent = p.name; sel.appendChild(opt);
            }
        });
    } catch (err) { console.warn('加载 provider 列表失败，使用内置列表', err); }
}

async function fetchLlmModels() {
    const btn = document.getElementById('btnFetchLlmModels');
    const apiKey = document.getElementById('llmApiKey').value.trim();
    if (!apiKey) { showToast('请先输入 API Key 后获取模型', 'warning'); return; }
    btn.disabled = true; btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>获取中...';
    try {
        const res = await _fetchWithTimeout('/api/user-config/llm/models', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ provider: document.getElementById('llmProvider').value, api_key: apiKey, base_url: document.getElementById('llmBaseUrl').value.trim() || null }) }, 60000);
        if (!res.success || !res.models.length) throw new Error(res.message || 'Provider 未返回模型列表');
        _remoteModels = res.models;
        const dl = document.getElementById('modelSuggest'); dl.innerHTML = '';
        res.models.forEach(m => { const o = document.createElement('option'); o.value = m; dl.appendChild(o); });
        const model = document.getElementById('llmDefaultModel'); if (!model.value || !res.models.includes(model.value)) model.value = res.models[0];
        showToast(`已获取 ${res.models.length} 个可用模型`, 'success');
    } catch (err) { showToast('获取模型失败: ' + err.message, 'danger'); }
    finally { btn.disabled = false; btn.innerHTML = '<i class="bi bi-cloud-download me-1"></i>获取模型列表'; }
}

function renderLlmConfig(config, effective) {
    if (config && config.provider) {
        const sel = document.getElementById('llmProvider');
        if ([...sel.options].some(o => o.value === config.provider)) {
            sel.value = config.provider;
        }
    }
    onProviderChange();
    if (config) {
        if (config.base_url) document.getElementById('llmBaseUrl').value = config.base_url;
        if (config.default_model) document.getElementById('llmDefaultModel').value = config.default_model;
        if (config.fallback_models && config.fallback_models.length) {
            document.getElementById('llmFallbackModels').value = config.fallback_models.join(', ');
        }
        if (config.api_key_set) {
            document.getElementById('llmApiKey').placeholder = config.api_key + '（点击输入框替换）';
        }
    }
    const eff = effective || {};
    document.getElementById('llmStatusBadge').innerHTML = statusBadge(eff.source, eff.configured);
}

async function saveLlmConfig() {
    const payload = {
        provider: document.getElementById('llmProvider').value,
        api_key: document.getElementById('llmApiKey').value.trim() || null,
        base_url: document.getElementById('llmBaseUrl').value.trim() || null,
        default_model: document.getElementById('llmDefaultModel').value.trim() || null,
        fallback_models: parseModels(document.getElementById('llmFallbackModels').value),
    };
    const btn = document.getElementById('btnSaveLlm');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>保存中...';
    try {
        const res = await saveService('llm', payload);
        showToast(res.message || 'LLM 配置已保存', 'success');
        document.getElementById('llmApiKey').value = '';
        document.getElementById('llmApiKey').placeholder = '';
        await loadAll();
    } catch (err) {
        showToast('保存失败: ' + err.message, 'danger');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-floppy me-1"></i>保存配置';
    }
}

async function testLlmConnection() {
    const payload = {
        provider: document.getElementById('llmProvider').value,
        api_key: document.getElementById('llmApiKey').value.trim() || null,
        base_url: document.getElementById('llmBaseUrl').value.trim() || null,
        model: document.getElementById('llmDefaultModel').value.trim() || null,
        fallback_models: parseModels(document.getElementById('llmFallbackModels').value),
    };
    const btn = document.getElementById('btnTestLlm');
    const resultEl = document.getElementById('llmTestResult');
    btn.disabled = true;
    resultEl.innerHTML = '<span class="text-muted"><span class="spinner-border spinner-border-sm me-1"></span>正在测试连接...</span>';
    try {
        const res = await _fetchWithTimeout('/api/user-config/llm/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        }, 60000);
        if (res.success) {
            resultEl.innerHTML = `<span class="text-success"><i class="bi bi-check-circle me-1"></i>${_esc(res.message || '连接成功')}</span>`;
            showToast('LLM 连接测试成功', 'success');
        } else {
            resultEl.innerHTML = `<span class="text-danger"><i class="bi bi-x-circle me-1"></i>${_esc(res.message || '连接失败')}</span>`;
            showToast('LLM 连接测试失败', 'danger');
        }
    } catch (err) {
        resultEl.innerHTML = `<span class="text-danger"><i class="bi bi-x-circle me-1"></i>${_esc(err.message)}</span>`;
    } finally {
        btn.disabled = false;
    }
}

// ═══════════════════════════════════════════
// 通用服务行渲染
// ═══════════════════════════════════════════

function buildServiceRow(def, savedConfig, effective) {
    const eff = effective || {};
    const isUser = eff.source === 'user';
    const id = `row_${def.service}`;
    const fieldsHtml = def.fields.map(f => {
        const placeholder = savedConfig && savedConfig[f.key + '_set']
            ? (f.key === 'api_key' ? savedConfig.api_key : '已设置（留空保留）')
            : `留空则使用服务器环境变量`;
        return `
            <div class="col-md-${12 / Math.min(def.fields.length, 4)}">
                <label class="form-label small mb-1">${f.label}</label>
                <div class="input-group">
                    <input type="${f.type}" class="form-control form-control-sm" id="${f.id}" placeholder="${_esc(placeholder)}" autocomplete="off">
                    ${f.type === 'password' ? `<button class="btn btn-outline-secondary btn-sm" type="button" onclick="toggleKey('${f.id}', this)"><i class="bi bi-eye"></i></button>` : ''}
                </div>
            </div>`;
    }).join('');

    return `
        <div class="border rounded p-3 mb-3" id="${id}">
            <div class="d-flex align-items-center mb-2">
                <strong>${def.name}</strong>
                <span class="text-muted small ms-2">${def.desc}</span>
                <span class="ms-auto">${statusBadge(eff.source, eff.configured)}</span>
            </div>
            <div class="row g-2 align-items-end">
                ${fieldsHtml}
                <div class="col-md-2 d-flex gap-1 justify-content-end">
                    <button class="btn btn-accent btn-sm" onclick="saveGenericService('${def.service}', this)">
                        <i class="bi bi-floppy"></i> 保存
                    </button>
                    ${isUser ? `<button class="btn btn-outline-danger btn-sm" onclick="deleteService('${def.service}')">
                        <i class="bi bi-trash"></i>
                    </button>` : ''}
                </div>
            </div>
        </div>`;
}

function renderEmailServices(savedMap, effectiveMap) {
    const container = document.getElementById('emailServiceRows');
    container.innerHTML = EMAIL_SERVICES.map(def => {
        const saved = savedMap[def.service] || null;
        const eff = (effectiveMap && effectiveMap[def.service]) || {};
        return buildServiceRow(def, saved, eff);
    }).join('');
}

function renderSearchServices(savedMap, effectiveMap) {
    const container = document.getElementById('searchServiceRows');
    container.innerHTML = SEARCH_SERVICES.map(def => {
        const saved = savedMap[def.service] || null;
        const eff = (effectiveMap && effectiveMap[def.service]) || {};
        return buildServiceRow(def, saved, eff);
    }).join('');
}

async function saveGenericService(service, btn) {
    const def = [...EMAIL_SERVICES, ...SEARCH_SERVICES, ...MAP_SERVICES].find(d => d.service === service);
    if (!def) return;
    const payload = {};
    def.fields.forEach(f => {
        const val = document.getElementById(f.id).value.trim();
        payload[f.key] = val || null;
    });
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
    try {
        const res = await saveService(service, payload);
        showToast(res.message || `「${def.name}」配置已保存`, 'success');
        await loadAll();
    } catch (err) {
        showToast('保存失败: ' + err.message, 'danger');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-floppy"></i> 保存';
    }
}

async function deleteService(service) {
    if (!confirm(`确定删除「${service}」的用户配置吗？删除后将回退使用服务器环境变量。`)) return;
    try {
        const res = await _fetchWithTimeout(`/api/user-config/${service}`, { method: 'DELETE' }, 15000);
        showToast(res.message || '已删除', 'success');
        await loadAll();
    } catch (err) {
        showToast('删除失败: ' + err.message, 'danger');
    }
}

async function testMapbox(btn) {
    btn.disabled = true;
    try {
        const result = await _fetchWithTimeout('/api/user-config/mapbox/test', {method: 'POST'}, 25000);
        showToast(result.message, 'success');
    } catch (err) {
        showToast(err.message, 'danger');
    } finally {
        btn.disabled = false;
    }
}

// ═══════════════════════════════════════════
// 搜索引擎偏好
// ═══════════════════════════════════════════

function renderSearchEngine(info) {
    if (!info) return;
    const current = info.current || 'none';
    const engineNames = { tavily: 'Tavily', serpapi: 'SerpAPI', searxng: 'SearXNG', none: '无' };
    document.getElementById('currentEngineText').textContent = engineNames[current] || current;

    const badge = document.getElementById('searchEngineBadge');
    if (info.source === 'user') {
        badge.innerHTML = '<span class="badge rounded-pill bg-success">用户偏好</span>';
    } else if (info.source === 'global') {
        badge.innerHTML = '<span class="badge rounded-pill bg-info text-dark">全局默认</span>';
    } else {
        badge.innerHTML = '<span class="badge rounded-pill bg-secondary">未配置</span>';
    }

    const sel = document.getElementById('preferredEngine');
    sel.innerHTML = '';
    ['tavily', 'serpapi', 'searxng'].forEach(e => {
        const opt = document.createElement('option');
        opt.value = e;
        opt.textContent = `${engineNames[e]}${info.available && info.available[e] ? ' ✓' : '（未配置）'}`;
        if (e === (info.preferred || info.current)) opt.selected = true;
        sel.appendChild(opt);
    });
}

async function applyPreferredEngine() {
    const engine = document.getElementById('preferredEngine').value;
    try {
        const res = await _fetchWithTimeout(`/api/discovery/search-engine?engine=${encodeURIComponent(engine)}`, {
            method: 'POST',
        }, 15000);
        showToast(res.message || `已切换到 ${engine}`, 'success');
        await loadSearchEngine();
    } catch (err) {
        showToast('切换失败: ' + err.message, 'danger');
    }
}

async function loadSearchEngine() {
    try {
        const info = await _fetchWithTimeout('/api/discovery/search-engine');
        renderSearchEngine(info);
    } catch (err) {
        document.getElementById('currentEngineText').textContent = '获取失败';
    }
}

// ═══════════════════════════════════════════
// LinkedIn OAuth（V5.1）
// ═══════════════════════════════════════════

function renderLinkedinConfig(savedConfig, effective, oauthStatus) {
    const badge = document.getElementById('linkedinStatusBadge');
    if (!badge) return;

    // 凭据状态
    const credBadge = effective && effective.configured
        ? (effective.source === 'user'
            ? '<span class="badge rounded-pill bg-success">已配置（用户）</span>'
            : '<span class="badge rounded-pill bg-info text-dark">服务器默认</span>')
        : '<span class="badge rounded-pill bg-secondary">未配置</span>';
    // 授权状态
    const auth = oauthStatus || {};
    let authBadge = '<span class="badge rounded-pill bg-secondary">未授权</span>';
    if (auth.authorized) {
        const exp = auth.expires_at ? new Date(auth.expires_at).toLocaleString() : '';
        authBadge = `<span class="badge rounded-pill bg-success" title="过期时间: ${_esc(exp)}">已授权</span>`;
    }
    badge.innerHTML = credBadge + ' ' + authBadge;

    // 已配置的凭据回显（仅后4位）
    if (savedConfig) {
        if (savedConfig.api_key_set) {
            document.getElementById('linkedinClientId').placeholder = savedConfig.api_key + '（点击输入框替换）';
        }
        if (savedConfig.api_secret_set) {
            document.getElementById('linkedinClientSecret').placeholder = savedConfig.api_secret + '（点击输入框替换）';
        }
    }

    // 授权按钮状态
    const btnOauth = document.getElementById('btnLinkedinOauth');
    const btnDisc = document.getElementById('btnLinkedinDisconnect');
    const hint = document.getElementById('linkedinOauthHint');
    if (!auth.client_configured) {
        btnOauth.disabled = true;
        btnOauth.innerHTML = '<i class="bi bi-box-arrow-up-right me-1"></i>先保存配置';
        btnDisc.style.display = 'none';
        if (hint) hint.textContent = '请先填写并保存 Client ID / Secret';
    } else {
        btnOauth.disabled = false;
        btnOauth.innerHTML = '<i class="bi bi-box-arrow-up-right me-1"></i>开始授权';
        btnDisc.style.display = auth.authorized ? 'inline-block' : 'none';
        if (hint) hint.textContent = auth.authorized ? '已授权，可在客户详情页用官方 API 刷新组织详情' : '';
    }
}

async function saveLinkedinConfig() {
    const clientId = document.getElementById('linkedinClientId').value.trim();
    const clientSecret = document.getElementById('linkedinClientSecret').value.trim();
    const payload = {
        api_key: clientId || null,
        api_secret: clientSecret || null,
        enabled: true,
    };
    if (!clientId && !clientSecret) {
        showToast('请至少填写 Client ID 或 Client Secret', 'warning');
        return;
    }
    const btn = document.getElementById('btnSaveLinkedin');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>保存中...';
    try {
        const res = await saveService('linkedin', payload);
        showToast(res.message || 'LinkedIn 配置已保存', 'success');
        document.getElementById('linkedinClientId').value = '';
        document.getElementById('linkedinClientSecret').value = '';
        document.getElementById('linkedinClientId').placeholder = '';
        document.getElementById('linkedinClientSecret').placeholder = '';
        await loadAll();
    } catch (err) {
        showToast('保存失败: ' + err.message, 'danger');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-floppy me-1"></i>保存配置';
    }
}

async function startLinkedinOauth() {
    try {
        const status = await _fetchWithTimeout('/api/linkedin/oauth/status');
        if (!status.client_configured) {
            showToast('请先保存 Client ID / Secret', 'warning');
            return;
        }
        // 跳转到授权页（完成授权后回到设置页）
        window.location.href = '/api/linkedin/oauth/start?next=/settings';
    } catch (err) {
        showToast('启动授权失败: ' + err.message, 'danger');
    }
}

async function disconnectLinkedinOauth() {
    if (!confirm('确定断开 LinkedIn 授权吗？断开后将无法使用官方 API 刷新组织详情。')) return;
    try {
        const res = await _fetchWithTimeout('/api/linkedin/oauth/disconnect', { method: 'POST' });
        showToast(res.message || '已断开授权', 'success');
        await loadAll();
    } catch (err) {
        showToast('操作失败: ' + err.message, 'danger');
    }
}

async function loadLinkedinOauthStatus() {
    try {
        const status = await _fetchWithTimeout('/api/linkedin/oauth/status');
        return status;
    } catch (err) {
        return {};
    }
}

// ═══════════════════════════════════════════
// Gmail 发信检测（V5.2）
// ═══════════════════════════════════════════

function renderGmailConfig(savedConfig, effective, mailStatus) {
    const badge = document.getElementById('gmailStatusBadge');
    if (!badge) return;

    const credBadge = effective && effective.configured
        ? (effective.source === 'user'
            ? '<span class="badge rounded-pill bg-success">已配置（用户）</span>'
            : '<span class="badge rounded-pill bg-info text-dark">服务器默认</span>')
        : '<span class="badge rounded-pill bg-secondary">未配置</span>';
    const cnt = (mailStatus && mailStatus.account_count) || 0;
    const accBadge = cnt > 0
        ? `<span class="badge rounded-pill bg-success">已连接 ${cnt} 个邮箱</span>`
        : '<span class="badge rounded-pill bg-secondary">未连接</span>';
    badge.innerHTML = credBadge + ' ' + accBadge;

    if (savedConfig) {
        if (savedConfig.api_key_set) {
            document.getElementById('gmailClientId').placeholder = savedConfig.api_key + '（点击输入框替换）';
        }
        if (savedConfig.api_secret_set) {
            document.getElementById('gmailClientSecret').placeholder = savedConfig.api_secret + '（点击输入框替换）';
        }
    }

    renderMailAccounts(mailStatus);
}

function renderMailAccounts(mailStatus) {
    const container = document.getElementById('gmailAccounts');
    if (!container) return;
    const accounts = (mailStatus && mailStatus.accounts) || [];
    if (accounts.length === 0) {
        container.innerHTML = '<p class="text-muted small mb-0 mt-2">尚未连接 Gmail 邮箱账户。保存 Client ID / Secret 后点击「连接 Gmail」，系统将引导你完成授权。</p>';
        return;
    }
    const statusLabels = { active: '正常', reauth_required: '需重新授权', error: '异常', disabled: '已禁用' };
    const rows = accounts.map(a => {
        const stBadge = a.status === 'active'
            ? '<span class="badge bg-success" style="font-size:0.7rem">正常</span>'
            : `<span class="badge bg-warning text-dark" style="font-size:0.7rem">${statusLabels[a.status] || a.status}</span>`;
        return `
        <div class="border rounded p-2 mb-2 d-flex justify-content-between align-items-center flex-wrap gap-2">
            <div>
                <strong><i class="bi bi-google me-1"></i>${_esc(a.email_address)}</strong>
                ${stBadge}
                <div class="small text-muted">
                    最后同步: ${a.last_synced_at ? _esc(new Date(a.last_synced_at).toLocaleString()) : '从未'}
                    ${a.watch_enabled ? ' · 推送已开启' : ' · 轮询模式'}
                    ${a.last_error ? `<span class="text-danger ms-1">${_esc(a.last_error)}</span>` : ''}
                </div>
            </div>
            <div class="d-flex gap-1">
                <button class="btn btn-sm btn-outline-primary" onclick="syncMailAccount(${a.id})" title="立即同步"><i class="bi bi-arrow-repeat"></i></button>
                <button class="btn btn-sm btn-outline-secondary" onclick="renewMailAccount(${a.id})" title="续期推送"><i class="bi bi-bell"></i></button>
                <button class="btn btn-sm btn-outline-danger" onclick="disconnectMailAccount(${a.id}, '${_esc(a.email_address)}')" title="断开"><i class="bi bi-x-circle"></i></button>
            </div>
        </div>`;
    }).join('');
    container.innerHTML = rows;
}

async function saveGmailConfig() {
    const clientId = document.getElementById('gmailClientId').value.trim();
    const clientSecret = document.getElementById('gmailClientSecret').value.trim();
    if (!clientId && !clientSecret) {
        showToast('请至少填写 Client ID 或 Client Secret', 'warning');
        return;
    }
    const btn = document.getElementById('btnSaveGmail');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>保存中...';
    try {
        const res = await saveService('gmail', { api_key: clientId || null, api_secret: clientSecret || null, enabled: true });
        showToast(res.message || 'Gmail 配置已保存', 'success');
        document.getElementById('gmailClientId').value = '';
        document.getElementById('gmailClientSecret').value = '';
        document.getElementById('gmailClientId').placeholder = '';
        document.getElementById('gmailClientSecret').placeholder = '';
        await loadAll();
    } catch (err) {
        showToast('保存失败: ' + err.message, 'danger');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-floppy me-1"></i>保存配置';
    }
}

async function connectGmail() {
    try {
        const status = await _fetchWithTimeout('/api/mail-accounts');
        if (!status.status || !status.status.client_configured) {
            showToast('请先保存 Gmail Client ID / Secret', 'warning');
            return;
        }
        window.location.href = '/api/mail-accounts/gmail/oauth/start';
    } catch (err) {
        showToast('启动授权失败: ' + err.message, 'danger');
    }
}

async function syncMailAccount(id) {
    try {
        const res = await _fetchWithTimeout(`/api/mail-accounts/${id}/sync`, { method: 'POST' }, 120000);
        const s = res.stats || {};
        showToast(`同步完成：新增 ${s.new_activities || 0} 条发信记录`, 'success');
        await loadMailAccounts();
    } catch (err) {
        showToast('同步失败: ' + err.message, 'danger');
    }
}

async function renewMailAccount(id) {
    try {
        const res = await _fetchWithTimeout(`/api/mail-accounts/${id}/renew`, { method: 'POST' }, 30000);
        showToast(res.message || '已续期', 'success');
        await loadMailAccounts();
    } catch (err) {
        showToast('续期失败: ' + err.message, 'danger');
    }
}

async function disconnectMailAccount(id, email) {
    if (!confirm(`确定断开邮箱 ${email} 吗？断开后将停止发信检测。`)) return;
    try {
        await _fetchWithTimeout(`/api/mail-accounts/${id}/disconnect`, { method: 'POST' });
        showToast('已断开', 'success');
        await loadMailAccounts();
    } catch (err) {
        showToast('操作失败: ' + err.message, 'danger');
    }
}

async function loadMailAccounts() {
    try {
        const status = await _fetchWithTimeout('/api/mail-accounts');
        return status;
    } catch (err) {
        console.error('加载邮箱账户失败:', err);
        return null;
    }
}

// ═══════════════════════════════════════════
// 整体加载
// ═══════════════════════════════════════════

async function loadAll() {
    try {
        await loadLlmProviders();
        const data = await _fetchWithTimeout('/api/user-config/');
        const savedMap = {};
        (data.saved_configs || []).forEach(c => { savedMap[c.service] = c; });
        const effMap = data.effective || {};

        renderLlmConfig(savedMap.llm || null, effMap.llm || {});
        renderEmailServices(savedMap, effMap);
        renderSearchServices(savedMap, effMap);
        document.getElementById('mapServiceRows').innerHTML = buildServiceRow(MAP_SERVICES[0], savedMap.mapbox, effMap.mapbox);

        const oauthStatus = await loadLinkedinOauthStatus();
        renderLinkedinConfig(savedMap.linkedin || null, effMap.linkedin || {}, oauthStatus);

        const mailStatus = await loadMailAccounts();
        renderGmailConfig(savedMap.gmail || null, effMap.gmail || {}, mailStatus);
    } catch (err) {
        showToast('加载配置失败: ' + err.message, 'danger');
    }
    await loadSearchEngine();
    loadSenderAccounts();
}

document.addEventListener('DOMContentLoaded', loadAll);

// 暴露需要从 HTML 调用的函数到全局
window.onProviderChange = onProviderChange;
window.saveLlmConfig = saveLlmConfig;
window.testLlmConnection = testLlmConnection;
window.fetchLlmModels = fetchLlmModels;
window.saveGenericService = saveGenericService;
window.deleteService = deleteService;
window.applyPreferredEngine = applyPreferredEngine;
window.toggleKey = toggleKey;
window.saveLinkedinConfig = saveLinkedinConfig;
window.startLinkedinOauth = startLinkedinOauth;
window.disconnectLinkedinOauth = disconnectLinkedinOauth;
window.saveGmailConfig = saveGmailConfig;
window.connectGmail = connectGmail;
window.syncMailAccount = syncMailAccount;
window.renewMailAccount = renewMailAccount;
window.disconnectMailAccount = disconnectMailAccount;

// ═══════════════════════════════════════════
// Phase1 发件账户（Himalaya SMTP）
// ═══════════════════════════════════════════
let _currentSenderAccountId = null;
let _senderAccounts = [];

async function loadSenderAccounts() {
    try {
        const r = await _fetchWithTimeout('/api/mail-sender-accounts');
        _senderAccounts = r.accounts || [];
        renderSenderAccountList();
        const hint = document.getElementById('senderHimalayaHint');
        if (hint) {
            const available = _senderAccounts.length ? _senderAccounts[0].himalaya_available : true;
            hint.textContent = available ? '' : '⚠ 服务器未检测到 himalaya CLI，发送将等待安装';
        }
    } catch (err) { console.warn('加载发件账户失败', err); }
}

function renderSenderAccountList() {
    const box = document.getElementById('senderAccountsList');
    if (!box) return;
    if (!_senderAccounts.length) {
        box.innerHTML = `<div class="text-muted small border rounded p-3 text-center">尚未配置发件账户。填写上方 SMTP 信息 → 「测试连接」→「保存账户」。</div>`;
        return;
    }
    box.innerHTML = `<div class="table-responsive"><table class="table table-sm table-hover align-middle mb-0">
        <thead><tr><th>邮箱</th><th>状态</th><th>每日上限</th><th>最近测试</th><th>操作</th></tr></thead>
        <tbody>` + _senderAccounts.map(a => `
            <tr>
                <td>
                    <div class="fw-bold small">${_esc(a.email_address)}</div>
                    <div class="text-muted small">${_esc(a.smtp_host)}:${a.smtp_port} · ${_esc(a.smtp_encryption)}</div>
                </td>
                <td>${a.enabled
                    ? (a.status === 'error' ? '<span class="badge bg-danger">错误</span>' : '<span class="badge bg-success">启用</span>')
                    : '<span class="badge bg-secondary">停用</span>'}</td>
                <td class="small">${a.daily_limit || '∞'}</td>
                <td class="small">${a.last_test_ok === null ? '-' : (a.last_test_ok ? '<span class="text-success">通过</span>' : `<span class="text-danger" title="${_esc(a.last_error || '')}">失败</span>`)}
                    ${a.last_test_at ? '<div class="text-muted">' + _esc(_fmtS(a.last_test_at)) + '</div>' : ''}</td>
                <td>
                    <button class="btn btn-sm btn-outline-secondary" onclick="editSenderAccount(${a.id})"><i class="bi bi-pencil"></i></button>
                    <button class="btn btn-sm btn-outline-danger" onclick="deleteSenderAccountRow(${a.id})"><i class="bi bi-trash"></i></button>
                </td>
            </tr>`).join('') + `</tbody></table></div>`;
}

function editSenderAccount(id) {
    const a = _senderAccounts.find(x => x.id === id);
    if (!a) return;
    _currentSenderAccountId = a.id;
    document.getElementById('senderEmail').value = a.email_address;
    document.getElementById('senderDisplayName').value = a.display_name || '';
    document.getElementById('senderSmtpHost').value = a.smtp_host;
    document.getElementById('senderSmtpPort').value = a.smtp_port;
    document.getElementById('senderSmtpEncryption').value = a.smtp_encryption;
    document.getElementById('senderSmtpLogin').value = a.smtp_login || '';
    document.getElementById('senderSmtpPassword').value = '';  // 不回显密码
    document.getElementById('senderImapHost').value = a.imap_host || '';
    document.getElementById('senderImapPort').value = a.imap_port || 993;
    document.getElementById('senderImapEncryption').value = a.imap_encryption || 'tls';
    document.getElementById('senderDailyLimit').value = a.daily_limit;
    document.getElementById('btnDeleteSender').style.display = 'inline-block';
    document.getElementById('senderTestResult').textContent = '';
    window.scrollTo({ top: 0, behavior: 'smooth' });
}

function resetSenderForm() {
    _currentSenderAccountId = null;
    ['senderEmail','senderDisplayName','senderSmtpHost','senderSmtpLogin','senderSmtpPassword','senderImapHost']
        .forEach(idName => document.getElementById(idName).value = '');
    document.getElementById('senderSmtpPort').value = 587;
    document.getElementById('senderSmtpEncryption').value = 'starttls';
    document.getElementById('senderImapPort').value = 993;
    document.getElementById('senderImapEncryption').value = 'tls';
    document.getElementById('senderDailyLimit').value = 30;
    document.getElementById('btnDeleteSender').style.display = 'none';
    document.getElementById('senderTestResult').textContent = '';
}

function collectSenderPayload() {
    return {
        email_address: document.getElementById('senderEmail').value.trim(),
        display_name: document.getElementById('senderDisplayName').value.trim() || null,
        smtp_host: document.getElementById('senderSmtpHost').value.trim(),
        smtp_port: _num(document.getElementById('senderSmtpPort').value, 587),
        smtp_encryption: document.getElementById('senderSmtpEncryption').value,
        smtp_login: document.getElementById('senderSmtpLogin').value.trim() || null,
        smtp_password: document.getElementById('senderSmtpPassword').value,
        imap_host: document.getElementById('senderImapHost').value.trim() || null,
        imap_port: _num(document.getElementById('senderImapPort').value, 993) || null,
        imap_encryption: document.getElementById('senderImapEncryption').value,
        daily_limit: _num(document.getElementById('senderDailyLimit').value, 30),
        enabled: true,
    };
}

async function testSenderAccount() {
    const btn = document.getElementById('btnTestSender');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>测试中…';
    const resultEl = document.getElementById('senderTestResult');
    resultEl.textContent = '';
    const payload = collectSenderPayload();
    if (!payload.email_address || !payload.smtp_host || !payload.smtp_password) {
        resultEl.innerHTML = '<span class="text-warning">请先填写 发件邮箱 / SMTP 主机 / SMTP 密码</span>';
        btn.disabled = false; btn.innerHTML = '<i class="bi bi-plug me-1"></i>测试连接';
        return;
    }
    try {
        if (_currentSenderAccountId) payload.account_id = _currentSenderAccountId;
        const r = await _fetchWithTimeout('/api/mail-sender-accounts/test', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        }, 30000);
        const smtp = r.smtp || {};
        const imap = r.imap;
        let html = smtp.ok
            ? '<span class="text-success"><i class="bi bi-check-circle"></i> SMTP ' + _esc(smtp.message || '连接成功') + '</span>'
            : '<span class="text-danger"><i class="bi bi-x-circle"></i> SMTP ' + _esc(smtp.message || '失败') + '</span>';
        if (imap) html += '<br>' + (imap.ok
            ? '<span class="text-success"><i class="bi bi-check-circle"></i> IMAP ' + _esc(imap.message || '连接成功') + '</span>'
            : '<span class="text-warning"><i class="bi bi-exclamation-triangle"></i> IMAP ' + _esc(imap.message || '失败（可忽略，IMAP 非必填）') + '</span>');
        resultEl.innerHTML = html;
    } catch (err) {
        resultEl.innerHTML = '<span class="text-danger">' + _esc(err.message) + '</span>';
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-plug me-1"></i>测试连接';
        loadSenderAccounts();
    }
}

async function saveSenderAccount() {
    const payload = collectSenderPayload();
    if (!payload.email_address) { showToast('请填写发件邮箱', 'warning'); return; }
    if (!payload.smtp_host) { showToast('请填写 SMTP 主机', 'warning'); return; }
    if (!_currentSenderAccountId && !payload.smtp_password) { showToast('新建账户必须填写 SMTP 密码', 'warning'); return; }
    try {
        const url = _currentSenderAccountId ? `/api/mail-sender-accounts/${_currentSenderAccountId}` : '/api/mail-sender-accounts';
        const method = _currentSenderAccountId ? 'PUT' : 'POST';
        await _fetchWithTimeout(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
        showToast('发件账户已保存', 'success');
        resetSenderForm();
        loadSenderAccounts();
    } catch (err) { showToast('保存失败：' + err.message, 'danger'); }
}

async function deleteSenderAccountRow(id) {
    if (!confirm('确认删除该发件账户？')) return;
    try {
        await _fetchWithTimeout(`/api/mail-sender-accounts/${id}`, { method: 'DELETE' });
        showToast('已删除', 'success');
        if (_currentSenderAccountId === id) resetSenderForm();
        loadSenderAccounts();
    } catch (err) { showToast('删除失败：' + err.message, 'danger'); }
}

async function deleteSenderAccountForm() {
    if (_currentSenderAccountId) await deleteSenderAccountRow(_currentSenderAccountId);
}

function _fmtS(s) {
    if (!s) return '';
    return new Date(s).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

window.loadSenderAccounts = loadSenderAccounts;
window.editSenderAccount = editSenderAccount;
window.resetSenderForm = resetSenderForm;
window.testSenderAccount = testSenderAccount;
window.saveSenderAccount = saveSenderAccount;
window.deleteSenderAccountRow = deleteSenderAccountRow;
window.deleteSenderAccountForm = deleteSenderAccountForm;

})();
