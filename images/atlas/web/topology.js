const capitalize = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const name = (n) =>
  ['Deployment', 'Component', 'CronJob', 'Ingress class'].includes(n.Kind)
    ? capitalize(n.Name)
    : n.Kind;
const isApp = (n) => ['Component', 'Deployment', 'Atlas'].includes(n.Kind);
const isBackup = (n) =>
  n.Namespace === 'home-platform-backup' && n.Cron?.Name === 'home-platform-backup';

// Keep the full inventory for inspectors. Only the overview folds components
// into a single release and removes infrastructure from the drawing.
function groupNodes(nodes, edges) {
  const byKey = new Map();
  for (const n of nodes) {
    n.routes = isApp(n) ? edges.filter((e) => e.Kind === 'Route' && e.To === n.ID) : [];
    const key = n.App ? [n.Namespace, n.Instance, n.App].join('/') : '@' + n.ID;
    if (!byKey.has(key)) byKey.set(key, { key, app: n.App, members: [], routes: [] });
    const g = byKey.get(key);
    g.members.push(n);
    g.routes.push(...n.routes);
  }
  const groups = [...byKey.values()];
  for (const g of groups) {
    const n = g.members[0];
    const duplicate = g.app && groups.some((other) => other !== g && other.app === g.app);
    g.label = g.app
      ? capitalize(g.app) + (duplicate ? ' · ' + n.Namespace + '/' + n.Instance : '')
      : name(n);
    g.kind = g.app ? 'Component' : isBackup(n) ? 'Backup' : n.Kind;
    g.section = section(g);
  }
  return groups;
}

function section(g) {
  if (['Ingress class', 'Traefik', 'Authentik'].includes(g.kind)) return 'Access';
  if (['PostgreSQL', 'Backup', 'Silo'].includes(g.kind)) return 'Storage';
  if (g.app || g.kind === 'Atlas' || g.routes.length) return 'Applications';
  return 'Infrastructure';
}

function layout(groups, expanded, compact, monitoring = false) {
  const order = [
    'Ingress class',
    'Traefik',
    'Authentik',
    'Component',
    'Deployment',
    'Atlas',
    'Silo',
    'Backup',
    'PostgreSQL',
  ];
  const lanes = ['Access', 'Applications', 'Storage']
    .map((title) => ({
      title,
      items: groups
        .filter((g) => g.section === title)
        .sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind)),
    }))
    .filter((lane) => lane.items.length);
  const card = compact ? 126 : 232;
  const pitch = compact ? 146 : 340;
  const count = Math.max(3, ...lanes.map((lane) => lane.items.length));
  // Leave room for the signed media and identity paths around the storage cards.
  const fullStorage = lanes.some((lane) => lane.title === 'Storage' && lane.items.length === count);
  const width = count * pitch + (compact ? 28 : fullStorage ? 148 : 24);
  let y = 0;
  for (const lane of lanes) {
    lane.y = y;
    lane.height = 0;
    const step =
      lane.title === 'Storage' && lane.items.length === 2 ? pitch * (compact ? 1.3 : 1.45) : pitch;
    lane.items.forEach((g, index) => {
      g.x = width / 2 + (index - (lane.items.length - 1) / 2) * step;
      g.y = y + 34;
      g.w = card;
      g.h = (compact ? 114 : 86) + (g.app && expanded.has(g.key) ? 8 + 44 * g.members.length : 0);
      if (monitoring && g.kind !== 'Ingress class') g.h += compact ? 26 : 32;
      lane.height = Math.max(lane.height, g.h);
    });
    y += lane.height + (compact ? 94 : 116);
  }
  return { lanes, width, height: y - (compact ? 47 : 65) };
}

// Connections are grouped only for drawing. Keep every rule in the inspector.
function connections(groups, edges) {
  const endpoints = new Map();
  for (const g of groups) {
    if (g.section !== 'Infrastructure') {
      for (const n of g.members) endpoints.set(n.ID, g);
    }
  }
  const pairs = new Map();
  for (const e of edges) {
    const from = endpoints.get(e.From),
      to = endpoints.get(e.To);
    if (!from || !to || from === to) continue;
    const key = from.key + '>' + to.key;
    if (!pairs.has(key)) pairs.set(key, { from, to, kinds: new Map() });
    const { kinds } = pairs.get(key);
    if (!kinds.has(e.Kind)) kinds.set(e.Kind, new Set());
    kinds.get(e.Kind).add(e.Label);
  }
  const links = [];
  for (const { from, to, kinds } of pairs.values()) {
    for (const [kind, labels] of kinds) {
      const label =
        labels.size === 1
          ? [...labels][0]
          : labels.size + (kind === 'Route' ? ' paths' : ' port rules');
      links.push({
        from,
        to,
        kind,
        label,
        offset: kinds.size === 1 ? 0 : kind === 'Route' ? -4 : 4,
      });
    }
  }
  return links;
}

export { capitalize, name, isApp, isBackup, groupNodes, layout, connections };
