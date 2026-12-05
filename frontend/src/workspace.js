export const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon = name => `<i class="ti ti-${name}" aria-hidden="true"></i>`;
const presets = [
  ['General Purpose','Create a VM from scratch.','box','indigo','I need a virtual machine for '],
  ['Ubuntu Server','Start with a Linux server.','terminal-2','rose','I need an Ubuntu VM for '],
  ['Windows Server','Start with Windows Server.','brand-windows','teal','I need a Windows Server VM for '],
  ['Developer VM','Set up a space to build and test.','code','gold','I need a development VM for ']
];
const areas = [['workspace','home','Home'],['chats','message-circle','Conversations'],['instances','server','Instances']];
const paths = id => '/chats/' + encodeURIComponent(id);
const human = key => ({'disk_gb':'Storage','operating_system':'Operating system','compute_size':'Compute size'}[key] ?? key.replaceAll('_',' '));

export function describeLaunch(reply) {
  if (reply.launch_status === 'accepted' && reply.resource_id) {
    if (reply.simulated === true) return ['Simulated launch accepted', 'Test resource ID: ' + reply.resource_id + '. No cloud VM was launched.'];
    return ['Launch request accepted', 'Resource ID: ' + reply.resource_id + '. Check Instances for its current status.'];
  }
  if (reply.launch_status === 'not_configured') return ['Plan approved', 'No instance was launched. Cloud provisioning is not enabled in this environment.'];
  return ['Plan approved', 'Launch status is not confirmed.'];
}

export function followup(pending, action, value) {
  if (!pending?.interrupt_id) throw Error('No pending reply.');
  if (pending.type === 'missing_detail' && action === 'clarify') return {action, interrupt_id: pending.interrupt_id, message: value};
  if (pending.type === 'approval' && action === 'change') return {action, interrupt_id: pending.interrupt_id, changes: value};
  if (pending.type === 'approval' && action === 'approve') return {action, interrupt_id: pending.interrupt_id};
  throw Error('That action does not match the latest reply.');
}

function plan(reply) {
  return `<dl class="workspace-specs">${Object.entries(reply.plan ?? {}).map(([key,value]) =>
    `<div><dt>${esc(human(key))}</dt><dd>${esc(value)}${key === 'disk_gb' && value != null ? ' GB' : ''}</dd></div>`).join('')}</dl>`;
}

function compose(action, label, button, draft = '') {
  return `<form class="composer" data-action="${action}">
    <label for="workspace-message">${label}</label>
    <textarea id="workspace-message" name="message" rows="3" maxlength="8000" required>${esc(draft)}</textarea>
    <button class="button gold" type="submit">${button} ${icon('arrow-right')}</button>
  </form>`;
}

export function mountWorkspace(node, route, identity, api, state, changeRoute, signOut) {
  let active = true;
  const chatId = route.startsWith('chat/') ? route.slice(5) : '';
  const current = chatId ? 'chats' : route;
  node.innerHTML = `<div class="wc"><aside class="workspace-nav">
    <a class="wordmark" href="#workspace"><span class="brand-icon">${icon('box')}</span>UniCompute</a>
    <nav aria-label="Workspace navigation">${areas.map(([href,i,label]) =>
      `<a href="#${href}" ${href === current ? 'aria-current="page"' : ''}>${icon(i)} ${label}</a>`).join('')}</nav>
    <div class="account-line"><span title="${esc(identity.email)}">${esc(identity.email ?? 'Signed in')}</span><button type="button" data-action="logout">${icon('logout')} Sign out</button></div>
  </aside><main id="main" class="workspace-content" tabindex="-1"><p class="workspace-notice" role="status" hidden></p><div class="workspace-body"></div></main></div>`;
  const body = node.querySelector('.workspace-body');
  const notice = node.querySelector('.workspace-notice');
  let locked = false;
  function announce(message) { if (active) { notice.textContent = message; notice.hidden = !message; } }
  function fail(error) {
    if (!active) return;
    if (!api.signedIn()) { signOut('Your session expired. Sign in to continue.'); return; }
    announce(error.message);
  }
  function busy(value) {
    locked = value;
    if (active) {
      body.setAttribute('aria-busy', value ? 'true' : 'false');
      for (const button of node.querySelectorAll('button')) button.disabled = value;
    }
  }

  function list(chats) {
    if (!chats.length) return `<div class="workspace-empty">${icon('folder')}<h3>No conversations yet</h3><p>Start with a VM request. You can come back to it here.</p></div>`;
    return `<ul class="workspace-list">${chats.map(c => `<li><a href="#chat/${encodeURIComponent(c.id)}">${icon('message-circle')} <span>${esc(c.title)}</span>${icon('chevron-right')}</a></li>`).join('')}</ul>`;
  }
  async function loadList() {
    try {
      const chats = await api.request('/chats');
      if (active) body.querySelector('.workspace-chats').innerHTML = list(chats);
    } catch (error) {
      if (active) {
        body.querySelector('.workspace-chats').innerHTML = '<p>Conversations could not be loaded.</p><button type="button" class="button quiet" data-action="reload-list">Retry</button>';
        fail(error);
      }
    }
  }

  function home(draft = '') {
    body.innerHTML = `<header><h1>Home</h1><p>What do you want to build today?</p></header>
      <section><h2>Create a Project</h2><div class="workspace-presets">${presets.map(([title,desc,i,color],index) =>
        `<button class="preset preset-${color}" type="button" data-action="preset" data-index="${index}">
          <span class="preset-icon">${icon(i)}</span><strong>${title}</strong><span>${desc}</span></button>`).join('')}</div></section>
      <section class="workspace-panel">${compose('start', 'Describe the VM you need', 'Start conversation', draft)}</section>
      <section><h2>Recent Projects</h2><div class="workspace-chats"><p>Loading conversations…</p></div></section>`;
    void loadList();
  }

  let pending;
  async function history() {
    body.innerHTML = '<header><h1>VM conversation</h1><a href="#chats">Back to conversations</a></header><p>Loading conversation…</p>';
    try {
      const data = await api.request(paths(chatId));
      if (!active) return;
      const latest = data.latest_reply ?? state.replies.get(chatId);
      pending = data.pending ?? (state.approvalRetry?.chatId === chatId ? state.approvalRetry.pending : null);
      body.innerHTML = `<header><h1>VM conversation</h1><a href="#chats">Back to conversations</a></header>
      <ol class="transcript" aria-label="Conversation history">${data.messages.map(m =>
        `<li class="from-${m.role === 'user' ? 'user' : 'agent'}"><strong>${m.role === 'user' ? 'You' : 'UniCompute'}</strong><p>${esc(m.content)}</p></li>`).join('')}</ol>
      ${renderReply(pending, latest)}`;
      if (locked) busy(true);
    } catch (error) {
      if (active) {
        body.innerHTML = '<header><h1>VM conversation</h1><a href="#chats">Back to conversations</a></header><button class="button quiet" type="button" data-action="reload-chat">Reload conversation</button>';
        fail(error);
      }
    }
  }
  function renderReply(next, latest) {
    if (next?.type === 'missing_detail') return `<section class="workspace-panel"><h2>One more detail</h2><p>${esc(next.question)}</p>${compose('clarify','Your reply','Send reply')}</section>`;
    if (next?.type === 'approval') return `<section class="workspace-panel"><h2>Review your VM plan</h2><p>${esc(next.question)}</p>${plan(next)}
      <p>Approval may submit this plan for launch if provisioning is enabled.</p>
      <button type="button" class="button gold" data-action="approve">${state.approvalRetry?.chatId === chatId ? 'Retry same approval' : 'Approve plan'}</button>
      ${state.approvalRetry?.chatId === chatId ? '' : compose('change','Request a change','Send revision')}</section>`;
    if (latest?.type === 'approved') {
      const [title, message] = describeLaunch(latest);
      return `<section class="workspace-panel"><h2>${esc(title)}</h2><p>${esc(message)}</p>${plan(latest)}<a href="#instances">View instances</a></section>`;
    }
    return '<section class="workspace-panel"><p>No pending actions for this conversation.</p><a href="#workspace">Start a new request</a></section>';
  }

  async function loadInstances() {
    body.innerHTML = '<header><h1>Instances</h1><p>Manage instances in your account.</p></header><p>Loading instances…</p>';
    let items;
    try { items = await api.request('/instances'); }
    catch (error) {
      if (!active) return;
      if (error.status === 503) {
        body.innerHTML = '<header><h1>Instances</h1><p>Instance management is unavailable in this environment.</p></header><button type="button" class="button quiet" data-action="reload-instances">Retry</button>';
      } else {
        body.innerHTML = '<header><h1>Instances</h1></header><button type="button" class="button quiet" data-action="reload-instances">Retry</button>';
        fail(error);
      }
      return;
    }
    if (!active) return;
    body.innerHTML = `<header><h1>Instances</h1><button type="button" class="button quiet" data-action="reload-instances">Refresh</button></header>
      ${items.length ? `<ul class="workspace-list instance-list">${items.map(item => {
        const status = String(item.status).toLowerCase();
        const actions = status === 'running' ? ['stop','reboot','terminate'] : status === 'stopped' ? ['start','terminate'] : [];
        return `<li><div><strong>${esc(item.name)}</strong><p>${esc(item.region)} · ${esc(item.status)}${item.simulated === true ? ' · Simulated (no cloud VM)' : ''}</p></div>
          <div>${actions.map(action => `<button type="button" class="button quiet small" data-action="instance" data-id="${esc(item.id)}" data-operation="${action}">${action}</button>`).join('')}</div></li>`;
      }).join('')}</ul>` : '<p>No instances in this account.</p>'}`;
    if (locked) busy(true);
  }

  async function perform(action, value, button) {
    if (locked) return;
    announce('');
    if (action === 'preset') {
      const input = body.querySelector('textarea');
      input.value = presets[Number(button.dataset.index)][4];
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
      return;
    }
    if (action === 'reload-list') return loadList();
    if (action === 'reload-chat') return history();
    if (action === 'reload-instances') return loadInstances();
    if (['start','change','clarify'].includes(action) && !value) {
      announce('Enter a message before sending.');
      return;
    }
    if (action === 'instance' && !window.confirm(`Submit a request to ${button.dataset.operation} this instance?`)) return;
    busy(true);
    try {
      if (action === 'logout') {
        let message = 'Signed out.';
        try { await api.logout(); }
        catch { message = 'Signed out in this tab. Server-side sign-out could not be confirmed.'; }
        signOut(message);
      } else if (action === 'start') {
        const reply = await api.request('/chats','POST',{message:value});
        if (active) {
          state.replies.set(reply.chat_id, reply);
          changeRoute('chat/' + reply.chat_id);
        }
      } else if (action === 'instance') {
        await api.request('/instances/' + encodeURIComponent(button.dataset.id) + '/actions','POST',{action:button.dataset.operation});
        await loadInstances();
        announce('Instance action accepted. Refresh to check its status.');
      } else {
        const payload = followup(pending, action, value);
        const reply = await api.request(paths(chatId) + '/messages','POST',payload);
        if (!active) return;
        state.replies.set(chatId,reply);
        if (state.approvalRetry?.chatId === chatId) state.approvalRetry = null;
        await history();
      }
    } catch (error) {
      if (action === 'approve' && active && (error.status === 503 || error.status === 0)) {
        state.approvalRetry = {chatId,pending};
        button.textContent = 'Retry same approval';
        body.querySelector('form[data-action="change"]')?.remove();
        announce('Approval outcome not confirmed. Retry the same approval; do not start a new request.');
      } else if (error.status === 409 && chatId) {
        if (state.approvalRetry?.chatId === chatId) state.approvalRetry = null;
        await history();
        announce('This reply is no longer current. The conversation was refreshed.');
      } else fail(error);
    } finally { busy(false); }
  }
  function click(event) {
    const button = event.target.closest('button[data-action]');
    if (button) void perform(button.dataset.action, undefined, button);
  }
  function submit(event) {
    const form = event.target.closest('form[data-action]');
    if (!form) return;
    event.preventDefault();
    void perform(form.dataset.action, form.elements.message.value.trim());
  }
  node.addEventListener('click', click);
  node.addEventListener('submit', submit);
  if (chatId) void history();
  else if (current === 'instances') void loadInstances();
  else if (current === 'chats') {
    body.innerHTML = '<header><h1>Conversations</h1><a href="#workspace">New request</a></header><div class="workspace-chats"><p>Loading conversations…</p></div>';
    void loadList();
  } else home();
  return () => {
    active = false;
    node.removeEventListener('click', click);
    node.removeEventListener('submit', submit);
  };
}
