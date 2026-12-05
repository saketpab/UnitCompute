import assert from 'node:assert/strict';
import test from 'node:test';
import {createApi} from '../src/api.js';
import {workspaceRoute, getRoute} from '../src/routes.js';
import {describeLaunch, esc, followup} from '../src/workspace.js';

const json = (value, status = 200) => new Response(JSON.stringify(value), {status, headers:{'content-type':'application/json'}});
const session = (suffix = 'a') => ({access_token:'test-access-'+suffix,refresh_token:'test-refresh-'+suffix,expires_in:120});

test('signup 202 requires confirmation and never stores session', async () => {
  const calls = [];
  const api = createApi(async (url, options) => {
    calls.push(url);
    assert.equal(options.redirect, 'error');
    assert.equal(options.cache, 'no-store');
    return json({session:null,email_confirmation_required:true}, 202);
  });
  assert.deepEqual(await api.authenticate('sign-up',{email:'test@example.test',password:'dummy'}),{confirm:true});
  assert.equal(api.signedIn(),false);
  await assert.rejects(api.request('/chats'),{status:401});
  assert.deepEqual(calls,['/api/auth/signup']);
});

test('parallel authenticated 401s refresh once and retry with the new token', async () => {
  let rotations = 0;
  const api = createApi(async (url, options) => {
    if (url === '/api/auth/login') return json(session());
    if (url === '/api/auth/me') return json({email:'test@example.test'});
    if (url === '/api/auth/refresh') {
      rotations++;
      assert.deepEqual(JSON.parse(options.body),{refresh_token:'test-refresh-a'});
      assert.equal(options.headers.Authorization,undefined);
      return json(session('b'));
    }
    if (url === '/api/auth/logout') {
      assert.equal(options.headers.Authorization,'Bearer test-access-b');
      return new Response(null,{status:204});
    }
    return options.headers.Authorization === 'Bearer test-access-a' ? json({},401) : json([]);
  });
  await api.authenticate('sign-in',{email:'test@example.test',password:'dummy'});
  await Promise.all([api.request('/chats'),api.request('/instances')]);
  assert.equal(rotations,1);
  await api.logout();
  assert.equal(api.signedIn(),false);
});

test('a rejected refresh clears session and losing the network does not retry a mutation', async () => {
  let calls=0;
  const api = createApi(async url => {
    if (url === '/api/auth/login') return json(session());
    if (url === '/api/auth/me') return json({email:'test@example.test'});
    if (url === '/api/auth/refresh') return json({},401);
    if (url === '/api/chats') { calls++; throw new TypeError('Network down'); }
    return json({},401);
  });
  await api.authenticate('sign-in',{email:'test@example.test',password:'dummy'});
  await assert.rejects(api.request('/chats','POST',{message:'A plan'}),{status:0});
  assert.equal(calls,1);
  await assert.rejects(api.request('/instances'),{status:401});
  assert.equal(api.signedIn(),false);
});

test('chat actions use the current interrupt and launch copy never alleges a VM without evidence', () => {
  assert.deepEqual(followup({type:'missing_detail',interrupt_id:'q'},'clarify','Ubuntu'),{action:'clarify',interrupt_id:'q',message:'Ubuntu'});
  assert.deepEqual(followup({type:'approval',interrupt_id:'p2'},'change','40 GB'),{action:'change',interrupt_id:'p2',changes:'40 GB'});
  assert.deepEqual(followup({type:'approval',interrupt_id:'p2'},'approve'),{action:'approve',interrupt_id:'p2'});
  assert.throws(()=>followup({type:'missing_detail',interrupt_id:'q'},'approve'));
  assert.match(describeLaunch({launch_status:'not_configured'})[1],/No instance was launched/);
  assert.equal(describeLaunch({launch_status:'accepted',resource_id:'id'})[0],'Launch request accepted');
  assert.match(describeLaunch({launch_status:'accepted',resource_id:'id',simulated:true})[1],/No cloud VM was launched/);
  assert.match(describeLaunch({launch_status:'accepted'})[1],/not confirmed/);
  assert.equal(esc('<img onerror=x>'), '&lt;img onerror=x&gt;');
});

test('workspace routes accept only UUID chat paths', () => {
  assert.equal(getRoute('#workspace'),'workspace');
  assert.equal(getRoute('#chat/12345678-1234-1234-1234-123456789abc'),'chat/12345678-1234-1234-1234-123456789abc');
  assert.equal(workspaceRoute('chat/../../auth'),false);
  assert.equal(getRoute('#chat/../../auth'),'home');
});
