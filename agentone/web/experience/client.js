'use strict';

const byId = id => document.getElementById(id);
const app = location.pathname.split('/')[2];
const status = byId('status');
let access;
let timer;
let busy = false;
let activeTurn;
const widgetOrigins = document.body.dataset.widgetOrigins
  ? JSON.parse(document.body.dataset.widgetOrigins) : null;

async function request(path = '', message, binary = false) {
  const response = await fetch(access.endpoint + path, {
    method: message === undefined ? 'GET' : 'POST',
    credentials: 'omit', cache: 'no-store',
    headers: {
      'Authorization': 'Bearer ' + access.token, 'Content-Type': 'application/json',
      ...(access.origin ? {'X-AgentOne-Widget-Origin': access.origin} : {})
    },
    body: message === undefined ? undefined : JSON.stringify({input: message})
  });
  if (!response.ok) {
    const error = new Error(response.status === 401 ? '凭据已失效，请重新获取。' : '请求失败，请重试。');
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
  const payload = await request();
  if (payload.session.application_id !== app) throw Error('凭据与当前应用不匹配。');
  byId('title').textContent = payload.profile.title || '应用体验';
  byId('welcome').textContent = payload.profile.welcome || '';
  byId('welcome').hidden = !payload.profile.welcome;
  byId('messages').replaceChildren(...payload.turns.flatMap(turn => {
    const reply = turn.assistant_message || (turn.state === 'FAILED' ? '执行失败' : turn.state);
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
  byId('send').querySelector('button').disabled = busy;
  status.textContent = busy ? '正在回复…' : '';
  if (busy) timer = setTimeout(() => refresh().catch(showError), 1800);
  if (!payload.profile.files) byId('artifacts').hidden = true;
  else if (!busy) await showArtifacts();
}

function showError(error) {
  status.textContent = error.message;
  if (error.expired) {
    access = undefined;
    byId('connect').hidden = Boolean(widgetOrigins);
    byId('chat').hidden = true;
  } else {
    byId('send').querySelector('button').disabled = false;
  }
}

async function connect({service, session, token}, origin) {
  const tokenPattern = origin ? /^aow_[A-Za-z0-9_-]{43}$/ : /^aou_[A-Za-z0-9_-]{43}$/;
  if (![service, session].every(id => typeof id === 'string' && /^[0-9a-f-]{36}$/.test(id))
      || typeof token !== 'string' || !tokenPattern.test(token)) {
    status.textContent = '请提供有效的服务 ID、会话 ID 和短期凭据。';
    return;
  }
  access = {endpoint: '/v1/endpoints/' + service + '/sessions/' + session, token, origin};
  try {
    await refresh();
    byId('token').value = '';
    byId('connect').hidden = true;
    byId('chat').hidden = false;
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
  if (busy) return;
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
