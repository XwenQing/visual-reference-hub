'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const sourceLabels = {pinterest: 'Pinterest', huaban: '花瓣', artstation: 'ArtStation', behance: 'Behance'};
  const statusLabels = {queued: '等待开始', planning: '理解需求', searching: '搜索图片', downloading: '保存图片', classifying: 'AI 整理分类', syncing: '导入 Eagle', complete: '搜集完成', partial: '部分完成', failed: '搜集失败', cancelled: '已停止'};
  const activeStatuses = new Set(['queued', 'planning', 'searching', 'downloading', 'classifying', 'syncing']);
  const eagleStatusLabels = {queued: '等待导入', importing: '正在导入', complete: '导入完成', partial: '部分导入', failed: '导入未完成'};
  const state = {view: 'collections', collections: [], folders: [], libraryKey: '', collectionData: null, collectionId: '', collectionError: '', collectionLoading: false, collectionReadSeq: 0, collectionDialogMode: 'create', collectionDialogParent: '', jobs: [], selectedJob: null, selectedId: '', selectedItemId: '', favorites: false, loading: false, aiAvailable: false, aiDetail: '', aiApiAvailable: false, aiApiDetail: '', aiApiModel: '', aiSettings: null, settingsBusy: false, eagleAvailable: false, eagleDetail: '', eagleLibrary: '', eagleBusy: false, manualFolderJobId: '', pollTimer: null, toastTimer: null};
  const modelState = {ids: [], attempted: false, loaded: false, loading: false, draftBase: '', sequence: 0, controller: null, timer: null};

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
  function jobUrl(id, suffix = '') { return `/api/jobs/${encodeURIComponent(id)}${suffix}`; }
  function toast(message) {
    $('toast').textContent = message;
    $('toast').hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4200);
  }
  async function api(url, options = {}) {
    const response = await fetch(url, {headers: {'Content-Type': 'application/json'}, ...options});
    let result;
    try { result = await response.json(); } catch (_) { throw new Error('工作台返回了无法读取的响应，请检查服务是否正常。'); }
    if (!response.ok) {
      const detail = Array.isArray(result.detail) ? result.detail.map(error => string(error.msg)).join('；') : string(result.detail || result.error || result.message);
      throw new Error(detail || `请求失败（${response.status}）`);
    }
    return result;
  }
  function items() { return state.view === 'collection' ? list(state.collectionData?.items) : (state.view === 'job' ? list(state.selectedJob?.items) : []); }
  function editingBusy() { return state.view === 'job' && (!!activeJob() || activeEagle()); }
  function activeJob() { return state.selectedJob && activeStatuses.has(state.selectedJob.status); }
  function activeEagle() { return ['queued', 'importing'].includes(state.selectedJob?.eagle?.status); }
  function jobNeedsPolling() { return !!activeJob() || activeEagle(); }
  function collectionUrl(id) { return `/api/eagle/collections/${encodeURIComponent(id)}`; }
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
    try {
      const result = await api('/api/eagle/collections');
      const sameLibrary = state.libraryKey === string(result.library_key);
      const preferredFolder = sameLibrary ? $('eagle-target-select').value : '';
      const preferredSubfolder = sameLibrary ? $('eagle-subfolder-select').value : '';
      state.libraryKey = string(result.library_key);
      state.eagleLibrary = string(result.library_name) || state.eagleLibrary;
      state.collections = list(result.collections);
      state.folders = flattenFolders(result.folders);
      state.collectionError = '';
      renderTargetOptions(preferredFolder, preferredSubfolder);
      if (state.view === 'collections') renderCollectionView();
    } catch (error) {
      state.collectionError = error.message;
      if (state.view !== 'job') renderCollectionView();
      throw error;
    }
  }
  function renderCollectionCard(folder) {
    const card = node('article', 'collection-card');
    const button = node('button', 'collection-open');
    button.type = 'button';
    button.setAttribute('aria-label', `打开合集：${string(folder.name)}`);
    button.addEventListener('click', () => openCollection(string(folder.id), true));
    const cover = node('div', 'collection-cover');
    const coverUrl = safeUrl(folder.cover_url, true);
    if (coverUrl) {
      const img = node('img'); img.src = coverUrl; img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      img.addEventListener('error', () => { img.remove(); cover.append(node('span', 'collection-cover-placeholder')); }, {once: true});
      cover.append(img);
    } else cover.append(node('span', 'collection-cover-placeholder'));
    const body = node('div', 'collection-card-body');
    body.append(node('h3', 'collection-card-name', folder.name));
    if (folder.description) body.append(node('p', 'collection-card-description', folder.description));
    const count = Number(folder.total_count ?? folder.image_count) || 0;
    const childCount = list(folder.children).length;
    const meta = node('div', 'collection-card-meta');
    meta.append(node('span', '', `${count} 张素材${childCount ? ` · ${childCount} 个子合集` : ''}`), node('span', '', '↗'));
    body.append(meta); button.append(cover, body); card.append(button);
    return card;
  }
  function renderViewShell() {
    const jobView = state.view === 'job';
    const home = state.view === 'collections';
    $('view-collections').classList.toggle('active', !jobView);
    $('view-collections').setAttribute('aria-pressed', !jobView ? 'true' : 'false');
    $('view-jobs').classList.toggle('active', jobView);
    $('view-jobs').setAttribute('aria-pressed', jobView ? 'true' : 'false');
    $('job-section').hidden = !jobView;
    $('library-toolbar').hidden = home;
    $('filter-row').hidden = home;
    $('export-menu').hidden = !jobView;
    $('collection-new-button').hidden = jobView;
    $('collection-new-button').disabled = !state.libraryKey;
    $('collection-new-button').textContent = home ? '＋ 新建合集' : '＋ 新建子合集';
    $('collection-edit-button').hidden = state.view !== 'collection' || !state.collectionData;
    $('collection-breadcrumbs').hidden = state.view !== 'collection';
    $('collection-description').hidden = state.view !== 'collection' || !state.collectionData?.folder?.description;
    $('collection-materials-heading').hidden = state.view !== 'collection';
    $('collection-grid').hidden = jobView;
    $('collection-notice').hidden = true;
    $('favorites-button').title = jobView ? '筛选本次搜集记录的收藏' : '筛选 Eagle 中的收藏素材';
  }
  function renderCollectionView() {
    renderViewShell();
    const home = state.view === 'collections';
    const data = state.collectionData;
    const folders = home ? state.collections : list(data?.children);
    $('library-eyebrow').textContent = state.eagleLibrary ? `${state.eagleLibrary} · 项目素材` : '按项目留住灵感';
    $('library-title').textContent = home ? 'Eagle 合集' : (data?.folder?.name || '读取合集…');
    $('collection-grid').classList.toggle('subcollections', !home);
    $('collection-grid').replaceChildren(...folders.map(renderCollectionCard));
    if (home) {
      $('library-count').textContent = `${state.collections.length} 个合集`;
      $('image-grid').replaceChildren();
      $('empty-state').classList.add('collection-home-empty');
      $('empty-state').hidden = !!state.collections.length;
      $('empty-state').querySelector('h3').textContent = state.collectionError ? '暂时无法读取 Eagle 合集' : '把同一个项目的参考，慢慢积累起来';
      $('empty-state').querySelector('p').textContent = state.collectionError || '创建一个项目合集，或搜集到现有 Eagle 文件夹。\n以后找到的新参考，都可以继续追加。';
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
  async function openCollection(id, selectTarget = false) {
    const request = ++state.collectionReadSeq;
    const previousId = state.collectionId;
    state.view = 'collection'; state.collectionId = id;
    if (previousId !== id) { state.collectionData = null; resetFilters(); $('detail-dialog').close(); }
    state.collectionLoading = true; state.collectionError = ''; renderCollectionView();
    try {
      const data = await api(collectionUrl(id));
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
  function showCollectionsHome() {
    state.collectionReadSeq++; state.view = 'collections'; $('detail-dialog').close(); resetFilters(); renderCollectionView();
  }
  function showJobs() {
    state.collectionReadSeq++; state.view = 'job'; $('detail-dialog').close(); resetFilters(); renderJob();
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
  function renderProgress() {
    const job = state.selectedJob;
    $('job-progress').hidden = !job;
    $('job-warnings').hidden = true;
    if (!job) return;
    $('job-status').textContent = statusLabels[job.status] || string(job.status);
    $('job-status').className = `job-status ${activeStatuses.has(job.status) ? 'active' : string(job.status)}`;
    const progress = job.progress || {};
    const total = Number(progress.total) || 0;
    const done = Number(progress.done) || 0;
    const percent = total > 0 ? Math.max(0, Math.min(100, Math.round(done / total * 100))) : (activeJob() ? 0 : 100);
    $('progress-track').classList.toggle('indeterminate', !!activeJob() && !total);
    $('progress-track').setAttribute('aria-valuenow', string(percent));
    $('progress-bar').style.width = `${percent}%`;
    $('progress-message').textContent = string(progress.message) || (activeJob() ? '任务正在进行，图片会陆续显示。' : `已保存 ${items().length} 张参考图片。`);
    $('cancel-button').hidden = !activeJob() || job.status === 'syncing';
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
    $('eagle-job-status').textContent = eagleStatusLabels[eagle.status] || (activeJob() ? '等待搜集完成' : '尚未导入');
    $('eagle-job-status').className = `eagle-job-status ${Object.hasOwn(eagleStatusLabels, eagle.status) ? eagle.status : ''}`;
    $('eagle-job-message').textContent = string(eagle.message) || (activeJob() ? '图片搜集完成后，可将这组参考整理到 Eagle 文件夹。' : (items().length ? '将参考图片、分类和标签一起整理到 Eagle。' : '尚无图片可导入 Eagle。'));
    $('eagle-job-folder').textContent = eagle.folder_name ? `文件夹：${string(eagle.folder_name)}` : '';
    $('eagle-job-counts').textContent = eagle.status ? `已导入 ${Number(eagle.imported) || 0} · 已存在 ${Number(eagle.skipped) || 0} · 待导入 ${Number(eagle.pending) || 0}` : '';
    $('import-eagle-button').disabled = !items().length || !!activeJob() || activeEagle() || state.eagleBusy;
    $('import-eagle-button').textContent = activeEagle() || state.eagleBusy ? '正在导入…' : '导入 Eagle';
    $('import-eagle-button').title = activeJob() ? '搜集完成后可导入' : (state.eagleAvailable ? '' : '请先打开 Eagle；导入时会重新检查连接');
    if (state.manualFolderJobId !== string(job.id)) { $('manual-eagle-folder').value = ''; state.manualFolderJobId = string(job.id); }
    $('manual-eagle-folder').placeholder = eagle.folder_name ? `留空使用「${string(eagle.folder_name)}」` : '留空时按本次设计需求命名';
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
      return !query || [item.title, item.category, item.reason, item.source, ...list(item.tags)].map(string).join(' ').toLocaleLowerCase().includes(query);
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
    empty.querySelector('.empty-step-list').hidden = state.view === 'collection' || !!state.selectedJob || !!items().length;
  }
  function renderCard(item) {
    const card = node('article', 'reference-card');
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
    imageWrap.append(node('span', 'card-category', item.category || '待分类'));
    const body = node('div', 'card-body');
    body.append(node('h3', 'card-title', item.title || '无标题参考'));
    const bottom = node('div', 'card-bottom');
    bottom.append(node('span', 'card-source', sourceLabels[item.source] || item.source || '外部来源'));
    if (list(item.tags).length) { bottom.append(node('span', 'separator'), node('span', 'card-tag', item.tags.slice(0, 2).join(' · '))); }
    body.append(bottom);
    open.append(imageWrap, body);
    const star = node('button', 'card-star', item.starred ? '★' : '☆');
    star.type = 'button';
    star.setAttribute('aria-label', item.starred ? '取消收藏' : '收藏参考');
    star.setAttribute('aria-pressed', item.starred ? 'true' : 'false');
    star.disabled = editingBusy();
    star.title = editingBusy() ? '任务完成后可收藏' : (item.starred ? '取消收藏' : '收藏参考');
    star.addEventListener('click', () => updateItem(item.id, {starred: !item.starred}, star));
    card.append(open, star);
    return card;
  }
  function renderGallery() {
    const all = items();
    $('library-count').textContent = state.view === 'collection' ? `${Number(state.collectionData?.folder?.total_count ?? state.collectionData?.folder?.image_count) || all.length} 张素材` : `${all.length} 张参考`;
    $('favorites-count').textContent = string(all.filter(item => item.starred).length);
    const filtered = filteredItems();
    $('filtered-count').textContent = all.length ? `显示 ${filtered.length} / ${all.length} 张` : '';
    $('reset-filters').hidden = !($('library-search').value || $('source-filter').value || $('category-filter').value || $('tag-filter').value || state.favorites);
    $('image-grid').replaceChildren(...filtered.map(renderCard));
    renderEmpty(filtered);
    $('export-button').disabled = state.view !== 'job' || !state.selectedId || !all.length;
    if (state.view === 'job' && state.selectedId) { $('zip-link').href = jobUrl(state.selectedId, '/export.zip'); $('manifest-link').href = jobUrl(state.selectedId, '/manifest.json'); }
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
    if (view === 'collection' && 'category' in changes) return;
    if (view !== 'collection' && !jobId) return;
    if (button) button.disabled = true;
    try {
      const endpoint = view === 'collection' ? `/api/eagle/items/${encodeURIComponent(id)}` : jobUrl(jobId, `/items/${encodeURIComponent(id)}`);
      const body = view === 'collection' ? {...changes, library_key: state.collectionData?.library_key || state.libraryKey} : changes;
      const updated = await api(endpoint, {method: 'PATCH', body: JSON.stringify(body)});
      if (view !== state.view || (view === 'collection' ? collectionId !== state.collectionId : jobId !== state.selectedId)) return;
      const index = items().findIndex(item => string(item.id) === string(id));
      if (index !== -1) { const storage = view === 'collection' ? state.collectionData.items : state.selectedJob.items; storage[index] = {...storage[index], ...(updated.item || updated)}; }
      if (view === 'collection') renderCollectionView(); else renderJob();
      if ('category' in changes) toast('分类已保存');
    } catch (error) { toast(`保存失败：${error.message}`); }
    finally { if (button) button.disabled = false; }
  }
  function selectedItem() { return items().find(item => string(item.id) === state.selectedItemId); }
  function renderDetail() {
    const item = selectedItem();
    if (!item) { $('detail-dialog').close(); return; }
    const url = imageUrl(item);
    $('detail-image').src = url || '';
    $('detail-image').alt = string(item.title);
    $('detail-source').textContent = sourceLabels[item.source] || string(item.source);
    $('detail-title').textContent = string(item.title) || '无标题参考';
    $('detail-tags').replaceChildren(...list(item.tags).map(tag => node('span', '', tag)));
    const collectionView = state.view === 'collection';
    const noAnalysis = !collectionView && (state.selectedJob?.ai_mode === 'none' || ['none', 'skipped'].includes(item.analysis_status));
    $('detail-reason').textContent = string(item.reason) || (collectionView ? '这张素材保存在 Eagle 中，尚未记录参考理由。' : (noAnalysis ? '本次仅搜集图片，未进行 AI 分析。可以查看原始来源并手动分类。' : (activeJob() ? '正在整理这张参考的内容。' : '这张图片尚未完成 AI 分析，可以查看原始来源并手动分类。')));
    $('detail-category-field').hidden = collectionView;
    $('detail-job-edit-note').hidden = collectionView;
    $('detail-collection-category').hidden = !collectionView;
    $('detail-collection-category').textContent = item.category ? `分类：${string(item.category)}` : '可在 Eagle 中调整素材归类';
    if (document.activeElement !== $('detail-category')) $('detail-category').value = string(item.category);
    $('detail-palette').replaceChildren();
    const colors = list(item.palette).filter(color => /^#[0-9a-f]{6}$/i.test(string(color)) || /^#[0-9a-f]{3}$/i.test(string(color)));
    if (colors.length) {
      $('detail-palette').append(node('small', '', '画面配色'));
      colors.slice(0, 8).forEach(color => { const swatch = node('span'); swatch.style.backgroundColor = color; swatch.title = color; swatch.setAttribute('aria-label', color); $('detail-palette').append(swatch); });
    }
    const meta = [];
    if (item.width && item.height) meta.push(`${item.width} × ${item.height} px`);
    if (Number.isFinite(Number(item.score)) && item.score != null) meta.push(`相关度 ${Number(item.score).toFixed(1)}`);
    if (item.analysis_status === 'failed') meta.push('AI 分析未完成');
    if (noAnalysis) meta.push('仅搜集，未进行 AI 分类');
    if (editingBusy()) meta.push('任务完成后可收藏与编辑分类');
    $('detail-meta').textContent = meta.join(' · ');
    $('detail-star').textContent = collectionView ? (item.starred ? '★ Eagle 已收藏' : '☆ 收藏到 Eagle') : (item.starred ? '★ 本次已收藏' : '☆ 收藏到本次记录');
    $('detail-star').setAttribute('aria-pressed', item.starred ? 'true' : 'false');
    $('detail-star').disabled = editingBusy();
    $('detail-star').title = editingBusy() ? '任务完成后可收藏' : '';
    $('detail-category').disabled = editingBusy();
    $('save-category').disabled = editingBusy() || collectionView;
    $('save-category').title = editingBusy() ? '任务完成后可修改分类' : '';
    const original = safeUrl(item.source_url);
    $('detail-original').hidden = !original;
    if (original) $('detail-original').href = original; else $('detail-original').removeAttribute('href');
    $('detail-download').hidden = !url;
    if (url) { $('detail-download').href = url; $('detail-download').download = string(item.id) || 'reference'; } else $('detail-download').removeAttribute('href');
  }
  function openDetail(id) { state.selectedItemId = id; renderDetail(); $('detail-dialog').showModal(); }

  $('collect-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (state.loading) return;
    const target = $('eagle-target-select').value;
    const body = {brief: $('brief').value.trim(), keywords: splitKeywords($('keywords').value), sources: [...document.querySelectorAll('input[name="sources"]:checked')].map(input => input.value), limit: Number($('limit').value), ai_mode: $('ai-mode').value, source_urls: $('source-urls').value.split(/\n+/).map(url => url.trim()).filter(Boolean), pinterest_cookies: $('pinterest-cookies').value.trim(), eagle_import: $('eagle-import').checked, eagle_folder_name: target === '__new__' ? $('eagle-folder-name').value.trim() : '', eagle_folder_id: target === '__new__' ? '' : target, eagle_subfolder_id: target === '__new__' ? '' : $('eagle-subfolder-select').value, eagle_library_key: state.libraryKey};
    $('form-error').hidden = true;
    if (!body.sources.length) { $('form-error').textContent = '请至少选择一个搜索来源。'; $('form-error').hidden = false; return; }
    if (body.keywords.length > 12) { $('form-error').textContent = '每次最多补充 12 个搜索词。'; $('form-error').hidden = false; return; }
    if (body.source_urls.length > 10) { $('form-error').textContent = '每次最多补充 10 个 Behance 作品链接。'; $('form-error').hidden = false; return; }
    if (body.ai_mode === 'none' && !body.keywords.length && !body.source_urls.length) { $('form-error').textContent = '仅搜集模式请填写补充搜索词，或补充 Behance 作品链接。'; $('form-error').hidden = false; $('keywords').focus(); return; }
    const invalidUrl = body.source_urls.find(url => { try { const parsed = new URL(url); return !['http:', 'https:'].includes(parsed.protocol) || !['behance.net', 'www.behance.net'].includes(parsed.hostname) || !/^\/gallery\/\d+/.test(parsed.pathname); } catch (_) { return true; } });
    if (invalidUrl) { $('form-error').textContent = '请填写完整的 behance.net/gallery/… 作品链接，每行一个。'; $('form-error').hidden = false; return; }
    if (body.source_urls.length && !body.sources.includes('behance')) { $('form-error').textContent = '已填写 Behance 作品链接，请勾选 Behance 来源。'; $('form-error').hidden = false; return; }
    if (body.sources.includes('behance') && !body.source_urls.length) { $('form-error').textContent = 'Behance 目前通过作品链接导入，请补充作品链接。'; $('form-error').hidden = false; document.querySelector('#source-urls').closest('details').open = true; $('source-urls').focus(); return; }
    if (body.ai_mode === 'api' && !state.aiApiAvailable) { $('form-error').textContent = '请先配置模型 API，再开始搜集。'; $('form-error').hidden = false; $('ai-settings').open = true; $('api-base-url').focus(); return; }
    if (body.eagle_import && target === '__new__' && !body.eagle_folder_name) { $('form-error').textContent = '请为新项目合集填写一个名称。'; $('form-error').hidden = false; $('eagle-folder-name').focus(); return; }
    state.loading = true;
    $('submit-button').disabled = true;
    $('submit-button').querySelector('span').textContent = '创建搜集任务…';
    try {
      const job = await api('/api/jobs', {method: 'POST', body: JSON.stringify(body)});
      resetFilters();
      setJob(job, true);
      $('connection-error').hidden = true;
      rememberTarget();
      toast('搜集任务已开始，图片会陆续出现在搜集记录里');
      if (window.matchMedia('(max-width: 720px)').matches) $('library-title').scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (error) { $('form-error').textContent = error.message; $('form-error').hidden = false; }
    finally { state.loading = false; $('submit-button').disabled = false; $('submit-button').querySelector('span').textContent = '开始搜集参考'; }
  });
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
  $('refresh-button').addEventListener('click', async () => { $('refresh-button').disabled = true; try { await Promise.all([loadJobs(), loadStatus(), loadCollections()]); if (state.view === 'collection' && state.collectionId) await openCollection(state.collectionId); } catch (error) { toast(error.message); } finally { $('refresh-button').disabled = false; } });
  $('cancel-button').addEventListener('click', async () => {
    if (!state.selectedId || state.selectedJob?.status === 'syncing') return;
    $('cancel-button').disabled = true;
    try { setJob(await api(jobUrl(state.selectedId, '/cancel'), {method: 'POST', body: '{}'})); toast('已停止搜集，已保存的图片会保留'); }
    catch (error) { toast(error.message); }
    finally { $('cancel-button').disabled = false; }
  });
  ['source-filter', 'category-filter', 'tag-filter'].forEach(id => $(id).addEventListener('change', renderGallery));
  $('library-search').addEventListener('input', renderGallery);
  $('favorites-button').addEventListener('click', () => { state.favorites = !state.favorites; $('favorites-button').setAttribute('aria-pressed', state.favorites ? 'true' : 'false'); renderGallery(); });
  $('reset-filters').addEventListener('click', resetFilters);
  function renderAiHelp() {
    const mode = $('ai-mode').value;
    const available = mode === 'api' ? state.aiApiAvailable : state.aiAvailable;
    const detail = mode === 'api' ? state.aiApiDetail : state.aiDetail;
    $('ai-badge').textContent = mode === 'none' ? '仅搜集模式' : (mode === 'api' ? (available ? 'API 已配置' : 'API 待配置') : (available ? 'Codex 已连接' : 'Codex 未连接'));
    $('ai-badge').className = `ai-badge ${mode === 'none' || available ? 'ready' : 'unavailable'}`;
    $('ai-badge').title = detail;
    $('ai-help').textContent = mode === 'none' ? '按补充搜索词搜集图片；分类与参考理由可稍后手动整理。' : (mode === 'api' ? (available ? `使用 ${state.aiApiModel || '已配置模型'} 的 API，按接口计费用量分析图片。` : (detail || '请配置模型 API；保存后可理解需求并分析实际图片。')) : (available ? '使用本机 Codex 的登录与共享用量，根据图片整理分类。' : (detail || 'Codex 暂不可用，可选择其他整理方式。')));
  }
  function renderEagleHelp() {
    $('eagle-target-fields').hidden = !$('eagle-import').checked;
    const selectedSubfolder = $('eagle-subfolder-select').value;
    $('eagle-help').textContent = !$('eagle-import').checked ? '本次图片保留在搜集记录，也可稍后导入 Eagle。' : (!state.eagleAvailable ? 'Eagle 未连接；图片仍会保存，入库结果会在任务中提示。' : (selectedSubfolder ? '这批参考会全部追加到选定的主题子合集。' : '参考会追加到项目合集，并按 AI 分类整理到子合集。'));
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
  $('import-eagle-button').addEventListener('click', async () => {
    if (!state.selectedId || !items().length || activeJob() || activeEagle() || state.eagleBusy) return;
    const id = state.selectedId;
    const folderName = $('manual-eagle-folder').value.trim();
    state.eagleBusy = true;
    renderEagle();
    try {
      const result = await api(jobUrl(id, '/eagle'), {method: 'POST', body: JSON.stringify(folderName ? {folder_name: folderName} : {})});
      if (state.selectedId === id) { state.selectedJob.eagle = result; renderJob(); schedulePoll(); }
      toast(string(result.message) || 'Eagle 导入任务已提交');
    } catch (error) { toast(`导入未完成：${error.message}`); }
    finally { state.eagleBusy = false; renderJob(); }
  });
  $('ai-mode').addEventListener('change', renderAiHelp);
  $('export-button').addEventListener('click', () => { const open = $('export-options').hidden; $('export-options').hidden = !open; $('export-button').setAttribute('aria-expanded', open ? 'true' : 'false'); });
  document.addEventListener('click', event => { if (!event.target.closest('.export-menu')) { $('export-options').hidden = true; $('export-button').setAttribute('aria-expanded', 'false'); } });
  $('close-detail').addEventListener('click', () => $('detail-dialog').close());
  $('detail-dialog').addEventListener('click', event => { if (event.target === $('detail-dialog')) $('detail-dialog').close(); });
  $('detail-star').addEventListener('click', () => { const item = selectedItem(); if (item) updateItem(item.id, {starred: !item.starred}, $('detail-star')); });
  $('save-category').addEventListener('click', () => { const item = selectedItem(); const category = $('detail-category').value.trim(); if (item && category) updateItem(item.id, {category}, $('save-category')); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && jobNeedsPolling()) refreshSelected(); });

  Promise.allSettled([loadStatus(), loadJobs(true), loadAiSettings(), loadCollections()]).then(results => {
    results.forEach((result, index) => {
      if (result.status !== 'rejected') return;
      if (index === 0) { $('ai-badge').textContent = '连接待检查'; $('ai-badge').className = 'ai-badge unavailable'; }
      if (index === 2) { $('api-config-status').textContent = '读取失败'; settingsMessage(`无法读取配置：${result.reason.message}`, 'error'); return; }
      if (index === 3) return;
      $('connection-error').textContent = `无法连接工作台：${result.reason.message}。服务恢复后点击刷新。`;
      $('connection-error').hidden = false;
    });
  });
})();
