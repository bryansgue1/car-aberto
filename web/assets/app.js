// CAR Aberto — shared header, footer and helpers.
export const fmt = (n, d = 0) => n == null ? '—' :
  Number(n).toLocaleString('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d });
export const esc = s => String(s ?? '—').replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export async function api(path, params) {
  const q = params ? '?' + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null)) : '';
  const r = await fetch(path + q);
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}

// Mark: a land parcel outline (the CAR perimeter) with an ipê-yellow survey point.
const LOGO = `<svg viewBox="0 0 32 32" aria-hidden="true">
  <path d="M5 9.5 15 4l12 5-2.5 15.5L12 28 4.5 20Z" fill="#1f5a40" stroke="#fff" stroke-width="2" stroke-linejoin="round"/>
  <path d="M10 17c3-3.5 7-4 12-2.5" fill="none" stroke="#9fd3b4" stroke-width="1.6" stroke-linecap="round"/>
  <circle cx="24.5" cy="24.5" r="3.6" fill="var(--ipe)" stroke="#0d2b20" stroke-width="1.5"/></svg>`;
const PAGES = [['index.html', 'Início'], ['mapa.html', 'Mapa'], ['carteira.html', 'Verificar carteira'],
               ['recorte.html', 'Baixar recorte'], ['fila.html', 'Fila de análise'], ['painel.html', 'Painel'], ['dados.html', 'API'],
               ['ajuda.html', 'Ajuda']];

export function chrome() {
  const here = location.pathname.split('/').pop() || 'index.html';
  const nav = PAGES.map(([h, t]) => `<a href="${h}"${h === here ? ' aria-current="page"' : ''}>${t}</a>`).join('');
  // Skip link for keyboard and screen-reader users: jumps past the header to the page's <main>.
  const main = document.querySelector('main');
  if (main && !main.id) main.id = 'conteudo';
  document.body.insertAdjacentHTML('afterbegin', `
    <a class="skip" href="#${main?.id || 'conteudo'}">Ir para o conteúdo</a>
    <header class="site-header"><div class="wrap">
      <a class="logo" href="index.html">${LOGO}<span>CAR <b>Aberto</b></span></a>
      <nav class="nav" id="nav" aria-label="Principal">${nav}</nav>
      <button class="btn btn-ghost btn-sm menu-btn" aria-controls="nav" aria-expanded="false">Menu</button>
    </div></header>`);
  const btn = document.querySelector('.menu-btn');
  btn.onclick = () => btn.setAttribute('aria-expanded', document.getElementById('nav').classList.toggle('open'));
  if (!document.body.dataset.nofooter) {
    document.body.insertAdjacentHTML('beforeend', `
      <footer class="site-footer"><div class="wrap">
        <div class="disclaimer"><strong>CAR Aberto</strong> é um projeto independente e de código aberto.
          Não é um serviço oficial do governo. Dados públicos do Sicar / Serviço Florestal Brasileiro e malhas do IBGE,
          atualizados diariamente. Os indicadores de qualidade são calculados por nós e não substituem a análise oficial.</div>
        <div><a href="dados.html">API e dados</a> · <a href="dicionario.html">Dicionário de dados</a> · <a href="docs">OpenAPI</a> · <a href="casos.html">Casos de uso</a> · <a href="verificar.html">Verificar comprovante</a> · <a href="evidencias.html">Evidências (Desafio 3)</a> · <a href="comparativo.html">Portal oficial e CAR Aberto</a> · <a href="fontes">Fontes e versões</a> · <a href="acessibilidade.html">Acessibilidade</a> · <a href="privacidade.html">Privacidade</a></div>
      </div></footer>`);
  }
  chatWidget();
  vlibras();
  avisoCopiaAntiga();
}

// Stale-data notice: if a state's copy is more than 2 days old (Sicar unreachable, job failed),
// say so on every page instead of letting old data pass for today's.
async function avisoCopiaAntiga() {
  try {
    const s = JSON.parse(sessionStorage.getItem('saude') || 'null') || await api('saude');
    sessionStorage.setItem('saude', JSON.stringify(s));
    const hoje = new Date(); hoje.setHours(12);
    const velhas = Object.entries(s.copias || {}).filter(([, d]) => (hoje - new Date(d + 'T12:00')) / 864e5 > 2);
    if (!velhas.length) return;
    const br = d => new Date(d + 'T12:00').toLocaleDateString('pt-BR');
    document.querySelector('.site-header').insertAdjacentHTML('afterend', `<div class="stale" role="status">
      Atenção: ${velhas.map(([uf, d]) => `a cópia de ${esc(uf)} é de ${br(d)}`).join('; ')}. As respostas desses estados
      refletem o Sicar naquela data.</div>`);
  } catch { /* the notice is a courtesy: never break the page for it */ }
}

// VLibras: the federal government's Portuguese-to-Libras translator (vlibras.gov.br). Its script
// is loaded from gov.br only; it reads the text the reader points at, nothing else.
function vlibras() {
  document.body.insertAdjacentHTML('beforeend', `<div vw class="enabled"><div vw-access-button class="active"></div>
    <div vw-plugin-wrapper><div class="vw-plugin-top-wrapper"></div></div></div>`);
  const s = document.createElement('script');
  s.src = 'https://vlibras.gov.br/app/vlibras-plugin.js';
  s.onload = () => new window.VLibras.Widget('https://vlibras.gov.br/app');
  document.body.appendChild(s);
}

// Unified search box: CAR code, a point (decimal, degrees-minutes-seconds, Google Maps or
// OpenStreetMap link) or municipality. onPick(result) receives
// {tipo:'ponto',lat,lon} | {tipo:'imovel',...row} | {tipo:'municipio',...row}.
export function searchBox(input, onPick) {
  const box = document.createElement('div');
  box.className = 'suggest';
  box.setAttribute('role', 'listbox');
  input.parentElement.appendChild(box);
  let items = [], active = -1, timer;
  const close = () => { box.classList.remove('open'); active = -1; };
  const render = () => {
    box.innerHTML = items.map((it, i) => `<button type="button" role="option" class="${i === active ? 'active' : ''}" data-i="${i}">
      <span>${esc(it.label)}</span><span class="k">${esc(it.kind)}</span></button>`).join('');
    box.classList.toggle('open', items.length > 0);
  };
  const pick = it => { close(); input.value = it.label; onPick(it.value); };
  box.addEventListener('mousedown', e => { const b = e.target.closest('button'); if (b) { e.preventDefault(); pick(items[+b.dataset.i]); } });
  input.addEventListener('input', () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 2) { items = []; render(); return; }
    timer = setTimeout(async () => {
      try {
        const r = await api('busca', { q });
        if (r.tipo === 'ponto') items = [{ label: `${r.lat.toFixed(6)}, ${r.lon.toFixed(6)}`, kind: 'coordenada', value: r }];
        else if (r.tipo === 'imovel') items = r.resultados.map(x => ({ label: x.cod_imovel, kind: `${x.municipio} · imóvel`, value: { tipo: 'imovel', ...x } }));
        else items = r.resultados.map(x => ({ label: `${x.municipio} (${x.uf})`, kind: `${fmt(x.imoveis)} imóveis`, value: { tipo: 'municipio', ...x } }));
        active = items.length ? 0 : -1; render();
      } catch { items = []; render(); }
    }, 160);
  });
  input.addEventListener('keydown', e => {
    if (!box.classList.contains('open')) return;
    if (e.key === 'ArrowDown') { active = (active + 1) % items.length; render(); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { active = (active - 1 + items.length) % items.length; render(); e.preventDefault(); }
    else if (e.key === 'Enter' && active >= 0) { pick(items[active]); e.preventDefault(); }
    else if (e.key === 'Escape') close();
  });
  input.addEventListener('blur', () => setTimeout(close, 120));
}

export const SEARCH_ICON = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
  <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>`;

// Floating assistant: answers in Portuguese from the platform's own data (POST /chat).
function chatWidget() {
  document.body.insertAdjacentHTML('beforeend', `
    <button class="chat-fab btn btn-primary" aria-controls="chat" aria-expanded="false" aria-label="Pergunte ao CAR Aberto">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z"/></svg>
      <span>Pergunte ao CAR Aberto</span></button>
    <section class="chat" id="chat" hidden aria-label="Assistente">
      <header><b>Assistente CAR Aberto</b><button class="chat-x" aria-label="Fechar">×</button></header>
      <div class="chat-log" aria-live="polite">
        <div class="msg bot">Olá! Pergunte sobre imóveis, municípios, a fila de análise, embargos ou desmatamento.
          Ex.: “Quantos imóveis de Monteiro estão na fila?” Não digite dados pessoais.</div>
      </div>
      <form class="chat-in"><input class="input" id="chat-q" maxlength="1000" placeholder="Sua pergunta" aria-label="Sua pergunta">
        <button class="btn btn-dark">Enviar</button></form>
    </section>`);
  const fab = document.querySelector('.chat-fab'), box = document.getElementById('chat');
  const log = box.querySelector('.chat-log'), form = box.querySelector('form'), input = form.querySelector('input');
  const hist = [];
  const toggle = open => { box.hidden = !open; fab.hidden = open; fab.setAttribute('aria-expanded', open); if (open) input.focus(); };
  fab.onclick = () => toggle(true);
  box.querySelector('.chat-x').onclick = () => toggle(false);
  // Replies are plain text; links are made clickable after escaping.
  const render = t => esc(t).replace(/https?:\/\/[^\s)<]+/g, u => `<a href="${u}" target="_blank" rel="noopener">${u}</a>`)
    .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/\n/g, '<br>');
  const add = (cls, html) => { log.insertAdjacentHTML('beforeend', `<div class="msg ${cls}">${html}</div>`); log.scrollTop = log.scrollHeight; return log.lastElementChild; };
  form.onsubmit = async e => {
    e.preventDefault();
    const q = input.value.trim(); if (!q) return;
    input.value = ''; add('me', esc(q)); hist.push({ role: 'user', content: q });
    const wait = add('bot wait', 'Consultando os dados…');
    try {
      const r = await fetch('chat', { method: 'POST', headers: { 'content-type': 'application/json' },
                                      body: JSON.stringify({ mensagens: hist.slice(-12) }) });
      const d = await r.json();
      const txt = r.ok ? d.resposta : (d.detail || 'Erro ao consultar o assistente.');
      wait.classList.remove('wait'); wait.innerHTML = render(txt);
      if (r.ok) hist.push({ role: 'assistant', content: txt }); else hist.pop();
    } catch { wait.classList.remove('wait'); wait.textContent = 'Sem conexão com o assistente.'; hist.pop(); }
  };
}

// Verdict of /lote: label and icon, so colour is never the only cue.
export const PARECER = {
  impedimento: { t: 'Impedimento', d: 'O Manual de Crédito Rural veda o crédito: CAR cancelado ou suspenso, embargo, terra indígena homologada, quilombo titulado',
    i: '<circle cx="12" cy="12" r="10"/><path d="m5 5 14 14"/>' },
  condicionado: { t: 'Condicionado', d: 'Crédito só com documento: desmatamento após 31/07/2019 (ASV, PRAD, TAC ou laudo), unidade de conservação (plano de manejo)',
    i: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6M9 13h6M9 17h4"/>' },
  atencao: { t: 'Atenção', d: 'Não impede, mas pede um olhar: notificação pendente, duplicado, desmatamento 2008–2019, terra em demarcação',
    i: '<circle cx="12" cy="12" r="10"/><path d="M12 7v6M12 16.5v.5"/>' },
  ok: { t: 'Nada encontrado', d: 'Nenhum problema nas verificações feitas (veja abaixo o que ainda não é verificado)',
    i: '<circle cx="12" cy="12" r="10"/><path d="m7.5 12.5 3 3 6-6.5"/>' },
  nao_encontrado: { t: 'Não encontrado', d: 'Nenhum imóvel do CAR para esta entrada',
    i: '<circle cx="12" cy="12" r="10"/><path d="M8 12h8"/>' },
};
export const paBadge = k => `<span class="pa ${k}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"
  stroke-width="2.2" stroke-linecap="round" aria-hidden="true">${PARECER[k].i}</svg>${PARECER[k].t}</span>`;

// State picker: the states loaded in the API, Paraíba first by default; the choice lives in ?uf=.
export const UF_NOMES = { AC: 'Acre', AL: 'Alagoas', AM: 'Amazonas', AP: 'Amapá', BA: 'Bahia', CE: 'Ceará', DF: 'Distrito Federal',
  ES: 'Espírito Santo', GO: 'Goiás', MA: 'Maranhão', MG: 'Minas Gerais', MS: 'Mato Grosso do Sul', MT: 'Mato Grosso', PA: 'Pará',
  PB: 'Paraíba', PE: 'Pernambuco', PI: 'Piauí', PR: 'Paraná', RJ: 'Rio de Janeiro', RN: 'Rio Grande do Norte', RO: 'Rondônia',
  RR: 'Roraima', RS: 'Rio Grande do Sul', SC: 'Santa Catarina', SE: 'Sergipe', SP: 'São Paulo', TO: 'Tocantins' };
export const ufAtual = () => (new URLSearchParams(location.search).get('uf') || 'PB').toUpperCase();
export async function ufSelect(sel, onChange) {
  const ufs = (await api('saude').catch(() => ({ ufs: ['PB'] }))).ufs;
  const atual = ufs.includes(ufAtual()) ? ufAtual() : ufs.includes('PB') ? 'PB' : ufs[0];
  sel.innerHTML = ufs.map(u => `<option value="${u}"${u === atual ? ' selected' : ''}>${esc(UF_NOMES[u] || u)}</option>`).join('');
  sel.value = atual;
  sel.onchange = () => onChange(sel.value);
  return atual;
}

// Vector-tile URL tagged with the date of each state's copy: tiles stay cacheable, and a rebuilt
// database gets new URLs instead of colours from before the rebuild.
export async function tilesUrl() {
  const v = await api('saude').then(s => Object.values(s.copias || {}).join('').replace(/-/g, '')).catch(() => '');
  return location.origin + location.pathname.replace(/[^/]*$/, '') + 'tiles/{z}/{x}/{y}.pbf' + (v ? '?v=' + v : '');
}
