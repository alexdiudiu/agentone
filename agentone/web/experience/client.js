'use strict';

const byId = id => document.getElementById(id);
const app = location.pathname.split('/')[2];
const status = byId('status');
let access;
let timer;
let busy = false;

async function request(path = '', message) {
  const response = await fetch(access.endpoint + path, {
    method: message === undefined ? 'GET' : 'POST',
    credentials: 'omit', cache: 'no-store',
    headers: {'Authorization': 'Bearer ' + access.token, 'Content-Type': 'application/json'},
    body: message === undefined ? undefined : JSON.stringify({input: message})
  });
  if (!response.ok) {
    const error = new Error(response.status === 401 ? '凭据已失效，请重新获取。' : '请求失败，请重试。');
    error.expired = response.status === 401;
    throw error;
  }
  return response.json();
}

function appendMessage(text) {
  const item = document.createElement('li');
  item.textContent = text;
  return item;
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
    return [appendMessage('你：' + turn.input), appendMessage('Agent：' + reply)];
  }));
  busy = payload.turns.some(turn => ['QUEUED', 'RUNNING', 'RECOVERING'].includes(turn.state));
  byId('send').querySelector('button').disabled = busy;
  status.textContent = busy ? '正在回复…' : '';
  if (busy) timer = setTimeout(() => refresh().catch(showError), 1800);
}

function showError(error) {
  status.textContent = error.message;
  if (error.expired) {
    access = undefined;
    byId('connect').hidden = false;
    byId('chat').hidden = true;
  } else {
    byId('send').querySelector('button').disabled = false;
  }
}

byId('connect').addEventListener('submit', async event => {
  event.preventDefault();
  const service = byId('service').value.trim();
  const session = byId('session').value.trim();
  const token = byId('token').value.trim();
  if (![service, session].every(id => /^[0-9a-f-]{36}$/.test(id)) || !token.startsWith('aou_')) {
    status.textContent = '请填写有效的服务 ID、会话 ID 和短期凭据。';
    return;
  }
  access = {endpoint: '/v1/endpoints/' + service + '/sessions/' + session, token};
  try {
    await refresh();
    byId('token').value = '';
    byId('connect').hidden = true;
    byId('chat').hidden = false;
  } catch (error) {
    access = undefined;
    showError(error);
  }
});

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
