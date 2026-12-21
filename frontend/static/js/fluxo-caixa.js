/* Contas a Pagar · Fluxo de Caixa. Só exibe: todos os totais vêm da API, em centavos. */
(() => {
  'use strict';
  const raiz = document.getElementById('fluxo-caixa');
  if (!raiz) return;
  const $ = (id) => document.getElementById(`fx-${id}`);
  const ABAS = ['visao', 'lancamentos', 'saldos', 'pendencias'];
  const LIMITE_URL = 2000;
  const MAX_CAMINHOS = 60;
  const DICA_FASE = {
    realizado: ['Realizado no mês', 'ok'], projetado: ['Projetado', ''], aberto: ['Vencido ou vence hoje', 'atencao'],
    sem_programacao: ['Recebível sem previsão válida', 'atencao'], baixa_futura: ['Baixa com data futura', 'atencao'],
  };

  const ORIGEM = {
    recorrente: 'Fornecedor recorrente', recorrente_acordo: 'Recorrente em acordo',
    fora: 'Fora da recorrência', sem_vinculo: 'Recorrência em revisão',
  };

  const inicial = new URLSearchParams(location.search);
  const valido = (nome, opcoes, padrao) => (opcoes.includes(inicial.get(nome)) ? inicial.get(nome) : padrao);
  const estado = {
    empresa: /^\d{1,4}$/.test(inicial.get('empresa') || '') ? inicial.get('empresa') : '',
    horizonte: valido('horizonte', ['30', '60', '90'], '90'),
    agrupar: valido('agrupar', ['dia', 'semana', 'mes'], 'semana'),
    estimativas: inicial.get('estimativas') === 'true',
    contasFora: new Set(),
    aba: valido('aba', ABAS, 'visao'),
    lanc: { fase: '', tipo: '', natureza: '', origem: '', q: '', page: 1 },
  };
  let dados = null;
  const abertos = new Set(); // caminhos abertos na matriz, em JSON
  const filhos = new Map(); // caminho em JSON -> nós logo abaixo
  const emAndamento = {};

  // ------------------------------------------------------------ utilitários

  // Textos do MV entram sempre por textContent, nunca como HTML.
  function el(tag, atributos = {}, ...conteudo) {
    const no = document.createElement(tag);
    Object.entries(atributos).forEach(([nome, valor]) => {
      if (valor === false || valor === null || valor === undefined) return;
      if (nome.startsWith('on')) no.addEventListener(nome.slice(2), valor);
      else if (nome === 'style') no.style.cssText = valor;
      else no.setAttribute(nome, valor === true ? '' : valor);
    });
    no.append(...conteudo.filter((c) => c !== null && c !== undefined && c !== false));
    return no;
  }
  const svg = (tag, atributos, ...conteudo) => {
    const no = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.entries(atributos).forEach(([nome, valor]) => no.setAttribute(nome, valor));
    no.append(...conteudo);
    return no;
  };
  const numero = (c) => (c / 100).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dinheiro = (c) => (c === null || c === undefined ? 'A confirmar' : (c / 100).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' }));
  const inteiro = (n) => Number(n).toLocaleString('pt-BR');
  const plural = (n, um, varios) => `${inteiro(n)} ${n === 1 ? um : varios}`;
  const data = (iso) => (iso ? String(iso).slice(0, 10).split('-').reverse().join('/') : 'Sem data');
  const selo = (texto, tipo) => el('span', { class: `fx-selo${tipo ? ` fx-selo--${tipo}` : ''}` }, texto);

  function filtros() {
    const p = new URLSearchParams({ horizonte: estado.horizonte, agrupar: estado.agrupar });
    if (estado.empresa !== '') p.set('empresa', estado.empresa);
    if (estado.estimativas) p.set('estimativas', 'true');
    if (estado.contasFora.size) p.set('contas_fora', [...estado.contasFora].join(','));
    return p;
  }
  function filtrosLancamentos() {
    const p = filtros();
    ['fase', 'tipo', 'natureza', 'origem', 'q'].forEach((nome) => estado.lanc[nome] && p.set(nome, estado.lanc[nome]));
    return p;
  }

  // Cada canal mantém só o último pedido: resposta atrasada não sobrescreve a nova.
  async function buscar(canal, url, parametros, sinal) {
    if (!sinal) {
      emAndamento[canal]?.abort();
      emAndamento[canal] = new AbortController();
      sinal = emAndamento[canal].signal;
    }
    const resposta = await fetch(parametros ? `${url}?${parametros}` : url, {
      signal: sinal, headers: { Accept: 'application/json' }, credentials: 'same-origin',
    });
    const tipo = resposta.headers.get('Content-Type') || '';
    if (resposta.redirected || (resposta.ok && !tipo.includes('json'))) {
      location.reload(); // sessão vencida: o servidor leva ao login e volta para cá
      throw new DOMException('Sessão encerrada', 'AbortError');
    }
    const corpo = tipo.includes('json') ? await resposta.json() : {};
    if (corpo.login) {
      location.assign(corpo.login);
      throw new DOMException('Sessão encerrada', 'AbortError');
    }
    if (!resposta.ok) throw new Error(corpo.erro || 'Não foi possível consultar o fluxo de caixa agora.');
    return corpo;
  }
  function falhou(erro, repetir) {
    if (erro.name === 'AbortError') return;
    $('erro-texto').textContent = erro instanceof TypeError ? 'Sem conexão com o Receita Certa.' : erro.message;
    $('erro').hidden = false;
    $('tentar').onclick = () => { $('erro').hidden = true; repetir(); };
  }

  function guardarUrl() {
    const p = filtros();
    p.delete('contas_fora');
    p.set('aba', estado.aba);
    history.replaceState(null, '', `?${p}`);
  }

  // ------------------------------------------------------------ carga

  async function carregar() {
    guardarUrl();
    raiz.setAttribute('aria-busy', 'true');
    $('estado').hidden = Boolean(dados);
    $('erro').hidden = true;
    try {
      const novos = await buscar('dados', raiz.dataset.urlDados, filtros());
      emAndamento.matriz?.abort();
      emAndamento.matriz = new AbortController();
      const sinal = emAndamento.matriz.signal;
      filhos.clear();
      dados = novos;
      await buscarFilhos([...abertos], sinal);
      desenhar();
      mostrarAba();
    } catch (erro) {
      if (erro.name === 'AbortError') return;
      falhou(erro, carregar);
    }
    $('estado').hidden = true;
    raiz.setAttribute('aria-busy', 'false');
  }

  async function buscarFilhos(chaves, sinal) {
    const faltam = chaves.filter((c) => !filhos.has(c));
    const lotes = [];
    let lote = [];
    let tamanho = 0;
    faltam.forEach((chave) => {
      const peso = encodeURIComponent(chave).length;
      if (lote.length && (lote.length >= MAX_CAMINHOS || tamanho + peso > LIMITE_URL)) {
        lotes.push(lote); lote = []; tamanho = 0;
      }
      lote.push(chave); tamanho += peso;
    });
    if (lote.length) lotes.push(lote);
    await Promise.all(lotes.map(async (partes) => {
      const p = filtros();
      p.set('caminhos', `[${partes.join(',')}]`);
      const { nos } = await buscar('matriz', raiz.dataset.urlMatriz, p, sinal);
      nos.forEach((no) => filhos.set(JSON.stringify(no.caminho), no.filhos));
    }));
  }

  function desenhar() {
    const i = dados.indicadores;
    const empresa = $('empresa');
    if (empresa.options.length === 1) {
      dados.empresas.forEach((e) => empresa.append(el('option', { value: e.codigo }, e.codigo ? `${e.codigo} · ${e.nome}` : e.nome)));
      dados.naturezas.forEach((n) => $('natureza').append(el('option', { value: n }, n)));
    }
    empresa.value = estado.empresa;
    const hora = new Date(dados.capturado_em);
    $('posicao').textContent = `${data(dados.referencia)}${Number.isNaN(hora.getTime()) ? '' : ` às ${hora.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })}`}`;

    const semSaldo = i.saldo_inicial === null;
    $('aviso').textContent = semSaldo
      ? 'O saldo inicial está a confirmar porque nenhum extrato foi enviado para estas contas. As entradas e saídas abaixo continuam válidas.'
      : `A projeção parte do saldo dos extratos${i.saldo_parcial ? ', que está parcial: há conta sem extrato ou com extrato anterior a hoje' : ''}.`;
    $('inicial').textContent = dinheiro(i.saldo_inicial);
    $('inicial-nota').textContent = semSaldo ? 'Sem extrato enviado. Ver contas' : `${i.saldo_parcial ? 'Saldo parcial' : 'Saldo dos extratos'}. Ver contas`;
    $('entradas').textContent = dinheiro(i.entradas);
    $('saidas').textContent = dinheiro(i.saidas);
    $('saidas-nota').textContent = estado.estimativas ? 'Títulos a vencer e recorrência estimada' : 'Títulos a vencer no período';
    const final = $('final');
    final.textContent = dinheiro(i.saldo_final);
    final.classList.toggle('fx-negativo', i.saldo_final !== null && i.saldo_final < 0);
    if (semSaldo) $('final-nota').textContent = `Entradas menos saídas: ${dinheiro(i.liquido)}`;
    else $('final-nota').textContent = i.menor_saldo < 0 ? `Menor saldo no período: ${dinheiro(i.menor_saldo)}` : 'Sem saldo negativo no período';
    $('abertos-valor').textContent = dinheiro(i.abertos_valor);
    $('abertos-nota').textContent = `${plural(i.abertos_qtd, 'parcela vencida ou que vence hoje', 'parcelas vencidas ou que vencem hoje')}. Ver lançamentos`;
    $('recorrentes-qtd').textContent = plural(i.series_recorrentes, 'série identificada', 'séries identificadas');
    desenharOrigem();

    desenharGrafico();
    desenharMatriz();
    desenharContas();
    desenharPendencias();
  }

  // Classificação de recorrentes: o acordo sai antes do subtotal de operação.
  function desenharOrigem() {
    const o = dados.origem_recorrencia;
    $('origem').hidden = !o;
    $('origem-recorrente').hidden = !o;
    if (!o) return;
    $('origem-valor').textContent = dinheiro(o.recorrente.valor);
    $('origem-nota').textContent = `${plural(o.recorrente.qtd, 'parcela', 'parcelas')} de operação · em acordo, à parte: ${dinheiro(o.recorrente_acordo.valor)} · em revisão: ${dinheiro(o.sem_vinculo.valor)}. Versão ${o.versao}. Ver lançamentos`;
  }

  // ------------------------------------------------------------ gráfico

  function desenharGrafico() {
    const pontos = dados.grafico;
    const temSaldo = dados.indicadores.saldo_inicial !== null;
    $('grafico-nota').textContent = `Por semana. A primeira coluna é o realizado do mês (${pontos[0].rotulo}); as demais são previstas.`;
    $('legenda-saldo').hidden = !temSaldo;
    const L = 1100; const A = 250; const esq = 74; const dir = 14; const topo = 14; const base = 34;
    const saldos = temSaldo ? pontos.map((p) => p.saldo) : [0];
    let max = Math.max(1, ...pontos.flatMap((p) => [p.entradas, p.saidas]), ...saldos);
    let min = Math.min(0, ...saldos);
    // Eixo em degraus redondos (1, 2 ou 5), sempre com linha no zero.
    const bruto = (max - min) / 4;
    const potencia = 10 ** Math.floor(Math.log10(bruto));
    const degrau = [1, 2, 5, 10].map((n) => n * potencia).find((n) => n >= bruto);
    max = Math.ceil(max / degrau) * degrau;
    min = Math.floor(min / degrau) * degrau;
    const y = (v) => topo + ((max - v) / (max - min)) * (A - topo - base);
    const passo = (L - esq - dir) / pontos.length;
    const x = (n) => esq + passo * (n + 0.5);
    const escala = max - min >= 1e8 ? [1e8, ' mi'] : [1e5, ' mil'];
    const figura = svg('svg', { viewBox: `0 0 ${L} ${A}`, role: 'img', 'aria-label': 'Entradas, saídas e saldo por semana. Os mesmos valores estão na matriz abaixo.' });
    figura.append(svg('rect', { x: esq, y: topo, width: passo, height: A - topo - base, fill: '#f1f5f7' }));
    for (let n = 0; n <= Math.round((max - min) / degrau); n += 1) {
      const v = min + degrau * n;
      figura.append(
        svg('line', { x1: esq, x2: L - dir, y1: y(v), y2: y(v), stroke: '#e5ecf0' }),
        svg('text', { x: esq - 8, y: y(v) + 4, 'text-anchor': 'end' }, `${(v / escala[0]).toLocaleString('pt-BR', { maximumFractionDigits: 2 })}${v ? escala[1] : ''}`),
      );
    }
    if (min < 0) figura.append(svg('line', { x1: esq, x2: L - dir, y1: y(0), y2: y(0), stroke: '#8fa3ad' }));
    const largura = Math.min(18, passo * 0.28);
    pontos.forEach((p, n) => {
      [['Entradas', p.entradas, x(n) - largura - 1, '#4b9c8f'], ['Saídas', p.saidas, x(n) + 1, '#d0a77d']].forEach(([nome, valor, px, cor]) => {
        figura.append(svg('rect', {
          x: px, y: y(valor), width: largura, height: Math.max(0, y(0) - y(valor)), rx: 2, fill: cor, opacity: p.realizado ? 0.55 : 1,
        }, svg('title', {}, `${p.rotulo} · ${nome}: ${dinheiro(valor)}`)));
      });
      figura.append(svg('text', { x: x(n), y: A - 12, 'text-anchor': 'middle' }, p.rotulo));
    });
    if (temSaldo) {
      figura.append(svg('path', { d: pontos.map((p, n) => `${n ? 'L' : 'M'}${x(n)},${y(p.saldo)}`).join(' '), fill: 'none', stroke: '#1f6f86', 'stroke-width': 2.5 }));
      pontos.forEach((p, n) => figura.append(svg('circle', { cx: x(n), cy: y(p.saldo), r: 4, fill: '#fff', stroke: '#1f6f86', 'stroke-width': 2 },
        svg('title', {}, `${p.rotulo} · ${n ? 'Saldo projetado' : 'Saldo inicial'}: ${dinheiro(p.saldo)}`))));
    }
    $('grafico').replaceChildren(figura);
  }

  // ------------------------------------------------------------ matriz

  function desenharMatriz() {
    const m = dados.matriz;
    const ultima = m.colunas.length + 1;
    const classe = (n) => `fx-num${n === 0 ? ' fx-passado' : ''}${n === ultima ? ' fx-total-col' : ''}`;
    const celulas = (valores, saldo) => valores.map((v, n) => el('td', { class: `${classe(n)}${v < 0 ? ' fx-negativo' : ''}` },
      v === null ? (saldo && n === 0 ? 'A confirmar' : '—') : v === 0 && !saldo ? '—' : numero(v)));
    const corpo = el('tbody');
    const linha = (no) => {
      const chave = JSON.stringify(no.caminho);
      const aberto = abertos.has(chave) && filhos.has(chave);
      const botao = el('button', {
        type: 'button', class: 'fx-no', style: `--nivel:${no.nivel}`, 'data-chave': chave,
        'aria-expanded': no.evento || !no.filhos ? false : String(aberto),
        'aria-label': no.evento ? `Ver detalhe de ${no.rotulo}` : null,
        disabled: !no.evento && !no.filhos,
        onclick: () => (no.evento ? detalhar(no.evento) : alternar(chave)),
      }, el('span', { class: 'fx-expande', 'aria-hidden': 'true' }, no.evento ? '›' : aberto ? '−' : '+'),
      el('span', {}, no.rotulo), !no.evento && el('span', { class: 'fx-qtd', title: 'Itens neste grupo' }, inteiro(no.filhos)));
      const selos = no.evento && (no.estimado || no.recorrente)
        && el('div', { class: 'fx-selos' }, no.estimado ? selo('Estimativa', 'estimativa') : selo('Recorrente', 'ok'));
      corpo.append(el('tr', { class: `${no.nivel === 0 ? 'fx-raiz' : ''}${no.evento ? ' fx-folha' : ''}` }, el('td', {}, botao, selos), ...celulas(no.valores)));
      if (aberto) filhos.get(chave).forEach(linha);
    };
    m.raizes.forEach(linha);
    corpo.append(
      el('tr', { class: 'fx-liquido' }, el('td', {}, 'Entradas menos saídas'), ...celulas(m.liquido)),
      el('tr', { class: 'fx-saldo' }, el('td', {}, 'Saldo ao fim do período'), ...celulas(m.saldo, true)),
    );
    const caixa = $('matriz');
    const { scrollLeft, scrollTop } = caixa;
    const foco = document.activeElement?.dataset?.chave;
    caixa.replaceChildren(el('table', {}, el('thead', {}, el('tr', {},
      el('th', { scope: 'col' }, 'Receitas / despesas'),
      el('th', { scope: 'col', class: 'fx-num' }, m.realizado, el('small', {}, 'Realizado')),
      ...m.colunas.map((c) => el('th', { scope: 'col', class: 'fx-num' }, c, el('small', {}, 'Previsto'))),
      el('th', { scope: 'col', class: 'fx-num' }, 'Total', el('small', {}, 'Previsto')))), corpo));
    caixa.scrollLeft = scrollLeft;
    caixa.scrollTop = scrollTop;
    if (foco) [...caixa.querySelectorAll('[data-chave]')].find((b) => b.dataset.chave === foco)?.focus({ preventScroll: true });
  }

  async function alternar(chave) {
    if (abertos.delete(chave)) { desenharMatriz(); return; }
    await abrir([chave]);
  }
  async function abrir(chaves) {
    chaves.forEach((c) => abertos.add(c));
    $('matriz').setAttribute('aria-busy', 'true');
    const sinal = emAndamento.matriz.signal;
    try {
      await buscarFilhos(chaves, sinal);
      if (!sinal.aborted) desenharMatriz();
    } catch (erro) {
      if (erro.name !== 'AbortError') chaves.forEach((c) => abertos.delete(c));
      falhou(erro, () => abrir(chaves));
    }
    $('matriz').removeAttribute('aria-busy');
  }

  // ------------------------------------------------------------ lançamentos

  async function carregarLancamentos() {
    $('exportar').href = `${raiz.dataset.urlExportar}?${filtrosLancamentos()}`;
    const p = filtrosLancamentos();
    p.set('page', estado.lanc.page);
    $('lanc-tabela').setAttribute('aria-busy', 'true');
    try {
      desenharLancamentos(await buscar('lancamentos', raiz.dataset.urlLancamentos, p));
    } catch (erro) {
      falhou(erro, carregarLancamentos);
      if (erro.name === 'AbortError') return;
    }
    $('lanc-tabela').removeAttribute('aria-busy');
  }
  function desenharLancamentos(r) {
    $('lanc-resumo').textContent = `${plural(r.total, 'registro', 'registros')} · entradas ${dinheiro(r.total_entradas)} · saídas ${dinheiro(r.total_saidas)}`;
    const corpo = el('tbody');
    r.itens.forEach((e) => {
      const [rotulo, tipo] = DICA_FASE[e.fase] || [e.fase, ''];
      const marcas = [
        e.estimado && selo('Estimativa', 'estimativa'), e.recorrente && !e.estimado && selo('Recorrente', 'ok'),
        e.acordo && selo('Acordo'), e.interno && selo('Entre empresas'),
        e.origem_recorrencia && selo(ORIGEM[e.origem_recorrencia], e.origem_recorrencia === 'sem_vinculo' ? 'atencao' : ''),
      ].filter(Boolean);
      corpo.append(el('tr', {},
        el('td', {}, el('strong', {}, e.nome || 'Não identificado'), el('span', { class: 'fx-sub' }, e.empresa_nome)),
        el('td', {}, e.documento || '—', el('span', { class: 'fx-sub' }, e.titulo ? `Título ${e.titulo}${e.parcela ? ` · parcela ${e.parcela}` : ''}` : '')),
        el('td', {}, data(e.data)),
        el('td', {}, e.natureza, marcas.length > 0 && el('div', { class: 'fx-selos' }, ...marcas)),
        el('td', {}, selo(rotulo, tipo)),
        el('td', { class: `fx-num${e.direcao === 'entrada' ? ' fx-positivo' : ''}` }, `${e.direcao === 'entrada' ? '+' : '−'} ${numero(e.valor)}`),
        el('td', {}, el('button', { type: 'button', class: 'fx-link', 'aria-label': `Ver detalhe de ${e.nome || 'lançamento'}, ${e.id}`, onclick: () => detalhar(e.id) }, 'Detalhe'))));
    });
    if (!r.itens.length) corpo.append(el('tr', {}, el('td', { colspan: 7, class: 'fx-vazio' }, 'Nenhum lançamento com estes filtros.')));
    $('lanc-tabela').replaceChildren(el('table', {}, el('thead', {}, el('tr', {},
      ...['Fornecedor ou cliente', 'Documento', 'Data', 'Natureza', 'Situação'].map((t) => el('th', { scope: 'col' }, t)),
      el('th', { scope: 'col', class: 'fx-num' }, 'Valor (R$)'), el('th', { scope: 'col' }, ''))), corpo));
    $('pagina').textContent = `Página ${r.page} de ${r.total_pages}`;
    $('anterior').disabled = r.page <= 1;
    $('proxima').disabled = r.page >= r.total_pages;
  }
  function abrirLancamentos(filtro = {}) {
    estado.lanc = { fase: '', tipo: '', natureza: '', origem: '', q: '', page: 1, ...filtro };
    ['fase', 'tipo', 'natureza', 'origem'].forEach((nome) => { $(nome).value = estado.lanc[nome]; });
    $('busca').value = estado.lanc.q;
    irPara('lancamentos');
  }

  async function detalhar(id) {
    try {
      const e = await buscar('detalhe', `${raiz.dataset.urlLancamentos}${encodeURIComponent(id)}/`);
      const r = e.recorrencia;
      const campos = [
        ['Empresa', e.empresa_nome], ['Fornecedor ou cliente', e.nome], ['Valor', dinheiro(e.valor)],
        ['Situação', (DICA_FASE[e.fase] || [e.fase])[0]], ['Data', data(e.data)], ['Vencimento', e.vencimento && data(e.vencimento)],
        ['Documento', e.documento], ['Título', e.titulo && `${e.titulo}${e.parcela ? `, parcela ${e.parcela}` : ''}`],
        ['Natureza', e.natureza], ['Critério da natureza', e.criterio], ['Classificação no MV', e.classificacao_mv],
        ['Recorrência', r && `Pago em ${r.meses_com_pagamento} de ${r.meses_analisados} meses; mediana de ${dinheiro(r.mediana)}, por volta do dia ${r.dia}`],
        ['Fornecedores recorrentes', e.origem_recorrencia && `${ORIGEM[e.origem_recorrencia]}${e.grupo_recorrencia ? ` · ${e.grupo_recorrencia}` : ''}`],
        ['Acordo', e.acordo && 'Há indicação de acordo no título'], ['Entre empresas', e.interno && 'Repasse entre empresas do grupo'],
        ['Conta', e.conta], ['Descrição', e.descricao], ['Observação', e.observacao], ['Origem', e.origem], ['Identificador', e.id],
      ];
      dialogo(e.estimado ? 'Estimativa de recorrência' : 'Detalhe do lançamento',
        el('dl', {}, ...campos.filter(([, v]) => v).flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, String(v))])));
    } catch (erro) { falhou(erro, () => detalhar(id)); }
  }
  function dialogo(titulo, corpo) {
    $('dialogo-titulo').textContent = titulo;
    $('dialogo-corpo').replaceChildren(corpo);
    if (!$('dialogo').open) $('dialogo').showModal();
  }

  // ------------------------------------------------------------ saldos e pendências

  function desenharContas() {
    const i = dados.indicadores;
    $('saldos-total').textContent = `${dinheiro(i.saldo_inicial)}${i.saldo_inicial !== null && i.saldo_parcial ? ' (parcial)' : ''}`;
    const nomes = new Map(dados.empresas.map((e) => [e.codigo, e.nome]));
    const corpo = el('tbody');
    dados.contas.forEach((c) => {
      const caixa = el('input', {
        type: 'checkbox', 'aria-label': `Considerar ${c.descricao}`, disabled: c.saldo === null,
        onchange: (ev) => { if (ev.target.checked) estado.contasFora.delete(c.id); else estado.contasFora.add(c.id); carregar(); },
      });
      caixa.checked = c.incluida;
      const link = raiz.dataset.urlExtrato && c.extrato_id
        && el('a', { href: raiz.dataset.urlExtrato.replace('/0/', `/${c.extrato_id}/`), target: '_blank', rel: 'noopener' }, 'Ver extrato');
      corpo.append(el('tr', {}, el('td', {}, caixa),
        el('td', {}, el('strong', {}, c.banco), el('span', { class: 'fx-sub' }, c.descricao)),
        el('td', {}, nomes.get(c.empresa) || 'Empresa a identificar'),
        el('td', {}, [c.agencia, c.conta].filter(Boolean).join(' / ') || '—'),
        el('td', {}, c.data ? data(c.data) : '—', c.desatualizada && el('div', { class: 'fx-selos' }, selo('Anterior a hoje', 'atencao'))),
        el('td', { class: `fx-num${c.saldo < 0 ? ' fx-negativo' : ''}` }, c.saldo === null ? 'A confirmar' : numero(c.saldo)),
        el('td', {}, c.saldo === null ? selo('Sem extrato', 'atencao') : c.conferido ? selo('Extrato conferido', 'ok') : selo('Extrato a conferir', 'atencao'), link && el('span', { class: 'fx-sub' }, link))));
    });
    if (!dados.contas.length) corpo.append(el('tr', {}, el('td', { colspan: 7, class: 'fx-vazio' }, 'Nenhuma conta bancária nesta seleção.')));
    $('saldos-tabela').replaceChildren(el('table', {}, el('thead', {}, el('tr', {},
      ...['Considerar', 'Banco', 'Empresa', 'Agência / conta', 'Data do extrato'].map((t) => el('th', { scope: 'col' }, t)),
      el('th', { scope: 'col', class: 'fx-num' }, 'Saldo (R$)'), el('th', { scope: 'col' }, 'Extrato'))), corpo));
  }

  function desenharPendencias() {
    const lista = dados.pendencias;
    $('pendencias-qtd').textContent = lista.length;
    $('pendencias-qtd').hidden = !lista.length;
    $('pendencias-lista').replaceChildren(...lista.map((p) => {
      const medida = [plural(p.qtd, 'item', 'itens'), p.valor !== null && p.valor !== undefined && dinheiro(p.valor)].filter(Boolean).join(' · ');
      let acao = null;
      if (p.valor === null) acao = ['Ver contas', () => irPara('saldos')];
      else if (p.codigo === 'decimo_terceiro') acao = ['Ver lançamentos', () => abrirLancamentos({ natureza: '13º e encargos' })];
      else if (p.fase) acao = ['Ver lançamentos', () => abrirLancamentos({ fase: p.fase, tipo: p.tipo || '' })];
      return el('article', { class: 'panel fx-pendencia' }, selo(p.grupo, 'atencao'), el('h3', {}, p.titulo), el('strong', {}, medida),
        el('p', {}, p.texto), acao && el('button', { type: 'button', class: 'fx-link', onclick: acao[1] }, acao[0]));
    }));
    if (!lista.length) $('pendencias-lista').append(el('p', {}, 'Nenhuma pendência nesta seleção.'));
  }

  // ------------------------------------------------------------ abas e eventos

  function mostrarAba() {
    ABAS.forEach((aba) => {
      const ativa = aba === estado.aba;
      $(`aba-${aba}`).setAttribute('aria-selected', String(ativa));
      $(`aba-${aba}`).tabIndex = ativa ? 0 : -1;
      $(aba).hidden = !ativa || !dados;
    });
    if (dados && estado.aba === 'lancamentos') carregarLancamentos();
  }
  function irPara(aba) {
    estado.aba = aba;
    guardarUrl();
    mostrarAba();
  }

  const abas = [...raiz.querySelectorAll('[data-aba]')];
  abas.forEach((botao, n) => {
    botao.addEventListener('click', () => irPara(botao.dataset.aba));
    botao.addEventListener('keydown', (ev) => {
      const passo = { ArrowRight: 1, ArrowLeft: -1 }[ev.key];
      if (!passo) return;
      const alvo = abas[(n + passo + abas.length) % abas.length];
      alvo.focus();
      irPara(alvo.dataset.aba);
    });
  });
  $('horizonte').value = estado.horizonte;
  $('agrupar').value = estado.agrupar;
  $('estimativas').checked = estado.estimativas;
  ['empresa', 'horizonte', 'agrupar'].forEach((nome) => $(nome).addEventListener('change', (ev) => {
    estado[nome] = ev.target.value;
    estado.lanc.page = 1;
    carregar();
  }));
  $('estimativas').addEventListener('change', (ev) => { estado.estimativas = ev.target.checked; estado.lanc.page = 1; carregar(); });
  ['fase', 'tipo', 'natureza', 'origem'].forEach((nome) => $(nome).addEventListener('change', (ev) => {
    estado.lanc[nome] = ev.target.value;
    estado.lanc.page = 1;
    carregarLancamentos();
  }));
  let espera;
  $('busca').addEventListener('input', (ev) => {
    clearTimeout(espera);
    espera = setTimeout(() => { estado.lanc.q = ev.target.value.trim(); estado.lanc.page = 1; carregarLancamentos(); }, 350);
  });
  $('anterior').addEventListener('click', () => { estado.lanc.page -= 1; carregarLancamentos(); });
  $('proxima').addEventListener('click', () => { estado.lanc.page += 1; carregarLancamentos(); });
  $('abrir-categorias').addEventListener('click', () => abrir(dados.matriz.raizes.filter((r) => r.filhos).map((r) => JSON.stringify(r.caminho))));
  $('recolher').addEventListener('click', () => { abertos.clear(); desenharMatriz(); });
  $('ver-lancamentos').addEventListener('click', () => abrirLancamentos());
  $('kpi-inicial').addEventListener('click', () => irPara('saldos'));
  $('abertos').addEventListener('click', () => abrirLancamentos({ fase: 'aberto' }));
  $('recorrentes').addEventListener('click', () => abrirLancamentos({ tipo: 'recorrente' }));
  $('origem-recorrente').addEventListener('click', () => abrirLancamentos({ fase: 'projetado', origem: 'recorrente' }));
  $('fontes').addEventListener('click', () => dialogo('Fontes e critérios', $('fontes-texto').content.cloneNode(true)));
  $('dialogo-fechar').addEventListener('click', () => $('dialogo').close());
  $('dialogo').addEventListener('click', (ev) => { if (ev.target === $('dialogo')) $('dialogo').close(); });

  mostrarAba();
  carregar();
})();
