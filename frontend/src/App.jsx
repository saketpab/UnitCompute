import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, authSession } from './api';

function Icon({ name }) {
  const paths = {
    home: <><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/></>,
    server: <><rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.01M7 17.5h.01M11 6.5h6M11 17.5h6"/></>,
    bot: <><rect x="4" y="7" width="16" height="13" rx="3"/><path d="M12 3v4M8 12h.01M16 12h.01M9 16h6"/></>,
    chart: <><path d="M3 3v18h18M7 14l4-4 4 3 6-7"/></>,
    settings: <> <circle cx="12.4" cy="13.1" r="2"/><path d="m17.4 14 .1.1 1.4 1.1-1.4 2.4-1.7-.6a8 8 0 0 1-1.7 1l-.3 1.8H11l-.3-1.8A8 8 0 0 1 9 17l-1.7.6-1.4-2.4 1.4-1.1a7 7 0 0 1 0-2L5.9 11l1.4-2.4 1.7.6a8 8 0 0 1 1.7-1l.3-1.8h2.8l.3 1.8a8 8 0 0 1 1.7 1l1.7-.6 1.4 2.4-1.4 1.1a7 7 0 0 1 0 2Z"/></>,
    plus: <path d="M12 5v14M5 12h14"/>,
    send: <><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></>,
    refresh: <><path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.6 9a7 7 0 0 1 11.8-2L20 12M4 12l2.6 5a7 7 0 0 0 11.8-2"/></>,
    hexagon3: <><path d="m12 21.5-8.2-4.75v-9.5L12 2.5l8.2 4.75v9.5zm0 0V12m0 0 8.2-4.75M12 12 3.8 7.25"/></>,
    cube: <><path d="m12 2 9 5v10l-9 5-9-5V7l9-5Z"/><path d="m3 7 9 5 9-5M12 12v10"/></>,
  };

  return (
    <svg 
      viewBox="0 0 24 24" 
      aria-hidden="true" 
      fill="none" 
      stroke="currentColor" 
      strokeWidth="1.7" 
      strokeLinecap="round" 
      strokeLinejoin="round"
    >
      {paths[name] || paths.server}
    </svg>
  );
}

function Sidebar({ page, setPage, onLogout }) {
  const links = [
    ['Home', 'home'],
    ['VM Dashboard', 'server'],
    ['Agent Creation', 'bot'],
    ['Usage Statistics', 'chart'],
    ['Settings', 'settings']
  ];

  return (
    <aside className="uc-sidebar">
      <div className="uc-brand">
        <span className="uc-brand-mark"><Icon name="hexagon3"/></span>
        <span>UniCompute</span>
      </div>
      <div className="uc-nav-label">WORKSPACE</div>
      <nav>
        {links.map(([label, icon]) => (
          <button 
            key={label} 
            className={`uc-nav ${page === label ? 'active' : ''}`} 
            onClick={() => setPage(label)}
          >
            <Icon name={icon}/>
            <span>{label}</span>
          </button>
        ))}
      </nav>
      {onLogout && <button className="uc-logout" onClick={onLogout}>Sign out</button>}
    </aside>
  );
}

function Status({ value }) {
  const normalized = (value || 'unknown').toLowerCase();
  return (
    <span className={`uc-status ${normalized.replaceAll(' ', '-')}`}>
      {value || 'Unknown'}
    </span>
  );
}

function Home({ instances, setPage, setChatPrompt }) {
  const recent = instances.slice(0, 5);
  
  const createOptions = [
    { label: 'Create New', tone: 'white', prompt: 'I want to create a virtual machine. Help me choose an appropriate configuration.' },
    { label: 'Ubuntu Server', tone: 'pink', prompt: 'Create an Ubuntu Server virtual machine. Ask me for any missing configuration details.' },
    { label: 'Windows Server', tone: 'green', prompt: 'Create a Windows Server 2022 virtual machine. Ask me for any missing configuration details.' },
    { label: 'Developer Box', tone: 'gold', prompt: 'Create a developer workstation virtual machine suitable for software development. Ask me for any missing configuration details.' },
  ];

  const startCreate = prompt => { 
    setChatPrompt(prompt); 
    setPage('Agent Creation'); 
  };

  return (
    <div className="uc-home-page">
      <h1 className="uc-home-title">Create a New Virtual Machine</h1>
      
      <div className="uc-home-options">
        {createOptions.map(option => (
          <button 
            className="uc-home-option" 
            key={option.label} 
            onClick={() => startCreate(option.prompt)}
          >
            <span className={`uc-home-cube tile-${option.tone}`}><Icon name="cube"/></span>
            <span>{option.label}</span>
          </button>
        ))}
      </div>

      <div className="uc-home-section-head">
        <h2>Recent Projects</h2>
        <button onClick={() => setPage('VM Dashboard')}>View all <span>→</span></button>
      </div>

      {recent.length ? (
        <div className="uc-home-project-grid">
          {recent.map((vm, index) => (
            <button 
              className="uc-home-project" 
              key={vm.id} 
              onClick={() => setPage('VM Dashboard')} 
              title={`View ${vm.name || vm.id}`}
            >
              <span className={`uc-home-project-dot ${vm.status === 'running' ? 'is-running' : ''}`}/>
              <span className={`uc-home-cube small tile-${['white', 'pink', 'green', 'gold', 'white'][index]}`}><Icon name="cube"/></span>
              <span className="uc-home-project-name">{vm.name || vm.aws_instance_id || vm.id}</span>
            </button>
          ))}
        </div>
      ) : (
        <div className="uc-home-empty">
          <div className="uc-home-empty-mark"><Icon name="hexagon3"/></div>
          <strong>No recent projects yet</strong>
          <p>Virtual machines you create will appear here</p>
          <button onClick={() => startCreate(createOptions[0].prompt)}>Create your first VM <span>→</span></button>
        </div>
      )}
    </div>
  );
}

function InstanceTable({ instances, onAction, compact = false }) {
  return (
    <div className="uc-table-wrap">
      <table className="uc-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Region</th>
            <th>Status</th>
            {!compact && (
              <>
                <th>Specifications</th>
                <th>Resource ID</th>
                <th>Actions</th>
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {instances.map(vm => (
            <tr key={vm.id}>
              <td>
                <strong>{vm.name}</strong>
                <small>EC2 virtual machine</small>
              </td>
              <td>{vm.region}</td>
              <td><Status value={vm.status}/></td>
              {!compact && (
                <>
                  <td>
                    {vm.operating_system || '—'}
                    {vm.vcpus ? ` · ${vm.vcpus} vCPU · ${(vm.memory_mib / 1024).toFixed(1)} GiB` : ''}
                    {vm.storage_gb ? ` · ${vm.storage_gb} GB` : ''}
                    {vm.provider ? <small>{vm.provider === 'simulated' ? 'Simulated environment' : 'Amazon EC2'}{vm.simulated ? ' · test mode' : ''}</small> : ''}
                  </td>
                  <td className="uc-id">{vm.id}</td>
                  <td><InstanceActions vm={vm} onAction={onAction}/></td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function InstanceActions({ vm, onAction }) {
  const [busy, setBusy] = useState(false);

  const run = async action => {
    if (action === 'terminate' && !window.confirm(`Permanently terminate ${vm.name}? This cannot be undone.`)) return;
    setBusy(true);
    try { 
      await onAction(vm, action); 
    } finally { 
      setBusy(false); 
    }
  };

  return (
    <div className="uc-actions">
      {vm.status === 'stopped' ? (
        <button disabled={busy} onClick={() => run('start')}>Start</button>
      ) : (
        <button disabled={busy || vm.status !== 'running'} onClick={() => run('stop')}>Stop</button>
      )}
      <button disabled={busy || !['running', 'stopped'].includes(vm.status)} onClick={() => run('reboot')}>Reboot</button>
      <button className="danger" disabled={busy || vm.status === 'terminated'} onClick={() => run('terminate')}>Terminate</button>
    </div>
  );
}

function Empty({ title, detail, action, onClick }) {
  return (
    <div className="uc-empty">
      <div className="uc-empty-icon"><Icon name="server"/></div>
      <strong>{title}</strong>
      <p>{detail}</p>
      {action && <button className="uc-button primary" onClick={onClick}>{action}</button>}
    </div>
  );
}

function Dashboard({ instances, refresh, onAction, loading }) {
  return (
    <div className="uc-page">
      <div className="uc-page-title-row">
        <div>
          <h1>Manage Virtual Machines</h1>
        </div>
        <button className="uc-button" onClick={refresh} disabled={loading}>
          <Icon name="refresh"/> Refresh
        </button>
      </div>
      <div className="uc-inline-stats">
        <span><strong>{instances.length}</strong> tracked instances</span>
        <span><strong>{instances.filter(x => x.status === 'running').length}</strong> running</span>
      </div>
      {instances.length ? (
        <InstanceTable instances={instances} onAction={onAction}/>
      ) : (
        <Empty title="Your infrastructure is empty" detail="Instances created through the assistant will appear here."/>
      )}
    </div>
  );
}

function Chat({ onInstancesChanged, initialPrompt }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [chatId, setChatId] = useState(null);
  const [pending, setPending] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const scrollRef = useRef(null);

  useEffect(() => { 
    if (initialPrompt) setInput(initialPrompt); 
  }, [initialPrompt]);

  useEffect(() => { 
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' }); 
  }, [messages, pending]);

  const applyReply = useCallback(reply => {
    if (reply.chat_id) setChatId(reply.chat_id);
    if (reply.type === 'missing_detail') {
      setPending({ type: 'missing_detail', interrupt_id: reply.interrupt_id });
      setMessages(old => [...old, { role: 'assistant', text: reply.question }]);
    } else if (reply.type === 'approval') {
      setPending({ type: 'approval', interrupt_id: reply.interrupt_id, plan: reply.plan });
      setMessages(old => [...old, { role: 'assistant', text: reply.question || 'Please review the proposed configuration.' }]);
    } else if (reply.type === 'approved') {
      setPending(null);
      setMessages(old => [...old, { role: 'assistant', text: reply.launch_status === 'accepted' ? `${reply.simulated ? 'Simulated VM launch accepted' : 'AWS accepted the launch request'}. UniCompute resource ID: ${reply.resource_id}. The instance may take a few minutes to become available.` : 'The plan was approved, but launch is not configured.' }]);
      onInstancesChanged();
    } else if (reply.type === 'message') {
      setPending(null);
      setMessages(old => [...old, { role: 'assistant', text: reply.message }]);
    }
  }, [onInstancesChanged]);

  const send = async () => {
    const message = input.trim(); 
    if (!message || busy) return;
    
    setInput(''); 
    setError(''); 
    setMessages(old => [...old, { role: 'user', text: message }]); 
    setBusy(true);

    try {
      let reply;
      if (pending?.type === 'missing_detail') {
        reply = await api.continueChat(chatId, { action: 'clarify', interrupt_id: pending.interrupt_id, message });
      } else if (pending?.type === 'approval') {
        reply = await api.continueChat(chatId, { action: 'change', interrupt_id: pending.interrupt_id, changes: message });
      } else {
        reply = await api.createChat(message);
      }
      applyReply(reply);
    } catch (e) { 
      setError(e.message); 
    } finally { 
      setBusy(false); 
    }
  };

  const decide = async action => {
    if (!pending || pending.type !== 'approval' || busy) return;
    if (action === 'approve' && !window.confirm('Approve this plan and submit a real EC2 launch request to AWS? This may incur AWS charges.')) return;
    
    setBusy(true); 
    setError('');
    
    try { 
      const reply = await api.continueChat(chatId, { action, interrupt_id: pending.interrupt_id }); 
      applyReply(reply); 
    } catch (e) { 
      setError(e.message); 
    } finally { 
      setBusy(false); 
    }
  };

  const examples = [
    'Create a small Ubuntu VM in us-east-2 with 30 GB storage', 
    'I need a medium Windows server in us-east-1', 
    'Create a large Ubuntu machine for development'
  ];

  return (
    <div className="uc-page uc-chat-page">
      <h1>Agent creation</h1>
      
      <div className="uc-chat-panel">
        <div className="uc-chat-messages" ref={scrollRef}>
          {messages.length === 0 ? (
            <div className="uc-chat-welcome">
              <div className="uc-chat-orb"><Icon name="bot"/></div>
              <h2>Let's build your next VM</h2>
              <p>Tell me the operating system, workload, size, and AWS region. You can start with a natural-language request</p>
              <div className="uc-examples">
                {examples.map(x => (
                  <button key={x} onClick={() => setInput(x)}>{x}<span>↗</span></button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m, i) => (
              <div className={`uc-message ${m.role}`} key={i}>
                <p>{m.text}</p>
              </div>
            ))
          )}

          {pending?.type === 'approval' && (
            <div className="uc-plan-card">
              <div className="uc-plan-title">
                <strong>Review your EC2 configuration</strong>
                <span>Approval required</span>
              </div>
              <div className="uc-plan-grid">
                {Object.entries(pending.plan || {})
                  .filter(([k, v]) => v !== null && !k.endsWith('_source'))
                  .map(([key, value]) => (
                    <div key={key}>
                      <small>{key.replaceAll('_', ' ')}</small>
                      <strong>{String(value)}</strong>
                    </div>
                  ))}
              </div>
              <div className="uc-plan-warning">Launching an EC2 instance can incur AWS charges. Review the region, instance type, and storage before approving.</div>
              <div className="uc-plan-actions">
                <button className="uc-button" disabled={busy} onClick={() => document.querySelector('.uc-composer textarea')?.focus()}>Request changes in chat</button>
                <button className="uc-button primary" disabled={busy} onClick={() => decide('approve')}>Approve & launch</button>
              </div>
            </div>
          )}

          {busy && <div className="uc-typing">Assistant is working…</div>}
        </div>

        {error && <div className="uc-error">{error}</div>}

        <div className="uc-composer">
          <textarea 
            value={input} 
            onChange={e => setInput(e.target.value)} 
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }} 
            placeholder={
              pending?.type === 'missing_detail' 
                ? 'Answer the assistant’s question…' 
                : pending?.type === 'approval' 
                ? 'Describe the changes you want…' 
                : 'Describe the virtual machine you want to create…'
            } 
            rows={2}
          />
          <button className="uc-send" disabled={!input.trim() || busy} onClick={send}>
            <Icon name="send"/> Send
          </button>
        </div>
      </div>
    </div>
  );
}

function Usage({ instances }) {
  const counts = useMemo(() => [
    'pending', 'running', 'stopped', 'stopping', 'terminated', 'other'
  ].map(status => ({
    status,
    count: instances.filter(x => status === 'other' ? !['pending', 'running', 'stopped', 'stopping', 'terminated'].includes(x.status) : x.status === status).length
  })), [instances]);

  return (
    <div className="uc-page">
      <h1>Usage statistics</h1>
      <div className="uc-metrics">
        {counts.map(x => (
          <div className="uc-metric" key={x.status}>
            <span>{x.status[0].toUpperCase() + x.status.slice(1)}</span>
            <strong>{x.count}</strong>
            <small>EC2 instances</small>
          </div>
        ))}
      </div>
    </div>
  );
}

function Settings({ health, config }) {
  return (
    <div className="uc-page">
      <h1>Settings & connections</h1>
      <div className="uc-settings-card">
        <div><strong>Backend API</strong><Status value={health ? 'Connected' : 'Unavailable'}/></div>
        <div><strong>AI agent</strong><Status value={config?.ai_configured ? 'Configured' : 'Missing API key'}/></div>
        <div><strong>AWS provisioning mode</strong><Status value={config?.aws_configured ? 'Enabled' : 'Disabled'}/></div>
        <div><strong>Cloud provider</strong><span>{config?.cloud_mode || 'Not configured'}</span></div>
        <div><strong>Default AWS region</strong><span>{config?.aws_region || 'Not configured'}</span></div>
        <div><strong>Environment</strong><span>{config?.local_demo ? 'Local development' : 'Configured deployment'}</span></div>
      </div>
    </div>
  );
}

function AuthScreen({ onAuthenticated, configured }) {
  const [mode, setMode] = useState('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const submit = async event => {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError(''); setNotice('');
    try {
      if (mode === 'signup') {
        const result = await api.signup({ email, password });
        if (result.session) {
          authSession.save(result.session);
          await onAuthenticated();
        } else {
          setNotice('Account created. Check your email to confirm your address, then sign in.');
          setMode('login');
        }
      } else {
        const session = await api.login({ email, password });
        authSession.save(session);
        await onAuthenticated();
      }
    } catch (e) {
      authSession.clear();
      setError(e.message);
    } finally { setBusy(false); }
  };

  return (
    <div className="uc-auth-shell">
      <form className="uc-auth-card" onSubmit={submit}>
        <div className="uc-auth-brand"><span className="uc-brand-mark"><Icon name="hexagon3"/></span><strong>UniCompute</strong></div>
        <h1>{mode === 'login' ? 'Welcome back' : 'Create your account'}</h1>
        <p>{mode === 'login' ? 'Sign in to manage your cloud workspace.' : 'Create an account to save and manage your virtual machines.'}</p>
        {!configured && <div className="uc-error">Authentication is not configured. Set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY in the backend environment.</div>}
        <label>Email address<input type="email" autoComplete="email" required value={email} onChange={e => setEmail(e.target.value)} /></label>
        <label>Password<input type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} minLength={8} required value={password} onChange={e => setPassword(e.target.value)} /></label>
        {error && <div className="uc-error" role="alert">{error}</div>}
        {notice && <div className="uc-auth-notice" role="status">{notice}</div>}
        <button className="uc-button primary uc-auth-submit" type="submit" disabled={busy || !configured}>{busy ? 'Please wait…' : mode === 'login' ? 'Sign in' : 'Create account'}</button>
        <button className="uc-auth-switch" type="button" onClick={() => { setMode(mode === 'login' ? 'signup' : 'login'); setError(''); setNotice(''); }}>
          {mode === 'login' ? 'New to UniCompute? Create an account' : 'Already have an account? Sign in'}
        </button>
      </form>
    </div>
  );
}

export default function App() {
  const [page, setPage] = useState('Home');
  const [instances, setInstances] = useState([]);
  const [loading, setLoading] = useState(false);
  const [health, setHealth] = useState(false);
  const [config, setConfig] = useState(null);
  const [toast, setToast] = useState('');
  const [chatPrompt, setChatPrompt] = useState('');
  const [authState, setAuthState] = useState('loading');

  const refresh = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const rows = await api.listInstances();
      setInstances(rows);
    } catch (e) {
      if (!quiet) setToast(e.message);
    } finally { if (!quiet) setLoading(false); }
  }, []);

  const verifySession = useCallback(async () => {
    await api.me();
    setAuthState('signed_in');
  }, []);

  useEffect(() => {
    let active = true;
    Promise.all([api.health().then(() => setHealth(true)).catch(() => setHealth(false)), api.config().then(value => {
      if (!active) return;
      setConfig(value);
      if (!value.auth_required) setAuthState('optional');
      else if (!value.auth_configured) setAuthState('signed_out');
      else if (!authSession.accessToken()) setAuthState('signed_out');
      else verifySession().catch(async () => {
        const refreshToken = authSession.refreshToken();
        if (refreshToken) {
          try {
            const session = await api.refreshSession(refreshToken);
            authSession.save(session);
            await verifySession();
          } catch { authSession.clear(); setAuthState('signed_out'); }
        } else { authSession.clear(); setAuthState('signed_out'); }
      });
    }).catch(() => { if (active) setAuthState('optional'); })]);
    return () => { active = false; };
  }, [verifySession]);

  useEffect(() => { if (authState === 'signed_in' || authState === 'optional') refresh(true); }, [authState, refresh]);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(''), 5000);
    return () => clearTimeout(timer);
  }, [toast]);

  const performAction = async (vm, action) => {
    try {
      await api.instanceAction(vm.id, action);
      setToast(`${action[0].toUpperCase() + action.slice(1)} request submitted for ${vm.name}.`);
      await refresh(true);
    } catch (e) { setToast(e.message); }
  };

  const logout = async () => {
    try { if (authSession.accessToken()) await api.logout(); } catch { /* Clear the local session even if the provider is unreachable. */ }
    authSession.clear();
    setInstances([]);
    setAuthState('signed_out');
  };

  if (authState === 'loading') return <div className="uc-auth-loading">Loading UniCompute…</div>;
  if (config?.auth_required && authState !== 'signed_in') {
    return <AuthScreen configured={Boolean(config.auth_configured)} onAuthenticated={verifySession}/>;
  }

  return (
    <div className="uc-app">
      <Sidebar page={page} setPage={setPage} onLogout={config?.auth_required ? logout : null}/>
      <main className="uc-main">
        <div className="uc-page-transition" key={page}>
          {page === 'Home' && (
            <Home
              instances={instances}
              setPage={setPage}
              setChatPrompt={setChatPrompt}
            />
          )}

          {page === 'VM Dashboard' && (
            <Dashboard
              instances={instances}
              refresh={() => refresh()}
              onAction={performAction}
              loading={loading}
            />
          )}

          {page === 'Agent Creation' && (
            <Chat
              key={chatPrompt || 'new-chat'}
              initialPrompt={chatPrompt}
              onInstancesChanged={() => refresh(true)}
            />
          )}

          {page === 'Usage Statistics' && (
            <Usage instances={instances} />
          )}

          {page === 'Settings' && (
            <Settings health={health} config={config} />
          )}
        </div>
      </main>
    </div>
  );
}
