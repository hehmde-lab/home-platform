import assert from 'node:assert/strict';
import test from 'node:test';
import { groupNodes, layout, connections } from './web/topology.js';

function inventory() {
  const component = { Kind: 'Component', App: 'photos', Namespace: 'family', Instance: 'gallery' };
  const nodes = [
    { ID: 'gateway', Kind: 'Traefik' },
    { ID: 'identity', Kind: 'Authentik' },
    { ID: 'worker', Kind: 'Authentik worker' },
    { ID: 'helper', Kind: 'Gateway helper' },
    { ID: 'web', Name: 'web', ...component },
    { ID: 'api', Name: 'api', ...component },
    { ID: 'second', Name: 'web', ...component, Instance: 'second' },
    { ID: 'store', Kind: 'Silo' },
  ];
  const edges = [
    { From: 'gateway', To: 'helper', Kind: 'Route', Label: '/photos/.well-known/app-icon.png' },
    { From: 'gateway', To: 'web', Kind: 'Route', Label: '/photos', Authentik: true },
    { From: 'gateway', To: 'api', Kind: 'Route', Label: '/photos/api' },
    { From: 'gateway', To: 'web', Kind: 'Policy', Label: 'TCP 8080' },
    { From: 'web', To: 'api', Kind: 'Policy', Label: 'TCP 8080' },
    { From: 'api', To: 'store', Kind: 'Policy', Label: 'TCP 9000' },
  ];
  return { groups: groupNodes(nodes, edges), edges };
}

test('keep mixed routes, icon helpers and separate releases distinct', () => {
  const { groups, edges } = inventory();
  const apps = groups.filter((g) => g.section === 'Applications');
  assert.equal(apps.length, 2);
  assert.notEqual(apps[0].label, apps[1].label);
  assert.equal(apps[0].members.length, 2);
  assert.equal(apps[0].routes.length, 2);
  assert.equal(
    apps[0].routes.every((e) => e.Authentik),
    false,
  );
  const links = connections(groups, edges);
  assert.deepEqual(
    links.map((l) => l.label),
    ['2 paths', 'TCP 8080', 'TCP 9000'],
  );
  assert.equal(edges.length, 6);
});

test('expand one release without covering storage or drawing infrastructure', () => {
  for (const compact of [true, false]) {
    const { groups } = inventory();
    const { lanes } = layout(groups, new Set(['family/gallery/photos']), compact);
    assert.deepEqual(
      lanes.map((l) => l.title),
      ['Access', 'Applications', 'Storage'],
    );
    const [access, apps, storage] = lanes;
    assert.deepEqual(
      access.items.map((g) => g.kind),
      ['Traefik', 'Authentik'],
    );
    assert.equal(access.items[0].y, access.items[1].y);
    assert.ok(apps.items[0].h > apps.items[1].h);
    assert.ok(apps.items[0].y + apps.items[0].h < storage.y);
  }
});
