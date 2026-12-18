const submissions = new Map();
const timestamp = (value) => (value ? new Date(value).toLocaleString() : 'Never');

export function scheduleDetails({ Namespace, Cron: cron }, escape) {
  const row = (key, value) =>
    `<div class="schedule-row"><span>${escape(key)}</span><b>${escape(value)}</b></div>`;
  const history = cron.Runs.map((r) => row(r.Trigger + ' · ' + timestamp(r.Created), r.State)).join(
    '',
  );
  return `<p>CronJob · ${escape(Namespace)}/${escape(cron.Name)}</p>
    ${row('Schedule', cron.Expression + ' · ' + cron.Zone)}
    ${row('Status', [cron.Suspended && 'Suspended', cron.Active && 'Active'].filter(Boolean).join(' · ') || 'Idle')}
    ${row('Last scheduled', timestamp(cron.LastScheduled))}
    ${row('Last scheduled success', timestamp(cron.LastSuccess))}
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
        `Run ${n.Namespace}/${n.Cron.Name} once now? The regular schedule will stay unchanged.`,
      )
    )
      return;
    const request = submitRun(n, fetch);
    submissions.set(n.ID, { revision, request });
    watch(request);
  };
}
