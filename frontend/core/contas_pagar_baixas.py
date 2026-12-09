"""Contas a Pagar · Lançamento de Serviços · 4. Baixa.

Duas abas:
- Pendentes de baixa: parcelas em aberto no MV dos títulos importados pelo
  Receita Certa. "Registrar baixa" abre a janela com conta corrente, data,
  acréscimo e desconto. Se houver débito no extrato, ele é sugerido. A
  simulação mostra o que será gravado e a gravação usa o login MV do operador.
- Baixas registradas: pesquisa das baixas desses títulos, feitas pelo Receita
  Certa ou pelo Soul MV.
"""

import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from math import ceil
from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .services import ApiError, api_get, api_post
from .views import (
    CP_NFSE_FUSO,
    CP_NFSE_PATH,
    CP_NFSE_TIMEOUT,
    _cp_valor_mv,
    _mv_vinculo,
    as_positive_int,
    extract_api_error_message,
)

BAIXAS_PATH = f"{CP_NFSE_PATH}/financeiro/baixas"
POR_PAGINA = 20
ABAS = (("pendentes", "Pendentes de baixa"), ("registradas", "Baixas registradas"))
ORIGENS = (("todas", "Todas"), ("receita_certa", "Receita Certa"), ("soul_mv", "Soul MV"))
FILTROS_PENDENTES = ("empresa", "vencimento_ate", "fornecedor", "documento")
FILTROS_REGISTRADAS = ("desde", "ate", "fornecedor", "documento", "conta", "origem")
RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_VALOR = re.compile(r"^\d{1,13}([.,]\d{1,2})?$")
CAMPOS_PAGAMENTO = ("cd_itcon_pag", "cd_con_cor", "dt_pagamento", "vl_acrescimo", "vl_desconto", "extrato_linha_id")


def _hoje():
    return datetime.now(CP_NFSE_FUSO).date()


def _data(texto):
    return texto if texto and RE_DATA.match(texto) else ""


def _valor(texto):
    """'1.234,56' ou '1234.56' -> '1234.56'; vazio -> '0'. None se inválido."""
    texto = (texto or "").strip().replace("R$", "").replace(" ", "")
    if not texto:
        return "0"
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    if not RE_VALOR.match(texto):
        return None
    try:
        return str(Decimal(texto).quantize(Decimal("0.01")))
    except InvalidOperation:
        return None


def _filtros(request, aba):
    fonte = request.POST if request.method == "POST" else request.GET
    if aba == "pendentes":
        return {
            "empresa": fonte.get("empresa") or "",
            "vencimento_ate": _data(fonte.get("vencimento_ate")),
            "fornecedor": (fonte.get("fornecedor") or "").strip()[:120],
            "documento": (fonte.get("documento") or "").strip()[:60],
        }
    origem = fonte.get("origem") or "todas"
    return {
        "desde": _data(fonte.get("desde")),
        "ate": _data(fonte.get("ate")),
        "fornecedor": (fonte.get("fornecedor") or "").strip()[:120],
        "documento": (fonte.get("documento") or "").strip()[:60],
        "conta": fonte.get("conta") if (fonte.get("conta") or "").isdigit() else "",
        "origem": origem if origem in dict(ORIGENS) else "todas",
    }


def _params_api(aba, filtros):
    if aba == "pendentes":
        params = {k: filtros[k] for k in ("vencimento_ate", "fornecedor", "documento") if filtros[k]}
        if filtros["empresa"].isdigit():
            params["cd_multi_empresa"] = filtros["empresa"]
        return params
    params = {k: filtros[k] for k in ("desde", "ate", "fornecedor", "documento") if filtros[k]}
    if filtros["conta"]:
        params["cd_con_cor"] = filtros["conta"]
    if filtros["origem"] != "todas":
        params["origem"] = filtros["origem"]
    return params


def _paginar(request, itens, base_query):
    total = len(itens)
    total_pages = max(ceil(total / POR_PAGINA), 1)
    page = min(as_positive_int(request.GET.get("page"), 1), total_pages)
    offset = (page - 1) * POR_PAGINA
    pagina = itens[offset:offset + POR_PAGINA]
    return pagina, {
        "page": page, "total_pages": total_pages,
        "page_options": [{"number": n, "selected": n == page} for n in range(1, total_pages + 1)],
        "has_previous": page > 1, "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**base_query, 'page': page - 1})}" if page > 1 else "",
        "next_url": f"?{urlencode({**base_query, 'page': page + 1})}" if page < total_pages else "",
        "start": offset + 1 if pagina else 0, "end": offset + len(pagina), "total": total, "query": base_query,
    }


def _dados_pagamento(fonte):
    """Campos do formulário da janela, validados para a API. (dados, erro)"""
    cd_itcon_pag = fonte.get("cd_itcon_pag") or ""
    conta = fonte.get("cd_con_cor") or ""
    dt_pagamento = _data(fonte.get("dt_pagamento"))
    acrescimo, desconto = _valor(fonte.get("vl_acrescimo")), _valor(fonte.get("vl_desconto"))
    linha = fonte.get("extrato_linha_id") or ""
    if not cd_itcon_pag.isdigit() or not conta.isdigit() or not dt_pagamento:
        return None, "Informe a conta corrente e a data do pagamento."
    if acrescimo is None or desconto is None:
        return None, "Acréscimo e desconto devem ser valores como 12,34."
    dados = {"cd_itcon_pag": int(cd_itcon_pag), "cd_con_cor": int(conta), "dt_pagamento": dt_pagamento,
             "vl_acrescimo": acrescimo, "vl_desconto": desconto}
    if linha.isdigit():
        dados["extrato_linha_id"] = int(linha)
    return dados, None


def _formatar_simulacao(simulacao):
    for tabela, campos in (simulacao.get("gravacoes") or {}).items():
        simulacao.setdefault("tabelas", []).append({
            "tabela": tabela,
            "linhas": [{"campo": campo.upper(), "valor": _cp_valor_mv(campo, valor)} for campo, valor in campos.items()
                       if valor is not None],
        })
    return simulacao


def _janela(request, cd_itcon_pag, formulario=None, simulacao=None):
    """Contexto da janela "Registrar baixa"; None se a parcela não puder ser carregada."""
    try:
        opcoes = api_get(f"{BAIXAS_PATH}/parcelas/{cd_itcon_pag}/opcoes", timeout=CP_NFSE_TIMEOUT)
    except ApiError as exc:
        messages.error(request, f"Não foi possível abrir a baixa: {extract_api_error_message(exc)}")
        return None
    linhas = opcoes.get("linhas_extrato") or []
    for linha in linhas:
        linha["dias_antes"] = -int(linha.get("dias") or 0)
    contas = opcoes.get("contas") or []
    if formulario is None:
        sugerida = linhas[0] if linhas else None
        formulario = {
            "cd_itcon_pag": str(cd_itcon_pag),
            "cd_con_cor": str(sugerida["cd_con_cor"]) if sugerida else (str(contas[0]["cd_con_cor"]) if contas else ""),
            "dt_pagamento": str(sugerida["data"])[:10] if sugerida else str(opcoes.get("hoje") or _hoje()),
            "vl_acrescimo": "", "vl_desconto": "",
            "extrato_linha_id": str(sugerida["id"]) if sugerida else "",
        }
    return {"opcoes": opcoes, "parcela": opcoes.get("parcela") or {}, "contas": contas, "linhas": linhas,
            "formulario": formulario, "simulacao": _formatar_simulacao(simulacao) if simulacao else None}


def _retorno(request, aba, filtros, **extra):
    query = {"aba": aba, **{k: v for k, v in filtros.items() if v and not (k == "origem" and v == "todas")}, **extra}
    return redirect(f"{reverse('contas_pagar_baixas')}?{urlencode(query)}")


@require_http_methods(["GET", "POST"])
def contas_pagar_baixas(request):
    aba = (request.POST if request.method == "POST" else request.GET).get("aba") or "pendentes"
    if aba not in dict(ABAS):
        aba = "pendentes"
    filtros = _filtros(request, aba)
    janela = None

    if request.method == "POST":
        acao = request.POST.get("acao")
        dados, erro = _dados_pagamento(request.POST)
        formulario = {k: request.POST.get(k) or "" for k in CAMPOS_PAGAMENTO}
        if erro:
            messages.error(request, erro)
            if formulario["cd_itcon_pag"].isdigit():
                return _retorno(request, aba, filtros, baixar=formulario["cd_itcon_pag"])
            return _retorno(request, aba, filtros)
        if acao == "registrar":
            assinatura = request.POST.get("assinatura") or ""
            if request.POST.get("confirmo") != "1" or len(assinatura) < 8:
                messages.error(request, "Simule e marque a confirmação antes de registrar a baixa.")
                return _retorno(request, aba, filtros, baixar=dados["cd_itcon_pag"])
            try:
                resultado = api_post(BAIXAS_PATH, {**dados, "assinatura": assinatura})
            except ApiError as exc:
                messages.error(request, f"A baixa não foi registrada: {extract_api_error_message(exc)}")
                return _retorno(request, aba, filtros, baixar=dados["cd_itcon_pag"])
            nfse = resultado.get("nfse") or {}
            messages.success(
                request,
                f"Baixa registrada no MV por {resultado.get('cd_usuario_mv')}: pagamento {resultado.get('cd_pagcon_pag')} "
                f"de {_cp_valor_mv('vl_pago', resultado.get('vl_pago'))} (NFS-e {nfse.get('numero_nfse', '')}).",
            )
            return _retorno(request, aba, filtros)
        try:
            simulacao = api_post(f"{BAIXAS_PATH}/simulacao", dados)
        except ApiError as exc:
            messages.error(request, f"Não foi possível simular a baixa: {extract_api_error_message(exc)}")
            return _retorno(request, aba, filtros, baixar=dados["cd_itcon_pag"])
        janela = _janela(request, dados["cd_itcon_pag"], formulario=formulario, simulacao=simulacao)
    elif (request.GET.get("baixar") or "").isdigit():
        janela = _janela(request, int(request.GET["baixar"]))

    payload = {}
    try:
        payload = api_get(BAIXAS_PATH if aba == "registradas" else f"{BAIXAS_PATH}/pendentes",
                          _params_api(aba, filtros), timeout=CP_NFSE_TIMEOUT)
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar as baixas: {extract_api_error_message(exc)}")
    itens = payload.get("itens") or []
    if aba == "registradas" and not filtros["desde"]:
        filtros["desde"] = str(payload.get("desde") or (_hoje() - timedelta(days=30)))
        filtros["ate"] = filtros["ate"] or str(payload.get("ate") or _hoje())
    empresas = sorted({i["cd_multi_empresa"] for i in itens if i.get("cd_multi_empresa")})
    contas = sorted({(i.get("cd_con_cor"), i.get("ds_con_cor")) for i in itens if i.get("cd_con_cor")}, key=lambda c: c[0])
    base_query = {"aba": aba, **{k: v for k, v in filtros.items() if v and not (k == "origem" and v == "todas")}}
    pagina, pagination = _paginar(request, itens, base_query)
    response = render(request, "contas_pagar_baixas.html", {
        "aba": aba,
        "abas": ABAS,
        "origens": ORIGENS,
        "filtros": filtros,
        "resumo": payload.get("resumo") or {},
        "itens": pagina,
        "pagination": pagination,
        "empresas": empresas,
        "contas_filtro": contas,
        "janela": janela,
        "hoje": _hoje(),
        "mv_vinculo": _mv_vinculo(),
    })
    response["Cache-Control"] = "private, no-store"
    return response
