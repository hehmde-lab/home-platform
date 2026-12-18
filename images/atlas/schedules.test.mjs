import assert from 'node:assert/strict';
import test from 'node:test';
import { connections, groupNodes, layout, name } from './web/topology.js';
import { backupStatus, scheduleDetails, submitRun } from './web/schedules.js';

const node = {
  ID: '@cronjob/team/example-nightly',
  Name: 'nightly',
  Namespace: 'team',
  Kind: 'CronJob',
  App: 'example',
  Instance: 'one',
  Cron: { Name: 'example-nightly', Zone: 'Etc/UTC', Expression: '0 3 * * *', Runs: [] },
};

const backup = {
  ID: '@cronjob/home-platform-backup/home-platform-backup',
  Name: 'Backup',
  Namespace: 'home-platform-backup',
  Kind: 'CronJob',
  Cron: { ...node.Cron, Name: 'home-platform-backup', Expression: '30 0 * * *' },
};

test('only the platform backup joins Storage and links to discovered policy peers', () => {
  const nodes = [
    { ID: 'db', Kind: 'PostgreSQL' },
    { ID: 'silo', Kind: 'Silo' },
    { ...backup, ID: 'other', Namespace: 'other' },
    { ...backup },
  ];
  const edges = [
    { From: backup.ID, To: 'db', Kind: 'Policy', Label: 'TCP 5432' },
    { From: backup.ID, To: 'silo', Kind: 'Policy', Label: 'TCP 9000' },
  ];
  const groups = groupNodes(nodes, edges);
  assert.equal(groups[2].section, 'Infrastructure');
  for (const compact of [true, false]) {
    const { lanes } = layout(groups, new Set(), compact);
    assert.equal(lanes.length, 1);
    assert.equal(lanes[0].title, 'Storage');
    assert.deepEqual(
      lanes[0].items.map((g) => g.label),
      ['Silo', 'Backup', 'PostgreSQL'],
    );
    assert.deepEqual(
      connections(groups, edges).map((c) => c.label),
      ['TCP 5432', 'TCP 9000'],
    );
    assert.deepEqual(connections(groups, []), []);
  }
});

test('drive samples have separate timestamps and zero readings are valid', () => {
  const at = '2026-01-10T02:30:00Z';
  const observed = '2026-01-11T08:45:00Z';
  const Cron = {
    ...backup.Cron,
    Drive: {
      Status: 'Disconnected',
      ObservedAt: observed,
      TemperatureC: 0,
      TemperatureAt: at,
      UsedBytes: 345000000000,
      AvailableBytes: 0,
      CapacityAt: at,
    },
    LastSuccess: at,
  };
  const html = scheduleDetails({ ...backup, Cron }, String);
  assert.match(html, /Daily at 00:30 UTC/);
  assert.match(html, /Disconnected/);
  assert.match(html, /0 °C/);
  assert.match(html, /345 GB used/);
  assert.match(html, /0 B available/);
  assert.ok(html.includes(new Date(at).toLocaleString()));
  assert.ok(html.includes(new Date(observed).toLocaleString()));
  assert.doesNotMatch(html, /home-platform-backup|Run now/);
  assert.equal(backupStatus(Cron), 'Disconnected');
  assert.equal(backupStatus({ ...Cron, Active: true }), 'Running');
  assert.equal(backupStatus({ Runs: [{ State: 'Failed' }] }), 'Last run failed');
});

test('missing drive observations do not imply an empty disk or a successful run', () => {
  const html = scheduleDetails(backup, String);
  assert.match(html, /Unknown/);
  assert.match(html, /Drive space unavailable/);
  assert.doesNotMatch(html, /<meter|°C|Never|NaN/);
  assert.doesNotMatch(scheduleDetails(node, String), /Backup drive/);
});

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
