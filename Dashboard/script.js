/* FireGuard Kitchen - dashboard
   Subscribe : <BASE>/sensor, <BASE>/alarm, <BASE>/status
   Publish   : <BASE>/cmd  (klik tabung gas / kompor -> mode simulasi di ESP32)
   Membutuhkan mqtt.js (sudah dimuat di index.html) */
(() => {
  'use strict';

  // ================== KONFIGURASI ==================
  const BASE_TOPIC = 'fireguard-felix-kristanto'; // samakan dengan ESP32 & ml-service
  const BROKER_URL = 'wss://broker.hivemq.com:8884/mqtt';
  const T = {
    sensor: `${BASE_TOPIC}/sensor`,
    alarm: `${BASE_TOPIC}/alarm`,
    status: `${BASE_TOPIC}/status`,
    cmd: `${BASE_TOPIC}/cmd`,
  };
  const ML_FRESH_MS = 15000;
  const ESP_TIMEOUT_MS = 20000;

  // Skenario yang dikirim ke ESP32 saat diklik (sesuai tabel pengujian di laporan)
  const SCENARIOS = {
    gas: { temp: 36, hum: 55, raw: 2000 },
    fire: { temp: 68, hum: 30, raw: 3000 },
  };

  const LEVEL_NAME = ['AMAN', 'GAS', 'API'];
  const THEMES = {
    disaster: 'Smart Disaster Mitigation. SDG 11 (target 11.5) dan SDG 13 (target 13.1). Fokus: deteksi dini kebakaran dan respons otomatis.',
    env: 'Smart Environment. SDG 3 (target 3.9), SDG 11 (target 11.6), dan SDG 13 (target 13.1). Fokus: pemantauan kualitas udara dalam ruang (gas dan asap).',
  };

  const $ = (id) => document.getElementById(id);
  const SVGNS = 'http://www.w3.org/2000/svg';

  // ================== STYLE TAMBAHAN (animasi SVG) ==================
  const style = document.createElement('style');
  style.textContent = `
    #fire .flame{transform-box:fill-box;transform-origin:50% 100%;animation:fgFlick .45s ease-in-out infinite alternate}
    #fire .f2{animation-duration:.35s}#fire .f3{animation-duration:.55s}
    @keyframes fgFlick{from{transform:scale(1,.9) skewX(-3deg)}to{transform:scale(1.08,1.12) skewX(3deg)}}
    #water .drop{stroke:#7dd3fc;stroke-width:4;stroke-linecap:round;stroke-dasharray:12 14;animation:fgDrop .45s linear infinite}
    @keyframes fgDrop{to{stroke-dashoffset:-26}}
    .fg-smoke{fill:#9ca3af;opacity:0;transform-box:fill-box;transform-origin:center;animation:fgSmoke 3.2s ease-out infinite}
    @keyframes fgSmoke{0%{opacity:0;transform:translateY(0) scale(.5)}20%{opacity:.55}100%{opacity:0;transform:translateY(-170px) scale(2.4)}}
    #panHit,#fireHit{cursor:pointer}
  `;
  document.head.appendChild(style);

  // ================== STATE ==================
  const state = {
    level: 0,
    simScenario: null,   // 'gas' | 'fire' | null
    soundOn: true,
    buzzer: 'off',
    lastStatusAt: 0,
    lastAlarmAt: 0,
    lastAlarm: null,
    smokeKey: '',
  };

  // ================== LOG ==================
  const logBox = $('log');
  function log(tag, msg) {
    const t = new Date().toLocaleTimeString('id-ID', { hour12: false });
    const row = document.createElement('div');
    row.textContent = `[${t}] ${tag} ${msg}`;
    logBox.prepend(row);
    while (logBox.children.length > 60) logBox.lastChild.remove();
  }

  // ================== SUARA ALARM ==================
  let ac = null, osc = null, gain = null, beepTimer = null;
  function audioInit() {
    if (ac) { if (ac.state === 'suspended') ac.resume(); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    ac = new AC();
    gain = ac.createGain();
    gain.gain.value = 0;
    gain.connect(ac.destination);
    osc = ac.createOscillator();
    osc.type = 'square';
    osc.frequency.value = 880;
    osc.connect(gain);
    osc.start();
    updateSound();
  }
  function setGain(v) { if (gain) gain.gain.setValueAtTime(v, ac.currentTime); }
  function updateSound() {
    clearInterval(beepTimer);
    if (!ac) return;
    const mode = state.soundOn ? state.buzzer : 'off';
    if (mode === 'continuous') {
      setGain(0.06);
    } else if (mode === 'intermittent') {
      let on = false;
      const tick = () => { on = !on; setGain(on ? 0.06 : 0); };
      tick();
      beepTimer = setInterval(tick, 400);
    } else {
      setGain(0);
    }
  }
  document.addEventListener('pointerdown', audioInit, { once: true });

  const btnSound = $('btnSound');
  function renderSoundBtn() {
    btnSound.textContent = `Suara alarm: ${state.soundOn ? 'hidup' : 'mati'}`;
    btnSound.classList.toggle('active', state.soundOn);
  }
  btnSound.addEventListener('click', () => {
    audioInit();
    state.soundOn = !state.soundOn;
    renderSoundBtn();
    updateSound();
  });
  renderSoundBtn();

  // ================== ADEGAN SVG ==================
  const paneR = $('paneR');
  paneR.style.transition = 'transform .8s ease';
  $('fire').style.pointerEvents = 'none';
  $('water').style.pointerEvents = 'none';
  $('fire').style.display = 'none';
  $('water').style.display = 'none';

  let lampTimer = null;
  function setLamp(mode) {
    clearInterval(lampTimer);
    const lamp = $('alarmLamp');
    if (mode === 'continuous') { lamp.setAttribute('fill', '#ff5a4f'); lamp.style.opacity = 1; }
    else if (mode === 'intermittent') {
      let on = false;
      lampTimer = setInterval(() => {
        on = !on;
        lamp.setAttribute('fill', '#ff5a4f');
        lamp.style.opacity = on ? 1 : 0.2;
      }, 300);
    } else { lamp.setAttribute('fill', '#5a2a2a'); lamp.style.opacity = 0.6; }
  }

  function setSmoke(level) {
    const key = String(level);
    if (state.smokeKey === key) return;
    state.smokeKey = key;
    const layer = $('smokeLayer');
    layer.innerHTML = '';
    if (level === 0) return;
    const sources = level === 1 ? [[615, 245]] : [[405, 290], [340, 300], [470, 300]];
    const count = level === 1 ? 7 : 12;
    for (let i = 0; i < count; i++) {
      const [sx, sy] = sources[i % sources.length];
      const c = document.createElementNS(SVGNS, 'circle');
      c.setAttribute('class', 'fg-smoke');
      c.setAttribute('cx', sx + (Math.random() * 40 - 20));
      c.setAttribute('cy', sy);
      c.setAttribute('r', 14 + Math.random() * 10);
      c.style.animationDelay = `${(Math.random() * 3).toFixed(2)}s`;
      if (level === 2) c.style.fill = '#4b5563';
      layer.appendChild(c);
    }
  }

  function renderScene(s) {
    const level = s.level;
    const winOpen = s.window === 'open';
    const sprOn = s.sprinkler === 'on';

    paneR.style.transform = winOpen ? 'translateX(-83px)' : 'translateX(0)';
    $('winLabel').textContent = `Jendela: ${winOpen ? 'terbuka' : 'tutup'}`;

    $('water').style.display = sprOn ? 'block' : 'none';
    $('sprLabel').textContent = `Sprinkler: ${sprOn ? 'on' : 'off'}`;

    const buzzText = { off: 'off', intermittent: 'putus-putus', continuous: 'menerus' }[s.buzzer] || 'off';
    $('buzzLabel').textContent = `Buzzer: ${buzzText}`;
    setLamp(s.buzzer);

    $('fire').style.display = level === 2 ? 'block' : 'none';
    const haze = $('haze');
    haze.style.transition = 'opacity 1s';
    haze.setAttribute('opacity', level === 2 ? '0.45' : level === 1 ? '0.2' : '0');
    haze.style.opacity = level === 2 ? 0.45 : level === 1 ? 0.2 : 0;
    setSmoke(level);

    // label level
    const lv = $('level');
    lv.className = `level l${level}`;
    lv.textContent = LEVEL_NAME[level];

    if (state.buzzer !== s.buzzer) { state.buzzer = s.buzzer; updateSound(); }
    state.level = level;
  }

  // ================== PANEL DATA ==================
  function tempNote(t) {
    if (t >= 60) return 'Sangat panas, indikasi api';
    if (t >= 45) return 'Suhu naik';
    return 'Normal';
  }

  function renderSensor(d) {
    if (typeof d.temp === 'number') {
      $('tempVal').textContent = `${d.temp.toFixed(1)} °C`;
      $('tempNote').textContent = tempNote(d.temp);
    }
    if (typeof d.hum === 'number') $('humVal').textContent = `${d.hum.toFixed(1)} %`;
    if (typeof d.ppm === 'number') $('ppmVal').textContent = `${Math.round(d.ppm)} ppm`;
    $('rawNote').textContent = `ADC: ${d.raw ?? '--'}`;
    $('devNote').textContent = `Device: ${d.device || '-'}`;
  }

  function renderAlarm(d) {
    const pct = Math.round((d.prob ?? 0) * 100);
    $('probVal').textContent = `${pct} %`;
    $('srcNote').textContent = `Sumber: ML, kelas ${d.label || LEVEL_NAME[d.level]}`;
  }

  function renderStatus(s) {
    $('dEsp').textContent = 'online';
    $('dMode').textContent = s.mode === 'sim' ? `simulasi${s.scenario ? ' (' + s.scenario + ')' : ''}` : 'sensor';
    $('dWin').textContent = s.window === 'open' ? 'terbuka' : 'tertutup';
    $('dSpr').textContent = s.sprinkler === 'on' ? 'menyala' : 'mati';
    $('dBuz').textContent = { off: 'mati', intermittent: 'putus-putus', continuous: 'menerus' }[s.buzzer] || '-';
    $('sourceHint').textContent = `Sumber keputusan: ${s.src === 'ml' ? 'model ML (FastAPI)' : 'fallback ambang lokal ESP32'}`;
    state.simScenario = s.mode === 'sim' ? (s.scenario || state.simScenario) : null;
  }

  function setOffline() {
    $('dEsp').textContent = 'offline';
    $('dMode').textContent = '-';
    $('dWin').textContent = '-';
    $('dSpr').textContent = '-';
    $('dBuz').textContent = '-';
  }

  // ================== MQTT ==================
  const pillDot = $('dot');
  const connText = $('connText');
  function setConn(ok, text) {
    pillDot.style.background = ok ? '#4ade80' : '#f87171';
    connText.textContent = text;
  }
  setConn(false, 'Menghubungkan...');

  const client = mqtt.connect(BROKER_URL, {
    clientId: 'fg-dash-' + Math.random().toString(16).slice(2, 10),
    clean: true,
    keepalive: 30,
    reconnectPeriod: 3000,
    connectTimeout: 8000,
  });

  client.on('connect', () => {
    setConn(true, 'Terhubung ke broker');
    client.subscribe([T.sensor, T.alarm, T.status], { qos: 0 }, (err) => {
      log('MQTT', err ? `gagal subscribe: ${err.message}` : `subscribe ${BASE_TOPIC}/#`);
    });
  });
  client.on('reconnect', () => setConn(false, 'Menyambung ulang...'));
  client.on('close', () => setConn(false, 'Terputus'));
  client.on('error', (e) => log('ERR', e.message));

  client.on('message', (topic, buf) => {
    let d;
    try { d = JSON.parse(buf.toString()); } catch { return; }

    if (topic === T.sensor) {
      renderSensor(d);
      log('SENSOR', `suhu ${d.temp}°C, gas ${d.raw} (${d.mode || 'live'})`);
    } else if (topic === T.alarm) {
      state.lastAlarmAt = Date.now();
      state.lastAlarm = d;
      renderAlarm(d);
      log('ML', `level ${d.level} (${Math.round((d.prob ?? 0) * 100)}%)`);
    } else if (topic === T.status) {
      if (d.esp === 'offline') { setOffline(); log('STATUS', 'ESP32 offline'); return; }
      state.lastStatusAt = Date.now();
      renderStatus(d);
      renderScene({
        level: d.level ?? 0,
        window: d.window,
        sprinkler: d.sprinkler,
        buzzer: d.buzzer || 'off',
      });
      log('STATUS', `level ${d.level}, jendela ${d.window}, sprinkler ${d.sprinkler}`);
    }
  });

  // Watchdog: ESP32 mati / ML tidak merespons
  setInterval(() => {
    const now = Date.now();
    if (state.lastStatusAt && now - state.lastStatusAt > ESP_TIMEOUT_MS) {
      setOffline();
    }
    if (state.lastAlarmAt && now - state.lastAlarmAt > ML_FRESH_MS) {
      $('srcNote').textContent = 'Sumber: fallback lokal (ML tidak merespons)';
    }
  }, 2000);

  // ================== INTERAKSI: KLIK TABUNG / KOMPOR ==================
  function sendSim(name) {
    if (!client.connected) { log('CMD', 'belum terhubung ke broker'); return; }
    if (state.simScenario === name) {
      client.publish(T.cmd, JSON.stringify({ mode: 'live' }));
      state.simScenario = null;
      log('CMD', 'kembali ke data sensor');
    } else {
      client.publish(T.cmd, JSON.stringify({ mode: 'sim', scn: name, ...SCENARIOS[name] }));
      state.simScenario = name;
      log('CMD', `simulasi ${name === 'gas' ? 'kebocoran gas' : 'api'} dikirim ke ESP32`);
    }
  }
  $('panHit').addEventListener('click', () => sendSim('gas'));
  $('fireHit').addEventListener('click', () => sendSim('fire'));

  // ================== TEMA ==================
  const themeSel = $('themeSel');
  const renderTheme = () => { $('themeInfo').textContent = THEMES[themeSel.value] || ''; };
  themeSel.addEventListener('change', renderTheme);
  renderTheme();

  // ================== INIT ==================
  setLamp('off');
  renderScene({ level: 0, window: 'closed', sprinkler: 'off', buzzer: 'off' });
})();