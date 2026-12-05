export function getRoute(hash) {
  return hash === '#sign-in' ? 'sign-in' : hash === '#sign-up' ? 'sign-up' : 'home';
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
