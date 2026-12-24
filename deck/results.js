'use strict';

function readSummary(text) {
  // net-bench summaries contain only numeric fields and controlled labels.
  const [header, ...lines] = text.trim().split(/\r?\n/);
  const fields = header.split(',');
  const required = ['workload', 'payload', 'connections', 'in_flight', 'threads',
    'flavor', 'throughput_rps', 'cpu_us_per_op', 'p99_us'];
  if (text.includes('"') || !required.every(key => fields.includes(key)) ||
      fields.includes('baseline_throughput_rps') || new Set(fields).size !== fields.length) {
    throw new Error('Choose an unmodified net-bench summary.csv, not a comparison or raw sample.');
  }
  const result = new Map();
  for (const [i, line] of lines.entries()) {
    const cells = line.split(',');
    const row = Object.fromEntries(fields.map((field, j) => [field, cells[j]]));
    const invalid = new Error(`Invalid summary row ${i + 2}.`);
    if (cells.length !== fields.length || !row.flavor || !row.workload) throw invalid;
    if (row.stage === 'discovery') continue;
    if ('stage' in row && row.stage !== 'confirmed') throw invalid;
    const dimensions = ['payload', 'connections', 'in_flight', 'threads'];
    if ('target_rps' in row) dimensions.push('target_rps');
    if (dimensions.some(key => !/^[1-9]\d*$/.test(row[key]))) throw invalid;
    if ('matched_cpu_us_per_op' in row) {
      row.cpu_us_per_op = row.matched_cpu_us_per_op || null;
    }
    for (const key of ['throughput_rps', 'cpu_us_per_op', 'p99_us']) {
      if (row[key] === null) continue;
      if (!row[key].trim() || !Number.isFinite(+row[key]) || +row[key] < 0) throw invalid;
      row[key] = +row[key];
    }
    if (row.throughput_rps === 0) throw invalid;
    const rate = row.target_rps ? ` · ${row.target_rps} req/s` : '';
    const workload = row.case ? `${row.workload} / ${row.case}` : row.workload;
    const label = `${workload}${rate} · ${row.payload} B · ${row.connections} conn · depth ${row.in_flight} · ${row.threads} thr`;
    if (!result.has(label)) result.set(label, []);
    const rows = result.get(label);
    if (rows.some(r => r.flavor === row.flavor)) throw invalid;
    rows.push(row);
  }
  if (!result.size) throw new Error('No confirmed measurements in this report.');
  return result;
}

function initResults() {
  const slide = document.querySelector('#results');
  if (!slide) return;

  const message = slide.querySelector('p');
  const example = slide.querySelector('pre');
  message.setAttribute('role', 'status');
  message.insertAdjacentHTML('beforebegin', `
    <div class="tools">
      <label class="file">Open summary.csv<input type="file" accept=".csv,text/csv" id="csv"></label>
      <select id="load" aria-label="Workload and load" hidden></select>
      <select id="metric" aria-label="Metric" hidden>
        <option value="throughput_rps">Throughput · req/s</option>
        <option value="cpu_us_per_op">Client CPU · µs/op</option>
        <option value="p99_us">p99 latency · µs</option>
      </select>
    </div>`);
  const bars = document.createElement('div');
  bars.id = 'bars';
  bars.setAttribute('aria-live', 'polite');
  example.replaceWith(bars);
  const file = slide.querySelector('#csv');
  const load = slide.querySelector('#load');
  const metric = slide.querySelector('#metric');
  const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });
  let groups, source;

  function show(text, label) {
    groups = readSummary(text);
    source = label;
    // A two-stage collection can start with a lone TCP control.
    const loads = [...groups.keys()];
    load.replaceChildren(...loads.map(key => new Option(key, key)));
    load.value = loads.reduce((best, key) => groups.get(key).length > groups.get(best).length ? key : best);
    load.hidden = metric.hidden = false;
    draw();
  }

  function draw() {
    const rows = groups.get(load.value);
    const key = metric.value;
    const max = Math.max(...rows.map(row => row[key] ?? 0));
    bars.replaceChildren();
    for (const row of rows) {
      const line = document.createElement('div');
      const bar = document.createElement('b');
      const value = document.createElement('span');
      const miss = row.rate_status && row.rate_status !== 'matched';
      const n = row[key];
      bar.style.width = `${max && n !== null ? n / max * 100 : 0}%`;
      value.textContent = (n === null ? 'n/a' : number.format(n)) + (miss ? ' *' : '');
      if (miss) value.className = 'miss';
      line.append(row.flavor, bar, value);
      bars.append(line);
    }
    bars.scrollTop = 0;
    const direction = key === 'throughput_rps' ? 'Higher' : 'Lower';
    const warning = rows.some(r => r.rate_status && r.rate_status !== 'matched')
      ? ' * Missed target; do not compare as matched.' : '';
    message.textContent = `${source} · ${direction} is better.${warning}`;
  }

  file.addEventListener('change', async () => {
    const selected = file.files[0];
    if (!selected) return;
    load.hidden = metric.hidden = true;
    bars.replaceChildren();
    try {
      show(await selected.text(), 'Local CSV');
    } catch (error) {
      message.textContent = error.message;
    }
  });
  load.addEventListener('change', draw);
  metric.addEventListener('change', draw);
  show(example.textContent, message.textContent);
}
