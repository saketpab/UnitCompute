export function workspaceRoute(route) {
  return ['workspace','chats','instances'].includes(route) ||
    /^chat\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(route);
}

export function getRoute(hash) {
  const route = hash.replace(/^#/, '');
  return workspaceRoute(route) || ['sign-in','sign-up'].includes(route) ? route : 'home';
}

export function authCopy(mode) {
  if (mode === 'sign-up') return {
    signup: true, icon: 'user-plus', title: 'Create your account',
    description: 'Start planning virtual machines in UniCompute.',
    autocomplete: 'new-password', button: 'Create account',
    switchText: 'Already have an account?', otherRoute: 'sign-in', otherLabel: 'Sign in'
  };
  return {
    signup: false, icon: 'login-2', title: 'Welcome back',
    description: 'Sign in to your UniCompute workspace.',
    autocomplete: 'current-password', button: 'Sign in',
    switchText: 'New to UniCompute?', otherRoute: 'sign-up', otherLabel: 'Create an account'
  };
}
