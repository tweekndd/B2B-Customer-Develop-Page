/**
 * 数据同步页面 - 交互逻辑
 * 提供导出、导入、备份、恢复的一键操作
 * V4.6
 */
(function() {
'use strict';

// ─── 页面初始化 ───
document.addEventListener('DOMContentLoaded', () => {
    refreshStatus();
    loadBackups();
});

// ─── 刷新状态 ───
async function refreshStatus() {
    const btn = document.querySelector('.top-bar-right .btn');
    if (btn) btn.innerHTML = '<i class="bi bi-arrow-clockwise"></i> 刷新中...';

    try {
        // 获取统计
        const statsResp = await fetch('/api/stats');
        if (statsResp.ok) {
            const stats = await statsResp.json();
            document.getElementById('statCustomers').textContent = stats.total ?? '-';
            document.getElementById('statAnalyzed').textContent = stats.analyzed ?? '-';
        }

        // 获取数据库大小
        const dbResp = await fetch('/api/sync/backups');
        if (dbResp.ok) {
            const data = await dbResp.json();
            document.getElementById('statBackups').textContent = data.backups.length;
        }

        // 获取 DB 文件大小（后台无直接接口时显示备份目录信息）
        document.getElementById('statDbSize').textContent = '运行中';

    } catch (e) {
        console.warn('状态刷新失败:', e);
    } finally {
        if (btn) btn.innerHTML = '<i class="bi bi-arrow-clockwise"></i> 刷新';
    }
}

// ─── 导出 ───
function toggleExportMode() {
    const info = document.getElementById('exportInfo');
    if (document.getElementById('fullExport').checked) {
        info.textContent = '完整导出模式：文件可能达几十 MB，导入时容易超时';
    } else {
        info.textContent = '';
    }
}

async function doExport() {
    const btn = document.getElementById('btnExport');
    const info = document.getElementById('exportInfo');
    const result = document.getElementById('exportResult');

    const fullMode = document.getElementById('fullExport').checked;

    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> 正在导出...';
    info.textContent = '';
    result.style.display = 'none';

    try {
        const resp = await fetch('/api/sync/export' + (fullMode ? '?mode=full' : ''));
        if (!resp.ok) throw new Error(`服务器错误: ${resp.status}`);

        const data = await resp.json();
        const stats = data.stats || {};
        const blob = new Blob(
            [JSON.stringify(data, null, 2)],
            { type: 'application/json' }
        );

        // 触发下载
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `trade_data_export_${formatDate()}.json`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);

        // 显示成功
        // V7.0：手工维护数据块统计
        const manualStats = [
            ['社交主页', stats.social_profiles],
            ['状态历史', stats.status_history],
            ['跟进待办', stats.todos],
            ['发信记录', stats.email_activities],
            ['外联草稿', stats.outreach_drafts],
            ['退订名单', stats.blacklist],
        ].filter(([, v]) => v !== undefined)
         .map(([k, v]) => `${k} ${v}`).join(' · ');

        result.className = 'results-box success';
        result.innerHTML = `
            <i class="bi bi-check-circle-fill me-1"></i>
            导出成功！
            共 <strong>${stats.customers ?? 0}</strong> 个客户，
            <strong>${stats.search_tasks ?? 0}</strong> 个搜索任务，
            缓存 ${(stats.search_cache ?? 0) + (stats.website_cache ?? 0) + (stats.analysis_cache ?? 0)} 条
            ${manualStats ? `<br><small class="text-secondary">跟进数据：${manualStats}</small>` : ''}
            ${stats.truncated_cache ? '<br><small class="text-secondary">已使用瘦身模式（缓存限量、不含官网原文），导入更快</small>' : ''}
        `;
        result.style.display = 'block';
        info.textContent = `${(blob.size / 1024).toFixed(1)} KB`;

    } catch (e) {
        result.className = 'results-box error';
        result.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i> 导出失败: ${e.message}`;
        result.style.display = 'block';
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-download me-1"></i> 导出数据';
    }
}

// ─── 导入（V7.1：流式上传 + 后台任务 + SSE 进度）───
let currentImportJobId = null;
let currentImportSource = null;
let importEventSource = null;

function fmtMB(bytes) {
    return (bytes / 1024 / 1024).toFixed(1) + ' MB';
}

function resetImportUI() {
    const btn = document.getElementById('btnImport');
    btn.disabled = false;
    btn.innerHTML = '<i class="bi bi-upload me-1"></i> 选择文件并导入';
    document.getElementById('importProgressPanel').style.display = 'none';
    document.getElementById('btnCancelImport').style.display = 'none';
    document.getElementById('btnRetryImport').style.display = 'none';
}

function setImportPhase(label, pct) {
    document.getElementById('importPhaseLabel').textContent = label;
    document.getElementById('importPct').textContent = pct + '%';
    const bar = document.getElementById('importProgressBar');
    bar.style.width = pct + '%';
    bar.setAttribute('aria-valuenow', pct);
}

function closeImportStream() {
    if (importEventSource) {
        importEventSource.close();
        importEventSource = null;
    }
}

async function doImport(input) {
    const file = input.files[0];
    if (!file) return;

    const btn = document.getElementById('btnImport');
    const info = document.getElementById('importInfo');
    const result = document.getElementById('importResult');

    // 前端预检：仅 json 且不超过上限（默认 200MB，与后端一致）
    if (!file.name.toLowerCase().endsWith('.json')) {
        alert('仅支持 .json 同步文件');
        input.value = '';
        return;
    }
    if (file.size > 200 * 1024 * 1024) {
        alert('文件超过 200MB 上限，请改用瘦身模式重新导出');
        input.value = '';
        return;
    }

    const confirmMsg =
        `即将导入文件: ${file.name}\n` +
        `文件大小: ${fmtMB(file.size)}\n\n` +
        `文件将流式上传到服务器，由后台任务分批导入。\n` +
        `期间可查看实时进度、可取消；失败后可重试（自动跳过已导入数据）。\n` +
        `确定继续吗？`;
    if (!confirm(confirmMsg)) {
        input.value = '';
        return;
    }

    closeImportStream();
    currentImportJobId = null;
    currentImportSource = null;
    result.style.display = 'none';
    info.textContent = fmtMB(file.size);
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> 上传中...';

    document.getElementById('importProgressPanel').style.display = 'block';
    document.getElementById('importUploadRow').style.display = 'flex';
    document.getElementById('uploadProgressBar').style.width = '0%';
    document.getElementById('uploadPct').textContent = '上传 0%';
    setImportPhase('上传文件', 0);
    document.getElementById('btnCancelImport').style.display = 'none';
    document.getElementById('btnRetryImport').style.display = 'none';

    try {
        // 1) XHR 流式上传：拿真实上传进度（fetch 无上传进度事件）
        const uploadResp = await new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open('POST', '/api/sync/import/upload');
            xhr.upload.onprogress = (e) => {
                if (e.lengthComputable) {
                    const pct = Math.round(e.loaded / e.total * 100);
                    document.getElementById('uploadProgressBar').style.width = pct + '%';
                    document.getElementById('uploadPct').textContent = `上传 ${pct}%`;
                }
            };
            xhr.onload = () => {
                if (xhr.status >= 200 && xhr.status < 300) {
                    try { resolve(JSON.parse(xhr.responseText)); }
                    catch (e) { reject(new Error('上传响应解析失败')); }
                } else {
                    let detail = `服务器错误: ${xhr.status}`;
                    try { detail = JSON.parse(xhr.responseText).detail || detail; } catch (e) {}
                    reject(new Error(detail));
                }
            };
            xhr.onerror = () => reject(new Error('网络错误，上传失败'));
            const fd = new FormData();
            fd.append('file', file);
            xhr.send(fd);
        });

        currentImportJobId = uploadResp.job_id;
        document.getElementById('importUploadRow').style.display = 'none';
        setImportPhase('任务已排队', 0);
        document.getElementById('btnCancelImport').style.display = 'inline-block';
        btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> 后台导入中...';

        // 2) SSE 监听后台导入进度
        watchImportProgress(currentImportJobId);

    } catch (e) {
        result.className = 'results-box error';
        result.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i> 上传失败: ${e.message}`;
        result.style.display = 'block';
        resetImportUI();
        input.value = '';
    }
}

function watchImportProgress(jobId) {
    closeImportStream();
    const result = document.getElementById('importResult');
    const btn = document.getElementById('btnImport');

    const es = new EventSource(`/api/sync/import/stream/${jobId}`);
    importEventSource = es;

    es.addEventListener('progress', (ev) => {
        const d = JSON.parse(ev.data);
        setImportPhase(d.phase_label || d.phase, d.progress_pct || 0);
    });

    es.addEventListener('done', (ev) => {
        const d = JSON.parse(ev.data);
        closeImportStream();
        resetImportUI();

        if (d.phase === 'cancelled') {
            result.className = 'results-box';
            result.innerHTML = `<i class="bi bi-info-circle me-1"></i> 导入已取消`;
        } else if (d.phase === 'failed') {
            result.className = 'results-box error';
            result.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i> 导入失败: ${d.error_message || '未知错误'}`;
            document.getElementById('btnRetryImport').style.display = 'inline-block';
        } else {
            const imp = d.stats || {};
            result.className = 'results-box success';
            result.innerHTML = `
                <i class="bi bi-check-circle-fill me-1"></i>
                导入完成！新增客户 <strong>${imp.customers ?? 0}</strong> 个，
                跳过重复 <strong>${imp.customers_skipped ?? 0}</strong> 个，
                合并更新 <strong>${imp.customers_merged ?? 0}</strong> 个，
                任务 <strong>${imp.search_tasks ?? 0}</strong> 个
                ${(imp.status_history || imp.todos || imp.email_activities || imp.outreach_drafts)
                  ? `<br><small class="text-secondary">跟进数据：状态历史 ${imp.status_history ?? 0} · 待办 ${imp.todos ?? 0} · 发信 ${imp.email_activities ?? 0} · 草稿 ${imp.outreach_drafts ?? 0} · 黑名单 ${imp.blacklist ?? 0}</small>`
                  : ''}
            `;
            if (typeof petEmit === 'function') {
                petEmit('import_completed', { count: imp.customers ?? 0, source: '数据同步' });
            }
        }
        result.style.display = 'block';
        refreshStatus();
    });

    es.onerror = () => {
        // SSE 断开时降级轮询一次终态，避免界面永久卡住
        closeImportStream();
        if (!currentImportJobId) return;
        fetch(`/api/sync/import/job/${currentImportJobId}`)
            .then(r => r.ok ? r.json() : null)
            .then(d => {
                if (!d) return;
                if (['done', 'failed', 'cancelled'].includes(d.phase)) {
                    setImportPhase(d.phase_label, d.progress_pct);
                    resetImportUI();
                    const result = document.getElementById('importResult');
                    if (d.phase === 'failed') {
                        result.className = 'results-box error';
                        result.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i> 导入失败: ${d.error_message || ''}`;
                        document.getElementById('btnRetryImport').style.display = 'inline-block';
                    } else if (d.phase === 'cancelled') {
                        result.className = 'results-box';
                        result.innerHTML = `<i class="bi bi-info-circle me-1"></i> 导入已取消`;
                    } else {
                        const imp = d.stats || {};
                        result.className = 'results-box success';
                        result.innerHTML = `<i class="bi bi-check-circle-fill me-1"></i> 导入完成！新增客户 <strong>${imp.customers ?? 0}</strong> 个`;
                    }
                    result.style.display = 'block';
                    refreshStatus();
                } else {
                    // 未结束则重连
                    watchImportProgress(jobId);
                }
            })
            .catch(() => {});
    };
}

async function cancelImport() {
    if (!currentImportJobId) return;
    if (!confirm('确定取消本次导入？已完成的部分会保留，可稍后重试。')) return;
    try {
        const resp = await fetch(`/api/sync/import/cancel/${currentImportJobId}`, { method: 'POST' });
        if (!resp.ok) throw new Error(`取消失败: ${resp.status}`);
        document.getElementById('importPhaseLabel').textContent = '取消请求已提交，正在停止…';
        document.getElementById('btnCancelImport').style.display = 'none';
    } catch (e) {
        alert(e.message);
    }
}

async function retryImport() {
    if (!currentImportJobId) return;
    try {
        const resp = await fetch(`/api/sync/import/retry/${currentImportJobId}`, { method: 'POST' });
        if (!resp.ok) {
            const d = await resp.json().catch(() => ({}));
            throw new Error(d.detail || `重试失败: ${resp.status}`);
        }
        const data = await resp.json();
        const result = document.getElementById('importResult');
        result.style.display = 'none';
        document.getElementById('importProgressPanel').style.display = 'block';
        document.getElementById('btnRetryImport').style.display = 'none';
        setImportPhase('任务已重新排队', 0);
        watchImportProgress(data.job_id);
    } catch (e) {
        alert(e.message);
    }
}

// ─── 备份 ───
async function doBackup() {
    const btn = document.getElementById('btnBackup');
    const info = document.getElementById('backupInfo');
    const result = document.getElementById('backupResult');

    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> 正在备份...';
    info.textContent = '';
    result.style.display = 'none';

    try {
        const resp = await fetch('/api/sync/backup', { method: 'POST' });
        if (!resp.ok) {
            const errData = await resp.json().catch(() => ({}));
            throw new Error(errData.detail || `服务器错误: ${resp.status}`);
        }

        const data = await resp.json();

        result.className = 'results-box success';
        result.innerHTML = `
            <i class="bi bi-check-circle-fill me-1"></i>
            备份成功！文件: <code>${data.file}</code> (${data.size_str})
        `;
        result.style.display = 'block';
        info.textContent = data.size_str;

        // 刷新备份列表
        loadBackups();
        refreshStatus();

    } catch (e) {
        result.className = 'results-box error';
        result.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i> 备份失败: ${e.message}`;
        result.style.display = 'block';
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-save2 me-1"></i> 立即备份';
    }
}

// ─── 加载备份列表 ───
async function loadBackups() {
    const select = document.getElementById('restoreSelect');
    const tbody = document.getElementById('backupsBody');
    const btn = document.getElementById('btnRefreshBackups');

    btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
    const prevSelected = select.value;

    try {
        const resp = await fetch('/api/sync/backups');
        if (!resp.ok) throw new Error(`服务器错误: ${resp.status}`);

        const data = await resp.json();
        const backups = data.backups || [];

        // 更新下拉框
        const currentSelection = select.value;
        select.innerHTML = '<option value="">-- 选择备份文件 --</option>';
        if (backups.length === 0) {
            select.innerHTML = '<option value="">-- 暂无备份 --</option>';
            document.getElementById('btnRestore').disabled = true;
        } else {
            backups.forEach(b => {
                const opt = document.createElement('option');
                opt.value = b.name;
                opt.textContent = `${b.name} (${b.size_str}, ${b.modified})`;
                select.appendChild(opt);
            });
            // 恢复之前的选中
            if (currentSelection && [...select.options].some(o => o.value === currentSelection)) {
                select.value = currentSelection;
            }
            document.getElementById('btnRestore').disabled = !select.value;
        }

        // 更新表格
        if (backups.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="4" class="text-center text-secondary py-4">
                        <i class="bi bi-inbox me-2"></i>暂无备份，点击"立即备份"创建
                    </td>
                </tr>
            `;
        } else {
            tbody.innerHTML = backups.map(b => `
                <tr>
                    <td><code>${b.name}</code></td>
                    <td>${b.size_str}</td>
                    <td>${b.modified}</td>
                    <td>
                        <button class="btn btn-sm btn-outline-danger" onclick="confirmRestore('${b.name}')">
                            <i class="bi bi-arrow-counterclockwise"></i> 恢复
                        </button>
                    </td>
                </tr>
            `).join('');
        }

    } catch (e) {
        tbody.innerHTML = `
            <tr>
                <td colspan="4" class="text-center text-danger py-4">
                    <i class="bi bi-exclamation-circle me-2"></i>加载失败: ${e.message}
                </td>
            </tr>
        `;
    } finally {
        btn.innerHTML = '<i class="bi bi-arrow-clockwise"></i>';
    }
}

// ─── 恢复（从下拉框） ───
async function doRestore() {
    const select = document.getElementById('restoreSelect');
    const name = select.value;
    if (!name) return;
    confirmRestore(name);
}

// ─── 恢复（通用） ───
async function confirmRestore(name) {
    const result = document.getElementById('restoreResult');
    result.style.display = 'none';

    const msg =
        `⚠️ 恢复操作将覆盖当前数据库！\n\n` +
        `备份文件: ${name}\n\n` +
        `恢复前会自动备份当前数据。\n` +
        `但建议你也手动备份一次。\n\n` +
        `确定继续吗？`;

    if (!confirm(msg)) {
        result.className = 'results-box';
        result.innerHTML = `<i class="bi bi-info-circle me-1"></i> 已取消恢复`;
        result.style.display = 'block';
        return;
    }

    // 二次确认
    if (!confirm('最后确认：真的要恢复这个备份吗？当前数据将被替换。')) {
        return;
    }

    const btn = document.getElementById('btnRestore');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> 正在恢复...';

    try {
        const resp = await fetch(`/api/sync/restore?name=${encodeURIComponent(name)}`, {
            method: 'POST',
        });

        if (!resp.ok) {
            const errData = await resp.json().catch(() => ({}));
            throw new Error(errData.detail || `服务器错误: ${resp.status}`);
        }

        const data = await resp.json();

        result.className = 'results-box success';
        result.innerHTML = `
            <i class="bi bi-check-circle-fill me-1"></i>
            恢复成功！<br>
            ${data.backup_before ? `当前数据已备份到 <code>${data.backup_before}</code><br>` : ''}
            <strong>请重启程序使数据生效。</strong>
        `;
        result.style.display = 'block';

    } catch (e) {
        result.className = 'results-box error';
        result.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i> 恢复失败: ${e.message}`;
        result.style.display = 'block';
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-arrow-counterclockwise me-1"></i> 恢复';
    }
}

// ─── 工具函数 ───
function formatDate() {
    const d = new Date();
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
}

// 暴露需要从 HTML 调用的函数到全局
window.doExport = doExport;
window.doImport = doImport;
window.cancelImport = cancelImport;
window.retryImport = retryImport;
window.doBackup = doBackup;
window.doRestore = doRestore;
window.confirmRestore = confirmRestore;

})();
