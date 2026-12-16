// Run with: node --test tests/test_life_counter_sync.js
// Execute the template's actual life-edit and sync code with an in-memory DOM,
// clock and fetch transport. No server, dependencies or network are needed.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const template = readFileSync(join(__dirname, '../templates/life_counter.html'), 'utf8');
function section(start, end) {
  const first = template.indexOf(start);
  const last = template.indexOf(end, first);
  assert.ok(first >= 0 && last > first, `Template section: ${start}`);
  return template.slice(first, last);
}
const declarations = section('const pendingLife = {};', 'const timerConfig =');
const lifeCode = section('function getCommittedLife(', 'function revealSaltButtonForCard(');
const syncCode = section('/* ---------- MULTIPLAYER SYNC ---------- */', '</script>')
  .replace('  // QR code button', `
  globalThis.sync = {
    poll: syncPoll, flush: syncFlushLifeChanges, flags: syncPushFlagsForPlayer,
    pass: syncPushTurn, flushTurn: syncFlushTurn,
    life: committedLife, queued: pendingLifePush,
    edit(pid, delta) { queueLifeChange(pid, delta); applyPendingLife(pid); },
    queue: queueLifeChange,
    commit: applyPendingLife,
  };
  // QR code button`);

function harness() {
  let now = 0;
  let timerTicks = 0;
  const requests = [];
  const intervals = [];
  const elements = new Map();
  const element = () => ({
    textContent: '40', style: {},
    classList: {add() {}, remove() {}, toggle() {}},
    setAttribute() {},
  });
  for (const pid of ['1', '2', '3']) {
    elements.set(`life-${pid}`, element());
    elements.set(`pending-${pid}`, element());
    elements.set(`lifeMeter-${pid}`, element());
  }
  const context = vm.createContext({
    JOIN_TOKEN: 'test-token', turn: 1, active: '1',
    cards: ['1', '2', '3'].map(player => ({dataset: {player}})),
    document: {
      getElementById: id => elements.get(id) || null,
      createElement: element,
      body: {appendChild() {}},
    },
    Date: {now: () => now},
    console: {warn() {}},
    setInterval(fn, ms) { intervals.push({fn, ms}); },
    setTimeout() { return 1; }, clearTimeout() {},
    LIFE_COMMIT_MS: 650, PENDING_FADE_DELAY_MS: 1000,
    recordLifeDelta() {}, checkWinner() {}, updateTurnPills() {},
    setActive(pid) { context.active = pid; },
    tickTimers() { timerTicks++; },
    fetch(url, options = {}) {
      return new Promise((resolve, reject) => {
        requests.push({url, body: options.body ? JSON.parse(options.body) : null, resolve, reject});
      });
    },
  });
  vm.runInContext(declarations + lifeCode + syncCode, context);
  Object.assign(context.sync.life, {'1': 40, '2': 40, '3': 40});
  return {
    ...context.sync, requests, context, intervals,
    advance(ms) { now += ms; },
    tick(count) { for (let i = 0; i < count; i++) intervals[0].fn(); },
    timerTicks: () => timerTicks,
    posts: () => requests.filter(request => request.body),
  };
}

const settle = () => new Promise(resolve => setImmediate(resolve));
function respond(request, state, status = 200) {
  request.resolve({ok: status >= 200 && status < 300, status, json: async () => state});
}
async function pollState(h, version, life) {
  const start = h.requests.length;
  const done = h.poll();
  assert.equal(h.requests.length, start + 1);
  respond(h.requests[start], {version, life});
  await done;
}

test('initial life and remote 40 -> 39 -> 38 never echo, including a late poll', async () => {
  const h = harness();
  h.flush();
  assert.equal(h.requests.length, 0);
  await pollState(h, 0, {'1': 40});
  h.flush();
  await pollState(h, 1, {'1': 39});
  h.flush();
  const latePoll = h.poll();
  h.flush();
  assert.equal(h.life['1'], 39);
  respond(h.requests.at(-1), {version: 2, life: {'1': 38}});
  await latePoll;
  h.flush();
  assert.equal(h.life['1'], 38);
  assert.equal(h.posts().length, 0);
  assert.equal(h.requests.at(-1).url, '/api/game/test-token/state?since=1');
});

test('local edits survive polls before send and in flight; ack stops pushes', async () => {
  const h = harness();
  h.edit('1', -1);
  await pollState(h, 1, {'1': 40, '2': 37});
  assert.equal(h.life['1'], 39);
  assert.equal(h.life['2'], 37);
  h.flush();
  const post = h.posts()[0];
  assert.deepEqual(post.body, {player_id: 1, life: 39});
  await pollState(h, 2, {'1': 40});
  h.flush();
  assert.equal(h.life['1'], 39);
  assert.equal(h.posts().length, 1);
  respond(post, {version: 3, life: {'1': 39, '2': 36}});
  await settle();
  h.flush();
  assert.equal(h.posts().length, 1);
  assert.equal(h.life['2'], 36);
  assert.equal(h.queued['1'], undefined);
  await h.poll(); // Existing one-poll suppression after successful life push.
  await pollState(h, 4, {'1': 38});
  h.flush();
  assert.equal(h.life['1'], 38);
  assert.equal(h.posts().length, 1);
});

for (const delta of [-1, 1]) {
  test(`in-flight edit ${delta > 0 ? 'back to initial' : 'to newer life'} gets its own ack`, async () => {
    const h = harness();
    h.edit('1', -1);
    h.flush();
    h.edit('1', delta);
    h.flush();
    assert.equal(h.posts().length, 1);
    respond(h.posts()[0], {version: 1, life: {'1': 39}});
    await settle();
    assert.equal(h.life['1'], 39 + delta);
    h.flush();
    assert.deepEqual(h.posts()[1].body, {player_id: 1, life: 39 + delta});
    respond(h.posts()[1], {version: 2, life: {'1': 39 + delta}});
    await settle();
    h.flush();
    assert.equal(h.posts().length, 2);
    assert.equal(h.queued['1'], undefined);
  });
}

test('same-value newer edit is not cleared by an older ack', async () => {
  const h = harness();
  h.edit('1', -1);
  h.flush();
  h.edit('1', 1);
  h.edit('1', -1);
  respond(h.posts()[0], {version: 1, life: {'1': 39}});
  await settle();
  h.flush();
  assert.equal(h.posts().length, 2);
  assert.equal(h.posts()[1].body.life, 39);
});

for (const failure of ['http', 'network', 'json']) {
  test(`${failure} failure retains latest local edit across poll and retry backoff`, async () => {
    const h = harness();
    h.edit('1', -1);
    h.flush();
    if (failure === 'http') respond(h.posts()[0], {}, 503);
    if (failure === 'network') h.posts()[0].reject(new Error('offline'));
    if (failure === 'json') h.posts()[0].resolve({ok: true, json: async () => { throw new Error('truncated'); }});
    await settle();
    await pollState(h, 1, {'1': 40});
    assert.equal(h.life['1'], 39);
    h.edit('1', 1); // Returning to initial life still needs confirmation.
    h.advance(999);
    h.flush();
    assert.equal(h.posts().length, 1);
    h.advance(1);
    h.flush();
    assert.equal(h.posts()[1].body.life, 40);
    respond(h.posts()[1], {version: 2, life: {'1': 40}});
    await settle();
    h.flush();
    assert.equal(h.posts().length, 2);
    assert.equal(h.queued['1'], undefined);
  });
}

test('uncommitted taps survive poll; cancelled and clamped no-op edits do not push', async () => {
  const h = harness();
  h.queue('1', -1);
  await pollState(h, 1, {'1': 38});
  assert.equal(h.life['1'], 40);
  h.flush();
  assert.equal(h.posts().length, 0);
  h.commit('1');
  h.flush();
  assert.equal(h.posts()[0].body.life, 39);
  h.queue('2', -1);
  h.queue('2', 1);
  h.commit('2');
  h.life['3'] = 0;
  h.edit('3', -1);
  h.flush();
  assert.equal(h.posts().length, 1);
});

test('turn, turn retry and flags never send stale life; flag response protects dirty life', async () => {
  const h = harness();
  h.pass();
  assert.deepEqual(h.posts()[0].body, {player_id: 1, active_player_id: 1, turn: 1});
  respond(h.posts()[0], {}, 503);
  await settle();
  h.advance(1000);
  h.flushTurn();
  assert.deepEqual(h.posts()[1].body, h.posts()[0].body);
  respond(h.posts()[1], {version: 1});
  await settle();
  h.edit('1', -1);
  const flagsDone = h.flags('2', {misplayed: true});
  assert.deepEqual(h.posts()[2].body, {player_id: 2, flags: {misplayed: true}});
  respond(h.posts()[2], {version: 2, life: {'1': 40, '2': 38}});
  await flagsDone;
  assert.equal(h.life['1'], 39);
  assert.equal(h.life['2'], 38);
  h.flush();
  assert.deepEqual(h.posts()[3].body, {player_id: 1, life: 39});
});

test('204 never parses JSON, retains since and does not enqueue life', async () => {
  const h = harness();
  await pollState(h, 7, {'1': 38});
  let parsed = false;
  const done = h.poll();
  h.requests.at(-1).resolve({ok: true, status: 204, json() { parsed = true; throw new Error('empty'); }});
  await done;
  assert.equal(parsed, false);
  h.flush();
  assert.equal(h.posts().length, 0);
  assert.equal(h.life['1'], 38);
  const next = h.poll();
  assert.equal(h.requests.at(-1).url, '/api/game/test-token/state?since=7');
  respond(h.requests.at(-1), null, 204);
  await next;
});

test('newer poll before older POST ack forces a full resync at the same version', async () => {
  const h = harness();
  h.edit('1', -1);
  h.flush();
  // The POST wrote version 1, but its reply is delayed while another client
  // writes version 2. That poll must protect the still-unacknowledged edit.
  await pollState(h, 2, {'1': 38, '2': 37});
  assert.equal(h.life['1'], 39);
  respond(h.posts()[0], {version: 1, life: {'1': 39, '2': 40}});
  await settle();
  assert.equal(h.life['2'], 37); // The older ack cannot roll other players back.
  await h.poll(); // Existing post-ack suppression remains in place.
  const failed = h.poll();
  assert.equal(h.requests.at(-1).url, '/api/game/test-token/state');
  respond(h.requests.at(-1), {}, 503);
  await failed;
  h.advance(1000);
  const resync = h.poll();
  assert.equal(h.requests.at(-1).url, '/api/game/test-token/state');
  respond(h.requests.at(-1), {version: 2, life: {'1': 38, '2': 37}});
  await resync;
  assert.equal(h.life['1'], 38);
  h.flush();
  assert.equal(h.posts().length, 1);
  const next = h.poll();
  assert.equal(h.requests.at(-1).url, '/api/game/test-token/state?since=2');
  respond(h.requests.at(-1), null, 204);
  await next;
});

test('full resync still protects new local edits and rejects older snapshots', async () => {
  const h = harness();
  h.edit('1', -1);
  h.flush();
  await pollState(h, 3, {'1': 37, '2': 35});
  respond(h.posts()[0], {version: 1, life: {'1': 39}});
  await settle();
  await h.poll();
  const stale = h.poll();
  respond(h.requests.at(-1), {version: 2, life: {'1': 38, '2': 38}});
  await stale;
  assert.equal(h.life['2'], 35);
  h.edit('1', 1);
  const resync = h.poll();
  assert.equal(h.requests.at(-1).url, '/api/game/test-token/state');
  respond(h.requests.at(-1), {version: 3, life: {'1': 37, '2': 35}});
  await resync;
  assert.equal(h.life['1'], 40);
  h.flush();
  assert.equal(h.posts()[1].body.life, 40);
});

test('master timer keeps 250ms timer, 500ms flush and 2000ms poll cadence', async () => {
  const h = harness();
  assert.equal(h.intervals.length, 1);
  assert.equal(h.intervals[0].ms, 250);
  h.edit('1', -1);
  h.tick(1);
  assert.equal(h.requests.length, 0);
  h.tick(1);
  assert.equal(h.posts().length, 1);
  h.tick(5);
  assert.equal(h.requests.length, 1);
  h.tick(1);
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].body, null);
  assert.equal(h.timerTicks(), 8);
});
