"""Financeiro · Fluxo de Caixa (realizado do mês e projeção de 1 a 12 meses, previsto × realizado).

A tela só consulta: os totais vêm prontos da API e nada é gravado no MV.
"""

import csv
from urllib.parse import quote, urlencode, urlsplit

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from .access import can_access_route
from .services import ApiError, api_get, token_api_recusado

FLUXO_CAIXA_PATH = "/app_glosas/financeiro/contas-a-pagar/fluxo-de-caixa"
TIMEOUT = 60
EXPORT_TIMEOUT = 110
FILTROS = ("empresa", "horizonte", "agrupar", "estimativas", "contas_fora", "meses")
FILTROS_LANCAMENTOS = ("fase", "tipo", "natureza", "origem", "q")
FASES = (
    ("realizado", "Realizado no mês"),
    ("projetado", "Provisão"),
    ("aberto", "Vencido ou vence hoje"),
    ("sem_programacao", "Recebível sem previsão válida"),
    ("baixa_futura", "Baixa com data futura"),
)
TIPOS = (
    ("entrada", "Entradas"),
    ("saida", "Saídas"),
    ("acordo", "Acordos"),
    ("recorrente", "Recorrentes"),
    ("interno", "Entre empresas do grupo"),
    ("presumido", "Natureza presumida"),
    ("transitoria", "Conta transitória"),
    ("divergente", "Pago diferente da provisão"),
)
# Classificação de recorrentes (mesma versão do atalho da Operação). Só
# aparece com o recurso ligado e uma versão ativa; o acordo vem primeiro.
ORIGENS = (
    ("recorrente", "Recorrente (operação)"),
    ("recorrente_acordo", "Recorrente em acordo"),
    ("fora", "Fora da recorrência"),
    ("sem_vinculo", "Em revisão"),
)
COLUNAS_CSV = (
    "Identificador", "Empresa", "Fornecedor/cliente", "Documento", "Título", "Parcela", "Data", "Vencimento",
    "Situação", "Natureza", "Direção", "Valor (R$)", "Recorrente", "Acordo", "Entre empresas", "Estimativa",
    "Critério", "Origem", "Classificação de recorrentes", "Grupo de recorrência",
    "Diferente da provisão", "Valor da provisão (R$)", "Diferença da provisão (R$)", "Dias do vencimento",
)


def _sem_cache(response):
    response["Cache-Control"] = "private, no-store"
    return response


def _parametros(request, nomes):
    return {nome: request.GET[nome] for nome in nomes if request.GET.get(nome)}


def _mensagem(exc):
    from .views import extract_api_error_message  # noqa: PLC0415 - views importa este módulo pelas rotas

    if exc.status_code is None:  # sem resposta da API: o texto original traz o endereço interno
        return "A consulta demorou mais que o esperado ou a API está fora do ar. Tente de novo em instantes."
    return extract_api_error_message(exc)


def _status(exc):
    return exc.status_code if exc.status_code and 400 <= exc.status_code <= 599 else 502


def _login_vencido(request):
    """A página não consulta a API; sem isto o login vencido viraria só um erro nos dados."""
    origem = urlsplit(request.headers.get("Referer") or "")
    destino = reverse("contas_pagar_fluxo_caixa") + (f"?{origem.query}" if origem.query else "")
    request.session.flush()
    return _sem_cache(JsonResponse({
        "erro": "Sua sessão expirou. Entre de novo.",
        "login": f"/login/?{urlencode({'next': destino, 'sessao': 'expirada'})}",
    }, status=401))


def _json(request, path, params):
    try:
        dados = api_get(path, params, timeout=TIMEOUT)
    except ApiError as exc:
        if token_api_recusado():
            return _login_vencido(request)
        return _sem_cache(JsonResponse({"erro": _mensagem(exc)}, status=_status(exc)))
    return _sem_cache(JsonResponse(dados))


@require_GET
def pagina(request):
    user = request.session.get("api_user") or {}
    return _sem_cache(render(request, "contas_pagar_fluxo_caixa.html", {
        "fases": FASES,
        "tipos": TIPOS,
        "origens": ORIGENS,
        "ve_extratos": can_access_route(user, "contas_pagar_extrato_arquivo"),
    }))


@require_GET
def dados(request):
    return _json(request, FLUXO_CAIXA_PATH, _parametros(request, FILTROS))


@require_GET
def mensal(request):
    return _json(request, f"{FLUXO_CAIXA_PATH}/mensal", _parametros(request, FILTROS))


@require_GET
def matriz(request):
    return _json(request, f"{FLUXO_CAIXA_PATH}/matriz", _parametros(request, (*FILTROS, "caminhos")))


@require_GET
def lancamentos(request):
    return _json(
        request,
        f"{FLUXO_CAIXA_PATH}/lancamentos",
        _parametros(request, (*FILTROS, *FILTROS_LANCAMENTOS, "page")),
    )


@require_GET
def lancamento(request, evento_id):
    return _json(request, f"{FLUXO_CAIXA_PATH}/lancamentos/{quote(evento_id, safe='')}", {})


def _celula(valor):
    """Texto do MV que começa como fórmula vira texto comum na planilha."""
    texto = "" if valor is None else str(valor)
    return f"'{texto}" if texto.lstrip()[:1] in {"=", "+", "-", "@"} or texto[:1] in {"\t", "\r", "\n"} else texto


def _data(valor):
    return "/".join(reversed(str(valor)[:10].split("-"))) if valor else ""


def _sim(valor):
    return "Sim" if valor else "Não"


def _reais(centavos):
    if centavos is None:
        return ""
    sinal = "-" if centavos < 0 else ""
    centavos = abs(int(centavos))
    return f"{sinal}{centavos // 100},{centavos % 100:02d}"


MOTIVOS_PROVISAO = {"valor": "Valor", "data": "Data", "sem_provisao": "Sem provisão"}


def _divergencia_csv(divergencia):
    if not divergencia:
        return ("", "", "", "")
    motivos = " e ".join(MOTIVOS_PROVISAO.get(t, t) for t in divergencia.get("tipos", []))
    return (motivos, _reais(divergencia.get("valor_provisao")), _reais(divergencia.get("diferenca")),
            divergencia.get("dias") or "")


def _linha_csv(item):
    centavos = int(item["valor"])
    return [_celula(v) for v in (
        item["id"], item.get("empresa_nome"), item.get("nome"), item.get("documento"), item.get("titulo"),
        item.get("parcela"), _data(item.get("data")), _data(item.get("vencimento")),
        dict(FASES).get(item["fase"], item["fase"]), item.get("natureza"),
        "Entrada" if item["direcao"] == "entrada" else "Saída",
        f"{centavos // 100},{centavos % 100:02d}",
        _sim(item.get("recorrente")), _sim(item.get("acordo")), _sim(item.get("interno")),
        _sim(item.get("estimado")), item.get("criterio"), item.get("origem"),
        dict(ORIGENS).get(item.get("origem_recorrencia"), ""), item.get("grupo_recorrencia"),
    )] + [str(v) for v in _divergencia_csv(item.get("divergencia"))]  # números calculados aqui, com sinal


@require_GET
def exportar(request):
    params = {**_parametros(request, (*FILTROS, *FILTROS_LANCAMENTOS)), "exportar": "true"}
    try:
        resultado = api_get(f"{FLUXO_CAIXA_PATH}/lancamentos", params, timeout=EXPORT_TIMEOUT)
    except ApiError as exc:
        return _sem_cache(HttpResponse(
            f"Fluxo de Caixa: {_mensagem(exc)}", status=_status(exc), content_type="text/plain; charset=utf-8",
        ))
    response = HttpResponse("﻿", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="fluxo-de-caixa-lancamentos.csv"'
    response["X-Content-Type-Options"] = "nosniff"
    escritor = csv.writer(response, delimiter=";")
    escritor.writerow(COLUNAS_CSV)
    escritor.writerows(_linha_csv(item) for item in resultado["itens"])
    return _sem_cache(response)
