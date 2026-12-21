"""Contas a Pagar · Fornecedores recorrentes.

- Histórico: mês de lançamento, pagos e em aberto, bruto, líquido e títulos
  (valores atuais do MV), para os fornecedores da versão ativa.
- Versões (TI e administrador): carga do pacote do financeiro, conferência
  com o MV, ativação e desativação. Nada é gravado no MV.
- Revisão (financeiro, tela Gestão): títulos lançados depois do corte do
  pacote, com o grupo sugerido pelo histórico; a validação registra
  revisor, data, motivo e versão, sem alterar o pacote nem o MV.

O atalho "Recorrentes" da Operação fica em views.py (mesma tela das visões).
"""

import json
import re
from math import ceil
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from .services import ApiError, api_get, api_request

BASE_PATH = "/app_glosas/financeiro/contas-a-pagar/recorrentes"
TIMEOUT = 90
POR_PAGINA = 30
PERFIS_GESTAO = {"ti", "administrador"}
RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_VERSAO = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
CENARIOS = (
    ("recorrente", "Recorrentes"),
    ("cenario_47", "Comparar · 47 integrais"),
    ("fora", "Fora da recorrência"),
    ("todos", "Todos os títulos dos fornecedores do pacote"),
)
ARQUIVOS = ("grupos", "titulos", "controle")
MAX_ARQUIVO = 10 * 1024 * 1024
MESES = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")
SITUACOES = (
    ("valor_divergente", "Valor diferente do pacote"),
    ("fornecedor_divergente", "Fornecedor diferente do pacote"),
    ("sem_parcelas", "Título sem parcelas"),
    ("ausentes", "Título ausente no MV"),
)


def _mensagem(exc):
    from .views import extract_api_error_message  # noqa: PLC0415 - views importa este módulo pelas rotas

    if exc.status_code is None:
        return "A consulta demorou mais que o esperado ou a API está fora do ar. Tente de novo em instantes."
    return extract_api_error_message(exc)


def _erros_do_pacote(exc):
    """Pacote recusado: a API devolve a lista de erros da validação."""
    try:
        detalhe = json.loads(str(exc)).get("detail")
    except (ValueError, AttributeError):
        return None
    if isinstance(detalhe, dict) and detalhe.get("erros"):
        erros = detalhe["erros"]
        return f"{detalhe.get('mensagem', 'Pacote recusado.')} " + "; ".join(erros[:5]) + (
            f" (e mais {len(erros) - 5})" if len(erros) > 5 else "")
    return None


def _gestor(request):
    return (request.session.get("api_user") or {}).get("perfil") in PERFIS_GESTAO


def _reais(centavos):
    return f"{(centavos or 0) / 100:.2f}"


# ---------------------------------------------------------------- histórico


def _filtros_historico(request):
    filtros = {}
    for nome in ("inicio", "fim"):
        valor = (request.GET.get(nome) or "").strip()
        if RE_DATA.match(valor):
            filtros[nome] = valor
    empresa = (request.GET.get("empresa") or "").strip()
    if empresa.isdigit():
        filtros["empresa"] = empresa
    cenario = request.GET.get("cenario") or "recorrente"
    filtros["cenario"] = cenario if cenario in dict(CENARIOS) else "recorrente"
    busca = (request.GET.get("q") or "").strip()[:120]
    if busca:
        filtros["q"] = busca
    if request.GET.get("somente_mistos") == "1":
        filtros["somente_mistos"] = "true"
    return filtros


@require_GET
def historico(request):
    filtros = _filtros_historico(request)
    valor = "bruto" if request.GET.get("valor") == "bruto" else "liquido"
    indice = 1 if valor == "bruto" else 2
    try:
        dados = api_get(f"{BASE_PATH}/historico", filtros, timeout=TIMEOUT)
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar o histórico: {_mensagem(exc)}")
        dados = None
    linhas, colunas = [], []
    if dados:
        colunas = [{"mes": mes, "rotulo": f"{MESES[int(mes[5:7]) - 1]}/{mes[2:4]}"} for mes in dados["meses"]]
        for item in dados["fornecedores"]:
            linhas.append({
                **item,
                "celulas": [
                    {"valor": _reais(item["meses"].get(c["mes"], [0, 0, 0])[indice]),
                     "titulos": item["meses"].get(c["mes"], [0, 0, 0])[0]}
                    for c in colunas
                ],
                "total_valor": _reais(item["total"][indice]),
            })
    total_paginas = max(1, ceil(len(linhas) / POR_PAGINA))
    try:
        pagina = min(max(1, int(request.GET.get("page", 1))), total_paginas)
    except ValueError:
        pagina = 1
    base = {**filtros, "valor": valor}
    contexto = {
        "dados": dados,
        "filtros": filtros,
        "campo_inicio": filtros.get("inicio") or (dados or {}).get("inicio", ""),
        "campo_fim": filtros.get("fim") or (dados or {}).get("fim", ""),
        "valor": valor,
        "cenarios": CENARIOS,
        "colunas": colunas,
        "linhas": linhas[(pagina - 1) * POR_PAGINA: pagina * POR_PAGINA],
        "quantidade": len(linhas),
        "totais": [
            {"valor": _reais(dados["totais_mes"][c["mes"]][indice]), "titulos": dados["totais_mes"][c["mes"]][0]}
            for c in colunas
        ] if dados else [],
        "total": {
            "titulos": dados["total"][0], "bruto": _reais(dados["total"][1]), "liquido": _reais(dados["total"][2]),
        } if dados else None,
        "pagina": pagina,
        "total_paginas": total_paginas,
        "pagina_anterior": f"?{urlencode({**base, 'page': pagina - 1})}" if pagina > 1 else None,
        "pagina_seguinte": f"?{urlencode({**base, 'page': pagina + 1})}" if pagina < total_paginas else None,
        "url_valor": {v: f"?{urlencode({**filtros, 'valor': v})}" for v in ("liquido", "bruto")},
        "gestor": _gestor(request),
    }
    return render(request, "contas_pagar_recorrentes_historico.html", contexto)


@require_GET
def historico_titulos(request):
    empresa = (request.GET.get("empresa") or "").strip()
    fornecedor = (request.GET.get("fornecedor") or "").strip()
    if not empresa.isdigit() or not fornecedor.lstrip("-").isdigit():
        return HttpResponse("Fornecedor inválido.", status=400)
    params = {"empresa": empresa, "fornecedor": fornecedor}
    for nome in ("inicio", "fim"):
        valor = (request.GET.get(nome) or "").strip()
        if RE_DATA.match(valor):
            params[nome] = valor
    try:
        dados = api_get(f"{BASE_PATH}/historico/titulos", params, timeout=TIMEOUT)
    except ApiError as exc:
        return HttpResponse(_mensagem(exc), status=503)
    titulos = [
        {**t, "bruto": _reais(t["bruto_cent"]), "liquido": _reais(t["liquido_cent"])}
        for t in dados["titulos"]
    ]
    response = render(request, "partials/recorrentes_historico_titulos.html", {"titulos": titulos})
    response["Cache-Control"] = "private, no-store"
    return response


# ---------------------------------------------------------------- versões


def _ler_arquivos(request):
    pacote = {}
    for nome in ARQUIVOS:
        arquivo = request.FILES.get(nome)
        if arquivo is None:
            raise ValueError(f"Envie o arquivo {nome}.json.")
        if arquivo.size > MAX_ARQUIVO:
            raise ValueError(f"{nome}.json passa de 10 MB.")
        try:
            pacote[nome] = json.loads(arquivo.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"{nome}.json não é um JSON UTF-8 válido.") from exc
        if not isinstance(pacote[nome], list):
            raise ValueError(f"{nome}.json deve conter uma lista.")
    return pacote


def _post(path, dados, timeout=120):
    return api_request("POST", path, json=dados, timeout=timeout).json()


def _acao_versoes(request):
    acao = request.POST.get("acao")
    versao = (request.POST.get("versao") or "").strip()
    if acao in {"carregar", "ativar"} and not RE_VERSAO.match(versao):
        raise ValueError("Versão inválida (ex.: rec-20261218-v1).")
    if acao == "carregar":
        resumo = _post(f"{BASE_PATH}/versoes", {"versao": versao, **_ler_arquivos(request)})
        if resumo.get("ja_carregada"):
            messages.info(request, f"A versão {versao} já estava carregada com o mesmo conteúdo. Nada foi duplicado.")
        else:
            messages.success(request, f"Versão {versao} carregada: {resumo['grupos']} grupos e {resumo['titulos']} títulos. Confira no MV antes de ativar.")
        return {"conferir": versao}
    if acao == "ativar":
        _post(f"{BASE_PATH}/versoes/{versao}/ativar", {"observacao": (request.POST.get("observacao") or "").strip()[:500] or None})
        messages.success(request, f"Versão {versao} ativa. O atalho da Operação usa esta versão.")
        return {}
    if acao == "desativar":
        _post(f"{BASE_PATH}/versoes/desativar", {})
        messages.success(request, "Nenhuma versão ativa. A Operação volta a mostrar só a visão Todas.")
        return {}
    raise ValueError("Ação desconhecida.")


@require_http_methods(["GET", "POST"])
def versoes(request):
    if not _gestor(request):
        return HttpResponse("Só TI ou administrador gerenciam as versões de recorrentes.", status=403)
    if request.method == "POST":
        retorno = {}
        try:
            retorno = _acao_versoes(request)
        except ValueError as exc:
            messages.error(request, str(exc))
        except ApiError as exc:
            messages.error(request, f"Não foi possível concluir: {_erros_do_pacote(exc) or _mensagem(exc)}")
        destino = reverse("contas_pagar_recorrentes_versoes")
        return redirect(f"{destino}?{urlencode(retorno)}" if retorno else destino)
    try:
        lista = api_get(f"{BASE_PATH}/versoes", timeout=30)
    except ApiError as exc:
        messages.error(request, f"Não foi possível listar as versões: {_mensagem(exc)}")
        lista = {"habilitada": False, "versoes": []}
    conferencia = None
    conferir = (request.GET.get("conferir") or "").strip()
    if RE_VERSAO.match(conferir):
        try:
            conferencia = api_get(f"{BASE_PATH}/versoes/{conferir}/conferencia", timeout=TIMEOUT)
        except ApiError as exc:
            messages.error(request, f"Não foi possível conferir no MV: {_mensagem(exc)}")
    if conferencia:
        conferencia["cenarios_reais"] = {
            nome: {lado: [v[0], _reais(v[1]), _reais(v[2])] for lado, v in valores.items()}
            for nome, valores in conferencia["cenarios"].items()
        }
        conferencia["linhas_situacao"] = [
            (chave, rotulo, conferencia["quantidades"].get(chave, 0), conferencia["situacoes"].get(chave, []))
            for chave, rotulo in SITUACOES
        ]
        for chave in ("fora_do_pacote", "posteriores_ao_corte"):
            bloco = conferencia[chave]
            bloco["bruto"], bloco["liquido"] = _reais(bloco["soma"][1]), _reais(bloco["soma"][2])
    return render(request, "contas_pagar_recorrentes_versoes.html", {
        "habilitada": lista.get("habilitada"), "versoes": lista.get("versoes", []), "conferencia": conferencia,
    })


# ---------------------------------------------------------------- revisão

RE_CHAVE = re.compile(r"^(\d{1,4})_(\d{1,12})$")


def _itens_da_revisao(request):
    """Linhas marcadas no formulário: grupo, marcas e motivo de cada uma."""
    itens = []
    for chave in request.POST.getlist("sel")[:500]:
        achado = RE_CHAVE.match(chave)
        if not achado:
            continue
        recorrente = 1 if request.POST.get(f"rec_{chave}") == "1" else 0
        itens.append({
            "empresa": int(achado.group(1)),
            "titulo": int(achado.group(2)),
            "grupo": (request.POST.get(f"grupo_{chave}") or "").strip()[:40],
            "recorrente": recorrente,
            # Recorrente pertence sempre ao cenário comparativo (47 integrais).
            "cenario_47": max(recorrente, 1 if request.POST.get(f"c47_{chave}") == "1" else 0),
            "motivo": (request.POST.get(f"motivo_{chave}") or "").strip()[:300],
        })
    if not itens:
        raise ValueError("Marque ao menos um título para validar.")
    return itens


@require_http_methods(["GET", "POST"])
def revisao(request):
    if request.method == "POST":
        try:
            resultado = _post(f"{BASE_PATH}/revisao", {"itens": _itens_da_revisao(request)}, timeout=TIMEOUT)
            messages.success(request, f"{resultado['gravados']} título(s) validado(s) na versão {resultado['versao']}.")
        except ValueError as exc:
            messages.error(request, str(exc))
        except ApiError as exc:
            messages.error(request, f"Não foi possível validar: {_erros_do_pacote(exc) or _mensagem(exc)}")
        return redirect(f"{reverse('contas_pagar_recorrentes_revisao')}?{request.GET.urlencode()}")
    filtros = {}
    empresa = (request.GET.get("empresa") or "").strip()
    if empresa.isdigit():
        filtros["empresa"] = empresa
    busca = (request.GET.get("q") or "").strip()[:120]
    if busca:
        filtros["q"] = busca
    if request.GET.get("sem_historico") == "1":
        filtros["sem_historico"] = "true"
    try:
        dados = api_get(f"{BASE_PATH}/revisao", filtros, timeout=TIMEOUT)
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar a fila de revisão: {_mensagem(exc)}")
        dados = None
    revisoes = []
    if dados:
        try:
            revisoes = api_get(f"{BASE_PATH}/revisoes", timeout=30)["revisoes"]
        except ApiError as exc:
            messages.error(request, f"Não foi possível listar as revisões: {_mensagem(exc)}")
    titulos = [
        {**t, "chave": f"{t['empresa']}_{t['titulo']}", "bruto": _reais(t["bruto_cent"]),
         "liquido": _reais(t["liquido_cent"])}
        for t in (dados or {}).get("titulos", [])
    ]
    response = render(request, "contas_pagar_recorrentes_revisao.html", {
        "dados": dados, "filtros": filtros, "titulos": titulos, "revisoes": revisoes,
        "sem_historico": request.GET.get("sem_historico") == "1",
    })
    response["Cache-Control"] = "private, no-store"
    return response
