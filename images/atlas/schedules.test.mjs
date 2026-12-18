import assert from 'node:assert/strict';
import test from 'node:test';
import { groupNodes, name } from './web/topology.js';
import { scheduleDetails, submitRun } from './web/schedules.js';

const node = {
  ID: '@cronjob/team/example-nightly',
  Name: 'nightly',
  Namespace: 'team',
  Kind: 'CronJob',
  App: 'example',
  Instance: 'one',
  Cron: { Name: 'example-nightly', Zone: 'Etc/UTC', Expression: '0 3 * * *', Runs: [] },
};

test('schedule joins the release and has no implicit route or run control', () => {
  const api = { ...node, ID: 'team/api', Name: 'api', Kind: 'Component', Cron: undefined };
  const [app] = groupNodes([node, api], [{ Kind: 'Route', To: api.ID }]);
  assert.equal(app.members.length, 2);
  assert.equal(app.section, 'Applications');
  assert.equal(name(node), 'Nightly');
  assert.deepEqual(node.routes, []);
  const html = scheduleDetails(node, String);
  assert.match(html, /Etc\/UTC/);
  assert.doesNotMatch(html, /Run now/);
});

test('submit only the confirmed target and revision, with no automatic retry', async () => {
  const target = { ...node, Cron: { ...node.Cron, Revision: 'confirmed' } };
  assert.match(scheduleDetails(target, String), /Run now/);
  let calls = 0;
  const result = await submitRun(target, async (path, opts) => {
    calls++;
    assert.equal(path, '/atlas/api/runs');
    assert.equal(opts.method, 'POST');
    assert.equal(opts.headers['X-Atlas-Action'], 'run');
    assert.deepEqual(JSON.parse(opts.body), {
      Namespace: 'team',
      Name: 'example-nightly',
      Revision: 'confirmed',
    });
    return { status: 201 };
  });
  assert.equal(result.created, true);
  for (const status of [403, 409, 503]) {
    const failure = await submitRun(target, async () => {
      calls++;
      return { status };
    });
    assert.ok(!failure.created);
    assert.ok(failure.message);
  }
  assert.equal(calls, 4);
});
