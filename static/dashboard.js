'use strict';
(() => {
  const ids = ['VEH-001', 'VEH-002', 'VEH-003'];
  const $ = id => document.getElementById(id);
  const state = Object.fromEntries(ids.map(device_id => [device_id, {device_id, online:false, latest:null}]));
  const series = Object.fromEntries(ids.map(id => [id, []]));
  const alerts = Object.fromEntries(ids.map(id => [id, []]));
  let selected = ids[0], connected = false, socket, attempts = 0, timer, lastMessage = 0;
  const text = (id, value) => { $(id).textContent = value; };
  const format = (n, digits = 1) => Number.isFinite(n) ? n.toLocaleString(undefined, {maximumFractionDigits:digits}) : '—';
  const stamp = ts => new Date(ts).toLocaleTimeString();
  const cards = {};
  for (const id of ids) {
    const option = document.createElement('option'); option.value = id; option.textContent = id;
    $('vehicle-select').append(option);
    const card = document.createElement('button'); card.type = 'button';
    const name = document.createElement('strong'); name.textContent = id;
    const status = document.createElement('span'), energy = document.createElement('small');
    card.append(name, status, energy); card.addEventListener('click', () => select(id));
    $('fleet-grid').append(card); cards[id] = {card, status, energy};
  }
  function select(id) {
    selected = id; $('vehicle-select').value = id; render();
  }
  $('vehicle-select').addEventListener('change', event => select(event.target.value));

  function render() {
    for (const id of ids) {
      const item = state[id], {card, status, energy} = cards[id];
      card.setAttribute('aria-pressed', String(id === selected));
      status.textContent = !connected ? 'Connection lost' : item.online ? 'Online' : 'Offline';
      status.className = connected && item.online ? 'online' : '';
      energy.textContent = `${format(item.latest?.energy_wh, 3)} Wh consumed`;
    }
    const latest = state[selected].latest;
    for (const field of ['voltage', 'current', 'power', 'rpm', 'temperature', 'energy_wh']) {
      text(field, format(latest?.[field], field === 'energy_wh' ? 3 : field === 'rpm' ? 0 : 1));
    }
    text('last-update', latest ? `Last sample ${stamp(latest.timestamp)}${!connected || !state[selected].online ? ' · stale' : ''}` : 'Waiting for telemetry');
    text('coordinates', latest ? `Lat ${format(latest.latitude,6)} · Lon ${format(latest.longitude,6)}` : 'GPS —');
    const target = $('alerts'); target.replaceChildren();
    if (!alerts[selected].length) {
      const empty = document.createElement('p'); empty.className = 'empty'; empty.textContent = 'No threshold alerts recorded.'; target.append(empty);
    }
    for (const alert of alerts[selected]) {
      const row = document.createElement('div'); row.className = 'event';
      const label = document.createElement('span');
      label.textContent = `${alert.kind === 'overtemperature' ? 'Overtemperature' : 'Overcurrent'} · ${format(alert.value)} ${alert.kind === 'overtemperature' ? '°C' : 'A'}`;
      const time = document.createElement('time'); time.dateTime = alert.timestamp;
      time.textContent = new Date(alert.timestamp).toLocaleString(); row.append(label, time); target.append(row);
    }
    draw();
  }
  function draw() {
    const canvas = $('chart'), rect = canvas.getBoundingClientRect(), ratio = Math.min(devicePixelRatio || 1, 2);
    canvas.width = Math.round(rect.width * ratio); canvas.height = Math.round(rect.height * ratio);
    const ctx = canvas.getContext('2d'); ctx.scale(ratio, ratio);
    const w = rect.width, h = rect.height, values = series[selected];
    $('chart-empty').hidden = values.length > 0;
    text('chart-caption', values.length < 2 ? `Collecting history · ${values.length} sample${values.length===1?'':'s'}` : `${values.length} samples · last ${Math.round((Date.parse(values[values.length-1].timestamp)-Date.parse(values[0].timestamp))/1000)} seconds · independent scales`);
    ctx.font = '11px monospace';
    const left = 52, right = w-43, top = 20, bottom = h-25;
    const maxPower = Math.max(100, ...values.map(x => x.power)) * 1.1;
    const maxTemp = Math.max(100, ...values.map(x => x.temperature)) * 1.1;
    const minTemp = Math.floor(Math.min(0, ...values.map(x => x.temperature))/10)*10;
    for (let i = 0; i <= 4; i++) {
      const y = top + (bottom-top) * i/4;
      ctx.strokeStyle = '#344143'; ctx.beginPath(); ctx.moveTo(left,y); ctx.lineTo(right,y); ctx.stroke();
      ctx.fillStyle = '#adbbb9'; ctx.textAlign = 'left'; ctx.fillText(String(Math.round(maxPower*(1-i/4))), 0,y+4);
      ctx.textAlign = 'right'; ctx.fillText(String(Math.round(minTemp+(maxTemp-minTemp)*(1-i/4))), w,y+4);
    }
    ctx.textAlign = 'left'; ctx.fillText('W',0,10); ctx.textAlign = 'right'; ctx.fillText('°C',w,10);
    if (!values.length) return;
    const first = Date.parse(values[0].timestamp), last = Date.parse(values[values.length-1].timestamp);
    for (const [key, max, color] of [['power',maxPower,'#80e3bb'],['temperature',maxTemp,'#ffc071']]) {
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath();
      values.forEach((point,i) => {
        const x = left + (Date.parse(point.timestamp)-first)/Math.max(1000,last-first)*(right-left);
        const low = key === 'temperature' ? minTemp : 0;
        const y = bottom - (point[key]-low)/(max-low)*(bottom-top);
        const gap = i && Date.parse(point.timestamp)-Date.parse(values[i-1].timestamp)>5000;
        if (i && !gap) ctx.lineTo(x,y); else ctx.moveTo(x,y);
        if (values.length === 1) {ctx.fillStyle=color; ctx.fillRect(x-2,y-2,4,4);}
      }); ctx.stroke();
    }
    ctx.fillStyle='#adbbb9'; ctx.textAlign='left'; ctx.fillText(stamp(values[0].timestamp), left, h-3);
    if (values.length > 1) {ctx.textAlign='right'; ctx.fillText(stamp(values[values.length-1].timestamp), right, h-3);}
  }
  function ingest(event) {
    for (const device of event.devices || []) if (state[device.device_id]) state[device.device_id] = device;
    if (event.type === 'snapshot') {
      for (const id of ids) {series[id] = (event.history[id] || []).slice(-60); alerts[id] = (event.alerts[id] || []).slice(0,40);}
    } else if (event.type === 'telemetry') {
      const point = event.telemetry, id = point.device_id;
      if (!state[id]) return;
      if (!series[id].length || point.seq > series[id][series[id].length-1].seq) {
        series[id].push(point); if (series[id].length > 60) series[id].shift();
      }
      alerts[id] = [...(event.alerts || []).reverse(), ...alerts[id]].slice(0,40);
    }
    render();
  }
  function connection(ok) {
    connected = ok; text('connection-label', ok ? 'Live stream' : 'Disconnected · retrying');
    $('connection-dot').className = ok ? 'live' : ''; render();
  }
  function connect() {
    clearTimeout(timer);
    socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
    socket.onopen = () => {attempts = 0; lastMessage = Date.now(); connection(true);};
    socket.onmessage = event => {
      lastMessage = Date.now();
      try {ingest(JSON.parse(event.data));} catch {socket.close();}
    };
    socket.onclose = () => {
      connection(false);
      timer = setTimeout(connect, Math.min(15000, 500*2**Math.min(attempts++,5)) + Math.random()*300);
    };
    socket.onerror = () => socket.close();
  }
  // Server heartbeat plus browser watchdog covers half-open connections.
  setInterval(() => {if (connected && Date.now()-lastMessage > 15000) socket.close();}, 5000);
  new ResizeObserver(draw).observe($('chart'));
  window.addEventListener('pagehide', () => {clearTimeout(timer); socket.onclose = null; socket.close();});
  select(selected); connect();
})();
