import { capitalize, name, isApp, isBackup, groupNodes, layout, connections } from './topology.js';
import { backupStatus, scheduleDetails, bindRun } from './schedules.js';
import { aggregate, usage, workloadDetails, serverSummary, serverDetails } from './metrics.js';

const $ = (id) => document.getElementById(id);
const icons = {
  clock: 'M12 22a10 10 0 1 0 0-20 10 10 0 1 0 0 20M12 6v6l4 2',
  server: 'M3 3h18v7H3zM3 14h18v7H3zM7 6.5h1M7 17.5h1',
  map: 'M9 3h6v6H9zM2 16h6v5H2zM16 16h6v5h-6zM12 9v4M5 16v-3h14v3',
  list: 'M8 5h13M8 12h13M8 19h13M3 5h.5M3 12h.5M3 19h.5',
  info: 'M12 22a10 10 0 1 0 0-20 10 10 0 1 0 0 20M12 16v-5M12 7.5v.1',
  search: 'M17 17l5 5M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 1 1 17 0',
  fit: 'M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5',
  minus: 'M5 12h14',
  plus: 'M5 12h14M12 5v14',
  close: 'M6 6l12 12M6 18 18 6',
  next: 'M9 6l6 6-6 6',
  locked: 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 15v2',
  unlocked: 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0M12 15v2',
};
const icon = (k) =>
  '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  icons[k] +
  '"/></svg>';
document.querySelectorAll('[data-icon]').forEach((e) => (e.innerHTML = icon(e.dataset.icon)));
const marks = {
  backup:
    '<rect x="2" y="2" width="36" height="36" rx="10" fill="#e1f4ef"/><path d="M12 12v6h6M12 18a9 9 0 1 1 1 7M21 15v6l4 2" stroke="#087e70" stroke-width="2.7" stroke-linejoin="round" stroke-linecap="round" fill="none"/>',
  silo: '<ellipse cx="20" cy="8" rx="16" ry="6" fill="#28baa4"/><path fill="#159e89" d="M4 12q16 10 32 0v7q-16 11-32 0Z"/><path fill="#087e70" d="M4 22q16 11 32 0v8c0 10-32 10-32 0Z"/>',
  web: '<rect x="1" y="1" width="38" height="38" rx="11" fill="#527eef"/><circle cx="26" cy="13" r="4" fill="#ffda84"/><path d="m6 28 10-13 8 10 5-5 6 8q-1 4-6 4H11q-4 0-5-4" fill="white"/>',
  api: '<rect x="1" y="1" width="38" height="38" rx="11" fill="#527eef"/><path d="m13 14-6 6 6 6m14-12 6 6-6 6M23 10l-6 20" stroke="white" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" fill="none"/>',
};
const mobile = matchMedia('(max-width:760px)');
const colors = { Route: '#497de2', Policy: '#138775' };
const escapeText = (value) =>
  String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
let nodes = [],
  edges = [],
  groups = [],
  filter = '',
  scale = 1,
  dx = 0,
  dy = 0,
  base = 1,
  width = 0,
  height = 0;
const fullName = (n) => [capitalize(n.App), name(n)].filter(Boolean).join(' · ');
const related = (n) => edges.filter((e) => e.From === n.ID || e.To === n.ID);
function logo(n) {
  if (isBackup(n)) return `<svg class="logo" viewBox="0 0 40 40">${marks.backup}</svg>`;
  if (n.Cron) return icon('clock');
  const key = n.Kind === 'Ingress class' ? n.Name : n.Kind;
  const file = new Map([
    ['Atlas', 'mark'],
    ['Traefik', 'traefik'],
    ['Authentik', 'authentik'],
    ['Authentik worker', 'authentik'],
    ['PostgreSQL', 'postgres'],
    ['tailscale', 'tailscale'],
  ]).get(key);
  if (file) return `<img alt="" class="logo" src="/atlas/${file}.svg">`;
  const mark = n.Kind === 'Silo' ? marks.silo : n.Name === 'frontend' ? marks.web : marks.api;
  return `<svg class="logo" viewBox="0 0 40 40">${mark}</svg>`;
}
function protection(routes) {
  if (!routes.length) return '';
  const covered = routes.every((e) => e.Authentik);
  const description = covered
    ? 'All shown routes use Authentik'
    : 'At least one shown route lacks Authentik';
  return `<span class="protection ${covered ? 'locked' : 'unlocked'}" title="${description}">${icon(covered ? 'locked' : 'unlocked')}Authentik · ${covered ? 'Yes' : 'No'}</span>`;
}
const expanded = new Set();
let metrics = null;
function readings(key, compact = false) {
  if (!metrics) return '';
  return `<span class="usage${compact ? ' compact' : ''}" data-reading="${escapeText(key)}"></span>`;
}
function updateMetrics() {
  const server = $('server');
  server.hidden = !metrics;
  if (!metrics) return;
  server.innerHTML = serverSummary(metrics.Server, narrow.matches) + icon('next');
  const totals = new Map(groups.map((g) => [g.key, aggregate(g.members, metrics.Workloads)]));
  for (const n of nodes) totals.set(n.ID, aggregate([n], metrics.Workloads));
  document.querySelectorAll('[data-reading]').forEach((el) => {
    const key = el.dataset.reading;
    const value = totals.get(key);
    el.innerHTML = usage(value, mobile.matches && el.classList.contains('compact'));
  });
  if ($('panel').open && $('metrics-detail'))
    $('metrics-detail').innerHTML = detailReadings(inspected);
}
function detailReadings(id) {
  if (!id) return serverDetails(metrics.Server, escapeText);
  const node = nodes.find((n) => n.ID === id);
  if (!node) return '';
  const value = metrics.Workloads?.[id] ?? aggregate([node], metrics.Workloads);
  return (isBackup(node) ? '<h3>Request pod</h3>' : '') + workloadDetails(value, escapeText);
}
const narrow = matchMedia('(max-width: 1100px)');
narrow.onchange = updateMetrics;
$('server').onclick = () =>
  panel('Server', `<div id="metrics-detail">${detailReadings(null)}</div>`);
function groupLogo(g) {
  const app = g.members.find((n) => n.IconPath);
  if (app) return `<img class="logo" alt="" src="${escapeText(app.IconPath)}">`;
  return g.app ? icon('map') : logo(g.members[0]);
}
function readiness(members) {
  const workloads = members.filter((n) => n.Desired !== null);
  if (!workloads.length) return '';
  const status = workloads.some((n) => n.Ready < n.Desired)
    ? 'warning'
    : workloads.some((n) => n.Desired)
      ? ''
      : 'idle';
  const total = (key) => workloads.reduce((count, n) => count + n[key], 0);
  return `<i class="${status}" title="${total('Ready')}/${total('Desired')} ready"></i>`;
}
function card(n, qualified = false, searchResult = false) {
  const subtitle = isBackup(n)
    ? backupStatus(n.Cron)
    : n.Cron
      ? 'CronJob · ' + n.Namespace
      : n.Namespace || n.Kind;
  const stats = n.Kind === 'Ingress class' || searchResult ? '' : readings(n.ID);
  return `<button class="item" data-id="${escapeText(n.ID)}" title="${escapeText(isBackup(n) ? name(n) : n.ID)}">${logo(n)}<span><b>${escapeText(qualified ? fullName(n) : name(n))}</b><small>${escapeText(subtitle)}</small>${!n.App || qualified ? protection(n.routes) : ''}${stats}</span>${readiness([n])}<span class="push muted">${related(n).length}</span>${icon('next')}</button>`;
}
function mapCard(g, active) {
  const n = g.members[0];
  const open = expanded.has(g.key);
  const role = {
    'Ingress class': 'Ingress class',
    Traefik: 'Gateway',
    Authentik: 'Sign-in',
    PostgreSQL: 'Database',
    Silo: 'Object storage',
  };
  const label = escapeText(g.label);
  const subtitle = isBackup(n) ? backupStatus(n.Cron) : role[g.kind] || n.Namespace;
  const action = g.app
    ? `data-expand="${escapeText(g.key)}" aria-expanded="${open}"`
    : `data-id="${escapeText(n.ID)}"`;
  const badge = protection(g.routes);
  const tile = document.createElement('div');
  tile.className = 'node' + (g.members.some(active) ? '' : ' dim');
  Object.assign(tile.style, {
    left: g.x - g.w / 2 + 'px',
    top: g.y + 'px',
    width: g.w + 'px',
    height: g.h + 'px',
  });
  const stats = g.kind === 'Ingress class' ? '' : readings(g.key, true);
  tile.innerHTML = `<button class="tile" ${action} title="${label}">${groupLogo(g)}<span><b>${label}</b>${badge || '<small>' + escapeText(subtitle) + '</small>'}</span>${readiness(g.members)}${g.app ? '<span class="toggle">' + icon('next') + '</span>' : ''}${stats}</button>`;
  if (g.app && open) {
    for (const m of g.members) {
      tile.insertAdjacentHTML(
        'beforeend',
        `<button class="member" data-id="${escapeText(m.ID)}" title="${escapeText(m.ID)}">${m.Cron ? icon('clock') : readiness([m])}<span>${escapeText(name(m))}</span>${icon('next')}</button>`,
      );
    }
  }
  $('world').append(tile);
}

function drawEdge({ from: a, to: b, kind, label, offset }) {
  const compact = mobile.matches;
  const gap = compact ? 13 : 22;
  let path, x, y;
  if (a.y === b.y) {
    const dir = Math.sign(b.x - a.x);
    const start = a.x + (dir * a.w) / 2,
      end = b.x - dir * (b.w / 2 + 6);
    y = a.y + (compact ? 56 : 43) + offset;
    x = (start + end) / 2;
    if (Math.abs(end - start) < a.w) {
      path = `M${start} ${y}H${end}`;
    } else {
      y = a.y - 15 + offset;
      path = `M${a.x} ${a.y}V${y}H${b.x}V${b.y - 6}`;
    }
    y -= 10;
  } else if (a.section === 'Access' && b.section === 'Storage') {
    // The media route and identity database grants bypass the app row.
    const dir = b.x < width / 2 ? -1 : 1;
    const rail = (dir < 0 ? 12 : width - 12) + offset;
    const start = a.x + (dir * a.w) / 3 + offset;
    const end = b.x + dir * (b.w / 2 + 6);
    y = b.y + b.h / 2 + offset;
    const top = a.y + a.h + gap + offset;
    path = `M${start} ${a.y + a.h}V${top}H${rail}V${y}H${end}`;
    x = (end + rail) / 2;
    y -= 11;
  } else {
    const down = b.y > a.y;
    const start = a.y + (down ? a.h : 0);
    const end = b.y + (down ? -6 : b.h + 6);
    const mid = (start + end) / 2;
    const sx = a.x + offset + (Math.sign(b.x - a.x) * a.w) / 6;
    const tx = b.x + offset + (Math.sign(a.x - b.x) * b.w) / 6;
    path = `M${sx} ${start}C${sx} ${mid},${tx} ${mid},${tx} ${end}`;
    x = tx;
    y = down ? end - 13 : end + 21;
  }
  const title = escapeText(label);
  const caption = label.startsWith('/signed-media/') && b.kind === 'Silo' ? 'Signed media' : title;
  const visible = !filter || filter === kind;
  const showLabel =
    visible &&
    !compact &&
    (!offset || kind === 'Route' || filter === 'Policy') &&
    caption.length <= 15 &&
    label !== '/';
  return `<g class="edge ${visible ? '' : 'dim'}"><title>${title}</title><path d="${path}" fill="none" stroke="${colors[kind]}" stroke-width="2" marker-end="url(#${kind})"/>${showLabel ? '<text text-anchor="middle" x="' + x + '" y="' + y + '" fill="' + colors[kind] + '">' + caption + '</text>' : ''}</g>`;
}

function render() {
  const visible = edges.filter((e) => !filter || e.Kind === filter);
  const active = (n) => !filter || visible.some((e) => e.From === n.ID || e.To === n.ID);
  $('meta').textContent =
    nodes.filter(active).length +
    ' resources · ' +
    visible.length +
    (visible.length === 1 ? ' connection' : ' connections');
  const world = $('world');
  world.replaceChildren();
  const map = layout(groups, expanded, mobile.matches, !!metrics);
  width = map.width;
  height = map.height;
  const defs = Object.entries(colors)
    .map(
      ([type, color]) =>
        `<marker id="${type}" viewBox="0 0 8 10" markerWidth="8" markerHeight="10" refX="2" refY="5" orient="auto" markerUnits="userSpaceOnUse"><path d="M0 0L8 5L0 10Z" fill="${color}"/></marker>`,
    )
    .join('');
  world.innerHTML = `<svg aria-hidden="true"><defs>${defs}</defs>${connections(groups, edges).map(drawEdge).join('')}</svg>`;
  $('list').replaceChildren();
  for (const lane of map.lanes) {
    const heading = document.createElement('h3');
    heading.textContent = lane.title;
    heading.style.top = lane.y + 'px';
    world.append(heading);
    const entries = [];
    for (const g of lane.items) {
      mapCard(g, active);
      const rows = g.members
        .filter(active)
        .map((n) => card(n))
        .join('');
      if (rows)
        entries.push(
          g.app
            ? `<section class="appitems"><h3>${groupLogo(g)}<span>${escapeText(g.label)}</span>${protection(g.routes)}</h3>${readings(g.key)}${rows}</section>`
            : rows,
        );
    }
    if (entries.length)
      $('list').insertAdjacentHTML('beforeend', `<h3>${lane.title}</h3>${entries.join('')}`);
  }
  const infra = groups
    .filter((g) => g.section === 'Infrastructure')
    .flatMap((g) => g.members.filter(active));
  $('infra').hidden = !infra.length;
  $('infraCount').textContent = infra.length;
  $('infraItems').innerHTML = infra.map((n) => card(n, true)).join('');
  $('legend').innerHTML = ['', 'Route', 'Policy']
    .map(
      (k) =>
        `<button data-filter="${k}" aria-pressed="${k === filter}" class="${k === filter ? 'active' : ''}">${k ? '<i class="swatch"></i>' + k : 'All flows'}</button>`,
    )
    .join('');
  $('notice').hidden = map.lanes.length > 0;
  if (nodes.length && !map.lanes.length) $('infra').open = true;
  $('notice').textContent = nodes.length
    ? 'Only infrastructure workloads discovered.'
    : 'No deployments discovered in scope.';
  if (!visible.length && filter) $('list').textContent = 'No matching connections.';
  updateMetrics();
}
function transform() {
  $('world').style.transform =
    `translate(${dx}px,${dy}px) scale(${base * scale}) translate(${-width / 2}px,${-height / 2}px)`;
  $('percent').textContent = Math.round(scale * 100) + '%';
}
function fit() {
  if (v.hidden) return;
  base = Math.min(1.2, v.clientWidth / width, v.clientHeight / height);
  scale = 1;
  dx = dy = 0;
  transform();
}
function zoom(by) {
  const next = Math.max(0.55, Math.min(Math.max(3, 2 / base), scale + by));
  dx *= next / scale;
  dy *= next / scale;
  scale = next;
  transform();
}
$('plus').onclick = () => zoom(0.15);
$('minus').onclick = () => zoom(-0.15);
$('fit').onclick = $('percent').onclick = fit;
let drag;
const v = $('viewport');
v.onpointerdown = (e) => {
  if (e.target.closest('button')) return;
  v.setPointerCapture(e.pointerId);
  drag = [e.clientX - dx, e.clientY - dy];
  v.style.cursor = 'grabbing';
};
v.onpointermove = (e) => {
  if (drag) {
    dx = e.clientX - drag[0];
    dy = e.clientY - drag[1];
    transform();
  }
};
v.onlostpointercapture = () => {
  drag = null;
  v.style.cursor = 'grab';
};
v.onwheel = (e) => {
  e.preventDefault();
  zoom(e.deltaY > 0 ? -0.08 : 0.08);
};
document.addEventListener(
  'error',
  (event) => {
    const image = event.target;
    if (image instanceof HTMLImageElement && image.classList.contains('logo'))
      image.outerHTML = icon('map');
  },
  true,
);
function view(list) {
  $('list').hidden = !list;
  v.hidden = $('zoom').hidden = list;
  $('listButton').classList.toggle('active', list);
  $('mapButton').classList.toggle('active', !list);
  if (!list) fit();
}
$('mapButton').onclick = () => view(false);
$('listButton').onclick = () => view(true);
let inspected;
function panel(title, html) {
  inspected = null;
  $('title').textContent = title;
  $('content').innerHTML = html;
  if (!$('panel').open) $('panel').showModal();
  $('panel').scrollTop = 0;
}
$('close').onclick = () => $('panel').close();
$('panel').onclick = (e) => {
  if (
    e.target === $('panel') &&
    !document.elementFromPoint(e.clientX, e.clientY)?.closest('dialog > div') &&
    (e.offsetX < 0 ||
      e.offsetY < 0 ||
      e.offsetX > e.target.clientWidth ||
      e.offsetY > e.target.clientHeight)
  )
    $('panel').close();
};
function details(id) {
  const n = nodes.find((n) => n.ID === id);
  if (!n) return;
  const links = new Map();
  for (const e of related(n)) {
    const key = e.Kind === 'Policy' ? JSON.stringify([e.From, e.To, e.Label]) : e;
    if (!links.has(key)) links.set(key, { edge: e, evidence: [] });
    links.get(key).evidence.push(`<small>${escapeText(e.Evidence)}</small>`);
  }
  const rows = [...links.values()].map(({ edge: e, evidence }) => {
    const target = e.From === id ? e.To : e.From;
    const other = nodes.find((item) => item.ID === target);
    const badge = e.Kind === 'Route' && isApp(target === e.To ? other : n) ? protection([e]) : '';
    return `<button class="link" data-id="${escapeText(target)}">${target === e.To ? 'To' : 'From'} ${escapeText(fullName(other))}<small>${e.Kind} · ${escapeText(e.Label)}</small>${badge}${evidence.join('')}</button>`;
  });
  const health = n.Desired === null ? '' : `<p>${n.Ready} of ${n.Desired} replicas ready</p>`;
  const summary = n.Cron ? scheduleDetails(n, escapeText) : `<p>${escapeText(n.ID)}</p>${health}`;
  const stats =
    metrics && n.Kind !== 'Ingress class'
      ? `<div id="metrics-detail">${detailReadings(n.ID)}</div>`
      : '';
  const refreshing = inspected === id && $('panel').open;
  const scroll = refreshing ? $('panel').scrollTop : 0;
  const restore = refreshing && document.activeElement === $('run-now') && !!$('run-now');
  panel(
    fullName(n),
    `${summary}${stats}<h3>Connections</h3>${rows.join('') || '<p>No matching routes or policy peers in scope.</p>'}`,
  );
  if (n.Cron) bindRun(n, $('run-now'), $('run-status'));
  if (restore) ($('run-now') || $('close')).focus();
  if (refreshing && !restore) $('panel').scrollTop = scroll;
  inspected = id;
}
document.addEventListener('click', (e) => {
  const button = e.target.closest('button');
  if (!button) return;
  if (button.dataset.id) details(button.dataset.id);
  if (button.dataset.expand) {
    const key = button.dataset.expand;
    if (expanded.has(key)) expanded.delete(key);
    else expanded.add(key);
    render();
    fit();
    document
      .querySelector('[data-expand="' + CSS.escape(key) + '"]')
      ?.focus({ preventScroll: true });
  }
  if ('filter' in button.dataset) {
    filter = button.dataset.filter;
    render();
  }
});
$('about').onclick = () =>
  panel(
    'About Atlas',
    '<p>Expand an application to see its components. Select a resource to inspect its replica count and connections. Infrastructure lists supporting workloads.</p><p>Authentik shows Yes when every visible route to the app names the platform’s Authentik middleware. No means at least one route lacks that reference. Other access controls may still apply.</p><p>Routes follow Ingress rules through Services. Policy arrows show individual NetworkPolicy grants. Neither confirms live traffic or end-to-end access.</p><p>Green indicates ready replicas, amber indicates a shortfall and gray indicates a scaled-down workload.</p>',
  );
function search() {
  panel(
    'Find a resource',
    '<input type="search" id="query" placeholder="Search by app, component or namespace" aria-label="Search resources"><div id="results"></div>',
  );
  const q = $('query');
  q.oninput = () => {
    const matches = nodes.filter((n) =>
      [fullName(n), n.ID, n.Instance, n.Kind]
        .join(' ')
        .toLowerCase()
        .includes(q.value.trim().toLowerCase()),
    );
    $('results').innerHTML =
      matches.map((n) => card(n, true, true)).join('') || '<p>No matching resources</p>';
  };
  q.onkeydown = (e) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      $('panel').close();
    }
    if (e.key === 'Enter') $('results').querySelector('button')?.click();
  };
  q.oninput();
  q.focus();
}
$('search').onclick = search;
if (!/Mac|iPhone|iPad/.test(navigator.platform))
  document.querySelector('kbd').textContent = 'Ctrl K';
document.onkeydown = (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    search();
  }
};
mobile.onchange = () => {
  render();
  fit();
};
window.onresize = fit;

const layoutKey = () =>
  groups.map((g) => g.key + ':' + g.section + ':' + g.members.length).join('|');
let loading = false;
async function refresh() {
  if (loading) return;
  loading = true;
  try {
    const response = await fetch('/atlas/api/graph', { signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw Error();
    const { Graph, Updated } = await response.json();
    const previous = layoutKey();
    nodes = Graph.Nodes;
    edges = Graph.Edges;
    groups = groupNodes(nodes, edges);
    $('status').textContent = Graph.Demo
      ? 'Demo data'
      : 'Updated ' + new Date(Updated).toLocaleTimeString();
    render();
    if ($('panel').open && inspected) {
      if (nodes.some((n) => n.ID === inspected)) details(inspected);
      else $('panel').close();
    } else if ($('panel').open && $('query')) {
      $('query').oninput();
    }
    if (previous !== layoutKey() || !nodes.length) fit();
    else transform();
  } catch {
    nodes = [];
    edges = [];
    groups = [];
    $('panel').close();
    render();
    $('status').textContent = 'Unavailable';
    $('notice').textContent =
      'Inventory unavailable. Check access and cluster permissions. Retrying…';
  } finally {
    loading = false;
  }
}
const events = new EventSource('/atlas/api/events');
events.onmessage = refresh;
events.onerror = refresh;
setInterval(refresh, 65000);
refresh();

async function refreshMetrics() {
  const enabled = !!metrics;
  let retry = 30000;
  try {
    const response = await fetch('/atlas/api/metrics', { signal: AbortSignal.timeout(10000) });
    if (response.status === 404) {
      metrics = null;
    } else {
      if (!response.ok) throw Error();
      metrics = await response.json();
    }
  } catch {
    metrics = {};
    retry = 10000;
  }
  if (enabled !== !!metrics && nodes.length) {
    render();
    fit();
    if ($('panel').open && inspected) details(inspected);
    else if (!metrics && $('metrics-detail')) $('panel').close();
  } else updateMetrics();
  setTimeout(refreshMetrics, retry);
}
refreshMetrics();
