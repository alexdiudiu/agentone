'use strict';

const byId = id => document.getElementById(id);
const app = location.pathname.split('/')[2];
const status = byId('status');
let access;
let timer;
let busy = false;
let uploading = false;
let activeTurn;
let streamController;
let streamRetry;
let eventCursor = 0;
let streamingEnabled = false;
const partialReplies = new Map();
const widgetOrigins = document.body.dataset.widgetOrigins
  ? JSON.parse(document.body.dataset.widgetOrigins) : null;

async function request(path = '', message, binary = false, jsonBody) {
  const response = await fetch(access.endpoint + path, {
    method: message === undefined && jsonBody === undefined ? 'GET' : 'POST',
    credentials: 'omit', cache: 'no-store',
    headers: {
      'Authorization': 'Bearer ' + access.token, 'Content-Type': 'application/json',
      ...(access.origin ? {'X-AgentOne-Widget-Origin': access.origin} : {})
    },
    body: jsonBody !== undefined ? JSON.stringify(jsonBody)
      : message === undefined ? undefined : JSON.stringify({input: message})
  });
  if (!response.ok) {
    let message = response.status === 401 ? '凭据已失效，请重新获取。' : '请求失败，请重试。';
    if (path === '/files' && response.status === 409) {
      const detail = await response.json().catch(() => ({}));
      message = {
        'file name already exists': '同名文件已存在，请修改保存文件名。',
        'wait for the active turn before uploading': '请等待当前回复结束后上传。',
        'file quota exceeded': '会话文件数量已达上限。',
        'workspace quota exceeded': '会话文件总大小已达上限。',
        'session is closed': '会话已关闭。',
      }[detail.error] || message;
    }
    const error = new Error(message);
    error.expired = response.status === 401;
    throw error;
  }
  return binary ? response.blob() : response.json();
}

function appendMessage(text) {
  const item = document.createElement('li');
  item.textContent = text;
  return item;
}

async function showArtifacts() {
  const {items} = await request('/files');
  const list = byId('artifact-list');
  list.replaceChildren(...items.map(file => {
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '下载 ' + file.name;
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        const data = await request('/files/' + encodeURIComponent(file.name), undefined, true);
        const url = URL.createObjectURL(data);
        const link = document.createElement('a');
        link.href = url;
        link.download = file.name;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (error) {
        showError(error);
      } finally {
        button.disabled = false;
      }
    });
    item.append(button);
    return item;
  }));
  byId('artifacts').hidden = items.length === 0;
}

async function refresh() {
  clearTimeout(timer);
  const expectedAccess = access;
  const payload = await request();
  if (access !== expectedAccess) return;
  if (payload.session.application_id !== app) throw Error('凭据与当前应用不匹配。');
  streamingEnabled = payload.profile.streaming === true;
  if (!streamingEnabled) streamController?.abort();
  byId('title').textContent = payload.profile.title || '应用体验';
  byId('welcome').textContent = payload.profile.welcome || '';
  byId('welcome').hidden = !payload.profile.welcome;
  byId('messages').replaceChildren(...payload.turns.flatMap(turn => {
    const running = ['QUEUED', 'RUNNING', 'RECOVERING'].includes(turn.state);
    if (!running) partialReplies.delete(turn.id);
    const reply = turn.assistant_message || (running && partialReplies.get(turn.id))
      || (turn.state === 'FAILED' ? '执行失败' : turn.state);
    const messages = [appendMessage('你：' + turn.input), appendMessage('Agent：' + reply)];
    if (turn.sources?.length) {
      messages.push(appendMessage('检索来源：\n' + turn.sources.map(source =>
        source.title + ' · v' + source.version + ' · 第 ' + source.paragraph + ' 段').join('\n')));
    }
    return messages;
  }));
  activeTurn = payload.turns.find(turn => ['QUEUED', 'RUNNING', 'RECOVERING'].includes(turn.state))?.id;
  busy = Boolean(activeTurn);
  byId('stop').hidden = !busy;
  byId('send').querySelector('button').disabled = busy || uploading;
  byId('upload').hidden = payload.profile.uploads !== true;
  byId('upload').querySelector('button').disabled = busy || uploading;
  status.textContent = busy ? '正在回复…' : '';
  if (busy) timer = setTimeout(() => refresh().catch(showError), 1800);
  if (streamingEnabled && !streamController && !streamRetry) watchEvents(access);
  if (!payload.profile.files) byId('artifacts').hidden = true;
  else if (!busy) await showArtifacts();
}

function showError(error) {
  status.textContent = error.message;
  if (error.expired) {
    streamController?.abort();
    clearTimeout(streamRetry);
    clearTimeout(timer);
    access = undefined;
    byId('connect').hidden = Boolean(widgetOrigins);
    byId('chat').hidden = true;
  } else {
    byId('send').querySelector('button').disabled = false;
  }
}

async function watchEvents(sessionAccess) {
  if (access !== sessionAccess || !streamingEnabled
      || (streamController && !streamController.signal.aborted)) return;
  const controller = new AbortController();
  streamController = controller;
  try {
    const response = await fetch(sessionAccess.endpoint + '/events', {
      credentials: 'omit', cache: 'no-store', signal: controller.signal,
      headers: {
        'Authorization': 'Bearer ' + sessionAccess.token,
        'Last-Event-ID': String(eventCursor),
        ...(sessionAccess.origin ? {'X-AgentOne-Widget-Origin': sessionAccess.origin} : {})
      }
    });
    if (response.status === 401) {
      const error = new Error('凭据已失效，请重新获取。');
      error.expired = true;
      showError(error);
      return;
    }
    if (!response.ok || !response.body) throw Error('event stream unavailable');
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (access === sessionAccess && !controller.signal.aborted) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      if (buffer.length > 131072) throw Error('event stream exceeds limit');
      let boundary;
      let changed = false;
      while ((boundary = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const lines = frame.split('\n');
        if (lines.includes('event: polling')) {
          streamingEnabled = false;
          return;
        }
        if (lines.includes('event: revoked')) {
          const error = new Error('凭据已失效，请重新获取。');
          error.expired = true;
          showError(error);
          return;
        }
        const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trim()).join('\n');
        if (!data) continue;
        const event = JSON.parse(data);
        if (!Number.isSafeInteger(event.id) || event.id <= eventCursor) continue;
        if (event.stage === 'model_text_delta' && typeof event.text === 'string') {
          partialReplies.set(event.turn_id,
            ((partialReplies.get(event.turn_id) || '') + event.text).slice(0, 128000));
        }
        eventCursor = event.id;
        changed = true;
      }
      if (changed) await refresh();
    }
  } catch (error) {
    // Polling continues during reconnects and with older platform versions.
    if (error.name !== 'AbortError' && busy) refresh().catch(showError);
  } finally {
    controller.abort();
    if (streamController === controller) streamController = undefined;
    if (access === sessionAccess && streamingEnabled) {
      streamRetry = setTimeout(() => {
        streamRetry = undefined;
        watchEvents(sessionAccess);
      }, 1500);
    }
  }
}

async function connect({service, session, token}, origin) {
  const tokenPattern = origin ? /^aow_[A-Za-z0-9_-]{43}$/ : /^aou_[A-Za-z0-9_-]{43}$/;
  if (![service, session].every(id => typeof id === 'string' && /^[0-9a-f-]{36}$/.test(id))
      || typeof token !== 'string' || !tokenPattern.test(token)) {
    status.textContent = '请提供有效的服务 ID、会话 ID 和短期凭据。';
    return;
  }
  streamController?.abort();
  clearTimeout(streamRetry);
  eventCursor = 0;
  partialReplies.clear();
  access = {endpoint: '/v1/endpoints/' + service + '/sessions/' + session, token, origin};
  try {
    await refresh();
    byId('token').value = '';
    byId('connect').hidden = true;
    byId('chat').hidden = false;
    watchEvents(access);
  } catch (error) {
    access = undefined;
    showError(error);
  }
}

if (widgetOrigins) {
  byId('connect').hidden = true;
  document.body.classList.add('embedded');
  status.textContent = '正在连接会话…';
  function receive(event) {
    if (window.parent === window || event.source !== window.parent
        || !widgetOrigins.includes(event.origin) || event.data?.type !== 'agentone:session') return;
    window.removeEventListener('message', receive);
    connect(event.data.session || {}, event.origin);
  }
  window.addEventListener('message', receive);
  if (window.parent !== window) {
    for (const origin of widgetOrigins) window.parent.postMessage({type: 'agentone:ready'}, origin);
  }
} else {
  byId('connect').addEventListener('submit', event => {
    event.preventDefault();
    connect({
      service: byId('service').value.trim(), session: byId('session').value.trim(),
      token: byId('token').value.trim()
    });
  });
}

byId('send').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || uploading) return;
  const field = byId('input');
  if (!field.value.trim()) return;
  event.currentTarget.querySelector('button').disabled = true;
  try {
    await request('/turns', field.value);
    field.value = '';
    await refresh();
  } catch (error) { showError(error); }
});

byId('stop').addEventListener('click', async () => {
  if (!activeTurn) return;
  byId('stop').disabled = true;
  try {
    await request('/turns/' + activeTurn + '/cancel', '');
    await refresh();
  } catch (error) {
    showError(error);
  } finally {
    byId('stop').disabled = false;
  }
});


byId('upload-file').addEventListener('change', () => {
  byId('upload-name').value = byId('upload-file').files[0]?.name || '';
});

byId('upload').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || uploading) return;
  const file = byId('upload-file').files[0];
  if (!file || file.size > 524288) {
    byId('upload-status').textContent = '请选择不超过 512 KiB 的文件。';
    return;
  }
  uploading = true;
  byId('upload').querySelector('button').disabled = true;
  byId('send').querySelector('button').disabled = true;
  byId('upload-status').textContent = '正在上传…';
  try {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 8192) {
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
    }
    await request('/files', undefined, false, {
      name: byId('upload-name').value, content_b64: btoa(binary),
    });
    byId('upload-status').textContent = '上传完成。';
    byId('upload-file').value = '';
    byId('upload-name').value = '';
  } catch (error) {
    byId('upload-status').textContent = error.message;
    if (error.expired) showError(error);
  } finally {
    uploading = false;
    byId('upload').querySelector('button').disabled = busy;
    byId('send').querySelector('button').disabled = busy;
  }
});
