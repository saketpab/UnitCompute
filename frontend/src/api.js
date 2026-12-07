const API_BASE = import.meta.env.VITE_API_BASE_URL || '';
const TOKEN_KEY = 'unicompute.access_token';
const REFRESH_KEY = 'unicompute.refresh_token';

export const authSession = {
  accessToken: () => localStorage.getItem(TOKEN_KEY),
  refreshToken: () => localStorage.getItem(REFRESH_KEY),
  save: session => {
    localStorage.setItem(TOKEN_KEY, session.access_token);
    localStorage.setItem(REFRESH_KEY, session.refresh_token);
  },
  clear: () => {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(REFRESH_KEY);
  },
};

async function request(path, options = {}) {
  const token = authSession.accessToken();
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
  });
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail || body.message || `Request failed (${response.status})`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return body;
}

export const api = {
  health: () => request('/health'),
  config: () => request('/api/config'),
  signup: credentials => request('/api/auth/signup', { method: 'POST', body: JSON.stringify(credentials) }),
  login: credentials => request('/api/auth/login', { method: 'POST', body: JSON.stringify(credentials) }),
  me: () => request('/api/auth/me'),
  logout: () => request('/api/auth/logout', { method: 'POST' }),
  refreshSession: refresh_token => request('/api/auth/refresh', { method: 'POST', body: JSON.stringify({ refresh_token }) }),
  listInstances: () => request('/api/instances'),
  instanceAction: (id, action) => request(`/api/instances/${id}/actions`, { method: 'POST', body: JSON.stringify({ action }) }),
  createChat: message => request('/api/chats', { method: 'POST', body: JSON.stringify({ message }) }),
  continueChat: (chatId, payload) => request(`/api/chats/${chatId}/messages`, { method: 'POST', body: JSON.stringify(payload) }),
};
