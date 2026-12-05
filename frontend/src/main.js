import '@fontsource/inter/400.css';
import '@fontsource/inter/500.css';
import '@fontsource/inter/600.css';
import '@fontsource/inter/700.css';
import '@tabler/icons-webfont/dist/tabler-icons.min.css';
import './style.css';
import { getRoute, authCopy, workspaceRoute } from './routes.js';
import { createApi } from './api.js';
import { mountWorkspace } from './workspace.js';

const icon = name => `<i class="ti ti-${name}" aria-hidden="true"></i>`;
const wordmark = `<a class="wordmark" href="#home" aria-label="UniCompute home"><span class="brand-icon">${icon('box')}</span>UniCompute</a>`;
const steps = [
  ['message-circle', 'Describe what you need', 'Tell UniCompute what the VM is for and what it needs to run.'],
  ['adjustments', 'Fill in the details', 'Answer follow-up questions or change the OS, compute size, or storage.'],
  ['list-check', 'Review the plan', 'See the configuration before you approve it.']
];

function landing() {
  return `<header class="topbar"><div class="wrap nav">${wordmark}<nav aria-label="Main navigation">
    <a class="nav-signin" href="#sign-in">Sign in</a><a class="button gold small" href="#sign-up">Create account</a>
  </nav></div></header>
  <main id="main" class="wrap landing" tabindex="-1">
    <section class="hero" aria-labelledby="hero-title">
      <div class="pitch"><p class="eyebrow"><span></span> CLOUD COMPUTE WORKSPACE</p>
        <h1 id="hero-title">Plan a virtual machine in plain English.</h1>
        <p class="lede">Describe what you need, refine the details, and review the full configuration before you approve it.</p>
        <div class="actions"><a class="button gold" href="#sign-up">Get started ${icon('arrow-right')}</a><a class="button quiet" href="#sign-in">Sign in</a></div>
      </div>
      <aside class="plan" aria-label="Example virtual machine plan">
        <div class="plan-header"><span class="tile tile-gold">${icon('box')}</span><div><p class="kicker">EXAMPLE PLAN</p><h2>Class project VM</h2></div><span class="plan-status">Ready for review</span></div>
        <div class="example-request"><span>${icon('message-circle')} REQUEST</span><p>“I need a small Ubuntu VM for a class project.”</p></div>
        <dl class="specs"><div><dt>Operating system</dt><dd>Ubuntu</dd></div><div><dt>Instance size</dt><dd>t3.micro</dd></div><div><dt>Storage</dt><dd>30 GB</dd></div><div><dt>Region</dt><dd>US East (Ohio)</dd></div></dl>
      </aside>
    </section>
    <section class="how" aria-labelledby="how-title"><h2 id="how-title">How it works</h2>
      <ol>${steps.map(([name,title,desc],i)=>`<li><span class="tile tile-${['gray','rose','teal'][i]}">${icon(name)}</span><div><h3>${title}</h3><p>${desc}</p></div></li>`).join('')}</ol>
    </section>
  </main><footer class="footer"><div class="wrap"><span>UniCompute</span><span>Cloud planning workspace</span></div></footer>`;
}

function authPage(mode) {
  const copy = authCopy(mode);
  return `<div class="auth-shell">
    <aside class="auth-brand"><div class="auth-brand-inner">${wordmark}
      <div class="auth-pitch"><p class="eyebrow"><span></span> YOUR CLOUD WORKSPACE</p><h2>From idea to VM plan.</h2>
      <p>Explain what you need. Review the setup before anything launches.</p>
      <ul class="auth-benefits"><li><span class="tile tile-rose">${icon('message-circle')}</span> Describe the VM you need</li>
      <li><span class="tile tile-teal">${icon('list-check')}</span> Review the proposed configuration</li></ul></div>
      <span class="brand-foot">UniCompute</span></div>
    </aside>
    <main id="main" class="auth-main" tabindex="-1">
      <a class="back" href="#home">${icon('arrow-left')} Back to home</a>
      <section class="auth-card" aria-labelledby="auth-title">
        <span class="tile tile-gold">${icon(copy.icon)}</span>
        <h1 id="auth-title">${copy.title}</h1><p class="sub">${copy.description}</p>
        <form id="account-form">
          <label for="email">Email address</label>
          <input id="email" name="email" type="email" placeholder="you@example.com" autocomplete="email" maxlength="254" required>
          <label for="password">Password</label>
          <div class="password-row"><input id="password" name="password" type="password" autocomplete="${copy.autocomplete}" ${copy.signup ? 'minlength="8" aria-describedby="password-help"' : ''} required>
          <button class="password-toggle" type="button" aria-controls="password" aria-label="Show password" aria-pressed="false">${icon('eye')}</button></div>
          ${copy.signup ? '<p class="hint" id="password-help">Use at least 8 characters.</p>' : ''}
          <button class="button gold submit" type="submit">${copy.button} ${icon('arrow-right')}</button>
          <p class="feedback" role="status" hidden></p>
        </form>
        <p class="switch">${copy.switchText} <a href="#${copy.otherRoute}">${copy.otherLabel}</a></p>
      </section>
    </main>
  </div>`;
}

const app = document.querySelector('#app');
const api = createApi();
const state = {replies: new Map(), approvalRetry: null};
let identity, cleanup, authAttempt, authNotice, returnTo;
function changeRoute(route) {
  if (window.location.hash === '#' + route) render(true);
  else window.location.hash = route;
}
function signOut(message) {
  identity = undefined;
  state.replies.clear();
  state.approvalRetry = null;
  authNotice = message;
  changeRoute('sign-in');
}
function render(focus) {
  cleanup?.();
  cleanup = undefined;
  let route = getRoute(window.location.hash);
  if (workspaceRoute(route) && !identity) {
    returnTo = route;
    window.history.replaceState(null, '', '#sign-in');
    route = 'sign-in';
  }
  const workspace = Boolean(identity) && (workspaceRoute(route) || route === 'sign-up' || route === 'sign-in');
  document.title = workspace ? 'UniCompute | Workspace' : route === 'home' ? 'UniCompute | Cloud planning workspace' : `${authCopy(route).button} | UniCompute`;
  app.innerHTML = `<a class="skip" href="#main">Skip to content</a><div id="page"></div>`;
  const page = app.querySelector('#page');
  if (workspace) cleanup = mountWorkspace(page, workspaceRoute(route) ? route : 'workspace', identity, api, state, changeRoute, signOut);
  else page.innerHTML = route === 'home' ? landing() : authPage(route);
  app.querySelector('.skip').addEventListener('click', event => {
    event.preventDefault();
    app.querySelector('#main').focus();
  });
  if (focus) app.querySelector('#main').focus({preventScroll:true});
  if (workspace || route === 'home') return;
  const form = page.querySelector('#account-form');
  const toggle = form.querySelector('.password-toggle');
  const pw = form.querySelector('#password');
  const feedback = form.querySelector('.feedback');
  const submit = form.querySelector('button[type="submit"]');
  function showMessage(message) {
    feedback.textContent = message;
    feedback.hidden = !message;
  }
  function showPassword(show) {
    pw.type = show ? 'text' : 'password';
    toggle.setAttribute('aria-pressed', String(show));
    toggle.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    toggle.innerHTML = icon(show ? 'eye-off' : 'eye');
  }
  showMessage(authNotice);
  authNotice = '';
  toggle.addEventListener('click', () => showPassword(pw.type === 'password'));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (authAttempt) { showMessage('An account request is already in progress.'); return; }
    const current = {};
    authAttempt = current;
    const credentials = {email: form.elements.email.value.trim(), password: pw.value};
    pw.value = '';
    showPassword(false);
    submit.disabled = true;
    form.setAttribute('aria-busy', 'true');
    showMessage(route === 'sign-up' ? 'Creating account…' : 'Signing in…');
    try {
      const result = await api.authenticate(route, credentials);
      if (result.confirm) {
        authNotice = 'Check your email for a confirmation link. After confirming, return here to sign in.';
        changeRoute('sign-in');
      } else {
        identity = result.identity;
        const next = returnTo ?? 'workspace';
        returnTo = undefined;
        changeRoute(next);
      }
    } catch (error) {
      const message = error.status === 401 ? 'Sign-in failed. Check your credentials and confirm your email first.' : error.message;
      if (form.isConnected) showMessage(message);
    } finally {
      if (authAttempt === current) authAttempt = undefined;
      submit.disabled = false;
      form.removeAttribute('aria-busy');
    }
  });
}
window.addEventListener('hashchange', () => render(true));
render(false);
