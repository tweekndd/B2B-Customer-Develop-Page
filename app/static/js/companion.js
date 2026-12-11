/* ============================================================
   AI 伙伴（Companion）—— 全局事件总线 + 悬浮窗控制器

   设计原则：
   1. 全局可用：挂载到 window.AICompanion.emit(event, context)，所有页面（继承 base.html）可调用。
   2. 只反馈关键事件：事件类型由后端白名单约束；前端不拦截页面切换等无意义操作。
   3. 不打扰：
      - 全局最小间隔（默认 6s），高频事件排队合并
      - 同一事件去重（默认 20s 内不重复）
      - 静默时段（默认 23:00-07:00 不弹出）
      - 提示音可在对话框内静音/恢复（localStorage 持久化）
   5. AI 对话：点击宠物打开对话框，支持多轮流式对话（SSE 逐字显示）、Enter 发送、Esc 关闭、新对话；
      状态栏展示本次实际使用的模型与配置来源，出错时显示详细原因。
      - 页面隐藏(document.hidden)时不弹出
      - 气泡 5s 自动收起，可手动关闭
   4. 文案动态：全部来自 AI API，前端不写死话术；请求失败则静默跳过。
   ============================================================ */
(function () {
    'use strict';

    var CONFIG = {
        apiEndpoint: '/api/companion/react',
        chatEndpoint: '/api/companion/chat',
        chatStreamEndpoint: '/api/companion/chat/stream',
        chatResetEndpoint: '/api/companion/chat/reset',
        // AI 宠物专属 LLM 设置
        llmConfigEndpoint: '/api/companion/llm/config',
        llmTestEndpoint: '/api/companion/llm/test',
        llmProvidersEndpoint: '/api/companion/llm/providers',
        llmModelsEndpoint: '/api/companion/llm/models',
        sessionKey: 'companionChatSession',
        minGapMs: 6000,          // 两次反馈之间的全局最小间隔
        dedupeMs: 20000,         // 同一事件去重窗口
        showMs: 5200,            // 气泡展示时长
        typeMs: 28,              // 打字机每字间隔
        quietFrom: 23,           // 静默时段开始（小时）
        quietTo: 7,              // 静默时段结束（小时）
        muteKey: 'companionMuted',
        // 人物素材（GIF 自动循环播放；动作序列按 mood 命名，缺失时回退 idle）
        spriteIdle: '/static/img/companion/fang_datong_pixel_idle_animation.gif',
        spriteStill: '/static/img/companion/fang_datong_pixel_idle_static.png',
        actionMap: {
            happy: '/static/img/companion/fang_datong_pixel_happy_animation.gif',
            excited: '/static/img/companion/fang_datong_pixel_excited_animation.gif',
            calm: '/static/img/companion/fang_datong_pixel_calm_animation.gif'
        },
        actionMs: 4000           // 动作 GIF 展示时长，之后回到 idle（循环型 idle 不受影响）
    };

    var state = {
        el: null,
        bubble: null,
        pet: null,
        lastEmitAt: 0,           // 上次实际展示时间
        lastEventAt: {},         // 事件 -> 上次触发时间
        queue: [],               // 待展示队列
        timer: null,             // 调度定时器
        hideTimer: null,         // 气泡自动收起定时器
        typingTimer: null,       // 打字机定时器
        inFlight: false,         // 是否有请求在进行
        muted: false,
        sprite: null,            // GIF 人物 <img> 元素
        actionReady: {},         // mood -> 动作 GIF 是否可用（探测结果）
        currentAction: 'idle',   // 当前正在播放的动作
        actionTimer: null,       // 动作回到 idle 的定时器
        // 对话
        chat: null,              // 对话框 DOM 容器
        chatLog: null,           // 消息展示区
        chatInput: null,         // 输入框
        chatSend: null,          // 发送按钮
        chatOpen: false,
        chatSending: false,
        chatSessionId: '',
        chatHistory: [],         // 本地展示用历史（{role, content}）
        // AI 设置页
        settingsLoaded: false,   // 是否已加载过配置
        settingsBusy: false,
        providerCatalog: null,
        activeTab: 'chat'
    };

    function log() {
        if (window.console && console.debug) {
            console.debug('[AICompanion]', Array.prototype.slice.call(arguments));
        }
    }

    // ── 静音状态 ──
    function loadMuted() {
        try { state.muted = localStorage.getItem(CONFIG.muteKey) === '1'; }
        catch (e) { state.muted = false; }
    }
    function setMuted(muted) {
        state.muted = muted;
        try { localStorage.setItem(CONFIG.muteKey, muted ? '1' : '0'); } catch (e) { /* ignore */ }
        renderMuteState();
        if (!muted) scheduleNext(0);   // 取消静音后可立即尝试消费队列
    }
    function renderMuteState() {
        if (!state.el) return;
        state.el.classList.toggle('muted', state.muted);
        var badge = state.el.querySelector('.companion-mute-badge');
        if (badge) badge.innerHTML = state.muted
            ? '<i class="bi bi-volume-mute-fill"></i>'
            : '<i class="bi bi-volume-up-fill"></i>';
        var ccMute = state.el.querySelector('#ccMute');
        if (ccMute) {
            ccMute.innerHTML = state.muted
                ? '<i class="bi bi-volume-mute-fill"></i>'
                : '<i class="bi bi-volume-up-fill"></i>';
            ccMute.title = state.muted ? '提示已静音，点击恢复' : '静音提示';
        }
        if (state.pet) state.pet.title = state.muted ? 'AI 伙伴（提示已静音）· 点击对话' : '点击和 AI 伙伴对话';
    }

    // ── 静默时段判断 ──
    function inQuietHours() {
        var h = new Date().getHours();
        if (CONFIG.quietFrom > CONFIG.quietTo) {
            return h >= CONFIG.quietFrom || h < CONFIG.quietTo;   // 跨午夜
        }
        return h >= CONFIG.quietFrom && h < CONFIG.quietTo;
    }

    // ── DOM 注入 ──
    function build() {
        if (state.el) return;

        var wrap = document.createElement('div');
        wrap.className = 'companion';
        wrap.id = 'aiCompanion';
        wrap.innerHTML =
            '<div class="companion-bubble" id="companionBubble" role="status" aria-live="polite" style="display:none">' +
            '  <i class="bi bi-stars cb-icon"></i>' +
            '  <button class="cb-close" type="button" aria-label="关闭"><i class="bi bi-x-lg"></i></button>' +
            '  <span class="cb-text"></span>' +
            '</div>' +
            '<div class="companion-chat" id="companionChat" style="display:none">' +
            '  <div class="cc-head">' +
            '    <img class="cc-avatar" src="' + CONFIG.spriteIdle + '" alt="">' +
            '    <div class="cc-titles"><div class="cc-title">AI 伙伴 · 方大同</div><div class="cc-sub" id="ccStatus">在线 · 有问题尽管问</div></div>' +
            '    <button class="cc-icon-btn" type="button" id="ccMute" title="静音/恢复提示"><i class="bi bi-volume-up-fill"></i></button>' +
            '    <button class="cc-icon-btn" type="button" id="ccReset" title="开启新对话"><i class="bi bi-arrow-counterclockwise"></i></button>' +
            '    <button class="cc-icon-btn" type="button" id="ccClose" title="关闭"><i class="bi bi-x-lg"></i></button>' +
            '  </div>' +
            '  <div class="cc-tabs" role="tablist">' +
            '    <button class="cc-tab is-active" type="button" data-tab="chat" role="tab"><i class="bi bi-chat-dots-fill"></i><span>对话</span></button>' +
            '    <button class="cc-tab" type="button" data-tab="settings" role="tab"><i class="bi bi-sliders2"></i><span>AI 设置</span></button>' +
            '  </div>' +
            '  <div class="cc-panels">' +
            '    <div class="cc-panel cc-panel-chat" data-panel="chat">' +
            '      <div class="cc-log" id="ccLog" role="log" aria-live="polite"></div>' +
            '      <form class="cc-compose" id="ccForm">' +
            '        <textarea class="cc-input" id="ccInput" rows="1" maxlength="2000" placeholder="输入你的问题，Enter 发送…"></textarea>' +
            '        <button class="cc-send" type="submit" id="ccSend" title="发送"><i class="bi bi-send-fill"></i></button>' +
            '      </form>' +
            '    </div>' +
            '    <div class="cc-panel cc-panel-settings" data-panel="settings" hidden>' +
            '      <div class="cc-set">' +
            '        <div class="cc-set-intro"><i class="bi bi-info-circle"></i> 宠物对话使用独立配置，不影响系统其他 AI 功能；未配置时回退系统默认。</div>' +
            '        <label class="cc-set-label" for="ccsProvider">服务商</label>' +
            '        <select class="cc-set-input" id="ccsProvider"></select>' +
            '        <label class="cc-set-label" for="ccsBaseUrl">Base URL</label>' +
            '        <input class="cc-set-input" id="ccsBaseUrl" type="text" spellcheck="false" placeholder="https://api.openai.com/v1">' +
            '        <label class="cc-set-label" for="ccsApiKey">API Key</label>' +
            '        <div class="cc-set-keyrow">' +
            '          <input class="cc-set-input" id="ccsApiKey" type="password" spellcheck="false" autocomplete="off" placeholder="sk-…（留空则不修改已保存的 Key）">' +
            '          <button class="cc-set-eye" type="button" id="ccsToggleKey" title="显示/隐藏"><i class="bi bi-eye"></i></button>' +
            '        </div>' +
            '        <label class="cc-set-label" for="ccsModel">模型名</label>' +
            '        <input class="cc-set-input" id="ccsModel" type="text" spellcheck="false" placeholder="gpt-4o-mini">' +
            '        <div class="cc-set-actions">' +
            '          <button class="cc-btn cc-btn-ghost" type="button" id="ccsTest"><i class="bi bi-plug"></i> 测试连接</button>' +
            '          <button class="cc-btn cc-btn-primary" type="button" id="ccsSave"><i class="bi bi-check2"></i> 保存</button>' +
            '        </div>' +
            '        <button class="cc-btn-link" type="button" id="ccsReset">清除宠物专属设置，回退系统默认</button>' +
            '        <div class="cc-set-status" id="ccsStatus"></div>' +
            '      </div>' +
            '    </div>' +
            '  </div>' +
            '</div>' +
            '<button class="companion-pet" type="button" id="companionPet" title="点击和 AI 伙伴对话">' +
            '  <img class="cp-sprite" id="companionSprite" src="' + CONFIG.spriteIdle + '" alt="AI 伙伴方大同">' +
            '  <span class="companion-mute-badge"></span>' +
            '</button>';

        document.body.appendChild(wrap);
        state.el = wrap;
        state.bubble = wrap.querySelector('#companionBubble');
        state.pet = wrap.querySelector('#companionPet');
        state.sprite = wrap.querySelector('#companionSprite');
        state.chat = wrap.querySelector('#companionChat');
        state.chatLog = wrap.querySelector('#ccLog');
        state.chatInput = wrap.querySelector('#ccInput');
        state.chatSend = wrap.querySelector('#ccSend');
        probeActions();          // 探测可用动作 GIF
        setStillIfReducedMotion();
        initChat();

        // 点击宠物：打开/关闭 AI 对话框（原静音入口移到对话框内的按钮）
        state.pet.addEventListener('click', toggleChat);

        // 点击关闭气泡
        var closeBtn = state.bubble.querySelector('.cb-close');
        if (closeBtn) closeBtn.addEventListener('click', hideBubble);

        loadMuted();
        renderMuteState();
    }

    function ready() {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', build);
        } else {
            build();
        }
    }

    // ═══════════════════════════════════════════
    // AI 对话
    // ═══════════════════════════════════════════

    function genSessionId() {
        var uuid = (window.crypto && window.crypto.randomUUID)
            ? window.crypto.randomUUID()
            : (Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12));
        return uuid.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 64) || ('s' + Date.now());
    }

    function initChat() {
        try {
            state.chatSessionId = sessionStorage.getItem(CONFIG.sessionKey) || '';
        } catch (e) { state.chatSessionId = ''; }
        if (!/^[A-Za-z0-9_-]{1,64}$/.test(state.chatSessionId)) {
            state.chatSessionId = genSessionId();
            try { sessionStorage.setItem(CONFIG.sessionKey, state.chatSessionId); } catch (e) { /* ignore */ }
        }

        document.querySelector('#ccClose').addEventListener('click', closeChat);
        document.querySelector('#ccSend').addEventListener('click', function (e) { e.preventDefault(); sendChat(); });
        document.querySelector('#ccForm').addEventListener('submit', function (e) { e.preventDefault(); sendChat(); });
        document.querySelector('#ccMute').addEventListener('click', function () {
            setMuted(!state.muted);
            showToast(state.muted ? '提示已静音' : '提示已开启', state.muted ? 'info' : 'success');
        });
        document.querySelector('#ccReset').addEventListener('click', resetChat);

        // ── 页签：对话 / AI 设置 ──
        state.chat.querySelectorAll('.cc-tab').forEach(function (tab) {
            tab.addEventListener('click', function () { switchTab(tab.getAttribute('data-tab')); });
        });
        bindSettings();

        state.chatInput.addEventListener('keydown', function (e) {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendChat();
            }
        });
        // 输入框高度自适应
        state.chatInput.addEventListener('input', autoGrowInput);

        // Esc 关闭对话框
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && state.chatOpen) closeChat();
        });

        appendMessage('assistant', '你好！我是方大同，AI 客户开发系统的智能伙伴。\n关于找客户、查邮箱、写开发信、数据分析等问题，都可以问我～');
    }

    function autoGrowInput() {
        var el = state.chatInput;
        if (!el) return;
        el.style.height = 'auto';
        el.style.height = Math.min(el.scrollHeight, 96) + 'px';
    }

    function toggleChat() {
        if (state.chatOpen) closeChat(); else openChat();
    }

    function openChat() {
        if (!state.chat || state.chatOpen) return;
        state.chatOpen = true;
        state.chat.style.display = '';
        void state.chat.offsetWidth;
        state.chat.classList.add('show');
        hideBubble();
        setTimeout(function () { if (state.chatInput) state.chatInput.focus(); }, 120);
    }

    function closeChat() {
        if (!state.chat) return;
        state.chatOpen = false;
        state.chat.classList.remove('show');
        setTimeout(function () {
            if (!state.chatOpen && state.chat) state.chat.style.display = 'none';
        }, 220);
    }

    // ── Markdown 安全渲染 ──
    // 助手回答会携带检索到的网页内容/客户资料，属于不可信内容，必须先渲染再清洗。
    // marked 负责 Markdown→HTML，DOMPurify 负责剔除 script/onerror/javascript: 等危险内容。
    // 任何一步缺失都安全降级为纯文本（绝不把不可信 HTML 直接塞进页面）。
    function renderMarkdown(text) {
        var raw = text == null ? '' : String(text);
        var lib = window.marked;
        var purify = window.DOMPurify;
        if (!lib || typeof lib.parse !== 'function' || !purify || typeof purify.sanitize !== 'function') {
            var el = document.createElement('div');
            el.textContent = raw;
            return el;
        }
        var html;
        try {
            html = lib.parse(raw, { gfm: true, breaks: true });
            html = purify.sanitize(html, {
                ADD_ATTR: ['target', 'rel'],
                FORBID_TAGS: ['style', 'iframe', 'form', 'object', 'embed'],
                FORBID_ATTR: ['style']
            });
        } catch (e) {
            log('Markdown 渲染失败，降级纯文本：', e);
            var fb = document.createElement('div');
            fb.textContent = raw;
            return fb;
        }
        var wrap = document.createElement('div');
        wrap.className = 'md-ok';
        wrap.innerHTML = html;
        // 所有链接新窗口打开并隔离 opener；仅允许 http/https/相对路径，其余协议去掉
        Array.prototype.forEach.call(wrap.querySelectorAll('a[href]'), function (a) {
            var href = a.getAttribute('href') || '';
            if (!/^(https?:\/\/|\/|#)/i.test(href)) { a.removeAttribute('href'); return; }
            a.setAttribute('target', '_blank');
            a.setAttribute('rel', 'noopener noreferrer');
        });
        return wrap;
    }

    function setBubbleMarkdown(bubble, text) {
        if (!bubble) return;
        bubble.innerHTML = '';
        var rendered = renderMarkdown(text);
        // 仅当 marked + DOMPurify 都可用时 renderMarkdown 返回的元素带 md-ok 标记；
        // 降级纯文本时保留原 white-space:pre-wrap，避免换行丢失。
        if (rendered.classList && rendered.classList.contains('md-ok')) {
            bubble.classList.add('md-rendered');
        } else {
            bubble.classList.remove('md-rendered');
        }
        while (rendered.firstChild) bubble.appendChild(rendered.firstChild);
    }

    function appendMessage(role, content, isError) {
        if (!state.chatLog) return;
        var row = document.createElement('div');
        row.className = 'cc-msg ' + (role === 'user' ? 'cc-msg-user' : 'cc-msg-bot') + (isError ? ' cc-msg-error' : '');
        var bubble = document.createElement('div');
        bubble.className = 'cc-msg-bubble';
        if (role === 'assistant' && !isError) {
            setBubbleMarkdown(bubble, content || '');
        } else {
            bubble.textContent = content || '';
        }
        row.appendChild(bubble);
        state.chatLog.appendChild(row);
        state.chatLog.scrollTop = state.chatLog.scrollHeight;
        return row;
    }

    function setChatBusy(busy) {
        state.chatSending = busy;
        if (state.chatSend) {
            state.chatSend.disabled = busy;
            state.chatSend.innerHTML = busy
                ? '<span class="spinner-border spinner-border-sm" style="width:12px;height:12px;border-width:2px"></span>'
                : '<i class="bi bi-send-fill"></i>';
        }
        if (state.chatInput) state.chatInput.disabled = busy;
        var status = document.querySelector('#ccStatus');
        if (status) status.textContent = busy ? '思考中…' : '在线 · 有问题尽管问';
    }

    function setChatStatus(meta) {
        var status = document.querySelector('#ccStatus');
        if (!status || !meta) return;
        var src = meta.scope === 'companion' ? '宠物专属' : (meta.source === 'user' ? '你的配置' : '系统默认');
        var model = meta.model || '';
        var extra = meta.api_key_set ? '' : ' · 未配置密钥';
        status.textContent = '在线 · ' + src + ' / ' + model + extra;
        status.title = '本次对话使用：' + (meta.provider || '') + ' / ' + model +
            (meta.base_url ? ' @ ' + meta.base_url : '') + '（密钥来源：' + src + '）';
    }

    // ═══════════════════════════════════════════
    // AI 设置页（宠物专属 LLM 配置，独立于主系统）
    // ═══════════════════════════════════════════

    function $id(id) { return document.querySelector(id); }

    function fetchJson(url, opts) {
        return fetch(url, opts).then(function (r) {
            return r.text().then(function (body) {
                var data = null;
                try { data = body ? JSON.parse(body) : null; } catch (e) { data = null; }
                if (!r.ok) {
                    var err = new Error((data && data.detail) || ('HTTP ' + r.status));
                    err.name = 'HttpError';
                    err.status = r.status;
                    err.detail = (data && data.detail) || '';
                    throw err;
                }
                return data || {};
            });
        });
    }

    function switchTab(name) {
        if (!state.chat) return;
        state.activeTab = name;
        state.chat.querySelectorAll('.cc-tab').forEach(function (tab) {
            tab.classList.toggle('is-active', tab.getAttribute('data-tab') === name);
        });
        state.chat.querySelectorAll('.cc-panel').forEach(function (panel) {
            panel.hidden = panel.getAttribute('data-panel') !== name;
        });
        if (name === 'settings') {
            if (!state.settingsLoaded) loadSettings();
            else updateSettingsStatusText();
        } else {
            setTimeout(function () { if (state.chatInput) state.chatInput.focus(); }, 80);
        }
    }

    function bindSettings() {
        var toggle = $id('#ccsToggleKey');
        if (toggle) toggle.addEventListener('click', function () {
            var input = $id('#ccsApiKey');
            if (!input) return;
            var show = input.type === 'password';
            input.type = show ? 'text' : 'password';
            toggle.innerHTML = show ? '<i class="bi bi-eye-slash"></i>' : '<i class="bi bi-eye"></i>';
        });
        var prov = $id('#ccsProvider');
        if (prov) prov.addEventListener('change', onProviderChange);
        ['#ccsBaseUrl', '#ccsModel'].forEach(function (sel) {
            var el = $id(sel);
            if (el) el.addEventListener('input', function () { el.dataset.auto = ''; });
        });
        var save = $id('#ccsSave');
        if (save) save.addEventListener('click', saveSettings);
        var test = $id('#ccsTest');
        if (test) test.addEventListener('click', testSettings);
        var reset = $id('#ccsReset');
        if (reset) reset.addEventListener('click', resetSettings);
    }

    function setSettingsStatus(text, kind) {
        var el = $id('#ccsStatus');
        if (!el) return;
        el.textContent = text || '';
        el.className = 'cc-set-status' + (kind ? ' is-' + kind : '');
    }

    function setSettingsBusy(busy) {
        state.settingsBusy = busy;
        ['#ccsSave', '#ccsTest', '#ccsReset'].forEach(function (sel) {
            var btn = $id(sel);
            if (btn) btn.disabled = busy;
        });
    }

    function renderProviderOptions() {
        var sel = $id('#ccsProvider');
        if (!sel) return;
        var list = state.providerCatalog || [];
        var html = '';
        list.forEach(function (p) {
            if (!p || !p.id) return;
            html += '<option value="' + p.id + '">' + (p.name || p.id) + '</option>';
        });
        sel.innerHTML = html || '<option value="openai">OpenAI</option>';
    }

    function onProviderChange() {
        var sel = $id('#ccsProvider');
        var baseUrl = $id('#ccsBaseUrl');
        var model = $id('#ccsModel');
        if (!sel) return;
        var item = (state.providerCatalog || []).filter(function (p) { return p.id === sel.value; })[0];
        if (!item) return;
        if (baseUrl && (!baseUrl.value.trim() || baseUrl.dataset.auto === '1')) {
            baseUrl.value = item.base_url || '';
            baseUrl.dataset.auto = '1';
        }
        if (model && (!model.value.trim() || model.dataset.auto === '1')) {
            model.value = item.default_model || (item.models && item.models[0]) || '';
            model.dataset.auto = '1';
        }
    }

    function updateSettingsStatusText(effective) {
        effective = effective || state.lastEffective;
        if (!effective) return;
        var src = effective.scope === 'companion' ? '宠物专属' :
            (effective.source === 'user' ? '用户主配置' : '系统默认');
        setSettingsStatus('当前生效：' + src + ' · ' + (effective.provider || '') + ' / ' +
            (effective.model || '') + (effective.api_key_set ? '' : ' · 未配置密钥'),
            effective.api_key_set ? 'info' : 'warn');
    }

    function loadSettings() {
        setSettingsStatus('加载中…', 'info');
        var providersReq = state.providerCatalog
            ? Promise.resolve()
            : fetchJson(CONFIG.llmProvidersEndpoint).then(function (data) {
                state.providerCatalog = (data && data.providers) || [];
            });
        Promise.all([providersReq, fetchJson(CONFIG.llmConfigEndpoint)])
            .then(function (res) {
                var data = res[1] || {};
                var cfg = data.config || {};
                var defaults = data.defaults || {};
                renderProviderOptions();
                var sel = $id('#ccsProvider');
                if (sel) {
                    sel.value = cfg.provider || defaults.provider || 'openai';
                    if (!sel.value) sel.selectedIndex = 0;
                }
                var baseUrl = $id('#ccsBaseUrl');
                var model = $id('#ccsModel');
                var key = $id('#ccsApiKey');
                if (baseUrl) { baseUrl.value = cfg.base_url || ''; baseUrl.dataset.auto = ''; baseUrl.placeholder = defaults.base_url || 'https://api.openai.com/v1'; }
                if (model) { model.value = cfg.default_model || ''; model.dataset.auto = ''; model.placeholder = defaults.model || 'gpt-4o-mini'; }
                if (key) {
                    key.value = '';
                    key.placeholder = cfg.api_key_set
                        ? '已保存（' + (cfg.api_key || '••••') + '），留空则不修改'
                        : 'sk-…（必填）';
                }
                state.settingsLoaded = true;
                state.lastEffective = data.effective || null;
                updateSettingsStatusText(data.effective);
                if (data.effective) setChatStatus(data.effective);
            })
            .catch(function (err) {
                state.settingsLoaded = false;
                setSettingsStatus(describeFetchError(err), 'error');
            });
    }

    function collectSettingsBody() {
        var body = {
            provider: (($id('#ccsProvider') || {}).value || '').trim(),
            base_url: (($id('#ccsBaseUrl') || {}).value || '').trim(),
            model: (($id('#ccsModel') || {}).value || '').trim()
        };
        var keyEl = $id('#ccsApiKey');
        var key = keyEl ? keyEl.value.trim() : '';
        if (key) body.api_key = key;
        return body;
    }

    function applySettingsData(data) {
        if (!data) return;
        var cfg = data.config || {};
        var key = $id('#ccsApiKey');
        if (key) {
            key.value = '';
            key.placeholder = cfg.api_key_set
                ? '已保存（' + (cfg.api_key || '••••') + '），留空则不修改'
                : 'sk-…（必填）';
        }
        state.lastEffective = data.effective || state.lastEffective;
        if (data.effective) {
            setChatStatus(data.effective);
            updateSettingsStatusText(data.effective);
        }
    }

    function saveSettings() {
        if (state.settingsBusy) return;
        setSettingsBusy(true);
        setSettingsStatus('保存中…', 'info');
        fetchJson(CONFIG.llmConfigEndpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify(collectSettingsBody())
        }).then(function (data) {
            setSettingsBusy(false);
            state.settingsLoaded = true;
            applySettingsData(data);
            if (typeof showToast === 'function') showToast('AI 宠物设置已保存', 'success');
        }).catch(function (err) {
            setSettingsBusy(false);
            setSettingsStatus(describeFetchError(err), 'error');
        });
    }

    function testSettings() {
        if (state.settingsBusy) return;
        setSettingsBusy(true);
        setSettingsStatus('测试连接中…', 'info');
        fetchJson(CONFIG.llmTestEndpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify(collectSettingsBody())
        }).then(function (data) {
            setSettingsBusy(false);
            if (data && data.success) setSettingsStatus('✓ ' + (data.message || '连接成功'), 'ok');
            else setSettingsStatus((data && data.message) || '连接失败，请检查参数', 'error');
        }).catch(function (err) {
            setSettingsBusy(false);
            setSettingsStatus(describeFetchError(err), 'error');
        });
    }

    function resetSettings() {
        if (state.settingsBusy) return;
        if (!window.confirm('确定清除宠物专属设置，回退到系统默认吗？')) return;
        setSettingsBusy(true);
        setSettingsStatus('清除中…', 'info');
        fetchJson(CONFIG.llmConfigEndpoint, { method: 'DELETE', credentials: 'same-origin' })
            .then(function (data) {
                setSettingsBusy(false);
                applySettingsData(data);
                state.settingsLoaded = false;
                loadSettings();
                if (typeof showToast === 'function') showToast((data && data.message) || '已回退系统默认', 'info');
            })
            .catch(function (err) {
                setSettingsBusy(false);
                setSettingsStatus(describeFetchError(err), 'error');
            });
    }

    // 把请求层失败翻译成用户能看懂、能据此行动的原因
    function describeFetchError(err) {
        if (err && err.name === 'HttpError') {
            var s = err.status;
            var d = err.detail || '';
            if (s === 401) return '登录状态已失效，请重新登录后再使用 AI 对话。';
            if (s === 404) return '对话接口不存在（404）：服务器上的程序版本较旧，请让管理员按 deploy.sh 重新部署（git pull 后重建容器），再试一次。';
            if (s === 429) return '请求太频繁或额度受限（429），请稍等片刻再发送。';
            if (s >= 500) return '服务器暂时出错（' + s + '），请稍后重试；若持续出现请查看服务日志。';
            return '请求失败（HTTP ' + s + '）' + (d ? '：' + d : '，请稍后重试。');
        }
        if (err && err.name === 'AbortError') return '等待 AI 回复超时（已等待约 3 分钟）。免费模型可能较慢，请稍后重试或到「AI 设置」换用更快的模型。';
        if (err && err.message && err.message.indexOf('流式读取') >= 0) return '当前浏览器不支持流式读取，请升级到较新的浏览器。';
        return '网络似乎开小差了（无法连接服务器或连接中断），请检查网络后重试。';
    }

    function sendChat() {
        if (!state.chatInput || state.chatSending) return;
        var text = state.chatInput.value.trim();
        if (!text) return;

        appendMessage('user', text);
        state.chatHistory.push({ role: 'user', content: text });
        state.chatInput.value = '';
        autoGrowInput();
        setChatBusy(true);

        var answerEl = appendMessage('assistant', '');
        var answerBubble = answerEl ? answerEl.querySelector('.cc-msg-bubble') : null;
        if (answerBubble) answerBubble.innerHTML = '<span class="cc-typing"><i></i><i></i><i></i></span>';
        var answerText = '';
        var startedTyping = false;

        var controller = ('AbortController' in window) ? new AbortController() : null;
        // 前端硬超时需大于后端总时长上限（默认 180s），否则会在后端返回前先掐断流式响应。
        // 后端超时由 COMPANION_CHAT_TIMEOUT 控制；如调大后端值，这里也要相应调大。
        var CHAT_TIMEOUT_MS = 200000;
        var timeout = setTimeout(function () { if (controller) controller.abort(); }, CHAT_TIMEOUT_MS);
        var opts = {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: state.chatSessionId, message: text })
        };
        if (controller) opts.signal = controller.signal;

        function finish(errOccurred) {
            clearTimeout(timeout);
            setChatBusy(false);
            if (!answerEl || !answerBubble) return;
            if (!startedTyping && !errOccurred) {
                // 没有任何增量：保留占位提示
                answerBubble.textContent = '（未收到回复内容）';
            }
            if (state.chatInput) state.chatInput.focus();
        }

        fetch(CONFIG.chatStreamEndpoint, opts)
            .then(function (r) {
                if (!r.ok) {
                    // 读取后端返回的错误体（FastAPI 的 {"detail": "..."}），带上状态码
                    return r.text().then(function (body) {
                        var detail = '';
                        try { detail = JSON.parse(body).detail || ''; } catch (e) { detail = String(body || '').slice(0, 160); }
                        var err = new Error(detail || ('HTTP ' + r.status));
                        err.name = 'HttpError';
                        err.status = r.status;
                        err.detail = detail;
                        throw err;
                    });
                }
                if (!r.body || !r.body.getReader) throw new Error('浏览器不支持流式读取');
                var reader = r.body.getReader();
                var decoder = new TextDecoder('utf-8');
                var buffer = '';

                function handleEvent(block) {
                    var eventName = 'message';
                    var dataLines = [];
                    block.split('\n').forEach(function (line) {
                        if (line.indexOf('event:') === 0) eventName = line.slice(6).trim();
                        else if (line.indexOf('data:') === 0) dataLines.push(line.slice(5).trim());
                    });
                    if (!dataLines.length) return;
                    var data = null;
                    try { data = JSON.parse(dataLines.join('\n')); } catch (e) { return; }

                    if (eventName === 'meta') {
                        if (data && data.meta) setChatStatus(data.meta);
                    } else if (eventName === 'delta') {
                        if (!startedTyping && answerBubble) {
                            answerBubble.textContent = '';
                            startedTyping = true;
                        }
                        answerText += (data && data.text) || '';
                        // 打字过程保持纯文本，避免 ** / ``` 等半成品标记闪烁；done 时统一渲染 Markdown
                        if (answerBubble) answerBubble.textContent = answerText;
                        if (state.chatLog) state.chatLog.scrollTop = state.chatLog.scrollHeight;
                    } else if (eventName === 'done') {
                        if (data && data.meta) setChatStatus(data.meta);
                        var finalText = answerText.trim();
                        if (finalText) {
                            state.chatHistory.push({ role: 'assistant', content: finalText });
                            setBubbleMarkdown(answerBubble, finalText);
                        }
                        finish(false);
                    } else if (eventName === 'error') {
                        var reason = (data && (data.reason || data.detail)) || 'AI 回复失败。';
                        if (answerBubble) answerBubble.textContent = reason;
                        if (answerEl) answerEl.classList.add('cc-msg-error');
                        finish(true);
                    }
                }

                function pump() {
                    return reader.read().then(function (res) {
                        if (res.done) {
                            buffer += decoder.decode();
                            // 流结束仍未收到 done/error：按已收到的文本收尾
                            var blocks = buffer.split('\n\n');
                            blocks.forEach(function (b) { if (b.trim()) handleEvent(b); });
                            if (answerText.trim()) {
                                state.chatHistory.push({ role: 'assistant', content: answerText.trim() });
                            }
                            finish(false);
                            return;
                        }
                        buffer += decoder.decode(res.value, { stream: true });
                        var parts = buffer.split('\n\n');
                        buffer = parts.pop();
                        parts.forEach(function (b) { if (b.trim()) handleEvent(b); });
                        return pump();
                    });
                }
                return pump();
            })
            .catch(function (err) {
                clearTimeout(timeout);
                setChatBusy(false);
                var msg = describeFetchError(err);
                if (answerBubble) answerBubble.textContent = msg;
                if (answerEl) answerEl.classList.add('cc-msg-error');
                log('对话请求失败：', err && err.name, err && err.status, err && err.message);
            });
    }

    function resetChat() {
        state.chatHistory = [];
        if (state.chatLog) state.chatLog.innerHTML = '';
        appendMessage('assistant', '已开启新对话。有什么可以帮你的吗？');
        var oldSessionId = state.chatSessionId;
        state.chatSessionId = genSessionId();
        try { sessionStorage.setItem(CONFIG.sessionKey, state.chatSessionId); } catch (e) { /* ignore */ }
        // 通知服务端清空旧会话（fire-and-forget，失败不影响前端）
        fetch(CONFIG.chatResetEndpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: oldSessionId })
        }).catch(function () { /* ignore */ });
        if (state.chatInput) state.chatInput.focus();
    }

    // ── 人物动作序列 ──
    // 启动时探测各动作 GIF 是否存在（HEAD 请求）。只有 idle 时也能正常工作：
    // 缺失的动作一律回退到 idle，不会播放 broken image。
    function probeActions() {
        state.actionReady = { idle: true };
        Object.keys(CONFIG.actionMap).forEach(function (mood) {
            var url = CONFIG.actionMap[mood];
            var probe = new Image();
            probe.onload = function () { state.actionReady[mood] = true; };
            probe.onerror = function () { state.actionReady[mood] = false; };
            probe.src = url;
        });
    }

    function prefersReducedMotion() {
        try { return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches; }
        catch (e) { return false; }
    }

    function setStillIfReducedMotion() {
        if (!state.sprite) return;
        if (prefersReducedMotion()) state.sprite.src = CONFIG.spriteStill;
    }

    // 播放情绪动作：可用则切换 GIF 并临时置为当前动作，超时后回到 idle。
    // 切换 src 会让 GIF 从头播放，保证每次反馈动作都从第一帧开始、衔接干净。
    function setMood(mood) {
        if (!state.el || !mood) return;
        state.el.setAttribute('data-mood', mood || 'idle');
        if (!state.sprite) return;

        var src = CONFIG.spriteIdle;
        var isAction = false;
        if (!prefersReducedMotion() && mood !== 'idle' && state.actionReady[mood] === true) {
            src = CONFIG.actionMap[mood];
            isAction = true;
        }
        if (state.currentAction !== src) {
            state.sprite.src = src;
            state.currentAction = src;
        }
        clearTimeout(state.actionTimer);
        if (isAction) {
            state.actionTimer = setTimeout(function () {
                if (state.sprite && state.currentAction !== CONFIG.spriteIdle) {
                    state.sprite.src = CONFIG.spriteIdle;
                    state.currentAction = CONFIG.spriteIdle;
                }
            }, CONFIG.actionMs);
        }
    }

    function typeText(text) {
        clearTyping();
        var textEl = state.bubble.querySelector('.cb-text');
        textEl.innerHTML = '';
        var caret = document.createElement('span');
        caret.className = 'cb-caret';
        textEl.appendChild(caret);

        var chars = Array.from(text || '');
        var i = 0;
        state.typingTimer = setInterval(function () {
            if (i >= chars.length) {
                clearTyping();
                if (caret.parentNode) caret.parentNode.removeChild(caret);
                return;
            }
            textEl.insertBefore(document.createTextNode(chars[i]), caret);
            i++;
        }, CONFIG.typeMs);
    }

    function clearTyping() {
        if (state.typingTimer) { clearInterval(state.typingTimer); state.typingTimer = null; }
    }

    function showThinking() {
        if (!state.bubble) return;
        var textEl = state.bubble.querySelector('.cb-text');
        textEl.innerHTML = '<span class="companion-thinking"><i></i><i></i><i></i></span>';
        state.bubble.style.display = '';
        // 强制重排后添加 class，确保过渡动画生效
        void state.bubble.offsetWidth;
        state.bubble.classList.add('show');
    }

    function showBubble(text, mood) {
        if (!state.bubble) return;
        setMood(mood);
        typeText(text);
        state.bubble.style.display = '';
        void state.bubble.offsetWidth;
        state.bubble.classList.add('show');

        clearTimeout(state.hideTimer);
        state.hideTimer = setTimeout(hideBubble, Math.max(2200, CONFIG.showMs + (text ? text.length : 0) * CONFIG.typeMs));
    }

    function hideBubble() {
        clearTimeout(state.hideTimer);
        clearTyping();
        if (!state.bubble) return;
        state.bubble.classList.remove('show');
        setTimeout(function () {
            if (!state.bubble.classList.contains('show')) state.bubble.style.display = 'none';
        }, 350);
    }

    // ── 网络请求 ──
    function fetchFeedback(item) {
        if (state.inFlight) return;
        state.inFlight = true;

        var controller = ('AbortController' in window) ? new AbortController() : null;
        var timeout = setTimeout(function () { if (controller) controller.abort(); }, 9000);

        var opts = {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ event: item.event, context: item.context || {} })
        };
        if (controller) opts.signal = controller.signal;

        fetch(CONFIG.apiEndpoint, opts)
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) {
                clearTimeout(timeout);
                state.inFlight = false;
                if (data && data.text) {
                    showBubble(data.text, data.mood || item.event);
                    state.lastEmitAt = Date.now();
                } else {
                    hideBubble(); // 无文案则静默
                }
                scheduleNext(CONFIG.minGapMs);
            })
            .catch(function (err) {
                clearTimeout(timeout);
                state.inFlight = false;
                hideBubble();
                log('请求失败，静默跳过：', err && err.name);
                scheduleNext(1500);   // 失败后稍快重试队列，但不立即
            });
    }

    // ── 调度 ──
    function scheduleNext(delayMs) {
        clearTimeout(state.timer);
        state.timer = setTimeout(drainQueue, Math.max(0, delayMs || 0));
    }

    function drainQueue() {
        if (state.inFlight || !state.queue.length) return;
        if (state.muted || document.hidden || inQuietHours()) {
            // 不打扰：丢弃过期队列，避免堆积
            state.queue.length = 0;
            hideBubble();
            return;
        }
        var now = Date.now();
        var gap = now - state.lastEmitAt;
        if (gap < CONFIG.minGapMs) {
            scheduleNext(CONFIG.minGapMs - gap);
            return;
        }
        var item = state.queue.shift();
        showThinking();
        fetchFeedback(item);
    }

    // ── 公开 API ──
    function emit(event, context) {
        try {
            if (!event) return;
            build();  // 确保 DOM 就绪（防御性）
            if (state.muted || document.hidden || inQuietHours()) return;

            var now = Date.now();
            // 同一事件去重
            if (now - (state.lastEventAt[event] || 0) < CONFIG.dedupeMs) return;
            state.lastEventAt[event] = now;

            // 队列上限，防止极端情况堆积
            if (state.queue.length >= 3) state.queue.shift();
            state.queue.push({ event: event, context: context || {} });

            // 若当前无请求且已过最小间隔，尽快消费；否则交由上一次请求的 then 调度
            if (!state.inFlight) scheduleNext(Math.max(0, CONFIG.minGapMs - (now - state.lastEmitAt)));
        } catch (e) {
            log('emit 异常（已忽略）：', e);
        }
    }

    // 便捷：页面切换等无意义操作不接入，仅供业务事件调用
    window.AICompanion = {
        emit: emit,
        setMuted: setMuted,
        isMuted: function () { return state.muted; },
        openChat: openChat,
        closeChat: closeChat,
        toggleChat: toggleChat
    };
    // 简短别名，方便各业务脚本调用
    window.petEmit = emit;

    ready();
})();
