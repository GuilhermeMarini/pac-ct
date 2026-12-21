(() => {
  const $ = (id) => document.getElementById(id);
  const status = $('status');
  function setStatus(msg, kind) {
    status.textContent = msg || '';
    status.className = kind || '';
  }

  // ----- estado client-side ------------------------------------------------
  // A lista de arquivos do projeto; atribuida mais abaixo, mas `loadState()`
  // a toca antes disso na primeira carga.
  let PICKER = null;
  const S = {
    rdbs: [],                 // lista de RDBs carregados (state do server)
    selectedRdbKeys: new Set(),
    relays: [],               // [{rdb_key, name, model, ip, family, is_relay}]
    selectedRelays: [],       // [{rdb_key, relay_name}]
    targetFamily: null,
    groups: [],               // catalogo com `present_in_all`
    selectedGroups: new Set(),
    diff: null,               // payload retornado por /diff
    activeTab: null,
    filterText: '',
    visibleVerdicts: new Set([
      'EQUAL', 'EQUAL_LOGIC_DIFF_COMMENT', 'DISPLACED', 'VB_DIFF',
      'EQUIVALENT', 'DIFFERENT', 'MISSING', 'ONLY_FILE', 'ONLY_ONLINE',
      'APPROVED', 'REJECTED',
    ]),
    diffRefs: [],     // os reles que /diff recebeu: /decision manda os mesmos
    relayOrder: [],   // ordem das colunas (drag-and-drop nos headers)
  };

  // ----- stepper -----------------------------------------------------------
  // Um rele marcado = o arquivo contra o rele online; dois ou mais = arquivo
  // contra arquivo, como sempre foi. A quantidade e' a escolha, entao nao ha
  // um "modo" guardado em lugar nenhum.
  const FILE_STEPS = [['1', 'Arquivos e relés'], ['2', 'Grupos'], ['3', 'Diff']];
  const ONLINE_STEPS = [['1', 'Arquivos e relés'], ['2', 'Grupos'],
    ['read', 'Leitura do relé'], ['3', 'Diff']];
  const isOnline = () => S.selectedRelays.length === 1;
  const keyOf = (r) => `${r.rdb_key}|${r.name}`;
  function marked() {
    const s = S.selectedRelays[0];
    return s && S.relays.find((r) => r.rdb_key === s.rdb_key && r.name === s.relay_name);
  }

  function setStep(n) {
    const step = String(n);
    const moved = step !== S.step;
    S.step = step;
    const steps = isOnline() ? ONLINE_STEPS : FILE_STEPS;
    const at = steps.findIndex(([k]) => k === step);
    $('stepper').innerHTML = steps.map(([, label], i) =>
      `<div class="step${i === at ? ' active' : ''}${i < at ? ' done' : ''}">${i + 1}. ${label}</div>`).join('');
    document.querySelectorAll('.view').forEach((el) => {
      el.classList.toggle('active', el.id === ('view-' + step));
    });
    const r = isOnline() && marked();
    // Na etapa 3 vale a subestacao com que o diff foi feito, nao a do campo.
    const station = step === '3' && S.diff ? (S.diff.station || '') : stationName();
    const forStation = station ? `<span>Subestação <b>${escapeHtml(station)}</b></span>` : '';
    const online = r
      ? `<b>${escapeHtml(r.name)}</b><span class="x">em ${escapeHtml(r.rdb_filename)}</span>`
        + `<span class="x">&times;</span> relé online em <b>${escapeHtml(T.ip)}</b>` : '';
    $('ctx').innerHTML = step === '1' ? '' : forStation + online;
    $('reread').hidden = !isOnline();
    if (moved) $('stepper').scrollIntoView({ block: 'nearest' });
  }

  // ----- subestacao ----------------------------------------------------------
  // As decisoes de aprovar/rejeitar ficam guardadas sob este nome. O campo vive
  // no passo 1 e o ultimo nome volta no proximo uso deste navegador.
  const STATION_KEY = 'pacct.settings-compare.station';
  const stationName = () => $('station').value.trim();
  try { $('station').value = localStorage.getItem(STATION_KEY) || ''; } catch (e) { /* sem storage */ }
  $('station').addEventListener('input', () => {
    try { localStorage.setItem(STATION_KEY, $('station').value); } catch (e) { /* sem storage */ }
  });

  // ----- back button -------------------------------------------------------
  // O menu fica sempre no ar em "/" -- nao ha mais teardown/espera de porta.
  // Guardado contra null porque o cabecalho tematizado troca o <button> por um
  // <a class="lnk"> que navega sozinho: sem a guarda, o TypeError aborta o
  // resto deste IIFE e nada abaixo daqui chega a ser ligado -- inclusive o
  // upload de RDB e o loadState() do fim. Mesmo padrao de vlan_mapper.py,
  // vb_updater.py e gle_exporter.py.
  const btnMenu = document.getElementById('back-to-menu');
  if (btnMenu) btnMenu.addEventListener('click', () => { window.location.href = '/'; });

  // ----- step 1: RDB list / upload / relay list ---------------------------
  async function loadState() {
    let j;
    try {
      const r = await fetch('/state');
      if (!r.ok) {
        setStatus(`Falha ao ler o estado: HTTP ${r.status}`, 'err');
        return;
      }
      j = await r.json();
    } catch (e) {
      setStatus(`Falha ao ler o estado: ${e}`, 'err');
      return;
    }
    S.rdbs = j.rdbs || [];
    $('station-list').replaceChildren(...(j.stations || []).map((label) => {
      const o = document.createElement('option');
      o.value = label;
      return o;
    }));
    // A contagem de reles por linha vem daqui, entao a lista se redesenha
    // quando o estado chega -- e a marcacao das linhas ja escolhidas volta
    // com ela (o picker guarda o pedido ate ter o que marcar).
    if (PICKER) PICKER.refresh();
    renderRelayList();
  }

  // A lista de RDBs e' a do PROJETO, desenhada pelo `SelLibrary.picker`
  // (multi): clicar numa linha marca/desmarca aquele arquivo e a lista de
  // reles abaixo se refaz na hora. Nao ha "carregar" antes -- `/state` ja
  // devolve todos os RDBs do acervo com seus reles.
  function aoEscolherRdbs(files) {
    const antes = new Set(S.selectedRdbKeys);
    S.selectedRdbKeys = new Set(files.map((f) => f.short_sha));
    for (const k of antes) {
      if (S.selectedRdbKeys.has(k)) continue;
      // Tirou o RDB da selecao: os reles dele saem junto, senao a familia
      // "fantasma" continua filtrando a lista.
      S.selectedRelays = S.selectedRelays.filter((s) => s.rdb_key !== k);
    }
    if (S.selectedRelays.length === 0) S.targetFamily = null;
    setStatus('');
    renderRelayList();
  }

  function renderRelayList() {
    const el = $('relay-list');
    el.innerHTML = '';
    const flat = [];
    for (const rdb of S.rdbs) {
      if (!S.selectedRdbKeys.has(rdb.key)) continue;
      for (const r of rdb.relays) {
        flat.push({ ...r, rdb_key: rdb.key, rdb_filename: rdb.filename });
      }
    }
    S.relays = flat;
    if (flat.length === 0) {
      el.innerHTML = '<div class="empty-state">Selecione um RDB ou GRX acima.</div>';
      updateRelayCount(0, 0);
      updateContinueButton();
      return;
    }
    // Sort by family then name
    flat.sort((a, b) => {
      const fa = a.family || 'z'; const fb = b.family || 'z';
      if (fa !== fb) return fa < fb ? -1 : 1;
      return a.name < b.name ? -1 : 1;
    });
    // Quando uma familia ja foi escolhida, escondemos os reles das outras
    // familias da lista (em vez de mostrar disabled). Modelos sem catalogo
    // de ajustes (um SEL-2032, um switch) ainda aparecem disabled, porque o
    // usuario pode querer ver que eles existem mas nao sao comparaveis. O
    // SEL-2414 e o SEL-2440 tem catalogo, e cada um e uma familia: um 2414
    // so se compara com outro 2414.
    const visible = flat.filter(r =>
      !S.targetFamily || !r.family || r.family === S.targetFamily
    );
    const hidden = flat.length - visible.length;
    updateRelayCount(visible.length, hidden);
    for (const r of visible) {
      const isSelected = S.selectedRelays.some(s => s.rdb_key === r.rdb_key && s.relay_name === r.name);
      const disabled = !r.is_relay;
      const row = document.createElement('label');
      row.className = 'relay-row';
      row.dataset.key = keyOf(r);
      if (isSelected) row.classList.add('selected');
      if (disabled) row.classList.add('disabled');
      const badge = r.family
        ? `<span class="badge fam-${r.family}">${r.family.toUpperCase()}</span>`
        : `<span class="badge nonrelay">N/A</span>`;
      row.innerHTML = `
        <input type="checkbox" ${isSelected ? 'checked' : ''} ${disabled ? 'disabled' : ''}>
        <span class="name">${escapeHtml(r.name)}</span>
        <span class="model">${escapeHtml(r.model || '?')}</span>
        <span class="ip">${escapeHtml(r.ip || '')}</span>
        ${badge}
        <span class="rdb-tag" title="${escapeHtml(r.rdb_filename)}">${escapeHtml(midTrunc(r.rdb_filename))}</span>
      `;
      if (disabled) row.title = 'Modelo sem catálogo de ajustes no comparador.';
      row.addEventListener('click', (ev) => {
        ev.preventDefault();
        if (disabled) return;
        if (isSelected) {
          S.selectedRelays = S.selectedRelays.filter(s => !(s.rdb_key === r.rdb_key && s.relay_name === r.name));
          if (S.selectedRelays.length === 0) S.targetFamily = null;
        } else {
          if (S.selectedRelays.length >= 7) {
            setStatus('Limite de 7 relés por comparação.', 'err');
            return;
          }
          S.selectedRelays.push({ rdb_key: r.rdb_key, relay_name: r.name });
          S.targetFamily = r.family;
        }
        setStatus('');
        // Marcar um rele esconde os de outra familia e encolhe a lista: a
        // linha clicada fica onde estava em vez de sumir debaixo da barra.
        const y = row.getBoundingClientRect().top;
        renderRelayList();
        const now = [...el.children].find((x) => x.dataset.key === keyOf(r));
        if (now) window.scrollBy(0, now.getBoundingClientRect().top - y);
      });
      el.appendChild(row);
    }
    updateContinueButton();
  }

  // ----- step 1: a barra, e o IP do rele online ----------------------------
  // `info` e' a resposta de /online/target: de onde sai o IP e' regra do
  // servidor (o do arquivo, o do SCD do projeto ou nenhum), inclusive qual e'
  // o IP de fabrica. Enquanto ela nao chega o campo fica vazio -- mostrar o do
  // arquivo antes seria piscar 192.168.1.2 em mais da metade dos reles.
  const IPV4 = /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;
  const T = { key: null, ip: '', typed: false, info: null };

  async function postJson(url, body) {
    try {
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await resp.json().catch(() => ({}));
      return { ok: resp.ok, data, error: data.error || `HTTP ${resp.status}` };
    } catch (e) {
      return { ok: false, data: {}, error: String(e) };
    }
  }

  function updateContinueButton() {
    const n = S.selectedRelays.length;
    const r = marked();
    $('cmp-bar').classList.toggle('online', n === 1);
    $('bar-ip').hidden = $('online-ip').hidden = n !== 1;
    if (n === 1 && r) {
      $('bar-ttl').innerHTML = `Comparar <span class="rn">${escapeHtml(r.name)}</span> com o relé online`;
      if (T.key !== keyOf(r)) askTarget(r);
      else paintTarget();
    } else {
      T.key = null;
      $('bar-ttl').textContent = n ? `Comparar os arquivos de ${n} relés` : 'Marque os relés a comparar';
      hint('', n ? 'Para comparar com o relé online, deixe só um marcado.'
        : '1 relé: compara com o relé online. 2 a 7 da mesma família: compara os arquivos.');
      $('to-step-2').disabled = n < 2;
    }
    if (S.step === '1') setStep(1);
  }

  async function askTarget(r) {
    const key = keyOf(r);
    Object.assign(T, { key, ip: '', typed: false, info: null });
    $('online-ip').value = '';
    paintTarget();
    const resp = await postJson('/online/target', { rdb_key: r.rdb_key, relay_name: r.name });
    if (T.key !== key) return;              // outro rele foi marcado enquanto isso
    T.info = resp.ok ? resp.data
      : { ip: '', source: '', options: [], file_ip: '', emmsfs: '' };
    if (!T.typed) setIp(T.info.ip);         // nunca por cima do que foi digitado
    else paintTarget();
  }

  function setIp(ip) { T.ip = ip; $('online-ip').value = ip; paintTarget(); }

  // `parts`: texto, ou {ip} para um botao que poe aquele IP no campo.
  function hint(kind, ...parts) {
    const el = $('bar-hint');
    el.className = 'hint' + (kind ? ' ' + kind : '');
    el.replaceChildren(...parts.map((p) => {
      if (typeof p === 'string') return document.createTextNode(p);
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = `Usar ${p.ip}`;
      b.addEventListener('click', () => setIp(p.ip));
      return b;
    }));
  }

  function paintTarget() {
    const { ip, info } = T;
    const valid = IPV4.test(ip);
    const bad = ip !== '' && !valid;
    $('online-ip').classList.toggle('bad', bad);
    $('to-step-2').disabled = !valid;
    const offers = info ? [info.ip, ...info.options].filter((x, i, all) => x && x !== ip && all.indexOf(x) === i) : [];
    const buttons = offers.flatMap((x) => [' ', { ip: x }]);
    const fromScd = info && info.source === 'scd' && (ip === info.ip || info.options.includes(ip));
    const { model } = marked() || {};
    const emmsfs = info && info.emmsfs === 'N' && !bad ? ' No arquivo, EMMSFS = N.' : '';
    let kind = ''; let text; let use = buttons;
    if (bad) { kind = 'err'; text = 'IP incompleto ou inválido.'; }
    else if (!info && !ip) text = 'Procurando o IP no arquivo e no SCD do projeto…';
    else if (!ip && info.ip) { kind = 'warn'; text = 'Digite o IP do relé.'; }
    else if (!ip && info.file_ip) {
      kind = 'warn';
      text = `O arquivo traz o IP de fábrica (${info.file_ip}). Digite o do relé, ou ponha o SCD no projeto.`;
    } else if (!ip) { kind = 'warn'; text = 'O comparador não achou o IP deste relé no projeto. Digite-o.'; }
    else if (/^311C/i.test(model || '')) { kind = 'warn'; text = 'O SEL-311C não entrega os ajustes por MMS.'; use = []; }
    else if (fromScd) {
      text = 'IP do SCD do projeto. ' + (info.file_ip ? `O arquivo traz o de fábrica (${info.file_ip}).` : 'O arquivo não traz nenhum.');
    } else if (offers.length) text = info.source === 'scd' ? 'O SCD do projeto traz outro IP.' : 'O arquivo traz outro IP.';
    else text = info && info.source === 'arquivo' && ip === info.ip
      ? 'IP preenchido com o do arquivo. Para comparar arquivos, marque outro relé.'
      : 'Para comparar arquivos, marque outro relé.';
    hint(kind || (emmsfs && 'warn'), text + emmsfs, ...use);
  }

  $('online-ip').addEventListener('input', (ev) => {
    T.ip = ev.target.value.trim();
    T.typed = true;
    paintTarget();
  });
  $('online-ip').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !$('to-step-2').disabled) $('to-step-2').click();
  });

  function updateRelayCount(visible, hidden) {
    const el = $('relay-count');
    if (!el) return;
    const sel = S.selectedRelays.length;
    const fam = S.targetFamily ? ` ${S.targetFamily}` : '';
    const hiddenTxt = hidden > 0 ? `, ${hidden} ocultos (família diferente)` : '';
    el.textContent = `${sel}/7 selecionados${fam} - ${visible} visiveis${hiddenTxt}`;
  }

  $('to-step-2').addEventListener('click', async () => {
    setStatus('Carregando catalogo de grupos...');
    // Sem o try o rejeito da rede fica sem tratamento: o status continua em
    // "Carregando catalogo de grupos..." para sempre e o stepper nao avanca --
    // a tela simplesmente para, sem dizer nada.
    let j;
    try {
      const resp = await fetch('/groups', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ relays: S.selectedRelays }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        setStatus(`Falha: ${err.error || resp.statusText}`, 'err');
        return;
      }
      j = await resp.json();
    } catch (e) {
      setStatus(`Falha ao carregar os grupos: ${e}`, 'err');
      return;
    }
    S.groups = j.groups || [];
    S.targetFamily = j.family;
    // Pre-seleciona o primeiro grupo de ajustes -- 'L1' ou '1', conforme o
    // dialeto da familia -- e so' se ele existir em TODOS os reles escolhidos;
    // caso contrario a selecao comeca vazia. Quem decide e' a ordem de
    // S.groups: num 3xx, que tem os dois, '1' (Grupo 1) vem antes de 'L1'.
    const l1 = S.groups.find(g => g.key === 'L1' || g.key === '1');
    if (l1 && l1.present_in_all) {
      S.selectedGroups = new Set([l1.key]);
    } else {
      S.selectedGroups = new Set();
    }
    renderGroupGrid();
    setStep(2);
    setStatus('');
  });

  // ----- step 2: group picker ---------------------------------------------
  function renderGroupGrid() {
    const el = $('group-grid');
    el.innerHTML = '';
    for (const g of S.groups) {
      const disabled = g.present_count === 0;
      const card = document.createElement('div');
      card.className = 'group-card';
      if (S.selectedGroups.has(g.key)) card.classList.add('selected');
      if (disabled) card.classList.add('disabled');
      const partial = g.present_in_any && !g.present_in_all
        ? `<span class="partial" title="Presente em ${g.present_count}/${g.total}">parcial</span>`
        : '';
      card.innerHTML = `
        <span class="gkey">${escapeHtml(g.key)}</span>
        <span class="glabel">${escapeHtml(g.label)}</span>
        ${partial}
      `;
      card.title = isOnline() ? g.file : `${g.file} - presente em ${g.present_count}/${g.total} relés`;
      card.addEventListener('click', () => {
        if (disabled) return;
        if (S.selectedGroups.has(g.key)) S.selectedGroups.delete(g.key);
        else S.selectedGroups.add(g.key);
        renderGroupGrid();
      });
      el.appendChild(card);
    }
    const n = S.selectedGroups.size;
    $('to-step-3').disabled = n === 0;
    $('to-step-3').innerHTML = isOnline()
      ? `Ler ${n || ''} arquivo${n === 1 ? '' : 's'} do relé e comparar &rarr;` : 'Comparar &rarr;';
  }

  $('group-all').addEventListener('click', () => {
    for (const g of S.groups) if (g.present_in_any) S.selectedGroups.add(g.key);
    renderGroupGrid();
  });
  $('group-none').addEventListener('click', () => { S.selectedGroups.clear(); renderGroupGrid(); });
  $('group-logic').addEventListener('click', () => {
    S.selectedGroups.clear();
    for (const g of S.groups) if (g.has_logic && g.present_in_any) S.selectedGroups.add(g.key);
    renderGroupGrid();
  });
  $('back-to-1').addEventListener('click', () => setStep(1));

  $('to-step-3').addEventListener('click', async () => {
    if (isOnline()) { startRead(); return; }
    setStatus('Computando diff...');
    const error = await runDiff(S.selectedRelays, [...S.selectedGroups]);
    if (error) setStatus(`Falha: ${error}`, 'err');
  });

  // Computa e mostra o diff. Devolve a mensagem de erro, ou '' se mostrou.
  // `note` fica acima da tabela: o que dela o usuario precisa saber.
  async function runDiff(relays, groups, note = '', stillWanted = () => true) {
    const resp = await SelProgress.post('/diff', { relays, groups, station: stationName() },
      { label: 'Computando diff...', doneLabel: 'Diff pronto.' });
    if (!stillWanted()) return '';
    if (!resp.ok) return (resp.data && resp.data.error) || String(resp.status);
    if (resp.data.error) return resp.data.error;
    S.diff = resp.data;
    // Uma copia: `S.selectedRelays` muda no lugar quando se marca outro rele.
    S.diffRefs = [...relays];
    setStatus(note);
    S.activeTab = (S.diff.groups[0] || {}).key || null;
    S.relayOrder = S.diff.relays.map(r => r.key);
    // setStep antes de renderizar: freezeColumns/fitDiffHeight medem o layout,
    // e a view escondida mede zero.
    setStep(3);
    renderTabs(); renderVerdictFilters(); renderDiffContent();
    return '';
  }

  // ----- leitura do rele online ---------------------------------------------
  // `seq` e' a vez: tudo que volta de um await confere se ainda e' a dele, e
  // sair da tela passa a vez. A leitura mora no servidor; aqui so' se desenha o
  // que /online/status responde.
  const POLL_MS = 400;
  const POLL_FAILS = 10;                    // ~4 s sem o servidor responder
  const READ = { seq: 0, id: null };
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  const kb = (n) => (n == null ? '' : n >= 1024 ? `${Math.round(n / 1024)} kB` : `${n} B`);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const ROW_STATE = {
    wait: ['j-falta', 'na fila'], run: ['j-info', 'lendo'], ok: ['j-ok', 'lido'],
    done: ['j-ok', 'ok'], bad: ['j-err', 'falhou'], warn: ['j-warn', 'conferir'],
    absent: ['j-falta', 'não tem'], skipped: ['j-falta', 'não lido'],
  };

  function readRow(name, text, state, size = '', head = false) {
    const [cls, label] = ROW_STATE[state];
    const dim = state === 'wait' || state === 'skipped' ? ' wait' : '';
    return `<div class="read-row${dim}${head ? ' head' : ''}"><span><span class="j ${cls}">${label}</span></span>`
      + `<span class="f">${escapeHtml(name)}</span><span class="d" title="${escapeHtml(text)}">${escapeHtml(text)}</span>`
      + `<span class="z">${size}</span></div>`;
  }

  const who = (id) => `SEL-${id.model || '?'}, ${id.rid ? 'RID ' + id.rid : 'sem RID'}`;

  function drawRead(snap) {
    const over = snap.state !== 'running';
    const kind = snap.error && snap.error.kind;
    const connecting = snap.stage === 'connect';
    const connection = !connecting ? 'done' : snap.state === 'failed' ? 'bad' : over ? 'skipped' : 'run';
    let identity = connecting ? (over ? 'skipped' : 'wait') : over ? 'bad' : 'run';
    let said = 'modelo e RID do relé';
    if (kind === 'services') said = 'o relé não entrega nenhum arquivo';
    else if (kind === 'no_settings') said = 'o relé não tem arquivos de ajustes';
    else if (snap.found) {
      identity = snap.matches ? 'done' : 'warn';
      said = who(snap.found) + (snap.matches ? ': confere com o arquivo'
        : snap.state === 'mismatch' ? '' : ': diferente do arquivo, aceito por você');
    }
    $('read-list').innerHTML = readRow('Conexão', `MMS em ${snap.ip}:102`, connection, '', true)
      + readRow('Identificação', said, identity, '', true)
      + snap.rows.map((f) => {
        const state = f.state === 'ok' && f.note ? 'warn' : !over ? f.state
          : f.state === 'wait' ? 'skipped' : f.state === 'run' ? 'bad' : f.state;
        return readRow(f.file, f.note ? `${f.label}: ${f.note}` : f.label, state,
          f.state === 'ok' || f.state === 'run' ? kb(f.size) : '');
      }).join('');
    const dealt = snap.rows.filter((f) => f.state !== 'wait' && f.state !== 'run').length;
    $('read-tally').textContent = over || snap.stage !== 'files' ? ''
      : `${dealt} de ${plural(snap.rows.length, 'arquivo', 'arquivos')}`;
  }

  function stopRead(kind, title, text, acts, extra = '') {
    const el = $('read-stop');
    $('read-cancel').hidden = true;
    $('read-tally').textContent = '';
    el.className = 'stop ' + kind;
    el.innerHTML = `<div class="t">${escapeHtml(title)}</div><p>${escapeHtml(text)}</p>${extra}<div class="acts"></div>`;
    acts.forEach(([label, run], i) => {
      const b = document.createElement('button');
      b.className = 'pri-btn' + (i === 0 ? ' primary' : '');
      b.textContent = label;
      b.addEventListener('click', run);
      el.querySelector('.acts').appendChild(b);
    });
    el.scrollIntoView({ block: 'nearest' });
  }

  function leaveRead() {
    READ.seq++;
    if (READ.id) postJson('/online/cancel', { id: READ.id });
    READ.id = null;
  }
  function backToIp() { leaveRead(); setStep(1); $('online-ip').focus(); $('online-ip').select(); }

  async function startRead(accept = false) {
    leaveRead();
    const { seq } = READ;
    const mine = () => seq === READ.seq;
    const r = marked();
    const retry = ['Tentar de novo', () => startRead(accept)];
    const otherIp = ['Trocar IP', backToIp];
    const picked = S.groups.filter((g) => S.selectedGroups.has(g.key));
    setStatus('');
    setStep('read');
    $('read-stop').className = 'stop';
    $('read-stop').replaceChildren();
    $('read-cancel').hidden = false;
    drawRead({ ip: T.ip, state: 'running', stage: 'connect',
      rows: picked.map((g) => ({ file: g.file, label: g.label, state: 'wait' })) });

    const started = await postJson('/online/start', {
      rdb_key: r.rdb_key, relay_name: r.name, ip: T.ip,
      groups: picked.map((g) => g.key), accept_mismatch: accept,
    });
    if (!mine()) {                          // saiu antes de a resposta chegar
      if (started.ok) postJson('/online/cancel', { id: started.data.id });
      return;
    }
    if (!started.ok) { stopRead('err', 'A leitura não começou', started.error, [retry, otherIp]); return; }
    READ.id = started.data.id;

    let snap = null;
    for (let fails = 0; !snap || snap.state === 'running';) {
      try {
        const resp = await fetch(`/online/status?id=${READ.id}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        snap = await resp.json();
        fails = 0;
      } catch (e) {
        if (mine() && ++fails >= POLL_FAILS) {
          leaveRead();
          stopRead('err', 'O servidor parou de responder', `${e.message || e}. Nada foi comparado.`, [retry]);
        }
      }
      if (!mine()) return;
      if (snap) drawRead(snap);
      if (!snap || snap.state === 'running') await wait(POLL_MS);
      if (!mine()) return;
    }
    READ.id = null;                         // acabou: nao ha mais o que cancelar

    const absent = snap.rows.filter((f) => f.state === 'absent').map((f) => f.file);
    const bad = snap.rows.filter((f) => f.state === 'bad').map((f) => f.file);
    const partial = snap.rows.filter((f) => f.state === 'ok' && f.note);
    const compare = async () => {
      const note = [
        absent.length ? `O relé não tem ${plural(absent.length, 'arquivo escolhido', 'dos arquivos escolhidos')}: ${absent.join(', ')}.` : '',
        bad.length ? `Fora da comparação, porque a leitura falhou: ${bad.join(', ')}.` : '',
        partial.length ? `Lido em parte: ${partial.map((f) => `${f.file} (${f.note})`).join(', ')}. O que está nessas linhas aparece como só no arquivo.` : '',
      ].filter(Boolean).join(' ');
      const error = await runDiff([S.selectedRelays[0], { rdb_key: snap.key, relay_name: r.name }],
        snap.read, note, mine);
      if (error && mine()) stopRead('err', 'A comparação falhou', error, [retry]);
    };
    if (snap.state === 'done') { await compare(); return; }
    if (snap.state === 'incomplete') {
      stopRead('', plural(bad.length, 'arquivo não foi lido', 'arquivos não foram lidos'),
        `O motivo está na linha de cada um. ${snap.read.length === 1 ? 'O outro pode' : 'Os demais podem'} ser ${snap.read.length === 1 ? 'comparado' : 'comparados'} mesmo assim.`,
        [[`Comparar ${snap.read.length === 1 ? 'o' : 'os'} ${plural(snap.read.length, 'lido', 'lidos')}`, compare], retry]);
      return;
    }
    if (snap.state === 'mismatch') { stopOnMismatch(snap, otherIp); return; }
    if (snap.state === 'failed') { stopRead('err', snap.error.title, snap.error.text, [retry, otherIp]); return; }
    stopRead('', 'A leitura foi interrompida', 'Outra leitura começou nesta sessão. Nada foi comparado.', [retry]);
  }

  function stopOnMismatch(snap, otherIp) {
    const { expected: file, found } = snap;
    const line = (label, a, b, none) => `<span class="k">${label}</span><span class="v">${escapeHtml(a || none)}</span>`
      + `<span class="v${(a || '').trim().toLowerCase() === (b || '').trim().toLowerCase() ? '' : ' ne'}">${escapeHtml(b || none)}</span>`;
    stopRead('', `O relé em ${snap.ip} não é o do arquivo`,
      snap.can_accept ? 'Nada foi lido ainda. Comparar agora mostraria as diferenças entre dois relés distintos.'
        : found.model ? 'As famílias são diferentes, então não há como comparar.'
          : 'O relé não disse qual é o modelo, então não há como comparar.',
      [otherIp].concat(snap.can_accept ? [['Comparar mesmo assim', () => startRead(true)]] : []),
      '<div class="cmp"><span></span><span class="k">Arquivo</span><span class="k">Relé online</span>'
        + line('Modelo', file.model && 'SEL-' + file.model, found.model && 'SEL-' + found.model, 'sem modelo')
        + line('RID', file.rid, found.rid, 'sem RID') + '</div>');
  }

  $('read-back').addEventListener('click', () => { leaveRead(); setStep(2); });
  $('read-cancel').addEventListener('click', () => {
    leaveRead();
    setStep(2);
    setStatus('Leitura cancelada. Nada foi comparado.');
  });
  $('reread').addEventListener('click', () => startRead());

  // ----- step 3: diff render ---------------------------------------------
  function flattenVars(group) {
    const out = [];
    for (const s of group.sections || []) {
      for (const v of s.variables) out.push(v);
    }
    return out;
  }
  function countVerdicts(group) {
    const counter = {
      EQUAL: 0, EQUAL_LOGIC_DIFF_COMMENT: 0, DISPLACED: 0, VB_DIFF: 0,
      EQUIVALENT: 0, DIFFERENT: 0, MISSING: 0, ONLY_FILE: 0, ONLY_ONLINE: 0,
      APPROVED: 0, REJECTED: 0,
    };
    for (const v of flattenVars(group)) counter[v.status] = (counter[v.status] || 0) + 1;
    return counter;
  }
  const isOneSided = (vk) => vk === 'ONLY_FILE' || vk === 'ONLY_ONLINE';
  // O que so' um dos lados tem fica fora do numero da aba: o rele manda ajustes
  // que o QuickSet omite e vice-versa -- 164 num 411L, contra 14 diferencas --,
  // e somados eles esconderiam em que grupo olhar.
  // E o que ja foi aprovado ou rejeitado tambem: a aba mostra o que falta ver.
  function diffCount(group) {
    let n = 0; let oneSided = 0; let rejected = 0;
    for (const v of flattenVars(group)) {
      if (v.status === 'REJECTED') rejected++;
      if (isOneSided(v.status)) oneSided++;
      else if (v.status !== 'EQUAL' && v.status !== 'APPROVED' && v.status !== 'REJECTED') n++;
    }
    return { n, oneSided, rejected };
  }

  function renderTabs() {
    const el = $('tabs');
    el.innerHTML = '';
    for (const g of S.diff.groups) {
      const tab = document.createElement('button');
      tab.className = 'grp-tab';
      if (g.key === S.activeTab) tab.classList.add('active');
      const label = S.diff.group_labels[g.key] || g.key;
      const { n: dc, oneSided, rejected } = diffCount(g);
      const dcStr = dc > 0 ? `<span class="stat">${dc}</span>` : '';
      tab.title = label + (dc > 0 ? ` - ${dc} diff` : '')
        + (oneSided > 0 ? ` - ${oneSided} só de um lado` : '')
        + (rejected > 0 ? ` - ${plural(rejected, 'rejeitado', 'rejeitados')}` : '');
      tab.innerHTML = `<span class="k">${escapeHtml(g.key)}</span>`
        + `<span class="lbl">${escapeHtml(label)}</span>${dcStr}`;
      tab.addEventListener('click', () => {
        S.activeTab = g.key; renderTabs(); renderVerdictFilters(); renderDiffContent();
      });
      el.appendChild(tab);
    }
  }

  // Pills de filtro por verdict. Cada checkbox controla se variaveis
  // daquele worst_verdict aparecem no diff. Counts sao da aba ativa.
  // Rotulos PT-BR exibidos no diff (celulas da coluna Status + pills de
  // filtro). Chaves internas (EQUAL, DISPLACED, ...) ficam em ingles --
  // sao usadas em classes CSS, no estado do front e no payload do backend.
  const VERDICT_LABEL = {
    EQUAL: 'IGUAL',
    EQUAL_LOGIC_DIFF_COMMENT: 'SÓ O COMENTÁRIO',
    DISPLACED: 'DESLOCADO',
    EQUIVALENT: 'EQUIVALENTE',
    VB_DIFF: 'DIFERENÇA DE VB',
    DIFFERENT: 'DIFERENTE',
    MISSING: 'FALTANTE',
    ONLY_FILE: 'SÓ NO ARQUIVO',
    ONLY_ONLINE: 'SÓ NO RELÉ',
    APPROVED: 'APROVADO',
    REJECTED: 'REJEITADO',
  };
  // Veredito e' sempre <span class="j j-*">: pastilha na Regua, rotulo
  // tipografico na Folha, carimbo girado no Caderno. Quem pinta e' o tema.
  const VERDICT_J = {
    EQUAL: 'j-ok',
    EQUAL_LOGIC_DIFF_COMMENT: 'j-comment',
    DISPLACED: 'j-displaced',
    EQUIVALENT: 'j-equiv',
    VB_DIFF: 'j-vb',
    DIFFERENT: 'j-dif',
    MISSING: 'j-falta',
    ONLY_FILE: 'j-falta',
    ONLY_ONLINE: 'j-falta',
    APPROVED: 'j-ok',
    REJECTED: 'j-err',
  };
  const verdictSpan = (vk) =>
    `<span class="j ${VERDICT_J[vk] || 'j-falta'}">`
    + escapeHtml(VERDICT_LABEL[vk] || vk) + '</span>';
  const BOTH_SIDES = [
    ['EQUAL',                    'eq'],
    ['EQUAL_LOGIC_DIFF_COMMENT', 'cm'],
    ['DISPLACED',                'disp'],
    ['EQUIVALENT',               'equiv'],
    ['VB_DIFF',                  'vbd'],
    ['DIFFERENT',                'diff'],
  ];
  // Com o rele online de um dos lados, "faltante" diz em qual deles falta.
  const verdictOrder = () => BOTH_SIDES.concat(
    S.diff && S.diff.relays.some((r) => r.online)
      ? [['ONLY_FILE', 'miss'], ['ONLY_ONLINE', 'miss']] : [['MISSING', 'miss']],
  ).concat([['APPROVED', 'eq'], ['REJECTED', 'diff']]);
  const VERDICT_TITLES = {
    EQUAL: 'Texto idêntico',
    EQUAL_LOGIC_DIFF_COMMENT: 'Lógica igual, só o comentário difere',
    DISPLACED: 'Mesmo conteúdo, slot/posição diferente',
    EQUIVALENT: 'Lógica equivalente, ou o mesmo valor escrito de outro jeito',
    VB_DIFF: 'Diferença apenas em números de VB###',
    DIFFERENT: 'Conteúdo realmente diferente',
    MISSING: 'Ausente em pelo menos um relé',
    ONLY_FILE: 'O arquivo tem, e o relé não entregou',
    ONLY_ONLINE: 'O relé entregou, e o arquivo não tem',
    APPROVED: 'Aprovado por quem revisou',
    REJECTED: 'Rejeitado por quem revisou',
  };

  function renderVerdictFilters() {
    const el = $('verdict-filters');
    el.innerHTML = '';
    const grp = S.diff && S.diff.groups.find(g => g.key === S.activeTab);
    const counts = grp ? countVerdicts(grp) : {};
    for (const [vk, dotClass] of verdictOrder()) {
      const on = S.visibleVerdicts.has(vk);
      const count = counts[vk] || 0;
      const label = VERDICT_LABEL[vk] || vk;
      const pill = document.createElement('label');
      pill.className = 'vf' + (on ? '' : ' off');
      pill.title = VERDICT_TITLES[vk] || vk;
      pill.innerHTML = `
        <input type="checkbox" ${on ? 'checked' : ''}>
        <span class="dot ${dotClass}"></span>
        <span>${escapeHtml(label)}</span>
        <span class="count">${count}</span>
      `;
      pill.querySelector('input').addEventListener('change', (ev) => {
        if (ev.target.checked) S.visibleVerdicts.add(vk);
        else S.visibleVerdicts.delete(vk);
        renderVerdictFilters(); renderDiffContent();
      });
      el.appendChild(pill);
    }
  }

  function renderDiffContent() {
    const out = $('diff-content');
    out.innerHTML = '';
    const grp = S.diff.groups.find(g => g.key === S.activeTab);
    if (!grp) { out.innerHTML = '<div class="empty-state">Sem dados.</div>'; return; }
    const flat = flattenVars(grp);
    const counts = countVerdicts(grp);
    const missing = S.diff.relays.some((x) => x.online)
      ? `${counts.ONLY_FILE} só no arquivo | ${counts.ONLY_ONLINE} só no relé` : `${counts.MISSING} faltam`;
    $('diff-summary').textContent =
      `${flat.length} variáveis | ${counts.EQUAL} IGUAL | ${counts.EQUAL_LOGIC_DIFF_COMMENT} +coment | ${counts.DISPLACED} DESLOC | ${counts.VB_DIFF} VB | ${counts.EQUIVALENT} EQUIV | ${counts.DIFFERENT} DIF | ${missing} | ${counts.APPROVED} APROV | ${counts.REJECTED} REJ`;

    const filterText = S.filterText.toLowerCase();
    // Re-filtra preservando a estrutura de secoes; secao vazia some.
    const sections = (grp.sections || []).map(s => ({
      key: s.key,
      label: s.label,
      variables: s.variables.filter(v => {
        if (!S.visibleVerdicts.has(v.status)) return false;
        if (filterText && !v.name.toLowerCase().includes(filterText)) return false;
        return true;
      }),
    })).filter(s => s.variables.length > 0);

    if (sections.length === 0) {
      out.innerHTML = '<div class="empty-state">Nada a mostrar com os filtros atuais.</div>';
      fitDiffHeight();
      return;
    }
    const wrap = document.createElement('div');
    wrap.className = 'diff-wrap';

    // Cabecalho com os reles
    const relayByKey = {};
    for (const r of S.diff.relays) relayByKey[r.key] = r;
    // Order = S.relayOrder, mas filtra chaves obsoletas se o diff for refeito
    // com selecao diferente, e anexa novos reles ao fim.
    const orderedKeys = S.relayOrder.filter(k => relayByKey[k]);
    for (const r of S.diff.relays) if (!orderedKeys.includes(r.key)) orderedKeys.push(r.key);
    S.relayOrder = orderedKeys;
    const nCols = 3 + orderedKeys.length + 2;  // kind + var + field + relays + verdict + auditoria
    let thead = '<thead><tr><th></th><th>Variável</th><th>Campo</th>';
    for (const key of orderedKeys) {
      const r = relayByKey[key];
      const name = r.online ? 'Relé online' : r.label;
      const from = r.online ? [`${r.online.ip} às ${r.online.read_at}`] : r.rdb_filename ? [midTrunc(r.rdb_filename)] : [];
      // Outro rele, aceito por quem compara: a tabela nao pode deixar esquecer.
      if (r.online && !r.online.matches) from.push(who(r.online));
      const title = [name, ...(r.online ? from : [r.rdb_filename]), '', '(arraste para reordenar)'].filter((x) => x != null).join('\n');
      const sub = from.map((x) => `<span class="relay-rdb">${escapeHtml(x)}</span>`).join('');
      thead += `<th draggable="true" class="relay-col" data-relay-key="${escapeHtml(key)}" title="${escapeHtml(title)}"><span class="relay-name">${escapeHtml(name)}</span>${sub}</th>`;
    }
    thead += `<th>Status</th><th class="audit-col" title="${escapeHtml(auditTitle())}">Auditoria</th></tr></thead>`;

    let tbody = '<tbody>';
    for (const sec of sections) {
      // Header de secao -- omitido na secao "_default" (variaveis sem
      // secao definida em familias/grupos sem catalogo de secoes).
      if (sec.label) {
        tbody += `<tr class="section-header"><td colspan="${nCols}">${escapeHtml(sec.label)}</td></tr>`;
      }
      for (const v of sec.variables) {
        const vClass = `v-${v.status}`;
        const firstField = v.fields[0];
        const restFields = v.fields.slice(1);
        const kindIcon = ({
          latch: 'L', timer: 'T', counter: 'C', math: 'M',
          direct: 'D', enum: 'E', number: 'N', string: 'S',
        })[v.var_kind] || '?';
        tbody += `<tr class="var-row ${vClass}">`;
        tbody += `<td class="kind-icon" title="${escapeHtml(v.var_kind)}">${escapeHtml(kindIcon)}</td>`;
        tbody += `<td class="var-name">${escapeHtml(v.name)}</td>`;
        tbody += `<td class="var-name">${escapeHtml(firstField.name)}</td>`;
        const firstMap = cellsByKey(firstField);
        for (const key of orderedKeys) tbody += renderCell(firstMap[key], firstField);
        const note = firstField.note ? ` <span style="opacity:.7;font-size:.85em">(${escapeHtml(firstField.note)})</span>` : '';
        tbody += statusCell(firstField, note) + auditCell(grp.key, v.name, firstField);
        tbody += '</tr>';
        for (const fr of restFields) {
          tbody += `<tr class="field-row ${vClass}">`;
          tbody += '<td></td><td class="var-name"></td>';
          tbody += `<td class="var-name">${escapeHtml(fr.name)}</td>`;
          const fMap = cellsByKey(fr);
          for (const key of orderedKeys) tbody += renderCell(fMap[key], fr);
          const note2 = fr.note ? ` <span style="opacity:.7;font-size:.85em">(${escapeHtml(fr.note)})</span>` : '';
          tbody += statusCell(fr, note2) + auditCell(grp.key, v.name, fr);
          tbody += '</tr>';
        }
      }
    }
    tbody += '</tbody>';
    wrap.innerHTML = `<table class="diff">${thead}${tbody}</table>`;
    out.appendChild(wrap);
    attachColumnReorder(wrap);
    freezeColumns(wrap);
    fitDiffHeight();
  }

  // ----- aprovar / rejeitar -----------------------------------------------------
  let deciding = false;
  $('diff-content').addEventListener('click', async (ev) => {
    const btn = ev.target.closest('.audit-cell button');
    if (!btn || deciding || !S.diff) return;
    // O botao ja apertado desfaz: a decisao volta a ser nenhuma.
    const decision = btn.getAttribute('aria-pressed') === 'true' ? null : btn.dataset.decision;
    deciding = true;
    btn.disabled = true;
    const diff = S.diff;
    const wrap = $('diff-content').querySelector('.diff-wrap');
    const resp = await postJson('/decision', {
      station: diff.station || '', relays: S.diffRefs,
      group: btn.dataset.group, variable: btn.dataset.variable, field: btn.dataset.field,
      decision,
    });
    deciding = false;
    // Outro diff tomou o lugar enquanto a resposta vinha: ela e' do antigo.
    if (S.diff !== diff) {
      setStatus(resp.ok ? 'A decisão foi gravada, mas o diff mudou. Compare de novo para vê-la.' : resp.error,
        resp.ok ? '' : 'err');
      return;
    }
    if (!resp.ok || !resp.data.variable) {
      btn.disabled = false;
      setStatus(resp.error, 'err');
      return;
    }
    const grp = diff.groups.find((g) => g.key === btn.dataset.group);
    for (const sec of (grp && grp.sections) || []) {
      const i = sec.variables.findIndex((v) => v.name === resp.data.variable.name);
      if (i >= 0) { sec.variables[i] = resp.data.variable; break; }
    }
    setStatus('');
    // So' aqui a tabela volta onde estava: trocar de grupo abre no topo.
    const at = { top: wrap.scrollTop, left: wrap.scrollLeft };
    const tabs = $('tabs');
    const tabsTop = tabs.scrollTop;
    renderTabs(); renderVerdictFilters(); renderDiffContent();
    tabs.scrollTop = tabsTop;
    const now = $('diff-content').querySelector('.diff-wrap');
    if (now) { now.scrollTop = at.top; now.scrollLeft = at.left; }
  });

  // As tres primeiras colunas ficam congeladas a esquerda; como a largura da
  // coluna "Variavel" depende do conteudo, o deslocamento das seguintes so da
  // para saber depois do layout.
  function freezeColumns(wrap) {
    const head = wrap.querySelector('table.diff thead tr');
    if (!head || head.cells.length < 3) return;
    const w0 = head.cells[0].getBoundingClientRect().width;
    const w1 = head.cells[1].getBoundingClientRect().width;
    const table = wrap.querySelector('table.diff');
    table.style.setProperty('--frz-1', w0 + 'px');
    table.style.setProperty('--frz-2', (w0 + w1) + 'px');
  }

  // A tabela precisa rolar dentro do proprio quadro para o cabecalho grudar no
  // topo. A altura util sobra do que os filtros ocuparam acima e vale tambem
  // para o menu de grupos, que rola em paralelo.
  function fitDiffHeight() {
    const layout = $('diff-layout');
    const tabs = $('tabs');
    const top = layout.getBoundingClientRect().top + window.scrollY;
    const h = Math.max(260, window.innerHeight - top - 46);
    layout.style.setProperty('--diff-h', h + 'px');
    // Em tela estreita o menu vira uma faixa acima da tabela e come altura
    // util; a tabela ganha uma variavel propria com o que sobrou.
    const stacked = tabs.getBoundingClientRect().top
                  < $('diff-content').getBoundingClientRect().top - 4;
    layout.style.setProperty(
      '--table-h', (stacked ? Math.max(220, h - tabs.offsetHeight - 10) : h) + 'px');
  }

  let fitTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(fitTimer);
    fitTimer = setTimeout(() => {
      const wrap = document.querySelector('#diff-content .diff-wrap');
      if (wrap) freezeColumns(wrap);
      if (S.diff) fitDiffHeight();
    }, 120);
  });

  function cellsByKey(fr) {
    const m = {};
    for (const c of fr.cells) m[c.relay] = c;
    return m;
  }

  function attachColumnReorder(wrap) {
    let dragKey = null;
    wrap.querySelectorAll('th.relay-col').forEach(th => {
      th.addEventListener('dragstart', (ev) => {
        dragKey = th.dataset.relayKey;
        ev.dataTransfer.effectAllowed = 'move';
        try { ev.dataTransfer.setData('text/plain', dragKey); } catch (e) {}
        th.classList.add('dragging');
      });
      th.addEventListener('dragend', () => {
        th.classList.remove('dragging');
        wrap.querySelectorAll('th.relay-col.drop-target').forEach(t => t.classList.remove('drop-target'));
        dragKey = null;
      });
      th.addEventListener('dragover', (ev) => {
        if (!dragKey || dragKey === th.dataset.relayKey) return;
        ev.preventDefault();
        ev.dataTransfer.dropEffect = 'move';
        th.classList.add('drop-target');
      });
      th.addEventListener('dragleave', () => th.classList.remove('drop-target'));
      th.addEventListener('drop', (ev) => {
        ev.preventDefault();
        th.classList.remove('drop-target');
        const src = dragKey;
        const dst = th.dataset.relayKey;
        if (!src || src === dst) return;
        const order = S.relayOrder.slice();
        const si = order.indexOf(src);
        const di = order.indexOf(dst);
        if (si < 0 || di < 0) return;
        order.splice(si, 1);
        order.splice(di, 0, src);
        S.relayOrder = order;
        renderDiffContent();
      });
    });
  }

  // Um decidido mostra o que se decidiu e, menor, o que o veredito era.
  function statusCell(fr, note) {
    if (!fr.review) return `<td class="verdict-cell v-${fr.verdict}">${verdictSpan(fr.verdict)}${note}</td>`;
    const decided = fr.review === 'approved' ? 'APPROVED' : 'REJECTED';
    return `<td class="verdict-cell v-${decided}">${verdictSpan(decided)}${note}`
      + `<span class="was">era ${escapeHtml(VERDICT_LABEL[fr.verdict] || fr.verdict)}</span></td>`;
  }

  // Por que a coluna pode estar sem botoes: o servidor decide `decidable`, a
  // pagina so' explica a falta. Por que a tabela inteira esta sem eles, ou ''.
  function auditBlocked() {
    if (!S.diff.station) return 'Informe a subestação no passo 1 para aprovar ou rejeitar';
    if (S.diff.relays.some((r) => r.online && !r.online.matches)) {
      return 'O relé online não é o do arquivo: não dá para aprovar nem rejeitar';
    }
    return '';
  }

  function auditTitle() {
    return auditBlocked() || 'Aprovar ou rejeitar cada diferença';
  }

  // Uma diferenca sem botoes numa tabela que os tem: com a tabela inteira
  // liberada, o unico caso e' o que so' o arquivo tem num grupo que o rele nao
  // leu por inteiro.
  const NOT_READ_WHOLE = 'O relé não leu este grupo por inteiro: a falta deste ajuste '
    + 'pode ser da leitura, e não do relé. Não dá para aprovar nem rejeitar.';

  function auditCell(group, variable, fr) {
    if (!fr.decidable) {
      return fr.verdict === 'EQUAL' || auditBlocked() ? '<td class="audit-cell"></td>'
        : `<td class="audit-cell" title="${escapeHtml(NOT_READ_WHOLE)}"></td>`;
    }
    const at = `data-group="${escapeHtml(group)}" data-variable="${escapeHtml(variable)}" data-field="${escapeHtml(fr.name)}"`;
    const btn = (decision, cls, mark, title) =>
      `<button type="button" class="${cls}" ${at} data-decision="${decision}" title="${title}"`
      + ` aria-pressed="${fr.review === decision}">${mark}</button>`;
    return '<td class="audit-cell">' + btn('approved', 'ok', '&#10003;', 'Aprovar')
      + btn('rejected', 'no', '&#10007;', 'Rejeitar') + '</td>';
  }

  function renderCell(c, fr) {
    // A falta tambem e' um valor revisado: (rele, nenhum) entra na decisao.
    const seen = fr && fr.reviewed && fr.reviewed.includes(c.relay)
      ? '<span class="rev" title="Revisado em uma comparação anterior">&#10003;</span>' : '';
    if (!c.present) return `<td class="value-cell absent">&mdash;${seen}</td>`;
    const src = c.source_file
      ? `<span class="src" title="${escapeHtml(c.rdb_filename)}">${escapeHtml(c.source_file)}:${c.source_lineno}</span>`
      : '';
    const comment = c.comment
      ? `<span class="comment"># ${escapeHtml(c.comment)}</span>` : '';
    const body = c.body || c.value;
    return `<td class="value-cell"><span class="body">${escapeHtml(body)}</span>${seen}${comment}${src}</td>`;
  }

  $('back-to-2').addEventListener('click', () => setStep(2));
  $('filter-name').addEventListener('input', (ev) => { S.filterText = ev.target.value; renderDiffContent(); });
  $('filter-all').addEventListener('click', () => {
    for (const vk in VERDICT_LABEL) S.visibleVerdicts.add(vk);
    renderVerdictFilters(); renderDiffContent();
  });
  $('filter-none').addEventListener('click', () => {
    S.visibleVerdicts.clear();
    renderVerdictFilters(); renderDiffContent();
  });
  $('filter-pending').addEventListener('click', () => {
    S.visibleVerdicts.clear();
    for (const vk in VERDICT_LABEL) {
      if (vk !== 'EQUAL' && vk !== 'APPROVED' && vk !== 'REJECTED') S.visibleVerdicts.add(vk);
    }
    renderVerdictFilters(); renderDiffContent();
  });
  $('filter-diffs').addEventListener('click', () => {
    S.visibleVerdicts.clear();
    // Todos, e nao so' os desta comparacao: o filtro vale para a proxima, e
    // FALTANTE nao existe com o rele online nem "so' no rele" entre arquivos.
    for (const vk in VERDICT_LABEL) if (vk !== 'EQUAL') S.visibleVerdicts.add(vk);
    renderVerdictFilters(); renderDiffContent();
  });

  // ----- RDBs e GRXs do projeto --------------------------------------------
  // Multi de proposito: a comparacao aceita ate 7 reles, e eles podem vir de
  // arquivos diferentes -- e' o caso que impede um "RDB ativo" unico. E dois
  // tipos: o RDB do QuickSet e o GRX do SEL Grid, que o `sellib.grx` extrai no
  // mesmo layout. O `kind` e' o mesmo `SOURCE_KINDS` do handler.py: se os dois
  // divergissem, um arquivo listado aqui responderia "rele nao encontrado".
  // Sem `annotate`: a contagem de reles ja vem no `detail` do proprio acervo,
  // e repetir "27 IED(s)" duas vezes na mesma linha nao informa nada.
  PICKER = SelLibrary.picker('rdb-list', {
    kind: 'rdb,grx', multi: true,
    label: 'RDBs e GRXs do projeto (clique para escolher)',
    onPick: (files) => aoEscolherRdbs(files),
  });

  // ----- helpers -----------------------------------------------------------
  // Corta o nome NO MEIO, nao no fim: o QuickSet e o SEL Grid exportam a mesma
  // subestacao como `X_2026_QuickSet.rdb` e `X_2026_Grid.grx`, e cortados no
  // fim os dois viravam o mesmo `X_2026_...` -- justamente a coluna que diz de
  // qual arquivo veio cada rele. O nome inteiro continua no `title`.
  function midTrunc(s, n = 28) {
    s = s == null ? '' : String(s);
    if (s.length <= n) return s;
    return s.slice(0, 12) + '…' + s.slice(s.length - (n - 12 - 1));
  }

  function escapeHtml(s) {
    return (s == null ? '' : String(s))
      .replaceAll('&', '&amp;').replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
  }

  // Na regua o cabecalho da pagina gruda no topo, com altura que muda com a
  // largura: a barra do passo 1 gruda logo abaixo dele, nao por baixo.
  const head = document.querySelector('header');
  new ResizeObserver(() => {
    const h = getComputedStyle(head).position === 'sticky' ? head.offsetHeight : 0;
    document.documentElement.style.setProperty('--head-h', h + 'px');
  }).observe(head);

  // ----- init --------------------------------------------------------------
  setStep(1);
  renderRelayList();
  loadState();
})();
