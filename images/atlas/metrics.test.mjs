import assert from 'node:assert/strict';
import test from 'node:test';
import { aggregate, usage, serverSummary, serverDetails, workloadDetails } from './web/metrics.js';

const mib = 2 ** 20;
const members = [
  { ID: 'api', Ready: 1 },
  { ID: 'index', Cron: { Active: 0 } },
];
const api = { CPU: 0.25, CPULimit: 1, Memory: 200 * mib, MemoryLimit: 400 * mib };

test('only active workloads contribute to a release and caps are independent', () => {
  assert.deepEqual(aggregate(members, { api }), api);
  const index = { ...api, CPULimit: null };
  const total = aggregate(members, { api, index });
  assert.deepEqual(total, { CPU: 0.5, CPULimit: null, Memory: 400 * mib, MemoryLimit: 800 * mib });
  assert.match(usage(total), /No limit/);
  assert.match(usage(total, true), /50%/);
  assert.match(usage(aggregate([members[1]], {})), /No active pods/);
});

test('absent and incomplete samples do not look idle or understate usage', () => {
  assert.match(usage(aggregate(members, null)), /unavailable/);
  assert.match(usage(aggregate(members, {})), /unavailable/);
  const index = { ...api, CPU: null, Memory: null, Partial: true };
  const total = aggregate(members, { api, index });
  assert.equal(total.Memory, null);
  assert.equal(total.CPU, null);
  assert.equal(total.CPULimit, 2);
  assert.match(workloadDetails(index, String), /Waiting/);
  assert.doesNotMatch(workloadDetails(index, String), /<meter/);
  assert.match(usage({ ...api, CPU: 0 }, true), />0%/);
});

test('show the busiest filesystem and keep absent sensors distinct from zero', () => {
  const server = {
    CPU: 1,
    CPUTotal: 4,
    Memory: 400 * mib,
    MemoryTotal: 800 * mib,
    TemperatureC: null,
    UptimeSeconds: 86460,
    Updated: '2026-05-01T08:00:00Z',
    Disks: [
      { Name: 'System', Used: 100, Total: 1000, Available: 900 },
      { Name: 'Silo', Used: 80, Total: 100, Available: 18 },
    ],
  };
  const label = serverSummary(server, true);
  assert.match(label, /25%/);
  assert.match(label, /50%/);
  assert.match(label, /80%/);
  assert.match(serverSummary(null), /unavailable/);
  const detail = serverDetails(server, String);
  assert.match(detail, /System/);
  assert.match(detail, /18 B available/);
  assert.match(detail, /temperature · Unavailable/);
  assert.match(detail, /1d 0h 1m/);
  assert.doesNotMatch(detail, /NaN|undefined/);
});
