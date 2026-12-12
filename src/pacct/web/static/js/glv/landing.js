// A tela de abertura do GLV (`/glv/novo`): escolhe o RDB do projeto, lista os
// reles que tem GLE, e abre um ou varios diagramas de uma vez.
//
// Carregado por `<script src>` exatamente onde o corpo deste arquivo ficava
// embutido -- logo antes de `</body>`, sem `defer`. A posicao importa:
// `inject_progress_runtime` enfia o `SelProgress` ali tambem, DEPOIS deste
// script, e por isso nada aqui pode tocar em `SelProgress` no nivel de cima.
// `SelLibrary` ao contrario vem no fim do `<head>`, e as duas chamadas de
// `SelLibrary.picker(...)` la' embaixo rodam no nivel de cima de proposito.

const statusEl = document.getElementById('status');
const infoEl = document.getElementById('info');
const relaysEl = document.getElementById('relays');
const barEl = document.getElementById('batch-bar');
const barBtn = document.getElementById('batch-open');
const barSlots = document.getElementById('batch-slots');

// Padrao de CADA linha, vindo do `[web] glv_scan_mode` do servidor. Antes a
// tela trazia 'telnet' marcado no HTML e sempre mandava um modo explicito no
// POST, entao o default do config.ini nunca chegava aqui -- ele so' valia
// como fallback pra um cliente que nao dissesse nada, e este cliente sempre
// diz. Configurar `glv_scan_mode = mms` nao mudava nada na tela.
let defaultMode = 'telnet';

// O SCD escolhido para os diagramas que forem abertos daqui. E' do PROJETO,
// nao de um rele: descreve a subestacao inteira, e vale para os dois usos --
// o mapa que o MMS le e a fonte dos VB que o diagrama desconectado mostra.
//
// Ele ficava escondido dentro do quadro "Como ler o rele", e so' aparecia
// quando algum rele estava em MMS e o projeto tinha mais de um SCD. Com a
// fonte dos VB, um diagrama em telnet tambem precisa dele, entao a escolha
// subiu para o mesmo lugar do RDB e usa a mesma lista de arquivos do
// projeto que as outras ferramentas.
let scdSha = null;

// Os IEDs desse SCD (`{name, ip, type}`), e uma entrada por RELE na tela com o
// `<select>` que os oferece. O RDB e o SCD vem de ferramentas diferentes e
// escrevem o mesmo rele de jeitos diferentes, entao o servidor casa por IP e
// depois por nome (`POST /match-ieds`, a mesma regra que a fonte dos VB usa) e
// a linha ja' nasce escolhida. `manual` marca a que o usuario escolheu 'a mao:
// essa, editar o IP nao mexe mais.
let scdIeds = [];
let relayRows = [];


// Um item por linha de GLE na tela. A selecao mora nos proprios checkboxes --
// uma copia paralela seria uma segunda verdade pra manter em dia.
let picks = [];
let openDiagrams = 0;
let maxDiagrams = 8;

function selectedPicks() {
  return picks.filter(p => p.cb.checked);
}

function setOpenCount(n, max) {
  openDiagrams = n;
  if (max) maxDiagrams = max;
  const back = document.getElementById('back-to-diagrams');
  if (back) {
    back.style.display = n > 0 ? '' : 'none';
    back.textContent = '\u2190 Diagramas (' + n + ')';
  }
  renderBatchBar();
}

function renderBatchBar() {
  const sel = selectedPicks();
  if (!sel.length) { barEl.style.display = 'none'; return; }
  const free = Math.max(0, maxDiagrams - openDiagrams);
  const over = sel.length > free;
  barEl.style.display = 'flex';
  barEl.classList.toggle('over', over);
  barBtn.disabled = over;
  barBtn.textContent = sel.length === 1
    ? 'Abrir 1 diagrama' : 'Abrir ' + sel.length + ' diagramas';
  // O teto e' dito antes do clique: descobrir que so cabem duas depois de
  // marcar seis e esperar a renderizacao seria o pior momento.
  barSlots.textContent = over
    ? sel.length + ' marcados e s\u00f3 ' + free + ' vaga(s) de ' + maxDiagrams
      + ' \u2014 feche uma aba ou desmarque'
    : sel.length + ' de ' + free + ' vaga(s) livre(s)';
}

function clearPicks() {
  for (const p of picks) {
    p.cb.checked = false;
    if (p.row) p.row.classList.remove('checked');
  }
  renderBatchBar();
}

function setStatus(msg, kind) {
  statusEl.textContent = msg || '';
  statusEl.className = kind || '';
}

// Mostra o campo so' quando ha' IED para escolher: sem SCD ele seria um
// controle morto em cada linha.
function fillIedSelect(row) {
  const sel = row.iedSel;
  sel.innerHTML = '';
  const none = document.createElement('option');
  none.value = '';
  none.textContent = '\u2014 escolha o IED \u2014';
  sel.appendChild(none);
  for (const ied of scdIeds) {
    const o = document.createElement('option');
    o.value = ied.name;
    o.textContent = [ied.name, ied.ip, ied.type].filter(Boolean).join(' \u00b7 ');
    sel.appendChild(o);
  }
  const show = scdIeds.length > 0;
  row.iedLabel.style.display = show ? '' : 'none';
  sel.style.display = show ? '' : 'none';
  row.ipCopy.style.display = show ? '' : 'none';
  setIed(row, '', '');
}

// O IP que o SCD da' ao IED escolhido na linha; '' sem IED, ou sem IP.
function iedIp(row) {
  const ied = scdIeds.find(i => i.name === row.iedSel.value);
  return (ied && ied.ip) || '';
}

// A seta so' fica ativa quando ha' o que copiar: um IED escolhido, com IP no
// SCD, diferente do que o campo ja' tem. O titulo diz qual dos tres faltou.
function paintCopy(row) {
  const ip = iedIp(row);
  const same = ip !== '' && ip === row.ipInput.value.trim();
  row.ipCopy.disabled = !ip || same;
  row.ipCopy.title = !row.iedSel.value ? 'Escolha um IED para copiar o IP dele'
    : !ip ? 'O SCD n\u00e3o d\u00e1 IP a este IED'
    : same ? 'O IP j\u00e1 \u00e9 o deste IED'
    : 'Copiar ' + ip + ' (o IP deste IED no SCD) para o campo IP';
}

function setIed(row, ied, by) {
  row.manual = false;
  row.iedSel.value = ied;
  paintIed(row, ied ? 'Casado com o SCD pelo ' + by + '; troque se n\u00e3o for este'
                    : 'Nenhum IED do SCD tem o IP nem o nome deste rel\u00e9; '
                      + 'escolha na lista');
}

function paintIed(row, title) {
  row.iedSel.classList.toggle('unmatched', !row.iedSel.value);
  row.iedSel.title = title;
  paintCopy(row);
}

function askIeds(rows) {
  return {scd_sha: scdSha,
          relays: rows.map(r => ({relay: r.relay, ip: r.ipInput.value.trim()}))};
}

// Le os IEDs do SCD escolhido e casa TODAS as linhas. Trocar de SCD recomeca
// do zero, inclusive o que foi escolhido 'a mao: o nome era do outro arquivo.
async function loadIeds() {
  const sha = scdSha;
  const rows = relayRows;
  scdIeds = [];
  rows.forEach(fillIedSelect);
  if (!sha) return;
  const asked = askIeds(rows);
  const r = await SelProgress.post('/match-ieds', asked,
                                   {label: 'Lendo os IEDs do SCD'});
  // Outro SCD ou outro RDB foi escolhido enquanto este era lido.
  if (sha !== scdSha || rows !== relayRows) return;
  if (!r.ok) {
    setStatus('Erro: ' + ((r.data && r.data.error) || r.status), 'err');
    return;
  }
  scdIeds = r.data.ieds;
  let matched = 0;
  rows.forEach((row, i) => {
    fillIedSelect(row);
    const m = r.data.matches[row.relay];
    if (m) { setIed(row, m.ied, m.by); matched++; }
    // O IP foi editado enquanto o SCD era lido: esta resposta e' do antigo.
    if (row.ipInput.value.trim() !== asked.relays[i].ip) rematchIed(row);
  });
  if (!rows.length) return;
  const left = rows.length - matched;
  setStatus(matched + ' de ' + rows.length + ' rel\u00e9(s) casados com o SCD.'
            + (left ? ' Escolha o IED dos outros ' + left + ' na linha de cada um.'
                    : ''), 'ok');
}

// O IP de uma linha mudou. A escolha automatica sai NA HORA, antes de o
// servidor responder: com ela parada ali, editar o IP e clicar em Abrir em
// seguida abriria o diagrama com o IED do endereco antigo. Em branco, quem
// casa e' o servidor, com o IP novo.
async function rematchIed(row) {
  if (row.manual || !scdIeds.length) return;
  setIed(row, '', '');
  const ip = row.ipInput.value.trim();
  if (ip && !isValidIp(ip)) return;
  const sha = scdSha;
  let data;
  try {
    const resp = await fetch('/match-ieds', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(askIeds([row])),
    });
    if (!resp.ok) return;
    data = await resp.json();
  } catch (e) {
    return;   // em branco e' um estado valido; a rede volta a falar no Abrir
  }
  // Uma resposta atrasada nao pode desfazer o que veio depois dela.
  if (row.manual || sha !== scdSha || ip !== row.ipInput.value.trim()) return;
  const m = data.matches[row.relay];
  if (m) setIed(row, m.ied, m.by);
}

function adoptDefaults(data) {
  if (data && data.scan_mode) defaultMode = data.scan_mode;
}

function renderRdbInfo(data) {
  // Antes de montar as linhas: cada <select> nasce lendo `defaultMode`.
  adoptDefaults(data);
  picks = [];
  relayRows = [];
  infoEl.style.display = 'flex';
  document.getElementById('static-toggle').style.display = 'flex';
  document.getElementById('info-name').textContent = data.rdb_name || '';
  const badge = document.getElementById('info-badge');
  if (data.reused) {
    badge.textContent = 'hash idêntico -- extração reaproveitada';
    badge.className = 'badge reused';
  } else {
    badge.textContent = 'extraído agora';
    badge.className = 'badge fresh';
  }
  document.getElementById('info-hash').textContent = 'sha256: ' + (data.sha256 || '').slice(0,16) + '...';

  relaysEl.innerHTML = '';
  if (!data.relays || !data.relays.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'Nenhum relé com arquivo GLE encontrado no RDB.';
    relaysEl.appendChild(empty);
    renderBatchBar();
    return;
  }
  for (const r of data.relays) {
    const card = document.createElement('div');
    card.className = 'relay';

    const head = document.createElement('div');
    head.className = 'relay-head';

    const nameSpan = document.createElement('span');
    nameSpan.className = 'name';
    nameSpan.textContent = r.name;
    head.appendChild(nameSpan);

    if (r.model) {
      const modelSpan = document.createElement('span');
      modelSpan.className = 'model';
      modelSpan.textContent = 'SEL-' + r.model;
      head.appendChild(modelSpan);
    }

    const ipLabel = document.createElement('span');
    ipLabel.className = 'ip-label';
    ipLabel.textContent = 'IP:';
    head.appendChild(ipLabel);

    const ipInput = document.createElement('input');
    ipInput.type = 'text';
    ipInput.className = 'ip-input';
    ipInput.placeholder = '0.0.0.0';
    ipInput.value = r.ip || '';
    ipInput.spellcheck = false;
    ipInput.autocomplete = 'off';
    ipInput.title = r.ip
      ? 'IP detectado no RDB; edite se necessario'
      : 'IP não encontrado no RDB; informe manualmente';
    ipInput.addEventListener('input', () => {
      ipInput.classList.toggle('invalid',
        ipInput.value.trim() !== '' && !isValidIp(ipInput.value));
      rematchIed(relayRow);
      paintCopy(relayRow);   // um IED escolhido 'a mao fica, e a seta muda
    });
    head.appendChild(ipInput);

    // A seta copia para o campo o IP que o SCD da' ao IED escolhido -- o
    // caminho inverso do casamento, para quando o RDB traz o IP errado ou
    // nenhum. Aponta para a esquerda porque e' para la' que o valor vai.
    const ipCopy = document.createElement('button');
    ipCopy.type = 'button';
    ipCopy.className = 'ip-copy';
    ipCopy.textContent = '\u2190';
    ipCopy.setAttribute('aria-label', 'Copiar o IP do IED escolhido para ' + r.name);
    ipCopy.addEventListener('click', () => {
      const ip = iedIp(relayRow);
      if (!ip) return;
      // Direto no campo, SEM disparar `input`: e' o `input` que manda o
      // rematchIed desfazer uma escolha automatica, e aqui o IED escolhido e'
      // justamente de onde o endereco veio -- ele fica.
      ipInput.value = ip;
      ipInput.classList.toggle('invalid', !isValidIp(ip));
      paintCopy(relayRow);
    });
    head.appendChild(ipCopy);

    // O IED e' do RELE, como o IP e o modo: os varios GLE dele sao o mesmo
    // equipamento no SCD.
    const iedLabel = document.createElement('span');
    iedLabel.className = 'ip-label';
    iedLabel.textContent = 'IED:';
    head.appendChild(iedLabel);

    const iedSel = document.createElement('select');
    iedSel.className = 'ied-sel';
    iedSel.setAttribute('aria-label', 'IED do SCD para ' + r.name);
    head.appendChild(iedSel);

    const relayRow = {relay: r.name, ipInput, ipCopy, iedLabel, iedSel, manual: false};
    iedSel.addEventListener('change', () => {
      // Voltar para o vazio devolve a linha ao casamento automatico.
      relayRow.manual = iedSel.value !== '';
      paintIed(relayRow, relayRow.manual
        ? 'Escolhido \u00e0 m\u00e3o; editar o IP n\u00e3o troca mais este campo'
        : 'Sem IED escolhido: o casamento \u00e9 feito ao abrir');
    });
    fillIedSelect(relayRow);
    relayRows.push(relayRow);

    // O modo e' do RELE, e nao do GLE: os varios GLE de um rele sao paginas
    // do mesmo diagrama fisico e conversam pelo mesmo transporte.
    const modeSel = document.createElement('select');
    modeSel.className = 'mode-sel';
    modeSel.title = 'Telnet lê a Relay Word inteira, mas não vê Virtual Bits '
      + 'nem páginas de GOOSE. MMS mostra GOOSE e todas as VB, e não gasta '
      + 'sessão telnet, mas não alcança todos os bits.';
    for (const [value, label] of [['telnet', 'Telnet'], ['mms', 'MMS']]) {
      const o = document.createElement('option');
      o.value = value;
      o.textContent = label;
      modeSel.appendChild(o);
    }
    modeSel.value = defaultMode;
    head.appendChild(modeSel);

    const countSpan = document.createElement('span');
    countSpan.className = 'count';
    countSpan.textContent = r.gles.length + ' GLE';
    head.appendChild(countSpan);

    card.appendChild(head);

    for (const g of r.gles) {
      const row = document.createElement('div');
      row.className = 'gle-row';

      const pick = document.createElement('label');
      pick.className = 'pick';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      const nm = document.createElement('div');
      nm.className = 'gle-name';
      nm.textContent = g.filename;
      pick.appendChild(cb);
      pick.appendChild(nm);

      // O botao avulso continua: marcar e clicar na barra pra abrir um so
      // seria mais trabalho do que antes.
      const btn = document.createElement('button');
      btn.className = 'primary';
      btn.textContent = 'Abrir';
      btn.onclick = () => selectGle(r.name, g.name, btn, ipInput, modeSel, iedSel);

      row.appendChild(pick);
      row.appendChild(btn);
      card.appendChild(row);

      picks.push({relay: r.name, gle: g.name, cb, row, ipInput, modeSel, iedSel});
      cb.addEventListener('change', () => {
        row.classList.toggle('checked', cb.checked);
        renderBatchBar();
      });
    }
    relaysEl.appendChild(card);
  }
  if (typeof data.open_diagrams === 'number') {
    setOpenCount(data.open_diagrams, data.max_diagrams);
  } else {
    renderBatchBar();
  }
  // O SCD pode ter sido escolhido antes do RDB.
  if (scdSha) loadIeds();
}

function isValidIp(s) {
  const m = String(s).trim().match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (!m) return false;
  return m.slice(1).every(x => { const n = +x; return n >= 0 && n <= 255; });
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}

// O RDB entra uma vez em Arquivos do Projeto; aqui so se escolhe qual usar.
async function selectRdb(f) {
  setStatus('Carregando ' + f.name + '...', '');
  const r = await SelProgress.post('/select-rdb', {sha256: f.sha256},
                                   {label: 'Carregando ' + f.name});
  if (!r.ok) {
    setStatus('Erro: ' + ((r.data && r.data.error) || r.status), 'err');
    return;
  }
  setStatus('Pronto. Escolha um GLE para plotar.', 'ok');
  renderRdbInfo(r.data);
}

async function selectGle(relay, gle, btn, ipInput, modeSel, iedSel) {
  const ip = (ipInput && ipInput.value || '').trim();
  // O IP e' obrigatorio mesmo com o diagrama abrindo desconectado: sem ele o
  // botao Conectar nasceria morto, e e' melhor dizer agora.
  if (!ip) {
    setStatus('Informe o IP do relé.', 'err');
    ipInput && ipInput.focus();
    return;
  }
  if (!isValidIp(ip)) {
    setStatus('IP inválido: ' + ip, 'err');
    ipInput && ipInput.focus();
    return;
  }
  btn.disabled = true;
  btn.textContent = 'Abrindo...';
  setStatus('Renderizando as páginas do GLE...', '');
  try {
    const resp = await fetch('/diagrams', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({relay, gle, ip,
                            scan_mode: modeSel ? modeSel.value : defaultMode,
                            scd_sha: scdSha, ied: iedSel.value}),
    });
    const data = await resp.json();
    if (!resp.ok) {
      setStatus('Erro: ' + (data.error || resp.statusText), 'err');
      btn.disabled = false;
      btn.textContent = 'Abrir';
      return;
    }
    // Volta pra casca com a aba nova ativa. Trocar DE aba nao recarrega;
    // abrir mais uma, sim -- e' o unico momento em que isso acontece.
    window.location.href = './?d=' + encodeURIComponent(data.id);
  } catch (e) {
    setStatus('Falha de rede: ' + e, 'err');
    btn.disabled = false;
    btn.textContent = 'Abrir';
  }
}

async function openBatch() {
  const sel = selectedPicks();
  if (!sel.length) return;
  // So os IPs dos reles com alguma coisa marcada importam: um rele sem nada
  // marcado nao vira diagrama nenhum e nao precisa de IP.
  for (const p of sel) {
    const ip = (p.ipInput && p.ipInput.value || '').trim();
    if (!ip || !isValidIp(ip)) {
      setStatus(ip ? 'IP inválido em ' + p.relay + ': ' + ip
                   : 'Informe o IP do relé ' + p.relay + '.', 'err');
      if (p.ipInput) { p.ipInput.classList.add('invalid'); p.ipInput.focus(); }
      return;
    }
  }
  // Um modo POR ITEM: `/diagrams/batch` sempre leu `scan_mode` de cada item,
  // era a tela que mandava o mesmo pra todos. Um lote pode agora misturar um
  // 311C em telnet com um 487E em MMS, numa clicada so'.
  const scd = scdSha;
  const items = sel.map(p => ({relay: p.relay, gle: p.gle,
                               ip: p.ipInput.value.trim(),
                               scan_mode: p.modeSel ? p.modeSel.value
                                                    : defaultMode,
                               scd_sha: scd, ied: p.iedSel.value}));
  barBtn.disabled = true;
  setStatus('Renderizando ' + items.length + ' GLE...', '');
  const r = await SelProgress.post('/diagrams/batch', {items: items},
    {label: 'Abrindo ' + items.length + ' diagrama(s)'});
  barBtn.disabled = false;
  if (!r.ok) {
    setStatus('Erro: ' + ((r.data && r.data.error) || r.status), 'err');
    return;
  }
  const ids = (r.data && r.data.ids) || [];
  const errs = (r.data && r.data.errors) || [];
  if (errs.length) {
    // Lote parcial: nao navega, senao a mensagem sumiria junto com a pagina.
    setStatus(ids.length + ' diagrama(s) aberto(s). Falhou: ' + errs.join(' | '),
              'err');
    clearPicks();
    setOpenCount(((r.data && r.data.diagrams) || []).length, r.data.max_diagrams);
    return;
  }
  // Volta pra casca com a primeira aba do lote ativa.
  window.location.href = './?d=' + encodeURIComponent(ids[0]);
}

barBtn.addEventListener('click', openBatch);
document.getElementById('batch-clear').addEventListener('click', clearPicks);

const rdbPicker = SelLibrary.picker('pick-rdb', {
  kind: 'rdb', label: 'RDB do projeto',
  onPick: (f) => selectRdb(f),
});

// O sha viaja no POST que abre o diagrama, e e' la' que o servidor resolve o
// arquivo. O que se carrega aqui sao os IEDs dele, para a linha de cada rele.
const scdPicker = SelLibrary.picker('pick-scd', {
  kind: 'scd', label: 'SCD do projeto (opcional)',
  onPick: (f) => { scdSha = f.sha256; loadIeds(); },
});

document.getElementById('reload-btn').addEventListener('click', () => {
  infoEl.style.display = 'none';
  document.getElementById('static-toggle').style.display = 'none';
  relaysEl.innerHTML = '';
  picks = [];
  relayRows = [];
  renderBatchBar();
  setStatus('', '');
  // O acervo pode ter mudado noutra aba enquanto este RDB estava escolhido.
  rdbPicker.refresh();
  scdPicker.refresh();
});

// Restaura estado se ja temos um RDB carregado (ex: recarga da pagina)
fetch('/landing-state').then(r => r.json()).then(data => {
  adoptDefaults(data);
  setOpenCount((data && data.open_diagrams) || 0, data && data.max_diagrams);
  if (data && data.has_rdb) renderRdbInfo(data);
});
