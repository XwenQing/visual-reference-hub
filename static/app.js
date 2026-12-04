'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const sourceLabels = {weibo: '微博', pinterest: 'Pinterest', huaban: '花瓣', artstation: 'ArtStation', behance: 'Behance', x: 'X', pixiv: 'Pixiv', xiaohongshu: '小红书', douyin: '抖音'};
  const sourceLinkLabels = {weibo: '微博', huaban: '花瓣画板', behance: 'Behance 作者或作品', artstation: 'ArtStation 作者或作品', pixiv: 'Pixiv 作者或作品', pinterest: 'Pinterest 画板或 Pin', x: 'X 公开帖子', xiaohongshu: '小红书笔记或分享链接', douyin: '抖音作品或分享链接'};
  const statusLabels = {queued: '等待开始', planning: '理解需求', searching: '搜索图片', downloading: '保存图片', classifying: 'AI 整理分类', syncing: '导入 Eagle', complete: '搜集完成', partial: '部分完成', failed: '搜集失败', cancelled: '已停止'};
  const activeStatuses = new Set(['queued', 'planning', 'searching', 'downloading', 'classifying', 'syncing']);
  const eagleStatusLabels = {queued: '等待导入', importing: '正在导入', complete: '导入完成', partial: '部分导入', failed: '导入未完成'};
  const state = {view: 'collections', collections: [], folders: [], summary: null, libraryKey: '', collectionData: null, collectionId: '', collectionError: '', collectionLoading: false, collectionReadSeq: 0, collectionDialogMode: 'create', collectionDialogParent: '', collectionFilter: '', collectionSort: 'default', railFilter: '', observatory: null, preferences: null, recommendedQueries: [], evoSeedsExpanded: false, jobs: [], selectedJob: null, selectedId: '', selectedItemId: '', favorites: false, loading: false, cancelJobId: '', jobCancelPending: false, aiAvailable: false, aiDetail: '', aiApiAvailable: false, aiApiDetail: '', aiApiModel: '', aiSettings: null, settingsBusy: false, eagleAvailable: false, eagleDetail: '', eagleLibrary: '', eagleBusy: false, manualFolderJobId: '', pollTimer: null, toastTimer: null};
  const modelState = {ids: [], attempted: false, loaded: false, loading: false, draftBase: '', sequence: 0, controller: null, timer: null};
  const visualSearchState = {id: '', mode: 'text', images: [], activeImageKey: '', replaceImageKey: '', crop: null, data: null, loading: false, uploading: false, submitting: false, cancelRequested: false, cancelPending: false, cancelError: '', importing: false, error: '', sequence: 0, pollTimer: null, selected: new Set(), favoriteOverrides: new Map(), favoritePending: new Set(), feedbackPending: new Set(), feedbackDrafts: new Map(), reviewFilter: 'accepted', keywordSignature: ''};
  const ideaState = {open: false, modeChosen: false, id: '', sequence: 0, loading: false, cancelling: false, pollTimer: null, pollFailures: 0, remoteUncertain: false, result: null, status: '', error: '', requestCount: 0, applied: false, baseFingerprint: ''};
  const dailyAuthState = {platform: '', pollTimer: null, busy: false, autoRefreshCount: 0, data: {chrome_available: false, pixiv: {}, weibo: {}, xiaohongshu: {}}};
  const detailState = {source: 'collection', items: [], index: -1, zoom1x1: false};

  const string = value => value == null ? '' : String(value);
  const list = value => Array.isArray(value) ? value : [];
  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = string(text);
    return element;
  }
  function safeUrl(value, localOnly = false) {
    const url = string(value).trim();
    if (url.startsWith('/') && !url.startsWith('//') && !url.includes('\\')) return url;
    if (!localOnly) {
      try { const parsed = new URL(url); if (parsed.protocol === 'https:' || parsed.protocol === 'http:') return parsed.href; } catch (_) { /* Invalid URLs stay inert. */ }
    }
    return '';
  }
  function imageUrl(item) { return safeUrl(item.local_url, true) || safeUrl(item.image_url); }
  function splitKeywords(value) { return string(value).split(/[,，;；\n]+/).map(word => word.trim()).filter(Boolean); }
  function normalizeSourceUrl(value) {
    const cleaned = string(value).trim().replace(/^@\s*/, '');
    try {
      const url = new URL(cleaned);
      if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.port && ['huaban.com', 'www.huaban.com'].includes(url.hostname) && /^\/boards\/[0-9]{1,30}\/?$/.test(url.pathname)) return `https://huaban.com${url.pathname.replace(/\/$/, '')}`;
    } catch (_) { /* Keep unsupported inputs for server validation. */ }
    return cleaned;
  }
  function classifySourceUrl(value) {
    try {
      const rawValue = normalizeSourceUrl(value);
      const rawParts = rawValue.match(/^https?:\/\/([^/?#]*)([^?#]*)/i);
      if (!rawParts || rawParts[1].includes('%') || rawValue.includes('\\')) return '';
      const parsed = new URL(rawValue);
      if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.port && !((parsed.protocol === 'http:' && parsed.port === '80') || (parsed.protocol === 'https:' && parsed.port === '443'))) return '';
      const host = parsed.hostname.toLowerCase();
      // Platform hints only. The server validates supported URL shapes and access.
      if (['huaban.com', 'www.huaban.com'].includes(host) && /^\/boards\/[0-9]{1,30}\/?$/.test(parsed.pathname)) return 'huaban';
      if (['behance.net', 'www.behance.net'].includes(host)) return 'behance';
      if (host === 'artstation.com' || host.endsWith('.artstation.com')) return 'artstation';
      if (['pinterest.com', 'www.pinterest.com', 'pin.it'].includes(host)) return 'pinterest';
      if (['x.com', 'www.x.com', 'twitter.com', 'www.twitter.com'].includes(host)) return 'x';
      if (['weibo.com', 'www.weibo.com', 'm.weibo.cn', 'weibo.cn', 'www.weibo.cn'].includes(host)) return 'weibo';
      if (['pixiv.net', 'www.pixiv.net'].includes(host)) return 'pixiv';
      if (['xiaohongshu.com', 'www.xiaohongshu.com', 'xhslink.com', 'www.xhslink.com'].includes(host)) return 'xiaohongshu';
      if (['douyin.com', 'www.douyin.com', 'v.douyin.com', 'www.iesdouyin.com'].includes(host)) return 'douyin';
    } catch (_) { /* Invalid source links are reported in the form. */ }
    return '';
  }
  function jobUrl(id, suffix = '') { return `/api/jobs/${encodeURIComponent(id)}${suffix}`; }
  function renderSourceLinkHelp() {
    const selected = Object.keys(sourceLinkLabels).filter(source => document.querySelector(`input[name="sources"][value="${source}"]`).checked);
    $('source-links-requirement').textContent = '选填';
    $('pixiv-login-options').hidden = !document.querySelector('input[name="sources"][value="pixiv"]').checked;
    $('source-links-selected-help').hidden = !selected.length;
    $('source-links-selected-help').textContent = selected.length ? `${selected.filter(source => source !== 'weibo').map(source => sourceLabels[source]).join('、')}${selected.some(source => source !== 'weibo') ? '可按搜索词发现作品；指定链接会限定对应平台的来源。' : ''}${selected.includes('weibo') ? '微博仅支持公开帖子链接；画师日更可从已登录浏览器导入。' : ''}` : '';
    $('following-limit-field').hidden = !$('discover-following').checked;
    $('max-following-authors').disabled = !$('discover-following').checked;
  }
  function sourceDraft() {
    const urls = [];
    const raw = visualSearchState.mode === 'image' ? '' : $('brief').value;
    const text = raw.replace(/(?<!\S)@\s*(https?:\/\/\S+)/gi, (match, value) => {
      if (classifySourceUrl(value) !== 'huaban') {
        try { if (!['huaban.com', 'www.huaban.com'].includes(new URL(value).hostname)) return match; }
        catch (_) { return match; }
      }
      urls.push(normalizeSourceUrl(value)); return '';
    }).trim();
    return {text, urls: [...new Set(urls)]};
  }
  function sourceUrls() { return [...new Set([...$('source-urls').value.split(/\n+/).map(normalizeSourceUrl).filter(Boolean), ...sourceDraft().urls])]; }
  function sourceInput() { return {source_urls: sourceUrls(), discover_following: $('discover-following').checked, max_following_authors: Number($('max-following-authors').value) || 3, pixiv_cookies: $('pixiv-cookies').value.trim()}; }
  function syncLinkedSources() {
    const draft = sourceDraft();
    const shortcut = draft.urls.length && !draft.text && !$('source-urls').value.trim() && visualSearchState.mode === 'text' ? draft.urls.join('\n') : '';
    if (draft.urls.length) {
      $('visual-target-external').checked = true;
      if (shortcut && shortcut !== visualSearchState.boardShortcut) {
        document.querySelectorAll('input[name="sources"]').forEach(input => { input.checked = input.value === 'huaban'; });
        $('visual-target-eagle').checked = false;
        $('ai-mode').value = 'none'; $('precision-enabled').checked = false;
      }
    }
    visualSearchState.boardShortcut = shortcut;
    sourceUrls().map(classifySourceUrl).filter(Boolean).forEach(source => { const input = document.querySelector(`input[name="sources"][value="${source}"]`); if (input) input.checked = true; });
    renderSourceLinkHelp(); renderSearchForm();
  }
  function precisionInput() {
    return {enabled: $('precision-enabled').checked && $('ai-mode').value !== 'none' && (collectionSearch() || $('visual-target-external').checked), focus: [...document.querySelectorAll('input[name="precision-focus"]:checked')].map(input => input.value), must_have: $('precision-must-have').value.trim(), exclude: $('precision-exclude').value.trim(), min_score: Number($('precision-min-score').value), max_per_author: Number($('precision-max-author').value), max_per_project: Number($('precision-max-project').value), candidate_multiplier: 2};
  }
  function renderPrecisionForm() {
    const external = collectionSearch() || $('visual-target-external').checked;
    const unavailable = !external || $('ai-mode').value === 'none';
    $('precision-enabled').disabled = unavailable;
    $('precision-fields').disabled = unavailable || !$('precision-enabled').checked;
    $('precision-state').textContent = unavailable ? (!external ? '仅本地搜索' : '未复核') : ($('precision-enabled').checked ? '已开启' : '已关闭');
    $('precision-help').textContent = !external ? '本地 Eagle 按图像特征与文字匹配，不做模型复核；反例不会作为正向搜索样本。' : ($('ai-mode').value === 'none' ? '当前不使用模型：仅搜集，未做风格复核。切换模型后可启用精准筛选。' : '先搜集候选，再看图筛选；不为凑数放宽条件。本地 Eagle 不做模型复核。');
  }
  function ideaDefaultMode() {
    const searchMode = $('ai-mode').value;
    return ['api', 'codex'].includes(searchMode) ? searchMode : (state.aiApiAvailable ? 'api' : (state.aiAvailable ? 'codex' : 'api'));
  }
  function ideaResponseCurrent(sequence, id = '') { return sequence === ideaState.sequence && (!id || id === ideaState.id); }
  function ideaDraftFingerprint() {
    return JSON.stringify({text: $('brief').value, keywords: $('keywords').value, sources: selectedSources(), focus: [...document.querySelectorAll('input[name="precision-focus"]:checked')].map(input => input.value), must_have: $('precision-must-have').value, exclude: $('precision-exclude').value});
  }
  function ideaPreviewPlan() {
    return {optimized_text: $('idea-preview-text').value.trim(), keywords: splitKeywords($('idea-preview-keywords').value), sources: [...document.querySelectorAll('input[name="idea-source"]:checked')].map(input => input.value), must_have: $('idea-preview-must-have').value.trim(), exclude: $('idea-preview-exclude').value.trim(), focus: [...document.querySelectorAll('input[name="idea-focus"]:checked')].map(input => input.value), explanation: string(ideaState.result?.explanation), assumptions: list(ideaState.result?.assumptions).map(string)};
  }
  function validateIdeaPlan(plan) {
    if (!plan.optimized_text || plan.optimized_text.length > 200) return '优化后的描述需要 1–200 字。';
    if (plan.keywords.length < 2 || plan.keywords.length > 10) return '请保留 2–10 个搜索词，用逗号或换行分隔。';
    if (plan.keywords.some(word => typeof word !== 'string' || !word.trim() || [...word].length > 120)) return '每个搜索词需要 1–120 字，请删去空词或缩短过长的词组。';
    const keywordKeys = plan.keywords.map(word => word.trim().toLowerCase());
    if (new Set(keywordKeys).size !== keywordKeys.length) return '搜索词有重复，请删除重复词组；英文大小写不同也算重复。';
    if (!plan.keywords.some(word => /[\u3400-\u9fff]/.test(word))) return '请至少保留一个包含中文的搜索词，便于搜索中文参考。';
    if (!plan.keywords.some(word => /[a-zA-Z]/.test(word))) return '请至少保留一个包含英文的搜索词，便于搜索英文参考。';
    if (!plan.sources.length || plan.sources.length > 6) return '请在「平台与风格条件」中选择 1–6 个平台。';
    if (!plan.focus.length || plan.focus.length > 6) return '请在「平台与风格条件」中至少选择一个重点参考维度。';
    if (plan.must_have.length > 1200 || plan.exclude.length > 1200) return '必须满足和排除内容各不能超过 1,200 字。';
    return '';
  }
  function setIdeaPreview(plan) {
    $('idea-preview-text').value = string(plan.optimized_text);
    $('idea-preview-keywords').value = list(plan.keywords).map(string).join('，');
    $('idea-preview-must-have').value = string(plan.must_have);
    $('idea-preview-exclude').value = string(plan.exclude);
    document.querySelectorAll('input[name="idea-source"]').forEach(input => { input.checked = list(plan.sources).includes(input.value); });
    document.querySelectorAll('input[name="idea-focus"]').forEach(input => { input.checked = list(plan.focus).includes(input.value); });
    $('idea-explanation').textContent = string(plan.explanation);
    $('idea-explanation').hidden = !plan.explanation;
    const assumptions = list(plan.assumptions).map(string).filter(Boolean);
    $('idea-assumptions').replaceChildren(...assumptions.map(value => node('li', '', value)));
    $('idea-assumptions').hidden = !assumptions.length;
    $('idea-assumptions').setAttribute('aria-label', '待你确认的假设');
  }
  function renderIdeaOptimizer() {
    $('idea-panel').hidden = !ideaState.open;
    $('idea-toggle').setAttribute('aria-expanded', ideaState.open ? 'true' : 'false');
    const busy = ideaState.loading || ideaState.cancelling;
    $('idea-mode').disabled = busy;
    $('idea-optimize').disabled = busy || ideaState.remoteUncertain;
    $('idea-optimize').textContent = busy ? '正在优化…' : (ideaState.result ? '继续优化此方案' : '优化当前想法');
    $('idea-cancel').hidden = !busy && !ideaState.remoteUncertain;
    $('idea-cancel').disabled = ideaState.cancelling;
    $('idea-cancel').textContent = ideaState.cancelling ? '正在停止…' : '停止';
    $('idea-preview').hidden = !ideaState.result;
    $('idea-apply').disabled = busy || !ideaState.result;
    document.querySelectorAll('#idea-preview textarea, #idea-preview input').forEach(input => { input.disabled = busy; });
    $('idea-instruction').disabled = busy;
    const changed = !!ideaState.baseFingerprint && ideaState.baseFingerprint !== ideaDraftFingerprint();
    $('idea-apply').textContent = changed ? '覆盖当前条件并应用' : '应用到搜索条件';
    $('idea-apply-note').textContent = `${changed ? '你在优化期间修改过搜索条件。' : ''}应用会替换描述、搜索词、平台与风格条件；参考图、裁剪和作者链接保留，不会开始搜索或导入 Eagle。`;
    $('idea-preview').querySelector('.idea-preview-heading span').textContent = ideaState.applied ? '已应用 · 可继续调整' : '可编辑 · 尚未应用';
    const available = $('idea-mode').value === 'api' ? state.aiApiAvailable : state.aiAvailable;
    $('idea-model-help').textContent = $('idea-mode').value === 'api' ? (available ? `使用已配置的 ${state.aiApiModel || '模型 API'}；与搜索的模型开关分别设置。` : '模型 API 尚未配置，请先在下方「配置模型 API」中保存设置。') : (available ? '使用本机 Codex；与搜索的模型开关分别设置。' : '本机 Codex 当前未连接，请检查本机配置或改选模型 API。');
    const statuses = {queued: '已提交，等待模型处理…', running: '正在整理方向与搜索条件…', complete: '方案已生成。先检查预览，再应用到搜索。', failed: '本轮优化未完成；原搜索条件保持不变。', cancelled: '已停止本轮优化；原搜索条件保持不变。', cancelling: '正在请求停止本轮优化…'};
    const usage = ideaState.requestCount ? ` · 本轮已发起 ${ideaState.requestCount} 次模型请求` : '';
    $('idea-status').textContent = (ideaState.applied ? '方案已应用。确认搜索范围后，点击「开始搜索」。' : (statuses[ideaState.status] || '从上方描述开始，也可以补充调整方向。')) + usage;
    $('idea-error').textContent = ideaState.error;
    $('idea-error').hidden = !ideaState.error;
  }
  function toggleIdeaOptimizer(open = !ideaState.open) {
    if (open && !ideaState.modeChosen && !ideaState.loading && !ideaState.cancelling) $('idea-mode').value = ideaDefaultMode();
    ideaState.open = open; renderSearchForm(); renderIdeaOptimizer();
    if (open && !$('brief').value.trim()) $('brief').focus();
  }
  async function cancelIdeaRequest(id) {
    return api(`/api/idea-optimizations/${encodeURIComponent(id)}/cancel`, {method: 'POST', body: '{}'});
  }
  function consumeIdeaResponse(data, sequence, id) {
    if (!ideaResponseCurrent(sequence, id)) return;
    ideaState.status = string(data.status);
    ideaState.requestCount = Math.max(0, Number(data.ai_request_count) || 0);
    ideaState.loading = ['queued', 'running'].includes(data.status);
    ideaState.pollFailures = 0; ideaState.remoteUncertain = false;
    ideaState.error = string(data.error);
    if (data.status === 'complete') {
      if (data.result && typeof data.result === 'object') { ideaState.result = data.result; ideaState.applied = false; setIdeaPreview(data.result); }
      else { ideaState.status = 'failed'; ideaState.error = '模型返回了空方案，请重新优化。'; }
    }
    renderIdeaOptimizer();
    if (ideaState.loading) scheduleIdeaPoll(sequence, id);
  }
  function handleIdeaRequestFailure(error, sequence, id, operation = 'poll') {
    if (!ideaResponseCurrent(sequence, id)) return;
    clearTimeout(ideaState.pollTimer); ideaState.cancelling = false;
    if ([404, 410].includes(error.status)) {
      ideaState.loading = false; ideaState.remoteUncertain = false; ideaState.status = 'failed'; ideaState.id = ''; ideaState.pollFailures = 0;
      ideaState.error = '优化任务已过期，或服务重启后记录已丢失。原输入和上一版预览已保留，可以重新优化。';
    } else {
      ideaState.pollFailures = (ideaState.pollFailures || 0) + 1;
      const retryable = !error.status || error.status >= 500 || error.status === 429;
      ideaState.loading = retryable && ideaState.pollFailures < 3;
      ideaState.remoteUncertain = !ideaState.loading;
      ideaState.status = ideaState.loading ? 'running' : 'failed';
      ideaState.error = `${operation === 'cancel' ? '停止未确认' : '暂时无法读取优化进度'}：${error.message}。${ideaState.loading ? `正在重试（${ideaState.pollFailures}/2），也可以再次停止。` : '已停止自动重试，远端任务可能仍在执行；请先点「停止」确认后再重新优化。'}`;
    }
    renderIdeaOptimizer();
    if (ideaState.loading) scheduleIdeaPoll(sequence, id);
  }
  function scheduleIdeaPoll(sequence = ideaState.sequence, id = ideaState.id) {
    clearTimeout(ideaState.pollTimer);
    if (!id || !ideaState.loading || !ideaResponseCurrent(sequence, id)) return;
    ideaState.pollTimer = setTimeout(async () => {
      try { consumeIdeaResponse(await api(`/api/idea-optimizations/${encodeURIComponent(id)}`), sequence, id); }
      catch (error) { handleIdeaRequestFailure(error, sequence, id); }
    }, 1200 * Math.max(1, ideaState.pollFailures || 0));
  }
  async function runIdeaOptimization() {
    if (ideaState.loading || ideaState.cancelling || ideaState.remoteUncertain) return;
    const text = $('brief').value.trim();
    const instruction = $('idea-instruction').value.trim();
    if (!text || text.length > 5000) { ideaState.error = '请先在搜索描述中填写 1–5,000 字的想法。'; renderIdeaOptimizer(); $('brief').focus(); return; }
    if (instruction.length > 1000) { ideaState.error = '补充调整方向最多 1,000 字。'; renderIdeaOptimizer(); return; }
    const mode = $('idea-mode').value;
    if (mode === 'api' && !state.aiApiAvailable) { ideaState.error = '请先保存模型 API 配置，或选择可用的本机 Codex。'; renderIdeaOptimizer(); return; }
    if (mode === 'codex' && !state.aiAvailable) { ideaState.error = '本机 Codex 当前不可用，请检查连接或选择模型 API。'; renderIdeaOptimizer(); return; }
    const previousPlan = ideaState.result ? ideaPreviewPlan() : null;
    if (previousPlan) { const problem = validateIdeaPlan(previousPlan); if (problem) { ideaState.error = problem; renderIdeaOptimizer(); return; } }
    const conditions = previousPlan || {...precisionInput(), sources: selectedSources(), keywords: splitKeywords($('keywords').value)};
    const payload = {text, ai_mode: mode, sources: conditions.sources, keywords: conditions.keywords, must_have: conditions.must_have, exclude: conditions.exclude, focus: conditions.focus, source_urls: sourceUrls(), instruction, ...(previousPlan ? {previous_plan: previousPlan} : {})};
    const sequence = ++ideaState.sequence;
    clearTimeout(ideaState.pollTimer); ideaState.id = ''; ideaState.loading = true; ideaState.cancelling = false; ideaState.pollFailures = 0; ideaState.remoteUncertain = false; ideaState.status = 'queued'; ideaState.error = ''; ideaState.requestCount = 0; ideaState.applied = false; ideaState.baseFingerprint = ideaDraftFingerprint();
    renderIdeaOptimizer();
    try {
      const data = await api('/api/idea-optimizations', {method: 'POST', body: JSON.stringify(payload)});
      const id = string(data.id);
      if (!ideaResponseCurrent(sequence)) {
        if (id && ['queued', 'running'].includes(data.status)) cancelIdeaRequest(id).catch(error => toast(`旧优化任务停止未确认：${error.message}`));
        return;
      }
      if (!id) throw new Error('服务没有返回优化任务编号。');
      ideaState.id = id;
      if (ideaState.cancelling) {
        try {
          const stopped = await cancelIdeaRequest(id);
          if (!ideaResponseCurrent(sequence, id)) return;
          ideaState.cancelling = false; consumeIdeaResponse(stopped, sequence, id);
        } catch (error) { handleIdeaRequestFailure(error, sequence, id, 'cancel'); }
      } else consumeIdeaResponse(data, sequence, id);
    } catch (error) {
      if (!ideaResponseCurrent(sequence)) return;
      ideaState.loading = false; ideaState.cancelling = false; ideaState.status = 'failed'; ideaState.error = error.message; renderIdeaOptimizer();
    }
  }
  async function cancelIdeaOptimization() {
    if ((!ideaState.loading && !ideaState.remoteUncertain) || ideaState.cancelling) return;
    const id = ideaState.id; const sequence = id ? ++ideaState.sequence : ideaState.sequence;
    clearTimeout(ideaState.pollTimer); ideaState.loading = false; ideaState.cancelling = true; ideaState.status = 'cancelling'; ideaState.error = '';
    renderIdeaOptimizer();
    if (!id) return;
    try {
      const data = await cancelIdeaRequest(id);
      if (!ideaResponseCurrent(sequence, id)) return;
      ideaState.cancelling = false; consumeIdeaResponse(data, sequence, id);
    } catch (error) { handleIdeaRequestFailure(error, sequence, id, 'cancel'); }
  }
  function resetIdeaOptimizer() {
    const id = ideaState.id; const active = ideaState.loading || ideaState.cancelling || ideaState.remoteUncertain;
    clearTimeout(ideaState.pollTimer); ideaState.sequence++; ideaState.id = ''; ideaState.loading = false; ideaState.cancelling = false; ideaState.pollFailures = 0; ideaState.remoteUncertain = false; ideaState.result = null; ideaState.status = ''; ideaState.error = ''; ideaState.requestCount = 0; ideaState.applied = false; ideaState.baseFingerprint = ''; ideaState.open = false; ideaState.modeChosen = false;
    $('idea-instruction').value = ''; setIdeaPreview({}); renderIdeaOptimizer();
    if (id && active) cancelIdeaRequest(id).catch(error => toast(`搜索输入已清空，但优化任务停止未确认：${error.message}`));
  }
  function applyIdeaPlan() {
    if (!ideaState.result || ideaState.loading || ideaState.cancelling) return;
    const plan = ideaPreviewPlan(); const problem = validateIdeaPlan(plan);
    if (problem) { ideaState.error = problem; renderIdeaOptimizer(); return; }
    const urls = sourceUrls();
    const sources = new Set([...plan.sources, ...urls.map(classifySourceUrl).filter(Boolean)]);
    $('source-urls').value = urls.join('\n');
    $('brief').value = plan.optimized_text; $('keywords').value = plan.keywords.join('，');
    $('precision-must-have').value = plan.must_have; $('precision-exclude').value = plan.exclude;
    document.querySelectorAll('input[name="sources"]').forEach(input => { input.checked = sources.has(input.value); });
    document.querySelectorAll('input[name="precision-focus"]').forEach(input => { input.checked = plan.focus.includes(input.value); });
    ideaState.applied = true; ideaState.error = ''; ideaState.baseFingerprint = ideaDraftFingerprint();
    rememberVisualScope(); renderSourceLinkHelp(); renderSearchForm(); renderIdeaOptimizer();
    toast('优化方案已应用。确认搜索范围后，再开始搜索。');
  }
  function toast(message) {
    $('toast').textContent = message;
    $('toast').hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4200);
  }
  async function api(url, options = {}) {
    const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options});
    let result;
    try { result = await response.json(); } catch (_) { const error = new Error('工作台返回了无法读取的响应，请检查服务是否正常。'); error.status = response.status; throw error; }
    if (!response.ok) {
      const rawErr = typeof result.error === 'string' ? result.error : (result.error?.message || '');
      const detail = Array.isArray(result.detail) ? result.detail.map(error => string(error.msg)).join('；') : string(result.detail || rawErr || result.message);
      const error = new Error(detail || `请求失败（${response.status}）`); error.status = response.status; error.data = result; throw error;
    }
    return result;
  }
  function items() { return state.view === 'collection' ? list(state.collectionData?.items) : (state.view === 'job' ? list(state.selectedJob?.items) : []); }
  function eagleView() { return state.view === 'collection'; }
  function editingBusy() { return state.view === 'job' && (!!activeJob() || activeEagle()); }
  function activeJob() { return state.selectedJob && activeStatuses.has(state.selectedJob.status); }
  function activeEagle() { return ['queued', 'importing'].includes(state.selectedJob?.eagle?.status); }
  function jobNeedsPolling() { return !!activeJob() || activeEagle(); }
  function collectionUrl(id, libraryKey = '') { return `/api/eagle/collections/${encodeURIComponent(id)}${libraryKey ? `?library_key=${encodeURIComponent(libraryKey)}` : ''}`; }
  function flattenFolders(folders, parentId = '', depth = 0) {
    return list(folders).flatMap(folder => [{...folder, parent_id: string(folder.parent_id) || parentId, depth}, ...flattenFolders(folder.children, string(folder.id), depth + 1)]);
  }
  function descendants(id) {
    const folder = state.folders.find(candidate => string(candidate.id) === string(id));
    return folder ? flattenFolders(folder.children, string(folder.id)) : [];
  }
  function rememberTarget() {
    if (!state.libraryKey) return;
    try { localStorage.setItem(`reference-desk-target:${state.libraryKey}`, JSON.stringify({folder_id: $('eagle-target-select').value, subfolder_id: $('eagle-subfolder-select').value})); } catch (_) { /* Storage may be disabled. */ }
  }
  function renderTargetOptions(preferredFolder = '', preferredSubfolder = '') {
    const select = $('eagle-target-select');
    select.replaceChildren(new Option('＋ 新建项目合集', '__new__'));
    state.folders.forEach(folder => select.append(new Option(`${'　'.repeat(Math.min(folder.depth || 0, 5))}${folder.name}`, string(folder.id))));
    let stored = {};
    try { stored = JSON.parse(localStorage.getItem(`reference-desk-target:${state.libraryKey}`) || '{}'); } catch (_) { /* Ignore unavailable or malformed local preferences. */ }
    const target = preferredFolder || string(stored.folder_id) || string(state.collections[0]?.id) || '__new__';
    select.value = [...select.options].some(option => option.value === target) ? target : (state.collections[0]?.id ? string(state.collections[0].id) : '__new__');
    renderSubfolderOptions(preferredSubfolder || (select.value === stored.folder_id ? string(stored.subfolder_id) : ''));
    if (typeof renderDailyTargetFolders === 'function') renderDailyTargetFolders();
  }
  function renderSubfolderOptions(preferred = '') {
    const target = $('eagle-target-select').value;
    const children = target === '__new__' ? [] : descendants(target);
    $('eagle-subfolder-select').replaceChildren(new Option('不指定，按 AI 分类整理', ''));
    children.forEach(folder => $('eagle-subfolder-select').append(new Option(`${'　'.repeat(Math.min(folder.depth || 0, 4))}${folder.name}`, string(folder.id))));
    if ([...$('eagle-subfolder-select').options].some(option => option.value === preferred)) $('eagle-subfolder-select').value = preferred;
    $('eagle-new-folder-field').hidden = target !== '__new__';
    $('eagle-subfolder-field').hidden = target === '__new__';
    $('view-target-collection').hidden = target === '__new__' || !target;
    renderEagleHelp();
  }
  async function loadCollections() {
    if (!state.collections.length && !state.collectionError && state.view === 'collections') {
      $('collection-grid').replaceChildren(...Array.from({length: 3}, () => {
        const sk = node('div', 'skeleton-card');
        const thumb = node('div', 'skeleton-thumb skeleton-shimmer');
        const l1 = node('div', 'skeleton-line skeleton-shimmer');
        const l2 = node('div', 'skeleton-line short skeleton-shimmer');
        sk.append(thumb, l1, l2); return sk;
      }));
    }
    try {
      const result = await api('/api/eagle/collections');
      const sameLibrary = state.libraryKey === string(result.library_key);
      if (state.libraryKey && !sameLibrary) {
        clearVisualSearch(false);
        visualSearchState.error = 'Eagle 素材库已切换，请重新搜索当前素材库。';
        renderSearchForm();
        $('detail-dialog').close();
      }
      const preferredFolder = sameLibrary ? $('eagle-target-select').value : '';
      const preferredSubfolder = sameLibrary ? $('eagle-subfolder-select').value : '';
      state.libraryKey = string(result.library_key);
      state.eagleLibrary = string(result.library_name) || state.eagleLibrary;
      state.collections = list(result.collections);
      state.folders = flattenFolders(result.folders);
      state.collectionError = '';
      renderTargetOptions(preferredFolder, preferredSubfolder);
      renderRailCollectionIndex();
      renderTelemetryStrip();
      if (state.view === 'collections' || state.view === 'visual') renderCollectionView();
    } catch (error) {
      state.collectionError = error.message;
      renderRailCollectionIndex();
      renderTelemetryStrip();
      if (state.view !== 'job') renderCollectionView();
      throw error;
    }
  }
  function filteredSortedCollections(listInput = state.collections, queryText = state.collectionFilter, sortBy = state.collectionSort) {
    const q = string(queryText).trim().toLowerCase();
    let result = listInput.filter(folder => {
      if (!q) return true;
      const haystack = [folder.name, folder.description, ...list(folder.child_names)].map(string).join(' ').toLowerCase();
      return haystack.includes(q);
    });
    if (sortBy === 'count') {
      result = [...result].sort((a, b) => (Number(b.total_count ?? b.image_count) || 0) - (Number(a.total_count ?? a.image_count) || 0));
    } else if (sortBy === 'name') {
      result = [...result].sort((a, b) => string(a.name).localeCompare(string(b.name), 'zh-CN'));
    }
    return result;
  }
  function renderRailCollectionIndex() {
    const container = $('rail-collection-index');
    if (!container) return;
    const filtered = filteredSortedCollections(state.collections, state.railFilter, 'default');
    if ($('rail-index-count')) $('rail-index-count').textContent = state.collections.length ? (state.railFilter.trim() ? `${filtered.length}/${state.collections.length}` : `${state.collections.length} 个合集`) : '未加载';
    const items = [];
    const allRow = node('button', `rail-index-item${state.view === 'collections' ? ' active' : ''}`);
    allRow.type = 'button';
    allRow.append(node('span', 'rail-index-name', '全部合集'), node('span', 'rail-index-badge', `${state.collections.length}`));
    allRow.addEventListener('click', showCollectionsHome);
    items.push(allRow);
    const visible = state.railFilter.trim() ? filtered : filtered.slice(0, 12);
    visible.forEach(folder => {
      const id = string(folder.id);
      const active = state.view === 'collection' && state.collectionId === id;
      const row = node('button', `rail-index-item${active ? ' active' : ''}`);
      row.type = 'button';
      row.title = string(folder.name);
      const count = Number(folder.total_count ?? folder.image_count) || 0;
      row.append(node('span', 'rail-index-name', folder.name), node('span', 'rail-index-badge', `${count}`));
      row.addEventListener('click', () => openCollection(id, true));
      items.push(row);
    });
    container.replaceChildren(...items);
  }
  function renderTelemetryStrip() {
    if (!$('workbench-telemetry-strip')) return;
    const summary = state.summary || {};
    const eagle = summary.eagle || {};
    const jobs = summary.jobs || {};
    const daily = summary.daily || {};
    const fallbackItems = state.collections.reduce((sum, folder) => sum + (Number(folder.total_count ?? folder.image_count) || 0), 0);
    const totalItems = eagle.total_items != null ? Number(eagle.total_items) : (state.collections.length ? fallbackItems : null);
    const totalCollections = eagle.collection_count != null ? Number(eagle.collection_count) : state.collections.length;
    const eagleOnline = eagle.available ?? state.eagleAvailable;
    $('telemetry-eagle-items').textContent = totalItems == null ? '—' : `${totalItems} 张`;
    $('telemetry-eagle-sub').textContent = eagleOnline ? `${eagle.library_name || state.eagleLibrary || 'eagle'} 在线` : 'Eagle 未连接';
    $('telemetry-collections').textContent = `${totalCollections} 个`;
    $('telemetry-daily-total').textContent = daily.daily_folder_total != null ? `${daily.daily_folder_total} 张` : (daily.latest_imported != null ? `+${daily.latest_imported} 张` : '—');
    $('telemetry-daily-sub').textContent = list(daily.schedule_times).length ? `巡检 ${list(daily.schedule_times).join(', ')}` : '00–07 分类库';
    const jobCount = jobs.total != null ? Number(jobs.total) : state.jobs.length;
    const activeCount = jobs.active != null ? Number(jobs.active) : state.jobs.filter(j => activeStatuses.has(j.status)).length;
    $('telemetry-jobs-total').textContent = `${jobCount} 轮`;
    $('telemetry-jobs-sub').textContent = activeCount > 0 ? `${activeCount} 个运行中` : (jobs.latest_status ? (statusLabels[jobs.latest_status] || jobs.latest_status) : '近期记录');
  }
  async function loadWorkbenchSummary() {
    try {
      state.summary = await api('/api/workbench/summary');
      renderTelemetryStrip();
    } catch (_) {
      renderTelemetryStrip();
    }
  }
  function renderCollectionCard(folder) {
    const card = node('article', 'collection-card');
    const button = node('button', 'collection-open');
    button.type = 'button';
    button.setAttribute('aria-label', `打开合集：${string(folder.name)}`);
    button.addEventListener('click', () => openCollection(string(folder.id), true));
    const count = Number(folder.total_count ?? folder.image_count) || 0;
    const childCount = list(folder.children).length;
    const childNames = list(folder.child_names).map(string).filter(Boolean);
    const head = node('div', 'collection-card-header');
    head.append(node('span', 'collection-card-title-group', folder.name), node('span', 'collection-card-count', `${count}`));
    const cover = node('div', 'collection-cover');
    const coverUrl = safeUrl(folder.cover_url, true);
    if (coverUrl) {
      const img = node('img'); img.src = coverUrl; img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.addEventListener('error', () => { img.remove(); cover.append(node('span', 'collection-cover-placeholder')); }, {once: true});
      cover.append(img);
    } else cover.append(node('span', 'collection-cover-placeholder'));
    const body = node('div', 'collection-card-body');
    if (folder.description) body.append(node('p', 'collection-card-description', folder.description));
    if (childNames.length) {
      const tags = node('div', 'collection-card-subpills');
      childNames.slice(0, 3).forEach(name => tags.append(node('span', '', name)));
      body.append(tags);
    }
    const meta = node('div', 'collection-card-meta');
    meta.append(node('span', '', `${count} 张素材${childCount ? ` · ${childCount} 个子合集` : ''}`), node('span', 'collection-view-pill', 'View ↗'));
    body.append(meta); button.append(head, cover, body); card.append(button);
    return card;
  }
  function renderViewShell() {
    const jobView = state.view === 'job';
    const home = state.view === 'collections';
    const visualView = state.view === 'visual';
    const dailyView = state.view === 'daily';
    const searchGroup = visualView || jobView;
    $('daily-panel').hidden = !dailyView;
    $('view-daily').classList.toggle('active', dailyView);
    $('view-daily').setAttribute('aria-pressed', dailyView ? 'true' : 'false');
    $('view-collections').classList.toggle('active', !jobView && !visualView && !dailyView);
    $('view-collections').setAttribute('aria-pressed', !jobView && !visualView && !dailyView ? 'true' : 'false');
    $('view-visual').classList.toggle('active', visualView);
    $('view-visual').classList.toggle('is-group-active', jobView);
    $('view-visual').setAttribute('aria-pressed', visualView ? 'true' : 'false');
    $('view-jobs').classList.toggle('active', jobView);
    $('view-jobs').setAttribute('aria-pressed', jobView ? 'true' : 'false');
    if ($('search-subtabs')) $('search-subtabs').hidden = !searchGroup;
    if ($('search-subtab-visual')) {
      $('search-subtab-visual').classList?.toggle('active', visualView);
      $('search-subtab-visual').setAttribute?.('aria-pressed', visualView ? 'true' : 'false');
    }
    $('job-section').hidden = !jobView;
    $('library-toolbar').hidden = home || visualView || dailyView;
    $('filter-row').hidden = home || visualView || dailyView;
    $('visual-search-panel').hidden = !visualView;
    $('export-menu').hidden = !jobView;
    $('collection-new-button').hidden = jobView || visualView || dailyView;
    $('collection-new-button').disabled = !state.libraryKey;
    $('collection-new-button').textContent = home ? '＋ 新建合集' : '＋ 新建子合集';
    $('collection-edit-button').hidden = state.view !== 'collection' || !state.collectionData;
    $('collection-breadcrumbs').hidden = state.view !== 'collection';
    $('collection-description').hidden = state.view !== 'collection' || !state.collectionData?.folder?.description;
    $('collection-materials-heading').hidden = state.view !== 'collection';
    $('collection-grid').hidden = jobView || visualView || dailyView;
    if ($('collection-toolbar')) $('collection-toolbar').hidden = !home || !(state.collections?.length);
    $('workbench-telemetry-strip').hidden = !home;
    $('image-grid').hidden = visualView || dailyView;
    $('empty-state').hidden = visualView || dailyView;
    $('collection-notice').hidden = true;
    $('favorites-button').title = jobView ? '筛选本次搜集记录的收藏' : '筛选 Eagle 中的收藏素材';
    if (typeof syncSidebarLayout === 'function') syncSidebarLayout();
  }
  function renderCollectionView() {
    if (state.view === 'daily') { renderDailyView(); return; }
    if (state.view === 'visual') { renderVisualView(); return; }
    renderViewShell();
    const home = state.view === 'collections';
    const data = state.collectionData;
    const folders = home ? filteredSortedCollections() : list(data?.children);
    $('library-eyebrow').textContent = state.eagleLibrary ? `${state.eagleLibrary} · 项目素材` : '按项目留住灵感';
    $('library-title').textContent = home ? 'Eagle 合集' : (data?.folder?.name || '读取合集…');
    $('collection-grid').classList.toggle('subcollections', !home);
    $('collection-grid').replaceChildren(...folders.map(renderCollectionCard));
    renderRailCollectionIndex();
    renderTelemetryStrip();
    if (home) {
      $('library-count').textContent = `${state.collections.length} 个合集`;
      if ($('collection-filter-count')) $('collection-filter-count').textContent = state.collectionFilter.trim() ? `匹配 ${folders.length} / ${state.collections.length}` : `${state.collections.length} 个合集`;
      $('image-grid').replaceChildren();
      $('empty-state').classList.add('collection-home-empty');
      $('empty-state').hidden = !!folders.length;
      const filteringEmpty = state.collections.length > 0 && !folders.length;
      $('empty-state').querySelector('h3').textContent = state.collectionError ? '暂时无法读取 Eagle 合集' : (filteringEmpty ? '没有符合筛选的合集' : '把同一个项目的参考，慢慢积累起来');
      $('empty-state').querySelector('p').textContent = state.collectionError || (filteringEmpty ? '换个关键词试试，或按 Esc 清空筛选条件。' : '创建一个项目合集，或搜集到现有 Eagle 文件夹。\n以后找到的新参考，都可以继续追加。');
      $('empty-state').querySelector('p').style.whiteSpace = 'pre-line';
      $('empty-state').querySelector('.empty-step-list').hidden = true;
      if (state.collectionError) { $('collection-notice').hidden = false; $('collection-notice').textContent = `无法刷新 Eagle 合集：${state.collectionError}`; }
    } else {
      $('empty-state').classList.remove('collection-home-empty');
      const breadcrumbs = $('collection-breadcrumbs'); breadcrumbs.replaceChildren();
      const back = node('button', '', '所有合集'); back.type = 'button'; back.addEventListener('click', showCollectionsHome); breadcrumbs.append(back);
      list(data?.ancestors).forEach(folder => { const button = node('button', '', folder.name); button.type = 'button'; button.addEventListener('click', () => openCollection(string(folder.id), true)); breadcrumbs.append(node('span', '', '/'), button); });
      if (data?.folder) breadcrumbs.append(node('span', '', '/'), node('span', '', data.folder.name));
      $('collection-description').textContent = string(data?.folder?.description);
      $('collection-children-label').textContent = folders.length ? `${folders.length} 个主题子合集` : '';
      populateFilter('source-filter', items().map(item => item.source), '全部来源');
      populateFilter('category-filter', items().map(item => item.category), '全部分类');
      populateFilter('tag-filter', items().flatMap(item => list(item.tags)), '全部标签');
      renderGallery();
      if (state.collectionLoading || state.collectionError || data?.truncated) {
        $('collection-notice').hidden = false;
        $('collection-notice').textContent = state.collectionLoading ? '正在读取 Eagle 素材…' : (state.collectionError || `当前显示 ${items().length} 张素材，更多可在 Eagle 中查看。`);
      }
    }
    if ($('detail-dialog').open) renderDetail();
  }
  function renderDailyTargetFolders(preferred = '') {
    const select = $('daily-target-folder');
    if (!select || typeof select.replaceChildren !== 'function') return;
    const prev = preferred || string(select.value);
    const opts = [new Option('默认：画师日更（自动归入 00–07 分类）', '')];
    state.folders.forEach(folder => {
      const cnt = folder.total_count ?? folder.image_count ?? 0;
      opts.push(new Option(`${'　'.repeat(Math.min(folder.depth || 0, 4))}${folder.name}（${cnt} 张）`, string(folder.id)));
    });
    select.replaceChildren(...opts);
    let storedId = '';
    try {
      if (state.libraryKey && typeof localStorage !== 'undefined') {
        storedId = localStorage.getItem(`reference-desk-daily-target:${state.libraryKey}`) || '';
      }
    } catch (_) { /* Storage may be disabled. */ }
    const desired = prev || storedId;
    const valid = [...(select.options || [])].some(opt => opt.value === desired);
    select.value = valid ? desired : '';
  }
  function syncDailyLimit(nextVal) {
    const input = $('daily-collect-limit');
    const fallback = typeof dailyDefaultLimit === 'function' ? dailyDefaultLimit() : 12;
    if (!input) return fallback;
    const clamped = Math.max(1, Math.min(100, Math.round(Number(nextVal) || fallback)));
    input.value = string(clamped);
    document.querySelectorAll('[data-daily-limit]').forEach(chip => {
      const active = Number(chip.dataset.dailyLimit) === clamped;
      chip.classList?.toggle('active', active);
      chip.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    if (typeof renderDailyScheduleDiff === 'function') renderDailyScheduleDiff();
    return clamped;
  }
  function renderDailyAuthUI() {
    const data = dailyAuthState.data || {};
    const unified = data.platforms && typeof data.platforms === 'object' ? data.platforms : null;
    const pixiv = unified?.pixiv || data.pixiv || {};
    const weibo = unified?.weibo || data.weibo || {};
    const xhs = unified?.xiaohongshu || data.xiaohongshu || {};
    const stateMeta = (row, fallbackState) => {
      const raw = string(row?.state || fallbackState || '');
      return typeof platformStateInfo === 'function' ? platformStateInfo(raw) : {label: raw || '未知', ok: raw === 'logged_in' || raw === 'online', tone: 'muted'};
    };
    const apply = (platform, info, legacy) => {
      const stateKey = string(info.state || (info.logged_in || legacy?.logged_in ? 'logged_in' : 'needs_login'));
      const meta = stateMeta(info, stateKey);
      const logged = stateKey === 'logged_in' || Boolean(info.logged_in || legacy?.logged_in);
      const statusEl = $(`daily-auth-${platform}-status`);
      const btnEl = $(`daily-auth-${platform}-btn`);
      const tagEl = $(`daily-src-${platform}-tag`);
      const userLabel = info.user_label || legacy?.user_label || '';
      if (statusEl) {
        statusEl.textContent = logged
          ? `已保存会话${userLabel ? `（${userLabel}）` : ''}`
          : (meta.label || '待登录');
        statusEl.classList?.toggle('is-online', logged);
        statusEl.title = string(info.detail || legacy?.detail || '已保存，会话过期或平台验证时需重新登录');
      }
      if (btnEl) btnEl.textContent = logged ? '管理 / 切换' : (platform === 'weibo' ? '手机扫码登录' : '登录并保存');
      if (tagEl) tagEl.textContent = meta.label;
    };
    apply('pixiv', pixiv, data.pixiv);
    apply('weibo', weibo, data.weibo);
    const xhsState = string(xhs.state || (xhs.logged_in ? 'logged_in' : (xhs.online ? 'needs_login' : 'not_running')));
    const xhsMeta = stateMeta(xhs, xhsState);
    if ($('daily-auth-xhs-status')) {
      $('daily-auth-xhs-status').textContent = xhsMeta.label;
      $('daily-auth-xhs-status').classList?.toggle('is-online', xhsState === 'logged_in');
      $('daily-auth-xhs-status').title = string(xhs.detail || '');
    }
    if ($('daily-src-xhs-tag')) $('daily-src-xhs-tag').textContent = xhsMeta.label;
    if (unified) {
      [['artstation', 'artstation'], ['pinterest', 'pinterest'], ['x_twitter', 'x']].forEach(([key, domKey]) => {
        const tagEl = $(`daily-src-${domKey}-tag`);
        if (tagEl && unified[key]) tagEl.textContent = stateMeta(unified[key], 'online').label;
      });
      if (typeof renderDailyPlatformCards === 'function') renderDailyPlatformCards(unified, data.checked_at);
    }
    const searchSummary = $('search-auth-summary');
    if (searchSummary) {
      const parts = [
        `Pixiv ${stateMeta(pixiv, pixiv.logged_in ? 'logged_in' : 'needs_login').label}`,
        `微博 ${stateMeta(weibo, weibo.logged_in ? 'logged_in' : 'needs_login').label}`,
        `小红书 ${xhsMeta.label}`,
      ];
      searchSummary.textContent = parts.join(' · ');
    }
    if (dailyAuthState.platform) {
      const activeInfo = data[dailyAuthState.platform] || unified?.[dailyAuthState.platform] || {};
      const logoutBtn = $('daily-auth-logout');
      if (logoutBtn) logoutBtn.hidden = !activeInfo.logged_in;
    }
    if (typeof syncPlatformConnectModalUI === 'function') syncPlatformConnectModalUI();
  }
  async function loadDailyAuth(refresh = false) {
    const res = await api(`/api/art-collector/auth/status${refresh ? '?refresh=1' : ''}`);
    dailyAuthState.data = res || {};
    renderDailyAuthUI();
    return res;
  }
  function stopDailyAuthPoll() {
    clearTimeout(dailyAuthState.pollTimer);
    dailyAuthState.pollTimer = null;
  }
  function applyAuthBoxState(platform, res) {
    const label = platform === 'weibo' ? '微博' : (platform === 'douyin' ? '抖音 (CLI)' : 'Pixiv');
    const logged = Boolean(res?.logged_in);
    const expired = ['weibo', 'douyin'].includes(platform) && !logged && (res?.state === 'qr_expired' || Boolean(res?.qr_expired));
    const help = $('daily-auth-help');
    const qrWrap = $('daily-auth-qr-wrap');
    const qrImg = $('daily-auth-qr-img');
    const logoutBtn = $('daily-auth-logout');
    if (logoutBtn && platform !== 'douyin') logoutBtn.hidden = !logged;
    const qrDataUrl = string(res?.qr_image_data_url).trim();
    const validQr = /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(qrDataUrl);
    if (qrWrap && qrImg && platform !== 'douyin') {
      if (validQr && !logged && !expired) {
        qrImg.src = qrDataUrl;
        qrWrap.hidden = false;
      } else {
        qrImg.removeAttribute?.('src');
        qrWrap.hidden = true;
      }
    }
    if (platform === 'weibo' && $('connect-weibo-qr-wrap') && $('connect-weibo-qr-img')) {
      if (validQr && !logged && !expired) {
        $('connect-weibo-qr-img').src = qrDataUrl;
        $('connect-weibo-qr-wrap').hidden = false;
      } else {
        $('connect-weibo-qr-img').removeAttribute?.('src');
        $('connect-weibo-qr-wrap').hidden = true;
      }
    }
    if (platform === 'douyin' && $('connect-douyin-qr-wrap') && $('connect-douyin-qr-img')) {
      if (validQr && !logged && !expired) {
        $('connect-douyin-qr-img').src = qrDataUrl;
        $('connect-douyin-qr-wrap').hidden = false;
      } else {
        $('connect-douyin-qr-img').removeAttribute?.('src');
        $('connect-douyin-qr-wrap').hidden = true;
      }
    }
    let msgText = '';
    if (logged) {
      msgText = platform === 'douyin'
        ? `✓ ${label} 扫码授权已就绪（单次授权有效期 24 小时，过期需重扫）。`
        : `✓ ${label} 会话已保存${res.user_label ? `（${res.user_label}）` : ''}；会话过期或平台验证时需重新登录。`;
    } else if (expired && platform === 'weibo' && dailyAuthState.autoRefreshCount < 2) {
      msgText = '二维码已过期，正在自动获取新二维码…';
    } else if (res?.detail) {
      msgText = string(res.detail);
    } else if (platform === 'douyin') {
      msgText = '请用手机抖音 App「扫一扫」扫描下方二维码确认授权（单次授权有效期 24 小时）。';
    } else {
      msgText = platform === 'weibo'
        ? '请用手机微博 App 扫描下方二维码登录；确认后本机保存会话，过期或验证时需重新扫码。'
        : '已在专用浏览器打开 Pixiv 登录页，登录完成后本机保存会话；会话过期或验证受限时需重新登录。';
    }
    if (help && platform !== 'douyin') help.textContent = msgText;
    const modalHelp = $(`connect-${platform}-help`);
    if (modalHelp) modalHelp.textContent = msgText;
    if (typeof syncPlatformConnectModalUI === 'function') syncPlatformConnectModalUI();
    if (logged) {
      dailyAuthState.autoRefreshCount = 0;
      stopDailyAuthPoll();
      const srcBox = $(`daily-src-${platform}`);
      if (srcBox) srcBox.checked = true;
      if (typeof renderDailyScheduleDiff === 'function') renderDailyScheduleDiff();
      loadDailyAuth(true).catch(() => {});
    } else if (platform === 'weibo' && expired && dailyAuthState.autoRefreshCount < 2 && !dailyAuthState.busy) {
      dailyAuthState.autoRefreshCount += 1;
      startDailyAuth('weibo', true, true);
    }
  }
  function scheduleDailyAuthPoll(platform, delayMs = null) {
    stopDailyAuthPoll();
    const modalOpen = Boolean($('platform-connect-dialog')?.open);
    if (!dailyAuthState.platform || ($('daily-auth-box')?.hidden && !modalOpen)) return;
    const interval = delayMs != null ? Math.max(1800, Number(delayMs) || 1800) : (platform === 'douyin' ? 3000 : 1800);
    dailyAuthState.pollTimer = setTimeout(async () => {
      if (dailyAuthState.platform !== platform || ($('daily-auth-box')?.hidden && !$('platform-connect-dialog')?.open)) return;
      try {
        const res = await api(`/api/art-collector/auth/${encodeURIComponent(platform)}/status`);
        dailyAuthState.data[platform] = res;
        renderDailyAuthUI();
        applyAuthBoxState(platform, res);
        const stopDouyin = platform === 'douyin' && ['not_installed', 'qr_expired', 'logged_out', 'error'].includes(string(res?.state));
        if (!res.logged_in && !stopDouyin && !(platform === 'weibo' && (res.state === 'qr_expired' || res.qr_expired) && dailyAuthState.autoRefreshCount <= 2) && (!$('daily-auth-box')?.hidden || $('platform-connect-dialog')?.open)) {
          const nextDelay = platform === 'douyin' && Number(res?.retry_after_seconds) ? Number(res.retry_after_seconds) * 1000 : null;
          scheduleDailyAuthPoll(platform, nextDelay);
        }
      } catch (_) {
        if (!$('daily-auth-box')?.hidden || $('platform-connect-dialog')?.open) scheduleDailyAuthPoll(platform);
      }
    }, interval);
  }
  async function startDailyAuth(platform, refresh = false, isAutoRefresh = false, silentBox = false) {
    if (!['pixiv', 'weibo', 'douyin'].includes(platform)) return;
    stopDailyAuthPoll();
    if (!isAutoRefresh) dailyAuthState.autoRefreshCount = 0;
    dailyAuthState.platform = platform;
    dailyAuthState.busy = true;
    const box = $('daily-auth-box');
    if (box && !silentBox && platform !== 'douyin') box.hidden = false;
    const label = platform === 'weibo' ? '微博' : (platform === 'douyin' ? '抖音 (CLI)' : 'Pixiv');
    if ($('daily-auth-title') && platform !== 'douyin') $('daily-auth-title').textContent = `${label} · 登录并保存会话（过期或验证时需重新登录）`;
    const startingMsg = isAutoRefresh ? '二维码已过期，正在自动获取新二维码…' : (platform === 'douyin' ? '正在调用 douyin-open-cli 生成扫码二维码…' : `正在启动${label}专用登录会话…`);
    if ($('daily-auth-help') && platform !== 'douyin') $('daily-auth-help').textContent = startingMsg;
    if ($(`connect-${platform}-help`)) $(`connect-${platform}-help`).textContent = startingMsg;
    if ($('daily-auth-qr-wrap') && platform !== 'douyin') $('daily-auth-qr-wrap').hidden = true;
    try {
      const res = await dailyPost(`auth/${encodeURIComponent(platform)}/start`, {refresh: Boolean(refresh)});
      dailyAuthState.data[platform] = res;
      renderDailyAuthUI();
      applyAuthBoxState(platform, res);
      if (!res.logged_in && !(platform === 'douyin' && ['not_installed', 'error'].includes(string(res?.state)))) {
        const nextDelay = platform === 'douyin' && Number(res?.retry_after_seconds) ? Number(res.retry_after_seconds) * 1000 : null;
        scheduleDailyAuthPoll(platform, nextDelay);
      }
    } catch (error) {
      const failMsg = platform === 'douyin'
        ? `未能启动抖音 CLI 登录：${error.message}`
        : `未能启动登录会话：${error.message}。可在下方折叠区导入 Cookies 文件备用。`;
      if ($('daily-auth-help') && platform !== 'douyin') $('daily-auth-help').textContent = failMsg;
      if ($(`connect-${platform}-help`)) $(`connect-${platform}-help`).textContent = failMsg;
    } finally {
      dailyAuthState.busy = false;
    }
  }
  async function openCollection(id, selectTarget = false, libraryKey = '') {
    const request = ++state.collectionReadSeq;
    const previousId = state.collectionId;
    state.view = 'collection'; state.collectionId = id;
    if (previousId !== id) { state.collectionData = null; resetFilters(); $('detail-dialog').close(); }
    state.collectionLoading = true; state.collectionError = ''; renderCollectionView();
    try {
      const data = await api(collectionUrl(id, libraryKey));
      if (request !== state.collectionReadSeq || state.view !== 'collection') return;
      state.collectionData = data; state.collectionLoading = false;
      if (data.library_key && state.libraryKey && data.library_key !== state.libraryKey) await loadCollections();
      if (selectTarget) {
        const managedIds = new Set(state.collections.map(folder => string(folder.id)));
        const root = list(data.ancestors).find(folder => managedIds.has(string(folder.id))) || data.folder;
        renderTargetOptions(string(root.id), string(root.id) === id ? '' : id); rememberTarget();
      }
      renderCollectionView();
    } catch (error) {
      if (request !== state.collectionReadSeq || state.view !== 'collection') return;
      state.collectionLoading = false; state.collectionError = error.message; renderCollectionView();
    }
  }
  function renderDailyView() {
    renderViewShell();
    $('library-title').textContent = '画师日更';
    $('library-eyebrow').textContent = '每天收好图，随时找灵感';
    $('library-count').textContent = '';
  }
  const dailyUiState = {
    defaultLimit: 12,
    savedSchedule: null,
    scheduleHealth: null,
    preflight: null,
    activeRunId: '',
    activeRun: null,
    pollTimer: null,
    cancelling: false,
    platforms: null,
    platformsCheckedAt: '',
  };
  function dailyDefaultLimit() {
    return Math.max(1, Math.min(100, Math.round(Number(dailyUiState.defaultLimit) || 12)));
  }
  function dailyPlatformLabel(platform) {
    const labels = {
      artstation: 'ArtStation',
      pinterest: 'Pinterest',
      x_twitter: 'X / Twitter',
      x: 'X / Twitter',
      pixiv: 'Pixiv',
      weibo: '微博',
      xiaohongshu: '小红书',
    };
    return labels[string(platform)] || string(platform || '平台');
  }
  function platformStateInfo(rawState) {
    const map = {
      not_installed: {label: '未安装', tone: 'warn', ok: false},
      not_running: {label: '未启动', tone: 'warn', ok: false},
      checking: {label: '检测中', tone: 'muted', ok: false},
      online: {label: '可直连', tone: 'ok', ok: true},
      needs_login: {label: '待登录', tone: 'warn', ok: false},
      logged_in: {label: '已登录', tone: 'ok', ok: true},
      expired: {label: '会话已过期', tone: 'error', ok: false},
      verification_limited: {label: '验证受限', tone: 'error', ok: false},
      timeout_unknown: {label: '检测超时（状态未知）', tone: 'warn', ok: false},
      error: {label: '连接异常', tone: 'error', ok: false},
      offline: {label: '未启动', tone: 'warn', ok: false},
      not_logged_in: {label: '待登录', tone: 'warn', ok: false},
    };
    return map[string(rawState)] || {label: '状态未知', tone: 'muted', ok: false};
  }
  function platformAccessModeLabel(mode) {
    const map = {
      anonymous: '匿名公开',
      dedicated_chrome: '专用浏览器',
      qr_login: '扫码登录',
      local_service: '本机服务',
      session_import: '会话导入',
    };
    return map[string(mode)] || '';
  }
  function formatDailyClock(iso) {
    const raw = string(iso).trim();
    if (!raw) return '';
    const date = new Date(raw);
    if (Number.isNaN(date.getTime())) return raw.slice(0, 19).replace('T', ' ');
    return date.toLocaleString('zh-CN');
  }
  function dailyRunLabel(run) {
    const outcome = string(run?.outcome);
    if (outcome) {
      const outcomeMap = {
        success: '已完成',
        partial_success: '部分成功',
        no_new_items: run?.degraded ? '无新增（部分来源异常）' : '正常无新增',
        pending_import: '待补导',
        access_failed: '来源访问失败',
        download_failed: '下载失败',
        screening_failed: '筛选失败',
        import_verification_failed: '入库核验失败',
        halted_compliance: '风控暂停',
        cancelled: '已取消',
        preflight_failed: '预检未通过',
        already_running: '已有任务运行中',
        error: '执行失败',
      };
      return outcomeMap[outcome] || '执行异常';
    }
    if (run?.status === 'completed') return '已完成';
    if (run?.status === 'completed_with_pending') return '等待补导';
    if (run?.status === 'halted_compliance') return '风控暂停';
    return Number(run?.totals?.imported) > 0 ? '部分成功（旧记录异常）' : '执行失败';
  }
  function dailyNoNewReasonLabel(reason) {
    const map = {
      all_known_duplicates: '候选均为已收录去重',
      no_match: '上游未返回匹配的新作品',
      all_filtered_out: '候选均未通过画质与审美筛选',
    };
    return map[string(reason)] || '本次未产生符合条件的新增素材';
  }
  function normalizeDailyFunnel(run) {
    const f = run?.funnel && typeof run.funnel === 'object' ? run.funnel : null;
    const t = run?.totals && typeof run.totals === 'object' ? run.totals : {};
    return {
      discovered: Number(f ? f.discovered : t.discovered) || 0,
      downloaded: Number(f ? f.downloaded : t.downloaded) || 0,
      inspected: Number(f ? f.inspected : t.full_res_inspected) || 0,
      passed: Number(f ? f.passed : t.passed) || 0,
      imported_verified: Number(f ? f.imported_verified : t.imported) || 0,
      deduped_known: f && f.deduped_known != null ? Number(f.deduped_known) || 0 : null,
      rejected: Number(t.rejected) || 0,
      pending_import: Number(f ? f.pending_import : t.queued_pending) || 0,
      replayed_from_pending: f && f.replayed_from_pending != null ? Number(f.replayed_from_pending) || 0 : 0,
      isLegacy: !f,
    };
  }
  function buildDailyFunnelNode(run) {
    const funnel = normalizeDailyFunnel(run);
    const wrap = node('div', 'daily-funnel-wrap');
    const stats = node('div', 'daily-stats daily-stats-5');
    for (const [key, label] of [
      ['discovered', '发现候选'],
      ['downloaded', '下载成功'],
      ['inspected', '原图已审'],
      ['passed', '筛选通过'],
      ['imported_verified', '入库核验'],
    ]) {
      const tile = node('div', 'daily-stat');
      tile.append(node('span', '', label), node('strong', '', `${funnel[key]} 张`));
      stats.append(tile);
    }
    wrap.append(stats);
    const extras = node('div', 'daily-funnel-extras');
    if (funnel.deduped_known != null) extras.append(node('span', 'daily-meta-pill', `已知去重 ${funnel.deduped_known} 张`));
    extras.append(node('span', 'daily-meta-pill', `拦截杂图 ${funnel.rejected} 张`));
    extras.append(node('span', 'daily-meta-pill', `待补导 ${funnel.pending_import} 张`));
    if (funnel.replayed_from_pending > 0) extras.append(node('span', 'daily-meta-pill', `补导核验 ${funnel.replayed_from_pending} 张`));
    if (funnel.isLegacy) extras.append(node('span', 'daily-meta-pill', '旧记录（仅含部分阶段计数）'));
    wrap.append(extras);
    return wrap;
  }
  function dailyAttemptStateLabel(attemptState) {
    const map = {
      attempted_ok: '已尝试 · 有候选',
      attempted_empty: '已尝试 · 无结果',
      attempted_failed: '访问失败',
      skipped_unavailable: '不可用已跳过',
      deferred_budget: '额度已满未轮到',
      not_reached: '未轮到',
      cancelled: '已取消',
    };
    return map[string(attemptState)] || string(attemptState || '已记录');
  }
  function dailyStageLabel(stage) {
    const map = {
      preflight: '预检',
      replay: '待补导回放',
      discovery: '发现候选',
      download: '下载原图',
      screening: '原图筛选',
      import: '写入 Eagle',
      verification: '入库核验',
      report: '生成报告',
      schedule: '定时任务',
      setup: '环境核验',
    };
    return map[string(stage)] || string(stage || '执行');
  }
  function triggerDailyNextAction(action, platform) {
    const kind = string(action?.kind);
    if (kind === 'login') {
      if (['pixiv', 'weibo'].includes(string(platform)) && typeof startDailyAuth === 'function') {
        if ($('daily-platforms-disclosure')) $('daily-platforms-disclosure').open = true;
        startDailyAuth(string(platform), false);
      } else if ($('daily-platform-cards')) {
        if ($('daily-platforms-disclosure')) $('daily-platforms-disclosure').open = true;
        $('daily-platform-cards').scrollIntoView?.({behavior: 'smooth', block: 'center'});
      }
      return;
    }
    if (kind === 'network_diagnostic') {
      if ($('daily-platforms-disclosure')) $('daily-platforms-disclosure').open = true;
      if ($('daily-preflight-run')) dailyAction($('daily-preflight-run'), runDailyPreflight);
      else runDailyPreflight().catch(() => {});
      $('daily-preflight-box')?.scrollIntoView?.({behavior: 'smooth', block: 'center'});
      return;
    }
    if (kind === 'start_service') {
      if ($('daily-platforms-disclosure')) $('daily-platforms-disclosure').open = true;
      refreshDailyPlatforms().catch(() => {});
      $('daily-platform-cards')?.scrollIntoView?.({behavior: 'smooth', block: 'center'});
      return;
    }
    if (kind === 'open_eagle') {
      $('daily-eagle')?.scrollIntoView?.({behavior: 'smooth', block: 'center'});
      loadDaily().catch(() => {});
      return;
    }
    if (kind === 'open_schedule') {
      const details = document.querySelector?.('.daily-schedule');
      if (details) details.open = true;
      loadScheduleHealth(true).catch(() => {});
      details?.scrollIntoView?.({behavior: 'smooth', block: 'center'});
      return;
    }
    if (kind === 'open_setup') {
      $('onboarding-dialog')?.showModal?.();
      if (typeof loadOnboardingStatus === 'function') loadOnboardingStatus();
      return;
    }
    if (kind === 'adjust_query') {
      $('daily-collect-query')?.focus?.();
      return;
    }
    if (kind === 'retry') {
      $('daily-collect-now')?.focus?.();
    }
  }
  function buildStructuredErrorsNode(errors) {
    const items = list(errors).filter(Boolean);
    if (!items.length) return null;
    const box = node('div', 'daily-error-list');
    items.forEach(err => {
      const row = node('div', 'daily-error-row');
      const head = node('div', 'daily-error-head');
      const stageBadge = node('span', 'daily-hint-badge', `${dailyStageLabel(err.failed_stage)}${err.platform ? ` · ${dailyPlatformLabel(err.platform)}` : ''}`);
      head.append(stageBadge);
      if (Number(err.count) > 1) head.append(node('span', 'daily-meta-pill', `${Number(err.count)} 次`));
      if (err.sample_host) head.append(node('span', 'daily-meta-pill', string(err.sample_host)));
      const msg = node('p', 'daily-error-msg', string(err.message || '执行步骤遇到异常，请检查对应环节。'));
      row.append(head, msg);
      const act = err.next_action;
      if (act && act.label && act.kind && act.kind !== 'none') {
        const btn = node('button', 'button daily-hint-action', string(act.label));
        btn.type = 'button';
        btn.addEventListener('click', () => triggerDailyNextAction(act, err.platform));
        row.append(btn);
      }
      box.append(row);
    });
    return box;
  }
  function buildPlatformBreakdownNode(rows) {
    const items = list(rows).filter(Boolean);
    if (!items.length) return null;
    const box = node('div', 'daily-breakdown-list');
    items.forEach(row => {
      const attempt = string(row.attempt_state || row.status);
      const isBad = ['attempted_failed', 'skipped_unavailable', 'cancelled'].includes(attempt);
      const item = node('div', `daily-breakdown-row${isBad ? ' is-warn' : ''}`);
      const left = node('div', 'daily-breakdown-main');
      left.append(
        node('b', '', string(row.label || dailyPlatformLabel(row.platform))),
        node('span', 'daily-meta-pill', dailyAttemptStateLabel(row.attempt_state || row.status))
      );
      if (row.quota != null) left.append(node('span', 'daily-meta-pill', `额度 ${Number(row.quota) || 0}`));
      const metrics = node('span', 'daily-breakdown-counts', `发现 ${Number(row.discovered ?? row.found) || 0} · 下载 ${Number(row.downloaded) || 0} · 审核 ${Number(row.inspected) || 0} · 入库 ${Number(row.imported_verified) || 0}`);
      item.append(left, metrics);
      if (row.note || row.action_hint) {
        item.append(node('small', 'field-help', string(row.action_hint || row.note)));
      }
      if (row.next_action && row.next_action.label && row.next_action.kind && row.next_action.kind !== 'none') {
        const btn = node('button', 'button daily-hint-action', string(row.next_action.label));
        btn.type = 'button';
        btn.addEventListener('click', () => triggerDailyNextAction(row.next_action, row.platform));
        item.append(btn);
      }
      box.append(item);
    });
    return box;
  }
  function renderDailyPlatformCards(platformsObj, checkedAt) {
    if (platformsObj && typeof platformsObj === 'object') {
      dailyUiState.platforms = platformsObj;
      if (checkedAt) dailyUiState.platformsCheckedAt = string(checkedAt);
    }
    const checkedEl = $('daily-platforms-checked-at');
    if (checkedEl) {
      checkedEl.textContent = dailyUiState.platformsCheckedAt ? `上次检测：${formatDailyClock(dailyUiState.platformsCheckedAt)}` : '';
    }
    const container = $('daily-platform-cards');
    const sourceMap = dailyUiState.platforms;
    if (!container || !sourceMap) return;
    const order = ['artstation', 'pinterest', 'x_twitter', 'pixiv', 'weibo', 'xiaohongshu'];
    const cards = order.filter(k => sourceMap[k]).map(key => {
      const info = sourceMap[key];
      const meta = platformStateInfo(info.state);
      const card = node('div', `daily-platform-card is-${meta.tone}`);
      const top = node('div', 'daily-platform-card-top');
      top.append(
        node('b', '', string(info.label || dailyPlatformLabel(key))),
        node('span', `daily-state-pill is-${meta.tone}`, meta.label)
      );
      const subParts = [];
      const modeLabel = platformAccessModeLabel(info.access_mode);
      if (modeLabel) subParts.push(modeLabel);
      if (info.stale) subParts.push('缓存');
      if (info.checked_at) subParts.push(formatDailyClock(info.checked_at));
      card.append(top);
      if (info.detail) card.append(node('small', 'daily-platform-detail', string(info.detail)));
      if (subParts.length) card.append(node('small', 'daily-platform-meta', subParts.join(' · ')));
      return card;
    });
    container.replaceChildren(...cards);
    const globalMeta = $('daily-global-meta');
    if (cards.length) {
      const entries = order.filter(k => sourceMap[k]).map(k => sourceMap[k]);
      const readyCount = entries.filter(e => ['online', 'logged_in'].includes(string(e.state))).length;
      const timeoutCount = entries.filter(e => string(e.state) === 'timeout_unknown').length;
      const parts = [`平台就绪 ${readyCount}/${entries.length}`];
      if (timeoutCount > 0) parts.push(`${timeoutCount} 个检测超时`);
      if (dailyUiState.platformsCheckedAt) parts.push(`更新于 ${formatDailyClock(dailyUiState.platformsCheckedAt)}`);
      if (globalMeta) {
        globalMeta.textContent = parts.join(' · ');
        globalMeta.hidden = false;
      }
      const summaryPill = $('daily-platforms-summary-pill');
      if (summaryPill) {
        const pillParts = [`已就绪 ${readyCount}/${entries.length}`, '自动全平台检索'];
        if (timeoutCount > 0) pillParts.push(`${timeoutCount} 超时`);
        summaryPill.textContent = pillParts.join(' · ');
      }
    }
    const hubList = $('hub-platforms-list');
    if (hubList && sourceMap) {
      const hubCards = order.filter(k => sourceMap[k]).map(key => {
        const info = sourceMap[key];
        const meta = platformStateInfo(info.state);
        const card = node('div', `daily-platform-card is-${meta.tone}`);
        const top = node('div', 'daily-platform-card-top');
        top.append(node('b', '', string(info.label || dailyPlatformLabel(key))), node('span', `daily-state-pill is-${meta.tone}`, meta.label));
        card.append(top);
        if (info.detail) card.append(node('small', 'daily-platform-detail', string(info.detail)));
        return card;
      });
      hubList.replaceChildren(...hubCards);
    }
  }
  async function refreshDailyPlatforms() {
    const res = await api('/api/art-collector/platforms/status?refresh=1');
    if (res && res.platforms) {
      if (typeof dailyAuthState !== 'undefined') {
        dailyAuthState.data = {...(dailyAuthState.data || {}), platforms: res.platforms, checked_at: res.checked_at};
        if (typeof renderDailyAuthUI === 'function') renderDailyAuthUI();
      }
      renderDailyPlatformCards(res.platforms, res.checked_at);
    }
    return '平台连接状态已刷新。';
  }
  function renderDailyPreflight(data) {
    dailyUiState.preflight = data || null;
    const box = $('daily-preflight-box');
    const summaryEl = $('daily-preflight-summary');
    const hostsEl = $('daily-preflight-hosts');
    if (!box || !summaryEl || !hostsEl) return;
    if (!data) { box.hidden = true; return; }
    box.hidden = false;
    const modeLabels = {direct: '直连公网', fake_ip_tun: '代理 Fake-IP (TUN)', unknown: '未知网络模式'};
    const verdictLabels = {
      ok: '公网直连通过',
      ok_fake_ip_allowlisted: 'Fake-IP 白名单放行',
      blocked_non_public: '非公网地址拦截',
      blocked_fake_ip: 'Fake-IP 策略拦截',
      dns_failed: 'DNS 解析失败',
      http_error: 'HTTP 异常',
      timeout: '解析超时',
    };
    const summary = data.summary || {};
    const parts = [
      summary.ok ? '✓ 下载链路预检通过' : `⚠ ${string(summary.message || '下载链路存在阻塞')}`,
      `网络模式：${modeLabels[string(data.network_mode)] || '未知'}`,
      `Fake-IP 策略：${string(data.fake_ip_policy || 'allowlist') === 'allowlist' ? 'CDN 白名单放行' : '严格拦截'}`,
    ];
    if (data.proxy_env_detected) parts.push('检测到代理环境变量（下载器保持直连校验）');
    if (data.checked_at) parts.push(`检测于 ${formatDailyClock(data.checked_at)}`);
    summaryEl.textContent = parts.join(' · ');
    const hostRows = list(data.hosts).map(row => {
      const ok = !row.error_code;
      const pill = node('div', `daily-preflight-host ${ok ? 'is-ok' : 'is-warn'}`);
      pill.append(
        node('b', '', `${dailyPlatformLabel(row.platform)} (${string(row.host)})`),
        node('span', '', verdictLabels[string(row.verdict)] || string(row.verdict || '未知'))
      );
      return pill;
    });
    hostsEl.replaceChildren(...hostRows);
    if ($('hub-preflight-summary')) $('hub-preflight-summary').textContent = summaryEl.textContent;
    if ($('hub-preflight-hosts')) {
      $('hub-preflight-hosts').replaceChildren(...list(data.hosts).map(row => {
        const ok = !row.error_code;
        const pill = node('div', `daily-preflight-host ${ok ? 'is-ok' : 'is-warn'}`);
        pill.append(
          node('b', '', `${dailyPlatformLabel(row.platform)} (${string(row.host)})`),
          node('span', '', verdictLabels[string(row.verdict)] || string(row.verdict || '未知'))
        );
        return pill;
      }));
    }
  }
  async function runDailyPreflight() {
    const platforms = selectedDailyPlatforms();
    const res = await dailyPost('download/preflight', {platforms});
    renderDailyPreflight(res);
    return res?.summary?.ok ? '下载链路预检通过，可开始自动采集。' : (string(res?.summary?.message) || '下载链路预检发现异常，请查看主机明细。');
  }
  function renderDailyScheduleDiff() {
    const box = $('daily-schedule-diff');
    const textEl = $('daily-schedule-diff-text');
    const saved = dailyUiState.savedSchedule;
    if (!box || !textEl || !saved) { if (box) box.hidden = true; return; }
    const curPlatforms = [...selectedDailyPlatforms()].sort();
    const savedPlatforms = [...list(saved.platforms)].sort();
    const curLimit = Math.max(1, Math.min(100, Math.round(Number($('daily-collect-limit')?.value) || dailyDefaultLimit())));
    const savedLimit = Number(saved.limit) || dailyDefaultLimit();
    const curFolder = string($('daily-target-folder')?.value || '');
    const savedFolder = string(saved.target_folder_id || '');
    const curQuery = string($('daily-collect-query')?.value || '').trim();
    const savedQuery = string(saved.query || '').trim();
    const diffs = [];
    if (curLimit !== savedLimit) diffs.push(`候选额度（本次 ${curLimit} vs 定时 ${savedLimit}）`);
    if (curPlatforms.join(',') !== savedPlatforms.join(',')) diffs.push(`平台（本次 ${curPlatforms.length} 个 vs 定时 ${savedPlatforms.length} 个）`);
    if (curFolder !== savedFolder) diffs.push('Eagle 目标目录不同');
    if (curQuery !== savedQuery) diffs.push('检索词不同');
    if (!diffs.length) {
      box.hidden = true;
      textEl.textContent = '';
      return;
    }
    box.hidden = false;
    textEl.textContent = `本次执行与每日定时配置有差异：${diffs.join('、')}。修改上方不会自动改变定时任务。`;
  }
  function loadScheduleIntoRunConfig() {
    const saved = dailyUiState.savedSchedule;
    if (!saved) return;
    const savedSet = new Set(list(saved.platforms));
    const map = [['daily-src-artstation', 'artstation'], ['daily-src-pinterest', 'pinterest'], ['daily-src-x', 'x_twitter'], ['daily-src-pixiv', 'pixiv'], ['daily-src-weibo', 'weibo'], ['daily-src-xhs', 'xiaohongshu']];
    if (savedSet.size) {
      map.forEach(([id, name]) => { if ($(id)) $(id).checked = savedSet.has(name); });
      if (typeof persistDailyPlatforms === 'function') persistDailyPlatforms();
    }
    const nextLimit = Number(saved.limit) || dailyDefaultLimit();
    if (typeof syncDailyLimit === 'function') syncDailyLimit(nextLimit);
    else if ($('daily-collect-limit')) $('daily-collect-limit').value = string(nextLimit);
    try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-daily-limit', string(nextLimit)); } catch (_) {}
    if ($('daily-target-folder')) $('daily-target-folder').value = string(saved.target_folder_id || '');
    if ($('daily-collect-query')) $('daily-collect-query').value = string(saved.query || '');
    renderDailyScheduleDiff();
    if ($('daily-status')) $('daily-status').textContent = '已将每日定时配置载入到本次执行。';
  }
  async function syncRunConfigToSchedule() {
    return dailySchedule(false, true);
  }
  function renderDailyScheduleHealth(health) {
    dailyUiState.scheduleHealth = health || null;
    const pill = $('daily-schedule-health-pill');
    const summaryEl = $('daily-schedule-health-summary');
    const detailsEl = $('daily-schedule-health-details');
    const healthLabels = {
      healthy: '系统任务正常',
      degraded: '部分依赖异常',
      failing: '任务异常/未启用',
      not_installed: '未安装系统任务',
      unknown: '待实时核验',
    };
    const key = string(health?.health || '');
    if (pill) {
      if (key) {
        pill.hidden = false;
        pill.textContent = healthLabels[key] || '状态未知';
        pill.className = `daily-health-pill is-${key}`;
      } else {
        pill.hidden = true;
      }
    }
    if (!summaryEl || !detailsEl) return;
    if (!health) {
      summaryEl.textContent = '尚未执行实时系统任务核验（仅检测了本地配置文件）。点击「实时检查系统任务」核验系统启用状态与最近结果。';
      detailsEl.replaceChildren();
      return;
    }
    const osTask = health.os_task || {};
    const biz = health.last_business_run || null;
    const deps = health.dependencies || {};
    const rows = [];
    rows.push(node('span', 'daily-meta-pill', `综合健康：${healthLabels[key] || '未知'}`));
    if (osTask.queried) {
      rows.push(node('span', 'daily-meta-pill', `系统注册：${osTask.exists ? (osTask.enabled === false ? '已注册但已禁用' : `已启用 (${string(osTask.state || '就绪')})`) : (osTask.exists === false ? '未在系统中注册' : '查询未确认')}`));
      if (osTask.next_run_at) rows.push(node('span', 'daily-meta-pill', `下次运行：${formatDailyClock(osTask.next_run_at)}`));
      if (osTask.last_run_at) rows.push(node('span', 'daily-meta-pill', `最近调度：${formatDailyClock(osTask.last_run_at)}`));
      if (osTask.last_result_code != null) {
        const meaning = osTask.last_result_meaning ? dailyRunLabel({outcome: osTask.last_result_meaning}) : '';
        rows.push(node('span', 'daily-meta-pill', `系统退出码：${osTask.last_result_code}${meaning ? `（${meaning}）` : ''}`));
      }
    }
    if (biz && biz.run_id) {
      rows.push(node('span', 'daily-meta-pill', `最近业务结果：${dailyRunLabel(biz)}${biz.finished_at ? ` · ${formatDailyClock(biz.finished_at)}` : ''}`));
    }
    if (deps.workbench_service) {
      const svcMap = {installed: '已安装', missing: '未安装', unknown: '未知'};
      rows.push(node('span', 'daily-meta-pill', `常驻服务：${svcMap[string(deps.workbench_service)] || string(deps.workbench_service)}`));
    }
    if (deps.xiaohongshu) {
      rows.push(node('span', 'daily-meta-pill', `小红书依赖：${platformStateInfo(deps.xiaohongshu).label}`));
    }
    summaryEl.textContent = health.checked_at ? `系统定时健康核验时间：${formatDailyClock(health.checked_at)}` : '已完成系统定时核验';
    detailsEl.replaceChildren(...rows);
    if ($('hub-schedule-summary')) $('hub-schedule-summary').textContent = $('daily-schedule-meta')?.textContent || summaryEl.textContent;
    if ($('hub-schedule-details')) {
      $('hub-schedule-details').replaceChildren(...rows.map(r => node('span', 'daily-meta-pill', r.textContent)));
    }
  }
  async function loadScheduleHealth(refresh = true) {
    const res = await api(`/api/art-collector/schedule/health?refresh=${refresh ? '1' : '0'}`);
    renderDailyScheduleHealth(res);
    return '系统定时任务健康状态已更新。';
  }
  function stopDailyRunPoll() {
    clearTimeout(dailyUiState.pollTimer);
    dailyUiState.pollTimer = null;
  }
  function saveActiveDailyRunId(runId) {
    try {
      if (typeof sessionStorage !== 'undefined') {
        if (runId) sessionStorage.setItem('reference-desk-active-daily-run', string(runId));
        else sessionStorage.removeItem('reference-desk-active-daily-run');
      }
    } catch (_) {}
  }
  function renderDailyLiveProgress(progress) {
    const panel = $('daily-live-progress');
    const stageEl = $('daily-live-stage');
    const metaEl = $('daily-live-meta');
    const funnelEl = $('daily-live-funnel');
    const cancelBtn = $('daily-collect-cancel');
    const pill = $('daily-active-run-pill');
    const active = Boolean(progress && ['queued', 'running'].includes(string(progress.state)));
    if (pill) {
      pill.hidden = !active;
      if (active) pill.textContent = `采集中 · ${dailyStageLabel(progress.stage)}${progress.current_platform ? ` (${dailyPlatformLabel(progress.current_platform)})` : ''}`;
    }
    if (cancelBtn) {
      cancelBtn.hidden = !active;
      cancelBtn.disabled = !active || dailyUiState.cancelling || Boolean(progress?.cancel_requested);
      cancelBtn.textContent = (dailyUiState.cancelling || progress?.cancel_requested) ? '正在停止…' : '停止本次任务';
    }
    if ($('daily-collect-now')) $('daily-collect-now').disabled = active;
    if (!panel) return;
    panel.hidden = !active;
    if (!active) return;
    if (stageEl) {
      const stateText = progress.cancel_requested ? '正在安全停止当前任务…' : (progress.state === 'queued' ? '任务已排队，准备启动…' : `正在执行：${dailyStageLabel(progress.stage)}`);
      stageEl.textContent = `${stateText}${progress.current_platform ? ` · 当前平台：${dailyPlatformLabel(progress.current_platform)}` : ''}`;
    }
    if (metaEl) {
      const parts = [];
      if (progress.run_id) parts.push(`任务 ${string(progress.run_id)}`);
      if (progress.updated_at) parts.push(`最后活动 ${formatDailyClock(progress.updated_at)}`);
      metaEl.textContent = parts.join(' · ');
    }
    if (funnelEl && progress.funnel) {
      funnelEl.replaceChildren(buildDailyFunnelNode({funnel: progress.funnel}));
    }
  }
  function renderDailyRuns(runs, foldersReady) {
    const container = $('daily-runs');
    container.replaceChildren();
    if (!runs.length) {
      container.append(node('p', 'daily-empty', '还没有收图记录。连好 Eagle、完成上方平台检查后，每次收获会显示在这里。'));
    } else {
      const latest = runs[0];
      const header = node('div', 'daily-run-heading');
      header.append(node('b', '', '最近一次收图'), node('span', 'daily-badge', dailyRunLabel(latest)));
      container.append(header);
      container.append(buildDailyFunnelNode(latest));
      const outcome = string(latest.outcome);
      if (outcome === 'no_new_items') {
        const reasonText = dailyNoNewReasonLabel(latest.no_new_reason);
        container.append(node('p', 'field-help', `${reasonText}${latest.degraded ? '（部分已选平台访问异常，请查看明细）' : ''}。`));
      } else if (outcome === 'pending_import' || (!outcome && latest.status === 'completed_with_pending')) {
        container.append(node('p', 'field-help', '好图已暂存，打开 Eagle 后可在上方点击「一键补导」。'));
      } else if ((outcome && !['success', 'no_new_items'].includes(outcome)) || (!outcome && latest.status !== 'completed')) {
        const errNode = buildStructuredErrorsNode(latest.structured_errors);
        if (errNode) container.append(errNode);
        else container.append(node('p', 'field-help', '本次任务存在未完成或异常步骤，已保存的图片会保留。可在高级设置查看详细日志。'));
      }
      const breakdownNode = buildPlatformBreakdownNode(latest.platform_breakdown);
      if (breakdownNode) container.append(breakdownNode);
      for (const run of runs.slice(1, 5)) {
        const date = new Date(run.finished_at || run.started_at);
        const importedCount = normalizeDailyFunnel(run).imported_verified;
        container.append(node('p', 'daily-run', `${Number.isNaN(date.getTime()) ? '此前收图' : date.toLocaleString('zh-CN')} · ${dailyRunLabel(run)} · 入库核验 ${importedCount} 张`));
      }
    }
    container.append(node('p', 'field-help', foldersReady ? '好图按主题整理到以下目录' : '连接并建好目录后，好图会按主题整理'));
    const folders = node('div', 'daily-folder-pills');
    ['00 待分类', '01 场景环境', '02 角色与二次元', '03 道具与载具', '04 光影与色彩', '05 3D 材质与模型', '06 动效与分镜', '07 平面与运营'].forEach(label => folders.append(node('span', '', label)));
    container.append(folders);
  }
  function renderEvolutionObservatory(obs) {
    const root = $('daily-evolution-observatory');
    if (!root) return;
    if (typeof state !== 'undefined') {
      state.observatory = obs || null;
      if (obs && obs.preferences) state.preferences = obs.preferences;
      if (obs && Array.isArray(obs.recommended_queries)) state.recommendedQueries = obs.recommended_queries;
    }
    if (typeof renderVisualPreferenceStrip === 'function') renderVisualPreferenceStrip();
    if (typeof renderRecommendedQueries === 'function') renderRecommendedQueries(obs?.recommended_queries);
    const driftEl = $('daily-evo-drift');
    const platformsEl = $('daily-evo-platforms');
    const seedsEl = $('daily-evo-seeds');
    const seedsToggle = $('daily-evo-seeds-toggle');
    const prefsEl = $('daily-evo-preferences');
    const eventsEl = $('daily-evo-events');
    if (!obs || typeof obs !== 'object') {
      if (driftEl) driftEl.hidden = true;
      if (prefsEl) prefsEl.hidden = true;
      if (eventsEl) eventsEl.hidden = true;
      if (seedsToggle) seedsToggle.hidden = true;
      if (platformsEl) platformsEl.replaceChildren(node('p', 'evo-empty', '尚无足够样本，运行自动收图后将显示平台产出遥测。'));
      if (seedsEl) seedsEl.replaceChildren(node('p', 'evo-empty', '尚无足够样本，完成首轮有效入库后再调整种子权重。'));
      return;
    }
    const platformRows = list(obs.platform_yield);
    const seedRows = list(obs.seed_leaderboard);
    const prefsObj = obs.preferences || {};
    const eventRows = list(obs.recent_events);
    const totalImported = platformRows.reduce((s, r) => s + (Number(r.imported) || 0), 0);
    const totalReviewed = platformRows.reduce((s, r) => s + (Number(r.passed) || 0) + (Number(r.rejected) || 0), 0);
    const hasRealSamples = totalImported > 0 || totalReviewed > 0;
    const actionsEl = $('daily-evo-actions');
    const gridEl = $('daily-evo-grid');
    if (!hasRealSamples) {
      if (actionsEl) actionsEl.hidden = true;
      if (gridEl) gridEl.hidden = true;
      if (driftEl) {
        driftEl.hidden = false;
        driftEl.classList?.toggle('has-alerts', false);
        driftEl.replaceChildren(node('span', '', '尚无足够样本：完成首轮有效入库后再解锁平台产出遥测与种子权重调控。'));
      }
      if (platformsEl) platformsEl.replaceChildren();
      if (seedsEl) seedsEl.replaceChildren();
      if (seedsToggle) seedsToggle.hidden = true;
      if (prefsEl) prefsEl.hidden = true;
      if (eventsEl) eventsEl.hidden = true;
      if ($('hub-evo-empty-gate')) $('hub-evo-empty-gate').hidden = false;
      if ($('hub-evo-content')) $('hub-evo-content').hidden = true;
      return;
    }
    if (actionsEl) actionsEl.hidden = false;
    if (gridEl) gridEl.hidden = false;
    if ($('hub-evo-empty-gate')) $('hub-evo-empty-gate').hidden = true;
    if ($('hub-evo-content')) $('hub-evo-content').hidden = false;
    if ($('hub-evo-summary')) $('hub-evo-summary').textContent = `已累计审核 ${totalReviewed} 张、入库 ${totalImported} 张；可在下方查看各平台产出或运行安全调优。`;
    if ($('hub-evo-platforms')) {
      $('hub-evo-platforms').replaceChildren(...platformRows.map(row => {
        const passPct = Math.round(Math.max(0, Math.min(1, Number(row.pass_rate) || 0)) * 100);
        return node('div', 'evo-platform-row', `${string(row.label || row.platform)} · 发现 ${Number(row.discovered) || 0} · 通过 ${Number(row.passed) || 0} · 入库 ${Number(row.imported) || 0} · 通过率 ${passPct}%`);
      }));
    }
    if (driftEl) {
      const drift = obs.drift || {};
      const alerts = list(drift.alerts).map(string).filter(Boolean);
      const diff = drift.last_diff || {};
      driftEl.hidden = false;
      driftEl.classList?.toggle('has-alerts', alerts.length > 0);
      const passPct = Number.isFinite(Number(drift.pass_rate)) ? `${Math.round(Number(drift.pass_rate) * 100)}%` : '—';
      const fpPct = Number.isFinite(Number(drift.false_positive_rate)) ? `${Math.round(Number(drift.false_positive_rate) * 100)}%` : '—';
      const movePct = Number.isFinite(Number(drift.non_triage_move_rate)) ? `${Math.round(Number(drift.non_triage_move_rate) * 100)}%` : '—';
      const metrics = node('div', 'evo-drift-metrics');
      metrics.append(
        node('span', '', `通过率 ${passPct}`),
        node('span', '', `误收率 ${fpPct}`),
        node('span', '', `改目录率 ${movePct}`),
        node('span', '', `近期整理：移动 ${Number(diff.moved_folder_count) || 0} / 移除 ${Number(diff.deleted_or_trashed_count) || 0} / 标星 ${Number(diff.star_rated_count) || 0}`)
      );
      const alertText = node('span', '', alerts.length ? `提示：${alerts.join('；')}` : '护栏状态正常 · 指标稳定');
      driftEl.replaceChildren(alertText, metrics);
    }
    if (platformsEl) {
      if (!platformRows.length) {
        platformsEl.replaceChildren(node('p', 'evo-empty', '暂无平台历史采样记录。'));
      } else {
        platformsEl.replaceChildren(...platformRows.map(row => {
          const item = node('div', 'evo-platform-row');
          const top = node('div', 'evo-platform-top');
          const passPct = Math.round(Math.max(0, Math.min(1, Number(row.pass_rate) || 0)) * 100);
          top.append(node('span', '', string(row.label || row.platform || '平台')), node('span', '', `入库 ${Number(row.imported) || 0} · 通过率 ${passPct}%`));
          const bar = node('div', 'evo-platform-bar');
          const fill = node('span');
          if (fill.style) fill.style.width = `${Math.max(passPct, Number(row.discovered) > 0 ? 6 : 0)}%`;
          bar.append(fill);
          const meta = node('div', 'evo-platform-meta', `发现 ${Number(row.discovered) || 0} · 通过 ${Number(row.passed) || 0} · 均分 ${Number.isFinite(Number(row.avg_score)) ? Number(row.avg_score).toFixed(1) : '—'}`);
          item.append(top, bar, meta);
          return item;
        }));
      }
    }
    if (seedsEl) {
      const expanded = typeof state !== 'undefined' && Boolean(state.evoSeedsExpanded);
      if (seedsToggle) {
        if (seedRows.length > 6) {
          seedsToggle.hidden = false;
          seedsToggle.textContent = expanded ? '收起至前 6 个' : `展开全部 ${seedRows.length} 个种子`;
        } else {
          seedsToggle.hidden = true;
        }
      }
      if (!seedRows.length) {
        seedsEl.replaceChildren(node('p', 'evo-empty', '暂无可调控种子。'));
      } else {
        const shownSeeds = expanded ? seedRows : seedRows.slice(0, 6);
        seedsEl.replaceChildren(...shownSeeds.map(seed => {
          const isCooldown = string(seed.status) === 'cooldown';
          const row = node('div', `evo-seed-row${isCooldown ? ' is-cooldown' : ''}`);
          const info = node('div', 'evo-seed-info');
          const title = node('div', 'evo-seed-title');
          const weightVal = Number.isFinite(Number(seed.weight)) ? Number(seed.weight).toFixed(2) : '1.00';
          title.append(node('span', 'evo-seed-weight', `${weightVal}x`), node('span', '', `${string(seed.platform_label || seed.platform)} · ${string(seed.term || seed.seed_id)}`));
          const passPct = Math.round(Math.max(0, Math.min(1, Number(seed.pass_rate) || 0)) * 100);
          const meta = node('div', 'evo-seed-meta', `${isCooldown ? '冷却中 · ' : ''}采样 ${Number(seed.candidates_found) || 0} · 通过 ${passPct}% · 均分 ${Number.isFinite(Number(seed.avg_score)) ? Number(seed.avg_score).toFixed(1) : '—'}`);
          info.append(title, meta);
          const actions = node('div', 'evo-seed-actions');
          const makeBtn = (label, action, titleText) => {
            const btn = node('button', 'evo-chip-btn', label);
            btn.type = 'button';
            btn.title = titleText;
            btn.addEventListener('click', () => adjustEvolutionSeed(string(seed.seed_id), action, btn));
            return btn;
          };
          actions.append(
            makeBtn('↑', 'boost', '加权 +0.15'),
            makeBtn('↓', 'demote', '降权 -0.15'),
            makeBtn(isCooldown ? '恢复' : '冷却', isCooldown ? 'activate' : 'cooldown', isCooldown ? '恢复该种子启用' : '暂停冷却该种子')
          );
          row.append(info, actions);
          return row;
        }));
      }
    }
    if (prefsEl) {
      const liked = list(prefsObj.liked_cues).slice(0, 5).map(c => `+${string(c.cue)}(${Number(c.count) || 1})`);
      const disliked = list(prefsObj.disliked_cues).slice(0, 4).map(c => `-${string(c.cue)}(${Number(c.count) || 1})`);
      if (liked.length || disliked.length) {
        prefsEl.hidden = false;
        prefsEl.replaceChildren(node('b', '', `审美偏好（${Number(prefsObj.total_feedback) || 0} 条）：`), ...[...liked, ...disliked].map(txt => node('span', 'daily-badge', txt)));
      } else {
        prefsEl.hidden = true;
      }
    }
    if (eventsEl) {
      const evs = eventRows.slice(0, 4);
      if (evs.length) {
        eventsEl.hidden = false;
        eventsEl.replaceChildren(...evs.map(ev => node('div', 'evo-event-item', `${string(ev.timestamp).slice(0, 16).replace('T', ' ')} · ${string(ev.target_id || ev.event_type)} (${string(ev.before)} → ${string(ev.after)}) · ${string(ev.rationale)}`)));
      } else {
        eventsEl.hidden = true;
      }
    }
  }
  async function adjustEvolutionSeed(seedId, action, button) {
    if (!seedId) return;
    await dailyAction(button, async () => {
      const data = await dailyPost('evolution/seed', {seed_id: seedId, action});
      if (data && data.observatory) renderEvolutionObservatory(data.observatory);
      return `已调整 ${seedId}（权重 ${Number(data.weight ?? 1).toFixed(2)}x · ${data.status === 'cooldown' ? '冷却' : '启用'}）`;
    });
  }
  function reconcileActiveDailyRun(active) {
    if (active && ['queued', 'running'].includes(string(active.state)) && active.run_id) {
      dailyUiState.activeRunId = string(active.run_id);
      dailyUiState.activeRun = active;
      saveActiveDailyRunId(dailyUiState.activeRunId);
      renderDailyLiveProgress(active);
      if (!dailyUiState.pollTimer) scheduleDailyRunPoll(dailyUiState.activeRunId);
    } else if (!dailyUiState.pollTimer) {
      dailyUiState.activeRunId = '';
      dailyUiState.activeRun = null;
      saveActiveDailyRunId('');
      renderDailyLiveProgress(null);
    }
  }
  async function loadDaily() {
    const [status, history] = await Promise.all([api('/api/art-collector/status'), api('/api/art-collector/runs')]);
    const online = Boolean(status.eagle?.online);
    const ready = Boolean(status.eagle?.folders_complete);
    $('daily-eagle').textContent = online ? `✓ Eagle 已连接${ready ? ' · 画师日更 8 个分类目录已就绪' : ''}` : '请先打开 Eagle，连接后就能把好图收进去。';
    const counts = status.eagle_folder_counts;
    $('daily-eagle-counts').textContent = (online && counts && list(counts.folders).length)
      ? `Eagle「画师日更」当前共有 ${Number(counts.total) || 0} 张（${list(counts.folders).filter(f => Number(f.count) > 0).map(f => `${f.name} ${f.count}`).join(' · ')}）`
      : '';
    $('daily-folders').textContent = ready ? '00–07 分类目录已就绪' : '第一次使用？点一下，为好图建好分类目录。';
    $('daily-folders').hidden = online && ready;
    $('daily-init').hidden = ready;
    const pending = Number(status.pending_count) || 0;
    $('daily-pending').textContent = pending > 0 ? `有 ${pending} 张图待补进 Eagle` : '暂无待补导图片';
    $('daily-replay').hidden = pending <= 0;
    const scheduleInfo = status.schedule || {};
    if (Number(scheduleInfo.defaults?.limit) > 0) {
      dailyUiState.defaultLimit = Number(scheduleInfo.defaults.limit);
      let hasStoredLimit = false;
      try { hasStoredLimit = typeof localStorage !== 'undefined' && Boolean(localStorage.getItem('reference-desk-daily-limit')); } catch (_) {}
      if (!hasStoredLimit && typeof syncDailyLimit === 'function') syncDailyLimit(dailyUiState.defaultLimit);
    }
    dailyUiState.savedSchedule = scheduleInfo;
    const savedTimes = list(scheduleInfo.times).join(', ') || '09:00, 21:00';
    $('daily-schedule-badge').textContent = savedTimes;
    if (document.activeElement !== $('daily-times')) $('daily-times').value = list(scheduleInfo.times).join(',') || '09:00,21:00';
    const schedMetaEl = $('daily-schedule-meta');
    if (schedMetaEl) {
      const schedPlatforms = list(scheduleInfo.platforms);
      const schedLimit = Number(scheduleInfo.limit) || dailyDefaultLimit();
      const schedFolder = string(scheduleInfo.target_folder_name || (scheduleInfo.target_folder_id ? '指定目录' : '画师日更 00–07'));
      const osHealth = scheduleInfo.os_health || null;
      const healthText = osHealth
        ? ({healthy: '系统任务已核验正常', degraded: '系统任务部分依赖异常', failing: '系统任务异常/未启用', not_installed: '未安装系统任务', unknown: '系统任务待核验'}[string(osHealth.health)] || '系统任务待核验')
        : (scheduleInfo.installed ? '配置文件已生成（待实时核验系统任务）' : '尚未保存系统定时任务');
      const savedAtText = scheduleInfo.saved_at ? ` · 保存于 ${formatDailyClock(scheduleInfo.saved_at)}` : '';
      schedMetaEl.textContent = (schedPlatforms.length || Number(scheduleInfo.limit) > 0)
        ? `${healthText} · 候选额度 ${schedLimit} · ${schedPlatforms.length ? schedPlatforms.map(dailyPlatformLabel).join(' / ') : '默认平台'} · 目标：${schedFolder}${savedAtText}`
        : `${healthText} · 可勾选上方开关把本次平台、候选额度与目录同步到定时任务。`;
    }
    renderDailyScheduleHealth(scheduleInfo.os_health || dailyUiState.scheduleHealth || null);
    if (status.platforms) renderDailyPlatformCards(status.platforms, status.checked_at);
    const runs = list(history.runs);
    renderDailyRuns(runs, ready);
    const evolution = status.evolution || {};
    $('daily-evolution-summary').textContent = list(evolution.alerts).length ? '有一些整理建议待查看，已收好的图片会保留。' : `已记下 ${evolution.lessons_count || 0} 条整理经验，慢慢更懂你的喜好。`;
    renderEvolutionObservatory(status.observatory || evolution.observatory || null);
    $('daily-debug-output').hidden = false;
    $('daily-debug-output').textContent = JSON.stringify({runs, evolution}, null, 2);
    if (typeof renderDailyTargetFolders === 'function') renderDailyTargetFolders();
    renderDailyScheduleDiff();
    reconcileActiveDailyRun(status.active_run || null);
    if (typeof loadDailyAuth === 'function') await loadDailyAuth().catch(() => {});
  }
  async function dailyAction(button, action) {
    button.disabled = true;
    $('daily-status').textContent = '正在处理，请稍等…';
    try { const message = await action(); $('daily-status').textContent = message || '已完成'; }
    catch (error) {
      const structuredMsg = error?.data?.error?.message;
      const rawMsg = string(error?.message);
      const safeUserMsg = structuredMsg
        ? string(structuredMsg)
        : (error?.status && error.status >= 400 && error.status < 500 && rawMsg && !/sqlite|traceback|exception/i.test(rawMsg)
          ? rawMsg
          : '本次操作未完成，请查看下方错误详情或展开高级设置排查。');
      $('daily-status').textContent = safeUserMsg;
      $('daily-debug-output').hidden = false;
      $('daily-debug-output').textContent = rawMsg;
    }
    finally { button.disabled = false; }
  }
  function dailyPost(path, body) { return api(`/api/art-collector/${path}`, {method: 'POST', body: JSON.stringify(body)}); }
  function renderDailySkeleton(container, count = 3) {
    const cards = [];
    for (let i = 0; i < count; i++) {
      const sk = node('div', 'daily-skeleton-card');
      sk.append(node('div', 'skeleton-thumb skeleton-shimmer'), node('div', 'skeleton-line skeleton-shimmer'), node('div', 'skeleton-line short skeleton-shimmer'));
      cards.push(sk);
    }
    container.replaceChildren(...cards);
  }
  function showDaily() {
    state.collectionReadSeq++; state.view = 'daily'; $('detail-dialog').close(); renderDailyView();
    if (!$('daily-runs').children.length) renderDailySkeleton($('daily-runs'), 2);
    dailyAction($('view-daily'), loadDaily);
  }
  async function dailySchedule(dryRun, forceSync = false) {
    const payload = {times: $('daily-times').value, os: $('daily-os').value, dry_run: dryRun};
    if (forceSync || Boolean($('daily-schedule-sync')?.checked)) {
      payload.platforms = selectedDailyPlatforms();
      const rawLimit = Number($('daily-collect-limit')?.value) || dailyDefaultLimit();
      payload.limit = Math.max(1, Math.min(100, Math.round(rawLimit)));
      payload.target_folder_id = string($('daily-target-folder')?.value || '');
      payload.query = string($('daily-collect-query')?.value || '').trim();
    }
    const result = await dailyPost('schedule', payload);
    if (!dryRun) {
      const confirmedTimes = list(result?.times).join(', ') || string($('daily-times').value).trim() || '09:00, 21:00';
      $('daily-schedule-badge').textContent = confirmedTimes;
    }
    $('daily-schedule-output').hidden = false;
    $('daily-schedule-output').textContent = `${result.dry_run ? '预览 · 尚未安装' : '已应用'} · ${result.os} · ${result.timezone}\n${result.artifact_path}\n\n${result.artifact}\n${list(result.notes).join('\n')}`;
    if (!dryRun) await loadDaily();
    return dryRun ? '配置预览已准备好，请展开高级设置查看。' : '定时配置已保存，可点击「实时检查系统任务」核验生效状态。';
  }
  function selectedDailyPlatforms() {
    const map = [['daily-src-artstation', 'artstation'], ['daily-src-pinterest', 'pinterest'], ['daily-src-x', 'x_twitter'], ['daily-src-pixiv', 'pixiv'], ['daily-src-xhs', 'xiaohongshu'], ['daily-src-weibo', 'weibo']];
    const picked = map.filter(([id]) => Boolean($(id).checked)).map(([, name]) => name);
    return picked.length ? picked : ['artstation'];
  }
  function renderLatestImported(items) {
    $('daily-latest-items').replaceChildren(...items.map(item => {
      const card = node('article', 'daily-result');
      const title = string(item.title || '未命名作品');
      const rawPreview = string(item.preview_url).trim();
      const preview = typeof safeUrl === 'function' ? safeUrl(rawPreview, true) : (rawPreview.startsWith('/api/art-collector/files/') && !rawPreview.startsWith('//') && !rawPreview.includes('\\') ? rawPreview : '');
      if (preview && preview.startsWith('/api/art-collector/files/')) {
        const image = node('img'); image.src = preview; image.alt = title; image.loading = 'lazy';
        image.addEventListener('error', () => image.replaceWith(node('div', 'daily-thumbnail-empty', '暂无预览')));
        card.append(image);
      } else card.append(node('div', 'daily-thumbnail-empty', '暂无预览'));
      card.append(node('h4', '', title));
      const badges = node('div', 'daily-chips');
      if (item.folder_name) {
        if (item.folder_id && typeof openCollection === 'function') {
          const jump = node('button', 'daily-badge daily-badge-link', `已归入 ${item.folder_name} ↗`);
          jump.type = 'button';
          jump.addEventListener('click', () => openCollection(string(item.folder_id), true));
          badges.append(jump);
        } else badges.append(node('span', 'daily-badge', `已归入 ${item.folder_name}`));
      }
      if (typeof item.total_score === 'number') badges.append(node('span', 'daily-badge', `${item.total_score}/30 分`));
      card.append(badges);
      if (item.author) card.append(node('p', 'field-help', `作者：${item.author}`));
      return card;
    }));
  }
  function formatDailyCollectOutcome(data) {
    const funnel = normalizeDailyFunnel(data);
    const outcome = string(data?.outcome);
    const deltas = list(data?.folder_deltas).map(d => `${d.folder_name} +${d.count}`).join('、');
    const folderHint = data?.target_folder_name ? `至「${data.target_folder_name}」` : '';
    if (outcome === 'success') {
      return `本轮完成：发现候选 ${funnel.discovered} 张，下载成功 ${funnel.downloaded} 张，原图已审 ${funnel.inspected} 张，入库核验 ${funnel.imported_verified} 张${folderHint}（${deltas || '已分类'}）。`;
    }
    if (outcome === 'partial_success') {
      return `本轮部分成功：入库核验 ${funnel.imported_verified} 张${folderHint}（${deltas || '已分类'}），但部分平台或下载/入库环节存在异常，请查看下方明细。`;
    }
    if (outcome === 'no_new_items') {
      return `本轮无新增可入库（${dailyNoNewReasonLabel(data?.no_new_reason)}）${data?.degraded ? '；注意：部分已选平台访问异常，请查看下方明细' : ''}。`;
    }
    if (outcome === 'pending_import') {
      return `本轮已收集 ${funnel.pending_import} 张暂存待补导（Eagle 未在线），打开 Eagle 后可点击「一键补导」。`;
    }
    if (outcome === 'access_failed') {
      return '来源访问失败：未能从已选平台获取到有效候选，请查看下方错误原因与恢复操作。';
    }
    if (outcome === 'download_failed') {
      return `下载失败：发现候选 ${funnel.discovered} 张，但 0 张下载成功。请运行「下载链路预检」或查看下方错误原因。`;
    }
    if (outcome === 'screening_failed') {
      return `筛选失败：已下载 ${funnel.downloaded} 张原图，但视觉筛选未能完成，请查看下方错误原因。`;
    }
    if (outcome === 'import_verification_failed') {
      return '入库核验失败：写入 Eagle 后的数量校验未通过，请检查 Eagle 目标文件夹。';
    }
    if (outcome === 'halted_compliance') {
      return '检测到平台风控或验证限制，本次任务已安全暂停。';
    }
    if (outcome === 'cancelled') {
      return '本次任务已取消，已完成步骤的记录已安全保留。';
    }
    if (outcome === 'error' || (!outcome && data?.status === 'aborted_error')) {
      return '本轮自动采集执行失败，请查看下方结构化错误与恢复建议。';
    }
    if (funnel.imported_verified > 0) {
      return `本轮发现候选 ${funnel.discovered} 张，入库核验 ${funnel.imported_verified} 张${folderHint}（${deltas || '已分类'}）。`;
    }
    if (funnel.pending_import > 0) {
      return `已收集 ${funnel.pending_import} 张暂存待补导（Eagle 未在线）。`;
    }
    return '本轮检索已结束，请查看下方漏斗与分平台明细。';
  }
  function applyDailyCollectResult(data) {
    const summaryText = formatDailyCollectOutcome(data);
    $('daily-collect-summary').textContent = summaryText;
    const funnelEl = $('daily-collect-funnel');
    if (funnelEl) {
      funnelEl.hidden = false;
      funnelEl.replaceChildren(buildDailyFunnelNode(data));
    }
    const errEl = $('daily-collect-errors');
    if (errEl) {
      const errNode = buildStructuredErrorsNode(data?.structured_errors);
      errEl.hidden = !errNode;
      errEl.replaceChildren(...(errNode ? [errNode] : []));
    }
    const breakdownEl = $('daily-collect-breakdown');
    if (breakdownEl) {
      const bdNode = buildPlatformBreakdownNode(data?.platform_breakdown || data?.platform_statuses);
      breakdownEl.hidden = !bdNode;
      breakdownEl.replaceChildren(...(bdNode ? [bdNode] : []));
    }
    if (typeof renderDailyPlatformHints === 'function') {
      renderDailyPlatformHints(list(data?.structured_errors).length ? [] : list(data?.platform_statuses));
    }
    if (data?.eagle_counts && Object.keys(data.eagle_counts).length) {
      const listFolders = Object.values(data.eagle_counts);
      const totalAll = listFolders.reduce((sum, f) => sum + (Number(f.count) || 0), 0);
      $('daily-eagle-counts').textContent = `Eagle「画师日更」当前共有 ${totalAll} 张（${listFolders.filter(f => Number(f.count) > 0).map(f => `${f.folder_name} ${f.count}`).join(' · ')}）`;
    }
    renderLatestImported(list(data?.imported_items));
    return summaryText;
  }
  async function finalizeAsyncDailyRun(progress) {
    stopDailyRunPoll();
    dailyUiState.cancelling = false;
    dailyUiState.activeRunId = '';
    dailyUiState.activeRun = null;
    saveActiveDailyRunId('');
    renderDailyLiveProgress(null);
    if (progress?.state === 'interrupted') {
      $('daily-collect-summary').textContent = '任务心跳超时，后台进程可能已中断。请检查本机服务后重试。';
      $('daily-latest-items').replaceChildren();
      await loadDaily().catch(() => {});
      return '任务已中断，请查看状态后重试。';
    }
    const payload = progress?.result || progress || {};
    const summaryText = applyDailyCollectResult(payload);
    await loadDaily().catch(() => {});
    if (typeof loadCollections === 'function') loadCollections().catch(() => {});
    return summaryText;
  }
  function scheduleDailyRunPoll(runId, onDone) {
    stopDailyRunPoll();
    if (!runId) return;
    dailyUiState.pollTimer = setTimeout(async () => {
      try {
        const progress = await api(`/api/art-collector/auto-run/${encodeURIComponent(runId)}`);
        dailyUiState.activeRun = progress;
        const st = string(progress?.state);
        if (['completed', 'failed', 'cancelled', 'interrupted'].includes(st)) {
          const msg = await finalizeAsyncDailyRun(progress);
          if ($('daily-status')) $('daily-status').textContent = msg;
          if (typeof onDone === 'function') onDone(null, msg);
          return;
        }
        renderDailyLiveProgress(progress);
        scheduleDailyRunPoll(runId, onDone);
      } catch (error) {
        stopDailyRunPoll();
        renderDailyLiveProgress(null);
        $('daily-collect-summary').textContent = '暂时无法读取实时进度，请刷新页面或检查本机服务状态。';
        if (typeof onDone === 'function') onDone(error);
      }
    }, 1500);
  }
  async function cancelDailyRun() {
    const runId = dailyUiState.activeRunId;
    if (!runId || dailyUiState.cancelling) return;
    dailyUiState.cancelling = true;
    renderDailyLiveProgress(dailyUiState.activeRun);
    try {
      const updated = await dailyPost(`auto-run/${encodeURIComponent(runId)}/cancel`, {});
      dailyUiState.activeRun = updated;
      renderDailyLiveProgress(updated);
      if ($('daily-status')) $('daily-status').textContent = '已发送停止请求，等待当前步骤安全结束…';
    } catch (error) {
      dailyUiState.cancelling = false;
      renderDailyLiveProgress(dailyUiState.activeRun);
      if (typeof toast === 'function') toast(`停止请求未确认：${error.message}`);
    }
  }
  async function runDailyCollect() {
    const platforms = selectedDailyPlatforms();
    const query = $('daily-collect-query').value.trim();
    const rawLimit = Number($('daily-collect-limit').value) || dailyDefaultLimit();
    const limit = Math.max(1, Math.min(100, Math.round(rawLimit)));
    const targetFolderEl = $('daily-target-folder');
    const targetFolderId = targetFolderEl ? string(targetFolderEl.value) : '';
    const strategy = string($('daily-collect-strategy')?.value || 'balanced');
    const body = {platforms, query, limit, target_folder_id: targetFolderId, strategy, dry_run: false};
    $('daily-collect-summary').textContent = '正在启动自动采集任务，稍后将实时展示各阶段漏斗与平台状态…';
    if ($('daily-collect-errors')) { $('daily-collect-errors').hidden = true; $('daily-collect-errors').replaceChildren(); }
    if ($('daily-collect-breakdown')) { $('daily-collect-breakdown').hidden = true; $('daily-collect-breakdown').replaceChildren(); }
    if ($('daily-collect-funnel')) { $('daily-collect-funnel').hidden = true; $('daily-collect-funnel').replaceChildren(); }
    if (typeof renderDailyPlatformHints === 'function') renderDailyPlatformHints([]);
    renderDailySkeleton($('daily-latest-items'), Math.min(3, limit));
    try {
      let started;
      try {
        started = await dailyPost('auto-run/start', body);
      } catch (startErr) {
        if (startErr?.status === 409 && startErr?.data?.active_run_id) {
          const activeId = string(startErr.data.active_run_id);
          dailyUiState.activeRunId = activeId;
          saveActiveDailyRunId(activeId);
          $('daily-collect-summary').textContent = '已有自动采集任务正在运行，已自动接管实时进度显示。';
          return await new Promise((resolve, reject) => scheduleDailyRunPoll(activeId, (err, msg) => err ? reject(err) : resolve(msg)));
        }
        if (startErr?.status === 404 || startErr?.status === 405) {
          const syncData = await dailyPost('auto-run', body);
          const msg = applyDailyCollectResult(syncData);
          await loadDaily();
          if (typeof loadCollections === 'function') loadCollections().catch(() => {});
          return msg;
        }
        throw startErr;
      }
      if (started && started.run_id && !started.outcome) {
        dailyUiState.activeRunId = string(started.run_id);
        dailyUiState.activeRun = {run_id: started.run_id, state: started.state || 'queued', stage: 'replay', funnel: {discovered: 0, downloaded: 0, inspected: 0, passed: 0, imported_verified: 0}};
        saveActiveDailyRunId(dailyUiState.activeRunId);
        renderDailyLiveProgress(dailyUiState.activeRun);
        return await new Promise((resolve, reject) => scheduleDailyRunPoll(dailyUiState.activeRunId, (err, msg) => err ? reject(err) : resolve(msg)));
      }
      const msg = applyDailyCollectResult(started);
      await loadDaily();
      if (typeof loadCollections === 'function') loadCollections().catch(() => {});
      return msg;
    } catch (error) {
      stopDailyRunPoll();
      renderDailyLiveProgress(null);
      $('daily-latest-items').replaceChildren();
      if (typeof renderDailyPlatformHints === 'function') renderDailyPlatformHints([]);
      if (error?.data?.error) {
        const errNode = buildStructuredErrorsNode([error.data.error]);
        if ($('daily-collect-errors') && errNode) {
          $('daily-collect-errors').hidden = false;
          $('daily-collect-errors').replaceChildren(errNode);
        }
        $('daily-collect-summary').textContent = string(error.data.error.message || '自动采集未能启动，请查看下方错误建议。');
      } else {
        $('daily-collect-summary').textContent = '自动采集未能完成，请查看下方错误详情或先运行下载链路预检。';
      }
      throw error;
    }
  }
  function renderDailyResults(items) {
    $('daily-results').replaceChildren(...items.map(item => {
      const card = node('article', 'daily-result');
      const title = string(item.title || item.name || '未命名作品');
      const rawPreview = string(item.preview_url).trim();
      const preview = typeof safeUrl === 'function' ? safeUrl(rawPreview, true) : (rawPreview.startsWith('/api/art-collector/files/') && !rawPreview.startsWith('//') && !rawPreview.includes('\\') ? rawPreview : '');
      if (preview && preview.startsWith('/api/art-collector/files/')) {
        const image = node('img'); image.src = preview; image.alt = title; image.loading = 'lazy';
        image.addEventListener('error', () => image.replaceWith(node('div', 'daily-thumbnail-empty', '暂无预览')));
        card.append(image);
      } else card.append(node('div', 'daily-thumbnail-empty', '暂无预览'));
      card.append(node('h4', '', title));
      const badges = node('div', 'daily-chips');
      if (typeof item.total_score === 'number') badges.append(node('span', 'daily-badge', `${item.total_score >= 24 ? '推荐 · ' : '品质评分 · '}${item.total_score}/30 分`));
      if (typeof item.match_score === 'number') badges.append(node('span', 'daily-badge', `匹配度 ${Math.round(Math.max(0, Math.min(1, item.match_score)) * 100)}%`));
      card.append(badges);
      const tags = node('div', 'daily-facets');
      for (const [key, label] of [['subject_type', '类型'], ['archetype_role', '职业'], ['pose_action', '动作'], ['vibe_temperament', '气质'], ['camera_lighting', '光影'], ['prop_env_elements', '元素']]) {
        const value = item.facets?.[key];
        const text = Array.isArray(value) ? value.join('/') : string(value);
        if (text) tags.append(node('span', '', `${label}：${text}`));
      }
      card.append(tags); return card;
    }));
  }
  async function searchDaily() {
    const query = $('daily-query').value.trim();
    if (!query) { $('daily-search-summary').textContent = '先写下想找的感觉，或点一个例子吧。'; return; }
    if ($('daily-search').disabled) return;
    await dailyAction($('daily-search'), async () => {
      $('daily-results').setAttribute('aria-busy', 'true');
      renderDailySkeleton($('daily-results'), 3);
      $('daily-search-summary').textContent = '正在找灵感…';
      try {
        const data = await dailyPost('search', {query, image_path: null, limit: 10});
        const items = list(data.results);
        $('daily-search-summary').textContent = items.length ? `找到 ${items.length} 张灵感参考` : '还没找到合适的图，试试少写几个词，或等收图后再来看看。';
        renderDailyResults(items);
      } catch (error) {
        $('daily-search-summary').textContent = '暂时没能找到参考，请稍后再试。';
        throw error;
      } finally { $('daily-results').setAttribute('aria-busy', 'false'); }
    });
  }
  $('view-daily').addEventListener('click', showDaily);
  $('daily-init').addEventListener('click', () => dailyAction($('daily-init'), async () => { await dailyPost('init-eagle', {dry_run: false}); await loadDaily(); }));
  $('daily-replay').addEventListener('click', () => dailyAction($('daily-replay'), async () => {
    const result = await dailyPost('replay-pending', {limit: 100, dry_run: false});
    await loadDaily();
    if (result.status === 'offline') return '请先打开 Eagle，好图已暂存，稍后可再点一键补导。';
    return '补导已完成，同步情况已更新。';
  }));
  $('daily-schedule-preview').addEventListener('click', () => dailyAction($('daily-schedule-preview'), () => dailySchedule(true)));
  $('daily-schedule-apply').addEventListener('click', () => dailyAction($('daily-schedule-apply'), () => dailySchedule(false)));
  $('daily-collect-now').addEventListener('click', () => dailyAction($('daily-collect-now'), runDailyCollect));
  $('daily-collect-cancel')?.addEventListener('click', cancelDailyRun);
  $('daily-platforms-refresh')?.addEventListener('click', () => dailyAction($('daily-platforms-refresh'), refreshDailyPlatforms));
  $('daily-preflight-run')?.addEventListener('click', () => dailyAction($('daily-preflight-run'), runDailyPreflight));
  $('daily-diff-sync-to-schedule')?.addEventListener('click', () => dailyAction($('daily-diff-sync-to-schedule'), syncRunConfigToSchedule));
  $('daily-diff-load-from-schedule')?.addEventListener('click', loadScheduleIntoRunConfig);
  $('daily-schedule-health-refresh')?.addEventListener('click', () => dailyAction($('daily-schedule-health-refresh'), () => loadScheduleHealth(true)));
  document.querySelectorAll('[data-daily-times]').forEach(chip => chip.addEventListener('click', () => {
    $('daily-times').value = chip.dataset.dailyTimes;
    $('daily-status').textContent = '时间已填好，点「保存定时」即可生效。';
  }));
  document.querySelectorAll('[data-daily-query]').forEach(chip => chip.addEventListener('click', () => {
    if ($('daily-search').disabled) return;
    $('daily-query').value = chip.dataset.dailyQuery;
    searchDaily();
  }));
  $('daily-search-form').addEventListener('submit', event => { event.preventDefault(); searchDaily(); });
  $('daily-evolve').addEventListener('click', () => dailyAction($('daily-evolve'), async () => {
    const data = await dailyPost('evolve', {mode: 'post-run', dry_run: false, apply_safe_updates: false});
    $('daily-evolution-output').hidden = false;
    $('daily-evolution-output').textContent = JSON.stringify(data, null, 2);
    if (data && data.observatory) renderEvolutionObservatory(data.observatory);
    await loadDaily();
    return '已记下你的整理习惯，规则调整仍由你决定。';
  }));
  $('daily-evolve-apply')?.addEventListener('click', () => dailyAction($('daily-evolve-apply'), async () => {
    const data = await dailyPost('evolve', {mode: 'post-run', dry_run: false, apply_safe_updates: true});
    $('daily-evolution-output').hidden = false;
    $('daily-evolution-output').textContent = JSON.stringify(data, null, 2);
    if (data && data.observatory) renderEvolutionObservatory(data.observatory);
    await loadDaily();
    const applied = list(data?.events).filter(e => e.applied).length;
    return applied ? `已完成安全自动调优并生效 ${applied} 项护栏更新。` : '已检测护栏指标，暂无需自动调优的项目。';
  }));
  function showCollectionsHome() {
    state.collectionReadSeq++; state.view = 'collections'; $('detail-dialog').close(); resetFilters(); renderCollectionView();
  }
  function showJobs() {
    state.collectionReadSeq++; state.view = 'job'; $('detail-dialog').close(); resetFilters(); renderJob();
  }
  function showVisualSearch() {
    clearTimeout(visualSearchState.pollTimer);
    state.collectionReadSeq++; state.view = 'visual'; $('detail-dialog').close();
    renderVisualView();
    if (visualSearchState.loading) scheduleVisualPoll();
    if (visualSearchState.mode === 'text' || visualSearchState.mode === 'hybrid') $('brief').focus(); else ($('visual-upload-zone') || $('visual-reference-list').querySelector('button'))?.focus();
  }
  function visualItems(kind) {
    const data = visualSearchState.data || {};
    const candidates = kind === 'local'
      ? (data.local_results || data.local || data.eagle_results || data.eagle || data.eagle_items || data.local_items || data.results?.local)
      : (data.external_results || data.external || data.web_results || data.external_items || data.external_items || data.results?.external);
    if (Array.isArray(candidates)) return candidates;
    if (Array.isArray(data.items)) return data.items.filter(item => kind === 'local' ? ['eagle', 'local'].includes(string(item.target || item.result_type || item.scope).toLowerCase()) : !['eagle', 'local'].includes(string(item.target || item.result_type || item.scope).toLowerCase()));
    return [];
  }
  function reviewStatus(item, fallback = 'accepted') {
    const status = string(item.selection_status);
    return ['accepted', 'pending', 'rejected'].includes(status) ? status : fallback;
  }
  function visualReviewItems(status) {
    const accepted = visualItems('external');
    return [...accepted.map(item => ({item, status: reviewStatus(item)})), ...list(visualSearchState.data?.review_results).map(item => ({item, status: reviewStatus(item, 'pending')}))].filter(entry => entry.status === status).map(entry => entry.item);
  }
  function canImportVisualResult(item) { return visualItems('external').some(result => string(result.id) === string(item.id)) && reviewStatus(item) === 'accepted'; }
  function feedbackComplete() {
    return !!visualSearchState.id && !visualSearchState.loading && ['complete', 'partial', 'failed', 'cancelled'].includes(string(visualSearchState.data?.status));
  }
  async function feedbackVisualResult(item, vote, reason) {
    if (!feedbackComplete() || !item.id || visualSearchState.feedbackPending.size || visualSearchState.favoritePending.size || visualSearchState.importing) return;
    const searchId = visualSearchState.id; const sequence = visualSearchState.sequence;
    const key = string(item.id); visualSearchState.feedbackPending.add(key); renderVisualResults();
    try {
      const result = visualResponseData(await api(`/api/visual-searches/${encodeURIComponent(searchId)}/feedback`, {method: 'POST', body: JSON.stringify({result_id: key, vote, reason})}));
      if (searchId !== visualSearchState.id || sequence !== visualSearchState.sequence) return;
      visualSearchState.data = result;
      visualSearchState.feedbackDrafts.delete(key);
      if (typeof loadPreferences === 'function') loadPreferences().catch(() => {});
      toast(vote === 'none' ? '已取消反馈' : (vote === 'like' ? '已确认喜欢，可在匹配结果中选择导入' : '已标记不喜欢，重搜会参考这条反馈'));
    } catch (error) { if (searchId === visualSearchState.id && sequence === visualSearchState.sequence) toast(`反馈未保存：${error.message}`); }
    finally { if (searchId === visualSearchState.id && sequence === visualSearchState.sequence) { visualSearchState.feedbackPending.delete(key); renderVisualResults(); } }
  }
  function renderVisualFeedback(item) {
    const wrapper = node('div', 'visual-result-feedback');
    const feedback = item.feedback || {};
    const disabled = !feedbackComplete() || !!visualSearchState.feedbackPending.size || !!visualSearchState.favoritePending.size || visualSearchState.importing;
    const reason = node('input', 'visual-feedback-reason'); reason.type = 'text'; reason.maxLength = 500; reason.placeholder = '反馈原因（选填）'; reason.setAttribute('aria-label', `反馈原因：${string(item.title || '这张图片')}`);
    reason.value = visualSearchState.feedbackDrafts.get(string(item.id)) ?? string(feedback.reason); reason.disabled = disabled;
    reason.addEventListener('input', () => visualSearchState.feedbackDrafts.set(string(item.id), reason.value));
    const actions = node('div', 'visual-feedback-actions');
    [['like', '喜欢'], ['dislike', '不喜欢']].forEach(([vote, label]) => {
      const active = feedback.vote === vote;
      const button = node('button', `visual-feedback-button${active ? ' active' : ''}`, `${active ? '✓ ' : ''}${label}`); button.type = 'button'; button.disabled = disabled; button.setAttribute('aria-pressed', active ? 'true' : 'false'); button.title = active ? '再次点击取消反馈' : (vote === 'like' ? '确认符合需求，并允许导入' : '排除这张图片并帮助下一轮搜索');
      button.addEventListener('click', () => feedbackVisualResult(item, active ? 'none' : vote, reason.value.trim())); actions.append(button);
    });
    if (['like', 'dislike'].includes(feedback.vote)) {
      const saveReason = node('button', 'visual-feedback-button', '保存原因'); saveReason.type = 'button'; saveReason.disabled = disabled;
      saveReason.addEventListener('click', () => feedbackVisualResult(item, feedback.vote, reason.value.trim())); actions.append(saveReason);
    }
    wrapper.append(reason, actions);
    if (feedback.vote && feedback.vote !== 'none') wrapper.append(node('small', 'visual-feedback-note', '再次点击可取消 · 反馈与收藏分别保存'));
    else if (!feedbackComplete()) wrapper.append(node('small', 'visual-feedback-note', '本轮搜索结束后可反馈'));
    return wrapper;
  }
  function visualImageUrl(item) { return safeUrl(item.thumbnail_url, true) || safeUrl(item.local_url, true) || safeUrl(item.image_url) || safeUrl(item.url); }
  function visualResultKey(item, index, kind = '') { return `${kind}:${string(item.id || item.image_id || item.source_url || item.image_url || index)}`; }
  function rememberVisualScope() {
    const targets = [...document.querySelectorAll('.visual-target-options input:checked')].map(input => input.value);
    const sources = [...document.querySelectorAll('input[name="sources"]:checked')].map(input => input.value);
    try { localStorage.setItem('reference-desk-visual-scope', JSON.stringify({targets, sources})); } catch (_) { /* Storage may be disabled. */ }
    renderSourceFilterSummary();
    renderSearchForm();
  }
  function renderSourceFilterSummary() {
    const allChecked = [...document.querySelectorAll('input[name="sources"]:checked')];
    const moreChecked = [...document.querySelectorAll('#more-sources-options input[name="sources"]:checked')];
    if ($('source-selected-count')) $('source-selected-count').textContent = allChecked.length ? `已选 ${allChecked.length}` : '未选';
    if ($('more-sources-count')) $('more-sources-count').textContent = moreChecked.length ? `${moreChecked.length} 已选` : '0 已选';
  }
  function restoreVisualScope() {
    let stored;
    try { stored = JSON.parse(localStorage.getItem('reference-desk-visual-scope') || 'null'); } catch (_) { /* Ignore malformed local preferences. */ }
    if (stored && Array.isArray(stored.targets) && stored.targets.some(value => ['eagle', 'external'].includes(value))) document.querySelectorAll('.visual-target-options input').forEach(input => { input.checked = stored.targets.includes(input.value); });
    document.querySelectorAll('input[name="sources"]').forEach(input => { input.checked = true; });
    renderSourceFilterSummary();
    renderSearchForm();
  }
  async function starVisualResult(item, key, kind, button) {
    const searchId = visualSearchState.id;
    const sequence = visualSearchState.sequence;
    const itemId = string(item.id);
    const jobId = string(visualSearchState.data?.external_job_id || visualSearchState.data?.external?.job_id);
    if (!itemId || visualSearchState.favoritePending.has(key) || (kind !== 'local' && (!jobId || visualSearchState.loading || visualSearchState.feedbackPending.size))) return;
    const previousStarred = visualSearchState.favoriteOverrides.has(key) ? visualSearchState.favoriteOverrides.get(key) : !!item.starred;
    const starred = !previousStarred;
    visualSearchState.favoritePending.add(key);
    // Optimistic UI update before network acknowledgement.
    visualSearchState.favoriteOverrides.set(key, starred);
    button.textContent = starred ? '★' : '☆';
    button.setAttribute('aria-pressed', starred ? 'true' : 'false');
    button.disabled = true;
    try {
      const endpoint = kind === 'local' ? `/api/eagle/items/${encodeURIComponent(itemId)}` : jobUrl(jobId, `/items/${encodeURIComponent(itemId)}`);
      const body = kind === 'local' ? {starred, library_key: visualSearchState.data?.eagle?.library_key || state.libraryKey} : {starred};
      const result = await api(endpoint, {method: 'PATCH', body: JSON.stringify(body)});
      if (searchId !== visualSearchState.id || (kind !== 'local' && sequence !== visualSearchState.sequence)) return;
      const saved = (result.item || result).starred;
      item.starred = saved == null ? starred : !!saved;
      visualSearchState.favoriteOverrides.set(key, item.starred);
    } catch (error) {
      visualSearchState.favoriteOverrides.set(key, previousStarred);
      toast(`收藏未保存：${error.message}`);
    }
    finally { if (searchId === visualSearchState.id) { visualSearchState.favoritePending.delete(key); renderVisualResults(); if ($('detail-dialog')?.open && detailState.source.startsWith('visual-')) renderDetail(); } }
  }
  function renderVisualResult(item, index, kind = '') {
    const key = visualResultKey(item, index, kind);
    const card = node('article', 'visual-result-card');
    card.dataset.resultId = key;
    const head = node('div', 'visual-result-head');
    if (kind === 'external' && item.id) {
      const check = node('input'); check.type = 'checkbox'; check.checked = visualSearchState.selected.has(key); check.setAttribute('aria-label', `选择${item.title || '这张图片'}导入 Eagle`);
      check.disabled = !canImportVisualResult(item) || visualSearchState.loading || !!visualSearchState.feedbackPending.size || visualSearchState.importing;
      if (!canImportVisualResult(item)) check.title = '先选择喜欢确认这张图片，再导入';
      check.addEventListener('change', () => { if (check.checked) visualSearchState.selected.add(key); else visualSearchState.selected.delete(key); renderVisualImportState(); });
      head.append(check);
    } else head.append(node('span', 'visual-result-saved', '已在 Eagle'));
    const starred = visualSearchState.favoriteOverrides.has(key) ? visualSearchState.favoriteOverrides.get(key) : !!item.starred;
    const star = node('button', 'visual-result-star', starred ? '★' : '☆'); star.type = 'button'; star.title = starred ? '取消收藏' : (kind === 'local' ? '收藏到 Eagle' : '收藏到本次搜集记录'); star.setAttribute('aria-pressed', starred ? 'true' : 'false');
    star.disabled = visualSearchState.favoritePending.has(key) || !item.id || (kind !== 'local' && (visualSearchState.loading || !!visualSearchState.feedbackPending.size));
    star.addEventListener('click', () => starVisualResult(item, key, kind, star));
    head.append(star); card.append(head);
    const image = node('div', 'visual-result-image'); const url = visualImageUrl(item);
    const titleText = string(item.title || item.name || '无标题参考');
    if (url) {
      const inspectBtn = node('button', 'visual-result-inspect');
      inspectBtn.type = 'button';
      inspectBtn.setAttribute('aria-label', `放大查看：${titleText}`);
      inspectBtn.addEventListener('click', () => openVisualDetail(item, index, kind));
      const img = node('img'); img.src = url; img.alt = string(item.title || '视觉搜索结果'); img.loading = 'lazy'; img.decoding = 'async';
      img.addEventListener('error', () => { inspectBtn.replaceWith(node('span', 'image-unavailable', '图片暂时无法显示')); }, {once: true});
      inspectBtn.append(img, node('span', 'visual-inspect-badge', '放大'));
      image.append(inspectBtn);
    } else image.append(node('span', 'image-unavailable', '图片暂时无法显示'));
    card.append(image);
    const body = node('div', 'visual-result-body');
    const titleEl = node('h5', '');
    const titleBtn = node('button', 'visual-result-title-btn', titleText);
    titleBtn.type = 'button';
    titleBtn.title = titleText;
    titleBtn.addEventListener('click', () => openVisualDetail(item, index, kind));
    titleEl.append(titleBtn);
    body.append(titleEl);
    const rawScore = kind === 'external' ? (item.precision_review?.score ?? item.score) : (item.similarity_score ?? item.score);
    const score = Number(rawScore); const meta = [];
    if (rawScore != null && Number.isFinite(score)) meta.push(kind === 'external' && item.precision_review ? `匹配分 ${score.toFixed(0)}` : `相关度 ${score > 1 ? score.toFixed(0) : (score * 100).toFixed(0)}%`);
    if (item.source || item.platform) meta.push(sourceLabels[item.source] || string(item.platform || item.source));
    body.append(node('p', 'visual-result-meta', meta.join(' · ')));
    if (kind === 'external' && (item.precision_review || item.selection_status)) {
      const status = reviewStatus(item, canImportVisualResult(item) ? 'accepted' : 'pending');
      body.append(node('span', `visual-review-badge ${status}`, {accepted: '匹配', pending: '待确认', rejected: '已排除'}[status]));
      if (item.selection_reason || item.precision_review?.reason) body.append(node('p', 'visual-review-reason', item.selection_reason || item.precision_review?.reason));
      const violations = list(item.precision_review?.violations).map(string).filter(Boolean);
      if (violations.length) body.append(node('p', 'visual-review-violations', `不满足：${violations.join('；')}`));
    }
    if (item.reason || item.match_reasons) body.append(node('p', 'visual-result-reason', string(item.reason || (Array.isArray(item.match_reasons) ? item.match_reasons.join('、') : item.match_reasons))));
    if (kind === 'local' && list(item.memberships).length) {
      const memberships = node('div', 'visual-result-memberships');
      const libraryKey = string(visualSearchState.data?.eagle?.library_key || state.libraryKey);
      list(item.memberships).forEach(folder => {
        const link = node('button', 'membership-link', folder.path || folder.name);
        link.type = 'button'; link.title = string(folder.path || folder.name);
        link.addEventListener('click', () => openCollection(string(folder.id), false, libraryKey));
        memberships.append(link);
      });
      body.append(memberships);
    }
    const source = safeUrl(item.source_url || item.original_url || item.url);
    if (source) { const link = node('a', 'visual-result-source', '查看来源 ↗'); link.href = source; link.target = '_blank'; link.rel = 'noopener noreferrer'; body.append(link); }
    if (kind === 'external' && item.id) body.append(renderVisualFeedback(item));
    card.append(body); return card;
  }
  function renderVisualImportState() {
    const allowedList = visualItems('external').filter(canImportVisualResult).map((item, index) => visualResultKey(item, index, 'external'));
    const allowed = new Set(allowedList);
    for (const key of visualSearchState.selected) if (!allowed.has(key)) visualSearchState.selected.delete(key);
    const targetSelect = $('eagle-target-select');
    const subSelect = $('eagle-subfolder-select');
    const targetName = (subSelect?.value && subSelect.options?.[subSelect.selectedIndex]?.textContent)
      || (targetSelect?.value && targetSelect.value !== '__new__' && targetSelect.options?.[targetSelect.selectedIndex]?.textContent?.trim())
      || 'Eagle';
    const button = $('visual-import-button');
    button.disabled = visualSearchState.loading || visualSearchState.importing || !!visualSearchState.feedbackPending.size || !visualSearchState.selected.size;
    button.textContent = visualSearchState.selected.size ? `导入到「${targetName}」（${visualSearchState.selected.size}）` : '导入选中到 Eagle';
    const selectAllBtn = $('visual-select-all-button');
    if (selectAllBtn) {
      const importableShown = visualReviewItems(visualSearchState.reviewFilter).filter(canImportVisualResult);
      const shownKeys = importableShown.map(item => {
        const rawIndex = visualItems('external').indexOf(item);
        return visualResultKey(item, rawIndex >= 0 ? rawIndex : 0, 'external');
      });
      const allSelected = shownKeys.length > 0 && shownKeys.every(k => visualSearchState.selected.has(k));
      selectAllBtn.disabled = visualSearchState.loading || !shownKeys.length;
      selectAllBtn.textContent = allSelected ? '取消全选本页' : `一键全选（${shownKeys.length}）`;
    }
  }
  function renderVisualResults() {
    const hasData = !!visualSearchState.data;
    $('visual-results').hidden = !hasData;
    if (!hasData) return;
    const local = visualItems('local'); const external = visualReviewItems('accepted');
    const shownExternal = visualReviewItems(visualSearchState.reviewFilter);
    renderVisualImportState();
    $('visual-local-results').replaceChildren(...local.map((item, index) => renderVisualResult(item, index, 'local')));
    $('visual-external-results').replaceChildren(...shownExternal.map((item, index) => renderVisualResult(item, index, 'external')));
    $('visual-local-count').textContent = local.length ? `${local.length} 张` : '';
    const pendingCount = visualReviewItems('pending').length; const rejectedCount = visualReviewItems('rejected').length;
    $('visual-external-count').textContent = `${external.length + pendingCount + rejectedCount} 张候选`;
    document.querySelectorAll('[data-review-filter]').forEach(button => { const status = button.dataset.reviewFilter; const count = status === 'accepted' ? external.length : (status === 'pending' ? pendingCount : rejectedCount); button.textContent = `${{accepted: '匹配', pending: '待确认', rejected: '已排除'}[status]} ${count}`; button.setAttribute('aria-pressed', visualSearchState.reviewFilter === status ? 'true' : 'false'); });
    const precision = visualSearchState.data.precision || {};
    $('visual-precision-summary').textContent = precision.enabled ? `已匹配 ${external.length} 张 · 待确认 ${pendingCount} 张 · 已排除 ${rejectedCount} 张${Number.isFinite(Number(precision.min_score)) ? ` · 最低 ${precision.min_score} 分` : ''}。待确认和已排除的图片可点喜欢手动确认。` : '仅搜集，未做风格复核；可选择喜欢／不喜欢帮助下一轮搜索。';
    $('visual-review-filters').hidden = !list(visualSearchState.data.query?.targets).includes('external') && !external.length && !pendingCount && !rejectedCount;
    $('visual-precision-summary').hidden = $('visual-review-filters').hidden;
    $('visual-local-empty').hidden = !!local.length;
    $('visual-external-empty').hidden = !!shownExternal.length;
    $('visual-external-empty').textContent = visualSearchState.loading ? '正在搜集与复核候选图片…' : (visualSearchState.reviewFilter === 'accepted' ? '暂无匹配结果。可以查看待确认图片，或调整条件后重搜。' : (visualSearchState.reviewFilter === 'pending' ? '暂无待确认图片。' : '暂无已排除图片。'));
    const warnings = list(visualSearchState.data.warnings).map(string).filter(Boolean);
    const eagle = visualSearchState.data.eagle || {};
    const imageQuery = !!visualSearchState.data.query?.image_id || !!list(visualSearchState.data.query?.images).length;
    const covered = Number(imageQuery ? eagle.visual_count : eagle.candidate_count);
    const skipped = Number(eagle.skipped_count);
    const unprocessed = Number(eagle.unprocessed_count);
    const truncated = !!eagle.truncated;
    $('visual-results-title').textContent = visualSearchState.loading ? (visualSearchState.cancelRequested ? '正在停止…' : '正在搜索…') : (visualSearchState.data.status === 'cancelled' ? '搜索已停止' : (visualSearchState.error ? '搜索未完成' : '搜索结果'));
    $('visual-results-count').textContent = `${local.length + external.length} 张${Number(visualSearchState.data.query?.image_count) > 1 ? ` · ${visualSearchState.data.query.image_count} 张组合参考` : ''}${eagle.status === 'complete' ? ` · 本地${imageQuery ? '视觉' : '文字'}搜索覆盖 ${Number.isFinite(covered) ? covered : 0} 张${skipped ? `，${skipped} 张原图不可用` : ''}${unprocessed ? `，${unprocessed} 张尚待比较，可再次搜索` : ''}${truncated ? '，尚未覆盖全库' : ''}` : ''}${warnings.length ? ` · ${warnings[0]}` : ''}`;
    renderVisualKeywords();
    renderVisualImportState();
  }
  function renderVisualKeywords() {
    const data = visualSearchState.data || {};
    const externalRequested = list(data.query?.targets).includes('external');
    $('visual-keyword-tools').hidden = !externalRequested;
    const keywords = list(data.keywords || data.external?.keywords).map(string).filter(Boolean);
    const signature = JSON.stringify(keywords);
    if (signature !== visualSearchState.keywordSignature) { $('visual-keywords').value = keywords.join('，'); visualSearchState.keywordSignature = signature; }
    $('visual-external-retry').disabled = visualSearchState.loading || !!visualSearchState.feedbackPending.size;
    $('visual-external-retry').textContent = '结合反馈重搜';
  }
  function collectionSearch() { return visualSearchState.mode === 'text' && $('collection-organize').checked; }
  function selectedSources() { return [...document.querySelectorAll('input[name="sources"]:checked')].map(input => input.value); }
  function formError(message, focus) {
    visualSearchState.error = message; renderSearchForm();
    if (focus) {
      const field = $(focus);
      for (let parent = field.parentElement; parent; parent = parent.parentElement) { if (parent.tagName === 'DETAILS') parent.open = true; }
      field.focus();
    }
  }
  function batchCountInput(external = collectionSearch() || $('visual-target-external').checked) {
    if (!external) return 1;
    const count = Number($('batch-count').value);
    return Number.isInteger(count) && count >= 1 && count <= 10 ? count : null;
  }
  function renderBatchControls() {
    const external = collectionSearch() || $('visual-target-external').checked;
    $('batch-count').disabled = !external;
    $('limit-label').textContent = external ? '每批数量' : '结果数量';
    const count = batchCountInput(external);
    const limit = Number($('limit').value);
    $('batch-count-help').textContent = !external ? '本地 Eagle 只搜索一次；搜索外部灵感时可设置自动批次数。' : (count && Number.isInteger(limit) && limit >= 1 && limit <= 60 ? `每批最多 ${limit} 张结果，${count} 批最多 ${limit * count} 张；逐批显示并去重，实际数量可能更少。` : '每批数量为 1–60 张，搜索批次数为 1–10 的整数。');
  }
  function batchProgressText(batches, saved, matched = null) {
    if (!batches || !Number(batches.total)) return '';
    const total = Math.max(1, Number(batches.total) || 1);
    const current = Math.min(total, Math.max(0, Number(batches.current) || Number(batches.completed) || 0));
    return `第 ${current}/${total} 批 · 累计保存 ${saved} 张${matched == null ? '' : ` · 匹配 ${matched} 张`}`;
  }
  function visualSearchStatusText() {
    if (visualSearchState.uploading && !visualSearchState.cancelRequested) return '正在上传图片…';
    const data = visualSearchState.data || {};
    const accepted = visualReviewItems('accepted').length;
    const saved = accepted + visualReviewItems('pending').length + visualReviewItems('rejected').length;
    const summary = batchProgressText(data.external?.batches, saved, accepted);
    const stopping = visualSearchState.loading && (visualSearchState.cancelRequested || data.cancel_requested || data.external?.cancel_requested);
    const label = stopping ? '正在停止，等待当前步骤结束…' : (data.status === 'cancelled' ? '已停止，已保存的图片已保留' : (visualSearchState.loading ? '正在搜索…' : ''));
    return [label, summary, visualSearchState.error || (visualSearchState.loading && !stopping ? string(data.external?.progress?.message) : '')].filter(Boolean).join(' · ');
  }
  function renderSearchForm() {
    const organize = collectionSearch();
    const external = organize || $('visual-target-external').checked;
    const busy = state.loading || visualSearchState.loading || visualSearchState.uploading || !!visualSearchState.feedbackPending.size;
    $('search-range-fields').hidden = organize;
    $('visual-target-eagle').disabled = organize;
    $('visual-target-external').disabled = organize;
    $('external-source-fields').hidden = !external;
    $('source-links-options').hidden = !external;
    $('search-ai-field').hidden = !external;
    $('ai-help').hidden = !external;
    $('ai-settings').hidden = !external && !(ideaState.open && $('idea-mode').value === 'api');
    $('collection-options').hidden = visualSearchState.mode !== 'text';
    $('collection-extra-fields').hidden = !organize;
    $('search-text-field').hidden = visualSearchState.mode === 'image';
    const linkOnly = external && sourceUrls().length > 0;
    $('brief').required = visualSearchState.mode === 'text' && !linkOnly;
    $('brief').minLength = organize ? 2 : 1;
    // Keep the draft intact when switching from a long collection brief to a short query.
    $('brief').maxLength = 5000;
    $('brief-label').replaceChildren(document.createTextNode(organize ? '你的设计需求 ' : (visualSearchState.mode === 'hybrid' ? '补充描述 ' : '搜索描述 ')), node('span', '', $('brief').required ? '必填' : '选填'));
    $('brief-help').textContent = organize ? '完整需求最多 5,000 字，模型会拆解搜索方向并整理图片。' : '实时搜索最多 200 字；输入 @ 花瓣画板链接可直接采集，数量由下方设置决定。';
    $('search-mode-help').textContent = visualSearchState.mode === 'text' ? '用文字查找本地素材，也可以搜索外部平台。' : (visualSearchState.mode === 'image' ? '上传、拖拽或粘贴一张图，寻找相似画面。' : '添加一张或多张参考图，再用描述限定风格、主体或用途。');
    $('submit-button').disabled = busy;
    $('submit-button').querySelector('span').textContent = busy ? (state.loading ? '创建搜集任务…' : '搜索中…') : (organize ? '开始搜集并整理' : '开始搜索');
    $('visual-stop-button').hidden = !visualSearchState.loading && !visualSearchState.uploading;
    $('visual-stop-button').disabled = visualSearchState.cancelPending || (visualSearchState.cancelRequested && !visualSearchState.cancelError);
    $('visual-stop-button').textContent = visualSearchState.cancelRequested ? (visualSearchState.cancelError ? '重试停止' : '正在停止…') : '停止搜索';
    $('submit-note').textContent = organize ? '图片与来源保存在本机，可继续筛选和整理。' : '工作台实时显示结果，精选图片再存入 Eagle。';
    $('form-error').textContent = visualSearchState.error;
    $('form-error').hidden = !visualSearchState.error;
    renderAiHelp(); renderEagleHelp(); renderPrecisionForm(); renderBatchControls();
  }
  function renderVisualPreferenceStrip(prefsInput = state.preferences) {
    const strip = $('visual-preference-strip');
    const cuesEl = $('visual-preference-cues');
    if (!strip || !cuesEl) return;
    const prefs = prefsInput || {};
    const liked = list(prefs.liked_cues).slice(0, 6);
    const disliked = list(prefs.disliked_cues).slice(0, 6);
    if (!liked.length && !disliked.length) {
      strip.hidden = true;
      cuesEl.replaceChildren();
      return;
    }
    strip.hidden = false;
    const pills = [
      ...liked.map(c => node('span', 'visual-pref-pill is-like', `+ ${string(c.cue)} (${Number(c.count) || 1})`)),
      ...disliked.map(c => node('span', 'visual-pref-pill is-dislike', `- ${string(c.cue)} (${Number(c.count) || 1})`)),
    ];
    cuesEl.replaceChildren(...pills);
  }
  async function loadPreferences() {
    try {
      const prefs = await api('/api/evolution/preferences');
      state.preferences = prefs || null;
      if (Array.isArray(prefs?.recommended_queries)) state.recommendedQueries = prefs.recommended_queries;
      renderVisualPreferenceStrip(state.preferences);
      renderRecommendedQueries(state.recommendedQueries);
    } catch (_) { /* Preferences endpoint is optional during early startup. */ }
  }
  function renderVisualView() {
    renderViewShell();
    $('library-title').textContent = '搜索结果';
    $('library-eyebrow').textContent = state.eagleLibrary ? `${state.eagleLibrary} · 本地与外部灵感` : '本地与外部灵感';
    $('library-count').textContent = visualSearchState.data ? `${visualItems('local').length + visualItems('external').length} 个结果` : '等待搜索';
    $('visual-search-status').textContent = visualSearchStatusText();
    $('visual-search-empty').hidden = !!visualSearchState.data || visualSearchState.loading;
    if (typeof renderVisualPreferenceStrip === 'function') renderVisualPreferenceStrip();
    if (typeof renderRecommendedQueries === 'function') renderRecommendedQueries();
    renderSearchForm(); renderVisualResults();
  }
  function activeReference() { return visualSearchState.images.find(reference => reference.key === visualSearchState.activeImageKey); }
  function searchReferences() { return visualSearchState.mode === 'hybrid' ? visualSearchState.images : visualSearchState.images.slice(0, 1); }
  function syncVisualMode() {
    visualSearchState.mode = document.querySelector('input[name="visual-mode"]:checked')?.value || 'text';
    visualSearchState.error = '';
    renderReferenceImages(); renderSearchForm();
  }
  function renderReferenceImages() {
    const visible = visualSearchState.mode !== 'text'; const hybrid = visualSearchState.mode === 'hybrid';
    const references = searchReferences();
    $('visual-reference-list').hidden = !visible;
    $('visual-reference-help').hidden = !visible;
    $('visual-reference-help').textContent = hybrid ? `最多 4 张参考图${references.length ? ` · 已添加 ${references.length} 张` : '；上传后自动出现下一张参考位'}。可指定正例或反例；本地 Eagle 仅用正例。` : '以图搜图使用第一张参考；切换图文结合可搭配正例与反例。';
    $('visual-image-input').multiple = hybrid && !visualSearchState.replaceImageKey;
    const cards = references.map((reference, index) => {
      const card = node('article', 'visual-reference-card'); card.dataset.referenceKey = reference.key;
      const preview = node('div', 'visual-reference-preview');
      const img = node('img'); img.src = reference.url; img.alt = reference.name; preview.append(img);
      const remove = node('button', 'visual-reference-remove', '×'); remove.type = 'button'; remove.setAttribute('aria-label', `移除参考图 ${index + 1}`);
      remove.addEventListener('click', () => removeReference(reference.key)); preview.append(remove);
      const meta = node('div', 'visual-reference-meta'); const name = node('span', '', `参考 ${index + 1} · ${reference.name}`); name.title = reference.name;
      const replace = node('button', 'text-button visual-reference-replace', '更换'); replace.type = 'button'; replace.addEventListener('click', () => chooseReference(reference.key)); meta.append(name, replace);
      const crop = node('button', 'text-button visual-reference-crop', reference.crop ? '调整裁剪' : '裁剪主体'); crop.type = 'button'; crop.setAttribute('aria-expanded', visualSearchState.activeImageKey === reference.key ? 'true' : 'false');
      crop.addEventListener('click', () => { visualSearchState.activeImageKey = visualSearchState.activeImageKey === reference.key ? '' : reference.key; renderReferenceImages(); });
      const role = node('select', 'visual-reference-role'); role.setAttribute('aria-label', `参考图 ${index + 1} 的用途`);
      [['positive', '正例 · 我想要的'], ['negative', '反例 · 请避开']].forEach(([value, label]) => { const option = node('option', '', label); option.value = value; role.append(option); });
      role.value = reference.role || 'positive'; role.addEventListener('change', () => { reference.role = role.value; card.classList.toggle('is-negative', role.value === 'negative'); });
      card.classList.toggle('is-negative', role.value === 'negative');
      const focus = node('input', 'visual-reference-focus'); focus.type = 'text'; focus.maxLength = 200; focus.value = reference.focus || ''; focus.placeholder = '说明：只参考排版，或避开金属质感'; focus.setAttribute('aria-label', `参考图 ${index + 1} 的参考或排除说明`); focus.addEventListener('input', () => { reference.focus = focus.value; });
      const controls = node('div', 'visual-reference-controls'); controls.append(role, crop);
      card.append(preview, meta, controls, focus); return card;
    });
    if ((hybrid && references.length < 4) || !references.length) {
      const upload = node('div', 'visual-upload-zone required'); upload.id = 'visual-upload-zone'; upload.tabIndex = 0; upload.setAttribute('role', 'button'); upload.setAttribute('aria-label', references.length ? '继续添加参考图' : '上传搜索图片');
      upload.append(node('span', 'visual-upload-icon', '+'), node('b', '', references.length ? '继续添加参考图' : '拖拽图片到这里，或点击上传'), node('small', '', '也可粘贴截图 · 每张 20 MB 以内'));
      upload.addEventListener('click', () => chooseReference());
      upload.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); chooseReference(); } });
      ['dragenter', 'dragover'].forEach(type => upload.addEventListener(type, event => { event.preventDefault(); upload.classList.add('dragover'); }));
      ['dragleave', 'drop'].forEach(type => upload.addEventListener(type, event => { event.preventDefault(); upload.classList.remove('dragover'); }));
      upload.addEventListener('drop', event => addReferenceFiles([...(event.dataTransfer?.files || [])])); cards.push(upload);
    }
    $('visual-reference-list').replaceChildren(...cards);
    const reference = activeReference();
    const showCrop = visible && references.includes(reference);
    $('visual-crop-tools').hidden = !showCrop;
    if (!showCrop) return;
    $('visual-crop-toggle').checked = reference.cropEnabled;
    $('visual-crop-image').src = reference.url;
    $('visual-crop-image').alt = `裁剪 ${reference.name}`;
    $('visual-crop-editor').hidden = !reference.cropEnabled;
    $('visual-crop-reset').hidden = !reference.cropEnabled || !reference.crop;
    paintReferenceCrop();
  }
  function paintReferenceCrop() {
    const reference = activeReference(); const selection = $('visual-crop-selection'); const crop = reference?.crop;
    selection.style.cssText = '';
    if (!crop || !reference.cropEnabled) return;
    selection.style.left = `${crop.x * 100}%`; selection.style.top = `${crop.y * 100}%`; selection.style.width = `${crop.width * 100}%`; selection.style.height = `${crop.height * 100}%`;
  }
  function chooseReference(key = '') {
    visualSearchState.replaceImageKey = key; $('visual-image-input').multiple = visualSearchState.mode === 'hybrid' && !key; $('visual-image-input').value = ''; $('visual-image-input').click();
  }
  function resetVisualImage() {
    visualSearchState.images.forEach(reference => URL.revokeObjectURL(reference.url));
    visualSearchState.images = []; visualSearchState.activeImageKey = ''; visualSearchState.replaceImageKey = ''; visualSearchState.crop = null; $('visual-image-input').value = ''; renderReferenceImages();
  }
  function removeReference(key) {
    const reference = visualSearchState.images.find(image => image.key === key); if (!reference) return;
    URL.revokeObjectURL(reference.url); visualSearchState.images = visualSearchState.images.filter(image => image.key !== key);
    if (visualSearchState.activeImageKey === key) visualSearchState.activeImageKey = '';
    renderReferenceImages();
  }
  function addReferenceFiles(files, replaceKey = '') {
    const images = files.filter(file => string(file.type).startsWith('image/'));
    if (!images.length) { toast('请选择 JPG、PNG、WEBP 或 GIF 图片。'); return; }
    const hybrid = visualSearchState.mode === 'hybrid'; const valid = images.filter(file => file.size <= 20 * 1024 * 1024);
    if (valid.length < images.length) toast('超过 20 MB 的图片未添加，请选择较小的图片。');
    let remaining = replaceKey || !hybrid ? 1 : 4 - visualSearchState.images.length;
    if (valid.length > remaining) toast(hybrid ? '最多添加 4 张参考图，超出的图片未添加。' : '以图搜图使用一张图片；图文结合可添加多张。');
    for (const file of valid.slice(0, remaining)) {
      const key = replaceKey || (!hybrid ? visualSearchState.images[0]?.key : '');
      const index = key ? visualSearchState.images.findIndex(reference => reference.key === key) : -1;
      const previous = index >= 0 ? visualSearchState.images[index] : null;
      const reference = {key: crypto.randomUUID(), file, name: file.name || '粘贴的图片', url: URL.createObjectURL(file), imageId: '', uploadedAt: 0, crop: null, cropEnabled: false, role: previous?.role || 'positive', focus: previous?.focus || ''};
      if (index >= 0) { URL.revokeObjectURL(visualSearchState.images[index].url); visualSearchState.images[index] = reference; if (visualSearchState.activeImageKey === key) visualSearchState.activeImageKey = reference.key; }
      else visualSearchState.images.push(reference);
    }
    visualSearchState.error = ''; visualSearchState.replaceImageKey = ''; renderReferenceImages(); renderSearchForm();
  }
  async function uploadVisualImage(reference) {
    if (reference.imageId && Date.now() - reference.uploadedAt < 55 * 60 * 1000) return reference.imageId;
    const form = new FormData(); form.append('file', reference.file, reference.name || 'reference.png');
    const response = await fetch('/api/reference-images', {method: 'POST', body: form});
    let result; try { result = await response.json(); } catch (_) { throw new Error('图片上传返回了无法读取的响应。'); }
    if (!response.ok) throw new Error(string(result.detail || result.error || result.message) || `图片上传失败（${response.status}）`);
    const imageId = string(result.image_id || result.id || result.reference_image_id);
    if (!imageId) throw new Error('图片上传成功，但服务没有返回 image_id。');
    const original = visualSearchState.images.find(image => image.key === reference.key);
    if (original && original.file === reference.file) { original.imageId = imageId; original.uploadedAt = Date.now(); }
    return imageId;
  }
  function setVisualCropFromPointer(event) {
    if (!activeReference() || !$('visual-crop-toggle').checked) return;
    const editor = $('visual-crop-editor'); const rect = editor.getBoundingClientRect();
    const x = Math.max(0, Math.min(rect.width, event.clientX - rect.left)); const y = Math.max(0, Math.min(rect.height, event.clientY - rect.top));
    if (!visualSearchState.crop || !visualSearchState.crop.dragging) visualSearchState.crop = {x, y, x2: x, y2: y, dragging: true}; else { visualSearchState.crop.x2 = x; visualSearchState.crop.y2 = y; }
    const crop = visualSearchState.crop; const left = Math.min(crop.x, crop.x2); const top = Math.min(crop.y, crop.y2); const width = Math.abs(crop.x2 - crop.x); const height = Math.abs(crop.y2 - crop.y);
    const selection = $('visual-crop-selection'); selection.style.left = `${left}px`; selection.style.top = `${top}px`; selection.style.width = `${width}px`; selection.style.height = `${height}px`;
  }
  function finishVisualCrop() {
    const crop = visualSearchState.crop; if (!crop) return;
    crop.dragging = false; const editor = $('visual-crop-editor'); const rect = editor.getBoundingClientRect(); const left = Math.max(0, Math.min(crop.x, crop.x2)); const top = Math.max(0, Math.min(crop.y, crop.y2)); const width = Math.abs(crop.x2 - crop.x); const height = Math.abs(crop.y2 - crop.y);
    if (width < 12 || height < 12 || !rect.width || !rect.height) { visualSearchState.crop = null; paintReferenceCrop(); return; }
    const reference = activeReference(); if (!reference) return; reference.crop = {x: left / rect.width, y: top / rect.height, width: width / rect.width, height: height / rect.height}; visualSearchState.crop = null; $('visual-crop-reset').hidden = false; paintReferenceCrop();
  }
  function clearVisualSearch(clearInputs = true) {
    const id = visualSearchState.id; const active = visualSearchState.loading;
    if (clearInputs) resetIdeaOptimizer();
    clearTimeout(visualSearchState.pollTimer); visualSearchState.sequence++; visualSearchState.id = ''; visualSearchState.data = null; visualSearchState.loading = false; visualSearchState.uploading = false; visualSearchState.submitting = false; visualSearchState.cancelRequested = false; visualSearchState.cancelPending = false; visualSearchState.cancelError = ''; visualSearchState.error = ''; visualSearchState.selected.clear(); visualSearchState.favoriteOverrides.clear(); visualSearchState.favoritePending.clear(); visualSearchState.feedbackPending.clear(); visualSearchState.feedbackDrafts.clear(); visualSearchState.reviewFilter = 'accepted'; visualSearchState.keywordSignature = ''; $('visual-keywords').value = ''; if (clearInputs) { resetVisualImage(); $('brief').value = ''; $('keywords').value = ''; $('source-urls').value = ''; } $('visual-results').hidden = true; if (state.view === 'visual') renderVisualView(); else renderSearchForm();
    if (id && active) cancelVisualRequest(id).catch(error => toast(`搜索界面已清空，但停止未确认：${error.message}`));
  }
  function visualResponseCurrent(sequence, id = '') { return sequence === visualSearchState.sequence && (!id || id === visualSearchState.id); }
  function visualResponseData(result) {
    const data = result?.result || result?.data || result || {};
    if (data.search_id && !data.id) data.id = data.search_id;
    if (data.visual_search_id && !data.id) data.id = data.visual_search_id;
    return data;
  }
  function consumeVisualResponse(data, sequence, id) {
    if (!visualResponseCurrent(sequence, id)) return;
    const status = string(data.status).toLowerCase();
    const terminal = ['complete', 'partial', 'failed', 'cancelled'].includes(status);
    // A poll issued before a terminal acknowledgement cannot reopen the search.
    if (!visualSearchState.loading && ['complete', 'partial', 'failed', 'cancelled'].includes(visualSearchState.data?.status) && !terminal) return;
    visualSearchState.data = data;
    visualSearchState.loading = !!id && !terminal && (activeStatuses.has(status) || ['running', 'processing'].includes(status) || !!data.cancel_requested || !!data.external?.cancel_requested);
    visualSearchState.cancelRequested = visualSearchState.loading && (visualSearchState.cancelRequested || !!data.cancel_requested || !!data.external?.cancel_requested);
    if (!visualSearchState.loading) { visualSearchState.cancelPending = false; visualSearchState.cancelError = ''; }
    visualSearchState.error = status === 'failed' ? string(data.error || data.message || '搜索失败。') : visualSearchState.cancelError;
    if (state.view === 'visual') renderVisualView(); else renderSearchForm();
    if (visualSearchState.loading) scheduleVisualPoll(sequence, id);
    else clearTimeout(visualSearchState.pollTimer);
  }
  async function cancelVisualRequest(id) {
    return visualResponseData(await api(`/api/visual-searches/${encodeURIComponent(id)}/cancel`, {method: 'POST', body: '{}'}));
  }
  async function cancelVisualSearch() {
    if ((!visualSearchState.loading && !visualSearchState.uploading) || visualSearchState.cancelPending) return;
    const sequence = visualSearchState.sequence; const id = visualSearchState.id;
    visualSearchState.cancelRequested = true; visualSearchState.cancelError = ''; visualSearchState.error = '';
    if (state.view === 'visual') renderVisualView(); else renderSearchForm();
    // Creation/retry may still be on the way to the server; cancel after it returns.
    if (!id || visualSearchState.submitting) return;
    visualSearchState.cancelPending = true; clearTimeout(visualSearchState.pollTimer);
    if (state.view === 'visual') renderVisualView(); else renderSearchForm();
    try {
      const result = await cancelVisualRequest(id);
      if (!visualResponseCurrent(sequence, id)) return;
      consumeVisualResponse(result, sequence, id);
    } catch (error) {
      if (!visualResponseCurrent(sequence, id)) return;
      visualSearchState.cancelError = `停止未确认：${error.message}。正在继续读取进度，也可重试停止。`;
      visualSearchState.error = visualSearchState.cancelError;
      scheduleVisualPoll(sequence, id);
    } finally {
      if (visualResponseCurrent(sequence, id)) {
        visualSearchState.cancelPending = false;
        if (state.view === 'visual') renderVisualView(); else renderSearchForm();
      }
    }
  }
  function scheduleVisualPoll(sequence = visualSearchState.sequence, searchId = visualSearchState.id) {
    clearTimeout(visualSearchState.pollTimer); if (!searchId || !visualSearchState.loading || !visualResponseCurrent(sequence, searchId)) return;
    visualSearchState.pollTimer = setTimeout(async () => {
      if (!visualResponseCurrent(sequence, searchId) || !visualSearchState.loading) return;
      try { consumeVisualResponse(visualResponseData(await api(`/api/visual-searches/${encodeURIComponent(searchId)}`)), sequence, searchId); }
      catch (error) {
        if (!visualResponseCurrent(sequence, searchId)) return;
        visualSearchState.loading = visualSearchState.cancelRequested;
        visualSearchState.error = visualSearchState.cancelRequested ? `停止尚未确认，正在重试读取进度：${error.message}` : error.message;
        if (state.view === 'visual') renderVisualView(); else renderSearchForm();
        if (visualSearchState.loading) scheduleVisualPoll(sequence, searchId);
      }
    }, 1200);
  }
  async function runVisualSearch(event) {
    event?.preventDefault(); if (state.loading || visualSearchState.loading || visualSearchState.uploading || visualSearchState.feedbackPending.size) return;
    syncLinkedSources();
    // Freeze every input before uploading: changing the draft never changes an in-flight query.
    const mode = visualSearchState.mode; const text = sourceDraft().text;
    const targets = [...document.querySelectorAll('.visual-target-options input:checked')].map(input => input.value);
    const sources = selectedSources(); const keywords = splitKeywords($('keywords').value);
    const references = mode === 'text' ? [] : searchReferences().map(reference => ({...reference, crop: reference.cropEnabled && reference.crop ? {...reference.crop} : undefined}));
    const payload = {mode, text, targets, sources, keywords, ai_mode: $('ai-mode').value, limit: Number($('limit').value), batch_count: batchCountInput(targets.includes('external')), library_key: state.libraryKey, precision: precisionInput(), ...(targets.includes('external') ? sourceInput() : {source_urls: []})};
    if (payload.batch_count == null) { formError('搜索批次数需要 1–10 的整数。', 'batch-count'); return; }
    if (mode === 'text' && !text && !payload.source_urls.length) { formError('请输入搜索描述，或指定作者与作品链接。', 'brief'); return; }
    if (payload.source_urls.length > 10) { formError('每次最多指定 10 个作者、作品或画板链接。', 'source-urls'); return; }
    if (text.length > 200) { formError('实时搜索最多 200 字，请缩短描述；长篇需求可在文字模式中选择「按需求整理成参考集」。', 'brief'); return; }
    if (mode !== 'text' && !references.length) { formError('请先上传一张图片。', 'visual-upload-zone'); return; }
    if (targets.includes('eagle') && references.length && !references.some(reference => reference.role !== 'negative') && !text) { formError('Eagle 本地搜索需要至少一张正例；只有反例时可改为仅搜索外部平台。'); return; }
    if (!targets.length) { formError('请至少选择一个搜索范围。'); return; }
    if (targets.includes('external') && !sources.length) { formError('请选择至少一个外部搜索来源。'); return; }
    if (keywords.length > 12) { formError('每次最多补充 12 个搜索词。', 'keywords'); return; }
    if (targets.includes('external') && mode !== 'text' && payload.ai_mode === 'none' && !keywords.length && !text && !payload.source_urls.length) { formError('纯图片的外部搜索需要模型理解图片，或请补充搜索词、来源链接。'); return; }
    const sequence = ++visualSearchState.sequence;
    visualSearchState.error = ''; visualSearchState.loading = true; visualSearchState.submitting = true; visualSearchState.cancelRequested = false; visualSearchState.cancelPending = false; visualSearchState.cancelError = ''; visualSearchState.id = ''; visualSearchState.data = null; visualSearchState.selected.clear(); visualSearchState.favoriteOverrides.clear(); visualSearchState.favoritePending.clear(); visualSearchState.feedbackPending.clear(); visualSearchState.feedbackDrafts.clear(); visualSearchState.reviewFilter = 'accepted'; visualSearchState.keywordSignature = ''; $('visual-keywords').value = '';
    state.collectionReadSeq++; state.view = 'visual'; $('detail-dialog').close(); rememberVisualScope(); renderVisualView();
    try {
      if (references.length) {
        visualSearchState.uploading = true; renderSearchForm();
        const images = [];
        for (const reference of references) {
          const imageId = await uploadVisualImage(reference);
          if (sequence !== visualSearchState.sequence) return;
          if (visualSearchState.cancelRequested) {
            visualSearchState.uploading = false; visualSearchState.submitting = false; visualSearchState.loading = false; visualSearchState.cancelRequested = false;
            visualSearchState.data = {status: 'cancelled', query: {targets}, local_results: [], external_results: [], external: {status: 'cancelled'}};
            if (state.view === 'visual') renderVisualView(); else renderSearchForm();
            return;
          }
          images.push({image_id: imageId, role: reference.role || 'positive', focus: reference.focus || '', ...(reference.crop ? {crop: reference.crop} : {})});
        }
        visualSearchState.uploading = false; renderSearchForm();
        payload.images = images;
      }
      const result = visualResponseData(await api('/api/visual-searches', {method: 'POST', body: JSON.stringify(payload)}));
      if (sequence !== visualSearchState.sequence) { if (result.id) cancelVisualRequest(string(result.id)).catch(() => {}); return; }
      visualSearchState.submitting = false; visualSearchState.id = string(result.id);
      consumeVisualResponse(result, sequence, visualSearchState.id);
      if (visualSearchState.cancelRequested && visualSearchState.loading) await cancelVisualSearch();
    } catch (error) { if (sequence !== visualSearchState.sequence) return; visualSearchState.uploading = false; visualSearchState.submitting = false; visualSearchState.loading = false; visualSearchState.cancelRequested = false; visualSearchState.error = error.message; }
    if (state.view === 'visual') renderVisualView(); else renderSearchForm();
    if (window.matchMedia('(max-width: 720px)').matches && sequence === visualSearchState.sequence) $('library-title').scrollIntoView({behavior: 'smooth', block: 'start'});
  }
  async function importVisualResults() {
    if (!visualSearchState.id || !visualSearchState.selected.size || visualSearchState.importing || visualSearchState.loading || visualSearchState.feedbackPending.size) return;
    const selected = visualItems('external').filter((item, index) => item.id && canImportVisualResult(item) && visualSearchState.selected.has(visualResultKey(item, index, 'external'))).map(item => string(item.id));
    if (!selected.length) return;
    const target = $('eagle-target-select').value; const body = {result_ids: selected, library_key: state.libraryKey, folder_id: target !== '__new__' ? target : '', subfolder_id: target !== '__new__' ? $('eagle-subfolder-select').value : '', folder_name: target === '__new__' ? $('eagle-folder-name').value.trim() : ''};
    visualSearchState.importing = true; renderVisualImportState();
    try { const result = await api(`/api/visual-searches/${encodeURIComponent(visualSearchState.id)}/import-eagle`, {method: 'POST', body: JSON.stringify(body)}); toast(string(result.message) || '已提交 Eagle 导入'); }
    catch (error) { toast(`导入未完成：${error.message}`); }
    finally { visualSearchState.importing = false; renderVisualImportState(); }
  }
  async function retryVisualExternal() {
    if (!visualSearchState.id || visualSearchState.loading || visualSearchState.feedbackPending.size) return;
    syncLinkedSources();
    const keywords = splitKeywords($('visual-keywords').value);
    const text = sourceDraft().text;
    if (!keywords.length && !text && !sourceUrls().length && !visualSearchState.images.length) { toast('请填写搜索词、补充文字或指定链接后重试。'); $('brief').focus(); return; }
    if (text.length > 200) { formError('外部重试的补充描述最多 200 字，请缩短后重试。', 'brief'); return; }
    const sources = selectedSources();
    if (!sources.length) { toast('请选择至少一个外部搜索来源。'); return; }
    const batchCount = batchCountInput(true);
    if (batchCount == null) { formError('搜索批次数需要 1–10 的整数。', 'batch-count'); return; }
    const searchId = visualSearchState.id; const sequence = ++visualSearchState.sequence;
    for (const key of visualSearchState.favoriteOverrides.keys()) { if (key.startsWith('external:')) visualSearchState.favoriteOverrides.delete(key); }
    visualSearchState.loading = true; visualSearchState.submitting = true; visualSearchState.cancelRequested = false; visualSearchState.cancelPending = false; visualSearchState.cancelError = ''; visualSearchState.error = ''; visualSearchState.selected.clear(); visualSearchState.feedbackDrafts.clear(); visualSearchState.reviewFilter = 'accepted'; renderVisualView();
    try {
      const result = visualResponseData(await api(`/api/visual-searches/${encodeURIComponent(searchId)}/external`, {method: 'POST', body: JSON.stringify({keywords, text, sources, batch_count: batchCount, ai_mode: $('ai-mode').value, precision: precisionInput(), ...sourceInput()})}));
      if (!visualResponseCurrent(sequence, searchId)) { cancelVisualRequest(searchId).catch(() => {}); return; }
      visualSearchState.submitting = false;
      consumeVisualResponse(result, sequence, searchId);
      if (visualSearchState.cancelRequested && visualSearchState.loading) await cancelVisualSearch();
    } catch (error) { if (!visualResponseCurrent(sequence, searchId)) return; visualSearchState.submitting = false; visualSearchState.loading = false; visualSearchState.cancelRequested = false; visualSearchState.error = error.message; }
    if (state.view === 'visual') renderVisualView(); else renderSearchForm();
  }
  function openCollectionDialog(edit = false) {
    if (!state.libraryKey) { toast('请先连接 Eagle 素材库，再创建合集'); return; }
    const folder = state.collectionData?.folder;
    state.collectionDialogMode = edit ? 'edit' : 'create';
    state.collectionDialogParent = !edit && state.view === 'collection' ? string(folder?.id) : '';
    $('collection-dialog-title').textContent = edit ? '编辑合集' : (state.collectionDialogParent ? '新建子合集' : '新建项目合集');
    $('collection-dialog-context').textContent = edit ? '名称和描述会同步到 Eagle。' : (state.collectionDialogParent ? `创建在「${string(folder.name)}」里面。` : '创建一个可持续追加参考的 Eagle 项目合集。');
    $('collection-name').value = edit ? string(folder?.name) : '';
    $('collection-description-input').value = edit ? string(folder?.description) : '';
    $('save-collection-button').textContent = edit ? '保存修改' : '创建合集';
    $('collection-dialog-error').hidden = true;
    $('collection-dialog').showModal();
  }
  $('collection-form').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('save-collection-button').disabled) return;
    const name = $('collection-name').value.trim();
    if (!name) { $('collection-dialog-error').textContent = '请填写合集名称。'; $('collection-dialog-error').hidden = false; return; }
    const editing = state.collectionDialogMode === 'edit';
    const parentId = state.collectionDialogParent;
    const id = string(state.collectionData?.folder?.id);
    const body = {name, description: $('collection-description-input').value.trim(), library_key: state.libraryKey};
    if (!editing) body.parent_id = parentId;
    $('save-collection-button').disabled = true; $('cancel-collection-dialog').disabled = true; $('close-collection-dialog').disabled = true;
    try {
      const response = await api(editing ? collectionUrl(id) : '/api/eagle/collections', {method: editing ? 'PATCH' : 'POST', body: JSON.stringify(body)});
      const folder = response.folder || response.collection || response;
      $('collection-dialog').close();
      await loadCollections();
      if (folder.id || id) await openCollection(string(folder.id || id), true);
      toast(editing ? '合集信息已更新' : '合集已创建，可以继续追加参考');
    } catch (error) { $('collection-dialog-error').textContent = error.message; $('collection-dialog-error').hidden = false; if (!$('collection-dialog').open) toast(error.message); }
    finally { $('save-collection-button').disabled = false; $('cancel-collection-dialog').disabled = false; $('close-collection-dialog').disabled = false; }
  });
  function formatDate(value) {
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return '';
    return new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false}).format(date);
  }
  function renderJobSelect() {
    if (document.activeElement === $('job-select') && $('job-select').options.length > 1) return;
    $('job-select').replaceChildren();
    if (!state.jobs.length) { $('job-select').append(new Option('还没有搜集任务', '')); return; }
    state.jobs.forEach(job => {
      const title = string(job.brief).replace(/\s+/g, ' ').trim() || '参考搜集';
      const label = `${title.length > 29 ? title.slice(0, 29) + '…' : title} · ${formatDate(job.created_at)} · ${statusLabels[job.status] || job.status || ''}`;
      $('job-select').append(new Option(label, string(job.id)));
    });
    $('job-select').value = state.selectedId;
  }
  function populateFilter(id, values, defaultLabel) {
    const select = $(id);
    const previous = select.value;
    const distinctValues = [...new Set(values.filter(Boolean).map(string))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
    const existingValues = [...select.options].map(option => option.value).slice(1);
    if (JSON.stringify(existingValues) === JSON.stringify(distinctValues) || document.activeElement === select) return;
    select.replaceChildren(new Option(defaultLabel, ''));
    distinctValues.forEach(value => select.append(new Option(id === 'source-filter' ? (sourceLabels[value] || value) : value, value)));
    if ([...select.options].some(option => option.value === previous)) select.value = previous;
  }
  function jobPrecisionEnabled() { return state.view === 'job' && !!(state.selectedJob?.precision?.enabled || state.selectedJob?.precision_options?.enabled); }
  function jobSelectionCounts() {
    return items().reduce((counts, item) => { counts[reviewStatus(item, 'pending')]++; return counts; }, {accepted: 0, pending: 0, rejected: 0});
  }
  function selectionLabel(status) { return {accepted: '匹配', pending: '待确认', rejected: '已排除'}[status] || '待确认'; }
  function selectionReason(item) {
    return string(item.selection_reason || item.precision_review?.reason) || (reviewStatus(item, 'pending') === 'pending' ? '尚未完成风格复核，暂不导入 Eagle。' : '查看来源与筛选条件了解这张候选图。');
  }
  function renderProgress() {
    const job = state.selectedJob;
    $('job-progress').hidden = !job;
    $('job-warnings').hidden = true;
    $('job-precision-summary').hidden = !jobPrecisionEnabled();
    if (!job) return;
    const stopping = !!activeJob() && (job.cancel_requested || state.cancelJobId === string(job.id));
    $('job-status').textContent = stopping ? '正在停止…' : (statusLabels[job.status] || string(job.status));
    $('job-status').className = `job-status ${activeStatuses.has(job.status) ? 'active' : string(job.status)}`;
    const progress = job.progress || {};
    const total = Number(progress.total) || 0;
    const done = Number(progress.done) || 0;
    const percent = total > 0 ? Math.max(0, Math.min(100, Math.round(done / total * 100))) : (activeJob() ? 0 : 100);
    $('progress-track').classList.toggle('indeterminate', !!activeJob() && !total);
    $('progress-track').setAttribute('aria-valuenow', string(percent));
    $('progress-bar').style.width = `${percent}%`;
    const summary = batchProgressText(job.batches, items().length, jobPrecisionEnabled() ? jobSelectionCounts().accepted : null);
    $('progress-message').textContent = [stopping ? '正在停止，等待当前步骤结束；已保存的图片会保留。' : string(progress.message), summary].filter(Boolean).join(' · ') || (activeJob() ? '任务正在进行，图片会陆续显示。' : `已保存 ${items().length} 张参考图片。`);
    if (jobPrecisionEnabled()) {
      const counts = jobSelectionCounts();
      $('job-precision-summary').textContent = `候选 ${items().length} 张 · 匹配 ${counts.accepted} 张 · 待确认 ${counts.pending} 张 · 已排除 ${counts.rejected} 张。可通过下方「一键导入 Eagle」人工确认并导入当前筛选的图片。`;
    }
    $('cancel-button').hidden = !activeJob() || job.status === 'syncing';
    $('cancel-button').disabled = !!job.cancel_requested || !!state.jobCancelPending;
    $('cancel-button').textContent = stopping ? '正在停止…' : '停止搜集';
    $('job-keywords').replaceChildren();
    list(job.plan?.keywords).slice(0, 8).forEach(word => $('job-keywords').append(node('span', '', typeof word === 'string' ? word : (word.query || word.keyword || ''))));
    if (list(job.warnings).length) {
      const ul = node('ul');
      job.warnings.forEach(warning => ul.append(node('li', '', warning)));
      $('job-warnings').replaceChildren(ul);
      $('job-warnings').hidden = false;
    }
  }
  function renderEagle() {
    const job = state.selectedJob;
    $('job-eagle').hidden = !job;
    if (!job) return;
    const eagle = job.eagle || {};
    const importableCount = jobPrecisionEnabled() ? jobSelectionCounts().accepted : items().length;
    $('eagle-job-status').textContent = eagleStatusLabels[eagle.status] || (activeJob() ? '等待搜集完成' : '尚未导入');
    $('eagle-job-status').className = `eagle-job-status ${Object.hasOwn(eagleStatusLabels, eagle.status) ? eagle.status : ''}`;
    $('eagle-job-message').textContent = string(eagle.message) || (activeJob() ? '图片搜集完成后，可将这组参考整理到 Eagle 文件夹。' : (items().length ? '将参考图片、分类和标签一起整理到 Eagle。' : '尚无图片可导入 Eagle。'));
    $('eagle-job-folder').textContent = eagle.folder_name ? `文件夹：${string(eagle.folder_name)}` : '';
    $('eagle-job-counts').textContent = eagle.status ? `已导入 ${Number(eagle.imported) || 0} · 已存在 ${Number(eagle.skipped) || 0} · 待导入 ${Number(eagle.pending) || 0}` : '';
    $('import-eagle-button').disabled = !importableCount || !!activeJob() || activeEagle() || state.eagleBusy;
    $('import-eagle-button').textContent = activeEagle() || state.eagleBusy ? '正在导入…' : (jobPrecisionEnabled() ? `导入匹配结果（${importableCount}）` : '导入 Eagle');
    $('import-eagle-button').title = activeJob() ? '搜集完成后可导入' : (state.eagleAvailable ? '' : '请先打开 Eagle；导入时会重新检查连接');
    if (state.manualFolderJobId !== string(job.id)) { $('manual-eagle-folder').value = ''; state.manualFolderJobId = string(job.id); }
    const folderName = eagle.folder_name || job.eagle_folder_name;
    $('manual-eagle-folder').placeholder = folderName ? `留空使用「${string(folderName)}」` : '留空时按本次设计需求命名';
    $('manual-eagle-folder').disabled = !!activeJob() || activeEagle() || state.eagleBusy;
    $('eagle-open-collection').hidden = !eagle.folder_id || eagle.status !== 'complete';
  }
  function filteredItems() {
    const query = $('library-search').value.trim().toLocaleLowerCase();
    const source = $('source-filter').value;
    const category = $('category-filter').value;
    const tag = $('tag-filter').value;
    return items().filter(item => {
      if (state.favorites && !item.starred) return false;
      if (source && item.source !== source) return false;
      if (category && item.category !== category) return false;
      if (tag && !list(item.tags).map(string).includes(tag)) return false;
      return !query || [item.title, item.category, item.reason, item.selection_reason, item.source, ...list(item.tags)].map(string).join(' ').toLocaleLowerCase().includes(query);
    });
  }
  function renderEmpty(filtered) {
    const empty = $('empty-state');
    empty.hidden = filtered.length > 0;
    if (filtered.length) return;
    let title = '你的下一组灵感，从这里开始';
    let message = '输入设计需求，工作台会从选定平台搜集图片，\n保留来源，并按需求整理成可浏览的参考集。';
    if (items().length) { title = state.favorites ? '这里还没有符合筛选的收藏' : '暂时没有符合筛选的参考'; message = '试试其他分类、标签或搜索词，\n也可以清除筛选，查看全部图片。'; }
    else if (state.view === 'collection') { title = state.collectionLoading ? '正在读取合集素材' : '这个合集还没有直接保存的素材'; message = list(state.collectionData?.children).length ? '打开上方主题子合集查看，\n也可以继续为这个项目搜集参考。' : '在左侧描述需求，把新参考搜集到这个合集。'; }
    else if (activeJob()) { title = '正在寻找与你的需求相关的图片'; message = '实际搜集到的图片会陆续出现在这里。\n可以继续浏览，工作台会自动更新。'; }
    else if (state.selectedJob) { title = '这次还没有保存到参考图片'; message = '查看上方任务提示，调整搜索词或来源后再试。\n也可以补充 Behance 作品链接。'; }
    empty.querySelector('h3').textContent = title;
    empty.querySelector('p').textContent = message;
    empty.querySelector('p').style.whiteSpace = 'pre-line';
    empty.querySelector('.empty-step-list').hidden = eagleView() || !!state.selectedJob || !!items().length;
  }
  function renderCard(item) {
    const card = node('article', 'reference-card');
    const headStrip = node('div', 'card-head-strip');
    headStrip.append(node('span', 'card-category', item.category || '待分类'));
    const star = node('button', 'card-star', item.starred ? '★' : '☆');
    star.type = 'button';
    star.setAttribute('aria-label', item.starred ? '取消收藏' : '收藏参考');
    star.setAttribute('aria-pressed', item.starred ? 'true' : 'false');
    star.disabled = editingBusy();
    star.title = editingBusy() ? '任务完成后可收藏' : (item.starred ? '取消收藏' : '收藏参考');
    star.addEventListener('click', () => updateItem(item.id, {starred: !item.starred}, star));
    headStrip.append(star);
    const open = node('button', 'card-open');
    open.type = 'button';
    open.setAttribute('aria-label', `查看参考：${string(item.title) || '无标题图片'}`);
    open.addEventListener('click', () => openDetail(string(item.id)));
    const imageWrap = node('div', 'card-image');
    const url = safeUrl(item.thumbnail_url, true) || imageUrl(item);
    if (url) {
      const img = node('img');
      img.src = url;
      img.alt = string(item.title);
      img.loading = 'lazy';
      img.decoding = 'async';
      img.addEventListener('error', () => { img.remove(); imageWrap.prepend(node('span', 'image-unavailable', '图片暂时无法显示')); }, {once: true});
      imageWrap.append(img);
    } else imageWrap.append(node('span', 'image-unavailable', '图片暂时无法显示'));
    const body = node('div', 'card-body');
    body.append(node('h3', 'card-title', item.title || '无标题参考'));
    const bottom = node('div', 'card-bottom');
    bottom.append(node('span', 'card-source', sourceLabels[item.source] || item.source || '外部来源'));
    if (list(item.tags).length) { bottom.append(node('span', 'separator'), node('span', 'card-tag', item.tags.slice(0, 2).join(' · '))); }
    body.append(bottom);
    if (jobPrecisionEnabled()) {
      const status = reviewStatus(item, 'pending');
      body.append(node('span', `visual-review-badge ${status}`, selectionLabel(status)), node('p', 'card-selection-reason', selectionReason(item)));
    }
    open.append(imageWrap, body);
    card.append(headStrip, open);
    return card;
  }
  let galleryObserver = null;
  function renderLazyGrid(container, itemsList, itemRenderer, pageSize = 36) {
    if (galleryObserver) { galleryObserver.disconnect(); galleryObserver = null; }
    if (!itemsList.length) { container.replaceChildren(); return; }
    let offset = Math.min(pageSize, itemsList.length);
    const nodes = itemsList.slice(0, offset).map(itemRenderer);
    if (offset < itemsList.length) {
      const sentinel = node('div', 'grid-load-sentinel');
      const moreButton = node('button', 'button', `加载更多（剩余 ${itemsList.length - offset} 张）`);
      moreButton.type = 'button';
      const appendNext = () => {
        if (offset >= itemsList.length) { sentinel.remove(); return; }
        const nextBatch = itemsList.slice(offset, offset + pageSize).map(itemRenderer);
        offset += nextBatch.length;
        sentinel.before(...nextBatch);
        if (offset >= itemsList.length) {
          if (galleryObserver) { galleryObserver.disconnect(); galleryObserver = null; }
          sentinel.remove();
        } else {
          moreButton.textContent = `加载更多（剩余 ${itemsList.length - offset} 张）`;
        }
      };
      moreButton.addEventListener('click', appendNext);
      sentinel.append(moreButton);
      nodes.push(sentinel);
      if (typeof IntersectionObserver !== 'undefined') {
        galleryObserver = new IntersectionObserver(entries => {
          if (entries.some(entry => entry.isIntersecting)) appendNext();
        }, {rootMargin: '280px 0px'});
        galleryObserver.observe(sentinel);
      }
    }
    container.replaceChildren(...nodes);
  }
  function renderGallery() {
    const all = items();
    $('library-count').textContent = state.view === 'collection' ? `${Number(state.collectionData?.folder?.total_count ?? state.collectionData?.folder?.image_count) || all.length} 张素材` : (jobPrecisionEnabled() ? `${jobSelectionCounts().accepted} 张匹配 / ${all.length} 张候选` : `${all.length} 张参考`);
    $('favorites-count').textContent = string(all.filter(item => item.starred).length);
    if (state.view === 'collection' && state.collectionLoading && !all.length) {
      $('image-grid').replaceChildren(...Array.from({length: 6}, () => {
        const sk = node('div', 'skeleton-card');
        sk.append(node('div', 'skeleton-thumb skeleton-shimmer'), node('div', 'skeleton-line skeleton-shimmer'), node('div', 'skeleton-line short skeleton-shimmer'));
        return sk;
      }));
      $('empty-state').hidden = true;
      return;
    }
    const filtered = filteredItems();
    $('filtered-count').textContent = all.length ? `显示 ${filtered.length} / ${all.length} 张` : '';
    $('reset-filters').hidden = !($('library-search').value || $('source-filter').value || $('category-filter').value || $('tag-filter').value || state.favorites);
    renderLazyGrid($('image-grid'), filtered, renderCard, 36);
    renderEmpty(filtered);
    const importBusy = activeEagle() || state.eagleBusy;
    $('export-button').disabled = state.view !== 'job' || !state.selectedId || !filtered.length || !!activeJob() || importBusy;
    $('direct-import-label').textContent = importBusy ? '正在导入…' : (activeJob() ? '搜集完成后可导入' : `一键导入 Eagle（${filtered.length}）`);
    $('export-button').title = `将当前显示的 ${filtered.length} 张${state.favorites ? '收藏' : '图片'}按人工选择导入 Eagle；重复导入会自动核对已有图片。`;
  }
  function renderJob() {
    if (state.view !== 'job') { renderCollectionView(); return; }
    renderViewShell();
    $('library-title').textContent = '搜集记录';
    $('library-eyebrow').textContent = '每次搜集的过程与结果';
    $('empty-state').classList.remove('collection-home-empty');
    renderProgress();
    renderEagle();
    populateFilter('source-filter', items().map(item => item.source), '全部来源');
    populateFilter('category-filter', items().map(item => item.category), '全部分类');
    populateFilter('tag-filter', items().flatMap(item => list(item.tags)), '全部标签');
    renderGallery();
    if ($('detail-dialog').open) renderDetail();
  }
  function setJob(job, showJob = false) {
    const wasActive = jobNeedsPolling();
    if (showJob) { state.collectionReadSeq++; state.view = 'job'; }
    state.selectedJob = job;
    state.selectedId = string(job.id);
    const index = state.jobs.findIndex(existing => string(existing.id) === state.selectedId);
    if (index === -1) state.jobs.unshift(job); else state.jobs[index] = job;
    renderJobSelect();
    renderJob();
    schedulePoll();
    if ((wasActive || showJob) && !jobNeedsPolling() && job.eagle?.status === 'complete') loadCollections().then(() => { if (state.view === 'collection' && state.collectionId) openCollection(state.collectionId); }).catch(() => {});
  }
  function schedulePoll() {
    clearTimeout(state.pollTimer);
    if (jobNeedsPolling()) state.pollTimer = setTimeout(refreshSelected, 2200);
  }
  async function refreshSelected() {
    if (!state.selectedId) return;
    const id = state.selectedId;
    try {
      const job = await api(jobUrl(id));
      if (id === state.selectedId) { setJob(job); $('connection-error').hidden = true; }
    } catch (error) {
      if (id !== state.selectedId) return;
      $('connection-error').textContent = `无法更新参考集：${error.message}`;
      $('connection-error').hidden = false;
      clearTimeout(state.pollTimer);
      if (jobNeedsPolling()) state.pollTimer = setTimeout(refreshSelected, 6000);
    }
  }
  async function loadJobs(selectLatest = false) {
    const result = await api('/api/jobs');
    state.jobs = Array.isArray(result) ? result : list(result.jobs);
    renderJobSelect();
    renderTelemetryStrip();
    if (!state.jobs.length) { state.selectedId = ''; state.selectedJob = null; renderJob(); return; }
    if (selectLatest || !state.jobs.some(job => string(job.id) === state.selectedId)) state.selectedId = string(state.jobs[0].id);
    $('job-select').value = state.selectedId;
    await refreshSelected();
  }
  async function loadStatus() {
    const status = await api('/api/status');
    const ai = status.ai || {};
    state.aiAvailable = !!ai.available;
    state.aiDetail = string(ai.detail);
    const aiApi = status.ai_api || {};
    state.aiApiAvailable = !!aiApi.available;
    state.aiApiDetail = string(aiApi.detail);
    state.aiApiModel = string(aiApi.model);
    const eagle = status.eagle || {};
    state.eagleAvailable = !!eagle.available;
    state.eagleDetail = string(eagle.detail);
    state.eagleLibrary = string(eagle.library_name);
    $('eagle-badge').textContent = eagle.available ? 'Eagle 已连接' : 'Eagle 未连接';
    $('eagle-badge').className = `ai-badge ${eagle.available ? 'ready' : 'unavailable'}`;
    $('eagle-badge').title = [state.eagleLibrary, state.eagleDetail].filter(Boolean).join(' · ');
    const huabanBrowser = status.huaban_browser || {};
    const huabanStatus = $('huaban-browser-status');
    if (!huabanBrowser.enabled) {
      huabanStatus.textContent = '花瓣专用浏览器未启用，请按本机部署说明启用。';
    } else if (huabanBrowser.connected) {
      huabanStatus.textContent = '花瓣专用浏览器已连接，采集在后台执行。窗口可最小化，请保持浏览器运行；登录状态将在搜索时确认。';
    } else {
      huabanStatus.textContent = '花瓣专用浏览器未连接。请双击「启动花瓣专用浏览器.command」，在其中登录花瓣，再点击刷新。';
    }
    huabanStatus.title = string(huabanBrowser.detail);
    const socialStatus = $('social-collectors-status');
    const social = status.social_collectors || {};
    const unifiedPlatforms = status.platforms && typeof status.platforms === 'object' ? status.platforms : null;
    const xhsUnified = unifiedPlatforms?.xiaohongshu || null;
    const socialLines = Object.entries({xiaohongshu: '小红书', douyin: '抖音'}).map(([id, label]) => {
      if (id === 'xiaohongshu' && xhsUnified) {
        return `${label}${platformStateInfo(xhsUnified.state).label}`;
      }
      const row = social[id] || {};
      return `${label}${row.connected ? (row.login_verified === false && id === 'xiaohongshu' ? '待登录' : '已连接') : '未启动'}`;
    });
    const checkedSuffix = xhsUnified?.checked_at ? `（检测于 ${formatDailyClock(xhsUnified.checked_at)}）` : '';
    socialStatus.textContent = `小红书 / 抖音采集服务：${socialLines.join('、')}${checkedSuffix}；服务未启动时请先按说明启动对应本机服务。`;
    socialStatus.title = [xhsUnified?.detail, ...Object.values(social).map(row => string(row.detail))].filter(Boolean).join('；');
    if (unifiedPlatforms) {
      dailyAuthState.data = {...(dailyAuthState.data || {}), platforms: unifiedPlatforms, checked_at: status.checked_at || dailyAuthState.data?.checked_at};
      renderDailyAuthUI();
    }
    renderEagleHelp();
    renderAiHelp();
    renderEagle();
    list(status.sources).forEach(source => {
      const input = document.querySelector(`input[name="sources"][value="${CSS.escape(string(source.id))}"]`);
      if (input && source.enabled === false) { input.disabled = true; input.checked = false; input.closest('label').title = string(source.detail || '此来源暂不可用'); }
    });
  }
  function normalizedApiBase(value) {
    try {
      const url = new URL(string(value).trim());
      url.hostname = url.hostname.replace(/\.$/, '');
      const path = url.pathname.replace(/\/+$/, '').replace(/\/(?:chat\/completions|responses)$/, '').replace(/\/+$/, '');
      return `${url.origin}${path}`;
    } catch (_) { return string(value).trim(); }
  }
  function validApiBase(value) {
    try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.search && !url.hash && !/[\s\\?#]/.test(value); } catch (_) { return false; }
  }
  function sameSavedApiBase() { return !!state.aiSettings && normalizedApiBase($('api-base-url').value) === normalizedApiBase(state.aiSettings.base_url); }
  function selectedApiModel() { return $('api-model').value === '__manual__' ? $('api-model-manual').value.trim() : $('api-model').value.trim(); }
  function renderManualModel() { $('api-model-manual-field').hidden = $('api-model').value !== '__manual__'; }
  function renderApiModels(selected = $('api-model').value) {
    const select = $('api-model');
    const saved = sameSavedApiBase() ? string(state.aiSettings?.model) : '';
    select.replaceChildren(new Option('请选择模型', ''));
    modelState.ids.forEach(id => select.append(new Option(id, id)));
    if (saved && !modelState.ids.includes(saved)) select.append(new Option(`${saved}（当前已保存${modelState.loaded ? ' · 列表未包含' : ''}）`, saved));
    select.append(new Option('手动填写模型名称…', '__manual__'));
    select.value = [...select.options].some(option => option.value === selected) ? selected : '__manual__';
    renderManualModel();
  }
  function modelListStatus(message, kind = '') {
    $('api-models-status').textContent = message;
    $('api-models-status').className = `model-list-status ${kind}`;
    $('refresh-api-models').textContent = modelState.loading ? '获取中…' : (modelState.ids.length ? '刷新' : '获取模型');
    $('refresh-api-models').disabled = modelState.loading || state.settingsBusy;
  }
  function cancelModelLookup() {
    clearTimeout(modelState.timer); modelState.timer = null;
    modelState.sequence++;
    modelState.controller?.abort(); modelState.controller = null;
    modelState.loading = false;
    $('refresh-api-models').textContent = modelState.ids.length ? '刷新' : '获取模型';
    $('refresh-api-models').disabled = state.settingsBusy;
  }
  async function loadApiModels(savedOnly = false) {
    cancelModelLookup();
    const base = $('api-base-url').value.trim();
    const key = $('api-key').value.trim();
    modelState.attempted = true;
    if (!validApiBase(base)) { modelListStatus('请先填写完整的 http 或 https 接口地址；也可手动填写模型。', 'error'); return; }
    const request = modelState.sequence;
    const controller = new AbortController(); modelState.controller = controller;
    const useSaved = savedOnly || (!key && sameSavedApiBase());
    const options = {signal: controller.signal};
    if (!useSaved) { options.method = 'POST'; options.body = JSON.stringify({base_url: base, ...(key ? {api_key: key} : {})}); }
    modelState.loading = true; modelListStatus('正在从接口获取可选模型…', 'pending');
    try {
      const result = await api('/api/settings/ai/models', options);
      if (request !== modelState.sequence) return;
      const selected = $('api-model').value;
      modelState.ids = [...new Set(list(result.models).map(model => string(model.id).trim()).filter(id => id && id !== '__manual__'))];
      modelState.loaded = true;
      renderApiModels(selected);
      modelState.loading = false;
      const savedMissing = sameSavedApiBase() && state.aiSettings?.model && !modelState.ids.includes(string(state.aiSettings.model));
      modelListStatus(modelState.ids.length ? `已获取 ${modelState.ids.length} 个模型。${savedMissing ? '当前已保存名称不在列表中，请核对或从列表选择。' : '请选择支持图片输入的模型。'}` : '接口未返回可选模型，可手动填写名称。', modelState.ids.length ? '' : 'error');
      if (!modelState.ids.length && !selectedApiModel()) { $('api-model').value = '__manual__'; renderManualModel(); }
    } catch (error) {
      if (request !== modelState.sequence || error.name === 'AbortError') return;
      modelState.loading = false;
      let message = string(error.message);
      if (key) message = message.split(key).join('［密钥已隐藏］');
      modelListStatus(`获取模型失败：${message} 可手动填写模型名称。`, 'error');
      if (!modelState.ids.length && !selectedApiModel()) { $('api-model').value = '__manual__'; renderManualModel(); }
    } finally {
      if (request === modelState.sequence) { modelState.controller = null; modelState.loading = false; $('refresh-api-models').disabled = state.settingsBusy; }
    }
  }
  function updateApiKeyHelp() {
    const changedBase = !sameSavedApiBase();
    $('api-key').placeholder = changedBase ? '填写该接口的密钥' : '留空沿用现有密钥';
    $('api-key-help').textContent = (changedBase ? '更换接口后请填写该接口的密钥。' : (state.aiSettings?.key_configured ? '已有本机密钥。' : '尚未配置密钥。')) + '新密钥仅在点击保存后写入本机 config/ai.json；' + (changedBase ? '密钥不会回填到页面或进入导出。' : '留空沿用已有配置，不会回填到页面或进入导出。');
  }
  function modelConnectionChanged(event) {
    const oldSelected = $('api-model').value;
    const effective = selectedApiModel();
    cancelModelLookup(); modelState.ids = []; modelState.attempted = false; modelState.loaded = false;
    if (event.target.id === 'api-base-url') {
      const draftBase = normalizedApiBase($('api-base-url').value);
      if (draftBase !== modelState.draftBase) $('api-key').value = '';
      modelState.draftBase = draftBase;
      $('api-model-manual').value = '';
      renderApiModels(sameSavedApiBase() ? string(state.aiSettings?.model) : '');
    } else {
      if (oldSelected && oldSelected !== '__manual__' && effective !== string(state.aiSettings?.model)) $('api-model-manual').value = effective;
      renderApiModels(oldSelected);
    }
    settingsMessage('');
    updateApiKeyHelp();
    const changedBaseWithoutKey = !sameSavedApiBase() && !$('api-key').value.trim();
    modelListStatus(changedBaseWithoutKey ? '接口已变更，请输入该接口的 API key。也可手动填写模型。' : '连接信息已修改，稍后重新获取模型…', changedBaseWithoutKey ? 'error' : 'pending');
    modelState.timer = setTimeout(() => loadApiModels(), 550);
  }
  function applyAiSettings(settings) {
    cancelModelLookup(); modelState.ids = []; modelState.attempted = false; modelState.loaded = false;
    state.aiSettings = settings;
    state.aiApiAvailable = !!settings.available;
    state.aiApiModel = string(settings.model);
    $('api-base-url').value = string(settings.base_url);
    modelState.draftBase = normalizedApiBase(settings.base_url);
    $('api-model-manual').value = '';
    renderApiModels(string(settings.model));
    $('api-format').value = settings.api_format === 'responses' ? 'responses' : 'chat_completions';
    $('api-key').value = '';
    $('api-key').placeholder = '留空沿用现有密钥';
    $('api-config-status').textContent = settings.available ? '已配置' : '待配置';
    updateApiKeyHelp();
    modelListStatus('展开设置后自动获取模型列表；也可手动填写。');
    renderAiHelp();
    if ($('ai-settings').open) loadApiModels(true);
  }
  async function loadAiSettings() { applyAiSettings(await api('/api/settings/ai')); }
  function settingsMessage(message, kind = '') {
    $('api-settings-message').textContent = message;
    $('api-settings-message').className = `settings-message ${kind}`;
    $('api-settings-message').hidden = !message;
  }
  function settingsControlsBusy(busy) {
    state.settingsBusy = busy;
    $('save-api-settings').disabled = busy;
    $('test-api-settings').disabled = busy;
    $('refresh-api-models').disabled = busy || modelState.loading;
  }
  async function saveAiSettings() {
    if (state.settingsBusy) return;
    const config = {base_url: $('api-base-url').value.trim(), model: selectedApiModel(), api_format: $('api-format').value};
    try {
      const url = new URL(config.base_url);
      if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw new Error();
    } catch (_) { settingsMessage('请填写完整的 http 或 https 接口地址。', 'error'); $('api-base-url').focus(); return; }
    if (!config.model) { settingsMessage('请选择模型，或手动填写模型名称。', 'error'); ($('api-model').value === '__manual__' ? $('api-model-manual') : $('api-model')).focus(); return; }
    const key = $('api-key').value.trim();
    if (key) config.api_key = key;
    cancelModelLookup();
    settingsControlsBusy(true);
    settingsMessage('正在保存本机配置…', 'pending');
    try {
      applyAiSettings(await api('/api/settings/ai', {method: 'POST', body: JSON.stringify(config)}));
      settingsMessage('配置已保存。可点击「测试连接」检查接口。');
      try { await loadStatus(); } catch (_) { /* Saved configuration remains valid even when status refresh fails. */ }
    } catch (error) { settingsMessage(`保存失败：${error.message}`, 'error'); }
    finally { settingsControlsBusy(false); }
  }
  async function testAiSettings() {
    if (state.settingsBusy) return;
    if (!state.aiSettings?.available) { settingsMessage('请先保存接口、模型和密钥配置。', 'error'); return; }
    const unsaved = $('api-key').value.trim() || $('api-base-url').value.trim() !== string(state.aiSettings.base_url) || selectedApiModel() !== string(state.aiSettings.model) || $('api-format').value !== string(state.aiSettings.api_format || 'chat_completions');
    if (unsaved) { settingsMessage('配置尚未保存，请先点击「保存配置」，再测试连接。', 'error'); return; }
    settingsControlsBusy(true);
    settingsMessage('正在向已保存的接口发送少量文本…', 'pending');
    try {
      const result = await api('/api/settings/ai/test', {method: 'POST', body: '{}'});
      settingsMessage(string(result.message) || (result.ok ? '接口连接成功。' : '接口连接未成功。'), result.ok ? '' : 'error');
    } catch (error) { settingsMessage(`连接测试失败：${error.message}`, 'error'); }
    finally { settingsControlsBusy(false); }
  }
  async function updateItem(id, changes, button) {
    const jobId = state.selectedId;
    const view = state.view;
    const collectionId = state.collectionId;
    const nativeEagle = eagleView();
    const libraryKey = state.collectionData?.library_key;
    if (nativeEagle && 'category' in changes) return;
    if (!nativeEagle && !jobId) return;
    const storage = view === 'collection' ? state.collectionData?.items : state.selectedJob?.items;
    const index = Array.isArray(storage) ? storage.findIndex(item => string(item.id) === string(id)) : -1;
    const previous = index !== -1 ? {...storage[index]} : null;
    if (index !== -1 && 'starred' in changes) {
      // Optimistic star update with immediate rollback on error.
      storage[index] = {...storage[index], starred: !!changes.starred};
      if (nativeEagle) renderCollectionView(); else renderJob();
    }
    if (button) button.disabled = true;
    try {
      const endpoint = nativeEagle ? `/api/eagle/items/${encodeURIComponent(id)}` : jobUrl(jobId, `/items/${encodeURIComponent(id)}`);
      const body = nativeEagle ? {...changes, library_key: libraryKey || state.libraryKey} : changes;
      const updated = await api(endpoint, {method: 'PATCH', body: JSON.stringify(body)});
      if (view !== state.view || (view === 'collection' ? collectionId !== state.collectionId || libraryKey !== state.collectionData?.library_key : jobId !== state.selectedId)) return;
      if (index !== -1) { storage[index] = {...storage[index], ...(updated.item || updated)}; }
      if (nativeEagle) renderCollectionView(); else renderJob();
      if ('category' in changes) toast('分类已保存');
    } catch (error) {
      if (previous && index !== -1) {
        storage[index] = previous;
        if (nativeEagle) renderCollectionView(); else renderJob();
      }
      toast(`保存失败：${error.message}`);
    }
    finally { if (button) button.disabled = false; }
  }
  function selectedItem() { return items().find(item => string(item.id) === state.selectedItemId); }
  function formatAspectRatio(w, h) {
    if (!(w > 0 && h > 0)) return '';
    const gcd = (a, b) => (b === 0 ? a : gcd(b, a % b));
    const rw0 = Math.round(w);
    const rh0 = Math.round(h);
    const d = gcd(rw0, rh0);
    const rw = Math.round(rw0 / d);
    const rh = Math.round(rh0 / d);
    return (rw <= 24 && rh <= 24) ? `${rw}:${rh}` : (w / h).toFixed(2);
  }
  function syncDetailZoomUI() {
    const wrap = $('detail-image-wrap');
    const btn = $('detail-zoom-toggle');
    if (wrap) wrap.classList.toggle('is-zoom-1x1', Boolean(detailState.zoom1x1));
    if (btn) {
      btn.setAttribute('aria-pressed', detailState.zoom1x1 ? 'true' : 'false');
      btn.textContent = detailState.zoom1x1 ? '适应窗口' : '1:1 原图';
    }
  }
  function toggleDetailZoom() {
    detailState.zoom1x1 = !detailState.zoom1x1;
    syncDetailZoomUI();
  }
  function detailCurrentEntry() {
    if (detailState.source.startsWith('visual-')) {
      const kind = detailState.source === 'visual-local' ? 'local' : 'external';
      const item = detailState.items[detailState.index];
      if (!item) return null;
      const sourceArr = kind === 'local' ? visualItems('local') : visualItems('external');
      const rawIndex = sourceArr.indexOf(item);
      const key = visualResultKey(item, rawIndex >= 0 ? rawIndex : detailState.index, kind);
      return {item, kind, key, isVisual: kind};
    }
    const targetId = string(detailState.items[detailState.index]?.id || state.selectedItemId);
    const fresh = items().find(candidate => string(candidate.id) === targetId) || detailState.items[detailState.index] || selectedItem();
    return fresh ? {item: fresh, kind: '', key: '', isVisual: ''} : null;
  }
  function renderDetailTelemetry(item, isVisual = '', precisionReview = false) {
    const strip = $('detail-telemetry');
    if (!strip || !item) return;
    const pills = [];
    const imgEl = $('detail-image');
    const w = Number(item.width) || (imgEl?.complete && Number(imgEl.naturalWidth)) || 0;
    const h = Number(item.height) || (imgEl?.complete && Number(imgEl.naturalHeight)) || 0;
    if (w > 0 && h > 0) {
      pills.push(node('span', 'detail-telemetry-pill', `${w} × ${h}`));
      const ratio = formatAspectRatio(w, h);
      if (ratio) pills.push(node('span', 'detail-telemetry-pill', `比例 ${ratio}`));
    }
    const srcLabel = sourceLabels[item.source || item.platform] || string(item.platform || item.source || (isVisual === 'local' ? 'Eagle 本地' : ''));
    if (srcLabel) pills.push(node('span', 'detail-telemetry-pill', srcLabel));
    if (isVisual) {
      const rawScore = isVisual === 'external' ? (item.precision_review?.score ?? item.score) : (item.similarity_score ?? item.score);
      const score = Number(rawScore);
      if (rawScore != null && Number.isFinite(score)) {
        pills.push(node('span', 'detail-telemetry-pill is-accent', isVisual === 'external' && item.precision_review ? `匹配分 ${score.toFixed(0)}` : `相关度 ${score > 1 ? score.toFixed(0) : (score * 100).toFixed(0)}%`));
      }
    } else {
      const reviewScore = precisionReview ? item.precision_review?.score : item.score;
      if (Number.isFinite(Number(reviewScore)) && reviewScore != null) {
        pills.push(node('span', 'detail-telemetry-pill is-accent', `${precisionReview ? '匹配分' : '相关度'} ${Number(reviewScore).toFixed(1)}`));
      }
    }
    if (item.category) pills.push(node('span', 'detail-telemetry-pill', string(item.category)));
    strip.hidden = !pills.length;
    strip.replaceChildren(...pills);
  }
  function renderDetail() {
    const entry = detailCurrentEntry();
    if (!entry) { $('detail-dialog').close(); return; }
    const {item, kind, key, isVisual} = entry;
    const url = isVisual ? (safeUrl(item.local_url, true) || safeUrl(item.image_url) || visualImageUrl(item)) : imageUrl(item);
    const imgEl = $('detail-image');
    if (url) imgEl.src = url;
    else imgEl.removeAttribute('src');
    imgEl.alt = string(item.title || item.name || '参考图');
    syncDetailZoomUI();
    const total = detailState.items.length;
    const pos = detailState.index >= 0 ? detailState.index : 0;
    if ($('detail-counter')) $('detail-counter').textContent = total > 0 ? `${pos + 1} / ${total}` : '';
    if ($('detail-prev')) $('detail-prev').disabled = total <= 1 || pos <= 0;
    if ($('detail-next')) $('detail-next').disabled = total <= 1 || pos >= total - 1;
    $('detail-source').textContent = sourceLabels[item.source || item.platform] || string(item.platform || item.source || (isVisual === 'local' ? 'Eagle 本地' : ''));
    $('detail-title').textContent = string(item.title || item.name) || '无标题参考';
    $('detail-tags').replaceChildren(...list(item.tags).map(tag => node('span', '', tag)));
    const collectionView = eagleView() || isVisual === 'local';
    const precisionReview = isVisual === 'external' ? Boolean(item.precision_review || item.selection_status) : jobPrecisionEnabled();
    renderDetailTelemetry(item, isVisual, precisionReview);
    $('detail-selection').hidden = !precisionReview;
    $('detail-selection').replaceChildren();
    $('detail-reason-title').textContent = precisionReview ? '候选图分析' : '为什么值得参考';
    if (precisionReview) {
      const status = reviewStatus(item, isVisual === 'external' ? (canImportVisualResult(item) ? 'accepted' : 'pending') : 'pending');
      $('detail-selection').append(node('span', `visual-review-badge ${status}`, selectionLabel(status)), node('p', 'visual-review-reason', selectionReason(item)));
      const violations = list(item.precision_review?.violations).map(string).filter(Boolean);
      if (violations.length) $('detail-selection').append(node('p', 'visual-review-violations', `不满足：${violations.join('；')}`));
      $('detail-selection').append(node('p', 'field-help', status === 'accepted' ? '这张图片可随匹配结果导入 Eagle。' : '这张图片保留供复查，不会随匹配结果导入 Eagle。'));
    }
    const noAnalysis = !collectionView && !isVisual && (state.selectedJob?.ai_mode === 'none' || ['none', 'skipped'].includes(item.analysis_status));
    const matchReasons = Array.isArray(item.match_reasons) ? item.match_reasons.join('、') : string(item.match_reasons);
    $('detail-reason').textContent = string(item.reason || matchReasons) || (collectionView ? '这张素材保存在 Eagle 中，尚未记录参考理由。' : (isVisual ? '外部视觉检索候选结果，可点击「喜欢」确认后导入 Eagle。' : (noAnalysis ? '本次仅搜集图片，未进行 AI 分析。可以查看原始来源并手动分类。' : (activeJob() ? '正在整理这张参考的内容。' : '这张图片尚未完成 AI 分析，可以查看原始来源并手动分类。'))));
    $('detail-category-field').hidden = collectionView || Boolean(isVisual);
    $('detail-job-edit-note').hidden = collectionView || Boolean(isVisual);
    $('detail-collection-category').hidden = !collectionView || Boolean(isVisual);
    $('detail-collection-category').textContent = item.category ? `分类：${string(item.category)}` : '可在 Eagle 中调整素材归类';
    if (!isVisual && document.activeElement !== $('detail-category')) $('detail-category').value = string(item.category);
    $('detail-palette').replaceChildren();
    const colors = list(item.palette).filter(color => /^#[0-9a-f]{6}$/i.test(string(color)) || /^#[0-9a-f]{3}$/i.test(string(color)));
    if (colors.length) {
      $('detail-palette').append(node('small', '', '画面配色'));
      colors.slice(0, 8).forEach(color => { const swatch = node('span'); swatch.style.backgroundColor = color; swatch.title = color; swatch.setAttribute('aria-label', color); $('detail-palette').append(swatch); });
    }
    const meta = [];
    if (item.width && item.height) meta.push(`${item.width} × ${item.height} px`);
    if (item.author) meta.push(`作者：${string(item.author)}`);
    if (!isVisual) {
      const reviewScore = precisionReview ? item.precision_review?.score : item.score;
      if (Number.isFinite(Number(reviewScore)) && reviewScore != null) meta.push(`${precisionReview ? '匹配分' : '相关度'} ${Number(reviewScore).toFixed(1)}`);
      if (item.analysis_status === 'failed') meta.push('AI 分析未完成');
      if (noAnalysis) meta.push('仅搜集，未进行 AI 分类');
      if (editingBusy()) meta.push('任务完成后可收藏与编辑分类');
    }
    $('detail-meta').textContent = meta.join(' · ');
    const starred = isVisual ? (visualSearchState.favoriteOverrides.has(key) ? visualSearchState.favoriteOverrides.get(key) : !!item.starred) : !!item.starred;
    const starDisabled = isVisual
      ? (visualSearchState.favoritePending.has(key) || !item.id || (kind !== 'local' && (visualSearchState.loading || !!visualSearchState.feedbackPending.size)))
      : editingBusy();
    $('detail-star').textContent = collectionView ? (starred ? '★ Eagle 已收藏' : '☆ 收藏到 Eagle') : (starred ? '★ 本次已收藏' : '☆ 收藏到本次记录');
    $('detail-star').setAttribute('aria-pressed', starred ? 'true' : 'false');
    $('detail-star').disabled = starDisabled;
    $('detail-star').title = starDisabled && !isVisual ? '任务完成后可收藏' : '';
    $('detail-category').disabled = editingBusy() || Boolean(isVisual);
    $('save-category').disabled = editingBusy() || collectionView || Boolean(isVisual);
    $('save-category').title = editingBusy() ? '任务完成后可修改分类' : '';
    const original = safeUrl(item.source_url || item.original_url || item.url);
    $('detail-original').hidden = !original;
    if (original) $('detail-original').href = original; else $('detail-original').removeAttribute('href');
    $('detail-download').hidden = !url;
    if (url) { $('detail-download').href = url; $('detail-download').download = string(item.id) || 'reference'; } else $('detail-download').removeAttribute('href');
  }
  function stepDetail(delta) {
    if (!detailState.items.length) return;
    const next = Math.max(0, Math.min(detailState.items.length - 1, detailState.index + delta));
    if (next === detailState.index) return;
    detailState.index = next;
    detailState.zoom1x1 = false;
    if (!detailState.source.startsWith('visual-')) state.selectedItemId = string(detailState.items[next]?.id);
    if ($('detail-image-wrap')) $('detail-image-wrap').scrollTop = 0;
    renderDetail();
  }
  function openDetail(id) {
    const visible = filteredItems();
    const listRef = visible.some(item => string(item.id) === string(id)) ? visible : items();
    detailState.source = eagleView() ? 'collection' : 'job';
    detailState.items = listRef;
    detailState.index = Math.max(0, listRef.findIndex(item => string(item.id) === string(id)));
    detailState.zoom1x1 = false;
    state.selectedItemId = string(id);
    renderDetail();
    $('detail-dialog').showModal();
  }
  function openVisualDetail(item, index, kind) {
    const itemList = kind === 'local' ? visualItems('local') : visualReviewItems(visualSearchState.reviewFilter);
    const idx = itemList.indexOf(item);
    detailState.source = kind === 'local' ? 'visual-local' : 'visual-external';
    detailState.items = itemList.length ? itemList : [item];
    detailState.index = idx >= 0 ? idx : Math.max(0, Math.min(itemList.length - 1, index));
    detailState.zoom1x1 = false;
    renderDetail();
    $('detail-dialog').showModal();
  }

  async function runCollectionSearch(event) {
    event?.preventDefault();
    if (!collectionSearch()) { await runVisualSearch(); return; }
    if (state.loading || visualSearchState.loading || visualSearchState.uploading || visualSearchState.feedbackPending.size) return;
    syncLinkedSources();
    const target = $('eagle-target-select').value;
    const body = {brief: sourceDraft().text, keywords: splitKeywords($('keywords').value), sources: selectedSources(), limit: Number($('limit').value), batch_count: batchCountInput(true), ai_mode: $('ai-mode').value, precision: precisionInput(), ...sourceInput(), pinterest_cookies: $('pinterest-cookies').value.trim(), eagle_import: $('eagle-import').checked, eagle_folder_name: target === '__new__' ? $('eagle-folder-name').value.trim() : '', eagle_folder_id: target === '__new__' ? '' : target, eagle_subfolder_id: target === '__new__' ? '' : $('eagle-subfolder-select').value, eagle_library_key: state.libraryKey};
    if (!body.brief && body.source_urls.length) body.brief = '指定来源参考';
    visualSearchState.error = '';
    $('form-error').hidden = true;
    if (body.batch_count == null) { formError('搜索批次数需要 1–10 的整数。', 'batch-count'); return; }
    if ((!body.source_urls.length && body.brief.length < 2) || (body.brief && body.brief.length < 2) || body.brief.length > 5000) { formError('设计需求需要 2–5,000 字，也可以只指定来源链接。', 'brief'); return; }
    if (!body.sources.length) { $('form-error').textContent = '请至少选择一个搜集来源。'; $('form-error').hidden = false; return; }
    if (body.keywords.length > 12) { $('form-error').textContent = '每次最多补充 12 个搜索词。'; $('form-error').hidden = false; return; }
    if (body.source_urls.length > 10) { formError('每次最多指定 10 个作者、作品或画板链接。', 'source-urls'); return; }
    if (body.ai_mode === 'none' && !body.keywords.length && !body.source_urls.length && !body.sources.some(source => ['behance', 'x', 'pixiv'].includes(source))) { formError('仅搜集模式请填写补充搜索词，或指定来源链接。Behance、X 和 Pixiv 也可直接按上方需求搜图。', 'keywords'); return; }
    if (body.ai_mode === 'api' && !state.aiApiAvailable) { $('form-error').textContent = '请先配置模型 API，再开始搜集。'; $('form-error').hidden = false; $('ai-settings').open = true; $('api-base-url').focus(); return; }
    if (body.eagle_import && target === '__new__' && !body.eagle_folder_name) { formError('请为新项目合集填写一个名称。', 'eagle-folder-name'); return; }
    state.loading = true; renderSearchForm();
    try {
      const job = await api('/api/jobs', {method: 'POST', body: JSON.stringify(body)});
      resetFilters();
      setJob(job, true);
      $('connection-error').hidden = true;
      rememberTarget();
      toast('搜集任务已开始，图片会陆续出现在搜集记录里');
      if (window.matchMedia('(max-width: 720px)').matches) $('library-title').scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (error) { visualSearchState.error = error.message; }
    finally { state.loading = false; renderSearchForm(); }
  }
  $('collect-form').addEventListener('submit', runCollectionSearch);
  function resetFilters() {
    $('library-search').value = '';
    $('source-filter').value = '';
    $('category-filter').value = '';
    $('tag-filter').value = '';
    state.favorites = false;
    $('favorites-button').setAttribute('aria-pressed', 'false');
    renderGallery();
  }
  $('job-select').addEventListener('change', async () => { clearTimeout(state.pollTimer); state.view = 'job'; state.selectedId = $('job-select').value; state.selectedItemId = ''; $('detail-dialog').close(); await refreshSelected(); });
  $('refresh-button').addEventListener('click', async () => { $('refresh-button').disabled = true; try { await Promise.all([loadJobs(), loadStatus(), loadCollections(), loadWorkbenchSummary()]); if (state.view === 'daily') await loadDaily(); if (state.view === 'collection' && state.collectionId) await openCollection(state.collectionId); } catch (error) { toast(error.message); } finally { $('refresh-button').disabled = false; } });
  $('view-visual').addEventListener('click', showVisualSearch);
  document.querySelectorAll('input[name="visual-mode"]').forEach(input => input.addEventListener('change', syncVisualMode));
  $('visual-image-input').addEventListener('change', event => { addReferenceFiles([...event.target.files], visualSearchState.replaceImageKey); $('visual-image-input').value = ''; });
  $('visual-clear-button').addEventListener('click', () => clearVisualSearch());
  $('visual-stop-button').addEventListener('click', cancelVisualSearch);
  ['limit', 'batch-count'].forEach(id => $(id).addEventListener('input', renderBatchControls));
  document.querySelectorAll('.visual-target-options input, input[name="sources"]').forEach(input => input.addEventListener('change', rememberVisualScope));
  $('sources-direct-only')?.addEventListener('click', () => {
    const direct = new Set(['pinterest', 'artstation', 'x']);
    document.querySelectorAll('input[name="sources"]').forEach(input => {
      input.checked = direct.has(input.value) && !input.disabled;
    });
    if ($('more-sources-options')) $('more-sources-options').open = false;
    rememberVisualScope();
    renderSourceLinkHelp();
    toast('已切换为常用直连平台');
  });
  $('visual-external-retry').addEventListener('click', retryVisualExternal);
  $('idea-toggle').addEventListener('click', () => toggleIdeaOptimizer());
  $('idea-close').addEventListener('click', () => toggleIdeaOptimizer(false));
  $('idea-mode').addEventListener('change', () => { ideaState.modeChosen = true; renderSearchForm(); renderIdeaOptimizer(); });
  $('idea-optimize').addEventListener('click', runIdeaOptimization);
  $('idea-cancel').addEventListener('click', cancelIdeaOptimization);
  $('idea-apply').addEventListener('click', applyIdeaPlan);
  $('idea-panel').addEventListener('keydown', event => { if (event.key === 'Enter' && event.target.matches('input, select')) event.preventDefault(); });
  document.querySelectorAll('#idea-preview textarea, #idea-preview input').forEach(input => input.addEventListener('input', () => { ideaState.applied = false; ideaState.error = ''; renderIdeaOptimizer(); }));
  $('collect-form').addEventListener('input', event => { if (ideaState.open && !event.target.closest('#idea-panel')) renderIdeaOptimizer(); });
  $('collect-form').addEventListener('change', event => { if (ideaState.open && !event.target.closest('#idea-panel')) renderIdeaOptimizer(); });
  document.querySelectorAll('[data-review-filter]').forEach(button => button.addEventListener('click', () => { visualSearchState.reviewFilter = button.dataset.reviewFilter; renderVisualResults(); }));
  $('precision-enabled').addEventListener('change', renderPrecisionForm);
  document.querySelectorAll('input[name="precision-focus"]').forEach(input => input.addEventListener('change', () => { if (!document.querySelector('input[name="precision-focus"]:checked')) { input.checked = true; toast('至少保留一个重点参考维度。'); } }));
  $('source-urls').addEventListener('input', syncLinkedSources);
  $('brief').addEventListener('input', syncLinkedSources);
  $('discover-following').addEventListener('change', renderSourceLinkHelp);
  $('visual-crop-toggle').addEventListener('change', () => { const reference = activeReference(); if (!reference) return; reference.cropEnabled = $('visual-crop-toggle').checked; renderReferenceImages(); });
  $('visual-crop-editor').addEventListener('pointerdown', event => { event.preventDefault(); $('visual-crop-editor').setPointerCapture?.(event.pointerId); visualSearchState.crop = null; setVisualCropFromPointer(event); });
  $('visual-crop-editor').addEventListener('pointermove', event => { if (visualSearchState.crop?.dragging) setVisualCropFromPointer(event); });
  $('visual-crop-editor').addEventListener('pointerup', finishVisualCrop);
  $('visual-crop-editor').addEventListener('pointercancel', finishVisualCrop);
  $('visual-crop-reset').addEventListener('click', () => { const reference = activeReference(); if (reference) reference.crop = null; visualSearchState.crop = null; paintReferenceCrop(); $('visual-crop-reset').hidden = true; });
  $('visual-crop-image').addEventListener('load', paintReferenceCrop);
  $('visual-import-button').addEventListener('click', importVisualResults);
  document.addEventListener('paste', event => { if (visualSearchState.mode === 'text' || $('detail-dialog').open || $('collection-dialog').open) return; const files = [...(event.clipboardData?.items || [])].filter(item => item.type.startsWith('image/')).map(item => item.getAsFile()).filter(Boolean); if (files.length) { event.preventDefault(); addReferenceFiles(files); } });
  async function cancelSelectedJob() {
    const id = state.selectedId;
    if (!id || !activeJob() || state.selectedJob?.status === 'syncing' || state.jobCancelPending) return;
    state.cancelJobId = id; state.jobCancelPending = true; renderProgress();
    try {
      const job = await api(jobUrl(id, '/cancel'), {method: 'POST', body: '{}'});
      if (id !== state.selectedId) return;
      setJob(job);
      if (job.status === 'cancelled') toast('已停止搜集，已保存的图片会保留');
    } catch (error) { if (id === state.selectedId) { toast(`停止未确认：${error.message}`); schedulePoll(); } }
    finally { if (state.cancelJobId === id) { state.jobCancelPending = false; if (id === state.selectedId) renderProgress(); } }
  }
  $('cancel-button').addEventListener('click', cancelSelectedJob);
  ['source-filter', 'category-filter', 'tag-filter'].forEach(id => $(id).addEventListener('change', renderGallery));
  $('library-search').addEventListener('input', renderGallery);
  $('favorites-button').addEventListener('click', () => { state.favorites = !state.favorites; $('favorites-button').setAttribute('aria-pressed', state.favorites ? 'true' : 'false'); renderGallery(); });
  $('reset-filters').addEventListener('click', resetFilters);
  function renderAiHelp() {
    const mode = $('ai-mode').value;
    const available = mode === 'api' ? state.aiApiAvailable : state.aiAvailable;
    const detail = mode === 'api' ? state.aiApiDetail : state.aiDetail;
    $('ai-badge').textContent = mode === 'none' ? '模型已关闭' : (mode === 'api' ? (available ? 'API 已配置' : 'API 待配置') : (available ? 'Codex 已连接' : 'Codex 未连接'));
    $('ai-badge').className = `ai-badge ${mode === 'none' || available ? 'ready' : 'unavailable'}`;
    $('ai-badge').title = detail;
    $('ai-help').textContent = collectionSearch() ? (mode === 'none' ? '按搜索词或来源链接搜集，未做风格复核；分类与参考理由可稍后手动整理。' : (mode === 'api' ? (available ? `使用 ${state.aiApiModel || '已配置模型'} 理解需求并分析图片。` : (detail || '请先配置模型 API。')) : (available ? '使用本机 Codex 根据需求与图片整理分类。' : (detail || 'Codex 暂不可用。')))) : (mode === 'none' ? '外部直接按描述、搜索词或来源链接搜集，未做风格复核。本地 Eagle 不使用模型。' : (mode === 'api' ? '模型 API 会理解参考图与描述；开启精准筛选后，也会逐张复核候选图片。本地 Eagle 不使用模型。' : '本机 Codex 会理解参考图与描述；开启精准筛选后，也会逐张复核候选图片。本地 Eagle 不使用模型。'));
    renderPrecisionForm();
    if (ideaState.open) {
      if (!ideaState.modeChosen && !ideaState.loading && !ideaState.cancelling) $('idea-mode').value = ideaDefaultMode();
      $('ai-settings').hidden = !(collectionSearch() || $('visual-target-external').checked || $('idea-mode').value === 'api');
      renderIdeaOptimizer();
    }
  }
  function renderEagleHelp() {
    $('eagle-target-fields').hidden = false;
    const organize = collectionSearch(); const selectedSubfolder = $('eagle-subfolder-select').value;
    $('eagle-help').textContent = organize ? (!$('eagle-import').checked ? '自动导入已关闭；搜集完成后仍可手动导入这个目标。' : (!state.eagleAvailable ? 'Eagle 未连接；图片仍会保存在本机，入库状态会显示在任务中。' : (selectedSubfolder ? '整批参考会追加到选定子合集。' : '参考会按 AI 分类整理到项目的子合集。'))) : '在右侧勾选精选图片后导入这个目标；Eagle 本地结果无需重复导入。';
    $('eagle-subfolder-select').options[0].textContent = organize ? '不指定，按 AI 分类整理' : '不指定，存入项目合集';
  }
  $('save-api-settings').addEventListener('click', saveAiSettings);
  $('test-api-settings').addEventListener('click', testAiSettings);
  $('refresh-api-models').addEventListener('click', () => loadApiModels());
  $('api-model').addEventListener('change', () => { renderManualModel(); settingsMessage(''); });
  $('api-model-manual').addEventListener('input', () => settingsMessage(''));
  $('api-format').addEventListener('change', () => settingsMessage(''));
  ['api-base-url', 'api-key'].forEach(id => $(id).addEventListener('input', modelConnectionChanged));
  $('ai-settings').addEventListener('toggle', () => { if ($('ai-settings').open && state.aiSettings && !modelState.attempted) loadApiModels(); });
  $('ai-settings').addEventListener('keydown', event => { if (event.key === 'Enter' && event.target.matches('input')) event.preventDefault(); });
  $('eagle-import').addEventListener('change', renderEagleHelp);
  Object.keys(sourceLinkLabels).forEach(source => {
    const input = document.querySelector(`input[name="sources"][value="${source}"]`);
    input.addEventListener('change', renderSourceLinkHelp);
  });
  renderSourceLinkHelp();
  restoreVisualScope();
  syncVisualMode();
  window.addEventListener('pageshow', renderSourceLinkHelp);
  $('eagle-target-select').addEventListener('change', () => { renderSubfolderOptions(); rememberTarget(); });
  $('eagle-subfolder-select').addEventListener('change', () => { renderEagleHelp(); rememberTarget(); });
  $('view-target-collection').addEventListener('click', () => { const id = $('eagle-target-select').value; if (id && id !== '__new__') openCollection(id, true); });
  $('view-collections').addEventListener('click', showCollectionsHome);
  $('view-jobs').addEventListener('click', showJobs);
  $('collection-new-button').addEventListener('click', () => openCollectionDialog());
  $('collection-edit-button').addEventListener('click', () => openCollectionDialog(true));
  $('close-collection-dialog').addEventListener('click', () => $('collection-dialog').close());
  $('cancel-collection-dialog').addEventListener('click', () => $('collection-dialog').close());
  $('collection-dialog').addEventListener('cancel', event => { if ($('save-collection-button').disabled) event.preventDefault(); });
  $('eagle-open-collection').addEventListener('click', () => { const id = state.selectedJob?.eagle?.folder_id; if (id) { loadCollections().then(() => openCollection(string(id), true)).catch(error => toast(error.message)); } });
  async function importJobToEagle(selectedItems = null) {
    if (!state.selectedId || !items().length || activeJob() || activeEagle() || state.eagleBusy) return;
    if (selectedItems && !selectedItems.length) return;
    const id = state.selectedId;
    const folderName = $('manual-eagle-folder').value.trim();
    const body = folderName ? {folder_name: folderName} : {};
    if (selectedItems) {
      body.result_ids = selectedItems.map(item => string(item.id));
      body.confirm_selection = true;
      if (state.libraryKey) body.library_key = state.libraryKey;
    }
    state.eagleBusy = true;
    renderJob();
    try {
      const result = await api(jobUrl(id, selectedItems ? '/eagle/selection' : '/eagle'), {method: 'POST', body: JSON.stringify(body)});
      if (state.selectedId === id) { state.selectedJob.eagle = result; renderJob(); schedulePoll(); }
      toast(string(result.message) || 'Eagle 导入任务已提交');
    } catch (error) { toast(`导入未完成：${error.message}`); }
    finally { state.eagleBusy = false; renderJob(); }
  }
  $('import-eagle-button').addEventListener('click', () => importJobToEagle());
  $('ai-mode').addEventListener('change', renderAiHelp);
  $('collection-organize').addEventListener('change', () => { visualSearchState.error = ''; renderSearchForm(); });
  $('export-button').addEventListener('click', () => importJobToEagle(filteredItems()));
  $('close-detail').addEventListener('click', () => $('detail-dialog').close());
  $('detail-dialog').addEventListener('click', event => { if (event.target === $('detail-dialog')) $('detail-dialog').close(); });
  $('detail-dialog').addEventListener('close', () => {
    detailState.zoom1x1 = false;
    syncDetailZoomUI();
  });
  $('detail-prev')?.addEventListener('click', () => stepDetail(-1));
  $('detail-next')?.addEventListener('click', () => stepDetail(1));
  $('detail-zoom-toggle')?.addEventListener('click', toggleDetailZoom);
  $('detail-image')?.addEventListener('dblclick', toggleDetailZoom);
  $('detail-image')?.addEventListener('load', () => {
    if (!$('detail-dialog')?.open) return;
    const entry = detailCurrentEntry();
    if (!entry) return;
    const precisionReview = entry.isVisual === 'external' ? Boolean(entry.item.precision_review || entry.item.selection_status) : jobPrecisionEnabled();
    renderDetailTelemetry(entry.item, entry.isVisual, precisionReview);
  });
  $('detail-star').addEventListener('click', () => {
    const entry = detailCurrentEntry();
    if (!entry) return;
    if (entry.isVisual) { starVisualResult(entry.item, entry.key, entry.kind, $('detail-star')); return; }
    updateItem(entry.item.id, {starred: !entry.item.starred}, $('detail-star'));
  });
  $('save-category').addEventListener('click', () => {
    if (detailState.source.startsWith('visual-')) return;
    const item = selectedItem();
    const category = $('detail-category').value.trim();
    if (item && category) updateItem(item.id, {category}, $('save-category'));
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && jobNeedsPolling()) refreshSelected(); });

  function renderRecommendedQueries(queriesInput = state.recommendedQueries) {
    const items = list(queriesInput).filter(entry => entry && typeof entry.query === 'string' && entry.query.trim());
    const dailyBox = $('daily-collect-recommended-queries');
    if (dailyBox) {
      if (!items.length) {
        dailyBox.hidden = true;
        dailyBox.replaceChildren();
      } else {
        dailyBox.hidden = false;
        const label = node('span', 'daily-presets-label', '推荐词：');
        const chips = items.slice(0, 6).map(entry => {
          const btn = node('button', 'daily-chip daily-rec-chip', entry.query);
          btn.type = 'button';
          btn.title = `${string(entry.label || '智能推荐')}${entry.platform ? ` · ${entry.platform}` : ''}（点击填入）`;
          btn.addEventListener('click', () => {
            if ($('daily-collect-query')) {
              $('daily-collect-query').value = string(entry.query);
              $('daily-collect-query').focus();
            }
            dailyBox.querySelectorAll('.daily-rec-chip').forEach(el => el.classList.toggle('active', el === btn));
          });
          return btn;
        });
        dailyBox.replaceChildren(label, ...chips);
      }
    }
    const visualBox = $('visual-recommended-queries');
    if (visualBox) {
      if (!items.length) {
        visualBox.hidden = true;
        visualBox.replaceChildren();
      } else {
        visualBox.hidden = false;
        const head = node('span', 'visual-rec-label', '进化推荐搜词：');
        const chips = items.slice(0, 6).map(entry => {
          const btn = node('button', 'visual-rec-chip', entry.query);
          btn.type = 'button';
          btn.title = `${string(entry.label || '推荐')}（点击填入左侧搜索框）`;
          btn.addEventListener('click', () => {
            if ($('brief')) {
              $('brief').value = string(entry.query);
              syncLinkedSources();
              $('brief').focus();
            }
          });
          return btn;
        });
        visualBox.replaceChildren(head, ...chips);
      }
    }
  }
  function renderDailyPlatformHints(statuses) {
    const box = $('daily-collect-hints');
    if (!box) return;
    const rows = list(statuses).filter(row => row && (row.status !== 'ok' || row.action_hint || row.auth_required || row.service_offline));
    if (!rows.length) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    box.hidden = false;
    const nodes = rows.map(row => {
      const platform = string(row.platform);
      const item = node('div', `daily-hint-row is-${row.status === 'warning' ? 'warning' : 'notice'}`);
      const badgeText = row.status === 'warning' ? '部分完成' : (row.status === 'skipped' ? '已跳过' : '需处理');
      const badge = node('span', 'daily-hint-badge', `${string(row.label || platform)} · ${badgeText}`);
      const msg = node('span', 'daily-hint-text', string(row.action_hint || row.note || '请检查平台连接或登录状态'));
      item.append(badge, msg);
      if (row.auth_required && ['pixiv', 'weibo'].includes(platform)) {
        const authBtn = node('button', 'button daily-hint-action', `去登录 ${string(row.label || platform)}`);
        authBtn.type = 'button';
        authBtn.addEventListener('click', () => startDailyAuth(platform, false));
        item.append(authBtn);
      }
      return item;
    });
    box.replaceChildren(...nodes);
  }
  const dailyPlatformIds = ['daily-src-artstation', 'daily-src-pinterest', 'daily-src-x', 'daily-src-pixiv', 'daily-src-weibo', 'daily-src-xhs'];
  const dailyBuiltinPresets = {
    curated: {platforms: [...dailyPlatformIds], limit: 30, label: '日更精品 · 30张'},
    quick: {platforms: [...dailyPlatformIds], limit: 12, label: '快速补图 · 12张'},
    deep: {platforms: [...dailyPlatformIds], limit: 60, label: '全平台深度 · 60张'},
  };
  function readCustomDailyPreset() {
    try {
      if (typeof localStorage === 'undefined') return null;
      const parsed = JSON.parse(localStorage.getItem('reference-desk-daily-preset') || 'null');
      if (!parsed || typeof parsed !== 'object' || !Array.isArray(parsed.platforms)) return null;
      const validPlatforms = parsed.platforms.filter(id => dailyPlatformIds.includes(id));
      const limit = Number(parsed.limit);
      if (!validPlatforms.length || !Number.isFinite(limit)) return null;
      return {platforms: validPlatforms, limit: Math.max(1, Math.min(100, Math.round(limit)))};
    } catch (_) { return null; }
  }
  function syncCustomPresetButton() {
    const btn = $('daily-preset-custom');
    if (!btn) return;
    const custom = readCustomDailyPreset();
    btn.hidden = !custom;
    if (custom) btn.textContent = `我的预设 · ${custom.limit}张`;
  }
  function persistDailyPlatforms() {
    try {
      if (typeof localStorage !== 'undefined') {
        const snapshot = {};
        dailyPlatformIds.forEach(pid => { if ($(pid)) snapshot[pid] = Boolean($(pid).checked); });
        localStorage.setItem('reference-desk-daily-platforms', JSON.stringify(snapshot));
      }
    } catch (_) {}
    renderDailyScheduleDiff();
  }
  function applyDailyPreset(presetId) {
    const preset = presetId === 'custom' ? readCustomDailyPreset() : dailyBuiltinPresets[presetId];
    if (!preset) return;
    const selectedSet = new Set(preset.platforms);
    dailyPlatformIds.forEach(id => { if ($(id)) $(id).checked = selectedSet.has(id); });
    persistDailyPlatforms();
    const val = syncDailyLimit(preset.limit);
    try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-daily-limit', string(val)); } catch (_) {}
    document.querySelectorAll('[data-daily-preset]').forEach(btn => {
      const active = btn.dataset.dailyPreset === presetId;
      btn.classList?.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    if ($('daily-status')) $('daily-status').textContent = `已应用「${preset.label || '我的预设'}」：候选额度 ${val}`;
  }
  document.querySelectorAll('[data-daily-preset]').forEach(btn => btn.addEventListener('click', () => applyDailyPreset(btn.dataset.dailyPreset)));
  $('daily-preset-save')?.addEventListener('click', () => {
    const checked = dailyPlatformIds.filter(id => Boolean($(id)?.checked));
    if (!checked.length) { toast('请先勾选至少一个平台'); return; }
    const limit = Math.max(1, Math.min(100, Math.round(Number($('daily-collect-limit')?.value) || dailyDefaultLimit())));
    try {
      if (typeof localStorage !== 'undefined') {
        localStorage.setItem('reference-desk-daily-preset', JSON.stringify({platforms: checked, limit}));
      }
      syncCustomPresetButton();
      toast('已保存为个人采集预设');
    } catch (_) { toast('无法保存本地预设'); }
  });
  syncCustomPresetButton();
  $('daily-evo-seeds-toggle')?.addEventListener('click', () => {
    state.evoSeedsExpanded = !state.evoSeedsExpanded;
    if (state.observatory) renderEvolutionObservatory(state.observatory);
  });
  $('daily-auth-xhs-refresh')?.addEventListener('click', () => {
    refreshDailyPlatforms().then(() => {
      const xhs = dailyAuthState.data?.platforms?.xiaohongshu || dailyAuthState.data?.xiaohongshu || {};
      toast(`小红书状态：${platformStateInfo(xhs.state).label}`);
    }).catch(() => toast('检测小红书服务失败'));
  });
  $('daily-src-xhs')?.addEventListener('change', () => {
    if (!$('daily-src-xhs')?.checked) return;
    const xhs = dailyAuthState.data?.platforms?.xiaohongshu || dailyAuthState.data?.xiaohongshu || {};
    const st = string(xhs.state);
    if (st === 'not_running' || xhs.online === false) toast(xhs.detail || '小红书本地服务未启动，需先启动服务');
    else if (st === 'needs_login' || (xhs.online && xhs.logged_in === false)) toast('小红书服务待登录，请先完成扫码登录');
    else if (st === 'timeout_unknown') toast('小红书服务检测超时，状态未知，可点击刷新平台状态重试');
  });

  document.querySelectorAll('[data-daily-limit]').forEach(chip => chip.addEventListener('click', () => {
    const val = syncDailyLimit(chip.dataset.dailyLimit);
    try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-daily-limit', string(val)); } catch (_) {}
  }));
  $('daily-collect-limit')?.addEventListener('change', () => {
    const val = syncDailyLimit($('daily-collect-limit').value);
    try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-daily-limit', string(val)); } catch (_) {}
  });
  $('daily-collect-query')?.addEventListener('input', () => renderDailyScheduleDiff());
  $('daily-limit-plus')?.addEventListener('click', () => {
    const val = syncDailyLimit((Number($('daily-collect-limit')?.value) || dailyDefaultLimit()) + 10);
    try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-daily-limit', string(val)); } catch (_) {}
  });
  let savedDailyLimit = dailyDefaultLimit();
  try {
    if (typeof localStorage !== 'undefined') {
      const rawLimit = Number(localStorage.getItem('reference-desk-daily-limit'));
      if (Number.isFinite(rawLimit) && rawLimit >= 1 && rawLimit <= 100) savedDailyLimit = rawLimit;
    }
  } catch (_) {}
  syncDailyLimit(savedDailyLimit);
  dailyPlatformIds.forEach(id => { if ($(id)) $(id).checked = true; });
  dailyPlatformIds.forEach(id => $(id)?.addEventListener('change', persistDailyPlatforms));
  $('search-open-settings-auth')?.addEventListener('click', () => {
    if (typeof openSettingsHub === 'function') openSettingsHub('platforms');
  });

  try {
    if (typeof localStorage !== 'undefined') {
      const savedSort = localStorage.getItem('reference-desk-collection-sort');
      if (savedSort && ['default', 'count', 'name'].includes(savedSort)) {
        state.collectionSort = savedSort;
        if ($('collection-sort')) $('collection-sort').value = savedSort;
      }
    }
  } catch (_) {}
  $('collection-quick-filter')?.addEventListener('input', () => {
    state.collectionFilter = $('collection-quick-filter').value;
    renderCollectionView();
  });
  $('collection-sort')?.addEventListener('change', () => {
    state.collectionSort = $('collection-sort').value || 'default';
    try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-collection-sort', state.collectionSort); } catch (_) {}
    renderCollectionView();
  });
  $('rail-index-filter')?.addEventListener('input', () => {
    state.railFilter = $('rail-index-filter').value;
    renderRailCollectionIndex();
  });
  $('visual-preference-clear')?.addEventListener('click', async () => {
    try {
      const res = await dailyPost('evolution/preferences/clear', {});
      state.preferences = res?.preferences || {total_feedback: 0, liked_cues: [], disliked_cues: []};
      renderVisualPreferenceStrip(state.preferences);
      if (state.view === 'daily') loadDaily().catch(() => {});
      toast('已清空已记住的审美偏好');
    } catch (error) { toast(`清空失败：${error.message}`); }
  });
  document.addEventListener('keydown', event => {
    if ($('detail-dialog')?.open) {
      const active = document.activeElement;
      if (active && (['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName) || active.isContentEditable)) return;
      if (event.key === 'ArrowLeft') { event.preventDefault(); stepDetail(-1); return; }
      if (event.key === 'ArrowRight') { event.preventDefault(); stepDetail(1); return; }
      return;
    }
    if (document.querySelector('dialog[open]')) return;
    const key = string(event.key).toLowerCase();
    if ((event.metaKey || event.ctrlKey) && key === 'k') {
      event.preventDefault();
      const target = state.view === 'collections' ? $('collection-quick-filter') : (state.view === 'daily' ? $('daily-query') : ((state.view === 'collection' || state.view === 'job') ? $('library-search') : $('brief')));
      target?.focus();
      target?.select?.();
      return;
    }
    if (event.key === 'Escape') {
      if (document.activeElement === $('collection-quick-filter') && $('collection-quick-filter').value) {
        $('collection-quick-filter').value = '';
        state.collectionFilter = '';
        renderCollectionView();
        return;
      }
      if (document.activeElement === $('rail-index-filter') && $('rail-index-filter').value) {
        $('rail-index-filter').value = '';
        state.railFilter = '';
        renderRailCollectionIndex();
        return;
      }
    }
    if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    const active = document.activeElement;
    if (active && (['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName) || active.isContentEditable)) return;
    if (key === '1') showCollectionsHome();
    else if (key === '2') showVisualSearch();
    else if (key === '3') showJobs();
    else if (key === '4') showDaily();
  });
  $('daily-target-folder')?.addEventListener('change', () => {
    try {
      if (state.libraryKey && typeof localStorage !== 'undefined') {
        localStorage.setItem(`reference-desk-daily-target:${state.libraryKey}`, string($('daily-target-folder').value));
      }
    } catch (_) { /* Storage may be disabled. */ }
    renderDailyScheduleDiff();
  });
  $('daily-auth-pixiv-btn')?.addEventListener('click', () => {
    if ($('platform-connect-dialog')) openPlatformConnectModal('pixiv', true);
    else startDailyAuth('pixiv', false);
  });
  $('daily-auth-weibo-btn')?.addEventListener('click', () => {
    if ($('platform-connect-dialog')) openPlatformConnectModal('weibo', true);
    else startDailyAuth('weibo', false);
  });
  $('daily-open-connect-modal')?.addEventListener('click', () => openPlatformConnectModal('pixiv', false));
  $('daily-auth-close')?.addEventListener('click', () => { stopDailyAuthPoll(); dailyAuthState.platform = ''; if ($('daily-auth-box')) $('daily-auth-box').hidden = true; });
  $('daily-auth-reopen')?.addEventListener('click', () => { if (dailyAuthState.platform) startDailyAuth(dailyAuthState.platform, true); });
  $('daily-auth-check')?.addEventListener('click', async () => {
    if (!dailyAuthState.platform) return;
    try {
      const res = await api(`/api/art-collector/auth/${encodeURIComponent(dailyAuthState.platform)}/status`);
      dailyAuthState.data[dailyAuthState.platform] = res;
      renderDailyAuthUI();
      applyAuthBoxState(dailyAuthState.platform, res);
    } catch (error) { toast(`检测未完成：${error.message}`); }
  });
  $('daily-auth-logout')?.addEventListener('click', async () => {
    if (!dailyAuthState.platform) return;
    try {
      await dailyPost(`auth/${encodeURIComponent(dailyAuthState.platform)}/logout`, {});
      dailyAuthState.data[dailyAuthState.platform] = {logged_in: false, state: 'needs_login'};
      renderDailyAuthUI();
      applyAuthBoxState(dailyAuthState.platform, {logged_in: false, detail: '已清除本平台保存的会话，需要时可重新登录。'});
    } catch (error) { toast(`退出失败：${error.message}`); }
  });
  $('daily-auth-cookie-save')?.addEventListener('click', async () => {
    const platform = dailyAuthState.platform || 'pixiv';
    const path = string($('daily-auth-cookie-path')?.value).trim();
    if (!path) { toast('请先输入 Cookies 文件路径'); return; }
    try {
      const res = await dailyPost(`auth/${encodeURIComponent(platform)}/cookies`, {cookie_path: path});
      dailyAuthState.data[platform] = res;
      renderDailyAuthUI();
      applyAuthBoxState(platform, res);
      toast('会话已保存；过期或验证受限时需重新登录');
    } catch (error) { toast(`保存失败：${error.message}`); }
  });
  $('search-open-daily-auth')?.addEventListener('click', async () => {
    const weiboChecked = document.querySelector('input[name="sources"][value="weibo"]')?.checked;
    const pixivChecked = document.querySelector('input[name="sources"][value="pixiv"]')?.checked;
    const xhsChecked = document.querySelector('input[name="sources"][value="xiaohongshu"]')?.checked;
    const targetPlatform = xhsChecked ? 'xiaohongshu' : ((weiboChecked && !dailyAuthState.data?.weibo?.logged_in) ? 'weibo' : ((pixivChecked && !dailyAuthState.data?.pixiv?.logged_in) ? 'pixiv' : (!dailyAuthState.data?.weibo?.logged_in ? 'weibo' : 'pixiv')));
    if ($('platform-connect-dialog')) openPlatformConnectModal(targetPlatform, false);
    else { showDaily(); startDailyAuth(targetPlatform, false); }
  });
  $('visual-select-all-button')?.addEventListener('click', () => {
    const importableShown = visualReviewItems(visualSearchState.reviewFilter).filter(canImportVisualResult);
    const keys = importableShown.map(item => {
      const rawIndex = visualItems('external').indexOf(item);
      return visualResultKey(item, rawIndex >= 0 ? rawIndex : 0, 'external');
    });
    const allSelected = keys.length > 0 && keys.every(k => visualSearchState.selected.has(k));
    keys.forEach(k => { if (allSelected) visualSearchState.selected.delete(k); else visualSearchState.selected.add(k); });
    renderVisualResults();
  });

  /* ==================== v0.20.0 Collapsible Sidebar, Settings Hub, Unified Connect & 3-Step Onboarding ==================== */
  const DEFAULT_REPO_URL = 'https://github.com/XwenQing/visual-reference-hub';
  const DEFAULT_CODEX_AUTOLOGIN_PROMPT = '请使用 visual-reference-hub MCP 工具帮我检查当前参考图工作台环境：\n1. 检查 Eagle 连接与 00-07 分类目录；\n2. 运行下载链路预检（排查代理 Fake-IP 或 DNS 阻断）；\n3. 检查 Pixiv / 微博 / 小红书登录与本机服务状态，并逐步引导我完成缺失的登录或安装；\n4. 完成后运行一次小批量验证采集确认成功入库。';
  const sidebarState = {collapsed: true, userOverride: false};
  const capabilitiesState = {loaded: false, data: null};
  const xhsServiceState = {data: null, pollTimer: null, busy: false};
  const onboardingState = {goal: 'daily', lastStatus: null, lastVerify: null};
  const connectModalState = {platform: 'pixiv'};

  try {
    if (typeof localStorage !== 'undefined') {
      const savedGoal = localStorage.getItem('reference-desk-preferred-goal');
      if (['daily', 'visual', 'collections'].includes(savedGoal)) onboardingState.goal = savedGoal;
    }
  } catch (_) {}

  function syncSidebarLayout() {
    const workspace = $('workspace-main');
    const panel = $('brief-panel');
    const toggle = $('sidebar-toggle');
    if (!workspace || !panel) return;
    if (!sidebarState.userOverride) {
      sidebarState.collapsed = !(state.view === 'visual' || state.view === 'job');
    }
    workspace.classList?.toggle('sidebar-collapsed', sidebarState.collapsed);
    panel.hidden = sidebarState.collapsed;
    if (toggle) {
      toggle.setAttribute?.('aria-expanded', sidebarState.collapsed ? 'false' : 'true');
      toggle.textContent = sidebarState.collapsed ? '☰ 搜索栏' : '✕ 收起搜索栏';
    }
  }
  $('sidebar-toggle')?.addEventListener('click', () => {
    sidebarState.userOverride = true;
    sidebarState.collapsed = !sidebarState.collapsed;
    syncSidebarLayout();
  });
  $('search-subtab-visual')?.addEventListener('click', showVisualSearch);

  async function copyCommandText(text, label) {
    const clean = string(text).trim();
    if (!clean) return;
    try {
      await navigator.clipboard.writeText(clean);
      toast(`已复制${label}`);
    } catch (_) {
      toast('请手动选中上方内容复制');
    }
  }
  function copyCodexAutoLoginPrompt() {
    const prompt = string(capabilitiesState.data?.codex_auto_login_prompt).trim() || DEFAULT_CODEX_AUTOLOGIN_PROMPT;
    copyCommandText(prompt, ' Codex 自动引导提示词');
  }
  async function loadCapabilities() {
    try {
      const data = await api('/api/art-collector/capabilities');
      capabilitiesState.loaded = true;
      capabilitiesState.data = data || {};
      if ($('hub-about-version') && data?.version) $('hub-about-version').textContent = `v${string(data.version)}`;
      const repoUrl = safeUrl(data?.repo_url) || DEFAULT_REPO_URL;
      if ($('about-github-star-link')) $('about-github-star-link').href = repoUrl;
      const fastCmds = data?.fast_install_commands || {};
      const winFast = fastCmds.windows_bootstrap || fastCmds.windows_ps1;
      const macFast = fastCmds.macos_bootstrap || fastCmds.macos_sh;
      if (winFast) {
        if ($('hub-win-fast-cmd')) $('hub-win-fast-cmd').textContent = string(winFast);
        if ($('onboarding-win-cmd')) $('onboarding-win-cmd').textContent = string(winFast);
      }
      if (macFast) {
        if ($('hub-mac-fast-cmd')) $('hub-mac-fast-cmd').textContent = string(macFast);
        if ($('onboarding-mac-cmd')) $('onboarding-mac-cmd').textContent = string(macFast);
      }
      return data;
    } catch (_) {
      return null;
    }
  }
  function formatMegabytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '';
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }
  const XHS_ACTIVE_POLL_STATES = new Set(['queued', 'downloading', 'extracting', 'installing', 'starting', 'running']);
  function stopXhsServicePoll() {
    clearTimeout(xhsServiceState.pollTimer);
    xhsServiceState.pollTimer = null;
  }
  function renderXhsServiceUI(svc) {
    xhsServiceState.data = svc || null;
    const installState = string(svc?.install_state || 'idle');
    const installing = XHS_ACTIVE_POLL_STATES.has(installState);
    const starting = installState === 'starting';
    const pct = Math.max(0, Math.min(100, Math.round(Number(svc?.progress_pct) || 0)));
    const installed = Boolean(svc?.installed);
    const running = Boolean(svc?.running);
    const online = Boolean(svc?.online);
    const loggedIn = Boolean(svc?.logged_in);
    let badgeText = '未安装';
    if (starting) badgeText = pct > 0 ? `启动中 ${pct}%` : '启动中…';
    else if (installing) badgeText = `安装中 ${pct}%`;
    else if (loggedIn) badgeText = '已连接 · 已登录';
    else if (online || running) badgeText = '运行中 · 待登录';
    else if (installed) badgeText = '已安装 · 未启动';
    else if (svc?.error) badgeText = '异常';
    const detailText = string(svc?.stage_detail || svc?.error)
      || (loggedIn ? '小红书本机采集服务在线且已登录。' : (online ? '服务已启动，请扫码完成小红书登录。' : (installed ? '服务已安装，点击「启动服务」即可运行。' : '尚未安装小红书本机采集服务，可点击一键安装。')));
    const bytesLabel = (svc?.bytes_total > 0)
      ? `${formatMegabytes(svc.bytes_downloaded)} / ${formatMegabytes(svc.bytes_total)}`
      : (svc?.bytes_downloaded > 0 ? formatMegabytes(svc.bytes_downloaded) : '');
    const progressText = [installing && pct > 0 ? `${pct}%` : '', bytesLabel, string(svc?.stage_detail || '')].filter(Boolean).join(' · ');
    const showProgress = installing || (pct > 0 && pct < 100);
    const techParts = [];
    if (svc?.binary_path) techParts.push(`程序路径：${string(svc.binary_path)}`);
    if (typeof svc?.autostart_enabled === 'boolean') techParts.push(`自启：${svc.autostart_enabled ? '已启用' : '未启用'}`);
    if (svc?.checked_at) techParts.push(`检测于 ${formatDailyClock(svc.checked_at)}`);
    if (svc?.error) techParts.push(`错误：${string(svc.error)}`);

    [
      {badge: 'hub-xhs-badge', detail: 'hub-xhs-detail', wrap: 'hub-xhs-progress-wrap', bar: 'hub-xhs-progress-bar', text: 'hub-xhs-progress-text', install: 'hub-xhs-install', start: 'hub-xhs-start', stop: 'hub-xhs-stop'},
      {badge: 'connect-xhs-state', detail: 'connect-xhs-help', wrap: 'connect-xhs-progress-wrap', bar: 'connect-xhs-progress-bar', text: 'connect-xhs-progress-text', install: 'connect-xhs-install', start: 'connect-xhs-start', stop: 'connect-xhs-stop'},
    ].forEach(ids => {
      if ($(ids.badge)) $(ids.badge).textContent = badgeText;
      if ($(ids.detail)) $(ids.detail).textContent = detailText;
      if ($(ids.wrap)) $(ids.wrap).hidden = !showProgress;
      if ($(ids.bar) && $(ids.bar).style) $(ids.bar).style.width = `${pct}%`;
      if ($(ids.text)) $(ids.text).textContent = progressText;
      if ($(ids.install)) {
        $(ids.install).disabled = installing || xhsServiceState.busy;
        $(ids.install).textContent = starting ? '启动中…' : (installing ? `安装中 (${pct}%)` : (installed ? '重新安装 / 修复' : '一键安装服务'));
      }
      if ($(ids.start)) $(ids.start).disabled = !installed || running || installing || xhsServiceState.busy;
      if ($(ids.stop)) $(ids.stop).disabled = !running || (installing && !starting) || xhsServiceState.busy;
    });
    if ($('connect-xhs-tech')) $('connect-xhs-tech').textContent = techParts.join(' · ') || '暂无更多技术详情';
  }
  function scheduleXhsServicePoll() {
    stopXhsServicePoll();
    const modalVisible = Boolean($('settings-hub-dialog')?.open || $('platform-connect-dialog')?.open);
    if (!modalVisible) return;
    xhsServiceState.pollTimer = setTimeout(async () => {
      try {
        const res = await api('/api/art-collector/xhs/service');
        renderXhsServiceUI(res);
        if (XHS_ACTIVE_POLL_STATES.has(string(res?.install_state))) {
          scheduleXhsServicePoll();
        } else {
          refreshDailyPlatforms().catch(() => {});
        }
      } catch (_) {
        stopXhsServicePoll();
      }
    }, 1200);
  }
  async function loadXhsService() {
    try {
      const res = await api('/api/art-collector/xhs/service');
      renderXhsServiceUI(res);
      if (XHS_ACTIVE_POLL_STATES.has(string(res?.install_state))) {
        scheduleXhsServicePoll();
      }
      return res;
    } catch (_) {
      renderXhsServiceUI({installed: false, running: false, online: false, logged_in: false, install_state: 'idle', stage_detail: '本机服务接口暂未就绪，可刷新或使用 Codex 引导。'});
      return null;
    }
  }
  async function installXhsService() {
    if (xhsServiceState.busy) return;
    xhsServiceState.busy = true;
    renderXhsServiceUI({...(xhsServiceState.data || {}), install_state: 'downloading', progress_pct: 5, stage_detail: '正在准备下载小红书采集服务…'});
    try {
      const res = await dailyPost('xhs/service/install', {});
      renderXhsServiceUI(res);
      scheduleXhsServicePoll();
      toast('已开始下载并安装小红书本机服务');
    } catch (error) {
      toast(`安装未能启动：${error.message}`);
      await loadXhsService();
    } finally {
      xhsServiceState.busy = false;
    }
  }
  async function startXhsService() {
    if (xhsServiceState.busy) return;
    xhsServiceState.busy = true;
    try {
      const res = await dailyPost('xhs/service/start', {});
      renderXhsServiceUI(res);
      if (XHS_ACTIVE_POLL_STATES.has(string(res?.install_state))) {
        scheduleXhsServicePoll();
        toast('小红书本机服务正在启动（首次启动需准备浏览器组件）');
      } else {
        await refreshDailyPlatforms().catch(() => {});
        toast('小红书本机服务已启动');
      }
    } catch (error) {
      toast(`启动失败：${error.message}`);
    } finally {
      xhsServiceState.busy = false;
      renderXhsServiceUI(xhsServiceState.data);
    }
  }
  async function stopXhsService() {
    if (xhsServiceState.busy) return;
    xhsServiceState.busy = true;
    try {
      const res = await dailyPost('xhs/service/stop', {});
      renderXhsServiceUI(res);
      await refreshDailyPlatforms().catch(() => {});
      toast('小红书本机服务已停止');
    } catch (error) {
      toast(`停止失败：${error.message}`);
    } finally {
      xhsServiceState.busy = false;
      renderXhsServiceUI(xhsServiceState.data);
    }
  }

  function syncPlatformConnectModalUI() {
    const data = dailyAuthState.data || {};
    const unified = data.platforms || {};
    ['pixiv', 'weibo'].forEach(platform => {
      const info = unified[platform] || data[platform] || {};
      const stateKey = string(info.state || (info.logged_in ? 'logged_in' : 'needs_login'));
      const meta = platformStateInfo(stateKey);
      const logged = stateKey === 'logged_in' || Boolean(info.logged_in || data[platform]?.logged_in);
      if ($(`connect-${platform}-state`)) $(`connect-${platform}-state`).textContent = logged ? '已保存会话' : meta.label;
      if ($(`connect-${platform}-logout`)) $(`connect-${platform}-logout`).hidden = !logged;
    });
    const dy = data.douyin || {};
    const dyState = string(dy.state || (dy.logged_in ? 'logged_in' : (dy.installed === false ? 'not_installed' : 'checking')));
    const dyLogged = Boolean(dy.logged_in);
    const dyBadgeMap = {
      logged_in: '已登录 (24h)',
      waiting_scan: '等待扫码',
      qr_expired: '二维码已过期',
      not_installed: '未安装 CLI',
      needs_login: '待扫码登录',
      logged_out: '已退出',
      checking: '检测中',
      error: '状态异常',
    };
    if ($('connect-douyin-state')) $('connect-douyin-state').textContent = dyBadgeMap[dyState] || '待检测';
    if ($('connect-douyin-logout')) $('connect-douyin-logout').hidden = !dyLogged;
    if ($('connect-douyin-start')) $('connect-douyin-start').disabled = dy.installed === false;
    if ($('connect-douyin-help') && dy.detail && dailyAuthState.platform !== 'douyin') {
      $('connect-douyin-help').textContent = string(dy.detail);
    }
  }
  async function loadDouyinCliStatus(refresh = false) {
    try {
      const res = await api(`/api/art-collector/douyin/cli${refresh ? '?refresh=1' : ''}`);
      dailyAuthState.data.douyin = res || {};
      syncPlatformConnectModalUI();
      return res;
    } catch (_) {
      return null;
    }
  }
  function switchPlatformConnectTab(platform) {
    const target = ['pixiv', 'weibo', 'xiaohongshu', 'douyin'].includes(platform) ? platform : 'pixiv';
    connectModalState.platform = target;
    document.querySelectorAll('[data-connect-platform]').forEach(btn => {
      const active = btn.dataset.connectPlatform === target;
      btn.classList?.toggle('active', active);
      btn.setAttribute?.('aria-pressed', active ? 'true' : 'false');
    });
    document.querySelectorAll('[data-connect-pane]').forEach(pane => {
      pane.hidden = pane.dataset.connectPane !== target;
    });
    if (target === 'xiaohongshu') loadXhsService();
    else if (target === 'douyin') { syncPlatformConnectModalUI(); loadDouyinCliStatus(true); }
    else syncPlatformConnectModalUI();
  }
  function openPlatformConnectModal(platform = 'pixiv', autoStart = false) {
    const dialog = $('platform-connect-dialog');
    if (!dialog) return;
    switchPlatformConnectTab(platform);
    if (!dialog.open) dialog.showModal();
    loadDailyAuth().catch(() => {});
    if (autoStart && ['pixiv', 'weibo', 'douyin'].includes(platform)) startDailyAuth(platform, false, false, true);
  }
  document.querySelectorAll('[data-connect-platform]').forEach(btn => btn.addEventListener('click', () => switchPlatformConnectTab(btn.dataset.connectPlatform)));
  $('close-platform-connect')?.addEventListener('click', () => { stopDailyAuthPoll(); stopXhsServicePoll(); $('platform-connect-dialog')?.close(); });
  $('connect-done')?.addEventListener('click', () => { stopDailyAuthPoll(); stopXhsServicePoll(); $('platform-connect-dialog')?.close(); });
  $('platform-connect-dialog')?.addEventListener('click', event => { if (event.target === $('platform-connect-dialog')) { stopDailyAuthPoll(); stopXhsServicePoll(); $('platform-connect-dialog').close(); } });
  $('connect-pixiv-start')?.addEventListener('click', () => startDailyAuth('pixiv', true, false, true));
  $('connect-weibo-start')?.addEventListener('click', () => startDailyAuth('weibo', true, false, true));
  $('connect-douyin-start')?.addEventListener('click', () => startDailyAuth('douyin', Boolean(dailyAuthState.data?.douyin?.qr_expired), false, true));
  $('connect-douyin-check')?.addEventListener('click', async () => {
    try {
      const res = await api('/api/art-collector/auth/douyin/status');
      dailyAuthState.data.douyin = res;
      applyAuthBoxState('douyin', res);
      if (res?.logged_in) toast('抖音 CLI 扫码登录成功（24 小时有效）');
    } catch (error) { toast(`检测未完成：${error.message}`); }
  });
  $('connect-douyin-logout')?.addEventListener('click', async () => {
    try {
      const res = await dailyPost('auth/douyin/logout', {});
      dailyAuthState.data.douyin = res || {installed: true, logged_in: false, state: 'logged_out'};
      applyAuthBoxState('douyin', dailyAuthState.data.douyin);
      toast('已退出抖音 CLI 登录');
    } catch (error) { toast(`退出失败：${error.message}`); }
  });
  ['pixiv', 'weibo'].forEach(platform => {
    $(`connect-${platform}-check`)?.addEventListener('click', async () => {
      try {
        const res = await api(`/api/art-collector/auth/${encodeURIComponent(platform)}/status`);
        dailyAuthState.data[platform] = res;
        renderDailyAuthUI();
        applyAuthBoxState(platform, res);
      } catch (error) { toast(`检测未完成：${error.message}`); }
    });
    $(`connect-${platform}-logout`)?.addEventListener('click', async () => {
      try {
        await dailyPost(`auth/${encodeURIComponent(platform)}/logout`, {});
        dailyAuthState.data[platform] = {logged_in: false, state: 'needs_login'};
        renderDailyAuthUI();
        applyAuthBoxState(platform, {logged_in: false, detail: '已清除本平台保存的会话，需要时可重新登录。'});
      } catch (error) { toast(`退出失败：${error.message}`); }
    });
    $(`connect-${platform}-cookie-save`)?.addEventListener('click', async () => {
      const path = string($(`connect-${platform}-cookie-path`)?.value).trim();
      if (!path) { toast('请先输入 Cookies 文件路径'); return; }
      try {
        const res = await dailyPost(`auth/${encodeURIComponent(platform)}/cookies`, {cookie_path: path});
        dailyAuthState.data[platform] = res;
        renderDailyAuthUI();
        applyAuthBoxState(platform, res);
        toast('会话已保存；过期或验证受限时需重新登录');
      } catch (error) { toast(`保存失败：${error.message}`); }
    });
  });
  $('connect-xhs-install')?.addEventListener('click', installXhsService);
  $('connect-xhs-start')?.addEventListener('click', startXhsService);
  $('connect-xhs-stop')?.addEventListener('click', stopXhsService);
  $('connect-xhs-refresh')?.addEventListener('click', () => { loadXhsService(); refreshDailyPlatforms().catch(() => {}); });
  $('connect-copy-codex-autologin')?.addEventListener('click', copyCodexAutoLoginPrompt);

  function syncSettingsHubAiFields() {
    if ($('hub-ai-status-text')) {
      $('hub-ai-status-text').textContent = `模型 API：${state.aiApiAvailable ? `已配置（${state.aiApiModel || '可用'}）` : '未配置'} · 本机 Codex：${state.aiAvailable ? '已连接' : '未连接'}`;
    }
    if ($('hub-api-base-url') && $('api-base-url')) $('hub-api-base-url').value = $('api-base-url').value;
    if ($('hub-api-model')) $('hub-api-model').value = selectedApiModel();
    if ($('hub-api-format') && $('api-format')) $('hub-api-format').value = $('api-format').value;
  }
  function switchSettingsHubTab(tabName) {
    const valid = ['platforms', 'schedule', 'ai', 'codex', 'preflight', 'evolution', 'about'];
    const target = valid.includes(tabName) ? tabName : 'platforms';
    document.querySelectorAll('[data-settings-tab]').forEach(btn => {
      const active = btn.dataset.settingsTab === target;
      btn.classList?.toggle('active', active);
      btn.setAttribute?.('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('[data-settings-pane]').forEach(pane => {
      pane.hidden = pane.dataset.settingsPane !== target;
    });
    if (target === 'platforms') { loadDailyAuth().catch(() => {}); loadXhsService(); }
    else if (target === 'schedule') { renderDailyScheduleHealth(dailyUiState.scheduleHealth || dailyUiState.savedSchedule?.os_health || null); }
    else if (target === 'ai') { syncSettingsHubAiFields(); }
    else if (target === 'codex') { loadOnboardingStatus(); loadCapabilities(); }
    else if (target === 'preflight') { if (dailyUiState.preflight) renderDailyPreflight(dailyUiState.preflight); }
    else if (target === 'evolution') { renderEvolutionObservatory(state.observatory); }
    else if (target === 'about') { loadCapabilities(); }
  }
  function openSettingsHub(tabName = 'platforms') {
    const dialog = $('settings-hub-dialog');
    if (!dialog) return;
    switchSettingsHubTab(tabName);
    if (!dialog.open) dialog.showModal();
  }
  $('settings-hub-button')?.addEventListener('click', () => openSettingsHub('platforms'));
  $('ai-badge')?.addEventListener('click', () => openSettingsHub('ai'));
  $('close-settings-hub')?.addEventListener('click', () => { stopXhsServicePoll(); $('settings-hub-dialog')?.close(); });
  $('settings-hub-dialog')?.addEventListener('click', event => { if (event.target === $('settings-hub-dialog')) { stopXhsServicePoll(); $('settings-hub-dialog').close(); } });
  document.querySelectorAll('[data-settings-tab]').forEach(btn => btn.addEventListener('click', () => switchSettingsHubTab(btn.dataset.settingsTab)));
  $('hub-open-connect-modal')?.addEventListener('click', () => { $('settings-hub-dialog')?.close(); openPlatformConnectModal('pixiv', false); });
  $('hub-platforms-refresh')?.addEventListener('click', () => refreshDailyPlatforms().then(msg => toast(msg)).catch(err => toast(err.message)));
  $('hub-xhs-install')?.addEventListener('click', installXhsService);
  $('hub-xhs-start')?.addEventListener('click', startXhsService);
  $('hub-xhs-stop')?.addEventListener('click', stopXhsService);
  $('hub-xhs-refresh')?.addEventListener('click', () => { loadXhsService(); refreshDailyPlatforms().catch(() => {}); });
  $('hub-copy-codex-autologin')?.addEventListener('click', copyCodexAutoLoginPrompt);
  $('hub-codex-autologin-2')?.addEventListener('click', copyCodexAutoLoginPrompt);
  $('hub-copy-codex-mcp')?.addEventListener('click', () => copyCommandText($('hub-codex-mcp-cmd')?.textContent, ' Codex MCP 命令'));
  $('hub-copy-win-fast')?.addEventListener('click', () => copyCommandText($('hub-win-fast-cmd')?.textContent, ' Windows 安装命令'));
  $('hub-copy-mac-fast')?.addEventListener('click', () => copyCommandText($('hub-mac-fast-cmd')?.textContent, ' macOS 安装命令'));
  $('hub-schedule-health-refresh')?.addEventListener('click', () => loadScheduleHealth(true).then(msg => toast(msg)).catch(err => toast(err.message)));
  $('hub-goto-daily-schedule')?.addEventListener('click', () => {
    $('settings-hub-dialog')?.close();
    showDaily();
    const details = document.querySelector('.daily-schedule');
    if (details) { details.open = true; details.scrollIntoView?.({behavior: 'smooth', block: 'center'}); }
  });
  $('ai-settings-button')?.addEventListener('click', () => {
    $('settings-hub-dialog')?.close();
    sidebarState.userOverride = true;
    sidebarState.collapsed = false;
    syncSidebarLayout();
    if ($('ai-settings')) { $('ai-settings').open = true; $('ai-settings').scrollIntoView?.({behavior: 'smooth', block: 'center'}); }
  });
  function applyHubAiInputsToSidebar() {
    if ($('hub-api-base-url') && $('api-base-url')) $('api-base-url').value = $('hub-api-base-url').value.trim();
    if ($('hub-api-key') && $('api-key') && $('hub-api-key').value.trim()) $('api-key').value = $('hub-api-key').value.trim();
    const modelVal = string($('hub-api-model')?.value).trim();
    if (modelVal && $('api-model')) {
      if ([...$('api-model').options].some(opt => opt.value === modelVal)) {
        $('api-model').value = modelVal;
      } else {
        $('api-model').value = '__manual__';
        if ($('api-model-manual')) $('api-model-manual').value = modelVal;
      }
      renderManualModel();
    }
    if ($('hub-api-format') && $('api-format')) $('api-format').value = $('hub-api-format').value;
  }
  $('hub-save-api-settings')?.addEventListener('click', async () => {
    applyHubAiInputsToSidebar();
    await saveAiSettings();
    if ($('hub-api-message') && $('api-settings-message')) {
      $('hub-api-message').textContent = $('api-settings-message').textContent;
      $('hub-api-message').className = $('api-settings-message').className;
      $('hub-api-message').hidden = !$('hub-api-message').textContent;
    }
    syncSettingsHubAiFields();
  });
  $('hub-test-api-settings')?.addEventListener('click', async () => {
    applyHubAiInputsToSidebar();
    await testAiSettings();
    if ($('hub-api-message') && $('api-settings-message')) {
      $('hub-api-message').textContent = $('api-settings-message').textContent;
      $('hub-api-message').className = $('api-settings-message').className;
      $('hub-api-message').hidden = !$('hub-api-message').textContent;
    }
    syncSettingsHubAiFields();
  });
  $('hub-preflight-run')?.addEventListener('click', () => {
    const btn = $('hub-preflight-run');
    if (btn) btn.disabled = true;
    runDailyPreflight().then(msg => toast(msg)).catch(err => toast(err.message)).finally(() => { if (btn) btn.disabled = false; });
  });
  $('hub-evo-goto-daily')?.addEventListener('click', () => { $('settings-hub-dialog')?.close(); showDaily(); });
  $('hub-evo-record')?.addEventListener('click', () => $('daily-evolve')?.click());
  $('hub-evo-apply')?.addEventListener('click', () => $('daily-evolve-apply')?.click());

  function renderOnboardingGoalChecklist() {
    const listEl = $('onboarding-checklist');
    const data = onboardingState.lastStatus;
    if (!listEl || !data) return;
    const goal = onboardingState.goal;
    const preflightStage = list(onboardingState.lastVerify?.stages).find(s => s.id === 'download_path');
    const eagleItem = {
      ok: Boolean(data.eagle?.online),
      title: 'Eagle 本地素材库',
      detail: data.eagle?.online ? `已连接当前库「${data.eagle.library_name || 'eagle'}」` : '请先打开 Eagle 并载入目标素材库',
    };
    const preflightItem = {
      ok: preflightStage?.state === 'ok' || Boolean(dailyUiState.preflight?.summary?.ok),
      title: '下载链路预检',
      detail: dailyUiState.preflight?.summary?.message || preflightStage?.detail || '点击上方「运行下载预检」确认网络与代理 Fake-IP 放行状态',
    };
    const authItem = {
      ok: Boolean(data.auth?.pixiv_logged_in || data.auth?.weibo_logged_in || data.auth?.xhs_online),
      title: '平台会话连接（按需登录）',
      detail: `Pixiv ${data.auth?.pixiv_logged_in ? '已保存会话' : '待登录'} · 微博 ${data.auth?.weibo_logged_in ? '已保存会话' : '待登录'} · 小红书 ${data.auth?.xhs_online ? '服务在线' : '未启动'}`,
    };
    const items = goal === 'collections' ? [eagleItem] : (goal === 'visual' ? [eagleItem, preflightItem] : [eagleItem, preflightItem, authItem]);
    listEl.replaceChildren(...items.map(item => {
      const row = node('div', `onboarding-check-item${item.ok ? ' is-ok' : ''}`);
      const badge = node('span', 'onboarding-check-badge', item.ok ? '就绪' : '待处理');
      const textWrap = node('div', 'onboarding-check-text');
      textWrap.append(node('b', '', item.title), node('small', '', item.detail));
      row.append(badge, textWrap);
      return row;
    }));
  }
  function selectOnboardingGoal(goal, save = true) {
    const next = ['daily', 'visual', 'collections'].includes(goal) ? goal : 'daily';
    onboardingState.goal = next;
    if (save) {
      try { if (typeof localStorage !== 'undefined') localStorage.setItem('reference-desk-preferred-goal', next); } catch (_) {}
    }
    document.querySelectorAll('[data-onboarding-goal]').forEach(btn => {
      const active = btn.dataset.onboardingGoal === next;
      btn.classList?.toggle('is-selected', active);
      btn.setAttribute?.('aria-pressed', active ? 'true' : 'false');
    });
    const labels = {daily: '前往「画师日更」开始收图', visual: '前往「找参考图」开始检索', collections: '前往「Eagle 合集」浏览素材'};
    if ($('onboarding-goto-daily')) $('onboarding-goto-daily').textContent = labels[next];
    renderOnboardingGoalChecklist();
  }
  document.querySelectorAll('[data-onboarding-goal]').forEach(btn => btn.addEventListener('click', () => selectOnboardingGoal(btn.dataset.onboardingGoal, true)));

  async function loadOnboardingStatus() {
    const listEl = $('onboarding-checklist');
    const stagesEl = $('onboarding-setup-stages');
    const overallEl = $('onboarding-verify-overall');
    if (listEl) listEl.replaceChildren(node('p', 'field-help', '正在检测当前目标必需的依赖…'));
    if (stagesEl) stagesEl.replaceChildren(node('p', 'field-help', '正在读取分阶段核验结果…'));
    try {
      const [statusRes, verifyRes] = await Promise.allSettled([
        api('/api/onboarding/status'),
        api('/api/art-collector/setup/verify'),
      ]);
      if (statusRes.status !== 'fulfilled') throw statusRes.reason;
      const data = statusRes.value;
      onboardingState.lastStatus = data;
      onboardingState.lastVerify = verifyRes.status === 'fulfilled' ? verifyRes.value : null;
      selectOnboardingGoal(onboardingState.goal, false);
      if (stagesEl && onboardingState.lastVerify) {
        const verify = onboardingState.lastVerify;
        const overallMap = {ready: '全部就绪', partial: '部分就绪', not_ready: '存在阻塞项'};
        const stageNames = {
          app: '应用配置',
          dependencies: '运行依赖',
          background_service: '后台常驻服务',
          mcp: 'Codex MCP',
          daily_task: '每日计划任务',
          eagle: 'Eagle 连接',
          platforms: '平台状态',
          download_path: '下载链路预检',
        };
        const stateNames = {ok: '正常', failed: '未通过', skipped: '已跳过', unknown: '待核验'};
        if (overallEl) overallEl.textContent = overallMap[string(verify.overall)] || '待核验';
        stagesEl.replaceChildren(...list(verify.stages).map(st => {
          const row = node('div', `onboarding-stage-row is-${string(st.state || 'unknown')}`);
          row.append(
            node('span', 'onboarding-stage-badge', stateNames[string(st.state)] || '待核验'),
            node('b', '', stageNames[string(st.id)] || string(st.id)),
            node('small', '', string(st.detail || ''))
          );
          return row;
        }));
      } else if (stagesEl) {
        if (overallEl) overallEl.textContent = '不可用';
        stagesEl.replaceChildren(node('p', 'field-help', '暂未读取到分阶段核验接口。'));
      }
      if (data.codex_cli?.mcp_command) {
        if ($('onboarding-codex-cmd')) $('onboarding-codex-cmd').textContent = string(data.codex_cli.mcp_command);
        if ($('hub-codex-mcp-cmd')) $('hub-codex-mcp-cmd').textContent = string(data.codex_cli.mcp_command);
      }
      const capFast = capabilitiesState.data?.fast_install_commands || {};
      const winInstallCmd = capFast.windows_bootstrap || capFast.windows_ps1 || data.install_commands?.windows_bootstrap || data.install_commands?.windows_ps1;
      const macInstallCmd = capFast.macos_bootstrap || capFast.macos_sh || data.install_commands?.macos_bootstrap || data.install_commands?.macos_sh;
      if (winInstallCmd && $('onboarding-win-cmd')) {
        $('onboarding-win-cmd').textContent = string(winInstallCmd);
      }
      if (macInstallCmd && $('onboarding-mac-cmd')) {
        $('onboarding-mac-cmd').textContent = string(macInstallCmd);
      }
    } catch (error) {
      if (listEl) listEl.replaceChildren(node('p', 'field-help', `体检读取失败：${error.message}`));
    }
  }
  $('onboarding-button')?.addEventListener('click', () => {
    $('onboarding-dialog')?.showModal();
    loadOnboardingStatus();
    loadCapabilities();
  });
  $('close-onboarding')?.addEventListener('click', () => $('onboarding-dialog')?.close());
  $('onboarding-dialog')?.addEventListener('click', event => { if (event.target === $('onboarding-dialog')) $('onboarding-dialog').close(); });
  $('onboarding-refresh')?.addEventListener('click', loadOnboardingStatus);
  $('onboarding-run-preflight')?.addEventListener('click', async () => {
    try {
      const msg = await runDailyPreflight();
      toast(msg);
      renderOnboardingGoalChecklist();
    } catch (err) { toast(err.message); }
  });
  $('onboarding-open-connect')?.addEventListener('click', () => { $('onboarding-dialog')?.close(); openPlatformConnectModal('pixiv', false); });
  $('onboarding-open-settings')?.addEventListener('click', () => { $('onboarding-dialog')?.close(); openSettingsHub('platforms'); });
  $('onboarding-copy-autologin')?.addEventListener('click', copyCodexAutoLoginPrompt);
  $('onboarding-goto-daily')?.addEventListener('click', () => {
    $('onboarding-dialog')?.close();
    if (onboardingState.goal === 'visual') showVisualSearch();
    else if (onboardingState.goal === 'collections') showCollectionsHome();
    else showDaily();
  });
  $('copy-codex-mcp')?.addEventListener('click', () => copyCommandText($('onboarding-codex-cmd')?.textContent, ' Codex MCP 命令'));
  $('copy-win-install')?.addEventListener('click', () => copyCommandText($('onboarding-win-cmd')?.textContent, ' Windows 安装命令'));
  $('copy-mac-install')?.addEventListener('click', () => copyCommandText($('onboarding-mac-cmd')?.textContent, ' macOS 安装命令'));

  Promise.allSettled([loadStatus(), loadJobs(true), loadAiSettings(), loadCollections(), loadWorkbenchSummary(), loadDailyAuth(), loadPreferences(), loadCapabilities()]).then(results => {
    results.forEach((result, index) => {
      if (result.status !== 'rejected') return;
      if (index === 0) { $('ai-badge').textContent = '连接待检查'; $('ai-badge').className = 'ai-badge unavailable'; $('huaban-browser-status').textContent = '花瓣专用浏览器连接待检查。工作台恢复后点击刷新。'; }
      if (index === 2) { $('api-config-status').textContent = '读取失败'; settingsMessage(`无法读取配置：${result.reason.message}`, 'error'); return; }
      if (index >= 3) return;
      $('connection-error').textContent = `无法连接工作台：${result.reason.message}。服务恢复后点击刷新。`;
      $('connection-error').hidden = false;
    });
    const urlView = new URLSearchParams(location.search).get('view');
    if (['visual', 'search'].includes(urlView)) showVisualSearch();
    else if (urlView === 'collections') showCollectionsHome();
    else if (['jobs', 'job'].includes(urlView)) showJobs();
    else if (onboardingState.goal === 'visual') showVisualSearch();
    else if (onboardingState.goal === 'collections') showCollectionsHome();
    else showDaily();
  });
})();
