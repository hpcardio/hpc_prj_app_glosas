"""Contas a Pagar · Decisões de pagamento da reunião diária da direção.

A direção marca, título a título, o que deve ser pago em cada dia; o
operacional vê as decisões na mesma tela. O calendário mostra, por dia, o
devido (títulos que vencem), o decidido e o realizado (baixas do MV).

Os números vêm prontos da API (``/contas-a-pagar/decisoes``); aqui só se
recorta a pauta do dia pelos filtros e se agrupa por fornecedor. Quem pode
decidir é a API que diz (``pode_decidir``) e confere de novo ao gravar.
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from math import ceil
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .services import ApiError, api_get, api_post
from .views import _mv_vinculo

DECISOES_PATH = "/app_glosas/financeiro/contas-a-pagar/decisoes"
TIMEOUT = 90
POR_PAGINA = 20
FUSO = ZoneInfo("America/Sao_Paulo")
RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DIAS_SEMANA = ("Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom")
# Para o financeiro só há dois tipos: acordo ou recorrente. A API ainda
# separa "recorrente" (versão de recorrentes) de "normal"; aqui os dois
# são Recorrente.
TIPOS = (
    ("acordo", "Acordo"),
    ("recorrente", "Recorrente"),
)
SEM_CLASSIFICACAO = "__sem__"
ESSENCIALIDADES = (
    ("5", "5 · Extrema"),
    ("4", "4 · Alta"),
    ("3", "3 · Moderada"),
    ("2", "2 · Baixa"),
    ("1", "1 · Não crítica"),
    ("sem", "Sem classificação"),
)
SITUACOES = (
    ("aberto", "Em aberto"),
    ("todas", "Todas"),
    ("sem_decisao", "Sem decisão"),
    ("decidido", "Decidido pagar"),
    ("pago", "Pago no dia"),
)
VENCIMENTOS = (
    ("do_dia", "Vence no dia"),
)
# Cards do dia que filtram a pauta: títulos que somam na faixa do dia.
FAIXAS = (
    ("valor", "Valor do dia"),
    ("devido", "Devido"),
    ("decidido", "Decidido"),
    ("realizado", "Realizado (MV)"),
    ("sem_decisao", "Pago sem decisão"),
)
SITUACAO_DECISAO = {
    "aguardando": ("Pagar · aguardando", "is-waiting"),
    "pago": ("Pagar · pago", "is-paid"),
    "parcial": ("Pagar · pago em parte", "is-partial"),
    "nao_pago": ("Pagar · não pago", "is-late"),
}


def _dec(valor):
    try:
        return Decimal(str(valor or 0))
    except InvalidOperation:
        return Decimal("0")


def _data(valor, padrao=None):
    texto = (valor or "").strip()
    if RE_DATA.match(texto):
        try:
            return date.fromisoformat(texto)
        except ValueError:
            pass
    return padrao


def _filtros(request):
    filtros = {}
    tipo = request.GET.get("tipo", "")
    if tipo in dict(TIPOS):
        filtros["tipo"] = tipo
    essencialidade = request.GET.get("essencialidade", "")
    if essencialidade in dict(ESSENCIALIDADES):
        filtros["essencialidade"] = essencialidade
    situacao = request.GET.get("situacao") or "aberto"
    if situacao in dict(SITUACOES):
        filtros["situacao"] = situacao
    vencimento = request.GET.get("vencimento", "")
    if vencimento in dict(VENCIMENTOS):
        filtros["vencimento"] = vencimento
    classificacao = (request.GET.get("classificacao") or "").strip()[:120]
    if classificacao:
        filtros["classificacao"] = classificacao
    for campo in ("centro_custo", "conta"):
        valor = (request.GET.get(campo) or "").strip()
        if valor.isdigit():
            filtros[campo] = valor
    busca = (request.GET.get("q") or "").strip()[:120]
    if busca:
        filtros["q"] = busca
    faixa = request.GET.get("faixa", "")
    if faixa in dict(FAIXAS):
        filtros["faixa"] = faixa
    return filtros


def _na_faixa(item, faixa):
    """O título soma na faixa do card no dia (``no_dia`` vem da API)."""
    no_dia = item.get("no_dia") or {}
    if faixa == "sem_decisao":
        return _dec(no_dia.get("realizado")) - _dec(no_dia.get("pago_decidido")) > 0
    return _dec(no_dia.get(faixa)) > 0


def valor_decidido(decisao):
    """O que a decisão cobre: o valor gravado + encargos lançados depois.

    A API soma em ``valor_atual`` os juros/multas que o MV acrescentou ao
    título depois da decisão (a decisão é do título, não de um valor).
    """
    decisao = decisao or {}
    return _dec(decisao.get("valor_atual") or decisao.get("valor"))


def _passa(item, filtros, dia):
    decisao = item.get("decisao")
    decidido_no_dia = bool(decisao and decisao.get("data_pagamento") == dia)
    if filtros.get("tipo") and item.get("tipo") != filtros["tipo"]:
        return False
    classificacao = filtros.get("classificacao")
    if classificacao and (_classificacao(item) or SEM_CLASSIFICACAO) != classificacao:
        return False
    essencialidade = filtros.get("essencialidade")
    if essencialidade:
        nivel = item.get("nivel_criticidade")
        if essencialidade == "sem" and nivel is not None:
            return False
        if essencialidade != "sem" and str(nivel) != essencialidade:
            return False
    faixa = filtros.get("faixa")
    if faixa:
        # O card define o conjunto: Situação e Vencimento não se aplicam.
        if not _na_faixa(item, faixa):
            return False
        filtros = {c: v for c, v in filtros.items() if c not in ("situacao", "vencimento")}
    situacao = filtros.get("situacao")
    if situacao in ("aberto", "sem_decisao") and _dec(item.get("saldo")) <= 0:
        return False
    if situacao == "sem_decisao" and decisao:
        return False
    if situacao == "decidido" and not decidido_no_dia:
        return False
    if situacao == "pago" and _dec(item.get("pago_no_dia")) <= 0:
        return False
    vencimento = item.get("data_vencimento") or ""
    if filtros.get("vencimento") == "do_dia" and vencimento != dia:
        return False
    centro = filtros.get("centro_custo")
    if centro and centro not in {str(c.get("codigo")) for c in item.get("centros_custo") or []}:
        return False
    if filtros.get("conta") and str(item.get("codigo_conta_contabil")) != filtros["conta"]:
        return False
    busca = (filtros.get("q") or "").casefold()
    if busca and not any(
        busca in str(item.get(campo) or "").casefold()
        for campo in ("nome_fornecedor", "numero_documento", "codigo_contas_pagar", "codigo_parcela", "processo")
    ):
        return False
    return True


def _tipo(item):
    return "acordo" if item.get("tipo") == "acordo" else "recorrente"


def _classificacao(item):
    return (item.get("classificacao") or "").strip()


def opcoes_de_classificacao(itens):
    """Classificações do MV (M_CONPAG_RES) presentes na pauta do dia."""
    nomes = sorted({_classificacao(i) for i in itens} - {""}, key=str.casefold)
    return [(SEM_CLASSIFICACAO, "Sem classificação"), *((nome, nome) for nome in nomes)]


def opcoes_de_filtro(itens):
    """Centros de custo e contas contábeis presentes na pauta do dia."""
    centros, contas = {}, {}
    for item in itens:
        for centro in item.get("centros_custo") or []:
            centros[str(centro.get("codigo"))] = centro.get("nome") or ""
        codigo = item.get("codigo_conta_contabil")
        if codigo is not None:
            contas[str(codigo)] = item.get("conta_contabil") or ""

    def ordenar(opcoes):
        return [
            (codigo, f"{codigo} · {nome}" if nome else codigo)
            for codigo, nome in sorted(opcoes.items(), key=lambda par: (par[1].casefold(), par[0]))
        ]

    return ordenar(centros), ordenar(contas)


def _situacao(item, dia):
    decisao = item.get("decisao")
    if decisao:
        if decisao.get("data_pagamento") != dia:
            data = date.fromisoformat(decisao["data_pagamento"]).strftime("%d/%m")
            return f"Pagar em {data}", "is-other-day"
        return SITUACAO_DECISAO.get(decisao.get("situacao"), ("Pagar", "is-waiting"))
    if _dec(item.get("pago_no_dia")) > 0:
        return "Pago sem decisão", "is-unplanned"
    if _dec(item.get("saldo")) > 0:
        return "Sem decisão", "is-open"
    return "Quitado", "is-closed"


# Filtros que escolhem quais títulos contam nos cards do dia. Situação e
# Vencimento só escolhem o que aparece na lista: com eles, os cards
# perderiam o realizado (quitados) ou o decidido de outros vencimentos.
FILTROS_DOS_CARDS = ("tipo", "essencialidade", "classificacao", "centro_custo", "conta", "q")
CENTAVO = Decimal("0.01")


def resumo_filtrado(itens, dia):
    """Cards do dia só com os títulos dados.

    Cada título traz da API quanto soma no dia (``no_dia``): valor =
    devido + decidido + o pago do título do dia (vencimento ou decisão);
    realizado = baixas feitas no dia, divididas entre as do próprio
    vencimento (``realizado_no_vencimento``) e as de outros vencimentos.
    """
    faixas = ("valor", "devido", "decidido", "realizado", "pago_decidido", "realizado_no_vencimento")
    totais = dict.fromkeys(faixas, Decimal("0"))
    decisoes = 0
    for item in itens:
        no_dia = item.get("no_dia") or {}
        for faixa in faixas:
            totais[faixa] += _dec(no_dia.get(faixa))
        decisao = item.get("decisao")
        if decisao and decisao.get("data_pagamento") == dia:
            decisoes += 1
    valores = {
        "valor": totais["valor"],
        "devido": totais["devido"],
        "decidido": totais["decidido"],
        "decidido_pago": totais["pago_decidido"],
        "realizado": totais["realizado"],
        "pago_sem_decisao": max(totais["realizado"] - totais["pago_decidido"], Decimal("0")),
        "decidido_pendente": totais["decidido"],
        # Realizado dividido: baixa no próprio vencimento x outros vencimentos.
        "realizado_no_vencimento": totais["realizado_no_vencimento"],
        "realizado_outros_vencimentos": max(totais["realizado"] - totais["realizado_no_vencimento"], Decimal("0")),
    }
    return {
        **{chave: str(valor.quantize(CENTAVO)) for chave, valor in valores.items()},
        "decisoes": decisoes,
    }


def aderencia(resumo):
    """Percentual do realizado do dia que teve decisão "Pagar" no Receita
    Certa (ex.: "8,6%"); None quando nada foi baixado no dia."""
    realizado = _dec(resumo.get("realizado"))
    if realizado <= 0:
        return None
    percentual = (_dec(resumo.get("decidido_pago")) * 100 / realizado).quantize(Decimal("0.1"))
    return f"{percentual}".replace(".", ",") + "%"


def agrupar(itens, dia):
    """Títulos da pauta agrupados por fornecedor, na ordem da API."""
    grupos = {}
    for item in itens:
        rotulo, classe = _situacao(item, dia)
        decisao = item.get("decisao")
        item = {
            **item,
            "situacao_rotulo": rotulo,
            "situacao_classe": classe,
            "selecionavel": _dec(item.get("saldo")) > 0,
            "decidido_no_dia": bool(decisao and decisao.get("data_pagamento") == dia),
        }
        grupo = grupos.setdefault(
            str(item["codigo_fornecedor"]),
            {
                "codigo": str(item["codigo_fornecedor"]),
                "nome": item.get("nome_fornecedor"),
                "nivel_criticidade": item.get("nivel_criticidade"),
                "criticidade_label": item.get("criticidade_label"),
                "tipos": [],
                "original": Decimal("0"),
                "saldo": Decimal("0"),
                "decidido": Decimal("0"),
                "pago_no_dia": Decimal("0"),
                "vencimento": None,
                "atrasados": 0,
                "titulos": [],
            },
        )
        if item.get("tipo") not in grupo["tipos"]:
            grupo["tipos"].append(item.get("tipo"))
        grupo["original"] += _dec(item.get("valor"))
        grupo["saldo"] += _dec(item.get("saldo"))
        grupo["pago_no_dia"] += _dec(item.get("pago_no_dia"))
        if item["decidido_no_dia"]:
            grupo["decidido"] += valor_decidido(decisao)
        vencimento = item.get("data_vencimento")
        if vencimento and (grupo["vencimento"] is None or vencimento < grupo["vencimento"]):
            grupo["vencimento"] = vencimento
        grupo["atrasados"] += 1 if item.get("atrasado") else 0
        grupo["titulos"].append(item)
    return list(grupos.values())


MOEDA = '"R$" #,##0.00'
DATA_XLSX = "DD/MM/YYYY"
DATA_HORA_XLSX = "DD/MM/YYYY HH:MM"
COLUNAS_XLSX = (
    ("Fornecedor", 40, None),
    ("Código fornecedor", 12, None),
    ("Essencialidade", 16, None),
    ("Título", 14, None),
    ("Empresa", 24, None),
    ("Documento", 16, None),
    ("Descrição", 40, None),
    ("Conta contábil", 34, None),
    ("Classificação", 24, None),
    ("Processo", 30, None),
    ("Centro de custo", 34, None),
    ("Tipo", 12, None),
    ("Vencimento", 12, DATA_XLSX),
    ("Vencimento original", 12, DATA_XLSX),
    ("Em atraso", 10, None),
    ("Valor original", 16, MOEDA),
    ("Encargos no MV", 16, MOEDA),
    ("Saldo", 16, MOEDA),
    ("Pago no dia", 16, MOEDA),
    ("Pago em (baixa)", 22, None),
    ("Situação", 22, None),
    ("Valor decidido", 16, MOEDA),
    ("Encargos após a decisão", 16, MOEDA),
    ("Decidido por", 24, None),
    ("Decidido em", 17, DATA_HORA_XLSX),
    ("Observação da decisão", 40, None),
)


def _data_br(texto):
    """'2026-12-28' -> '28/12/2026'."""
    return "/".join(reversed(texto[:10].split("-"))) if texto else ""


def _data_xlsx(texto):
    if not texto:
        return None
    try:
        if len(texto) <= 10:
            return datetime.strptime(texto, "%Y-%m-%d")
        return datetime.fromisoformat(texto).replace(tzinfo=None)
    except ValueError:
        return None


def _rotulos_dos_filtros(filtros, centros_custo, contas_contabeis):
    nomes = {
        "tipo": ("Tipo", dict(TIPOS)),
        "essencialidade": ("Essencialidade", dict(ESSENCIALIDADES)),
        "situacao": ("Situação", dict(SITUACOES)),
        "vencimento": ("Vencimento", dict(VENCIMENTOS)),
        "classificacao": ("Classificação", {SEM_CLASSIFICACAO: "Sem classificação"}),
        "centro_custo": ("Centro de custo", dict(centros_custo)),
        "conta": ("Conta contábil", dict(contas_contabeis)),
        "q": ("Busca", {}),
        "faixa": ("Card", dict(FAIXAS)),
    }
    linhas = []
    for campo, (rotulo, opcoes) in nomes.items():
        valor = filtros.get(campo)
        linhas.append([rotulo, opcoes.get(valor, valor) if valor else "Todos"])
    return linhas


def _aba_de_titulos(titulos_ws, grupos):
    cabecalho = Font(bold=True, color="FFFFFF")
    fundo = PatternFill("solid", fgColor="1F4E78")
    titulos_ws.append([nome for nome, _, _ in COLUNAS_XLSX])
    for celula in titulos_ws[1]:
        celula.font, celula.fill = cabecalho, fundo
        celula.alignment = Alignment(wrap_text=True, vertical="center")
    saldo = decidido = pago = Decimal("0")
    quantidade = 0
    for grupo in grupos:
        for t in grupo["titulos"]:
            decisao = t.get("decisao") or {}
            decidido_no_dia = t.get("decidido_no_dia")
            titulo = str(t.get("codigo_contas_pagar") or "-")
            if t.get("numero_parcela"):
                titulo += f"/{t['numero_parcela']}"
            conta = t.get("codigo_conta_contabil")
            titulos_ws.append([
                grupo["nome"],
                grupo["codigo"],
                t.get("criticidade_label") or "",
                titulo,
                t.get("empresa") or "",
                t.get("numero_documento") or "",
                t.get("descricao_conta") or "",
                f"{conta} · {t.get('conta_contabil') or ''}".strip(" ·") if conta is not None else "",
                _classificacao(t),
                f"{t.get('codigo_processo') or ''} · {t.get('processo') or ''}".strip(" ·"),
                "; ".join(
                    f"{c.get('codigo')} · {c.get('nome') or ''}".strip(" ·")
                    for c in t.get("centros_custo") or []
                ),
                "Acordo" if t.get("tipo") == "acordo" else "Recorrente",
                _data_xlsx(t.get("data_vencimento")),
                _data_xlsx(t.get("data_vencimento_original")),
                "Sim" if t.get("atrasado") else "Não",
                float(_dec(t.get("valor"))),
                float(_dec((t.get("encargos") or {}).get("valor"))) if t.get("encargos") else None,
                float(_dec(t.get("saldo"))),
                float(_dec(t.get("pago_no_dia"))),
                "; ".join(_data_br(p.get("data")) for p in t.get("pagamentos") or [] if p.get("data")),
                t.get("situacao_rotulo") or "",
                float(valor_decidido(decisao)) if decisao else None,
                float(_dec(decisao.get("acrescimo_apos_decisao"))) if _dec(decisao.get("acrescimo_apos_decisao")) else None,
                decisao.get("decidido_por_nome") or "",
                _data_xlsx(decisao.get("decidido_em")),
                decisao.get("observacao") or "",
            ])
            quantidade += 1
            saldo += _dec(t.get("saldo"))
            pago += _dec(t.get("pago_no_dia"))
            if decidido_no_dia:
                decidido += valor_decidido(decisao)
    for indice, (_, largura, formato) in enumerate(COLUNAS_XLSX, start=1):
        letra = get_column_letter(indice)
        titulos_ws.column_dimensions[letra].width = largura
        if formato:
            for celula in titulos_ws[letra][1:]:
                celula.number_format = formato
    titulos_ws.freeze_panes = "B2"
    if quantidade:
        titulos_ws.auto_filter.ref = titulos_ws.dimensions
    return quantidade, saldo, decidido, pago


def planilha(grupos, dia, filtros, centros_custo, contas_contabeis, vencidos=()):
    """Excel da pauta com os filtros aplicados (todas as páginas).

    Os vencidos a decidir (só na pauta de hoje) vão numa aba própria.
    """
    wb = Workbook()
    titulos_ws = wb.active
    titulos_ws.title = "Títulos"
    quantidade, saldo, decidido, pago = _aba_de_titulos(titulos_ws, grupos)
    extras = []
    if vencidos:
        vencidos_qtd, vencidos_saldo, _, _ = _aba_de_titulos(wb.create_sheet("Vencidos a decidir"), vencidos)
        extras = [[], ["Vencidos a decidir", vencidos_qtd], ["Saldo vencido a decidir", float(vencidos_saldo)]]

    resumo = wb.create_sheet("Filtros", 1)
    linhas = [
        ["Pauta de", dia.strftime("%d/%m/%Y")],
        *_rotulos_dos_filtros(filtros, centros_custo, contas_contabeis),
        [],
        ["Fornecedores", len(grupos)],
        ["Títulos", quantidade],
        ["Saldo em aberto", float(saldo)],
        ["Decidido no dia", float(decidido)],
        ["Pago no dia", float(pago)],
        *extras,
        [],
        ["Gerado em", datetime.now(FUSO).strftime("%d/%m/%Y %H:%M")],
    ]
    for linha in linhas:
        resumo.append(linha)
    for linha in resumo.iter_rows(min_col=2, max_col=2):
        for celula in linha:
            if resumo.cell(row=celula.row, column=1).value in {"Saldo em aberto", "Decidido no dia", "Pago no dia", "Saldo vencido a decidir"}:
                celula.number_format = MOEDA
    for celula in resumo["A"]:
        celula.font = Font(bold=True)
    resumo.column_dimensions["A"].width = 24
    resumo.column_dimensions["B"].width = 48
    saida = BytesIO()
    wb.save(saida)
    return saida.getvalue()


def _pagina(request, parametro="page"):
    texto = request.GET.get(parametro) or ""
    return int(texto) if texto.isdigit() and int(texto) > 0 else 1


def paginar(grupos, pagina, query, parametro="page"):
    """Fornecedores da página, no formato de paginação da Follow-up."""
    total = len(grupos)
    total_paginas = max(ceil(total / POR_PAGINA), 1)
    pagina = min(pagina, total_paginas)
    inicio = (pagina - 1) * POR_PAGINA
    da_pagina = grupos[inicio:inicio + POR_PAGINA]

    def url(numero):
        return "?" + urlencode({**query, parametro: numero})

    return da_pagina, {
        "page": pagina,
        "total_pages": total_paginas,
        "page_options": [
            {"number": n, "selected": n == pagina} for n in range(1, total_paginas + 1)
        ],
        "has_previous": pagina > 1,
        "has_next": pagina < total_paginas,
        "previous_url": url(pagina - 1) if pagina > 1 else "",
        "next_url": url(pagina + 1) if pagina < total_paginas else "",
        "start": inicio + 1 if total else 0,
        "end": inicio + len(da_pagina),
        "total": total,
        "query": query,
    }


def calendario(dados, dia, hoje):
    dias = []
    for cel in dados.get("calendario", []):
        data = date.fromisoformat(cel["data"])
        dias.append({
            **cel,
            "dia": data,
            "semana": DIAS_SEMANA[data.weekday()],
            "url": "?" + urlencode({"data": cel["data"]}),
            "selecionado": data == dia,
            "hoje": data == hoje,
            "passado": data < hoje,
            # Dia passado: o que ficou sem baixa (devido + decidido).
            "pendente": _dec(cel.get("devido")) + _dec(cel.get("decidido")),
            "nao_pago": data < hoje and _dec(cel.get("devido")) + _dec(cel.get("decidido")) > 0,
        })
    return dias


def atalhos(dia, hoje):
    def link(rotulo, data, ativo=False, grupo="dia"):
        return {"rotulo": rotulo, "url": "?" + urlencode({"data": data.isoformat()}), "ativo": ativo, "grupo": grupo}

    return [
        link("Ontem", hoje - timedelta(days=1), dia == hoje - timedelta(days=1)),
        link("Hoje", hoje, dia == hoje),
        link("Amanhã", hoje + timedelta(days=1), dia == hoje + timedelta(days=1)),
        link("‹ Semana anterior", dia - timedelta(days=7), grupo="semana"),
        link("Esta semana", hoje, dia.isocalendar()[:2] == hoje.isocalendar()[:2], grupo="semana"),
        link("Próxima semana ›", dia + timedelta(days=7), grupo="semana"),
    ]


def _voltar(request):
    destino = request.POST.get("voltar") or ""
    return destino if destino.startswith("?") else "?"


def _mensagem_de_erro(exc, padrao):
    from .views import extract_api_error_message  # noqa: PLC0415 - views importa este módulo pelas rotas

    if exc.status_code is None:
        return padrao
    return extract_api_error_message(exc)


# Gravar a decisão confere todos os títulos no MV (~30 s): espera mais que o
# API_TIMEOUT padrão para não avisar erro de algo que a API acabou gravando.
TIMEOUT_REGISTRO = TIMEOUT
# Marcar para pagar só na visão do card Devido. No Decidido o título já está
# autorizado: só desfazer (volta ao Devido) ou alterar o vencimento; marcar
# de novo seria uma segunda autorização. Nas outras visões, só consulta.
FAIXAS_DE_DESFAZER = ("devido", "decidido")


def _registrar(request):
    """Grava a decisão (ou o desfazer); devolve ``(ok, mensagem)``."""
    desfazer = request.POST.get("desfazer_id", "")
    try:
        if desfazer:
            if not desfazer.isdigit():
                return False, "Decisão inválida."
            resposta = api_post(f"{DECISOES_PATH}/cancelar", {"ids": [int(desfazer)]}, timeout=TIMEOUT_REGISTRO)
        else:
            parcelas = [int(p) for p in request.POST.getlist("parcelas") if p.isdigit()]
            data = _data(request.POST.get("data_decisao"))
            if not parcelas:
                return False, "Selecione ao menos um título para marcar como pagar."
            if data is None:
                return False, "Informe o dia do pagamento."
            resposta = api_post(DECISOES_PATH, {
                "data": data.isoformat(),
                "parcelas": parcelas,
                "observacao": (request.POST.get("observacao") or "").strip()[:500] or None,
            }, timeout=TIMEOUT_REGISTRO)
    except ApiError as exc:
        return False, "Não foi possível registrar: " + _mensagem_de_erro(
            exc, "a API não respondeu a tempo. Confira a tela antes de repetir."
        )
    return True, (resposta or {}).get("detail") or "Decisão registrada."


def _json(dados, status=200):
    resposta = JsonResponse(dados, status=status)
    resposta["Cache-Control"] = "private, no-store"
    return resposta


def _erro_json(exc, padrao):
    status = exc.status_code if exc.status_code and 400 <= exc.status_code <= 599 else 502
    return _json({"detail": _mensagem_de_erro(exc, padrao)}, status=status)


def _texto_post(request, campo, limite):
    return (request.POST.get(campo) or "").strip()[:limite]


@require_http_methods(["GET", "POST"])
def contas_pagar_decisoes_vencimento(request, codigo_parcela):
    """Histórico de vencimento do título (GET) e pedido de alteração (POST).

    A API só aceita a alteração quando a gravação no MV estiver ligada.
    """
    caminho = f"{DECISOES_PATH}/vencimentos/{codigo_parcela}"
    if request.method == "GET":
        try:
            return _json(api_get(caminho, timeout=TIMEOUT))
        except ApiError as exc:
            return _erro_json(exc, "O histórico demorou mais que o esperado. Tente de novo em instantes.")
    novo = _data(request.POST.get("vencimento_novo"))
    atual = _data(request.POST.get("vencimento_atual"))
    motivo = request.POST.get("codigo_motivo", "")
    justificativa = _texto_post(request, "justificativa", 2000)
    if novo is None or not motivo.isdigit() or len(justificativa) < 10:
        return _json({"detail": "Informe o novo vencimento, o motivo e a justificativa (mínimo de 10 caracteres)."}, 422)
    try:
        resposta = api_post(caminho, {
            "vencimento_atual": atual.isoformat() if atual else None,
            "vencimento_novo": novo.isoformat(),
            "codigo_motivo": int(motivo),
            "justificativa": justificativa,
        })
    except ApiError as exc:
        return _erro_json(exc, "A alteração demorou mais que o esperado. Confira o histórico antes de tentar de novo.")
    return _json(resposta or {"detail": "Vencimento alterado."})


@require_http_methods(["GET", "POST"])
def contas_pagar_decisoes(request):
    if request.method == "POST":
        ok, mensagem = _registrar(request)
        # A pauta do card Devido grava por fetch e move os títulos na hora.
        if "application/json" in request.headers.get("Accept", ""):
            return _json({"detail": mensagem}, status=200 if ok else 422)
        (messages.success if ok else messages.error)(request, mensagem)
        return redirect(request.path + _voltar(request))

    hoje_local = datetime.now(FUSO).date()
    dia = _data(request.GET.get("data"), hoje_local)
    filtros = _filtros(request)
    try:
        dados = api_get(DECISOES_PATH, {"data": dia.isoformat()}, timeout=TIMEOUT)
    except ApiError as exc:
        messages.error(request, "Não foi possível carregar as decisões: " + _mensagem_de_erro(
            exc, "a consulta ao MV demorou mais que o esperado. Tente de novo em instantes."
        ))
        dados = None

    hoje = _data((dados or {}).get("hoje"), hoje_local)
    dia_texto = dia.isoformat()
    todos = [{**i, "tipo": _tipo(i)} for i in (dados or {}).get("itens", [])]
    # Vencidos em aberto sem decisão: só na pauta de hoje, fora dos cards.
    vencidos_todos = [{**i, "tipo": _tipo(i)} for i in (dados or {}).get("vencidos_a_decidir", [])]
    centros_custo, contas_contabeis = opcoes_de_filtro([*todos, *vencidos_todos])
    itens = [i for i in todos if _passa(i, filtros, dia_texto)]
    grupos = agrupar(itens, dia_texto)
    # Vencidos ficam fora dos cards: na visão do Devido aparecem para decidir.
    filtros_vencidos = filtros
    if filtros.get("faixa") == "devido":
        filtros_vencidos = {c: v for c, v in filtros.items() if c != "faixa"}
    vencidos = [i for i in vencidos_todos if _passa(i, filtros_vencidos, dia_texto)]
    grupos_vencidos = agrupar(vencidos, dia_texto)
    cards_filtrados = any(filtros.get(campo) for campo in FILTROS_DOS_CARDS)
    resumo = (dados or {}).get("resumo", {})
    if cards_filtrados:
        resumo = {
            **resumo,
            **resumo_filtrado(
                [i for i in todos if _passa(i, {c: filtros.get(c) for c in FILTROS_DOS_CARDS}, dia_texto)],
                dia_texto,
            ),
        }
    query = {"data": dia_texto, **filtros}
    if dados and request.GET.get("exportar") == "xlsx":
        resposta = HttpResponse(
            planilha(grupos, dia, filtros, centros_custo, contas_contabeis, grupos_vencidos),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        agora = datetime.now(FUSO).strftime("%Y%m%d_%H%M")
        resposta["Content-Disposition"] = f'attachment; filename="decisoes_pagamento_{dia_texto}_{agora}.xlsx"'
        resposta["Cache-Control"] = "private, no-store"
        return resposta
    grupos_da_pagina, pagination = paginar(grupos, _pagina(request), query)
    # Cada card liga/desliga o filtro da pauta, mantendo os outros filtros.
    sem_faixa = {c: v for c, v in query.items() if c != "faixa"}
    cards_links = {
        faixa: "?" + urlencode(sem_faixa if filtros.get("faixa") == faixa else {**sem_faixa, "faixa": faixa})
        for faixa, _ in FAIXAS
    }
    mostrar_login_mv = bool((dados or {}).get("pode_alterar_vencimento"))
    pode_decidir = bool((dados or {}).get("pode_decidir")) and dia >= hoje
    vencidos_da_pagina, vencidos_pagination = paginar(
        grupos_vencidos, _pagina(request, "vpage"), {**query, "page": pagination["page"]}, "vpage"
    )
    contexto = {
        "dados": dados,
        "dia": dia,
        "dia_semana": DIAS_SEMANA[dia.weekday()],
        "hoje": hoje,
        "passado": dia < hoje,
        "pode_decidir": pode_decidir,
        "pode_marcar": pode_decidir and filtros.get("faixa") == "devido",
        "pode_desfazer": pode_decidir and filtros.get("faixa") in FAIXAS_DE_DESFAZER,
        "card_devido_url": "?" + urlencode({**sem_faixa, "faixa": "devido"}),
        "data_decisao": max(dia, hoje).isoformat(),
        "calendario": calendario(dados or {}, dia, hoje),
        "atalhos": atalhos(dia, hoje),
        "resumo": resumo,
        "aderencia": aderencia(resumo),
        "cards_filtrados": cards_filtrados,
        "cards_links": cards_links,
        "faixa_rotulo": dict(FAIXAS).get(filtros.get("faixa")),
        "faixa_limpar_url": "?" + urlencode(sem_faixa),
        "totais_periodo": (dados or {}).get("totais_periodo", {}),
        "grupos": grupos_da_pagina,
        "pagination": pagination,
        "quantidade_fornecedores": len(grupos),
        "quantidade_titulos": len(itens),
        "decidido_filtrado": sum((g["decidido"] for g in grupos), Decimal("0")),
        "pago_filtrado": sum((g["pago_no_dia"] for g in grupos), Decimal("0")),
        "total_filtrado": sum((_dec(i.get("saldo")) for i in itens), Decimal("0")),
        "vencidos": vencidos_da_pagina,
        "vencidos_pagination": vencidos_pagination,
        "vencidos_abertos": bool(request.GET.get("vpage")),
        "vencidos_titulos": len(vencidos),
        "vencidos_saldo": sum((_dec(i.get("saldo")) for i in vencidos), Decimal("0")),
        "filtros": filtros,
        "tipos": TIPOS,
        "essencialidades": ESSENCIALIDADES,
        "classificacoes": opcoes_de_classificacao(todos),
        "situacoes": SITUACOES,
        "vencimentos": VENCIMENTOS,
        "centros_custo": centros_custo,
        "contas_contabeis": contas_contabeis,
        "centros_custo_indisponiveis": bool((dados or {}).get("centros_custo_indisponiveis")),
        "encargos_indisponiveis": bool((dados or {}).get("encargos_indisponiveis")),
        "voltar": "?" + urlencode({**query, "page": pagination["page"]}),
        "exportar_url": "?" + urlencode({**query, "exportar": "xlsx"}),
        # Alterar vencimento no MV (modal): login MV no topo; a API recusa
        # mais de 31 dias para trás (para frente não há limite, como no MV).
        "mostrar_login_mv": mostrar_login_mv,
        "pode_alterar_vencimento": mostrar_login_mv,
        "mv_vinculo": _mv_vinculo() if mostrar_login_mv else None,
        "vencimento_minimo": hoje - timedelta(days=31),
    }
    return render(request, "contas_pagar_decisoes.html", contexto)
