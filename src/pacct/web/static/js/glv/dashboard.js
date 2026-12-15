// O Visualizador de Logica (`/glv/`): a faixa de abas, o desenho, o avaliador
// da logica, a busca de variaveis, as notas, o marcador, a fonte dos VB e o
// polling.
//
// Carregado por `<script src>` exatamente onde o corpo deste arquivo ficava
// embutido -- logo antes de `</body>`, sem `defer`. A posicao importa:
// `inject_progress_runtime` enfia o `SelProgress` ali tambem, DEPOIS deste
// script, e por isso nada aqui toca em `SelProgress` no nivel de cima -- so'
// de dentro de um handler, que e' quando ele ja' existe.
//
// Esta e' a UNICA pagina da arvore que precisa do bloco `page-data`. As outras
// cinco extracoes eram constantes; esta nao: `const BOOT = ${BOOT_JSON}` era
// substituido a CADA request em `glv/handler.py`, e substituir dentro do corpo
// de um <script> deixou de ser possivel no momento em que o corpo saiu do
// .html. O bloco vem antes deste arquivo no documento e e' lido com
// `PacPage.data()`.

// Estado de arranque: as abas abertas e qual esta ativa. O resto (paginas,
// indice de variaveis, familias de analogicos) vem de /meta?d= a cada troca
// de aba, e mora no PAINEL que esta mostrando o diagrama -- ver `makePane`.
const BOOT = PacPage.data().boot || {};
let TABS = BOOT.diagrams || [];

// =============================================================================
// OS PAINEIS.
//
// A area de desenho mostra um diagrama ou dois lado a lado. Tudo o que antes
// era uma variavel solta desta tela -- o diagrama ativo, a pagina, a ultima
// leitura, o stream, o modelo compilado, o zoom, a faixa de paginas, a busca --
// e' de UM desenho, e entao mora no painel. O que e' um so' na tela (cabecalho,
// painel de valores, notas) segue `cur`, o painel em foco.
//
// Nada liga um painel ao outro: pagina, zoom, rolagem e busca de um nunca mexem
// no desenho do outro. Ja' houve um "Vincular" (1.15.0) e ele saiu a pedido.
//
// O mesmo diagrama nunca esta nos dois: o servidor guarda UMA pagina aberta
// por diagrama (`GlvDiagram.open_page`) e um conjunto de bits pedidos por
// diagrama (`RelayLink.set_wanted_bits`), entao duas paginas do mesmo id
// disputariam os dois. Dois diagramas diferentes -- inclusive do mesmo rele --
// ja' sao lidos juntos sem conflito: o rele recebe a UNIAO dos bits. Quem
// quiser comparar duas paginas do mesmo GLE abre o GLE duas vezes.
// =============================================================================
function makePane() {
  const root = document.getElementById('pane-tpl').content
    .firstElementChild.cloneNode(true);
  const q = (sel) => root.querySelector(sel);
  return {
    root,
    view: q('.pane-view'),
    head: {
      el: q('.pane-head'), dot: q('.pane-dot'), who: q('.pane-who'),
      state: q('.pane-state'), note: q('.pane-note'),
      close: q('[data-act="close"]'),
    },
    // As abas de pagina e os botoes de zoom. Com um painel so' eles ficam no
    // cabecalho da tela, e com dois, cada um no seu painel (ver `seatControls`).
    strip: q('.page-strip'),
    zoomBox: q('.zoom-group'),
    diagram: null,
    relay: '', gle: '',
    pages: [],             // [[nome, safe_id], ...]
    varIndex: {},          // {NAME_UPPER: {kind:'bit'|'analog', pages:[safe,...]}}
    page: '',
    noted: new Set(),      // safe_id das paginas com nota
    // O ritmo de leitura e' do diagrama. `scanMode` decide se o controle de
    // periodo existe (so' no MMS -- ver diagram.py:set_interval_ms, telnet nao
    // tem piso proprio pra isto mexer); `periodNotice` guarda o "adiado"/
    // "recusado" da ultima resposta de /period ate' a proxima troca, porque um
    // pedido adiado continua valendo mesmo depois que o proximo poll de
    // /values sobrescreveria um texto solto.
    scanMode: 'telnet', periodNotice: null, intervalMs: null,
    values: noValues(),
    groups: {},            // {group_id (string): true}
    highlights: {},        // {pageSafeId: Set(itemIds)}
    // A pagina compilada e o que ja' foi pintado dela (ver `compilePage`).
    model: null, drawnRev: null, drawnPage: null,
    pending: null, raf: null, knownCount: 0,
    stream: null,
    streamKey: '',         // "diagrama|pagina" que o stream atual segue
    gaveUp: false,         // um fechamento definitivo devolve o painel ao poll
    polling: false,
    zoom: 1, mode: 'page', // ver setupZoom
    vb: {on: false, data: null, connected: false, touched: []},
    search: noSearch(),
    openSeq: 0, pageSeq: 0,// descartam uma resposta que chegou depois da seguinte
  };
}

function noValues() { return { digitals: {}, analogs: {}, ts: 0, error: '' }; }

// A busca de um painel: o termo, as ocorrencias na pagina aberta ({el, name,
// kind}), em qual delas ele esta, quantas ha' em outras paginas, e quais paginas
// tem alguma (na ordem da faixa). `pending` = 'first' | 'last': qual delas focar
// depois de uma troca de pagina feita pelas setas.
function noSearch() {
  return { query: '', hits: [], at: -1, others: 0, pages: [], pending: null, timer: null };
}

const panes = [makePane(), makePane()];
let shown = [panes[0]];    // os que estao na tela, da esquerda para a direita
let cur = panes[0];        // o painel em foco
let splitRatio = 0.5;      // a fatia do painel da esquerda
let lastSeen = null;       // o ultimo diagrama que saiu da tela

function isSplit() { return shown.length === 2; }
function otherPane(p) { return shown.find(q => q !== p) || null; }
function paneOf(id) { return shown.find(p => p.diagram === id) || null; }
function paneAt(node) {
  const root = node && node.closest ? node.closest('.pane') : null;
  return panes.find(p => p.root === root) || null;
}

// Toda rota do GLV e' por diagrama: sem `d` o servidor usaria o ativo dele,
// que pode nao ser o que esta na tela desta aba do navegador.
function withD(url, id) {
  if (id === undefined) id = cur.diagram;
  if (!id) return url;
  return url + (url.indexOf('?') >= 0 ? '&' : '?') + 'd=' + encodeURIComponent(id);
}
let varSearch = null;  // exposto pra loadPage() re-aplicar busca após troca de página
let vbSourceCtl = null;// exposto pra loadPage() re-aplicar a camada de fonte dos VB
let addressCtl = null; // exposto pra loadPage() buscar os enderecos da pagina nova

const pollCtl = document.getElementById('poll-ctl');
const pollMs = document.getElementById('poll-ms');
const pollStatus = document.getElementById('poll-status');

(function setupPanelToggle() {
  const btn = document.getElementById('panel-toggle');
  if (!btn) return;
  const KEY = 'sel411-panel-collapsed';
  function apply(collapsed) {
    document.body.classList.toggle('panel-collapsed', collapsed);
    btn.textContent = collapsed ? 'Mostrar painel' : 'Ocultar painel';
    btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  }
  try { apply(localStorage.getItem(KEY) === '1'); } catch (e) { apply(false); }
  btn.addEventListener('click', () => {
    const next = !document.body.classList.contains('panel-collapsed');
    apply(next);
    try { localStorage.setItem(KEY, next ? '1' : '0'); } catch (e) {}
  });
})();

// Cache do SVG por pagina, no cliente. `/pages/<id>` devolve sempre os mesmos
// bytes -- o servidor renderiza todas as paginas quando o diagrama abre e
// guarda as strings prontas -- entao ir e voltar entre duas paginas baixava e
// RE-PARSEAVA ~48 kB de SVG a cada troca. Guardamos o no ja' parseado: voltar
// a uma pagina ja' vista e' um `replaceChildren`, sem rede e sem parse.
//
// O GET continua acontecendo, agora com `have=1`. `/pages/<id>` e' o UNICO
// caminho pelo qual o servidor descobre que pagina o visitante abriu
// (`GlvDiagram.remember_page`, que e' o que faz a aba lembrar onde estava), e
// essa invariante nao pode depender de o cliente ter ou nao os bytes. Com
// `have=1` a resposta e' 204 sem corpo, e ninguem espera por ela.
const PAGE_CACHE_MAX = 12;
const pageSvgCache = new Map();

async function loadPage(p, safeId) {
  const id = p.diagram;
  const my = ++p.pageSeq;
  const key = `${id}|${safeId}`;
  let node = pageSvgCache.get(key);
  if (node) {
    pageSvgCache.delete(key);            // reordena o LRU
    pageSvgCache.set(key, node);
    fetch(withD(`/pages/${safeId}?have=1`, id)).catch(() => {});
    // Um no que volta do cache traz os overlays que tinha quando saiu.
    // `applyHighlights` so' ADICIONA (e cada `apply*Highlight` se protege de
    // duplicar), entao um marcador apagado enquanto a pagina estava fora
    // ficaria na tela para sempre. Zerar aqui e deixar o reapply reconstruir
    // e' o que mantem o desenho igual ao estado do servidor. A camada da fonte
    // dos VB tambem: ela pode ter sido desligada com a pagina fora da tela.
    node.querySelectorAll('.hl-overlay, .hl-line-overlay, .search-hit, .search-hit-line, .vbsrc-layer')
        .forEach(n => n.remove());
    node.querySelectorAll('.highlighted').forEach(n => n.classList.remove('highlighted'));
  } else {
    const r = await fetch(withD(`/pages/${safeId}`, id));
    const text = await r.text();
    const holder = document.createElement('div');
    holder.innerHTML = text;
    node = holder.querySelector('svg');
    if (node) {
      pageSvgCache.set(key, node);
      // LRU curto: 42 paginas de um GLE grande sao ~2 MB de SVG parseado, e
      // ninguem navega entre doze paginas ao mesmo tempo.
      while (pageSvgCache.size > PAGE_CACHE_MAX) {
        pageSvgCache.delete(pageSvgCache.keys().next().value);
      }
    }
    // Outra pagina (ou outro diagrama) foi pedida neste painel durante a
    // viagem: desenhar esta agora poria na tela a resposta errada.
    if (my !== p.pageSeq) return;
  }
  if (node) p.view.replaceChildren(node);
  else p.view.innerHTML = '';
  p.page = safeId;
  zoomCtl.onPageChange(p);
  // O stream segue a PAGINA: `/events` filtra pelos bits dela, como `/values`.
  startStream(p);
  applyValues(p, p.values);
  applyGroupState(p);
  applyHighlights(p);
  markPageButton(p);
  if (p === cur && notesCtl) notesCtl.onPageChange(safeId);
  varSearch.reapply(p);
  // Depois dos valores: a tinta de auditoria escreve por cima das classes de
  // estado, e um `applyValues` posterior a apagaria.
  if (vbSourceCtl) vbSourceCtl.onPageChange(p);
  if (addressCtl && p === cur) addressCtl.onPageChange();
}

// =============================================================================
// Busca de variaveis no diagrama (header > #var-search-wrap)
// Match case-insensitive por substring contra `varIndex` (chaves UPPER).
// Pinta overlays cyan sobre matches da pagina atual; lista paginas com
// matches em outros lugares no dropdown (clicaveis -> loadPage).
// Enter avanca, Shift+Enter volta, Esc limpa. Tecla "/" foca o input.
// =============================================================================
(function setupVarSearch() {
  const input    = document.getElementById('var-search');
  const countEl  = document.getElementById('var-search-count');
  const btnPrev  = document.getElementById('var-search-prev');
  const btnNext  = document.getElementById('var-search-next');
  const btnClear = document.getElementById('var-search-clear');
  const dropdown = document.getElementById('var-search-dropdown');
  if (!input) return;

  // Cada painel tem a sua busca (`p.search`): procurar num desenho nao pinta
  // nem conta nada no do lado. O campo do cabecalho e' o do painel em foco, e
  // mostra o termo dele -- ver `onFocus`.
  function clearHighlights(p) {
    p.view.querySelectorAll('.search-hit').forEach(n => n.remove());
    p.search.hits = [];
    p.search.at = -1;
  }

  // Pinta/desmarca o dot ciano nos botoes das paginas que tem matches.
  function markPages(p, pageSet) {
    p.strip.querySelectorAll('button').forEach(b => {
      b.classList.toggle('has-search-hit', pageSet.has(b.getAttribute('data-page')));
    });
  }

  function paintHit(blockEl) {
    // Caixa principal do bloco (mesma logica do hl-overlay amarelo)
    const rect = blockEl.querySelector('rect:not(.hl-overlay):not(.search-hit)');
    if (!rect) return null;
    const x = parseFloat(rect.getAttribute('x'));
    const y = parseFloat(rect.getAttribute('y'));
    const w = parseFloat(rect.getAttribute('width'));
    const h = parseFloat(rect.getAttribute('height'));
    if (![x, y, w, h].every(Number.isFinite)) return null;
    const pad = 3;
    const hl = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
    hl.setAttribute('class', 'search-hit');
    hl.setAttribute('x', x - pad);
    hl.setAttribute('y', y - pad);
    hl.setAttribute('width', w + 2 * pad);
    hl.setAttribute('height', h + 2 * pad);
    hl.setAttribute('rx', '2.5');
    // Insere LOGO APOS o rect original: assim a cor tinge o fundo do bloco
    // (rect opaco coberto por overlay semi-transparente) mas o <text> com
    // o nome da variavel, que vem depois do rect no DOM, fica por cima.
    rect.insertAdjacentElement('afterend', hl);
    return hl;
  }

  function matchesQuery(name, q) {
    if (!q) return false;
    return name.toLowerCase().indexOf(q) !== -1;
  }

  // Acha matches na pagina do painel usando os data-attrs do SVG
  // (case-insensitive)
  function findPageHits(p, q) {
    const out = [];
    const svg = p.view.querySelector('svg');
    if (!svg || !q) return out;
    const blocks = svg.querySelectorAll('[data-bit], [data-analog], [data-output-bit], [data-const]');
    blocks.forEach(el => {
      const raw =
        el.getAttribute('data-bit') ||
        el.getAttribute('data-analog') ||
        el.getAttribute('data-output-bit') ||
        el.getAttribute('data-const') || '';
      if (matchesQuery(raw, q)) {
        let kind = 'bit';
        if (el.hasAttribute('data-analog')) kind = 'analog';
        else if (el.hasAttribute('data-output-bit')) kind = 'output';
        else if (el.hasAttribute('data-const')) kind = 'const';
        out.push({ el, name: raw, kind });
      }
    });
    return out;
  }

  // Walk no `varIndex` uma vez so. Retorna:
  //   pages  -> Set de safe_page_ids com qualquer match (inclui a atual)
  //   others -> [{name, page, kind}] pro dropdown (exclui a atual)
  function computeIndexMatches(p, q) {
    const out = { pages: new Set(), others: [] };
    if (!q) return out;
    for (const [name, ent] of Object.entries(p.varIndex)) {
      if (!matchesQuery(name, q)) continue;
      for (const pg of ent.pages) {
        out.pages.add(pg);
        if (pg !== p.page) {
          out.others.push({ name, page: pg, kind: ent.kind });
        }
      }
    }
    out.others.sort((a, b) =>
      a.name.localeCompare(b.name) || a.page.localeCompare(b.page));
    return out;
  }

  // `still`: marca sem rolar. Clicar no outro painel muda o foco, e o desenho
  // que a pessoa acabou de clicar nao pode sair andando debaixo do cursor.
  function focusHit(p, i, still) {
    const n = p.search.hits.length;
    if (!n) return;
    p.view.querySelectorAll('.search-hit.current')
      .forEach(o => o.classList.remove('current'));
    p.search.at = ((i % n) + n) % n;
    const target = p.search.hits[p.search.at];
    const overlay = target.el.querySelector(':scope > .search-hit');
    if (overlay) overlay.classList.add('current');
    // Centraliza no viewport (smooth)
    if (!still) {
      try {
        target.el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
      } catch (e) { /* navegador antigo */ }
    }
    updateCounter();
  }

  function updateCounter() {
    const { query, hits, at, others } = cur.search;
    const n = hits.length;
    const total = n + others;
    if (!query.trim()) {
      countEl.textContent = '-';
      countEl.title = '';
      countEl.classList.remove('has-hits', 'no-hits');
      btnPrev.disabled = btnNext.disabled = true;
      return;
    }
    if (n === 0) {
      countEl.textContent = others > 0 ? `0 +${others}` : '0';
      countEl.title = others > 0
        ? `Nenhum match na página atual; ${others} em outras páginas (setas pulam pra la)`
        : 'Nada encontrado';
      countEl.classList.remove('has-hits');
      countEl.classList.toggle('no-hits', others === 0);
      // Enquanto houver QUALQUER match (mesmo em outra pagina), as setas
      // podem pular pra la -- entao mantemos prev/next habilitados.
      btnPrev.disabled = btnNext.disabled = (total === 0);
      return;
    }
    const pos = at >= 0 ? (at + 1) : 1;
    countEl.textContent = others > 0 ? `${pos}/${n} +${others}` : `${pos}/${n}`;
    countEl.title = others > 0
      ? `${n} na página, ${others} em outras (setas atravessam páginas)`
      : `${n} match(es) na página`;
    countEl.classList.add('has-hits');
    countEl.classList.remove('no-hits');
    // Habilitado se ha mais de 1 match global (entao setas podem avancar
    // pra dentro da pagina OU pular pra outra pagina).
    btnPrev.disabled = btnNext.disabled = (total < 2);
  }

  function renderDropdown(otherHits) {
    if (!otherHits.length) {
      // So mostra dropdown se nao tem nada na pagina atual tambem
      if (!cur.search.hits.length && input.value.trim()) {
        dropdown.innerHTML = '<div class="vs-empty">Nada encontrado</div>';
        dropdown.classList.add('open');
      } else {
        dropdown.classList.remove('open');
        dropdown.innerHTML = '';
      }
      return;
    }
    const parts = [];
    parts.push(`<div class="vs-section">Outras páginas (${otherHits.length})</div>`);
    for (const row of otherHits.slice(0, 50)) {
      const pname = pageNameIn(cur, row.page);
      const tag = row.kind === 'analog' ? 'analog' : 'bit';
      parts.push(
        `<div class="vs-row" data-page="${row.page}" data-name="${row.name}">` +
          `<span class="vs-name">${escapeHtml(row.name)}</span>` +
          `<span class="vs-page">${escapeHtml(pname)}</span>` +
          `<span class="vs-tag tag-${tag}">${tag}</span>` +
        `</div>`
      );
    }
    if (otherHits.length > 50) {
      parts.push(`<div class="vs-empty">+${otherHits.length - 50} mais... refine a busca</div>`);
    }
    dropdown.innerHTML = parts.join('');
    dropdown.classList.add('open');
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function run(p, opts) {
    opts = opts || {};
    const s = p.search;
    const q = s.query.trim().toLowerCase();
    const was = s.at;
    clearHighlights(p);
    if (!q) {
      s.others = 0;
      s.pages = [];
      s.pending = null;
      markPages(p, new Set());
      if (p !== cur) return;
      dropdown.classList.remove('open');
      updateCounter();
      return;
    }
    // Walk no `varIndex` uma vez so (rows pro dropdown + paginas com hits)
    const idx = computeIndexMatches(p, q);
    s.pages = p.pages.map(([, safe]) => safe).filter(safe => idx.pages.has(safe));
    markPages(p, idx.pages);
    // Hits na pagina atual (pinta overlays cyan)
    s.hits = findPageHits(p, q);
    s.hits.forEach(h => paintHit(h.el));
    s.others = idx.others.length;
    // Em reapply (apos troca de pagina disparada por click no dropdown ou
    // navegacao cross-page com setas), nao re-abre o dropdown -- o usuario
    // acabou de escolher onde ir.
    if (p === cur) {
      if (opts.suppressDropdown) dropdown.classList.remove('open');
      else renderDropdown(idx.others);
    }
    // Decide indice inicial: 'last' quando viemos de Shift+Enter cruzando
    // paginas pra tras; 'first' (default) caso contrario.
    let first = 0;
    if (s.pending === 'last') first = s.hits.length - 1;
    else if (opts.still && was >= 0) first = Math.min(was, s.hits.length - 1);
    s.pending = null;
    if (s.hits.length) focusHit(p, first, opts.still);
    else updateCounter();
  }

  // Pula pra uma pagina especifica e marca como deve focar o primeiro ou o
  // ultimo hit apos o re-paint. Usado pela navegacao cross-page.
  function jumpToPage(safe, focus) {
    cur.search.pending = focus;     // 'first' | 'last'
    // loadPage e async (fetch + innerHTML + reapply); `pending` persiste
    // ate run() le-lo no proximo reapply.
    loadPage(cur, safe);
  }

  // Match seguinte (+1) ou anterior (-1) na ordem global: anda dentro da
  // pagina, depois pula pra proxima pagina com matches; faz wrap no fim.
  function step(d) {
    const { hits, at, pages } = cur.search;
    if (hits.length && at + d >= 0 && at + d < hits.length) {
      focusHit(cur, at + d);
      return;
    }
    if (pages.length === 0) return;
    const edge = d > 0 ? 0 : hits.length - 1;
    if (pages.length === 1 && pages[0] === cur.page) {
      focusHit(cur, edge);            // So essa pagina tem matches -- wrap local
      return;
    }
    const i = pages.indexOf(cur.page);
    // Se a pagina atual nao tem matches (i === -1), comeca da ponta.
    const next = i === -1 ? (d > 0 ? 0 : pages.length - 1)
                          : (i + d + pages.length) % pages.length;
    jumpToPage(pages[next], d > 0 ? 'first' : 'last');
  }
  const goNext = () => step(1);
  const goPrev = () => step(-1);

  // O termo e' do painel ja' ao digitar, e a espera e' dele: quem clicar no
  // outro painel dentro dos 80 ms nao leva o termo junto.
  input.addEventListener('input', () => {
    const p = cur;
    p.search.query = input.value;
    clearTimeout(p.search.timer);
    p.search.timer = setTimeout(() => run(p), 80);
  });
  function clearQuery() {
    input.value = '';
    cur.search.query = '';
    clearTimeout(cur.search.timer);
    run(cur);
  }
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      if (e.shiftKey) goPrev(); else goNext();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      goNext();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      goPrev();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      clearQuery();
      input.blur();
    }
  });
  btnNext.addEventListener('click', () => goNext());
  btnPrev.addEventListener('click', () => goPrev());
  btnClear.addEventListener('click', () => {
    clearQuery();
    input.focus();
  });

  // Click em row do dropdown -> troca pagina e re-aplica busca
  dropdown.addEventListener('click', (e) => {
    const row = e.target.closest('.vs-row');
    if (!row) return;
    const safe = row.getAttribute('data-page');
    if (!safe) return;
    loadPage(cur, safe);  // loadPage chama varSearch.reapply() no final
    dropdown.classList.remove('open');
  });

  // Fecha dropdown ao clicar fora
  document.addEventListener('click', (e) => {
    if (!document.getElementById('var-search-wrap').contains(e.target)) {
      dropdown.classList.remove('open');
    }
  });
  input.addEventListener('focus', () => {
    if (input.value.trim()) {
      // re-mostra dropdown se ha resultados off-page
      renderDropdown(computeIndexMatches(cur, input.value.trim().toLowerCase()).others);
    }
  });

  // Atalho global: "/" foca a busca (ignora se ja esta em input/textarea/contenteditable)
  document.addEventListener('keydown', (e) => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t === input) return;
    const tag = (t && t.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || (t && t.isContentEditable)) return;
    e.preventDefault();
    input.focus();
    input.select();
  });

  // API publica pro loadPage()
  varSearch = {
    // Re-roda a busca de `p` na pagina nova; suprime o dropdown porque o
    // usuario acabou de escolher pra onde ir (ou veio de outro caminho).
    reapply(p) {
      if (p.search.query.trim()) run(p, { suppressDropdown: true, still: p !== cur });
    },
    // O foco mudou de painel: o campo passa a mostrar o termo dele, e o desenho
    // nao rola por causa disso.
    onFocus() {
      input.value = cur.search.query;
      // Sem pagina ainda (diagrama abrindo), quem pinta e' o `reapply`.
      if (cur.page) run(cur, { suppressDropdown: true, still: true });
      else updateCounter();
    },
  };
})();

// =============================================================================
// Checkboxes dos <group> -- estado persistido no servidor por DEVID
// =============================================================================
async function loadGroupState(p) {
  const id = p.diagram;
  try {
    const r = await fetch(withD('/group-state', id));
    const d = await r.json();
    if (p.diagram !== id) return;       // o painel ja' mostra outro diagrama
    p.groups = {};
    for (const g of (d.checked || [])) p.groups[String(g)] = true;
    applyGroupState(p);
  } catch (e) {
    console.warn('falha ao carregar group-state:', e);
  }
}

function applyGroupState(p) {
  p.view.querySelectorAll('.group-grp').forEach(g => {
    const id = g.getAttribute('data-group-id');
    g.classList.toggle('checked', !!p.groups[id]);
  });
}

// Os marcadores e os checkboxes sao do RELE, nao do diagrama: com o mesmo rele
// nos dois paineis, o que se marca num tem que aparecer no outro -- os dois
// estao na tela, e um deles mostrando o estado antigo seria mentira.
function refreshTwin(p, load) {
  const q = otherPane(p);
  if (q && q.relay === p.relay) load(q);
}

document.getElementById('viewer').addEventListener('click', async (e) => {
  const cb = e.target.closest('.group-checkbox');
  if (!cb) return;
  const p = paneAt(cb);
  const id = cb.getAttribute('data-group-id');
  if (!p || !id) return;
  const next = !p.groups[id];
  if (next) p.groups[id] = true;
  else delete p.groups[id];
  applyGroupState(p);
  try {
    await fetch(withD('/group-state', p.diagram), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({group_id: id, checked: next})
    });
    refreshTwin(p, loadGroupState);
  } catch (err) {
    console.warn('falha ao salvar group-state:', err);
  }
});


// =============================================================================
// Bloco de notas -- abas Rele / Pagina, autosave por DEVID
// =============================================================================
let notesCtl = null;  // expose para hooks externos (page-switch)

// O ponto amarelo na aba das paginas que tem nota. E' de cada painel, e o
// editor so' conhece as notas do que esta em foco: as do outro vem por aqui.
function setNoted(p, notes) {
  p.noted = new Set(Object.keys(notes).filter(safe => (notes[safe] || '').trim()));
  markNoted(p);
}
function markNoted(p) {
  p.strip.querySelectorAll('button').forEach(b => {
    b.classList.toggle('has-note', p.noted.has(b.getAttribute('data-page')));
  });
}
async function loadNoted(p) {
  const id = p.diagram;
  try {
    const d = await (await fetch(withD('/note', id))).json();
    if (p.diagram === id) setNoted(p, d.pages || {});
  } catch (e) {
    console.warn('falha ao carregar notas:', e);
  }
}

(function setupNotes() {
  const panel    = document.getElementById('notes-panel');
  const editor   = document.getElementById('notes-editor');
  const toolbar  = document.getElementById('notes-toolbar');
  const tabsEl   = document.getElementById('notes-tabs');
  const toggleBt = document.getElementById('notes-toggle');
  const closeBt  = document.getElementById('notes-close');
  const statusEl = document.getElementById('notes-status');
  const pageNameEl = document.getElementById('notes-page-name');
  const OPEN_KEY = 'sel411-notes-open';
  const SCOPE_KEY = 'sel411-notes-scope';

  // Estado em memoria
  // O diagrama a que estas notas pertencem. Guardado aqui, e nao lido de
  // `cur` na hora de salvar: clicar no desenho do outro painel muda o foco
  // ANTES de o editor perder o dele, e a nota pendente iria parar no rele do
  // outro diagrama.
  let owner = null;
  let scope = 'relay';   // 'relay' | 'page'
  let scopePage = null;  // safe page id quando scope==='page'
  let cache = { html_relay: '', pages: {} };
  let saveTimer = null;
  let lastSaved = '';
  let suppressInput = false;

  function setOpen(open) {
    document.body.classList.toggle('notes-open', open);
    panel.setAttribute('aria-hidden', open ? 'false' : 'true');
    toggleBt.setAttribute('aria-expanded', open ? 'true' : 'false');
    try { localStorage.setItem(OPEN_KEY, open ? '1' : '0'); } catch (e) {}
  }
  try { setOpen(localStorage.getItem(OPEN_KEY) === '1'); } catch (e) { setOpen(false); }

  toggleBt.addEventListener('click', () => {
    setOpen(!document.body.classList.contains('notes-open'));
    if (document.body.classList.contains('notes-open')) editor.focus();
  });
  closeBt.addEventListener('click', () => setOpen(false));

  // --- Helpers ---
  function pageDisplayName(safe) {
    return safe ? pageNameIn(cur, safe) : '-';
  }
  function currentContent() {
    if (scope === 'relay') return cache.html_relay || '';
    return (scopePage && cache.pages[scopePage]) || '';
  }
  function tabFor(s) {
    return tabsEl.querySelector(`.notes-tab[data-scope="${s}"]`);
  }
  function updateTabIndicators() {
    tabFor('relay').classList.toggle('has-note', !!(cache.html_relay && cache.html_relay.trim()));
    const pageHas = !!(scopePage && cache.pages[scopePage] && cache.pages[scopePage].trim());
    tabFor('page').classList.toggle('has-note', pageHas);
    updatePageNavIndicators();
  }
  function updatePageNavIndicators() {
    const p = paneOf(owner);
    if (p) setNoted(p, cache.pages);
  }
  function updatePageTabLabel() {
    pageNameEl.textContent = scopePage ? pageDisplayName(scopePage) : '-';
    // Pagina atual definida => habilita a aba; caso contrario, desabilita
    const tab = tabFor('page');
    tab.disabled = !scopePage;
    tab.style.opacity = scopePage ? '1' : '0.5';
  }
  function loadEditorFromScope() {
    suppressInput = true;
    editor.innerHTML = currentContent();
    lastSaved = editor.innerHTML;
    suppressInput = false;
    if (scope === 'page' && !scopePage) {
      statusEl.className = '';
      statusEl.textContent = '(sem página ativa)';
      editor.setAttribute('contenteditable', 'false');
    } else {
      editor.setAttribute('contenteditable', 'true');
      statusEl.className = '';
      statusEl.textContent = lastSaved ? 'salvo' : '-';
    }
  }
  function setActiveTab(s) {
    if (s === 'page' && !scopePage) return;   // não tem como ativar sem página
    if (scope === s) return;
    scope = s;
    tabsEl.querySelectorAll('.notes-tab').forEach(t => {
      const on = t.getAttribute('data-scope') === s;
      t.classList.toggle('active', on);
      t.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    loadEditorFromScope();
    try { localStorage.setItem(SCOPE_KEY, s); } catch (e) {}
  }

  tabsEl.addEventListener('click', (e) => {
    const btn = e.target.closest('.notes-tab');
    if (!btn || btn.disabled) return;
    setActiveTab(btn.getAttribute('data-scope'));
    editor.focus();
  });

  // Toolbar
  toolbar.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-cmd]');
    if (!btn) return;
    e.preventDefault();
    const cmd = btn.getAttribute('data-cmd');
    const arg = btn.getAttribute('data-arg') || null;
    editor.focus();
    try { document.execCommand(cmd, false, arg); }
    catch (err) { console.warn('execCommand falhou:', cmd, err); }
    scheduleSave();
  });

  editor.addEventListener('input', () => { if (!suppressInput) scheduleSave(); });
  editor.addEventListener('blur', () => { if (saveTimer) flushSave(); });

  function scheduleSave() {
    if (saveTimer) clearTimeout(saveTimer);
    statusEl.className = 'saving';
    statusEl.textContent = '...';
    saveTimer = setTimeout(flushSave, 700);
  }
  async function flushSave() {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = null;
    if (scope === 'page' && !scopePage) return;
    const whose = owner;
    const what = [owner, scope, scopePage].join('|');
    const html = editor.innerHTML;
    if (html === lastSaved) {
      statusEl.className = ''; statusEl.textContent = 'salvo'; return;
    }
    // Atualiza cache local antes do POST para indicadores ficarem em sincronia
    if (scope === 'relay') cache.html_relay = html;
    else cache.pages[scopePage] = html;
    updateTabIndicators();
    try {
      const body = scope === 'relay'
        ? {scope: 'relay', html: html}
        : {scope: 'page', page: scopePage, html: html};
      const r = await fetch(withD('/note', owner), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body)
      });
      if (!r.ok) throw new Error('http ' + r.status);
      const p = paneOf(whose);
      if (p) refreshTwin(p, loadNoted);
      // O editor ja' mostra outra nota: esta foi salva, e o "salvo" seria dela.
      if (what !== [owner, scope, scopePage].join('|')) return;
      lastSaved = html;
      statusEl.className = ''; statusEl.textContent = 'salvo';
    } catch (err) {
      statusEl.className = 'error'; statusEl.textContent = 'erro';
      console.warn('falha ao salvar nota:', err);
    }
  }

  async function loadNotes() {
    const id = owner;
    try {
      const r = await fetch(withD('/note', id));
      const d = await r.json();
      if (id !== owner) return;         // o foco mudou durante a viagem
      cache.html_relay = d.html_relay || '';
      cache.pages = d.pages || {};
      // Restaura escopo preferido
      let saved = 'relay';
      try { saved = localStorage.getItem(SCOPE_KEY) || 'relay'; } catch (e) {}
      scope = (saved === 'page' && scopePage) ? 'page' : 'relay';
      tabsEl.querySelectorAll('.notes-tab').forEach(t => {
        const on = t.getAttribute('data-scope') === scope;
        t.classList.toggle('active', on);
        t.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      loadEditorFromScope();
      updateTabIndicators();
    } catch (err) {
      console.warn('falha ao carregar notas:', err);
    }
  }

  // API exposta para hooks externos (page-switch)
  notesCtl = {
    // Trocar de diagrama troca o rele, e portanto as notas inteiras.
    reload(id, safe) {
      if (saveTimer) flushSave();
      owner = id;
      cache.html_relay = ''; cache.pages = {};
      scopePage = safe || null;
      updatePageTabLabel();
      loadNotes();
    },
    onPageChange(safe) {
      const wasPageScope = (scope === 'page');
      // Flush pendente se estivessemos editando uma nota de pagina
      if (saveTimer && wasPageScope) flushSave();
      scopePage = safe || null;
      updatePageTabLabel();
      // Se a aba ativa e Pagina, troca conteudo para a nova pagina
      if (wasPageScope) loadEditorFromScope();
      updateTabIndicators();
    },
  };

  // Define a pagina inicial ANTES de loadNotes() para que o escopo salvo
  // ('page') possa ser restaurado corretamente.
  scopePage = cur.page || null;
  updatePageTabLabel();
})();

// =============================================================================
// SER DO RELE.
//
// O registro de eventos do rele do diagrama em foco, lido pelo servidor do
// arquivo do SER (CSER.TXT ou SER.TXT) por MMS (ver `web/glv/ser.py`) -- numa
// conexao propria, que nao para a leitura do desenho. Cada `POST /ser?after=` traz so' o que veio
// depois do ultimo registro que este painel ja' tem, e o servidor le o
// arquivo ate' achar esse registro, entao nenhum evento fica de fora por mais
// que um defeito escreva entre duas leituras.
//
// "Destacar" leva o MESMO elemento para uma janela nova: o codigo continua
// rodando aqui, entao o painel segue o diagrama em foco nas duas posicoes e
// nao ha' uma segunda copia para manter igual. Fechar a janela o traz de
// volta. O relogio do automatico roda na janela onde o painel esta: uma aba
// em segundo plano tem os timers espacados pelo navegador, e a janela do SER
// e' justamente a que fica na frente.
// =============================================================================
let serCtl = null;

(function setupSer() {
  const panel    = document.getElementById('ser-panel');
  const home     = document.getElementById('notes-panel');   // o painel volta para antes dela
  const toggleBt = document.getElementById('ser-toggle');
  const refreshBt= document.getElementById('ser-refresh');
  const autoCb   = document.getElementById('ser-auto');
  const periodIn = document.getElementById('ser-period');
  const statusEl = document.getElementById('ser-status');
  const whoEl    = document.getElementById('ser-who');
  const rowsEl   = document.getElementById('ser-rows');
  const emptyEl  = document.getElementById('ser-empty');
  const detachBt = document.getElementById('ser-detach');
  const closeBt  = document.getElementById('ser-close');
  const sideBt   = document.getElementById('ser-side');
  const resizeEl = document.getElementById('ser-resize');
  if (!panel) return;

  const OPEN_KEY = 'glv-ser-open', AUTO_KEY = 'glv-ser-auto';
  const PERIOD_KEY = 'glv-ser-period', HEIGHT_KEY = 'glv-ser-height';
  const SIDE_KEY = 'glv-ser-side', WIDTH_KEY = 'glv-ser-width';
  const MIN_PERIOD_S = 5;          // uma leitura vai de ~12 kB (411L) ao arquivo inteiro (2440: 3 a 4 s)
  const MAX_ROWS = 5000;           // o mesmo teto do servidor

  function stored(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
  function store(key, v) { try { localStorage.setItem(key, v); } catch (e) {} }

  let open = stored(OPEN_KEY) === '1';
  let right = stored(SIDE_KEY) !== 'bottom';      // a' direita, salvo se pediu embaixo
  let auto = stored(AUTO_KEY) === '1';
  let period = Math.max(MIN_PERIOD_S, parseInt(stored(PERIOD_KEY), 10) || MIN_PERIOD_S);
  let win = null;                  // a janela destacada, quando ha'
  let diagram = null, ip = '', relay = '';
  let inflight = false;
  let timer = null, timerHost = null;
  // Por IP, e nao por diagrama: dois diagramas do mesmo rele mostram o mesmo
  // SER, e voltar para um rele ja' lido nao baixa tudo de novo.
  const byIp = new Map();

  function entry(key) {
    let e = byIp.get(key);
    if (!e) {
      e = { records: [], lastSeq: 0, fresh: new Set(), read: null, error: '' };
      byIp.set(key, e);
    }
    return e;
  }

  function shown() { return open || !!(win && !win.closed); }

  function setStatus(text, isError) {
    statusEl.textContent = text;
    statusEl.classList.toggle('error', !!isError);
  }

  function seconds(ms) {
    return (ms / 1000).toLocaleString('pt-BR', { maximumFractionDigits: 2 }) + ' s';
  }

  function describe(e) {
    if (e.error) return [e.error, true];
    if (!e.read) return ['', false];
    const r = e.read;
    const parts = ['lido às ' + r.at];
    // Na primeira carga tudo seria "novo": diz so' quantos ha'.
    if (!e.initial) parts.push(r.new === 1 ? '1 novo' : r.new + ' novos');
    parts.push(e.records.length + ' registros');
    parts.push(seconds(r.ms));
    if (r.bad_lines) parts.push(r.bad_lines + ' linha(s) ilegível(is) descartada(s)');
    // Dia e mes sem nada que diga qual e' qual (ajuste DATE_F): sai o texto
    // do rele, e quem le precisa saber que nao e' dd/mm garantido.
    if (r.raw_dates) parts.push('datas na ordem do relé (DATE_F)');
    return [parts.join(' · '), false];
  }

  function cell(tr, text, cls) {
    const td = document.createElement('td');
    td.textContent = text;
    if (cls) td.className = cls;
    tr.appendChild(td);
    return td;
  }

  function render() {
    const e = entry(ip);
    const frag = document.createDocumentFragment();
    for (const r of e.records) {
      const tr = document.createElement('tr');
      if (e.fresh.has(r.seq)) tr.className = 'new';
      // O estado pode sair cortado na coluna estreita: inteiro aqui.
      tr.title = [r.stamp, r.element, r.state].filter(Boolean).join(' · ');
      cell(tr, r.date);
      cell(tr, r.time);
      cell(tr, r.element, 'ser-el');
      cell(tr, r.state);
      frag.appendChild(tr);
      if (r.gap) {
        // A lista vai do mais novo para o mais antigo: o aviso fica logo
        // ABAIXO do mais antigo da leitura que nao emendou na anterior.
        const g = document.createElement('tr');
        g.className = 'gap';
        const td = cell(g, 'Possível lacuna: o relé já não tinha o último registro lido antes ' +
          'deste. Mais eventos do que cabem no SER dele chegaram entre as duas ' +
          'leituras, ou o SER foi apagado. O que houve entre as duas se perdeu no próprio relé.');
        td.colSpan = 4;
        frag.appendChild(g);
      }
    }
    rowsEl.replaceChildren(frag);
    emptyEl.hidden = e.records.length > 0;
    emptyEl.textContent = !diagram ? 'Nenhum diagrama aberto.'
      : !ip ? 'Este diagrama não tem o IP do relé.'
      : inflight ? 'Lendo o SER do relé...'
      : e.error ? 'Não foi possível ler o SER deste relé.'
      : e.read ? 'O SER deste relé está vazio.'
      : 'Nenhum registro lido ainda. Use Atualizar.';
    const [text, isError] = describe(e);
    setStatus(text, isError);
  }

  function merge(e, data) {
    if (data.reset) { e.records = []; e.lastSeq = 0; }
    const first = e.lastSeq === 0;
    e.initial = first;
    const got = data.records || [];
    if (got.length) {
      // Destacados: os que chegaram na ultima leitura que trouxe algo. A
      // primeira carga nao destaca nada -- tudo seria "novo".
      e.fresh = first ? new Set() : new Set(got.map(r => r.seq));
      e.records = got.concat(e.records);
      if (e.records.length > MAX_ROWS) e.records.length = MAX_ROWS;
    }
    e.lastSeq = data.last_seq || e.lastSeq;
    e.read = data.read || null;
    e.error = '';
  }

  async function refresh() {
    clearTimer();
    if (!shown() || !diagram) return;
    if (!ip) { render(); return; }
    if (inflight) return;
    inflight = true;
    refreshBt.disabled = true;
    const key = ip, e = entry(key);
    if (!e.records.length) render();     // "Lendo..." no lugar da tabela vazia
    setStatus('lendo o SER do relé...', false);
    try {
      const r = await fetch(withD('/ser?after=' + e.lastSeq, diagram), { method: 'POST' });
      const data = await r.json().catch(() => ({}));
      if (r.ok) merge(e, data);
      else e.error = data.error || ('erro ' + r.status + ' ao ler o SER');
    } catch (err) {
      e.error = 'sem resposta do servidor do PAC CT';
    } finally {
      inflight = false;
      refreshBt.disabled = false;
      // O foco mudou de rele durante a leitura: a leitura do novo foi recusada
      // pelo `inflight` e e' feita agora.
      if (key === ip) { render(); schedule(); } else refresh();
    }
  }

  function clearTimer() {
    if (timer !== null && timerHost) {
      try { timerHost.clearTimeout(timer); } catch (err) { /* janela ja' fechada */ }
    }
    timer = null; timerHost = null;
  }

  function schedule() {
    clearTimer();
    if (!auto || !shown() || !ip) return;
    timerHost = (win && !win.closed) ? win : window;
    timer = timerHost.setTimeout(refresh, period * 1000);
  }

  // A' direita, abrir, fechar, arrastar e destacar mudam a LARGURA do desenho,
  // e o zoom manual e' relativo a ela (ver `zoomCtl.keepScale`). `ready`
  // porque `zoomCtl` e' criado depois deste bloco.
  let ready = false;
  function reflow(change) {
    if (ready) zoomCtl.keepScale(change); else change();
  }

  function setOpen(next) {
    open = next;
    reflow(() => document.body.classList.toggle('ser-open', open || !!(win && !win.closed)));
    toggleBt.setAttribute('aria-expanded', shown() ? 'true' : 'false');
    store(OPEN_KEY, open ? '1' : '0');
  }

  // --- destacar / encaixar --------------------------------------------------
  function titleFor() { return 'SER' + (relay ? ' — ' + relay : '') + ' · PAC CT'; }

  function detach() {
    // Sem `noopener`: e' por esta referencia que o painel e' movido e
    // continua sendo controlado daqui.
    const w = window.open('', 'glv-ser', 'popup,width=960,height=460');
    if (!w) {
      setStatus('o navegador bloqueou a janela -- permita janelas pop-up para este endereço', true);
      return;
    }
    const doc = w.document;
    doc.head.replaceChildren();
    doc.body.replaceChildren();
    doc.title = titleFor();
    const theme = document.documentElement.getAttribute('data-theme');
    if (theme) doc.documentElement.setAttribute('data-theme', theme);
    doc.documentElement.lang = document.documentElement.lang || 'pt-BR';
    const meta = doc.createElement('meta');
    meta.setAttribute('charset', 'utf-8');
    doc.head.appendChild(meta);
    // As mesmas folhas de estilo desta pagina: o tema (com as fontes, em URL
    // absoluta) e o <style> do GLV, onde estao as regras do painel.
    for (const n of document.head.querySelectorAll('link[rel="stylesheet"], style')) {
      if (n.tagName === 'LINK') {
        const l = doc.createElement('link');
        l.rel = 'stylesheet';
        l.href = n.href;                 // ja' resolvida, absoluta
        doc.head.appendChild(l);
      } else {
        const s = doc.createElement('style');
        s.textContent = n.textContent;
        doc.head.appendChild(s);
      }
    }
    doc.body.className = 'ser-window';
    reflow(() => doc.body.appendChild(panel));   // adota o no' -- os ouvintes vao junto
    win = w;
    detachBt.textContent = 'Encaixar';
    detachBt.title = 'Trazer o SER de volta para a página do diagrama';
    w.addEventListener('pagehide', dock);
    setOpen(true);
    schedule();                          // o relogio passa para a janela nova
    w.focus();
  }

  // Volta o painel para a pagina. Chamado ao fechar a janela (pelo `pagehide`
  // dela ou pela verificacao abaixo) e pelo botao "Encaixar".
  function dock() {
    const w = win;
    if (!w) return;
    win = null;
    clearTimer();
    reflow(() => home.before(panel));
    detachBt.textContent = 'Destacar';
    detachBt.title = 'Abrir o SER numa janela separada';
    try { if (!w.closed) w.close(); } catch (err) {}
    setOpen(open);
    schedule();
  }

  // Rede de seguranca para um `pagehide` que nao chegou.
  setInterval(() => { if (win && win.closed) dock(); }, 1000);
  // Sair desta pagina (F5, "+ Diagrama") leva o controle junto: a janela
  // destacada ficaria com um painel morto.
  window.addEventListener('pagehide', () => {
    if (win && !win.closed) { try { win.close(); } catch (err) {} }
  });

  // --- controles ---------------------------------------------------------------
  toggleBt.addEventListener('click', () => {
    if (win && !win.closed) { win.focus(); return; }
    setOpen(!open);
    if (open) refresh(); else clearTimer();
  });
  closeBt.addEventListener('click', () => {
    open = false;
    if (win) dock(); else setOpen(false);
    clearTimer();
  });
  detachBt.addEventListener('click', () => { if (win) dock(); else detach(); });
  refreshBt.addEventListener('click', () => refresh());

  autoCb.checked = auto;
  autoCb.addEventListener('change', () => {
    auto = autoCb.checked;
    store(AUTO_KEY, auto ? '1' : '0');
    if (auto) refresh(); else clearTimer();
  });

  periodIn.value = String(period);
  periodIn.addEventListener('change', () => {
    const v = parseInt(periodIn.value, 10);
    period = Math.max(MIN_PERIOD_S, Number.isFinite(v) ? v : MIN_PERIOD_S);
    periodIn.value = String(period);
    store(PERIOD_KEY, String(period));
    schedule();
  });

  // Onde fica encaixado: a' direita do desenho ou embaixo dele.
  function applySide() {
    reflow(() => document.body.classList.toggle('ser-right', right));
    sideBt.textContent = right ? 'Embaixo' : 'À direita';
    sideBt.title = right ? 'Pôr o SER embaixo do desenho' : 'Pôr o SER à direita do desenho';
    resizeEl.title = right ? 'Arraste para mudar a largura' : 'Arraste para mudar a altura';
  }
  sideBt.addEventListener('click', () => {
    right = !right;
    store(SIDE_KEY, right ? 'right' : 'bottom');
    applySide();
  });

  // Tamanho do painel encaixado: arrastar a borda que encosta no desenho. Um
  // valor guardado para cada posicao.
  const savedH = parseInt(stored(HEIGHT_KEY), 10);
  if (savedH > 0) panel.style.setProperty('--ser-h', savedH + 'px');
  const savedW = parseInt(stored(WIDTH_KEY), 10);
  if (savedW > 0) panel.style.setProperty('--ser-w', savedW + 'px');
  resizeEl.addEventListener('mousedown', (ev) => {
    ev.preventDefault();
    // Na tela estreita tudo e' empilhado e a posicao a' direita nao vale: quem
    // diz qual borda e' esta e' o cursor que o CSS deu a ela.
    const wide = getComputedStyle(resizeEl).cursor === 'ew-resize';
    const box = panel.getBoundingClientRect();
    function move(e2) {
      // Os mesmos tetos do CSS (`max-width: 50vw`, `max-height: 60vh`).
      const px = wide
        ? Math.min(window.innerWidth * 0.5, Math.max(300, box.width + (ev.clientX - e2.clientX)))
        : Math.min(window.innerHeight * 0.6, Math.max(100, box.height + (ev.clientY - e2.clientY)));
      reflow(() => panel.style.setProperty(wide ? '--ser-w' : '--ser-h', Math.round(px) + 'px'));
    }
    function up() {
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', up);
      const now = panel.getBoundingClientRect();
      store(wide ? WIDTH_KEY : HEIGHT_KEY, String(Math.round(wide ? now.width : now.height)));
    }
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', up);
  });

  applySide();
  setOpen(open);
  render();
  ready = true;

  serCtl = {
    // O diagrama em foco mudou. Mesmo rele (mesmo IP): nada a fazer.
    follow(id, relayName) {
      const tab = tabFromId(id);
      const nextIp = (tab && tab.ip) || '';
      diagram = id || null;
      relay = relayName || (tab && tab.relay) || '';
      whoEl.textContent = relay ? relay + (nextIp ? ' · ' + nextIp : '') : nextIp;
      whoEl.title = whoEl.textContent;         // sai cortado na coluna estreita
      if (win && !win.closed) win.document.title = titleFor();
      if (nextIp === ip && byIp.has(ip)) return;
      ip = nextIp;
      render();
      if (shown()) refresh();
    },
  };
})();

// =============================================================================
// Ferramentas: Mouse (select) / Highlighter
// =============================================================================
let currentTool = 'select';

(function setupTools() {
  const btnSel = document.getElementById('tool-select');
  const btnHl  = document.getElementById('tool-highlight');
  const TOOL_KEY = 'sel411-current-tool';

  function applyTool(name) {
    currentTool = name;
    btnSel.classList.toggle('active', name === 'select');
    btnHl .classList.toggle('active', name === 'highlight');
    btnSel.setAttribute('aria-checked', name === 'select' ? 'true' : 'false');
    btnHl .setAttribute('aria-checked', name === 'highlight' ? 'true' : 'false');
    document.body.classList.toggle('tool-highlight', name === 'highlight');
    try { localStorage.setItem(TOOL_KEY, name); } catch (e) {}
  }
  try {
    const saved = localStorage.getItem(TOOL_KEY);
    applyTool(saved === 'highlight' ? 'highlight' : 'select');
  } catch (e) { applyTool('select'); }

  btnSel.addEventListener('click', () => applyTool('select'));
  btnHl .addEventListener('click', () => applyTool('highlight'));
})();

// =============================================================================
// Zoom / pan do diagrama
// O SVG e renderizado com viewBox + preserveAspectRatio, entao basta escalar a
// largura: zoom 1 = a largura util do painel, >1 estoura e o proprio painel
// (overflow:auto) vira a area de scroll. Como toda a matematica de coordenadas
// usa getScreenCTM(), marcador/rubber-band continuam corretos em qualquer zoom.
//
// Modos (por painel):
//   'page'   (padrao) -- pagina inteira ocupando o maximo possivel da tela
//   'width'           -- ajustado a largura (pode passar da altura -> scroll)
//   'manual'          -- usuario mexeu no +/-/roda; zoom fixo ate pedir ajuste
// Nos modos de ajuste o zoom e recalculado a cada troca de pagina e a cada
// mudanca de tamanho do painel (janela, painel lateral, quebra do header).
//
// Cada painel tem os seus botoes, o seu modo e o seu fator: ampliar um nao mexe
// no outro. O mesmo vale para a rolagem. As teclas agem no painel em foco.
// =============================================================================
const zoomCtl = (function setupZoom() {
  const ZOOM_MIN = 0.15, ZOOM_MAX = 8, STEP = 1.25;
  const PAD = 24;          // padding do painel (12px de cada lado)
  const SAFETY = 0.995;    // folga pra barra de rolagem não reaparecer
  const ZOOM_KEY = 'sel411-gle-zoom';
  const MODE_KEY = 'sel411-gle-zoom-mode';

  const buttons = new Map(panes.map(p => {
    const q = (act) => p.zoomBox.querySelector(`[data-act="${act}"]`);
    return [p, {out: q('out'), level: q('level'), in: q('in'), width: q('width'), page: q('page')}];
  }));

  function render(p) {
    const b = buttons.get(p);
    b.level.textContent = Math.round(p.zoom * 100) + '%';
    b.in.disabled  = p.zoom >= ZOOM_MAX - 1e-6;
    b.out.disabled = p.zoom <= ZOOM_MIN + 1e-6;
    b.width.classList.toggle('active', p.mode === 'width');
    b.page.classList.toggle('active', p.mode === 'page');
    // Dois paineis, dois zooms: quem os guarda e' o par (ver `saveSplit`).
    if (isSplit()) { saveSplit(); return; }
    try {
      localStorage.setItem(ZOOM_KEY, String(p.zoom));
      localStorage.setItem(MODE_KEY, p.mode);
    } catch (e) {}
  }

  function put(p, z) {
    p.zoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));
    p.view.style.setProperty('--gle-zoom', String(p.zoom));
  }

  function viewBoxOf(p) {
    const svg = p.view.querySelector('svg');
    const vb = svg ? (svg.getAttribute('viewBox') || '').split(/[\s,]+/).map(Number) : [];
    return (vb.length === 4 && vb[2] && vb[3]) ? {w: vb[2], h: vb[3]} : null;
  }

  // A largura que o desenho tem para ocupar. Com a pagina inteira a' vista nao
  // ha' barra de rolagem, entao conta a caixa inteira: medir com `clientWidth`
  // enquanto a barra do desenho ANTERIOR ainda esta ali da' um ajuste que so'
  // cabe com a barra -- e ela fica para sempre, sem nada para rolar.
  function roomW(p) {
    return (p.mode === 'page' ? p.view.offsetWidth : p.view.clientWidth) - PAD;
  }

  // Pixels de tela por unidade do desenho, e o fator que da' essa escala. So'
  // `keepScale` precisa dela: o fator e' relativo a' largura do painel.
  function unitAt1(p) {
    const vb = viewBoxOf(p);
    const w = roomW(p);
    return vb && w > 0 ? w / vb.w : null;
  }
  function scaleOf(p) {
    const u = unitAt1(p);
    return u === null ? null : p.zoom * u;
  }
  function zoomAtScale(p, scale) {
    const u = unitAt1(p);
    return u === null || scale === null ? p.zoom : scale / u;
  }

  // Muda o zoom de UM painel mantendo um ponto no lugar.
  // anchor = {clientX, clientY} -- ponto da tela que deve continuar sob o
  // cursor; sem ele, o centro do painel.
  function zoomAround(p, z, anchor) {
    const view = p.view;
    const prev = p.zoom;
    const rect = view.getBoundingClientRect();
    const ax = anchor ? anchor.clientX - rect.left : view.clientWidth / 2;
    const ay = anchor ? anchor.clientY - rect.top  : view.clientHeight / 2;
    // posicao do ponto no conteudo, normalizada pelo zoom anterior
    const cx = (view.scrollLeft + ax) / prev;
    const cy = (view.scrollTop  + ay) / prev;
    put(p, z);
    if (Math.abs(p.zoom - prev) < 1e-9) return;
    view.scrollLeft = cx * p.zoom - ax;
    view.scrollTop  = cy * p.zoom - ay;
  }

  function manualZoom(p, z, anchor) {
    p.mode = 'manual';
    zoomAround(p, z, anchor);
    render(p);
  }

  // Zoom que faz a pagina inteira caber. Usa a proporcao do viewBox (e nao a
  // altura medida) pra nao depender do zoom atual nem da barra de rolagem.
  function pageZoom(p) {
    const vb = viewBoxOf(p);
    if (!vb) return null;
    const aspect = vb.h / vb.w;                       // altura/largura do desenho
    const availW = roomW(p);
    const availH = p.view.offsetHeight - PAD;
    if (availW <= 0 || availH <= 0) return null;
    // largura(z) = availW*z  ->  altura(z) = availW*z*aspect <= availH
    return Math.min(1, (availH / (availW * aspect)) * SAFETY);
  }
  function fitZoom(p) {
    if (p.mode !== 'width') return pageZoom(p);
    return unitAt1(p) === null ? null : 1;          // sem desenho, nada a ajustar
  }

  // Reaplica o modo de `p`. Em 'manual' nao ha' o que ajustar.
  function refit(p) {
    const z = p.mode === 'manual' ? null : fitZoom(p);
    if (z !== null) {
      const prev = p.zoom;
      put(p, z);
      if (Math.abs(p.zoom - prev) > 1e-9) { p.view.scrollTop = 0; p.view.scrollLeft = 0; }
    }
    render(p);
  }

  function setMode(p, mode) { p.mode = mode; refit(p); }

  for (const [p, b] of buttons) {
    b.in   .addEventListener('click', () => manualZoom(p, p.zoom * STEP));
    b.out  .addEventListener('click', () => manualZoom(p, p.zoom / STEP));
    b.level.addEventListener('click', () => setMode(p, 'page'));
    b.width.addEventListener('click', () => setMode(p, 'width'));
    b.page .addEventListener('click', () => setMode(p, 'page'));
  }

  // Atalhos: + / - / 0 (pagina inteira) / 9 (largura)
  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    const tag = (t && t.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || (t && t.isContentEditable)) return;
    if (e.key === '+' || e.key === '=') { e.preventDefault(); manualZoom(cur, cur.zoom * STEP); }
    else if (e.key === '-' || e.key === '_') { e.preventDefault(); manualZoom(cur, cur.zoom / STEP); }
    else if (e.key === '0') { e.preventDefault(); setMode(cur, 'page'); }
    else if (e.key === '9') { e.preventDefault(); setMode(cur, 'width'); }
  });

  // Reajusta quando um painel muda de tamanho (janela, painel lateral oculto,
  // header quebrando linha, divisoria). Debounce por rAF, e so' reajusta o
  // painel que mudou.
  function refitAll() { shown.forEach(refit); }
  let rafId = null;
  const onResize = () => {
    if (rafId) return;
    rafId = requestAnimationFrame(() => {
      rafId = null;
      for (const p of shown) {
        const w = p.view.clientWidth, h = p.view.clientHeight;
        if (Math.abs(w - (p.lastW || 0)) < 2 && Math.abs(h - (p.lastH || 0)) < 2) continue;
        p.lastW = w; p.lastH = h;
        refit(p);
      }
    });
  };
  const sizes = window.ResizeObserver ? new ResizeObserver(onResize) : null;
  window.addEventListener('resize', onResize);

  // --- Pan: arrastar com o botao do meio (qualquer ferramenta) ou com o
  // esquerdo na ferramenta Mouse. So entra em modo pan depois de mover alguns
  // px, pra nao roubar cliques (ex.: checkbox de grupo).
  const PAN_THRESHOLD_PX = 4;
  let pan = null;

  for (const p of panes) {
    const view = p.view;
    if (sizes) sizes.observe(view);

    // Ctrl/Cmd + roda = zoom ancorado no cursor
    view.addEventListener('wheel', (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      manualZoom(p, p.zoom * Math.exp(-e.deltaY * 0.0015), {clientX: e.clientX, clientY: e.clientY});
    }, {passive: false});

    view.addEventListener('mousedown', (e) => {
      const middle = e.button === 1;
      const leftSelect = e.button === 0 && currentTool === 'select' &&
                         !e.target.closest('.group-checkbox');
      if (!middle && !leftSelect) return;
      const scrollable = view.scrollWidth  > view.clientWidth + 1 ||
                         view.scrollHeight > view.clientHeight + 1;
      if (!scrollable) return;
      if (middle) e.preventDefault();
      pan = {
        view,
        x: e.clientX, y: e.clientY,
        left: view.scrollLeft, top: view.scrollTop,
        active: false,
      };
    });
  }

  document.addEventListener('mousemove', (e) => {
    if (!pan) return;
    const dx = e.clientX - pan.x, dy = e.clientY - pan.y;
    if (!pan.active) {
      if (Math.hypot(dx, dy) < PAN_THRESHOLD_PX) return;
      pan.active = true;
      document.body.classList.add('panning');
    }
    e.preventDefault();
    pan.view.scrollLeft = pan.left - dx;
    pan.view.scrollTop  = pan.top  - dy;
  });

  function endPan() {
    if (!pan) return;
    pan = null;
    document.body.classList.remove('panning');
  }
  document.addEventListener('mouseup', endPan);
  document.addEventListener('mouseleave', endPan);

  // Estado inicial: modo salvo (padrao 'page' -- diagrama ja preenchendo a tela)
  try {
    const savedMode = localStorage.getItem(MODE_KEY);
    const saved = parseFloat(localStorage.getItem(ZOOM_KEY));
    for (const p of panes) {
      if (savedMode === 'width' || savedMode === 'manual') p.mode = savedMode;
      if (p.mode === 'manual' && isFinite(saved) && saved > 0) put(p, saved);
    }
  } catch (e) {}
  panes.forEach(render);
  // O layout so esta final depois do primeiro frame (fontes, header quebrando,
  // barra de rolagem do painel) -- reajusta uma vez.
  requestAnimationFrame(refitAll);
  window.addEventListener('load', refitAll);

  return {
    onPageChange: refit,
    // O zoom guardado de um painel: {mode, zoom}.
    restore(p, saved) {
      if (!saved || !['page', 'width', 'manual'].includes(saved.mode)) return;
      p.mode = saved.mode;
      if (p.mode === 'manual' && saved.zoom > 0) put(p, saved.zoom);
    },
    // `change` mexe na LARGURA dos paineis (a divisoria, abrir ou fechar um
    // deles). O fator e' relativo a' largura, entao sem isto um desenho com zoom
    // manual dobraria de tamanho quando o painel ao lado fechasse.
    keepScale(change) {
      const before = shown.map(p => [p, p.mode === 'manual' ? scaleOf(p) : null]);
      change();
      for (const [p, scale] of before) {
        if (scale === null || !shown.includes(p)) continue;
        put(p, zoomAtScale(p, scale));
        // O fator novo pode criar ou tirar a barra de rolagem, e ela muda a
        // largura de que a escala depende: a segunda conta ja' a ve.
        put(p, zoomAtScale(p, scale));
      }
      shown.forEach(render);
    },
  };
})();

function connectionId(poly) {
  return 'c-' + (poly.getAttribute('data-src') || '?') +
         '-'  + (poly.getAttribute('data-src-port') || '0') +
         '-'  + (poly.getAttribute('data-dst') || '?') +
         '-'  + (poly.getAttribute('data-dst-port') || '0');
}

function findHighlightableTarget(eventTarget) {
  // Sobe pelo DOM ate achar um alvo "highlightavel". Ignora cliques em
  // checkboxes de <group>.
  if (eventTarget.closest('.group-checkbox')) return null;
  const block = eventTarget.closest('.symbol-grp, .gate-grp');
  if (block) return {kind: 'block', el: block, id: block.id};
  const poly = eventTarget.closest('polyline.connection');
  if (poly) return {kind: 'line', el: poly, id: connectionId(poly)};
  return null;
}

function applyBlockHighlight(blockEl) {
  if (blockEl.querySelector(':scope > .hl-overlay')) return;
  const rect = blockEl.querySelector('rect:not(.hl-overlay)');
  if (!rect) return;
  const x = parseFloat(rect.getAttribute('x'));
  const y = parseFloat(rect.getAttribute('y'));
  const w = parseFloat(rect.getAttribute('width'));
  const h = parseFloat(rect.getAttribute('height'));
  const pad = 2.5;
  const hl = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
  hl.setAttribute('class', 'hl-overlay');
  hl.setAttribute('x', x - pad);
  hl.setAttribute('y', y - pad);
  hl.setAttribute('width', w + 2 * pad);
  hl.setAttribute('height', h + 2 * pad);
  hl.setAttribute('rx', '2.5');
  blockEl.insertBefore(hl, blockEl.firstChild);
  blockEl.classList.add('highlighted');
}

function removeBlockHighlight(blockEl) {
  const overlay = blockEl.querySelector(':scope > .hl-overlay');
  if (overlay) overlay.remove();
  blockEl.classList.remove('highlighted');
}

function applyLineHighlight(poly) {
  if (poly.parentNode.querySelector(
        `polyline.hl-line-overlay[data-for="${CSS.escape(connectionId(poly))}"]`)) return;
  const overlay = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
  overlay.setAttribute('class', 'hl-line-overlay');
  overlay.setAttribute('data-for', connectionId(poly));
  overlay.setAttribute('points', poly.getAttribute('points') || '');
  poly.parentNode.insertBefore(overlay, poly);
  poly.classList.add('highlighted');
}

function removeLineHighlight(poly) {
  const id = connectionId(poly);
  const overlay = poly.parentNode.querySelector(
    `polyline.hl-line-overlay[data-for="${CSS.escape(id)}"]`);
  if (overlay) overlay.remove();
  poly.classList.remove('highlighted');
}

function applyHighlights(p) {
  const ids = p.highlights[p.page];
  if (!ids) return;
  const svg = p.view.querySelector('svg');
  if (!svg) return;
  ids.forEach(itemId => {
    if (itemId.startsWith('c-')) {
      svg.querySelectorAll('polyline.connection').forEach(line => {
        if (connectionId(line) === itemId) applyLineHighlight(line);
      });
    } else {
      const blk = svg.querySelector(`.symbol-grp#${CSS.escape(itemId)}, .gate-grp#${CSS.escape(itemId)}`);
      if (blk) applyBlockHighlight(blk);
    }
  });
}

async function loadHighlights(p) {
  const id = p.diagram;
  try {
    const r = await fetch(withD('/highlights', id));
    const d = await r.json();
    if (p.diagram !== id) return;       // o painel ja' mostra outro diagrama
    // Zera antes: os marcadores sao do rele do diagrama, nao do navegador.
    p.highlights = {};
    for (const [pg, items] of Object.entries(d.pages || {})) {
      p.highlights[pg] = new Set(Object.keys(items || {}));
    }
    // E tira os que estao desenhados: `applyHighlights` so' adiciona, e um
    // marcador apagado no painel ao lado (mesmo rele) ficaria neste.
    p.view.querySelectorAll('.symbol-grp.highlighted, .gate-grp.highlighted')
      .forEach(removeBlockHighlight);
    p.view.querySelectorAll('polyline.connection.highlighted')
      .forEach(removeLineHighlight);
    applyHighlights(p);
  } catch (e) {
    console.warn('falha ao carregar highlights:', e);
  }
}

async function postHighlight(p, itemId, highlighted) {
  try {
    await fetch(withD('/highlights', p.diagram), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({page: p.page, item_id: itemId, highlighted: highlighted})
    });
  } catch (e) {
    console.warn('falha ao salvar highlight:', e);
  }
}

// --- Utilitarios de coordenadas / geometria em SVG ---
function svgPointFromEvent(svg, e) {
  const pt = svg.createSVGPoint();
  pt.x = e.clientX; pt.y = e.clientY;
  const ctm = svg.getScreenCTM();
  if (!ctm) return {x: 0, y: 0};
  const p = pt.matrixTransform(ctm.inverse());
  return {x: p.x, y: p.y};
}
function parsePolylinePoints(poly) {
  return (poly.getAttribute('points') || '').trim().split(/\s+/).map(s => {
    const [x, y] = s.split(',').map(parseFloat);
    return {x, y};
  }).filter(p => !isNaN(p.x) && !isNaN(p.y));
}
function distPointSegment(px, py, x1, y1, x2, y2) {
  const dx = x2 - x1, dy = y2 - y1;
  const len2 = dx*dx + dy*dy;
  if (len2 === 0) return Math.hypot(px - x1, py - y1);
  let t = ((px - x1) * dx + (py - y1) * dy) / len2;
  t = Math.max(0, Math.min(1, t));
  return Math.hypot(px - (x1 + t*dx), py - (y1 + t*dy));
}
function findNearestLine(svg, x, y, maxDist) {
  let best = null, bestD = maxDist;
  svg.querySelectorAll('polyline.connection').forEach(p => {
    const pts = parsePolylinePoints(p);
    for (let i = 1; i < pts.length; i++) {
      const d = distPointSegment(x, y, pts[i-1].x, pts[i-1].y, pts[i].x, pts[i].y);
      if (d < bestD) { bestD = d; best = p; }
    }
  });
  return best;
}
function rectIntersectsBlock(rx0, ry0, rx1, ry1, blockEl) {
  const rect = blockEl.querySelector('rect:not(.hl-overlay)');
  if (!rect) return false;
  const x = parseFloat(rect.getAttribute('x'));
  const y = parseFloat(rect.getAttribute('y'));
  const w = parseFloat(rect.getAttribute('width'));
  const h = parseFloat(rect.getAttribute('height'));
  return !(x > rx1 || x + w < rx0 || y > ry1 || y + h < ry0);
}
function segmentInRect(x1, y1, x2, y2, rx0, ry0, rx1, ry1) {
  // Endpoint dentro do rect
  if (x1 >= rx0 && x1 <= rx1 && y1 >= ry0 && y1 <= ry1) return true;
  if (x2 >= rx0 && x2 <= rx1 && y2 >= ry0 && y2 <= ry1) return true;
  // Segmentos ortogonais (caso comum em GLE)
  if (x1 === x2) {
    return x1 >= rx0 && x1 <= rx1 &&
           Math.min(y1, y2) <= ry1 && Math.max(y1, y2) >= ry0;
  }
  if (y1 === y2) {
    return y1 >= ry0 && y1 <= ry1 &&
           Math.min(x1, x2) <= rx1 && Math.max(x1, x2) >= rx0;
  }
  return false;
}
function rectIntersectsPolyline(rx0, ry0, rx1, ry1, poly) {
  const pts = parsePolylinePoints(poly);
  for (let i = 1; i < pts.length; i++) {
    if (segmentInRect(pts[i-1].x, pts[i-1].y, pts[i].x, pts[i].y,
                      rx0, ry0, rx1, ry1)) return true;
  }
  return false;
}

// --- Toggle wrapper (single item) ---
// Um retangulo de selecao marca dezenas de itens de uma vez, entao o painel do
// mesmo rele e' atualizado uma vez so', quando todos estiverem salvos.
async function toggleHighlight(p, target) {
  const set = p.highlights[p.page] || (p.highlights[p.page] = new Set());
  const isOn = set.has(target.id);
  if (isOn) {
    set.delete(target.id);
    if (target.kind === 'block') removeBlockHighlight(target.el);
    else removeLineHighlight(target.el);
  } else {
    set.add(target.id);
    if (target.kind === 'block') applyBlockHighlight(target.el);
    else applyLineHighlight(target.el);
  }
  await postHighlight(p, target.id, !isOn);
  refreshTwin(p, loadHighlights);
}
function highlightOn(p, target) {
  const set = p.highlights[p.page] || (p.highlights[p.page] = new Set());
  if (set.has(target.id)) return null;
  set.add(target.id);
  if (target.kind === 'block') applyBlockHighlight(target.el);
  else applyLineHighlight(target.el);
  return postHighlight(p, target.id, true);
}

// --- State machine: mousedown -> [drag] -> mouseup ---
(function setupHighlightInteraction() {
  const viewer = document.getElementById('viewer');
  const DRAG_THRESHOLD_PX = 4;   // px de tela
  const LINE_MARGIN_SVG = 5;     // unidades SVG -- área de clique generosa
  let dragging = null;           // null | {pane, svg, startScreen, startSvg, rubber}

  viewer.addEventListener('mousedown', (e) => {
    if (currentTool !== 'highlight') return;
    if (e.button !== 0) return;
    // So' o desenho: o cabecalho do painel e a divisoria tambem sao `#viewer`.
    const pane = paneAt(e.target);
    if (!pane || !pane.view.contains(e.target)) return;
    const svg = pane.view.querySelector('svg');
    if (!svg) return;
    e.preventDefault();
    dragging = {
      pane, svg,
      startScreen: {x: e.clientX, y: e.clientY},
      startSvg: svgPointFromEvent(svg, e),
      rubber: null,
      moved: false,
      directTarget: findHighlightableTarget(e.target),
    };
  });

  document.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    const d = Math.hypot(e.clientX - dragging.startScreen.x,
                         e.clientY - dragging.startScreen.y);
    if (!dragging.moved && d < DRAG_THRESHOLD_PX) return;
    dragging.moved = true;
    // Cria rubber-band se ainda nao existe
    if (!dragging.rubber) {
      const r = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      r.setAttribute('class', 'rubber-band');
      dragging.svg.appendChild(r);
      dragging.rubber = r;
    }
    const p = svgPointFromEvent(dragging.svg, e);
    const x0 = Math.min(dragging.startSvg.x, p.x);
    const y0 = Math.min(dragging.startSvg.y, p.y);
    const w  = Math.abs(p.x - dragging.startSvg.x);
    const h  = Math.abs(p.y - dragging.startSvg.y);
    dragging.rubber.setAttribute('x', x0);
    dragging.rubber.setAttribute('y', y0);
    dragging.rubber.setAttribute('width', w);
    dragging.rubber.setAttribute('height', h);
  });

  document.addEventListener('mouseup', (e) => {
    if (!dragging) return;
    const drag = dragging;
    dragging = null;
    if (drag.rubber) drag.rubber.remove();

    if (!drag.moved) {
      // Single click
      if (drag.directTarget) {
        toggleHighlight(drag.pane, drag.directTarget);
        return;
      }
      // Click "vazio" -- procura linha proxima dentro da margem
      const near = findNearestLine(drag.svg, drag.startSvg.x, drag.startSvg.y,
                                   LINE_MARGIN_SVG);
      if (near) {
        toggleHighlight(drag.pane, {kind: 'line', el: near, id: connectionId(near)});
      }
      return;
    }

    // Drag-select: marca tudo que intersecta o rect (apenas adiciona, nao toggla)
    const endSvg = svgPointFromEvent(drag.svg, e);
    const rx0 = Math.min(drag.startSvg.x, endSvg.x);
    const ry0 = Math.min(drag.startSvg.y, endSvg.y);
    const rx1 = Math.max(drag.startSvg.x, endSvg.x);
    const ry1 = Math.max(drag.startSvg.y, endSvg.y);
    const saves = [];
    drag.svg.querySelectorAll('.symbol-grp, .gate-grp').forEach(blk => {
      if (rectIntersectsBlock(rx0, ry0, rx1, ry1, blk)) {
        saves.push(highlightOn(drag.pane, {kind: 'block', el: blk, id: blk.id}));
      }
    });
    drag.svg.querySelectorAll('polyline.connection').forEach(poly => {
      if (rectIntersectsPolyline(rx0, ry0, rx1, ry1, poly)) {
        saves.push(highlightOn(drag.pane, {kind: 'line', el: poly, id: connectionId(poly)}));
      }
    });
    Promise.all(saves).then(() => refreshTwin(drag.pane, loadHighlights));
  });

  // Esc cancela drag em andamento
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && dragging) {
      if (dragging.rubber) dragging.rubber.remove();
      dragging = null;
    }
  });
})();


// =============================================================================
// Avaliacao da logica para propagar sinais atraves dos gates
// =============================================================================
// Avalia a arvore de um conector. O servidor manda ESTRUTURA
// (`pacct/web/glv/connectors.py`); a semantica mora aqui, uma vez so -- uma
// segunda implementacao de NOT/RTRIG/AND em Python divergiria desta, e a
// lista de gotchas deste projeto e' em boa parte isso acontecendo.
//
// `undefined` = indeterminado, e propaga: um E com uma entrada que ninguem
// leu nao e' 0, e' desconhecido. Mesma regra do `allKnown` do avaliador dos
// blocos desenhados.
// Pinta a equacao de um conector: cada VARIAVEL ganha a cor do estado dela,
// os operadores ficam neutros. A equacao vem em notacao SELOGIC do servidor
// (`*` E, `+` OU, `!` NAO, `↑`/`↓` borda) -- medido, nenhum bloco aritmetico
// aparece dentro de equacao de conector em todo o corpus, entao `*` e `+` nao
// sao ambiguos aqui.
//
// Escapa antes de colorir: os labels reais sao texto livre ("TC - LOP",
// "RX 50BF C/ BARRAS UNIDAS"), e a equacao carrega nomes de bit vindos do
// arquivo.
function renderConnectorEquation(equation, bits, digitals) {
  const esc = String(equation || '').replace(/[&<>]/g, ch => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;'}[ch]));
  // Colore so' o que a propria rede declarou como bit. Casar por formato de
  // identificador seria errado nos dois sentidos: nomes SEL comecam com
  // digito (`52A`, `89CL01`, `3PO`), e uma constante do desenho (o preset `6`
  // de um contador) nao e' bit nenhum e nao pode sair pintada de
  // indeterminado.
  const known = new Set((bits || []).map(b => b.toUpperCase()));
  return esc.replace(/[A-Za-z0-9_]+/g, name => {
    if (!known.has(name.toUpperCase())) return name;
    const v = digitals[name.toUpperCase()];
    const cls = (v === 1) ? 'bit-1' : (v === 0) ? 'bit-0' : 'bit-unknown';
    return `<span class="conn-var ${cls}">${name}</span>`;
  });
}

// A secao Conectores da legenda: so' os da PAGINA ABERTA (a legenda e'
// contexto da pagina, e um label chega a 10 pontas). Fica escondida quando a
// pagina nao tem nenhum -- 107 dos 418 GLE do corpus usam conector, entao a
// maioria das telas nao deve ganhar uma secao vazia.
function renderConnectorsPanel(nets, netValue, digitals, currentPage) {
  const section = document.getElementById('connectors-section');
  const list = document.getElementById('connectors-list');
  if (!section || !list) return;
  const labels = Object.keys(nets || {}).sort();
  section.hidden = labels.length === 0;
  if (!labels.length) { list.innerHTML = ''; return; }
  list.innerHTML = labels.map(label => {
    const net = nets[label];
    const v = netValue[label];
    const cls = (v === 1) ? 'bit-1' : (v === 0) ? 'bit-0' : 'bit-unknown';
    const safeLabel = label.replace(/[&<>]/g, ch => (
      {'&': '&amp;', '<': '&lt;', '>': '&gt;'}[ch]));
    // De onde vem o sinal, quando NAO e' desta pagina. E' a informacao que
    // faltava pra entender um conector que a pagina so' deriva: sem ela a
    // equacao aparece sem nada que diga onde ela e' desenhada.
    const where = (net.driver_page && net.driver_page !== currentPage)
      ? `<span class="conn-where">acionado em ${net.driver_page.replace(/_/g, ' ')}</span>`
      : '';
    return `<div class="conn-item">
      <div class="conn-head">
        <span class="legend-swatch conn-var ${cls}"></span>
        <span class="conn-name">${safeLabel}</span>${where}
      </div>
      <div class="conn-eq">${renderConnectorEquation(net.equation, net.bits, digitals)}</div>
    </div>`;
  }).join('');
}

function evalConnectorTree(node, digitals) {
  if (!node || !node.op) return undefined;
  switch (node.op) {
    case 'BIT': {
      const v = digitals[(node.name || '').toUpperCase()];
      return (v === 0 || v === 1) ? v : undefined;
    }
    case 'CONST': return node.value;
    case 'CUT':   return undefined;   // ramo cortado: nunca inventa valor
  }
  const args = (node.args || []).map(a => evalConnectorTree(a, digitals));
  if (args.some(v => v === undefined)) return undefined;
  switch (node.op) {
    case 'NOT':   return 1 - args[0];
    // Sem historico entre voltas do polling nao da' pra avaliar borda. E' o
    // que o avaliador dos blocos desenhados ja faz com RTRIG.
    case 'RTRIG':
    case 'FTRIG': return args[0];
    case 'AND':   return args.every(v => v === 1) ? 1 : 0;
    case 'OR':    return args.some(v => v === 1) ? 1 : 0;
    default:      return args[0];     // bloco de passagem
  }
}

// =============================================================================
// A PAGINA COMPILADA.
//
// A topologia de um desenho nao muda enquanto a pagina esta aberta: quem sao
// os blocos, que bit cada SYMBOL publica, que fio chega em que porta -- tudo
// isso e' atributo do SVG, escrito uma vez pelo servidor. `evaluatePage` lia
// tudo de volta do DOM a CADA leitura.
//
// Medido no Chrome, na pagina mais pesada do corpus de 418 GLE (118
// elementos, 83 conexoes, 588 nos SVG), o que isso custava por volta:
// 7 varreduras `querySelectorAll`, 118 `querySelector` aninhados (o `rect` de
// cada bloco), ~1238 `getAttribute` e ~806 escritas de classe -- com o rele
// parado, nenhuma delas mudando um pixel.
//
// Agora o SVG e' lido UMA vez, quando entra na tela, e a volta so' avalia e
// pinta. Cada no guarda a ultima classe que recebeu (`cls`), entao a pintura
// e' um diff: numa subestacao em repouso nao ha' escrita nenhuma.
// =============================================================================

//: Qual das tres classes de estado o no ja' carrega. Lido do DOM na compilacao
//: e nao assumido vazio, porque uma pagina pode voltar do cache do cliente
//: (ver `loadPage`) ainda pintada da ultima vez que esteve aberta -- e o diff
//: partiria de "sem classe" e somaria a nova sem tirar a antiga.
function _currentClass(node, names) {
  if (!node) return '';
  for (const n of names) if (node.classList.contains(n)) return n;
  return '';
}

const _BIT_CLASSES = ['bit-1', 'bit-0', 'bit-unknown'];
const _WIRE_CLASSES = ['active', 'off', 'unknown'];

function compilePage(svg) {
  // SYMBOLs primeiro, gates depois -- exatamente a ordem em que o `elType`
  // antigo era preenchido (duas varreduras, nessa sequencia) e portanto a
  // ordem em que o laco de convergencia percorria os elementos. Uma ordem
  // diferente daria o mesmo ponto fixo, mas em outro numero de passadas, e o
  // laco tem teto de 10.
  const nodes = [];
  const byId = new Map();
  const add = (g, isSymbol) => {
    const id = g.id.startsWith('el-') ? g.id.slice(3) : g.id;
    const constStr = g.getAttribute('data-const');
    const n = {
      id, g, isSymbol,
      rect: g.querySelector('rect:not(.hl-overlay)'),
      type: isSymbol ? 'SYMBOL' : (g.getAttribute('data-type') || '?'),
      hasConst: constStr !== null,
      constVal: constStr === null ? NaN : Number(constStr),
      analog: (g.getAttribute('data-analog') || '').toUpperCase(),
      analogRaw: g.getAttribute('data-analog') || '',
      bit: (g.getAttribute('data-bit') || '').toUpperCase(),
      outBit: (g.getAttribute('data-output-bit') || '').toUpperCase(),
      connector: g.getAttribute('data-connector') || '',
      analogText: g.querySelector('.analog-value'),
      analogRect: g.querySelector('.element-analog'),
      incoming: null,
      cls: '',
    };
    n.cls = _currentClass(n.rect, _BIT_CLASSES);
    nodes.push(n);
    byId.set(id, n);
  };
  svg.querySelectorAll('.symbol-grp').forEach(g => add(g, true));
  svg.querySelectorAll('.gate-grp').forEach(g => add(g, false));

  const conns = [];
  svg.querySelectorAll('polyline.connection').forEach(c => {
    const e = {
      c,
      src: c.getAttribute('data-src') || '',
      dst: c.getAttribute('data-dst') || '',
      mod: c.getAttribute('data-sink-mod') || '',
      srcMod: c.getAttribute('data-src-mod') || '',
      port: parseInt(c.getAttribute('data-dst-port') || '0', 10) || 0,
      // Os pontos viram lista aqui e nao a cada volta: era um `getAttribute`
      // mais um `split` por conexao ativa, so' para achar os dots de juncao.
      pts: (c.getAttribute('points') || '').trim().split(/\s+/),
      cls: '',
    };
    e.cls = _currentClass(c, _WIRE_CLASSES);
    conns.push(e);
    const sink = byId.get(e.dst);
    if (sink) (sink.incoming = sink.incoming || []).push(e);
  });
  // Ordenado UMA vez. O `ins.sort(...)` vivia dentro do laco de convergencia,
  // entao o mesmo array era reordenado ate' dez vezes por leitura.
  for (const n of nodes) if (n.incoming) n.incoming.sort((a, b) => a.port - b.port);

  const dots = [];
  svg.querySelectorAll('circle.junction-dot').forEach(d => {
    dots.push({
      d,
      key: `${d.getAttribute('data-jx')},${d.getAttribute('data-jy')}`,
      on: d.classList.contains('active'),
    });
  });

  // Os SYMBOLs analogicos, ja' separados: a pintura dos valores inline
  // varria `[data-analog]` no SVG inteiro de novo.
  const analogNodes = nodes.filter(n => n.analogRaw);
  return {svg, nodes, byId, conns, dots, analogNodes};
}

// Avalia a logica da pagina sobre o modelo compilado. Mesma semantica do
// `evaluatePage` que lia o DOM: mesmos primitivos, mesma ordem de visita,
// mesmo teto de 10 passadas.
function evaluateModel(model, digitals, analogs, netValue) {
  const val = new Map();
  for (const n of model.nodes) {
    if (n.isSymbol) {
      // Constante (literal numerico, ex: 0, 1, 600). Nao consultar o rele.
      // Guardamos o valor REAL para que comparadores como EQ/LT/GT possam
      // comparar AMVs contra thresholds.
      if (n.hasConst) { if (!isNaN(n.constVal)) val.set(n.id, n.constVal); continue; }
      // SYMBOL analogico: valor vem dos canais Fast Meter, float bruto.
      if (n.analog) {
        const v = analogs[n.analog];
        if (typeof v === 'number' && !isNaN(v)) val.set(n.id, v);
        continue;
      }
      if (n.bit) {
        const v = digitals[n.bit];
        if (v === 0 || v === 1) val.set(n.id, v);   // null/undefined = indeterminado
      }
      continue;
    }
    // Bloco com bit de saida nomeado (PLT04, PCT03Q, AST01Q...): usa o valor
    // REAL do rele em vez de avaliar a logica.
    if (n.outBit) {
      const v = digitals[n.outBit];
      if (v === 0 || v === 1) val.set(n.id, v);
    }
    // Conectores: a rede nomeada que o desenho usa no lugar de uma linha. O
    // valor vem da equacao que o servidor extraiu, entao as duas pontas ficam
    // iguais mesmo quando o acionamento esta em outra pagina. Depois do
    // `outBit` de proposito -- era a terceira varredura do codigo antigo, e
    // sobrescrevia.
    if (n.connector && netValue && n.connector in netValue) {
      val.set(n.id, netValue[n.connector]);
    }
  }

  for (let iter = 0; iter < 10; iter++) {
    let changed = false;
    for (const n of model.nodes) {
      if (n.isSymbol) {
        // SYMBOL pode tb ser sink: pega valor da conexao de entrada.
        if (!val.has(n.id) && n.incoming && n.incoming.length) {
          const src = n.incoming[0];
          if (val.has(src.src)) {
            let v = val.get(src.src);
            if (src.srcMod === 'NOT') v = 1 - v;
            if (src.mod === 'NOT') v = 1 - v;
            val.set(n.id, v);
            changed = true;
          }
        }
        continue;
      }
      if (val.has(n.id)) continue;            // ja' calculado
      const ins = n.incoming;
      if (!ins || !ins.length) continue;
      const vals = [];
      let allKnown = true;
      for (const inp of ins) {                // ja' ordenado por porta
        if (!val.has(inp.src)) { allKnown = false; break; }
        let v = val.get(inp.src);
        if (inp.srcMod === 'NOT') v = 1 - v;
        if (inp.mod === 'NOT') v = 1 - v;
        // RTRIG/FTRIG: nao conseguimos avaliar sem historico; trata como passagem
        vals.push(v);
      }
      if (!allKnown) continue;
      let out;
      // Comparadores aritmeticos: AMVs chegam como float (ex.: 60.0001) e
      // constantes do GLE costumam ser inteiras. Trunca os dois lados antes de
      // comparar, conforme convencao SEL.
      const ta = Math.trunc(vals[0]);
      const tb = Math.trunc(vals[1]);
      switch (n.type) {
        case 'AND':  out = vals.every(v => v === 1) ? 1 : 0; break;
        case 'OR':   out = vals.some(v => v === 1) ? 1 : 0; break;
        case 'NOT':  out = vals[0] === 1 ? 0 : 1; break;
        case 'EQ':   out = ta === tb ? 1 : 0; break;
        case 'NE':   out = ta !== tb ? 1 : 0; break;
        case 'LT':   out = ta <  tb ? 1 : 0; break;
        case 'LE':   out = ta <= tb ? 1 : 0; break;
        case 'GT':   out = ta >  tb ? 1 : 0; break;
        case 'GE':   out = ta >= tb ? 1 : 0; break;
        case 'MULT': out = vals.every(v => v === 1) ? 1 : 0; break;
        case 'RTRIG': out = vals[0]; break;   // sem historico, propaga
        case 'PLT':  // latch S/R: sem estado persistente, melhor estimativa
          out = (vals[0] === 1) ? 1 : (vals[1] === 1) ? 0 : null;
          if (out === null) continue;
          break;
        case 'PCNDTIMER': out = vals[0]; break; // ignora pickup/dropout, propaga in
        case 'AST': out = vals[0]; break;
        default: continue;
      }
      val.set(n.id, out);
      changed = true;
    }
    if (!changed) break;
  }
  return val;
}

// =============================================================================
// Cabecalho (duas faixas): identidade na linha 1, estado na pastilha ao lado.
// =============================================================================

// Nome do IED e arquivo GLE sao dois elementos, e nao um titulo concatenado:
// assim cada um corta com reticencias sem levar o outro junto, e o nome do
// rele -- que e' o que identifica a tela -- nunca some primeiro.
function setHeaderTitle(relay, gle) {
  const h1 = document.getElementById('relay-title');
  const g  = document.getElementById('gle-name');
  if (h1) { h1.textContent = relay || 'Graphical Logic Viewer'; h1.title = relay || ''; }
  if (g)  { g.textContent = gle || ''; g.title = gle || ''; g.hidden = !gle; }
  document.getElementById('panel-who').textContent =
    [relay, gle].filter(Boolean).join(' · ');
}

// A pastilha de estado corta com reticencias, entao o texto inteiro vai
// tambem no `title`: uma mensagem de erro do rele nao cabe na faixa.
function setStatus(cls, text) {
  const el = document.getElementById('status');
  if (!el) return;
  el.className = cls;
  el.textContent = text;
  el.title = text;
}

const MAP_SOURCE_LABELS = {
  'scd': 'SCD do projeto',
  'tabela': 'tabela de fábrica',
  'scd+tabela': 'SCD do projeto + tabela de fábrica',
};

// A cobertura e' da PAGINA aberta, nunca do diagrama inteiro -- roda perto de
// 100% numa pagina de GOOSE e perto de 50% numa de CS89/LED, e um numero so'
// pro diagrama inteiro pareceria tranquilizador bem onde importa menos.
// `coverage: null` (telnet) nao vira badge nenhum, nem "0/0".
function renderPollStatus(p) {
  if (p !== cur) return;               // o cabecalho e' do painel em foco
  const values = p.values;
  const mms = p.scanMode === 'mms';
  pollCtl.hidden = !mms;
  if (!mms) { pollStatus.textContent = ''; return; }
  const parts = [];
  if (values && values.coverage) {
    parts.push(`${values.coverage.mapped}/${values.coverage.total} bits nesta página`);
    // De onde veio o mapa. A decisão de cabeceira desta branch é "o SCD do
    // projeto primeiro, porque ele é a verdade como construída"; sem dizer
    // qual das duas fontes respondeu, uma queda pro mapa de fábrica só
    // aparecia no log do servidor.
    const src = MAP_SOURCE_LABELS[values.coverage.source];
    if (src) parts.push(src);
  }
  if (p.periodNotice) parts.push(p.periodNotice);
  pollStatus.textContent = parts.length ? 'MMS · ' + parts.join(' · ') : '';
}

pollMs.addEventListener('change', async () => {
  const p = cur;
  const requested = parseInt(pollMs.value, 10);
  if (!Number.isFinite(requested)) return;
  let d;
  try {
    const r = await fetch(withD('/period', p.diagram), {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({interval_ms: requested}),
    });
    d = await r.json();
  } catch (e) {
    p.periodNotice = 'falha ao aplicar: ' + e;
    renderPollStatus(p);
    return;
  }
  // O servidor devolve o que REALMENTE aplicou: sem leitura ativa pra
  // aplicar agora, ou um pedido recusado (telnet), nao acelera nada -- e a
  // tela nao pode mentir mostrando o numero pedido. A comparacao e' com
  // `null`, e nao "se for verdadeiro": 0 e' um periodo valido ("o mais
  // rapido que der"), e `if (d.interval_ms)` deixaria no campo o que o
  // usuario digitou -- inclusive um negativo que o servidor cortou em 0.
  if (d.interval_ms != null) {
    p.intervalMs = d.interval_ms;
    if (p === cur) pollMs.value = d.interval_ms;
  }
  // A tela acompanha na hora, sem esperar a proxima volta de `refreshTabs`.
  setScreenPace();
  p.periodNotice = d.status === 'aplicado' ? null
    : (d.status || 'recusado') + (d.reason ? ': ' + d.reason : '');
  renderPollStatus(p);
});

// =============================================================================
// A PINTURA, e quando ela NAO acontece.
//
// `applyValues` nao desenha mais: ela guarda a leitura e agenda um quadro. Duas
// coisas saem disso.
//
// (a) Duas leituras que chegam dentro do mesmo quadro do monitor viram UMA
//     pintura -- o navegador nao mostraria a primeira de qualquer jeito. Com o
//     `/events` empurrando no ritmo do rele (o MMS le a cada 10 ms), isso e' o
//     que impede a tela de tentar pintar 100 vezes por segundo.
// (b) A pintura fica presa ao relogio do monitor, nao a um `setTimeout`. E' o
//     limite real de "o mais rapido possivel": abaixo de um quadro nao existe
//     tela mais rapida, so' CPU gasta em quadros que ninguem ve.
//
// E o desenho so' e' refeito quando MUDOU. `rev` vem do servidor e cobre
// exatamente pagina + digitais + analogicos -- nao o payload inteiro, porque
// `ts` e `age` mudam a cada leitura por construcao. A pastilha de estado fica
// FORA da comparacao: e' ela que mostra a idade, que precisa envelhecer na
// tela mesmo com o rele parado.
//
// Medido no Chrome, na pagina mais pesada do corpus (118 elementos, 83
// conexoes, 588 nos SVG), com recalc e layout dentro da conta.
// =============================================================================
function applyValues(p, values) {
  if (!values) return;
  p.pending = values;
  if (p.raf === null) p.raf = requestAnimationFrame(() => _flushDraw(p));
}

function _flushDraw(p) {
  p.raf = null;
  const values = p.pending;
  p.pending = null;
  if (values) drawValues(p, values);
}

//: Forca a proxima pintura mesmo que `rev` nao tenha mudado. Uma pagina nova
//: (ou uma que voltou do cache) tem o SVG inteiro por pintar, e um painel que
//: ganhou o foco tem os paineis laterais por preencher.
function invalidateDrawing(p) {
  p.drawnRev = null;
  p.drawnPage = null;
}

function drawValues(p, values) {
  const svg = p.view.querySelector('svg');
  if (!svg) return;
  // Um SVG diferente e' uma pagina diferente: recompila e pinta tudo.
  if (!p.model || p.model.svg !== svg) {
    p.model = compilePage(svg);
    invalidateDrawing(p);
  }

  if (values.rev == null || values.rev !== p.drawnRev || values.page !== p.drawnPage) {
    _repaint(p, values);
    p.drawnRev = values.rev;
    p.drawnPage = values.page;
  }
  _renderStatusBadge(p, values);
}

function _repaint(p, values) {
  const model = p.model;
  // Normaliza: digitais com valor null = indeterminado. Chaves em UPPER, que
  // e' como o modelo compilado guarda os nomes.
  const digitalsU = {};
  for (const [k, v] of Object.entries(values.digitals || {})) {
    digitalsU[k.toUpperCase()] = v;
  }
  // Analogs pode vir como {NAME:{value,group}} (modo agrupado) ou
  // {NAME: numero} (modo legado). Achata pra {NAME_UPPER: numero}.
  const analogsU = {};
  for (const [k, e] of Object.entries(values.analogs || {})) {
    let v = e;
    if (e !== null && e !== undefined && typeof e === 'object') v = e.value;
    if (typeof v === 'number' && !isNaN(v)) analogsU[k.toUpperCase()] = v;
  }

  // Valor de cada rede de conector, avaliado UMA vez: alimenta tanto a
  // coloracao quanto a secao Conectores da legenda.
  const netValue = {};
  for (const [label, net] of Object.entries(values.connectors || {})) {
    const v = evalConnectorTree(net.tree, digitalsU);
    if (v === 0 || v === 1) netValue[label] = v;
  }

  const val = evaluateModel(model, digitalsU, analogsU, netValue);
  // Blocos. Constantes e analogicos tem estilo proprio e nao recebem
  // bit-0/bit-1/bit-unknown; a classe vazia e' o que os deixa neutros.
  for (const n of model.nodes) {
    if (!n.rect) continue;
    let cls = '';
    if (!n.hasConst && !n.analogRaw) {
      const v = val.get(n.id);
      cls = (val.has(n.id) && v !== null && v !== undefined)
        ? (v === 1 ? 'bit-1' : 'bit-0')
        : 'bit-unknown';
    }
    if (cls !== n.cls) {
      if (n.cls) n.rect.classList.remove(n.cls);
      if (cls) n.rect.classList.add(cls);
      n.cls = cls;
    }
  }

  // Fios, em 3 estados. O operador na porta de ORIGEM (NOT) inverte o valor
  // que o fio carrega.
  for (const e of model.conns) {
    let v = val.get(e.src);
    if (e.srcMod === 'NOT' && (v === 0 || v === 1)) v = 1 - v;
    const cls = v === 1 ? 'active' : v === 0 ? 'off' : 'unknown';
    if (cls !== e.cls) {
      if (e.cls) e.c.classList.remove(e.cls);
      e.c.classList.add(cls);
      e.cls = cls;
    }
  }

  // Dots de juncao: verde se alguma linha que passa por ele esta ativa.
  if (model.dots.length) {
    const activeXY = new Set();
    for (const e of model.conns) {
      if (e.cls === 'active') for (const p of e.pts) activeXY.add(p);
    }
    for (const d of model.dots) {
      const on = activeXY.has(d.key);
      if (on !== d.on) { d.d.classList.toggle('active', on); d.on = on; }
    }
  }

  _paintInlineAnalogs(values, model);

  // Paineis: distingue conhecidos/desconhecidos.
  const known = Object.entries(values.digitals || {}).filter(([k, v]) => v !== null);
  const unknown = Object.entries(values.digitals || {}).filter(([k, v]) => v === null);
  const active = known.filter(([k, v]) => v === 1).map(([k]) => k).sort();
  const inactive_count = known.filter(([k, v]) => v === 0).length;
  p.knownCount = known.length;

  // Daqui para baixo e' a coluna ao lado, que e' uma so': do painel em foco.
  if (p !== cur) return;
  renderConnectorsPanel(values.connectors || {}, netValue, digitalsU,
                        values.page || '');

  document.getElementById('bit-counts').innerHTML =
    `<div>Total da página: <b>${values.page_bits_total || Object.keys(values.digitals || {}).length}</b></div>` +
    `<div>Conhecidos: <b>${known.length}</b> (ativos: ${active.length}, inativos: ${inactive_count})</div>` +
    `<div>Indeterminados: <b>${unknown.length}</b></div>`;

  document.getElementById('active-bits').innerHTML =
    active.length ? active.map(b => `<div class="v-active">${b}</div>`).join('') :
                    '<div class="v-inactive">(nenhum)</div>';

  const unknownNames = unknown.map(([k]) => k).sort().slice(0, 30);
  document.getElementById('unknown-bits').innerHTML =
    unknownNames.length ? unknownNames.map(b => `<div style="color:#daa">${b}</div>`).join('') +
                          (unknown.length > 30 ? `<div style="color:#888">+${unknown.length-30} mais...</div>` : '') :
                          '<div class="v-inactive">(nenhum)</div>';

  _renderAnalogsPanel(values);
}

function fmtAnalog(v) {
  if (v === null || v === undefined) return 'N/A';
  if (typeof v === 'number') {
    const abs = Math.abs(v);
    if (abs >= 1000 || abs < 0.01) return v.toExponential(2);
    return v.toFixed(2);
  }
  return String(v);
}

// Valores inline nos SYMBOLs analogicos. A lista vem do modelo compilado; era
// mais uma varredura `[data-analog]` do SVG inteiro por leitura.
function _paintInlineAnalogs(values, model) {
  for (const n of model.analogNodes) {
    const entry = values.analogs ? values.analogs[n.analog] : null;
    let val = null;
    let hasValue = false;
    if (entry !== undefined && entry !== null && typeof entry === 'object') {
      val = entry.value;
      hasValue = val !== null && val !== undefined;
    } else if (entry !== undefined && entry !== null) {
      val = entry;
      hasValue = true;
    }
    if (n.analogText) {
      const txt = hasValue ? fmtAnalog(val) : 'N/A';
      if (n.analogText.textContent !== txt) n.analogText.textContent = txt;
      n.analogText.classList.toggle('live', hasValue);
    }
    if (n.analogRect) n.analogRect.classList.toggle('has-value', hasValue);
  }
}

// Painel agrupado por familia.
function _renderAnalogsPanel(values) {
  const analogEntries = Object.entries(values.analogs || {});
  const analogGroupsMeta = values.analog_groups || {};
  const panelEl = document.getElementById('analog-values');
  if (analogEntries.length === 0) {
    panelEl.innerHTML = '-';
  } else if (analogEntries[0][1] !== null && typeof analogEntries[0][1] === 'object'
             && 'group' in (analogEntries[0][1] || {})) {
    const byGroup = {};
    analogEntries.forEach(([k, e]) => {
      const g = (e && e.group) || '_';
      (byGroup[g] = byGroup[g] || []).push([k, e.value]);
    });
    const order = Object.keys(analogGroupsMeta);
    Object.keys(byGroup).forEach(g => { if (!order.includes(g)) order.push(g); });
    panelEl.innerHTML = order
      .filter(g => byGroup[g] && byGroup[g].length)
      .map(g => {
        const lbl = analogGroupsMeta[g] || g;
        const rows = byGroup[g]
          .sort((a, b) => a[0].localeCompare(b[0]))
          .map(([k, v]) => {
            const hasV = v !== null && v !== undefined;
            return `<div class="${hasV ? 'an-row' : 'an-row na'}">`
              + `<span class="an-name">${k}</span> `
              + `<span class="an-val">${hasV ? fmtAnalog(v) : 'N/A'}</span>`
              + `</div>`;
          }).join('');
        return `<div class="an-group"><div class="an-group-hdr">${lbl}</div>${rows}</div>`;
      }).join('') || '-';
  } else {
    panelEl.innerHTML = analogEntries.slice(0, 20).map(([k, v]) =>
      `<div>${k} = ${fmtAnalog(v)}</div>`).join('') || '-';
  }
}

function _renderStatusBadge(p, values) {
  // A idade vem PRONTA do servidor (`LiveState.snapshot`), medida la' com o
  // relogio monotonico. Era `Date.now()/1000 - values.ts`: uma subtracao
  // entre DOIS relogios diferentes -- medido nesta maquina, o do WSL (onde
  // roda o servidor) estava 82,5 s atras do relogio do Windows (onde roda o
  // navegador), e a barra anunciava "valores antigos (82,5s atras)" com o
  // rele respondendo a cada 10 ms e o Wireshark limpo. `null` = ainda nao se
  // leu nada.
  //
  // Fica fora do teste de `rev` de proposito: a idade muda a cada leitura, e
  // e' justamente com o rele parado que alguem quer saber quao velha ela e'.
  const age = values.age;
  const known = (values.page_bits_known != null)
    ? values.page_bits_known : p.knownCount;
  // Dois textos: o inteiro vai para a pastilha do cabecalho, que e' do painel
  // em foco; o curto para o cabecalho do proprio painel.
  const say = (cls, text, brief) => {
    if (p === cur) setStatus(cls, text);
    setPaneState(p, cls === 'status error', brief, text);
  };
  if (values.error) {
    say('status error', `ERRO: ${values.error}`, `ERRO: ${values.error}`);
  } else if (values.connected === false) {
    // Diagrama aberto e desconectado: nao ha leitura nenhuma, entao nao faz
    // sentido falar em "valores antigos" -- nem medir idade de um ts zerado.
    say('status stale',
        `desconectado · ${values.page_bits_total || 0} bits indeterminados`,
        'desconectado');
  } else if (values.status === 'connecting') {
    say('status stale', 'conectando ao relé...', 'conectando...');
  } else if (age == null) {
    say('status stale', 'ainda sem leitura', 'sem leitura');
  } else if (age > 5) {
    say('status stale', `valores antigos (${age.toFixed(1)}s atras)`,
        `valores antigos (${age.toFixed(1)}s)`);
  } else {
    say('status',
        `ao vivo · ${age.toFixed(1)}s · ${known}/${(values.page_bits_total||known)} bits conhecidos`,
        `ao vivo · ${age.toFixed(1)}s`);
  }
}

// =============================================================================
// O TRANSPORTE: o servidor avisa, a tela nao pergunta.
//
// Medido ponta a ponta antes disto: o rele responde em 1,5 ms, `/values` custa
// 0,03 ms no servidor, a ida e volta HTTP 1 ms e a repintura ~1,2 ms na pagina
// mais pesada do corpus. Soma ~3,7 ms -- dentro de 100 a 500 ms de ESPERA pela
// proxima volta do relogio da tela. A espera era a latencia inteira, e nada
// que se faca no desenho encosta nela. Pior: com o MMS lendo a cada 10 ms, 49
// de cada 50 leituras morriam sem nunca chegar ao desenho.
//
// `/events` e' um SSE: uma conexao por aba aberta, um quadro quando o rele diz
// alguma coisa (`LiveState.wait_for_change`) e um heartbeat de 1 s para a
// idade da pastilha continuar envelhecendo. A latencia passa a ser a ida e
// volta, nao a espera.
//
// O polling continua aqui inteiro, como RESERVA: um navegador sem EventSource,
// ou um stream que fechou de vez, nao pode deixar a tela parada.
//
// Um stream por PAINEL: com dois diagramas lado a lado sao duas conexoes
// abertas, e o navegador da' 6 por servidor, somando todas as abas dele.
// =============================================================================
function stopStream(p) {
  if (p.stream) { p.stream.close(); p.stream = null; }
  p.streamKey = '';
}

function startStream(p) {
  if (!window.EventSource || p.gaveUp) return false;
  const key = `${p.diagram}|${p.page}`;
  if (p.stream && p.streamKey === key) return true;  // ja' e' esse
  stopStream(p);
  p.streamKey = key;
  // `MOUNT_URL` a mao: o shim de prefixo do `mount.py` remenda `fetch` e
  // `XMLHttpRequest`, e `EventSource` nao e' nenhum dos dois -- sem isto a
  // conexao vai para `/events` na raiz, onde o dispatcher responde 404 e a
  // tela cai no polling sem ninguem entender por que.
  const raw = withD('/events?page=' + encodeURIComponent(p.page), p.diagram);
  const src = new EventSource(window.MOUNT_URL ? window.MOUNT_URL(raw) : raw);
  p.stream = src;
  src.onmessage = (ev) => {
    if (p.stream !== src) return;                    // stream velho
    let v;
    try { v = JSON.parse(ev.data); } catch (e) { return; }
    takeValues(p, v);
  };
  src.onerror = () => {
    // O EventSource reconecta sozinho quando o servidor encerra o stream no
    // seu tempo maximo -- isso e' normal e nao e' erro. So' desistimos quando
    // ele fecha de vez, e ai o polling assume para a tela nao congelar.
    if (src.readyState !== EventSource.CLOSED) return;
    if (p.stream !== src) return;                    // stream velho
    p.stream = null; p.streamKey = '';
    p.gaveUp = true;
    console.warn('/events fechou; voltando ao polling');
    valuesTick();
  };
  return true;
}

function takeValues(p, v) {
  p.values = v;
  applyValues(p, v);
  renderPollStatus(p);
}

async function pollValues(p) {
  const id = p.diagram, page = p.page;
  try {
    // Filtra no backend pela pagina atual (economiza payload JSON)
    const r = await fetch(withD('/values?page=' + encodeURIComponent(page), id));
    const v = await r.json();
    // O painel mudou de diagrama ou de pagina durante a viagem: sao os bits de
    // outro desenho.
    if (p.diagram !== id || p.page !== page) return;
    takeValues(p, v);
  } catch (e) {
    if (p === cur) setStatus('status error', `falha de polling: ${e}`);
    setPaneState(p, true, 'falha de polling', `falha de polling: ${e}`);
  }
}

// =============================================================================
// A cadencia da TELA -- que nao e' a cadencia da leitura, e ate' aqui nao
// tinha nada a ver com ela.
//
// Era `setInterval(pollValues, 500)`: 2 Hz fixos, viesse o valor de onde
// viesse. Medido ponta a ponta: o rele responde em 1,5 ms (no fio, do pcap
// de campo), `/values` custa 0,03 ms no servidor, a ida e volta HTTP 1 ms, e
// a repintura 0,80 ms no navegador -- recalc e layout ja' dentro da conta, na
// pagina mais pesada de um GLE real (440 elementos, 41 simbolos, 28 blocos,
// 63 conexoes). Soma ~3 ms, contra 0 a 500 ms de espera pela proxima volta do
// relogio. A ESPERA era o tempo todo; e com o MMS a 10 ms, 49 de cada 50
// leituras morriam sem nunca chegar ao desenho.
//
// Agora a tela segue o periodo de leitura do PROPRIO diagrama (`interval_ms`,
// que `tab()` e `meta()` ja mandavam pro controle de periodo; com dois na tela,
// o mais rapido dos dois), preso entre:
//   - piso de 100 ms, que e' orcamento de REPINTURA e nao limite de
//     protocolo: 0,8 ms a cada 100 ms e' ~1% de uma CPU. E' a razao de o piso
//     existir aqui depois de ter sido removido do polling MMS -- la o custo e'
//     do rele, que se defende sozinho respondendo no ritmo dele; aqui o custo
//     e' do navegador de quem esta comissionando, e ninguem ganha nada com
//     uma tela repintada mais vezes do que o olho ve.
//   - teto de 500 ms, o de sempre: um diagrama telnet lido a cada 0,5 s nao
//     fica mais atual sendo perguntado dez vezes por segundo -- e o teto nao
//     acompanha um periodo AINDA MAIOR porque a pastilha mostra a IDADE da
//     leitura, que precisa envelhecer na tela mesmo quando nenhum bit muda.
// =============================================================================
const SCREEN_MIN_MS = 100, SCREEN_MAX_MS = 500;
let screenMs = SCREEN_MAX_MS;
let valuesTimer = null;

function setScreenPace() {
  const ms = shown.map(p => Number(p.intervalMs)).filter(v => Number.isFinite(v) && v > 0);
  screenMs = ms.length
    ? Math.min(SCREEN_MAX_MS, Math.max(SCREEN_MIN_MS, Math.min(...ms)))
    : SCREEN_MAX_MS;
}

// Duas guardas que o `setInterval` nao tinha, e que so' aparecem quando a
// cadencia sobe. (a) `polling`: o `setInterval` disparava mesmo com a
// volta anterior em voo, e a 10 Hz isso empilha requisicoes em vez de
// adiantar a tela. (b) o proximo tique e' agendado ANTES do `await`: um fetch
// pendurado (servidor ocupado, rede da subestacao) nao pode parar o relogio
// da tela -- que e' justamente o que um `await` no comeco da volta faria.
function valuesTick() {
  // Uma volta so': sem isto o `onerror` de um painel abriria uma segunda
  // corrente de tiques ao lado da que ja' serve o outro.
  clearTimeout(valuesTimer);
  valuesTimer = null;
  // Enquanto o `/events` esta de pe' ele e' quem alimenta o painel: um poll em
  // paralelo faria o mesmo trabalho duas vezes e desfaria o ganho. Com todos
  // os paineis no stream o tique simplesmente nao se reagenda, e o `onerror`
  // e' o ponto que o traz de volta.
  const waiting = shown.filter(p => !p.stream);
  if (!waiting.length) return;
  valuesTimer = setTimeout(valuesTick, screenMs);
  for (const p of waiting) {
    if (p.polling || !p.page) continue;
    p.polling = true;
    pollValues(p).finally(() => { p.polling = false; });
  }
}

// =============================================================================
// "Fora do modelo": as variaveis do desenho INTEIRO que a conexao escolhida
// nao alcanca -- as que precisam entrar no modelo do servidor do IED (MMS) ou
// que simplesmente nao existem nesta Relay Word (telnet). Ate aqui elas eram
// indistinguiveis, na tela, de um bit que ainda nao chegou: as duas coisas
// pintam de indeterminado, e so' uma delas espera resolver sozinha.
//
// Fica FORA do /values de proposito. A lista e' do diagrama inteiro (e' pra
// montar o modelo do IED; pagina por pagina o usuario teria que percorrer o
// desenho todo pra juntar os nomes) e so' muda quando a conexao muda -- entao
// e' buscada na troca de aba, quando o estado da conexao vira e quando o
// usuario abre o painel, e nao duas vezes por segundo junto do polling.
// =============================================================================
const unreachCtl = (function () {
  const details = document.getElementById('unreachable');
  const countEl = document.getElementById('unreachable-count');
  const hintEl = document.getElementById('unreachable-hint');
  const listEl = document.getElementById('unreachable-list');
  const copyBtn = document.getElementById('unreachable-copy');
  const txtLink = document.getElementById('unreachable-txt');
  if (!details) return { refresh() {}, reset() {}, onTabs() {} };

  // Um `<a download>` e' navegacao direta do navegador, e o shim de fetch nao
  // alcanca isso -- o prefixo de montagem tem que entrar na mao. Ele sai da
  // propria URL da pagina, que e' `<prefixo>/` ou `<prefixo>/index.html`.
  const MOUNT = location.pathname.replace(/\/(index\.html)?$/, '');

  const HINTS = {
    mms: 'Não estão no modelo do servidor deste IED — nem no SCD do projeto, '
       + 'nem na tabela de fábrica. Adicione os pontos ao modelo do IED e '
       + 'reconecte.',
    relay_word: 'Não existem na Relay Word deste relé (FID atual). Bits VB '
       + '(GOOSE) ficam em outra região e só são legíveis por MMS.',
    dna: 'Não estão no DNA configurado neste relé, que é o subconjunto de '
       + 'digitais que o Fast Meter entrega.',
  };

  let names = [];
  let lastKey = null;      // aba + estado da conexao da ultima busca

  function esc(t) {
    return String(t).replace(/[&<>"]/g, c => (
      {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  }

  function enable(on) {
    copyBtn.setAttribute('aria-disabled', on ? 'false' : 'true');
    txtLink.setAttribute('aria-disabled', on ? 'false' : 'true');
  }

  function paint(data) {
    names = data.names || [];
    txtLink.href = MOUNT + '/unreachable.txt'
                 + (cur.diagram ? '?d=' + encodeURIComponent(cur.diagram) : '');
    if (!data.available) {
      // Desconectado, sem mapa ou sem DNA: um "0" aqui leria como "está tudo
      // no relé" numa tela em que ninguém leu nada.
      countEl.textContent = '—';
      countEl.dataset.state = 'unknown';
      hintEl.textContent = 'Conecte o diagrama para saber o que esta leitura alcança.';
      listEl.innerHTML = '';
      enable(false);
      return;
    }
    countEl.textContent = names.length + '/' + data.total;
    countEl.dataset.state = names.length ? 'some' : 'none';
    hintEl.textContent = names.length
      ? (HINTS[data.reason] || '')
      : ('Todas as ' + data.total + ' variáveis do desenho são legíveis por '
         + 'esta conexão.');
    listEl.innerHTML = names.map(n => '<div>' + esc(n) + '</div>').join('');
    enable(names.length > 0);
  }

  async function refresh() {
    const id = cur.diagram;
    try {
      const r = await fetch(withD('/unreachable', id), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const data = await r.json();
      if (id === cur.diagram) paint(data);   // senao e' a lista de outro rele
    } catch (e) {
      console.warn('falha ao buscar as variáveis fora do modelo:', e);
    }
  }

  copyBtn.addEventListener('click', async () => {
    if (!names.length) return;
    const text = names.join('\n');
    try {
      await navigator.clipboard.writeText(text);
      copyBtn.textContent = 'Copiado!';
    } catch (e) {
      // Sem permissão de área de transferência (http em rede da subestação,
      // por exemplo): o .txt ao lado continua resolvendo.
      copyBtn.textContent = 'Falhou — use o .txt';
    }
    setTimeout(() => { copyBtn.textContent = 'Copiar'; }, 2000);
  });

  details.addEventListener('toggle', () => { if (details.open) refresh(); });

  function keyNow() {
    const t = tabFromId(cur.diagram);
    return cur.diagram + ':' + (t ? t.status + ':' + t.connected : '-');
  }

  return {
    // Troca de aba: busca agora, sem esperar a proxima volta de
    // `refreshTabs`. Nao fecha o painel -- quem o abriu quer continuar vendo
    // a lista, agora a do outro diagrama.
    reset() { lastKey = keyNow(); refresh(); },
    refresh,
    // Chamado a cada volta de `refreshTabs`: a lista so' muda quando a
    // conexao muda, entao e' isso que dispara a busca -- inclusive a que
    // termina sozinha, minutos depois, quando a descoberta de bits acaba.
    onTabs() {
      const key = keyNow();
      if (key === lastKey) return;
      lastKey = key;
      refresh();
    },
  };
})();

// =============================================================================
// "Endereço MMS": os bits da PAGINA ABERTA que o rele serve em mais de um
// endereco, e qual deles o diagrama le.
//
// O caso que trouxe isto: um SEL-2440 cujo SCD da' ao RB01 tres enderecos de
// estado -- RBGGIO1.SPCSO01 e PRBGGIO1.SPCSO01 (BOOLEAN) e DPCGGIO1.DPCSO1
// (Dbpos, ponto duplo). O de ponto duplo vinha primeiro no arquivo, era o
// lido, e o diagrama pintava RB01 = 1 com o rele em 0. Agora o BOOLEAN ganha
// por padrao, e este painel deixa a pessoa escolher outro quando quiser.
//
// Por PAGINA, como a cobertura: quem abre o painel esta olhando um bit
// desenhado. As leituras de cada alternativa so' existem enquanto alguem
// pergunta (o servidor as le por 5 s a cada GET), entao o painel aberto
// pergunta a cada 1,5 s e o fechado so' quando a aba, a conexao ou a pagina
// mudam -- para manter a contagem do resumo.
// =============================================================================
addressCtl = (function () {
  const details = document.getElementById('addresses');
  const countEl = document.getElementById('addresses-count');
  const hintEl = document.getElementById('addresses-hint');
  const listEl = document.getElementById('addresses-list');
  if (!details) {
    return { refresh() {}, reset() {}, onTabs() {}, onPageChange() {} };
  }

  const OPEN_EVERY_MS = 1500;
  let timer = null;
  let lastKey = null;
  let lastText = null;     // a resposta repintada por ultimo, crua
  let busy = false;        // um POST em voo: nao repinta por cima do clique
  let seq = 0;             // descarta uma resposta que chegou depois da seguinte
  let moreOpen = false;    // o grupo "mesmo tipo" sobrevive a repintura

  function esc(t) {
    return String(t).replace(/[&<>"]/g, c => (
      {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  }

  // "RBGGIO1$ST$SPCSO01$stVal" -> "RBGGIO1.SPCSO01.stVal". O FC sai porque
  // aqui e' sempre um estado; o endereco inteiro, com o LD, fica no title.
  function shortItem(item) {
    const p = String(item).split('$');
    return p.length >= 4 ? [p[0]].concat(p.slice(2)).join('.') : String(item);
  }

  // O bit que sairia dali, e o valor cru quando nao e' um booleano (um Dbpos
  // "00" lido como 0 diz mais com o "00" ao lado). Sem leitura ainda: "—".
  function shownValue(c) {
    if (c.value === null || c.value === undefined) return '—';
    if (c.reading === null || c.reading === undefined) return String(c.value);
    return typeof c.value === 'string' ? c.reading + ' ("' + c.value + '")'
                                       : String(c.reading);
  }

  function row(b) {
    const flags = [];
    if (b.diverge) flags.push('<span class="ad-flag ad-flag-err">leituras divergem</span>');
    if (b.mixed_types) flags.push('<span class="ad-flag">tipos diferentes</span>');
    if (b.user_choice) flags.push('<span class="ad-flag ad-flag-user">escolhido</span>');
    const opts = (b.candidates || []).map(c => {
      const reading = (c.reading === null || c.reading === undefined) ? '' : c.reading;
      return '<label class="ad-opt" title="' + esc(c.ref) + '">'
        + '<input type="radio" name="ad-' + esc(b.bit) + '" value="' + esc(c.ref)
        + '" data-bit="' + esc(b.bit) + '"' + (c.ref === b.chosen ? ' checked' : '') + '>'
        + '<span class="ad-item">' + esc(shortItem(c.item)) + '</span>'
        + '<span class="ad-type">' + esc(c.btype || '?') + '</span>'
        + '<span class="ad-val" data-reading="' + reading + '">' + esc(shownValue(c)) + '</span>'
        + '<span class="ad-def">' + (c.ref === b.default ? 'padrão' : '') + '</span>'
        + '</label>';
    }).join('');
    return '<div class="ad-bit"><div class="ad-head"><strong>' + esc(b.bit)
         + '</strong>' + flags.join('') + '</div>' + opts + '</div>';
  }

  function paint(data) {
    if (!data.available) {
      countEl.textContent = '—';
      countEl.dataset.state = 'unknown';
      hintEl.textContent = (data.scan_mode === 'mms')
        ? 'Conecte o diagrama para ver os endereços de cada bit.'
        : 'Só a leitura por MMS escolhe entre endereços: por telnet o bit '
          + 'é pedido ao relé pelo nome.';
      listEl.innerHTML = '';
      return;
    }
    const bits = data.bits || [];
    // O que pode mudar o desenho primeiro: leituras que discordam, depois
    // tipos diferentes (um Dbpos ao lado de um BOOLEAN), depois o que a
    // pessoa ja' escolheu. Enderecos do mesmo tipo que leem igual -- RBGGIO e
    // PRBGGIO, quase sempre -- ficam num grupo fechado.
    const notable = bits.filter(b => b.diverge || b.mixed_types || b.user_choice);
    const same = bits.filter(b => !(b.diverge || b.mixed_types || b.user_choice));
    notable.sort((a, b) => (b.diverge - a.diverge) || (b.mixed_types - a.mixed_types));
    const diverging = bits.filter(b => b.diverge).length;
    countEl.textContent = diverging ? diverging + '/' + bits.length : String(bits.length);
    countEl.dataset.state = !bits.length ? 'none' : (diverging ? 'some' : 'info');
    hintEl.textContent = bits.length
      ? 'O SCD dá a estes bits mais de um endereço, e o relé serve todos. O '
        + 'marcado é o que o diagrama lê; "padrão" é o que o PAC CT escolheria '
        + 'sozinho. A escolha fica salva para o IED ' + (data.ied || '') + '.'
      : 'Nenhum bit desta página tem mais de um endereço no relé.';
    let html = notable.map(row).join('');
    if (same.length) {
      html += '<details class="ad-more"' + (moreOpen ? ' open' : '') + '><summary>'
            + same.length + (same.length === 1 ? ' bit' : ' bits')
            + ' com endereços do mesmo tipo</summary>' + same.map(row).join('')
            + '</details>';
    }
    const top = listEl.scrollTop;
    listEl.innerHTML = html;
    listEl.scrollTop = top;
  }

  function url() {
    return withD('/addresses?page=' + encodeURIComponent(cur.page));
  }

  async function refresh() {
    if (busy) return;
    const my = ++seq;
    try {
      const r = await fetch(url(), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const text = await r.text();
      // Repintar a cada 1,5 s com a mesma resposta so' arriscaria engolir um
      // clique no meio do caminho; as leituras quase nunca mudam.
      if (my !== seq || busy || text === lastText) return;
      lastText = text;
      paint(JSON.parse(text));
    } catch (e) {
      console.warn('falha ao buscar os endereços MMS:', e);
    }
  }

  // `toggle` nao borbulha: o grupo "mesmo tipo" e' ouvido na captura.
  listEl.addEventListener('toggle', (e) => {
    if (e.target.classList && e.target.classList.contains('ad-more')) {
      moreOpen = e.target.open;
    }
  }, true);

  listEl.addEventListener('change', async (e) => {
    const inp = e.target;
    if (!inp || inp.type !== 'radio') return;
    busy = true;
    seq++;
    const id = cur.diagram;
    try {
      const r = await fetch(url(), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bit: inp.dataset.bit, ref: inp.value }),
      });
      const text = await r.text();
      // O foco foi para o outro painel: a escolha ja' vale no servidor, e o que
      // falta e' mostrar os enderecos de quem esta em foco agora.
      if (id !== cur.diagram) { lastText = null; return; }
      if (!r.ok) {
        let msg = 'falha ao trocar o endereço (HTTP ' + r.status + ')';
        try { msg = JSON.parse(text).error || msg; } catch (_) { /* corpo nao-JSON */ }
        alert(msg);
        lastText = null;       // repinta o que vale de verdade
        return;
      }
      lastText = text;
      paint(JSON.parse(text));
    } catch (err) {
      alert('Falha ao trocar o endereço: ' + err);
      lastText = null;
    } finally {
      busy = false;
      if (lastText === null) refresh();
    }
  });

  function startTimer() {
    if (!timer) timer = setInterval(refresh, OPEN_EVERY_MS);
  }
  function stopTimer() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  details.addEventListener('toggle', () => {
    if (details.open) { refresh(); startTimer(); } else { stopTimer(); }
  });

  function keyNow() {
    const t = tabFromId(cur.diagram);
    return cur.diagram + ':' + (t ? t.status + ':' + t.connected : '-');
  }

  return {
    refresh,
    reset() { lastKey = keyNow(); lastText = null; refresh(); },
    onPageChange() { lastText = null; refresh(); },
    onTabs() {
      const key = keyNow();
      if (key === lastKey) return;
      lastKey = key;
      lastText = null;
      refresh();
    },
  };
})();

// =============================================================================
// Faixa de abas: um diagrama por aba, com o estado da conexao na propria aba.
// Trocar de aba NAO recarrega a pagina -- busca /meta?d= e re-renderiza a
// faixa de paginas e o viewer.
// =============================================================================
function tabFromId(id) { return TABS.find(t => t.id === id) || null; }

function renderTabs() {
  const bar = document.getElementById('tabs');
  bar.innerHTML = '';
  TABS.forEach(t => {
    const el = document.createElement('button');
    el.type = 'button';
    const at = shown.indexOf(paneOf(t.id));
    el.className = 'tab' + (t.id === cur.diagram ? ' active' : at >= 0 ? ' shown' : '');
    el.setAttribute('data-status', t.status);
    el.setAttribute('data-id', t.id);
    el.title = (t.error || `${t.relay} · ${t.gle} · ${t.ip || 'sem IP'}`)
      + (TABS.length > 1 ? '\nArraste para o desenho para ver dois lado a lado' : '');
    const dot = document.createElement('span');
    dot.className = 'dot';
    el.appendChild(dot);
    if (isSplit() && at >= 0) {
      const side = document.createElement('span');
      side.className = 'side ' + (at ? 'right' : 'left');
      side.title = at ? 'No painel da direita' : 'No painel da esquerda';
      el.appendChild(side);
    }
    const name = document.createElement('span');
    name.className = 'label';
    name.textContent = t.relay + ' · ' + t.gle;
    el.appendChild(name);
    const ip = document.createElement('span');
    ip.className = 'ip';
    ip.textContent = t.ip || 'sem IP';
    el.appendChild(ip);
    if (t.refs > 1) {
      // Dois diagramas no mesmo rele dividem UMA sessao telnet.
      const sh = document.createElement('span');
      sh.className = 'shared';
      sh.textContent = '↔' + t.refs;
      sh.title = t.refs + ' diagramas dividem esta conexão';
      el.appendChild(sh);
    }
    if (at < 0) {
      // O mesmo que arrastar, para quem nao arrasta.
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'beside';
      b.title = 'Abrir ao lado';
      b.setAttribute('aria-label', 'Abrir ao lado');
      b.innerHTML = '<svg width="13" height="10" viewBox="0 0 13 10" aria-hidden="true">'
        + '<rect x=".5" y=".5" width="12" height="9" fill="none" stroke="currentColor"/>'
        + '<rect x="7" y="1" width="5" height="8" fill="currentColor"/></svg>';
      b.addEventListener('click', (e) => {
        e.stopPropagation();
        openBeside(t.id, isSplit() ? 1 - shown.indexOf(cur) : 1);
      });
      el.appendChild(b);
    }
    const x = document.createElement('button');
    x.type = 'button';
    x.className = 'close';
    x.textContent = '×';
    x.title = 'Fechar este diagrama (solta a conexão)';
    x.addEventListener('click', (e) => { e.stopPropagation(); closeDiagram(t.id); });
    el.appendChild(x);
    el.addEventListener('click', () => { if (!dragCtl.justDropped()) showDiagram(t.id); });
    el.addEventListener('pointerdown', (e) => dragCtl.arm(e, t.id));
    bar.appendChild(el);
  });
  const add = document.createElement('a');
  add.className = 'tab-new';
  add.href = './novo';
  add.textContent = '+ Diagrama';
  add.title = 'Abrir outro GLE (mesmo relé ou outro)';
  bar.appendChild(add);
  updateConnButton();
  for (const p of shown) {
    const t = tabFromId(p.diagram);
    // A tela acompanha o periodo de leitura do que esta nela (setScreenPace).
    p.intervalMs = t ? t.interval_ms : null;
    // A faixa de abas se atualiza sozinha a cada 2 s, entao esta e' a chamada
    // que descobre uma conexao aberta noutro lugar -- ou uma que caiu.
    if (vbSourceCtl && t) vbSourceCtl.onConnection(p, t.connected);
    renderPaneHead(p);
  }
  setScreenPace();
}

function updateConnButton() {
  const btn = document.getElementById('conn-toggle');
  const t = tabFromId(cur.diagram);
  if (!btn) return;
  if (!t) { btn.disabled = true; btn.textContent = 'Conectar'; return; }
  btn.setAttribute('data-state', t.status);
  if (BOOT.no_relay) {
    btn.disabled = true;
    btn.textContent = 'Conectar';
    btn.title = 'Modo visualização (--no-relay): conexão desabilitada';
    return;
  }
  if (t.status === 'connecting') {
    // Cancelavel de proposito: um IP errado custaria a espera inteira do
    // watchdog, e o servidor ja sabe abandonar a tentativa em voo.
    btn.disabled = false; btn.textContent = 'Cancelar';
    btn.title = 'Cancelar a tentativa de conexão';
  } else if (t.connected) {
    btn.disabled = false; btn.textContent = 'Desconectar';
    btn.title = 'Parar de ler este relé (o diagrama continua aberto)';
  } else {
    btn.disabled = false; btn.textContent = 'Conectar';
    btn.title = t.error || ('Conectar em ' + (t.ip || 'sem IP'));
  }
  setHeaderTitle(t.relay, t.gle);
}

async function refreshTabs() {
  try {
    const r = await fetch('/diagrams', { cache: 'no-store' });
    const d = await r.json();
    TABS = d.diagrams || [];
    // Um diagrama fechado noutra aba do navegador some daqui tambem, e com ele
    // o desenho: sobrar na tela sob o nome de outro rele seria pior.
    for (const p of shown.slice()) {
      if (TABS.some(t => t.id === p.diagram)) continue;
      const next = d.active || (TABS[0] && TABS[0].id) || null;
      if (isSplit()) closePane(p);
      else if (next) openIn(p, next);
      else p.diagram = null;
    }
    // Redesenhar a faixa entre o apertar e o soltar do botao apagaria a aba
    // debaixo do cursor: o clique se perderia, e o arrasto tambem.
    if (!dragCtl.busy()) renderTabs();
    unreachCtl.onTabs();
    if (addressCtl) addressCtl.onTabs();
  } catch (e) {
    console.warn('falha ao atualizar abas:', e);
  }
}

function renderPageStrip(p) {
  p.strip.replaceChildren(...p.pages.map(([nome, safe]) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.setAttribute('data-page', safe);
    b.textContent = nome;
    b.addEventListener('click', () => { focusPane(p); loadPage(p, safe); });
    return b;
  }));
  markPageButton(p);
  markNoted(p);
}

function markPageButton(p) {
  let on = null;
  p.strip.querySelectorAll('button').forEach(b => {
    const is = b.getAttribute('data-page') === p.page;
    b.classList.toggle('active', is);
    if (is) on = b;
  });
  // Num painel a faixa tem altura maxima e rola: a aba aberta fica a' vista.
  // Na mao, e nao com `scrollIntoView`, que rolaria tambem o que esta em volta.
  if (!on) return;
  const box = p.strip.getBoundingClientRect(), r = on.getBoundingClientRect();
  if (r.top < box.top) p.strip.scrollTop -= box.top - r.top + 4;
  else if (r.bottom > box.bottom) p.strip.scrollTop += r.bottom - box.bottom + 4;
}

function pageNameIn(p, safe) {
  for (const [name, s] of p.pages) if (s === safe) return name;
  return safe;
}

// O que e' um so' na tela, refeito a partir do painel em foco.
function syncScreen() {
  setHeaderTitle(cur.relay, cur.gle);
  document.title = cur.relay + ' · ' + cur.gle + ' — GLV';
  // O periodo real deste diagrama, nao o que sobrou do anterior -- sem isto,
  // trocar de um diagrama MMS a 500ms pra outro no default de 100ms deixava
  // o campo mostrando 500 pro segundo, mentindo sobre o que esta em vigor.
  if (cur.intervalMs != null) pollMs.value = cur.intervalMs;
  renderPollStatus(cur);
  varSearch.onFocus();
  // Aba nova, lista nova: o que sobrou na tela e' de outro rele.
  unreachCtl.reset();
  if (vbSourceCtl) vbSourceCtl.onFocus();
  if (addressCtl) addressCtl.reset();
  if (serCtl) serCtl.follow(cur.diagram, cur.relay);
}

function applyMeta(p, meta) {
  p.pages = meta.pages || [];
  p.varIndex = meta.var_index || {};
  p.relay = meta.relay;
  p.gle = meta.gle;
  p.page = '';
  p.noted = new Set();
  p.values = noValues();
  // scan_mode vem de tab(), embutido em meta() -- e' o que decide se o
  // controle de período existe neste diagrama. Cada troca zera o aviso do
  // período anterior: e' de outro diagrama, nao deste.
  p.scanMode = meta.scan_mode || 'telnet';
  p.periodNotice = null;
  if (meta.interval_ms != null) p.intervalMs = meta.interval_ms;
  setScreenPace();
  renderPageStrip(p);
  if (p === cur) syncScreen();
  return loadPage(p, meta.initial);
}

// Poe um diagrama num painel. `cur` ja' tem que ser o painel que fica em foco.
async function openIn(p, id) {
  const my = ++p.openSeq;
  p.pageSeq++;                          // uma pagina em viagem e' do anterior
  if (vbSourceCtl) vbSourceCtl.reset(p);
  p.diagram = id;
  p.gaveUp = false;
  setPaneNote(p, '');
  layoutPanes();
  renderTabs();
  if (p === cur) activate(id);
  try {
    const r = await fetch(withD('/meta', id), { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const meta = await r.json();
    if (my !== p.openSeq) return;       // pediram outro diagrama neste painel
    await applyMeta(p, meta);
    if (my !== p.openSeq) return;
    await loadGroupState(p);
    await loadHighlights(p);
    if (my !== p.openSeq) return;
    if (p === cur && notesCtl) notesCtl.reload(id, p.page);
    else loadNoted(p);
    pollValues(p);
  } catch (e) {
    console.warn('falha ao trocar de diagrama:', e);
    if (my !== p.openSeq) return;
    // O painel ja' se chama pelo nome novo: o desenho do anterior nao pode
    // continuar embaixo dele, vivo, como se fosse deste.
    clearPane(p);
    setPaneNote(p, 'não foi possível abrir o diagrama');
  }
}

// O servidor lembra qual diagrama esta ativo: e' o que um F5 reabre.
function activate(id) {
  fetch(withD('/diagrams/activate', id), { method: 'POST' }).catch(() => {});
}

// Clique na aba: se ja' esta na tela, so' ganha o foco; senao entra no painel
// em foco.
function showDiagram(id) {
  const at = paneOf(id);
  if (at) { focusPane(at); return; }
  lastSeen = cur.diagram;
  openIn(cur, id);
}

// =============================================================================
// LADO A LADO.
//
// Arrastar uma aba para o desenho (ou o botao "Abrir ao lado" dela) poe o
// segundo diagrama na tela; com os dois abertos, soltar substitui o daquele
// lado ou, se ele ja' esta no outro, troca os dois. Trocar de lado nao mexe em
// nenhum desenho -- so' na ordem em que os paineis aparecem --, entao o zoom, a
// rolagem e o stream de cada um seguem como estavam.
// =============================================================================
const SPLIT_KEY = 'glv-split';          // sessionStorage: e' desta aba do navegador

// As abas de pagina e o zoom sao de cada painel, mas com um painel so' ficam
// onde sempre estiveram: na largura da tela e no cabecalho. O elemento e' o
// mesmo e so' muda de lugar, entao nao ha' duas copias para manter iguais.
function seatControls(p, alone) {
  const pages = document.getElementById('pages');
  if (alone === (p.strip.parentNode === pages)) return;
  if (alone) {
    pages.append(p.strip);
    document.getElementById('zoom-slot').append(p.zoomBox);
  } else {
    p.view.before(p.strip);
    p.head.close.before(p.zoomBox);
  }
  markPageButton(p);
}

function layoutPanes() {
  const two = isSplit();
  document.body.classList.toggle('two-panes', two);
  for (const p of panes) {
    const at = shown.indexOf(p);
    p.root.hidden = at < 0;
    p.root.classList.toggle('focus', p === cur);
    p.root.style.order = at === 1 ? 2 : 0;       // a divisoria e' a 1
    p.root.style.flexGrow = !two ? 1 : at === 0 ? splitRatio : 1 - splitRatio;
    seatControls(p, !two && at === 0);
  }
  saveSplit();
}

// "+ Diagrama" sai desta pagina e volta para ela: sem guardar, abrir um
// terceiro diagrama desfaria o par que estava na tela.
function saveSplit() {
  try {
    if (!isSplit()) { sessionStorage.removeItem(SPLIT_KEY); return; }
    sessionStorage.setItem(SPLIT_KEY, JSON.stringify({
      ids: shown.map(p => p.diagram), focus: shown.indexOf(cur), ratio: splitRatio,
      zooms: shown.map(p => ({mode: p.mode, zoom: p.zoom})),
    }));
  } catch (e) { /* sem storage */ }
}

function savedSplit() {
  try {
    const d = JSON.parse(sessionStorage.getItem(SPLIT_KEY));
    const ok = d && Array.isArray(d.ids) && d.ids.length === 2 && d.ids[0] !== d.ids[1]
      && d.ids.every(tabFromId);
    return ok ? {
      ids: d.ids, focus: d.focus === 1 ? 1 : 0,
      ratio: d.ratio >= 0.2 && d.ratio <= 0.8 ? d.ratio : 0.5,
      zooms: Array.isArray(d.zooms) ? d.zooms : [],
    } : null;
  } catch (e) { return null; }
}

function focusPane(p) {
  if (p === cur) return;
  cur = p;
  layoutPanes();
  renderTabs();
  activate(p.diagram);
  if (!p.pages.length) return;          // ainda abrindo: `applyMeta` continua
  syncScreen();
  if (notesCtl) notesCtl.reload(p.diagram, p.page);
  invalidateDrawing(p);
  applyValues(p, p.values);
}

// side: 0 = esquerda, 1 = direita.
function openBeside(id, side) {
  if (isSplit()) {
    const here = shown[side], there = shown[1 - side];
    if (there.diagram === id) {
      zoomCtl.keepScale(() => { shown = [shown[1], shown[0]]; layoutPanes(); });
      if (there !== cur) focusPane(there);
      else renderTabs();
      return;
    }
    if (here.diagram === id) { focusPane(here); return; }
    lastSeen = here.diagram;
    cur = here;
    openIn(here, id);
    return;
  }
  // Arrastar o proprio diagrama que esta na tela tambem vale: o par dele e' o
  // ultimo que a pessoa viu.
  const stays = cur;
  const own = id === stays.diagram;
  const opens = own ? pairFor(id) : id;
  if (!opens) return;
  const fresh = panes.find(p => p !== stays);
  // Quem ja' estava na tela nao muda de zoom porque outro chegou.
  fresh.mode = 'page';
  zoomCtl.keepScale(() => {
    shown = (side === 0) === own ? [stays, fresh] : [fresh, stays];
    splitRatio = 0.5;
    layoutPanes();
  });
  if (!own) cur = fresh;
  openIn(fresh, opens);
}

function pairFor(id) {
  const last = tabFromId(lastSeen);
  if (last && last.id !== id) return last.id;
  const t = TABS.find(x => x.id !== id);
  return t ? t.id : null;
}

function clearPane(p) {
  stopStream(p);
  if (vbSourceCtl) vbSourceCtl.reset(p);
  p.view.replaceChildren();
  p.model = null;
  p.pages = [];
  p.page = '';
  p.values = noValues();
  p.strip.replaceChildren();
  setPaneState(p, false, '', '');
}

// Fecha o PAINEL. O diagrama continua aberto na aba dele, com a conexao.
function closePane(p) {
  const stays = otherPane(p);
  if (!stays) return;
  lastSeen = p.diagram;
  p.openSeq++; p.pageSeq++;             // o que ainda vier de viagem e' descartado
  clearPane(p);
  clearTimeout(p.search.timer);
  p.search = noSearch();
  p.diagram = null;
  zoomCtl.keepScale(() => { shown = [stays]; layoutPanes(); });
  if (stays !== cur) focusPane(stays);
  else renderTabs();
}

// --- o cabecalho de cada painel ----------------------------------------------
function renderPaneHead(p) {
  const h = p.head;
  const t = tabFromId(p.diagram);
  h.dot.setAttribute('data-status', t ? t.status : '');
  const who = t ? t.relay + ' · ' + t.gle : '';
  if (h.who.textContent !== who) h.who.textContent = who;
  h.who.title = t ? `${who} · ${t.ip || 'sem IP'}` : '';
}

function setPaneState(p, failed, text, full) {
  const el = p.head.state;
  el.classList.toggle('error', failed);
  if (el.textContent !== text) el.textContent = text;
  el.title = full;
}

function setPaneNote(p, text) {
  p.head.note.textContent = text;
  p.head.note.title = text;
}

(function setupPanes() {
  const viewer = document.getElementById('viewer');
  const divider = document.getElementById('pane-divider');
  divider.before(panes[0].root);
  divider.after(panes[1].root);

  for (const p of panes) {
    const h = p.head;
    // Na captura: o foco muda antes de qualquer ferramenta ver o clique, entao
    // o marcador e o arrasto do desenho ja' agem sobre o painel certo.
    p.root.addEventListener('mousedown', (e) => {
      if (!h.close.contains(e.target)) focusPane(p);
    }, true);
    h.close.addEventListener('click', () => closePane(p));
    h.el.addEventListener('pointerdown', (e) => {
      if (!e.target.closest('button')) dragCtl.arm(e, p.diagram);
    });
  }

  function setRatio(r) {
    zoomCtl.keepScale(() => { splitRatio = Math.min(0.8, Math.max(0.2, r)); layoutPanes(); });
  }
  divider.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    divider.setPointerCapture(e.pointerId);
    divider.classList.add('on');
  });
  divider.addEventListener('pointermove', (e) => {
    if (!divider.classList.contains('on')) return;
    const r = viewer.getBoundingClientRect();
    setRatio((e.clientX - r.left) / r.width);
  });
  divider.addEventListener('lostpointercapture', () => divider.classList.remove('on'));
  divider.addEventListener('dblclick', () => setRatio(0.5));
})();

// --- arrastar uma aba (ou o cabecalho de um painel) ----------------------------
// Pointer events, e nao o arrasto do HTML5: este ultimo nao existe no toque, nao
// deixa desenhar o que vai acontecer em cada metade e devolve o gesto so' no fim.
const dragCtl = (function setupDrag() {
  const THRESHOLD_PX = 6;               // abaixo disso ainda e' um clique
  const zones = Array.from(document.querySelectorAll('#pane-drop .drop-zone'));
  const ghost = document.getElementById('drag-ghost');
  let held = null;                      // null | {id, x, y, moving, over}
  let dropped = false;                  // engole o `click` que fecha um arrasto

  function nameOf(id) {
    const t = tabFromId(id);
    return t ? t.relay + ' · ' + t.gle : '';
  }

  // O que soltar em cada metade faz, dito ANTES de soltar.
  function describe(id, side) {
    const here = side ? 'direita' : 'esquerda';
    if (!isSplit()) {
      const pair = id === cur.diagram ? pairFor(id) : cur.diagram;
      return ['Abrir à ' + here,
              nameOf(pair) + ' fica à ' + (side ? 'esquerda' : 'direita')];
    }
    if (shown[side].diagram === id) return ['Já está aqui', ''];
    if (shown[1 - side].diagram === id) {
      return ['Trocar os lados', 'os dois diagramas invertem de lugar'];
    }
    return ['Trocar o diagrama da ' + here,
            'sai ' + nameOf(shown[side].diagram) + ' (a aba continua aberta)'];
  }

  function begin() {
    held.moving = true;
    zones.forEach((z, side) => {
      const [what, detail] = describe(held.id, side);
      z.querySelector('b').textContent = what;
      z.querySelector('span').textContent = detail;
      z.style.flexGrow = !isSplit() ? 1 : side ? 1 - splitRatio : splitRatio;
    });
    ghost.textContent = nameOf(held.id);
    document.body.classList.add('tab-drag');
    const tab = document.querySelector(`#tabs .tab[data-id="${CSS.escape(held.id)}"]`);
    if (tab) tab.classList.add('dragging');
  }

  function onMove(e) {
    // O botao foi solto fora da janela e o aviso nao chegou.
    if (!(e.buttons & 1)) { end(); return; }
    if (!held.moving) {
      if (Math.hypot(e.clientX - held.x, e.clientY - held.y) < THRESHOLD_PX) return;
      begin();
    }
    ghost.style.left = e.clientX + 'px';
    ghost.style.top = e.clientY + 'px';
    held.over = zones.findIndex(z => {
      const r = z.getBoundingClientRect();
      return e.clientX >= r.left && e.clientX <= r.right
          && e.clientY >= r.top && e.clientY <= r.bottom;
    });
    zones.forEach((z, side) => z.classList.toggle('over', side === held.over));
  }

  function end() {
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', end);
    window.removeEventListener('keydown', onKey, true);
    const was = held;
    held = null;
    if (!was || !was.moving) return was;
    document.body.classList.remove('tab-drag');
    zones.forEach(z => z.classList.remove('over'));
    document.querySelectorAll('#tabs .tab.dragging').forEach(t => t.classList.remove('dragging'));
    return was;
  }

  // Soltar em cima da propria aba ainda dispara o `click` dela, logo depois do
  // `pointerup` -- e quem desistiu no Esc nao pediu para abrir a aba.
  function forgetClick() { setTimeout(() => { dropped = false; }, 0); }

  function onUp() {
    const was = end();
    if (was && was.moving) { dropped = true; forgetClick(); }
    if (was && was.moving && was.over >= 0) openBeside(was.id, was.over);
  }

  // Na captura, e parando ali: o Esc que desiste do arrasto nao e' o mesmo que
  // limpa a busca.
  function onKey(e) {
    if (e.key !== 'Escape') return;
    const was = end();
    if (!was || !was.moving) return;
    e.stopPropagation();
    dropped = true;
    window.addEventListener('pointerup', forgetClick, {once: true});
  }

  return {
    arm(e, id) {
      // Com um diagrama so' nao ha com quem dividir a tela.
      if (e.button !== 0 || TABS.length < 2 || !id) return;
      if (e.target.closest('.close, .beside')) return;
      if (held) end();
      held = {id, x: e.clientX, y: e.clientY, moving: false, over: -1};
      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onUp);
      window.addEventListener('pointercancel', end);
      window.addEventListener('keydown', onKey, true);
    },
    busy() { return !!held; },
    justDropped() { return dropped; },
  };
})();

async function closeDiagram(id) {
  const t = tabFromId(id);
  const label = t ? (t.relay + ' · ' + t.gle) : id;
  if (!confirm('Fechar ' + label + '? A conexão dele é liberada.')) return;
  try {
    const r = await fetch('/diagrams/close?d=' + encodeURIComponent(id),
                          { method: 'POST' });
    if (id === cur.diagram) SelProgress.hide();
    const d = await r.json();
    TABS = d.diagrams || [];
    if (!TABS.length) { window.location.href = './novo'; return; }
    const p = paneOf(id);
    if (p && isSplit()) closePane(p);
    else if (p) await openIn(p, d.active || TABS[TABS.length - 1].id);
    else renderTabs();
  } catch (e) {
    alert('Falha ao fechar o diagrama: ' + e);
  }
}

// =============================================================================
// Fonte dos VB -- de onde vem cada Virtual Bit, segundo o SCD do projeto.
//
// Um bloco do GLE diz `VB023` e mais nada: nem quem publica, nem por qual
// GOOSE, nem como o bit se chama do outro lado. As tres coisas estao no SCD,
// e `web/glv/vb_source.py` faz a juncao (o `<ExtRef>` do assinante nomeia um
// ENDERECO dentro do publicador; o `sAddr` do publicador e' que diz que
// aquele endereco e' `PSV05`).
//
// Conectado ou nao, a camada vale; o que a conexao tira e' a TINTA. Com o rele
// sendo lido a cor do bloco e' o estado do bit, e pintar procedencia por cima
// seriam duas linguagens no mesmo desenho, com a mais importante das duas
// perdendo. Ao vivo sobram a assinatura e o cartao -- que e' justamente o que
// se quer com o rele na frente -- e o bloco continua dizendo o estado.
//
// Tres coisas de uma vez, que e' como foram escolhidas depois de desenhadas:
//   . a assinatura do SCD toma o lugar do comentario de porta que o GLE ja'
//     desenha ao lado do VB (o espaco ja' existe e ja' esta alinhado);
//   . a tinta de auditoria classifica o bloco -- assinado, qualidade GOOSE,
//     placeholder -- que e' a unica leitura que responde "o que o integrador
//     esqueceu" (so' desconectado, pelo motivo acima);
//   . o cartao no hover traz o ExtRef inteiro, para quem esta comissionando
//     aquele ponto.
// =============================================================================
vbSourceCtl = (function setupVbSource() {
  const group = document.getElementById('vbsrc-group');
  const btn = document.getElementById('vbsrc-toggle');
  const viewer = document.getElementById('viewer');
  const section = document.getElementById('vbsrc-section');
  const legend = document.getElementById('vbsrc-legend');
  if (!group || !btn || !viewer) return null;

  const KINDS = {
    signal:      {stroke: '#1f7a45', fill: '#e6f3ea', width: '1.8'},
    quality:     {stroke: '#2b4a6f', fill: '#e2eaf3', width: '1.8'},
    placeholder: {stroke: '#b8b5ad', fill: '#f2f0ea', width: '0.9',
                  dash: '2,1.6'},
  };
  const KIND_LABEL = {
    signal: 'com assinatura', quality: 'qualidade GOOSE',
    placeholder: 'placeholder',
  };

  // Uma resposta por diagrama: `/vb-source` manda o mapa inteiro (256 no
  // maximo) e o servidor le o SCD uma vez so'. Trocar de aba e voltar nao
  // repete nem a viagem nem o parse.
  //
  // O resto e' de cada painel (`p.vb`): `data` e' o payload do diagrama dele,
  // ou null; `touched` e' o que esta camada mexeu no SVG, para desfazer
  // exatamente isso -- o no da pagina e' cacheado e reaproveitado (ver
  // `pageSvgCache`), entao deixar rastro ali e' deixa-lo para sempre. O botao
  // e a legenda sao do painel em foco.
  const cache = {};
  let card = null;

  function svgNode(p) { return p.view.querySelector('svg'); }

  function normalise(name) {
    const m = /^VB0*(\d+)$/i.exec((name || '').trim());
    if (!m) return '';
    const n = String(m[1]);
    return 'VB' + (n.length >= 3 ? n : ('00' + n).slice(-3));
  }

  // O nome do publicador vai INTEIRO. Ele ja' foi encurtado aqui, tirando um
  // `QPC<n>_` inicial porque "o prefixo do painel se repete em todos" -- e nao
  // se repete: uma baia assina ATRAVESSANDO paineis. No SCD de referencia todo
  // assinante puxa de tres ou quatro paineis, e em cada um deles ha' ao menos
  // um par que desaba no mesmo rotulo sem o prefixo (QPC1_TR2_UPC2 e
  // QPC2_TR2_UPC2 viravam os dois `TR2_UPC2`, na mesma pagina). Num mapa de
  // assinatura GOOSE a pergunta E' de qual rele veio o bit, e meia resposta
  // ambigua e' pior que uma linha mais larga. Quem precisar do detalhe tem o
  // cartao, que sempre mostrou o nome cheio.
  function signature(r) {
    if (r.kind === 'placeholder') return '';
    if (r.kind === 'quality') return r.ied + ' · ' + r.cb;
    return r.ied + ' · ' + r.ln;
  }

  function bitLabel(r) {
    if (r.kind === 'placeholder') return '';
    return r.kind === 'quality' ? 'saúde GOOSE' : (r.bit || '(sem sAddr)');
  }

  function vbGroups(svg) {
    return Array.from(svg.querySelectorAll('g.symbol-grp[data-bit]'))
      .filter(g => normalise(g.getAttribute('data-bit')));
  }

  function recordOf(p, g) {
    const data = p.vb.data;
    if (!data || !data.sources) return null;
    return data.sources[normalise(g.getAttribute('data-bit'))] || null;
  }

  // -- pintar / despintar ---------------------------------------------------

  function paint(el, prop, value) {
    // `!important` na mao: as regras de estado (`.element-symbol.bit-unknown`)
    // ja' sao `!important`, e um `style` sem ele perde para elas. Foi assim
    // que a primeira versao saiu inteiramente branca.
    el.style.setProperty(prop, value, 'important');
  }

  function apply(p) {
    const svg = svgNode(p);
    const {on, data, connected} = p.vb;
    if (!svg || !on || !data) return;
    clearSvg(p);
    const touched = p.vb.touched;
    const layer = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    layer.setAttribute('class', 'vbsrc-layer');
    for (const g of vbGroups(svg)) {
      const r = recordOf(p, g);
      if (!r) continue;
      const c = KINDS[r.kind] || KINDS.placeholder;
      g.style.setProperty('cursor', 'help');
      touched.push(g);
      // Conectado, o preenchimento do bloco pertence ao estado do bit: a
      // camada nao encosta nele. O texto e o cartao saem nos dois casos.
      const rect = connected ? null : g.querySelector('rect');
      if (rect) {
        paint(rect, 'fill', c.fill);
        paint(rect, 'stroke', c.stroke);
        paint(rect, 'stroke-width', c.width);
        if (c.dash) paint(rect, 'stroke-dasharray', c.dash);
        touched.push(rect);
      }
      // O comentario de porta e' o unico texto ja' reservado e ja' alinhado
      // ao lado do bloco. Um placeholder mantem o do GLE, apagado: nao ha
      // assinatura para por no lugar dele.
      const pc = g.querySelector('text.port-comment');
      if (!pc) continue;
      if (r.kind === 'placeholder') {
        pc.style.setProperty('opacity', '.35');
        touched.push(pc);
        continue;
      }
      pc.style.setProperty('display', 'none');
      touched.push(pc);
      const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      t.setAttribute('x', pc.getAttribute('x'));
      t.setAttribute('y', pc.getAttribute('y'));
      t.setAttribute('font-family', 'monospace');
      t.setAttribute('font-size', '5.4');
      t.setAttribute('font-weight', 'bold');
      t.setAttribute('fill', c.stroke);
      t.setAttribute('pointer-events', 'none');
      t.textContent = signature(r) + ' → ' + bitLabel(r);
      layer.appendChild(t);
    }
    svg.appendChild(layer);
  }

  function clearSvg(p) {
    const svg = svgNode(p);
    for (const el of p.vb.touched) {
      el.style.removeProperty('fill');
      el.style.removeProperty('stroke');
      el.style.removeProperty('stroke-width');
      el.style.removeProperty('stroke-dasharray');
      el.style.removeProperty('display');
      el.style.removeProperty('opacity');
      el.style.removeProperty('cursor');
      // `removeProperty` esvazia a declaracao e deixa o `style=""` no
      // elemento. Sem efeito nenhum, mas o no da pagina fica no cache com o
      // atributo vazio, e "o desenho volta como estava" deixa de ser
      // literal. So' sai quando esta vazio: se outra coisa tiver posto uma
      // propriedade ali, o atributo nao esta vazio e nao e' nosso.
      if (!el.getAttribute('style')) el.removeAttribute('style');
    }
    p.vb.touched = [];
    if (svg) svg.querySelectorAll('g.vbsrc-layer').forEach(n => n.remove());
    hideCard();
  }

  // -- cartao no hover ------------------------------------------------------

  function ensureCard(view) {
    if (!card) {
      card = document.createElement('div');
      card.id = 'vbsrc-card';
      card.hidden = true;
    }
    // Reancorar, e nao so' criar uma vez: `loadPage` troca o conteudo do
    // visualizador com `replaceChildren`, que leva o cartao junto. Guardar a
    // referencia bastava para o `if (card)` passar e devolver um no fora do
    // documento -- o hover parava de mostrar qualquer coisa, em silencio,
    // a partir da primeira troca de pagina.
    if (card.parentNode !== view) view.appendChild(card);
    return card;
  }

  function hideCard() { if (card) card.hidden = true; }

  function cardHtml(vb, r) {
    const row = (k, v) => '<div><span class="k">' + k + '</span>' + esc(v) + '</div>';
    if (r.kind === 'placeholder') {
      return '<div class="t">' + esc(vb) + '</div>'
           + row('ExtRef', 'sem publicador (placeholder)')
           + (r.desc ? row('Descrição', r.desc) : '');
    }
    let h = '<div class="t">' + esc(vb) + (r.desc ? ' — ' + esc(r.desc) : '') + '</div>';
    h += row('IED', r.ied);
    h += row('GoCB', (r.ld_cb ? r.ld_cb + '/' : '') + r.cb);
    if (r.kind === 'quality') {
      h += row('Assina', 'a saúde da mensagem GOOSE');
      h += '<div><span class="k">Relay Word</span>'
         + '<span class="bit">a qualidade não tem bit</span></div>';
      return h;
    }
    h += row('LD / LN', r.ld + ' / ' + r.ln);
    h += row('Dado', r.do + '.' + r.da);
    h += '<div><span class="k">Relay Word</span><span class="bit">'
       + esc(r.bit || 'o publicador não mapeia este ponto') + '</span></div>';
    return h;
  }

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  // Delegado no visualizador, e registrado UMA vez. Por bloco seria um par
  // de listeners por `apply()`, e `apply()` roda de novo a cada troca de
  // pagina e a cada religada do botao -- o no da pagina volta do cache com
  // os listeners da vez anterior ainda nele.
  function groupUnder(node) {
    return node && node.closest ? node.closest('g.symbol-grp[data-bit]') : null;
  }

  viewer.addEventListener('mouseover', (e) => {
    const p = paneAt(e.target);
    if (!p || !p.vb.on) return;
    const g = groupUnder(e.target);
    if (!g) return;
    const r = recordOf(p, g);
    if (!r) return;
    const view = p.view;
    const c = ensureCard(view);
    c.className = r.kind === 'quality' ? 'quality' : '';
    c.innerHTML = cardHtml(g.getAttribute('data-bit'), r);
    c.hidden = false;
    const vb = view.getBoundingClientRect();
    const gb = g.getBoundingClientRect();
    // Dentro do visualizador, sempre: o cartao mede ate 320 px e o bloco
    // pode estar encostado na borda direita da folha.
    const left = Math.min(gb.right - vb.left + 12 + view.scrollLeft,
                          view.scrollLeft + vb.width - 332);
    c.style.left = Math.max(view.scrollLeft + 8, left) + 'px';
    c.style.top = (gb.top - vb.top + view.scrollTop - 6) + 'px';
  });

  viewer.addEventListener('mouseout', (e) => {
    // Andar entre dois filhos do MESMO bloco tambem dispara mouseout; so'
    // sair do bloco fecha o cartao.
    if (groupUnder(e.target) !== groupUnder(e.relatedTarget)) hideCard();
  });

  // -- painel ---------------------------------------------------------------

  function renderLegend() {
    if (!section || !legend) return;
    const {on, data, connected} = cur.vb;
    if (!on || !data) { section.hidden = true; return; }
    section.hidden = false;
    let h = '';
    if (data.scd) {
      h += '<div class="head">' + esc(data.scd)
         + (data.ied ? ' · IED <b>' + esc(data.ied) + '</b>'
                       + (data.matched_by ? ' (por ' + esc(data.matched_by) + ')' : '')
                     : '') + '</div>';
    }
    if (data.error) h += '<div class="err">' + esc(data.error) + '</div>';
    // A legenda EXPLICA a tinta, e ao vivo nao ha tinta. Repetir as contagens
    // aqui seria legendar um desenho que nao esta na tela: o que o visitante
    // ve nos blocos e' o estado dos bits.
    if (connected) {
      h += '<div class="note">Ao vivo, só a assinatura: a cor dos blocos é o '
         + 'estado dos bits.</div>';
      legend.innerHTML = h;
      return;
    }
    const census = data.census || {};
    const total = Object.values(census).reduce((a, b) => a + b, 0);
    // Do RELE inteiro, nao da pagina aberta: e' a pergunta que a tinta
    // responde ("o que o integrador esqueceu"), e num painel ao lado de uma
    // pagina de 18 VB a contagem de 256 precisa dizer de onde vem.
    if (total) h += '<div class="head">' + total + ' VB do IED:</div>';
    for (const kind of ['signal', 'quality', 'placeholder']) {
      if (!(kind in census)) continue;
      h += '<div class="row"><span class="sw ' + kind + '"></span>'
         + census[kind] + ' ' + KIND_LABEL[kind] + '</div>';
    }
    legend.innerHTML = h;
  }

  // -- ligar / desligar -----------------------------------------------------

  async function load(id) {
    if (cache[id] !== undefined) return cache[id];
    try {
      const r = await fetch(withD('/vb-source', id), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      cache[id] = await r.json();
    } catch (e) {
      cache[id] = {sources: {}, census: {},
                   error: 'falha ao ler a fonte dos VB: ' + e};
    }
    return cache[id];
  }

  function paintButton() {
    btn.setAttribute('aria-pressed', cur.vb.on ? 'true' : 'false');
    btn.classList.toggle('active', cur.vb.on);
  }

  async function turnOn(p) {
    const want = p.diagram;
    // A primeira ligada de cada diagrama paga o parse do SCD -- medido em
    // 1536 ms no `substation_demo.scd` de 22 MB, que e' o tamanho real de
    // uma subestacao. Um segundo e meio de botao mudo depois do clique e' o
    // que faz alguem clicar de novo.
    const label = btn.querySelector('span');
    const was = label ? label.textContent : '';
    if (label && cache[want] === undefined) label.textContent = 'lendo SCD...';
    btn.disabled = true;
    let payload;
    try {
      payload = await load(want);
    } finally {
      btn.disabled = false;
      if (label) label.textContent = was;
    }
    // O visitante pode ter trocado o diagrama deste painel durante a viagem, e
    // ai' esta resposta e' de outro rele. Ter conectado no meio nao invalida
    // nada: `apply()` le `connected` na hora de desenhar.
    if (want !== p.diagram) return;
    p.vb.data = payload;
    p.vb.on = true;
    apply(p);
    paintButton();
    renderLegend();
  }

  function turnOff(p) {
    p.vb.on = false;
    clearSvg(p);
    paintButton();
    renderLegend();
  }

  btn.addEventListener('click', () => { cur.vb.on ? turnOff(cur) : turnOn(cur); });

  return {
    // Pagina nova no mesmo diagrama: o SVG e' outro no e nao tem a camada.
    onPageChange(p) { if (p.vb.on) apply(p); },
    // Diagrama novo no painel: outro rele, outro SCD, e a camada volta
    // desligada. Sem isto o mapa de um diagrama pintaria os VB de outro, que
    // tem os mesmos nomes.
    reset(p) { p.vb.data = null; if (p.vb.on) turnOff(p); },
    // O foco mudou de painel: o botao e a legenda passam a falar do outro.
    onFocus() { paintButton(); renderLegend(); },
    // Conectar nao desliga a camada, muda o que ela desenha. Repintar aqui
    // e' o que troca a tinta pela assinatura sozinha no instante em que o
    // rele entra, e o contrario quando ele sai. Chamada a cada volta da
    // faixa de abas (2 s), entao so' a MUDANCA de estado faz trabalho.
    onConnection(p, isConnected) {
      const was = p.vb.connected;
      p.vb.connected = !!isConnected;
      if (was === p.vb.connected || !p.vb.on) return;
      apply(p);
      if (p === cur) renderLegend();
    },
  };
})();

(function setupConnToggle() {
  const btn = document.getElementById('conn-toggle');
  if (!btn) return;
  btn.addEventListener('click', async () => {
    // O diagrama de QUANDO o botao foi apertado: o foco pode mudar de painel
    // enquanto o servidor responde.
    const p = cur;
    const t = tabFromId(p.diagram);
    if (!t) return;
    btn.disabled = true;
    try {
      if (t.connected || t.status === 'connecting') {
        await fetch(withD('/disconnect', t.id), { method: 'POST' });
        // Quem cancelou foi o usuario: a barra sai na hora, sem esperar o
        // job sumir do registro.
        SelProgress.hide();
        await refreshTabs();
        // Volta tudo a indeterminado na proxima volta do poll.
        pollValues(p);
        return;
      }
      // Conectar nao bloqueia a resposta: o servidor responde 202 com o id do
      // job e a barra acompanha o resto (a descoberta de bits num FID sem
      // cache leva minutos). Por isso e' fetch + track, e nao
      // SelProgress.post -- este daria a barra por encerrada no 202.
      SelProgress.begin('Conectando ao relé...');
      const r = await fetch(withD('/connect', t.id), { method: 'POST' });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        const msg = d.error || ('falha ao conectar (HTTP ' + r.status + ')');
        SelProgress.fail(msg);
        alert(msg);
        await refreshTabs();
        return;
      }
      if (d.job) SelProgress.track(d.job, {from: 0, to: 100});
      await refreshTabs();
    } catch (e) {
      SelProgress.fail(String(e));
      alert('Falha ao conectar: ' + e);
    } finally {
      btn.disabled = false;
      updateConnButton();
    }
  });
})();

// A faixa de abas se atualiza sozinha: e' por ela que uma conexao que falha
// em segundo plano aparece (bolinha vermelha + motivo no title).
setInterval(refreshTabs, 2000);
valuesTick();

(async function start() {
  const id = BOOT.active || (TABS[0] && TABS[0].id) || null;
  if (!id) { layoutPanes(); renderTabs(); return; }
  const saved = savedSplit();
  if (saved) {
    // O ativo do servidor e' quem fica em foco: depois de um F5 ele e' um dos
    // dois que estavam na tela; depois de "+ Diagrama" e' o recem-aberto, que
    // entra no painel que estava em foco.
    const at = saved.ids.indexOf(id);
    const side = at >= 0 ? at : saved.focus;
    shown = side === 0 ? [panes[0], panes[1]] : [panes[1], panes[0]];
    splitRatio = saved.ratio;
    cur.diagram = id;
    shown.forEach((p, i) => zoomCtl.restore(p, saved.zooms[i]));
    await openIn(otherPane(cur), saved.ids[1 - side]);
    await openIn(cur, id);
    return;
  }
  await openIn(cur, id);
})();
