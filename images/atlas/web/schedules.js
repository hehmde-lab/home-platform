import { isBackup } from './topology.js';

const submissions = new Map();
const timestamp = (value) => (value ? new Date(value).toLocaleString() : 'Never');

export function backupStatus(cron) {
  if (cron.Active) return 'Running';
  if (cron.Suspended) return 'Suspended';
  if (cron.Drive?.Status === 'Disconnected') return 'Disconnected';
  if (cron.Runs[0]?.State === 'Failed') return 'Last run failed';
  return cron.Drive?.Status === 'Connected' ? 'Connected' : 'Scheduled';
}

export function bytes(value) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let i = 0;
  while (value >= 1000 && i < units.length - 1) {
    value /= 1000;
    i++;
  }
  return value.toLocaleString(undefined, { maximumFractionDigits: 1 }) + ' ' + units[i];
}

function driveDetails(drive, escape) {
  const reading = (label, value, time) =>
    `<div class="reading"><span>${label}</span><b>${escape(value)}</b>${
      time ? `<small>${escape(timestamp(time))}</small>` : ''
    }</div>`;
  const { Status, ObservedAt, TemperatureC, TemperatureAt, UsedBytes, AvailableBytes, CapacityAt } =
    drive ?? {};
  const temperature = Number.isFinite(TemperatureC) ? TemperatureC + ' °C' : 'Unavailable';
  const total = UsedBytes + AvailableBytes;
  const capacity =
    Number.isSafeInteger(UsedBytes) &&
    Number.isSafeInteger(AvailableBytes) &&
    total > 0 &&
    UsedBytes >= 0 &&
    AvailableBytes >= 0
      ? `<div class="capacity">
        <div><b>${bytes(UsedBytes)} used</b><span>${bytes(AvailableBytes)} available</span></div>
        <meter min="0" max="${total}" low="${total * 0.8}" high="${total * 0.9}" optimum="0" value="${UsedBytes}" aria-label="Drive space used" aria-valuetext="${bytes(UsedBytes)} of ${bytes(total)}"></meter>
        <small>${bytes(total)} usable${CapacityAt ? ' · ' + escape(timestamp(CapacityAt)) : ''}</small>
      </div>`
      : '<p>Drive space unavailable.</p>';
  return `<h3>Backup drive · local time</h3>
    <div class="readings">${reading('Drive status', Status || 'Unknown', ObservedAt)}
    ${reading('Last temperature', temperature, TemperatureAt)}</div>${capacity}`;
}

export function scheduleDetails(node, escape) {
  const { Namespace, Cron: cron } = node;
  const backup = isBackup(node);
  const row = (key, value) =>
    `<div class="schedule-row"><span>${escape(key)}</span><b>${escape(value)}</b></div>`;
  const history = cron.Runs.map((r) => row(r.Trigger + ' · ' + timestamp(r.Created), r.State)).join(
    '',
  );
  const intro = backup
    ? driveDetails(cron.Drive, escape) + '<h3>Backup job</h3>'
    : `<p>CronJob · ${escape(Namespace)}/${escape(cron.Name)}</p>`;
  const daily = backup && /^(\d|[0-5]\d) (\d|[01]\d|2[0-3]) \* \* \*$/.exec(cron.Expression);
  const schedule = daily
    ? `Daily at ${daily[2].padStart(2, '0')}:${daily[1].padStart(2, '0')} ${cron.Zone === 'Etc/UTC' ? 'UTC' : cron.Zone}`
    : cron.Expression + ' · ' + cron.Zone;
  return `${intro}
    ${row('Schedule', schedule)}
    ${row('Status', [cron.Suspended && 'Suspended', cron.Active && 'Active'].filter(Boolean).join(' · ') || 'Idle')}
    ${backup ? '' : row('Last scheduled', timestamp(cron.LastScheduled))}
    ${backup ? row('Last known success', cron.LastSuccess ? timestamp(cron.LastSuccess) : 'Unavailable') : row('Last scheduled success', timestamp(cron.LastSuccess))}
    <h3>Recent runs · local time</h3>${history || '<p>No retained runs.</p>'}
    <p id="run-status" role="status"></p>
    ${cron.Revision ? '<button id="run-now">Run now</button>' : ''}`;
}

export async function submitRun({ Namespace, Cron }, send) {
  const { Name, Revision } = Cron;
  try {
    const response = await send('/atlas/api/runs', {
      method: 'POST',
      redirect: 'error',
      mode: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Atlas-Action': 'run' },
      body: JSON.stringify({ Namespace, Name, Revision }),
      signal: AbortSignal.timeout(25000),
    });
    if (response.status === 201)
      return { created: true, message: 'Job created. Waiting for the next inventory refresh.' };
    if (response.status === 409)
      return { message: 'Already running or changed. Check the next inventory refresh.' };
    if ([401, 403].includes(response.status))
      return { message: 'Access denied. Check your session and run permissions.' };
  } catch {
    // A timeout can happen after creation. Never resubmit automatically.
  }
  return { message: 'Run unconfirmed. Check recent runs before trying again.' };
}

export function bindRun(n, button, status) {
  const revision = n.Cron.Revision;
  const existing = submissions.get(n.ID);
  if (existing?.revision !== revision) submissions.delete(n.ID);
  if (!button) return;
  function watch(request) {
    button.disabled = true;
    status.textContent = 'Starting…';
    request.then(({ created, message }) => {
      status.textContent = message;
      if (!created) {
        button.disabled = false;
        if (submissions.get(n.ID)?.request === request) submissions.delete(n.ID);
      }
    });
  }
  if (submissions.has(n.ID)) watch(existing.request);
  button.onclick = () => {
    if (
      !confirm(
        `Run ${isBackup(n) ? 'Backup' : n.Namespace + '/' + n.Cron.Name} once now? The regular schedule will stay unchanged.`,
      )
    )
      return;
    const request = submitRun(n, fetch);
    submissions.set(n.ID, { revision, request });
    watch(request);
  };
}
