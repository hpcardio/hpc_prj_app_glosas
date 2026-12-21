"""Contas a Pagar · Juros pagos registrados nas baixas do MV.

Só consulta: os totais vêm prontos da API (``/contas-a-pagar/juros``). O juro
já compõe o valor pago; a tela não soma ao contas a pagar em aberto nem ao
caixa. Pendências (texto cita juros sem valor atribuído) ficam à parte.
"""

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from math import ceil
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .services import ApiError, api_get

JUROS_PATH = "/app_glosas/financeiro/contas-a-pagar/juros"
TIMEOUT = 90
POR_PAGINA = 25
FUSO = ZoneInfo("America/Sao_Paulo")
RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PARTES = (
    ("codigo_1", "Acréscimo código 1"),
    ("codigo_7", "Acréscimo código 7"),
    ("rateio", "Rateio de juros"),
)
MOEDA = '#,##0.00'
DATA = "DD/MM/YYYY"


def _filtros(request):
    filtros = {}
    for nome in ("inicio", "fim"):
        valor = (request.GET.get(nome) or "").strip()
        if RE_DATA.match(valor):
            filtros[nome] = valor
    empresa = (request.GET.get("empresa") or "").strip()
    if empresa.isdigit():
        filtros["empresa"] = empresa
    busca = (request.GET.get("q") or "").strip()[:120]
    if busca:
        filtros["q"] = busca
    return filtros


def _dec(valor):
    try:
        return Decimal(str(valor or 0))
    except InvalidOperation:
        return Decimal("0")


def _data(texto):
    return datetime.strptime(texto[:10], "%Y-%m-%d") if texto else None


def _planilha(dados):
    wb = Workbook()
    cabecalho = Font(bold=True, color="FFFFFF")
    fundo = PatternFill("solid", fgColor="1F4E78")

    def aba(ws, titulos, linhas, moedas=(), datas=()):
        ws.append(titulos)
        for celula in ws[1]:
            celula.font, celula.fill = cabecalho, fundo
            celula.alignment = Alignment(wrap_text=True, vertical="center")
        for linha in linhas:
            ws.append(linha)
        for i, titulo in enumerate(titulos, start=1):
            letra = get_column_letter(i)
            ws.column_dimensions[letra].width = min(max(12, len(titulo) + 2), 48)
            formato = MOEDA if titulo in moedas else DATA if titulo in datas else None
            if formato:
                for celula in ws[letra][1:]:
                    celula.number_format = formato
        ws.freeze_panes = "A2"
        if linhas:
            ws.auto_filter.ref = ws.dimensions

    resumo = wb.active
    resumo.title = "Resumo"
    corte = datetime.strptime(dados["data_corte"], "%Y-%m-%d").strftime("%d/%m/%Y")
    inicio = datetime.strptime(dados["inicio"], "%Y-%m-%d").strftime("%d/%m/%Y")
    linhas = [
        ["Período", f"{inicio} a {corte} (corte)"],
        ["Juros pagos no MV", float(_dec(dados["total"]))],
        ["Baixas com juros", dados["baixas_com_juros"]],
        *[[rotulo, float(_dec(dados["composicao"][parte]["valor"])), dados["composicao"][parte]["baixas"]]
          for parte, rotulo in PARTES],
        ["Baixas com acréscimo e rateio (revisar sobreposição)", dados["sobreposicao"]],
        ["Pendências sem valor atribuído", len(dados["pendencias"])],
        *[[f"Empresa {e['empresa']}{' · ' + e['nome'] if e.get('nome') else ''}", float(_dec(e["valor"])), e["baixas"]]
          for e in dados["por_empresa"]],
        [],
        ["O juro já compõe o valor pago: não somar ao contas a pagar em aberto nem deduzir de novo do caixa."],
        ["A confirmação bancária é separada (Extratos e baixa)."],
    ]
    aba(resumo, ["Indicador", "Valor (R$)", "Baixas"], linhas)
    resumo.column_dimensions["A"].width = 60
    for celula in resumo["B"][2:]:
        if isinstance(celula.value, float):
            celula.number_format = MOEDA

    colunas = [
        "Empresa", "Cód. fornecedor", "Fornecedor", "Documento", "Título (CON_PAG)", "Parcela (ITCON_PAG)",
        "Nº parcela", "Baixa (PAGCON_PAG)", "Pagamento", "Vencimento", "Valor pago", "Juros código 1",
        "Juros código 7", "Juros rateio", "Juros identificados", "Critério",
    ]

    def linha(b):
        return [
            b["empresa"], b["cd_fornecedor"], b["fornecedor"], b["documento"], b["cd_con_pag"], b["cd_itcon_pag"],
            b["parcela"], b["cd_pagcon_pag"], _data(b["data_pagamento"]), _data(b["vencimento"]),
            float(_dec(b["valor_pago"])), float(_dec(b["juros_1"])), float(_dec(b["juros_7"])),
            float(_dec(b["juros_rateio"])), float(_dec(b["juros"])), b.get("criterio_descricao") or b["criterio"],
        ]

    moedas = {"Valor pago", "Juros código 1", "Juros código 7", "Juros rateio", "Juros identificados"}
    datas = {"Pagamento", "Vencimento"}
    aba(wb.create_sheet("Baixas com juros"), colunas,
        [linha(b) for f in dados["fornecedores"] for b in f["baixas"]], moedas, datas)
    pendencias = [linha(b)[:11] + [float(_dec(b["rateio_bruto"])), b.get("criterio_descricao") or b["criterio"]]
                  for b in dados["pendencias"]]
    aba(wb.create_sheet("Pendências"), colunas[:11] + ["Rateio bruto (não atribuído)", "Critério"],
        pendencias, moedas | {"Rateio bruto (não atribuído)"}, datas)
    saida = BytesIO()
    wb.save(saida)
    return saida.getvalue()


@require_GET
def contas_pagar_juros(request):
    filtros = _filtros(request)
    try:
        dados = api_get(JUROS_PATH, filtros, timeout=TIMEOUT)
    except ApiError as exc:
        from .views import extract_api_error_message  # noqa: PLC0415 - views importa este módulo pelas rotas

        mensagem = (
            "A consulta ao MV demorou mais que o esperado ou a API está fora do ar. Tente de novo em instantes."
            if exc.status_code is None else extract_api_error_message(exc)
        )
        messages.error(request, f"Não foi possível carregar os juros: {mensagem}")
        dados = None

    if dados and request.GET.get("exportar") == "xlsx":
        agora = datetime.now(FUSO).strftime("%Y%m%d_%H%M")
        resposta = HttpResponse(
            _planilha(dados),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resposta["Content-Disposition"] = f'attachment; filename="juros_pagos_mv_{agora}.xlsx"'
        resposta["Cache-Control"] = "private, no-store"
        return resposta

    fornecedores = (dados or {}).get("fornecedores", [])
    total_paginas = max(1, ceil(len(fornecedores) / POR_PAGINA))
    try:
        pagina = min(max(1, int(request.GET.get("page", 1))), total_paginas)
    except ValueError:
        pagina = 1
    base = {k: v for k, v in filtros.items()}
    contexto = {
        "dados": dados,
        "filtros": filtros,
        "campo_inicio": filtros.get("inicio") or (dados or {}).get("inicio", ""),
        "campo_fim": filtros.get("fim") or (dados or {}).get("data_corte", ""),
        "partes": [(chave, rotulo, (dados or {}).get("composicao", {}).get(chave, {})) for chave, rotulo in PARTES],
        "fornecedores": fornecedores[(pagina - 1) * POR_PAGINA: pagina * POR_PAGINA],
        "pagina": pagina,
        "total_paginas": total_paginas,
        "pagina_anterior": f"?{urlencode({**base, 'page': pagina - 1})}" if pagina > 1 else None,
        "pagina_seguinte": f"?{urlencode({**base, 'page': pagina + 1})}" if pagina < total_paginas else None,
        "exportar_url": f"?{urlencode({**base, 'exportar': 'xlsx'})}",
    }
    return render(request, "contas_pagar_juros.html", contexto)
