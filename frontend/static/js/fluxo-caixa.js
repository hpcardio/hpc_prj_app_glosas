/* Financeiro · Fluxo de Caixa (layout 2027). Só exibe: todos os totais vêm da API, em centavos. */
(() => {
  'use strict';
  const raiz = document.getElementById('fluxo-caixa');
  if (!raiz) return;
  const $ = (id) => document.getElementById(`fx-${id}`);
  const ABAS = ['visao', 'lancamentos', 'saldos', 'pendencias'];
    const DICA_FASE = {
    realizado: ['Realizado no mês', 'ok'], projetado: ['Provisão', ''], aberto: ['Vencido ou vence hoje', 'atencao'],
    sem_programacao: ['Recebível sem previsão válida', 'atencao'], baixa_futura: ['Baixa com data futura', 'atencao'],
  };

  const ORIGEM = {
    recorrente: 'Fornecedor recorrente', recorrente_acordo: 'Recorrente em acordo',
    fora: 'Fora da recorrência', sem_vinculo: 'Recorrência em revisão',
  };

  const inicial = new URLSearchParams(location.search);
  const valido = (nome, opcoes, padrao) => (opcoes.includes(inicial.get(nome)) ? inicial.get(nome) : padrao);
  const MODOS = ['comparar', 'mes', 'anual'];
  const estado = {
    empresa: /^\d{1,4}$/.test(inicial.get('empresa') || '') ? inicial.get('empresa') : '',
    meses: valido('meses', ['3', '6', '12'], '3'),
    estimativas: inicial.get('estimativas') === 'true',
    contasFora: new Set(),
    aba: valido('aba', ABAS, 'visao'),
    modo: valido('modo', MODOS, 'comparar'),
    inicio: 0, // primeiro mês exibido em Comparar meses
    largura: 3,
    mes: 0, // mês de Por mês
    soComRealizado: false,
    lanc: { fase: '', tipo: '', natureza: '', origem: '', q: '', page: 1 },
  };
  let dados = null; // resumo: empresas, contas, pendências
  let mensal = null; // previsto × realizado por mês
  const recolhidos = new Set(); // grupos fechados (Receitas, Despesas)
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
    const p = new URLSearchParams({ meses: estado.meses, agrupar: 'mes' });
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
    p.delete('agrupar');
    p.set('aba', estado.aba);
    p.set('modo', estado.modo);
    history.replaceState(null, '', `?${p}`);
  }

  // ------------------------------------------------------------ carga

  async function carregar() {
    guardarUrl();
    raiz.setAttribute('aria-busy', 'true');
    $('estado').hidden = Boolean(dados);
    $('erro').hidden = true;
    try {
      const [novos, meses] = await Promise.all([
        buscar('dados', raiz.dataset.urlDados, filtros()),
        buscar('mensal', raiz.dataset.urlMensal, filtros()),
      ]);
      dados = novos;
      mensal = meses;
      const total = mensal.meses.length;
      estado.largura = Math.min(estado.largura, total);
      estado.inicio = Math.min(estado.inicio, Math.max(0, total - estado.largura));
      estado.mes = Math.min(estado.mes, total - 1);
      desenhar();
      mostrarAba();
    } catch (erro) {
      if (erro.name === 'AbortError') return;
      falhou(erro, carregar);
    }
    $('estado').hidden = true;
    raiz.setAttribute('aria-busy', 'false');
  }

  const nomeEmpresa = () => {
    if (estado.empresa === '') return 'Todas as empresas · consolidado';
    const e = dados.empresas.find((x) => String(x.codigo) === estado.empresa);
    return e ? (e.codigo ? `${e.codigo} · ${e.nome}` : e.nome) : `Empresa ${estado.empresa}`;
  };
  const periodo = () => {
    const m = mensal.meses;
    return m.length === 1 ? m[0].rotulo : `${m[0].rotulo} a ${m[m.length - 1].rotulo}`;
  };

  function desenhar() {
    const empresa = $('empresa');
    if (empresa.options.length === 1) {
      dados.empresas.forEach((e) => empresa.append(el('option', { value: e.codigo }, e.codigo ? `${e.codigo} · ${e.nome}` : e.nome)));
      dados.naturezas.forEach((n) => $('natureza').append(el('option', { value: n }, n)));
    }
    empresa.value = estado.empresa;
    const hora = new Date(mensal.capturado_em);
    $('posicao').textContent = `${data(mensal.referencia)}${Number.isNaN(hora.getTime()) ? '' : ` às ${hora.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })}`}`;

    const t = mensal.totais;
    const semSaldo = t.saldo_inicial === null;
    $('escopo').textContent = `Projeção de ${periodo()} · ${nomeEmpresa()}.`;
    $('aviso').textContent = semSaldo
      ? 'Saldo inicial a confirmar: nenhum extrato enviado para estas contas. Entradas e saídas continuam válidas.'
      : `Saldo dos extratos (${mensal.contas_com_saldo} de ${plural(mensal.contas, 'conta', 'contas')}${mensal.saldo_parcial ? ', posição parcial' : ''}) como abertura. Entradas: remessas com previsão de pagamento. Vencidos ficam fora.`;
    $('inicial').textContent = dinheiro(t.saldo_inicial);
    $('inicial-nota').textContent = semSaldo ? 'Sem extrato enviado · ver contas' : `Extratos · ${mensal.contas_com_saldo} de ${plural(mensal.contas, 'conta', 'contas')}`;
    $('entradas').textContent = dinheiro(t.entradas);
    $('saidas').textContent = dinheiro(t.saidas);
    $('saidas-nota').textContent = estado.estimativas ? 'Sem o passivo vencido · com recorrência estimada' : 'Sem o passivo vencido';
    const ultimo = mensal.meses[mensal.meses.length - 1];
    $('final-rotulo').textContent = `Saldo em ${ultimo.rotulo.split(' ')[0].toLowerCase()}`;
    $('final').textContent = semSaldo ? dinheiro(null) : dinheiro(t.saldo_final);
    const negativo = t.saldo_final !== null && t.saldo_final < 0;
    $('card-final').classList.toggle('fx-card--negativo', negativo);
    $('final-nota').textContent = semSaldo ? `Entradas menos saídas: ${dinheiro(t.entradas - t.saidas)}` : 'Após as saídas projetadas';

    $('abertos-valor').textContent = `· ${dinheiro(mensal.abertos_valor)} vencidos fora`;
    $('recorrentes-qtd').textContent = plural(mensal.series_recorrentes, 'série recorrente', 'séries recorrentes');
    const o = mensal.origem_recorrencia;
    $('origem-recorrente').hidden = !o;
    if (o) $('origem-valor').textContent = `· ${dinheiro(o.recorrente.valor)}`;

    desenharComposicao();
    desenharGrafico();
    desenharContas();
    desenharPendencias();
  }

  // ------------------------------------------------------------ composição

  const vazio = (v) => v === null || v === undefined;
  const celula = (v, { negrito = false, clique = null, rotulo = '', alerta = null } = {}) => {
    if (vazio(v)) return el('td', { class: 'fx-num fx-traco' }, '—');
    const texto = numero(v);
    const classe = `fx-num${v < 0 ? ' fx-negativo' : ''}${negrito ? ' fx-forte' : ''}`;
    const valor = !clique || !v ? texto
      : el('button', { type: 'button', class: 'fx-valor', 'aria-label': `${rotulo}: ${texto}. Ver lançamentos`, onclick: clique }, texto);
    return el('td', { class: classe }, alerta, valor);
  };
  // Pagamentos do mês diferentes da provisão (valor, data ou título sem provisão).
  const ALERTA = '⚠';
  const textoDivergencia = (qtd, diferenca) => `${plural(qtd, 'pagamento diferente', 'pagamentos diferentes')} da provisão${diferenca ? ` · diferença de ${dinheiro(diferenca)}` : ''}`;
  function alertaDaLinha(l, i) {
    const qtd = (l.divergentes || [])[i];
    if (!qtd) return null;
    const texto = textoDivergencia(qtd, l.diferenca[i]);
    return el('button', {
      type: 'button', class: 'fx-alerta', title: texto, 'aria-label': `${l.rotulo}: ${texto}. Ver pagamentos`,
      onclick: () => abrirLancamentos({ fase: 'realizado', tipo: 'divergente', natureza: l.natureza || '' }),
    }, ALERTA, el('span', {}, String(qtd)));
  }
  function desenharAvisoProvisao() {
    const saida = mensal.linhas.find((l) => l.id === 'saida');
    const i = mensal.meses.findIndex((m) => m.corrente);
    const qtd = i < 0 ? 0 : (saida.divergentes || [])[i] || 0;
    const aviso = $('aviso-provisao');
    aviso.hidden = !qtd;
    if (!qtd) return;
    aviso.replaceChildren(el('span', { 'aria-hidden': 'true' }, ALERTA), ` ${textoDivergencia(qtd, saida.diferenca[i])} em ${mensal.meses[i].rotulo.toLowerCase()}. `,
      el('button', { type: 'button', class: 'fx-link', onclick: () => abrirLancamentos({ fase: 'realizado', tipo: 'divergente' }) }, 'Ver pagamentos'));
  }
  function textoProvisao(d) {
    if (d.tipos.includes('sem_provisao')) return 'Não estava provisionado: título lançado no MV no dia do pagamento';
    const partes = [];
    if (d.tipos.includes('valor')) {
      const ajustes = [d.acrescimo && `acréscimo ${dinheiro(d.acrescimo)}`, d.desconto && `desconto ${dinheiro(d.desconto)}`].filter(Boolean);
      partes.push(`valor da parcela ${dinheiro(d.valor_provisao)}, pago ${d.diferenca > 0 ? 'a mais' : 'a menos'} ${dinheiro(Math.abs(d.diferenca))}${ajustes.length ? ` (${ajustes.join(', ')})` : ''}`);
    }
    if (d.tipos.includes('data')) {
      partes.push(`vencimento ${data(d.vencimento)}, pago ${plural(Math.abs(d.dias), 'dia', 'dias')} ${d.dias > 0 ? 'depois' : 'antes'}`);
    }
    return `Diferente da provisão: ${partes.join('; ')}`;
  }
  function visiveis() {
    return mensal.linhas.filter((l) => {
      if (l.nivel === 1 && recolhidos.has(l.pai)) return false;
      if (!estado.soComRealizado || l.nivel === 0) return true;
      return l.realizado.some((v) => v);
    });
  }
  function rotuloLinha(l) {
    if (l.nivel === 1) return el('td', { class: 'fx-cat fx-cat--filho' }, l.rotulo);
    const aberto = !recolhidos.has(l.id);
    return el('td', { class: 'fx-cat' }, el('button', {
      type: 'button', class: 'fx-grupo', 'aria-expanded': String(aberto),
      onclick: () => { if (aberto) recolhidos.add(l.id); else recolhidos.delete(l.id); desenharComposicao(); },
    }, el('span', { 'aria-hidden': 'true' }, aberto ? '−' : '+'), l.rotulo));
  }
  const abrirDaLinha = (l, fase) => () => abrirLancamentos({
    fase, tipo: l.nivel === 0 ? l.direcao : '', natureza: l.natureza || '',
  });
  const classeLinha = (l) => (l.nivel === 0 ? `fx-linha-${l.direcao}` : '');

  function tabelaComparar(indices) {
    const meses = indices.map((i) => mensal.meses[i]);
    const cab1 = el('tr', {}, el('th', { scope: 'col', rowspan: 2, class: 'fx-cat' }, 'Categoria · R$'),
      ...meses.map((m) => el('th', { scope: 'colgroup', colspan: 2, class: 'fx-sep fx-centro' }, m.rotulo, m.corrente ? el('small', {}, ' · mês corrente') : null)));
    const cab2 = el('tr', {}, ...meses.flatMap(() => [el('th', { scope: 'col', class: 'fx-num fx-sep' }, 'Provisão'), el('th', { scope: 'col', class: 'fx-num' }, 'Realizado¹')]));
    const corpo = el('tbody');
    const par = (valores, i, opcoes = {}) => [celula(valores.previsto[i], opcoes.previsto), celula(valores.realizado[i], opcoes.realizado)];
    corpo.append(el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, 'Saldo inicial'),
      ...indices.flatMap((i) => [celula(mensal.saldo_inicial[i], { negrito: true }), celula(null)])));
    visiveis().forEach((l) => corpo.append(el('tr', { class: classeLinha(l) }, rotuloLinha(l),
      ...indices.flatMap((i) => par(l, i, {
        previsto: { clique: abrirDaLinha(l, 'projetado'), rotulo: `${l.rotulo}, ${mensal.meses[i].rotulo}, provisão` },
        realizado: { clique: abrirDaLinha(l, 'realizado'), rotulo: `${l.rotulo}, ${mensal.meses[i].rotulo}, realizado`, alerta: alertaDaLinha(l, i) },
      })))));
    const raiz2 = (d) => mensal.linhas.find((l) => l.id === d);
    corpo.append(
      el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, 'Movimento líquido'),
        ...indices.flatMap((i) => {
          const r = raiz2('entrada').realizado[i]; const s2 = raiz2('saida').realizado[i];
          return [celula(mensal.liquido[i], { negrito: true }), celula(vazio(r) ? null : r - s2, { negrito: true })];
        })),
      el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, 'Saldo final'),
        ...indices.flatMap((i) => [celula(mensal.saldo_final[i], { negrito: true }), celula(null)])),
    );
    return el('table', { class: 'fx-tabela fx-tabela--comparar' }, el('thead', {}, cab1, cab2), corpo);
  }

  function tabelaMes(i) {
    const m = mensal.meses[i];
    const situacao = () => (m.corrente ? selo('Parcial · em andamento', 'atencao') : selo('Provisão', ''));
    const corpo = el('tbody');
    corpo.append(el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, 'Saldo inicial'), celula(null), celula(mensal.saldo_inicial[i], { negrito: true }), celula(null), el('td', {})));
    visiveis().forEach((l) => {
      const r = l.realizado[i]; const p2 = l.previsto[i];
      corpo.append(el('tr', { class: classeLinha(l) }, rotuloLinha(l),
        celula(r, { clique: abrirDaLinha(l, 'realizado'), rotulo: `${l.rotulo}, realizado`, alerta: alertaDaLinha(l, i) }),
        celula(p2, { clique: abrirDaLinha(l, 'projetado'), rotulo: `${l.rotulo}, provisão` }),
        celula((vazio(r) ? 0 : r) + p2, { negrito: l.nivel === 0 }),
        el('td', {}, l.nivel === 0 ? situacao() : null)));
    });
    corpo.append(
      el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, 'Movimento líquido previsto'), celula(null), celula(mensal.liquido[i], { negrito: true }), celula(null), el('td', {})),
      el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, 'Saldo final'), celula(null), celula(mensal.saldo_final[i], { negrito: true }), celula(null), el('td', {})),
    );
    return el('table', { class: 'fx-tabela' }, el('thead', {}, el('tr', {},
      el('th', { scope: 'col', class: 'fx-cat' }, `${m.rotulo} · R$`),
      ...['Realizado¹', 'Provisão', 'Total do mês'].map((t) => el('th', { scope: 'col', class: 'fx-num' }, t)),
      el('th', { scope: 'col' }, 'Situação'))), corpo);
  }

  function tabelaAnual() {
    const n = mensal.meses.length;
    const soma = (lista) => lista.reduce((a, b) => a + (b || 0), 0);
    const corpo = el('tbody');
    const linhaTotal = (rotulo, valores, total) => el('tr', { class: 'fx-linha-total' }, el('td', { class: 'fx-cat' }, rotulo),
      ...valores.map((v) => celula(v, { negrito: true })), celula(total, { negrito: true }));
    corpo.append(linhaTotal('Saldo inicial', mensal.saldo_inicial, mensal.saldo_inicial[0]));
    visiveis().forEach((l) => corpo.append(el('tr', { class: classeLinha(l) }, rotuloLinha(l),
      ...l.previsto.map((v, i) => celula(v, { clique: abrirDaLinha(l, 'projetado'), rotulo: `${l.rotulo}, ${mensal.meses[i].rotulo}` })),
      celula(soma(l.previsto), { negrito: true }))));
    corpo.append(
      linhaTotal('Movimento líquido', mensal.liquido, soma(mensal.liquido)),
      linhaTotal('Saldo final', mensal.saldo_final, mensal.saldo_final[n - 1]),
    );
    return el('table', { class: 'fx-tabela fx-tabela--anual' }, el('thead', {}, el('tr', {},
      el('th', { scope: 'col', class: 'fx-cat' }, 'Categoria · provisão · R$'),
      ...mensal.meses.map((m) => el('th', { scope: 'col', class: 'fx-num' }, m.curto)),
      el('th', { scope: 'col', class: 'fx-num fx-sep' }, 'Total'))), corpo);
  }

  function desenharComposicao() {
    const n = mensal.meses.length;
    raiz.querySelectorAll('[data-modo]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.modo === estado.modo)));
    $('navega').hidden = estado.modo !== 'comparar';
    $('navega-mes').hidden = estado.modo !== 'mes';
    const largura = Math.min(estado.largura, n);
    const janela = $('janela');
    janela.replaceChildren(...Array.from({ length: Math.max(1, n - largura + 1) }, (_, i) => {
      const a = mensal.meses[i]; const b = mensal.meses[i + largura - 1];
      return el('option', { value: i }, largura === 1 ? a.rotulo : `${a.curto} – ${b.curto}`);
    }));
    janela.value = String(estado.inicio);
    $('largura').value = String(largura);
    $('anterior-mes').disabled = estado.inicio <= 0;
    $('proximo-mes').disabled = estado.inicio + largura >= n;
    $('mes').replaceChildren(...mensal.meses.map((m, i) => el('option', { value: i }, m.rotulo)));
    $('mes').value = String(estado.mes);
    $('so-diferencas').checked = estado.soComRealizado;

    let tabela;
    if (estado.modo === 'mes') tabela = tabelaMes(estado.mes);
    else if (estado.modo === 'anual') tabela = tabelaAnual();
    else tabela = tabelaComparar(Array.from({ length: largura }, (_, k) => estado.inicio + k));
    const caixa = $('matriz');
    const { scrollLeft, scrollTop } = caixa;
    caixa.replaceChildren(tabela);
    caixa.scrollLeft = scrollLeft;
    caixa.scrollTop = scrollTop;
    $('rodape-matriz').textContent = `¹ Realizado: pagamentos e recebimentos registrados no MV do dia 1º até hoje, só no mês corrente. Provisão: parcelas em aberto, remessas e estimativas a partir de amanhã. ${ALERTA} Pagamentos diferentes da provisão (valor, data ou título sem provisão). — indica ausência de informação. Clique no valor para ver os lançamentos.`;
    desenharAvisoProvisao();
  }

  // CSV gerado na própria página, a partir dos mesmos números da tabela.
  function exportarCsv() {
    const texto = (v) => { const t = String(v ?? ''); return /^[=+\-@\t\r]/.test(t) ? `'${t}` : t; };
    const valor = (v) => (vazio(v) ? '' : (v / 100).toFixed(2).replace('.', ','));
    const linhas = [['Categoria', ...mensal.meses.flatMap((m) => [`${m.rotulo} · provisão`, `${m.rotulo} · realizado`])]];
    linhas.push(['Saldo inicial', ...mensal.saldo_inicial.flatMap((v) => [valor(v), ''])]);
    mensal.linhas.forEach((l) => linhas.push([`${l.nivel ? '  ' : ''}${l.rotulo}`, ...l.previsto.flatMap((v, i) => [valor(v), valor(l.realizado[i])])]));
    linhas.push(['Movimento líquido', ...mensal.liquido.flatMap((v) => [valor(v), ''])]);
    linhas.push(['Saldo final', ...mensal.saldo_final.flatMap((v) => [valor(v), ''])]);
    const csv = `\ufeff${linhas.map((l) => l.map((c) => `"${texto(c).replace(/"/g, '""')}"`).join(';')).join('\r\n')}`;
    const link = el('a', { href: URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' })), download: `fluxo-de-caixa-${mensal.meses[0].chave}.csv` });
    document.body.append(link);
    link.click();
    setTimeout(() => { URL.revokeObjectURL(link.href); link.remove(); }, 0);
  }

  // ------------------------------------------------------------ gráfico

  function desenharGrafico() {
    const meses = mensal.meses;
    const entrada = mensal.linhas.find((l) => l.id === 'entrada').previsto;
    const saida = mensal.linhas.find((l) => l.id === 'saida').previsto;
    const finais = mensal.saldo_final;
    const temSaldo = finais[0] !== null;
    $('grafico-nota').textContent = `${periodo()} · provisão de cada mês · valores em R$`;
    $('legenda-saldo').hidden = !temSaldo;
    const L = 1100; const A = 260; const esq = 74; const dir = 14; const topo = 14; const base = 34;
    const saldos = temSaldo ? finais : [0];
    let max = Math.max(1, ...entrada, ...saida, ...saldos);
    let min = Math.min(0, ...saldos);
    const bruto = (max - min) / 4;
    const potencia = 10 ** Math.floor(Math.log10(bruto));
    const degrau = [1, 2, 5, 10].map((n) => n * potencia).find((n) => n >= bruto);
    max = Math.ceil(max / degrau) * degrau;
    min = Math.floor(min / degrau) * degrau;
    const y = (v) => topo + ((max - v) / (max - min)) * (A - topo - base);
    const passo = (L - esq - dir) / meses.length;
    const x = (n) => esq + passo * (n + 0.5);
    const escala = max - min >= 1e8 ? [1e8, ' mi'] : [1e5, ' mil'];
    const figura = svg('svg', { viewBox: `0 0 ${L} ${A}`, role: 'img', 'aria-label': 'Entradas, saídas e saldo final por mês. Os mesmos valores estão na composição acima.' });
    for (let n = 0; n <= Math.round((max - min) / degrau); n += 1) {
      const v = min + degrau * n;
      figura.append(
        svg('line', { x1: esq, x2: L - dir, y1: y(v), y2: y(v), stroke: '#e5ecf0', 'stroke-dasharray': '3 4' }),
        svg('text', { x: esq - 8, y: y(v) + 4, 'text-anchor': 'end' }, `${(v / escala[0]).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}${v ? escala[1] : ''}`),
      );
    }
    if (min < 0) figura.append(svg('line', { x1: esq, x2: L - dir, y1: y(0), y2: y(0), stroke: '#8fa3ad' }));
    const largura = Math.min(18, passo * 0.22);
    meses.forEach((m, n) => {
      [['Entradas', entrada[n], x(n) - largura - 2, '#45a58f'], ['Saídas', saida[n], x(n) + 2, '#e5b07a']].forEach(([nome, valor, px, cor]) => {
        figura.append(svg('rect', { x: px, y: y(valor), width: largura, height: Math.max(0, y(0) - y(valor)), rx: 2, fill: cor },
          svg('title', {}, `${m.rotulo} · ${nome}: ${dinheiro(valor)}`)));
      });
      figura.append(svg('text', { x: x(n), y: A - 12, 'text-anchor': 'middle' }, m.curto));
    });
    if (temSaldo) {
      figura.append(svg('path', { d: finais.map((v, n) => `${n ? 'L' : 'M'}${x(n)},${y(v)}`).join(' '), fill: 'none', stroke: '#176f87', 'stroke-width': 2.5 }));
      finais.forEach((v, n) => figura.append(svg('circle', { cx: x(n), cy: y(v), r: 5, fill: '#fff', stroke: '#176f87', 'stroke-width': 2.5 },
        svg('title', {}, `${meses[n].rotulo} · Saldo final: ${dinheiro(v)}`))));
    }
    $('grafico').replaceChildren(figura);
    const t = mensal.totais;
    const rodape = $('grafico-rodape');
    if (!temSaldo) {
      rodape.replaceChildren('Sem saldo inicial conhecido: envie os extratos para ver o saldo de cada mês.');
    } else {
      const negativo = t.primeiro_negativo && meses.find((m) => m.chave === t.primeiro_negativo);
      rodape.replaceChildren(
        el('strong', { class: negativo ? 'fx-negativo' : 'fx-positivo' }, negativo ? `Primeiro fechamento negativo em ${negativo.rotulo.split(' ')[0].toLowerCase()}` : 'Sem fechamento negativo no período'),
        ` · Menor saldo de fim de mês: ${dinheiro(t.menor_saldo)}. Os ${dinheiro(mensal.abertos_valor)} vencidos não estão nas saídas.`,
      );
    }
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
        e.divergencia && selo(`${ALERTA} Diferente da provisão`, 'atencao'),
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
        ['Provisão', e.divergencia && textoProvisao(e.divergencia)],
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
  $('meses').value = estado.meses;
  $('estimativas').checked = estado.estimativas;
  ['empresa', 'meses'].forEach((nome) => $(nome).addEventListener('change', (ev) => {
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
  raiz.querySelectorAll('[data-modo]').forEach((b) => b.addEventListener('click', () => { estado.modo = b.dataset.modo; guardarUrl(); desenharComposicao(); }));
  $('csv').addEventListener('click', exportarCsv);
  $('janela').addEventListener('change', (ev) => { estado.inicio = Number(ev.target.value); desenharComposicao(); });
  $('largura').addEventListener('change', (ev) => {
    estado.largura = Number(ev.target.value);
    estado.inicio = Math.min(estado.inicio, Math.max(0, mensal.meses.length - estado.largura));
    desenharComposicao();
  });
  $('anterior-mes').addEventListener('click', () => { estado.inicio = Math.max(0, estado.inicio - 1); desenharComposicao(); });
  $('proximo-mes').addEventListener('click', () => { estado.inicio += 1; desenharComposicao(); });
  $('mes').addEventListener('change', (ev) => { estado.mes = Number(ev.target.value); desenharComposicao(); });
  $('so-diferencas').addEventListener('change', (ev) => { estado.soComRealizado = ev.target.checked; desenharComposicao(); });
  $('recolher').addEventListener('click', () => {
    const tudo = recolhidos.size === 0;
    ['entrada', 'saida'].forEach((g) => (tudo ? recolhidos.add(g) : recolhidos.delete(g)));
    $('recolher').textContent = tudo ? 'Abrir grupos' : 'Recolher grupos';
    desenharComposicao();
  });
  $('kpi-inicial').addEventListener('click', () => irPara('saldos'));
  $('ver-extratos').addEventListener('click', () => irPara('saldos'));
  $('abertos').addEventListener('click', () => abrirLancamentos({ fase: 'aberto' }));
  $('recorrentes').addEventListener('click', () => abrirLancamentos({ tipo: 'recorrente' }));
  $('origem-recorrente').addEventListener('click', () => abrirLancamentos({ fase: 'projetado', origem: 'recorrente' }));
  $('fontes').addEventListener('click', () => dialogo('Fontes e critérios', $('fontes-texto').content.cloneNode(true)));
  $('dialogo-fechar').addEventListener('click', () => $('dialogo').close());
  $('dialogo').addEventListener('click', (ev) => { if (ev.target === $('dialogo')) $('dialogo').close(); });

  mostrarAba();
  carregar();
})();
