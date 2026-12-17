const $ = (id) => document.getElementById(id);
const icons = {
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
  silo: '<ellipse cx="20" cy="8" rx="16" ry="6" fill="#28baa4"/><path fill="#159e89" d="M4 12q16 10 32 0v7q-16 11-32 0Z"/><path fill="#087e70" d="M4 22q16 11 32 0v8c0 10-32 10-32 0Z"/>',
  web: '<rect x="1" y="1" width="38" height="38" rx="11" fill="#527eef"/><circle cx="26" cy="13" r="4" fill="#ffda84"/><path d="m6 28 10-13 8 10 5-5 6 8q-1 4-6 4H11q-4 0-5-4" fill="white"/>',
  api: '<rect x="1" y="1" width="38" height="38" rx="11" fill="#527eef"/><path d="m13 14-6 6 6 6m14-12 6 6-6 6M23 10l-6 20" stroke="white" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" fill="none"/>',
};
const mobile = matchMedia('(max-width:760px)');
const laneWidth = 341;
const laneHeight = 230;
const colors = { Route: '#497de2', Policy: '#138775' };
const escapeText = (value) =>
  String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
const capitalize = (s) => s.charAt(0).toUpperCase() + s.slice(1);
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
const name = (n) =>
  ['Deployment', 'Component', 'Ingress class'].includes(n.Kind) ? capitalize(n.Name) : n.Kind;
const fullName = (n) => [capitalize(n.App), name(n)].filter(Boolean).join(' · ');
const related = (n) => edges.filter((e) => e.From === n.ID || e.To === n.ID);
function logo(n) {
  const key = n.Kind === 'Ingress class' ? n.Name : n.Kind;
  const file = new Map([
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
const isApp = (n) => ['Component', 'Deployment', 'Atlas'].includes(n.Kind);
function protection(routes) {
  if (!routes.length) return '';
  const covered = routes.every((e) => e.Authentik);
  const description = covered
    ? 'All shown routes use Authentik'
    : 'At least one shown route lacks Authentik';
  return `<span class="protection ${covered ? 'locked' : 'unlocked'}" title="${description}">${icon(covered ? 'locked' : 'unlocked')}Authentik · ${covered ? 'Yes' : 'No'}</span>`;
}
function card(n, list = false, qualified = false) {
  const ready =
    n.Desired === null
      ? ''
      : `<i class="${!n.Desired ? 'idle' : n.Ready < n.Desired ? 'warning' : ''}" title="${n.Ready}/${n.Desired} ready"></i>`;
  const role = n.Kind === 'Ingress class' ? 'Ingress class' : n.Namespace;
  const badge = !n.App || qualified ? protection(n.routes) : '';
  return `<button class="${list ? 'item' : 'node'}" data-id="${escapeText(n.ID)}" title="${escapeText(n.ID)}">${logo(n)}<span><b>${escapeText(qualified ? fullName(n) : name(n))}</b><small>${escapeText(role)}</small>${badge}</span>${ready}${list ? '<span class="push muted">' + related(n).length + '</span>' + icon('next') : ''}</button>`;
}
function groupNodes() {
  const byKey = new Map();
  for (const n of nodes) {
    n.routes = isApp(n) ? edges.filter((e) => e.Kind === 'Route' && e.To === n.ID) : [];
    const key = n.App ? [n.Namespace, n.Instance, n.App].join('/') : '@' + n.ID;
    if (!byKey.has(key))
      byKey.set(key, { app: n.App, instance: n.Instance, ns: n.Namespace, members: [] });
    byKey.get(key).members.push(n);
  }
  return [...byKey.values()];
}
function heading(g) {
  const duplicate = groups.some((other) => other !== g && other.app === g.app);
  const label = capitalize(g.app) + (duplicate ? ' · ' + g.ns + '/' + g.instance : '');
  return `<span title="${escapeText(label)}">${escapeText(label)}</span>${protection(g.members.flatMap((n) => n.routes))}`;
}
function column(g) {
  const kind = g.members[0].Kind;
  if (kind === 'Ingress class') return 0;
  if (kind === 'Traefik') return 1;
  if (['Silo', 'PostgreSQL'].includes(kind)) return 3;
  return 2;
}

// Lay out entire releases together. On phones, use rows instead of columns.
function layout() {
  const vertical = mobile.matches;
  const lanes = [0, 1, 2, 3]
    .map((i) => groups.filter((g) => column(g) === i))
    .filter((l) => l.length);
  const sizes = lanes.map((l) =>
    l.reduce(
      (sum, g) =>
        sum + g.members.length * (vertical ? 254 : 124) + (g.app && !vertical ? 62 : 0) + 26,
      0,
    ),
  );
  const extent = Math.max(1, ...sizes);
  width = vertical ? extent + 24 : lanes.length * laneWidth;
  height = vertical ? lanes.length * laneHeight : extent + 54;
  lanes.forEach((lane, i) => {
    let cursor = (extent - sizes[i]) / 2 + 13;
    for (const g of lane) {
      if (g.app && !vertical) cursor += 62;
      for (const n of g.members) {
        n.x = vertical ? cursor + 139 : i * laneWidth + 170;
        n.y = vertical ? i * laneHeight + 135 : cursor + 77;
        cursor += vertical ? 254 : 124;
      }
      cursor += 26;
    }
  });
}
function position(el, x, y, w, h) {
  Object.assign(el.style, { left: x + 'px', top: y + 'px' });
  if (w) Object.assign(el.style, { width: w + 'px', height: h + 'px' });
}
// Share the geometry, but keep both route and policy visible on a mixed link.
function links() {
  const pairs = new Map();
  for (const edge of edges) {
    const key = edge.From + '>' + edge.To;
    if (!pairs.has(key)) pairs.set(key, []);
    pairs.get(key).push(edge);
  }
  return [...pairs.values()].flatMap((pair) => {
    const selected = pair.filter((edge) => !filter || edge.Kind === filter);
    const rules = selected.length ? selected : pair;
    const kinds = [...new Set(rules.map((edge) => edge.Kind))];
    return kinds.map((kind, index) => {
      const matches = rules.filter((edge) => edge.Kind === kind);
      const labels = new Set(matches.map((edge) => edge.Label));
      const label =
        labels.size === 1
          ? matches[0].Label
          : labels.size + (kind === 'Route' ? ' paths' : ' port rules');
      return { ...matches[0], Label: label, offset: kinds.length === 1 ? 0 : index ? 1 : -1 };
    });
  });
}
function drawEdge(e) {
  const a = nodes.find((n) => n.ID === e.From),
    b = nodes.find((n) => n.ID === e.To);
  if (!a || !b) return '';
  const vertical = mobile.matches;
  let x = a.x,
    y = a.y,
    X = b.x,
    Y = b.y;
  const direction = Math.sign(vertical ? Y - y : X - x);
  let d, lx, ly;
  // A direct gateway-to-storage connection skips the application lane.
  // Keep it outside the cards, including when both endpoints are centered.
  const skipsLane = vertical ? Math.abs(Y - y) > laneHeight : Math.abs(X - x) > laneWidth;
  if (skipsLane && vertical) {
    const gutter = width - 18;
    const out = y + 72 * direction;
    const into = Y - 112 * direction;
    x += 66;
    X += 66;
    d = `M${x} ${y + 43 * direction}V${out}H${gutter}V${into}H${X}V${Y - 49 * direction}`;
    lx = (gutter + X) / 2;
    ly = into - 10;
  } else if (skipsLane) {
    const gutter = height - 24;
    const out = x + 165 * direction;
    const into = X - 165 * direction;
    y += 23;
    Y += 23;
    d = `M${x + 106 * direction} ${y}H${out}V${gutter}H${into}V${Y}H${X - 112 * direction}`;
    lx = (out + into) / 2;
    ly = gutter - 11;
  } else if (!direction) {
    if (vertical) {
      y += 43;
      Y += 43;
      d = `M${x} ${y}v30H${X}V${Y + 6}`;
      lx = (x + X) / 2;
      ly = y + 24;
    } else {
      x += 106;
      X += 106;
      d = `M${x} ${y}h38V${Y}H${X + 6}`;
      lx = x + 50;
      ly = (y + Y) / 2;
    }
  } else if (vertical) {
    y += 43 * direction;
    Y -= 49 * direction;
    const mid = (y + Y) / 2;
    d = `M${x} ${y}C${x} ${mid},${X} ${mid},${X} ${Y}`;
    lx = (x + X) / 2 + 28;
    ly = mid - 12;
  } else {
    x += 106 * direction;
    X -= 112 * direction;
    const mid = (x + X) / 2;
    d = `M${x} ${y}C${mid} ${y},${mid} ${Y},${X} ${Y}`;
    lx = mid;
    ly = (y + Y) / 2 - 11;
  }
  const limit = skipsLane && !vertical ? 36 : 16;
  const label = e.Label.length > limit ? e.Label.slice(0, limit - 1) + '…' : e.Label;
  const delta = e.offset * 3;
  const shift = skipsLane ? `${delta} ${delta}` : vertical ? `${delta} 0` : `0 ${delta}`;
  if (e.offset > 0) ly += 23;
  return `<g class="edge ${filter && e.Kind !== filter ? 'dim' : ''}"><path transform="translate(${shift})" d="${d}" fill="none" stroke="${colors[e.Kind]}" stroke-width="2" marker-end="url(#${e.Kind})"/><text text-anchor="middle" x="${lx}" y="${ly}" fill="${colors[e.Kind]}">${escapeText(label)}</text></g>`;
}
function render() {
  layout();
  const visible = edges.filter((e) => !filter || e.Kind === filter);
  const active = (n) => !filter || visible.some((e) => e.From === n.ID || e.To === n.ID);
  $('meta').textContent =
    nodes.filter(active).length +
    ' resources · ' +
    visible.length +
    (visible.length === 1 ? ' connection' : ' connections');
  const world = $('world');
  world.replaceChildren();
  $('list').replaceChildren();
  for (const g of groups) {
    const members = g.members.filter(active);
    const rows = members.map((n) => card(n, true)).join('');
    if (rows)
      $('list').insertAdjacentHTML(
        'beforeend',
        g.app ? `<section class="appitems"><h3>${heading(g)}</h3>${rows}</section>` : rows,
      );
    if (!g.app) continue;
    const first = g.members[0],
      last = g.members.at(-1);
    const box = document.createElement('div');
    box.className = 'appbox' + (members.length ? '' : ' dim');
    box.innerHTML = icon('map') + heading(g);
    position(box, first.x - 125, first.y - 96, last.x - first.x + 250, last.y - first.y + 158);
    world.append(box);
  }
  const defs = Object.entries(colors)
    .map(
      ([type, color]) =>
        `<marker id="${type}" viewBox="0 0 8 10" markerWidth="8" markerHeight="10" refX="2" refY="5" orient="auto" markerUnits="userSpaceOnUse"><path d="M0 0L8 5L0 10Z" fill="${color}"/></marker>`,
    )
    .join('');
  world.insertAdjacentHTML(
    'beforeend',
    `<svg width="${width}" height="${height}"><defs>${defs}</defs>${links().map(drawEdge).join('')}</svg>`,
  );
  for (const n of nodes) {
    world.insertAdjacentHTML('beforeend', card(n));
    const button = world.lastElementChild;
    position(button, n.x - 106, n.y - 43);
    button.classList.toggle('dim', !active(n));
  }
  $('legend').innerHTML = ['', 'Route', 'Policy']
    .map(
      (k) =>
        `<button data-filter="${k}" aria-pressed="${k === filter}" class="${k === filter ? 'active' : ''}">${k ? '<i class="swatch"></i>' + k : 'All flows'}</button>`,
    )
    .join('');
  $('notice').hidden = nodes.length > 0;
  $('notice').textContent = 'No deployments discovered in scope.';
  if (!visible.length && filter) $('list').textContent = 'No matching connections.';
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
  const rows = related(n).map((e) => {
    const target = e.From === id ? e.To : e.From;
    const other = nodes.find((item) => item.ID === target);
    const badge = e.Kind === 'Route' && isApp(target === e.To ? other : n) ? protection([e]) : '';
    return `<button class="link" data-id="${escapeText(target)}">${target === e.To ? 'To' : 'From'} ${escapeText(fullName(other))}<small>${e.Kind} · ${escapeText(e.Label)}</small>${badge}<small>${escapeText(e.Evidence)}</small></button>`;
  });
  const health = n.Desired === null ? '' : `<p>${n.Ready} of ${n.Desired} replicas ready</p>`;
  panel(
    fullName(n),
    `<p>${escapeText(n.ID)}</p>${health}<h3>Connections</h3>${rows.join('') || '<p>No matching routes or policy peers in scope.</p>'}`,
  );
  inspected = id;
}
document.addEventListener('click', (e) => {
  const button = e.target.closest('button');
  if (!button) return;
  if (button.dataset.id) details(button.dataset.id);
  if ('filter' in button.dataset) {
    filter = button.dataset.filter;
    render();
  }
});
$('about').onclick = () =>
  panel(
    'About Atlas',
    '<p>Each shaded area groups workloads from one application release. Select a resource to inspect its replica count and connections.</p><p>Authentik shows Yes when every visible route to the app names the platform’s Authentik middleware. No means at least one route lacks that reference. Other access controls may still apply.</p><p>Routes follow Ingress rules through Services. Policy arrows show individual NetworkPolicy grants. Neither confirms live traffic or end-to-end access.</p><p>Green indicates ready replicas, amber indicates a shortfall and gray indicates a scaled-down workload.</p>',
  );
function search() {
  panel(
    'Find a resource',
    '<input type="search" id="query" placeholder="Search by app, component or namespace" aria-label="Search resources"><div id="results"></div>',
  );
  const q = $('query');
  q.oninput = () => {
    const matches = nodes.filter((n) =>
      [fullName(n), n.ID, n.Instance]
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

let loading = false;
async function refresh() {
  if (loading) return;
  loading = true;
  try {
    const response = await fetch('/atlas/api/graph', { signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw Error();
    const { Graph, Updated } = await response.json();
    const changed = nodes.map((n) => n.ID).join('|') !== Graph.Nodes.map((n) => n.ID).join('|');
    nodes = Graph.Nodes;
    edges = Graph.Edges;
    groups = groupNodes();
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
    if (changed || !nodes.length) fit();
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
