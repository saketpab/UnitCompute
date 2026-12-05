import assert from 'node:assert/strict';
import test from 'node:test';
import {authCopy, getRoute} from '../src/routes.js';

test('unknown and empty routes return to the landing page', () => {
  for (const route of ['', '#home', '#main', '#dashboard', '#unexpected']) {
    assert.equal(getRoute(route), 'home');
  }
});

test('sign in and sign up are distinct and link to each other', () => {
  const signin = authCopy(getRoute('#sign-in'));
  const signup = authCopy(getRoute('#sign-up'));
  assert.equal(signin.otherRoute, 'sign-up');
  assert.equal(signup.otherRoute, 'sign-in');
  assert.equal(signin.autocomplete, 'current-password');
  assert.equal(signup.autocomplete, 'new-password');
  assert.notEqual(signin.title, signup.title);
});
