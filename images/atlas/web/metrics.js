import { bytes } from './schedules.js';

const available = Number.isFinite;
const number = (v) => v.toLocaleString(undefined, { maximumFractionDigits: 2 });
const cpu = (v) =>
  v > 0 && v < 0.001 ? '&lt;0.001' : v.toLocaleString(undefined, { maximumFractionDigits: 3 });
const memory = (v) => (v >= 2 ** 30 ? number(v / 2 ** 30) + ' GiB' : number(v / 2 ** 20) + ' MiB');
const percent = (used, total) => Math.round((100 * used) / total) + '%';

export function aggregate(members, workloads) {
  if (!workloads) return null;
  if (members.some((n) => (n.Ready > 0 || n.Cron?.Active > 0) && !workloads[n.ID])) return null;
  const active = members.map((n) => workloads[n.ID]).filter(Boolean);
  if (!active.length) return { idle: true };
  const sum = (key) =>
    active.every((m) => available(m[key])) ? active.reduce((total, m) => total + m[key], 0) : null;
  return {
    CPU: sum('CPU'),
    CPULimit: sum('CPULimit'),
    Memory: sum('Memory'),
    MemoryLimit: sum('MemoryLimit'),
  };
}

function pair(used, limit, format, compact) {
  if (compact && available(used) && limit > 0) return percent(used, limit);
  const reading = available(used) ? format(used) : '—';
  if (compact) return reading;
  return reading + ' / ' + (limit > 0 ? format(limit) : 'No limit');
}

export function usage(m, compact = false) {
  if (!m) return 'Metrics unavailable';
  if (m.idle) return 'No active pods';
  return `<span>CPU <em>${pair(m.CPU, m.CPULimit, cpu, compact)}</em></span>
          <span>RAM <em>${pair(m.Memory, m.MemoryLimit, memory, compact)}</em></span>`;
}

function capacity(label, used, total, format) {
  const reading = available(used) ? format(used) : 'Unavailable';
  const meter =
    available(used) && total > 0
      ? `<meter min="0" max="${total}" value="${used}" aria-label="${label} used"></meter>`
      : '';
  return `<div class="capacity"><div><b>${label}</b><span>${reading} / ${total > 0 ? format(total) : 'No limit'}${meter ? ' · ' + percent(used, total) : ''}</span></div>${meter}</div>`;
}

export function workloadDetails(m, escape) {
  if (!m || m.idle) return '<p>' + usage(m) + '</p>';
  const request = (value, format) => (available(value) ? format(value) : 'None');
  return `<h3>Usage / limits</h3>
    ${capacity('CPU cores', m.CPU, m.CPULimit, cpu)}
    ${capacity('Memory', m.Memory, m.MemoryLimit, memory)}
    <p>Requested CPU ${request(m.CPURequest, cpu)} · RAM ${request(m.MemoryRequest, memory)}</p>
    ${m.Partial ? '<p>Waiting for complete container readings.</p>' : m.Updated ? '<small>Sampled ' + escape(new Date(m.Updated).toLocaleTimeString()) + '</small>' : ''}`;
}

const thermal = (s) => (available(s.TemperatureC) ? number(s.TemperatureC) + ' °C' : 'Unavailable');

export function serverSummary(s, compact) {
  if (!s) return 'Server metrics unavailable';
  const reading = (label, used, total, format) => {
    if (!available(used) || !total) return `<span>${label}<b>—</b></span>`;
    return `<span>${label}<b>${compact ? percent(used, total) : format(used) + ' / ' + format(total)}</b></span>`;
  };
  const disks = s.Disks || [];
  const disk = disks.reduce(
    (worst, d) => (!worst || d.Used / d.Total > worst.Used / worst.Total ? d : worst),
    null,
  );
  return (
    reading(compact ? 'CPU' : 'CPU cores', s.CPU, s.CPUTotal, cpu) +
    reading('RAM', s.Memory, s.MemoryTotal, memory) +
    reading(disks.length > 1 ? 'Fullest disk' : 'Disk', disk?.Used, disk?.Total, bytes) +
    `<span>Temp<b>${available(s.TemperatureC) ? thermal(s) : '—'}</b></span>`
  );
}

export function serverDetails(s, escape) {
  if (!s) return '<p>No recent host readings. Check the Atlas host collector.</p>';
  const uptime = s.UptimeSeconds;
  const disks = (s.Disks || [])
    .map(
      (d) =>
        capacity(escape(d.Name), d.Used, d.Total, bytes) +
        (available(d.Available) ? '<small>' + bytes(d.Available) + ' available</small>' : ''),
    )
    .join('');
  return `<p>Sampled ${escape(new Date(s.Updated).toLocaleString())}</p>
    ${capacity('CPU cores', s.CPU, s.CPUTotal, cpu)}
    ${capacity('Memory', s.Memory, s.MemoryTotal, memory)}
    <p>CPU temperature · ${thermal(s)}</p>
    ${available(uptime) ? '<p>Uptime · ' + Math.floor(uptime / 86400) + 'd ' + (Math.floor(uptime / 3600) % 24) + 'h ' + (Math.floor(uptime / 60) % 60) + 'm</p>' : ''}
    <h3>Filesystems</h3>${disks || '<p>Disk readings unavailable.</p>'}`;
}
