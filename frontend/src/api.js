export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

const messages = {
  400: 'The server could not process this request.',
  401: 'Sign in to continue.',
  403: 'This action is not available to your account.',
  404: 'That item is no longer available.',
  409: 'This plan has changed. Refresh the conversation and try again.',
  422: 'Check your entries and try again.',
  429: 'Too many requests. Wait a moment and try again.',
  503: 'This service is currently unavailable.'
};

export function createApi(fetcher = globalThis.fetch, now = Date.now) {
  let session, refreshFlight, generation = 0;
  function clear() { session = undefined; refreshFlight = undefined; generation++; }
  function adopt(value) {
    if (!value?.access_token || !value?.refresh_token || !(value.expires_in > 0)) {
      throw new ApiError(502, 'The server returned an invalid session.');
    }
    session = {access: value.access_token, refresh: value.refresh_token, expires: now() + value.expires_in * 1000};
  }

  async function send(path, method, body, token) {
    const headers = { Accept: 'application/json' };
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let response;
    try {
      response = await fetcher(`/api${path}`, {method, headers, credentials: 'same-origin', cache: 'no-store',
        // A mistaken redirect must not resend an auth body to another server.
        redirect: 'error', ...(body === undefined ? {} : {body: JSON.stringify(body)})});
    } catch {
      throw new ApiError(0, 'Could not reach UniCompute. Check your connection and try again.');
    }
    if (!response.ok) throw new ApiError(response.status, messages[response.status] ?? 'The server could not finish this request.');
    if (response.status === 204 || !response.headers.get('content-type')?.includes('application/json')) return null;
    try { return await response.json(); }
    catch { throw new ApiError(502, 'The server returned an unreadable response.'); }
  }

  async function rotate() {
    if (refreshFlight) return refreshFlight;
    if (!session) throw new ApiError(401, messages[401]);
    const generationAtStart = generation;
    const start = send('/auth/refresh', 'POST', {refresh_token: session.refresh})
      .then(value => {
        if (generation !== generationAtStart) throw new ApiError(401, messages[401]);
        adopt(value);
      })
      .catch(error => {
        if (generation === generationAtStart && [400, 401, 403, 422].includes(error.status)) clear();
        throw error;
      })
      .finally(() => { if (refreshFlight === start) refreshFlight = undefined; });
    refreshFlight = start;
    return start;
  }

  async function request(path, method = 'GET', body) {
    if (!session) throw new ApiError(401, messages[401]);
    const generationAtStart = generation;
    if (session.expires <= now() + 15_000) await rotate();
    const used = session;
    if (generationAtStart !== generation || !used) throw new ApiError(401, messages[401]);
    try {
      const result = await send(path, method, body, used.access);
      if (generationAtStart !== generation) throw new ApiError(401, messages[401]);
      return result;
    } catch (error) {
      if (error.status !== 401 || generationAtStart !== generation) throw error;
      if (used === session) await rotate();
      if (!session || generationAtStart !== generation) throw error;
      try {
        const result = await send(path, method, body, session.access);
        if (generationAtStart !== generation) throw new ApiError(401, messages[401]);
        return result;
      } catch (retry) {
        if (retry.status === 401 && generationAtStart === generation) clear();
        throw retry;
      }
    }
  }

  return {
    async authenticate(mode, credentials) {
      clear();
      const attempt = generation;
      const signup = mode === 'sign-up';
      const result = await send(signup ? '/auth/signup' : '/auth/login', 'POST', credentials);
      if (attempt !== generation) throw new ApiError(401, messages[401]);
      if (signup && result?.email_confirmation_required) return {confirm: true};
      adopt(signup ? result?.session : result);
      try { return {identity: await request('/auth/me')}; }
      catch (error) { if (attempt === generation) clear(); throw error; }
    },
    async logout() {
      try { if (session) await request('/auth/logout', 'POST'); }
      finally { clear(); }
    },
    request,
    signedIn: () => Boolean(session)
  };
}
