/* ============================================================
   AI 伙伴（Companion）—— 全局事件总线 + 悬浮窗控制器

   设计原则：
   1. 全局可用：挂载到 window.AICompanion.emit(event, context)，所有页面（继承 base.html）可调用。
   2. 只反馈关键事件：事件类型由后端白名单约束；前端不拦截页面切换等无意义操作。
   3. 不打扰：
      - 全局最小间隔（默认 6s），高频事件排队合并
      - 同一事件去重（默认 20s 内不重复）
      - 静默时段（默认 23:00-07:00 不弹出）
      - 用户可点击宠物静音/恢复（localStorage 持久化）
      - 页面隐藏(document.hidden)时不弹出
      - 气泡 5s 自动收起，可手动关闭
   4. 文案动态：全部来自 AI API，前端不写死话术；请求失败则静默跳过。
   ============================================================ */
(function () {
    'use strict';

    var CONFIG = {
        apiEndpoint: '/api/companion/react',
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
        actionTimer: null        // 动作回到 idle 的定时器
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
        if (state.pet) state.pet.title = state.muted ? 'AI 伙伴已静音，点击恢复' : 'AI 伙伴在线，点击静音';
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
            '<button class="companion-pet" type="button" id="companionPet">' +
            '  <img class="cp-sprite" id="companionSprite" src="' + CONFIG.spriteIdle + '" alt="AI 伙伴方大同">' +
            '  <span class="companion-mute-badge"></span>' +
            '</button>';

        document.body.appendChild(wrap);
        state.el = wrap;
        state.bubble = wrap.querySelector('#companionBubble');
        state.pet = wrap.querySelector('#companionPet');
        state.sprite = wrap.querySelector('#companionSprite');
        probeActions();          // 探测可用动作 GIF
        setStillIfReducedMotion();

        // 点击宠物：静音/恢复
        state.pet.addEventListener('click', function () {
            setMuted(!state.muted);
            showToast(state.muted ? 'AI 伙伴已静音' : 'AI 伙伴已开启', state.muted ? 'info' : 'success');
        });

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
        isMuted: function () { return state.muted; }
    };
    // 简短别名，方便各业务脚本调用
    window.petEmit = emit;

    ready();
})();
