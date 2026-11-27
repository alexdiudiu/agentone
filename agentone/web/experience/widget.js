(() => {
  'use strict';
  const platform = new URL(document.currentScript.src).origin;
  window.AgentOne = Object.freeze({
    mount(target, {app, getSession}) {
      if (!(target instanceof Element) || !/^[0-9a-f-]{36}$/.test(app)
          || typeof getSession !== 'function') throw new TypeError('Invalid AgentOne Widget configuration');
      const frame = document.createElement('iframe');
      frame.title = 'AgentOne 聊天';
      frame.style.cssText = 'display:block;border:0;width:100%;min-height:460px';
      frame.referrerPolicy = 'no-referrer';
      // The document CSP still prevents native form submissions. The
      // sandbox permits the submit event used by the chat's fetch handler.
      frame.sandbox = 'allow-scripts allow-same-origin allow-forms allow-downloads';
      frame.src = platform + '/apps/' + app + '/widget';
      const status = document.createElement('p');
      status.setAttribute('role', 'status');
      status.textContent = '正在加载聊天…';
      const timer = setTimeout(() => {
        removeListener();
        status.textContent = '无法加载聊天，请检查应用允许的站点来源。';
      }, 15000);
      const removeListener = () => window.removeEventListener('message', receive);

      async function receive(event) {
        if (event.origin !== platform || event.source !== frame.contentWindow
            || event.data?.type !== 'agentone:ready') return;
        removeListener();
        try {
          const session = await getSession();
          frame.contentWindow?.postMessage({type: 'agentone:session', session}, platform);
          status.remove();
        } catch {
          status.textContent = '无法获取聊天会话，请重新打开。';
        } finally {
          clearTimeout(timer);
        }
      }
      window.addEventListener('message', receive);
      target.append(status, frame);
      return () => {
        clearTimeout(timer);
        removeListener();
        status.remove();
        frame.remove();
      };
    }
  });
})();
