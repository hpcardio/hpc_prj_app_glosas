from .spu_access import require_spu_permission
from .payables_priority import (AGES, priority_options, extra_filters, month_start, decorate_suppliers, decorate_matrix, trend_history, summary_card_filters, summary_card_links)
import re
import secrets
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
import json
import logging
import threading
import time
from math import ceil, log10
from hashlib import sha256
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl

import requests
from django.contrib import messages
from django.conf import settings
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .payables_export import build_payables_workbook
from . import petrobras

from .access import (
    ROUTE_PERMISSIONS,
    SCREEN_KEYS,
    build_screen_groups,
    can_access_screen,
    first_allowed_url,
    is_ti,
)
from .services import (
    ApiError,
    api_authenticate,
    api_delete,
    api_get,
    api_get_stream,
    api_patch,
    api_post,
    api_post_files,
    api_put,
)
from .spu_recaptcha import (
    SpuNovncUnavailable,
    get_spu_recaptcha_status,
)

PATIENTS_PER_PAGE = 10
TIPOS_ATENDIMENTO = ('Ambulatório', 'Externo', 'Urgência', 'Internação')
PRAZOS_RECURSO_CONVENIO_PATH = "/app_glosas/prazos-recurso-convenio"
# Percentuais de retenção por convênio (cálculo das retenções do Contas a Receber).
RETENCOES_CONVENIO_PATH = "/app_glosas/financeiro/contas-a-receber/retencoes-convenio"
IMPOSTOS_RETENCAO = ("iss", "ir", "pis", "cofins", "csll")
logger = logging.getLogger(__name__)
CONVENIOS_PATH = "/app_glosas/convenios"
DASHBOARD_GLOSAS_CACHE_KEY = "dashboard:registros-glosa"
DASHBOARD_PRAZOS_CACHE_KEY = "dashboard:prazos-recurso-convenio"
DASHBOARD_CONVENIOS_CACHE_KEY = "dashboard:convenios"
DASHBOARD_TISS_CACHE_KEY = "dashboard:tiss-motivos"
DASHBOARD_FOLLOW_UP_CACHE_KEY = "dashboard:follow-up-resumo"
DASHBOARD_REQUEST_TIMEOUT = 15
# The Follow-Up summary costs ~40 s of global API preparation: the dashboard
# shows the last summary at once and refreshes it in the background.
DASHBOARD_FOLLOW_UP_TIMEOUT = 180
DASHBOARD_FOLLOW_UP_CACHE_SECONDS = 300
DASHBOARD_FOLLOW_UP_KEEP_SECONDS = 24 * 3600
DASHBOARD_FOLLOW_UP_LOCK_KEY = "dashboard:follow-up-resumo:atualizando"
DASHBOARD_FOLLOW_UP_PAGE_SIZE = 1000
# After a save the summary refreshes on the next visit, but at most once in
# this window: a burst of recursos/acatos must not trigger one full listing
# load (two global API preparations) per save.
DASHBOARD_FOLLOW_UP_MIN_REFRESH_SECONDS = 120
ACOMPANHAMENTO_GLOSAS_CACHE_KEY = DASHBOARD_GLOSAS_CACHE_KEY
CONTA_TISS_CACHE_KEY = "conta-atendimento:tiss"
# Saves bump this version instead of wiping the whole cache: API payload keys
# from older versions are simply never read again and expire on their own.
API_CACHE_VERSION_KEY = "api:versao"
# Reference lists that glosa saves never change keep their cache.
API_CACHE_NAMESPACES_ESTAVEIS = frozenset({
    DASHBOARD_CONVENIOS_CACHE_KEY,
    CONTA_TISS_CACHE_KEY,
})
DEFAULT_DASHBOARD_PERIOD_MONTHS = 12
DASHBOARD_GLOSAS_LIMIT = 25000
CONCILIACAO_FATURAMENTO_PATH = (
    "/app_glosas/financeiro/conciliacao-faturamento"
)
CONCILIACOES_SEM_RECEBIMENTO_PATH = (
    f"{CONCILIACAO_FATURAMENTO_PATH}/sem-recebimento"
)
CONCILIACOES_GERENCIAMENTO_PATH = (
    f"{CONCILIACAO_FATURAMENTO_PATH}/conciliacoes"
)
FOLLOW_UP_GLOSAS_PATH = f"{CONCILIACAO_FATURAMENTO_PATH}/glosas-pendentes"
# Filtros que também restringem os pacientes e itens dentro de um card.
# O detalhe carregado ao expandir o card precisa recebê-los, senão a API
# devolve todos os pacientes da remessa.
FOLLOW_UP_DETAIL_FILTER_KEYS = (
    "nr_guia",
    "numero_lote",
    "paciente",
    "cd_atendimento",
    "tipo_atendimento",
)
# Filtros da tela que reduzem o conteúdo do processo: o PDF do recurso
# recebe os mesmos, para trazer só o que está sendo exibido.
FOLLOW_UP_PDF_FILTER_KEYS = (
    "cd_remessa",
    "numero_protocolo",
    *FOLLOW_UP_DETAIL_FILTER_KEYS,
)
FOLLOW_UP_RECURSO_PDF_PATH = f"{FOLLOW_UP_GLOSAS_PATH}/recurso.pdf"
FOLLOW_UP_RECURSO_PDF_TIMEOUT = 120
TRIAGEM_RECURSO_PDF_PATH = "/app_glosas/glosas/recurso.pdf"
DESCRICOES_AGRUPADAS_GLOSA_PATH = (
    "/app_glosas/glosas/descricoes-agrupadas"
)
PROCESSOS_RECURSO_PATH = f"{CONCILIACAO_FATURAMENTO_PATH}/recursos-processos"
PROCESSOS_RECURSO_TIMEOUT = 60
PROCESSOS_RECURSO_CACHE_SECONDS = int(
    getattr(settings, "RECURSOS_CACHE_SECONDS", 300)
)
ASSOCIACOES_REMESSAS_IPM_PATH = (
    "/app_glosas/financeiro/associacoes-remessas-ipm"
)
ASSOCIACOES_ITENS_IPM_PATH = (
    "/app_glosas/financeiro/associacoes-itens-ipm"
)
ASSOCIACOES_MAIDA_PATH = "/app_glosas/financeiro/associacoes-maida"
ORIGEM_ASSOCIACAO_MAIDA = "maida"
ASSOCIACAO_ITEM_CRITERIOS = {
    "competencia_guia_servico_carteira": (
        "Competência, guia/senha, procedimento e carteira"
    ),
    "atendimento_guia_servico_carteira_valor": (
        "Atendimento, guia/senha, procedimento, carteira e valor"
    ),
    "lancamento_dia_coalesce_servico_carteira": (
        "Data do lançamento, procedimento e carteira"
    ),
    "competencia_servico_carteira": (
        "Competência, procedimento e carteira"
    ),
    "competencia_tuss_carteira": "Competência, TUSS e carteira",
    "lancamento_coalesce_servico_carteira": (
        "Competência do lançamento, procedimento e carteira"
    ),
    "atendimento_guia_coalesce_servico_valor": (
        "Atendimento, guia/senha, procedimento e valor"
    ),
    "lancamento_pro_fat_carteira_valor": (
        "Competência do lançamento, procedimento, carteira e valor"
    ),
    "guia_carteira_conferencia_manual": (
        "Mesma guia/senha e carteira; procedimento a conferir"
    ),
}
CRITERIO_ASSOCIACAO_ITEM_CONFERENCIA = "guia_carteira_conferencia_manual"
CONTAS_BANCARIAS_PATH = "/app_glosas/financeiro/contas-bancarias"
LANCAMENTOS_EXTRATO_PATH = "/app_glosas/financeiro/lancamentos-extrato"
CONTAS_PAGAR_PATH = "/app_glosas/financeiro/contas-a-pagar"
REQUISICOES_NOTA_PATH = "/app_glosas/requisicoes"
ATENDIMENTO_NOTA_CACHE_NAMESPACE = "solicitacao-nota:atendimento"
WORKFLOW_SOLICITACOES_PATH = (
    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/workflow"
)
EMISSOES_NFSE_PATH = f"{REQUISICOES_NOTA_PATH}/emissoes-nfse"
NFSE_EXTERNAS_PATH = f"{REQUISICOES_NOTA_PATH}/nfse-externas"
ACOMPANHAMENTO_PARTICULAR_PATH = (
    f"{REQUISICOES_NOTA_PATH}/acompanhamento-particular"
)


@require_GET
@require_spu_permission
def spu_recaptcha_status(request):
    try:
        status = get_spu_recaptcha_status()
    except SpuNovncUnavailable:
        status = {
            "active": False,
            "challenge_id": "",
            "dag_id": "",
            "task_id": "",
            "started_at": None,
            "expires_at": None,
        }
        available = False
    else:
        available = True

    response = JsonResponse(
        {
            **status,
            "available": available,
            "configured": bool(settings.SPU_NOVNC_PASSWORD),
            "poll_seconds": settings.SPU_RECAPTCHA_POLL_SECONDS,
        }
    )
    response["Cache-Control"] = "no-store, private"
    return response


@xframe_options_sameorigin
@require_GET
@require_spu_permission
def spu_recaptcha_viewer(request):
    try:
        status = get_spu_recaptcha_status()
    except SpuNovncUnavailable as exc:
        return HttpResponse(str(exc), status=503, content_type="text/plain")
    if not status["active"]:
        return HttpResponse(
            "Não há reCAPTCHA do SPU aguardando resolução.",
            status=409,
            content_type="text/plain",
        )
    if not settings.SPU_NOVNC_PASSWORD:
        return HttpResponse(
            "SPU_NOVNC_PASSWORD não foi configurada no Receita Certa.",
            status=503,
            content_type="text/plain",
        )

    novnc_path = reverse(
        "spu_novnc_asset",
        kwargs={"asset_path": "vnc.html"},
    )
    query = urlencode(
        {
            "autoconnect": "true",
            "resize": "scale",
            "reconnect": "true",
            "path": "automacao/spu/vnc/websockify",
        }
    )
    password_fragment = urlencode(
        {"password": settings.SPU_NOVNC_PASSWORD}
    )
    return redirect(f"{novnc_path}?{query}#{password_fragment}")


@xframe_options_sameorigin
@require_GET
@require_spu_permission
def spu_novnc_asset(request, asset_path):
    parts = asset_path.split("/")
    if not asset_path or any(part in {"", ".", ".."} for part in parts):
        return HttpResponse(status=404)
    if asset_path == "websockify":
        return HttpResponse(status=426)

    try:
        upstream = requests.get(
            f"{settings.SPU_NOVNC_INTERNAL_URL}/{asset_path}",
            params=list(request.GET.lists()),
            timeout=settings.SPU_NOVNC_TIMEOUT,
        )
    except requests.RequestException:
        return HttpResponse(
            "O desktop do SPU não está disponível.",
            status=502,
            content_type="text/plain",
        )

    response = HttpResponse(
        upstream.content,
        status=upstream.status_code,
        content_type=upstream.headers.get(
            "Content-Type",
            "application/octet-stream",
        ),
    )
    for header in ("Cache-Control", "ETag", "Last-Modified"):
        if value := upstream.headers.get(header):
            response[header] = value
    upstream.close()
    return response
ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY = (
    "acompanhamento_particular_calendario"
)
EMPRESAS_EMISSORAS_PATH = f"{REQUISICOES_NOTA_PATH}/empresas-emissoras"
LOCAIS_SOLICITACAO_NOTA = {
    "Clinica 1": "Clínica 1",
    "Clinica 2": "Clínica 2",
    "Emergencia": "Emergência",
}
STATUS_SOLICITACAO_NOTA = {
    "PENDENTE_VALIDACAO": ("Pendente de validação", "pendente"),
    "VALIDADA": ("Validada", "validada"),
    "RECUSADA": ("Recusada", "recusada"),
    "EMISSAO_SOLICITADA": ("Emissão solicitada", "emissao"),
    "EMITIDA": ("NFS-e emitida", "emitida"),
    "ERRO_EMISSAO": ("Erro na emissão", "erro"),
}
STATUS_EMISSAO_NFSE = {
    "PENDENTE": "Aguardando processamento",
    "PROCESSANDO": "Em processamento",
    "EMITIDA": "NFS-e emitida",
    "ERRO": "Erro na emissão",
}
STATUS_ACOMPANHAMENTO_PARTICULAR = {
    "SEM_SOLICITACAO": ("Sem solicitação", "sem-solicitacao"),
    "PENDENTE_VALIDACAO": ("Aguardando validação", "pendente"),
    "RECUSADA": ("Solicitação recusada", "recusada"),
    "VALIDADA": ("Validada para emissão", "validada"),
    "PENDENTE_EMISSAO": ("Recebido sem NFS-e", "erro"),
    "PROCESSANDO": ("Em processamento", "processando"),
    "EMITIDA": ("NFS-e emitida", "emitida"),
    "EMITIDA_DIRETAMENTE_ISS": ("NFS-e localizada no ISS", "emitida"),
    "EMITIDA_AMBIENTE_NACIONAL": (
        "NFS-e no Ambiente Nacional",
        "emitida",
    ),
    "ERRO_EMISSAO": ("Erro na emissão", "erro"),
    "INATIVA": ("Solicitação inativa", "inativa"),
    "AGUARDANDO_RECEBIMENTO": (
        "Aguardando recebimento no MV",
        "sem-solicitacao",
    ),
}
# Sem o fluxo de solicitação, a tela acompanha só estas situações.
STATUS_FILTRO_ACOMPANHAMENTO_PARTICULAR = (
    "PENDENTE_EMISSAO",
    "AGUARDANDO_RECEBIMENTO",
    "EMITIDA_AMBIENTE_NACIONAL",
    "EMITIDA_DIRETAMENTE_ISS",
    "EMITIDA",
)
STATUS_NFSE_LOCALIZADA_ACOMPANHAMENTO = (
    "EMITIDA",
    "EMITIDA_DIRETAMENTE_ISS",
    "EMITIDA_AMBIENTE_NACIONAL",
)
CONVENIOS_ACOMPANHAMENTO_PARTICULAR = {
    "PARTICULAR": "Particular",
    "PRONTOREDE": "Prontorede",
    "PRONTO_CHECKUP": "Pronto Check Up",
}
ORIGENS_RECEBIMENTO_MV = {
    "TESOURARIA": "Tesouraria (contas a receber)",
    "ADIANTAMENTO": "Contrato de adiantamento",
}


def format_cnpj(value):
    digits = "".join(
        character
        for character in str(value or "")
        if character.isdigit()
    )
    if len(digits) != 14:
        return str(value or "")
    return (
        f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/"
        f"{digits[8:12]}-{digits[12:]}"
    )


def _carregar_empresas_emissoras(request, incluir_inativas=False):
    try:
        payload = api_get(
            EMPRESAS_EMISSORAS_PATH,
            {"incluir_inativas": "true"} if incluir_inativas else None,
        )
        empresas = payload.get("empresas") or []
    except ApiError as exc:
        empresas = []
        messages.error(
            request,
            f"Empresas emissoras: {extract_api_error_message(exc)}",
        )
    return _preparar_empresas_emissoras(empresas)


def _preparar_empresas_emissoras(empresas):
    for empresa in empresas:
        empresa["cnpj_formatado"] = format_cnpj(empresa.get("cnpj"))
        empresa["data_atualizacao_formatada"] = format_api_datetime(
            empresa.get("data_atualizacao")
        )
    return empresas


def get_cached_atendimento_nota(codigo_atendimento):
    path = (
        f"{REQUISICOES_NOTA_PATH}/atendimentos/{codigo_atendimento}"
    )
    cache_key = build_api_cache_key(
        ATENDIMENTO_NOTA_CACHE_NAMESPACE,
        path,
    )
    payload = cache.get(cache_key)
    if payload is None:
        payload = api_get(path)
        cache.set(
            cache_key,
            payload,
            getattr(settings, "SOLICITACAO_NOTA_CACHE_SECONDS", 300),
        )
    payload = deepcopy(payload)
    historico = api_get(f"{path}/solicitacoes")
    payload["solicitacoes_existentes"] = (
        historico.get("solicitacoes") or []
    )
    return payload


def _preparar_historico_solicitacoes(solicitacoes):
    for solicitacao in solicitacoes:
        solicitacao["data_criacao_formatada"] = format_api_datetime(
            solicitacao.get("data_criacao")
        )
        solicitacao["valor_nota_formatado"] = format_brl_input(
            solicitacao.get("valor_nota")
        )
        solicitacao["local_label"] = LOCAIS_SOLICITACAO_NOTA.get(
            solicitacao.get("local"),
            solicitacao.get("local") or "Não informado",
        )
        if solicitacao.get("ativo") is False:
            status_label, status_classe = "Inativa", "inativo"
        else:
            status_label, status_classe = STATUS_SOLICITACAO_NOTA.get(
                solicitacao.get("status"),
                ("Status não informado", "pendente"),
            )
        solicitacao["status_label"] = status_label
        solicitacao["status_classe"] = status_classe
        solicitacao["status_emissao_label"] = STATUS_EMISSAO_NFSE.get(
            solicitacao.get("status_emissao"),
            "",
        )
    return solicitacoes


def _somar_procedimentos_atendimento(procedimentos):
    total = Decimal("0")
    for procedimento in procedimentos:
        try:
            total += Decimal(str(procedimento.get("valor_total") or "0"))
        except (InvalidOperation, TypeError, ValueError):
            continue
    return total


def _procedimento_elegivel_nfse(procedimento):
    if procedimento.get("convenio_elegivel_nfse") is True:
        return True
    convenio = str(procedimento.get("convenio") or "").strip().upper()
    return convenio in {
        "PARTICULAR",
        "PRONTOREDE",
        "PRONTOCARDIO REDE",
        "PRONTO_CHECKUP",
        "PRONTO CHECK UP",
    }


def _preparar_procedimentos_atendimento(procedimentos):
    for procedimento in procedimentos:
        procedimento["convenio_elegivel_nfse"] = (
            _procedimento_elegivel_nfse(procedimento)
        )
    return procedimentos


def _procedimentos_elegiveis_nfse(procedimentos):
    return [
        procedimento
        for procedimento in procedimentos
        if _procedimento_elegivel_nfse(procedimento)
    ]


def _somar_procedimentos_elegiveis_nfse(procedimentos):
    return _somar_procedimentos_atendimento(
        _procedimentos_elegiveis_nfse(procedimentos)
    )


def _descricao_procedimentos_atendimento(procedimentos):
    linhas = []
    for procedimento in procedimentos:
        codigo = str(procedimento.get("codigo") or "").strip()
        descricao = str(procedimento.get("descricao") or "").strip()
        if descricao or codigo:
            linhas.append(descricao or codigo)
    return "\n".join(linhas)


def _safe_login_redirect(request):
    next_url = request.POST.get("next") or request.GET.get("next") or "/"
    if url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return "/"


LOGIN_REDIRECT_DROP_PARAMS = {"acesso_negado", "export", "download"}


def _successful_login_redirect(user, next_url):
    split_url = urlsplit(next_url)
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(
                split_url.query,
                keep_blank_values=True,
            )
            # Após o login, um link de download (ex.: "Exportar Excel" com a
            # sessão expirada) volta para a tela, senão o navegador só baixa
            # o arquivo e a tela de login fica parada.
            if key not in LOGIN_REDIRECT_DROP_PARAMS
        ]
    )
    next_url = urlunsplit(split_url._replace(query=query))
    path = split_url.path
    if path in {"/", "/login", "/login/"}:
        return first_allowed_url(user)

    try:
        route_name = resolve(path).url_name
    except Resolver404:
        return next_url

    if route_name == "user_access_management" and not is_ti(user):
        return first_allowed_url(user)
    screen_key = ROUTE_PERMISSIONS.get(route_name)
    if screen_key and not can_access_screen(user, screen_key):
        return first_allowed_url(user)
    return next_url


@require_http_methods(["GET", "POST"])
def login_view(request):
    next_url = _safe_login_redirect(request)
    if request.method == "GET" and request.session.get("api_access_token"):
        return redirect(next_url)

    email = ""
    error = ""
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        password = request.POST.get("password") or ""
        if not email or not password:
            error = "Informe seu login (e-mail, CPF ou login MV) e sua senha."
        else:
            try:
                auth_payload = api_authenticate(email, password)
                access_token = auth_payload.get("access_token")
                if not access_token:
                    raise ApiError("Token de acesso não retornado pela API.")
                user = api_get("/usuarios/me", token=access_token)
                request.session.cycle_key()
                request.session["api_access_token"] = access_token
                request.session["api_user"] = user
                if request.POST.get("remember") == "1":
                    request.session.set_expiry(settings.SESSION_COOKIE_AGE)
                else:
                    request.session.set_expiry(0)
                return redirect(
                    _successful_login_redirect(user, next_url)
                )
            except ApiError as exc:
                if exc.status_code == 401:
                    error = "Login ou senha incorretos."
                elif exc.status_code == 403 and "TROCA_SENHA_OBRIGATORIA" in str(exc):
                    # Senha temporária (definida pelo administrador): o usuário
                    # precisa criar a própria senha antes de entrar.
                    request.session[PRIMEIRO_ACESSO_SESSION_KEY] = {"usuario": email, "next": next_url}
                    return redirect("primeiro_acesso")
                else:
                    error = "Não foi possível acessar o sistema agora. Tente novamente."

    return render(
        request,
        "login.html",
        {"email": email, "error": error, "next": next_url,
         "sessao_expirada": request.method == "GET" and request.GET.get("sessao") == "expirada"},
    )


PRIMEIRO_ACESSO_SESSION_KEY = "primeiro_acesso"


@require_http_methods(["GET", "POST"])
def primeiro_acesso(request):
    """Troca obrigatória da senha temporária definida pelo administrador."""
    pendente = request.session.get(PRIMEIRO_ACESSO_SESSION_KEY) or {}
    usuario = (request.POST.get("usuario") or pendente.get("usuario") or "").strip().lower()
    error = ""
    if request.method == "POST":
        atual = request.POST.get("senha_atual") or ""
        nova = request.POST.get("nova_senha") or ""
        confirmacao = request.POST.get("confirmacao") or ""
        if not usuario or not atual or not nova:
            error = "Preencha o usuário, a senha atual e a nova senha."
        elif len(nova) < 8:
            error = "A nova senha deve ter pelo menos 8 caracteres."
        elif nova != confirmacao:
            error = "A confirmação não confere com a nova senha."
        elif nova == atual:
            error = "A nova senha deve ser diferente da senha atual."
        else:
            try:
                api_post(
                    "/autenticacao/primeiro-acesso",
                    {"usuario": usuario, "senha_temporaria": atual, "nova_senha": nova},
                )
            except ApiError as exc:
                if exc.status_code == 401:
                    error = "Usuário ou senha atual incorretos."
                else:
                    error = extract_api_error_message(exc)
            else:
                request.session.pop(PRIMEIRO_ACESSO_SESSION_KEY, None)
                next_url = pendente.get("next")
                destino = reverse("login")
                login_url = f"{destino}?{urlencode({'next': next_url})}" if next_url else destino
                return render(request, "primeiro_acesso.html", {"success": True, "login_url": login_url})
    response = render(request, "primeiro_acesso.html", {"usuario": usuario, "error": error})
    response["Cache-Control"] = "private, no-store"
    return response


@require_http_methods(["GET", "POST"])
def forgot_password(request):
    sent = False
    email = ""
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        if email:
            try:
                api_post("/autenticacao/esqueci-senha", {"email": email})
                sent = True
            except ApiError:
                sent = True
    return render(
        request,
        "forgot_password.html",
        {"email": email, "sent": sent},
    )


@require_http_methods(["GET", "POST"])
def reset_password(request):
    token = request.POST.get("token") or request.GET.get("token") or ""
    success = False
    error = ""
    if request.method == "POST":
        password = request.POST.get("password") or ""
        confirmation = request.POST.get("password_confirmation") or ""
        if len(password) < 8:
            error = "A senha deve ter pelo menos 8 caracteres."
        elif password != confirmation:
            error = "As senhas não coincidem."
        else:
            try:
                api_post(
                    "/autenticacao/redefinir-senha",
                    {"token": token, "nova_senha": password},
                )
                success = True
            except ApiError:
                error = "Este link é inválido ou expirou. Solicite um novo."
    return render(
        request,
        "reset_password.html",
        {"token": token, "success": success, "error": error},
    )


@require_http_methods(["GET", "POST"])
def user_access_management(request):
    current_user = request.session.get("api_user") or {}
    if current_user.get("perfil") != "ti":
        messages.error(request, "Acesso restrito à equipe de TI.")
        return redirect("dashboard")

    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "create":
                telas_permitidas = request.POST.getlist(
                    "telas_permitidas"
                )
                api_post(
                    "/usuarios/",
                    {
                        "nome": (request.POST.get("nome") or "").strip(),
                        "email": (request.POST.get("email") or "").strip().lower(),
                        "senha": request.POST.get("senha") or "",
                        "perfil": request.POST.get("perfil") or "usuario",
                        "telas_permitidas": telas_permitidas,
                    },
                )
                messages.success(request, "Acesso criado com sucesso.")
            elif action == "status":
                user_id = int(request.POST.get("user_id") or 0)
                api_patch(
                    f"/usuarios/{user_id}/status",
                    {"ativo": request.POST.get("ativo") == "true"},
                )
                messages.success(request, "Status do acesso atualizado.")
            elif action == "password":
                user_id = int(request.POST.get("user_id") or 0)
                api_patch(
                    f"/usuarios/{user_id}/senha",
                    {"senha": request.POST.get("senha_temporaria") or ""},
                )
                messages.success(request, "Senha temporária atualizada.")
            elif action == "permissions":
                user_id = int(request.POST.get("user_id") or 0)
                api_patch(
                    f"/usuarios/{user_id}/permissoes",
                    {
                        "telas_permitidas": request.POST.getlist(
                            "telas_permitidas"
                        )
                    },
                )
                messages.success(
                    request,
                    "Telas visíveis atualizadas com sucesso.",
                )
            return redirect("user_access_management")
        except (ApiError, ValueError):
            messages.error(
                request,
                "Não foi possível concluir a operação. Verifique os dados.",
            )

    try:
        users = api_get("/usuarios/", {"limit": 200}).get("usuarios", [])
    except ApiError:
        users = []
        messages.error(request, "Não foi possível carregar os acessos.")
    for user in users:
        user["permission_groups"] = build_screen_groups(
            user.get("telas_permitidas"),
            full_access=user.get("perfil") == "ti",
        )
    return render(
        request,
        "user_access_management.html",
        {
            "users": users,
            "screen_groups": build_screen_groups(SCREEN_KEYS),
        },
    )


def access_denied(request):
    return render(request, "access_denied.html", status=403)


@require_POST
def logout_view(request):
    request.session.flush()
    return redirect("login")


@require_http_methods(["GET", "POST"])
def solicitacao_nota(request):
    retorno = (
        request.POST.get("retorno")
        if request.method == "POST"
        else request.GET.get("retorno")
    )
    retorno = str(retorno or "").strip()
    if retorno and not url_has_allowed_host_and_scheme(
        retorno,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        retorno = ""
    codigo_atendimento = (
        request.POST.get("codigo_atendimento")
        if request.method == "POST"
        else request.GET.get("codigo_atendimento")
    )
    codigo_atendimento = str(codigo_atendimento or "").strip()
    local = (request.POST.get("local") or "").strip()
    procedimento = (request.POST.get("procedimento") or "").strip()
    valor_nota = (request.POST.get("valor_nota") or "").strip()
    valor_nota_numerico = as_float_or_none(valor_nota)
    atendimento = None

    if request.method == "POST":
        try:
            codigo = int(codigo_atendimento)
        except ValueError:
            codigo = 0

        if codigo <= 0:
            messages.error(request, "Informe um código de atendimento válido.")
        elif local not in LOCAIS_SOLICITACAO_NOTA:
            messages.error(request, "Selecione o local da emissão.")
        elif not procedimento:
            messages.error(request, "Informe o procedimento.")
        elif valor_nota_numerico is None or valor_nota_numerico <= 0:
            messages.error(request, "Informe um valor da nota maior que zero.")
        else:
            try:
                api_post(
                    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota",
                    {
                        "codigo_atendimento": codigo,
                        "local": local,
                        "procedimento": procedimento,
                        "valor_nota": f"{valor_nota_numerico:.2f}",
                    },
                )
                messages.success(
                    request,
                    "Solicitação de nota cadastrada com sucesso.",
                )
                atendimento_path = (
                    f"{REQUISICOES_NOTA_PATH}/atendimentos/{codigo}"
                )
                cache.delete(
                    build_api_cache_key(
                        ATENDIMENTO_NOTA_CACHE_NAMESPACE,
                        atendimento_path,
                    )
                )
                request.session.pop(
                    ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY,
                    None,
                )
                return redirect(retorno or "solicitacao_nota")
            except ApiError as exc:
                messages.error(
                    request,
                    f"Cadastro da solicitação: {extract_api_error_message(exc)}",
                )

    if codigo_atendimento:
        try:
            codigo = int(codigo_atendimento)
            if codigo > 0:
                atendimento = get_cached_atendimento_nota(codigo)
        except ValueError:
            atendimento = None
        except ApiError as exc:
            if request.method == "GET":
                messages.error(
                    request,
                    f"Consulta do atendimento: {extract_api_error_message(exc)}",
                )

    if atendimento:
        procedimentos_atendimento = _preparar_procedimentos_atendimento(
            atendimento.get("procedimentos_atendimento") or []
        )
        total_procedimentos = atendimento.get(
            "valor_total_procedimentos"
        )
        if total_procedimentos is None:
            total_procedimentos = _somar_procedimentos_atendimento(
                procedimentos_atendimento
            )
            atendimento["valor_total_procedimentos"] = str(
                total_procedimentos
            )
        procedimentos_elegiveis = _procedimentos_elegiveis_nfse(
            procedimentos_atendimento
        )
        total_procedimentos_elegiveis = atendimento.get(
            "valor_total_procedimentos_elegiveis_nfse"
        )
        if total_procedimentos_elegiveis is None:
            total_procedimentos_elegiveis = (
                _somar_procedimentos_elegiveis_nfse(
                    procedimentos_atendimento
                )
            )
            atendimento[
                "valor_total_procedimentos_elegiveis_nfse"
            ] = str(total_procedimentos_elegiveis)
        if not procedimento:
            procedimento = _descricao_procedimentos_atendimento(
                procedimentos_elegiveis
            )
        if not valor_nota:
            valor_nota = format_brl_input(total_procedimentos_elegiveis)
        _preparar_historico_solicitacoes(
            atendimento.get("solicitacoes_existentes") or []
        )

    return render(
        request,
        "solicitacao_nota.html",
        {
            "atendimento": atendimento,
            "codigo_atendimento": codigo_atendimento,
            "local": local,
            "procedimento": procedimento,
            "valor_nota": valor_nota,
            "locais": LOCAIS_SOLICITACAO_NOTA.items(),
            "retorno": retorno,
        },
    )


@require_http_methods(["GET", "POST"])
def solicitacoes_nota(request):
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        solicitacao_id = as_int_or_zero(
            request.POST.get("solicitacao_id")
        )
        try:
            if solicitacao_id <= 0:
                raise ValueError
            if action == "editar":
                local = (request.POST.get("local") or "").strip()
                procedimento = (
                    request.POST.get("procedimento") or ""
                ).strip()
                valor_nota = as_float_or_none(
                    request.POST.get("valor_nota")
                )
                if local not in LOCAIS_SOLICITACAO_NOTA:
                    raise ValueError("Selecione o local da emissão.")
                if not procedimento:
                    raise ValueError("Informe o procedimento.")
                if valor_nota is None or valor_nota <= 0:
                    raise ValueError(
                        "Informe um valor da nota maior que zero."
                    )
                api_patch(
                    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                    f"{solicitacao_id}",
                    {
                        "local": local,
                        "procedimento": procedimento,
                        "valor_nota": f"{valor_nota:.2f}",
                    },
                )
                messages.success(
                    request,
                    "Solicitação atualizada e reenviada para validação.",
                )
            elif action == "inativar":
                api_delete(
                    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                    f"{solicitacao_id}"
                )
                messages.success(
                    request,
                    "Solicitação inativada com sucesso.",
                )
            else:
                raise ValueError("Ação inválida.")
        except ValueError as exc:
            messages.error(request, str(exc) or "Solicitação inválida.")
        except ApiError as exc:
            messages.error(
                request,
                f"Alteração da solicitação: "
                f"{extract_api_error_message(exc)}",
            )
        query_string = request.GET.urlencode()
        redirect_url = request.path
        if query_string:
            redirect_url = f"{redirect_url}?{query_string}"
        return redirect(redirect_url)

    page = as_positive_int(request.GET.get("page"), 1)
    limit = 10
    offset = (page - 1) * limit
    filtros = {
        "codigo_atendimento": (
            request.GET.get("codigo_atendimento") or ""
        ).strip(),
        "nome_paciente": (
            request.GET.get("nome_paciente") or ""
        ).strip(),
        "convenio": (request.GET.get("convenio") or "").strip(),
        "local": (request.GET.get("local") or "").strip(),
        "status": (request.GET.get("status") or "").strip(),
    }
    if filtros["local"] not in LOCAIS_SOLICITACAO_NOTA:
        filtros["local"] = ""
    if filtros["status"] not in STATUS_SOLICITACAO_NOTA:
        filtros["status"] = ""
    solicitacoes = []
    total_solicitacoes = 0
    resumo_api = []
    api_params = {
        key: value for key, value in filtros.items() if value
    }
    api_params.update({"limit": limit, "offset": offset})

    try:
        response = api_get(
            f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota",
            api_params,
        )
        solicitacoes = response.get("solicitacoes") or []
        resumo_api = response.get("resumo_status") or []
        total_solicitacoes = as_int_or_zero(response.get("total"))
        limit = as_positive_int(response.get("limit"), limit)
        offset = as_int_or_zero(response.get("offset"))
    except ApiError as exc:
        messages.error(
            request,
            f"Consulta das solicitações: {extract_api_error_message(exc)}",
        )

    for solicitacao in solicitacoes:
        solicitacao["data_criacao_formatada"] = format_api_datetime(
            solicitacao.get("data_criacao")
        )
        solicitacao["valor_nota_formatado"] = format_brl_input(
            solicitacao.get("valor_nota")
        )
        solicitacao["local_label"] = LOCAIS_SOLICITACAO_NOTA.get(
            solicitacao.get("local"),
            solicitacao.get("local") or "Não informado",
        )
        status_label, status_classe = STATUS_SOLICITACAO_NOTA.get(
            solicitacao.get("status"),
            ("Status não informado", "pendente"),
        )
        solicitacao["status_label"] = status_label
        solicitacao["status_classe"] = status_classe
        solicitacao["pode_alterar"] = solicitacao.get("status") in {
            "PENDENTE_VALIDACAO",
            "RECUSADA",
        }

    resumo_por_status = {
        str(item.get("status") or ""): item
        for item in resumo_api
    }
    resumo_status = []
    for status, (label, status_classe) in STATUS_SOLICITACAO_NOTA.items():
        item = resumo_por_status.get(status) or {}
        resumo_status.append(
            {
                "status": status,
                "label": label,
                "status_classe": status_classe,
                "quantidade": as_int_or_zero(item.get("quantidade")),
                "valor_total_formatado": (
                    format_brl_input(item.get("valor_total")) or "R$ 0,00"
                ),
            }
        )

    base_query = {
        key: value for key, value in filtros.items() if value
    }
    total_pages = max(ceil(total_solicitacoes / limit), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?"
            f"{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if solicitacoes and total_solicitacoes else 0,
        "end": min(offset + len(solicitacoes), total_solicitacoes),
        "total": total_solicitacoes,
        "query": base_query,
    }
    return render(
        request,
        "solicitacoes_nota.html",
        {
            "solicitacoes": solicitacoes,
            "pagination": pagination,
            "filtros": filtros,
            "convenios": get_convenio_dropdown_options(
                filtros["convenio"]
            ),
            "locais": LOCAIS_SOLICITACAO_NOTA.items(),
            "status_options": [
                (status, label)
                for status, (label, _status_classe)
                in STATUS_SOLICITACAO_NOTA.items()
            ],
            "resumo_status": resumo_status,
        },
    )


def _carregar_fila_solicitacoes(
    request,
    status,
    filtros=None,
    incluir_inativas=False,
):
    filtros = filtros or {}
    page = as_positive_int(request.GET.get("page"), 1)
    limit = 10
    offset = (page - 1) * limit
    api_params = {
        "status": status,
        "limit": limit,
        "offset": offset,
        **{
            key: value
            for key, value in filtros.items()
            if value
        },
    }
    if incluir_inativas:
        api_params["incluir_inativas"] = "true"
    solicitacoes = []
    total = 0
    try:
        response = api_get(WORKFLOW_SOLICITACOES_PATH, api_params)
        solicitacoes = response.get("solicitacoes") or []
        total = as_int_or_zero(response.get("total"))
        limit = as_positive_int(response.get("limit"), limit)
        offset = as_int_or_zero(response.get("offset"))
    except ApiError as exc:
        messages.error(
            request,
            f"Consulta do workflow: {extract_api_error_message(exc)}",
        )

    for solicitacao in solicitacoes:
        solicitacao["ativo"] = solicitacao.get("ativo") is not False
        solicitacao["data_criacao_formatada"] = format_api_datetime(
            solicitacao.get("data_criacao")
        )
        solicitacao["valor_nota_formatado"] = format_brl_input(
            solicitacao.get("valor_nota")
        )
        solicitacao["validado_em_formatada"] = format_api_datetime(
            solicitacao.get("validado_em")
        )
        solicitacao["inativado_em_formatada"] = format_api_datetime(
            solicitacao.get("inativado_em")
        )
        for procedimento in (
            solicitacao.get("procedimentos_atendimento") or []
        ):
            procedimento["realizado_em_formatado"] = (
                format_api_datetime(procedimento.get("realizado_em"))
            )
            procedimento["convenio_elegivel_nfse"] = (
                _procedimento_elegivel_nfse(procedimento)
            )
        procedimentos_atendimento = (
            solicitacao.get("procedimentos_atendimento") or []
        )
        total_procedimentos = solicitacao.get(
            "valor_total_procedimentos"
        )
        if total_procedimentos is None:
            total_procedimentos = _somar_procedimentos_atendimento(
                procedimentos_atendimento
            )
        solicitacao["valor_total_procedimentos_formatado"] = (
            format_brl_input(total_procedimentos) or "R$ 0,00"
        )
        _preparar_historico_solicitacoes(
            solicitacao.get("solicitacoes_anteriores") or []
        )
        solicitacao["local_label"] = LOCAIS_SOLICITACAO_NOTA.get(
            solicitacao.get("local"),
            solicitacao.get("local") or "Não informado",
        )
        status_label, _status_classe = STATUS_SOLICITACAO_NOTA.get(
            solicitacao.get("status"),
            ("Status não informado", "pendente"),
        )
        solicitacao["status_label"] = status_label
        solicitacao["situacao_recusa_label"] = (
            "Recusa" if solicitacao.get("ativo", True) else "Inativo"
        )
        solicitacao["situacao_recusa_classe"] = (
            "recusa" if solicitacao.get("ativo", True) else "inativo"
        )

    base_query = {
        key: value for key, value in filtros.items() if value
    }
    total_pages = max(ceil(total / limit), 1)
    if page > total_pages:
        return {
            "redirect_url": (
                f"{request.path}?"
                f"{urlencode({**base_query, 'page': total_pages})}"
            )
        }
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if solicitacoes and total else 0,
        "end": min(offset + len(solicitacoes), total),
        "total": total,
        "query": base_query,
    }
    return {
        "solicitacoes": solicitacoes,
        "pagination": pagination,
        "filtros": filtros,
        "locais": LOCAIS_SOLICITACAO_NOTA.items(),
        "tipos_atendimento": TIPOS_ATENDIMENTO,
    }


def _carregar_emissoes_nfse(request, filtros=None):
    filtros = filtros or {}
    page = as_positive_int(request.GET.get("page"), 1)
    limit = 10
    offset = (page - 1) * limit
    api_params = {
        "limit": limit,
        "offset": offset,
        **{
            key: value
            for key, value in filtros.items()
            if value
        },
    }
    solicitacoes = []
    total = 0
    try:
        response = api_get(EMISSOES_NFSE_PATH, api_params)
        solicitacoes = response.get("solicitacoes") or []
        total = as_int_or_zero(response.get("total"))
        limit = as_positive_int(response.get("limit"), limit)
        offset = as_int_or_zero(response.get("offset"))
    except ApiError as exc:
        messages.error(
            request,
            f"Consulta das emissões: {extract_api_error_message(exc)}",
        )

    for solicitacao in solicitacoes:
        solicitacao["data_criacao_formatada"] = format_api_datetime(
            solicitacao.get("data_criacao")
        )
        solicitacao["valor_nota_formatado"] = format_brl_input(
            solicitacao.get("valor_nota")
        )
        solicitacao["validado_em_formatada"] = format_api_datetime(
            solicitacao.get("validado_em")
        )
        solicitacao["emissao_criada_em_formatada"] = format_api_datetime(
            solicitacao.get("emissao_criada_em")
        )
        solicitacao["emissao_atualizada_em_formatada"] = (
            format_api_datetime(
                solicitacao.get("emissao_atualizada_em")
            )
        )
        solicitacao["local_label"] = LOCAIS_SOLICITACAO_NOTA.get(
            solicitacao.get("local"),
            solicitacao.get("local") or "Não informado",
        )
        status = str(solicitacao.get("status") or "").strip()
        status_label, status_classe = STATUS_SOLICITACAO_NOTA.get(
            status,
            ("Status não informado", "pendente"),
        )
        solicitacao["status_label"] = status_label
        solicitacao["status_classe"] = status_classe
        solicitacao["pode_emitir"] = status in {
            "VALIDADA",
            "ERRO_EMISSAO",
        }
        status_emissao = str(
            solicitacao.get("status_emissao") or ""
        ).strip()
        solicitacao["status_emissao_label"] = (
            STATUS_EMISSAO_NFSE.get(
                status_emissao,
                status_emissao or "Não iniciada",
            )
        )
        solicitacao["cnpj_emissor_formatado"] = format_cnpj(
            solicitacao.get("cnpj_emissor")
        )
        solicitacao["emissao_processando"] = (
            status == "EMISSAO_SOLICITADA"
            or status_emissao in {"PENDENTE", "PROCESSANDO"}
        )

    base_query = {
        key: value for key, value in filtros.items() if value
    }
    total_pages = max(ceil(total / limit), 1)
    if page > total_pages:
        return {
            "redirect_url": (
                f"{request.path}?"
                f"{urlencode({**base_query, 'page': total_pages})}"
            )
        }
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if solicitacoes and total else 0,
        "end": min(offset + len(solicitacoes), total),
        "total": total,
        "query": base_query,
    }
    return {
        "solicitacoes": solicitacoes,
        "pagination": pagination,
        "filtros": filtros,
        "locais": LOCAIS_SOLICITACAO_NOTA.items(),
        "tipos_atendimento": TIPOS_ATENDIMENTO,
        "ha_emissoes_processando": any(
            solicitacao["emissao_processando"]
            for solicitacao in solicitacoes
        ),
    }


@require_http_methods(["GET", "POST"])
def workflow_solicitacoes(request):
    if request.method == "POST":
        solicitacao_id = as_int_or_zero(
            request.POST.get("solicitacao_id")
        )
        decisao = (request.POST.get("decisao") or "").strip()
        motivo_recusa = (
            request.POST.get("motivo_recusa") or ""
        ).strip()
        empresa_emissora_id = as_int_or_zero(
            request.POST.get("empresa_emissora_id")
        )
        try:
            if solicitacao_id <= 0:
                raise ValueError
            if decisao == "VALIDADA":
                if empresa_emissora_id <= 0:
                    raise ValueError("Selecione o CNPJ emissor.")
                api_put(
                    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                    f"{solicitacao_id}/empresa-emissora",
                    {"empresa_emissora_id": empresa_emissora_id},
                )
            api_post(
                f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                f"{solicitacao_id}/validacao",
                {
                    "decisao": decisao,
                    "motivo_recusa": motivo_recusa or None,
                },
            )
            if decisao == "VALIDADA":
                messages.success(
                    request,
                    "Solicitação validada e encaminhada para emissão.",
                )
            else:
                messages.success(
                    request,
                    "Solicitação recusada e encaminhada para recusas.",
                )
            return redirect("workflow_solicitacoes")
        except ValueError as exc:
            messages.error(
                request,
                str(exc) or "Solicitação inválida.",
            )
        except ApiError as exc:
            messages.error(
                request,
                f"Validação da solicitação: "
                f"{extract_api_error_message(exc)}",
            )

    filtros = {
        "codigo_atendimento": (
            request.GET.get("codigo_atendimento") or ""
        ).strip(),
        "nome_paciente": (
            request.GET.get("nome_paciente") or ""
        ).strip(),
        "cpf": (request.GET.get("cpf") or "").strip(),
        "convenio": (request.GET.get("convenio") or "").strip(),
        "tipo_atendimento": (
            request.GET.get("tipo_atendimento") or ""
        ).strip(),
        "local": (request.GET.get("local") or "").strip(),
        "data_inicio": (
            request.GET.get("data_inicio") or ""
        ).strip(),
        "data_fim": (request.GET.get("data_fim") or "").strip(),
    }
    if filtros["tipo_atendimento"] not in TIPOS_ATENDIMENTO:
        filtros["tipo_atendimento"] = ""
    if filtros["local"] not in LOCAIS_SOLICITACAO_NOTA:
        filtros["local"] = ""

    context = _carregar_fila_solicitacoes(
        request,
        "PENDENTE_VALIDACAO",
        filtros,
    )
    if redirect_url := context.get("redirect_url"):
        return redirect(redirect_url)
    context["convenios"] = get_convenio_dropdown_options(
        filtros["convenio"]
    )
    context["empresas_emissoras"] = _carregar_empresas_emissoras(
        request
    )
    return render(request, "workflow_solicitacoes.html", context)


@require_http_methods(["GET"])
def solicitacoes_recusas(request):
    context = _carregar_fila_solicitacoes(
        request,
        "RECUSADA",
        incluir_inativas=True,
    )
    if redirect_url := context.get("redirect_url"):
        return redirect(redirect_url)
    return render(request, "solicitacoes_recusas.html", context)


@require_http_methods(["GET", "POST"])
def acompanhamento_particular(request):
    if request.method == "POST":
        solicitacao_id = as_int_or_zero(
            request.POST.get("solicitacao_id")
        )
        decisao = (request.POST.get("decisao") or "").strip()
        motivo_recusa = (
            request.POST.get("motivo_recusa") or ""
        ).strip()
        empresa_emissora_id = as_int_or_zero(
            request.POST.get("empresa_emissora_id")
        )
        try:
            if solicitacao_id <= 0:
                raise ValueError
            if decisao == "VALIDADA":
                if empresa_emissora_id <= 0:
                    raise ValueError("Selecione o CNPJ emissor.")
                api_put(
                    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                    f"{solicitacao_id}/empresa-emissora",
                    {"empresa_emissora_id": empresa_emissora_id},
                )
            api_post(
                f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                f"{solicitacao_id}/validacao",
                {
                    "decisao": decisao,
                    "motivo_recusa": motivo_recusa or None,
                },
            )
            if decisao == "VALIDADA":
                messages.success(
                    request,
                    "Solicitação validada e encaminhada para emissão.",
                )
            else:
                messages.success(
                    request,
                    "Solicitação recusada e encaminhada para recusas.",
                )
            request.session.pop(
                ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY,
                None,
            )
            return redirect(request.get_full_path())
        except ValueError as exc:
            messages.error(
                request,
                str(exc) or "Solicitação inválida.",
            )
        except ApiError as exc:
            messages.error(
                request,
                "Validação da solicitação: "
                f"{extract_api_error_message(exc)}",
            )

    hoje = date.today()
    referencia_raw = (
        request.GET.get("data_referencia")
        or request.GET.get("data_fim")
        or hoje.isoformat()
    ).strip()
    try:
        data_referencia = date.fromisoformat(referencia_raw)
    except ValueError:
        data_referencia = hoje
        messages.error(
            request,
            "Informe uma data de referência válida.",
        )

    data_selecionada_raw = (
        request.GET.get("data_selecionada") or hoje.isoformat()
    ).strip()
    try:
        data_selecionada = date.fromisoformat(data_selecionada_raw)
    except ValueError:
        data_selecionada = hoje
        messages.error(request, "Informe um dia válido.")

    data_inicio = data_referencia.replace(day=1)
    data_fim = data_referencia.replace(
        day=monthrange(data_referencia.year, data_referencia.month)[1]
    )
    if not data_inicio <= data_selecionada <= data_fim:
        data_referencia = data_selecionada
        data_inicio = data_referencia.replace(day=1)
        data_fim = data_referencia.replace(
            day=monthrange(data_referencia.year, data_referencia.month)[1]
        )
    visao = "mes"

    codigo_raw = (
        request.GET.get("codigo_atendimento") or ""
    ).strip()
    codigo_atendimento = ""
    if codigo_raw:
        codigo_atendimento = as_int_or_zero(codigo_raw)
        if codigo_atendimento <= 0:
            codigo_atendimento = ""
            messages.error(
                request,
                "Informe um código de atendimento válido.",
            )

    filtros = {
        "data_inicio": data_inicio.isoformat(),
        "data_fim": data_fim.isoformat(),
        "codigo_atendimento": codigo_atendimento,
        "nome_paciente": (
            request.GET.get("nome_paciente") or ""
        ).strip(),
        "tipo_atendimento": (
            request.GET.get("tipo_atendimento") or ""
        ).strip(),
        "convenio": (request.GET.get("convenio") or "").strip().upper(),
        "status": (request.GET.get("status") or "").strip(),
    }
    if filtros["tipo_atendimento"] not in TIPOS_ATENDIMENTO:
        filtros["tipo_atendimento"] = ""
    if filtros["convenio"] not in CONVENIOS_ACOMPANHAMENTO_PARTICULAR:
        filtros["convenio"] = ""
    if filtros["status"] not in STATUS_ACOMPANHAMENTO_PARTICULAR:
        filtros["status"] = ""

    page = as_positive_int(request.GET.get("page"), 1)
    limit = 10
    offset = (page - 1) * limit
    api_params_calendario = {
        **filtros,
        "limit": 1,
        "offset": 0,
    }
    api_params_dia = {
        **filtros,
        "data_inicio": data_selecionada.isoformat(),
        "data_fim": data_selecionada.isoformat(),
        "limit": limit,
        "offset": offset,
    }
    atendimentos = []
    resumo_dia_selecionado_api = []
    resumo_diario_api = []
    total = 0
    total_dia_selecionado = 0
    valor_total_dia_selecionado = 0
    empresas_emissoras = []
    try:
        calendario_cache_key = build_api_cache_key(
            "acompanhamento-particular:calendario",
            ACOMPANHAMENTO_PARTICULAR_PATH,
            api_params_calendario,
        )
        calendario_cache = request.session.get(
            ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY
        ) or {}
        calendario_cache_valido = (
            calendario_cache.get("key") == calendario_cache_key
            and calendario_cache.get("expires_at", 0)
            > datetime.now().timestamp()
            and isinstance(calendario_cache.get("payload"), dict)
        )
        payload_calendario = (
            deepcopy(calendario_cache["payload"])
            if calendario_cache_valido
            else None
        )
        contexto_calendario = (
            None if calendario_cache_valido else copy_context()
        )
        contexto_dia = copy_context()
        contexto_empresas = copy_context()
        with ThreadPoolExecutor(
            max_workers=3,
            thread_name_prefix="acompanhamento-particular",
        ) as executor:
            consulta_calendario = (
                executor.submit(
                    contexto_calendario.run,
                    api_get,
                    ACOMPANHAMENTO_PARTICULAR_PATH,
                    api_params_calendario,
                )
                if contexto_calendario is not None
                else None
            )
            consulta_dia = executor.submit(
                contexto_dia.run,
                api_get,
                ACOMPANHAMENTO_PARTICULAR_PATH,
                api_params_dia,
            )
            consulta_empresas = executor.submit(
                contexto_empresas.run,
                api_get,
                EMPRESAS_EMISSORAS_PATH,
                None,
            )
            if consulta_calendario is not None:
                payload_calendario = consulta_calendario.result()
                request.session[
                    ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY
                ] = {
                    "key": calendario_cache_key,
                    "expires_at": (
                        datetime.now().timestamp()
                        + max(
                            getattr(
                                settings,
                                "APP_FILTER_CACHE_SECONDS",
                                45,
                            ),
                            1,
                        )
                    ),
                    "payload": payload_calendario,
                }
            payload_dia = consulta_dia.result()
            try:
                payload_empresas = consulta_empresas.result()
                empresas_emissoras = _preparar_empresas_emissoras(
                    payload_empresas.get("empresas") or []
                )
            except ApiError as exc:
                messages.error(
                    request,
                    "Empresas emissoras: "
                    f"{extract_api_error_message(exc)}",
                )
        resumo_diario_api = (
            payload_calendario.get("resumo_diario") or []
        )
        resumo_dia_selecionado_api = (
            payload_dia.get("resumo_status") or []
        )
        total_dia_selecionado = as_int_or_zero(
            payload_dia.get("total_periodo")
        )
        valor_total_dia_selecionado = (
            payload_dia.get("valor_total_periodo") or 0
        )
        atendimentos = payload_dia.get("atendimentos") or []
        total = as_int_or_zero(payload_dia.get("total"))
        limit = as_positive_int(payload_dia.get("limit"), limit)
        offset = as_int_or_zero(payload_dia.get("offset"))

        selecionar_dia_resultado = (
            request.GET.get("selecionar_dia_resultado") == "1"
        )
        if selecionar_dia_resultado and total == 0:
            datas_com_resultado = []
            for resumo_dia in resumo_diario_api:
                quantidade_dia = as_int_or_zero(
                    resumo_dia.get("total")
                )
                if filtros["status"]:
                    quantidade_dia = next(
                        (
                            as_int_or_zero(item.get("quantidade"))
                            for item in (
                                resumo_dia.get("resumo_status") or []
                            )
                            if str(item.get("status") or "")
                            == filtros["status"]
                        ),
                        0,
                    )
                if quantidade_dia <= 0:
                    continue
                try:
                    data_resultado = date.fromisoformat(
                        str(resumo_dia.get("data") or "")[:10]
                    )
                except ValueError:
                    continue
                if data_inicio <= data_resultado <= data_fim:
                    datas_com_resultado.append(data_resultado)

            if datas_com_resultado:
                data_resultado = max(datas_com_resultado)
                if data_resultado != data_selecionada:
                    filtros_redirecionamento = {
                        key: value
                        for key, value in filtros.items()
                        if key not in {"data_inicio", "data_fim"} and value
                    }
                    query_redirecionamento = urlencode({
                        **filtros_redirecionamento,
                        "data_referencia": data_referencia.isoformat(),
                        "data_selecionada": data_resultado.isoformat(),
                    })
                    return redirect(
                        f"{request.path}?{query_redirecionamento}"
                    )
    except ApiError as exc:
        messages.error(
            request,
            "Acompanhamento particular: "
            f"{extract_api_error_message(exc)}",
        )

    solicitacoes_acompanhamento = []
    for atendimento in atendimentos:
        status = str(atendimento.get("status") or "")
        status_label, status_classe = (
            STATUS_ACOMPANHAMENTO_PARTICULAR.get(
                status,
                ("Status não informado", "pendente"),
            )
        )
        atendimento["status_label"] = status_label
        atendimento["status_classe"] = status_classe
        atendimento["data_atendimento_formatada"] = format_api_date(
            atendimento.get("data_atendimento")
        )
        atendimento["solicitada_em_formatada"] = format_api_datetime(
            atendimento.get("solicitada_em")
        )
        atendimento["atualizada_em_formatada"] = format_api_datetime(
            atendimento.get("atualizada_em")
        )
        atendimento["valor_conta_formatado"] = (
            format_brl_input(atendimento.get("valor_conta"))
            or "R$ 0,00"
        )
        solicitacao_api = atendimento.get("solicitacao") or {}
        solicitacao = dict(solicitacao_api)
        solicitacao.setdefault(
            "codigo_atendimento",
            atendimento.get("codigo_atendimento"),
        )
        solicitacao.setdefault(
            "nm_paciente",
            atendimento.get("nome_paciente"),
        )
        solicitacao.setdefault("nr_cpf", atendimento.get("nr_cpf"))
        solicitacao.setdefault(
            "tipo_atendimento",
            atendimento.get("tipo_atendimento"),
        )
        solicitacao.setdefault(
            "convenio",
            atendimento.get("convenio"),
        )
        solicitacao["id"] = as_int_or_zero(
            solicitacao.get("id")
        )
        solicitacao["data_criacao_formatada"] = format_api_datetime(
            solicitacao.get("data_criacao")
        )
        solicitacao["valor_nota_formatado"] = (
            format_brl_input(solicitacao.get("valor_nota"))
            or atendimento["valor_conta_formatado"]
        )
        solicitacao["validado_em_formatada"] = format_api_datetime(
            solicitacao.get("validado_em")
        )
        solicitacao["inativado_em_formatada"] = format_api_datetime(
            solicitacao.get("inativado_em")
        )
        procedimentos_atendimento = (
            solicitacao.get("procedimentos_atendimento") or []
        )
        for procedimento in procedimentos_atendimento:
            procedimento["realizado_em_formatado"] = (
                format_api_datetime(procedimento.get("realizado_em"))
            )
        total_procedimentos = solicitacao.get(
            "valor_total_procedimentos"
        )
        if total_procedimentos is None:
            total_procedimentos = _somar_procedimentos_atendimento(
                procedimentos_atendimento
            )
        solicitacao["valor_total_procedimentos_formatado"] = (
            format_brl_input(total_procedimentos) or "R$ 0,00"
        )
        _preparar_historico_solicitacoes(
            solicitacao.get("solicitacoes_anteriores") or []
        )
        local_label = LOCAIS_SOLICITACAO_NOTA.get(
            solicitacao.get("local"),
            solicitacao.get("local") or "Não informado",
        )
        if str(local_label).strip().casefold() in {
            "não informado",
            "nao informado",
        }:
            local_label = "SEM"
        solicitacao["local_label"] = local_label
        solicitacao["status"] = status
        solicitacao["status_label"] = status_label
        solicitacao["status_classe"] = status_classe
        solicitacao["pode_validar"] = bool(
            solicitacao["id"]
            and status == "PENDENTE_VALIDACAO"
        )
        solicitacao["pode_solicitar"] = bool(
            not solicitacao["id"] and status == "SEM_SOLICITACAO"
        )
        solicitacao["nfse_emitida"] = (
            status in STATUS_NFSE_LOCALIZADA_ACOMPANHAMENTO
        )
        solicitacao["nfse_externa"] = status in {
            "EMITIDA_DIRETAMENTE_ISS",
            "EMITIDA_AMBIENTE_NACIONAL",
        }
        solicitacao["nfse_nacional"] = status == "EMITIDA_AMBIENTE_NACIONAL"
        solicitacao["chave_acesso_nfse"] = atendimento.get(
            "chave_acesso_nfse"
        )
        solicitacao["emissao_id"] = atendimento.get("emissao_id")
        solicitacao["lote_id"] = atendimento.get("lote_id")
        solicitacao["status_emissao"] = atendimento.get(
            "emissao_status"
        )
        solicitacao["status_emissao_label"] = STATUS_EMISSAO_NFSE.get(
            str(atendimento.get("emissao_status") or ""),
            "Não iniciada",
        )
        solicitacao["cnpj_emissor_formatado"] = format_cnpj(
            atendimento.get("cnpj_emissor")
            or solicitacao.get("cnpj_emissor")
        )
        solicitacao["razao_social_emissor"] = (
            atendimento.get("razao_social_emissor")
            or solicitacao.get("razao_social_emissor")
        )
        solicitacao["arquivo_disponivel"] = atendimento.get(
            "arquivo_disponivel"
        )
        solicitacao["numero_nfse"] = atendimento.get("numero_nfse")
        solicitacao["codigo_verificacao_nfse"] = atendimento.get(
            "codigo_verificacao_nfse"
        )
        solicitacao["valor_nfse_formatado"] = (
            format_brl_input(atendimento.get("valor_nfse"))
            or solicitacao["valor_nota_formatado"]
        )
        solicitacao["nfse_externa_row_hash"] = atendimento.get(
            "nfse_externa_row_hash"
        )
        solicitacao["protocolo"] = atendimento.get("protocolo")
        solicitacao["erro_emissao"] = atendimento.get("erro_emissao")
        solicitacao["emissao_atualizada_em_formatada"] = (
            format_api_datetime(
                atendimento.get("emissao_atualizada_em")
                or atendimento.get("atualizada_em")
            )
        )
        solicitacao["data_atendimento_formatada"] = atendimento[
            "data_atendimento_formatada"
        ]
        solicitacao["convenio"] = CONVENIOS_ACOMPANHAMENTO_PARTICULAR.get(
            str(solicitacao.get("convenio") or ""),
            solicitacao.get("convenio"),
        )
        solicitacao["recebido_mv"] = bool(atendimento.get("recebido_mv"))
        solicitacao["recebimento_data_formatada"] = format_api_date(
            atendimento.get("recebimento_data")
        )
        solicitacao["recebimento_valor_formatado"] = format_brl_input(
            atendimento.get("recebimento_valor")
        )
        solicitacao["recebimento_origem_label"] = (
            ORIGENS_RECEBIMENTO_MV.get(
                str(atendimento.get("recebimento_origem") or ""),
                atendimento.get("recebimento_origem") or "",
            )
        )
        solicitacoes_acompanhamento.append(solicitacao)

    resumo_por_status = {
        str(item.get("status") or ""): item
        for item in resumo_dia_selecionado_api
    }

    def quantidade_status(*status):
        return sum(
            as_int_or_zero(
                (resumo_por_status.get(item) or {}).get("quantidade")
            )
            for item in status
        )

    def valor_status(*status):
        total_status = Decimal("0")
        for item in status:
            try:
                total_status += Decimal(
                    str(
                        (resumo_por_status.get(item) or {}).get(
                            "valor_total"
                        )
                        or "0"
                    )
                )
            except (InvalidOperation, TypeError, ValueError):
                continue
        return total_status

    def detalhe_valor(valor):
        valor_formatado = format_brl_input(valor) or "R$ 0,00"
        return f"Valor total: {valor_formatado}"

    resumo_cards = [{
        "label": "Total Particular, Prontorede e Pronto Check Up",
        "quantidade": total_dia_selecionado,
        "detalhe": detalhe_valor(valor_total_dia_selecionado),
        "classe": "total",
    }]
    configuracao_cards_status = (
        ("PENDENTE_EMISSAO", "Recebidos sem NFS-e", "erro", True),
        (
            "AGUARDANDO_RECEBIMENTO",
            "Aguardando recebimento no MV",
            "sem-solicitacao",
            True,
        ),
        (
            "EMITIDA_AMBIENTE_NACIONAL",
            "NFS-e no Ambiente Nacional",
            "emitida",
            True,
        ),
        (
            "EMITIDA_DIRETAMENTE_ISS",
            "NFS-e localizada no ISS",
            "emitida",
            False,
        ),
        ("EMITIDA", "NFS-e emitida pelo sistema", "emitida", False),
    )
    for status, label, classe, exibir_sem_registros in (
        configuracao_cards_status
    ):
        quantidade = quantidade_status(status)
        if not exibir_sem_registros and not quantidade:
            continue
        resumo_cards.append({
            "label": label,
            "quantidade": quantidade,
            "detalhe": detalhe_valor(valor_status(status)),
            "classe": classe,
        })

    valor_emitido = valor_status(*STATUS_NFSE_LOCALIZADA_ACOMPANHAMENTO)
    try:
        valor_total_dia_decimal = Decimal(
            str(valor_total_dia_selecionado or "0")
        )
    except (InvalidOperation, TypeError, ValueError):
        valor_total_dia_decimal = Decimal("0")
    valor_nao_emitido = max(
        valor_total_dia_decimal - valor_emitido,
        Decimal("0"),
    )
    quantidade_emitida = quantidade_status(
        *STATUS_NFSE_LOCALIZADA_ACOMPANHAMENTO
    )
    quantidade_nao_emitida = max(
        total_dia_selecionado - quantidade_emitida,
        0,
    )
    percentual_emitido = (
        min(
            max(
                quantidade_emitida / total_dia_selecionado * 100,
                0,
            ),
            100,
        )
        if total_dia_selecionado > 0
        else 0
    )
    emissao_dia = {
        "percentual": round(percentual_emitido, 1),
        "angulo": round(percentual_emitido * 1.8, 2),
        "valor_emitido": (
            format_brl_input(valor_emitido) or "R$ 0,00"
        ),
        "valor_nao_emitido": (
            format_brl_input(valor_nao_emitido) or "R$ 0,00"
        ),
        "quantidade_emitida": quantidade_emitida,
        "quantidade_nao_emitida": quantidade_nao_emitida,
    }

    resumo_diario = {
        str(item.get("data")): item for item in resumo_diario_api
    }
    inicio_grade = data_inicio - timedelta(
        days=(data_inicio.weekday() + 1) % 7
    )
    fim_grade = data_fim + timedelta(
        days=(5 - data_fim.weekday()) % 7
    )
    dias_grade = []
    cursor = inicio_grade
    while cursor <= fim_grade:
        resumo_dia = resumo_diario.get(cursor.isoformat()) or {}
        total_dia = as_int_or_zero(resumo_dia.get("total"))
        emitidas_dia = as_int_or_zero(resumo_dia.get("emitidas"))
        pacientes_dia = []
        cores_pacientes = set()
        for paciente in resumo_dia.get("pacientes") or []:
            status_paciente = str(paciente.get("status") or "")
            _label, classe_paciente = (
                STATUS_ACOMPANHAMENTO_PARTICULAR.get(
                    status_paciente,
                    ("Status não informado", "pendente"),
                )
            )
            nome_paciente = str(
                paciente.get("nome")
                or paciente.get("inicial")
                or ""
            )
            indice_cor = (
                int(
                    sha256(
                        nome_paciente.upper().encode("utf-8")
                    ).hexdigest()[:2],
                    16,
                )
                % 8
            ) + 1
            while indice_cor in cores_pacientes:
                indice_cor = (indice_cor % 8) + 1
            cores_pacientes.add(indice_cor)
            pacientes_dia.append({
                **paciente,
                "classe": classe_paciente,
                "cor": f"cor-{indice_cor}",
            })
        dias_grade.append({
            "data": cursor,
            "dia": cursor.day,
            "data_formatada": cursor.strftime("%d/%m/%Y"),
            "fora_periodo": cursor < data_inicio or cursor > data_fim,
            "hoje": cursor == hoje,
            "selecionado": cursor == data_selecionada,
            "total": total_dia,
            "emitidas": emitidas_dia,
            "pendentes": max(total_dia - emitidas_dia, 0),
            "pacientes": pacientes_dia[:3],
            "pacientes_restantes": as_int_or_zero(
                resumo_dia.get("pacientes_restantes")
            ),
            "valor_total": (
                format_brl_input(resumo_dia.get("valor_total"))
                or "R$ 0,00"
            ),
        })
        cursor += timedelta(days=1)

    filtros_navegacao = {
        key: value
        for key, value in filtros.items()
        if key not in {"data_inicio", "data_fim"} and value
    }
    referencia_anterior = data_inicio - timedelta(days=1)
    referencia_proxima = data_fim + timedelta(days=1)

    def dia_equivalente_no_mes(referencia):
        ultimo_dia = monthrange(
            referencia.year,
            referencia.month,
        )[1]
        return referencia.replace(
            day=min(data_selecionada.day, ultimo_dia)
        )

    def url_calendario(referencia, dia_selecionado):
        return "?" + urlencode({
            **filtros_navegacao,
            "data_referencia": referencia.isoformat(),
            "data_selecionada": dia_selecionado.isoformat(),
        })

    for dia_grade in dias_grade:
        if dia_grade["selecionado"]:
            dia_grade["url"] = url_calendario(hoje, hoje)
            dia_grade["titulo_acao"] = (
                "Retirar seleção e exibir o dia atual"
            )
        else:
            dia_grade["url"] = url_calendario(
                dia_grade["data"],
                dia_grade["data"],
            )
            dia_grade["titulo_acao"] = (
                f"Exibir atendimentos de {dia_grade['data_formatada']}"
            )

    base_query = {
        **filtros_navegacao,
        "data_referencia": data_referencia.isoformat(),
        "data_selecionada": data_selecionada.isoformat(),
    }
    total_pages = max(ceil(total / limit), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?"
            f"{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if atendimentos and total else 0,
        "end": min(offset + len(atendimentos), total),
        "total": total,
        "query": base_query,
    }
    periodo_formatado = data_referencia.strftime("%m/%Y")
    if not any(
        solicitacao["pode_validar"]
        for solicitacao in solicitacoes_acompanhamento
    ):
        empresas_emissoras = []
    return render(
        request,
        "acompanhamento_particular.html",
        {
            "atendimentos": atendimentos,
            "solicitacoes": solicitacoes_acompanhamento,
            "filtros": filtros,
            "tipos_atendimento": TIPOS_ATENDIMENTO,
            "convenios_options": (
                CONVENIOS_ACOMPANHAMENTO_PARTICULAR.items()
            ),
            "status_options": [
                (status, STATUS_ACOMPANHAMENTO_PARTICULAR[status][0])
                for status in STATUS_FILTRO_ACOMPANHAMENTO_PARTICULAR
            ],
            "resumo_cards": resumo_cards,
            "emissao_dia": emissao_dia,
            "dias_grade": dias_grade,
            "pagination": pagination,
            "periodo_formatado": periodo_formatado,
            "visao": visao,
            "data_referencia": data_referencia.isoformat(),
            "data_selecionada": data_selecionada,
            "data_selecionada_formatada": (
                data_selecionada.strftime("%d/%m/%Y")
            ),
            "anterior_url": url_calendario(
                referencia_anterior,
                dia_equivalente_no_mes(referencia_anterior),
            ),
            "proxima_url": url_calendario(
                referencia_proxima,
                dia_equivalente_no_mes(referencia_proxima),
            ),
            "hoje_url": url_calendario(hoje, hoje),
            "limpar_url": "?" + urlencode({
                "data_referencia": hoje.isoformat(),
                "data_selecionada": hoje.isoformat(),
            }),
            "empresas_emissoras": empresas_emissoras,
            "weekday_labels": ("Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"),
            "ha_processamento": any(
                atendimento.get("status")
                in {"PENDENTE_EMISSAO", "PROCESSANDO"}
                for atendimento in atendimentos
            ),
        },
    )


@require_http_methods(["GET", "POST"])
def emissao_nfse(request):
    if request.method == "POST":
        form_action = (
            request.POST.get("form_action") or "emitir"
        ).strip()
        if form_action == "recusar":
            solicitacao_id = as_int_or_zero(
                request.POST.get("solicitacao_id")
            )
            motivo_recusa = (
                request.POST.get("motivo_recusa") or ""
            ).strip()
            try:
                if solicitacao_id <= 0 or not motivo_recusa:
                    raise ValueError
                api_post(
                    f"{REQUISICOES_NOTA_PATH}/solicitacoes-nota/"
                    f"{solicitacao_id}/validacao",
                    {
                        "decisao": "RECUSADA",
                        "motivo_recusa": motivo_recusa,
                    },
                )
                messages.success(
                    request,
                    "Solicitação revertida para recusa com sucesso.",
                )
                return redirect(request.get_full_path())
            except ValueError:
                messages.error(
                    request,
                    "Informe o motivo para reverter a solicitação.",
                )
            except ApiError as exc:
                messages.error(
                    request,
                    f"Reversão da solicitação: "
                    f"{extract_api_error_message(exc)}",
                )
        else:
            ids_raw = request.POST.getlist("solicitacao_ids")
            if not ids_raw and request.POST.get("solicitacao_id"):
                ids_raw = [request.POST.get("solicitacao_id")]
            try:
                solicitacao_ids = [
                    int(value) for value in ids_raw if int(value) > 0
                ]
                if not solicitacao_ids:
                    raise ValueError
                response = api_post(
                    EMISSOES_NFSE_PATH,
                    {"solicitacao_ids": solicitacao_ids},
                )
                messages.success(
                    request,
                    response.get("message")
                    or "Emissão encaminhada ao Airflow.",
                )
                return redirect("emissao_nfse")
            except (TypeError, ValueError):
                messages.error(
                    request,
                    "Selecione pelo menos uma solicitação para emissão.",
                )
            except ApiError as exc:
                messages.error(
                    request,
                    f"Emissão de NFS-e: {extract_api_error_message(exc)}",
                )

    filtros = {
        "nome_paciente": (
            request.GET.get("nome_paciente") or ""
        ).strip(),
        "cpf": (request.GET.get("cpf") or "").strip(),
        "tipo_atendimento": (
            request.GET.get("tipo_atendimento") or ""
        ).strip(),
        "local": (request.GET.get("local") or "").strip(),
        "cnpj_emissor": (
            request.GET.get("cnpj_emissor") or ""
        ).strip(),
    }
    context = _carregar_emissoes_nfse(request, filtros)
    if redirect_url := context.get("redirect_url"):
        return redirect(redirect_url)
    context["empresas_emissoras"] = _carregar_empresas_emissoras(
        request,
        incluir_inativas=True,
    )
    return render(request, "emissao_nfse.html", context)


@require_http_methods(["GET"])
def emissao_nfse_pdf(request, emissao_id):
    download = (
        "true"
        if (request.GET.get("download") or "").strip().lower()
        in {"1", "true", "yes", "on"}
        else "false"
    )
    try:
        upstream = api_get_stream(
            f"{EMISSOES_NFSE_PATH}/itens/{emissao_id}/pdf",
            {"download": download},
        )
    except ApiError as exc:
        status_code = exc.status_code or 502
        if not 400 <= status_code <= 599:
            status_code = 502
        return HttpResponse(
            f"Download da NFS-e: {extract_api_error_message(exc)}",
            status=status_code,
            content_type="text/plain; charset=utf-8",
        )

    def iter_pdf():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(
        iter_pdf(),
        content_type=(
            upstream.headers.get("Content-Type")
            or "application/pdf"
        ),
    )
    response["Content-Disposition"] = (
        upstream.headers.get("Content-Disposition")
        or (
            f'{"attachment" if download == "true" else "inline"}; '
            f'filename="nfse-{emissao_id}.pdf"'
        )
    )
    if content_length := upstream.headers.get("Content-Length"):
        response["Content-Length"] = content_length
    response["X-Content-Type-Options"] = "nosniff"
    return response


def nfse_externa_pdf(request, row_hash):
    download = (
        "true"
        if (request.GET.get("download") or "").strip().lower()
        in {"1", "true", "yes", "on"}
        else "false"
    )
    try:
        upstream = api_get_stream(
            f"{NFSE_EXTERNAS_PATH}/{row_hash}/pdf",
            {"download": download},
        )
    except ApiError as exc:
        status_code = exc.status_code or 502
        if not 400 <= status_code <= 599:
            status_code = 502
        return HttpResponse(
            f"PDF da NFS-e externa: {extract_api_error_message(exc)}",
            status=status_code,
            content_type="text/plain; charset=utf-8",
        )

    def iter_pdf():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(
        iter_pdf(),
        content_type=(
            upstream.headers.get("Content-Type")
            or "application/pdf"
        ),
    )
    response["Content-Disposition"] = (
        upstream.headers.get("Content-Disposition")
        or (
            f'{"attachment" if download == "true" else "inline"}; '
            f'filename="nfse-iss-{row_hash[:12]}.pdf"'
        )
    )
    if content_length := upstream.headers.get("Content-Length"):
        response["Content-Length"] = content_length
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_http_methods(["GET"])
def consultar_atendimento_nota(request, codigo_atendimento):
    try:
        payload = get_cached_atendimento_nota(codigo_atendimento)
        return JsonResponse(payload)
    except ApiError as exc:
        return JsonResponse(
            {"detail": extract_api_error_message(exc)},
            status=exc.status_code or 502,
        )


def format_api_date(value):
    if not value:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")

    text = str(value).strip()
    if not text:
        return "-"

    normalized = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).strftime("%d/%m/%Y")
    except ValueError:
        pass

    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
        except ValueError:
            return text[:10]

    return text


def format_api_month_year(value):
    if not value:
        return "-"
    if isinstance(value, datetime | date):
        return value.strftime("%m/%Y")

    text = str(value).strip()
    if not text:
        return "-"

    normalized = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).strftime("%m/%Y")
    except ValueError:
        pass

    if len(text) >= 7 and text[4:5] == "-":
        try:
            return datetime.strptime(text[:7], "%Y-%m").strftime("%m/%Y")
        except ValueError:
            return text

    return text


def format_api_date_input(value):
    if not value:
        return ""
    if isinstance(value, datetime | date):
        return value.strftime("%Y-%m-%d")

    text = str(value).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    return ""


def format_api_datetime(value):
    if not value:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M:%S")

    text = str(value).strip()
    if not text:
        return "-"

    normalized = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        pass

    return text


def format_lancamento_datetime(dt_lancamento, hr_lancamento):
    formatted = format_api_datetime(hr_lancamento)
    if formatted != "-" and "/" in formatted:
        return formatted

    data = format_api_date(dt_lancamento)
    if data == "-":
        return formatted
    if formatted == "-":
        return data
    return f"{data} {formatted}"


def format_conta_bancaria_label(conta, conta_bancaria_id):
    if not conta:
        return f"Conta #{conta_bancaria_id}"

    agencia = str(conta.get("agencia") or "-")
    if conta.get("digito_agencia"):
        agencia += f"-{conta['digito_agencia']}"
    numero_conta = str(conta.get("conta") or "-")
    if conta.get("digito"):
        numero_conta += f"-{conta['digito']}"
    return (
        f"{conta.get('banco') or 'Banco'} · "
        f"Ag. {agencia} · C/C {numero_conta}"
    )


def _processo_provisorio_maida(valor) -> bool:
    return str(valor or "").strip().upper().startswith("MAIDA-")


def format_api_error(exc: ApiError, endpoint_name: str) -> str:
    if exc.status_code == 401:
        return f"{endpoint_name}: sua sessão não é mais válida. Entre novamente."
    if exc.status_code == 404:
        return f"{endpoint_name}: endpoint ainda nao encontrado na API."
    return f"{endpoint_name}: {extract_api_error_message(exc)}"


def clean_api_validation_message(message):
    text = str(message or "").strip()
    prefixes = ("Value error, ", "value_error, ")
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix) :].strip()
    return text


def extract_api_error_message(exc: ApiError) -> str:
    text = str(exc).strip()
    if not text:
        return "A API não retornou detalhes do erro."

    try:
        payload = json.loads(text)
    except ValueError:
        return text

    detail = payload.get("detail") if isinstance(payload, dict) else payload
    if isinstance(detail, str):
        return clean_api_validation_message(detail)
    if isinstance(detail, dict):
        message = detail.get("msg") or detail.get("message") or detail.get("detail")
        if message:
            return clean_api_validation_message(message)
    if isinstance(detail, list):
        messages = []
        for item in detail:
            if isinstance(item, dict):
                message = item.get("msg") or item.get("message") or item.get("detail")
                if message:
                    messages.append(clean_api_validation_message(message))
            elif item:
                messages.append(clean_api_validation_message(item))
        if messages:
            return " ".join(messages)

    return text


def contextualize_registro_glosa_error(message, is_acatar=False):
    if is_acatar:
        replacements = {
            "valor glosado/acatado": "valor acatado",
            "Valor glosado/acatado": "Valor acatado",
            "quantidade glosada/acatada": "quantidade acatada",
            "Quantidade glosada/acatada": "Quantidade acatada",
        }
    else:
        replacements = {
            "valor glosado/acatado": "valor recursado",
            "Valor glosado/acatado": "Valor recursado",
            "quantidade glosada/acatada": "quantidade recusada",
            "Quantidade glosada/acatada": "Quantidade recusada",
        }

    text = str(message or "")
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def is_service_unavailable_error(exc: ApiError) -> bool:
    text = str(exc).lower()
    unavailable_terms = (
        "timeout",
        "timed out",
        "ora-",
        "oracle",
        "banco",
        "database",
        "connection",
    )
    return exc.status_code is None or exc.status_code >= 500 or any(term in text for term in unavailable_terms)


def is_browser_reload(request):
    if request.GET.get("_modal_action") == "1":
        return False

    cache_control = request.headers.get("Cache-Control", "").lower()
    pragma = request.headers.get("Pragma", "").lower()
    return (
        "max-age=0" in cache_control
        or "no-cache" in cache_control
        or pragma == "no-cache"
    )


def with_modal_action_marker(full_path):
    parts = urlsplit(full_path)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["_modal_action"] = "1"
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(query),
            parts.fragment,
        )
    )


def is_ajax_request(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def modal_action_response(request, message, tag, status=200, api_payload=None):
    if is_ajax_request(request):
        return JsonResponse(
            {
                "ok": status < 400,
                "message": message,
                "tag": tag,
                "payload": api_payload,
            },
            status=status,
        )

    getattr(messages, "error" if tag == "error" else tag)(request, message)
    return redirect(with_modal_action_marker(request.get_full_path()))


def _group_itens_by_grupo_faturamento(itens):
    grupos = {}
    ordem = []
    for item in itens:
        grupo = item.get("ds_gru_fat") or "Grupo nao informado"
        if grupo not in grupos:
            grupos[grupo] = []
            ordem.append(grupo)
        grupos[grupo].append(item)

    return [
        {
            "ds_gru_fat": grupo,
            "itens": grupos[grupo],
            "num_lancamentos": len(grupos[grupo]),
        }
        for grupo in ordem
    ]


def _group_contas(contas):
    """Group a flat list of contas by nm_paciente, cd_remessa and cd_atendimento."""
    by_paciente = {}
    order_paciente = []
    for conta in contas:
        pac = conta.get("nm_paciente") or "-"
        codigo_paciente = as_int_or_zero(conta.get("cd_paciente"))
        paciente_key = (codigo_paciente, pac)
        rem = str(conta.get("cd_remessa") or "-")
        atd = str(conta.get("cd_atendimento") or "-")
        if paciente_key not in by_paciente:
            by_paciente[paciente_key] = {}
            order_paciente.append(paciente_key)
        if rem not in by_paciente[paciente_key]:
            by_paciente[paciente_key][rem] = {}
        if atd not in by_paciente[paciente_key][rem]:
            by_paciente[paciente_key][rem][atd] = []
        by_paciente[paciente_key][rem][atd].append(conta)

    result = []
    for paciente_key in order_paciente:
        codigo_paciente, pac = paciente_key
        remessas = []
        processos_pdf = []
        processos_pdf_vistos = set()
        pac_total = 0.0
        pac_lancamentos = 0
        pac_convenios = set()
        pac_atendimentos = 0
        for rem, atendimentos_por_remessa in by_paciente[paciente_key].items():
            atendimentos = []
            rem_total = 0.0
            rem_lancamentos = 0
            rem_convenios = set()
            rem_procedimentos = set()
            for atd, itens in atendimentos_por_remessa.items():
                atd_total = 0.0
                atd_convenios = set()
                atd_procedimentos = set()
                atd_processos = []
                for item in itens:
                    try:
                        atd_total += float(item.get("vl_total_conta") or 0)
                    except (TypeError, ValueError):
                        pass
                    conv = item.get("nm_convenio")
                    if conv:
                        atd_convenios.add(conv)
                    proc = item.get("cd_pro_fat")
                    if proc:
                        atd_procedimentos.add(str(proc))
                    registro_recusa = item.get("registro_recusa") or {}
                    processo_pdf = str(
                        registro_recusa.get(
                            "processo_controle_fatura_gab"
                        )
                        or ""
                    ).strip()
                    if (
                        registro_recusa.get("id")
                        and processo_pdf
                        and processo_pdf not in atd_processos
                    ):
                        atd_processos.append(processo_pdf)
                    if (
                        registro_recusa.get("id")
                        and processo_pdf
                        and processo_pdf not in processos_pdf_vistos
                    ):
                        processos_pdf_vistos.add(processo_pdf)
                        processos_pdf.append(processo_pdf)
                rem_total += atd_total
                rem_lancamentos += len(itens)
                rem_convenios |= atd_convenios
                rem_procedimentos |= atd_procedimentos
                primeiro_item = itens[0] if itens else {}
                atendimentos.append({
                    "cd_atendimento": atd,
                    "itens": itens,
                    "total": atd_total,
                    "num_lancamentos": len(itens),
                    "convenios": sorted(atd_convenios),
                    "procedimentos": sorted(atd_procedimentos),
                    "grupos_faturamento": _group_itens_by_grupo_faturamento(
                        itens
                    ),
                    "dt_atendimento": primeiro_item.get(
                        "dt_atendimento_formatada"
                    ),
                    "dt_alta": primeiro_item.get("dt_alta_formatada"),
                    # PDF links of an attendance not yet loaded on the page.
                    "processos_recurso": atd_processos,
                })
            pac_total += rem_total
            pac_lancamentos += rem_lancamentos
            pac_atendimentos += len(atendimentos)
            pac_convenios |= rem_convenios
            remessas.append({
                "cd_remessa": rem,
                "atendimentos": atendimentos,
                "num_atendimentos": len(atendimentos),
                "num_lancamentos": rem_lancamentos,
                "total": rem_total,
                "convenios": sorted(rem_convenios),
                "procedimentos": sorted(rem_procedimentos),
            })
        result.append({
            "nm_paciente": pac,
            "codigo_paciente": codigo_paciente,
            "remessas": remessas,
            "processos_pdf": processos_pdf,
            "num_remessas": len(remessas),
            "num_atendimentos": pac_atendimentos,
            "num_lancamentos": pac_lancamentos,
            "total": pac_total,
            "convenios": sorted(pac_convenios),
        })
    return result


def as_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("atendimentos", "items", "results", "contas", "dados", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return [payload]
    return []


def as_positive_int(value, default=1):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def as_int_or_zero(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def as_int_or_none(value):
    if value in (None, ""):
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            decimal_value = Decimal(str(value).strip())
        except (InvalidOperation, TypeError, ValueError):
            return None
        if (
            not decimal_value.is_finite()
            or decimal_value != decimal_value.to_integral_value()
        ):
            return None
        return int(decimal_value)


def as_float_or_zero(value):
    text = str(value or "").strip()
    text = "".join(char for char in text if char.isdigit() or char in ",.-")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def as_float_or_none(value):
    if value in (None, ""):
        return None

    text = str(value).strip()
    text = "".join(char for char in text if char.isdigit() or char in ",.-")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")

    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def format_brl_input(value):
    if value in (None, ""):
        return ""

    try:
        amount = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return ""

    formatted = f"{amount:,.2f}"
    return f"R$ {formatted}".replace(",", "X").replace(".", ",").replace("X", ".")


def format_brl_compact(value):
    amount = as_float_or_zero(value)
    if amount >= 1_000_000:
        text = f"{amount / 1_000_000:.1f} mi"
    elif amount >= 1_000:
        text = f"{amount / 1_000:.1f} mil"
    else:
        text = f"{amount:.0f}"
    return f"R$ {text}".replace(".", ",")


def parse_api_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    text = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass

    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def bucket_reference_date(registro):
    return (
        parse_api_date(registro.get("dt_pagamento"))
        or parse_api_date(registro.get("data_criacao"))
        or parse_api_date(registro.get("dt_recurso"))
        or parse_api_date(registro.get("data_glosa"))
        or date.today()
    )


def age_bucket(registro):
    reference_date = bucket_reference_date(registro)
    days = max((date.today() - reference_date).days, 0)
    if days < 30:
        return "ate_30"
    if days < 60:
        return "ate_60"
    if days <= 90:
        return "ate_90"
    return "mais_90"


def valor_registro_recurso(registro):
    return as_float_or_zero(
        registro.get("valor_recursado")
        if registro.get("valor_recursado") not in (None, "")
        else registro.get("valor_glosado")
        if registro.get("valor_glosado") not in (None, "")
        else registro.get("valor")
    )


def qtd_registro_recurso(registro):
    return as_float_or_zero(
        registro.get("qtd_recursado")
        if registro.get("qtd_recursado") not in (None, "")
        else registro.get("qtd_recursada")
        if registro.get("qtd_recursada") not in (None, "")
        else registro.get("qtd_glosada")
        if registro.get("qtd_glosada") not in (None, "")
        else 1
    )


def qtd_registro_glosada(registro):
    return as_float_or_zero(
        registro.get("qtd_registro")
        if registro.get("qtd_registro") not in (None, "")
        else registro.get(
            "qtd_recursado",
            registro.get("qtd_recursada", registro.get("qtd_glosada")),
        )
    )


def processo_card_key(registro):
    if registro.get("tratativa_pendente") and registro.get(
        "conciliacao_remessa_id"
    ):
        return f"conciliacao-{registro['conciliacao_remessa_id']}"
    return (
        registro.get("processo_recurso")
        or registro.get("processo_controle_fatura_gab")
        or f"registro-{registro.get('id')}"
    )


def build_acompanhamento_rows(registros):
    rows = []
    for registro in registros:
        if not isinstance(registro, dict):
            continue
        if not is_recurso_registro(registro):
            continue
        if not has_internal_treatment(registro):
            continue

        row = dict(registro)
        row["tratativa_pendente"] = False
        row["paciente_label"] = (
            row.get("nm_paciente")
            or f"Paciente {row.get('codigo_paciente') or '-'}"
        )
        row["idade_bucket"] = age_bucket(row)
        row["idade_bucket_label"] = ACOMPANHAMENTO_BUCKETS[row["idade_bucket"]]
        row["qtd_recurso"] = qtd_registro_recurso(row)
        row["qtd_glosada"] = qtd_registro_glosada(row)
        if row.get("qtd_recebida") not in (None, ""):
            row["qtd_recebida"] = as_float_or_zero(row.get("qtd_recebida"))
        else:
            row["qtd_recebida"] = 0
        row["valor_item"] = as_float_or_zero(row.get("valor"))
        row["valor_glosado_total"] = as_float_or_zero(row.get("valor"))
        row["valor_recurso"] = valor_registro_recurso(row)
        row["valor_recebido"] = as_float_or_zero(row.get("valor_recebido"))
        row["possui_recebimento"] = possui_recebimento_registro(row)
        row["recebido"] = is_recebimento_integral_registro(row)
        row["recebimento_parcial"] = is_recebimento_parcial_registro(row)
        row["recebido_label"] = (
            "Sim"
            if row["recebido"]
            else "Parcial"
            if row["recebimento_parcial"]
            else "Não"
        )
        row["valor_em_aberto"] = valor_em_aberto_registro(row)
        row["valor_glosado_total_formatado"] = format_brl_input(
            row["valor_glosado_total"]
        )
        row["valor_item_formatado"] = format_brl_input(row["valor_item"])
        row["valor_recurso_formatado"] = format_brl_input(row["valor_recurso"])
        row["valor_recebido_formatado"] = format_brl_input(row["valor_recebido"])
        row["valor_em_aberto_formatado"] = format_brl_input(
            row["valor_em_aberto"]
        )
        row["dt_recebimento_input"] = format_api_date_input(
            row.get("dt_recebimento")
        )
        row["dt_recebimento_formatada"] = format_api_date(
            row.get("dt_recebimento")
        )
        row["dt_recebimento_modal"] = (
            row["dt_recebimento_input"] if row["possui_recebimento"] else ""
        )
        row["valor_recebido_modal"] = (
            row["valor_recebido_formatado"]
            if row["possui_recebimento"]
            else ""
        )
        row["qtd_recebida_modal"] = (
            str(int(row["qtd_recebida"]))
            if row["possui_recebimento"]
            else ""
        )
        row["observacao_recebimento_modal"] = (
            (row.get("observacao_recebimento") or "")
            if row["possui_recebimento"]
            else ""
        )
        row["data_glosa_formatada"] = format_api_date(row.get("data_glosa"))
        rows.append(row)
    return rows


ACOMPANHAMENTO_BUCKETS = {
    "ate_30": "Até 30 dias",
    "ate_60": "Até 60 dias",
    "ate_90": "Até 90 dias",
    "mais_90": "Há +90 dias",
    "recebidas": "Glosas recebidas",
}


def unique_join(values):
    normalized = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    return ", ".join(normalized) or "-"


def build_acompanhamento_cards(rows):
    grouped = {}
    for row in rows:
        key = processo_card_key(row)
        grouped.setdefault(key, []).append(row)

    cards = []
    for key, itens in grouped.items():
        single_item = itens[0] if len(itens) == 1 else None
        all_received = all(
            possui_recebimento_registro(item) for item in itens
        )
        oldest_item = min(itens, key=bucket_reference_date)
        bucket_key = (
            "recebidas"
            if all_received
            else age_bucket(oldest_item)
        )
        total_recurso = sum(item["valor_recurso"] for item in itens)
        valor_recebimento_maximo = min(
            (item["valor_recurso"] for item in itens),
            default=0,
        )
        total_recebido = sum(
            as_float_or_zero(item.get("valor_recebido"))
            for item in itens
            if possui_recebimento_registro(item)
        )
        total_em_aberto = sum(
            valor_em_aberto_registro(item) for item in itens
        )
        total = total_recebido if bucket_key == "recebidas" else total_em_aberto
        qtd = sum(item["qtd_recurso"] for item in itens)
        reference_date = bucket_reference_date(oldest_item)
        cards.append(
            {
                "key": str(key),
                "bucket": bucket_key,
                "reference_date": reference_date.isoformat(),
                "ids": ",".join(str(item["id"]) for item in itens if item.get("id")),
                "processos_originais": unique_join(
                    item.get("processo_controle_fatura_gab") for item in itens
                ),
                "processo_recurso": unique_join(
                    item.get("processo_recurso") for item in itens
                ),
                "tratativa_pendente": False,
                "remessas": unique_join(item.get("cd_remessa") for item in itens),
                "atendimentos": unique_join(
                    item.get("cd_atendimento") for item in itens
                ),
                "datas_glosa": unique_join(
                    item.get("data_glosa_formatada") for item in itens
                ),
                "pacientes": unique_join(item.get("paciente_label") for item in itens),
                "convenios": unique_join(item.get("convenio") for item in itens),
                "qtd_total": qtd,
                "valor_total": total,
                "valor_recurso_total": total_recurso,
                "valor_em_aberto_total": total_em_aberto,
                "valor_recebimento_maximo": valor_recebimento_maximo,
                "valor_recebido_total": total_recebido,
                "valor_total_formatado": format_brl_input(total),
                "possui_recebimento": bool(
                    single_item
                    and single_item.get("possui_recebimento")
                ),
                "dt_recebimento_modal": (
                    single_item.get("dt_recebimento_modal", "")
                    if single_item
                    else ""
                ),
                "valor_recebido_modal": (
                    single_item.get("valor_recebido_modal", "")
                    if single_item
                    else ""
                ),
                "qtd_recebida_modal": (
                    single_item.get("qtd_recebida_modal", "")
                    if single_item
                    else ""
                ),
                "observacao_recebimento_modal": (
                    single_item.get("observacao_recebimento_modal", "")
                    if single_item
                    else ""
                ),
                "itens": itens,
                "has_mini_table": len(itens) > 1,
            }
        )
    return cards


def build_kanban_columns(cards):
    columns = []
    for key, label in ACOMPANHAMENTO_BUCKETS.items():
        column_cards = [card for card in cards if card["bucket"] == key]
        valor_total = sum(card["valor_total"] for card in column_cards)
        columns.append(
            {
                "key": key,
                "label": label,
                "cards": column_cards,
                "valor_total": valor_total,
                "valor_total_formatado": format_brl_input(valor_total),
            }
        )
    return columns


def build_acompanhamento_resumo(rows):
    cards = build_acompanhamento_cards(rows)
    rows_recebidas = [
        row for row in rows if possui_recebimento_registro(row)
    ]
    rows_com_recebimento = [
        row for row in rows if possui_recebimento_registro(row)
    ]
    cards_em_aberto = [
        card
        for card in cards
        if card["bucket"] != "recebidas" and card["valor_total"] > 0
    ]
    return {
        "processos": len(cards),
        "registros": len(rows),
        "valor_total": sum(row["valor_recurso"] for row in rows),
        "recebidos": len(rows_recebidas),
        "em_aberto": len(cards_em_aberto),
        "valor_recebido_total": sum(
            row["valor_recebido"] for row in rows_com_recebimento
        ),
        "valor_em_aberto_total": sum(
            card["valor_total"] for card in cards_em_aberto
        ),
    }


def normalize_glosa_match_text(value):
    text = str(value or "").strip()
    if text in {"-", "None", "none", "NULL", "null"}:
        return ""
    return text


def _normalize_association_code(value):
    normalized = "".join(
        character
        for character in normalize_glosa_match_text(value).upper()
        if character.isalnum()
    )
    return normalized.lstrip("0") or normalized


def _normalize_association_date(value):
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    return normalize_glosa_match_text(value)[:10]


def _normalize_association_money(value):
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _association_comparison(
    label, portal_value, oracle_value, portal_raw, oracle_raw_values,
    normalizer,
):
    portal_normalized = normalizer(portal_raw)
    oracle_normalized = {
        normalized
        for raw_value in oracle_raw_values
        if (normalized := normalizer(raw_value)) not in (None, "")
    }
    if portal_normalized in (None, "") or not oracle_normalized:
        status = "missing"
        status_label = "Não informado"
    elif portal_normalized in oracle_normalized:
        status = "match"
        status_label = "Coincide"
    else:
        status = "different"
        status_label = "Diverge"
    return {
        "label": label,
        "portal": portal_value or "Não informado",
        "oracle": oracle_value or "Não informado",
        "status": status,
        "status_label": status_label,
    }


def build_association_item_comparison(registro, item):
    guia_oracle = " · ".join(
        value
        for value in (
            str(item.get("nr_guia")) if item.get("nr_guia") else "",
            f"Senha {item.get('cd_senha')}" if item.get("cd_senha") else "",
        )
        if value
    )
    datas_oracle = " · ".join(
        value
        for value in (
            (
                f"Atendimento {item.get('dt_atendimento_formatada')}"
                if item.get("dt_atendimento_formatada")
                else ""
            ),
            (
                f"Lançamento {item.get('dt_lancamento_formatada')}"
                if item.get("dt_lancamento_formatada")
                else ""
            ),
        )
        if value
    )
    procedimento_oracle = " / ".join(
        str(value)
        for value in (item.get("cd_pro_fat"), item.get("cd_tuss"))
        if normalize_glosa_match_text(value)
    )
    comparacoes = [
        _association_comparison(
            "Guia",
            registro.get("numero_guia_senha"),
            guia_oracle,
            registro.get("numero_guia_senha"),
            (item.get("nr_guia"), item.get("cd_senha")),
            _normalize_association_code,
        ),
        _association_comparison(
            "Beneficiário / carteira",
            registro.get("codigo_beneficiario"),
            item.get("nr_carteira"),
            registro.get("codigo_beneficiario"),
            (item.get("nr_carteira"),),
            _normalize_association_code,
        ),
        _association_comparison(
            "Data",
            registro.get("data_realizacao_formatada"),
            datas_oracle,
            registro.get("data_realizacao"),
            (item.get("dt_atendimento"), item.get("dt_lancamento")),
            _normalize_association_date,
        ),
        _association_comparison(
            "Procedimento / TUSS",
            registro.get("codigo_servico"),
            procedimento_oracle,
            registro.get("codigo_servico"),
            (item.get("cd_pro_fat"), item.get("cd_tuss")),
            _normalize_association_code,
        ),
        _association_comparison(
            "Valor processado",
            format_brl_input(registro.get("valor_processado")),
            format_brl_input(item.get("valor_item")),
            registro.get("valor_processado"),
            (item.get("valor_item"),),
            _normalize_association_money,
        ),
    ]
    item["comparacoes"] = comparacoes
    item["comparacoes_coincidentes"] = sum(
        comparison["status"] == "match" for comparison in comparacoes
    )
    item["comparacoes_total"] = len(comparacoes)
    item["criterio_busca"] = ASSOCIACAO_ITEM_CRITERIOS.get(
        item.get("criterio_correspondencia"),
        "Combinação segura de dados assistenciais e financeiros",
    )
    item["requer_conferencia"] = (
        item.get("criterio_correspondencia")
        == CRITERIO_ASSOCIACAO_ITEM_CONFERENCIA
    )
    return item


def _glosa_match_key(item):
    return (
        str(as_int_or_zero(item.get("cd_remessa"))),
        str(as_int_or_zero(item.get("cd_atendimento"))),
        str(as_int_or_zero(item.get("cd_reg") or item.get("conta"))),
        normalize_glosa_match_text(
            item.get("cd_pro_fat") or item.get("procedimento")
        ),
        normalize_glosa_match_text(
            item.get("nr_guia") or item.get("cd_guia") or item.get("guia")
        ),
        str(as_int_or_zero(item.get("cd_lancamento"))),
        str(as_int_or_zero(item.get("cd_prestador"))),
    )


def _glosa_match_key_without_guia(item):
    key = _glosa_match_key(item)
    return (*key[:4], *key[5:])


def _glosa_legacy_match_key(item):
    key = _glosa_match_key(item)
    return (*key[:5], key[6])


def _glosa_legacy_match_key_without_guia(item):
    key = _glosa_match_key(item)
    return (*key[:4], key[6])


def _prepare_registro_glosa(registro):
    prepared = dict(registro)
    qtd_recursada = registro.get(
        "qtd_recursado",
        registro.get("qtd_recursada", registro.get("qtd_glosada")),
    )
    prepared["data_glosa_input"] = format_api_date_input(registro.get("data_glosa"))
    prepared["dt_recurso_input"] = format_api_date_input(registro.get("dt_recurso"))
    prepared["dt_pagamento_input"] = format_api_date_input(registro.get("dt_pagamento"))
    prepared["valor_glosado_input"] = format_brl_input(
        registro.get("valor_recursado", registro.get("valor_glosado"))
    )
    try:
        prepared["qtd_glosada_input"] = int(
            float(str(qtd_recursada).replace(",", "."))
        )
    except (TypeError, ValueError):
        prepared["qtd_glosada_input"] = ""
    return prepared


def canonical_glosa_status(registro):
    if registro.get("conciliacao_remessa_id") and not has_internal_treatment(
        registro
    ):
        return "pending"
    if is_acato_registro(registro):
        return "not"
    if is_recurso_registro(registro):
        return "true"
    return normalize_flag(registro.get("sn_glosado"))


# Filtros que delimitam a busca dos registros de glosa (sem eles a consulta
# traria registros de qualquer remessa).
FILTROS_DELIMITAM_REGISTROS_GLOSA = {"cd_remessa", "cd_atendimento", "cd_reg", "nr_guia"}


def _processos_com_recurso(registros):
    """Processos originais com recurso registrado (os que geram PDF na Triagem)."""
    processos = []
    vistos = set()
    for registro in registros:
        if not isinstance(registro, dict) or not registro.get("id"):
            continue
        if is_acato_registro(registro) or not is_recurso_registro(registro):
            continue
        processo = str(registro.get("processo_controle_fatura_gab") or "").strip()
        if processo and processo.casefold() not in vistos:
            vistos.add(processo.casefold())
            processos.append(processo)
    return processos


def attach_registros_glosa(contas, filtros):
    """Associa os registros de glosa às linhas e devolve os processos com recurso.

    Os registros vêm do filtro inteiro (não só da página). Quando o filtro
    delimita a busca (remessa, atendimento, conta ou guia), devolve os processos
    com recurso de todas as páginas, para o botão "PDF do processo".
    """
    if not contas:
        return []

    params = {
        key: value
        for key, value in filtros.items()
        if key in {
            "cd_remessa",
            "cd_atendimento",
            "cd_reg",
            "nr_guia",
            "tp_atendimento",
        }
        and value
    }
    params["limit"] = 5000
    payload = get_cached_api_payload(
        "conta-atendimento:registros-glosa",
        settings.API_REGISTRO_GLOSA_PATH,
        params,
    )
    registros = payload.get("glosas", []) if isinstance(payload, dict) else []
    processos_filtro = (
        _processos_com_recurso(registros)
        if FILTROS_DELIMITAM_REGISTROS_GLOSA & set(params)
        else []
    )

    registros_por_linha = {}
    registros_por_linha_sem_guia = {}
    registros_legados_por_linha = {}
    registros_legados_por_linha_sem_guia = {}
    chaves_ambiguas_sem_guia = set()
    chaves_legadas_ambiguas_sem_guia = set()
    for registro in registros:
        if not isinstance(registro, dict):
            continue
        key = _glosa_match_key(registro)
        if key not in registros_por_linha:
            prepared = _prepare_registro_glosa(registro)
            registros_por_linha[key] = prepared
            key_sem_guia = _glosa_match_key_without_guia(registro)
            if key_sem_guia in registros_por_linha_sem_guia:
                chaves_ambiguas_sem_guia.add(key_sem_guia)
            else:
                registros_por_linha_sem_guia[key_sem_guia] = prepared
            if as_int_or_zero(registro.get("cd_lancamento")) == 0:
                key_legada = _glosa_legacy_match_key(registro)
                registros_legados_por_linha.setdefault(key_legada, prepared)
                key_legada_sem_guia = (
                    _glosa_legacy_match_key_without_guia(registro)
                )
                if (
                    key_legada_sem_guia
                    in registros_legados_por_linha_sem_guia
                ):
                    chaves_legadas_ambiguas_sem_guia.add(
                        key_legada_sem_guia
                    )
                else:
                    registros_legados_por_linha_sem_guia[
                        key_legada_sem_guia
                    ] = prepared

    for conta in contas:
        if not isinstance(conta, dict):
            continue
        conta["registro_recusa"] = {}
        conta["registro_acato"] = {}
        key_sem_guia = _glosa_match_key_without_guia(conta)
        registro = registros_por_linha.get(_glosa_match_key(conta))
        if not registro and key_sem_guia not in chaves_ambiguas_sem_guia:
            registro = registros_por_linha_sem_guia.get(key_sem_guia)
        if not registro:
            registro = registros_legados_por_linha.get(
                _glosa_legacy_match_key(conta)
            )
        key_legada_sem_guia = _glosa_legacy_match_key_without_guia(conta)
        if (
            not registro
            and key_legada_sem_guia
            not in chaves_legadas_ambiguas_sem_guia
        ):
            registro = registros_legados_por_linha_sem_guia.get(
                key_legada_sem_guia
            )
        if registro:
            conta["registro_glosa"] = registro
            conta["registro_glosa_id"] = registro.get("id")
            conta["registro_glosa_status"] = canonical_glosa_status(registro)
            if is_acato_registro(registro):
                conta["registro_acato"] = registro
            else:
                conta["registro_recusa"] = registro
    return processos_filtro


def build_registro_glosa_payload(data):
    motivo_glosa = str(data.get("motivo_glosa") or "").strip()
    motivo_glosa_codigo = motivo_glosa.split(" - ", 1)[0].strip()
    return {
        "codigo_paciente": as_int_or_zero(data.get("cd_paciente")),
        "nm_paciente": data.get("nm_paciente") or None,
        "cd_remessa": as_int_or_zero(data.get("cd_remessa")),
        "cd_atendimento": as_int_or_zero(data.get("cd_atendimento")),
        "conta": as_int_or_zero(data.get("cd_reg")),
        "cd_lancamento": as_int_or_none(data.get("cd_lancamento")),
        "demonstrativo_id_registro": (
            str(data.get("demonstrativo_id_registro") or "").strip()
            or None
        ),
        "cd_prestador": as_int_or_zero(data.get("cd_prestador")),
        "cd_convenio": as_int_or_zero(data.get("cd_convenio")),
        "tp_atendimento": data.get("tp_atendimento") or "",
        "procedimento": str(data.get("cd_pro_fat") or ""),
        "cd_tuss": str(data.get("cd_tuss") or "").strip() or None,
        "convenio": data.get("nm_convenio") or "",
        "guia": str(data.get("nr_guia") or data.get("cd_guia") or ""),
        "prestador": data.get("nm_prestador") or "",
        "data_atendimento": normalize_glosa_match_text(
            data.get("dt_atendimento") or data.get("dt_lancamento")
        ) or None,
        "valor": as_float_or_zero(
            data.get("valor_registro") or data.get("vl_total_conta")
        ),
        "sn_glosado": data.get("sn_glosado") or None,
        "processo_controle_fatura_gab": data.get("processo_controle_fatura_gab") or "",
        "processo_recurso": data.get("processo_recurso") or None,
        "numero_lote": str(data.get("numero_lote") or "").strip() or None,
        "data_glosa": normalize_glosa_match_text(
            data.get("data_glosa")
        ) or None,
        "motivo_glosa": motivo_glosa_codigo,
        "descricao_glosa": data.get("descricao_glosa") or "",
        "qtd_registro": as_float_or_none(
            data.get("qtd_registro") or data.get("qt_lancamento")
        ),
        "descricao_item": data.get("descricao") or None,
        "data_alta": normalize_glosa_match_text(
            data.get("dt_alta")
        ) or None,
        "data_lancamento": normalize_glosa_match_text(
            data.get("dt_lancamento")
        ) or None,
        "cd_gru_pro": as_int_or_none(data.get("cd_gru_pro")),
        "ds_gru_pro": data.get("ds_gru_pro") or None,
        "cd_gru_fat": as_int_or_none(data.get("cd_gru_fat")),
        "ds_gru_fat": data.get("ds_gru_fat") or None,
        "qtd_recursado": as_int_or_none(data.get("qtd_glosada")),
        "valor_recursado": as_float_or_none(data.get("valor_glosado")),
        "dt_recurso": normalize_glosa_match_text(
            data.get("dt_recurso")
        ) or None,
        "dt_pagamento": normalize_glosa_match_text(
            data.get("dt_pagamento")
        ) or None,
    }


def prepare_follow_up_glosas_cards(cards):
    prepared_cards = []
    for card_data in cards:
        card = dict(card_data)
        card["data_competencia_formatada"] = format_api_month_year(
            card.get("data_competencia")
        )
        card["data_entrega_formatada"] = format_api_date(
            card.get("data_entrega")
        )
        processo = dict(card.get("processo") or {})
        if card.get("conciliacao_remessa_id"):
            card["detalhe_dom_id"] = str(
                card["conciliacao_remessa_id"]
            )
        else:
            identidade_cogestao = "|".join((
                str(processo.get("numero_processo") or "")
                .strip()
                .casefold(),
                str(card.get("numero_protocolo") or "")
                .strip()
                .casefold(),
                str(card.get("cd_remessa") or "sem-remessa"),
            ))
            identidade_hash = sha256(
                identidade_cogestao.encode("utf-8")
            ).hexdigest()[:12]
            card["detalhe_dom_id"] = (
                f"cogestao-{card.get('cd_remessa') or 'sem-remessa'}-"
                f"{identidade_hash}"
            )
        processo["data_abertura_formatada"] = format_api_date(
            processo.get("data_abertura")
        )
        card["processo"] = processo
        fiscal = dict(card.get("fiscal") or {})
        fiscal["data_emissao_formatada"] = format_api_date(
            fiscal.get("data_emissao")
        )
        card["fiscal"] = fiscal
        pacientes = []
        atendimentos_paciente = []
        total_itens = 0
        for paciente_data in card.get("pacientes") or []:
            paciente = dict(paciente_data)
            itens = []
            atendimentos = {}
            ordem_atendimentos = []
            for item_data in paciente.get("itens") or []:
                item = dict(item_data)
                # A origem pode representar um lancamento enquanto a glosa
                # agrega varias linhas do demonstrativo. O payload precisa
                # comportar o total exibido, sem mudar o valor original na tela.
                item["valor_limite_tratativa"] = str(max(
                    Decimal(str(item.get("vl_total_conta") or 0)),
                    Decimal(str(item.get("valor_glosa") or 0)),
                ))
                registro_original = item.get("registro_glosa") or {}
                status_original = canonical_glosa_status(
                    registro_original
                )
                registro = _prepare_registro_glosa(
                    registro_original
                )
                registro_recusa = _prepare_registro_glosa(
                    item.get("registro_recusa")
                    or (
                        registro_original
                        if status_original == "true"
                        and registro_original.get("dt_recurso")
                        else {}
                    )
                )
                registro_acato = _prepare_registro_glosa(
                    item.get("registro_acato")
                    or (
                        registro_original
                        if status_original == "not"
                        and registro_original.get("dt_recurso")
                        else {}
                    )
                )
                registro["dt_pagamento_oculto"] = (
                    registro.get("dt_pagamento_input")
                    or registro.get("data_glosa_input")
                )
                item["registro_glosa"] = registro
                item["registro_recusa"] = registro_recusa
                item["registro_acato"] = registro_acato
                numero_lote = (
                    item.get("numero_lote")
                    or registro.get("numero_lote")
                    or ""
                )
                item["numero_lote"] = numero_lote
                item["lote_recusa"] = (
                    registro_recusa.get("numero_lote") or numero_lote
                )
                item["lote_acato"] = (
                    registro_acato.get("numero_lote") or numero_lote
                )
                item["recurso_preenchido"] = bool(
                    registro_recusa.get("id")
                    and registro_recusa.get("dt_recurso")
                )
                item["acato_preenchido"] = bool(
                    registro_acato.get("id")
                    and registro_acato.get("dt_recurso")
                )
                item["registro_glosa_id"] = registro.get("id")
                item["registro_glosa_status"] = canonical_glosa_status(registro)
                item["processo_origem"] = (
                    processo.get("numero_processo")
                    or registro.get("processo_controle_fatura_gab")
                    or item.get("processo_controle_fatura_gab")
                    or ""
                )
                # Maida imports carry a provisional "MAIDA-<lote>" process;
                # the user must type the real convênio process.
                item["processo_origem_provisorio"] = _processo_provisorio_maida(
                    item["processo_origem"]
                )
                if item["processo_origem_provisorio"]:
                    item["processo_origem"] = next(
                        (
                            str(valor).strip()
                            for valor in (
                                registro_recusa.get("processo_controle_fatura_gab"),
                                registro_acato.get("processo_controle_fatura_gab"),
                            )
                            if str(valor or "").strip()
                            and not _processo_provisorio_maida(valor)
                        ),
                        "",
                    )
                item["data_glosa_input"] = format_api_date_input(
                    item.get("data_glosa")
                )
                item["dt_pagamento_input"] = format_api_date_input(
                    item.get("dt_pagamento")
                )
                item["dt_alta_formatada"] = format_api_date(
                    item.get("dt_alta")
                )
                item["dt_lancamento_formatada"] = format_api_datetime(
                    item.get("dt_lancamento")
                )
                item["dt_atendimento_formatada"] = format_api_date(
                    item.get("dt_atendimento")
                )
                item["codigo_item"] = (
                    str(item.get("cd_tuss") or "").strip()
                    or str(item.get("cd_pro_fat") or "").strip()
                    or str(item.get("codigo_servico") or "").strip()
                )
                identidade_tratativa = "|".join((
                    str(item.get("demonstrativo_id_registro") or ""),
                    str(item.get("cd_remessa") or ""),
                    str(item.get("cd_atendimento") or ""),
                    str(item.get("cd_reg") or ""),
                    str(item.get("cd_lancamento") or ""),
                    str(item.get("motivo_glosa_codigo") or ""),
                ))
                item["tratativa_dom_id"] = (
                    "follow-up-treatment-"
                    + sha256(
                        identidade_tratativa.encode("utf-8")
                    ).hexdigest()[:16]
                )
                itens.append(item)
                atendimento_key = (
                    item.get("cd_atendimento") or 0,
                    item.get("dt_atendimento") or "",
                    item.get("dt_alta") or "",
                    item.get("tp_atendimento") or "",
                )
                if atendimento_key not in atendimentos:
                    atendimentos[atendimento_key] = {
                        "codigo_paciente": paciente.get("codigo_paciente"),
                        "nm_paciente": paciente.get("nm_paciente"),
                        "cd_atendimento": item.get("cd_atendimento") or 0,
                        "tp_atendimento": item.get("tp_atendimento"),
                        "dt_atendimento_formatada": item.get(
                            "dt_atendimento_formatada"
                        ),
                        "dt_alta_formatada": item.get("dt_alta_formatada"),
                        "nm_convenio": item.get("nm_convenio"),
                        "grupos_procedimento_map": {},
                        "ordem_grupos_procedimento": [],
                        "total_itens": 0,
                        "total_recursos": 0,
                        "total_acatos": 0,
                        "ids_recursos": [],
                        "ids_acatos": [],
                        "estado_dom_id": (
                            f"{card['detalhe_dom_id']}-atendimento-"
                            f"{len(ordem_atendimentos) + 1}"
                        ),
                    }
                    ordem_atendimentos.append(atendimento_key)
                atendimento = atendimentos[atendimento_key]
                grupo_key = (
                    item.get("cd_gru_fat") or 0,
                    item.get("ds_gru_fat") or "Grupo não informado",
                )
                if grupo_key not in atendimento["grupos_procedimento_map"]:
                    atendimento["grupos_procedimento_map"][grupo_key] = {
                        "cd_gru_fat": grupo_key[0],
                        "ds_gru_fat": grupo_key[1],
                        "itens": [],
                    }
                    atendimento["ordem_grupos_procedimento"].append(grupo_key)
                atendimento["grupos_procedimento_map"][grupo_key][
                    "itens"
                ].append(item)
                atendimento["total_itens"] += 1
                if item["recurso_preenchido"]:
                    atendimento["total_recursos"] += 1
                    atendimento["ids_recursos"].append(
                        item["registro_recusa"]["id"]
                    )
                if item["acato_preenchido"]:
                    atendimento["total_acatos"] += 1
                    atendimento["ids_acatos"].append(
                        item["registro_acato"]["id"]
                    )
            atendimentos_preparados = []
            for atendimento_key in ordem_atendimentos:
                atendimento = atendimentos[atendimento_key]
                grupos_procedimento = []
                for grupo_key in atendimento.pop(
                    "ordem_grupos_procedimento"
                ):
                    grupo = atendimento["grupos_procedimento_map"][grupo_key]
                    grupo["total_itens"] = len(grupo["itens"])
                    grupos_procedimento.append(grupo)
                atendimento.pop("grupos_procedimento_map")
                atendimento["grupos_procedimento"] = grupos_procedimento
                atendimento["total_grupos"] = len(grupos_procedimento)
                atendimentos_preparados.append(atendimento)
                atendimentos_paciente.append(atendimento)
            paciente["itens"] = itens
            paciente["atendimentos"] = atendimentos_preparados
            paciente["total_atendimentos"] = len(atendimentos_preparados)
            paciente["total_itens"] = len(itens)
            total_itens += len(itens)
            pacientes.append(paciente)
        card["pacientes"] = pacientes
        card["atendimentos_paciente"] = atendimentos_paciente
        card["total_pacientes"] = len(pacientes)
        card["total_itens"] = total_itens
        prepared_cards.append(card)
    return prepared_cards


def group_follow_up_glosas_by_process(cards):
    grouped = {}
    order = []
    for card in cards:
        processo = dict(card.get("processo") or {})
        numero_processo = str(
            processo.get("numero_processo") or ""
        ).strip()
        if numero_processo and processo.get("origem"):
            # Payer demonstrativos never merge with an internal process.
            key = f"{processo['origem']}:{numero_processo.casefold()}"
            if processo.get("exibicao"):
                # Petrobras: one card per LOTE/PROT. of the demonstrativo.
                key += f":{str(processo['exibicao']).casefold()}"
        elif numero_processo:
            key = f"processo:{numero_processo.casefold()}"
        elif card.get("conciliacao_remessa_id") is not None:
            key = f"remessa:{card['conciliacao_remessa_id']}"
        else:
            # Cards analíticos (Maida/ISSEC) não possuem vínculo com a
            # conciliação. A API os pagina individualmente por remessa;
            # repetir ``remessa:None`` aqui colapsava todos eles em um card.
            key = f"remessa-cogestao:{card.get('cd_remessa')}"
        if key not in grouped:
            grouped[key] = {
                "processo": processo,
                "convenio": "-",
                "valor_total": 0.0,
                "valor_glosado": 0.0,
                "valor_total_tratado": 0.0,
                "valor_glosa_pendente": 0.0,
                "possui_recurso": False,
                "remessas": [],
            }
            order.append(key)

        group = grouped[key]
        group["remessas"].append(card)
        group["valor_total"] += as_float_or_zero(card.get("valor_itens"))
        group["valor_glosado"] += as_float_or_zero(card.get("valor_glosado"))
        group["valor_total_tratado"] += as_float_or_zero(
            card.get("valor_total_tratado")
        )
        group["valor_glosa_pendente"] += as_float_or_zero(
            card.get("valor_glosa_pendente")
        )
        group["possui_recurso"] = (
            group["possui_recurso"] or bool(card.get("possui_recurso"))
        )

    process_groups = []
    for key in order:
        group = grouped[key]
        group["remessas"].sort(
            key=lambda card: str(card.get("data_competencia") or ""),
            reverse=True,
        )
        group["convenio"] = unique_join(
            card.get("convenio") for card in group["remessas"]
        )
        group["competencia_producao"] = unique_join(
            card.get("data_competencia_formatada")
            for card in group["remessas"]
        )
        group["total_remessas"] = len(group["remessas"])
        process_groups.append(group)
    process_groups.sort(
        key=lambda group: max(
            (
                str(card.get("data_competencia") or "")
                for card in group["remessas"]
            ),
            default="",
        ),
        reverse=True,
    )
    return process_groups


def normalize_flag(value):
    return str(value or "").strip().lower()


def is_active_registro(registro):
    return normalize_flag(registro.get("sn_ativo")) in {"true", "sim", "s", "1"}


def is_recurso_registro(registro):
    return normalize_flag(registro.get("sn_glosado")) in {"true", "sim", "s", "1"}


def has_internal_treatment(registro):
    return bool(registro.get("dt_recurso"))


def is_pending_conciliation_registro(registro):
    valor_pendente = registro.get("valor_indicador")
    if valor_pendente in (None, ""):
        valor_pendente = registro.get("valor_glosa_pendente")
    return bool(
        registro.get("conciliacao_remessa_id")
        and not has_internal_treatment(registro)
        and as_float_or_zero(valor_pendente) > 0
    )


def is_acato_registro(registro):
    return normalize_flag(registro.get("sn_glosado")) in {
        "not",
        "false",
        "não",
        "nao",
        "n",
        "0",
    }


def possui_recebimento_registro(registro):
    return bool(
        registro.get("dt_recebimento")
        and as_float_or_zero(registro.get("valor_recebido")) > 0
        and as_float_or_zero(registro.get("qtd_recebida")) > 0
    )


def valor_em_aberto_registro(registro):
    valor_recursado = as_float_or_zero(
        registro.get("valor_recurso")
        if registro.get("valor_recurso") not in (None, "")
        else registro_valor_glosado(registro)
    )
    valor_recebido = (
        as_float_or_zero(registro.get("valor_recebido"))
        if possui_recebimento_registro(registro)
        else 0
    )
    return max(valor_recursado - valor_recebido, 0)


def is_recebido_registro(registro):
    return possui_recebimento_registro(registro)


def is_recebimento_integral_registro(registro):
    return bool(
        is_recebido_registro(registro)
        and valor_em_aberto_registro(registro) <= 0.005
    )


def is_recebimento_parcial_registro(registro):
    return bool(
        is_recebido_registro(registro)
        and valor_em_aberto_registro(registro) > 0.005
    )


def registro_valor_glosado(registro):
    return as_float_or_zero(
        registro.get("valor_indicador")
        if registro.get("valor_indicador") not in (None, "")
        else registro.get("valor_recursado")
        if registro.get("valor_recursado") not in (None, "")
        else registro.get("valor_glosado")
        if registro.get("valor_glosado") not in (None, "")
        else registro.get("valor")
    )


def percent_value(part, total):
    if not total:
        return 0
    return round((part / total) * 100, 1)


def percent_int(part, total):
    if not total:
        return 0
    return max(min(round((part / total) * 100), 100), 0)


def aging_days(registro):
    reference = (
        parse_api_date(registro.get("data_glosa"))
        or parse_api_date(registro.get("data_criacao"))
        or date.today()
    )
    return max((date.today() - reference).days, 0)


def aging_bucket_key(days):
    if days <= 5:
        return "0_5"
    if days <= 10:
        return "6_10"
    if days <= 15:
        return "11_15"
    if days <= 30:
        return "16_30"
    if days <= 60:
        return "31_60"
    return "mais_60"


AGING_BUCKETS = {
    "0_5": "0 a 5 dias",
    "6_10": "6 a 10 dias",
    "11_15": "11 a 15 dias",
    "16_30": "16 a 30 dias",
    "31_60": "31 a 60 dias",
    "mais_60": "Acima de 60 dias",
}


def month_key(value):
    parsed = parse_api_date(value)
    if not parsed:
        return "Sem data"
    return parsed.strftime("%Y-%m")


def month_label(key):
    if key == "Sem data":
        return key
    try:
        return datetime.strptime(key, "%Y-%m").strftime("%m/%Y")
    except ValueError:
        return key


def normalize_motivo_label(value):
    text = " ".join(str(value or "").strip().split())
    if not text:
        return "Não informado"

    parts = text.split(maxsplit=1)
    if len(parts) == 2:
        raw_code = parts[0].strip(":-–—")
        if any(char.isdigit() for char in raw_code) and len(raw_code) <= 12:
            return parts[1].strip(":-–— ") or text
    return text


def enrich_dashboard_motivos_glosa(registros, tiss_rows):
    termos_por_codigo = {
        str(item.get("codigo_termo") or "").strip(): " ".join(
            str(item.get("termo") or "").strip().split()
        )
        for item in (tiss_rows or [])
        if item.get("codigo_termo") and item.get("termo")
    }
    enriched = []
    for registro in registros:
        item = dict(registro)
        motivo = " ".join(str(item.get("motivo_glosa") or "").strip().split())
        codigo = motivo.split(maxsplit=1)[0].strip(":-–—") if motivo else ""
        descricao = termos_por_codigo.get(codigo)
        if descricao:
            item["motivo_glosa"] = f"{codigo} - {descricao}"
        enriched.append(item)
    return enriched


def period_month_keys(period_start=None, period_end=None):
    end_date = parse_api_date(period_end) or date.today()
    start_date = parse_api_date(period_start) or subtract_months(
        end_date,
        DEFAULT_DASHBOARD_PERIOD_MONTHS - 1,
    )
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    return month_keys_between(start_date, end_date)


def period_label_from_month_keys(month_keys):
    if not month_keys:
        return "Sem período"
    if len(month_keys) == 1:
        return month_label(month_keys[0])
    return f"{month_label(month_keys[0])} a {month_label(month_keys[-1])}"


def build_motivos_indicators(rows, series_limit=5, period_start=None, period_end=None):
    motivo_groups = {}
    for registro in rows:
        label = normalize_motivo_label(registro.get("motivo_glosa"))
        current = motivo_groups.setdefault(label, {"label": label, "count": 0, "value": 0})
        current["count"] += 1
        current["value"] += registro_valor_glosado(registro)

    sorted_pareto_items = sorted(
        motivo_groups.values(),
        key=lambda item: (item["value"], item["count"]),
        reverse=True,
    )
    total_value = sum(item["value"] for item in motivo_groups.values())
    pareto_items = []
    priority_value = 0
    for item in sorted_pareto_items:
        pareto_items.append(dict(item))
        priority_value += item["value"]
        if percent_value(priority_value, total_value) >= 80:
            break

    remaining_items = sorted_pareto_items[len(pareto_items):]
    if remaining_items:
        other_value = sum(item["value"] for item in remaining_items)
        other_details = [
            (
                f"{item['label']}: "
                f"{percent_value(item['value'], total_value)}%"
            )
            for item in remaining_items
        ]
        pareto_items.append(
            {
                "label": "Outros",
                "count": sum(item["count"] for item in remaining_items),
                "value": other_value,
                "is_other": True,
                "tooltip": "Outros motivos:\n" + "\n".join(other_details),
            }
        )

    max_value = max((item["value"] for item in pareto_items), default=0)
    accumulated = 0
    pareto = []
    pareto_cut_index = None
    for index, item in enumerate(pareto_items, start=1):
        accumulated += item["value"]
        accumulated_pct = percent_value(accumulated, total_value)
        if pareto_cut_index is None and accumulated_pct >= 80:
            pareto_cut_index = index
        pareto.append(
            {
                "label": item["label"],
                "count": item["count"],
                "value": item["value"],
                "value_formatado": format_brl_input(item["value"]),
                "bar_width": percent_value(item["value"], max_value),
                "bar_height": percent_int(item["value"], max_value),
                "share_pct": percent_value(item["value"], total_value),
                "accumulated_pct": accumulated_pct,
                "marker_left": percent_int(accumulated_pct, 100),
                "is_cut": pareto_cut_index == index,
                "is_other": item.get("is_other", False),
                "tooltip": item.get("tooltip", item["label"]),
            }
        )
    point_count = max(len(pareto) - 1, 1)
    pareto_line_points = " ".join(
        f"{round((index / point_count) * 100, 2)},{round(92 - (item['accumulated_pct'] * 0.84), 2)}"
        for index, item in enumerate(pareto)
    )
    pareto_cut_left = (
        round(((pareto_cut_index - 1) / point_count) * 100, 2)
        if pareto_cut_index
        else None
    )
    pareto_cut_left_css = (
        f"{pareto_cut_left:.2f}"
        if pareto_cut_left is not None
        else ""
    )
    line_points = [
        (
            round((index / point_count) * 100, 2),
            round(92 - (item["accumulated_pct"] * 0.84), 2),
        )
        for index, item in enumerate(pareto)
    ]
    pareto_accumulated_labels = []
    for index, item in enumerate(pareto):
        left = round(((index + 1) / max(len(pareto), 1)) * 100, 2)
        top = line_points[-1][1] if line_points else 0
        for point_index, (x1, y1) in enumerate(line_points[:-1]):
            x2, y2 = line_points[point_index + 1]
            if x1 <= left <= x2:
                ratio = (left - x1) / max(x2 - x1, 1)
                top = round(y1 + ((y2 - y1) * ratio), 2)
                break
        pareto_accumulated_labels.append(
            {
                "left": left,
                "top": top,
                "left_css": f"{left:.2f}",
                "top_css": f"{top:.2f}",
                "value": item["accumulated_pct"],
            }
        )

    top_series_labels = [
        item["label"]
        for item in sorted(
            motivo_groups.values(),
            key=lambda item: (item["count"], item["value"]),
            reverse=True,
        )[:series_limit]
    ]

    month_keys = period_month_keys(period_start, period_end)
    monthly = {
        label: {key: 0 for key in month_keys}
        for label in top_series_labels
    }
    for registro in rows:
        label = normalize_motivo_label(registro.get("motivo_glosa"))
        if label not in monthly:
            continue
        key = month_key(registro.get("data_glosa"))
        if key in monthly[label]:
            monthly[label][key] += 1

    max_count = max(
        (count for counts in monthly.values() for count in counts.values()),
        default=0,
    )
    colors = ["#1f6f86", "#d58a22", "#2f8a5f", "#8069a8", "#c56d86"]
    divisor = max(max_count, 1)
    y_ticks = [
        max_count,
        round(max_count * 0.75),
        round(max_count * 0.5),
        round(max_count * 0.25),
        0,
    ]
    series = []
    point_count = max(len(month_keys) - 1, 1)
    for index, label in enumerate(top_series_labels):
        points = []
        values = []
        for month_index, key in enumerate(month_keys):
            count = monthly[label][key]
            x = round(4 + ((month_index / point_count) * 92), 2)
            y = round(92 - ((count / divisor) * 76), 2)
            points.append(f"{x},{y}")
            values.append(
                {
                    "label": month_label(key),
                    "count": count,
                    "x": f"{x:.2f}",
                    "y": f"{y:.2f}",
                }
            )
        series.append(
            {
                "label": label,
                "color": colors[index % len(colors)],
                "points": " ".join(points),
                "values": values,
                "total": sum(item["count"] for item in values),
            }
        )

    return {
        "pareto": pareto,
        "pareto_line_points": pareto_line_points,
        "pareto_cut_left": pareto_cut_left,
        "pareto_cut_left_css": pareto_cut_left_css,
        "pareto_accumulated_labels": pareto_accumulated_labels,
        "pareto_total_formatado": format_brl_input(total_value),
        "pareto_cut_index": pareto_cut_index or 0,
        "pareto_count": len(pareto),
        "months": [month_label(key) for key in month_keys],
        "month_count": len(month_keys),
        "period_label": period_label_from_month_keys(month_keys),
        "series": series,
        "max_count": max_count,
        "y_ticks": y_ticks,
    }


def recovery_tooltip_lines(item, group_label):
    return "\n".join(
        [
            f"{group_label}: {item['label']}",
            f"Valor recursado: {item['valor_recursado_formatado']}",
            f"Valor recuperado: {item['valor_recuperado_formatado']}",
            (
                "Taxa Eficiência Op. "
                f"(vl. recuperado / vl. recursado): "
                f"{item['taxa_sucesso_recurso']}%"
            ),
            f"Quantidade recursada: {item['qtd_recursos']}",
            f"Quantidade recuperada: {item['qtd_recuperados']}",
        ]
    )


def build_recovery_group(rows, key_name, label_normalizer=None):
    groups = {}
    for registro in rows:
        raw_label = registro.get(key_name)
        label = (
            label_normalizer(raw_label)
            if label_normalizer
            else (raw_label or "Não informado")
        )
        current = groups.setdefault(
            label,
            {
                "label": label,
                "qtd_glosas": 0,
                "valor_glosado_total": 0,
                "valor_recursado": 0,
                "valor_recuperado": 0,
                "qtd_recursos": 0,
                "qtd_recuperados": 0,
                "qtd_acatos": 0,
            },
        )
        current["qtd_glosas"] += 1
        current["valor_glosado_total"] += registro_valor_glosado(registro)
        if is_recebido_registro(registro):
            current["valor_recuperado"] += as_float_or_zero(registro.get("valor_recebido"))
        if is_recurso_registro(registro):
            current["qtd_recursos"] += 1
            current["valor_recursado"] += registro_valor_glosado(registro)
            if is_recebido_registro(registro):
                current["qtd_recuperados"] += 1
        elif is_acato_registro(registro):
            current["qtd_acatos"] += 1

    for item in groups.values():
        item["taxa_recuperacao"] = percent_value(
            item["valor_recuperado"],
            item["valor_glosado_total"],
        )
        item["taxa_sucesso_recurso"] = percent_value(
            item["valor_recuperado"],
            item["valor_recursado"],
        )
        item["valor_glosado_total_formatado"] = format_brl_input(
            item["valor_glosado_total"]
        )
        item["valor_recursado_formatado"] = format_brl_input(
            item["valor_recursado"]
        )
        item["valor_recuperado_formatado"] = format_brl_input(
            item["valor_recuperado"]
        )
    return list(groups.values())


def classify_recovery_quadrant(item, media_valor_glosado, media_taxa_recuperacao):
    high_value = item["valor_glosado_total"] > media_valor_glosado
    high_recovery = item["taxa_recuperacao"] > media_taxa_recuperacao
    if high_value and high_recovery:
        return {
            "key": "excelente",
            "label": "Excelente",
            "description": "alto valor glosado e alta recuperação",
        }
    if high_value and not high_recovery:
        return {
            "key": "prioridade",
            "label": "Prioridade Máxima",
            "description": "alto valor glosado e baixa recuperação",
        }
    if not high_value and high_recovery:
        return {
            "key": "baixa",
            "label": "Baixa Prioridade",
            "description": "boa recuperação com menor impacto financeiro",
        }
    return {
        "key": "pouco",
        "label": "Pouco Relevante",
        "description": "menor valor glosado e baixa recuperação",
    }


def recovery_plot_position(value, total, start=8, end=92):
    return start + ((percent_value(value, total) / 100) * (end - start))


def recovery_log_position(value, max_value, start=10, end=90):
    if value <= 0 or max_value <= 0:
        return start
    return start + ((log10(value + 1) / log10(max_value + 1)) * (end - start))


def format_css_number(value):
    return f"{value:.2f}"


def build_recuperacao_indicators(rows, period_start=None, period_end=None):
    recovery_rows = [
        registro
        for registro in rows
        if is_active_registro(registro)
        and is_recurso_registro(registro)
        and has_internal_treatment(registro)
        and registro_valor_glosado(registro) > 0
    ]

    motivo_groups = build_recovery_group(
        recovery_rows,
        "motivo_glosa",
        normalize_motivo_label,
    )
    media_valor_glosado = (
        sum(item["valor_glosado_total"] for item in motivo_groups) / len(motivo_groups)
        if motivo_groups
        else 0
    )
    media_taxa_recuperacao = (
        sum(item["taxa_recuperacao"] for item in motivo_groups) / len(motivo_groups)
        if motivo_groups
        else 0
    )
    max_valor_glosado = max(
        (item["valor_glosado_total"] for item in motivo_groups),
        default=0,
    )
    max_valor_recuperado = max(
        (item["valor_recuperado"] for item in motivo_groups),
        default=0,
    )
    max_taxa_recuperacao = 100

    scatter = sorted(
        motivo_groups,
        key=lambda item: (item["valor_glosado_total"], item["valor_recuperado"]),
        reverse=True,
    )
    jitter_steps = (-3, -1.5, 0, 1.5, 3)
    for index, item in enumerate(scatter):
        quadrant = classify_recovery_quadrant(
            item,
            media_valor_glosado,
            media_taxa_recuperacao,
        )
        item["quadrant_key"] = quadrant["key"]
        item["quadrant_label"] = quadrant["label"]
        item["quadrant_description"] = quadrant["description"]
        x_pct = recovery_log_position(
            item["valor_glosado_total"],
            max_valor_glosado,
            12,
            88,
        )
        y_pct = 100 - recovery_plot_position(
            min(item["taxa_recuperacao"], 100),
            max_taxa_recuperacao,
            16,
            84,
        )
        item["x_pct"] = min(max(x_pct + jitter_steps[index % len(jitter_steps)], 10), 90)
        item["y_pct"] = min(
            max(y_pct + jitter_steps[(index // len(jitter_steps)) % len(jitter_steps)], 14),
            86,
        )
        item["x_pct_css"] = format_css_number(item["x_pct"])
        item["y_pct_css"] = format_css_number(item["y_pct"])
        item["bubble_size"] = 18 + round(
            percent_value(item["valor_recuperado"], max_valor_recuperado) * 0.22
        )
        item["valor_glosado_compacto"] = format_brl_compact(
            item["valor_glosado_total"]
        )
        item["short_label"] = item["label"]
        item["label_side"] = "left" if item["x_pct"] >= 74 else "right"
        item["label_flow"] = "down" if item["y_pct"] <= 24 else "up"
        item["tooltip"] = recovery_tooltip_lines(item, "Motivo da glosa")

    convenio_groups = build_recovery_group(recovery_rows, "convenio")
    convenio_valor = sorted(
        convenio_groups,
        key=lambda item: (item["valor_recuperado"], item["valor_glosado_total"]),
        reverse=True,
    )
    convenio_recursado = sorted(
        convenio_groups,
        key=lambda item: (item["valor_recursado"], item["qtd_recursos"]),
        reverse=True,
    )
    convenio_sucesso = sorted(
        convenio_groups,
        key=lambda item: (
            item["taxa_sucesso_recurso"],
            item["qtd_recuperados"],
        ),
        reverse=True,
    )
    max_convenio_valor = max(
        (item["valor_recuperado"] for item in convenio_valor),
        default=0,
    )
    max_convenio_recursado = max(
        (item["valor_recursado"] for item in convenio_recursado),
        default=0,
    )
    for item in convenio_valor:
        item["value_bar_width"] = percent_int(
            item["valor_recuperado"],
            max_convenio_valor,
        )
        item["tooltip"] = recovery_tooltip_lines(item, "Convênio")
    for item in convenio_recursado:
        item["resource_bar_width"] = percent_int(
            item["valor_recursado"],
            max_convenio_recursado,
        )
        item["tooltip"] = recovery_tooltip_lines(item, "Convênio")
    for item in convenio_sucesso:
        item["success_bar_width"] = percent_int(
            item["taxa_sucesso_recurso"],
            100,
        )
        item["tooltip"] = recovery_tooltip_lines(item, "Convênio")

    recovery_month_keys = period_month_keys(period_start, period_end)
    recovery_monthly = {
        key: {
            "label": month_label(key),
            "valor_recursado": 0,
            "valor_recuperado": 0,
            "qtd_recursada": 0,
            "qtd_recuperada": 0,
        }
        for key in recovery_month_keys
    }
    for registro in recovery_rows:
        key = month_key(registro.get("data_glosa"))
        if key not in recovery_monthly:
            continue
        current = recovery_monthly[key]
        current["valor_recursado"] += registro_valor_glosado(registro)
        current["qtd_recursada"] += 1
        if is_recebido_registro(registro):
            current["valor_recuperado"] += as_float_or_zero(
                registro.get("valor_recebido")
            )
            current["qtd_recuperada"] += 1

    max_monthly_value = max(
        (
            max(item["valor_recursado"], item["valor_recuperado"])
            for item in recovery_monthly.values()
        ),
        default=0,
    )
    monthly_divisor = max(max_monthly_value, 1)
    monthly_point_count = max(len(recovery_month_keys) - 1, 1)
    recursado_points = []
    recuperado_points = []
    sucesso_points = []
    recovery_monthly_points = []
    for index, key in enumerate(recovery_month_keys):
        item = recovery_monthly[key]
        taxa_sucesso = percent_value(
            item["valor_recuperado"],
            item["valor_recursado"],
        )
        x = round(4 + ((index / monthly_point_count) * 92), 2)
        recursado_y = round(
            92
            - recovery_log_position(
                item["valor_recursado"],
                monthly_divisor,
                0,
                76,
            ),
            2,
        )
        recuperado_y = round(
            92
            - recovery_log_position(
                item["valor_recuperado"],
                monthly_divisor,
                0,
                76,
            ),
            2,
        )
        sucesso_y = round(92 - ((min(taxa_sucesso, 100) / 100) * 76), 2)
        recursado_points.append(f"{x},{recursado_y}")
        recuperado_points.append(f"{x},{recuperado_y}")
        sucesso_points.append(f"{x},{sucesso_y}")
        recovery_monthly_points.append(
            {
                **item,
                "taxa_sucesso": taxa_sucesso,
                "valor_recursado_formatado": format_brl_input(
                    item["valor_recursado"]
                ),
                "valor_recuperado_formatado": format_brl_input(
                    item["valor_recuperado"]
                ),
                "x": format_css_number(x),
                "recursado_y": format_css_number(recursado_y),
                "recuperado_y": format_css_number(recuperado_y),
                "sucesso_y": format_css_number(sucesso_y),
            }
        )

    total_monthly_recursado = sum(
        item["valor_recursado"] for item in recovery_monthly.values()
    )
    total_monthly_recuperado = sum(
        item["valor_recuperado"] for item in recovery_monthly.values()
    )
    recovery_extrema = []
    extrema_series = (
        (
            "recursado",
            "valor_recursado",
            "recursado_y",
            lambda value: format_brl_compact(value),
        ),
        (
            "recuperado",
            "valor_recuperado",
            "recuperado_y",
            lambda value: format_brl_compact(value),
        ),
        (
            "sucesso",
            "taxa_sucesso",
            "sucesso_y",
            lambda value: f"{value}%",
        ),
    )
    for series_key, value_key, y_key, label_formatter in extrema_series:
        if not recovery_monthly_points:
            continue
        valid_indexes = [
            index
            for index, point in enumerate(recovery_monthly_points)
            if point["qtd_recursada"] > 0
        ]
        if not valid_indexes:
            continue
        indexes = {
            min(
                valid_indexes,
                key=lambda index: recovery_monthly_points[index][value_key],
            ),
            max(
                valid_indexes,
                key=lambda index: recovery_monthly_points[index][value_key],
            ),
        }
        for index in sorted(indexes):
            point = recovery_monthly_points[index]
            recovery_extrema.append(
                {
                    "series": series_key,
                    "x": point["x"],
                    "y": point[y_key],
                    "label": label_formatter(point[value_key]),
                    "label_flow": "down"
                    if float(point[y_key]) <= 24
                    else "up",
                    "month": point["label"],
                    "valor_recursado_formatado": point[
                        "valor_recursado_formatado"
                    ],
                    "valor_recuperado_formatado": point[
                        "valor_recuperado_formatado"
                    ],
                    "taxa_sucesso": point["taxa_sucesso"],
                    "qtd_recursada": point["qtd_recursada"],
                    "qtd_recuperada": point["qtd_recuperada"],
                }
            )
    recovery_monthly_indicators = {
        "months": [month_label(key) for key in recovery_month_keys],
        "month_count": len(recovery_month_keys),
        "period_label": period_label_from_month_keys(recovery_month_keys),
        "points": recovery_monthly_points,
        "recursado_points": " ".join(recursado_points),
        "recuperado_points": " ".join(recuperado_points),
        "sucesso_points": " ".join(sucesso_points),
        "extrema": recovery_extrema,
        "value_ticks": [
            {
                "label": format_brl_compact(
                    ((max_monthly_value + 1) ** fraction) - 1
                ),
                "y": format_css_number(92 - (fraction * 76)),
            }
            for fraction in (1, 0.75, 0.5, 0.25, 0)
        ],
        "rate_ticks": [
            {
                "label": f"{rate}%",
                "y": format_css_number(92 - ((rate / 100) * 76)),
            }
            for rate in (100, 75, 50, 25, 0)
        ],
        "total_recursado_formatado": format_brl_input(total_monthly_recursado),
        "total_recuperado_formatado": format_brl_input(total_monthly_recuperado),
        "taxa_sucesso": percent_value(
            total_monthly_recuperado,
            total_monthly_recursado,
        ),
    }

    media_valor_glosado_pct = recovery_log_position(
        media_valor_glosado,
        max_valor_glosado,
        12,
        88,
    )
    media_taxa_recuperacao_y_pct = 100 - recovery_plot_position(
        min(media_taxa_recuperacao, 100),
        max_taxa_recuperacao,
        16,
        84,
    )

    return {
        "tem_dados": bool(recovery_rows),
        "scatter": scatter,
        "convenio_valor": convenio_valor,
        "convenio_recursado": convenio_recursado,
        "convenio_sucesso": convenio_sucesso,
        "mensal": recovery_monthly_indicators,
        "media_valor_glosado": media_valor_glosado,
        "media_valor_glosado_formatado": format_brl_input(media_valor_glosado),
        "media_taxa_recuperacao": round(media_taxa_recuperacao, 1),
        "media_valor_glosado_pct": format_css_number(media_valor_glosado_pct),
        "media_taxa_recuperacao_y_pct": format_css_number(
            media_taxa_recuperacao_y_pct
        ),
        "x_ticks": [
            {
                "label": format_brl_compact(
                    ((max_valor_glosado + 1) ** fraction) - 1
                ),
                "left": format_css_number(12 + (fraction * 76)),
            }
            for fraction in (0, 0.2, 0.4, 0.6, 0.8, 1)
        ],
        "y_ticks": [
            {"label": "100%", "top": 16},
            {"label": "75%", "top": 33},
            {"label": "50%", "top": 50},
            {"label": "25%", "top": 67},
            {"label": "0%", "top": 84},
        ],
        "total_motivos": len(scatter),
        "scatter_default_limit": min(len(scatter), 12),
        "scatter_max_limit": len(scatter),
        "total_convenios": len(convenio_groups),
    }


def geral_empty_month(key):
    return {
        "label": month_label(key),
        "fatura": 0,
        "glosa": 0,
        "recursado": 0,
        "acato": 0,
        "recuperado": 0,
        "qtd": 0,
        "qtd_acatos": 0,
        "convenios": {},
        "motivos": {},
    }


def geral_metric_points(month_items, value_key):
    point_count = max(len(month_items) - 1, 1)
    points = []
    values = []
    for index, item in enumerate(month_items):
        value = item[value_key]
        x = round(4 + ((index / point_count) * 92), 2)
        y = round(92 - ((min(value, 100) / 100) * 76), 2)
        points.append(f"{x},{y}")
        values.append(
            {
                "x": format_css_number(x),
                "y": format_css_number(y),
                "value": value,
                "label": item["label"],
                "motivos_tooltip": item.get("motivos_tooltip", ""),
            }
        )
    return " ".join(points), values


def funnel_rendered_height(stage_height):
    return max(74, min(stage_height + 34, 152))


def funnel_connector_path(from_height, to_height, width=112):
    connector_height = max(from_height, to_height)
    center = connector_height / 2
    from_top = center - (from_height / 2)
    from_bottom = center + (from_height / 2)
    to_top = center - (to_height / 2)
    to_bottom = center + (to_height / 2)
    c1 = round(width * 0.25, 1)
    c2 = round(width * 0.72, 1)
    values = {
        "width": width,
        "from_top": round(from_top, 1),
        "from_bottom": round(from_bottom, 1),
        "to_top": round(to_top, 1),
        "to_bottom": round(to_bottom, 1),
        "c1": c1,
        "c2": c2,
    }
    return {
        "height": round(connector_height, 1),
        "path": (
            "M 0 {from_top} "
            "C {c1} {from_top}, {c1} {to_top}, {c2} {to_top} "
            "C {width} {to_top}, {width} {to_top}, {width} {to_top} "
            "L {width} {to_bottom} "
            "C {width} {to_bottom}, {width} {to_bottom}, {c2} {to_bottom} "
            "C {c1} {to_bottom}, {c1} {from_bottom}, 0 {from_bottom} "
            "Z"
        ).format(**values),
    }


def build_geral_indicators(
    rows,
    period_start=None,
    period_end=None,
    follow_up_cards=None,
):
    month_keys = period_month_keys(period_start, period_end)
    monthly = {key: geral_empty_month(key) for key in month_keys}
    convenio_groups = {}

    for registro in rows:
        convenio = registro.get("convenio") or "Não informado"
        fatura = as_float_or_zero(registro.get("valor"))
        glosa = registro_valor_glosado(registro)
        recursado = (
            glosa
            if has_internal_treatment(registro)
            and is_recurso_registro(registro)
            else 0
        )
        acato = (
            glosa
            if has_internal_treatment(registro)
            and is_acato_registro(registro)
            else 0
        )
        recuperado = (
            as_float_or_zero(registro.get("valor_recebido"))
            if is_recebido_registro(registro)
            else 0
        )
        motivo = normalize_motivo_label(registro.get("motivo_glosa"))

        current = convenio_groups.setdefault(
            convenio,
            {
                "label": convenio,
                "fatura": 0,
                "glosa": 0,
                "recursado": 0,
                "sucesso": 0,
                "acato": 0,
                "recuperado": 0,
                "qtd": 0,
            },
        )
        current["fatura"] += fatura
        current["glosa"] += glosa
        current["recursado"] += recursado
        current["sucesso"] += recuperado if recursado and recuperado > 0 else 0
        current["acato"] += acato
        current["recuperado"] += recuperado
        current["qtd"] += 1

        key = month_key(registro.get("data_glosa"))
        if key not in monthly:
            continue
        month_item = monthly[key]
        month_item["fatura"] += fatura
        month_item["glosa"] += glosa
        month_item["recursado"] += recursado
        month_item["acato"] += acato
        month_item["recuperado"] += recuperado
        month_item["qtd"] += 1
        if acato:
            month_item["qtd_acatos"] += 1

        convenio_month = month_item["convenios"].setdefault(
            convenio,
            {
                "label": convenio,
                "fatura": 0,
                "glosa": 0,
                "recursado": 0,
                "acato": 0,
            },
        )
        convenio_month["fatura"] += fatura
        convenio_month["glosa"] += glosa
        convenio_month["recursado"] += recursado
        convenio_month["acato"] += acato

        if acato:
            motivo_month = month_item["motivos"].setdefault(
                motivo,
                {"label": motivo, "count": 0, "value": 0},
            )
            motivo_month["count"] += 1
            motivo_month["value"] += acato

    if follow_up_cards is not None:
        valores_follow_up = {}
        for card in follow_up_cards:
            convenio = card.get("convenio") or "Não informado"
            current = valores_follow_up.setdefault(
                convenio,
                {"fatura": 0, "glosa": 0, "qtd": 0},
            )
            current["fatura"] += as_float_or_zero(card.get("valor_itens"))
            current["glosa"] += as_float_or_zero(card.get("valor_glosado"))
            current["qtd"] += 1

        tratamentos_por_convenio = convenio_groups
        convenio_groups = {}
        for convenio, valores in valores_follow_up.items():
            tratamentos = tratamentos_por_convenio.get(convenio, {})
            convenio_groups[convenio] = {
                "label": convenio,
                "fatura": valores["fatura"],
                "glosa": valores["glosa"],
                "recursado": tratamentos.get("recursado", 0),
                "sucesso": tratamentos.get("sucesso", 0),
                "acato": tratamentos.get("acato", 0),
                "recuperado": tratamentos.get("recuperado", 0),
                "qtd": valores["qtd"],
            }

    totals = {
        "fatura": sum(item["fatura"] for item in convenio_groups.values()),
        "glosa": sum(item["glosa"] for item in convenio_groups.values()),
        "recursado": sum(item["recursado"] for item in convenio_groups.values()),
        "sucesso": sum(item["sucesso"] for item in convenio_groups.values()),
        "acato": sum(item["acato"] for item in convenio_groups.values()),
        "recuperado": sum(item["recuperado"] for item in convenio_groups.values()),
    }
    colors = [
        "#1f6f86",
        "#2f8a5f",
        "#d58a22",
        "#8069a8",
        "#c56d86",
        "#4f7fc4",
        "#8a6f2f",
    ]
    convenio_items = sorted(
        convenio_groups.values(),
        key=lambda item: (item["glosa"], item["fatura"]),
        reverse=True,
    )
    for index, item in enumerate(convenio_items, start=1):
        item["rank"] = index
        item["color"] = colors[(index - 1) % len(colors)]
        item["fatura_formatado"] = format_brl_input(item["fatura"])
        item["glosa_formatado"] = format_brl_input(item["glosa"])
        item["recursado_formatado"] = format_brl_input(item["recursado"])
        item["sucesso_formatado"] = format_brl_input(item["sucesso"])
        item["acato_formatado"] = format_brl_input(item["acato"])

    funnel_stages = [
        ("fatura", "1. Fatura Total", "", totals["fatura"]),
        ("glosa", "2. Valor Glosado", "Contestados pelos convênios", totals["glosa"]),
        ("recursado", "3. Recursos", "Valores recorridos", totals["recursado"]),
        ("sucesso", "4. Sucesso do Recurso", "Valores recuperados", totals["sucesso"]),
        ("acato", "5. Acatos (Perdas)", "Valores não recuperados", totals["acato"]),
    ]
    max_funnel = max((stage[3] for stage in funnel_stages), default=0)
    funnel = []
    stage_flow_colors = ["#2a8198", "#4f9bad", "#72aebb", "#66a984", "#778392"]
    funnel_value_lookup = {key: value for key, _label, _subtitle, value in funnel_stages}
    previous_value = None
    for index, (key, label, subtitle, value) in enumerate(funnel_stages):
        reference_key = "recursado" if key in {"sucesso", "acato"} else None
        reference_value = (
            funnel_value_lookup.get(reference_key, 0)
            if reference_key
            else previous_value
        )
        conversion = 100 if reference_value is None else percent_value(value, reference_value)
        drop = 0 if reference_value is None else max(reference_value - value, 0)
        drop_pct = 0 if reference_value is None else percent_value(drop, reference_value)
        height = 30 + round(percent_value(value, max_funnel) * 0.86)
        segments = []
        for convenio in convenio_items:
            segment_value = convenio[key]
            if segment_value <= 0:
                continue
            segments.append(
                {
                    "label": convenio["label"],
                    "rank": convenio["rank"],
                    "value": segment_value,
                    "value_formatado": format_brl_input(segment_value),
                    "share": percent_value(segment_value, value),
                    "width": percent_value(segment_value, value),
                    "color": convenio["color"],
                }
            )
        funnel.append(
            {
                "key": key,
                "label": label,
                "subtitle": subtitle,
                "reference_key": reference_key or "",
                "reference_label": "Recursos" if reference_key == "recursado" else "etapa anterior",
                "value": value,
                "value_formatado": format_brl_input(value),
                "share": percent_value(value, totals["fatura"]),
                "conversion": conversion,
                "drop": drop,
                "drop_formatado": format_brl_input(drop),
                "drop_pct": drop_pct,
                "width": max(percent_value(value, max_funnel), 3 if value else 0),
                "height": height,
                "rendered_height": funnel_rendered_height(height),
                "flow_color": stage_flow_colors[index],
                "segments": segments,
                "tooltip": "\n".join(
                    [
                        f"{label}: {format_brl_input(value)}",
                        f"Participação sobre fatura total: {percent_value(value, totals['fatura'])}%",
                    ]
                ),
            }
        )
        previous_value = value

    for index, item in enumerate(funnel):
        next_item = funnel[index + 1] if index + 1 < len(funnel) else None
        item["next_height"] = next_item["height"] if next_item else item["height"]
        item["connector_drop_pct"] = next_item["drop_pct"] if next_item else 0
        if next_item:
            connector = funnel_connector_path(
                item["rendered_height"],
                next_item["rendered_height"],
            )
            item["connector_height"] = connector["height"]
            item["connector_path"] = connector["path"]

    convenio_table = []
    for convenio in convenio_items:
        stages = []
        for key, label, _subtitle, value in funnel_stages:
            stage_value = convenio[key]
            stages.append(
                {
                    "key": key,
                    "label": label,
                    "value": stage_value,
                    "value_raw": format_css_number(stage_value),
                    "value_formatado": format_brl_input(stage_value),
                    "share": percent_value(stage_value, value),
                }
            )
        convenio_table.append(
            {
                "label": convenio["label"],
                "rank": convenio["rank"],
                "color": convenio["color"],
                "stages": stages,
            }
        )
    total_table = [
        {
            "key": key,
            "label": label,
            "value": value,
            "value_formatado": format_brl_input(value),
            "share": 100 if value else 0,
        }
        for key, label, _subtitle, value in funnel_stages
    ]

    month_items = []
    max_month_fatura = max((item["fatura"] for item in monthly.values()), default=0)
    for key in month_keys:
        item = monthly[key]
        convenio_segments = []
        tooltip_lines = [f"Competência: {item['label']}"]
        for convenio in convenio_items:
            convenio_item = item["convenios"].get(convenio["label"])
            if not convenio_item or convenio_item["fatura"] <= 0:
                continue
            convenio_segments.append(
                {
                    "label": convenio["label"],
                    "width": percent_value(convenio_item["fatura"], item["fatura"]),
                    "color": convenio["color"],
                }
            )
            tooltip_lines.extend(
                [
                    f"{convenio['label']}",
                    f"Faturamento: {format_brl_input(convenio_item['fatura'])}",
                    f"Glosa: {format_brl_input(convenio_item['glosa'])}",
                    f"Recursado: {format_brl_input(convenio_item['recursado'])}",
                    f"Acato: {format_brl_input(convenio_item['acato'])}",
                ]
            )
        item["fatura_formatado"] = format_brl_input(item["fatura"])
        item["glosa_formatado"] = format_brl_input(item["glosa"])
        item["recursado_formatado"] = format_brl_input(item["recursado"])
        item["acato_formatado"] = format_brl_input(item["acato"])
        item["bar_height"] = max(percent_value(item["fatura"], max_month_fatura), 2 if item["fatura"] else 0)
        item["segments"] = convenio_segments
        item["taxa_glosa"] = percent_value(item["glosa"], item["fatura"])
        item["indice_recuperacao"] = percent_value(item["recuperado"], item["glosa"])
        item["taxa_sucesso"] = percent_value(item["recuperado"], item["recursado"])
        item["taxa_acato"] = percent_value(item["acato"], item["glosa"])
        item["tooltip"] = "\n".join(tooltip_lines)
        item["motivos_tooltip"] = "\n".join(
            [f"Competência: {item['label']}"]
            + [
                (
                    f"{motivo['label']}: {motivo['count']} "
                    f"acato{'s' if motivo['count'] != 1 else ''} - "
                    f"{format_brl_input(motivo['value'])}"
                )
                for motivo in sorted(
                    item["motivos"].values(),
                    key=lambda motivo: (motivo["count"], motivo["value"]),
                    reverse=True,
                )[:6]
            ]
            + [
                f"Taxa de acato: {item['taxa_acato']}%",
                f"Taxa de sucesso: {item['taxa_sucesso']}%",
            ]
        )
        month_items.append(item)

    taxa_glosa_points, taxa_glosa_values = geral_metric_points(month_items, "taxa_glosa")
    indice_recuperacao_points, indice_recuperacao_values = geral_metric_points(
        month_items,
        "indice_recuperacao",
    )
    taxa_sucesso_points, taxa_sucesso_values = geral_metric_points(
        month_items,
        "taxa_sucesso",
    )
    taxa_acato_points, taxa_acato_values = geral_metric_points(month_items, "taxa_acato")

    return {
        "period_label": period_label_from_month_keys(month_keys),
        "months": [month_label(key) for key in month_keys],
        "month_count": len(month_keys),
        "funnel": funnel,
        "convenios": convenio_items,
        "convenio_table": convenio_table,
        "funnel_total_table": total_table,
        "funnel_default_limit": min(len(convenio_items), 10),
        "funnel_max_limit": len(convenio_items),
        "mensal": month_items,
        "taxa_glosa_points": taxa_glosa_points,
        "indice_recuperacao_points": indice_recuperacao_points,
        "taxa_sucesso_points": taxa_sucesso_points,
        "taxa_acato_points": taxa_acato_points,
        "taxa_glosa_values": taxa_glosa_values,
        "indice_recuperacao_values": indice_recuperacao_values,
        "taxa_sucesso_values": taxa_sucesso_values,
        "taxa_acato_values": taxa_acato_values,
        "rate_ticks": [
            {
                "label": f"{rate}%",
                "y": format_css_number(92 - ((rate / 100) * 76)),
            }
            for rate in (100, 75, 50, 25, 0)
        ],
        "totals": {
            **totals,
            "fatura_formatado": format_brl_input(totals["fatura"]),
            "glosa_formatado": format_brl_input(totals["glosa"]),
            "recursado_formatado": format_brl_input(totals["recursado"]),
            "sucesso_formatado": format_brl_input(totals["sucesso"]),
            "acato_formatado": format_brl_input(totals["acato"]),
        },
    }


def normalize_lookup_text(value):
    return " ".join(str(value or "").strip().upper().split())


def build_prazos_convenio_lookup(convenios):
    lookup = {}
    for convenio in convenios or []:
        dias = as_positive_int(convenio.get("dias_para_recurso"), None)
        if dias is None:
            continue

        cd_convenio = convenio.get("cd_convenio")
        if cd_convenio not in (None, ""):
            lookup[f"cd:{cd_convenio}"] = dias

        nome = normalize_lookup_text(convenio.get("convenio"))
        if nome:
            lookup[f"nome:{nome}"] = dias
    return lookup


def disabled_convenio_ids(convenios):
    return {
        as_int_or_zero(item.get("cd_convenio"))
        for item in convenios or []
        if item.get("habilitado") is False
    }


def is_enabled_convenio_registro(registro, convenios_desabilitados):
    return as_int_or_zero(registro.get("cd_convenio")) not in convenios_desabilitados


def prazo_recurso_registro(registro, prazos_lookup, prazo_padrao):
    cd_convenio = registro.get("cd_convenio")
    if cd_convenio not in (None, ""):
        prazo = prazos_lookup.get(f"cd:{cd_convenio}")
        if prazo is not None:
            return prazo

    nome = normalize_lookup_text(registro.get("convenio"))
    if nome:
        prazo = prazos_lookup.get(f"nome:{nome}")
        if prazo is not None:
            return prazo

    return prazo_padrao


def registro_tem_prazo_parametrizado(registro, prazos_lookup):
    cd_convenio = registro.get("cd_convenio")
    if cd_convenio not in (None, "") and f"cd:{cd_convenio}" in prazos_lookup:
        return True

    nome = normalize_lookup_text(registro.get("convenio"))
    return bool(nome and f"nome:{nome}" in prazos_lookup)


def tipo_tratativa_registro(registro):
    if is_pending_conciliation_registro(registro):
        return "Pendente"
    if is_recurso_registro(registro):
        return "Recurso"
    if is_acato_registro(registro):
        return "Acato"
    return "Não classificado"


def prazo_convenio_registro(registro, prazos_lookup):
    cd_convenio = registro.get("cd_convenio")
    if cd_convenio not in (None, ""):
        prazo = prazos_lookup.get(f"cd:{cd_convenio}")
        if prazo is not None:
            return prazo

    nome = normalize_lookup_text(registro.get("convenio"))
    if nome:
        return prazos_lookup.get(f"nome:{nome}")
    return None


def month_keys_between(start_date, end_date):
    keys = []
    current = date(start_date.year, start_date.month, 1)
    end = date(end_date.year, end_date.month, 1)
    while current <= end:
        keys.append(current.strftime("%Y-%m"))
        if current.month == 12:
            current = date(current.year + 1, 1, 1)
        else:
            current = date(current.year, current.month + 1, 1)
    return keys


def build_vw_indicadores_aging_glosas(rows, prazos_lookup):
    today = date.today()
    view_rows = []
    for registro in rows:
        data_glosa = parse_api_date(registro.get("data_glosa"))
        if data_glosa is None:
            continue

        dt_recurso = parse_api_date(registro.get("dt_recurso"))
        data_final = dt_recurso or today
        aging_dias = max((data_final - data_glosa).days, 0)
        dias_para_recurso = prazo_convenio_registro(registro, prazos_lookup)
        flag_dentro_prazo = (
            dias_para_recurso is not None and aging_dias <= dias_para_recurso
        )
        flag_fora_prazo = (
            dias_para_recurso is not None and aging_dias > dias_para_recurso
        )

        view_rows.append(
            {
                "id": registro.get("id"),
                "cd_remessa": registro.get("cd_remessa"),
                "cd_atendimento": registro.get("cd_atendimento"),
                "conta": registro.get("conta"),
                "cd_convenio": registro.get("cd_convenio"),
                "convenio": registro.get("convenio") or "Não informado",
                "data_glosa": data_glosa,
                "dt_pagamento": parse_api_date(registro.get("dt_pagamento")),
                "dt_recurso": dt_recurso,
                "processo_recurso": registro.get("processo_recurso"),
                "sn_glosado": registro.get("sn_glosado"),
                "tipo_tratativa": tipo_tratativa_registro(registro),
                "status_tratativa": (
                    "Tratado" if has_internal_treatment(registro) else "Em aberto"
                ),
                "valor": as_float_or_zero(registro.get("valor")),
                "valor_glosado": registro_valor_glosado(registro),
                "valor_recebido": as_float_or_zero(registro.get("valor_recebido")),
                "aging_dias": aging_dias,
                "bucket_aging": aging_bucket_key(aging_dias),
                "ano_mes_glosa": data_glosa.strftime("%Y-%m"),
                "ano_mes_tratativa": data_final.strftime("%Y-%m"),
                "dias_para_recurso": dias_para_recurso,
                "flag_dentro_prazo": flag_dentro_prazo,
                "flag_fora_prazo": flag_fora_prazo,
                "sem_prazo_configurado": dias_para_recurso is None,
            }
        )
    return view_rows


def build_aging_indicators(vw_rows, period_start=None, period_end=None):
    month_keys = period_month_keys(period_start, period_end)
    treated_rows = [
        row
        for row in vw_rows
        if has_internal_treatment(row)
    ]

    heatmap_lookup = {}
    for key in month_keys:
        for bucket_key in AGING_BUCKETS:
            heatmap_lookup[(bucket_key, key)] = {
                "count": 0,
                "value": 0,
                "aging_total": 0,
                "dentro": 0,
                "fora": 0,
            }

    for row in treated_rows:
        key = row["ano_mes_glosa"]
        if key not in month_keys:
            continue
        cell = heatmap_lookup[(row["bucket_aging"], key)]
        cell["count"] += 1
        cell["value"] += row["valor_glosado"]
        cell["aging_total"] += row["aging_dias"]
        if row["flag_dentro_prazo"]:
            cell["dentro"] += 1
        if row["flag_fora_prazo"]:
            cell["fora"] += 1

    max_heatmap_count = max(
        (cell["count"] for cell in heatmap_lookup.values()),
        default=0,
    )
    heatmap_rows = []
    for bucket_key, bucket_label in AGING_BUCKETS.items():
        cells = []
        for key in month_keys:
            cell = heatmap_lookup[(bucket_key, key)]
            count = cell["count"]
            intensity = percent_value(count, max_heatmap_count)
            intensity_level = 0
            if count:
                intensity_level = max(1, min(5, ceil(intensity / 20)))
            cells.append(
                {
                    "label": month_label(key),
                    "count": count,
                    "intensity": intensity,
                    "intensity_level": intensity_level,
                    "value_formatado": format_brl_input(cell["value"]),
                    "aging_medio": round(cell["aging_total"] / count, 1)
                    if count
                    else 0,
                    "dentro": cell["dentro"],
                    "fora": cell["fora"],
                }
            )
        heatmap_rows.append({"label": bucket_label, "cells": cells})

    monthly_lookup = {
        key: {
            "label": month_label(key),
            "count": 0,
            "value": 0,
            "aging_total": 0,
            "dentro": 0,
            "fora": 0,
        }
        for key in month_keys
    }
    for row in treated_rows:
        key = row["ano_mes_glosa"]
        if key not in monthly_lookup:
            continue
        current = monthly_lookup[key]
        current["count"] += 1
        current["value"] += row["valor_glosado"]
        current["aging_total"] += row["aging_dias"]
        if row["flag_dentro_prazo"]:
            current["dentro"] += 1
        if row["flag_fora_prazo"]:
            current["fora"] += 1

    max_monthly_count = max(
        (item["count"] for item in monthly_lookup.values()),
        default=0,
    )
    volume_tratativas_12m = []
    for key in month_keys:
        item = monthly_lookup[key]
        item["bar_width"] = percent_int(item["count"], max_monthly_count)
        item["bar_height"] = 4 + round((item["bar_width"] / 100) * 108)
        item["value_formatado"] = format_brl_input(item["value"])
        item["aging_medio"] = (
            round(item["aging_total"] / item["count"], 1)
            if item["count"]
            else 0
        )
        item["dentro_pct"] = percent_value(item["dentro"], item["dentro"] + item["fora"])
        item["fora_pct"] = percent_value(item["fora"], item["dentro"] + item["fora"])
        volume_tratativas_12m.append(item)

    convenio_groups = {}
    for row in treated_rows:
        name = row["convenio"] or "Não informado"
        current = convenio_groups.setdefault(
            name,
            {
                "label": name,
                "count": 0,
                "value": 0,
                "aging_total": 0,
                "dias_para_recurso": None,
            },
        )
        current["count"] += 1
        current["value"] += row["valor_glosado"]
        current["aging_total"] += row["aging_dias"]
        if current["dias_para_recurso"] is None and row["dias_para_recurso"] is not None:
            current["dias_para_recurso"] = row["dias_para_recurso"]

    convenio_barras = sorted(
        convenio_groups.values(),
        key=lambda item: (item["count"], item["value"]),
        reverse=True,
    )[:8]
    max_convenio_count = max((item["count"] for item in convenio_barras), default=0)
    max_convenio_value = max((item["value"] for item in convenio_barras), default=0)
    for item in convenio_barras:
        item["value_formatado"] = format_brl_input(item["value"])
        item["aging_medio"] = (
            round(item["aging_total"] / item["count"], 1)
            if item["count"]
            else 0
        )

    max_convenio_days = max(
        max(item["aging_medio"], item["dias_para_recurso"] or 0)
        for item in convenio_barras
    ) if convenio_barras else 0
    for item in convenio_barras:
        item["count_width"] = percent_value(item["count"], max_convenio_count)
        item["value_width"] = percent_value(item["value"], max_convenio_value)
        item["aging_width"] = percent_int(item["aging_medio"], max_convenio_days)
        item["prazo_marker_width"] = percent_int(
            item["dias_para_recurso"] or 0,
            max_convenio_days,
        )

    dentro = sum(1 for row in vw_rows if row["flag_dentro_prazo"])
    fora = sum(1 for row in vw_rows if row["flag_fora_prazo"])
    sem_prazo = sum(1 for row in vw_rows if row["sem_prazo_configurado"])
    em_aberto = sum(1 for row in vw_rows if row["status_tratativa"] == "Em aberto")

    return {
        "tem_dados": bool(treated_rows),
        "total": len(vw_rows),
        "tratados": len(treated_rows),
        "em_aberto": em_aberto,
        "dentro": dentro,
        "fora": fora,
        "sem_prazo": sem_prazo,
        "heatmap_months": [month_label(key) for key in month_keys],
        "month_count": len(month_keys),
        "period_label": period_label_from_month_keys(month_keys),
        "heatmap": heatmap_rows,
        "volume_tratativas_12m": volume_tratativas_12m,
        "convenio_barras": convenio_barras,
    }


def build_dashboard_indicadores(
    registros,
    prazo_sla=10,
    prazos_convenio=None,
    period_start=None,
    period_end=None,
):
    prazos_convenio = prazos_convenio or []
    prazos_lookup = build_prazos_convenio_lookup(prazos_convenio)
    convenios_desabilitados = disabled_convenio_ids(prazos_convenio)
    rows = [
        registro
        for registro in registros
        if (
            is_active_registro(registro)
            and (
                has_internal_treatment(registro)
                or is_pending_conciliation_registro(registro)
            )
            and is_enabled_convenio_registro(registro, convenios_desabilitados)
        )
    ]
    aging_view = build_vw_indicadores_aging_glosas(rows, prazos_lookup)
    aging_indicators = build_aging_indicators(aging_view, period_start, period_end)
    recursos = [
        registro
        for registro in rows
        if has_internal_treatment(registro)
        and is_recurso_registro(registro)
    ]
    acatos = [
        registro
        for registro in rows
        if has_internal_treatment(registro)
        and is_acato_registro(registro)
    ]
    total_glosado = sum(registro_valor_glosado(registro) for registro in rows)
    total_recursos_valor = sum(
        registro_valor_glosado(registro) for registro in recursos
    )
    total_acatos_valor = sum(registro_valor_glosado(registro) for registro in acatos)
    total_recebido = sum(
        as_float_or_zero(registro.get("valor_recebido"))
        for registro in rows
        if is_recebido_registro(registro)
    )
    recuperados = [registro for registro in rows if is_recebido_registro(registro)]

    recursos_com_sucesso = [
        registro
        for registro in recursos
        if is_recebido_registro(registro)
    ]
    glosas_sem_processo = [
        registro
        for registro in rows
        if is_pending_conciliation_registro(registro)
    ]
    total_glosas_sem_processo_valor = sum(
        registro_valor_glosado(registro) for registro in glosas_sem_processo
    )
    sem_recuperacao = [
        registro
        for registro in recursos
        if not is_recebido_registro(registro)
    ]
    total_sem_recuperacao_valor = sum(
        registro_valor_glosado(registro) for registro in sem_recuperacao
    )

    aging = []
    for key, label in AGING_BUCKETS.items():
        bucket_rows = [
            registro for registro in aging_view if registro["bucket_aging"] == key
        ]
        value = sum(registro["valor_glosado"] for registro in bucket_rows)
        aging.append(
            {
                "key": key,
                "label": label,
                "count": len(bucket_rows),
                "value": value,
                "value_formatado": format_brl_input(value),
            }
        )
    max_aging = max((item["count"] for item in aging), default=0)
    for item in aging:
        item["bar_width"] = percent_value(item["count"], max_aging)

    sla_dentro = 0
    sla_fora = 0
    sla_sem_parametro = 0
    for registro in aging_view:
        if registro["dias_para_recurso"] is None:
            sla_sem_parametro += 1
            continue
        if registro["flag_dentro_prazo"]:
            sla_dentro += 1
        elif registro["flag_fora_prazo"]:
            sla_fora += 1

    mensal = {}
    for registro in rows:
        key = month_key(registro.get("data_glosa"))
        current = mensal.setdefault(
            key,
            {
                "label": month_label(key),
                "count": 0,
                "value": 0,
                "recursos": 0,
                "acatos": 0,
            },
        )
        current["count"] += 1
        current["value"] += registro_valor_glosado(registro)
        if has_internal_treatment(registro) and is_recurso_registro(registro):
            current["recursos"] += 1
        elif has_internal_treatment(registro) and is_acato_registro(registro):
            current["acatos"] += 1

    volume_mensal = [
        mensal[key]
        for key in sorted(
            mensal,
            key=lambda item: "0000-00" if item == "Sem data" else item,
        )
    ][-8:]
    max_volume = max((item["value"] for item in volume_mensal), default=0)
    for item in volume_mensal:
        item["value_formatado"] = format_brl_input(item["value"])
        item["bar_width"] = percent_value(item["value"], max_volume)

    motivos = build_motivos_indicators(
        rows,
        period_start=period_start,
        period_end=period_end,
    )
    recuperacao = build_recuperacao_indicators(rows, period_start, period_end)
    geral = build_geral_indicators(rows, period_start, period_end)

    return {
        "kpis": {
            "total_registros": len(rows),
            "total_recursos": len(recursos),
            "total_acatos": len(acatos),
            "total_glosado": total_glosado,
            "total_glosado_formatado": format_brl_input(total_glosado),
            "total_recursos_valor": total_recursos_valor,
            "total_recursos_valor_formatado": format_brl_input(
                total_recursos_valor
            ),
            "total_acatos_valor": total_acatos_valor,
            "total_acatos_valor_formatado": format_brl_input(total_acatos_valor),
            "total_recebido": total_recebido,
            "total_recebido_formatado": format_brl_input(total_recebido),
            "total_recuperado": len(recuperados),
            "glosas_sem_processo": len(glosas_sem_processo),
            "total_glosas_sem_processo": len(glosas_sem_processo),
            "total_glosas_sem_processo_valor": total_glosas_sem_processo_valor,
            "total_glosas_sem_processo_valor_formatado": format_brl_input(
                total_glosas_sem_processo_valor
            ),
            "sem_recuperacao": len(sem_recuperacao),
            "total_sem_recuperacao": len(sem_recuperacao),
            "total_sem_recuperacao_valor": total_sem_recuperacao_valor,
            "total_sem_recuperacao_valor_formatado": format_brl_input(
                total_sem_recuperacao_valor
            ),
            "taxa_recurso": percent_value(len(recursos), len(rows)),
            "taxa_sucesso_qtd": percent_value(len(recursos_com_sucesso), len(recursos)),
            "taxa_sucesso_financeira": percent_value(
                total_recebido,
                total_recursos_valor,
            ),
        },
        "prazo_sla": prazo_sla,
        "prazos": {
            "configurados": len(
                [
                    convenio
                    for convenio in (prazos_convenio or [])
                    if convenio.get("dias_para_recurso") not in (None, "")
                ]
            ),
            "fallback": prazo_sla,
        },
        "sla": {
            "dentro": sla_dentro,
            "fora": sla_fora,
            "total": sla_dentro + sla_fora,
            "dentro_pct": percent_value(sla_dentro, sla_dentro + sla_fora),
            "fora_pct": percent_value(sla_fora, sla_dentro + sla_fora),
            "sem_parametro": sla_sem_parametro,
        },
        "aging": aging,
        "aging_glosas": aging_indicators,
        "volume_mensal": volume_mensal,
        "geral": geral,
        "motivos": motivos,
        "recuperacao": recuperacao,
    }


def apply_follow_up_summary_to_dashboard_indicators(indicadores, resumo):
    if not isinstance(resumo, dict):
        return indicadores

    kpis = indicadores.get("kpis")
    if not isinstance(kpis, dict):
        return indicadores

    quantidade_glosas = as_int_or_zero(resumo.get("quantidade_glosas"))
    valor_total_glosado = as_float_or_zero(
        resumo.get("valor_total_glosado")
    )
    valor_total_pendente = as_float_or_zero(
        resumo.get("valor_total_pendente")
    )
    quantidade_tratada = (
        as_int_or_zero(kpis.get("total_recursos"))
        + as_int_or_zero(kpis.get("total_acatos"))
    )
    quantidade_pendente = max(
        quantidade_glosas - quantidade_tratada,
        0,
    )

    kpis.update(
        {
            "total_registros": quantidade_glosas,
            "total_glosado": valor_total_glosado,
            "total_glosado_formatado": format_brl_input(
                valor_total_glosado
            ),
            "glosas_sem_processo": quantidade_pendente,
            "total_glosas_sem_processo": quantidade_pendente,
            "total_glosas_sem_processo_valor": valor_total_pendente,
            "total_glosas_sem_processo_valor_formatado": format_brl_input(
                valor_total_pendente
            ),
        }
    )
    return indicadores


class _ResumoPendente(Exception):
    """First Follow-Up summary still being built in the background."""


def load_dashboard_follow_up_summary():
    """All summary cards in pages of 1000 groups (the API work is global)."""
    def carregar_pagina(offset):
        return api_get(
            FOLLOW_UP_GLOSAS_PATH,
            {
                "limit": DASHBOARD_FOLLOW_UP_PAGE_SIZE,
                "offset": offset,
                "incluir_detalhes": "false",
                "agrupar_por_processo": "true",
            },
            timeout=DASHBOARD_FOLLOW_UP_TIMEOUT,
        )

    primeira_pagina = carregar_pagina(0)
    resumo = dict(primeira_pagina) if isinstance(primeira_pagina, dict) else {}
    cards = list(resumo.get("cards") or [])
    # Sequential on purpose: each page repeats the global preparation.
    for offset in range(
        DASHBOARD_FOLLOW_UP_PAGE_SIZE,
        as_int_or_zero(resumo.get("total")),
        DASHBOARD_FOLLOW_UP_PAGE_SIZE,
    ):
        cards.extend(carregar_pagina(offset).get("cards") or [])
    resumo["cards"] = cards
    return resumo


def refresh_dashboard_follow_up_summary():
    # One refresh at a time across workers (file cache is shared).
    if not cache.add(
        DASHBOARD_FOLLOW_UP_LOCK_KEY, True, DASHBOARD_FOLLOW_UP_TIMEOUT + 60
    ):
        return
    try:
        cache.set(
            DASHBOARD_FOLLOW_UP_CACHE_KEY,
            {
                "resumo": load_dashboard_follow_up_summary(),
                "atualizado_em": time.time(),
            },
            DASHBOARD_FOLLOW_UP_KEEP_SECONDS,
        )
    except ApiError:
        logger.warning("Resumo do Follow-Up não atualizado; mantido o anterior.")
    finally:
        cache.delete(DASHBOARD_FOLLOW_UP_LOCK_KEY)


def get_dashboard_follow_up_summary(force_refresh=False):
    """Last known summary immediately; refresh it in the background if stale.

    Returns None only while the very first summary is being built.
    """
    entry = cache.get(DASHBOARD_FOLLOW_UP_CACHE_KEY)
    if not isinstance(entry, dict) or "atualizado_em" not in entry:
        entry = None
    idade = time.time() - entry["atualizado_em"] if entry else None
    obsoleto = bool(entry and entry.get("obsoleto"))
    if (
        force_refresh
        or idade is None
        or idade > DASHBOARD_FOLLOW_UP_CACHE_SECONDS
        or (obsoleto and idade > DASHBOARD_FOLLOW_UP_MIN_REFRESH_SECONDS)
    ):
        threading.Thread(
            target=copy_context().run,
            args=(refresh_dashboard_follow_up_summary,),
            daemon=True,
        ).start()
    return entry["resumo"] if entry else None


def mark_dashboard_follow_up_summary_stale():
    """Keep showing the last summary but refresh it on the next visit."""
    entry = cache.get(DASHBOARD_FOLLOW_UP_CACHE_KEY)
    if isinstance(entry, dict) and "atualizado_em" in entry:
        entry["obsoleto"] = True
        cache.set(
            DASHBOARD_FOLLOW_UP_CACHE_KEY,
            entry,
            DASHBOARD_FOLLOW_UP_KEEP_SECONDS,
        )


def clean_dashboard_filter_value(value):
    return str(value or "").strip()


def clean_dashboard_filter_values(values):
    cleaned = []
    seen = set()
    for value in values or []:
        item = clean_dashboard_filter_value(value)
        key = normalize_lookup_text(item)
        if not item or key in seen:
            continue
        cleaned.append(item)
        seen.add(key)
    return cleaned


def subtract_months(value, months):
    month_index = (value.year * 12 + value.month - 1) - months
    year = month_index // 12
    month = (month_index % 12) + 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)


def get_dashboard_filters(request):
    tratativa = clean_dashboard_filter_value(request.GET.get("tratativa")).lower()
    if tratativa == "glosa":
        tratativa = "acato"
    if tratativa not in {"recurso", "acato"}:
        tratativa = ""

    periodo_fim = format_api_date_input(request.GET.get("periodo_fim"))
    periodo_fim_date = parse_api_date(periodo_fim) or date.today()
    periodo_inicio = format_api_date_input(request.GET.get("periodo_inicio"))
    if not periodo_inicio:
        periodo_inicio = format_api_date_input(
            subtract_months(
                periodo_fim_date,
                DEFAULT_DASHBOARD_PERIOD_MONTHS - 1,
            )
        )
    if not periodo_fim:
        periodo_fim = format_api_date_input(periodo_fim_date)

    return {
        "periodo_inicio": periodo_inicio,
        "periodo_fim": periodo_fim,
        "tratativa": tratativa,
        "convenio": clean_dashboard_filter_values(request.GET.getlist("convenio")),
        "prestador": clean_dashboard_filter_values(request.GET.getlist("prestador")),
        "tipo_atendimento": clean_dashboard_filter_values(
            request.GET.getlist("tipo_atendimento")
        ),
        "motivo_glosa": clean_dashboard_filter_values(request.GET.getlist("motivo_glosa")),
    }


def unique_filter_options(rows, key_name):
    values = {
        clean_dashboard_filter_value(row.get(key_name))
        for row in rows
        if clean_dashboard_filter_value(row.get(key_name))
    }
    return sorted(values, key=lambda item: normalize_lookup_text(item))


def build_dashboard_filter_options(registros):
    rows = [registro for registro in registros if is_active_registro(registro)]
    return {
        "prestadores": unique_filter_options(rows, "prestador"),
        "tipos_atendimento": unique_filter_options(rows, "tp_atendimento"),
        "motivos_glosa": unique_filter_options(rows, "motivo_glosa"),
    }


def apply_dashboard_filters(registros, filters):
    periodo_inicio = parse_api_date(filters.get("periodo_inicio"))
    periodo_fim = parse_api_date(filters.get("periodo_fim"))
    convenios = {
        normalize_lookup_text(value) for value in filters.get("convenio", []) if value
    }
    prestadores = {
        normalize_lookup_text(value) for value in filters.get("prestador", []) if value
    }
    tipos_atendimento = {
        normalize_lookup_text(value)
        for value in filters.get("tipo_atendimento", [])
        if value
    }
    motivos_glosa = {
        normalize_lookup_text(value) for value in filters.get("motivo_glosa", []) if value
    }
    tratativa = filters.get("tratativa")

    filtered = []
    for registro in registros:
        data_glosa = parse_api_date(registro.get("data_glosa"))
        if periodo_inicio and (not data_glosa or data_glosa < periodo_inicio):
            continue
        if periodo_fim and (not data_glosa or data_glosa > periodo_fim):
            continue
        if convenios and normalize_lookup_text(registro.get("convenio")) not in convenios:
            continue
        if prestadores and normalize_lookup_text(registro.get("prestador")) not in prestadores:
            continue
        if (
            tipos_atendimento
            and normalize_lookup_text(registro.get("tp_atendimento")) not in tipos_atendimento
        ):
            continue
        if (
            motivos_glosa
            and normalize_lookup_text(registro.get("motivo_glosa")) not in motivos_glosa
        ):
            continue
        if tratativa == "recurso" and not (
            has_internal_treatment(registro)
            and is_recurso_registro(registro)
        ):
            continue
        if tratativa == "acato" and not (
            has_internal_treatment(registro)
            and is_acato_registro(registro)
        ):
            continue
        filtered.append(registro)

    return filtered


def normalized_contains(value, needle):
    query = normalize_lookup_text(needle)
    if not query:
        return True
    return query in normalize_lookup_text(value)


def same_numeric_text(value, expected):
    expected_text = clean_dashboard_filter_value(expected)
    if not expected_text:
        return True
    return str(value or "").strip() == expected_text


def apply_acompanhamento_filters(registros, filters):
    filtered = []
    for registro in registros:
        if not same_numeric_text(registro.get("cd_remessa"), filters.get("cd_remessa")):
            continue
        if not same_numeric_text(
            registro.get("cd_atendimento"),
            filters.get("cd_atendimento"),
        ):
            continue
        if not same_numeric_text(registro.get("conta"), filters.get("cd_reg")):
            continue
        convenio_filter = normalize_lookup_text(filters.get("nm_convenio"))
        if (
            convenio_filter
            and normalize_lookup_text(registro.get("convenio")) != convenio_filter
        ):
            continue
        if not normalized_contains(
            registro.get("processo_controle_fatura_gab"),
            filters.get("processo_original"),
        ):
            continue
        if not normalized_contains(
            registro.get("processo_recurso"),
            filters.get("processo_recurso"),
        ):
            continue
        if not normalized_contains(registro.get("nm_paciente"), filters.get("nm_paciente")):
            continue
        if (
            filters.get("tp_atendimento")
            and normalize_lookup_text(registro.get("tp_atendimento"))
            != normalize_lookup_text(filters.get("tp_atendimento"))
        ):
            continue
        filtered.append(registro)
    return filtered


def get_cached_dashboard_payload(
    cache_key,
    path,
    params=None,
    force_refresh=False,
    timeout=None,
):
    if force_refresh:
        cache.delete(cache_key)

    payload = cache.get(cache_key)
    if payload is None:
        if timeout is None:
            payload = api_get(path, params)
        else:
            payload = api_get(path, params, timeout=timeout)
        cache.set(
            cache_key,
            payload,
            getattr(settings, "DASHBOARD_CACHE_SECONDS", 45),
        )
    return payload


def api_cache_version():
    return as_int_or_zero(cache.get(API_CACHE_VERSION_KEY))


def build_api_cache_key(namespace, path, params=None):
    query = urlencode(
        sorted((key, value) for key, value in (params or {}).items() if value),
        doseq=True,
    )
    api_origin = str(settings.API_BASE_URL).rstrip("/")
    digest = sha256(
        f"{api_origin}{path}?{query}".encode("utf-8")
    ).hexdigest()
    if namespace in API_CACHE_NAMESPACES_ESTAVEIS:
        return f"api:{namespace}:{digest}"
    return f"api:{namespace}:v{api_cache_version()}:{digest}"


def get_cached_api_payload(
    namespace,
    path,
    params=None,
    force_refresh=False,
    timeout=None,
    cache_seconds=None,
):
    cache_key = build_api_cache_key(namespace, path, params)
    if force_refresh:
        cache.delete(cache_key)

    payload = cache.get(cache_key)
    if payload is None:
        if timeout is None:
            payload = api_get(path, params)
        else:
            payload = api_get(path, params, timeout=timeout)
        cache.set(
            cache_key,
            payload,
            (
                cache_seconds
                if cache_seconds is not None
                else getattr(settings, "APP_FILTER_CACHE_SECONDS", 45)
            ),
        )
    return payload


def get_convenio_filter_options(force_refresh=False, timeout=None):
    payload = get_cached_api_payload(
        DASHBOARD_CONVENIOS_CACHE_KEY,
        CONVENIOS_PATH,
        force_refresh=force_refresh,
        timeout=timeout,
    )
    rows = payload.get("convenios", []) if isinstance(payload, dict) else []
    return sorted(
        {
            str(item.get("nm_convenio") or "").strip()
            for item in rows
            if str(item.get("nm_convenio") or "").strip()
        },
        key=normalize_lookup_text,
    )


def get_convenio_dropdown_options(selected_value=""):
    try:
        options = get_convenio_filter_options()
    except ApiError:
        options = []

    selected_value = str(selected_value or "").strip()
    options_by_normalized_name = {
        normalize_lookup_text(option): option
        for option in options
        if normalize_lookup_text(option)
    }
    if selected_value:
        options_by_normalized_name[
            normalize_lookup_text(selected_value)
        ] = selected_value
    return sorted(
        options_by_normalized_name.values(),
        key=normalize_lookup_text,
    )


def clear_dashboard_cache():
    cache.delete_many(
        [
            DASHBOARD_GLOSAS_CACHE_KEY,
            DASHBOARD_PRAZOS_CACHE_KEY,
            DASHBOARD_CONVENIOS_CACHE_KEY,
            DASHBOARD_TISS_CACHE_KEY,
        ]
    )
    mark_dashboard_follow_up_summary_stale()


def clear_filter_caches():
    """Invalidate data that a save may change, without wiping the cache.

    Wiping everything also dropped the dashboard summary (meant to survive
    24h), its refresh lock and the reference lists, so every save forced
    full reloads of all of them on the next page view.
    """
    try:
        cache.incr(API_CACHE_VERSION_KEY)
    except ValueError:
        cache.set(API_CACHE_VERSION_KEY, 1, None)
    cache.delete_many([DASHBOARD_GLOSAS_CACHE_KEY, DASHBOARD_PRAZOS_CACHE_KEY])
    mark_dashboard_follow_up_summary_stale()


def _conciliacao_remessas_cache_context(request):
    try:
        page = max(int(request.GET.get("page") or 1), 1)
    except ValueError:
        page = 1
    page_size = 25
    filtros = {
        "numero_nfse": (request.GET.get("numero_nfse") or "").strip(),
        "cd_remessa": (request.GET.get("cd_remessa") or "").strip(),
        "convenio": (request.GET.get("convenio") or "").strip(),
    }
    params = {
        **{key: value or None for key, value in filtros.items()},
        "limit": page_size,
        "offset": (page - 1) * page_size,
    }
    cache_key = build_api_cache_key(
        "financeiro:remessas-conciliacao",
        f"{CONCILIACAO_FATURAMENTO_PATH}/remessas",
        params,
    )
    return (
        page,
        page_size,
        filtros,
        params,
        cache_key,
        f"{cache_key}:snapshot",
    )


def _restore_conciliacao_remessas_cache(
    cache_key,
    snapshot_key,
    cached_payload,
    api_response,
):
    if not isinstance(cached_payload, dict) or not isinstance(
        api_response,
        dict,
    ):
        return
    remessa_atualizada = api_response.get("remessa")
    remessas_anteriores = cached_payload.get("remessas")
    if not isinstance(remessa_atualizada, dict) or not isinstance(
        remessas_anteriores,
        list,
    ):
        return

    cd_remessa = remessa_atualizada.get("cd_remessa")
    indice = next(
        (
            index
            for index, remessa in enumerate(remessas_anteriores)
            if remessa.get("cd_remessa") == cd_remessa
        ),
        None,
    )
    if indice is None:
        return

    try:
        saldo_anterior = Decimal(
            str(remessas_anteriores[indice].get("valor_nao_conciliado") or 0)
        )
        saldo_atual = Decimal(
            str(remessa_atualizada.get("valor_nao_conciliado") or 0)
        )
        saldo_total = Decimal(
            str(cached_payload.get("valor_total_nao_conciliado") or 0)
        )
        conciliado_anterior = Decimal(
            str(remessas_anteriores[indice].get("valor_conciliado") or 0)
        )
        conciliado_atual = Decimal(
            str(remessa_atualizada.get("valor_conciliado") or 0)
        )
        conciliado_total = Decimal(
            str(cached_payload.get("valor_total_conciliado") or 0)
        )
    except (InvalidOperation, TypeError, ValueError):
        return

    payload_atualizado = deepcopy(cached_payload)
    remessas_atualizadas = payload_atualizado["remessas"]
    if saldo_atual <= 0:
        remessas_atualizadas.pop(indice)
        payload_atualizado["total"] = max(
            int(payload_atualizado.get("total") or 1) - 1,
            0,
        )
    else:
        remessas_atualizadas[indice] = remessa_atualizada
    payload_atualizado["valor_total_nao_conciliado"] = format(
        max(saldo_total - saldo_anterior + saldo_atual, Decimal("0.00")),
        ".2f",
    )
    payload_atualizado["valor_total_conciliado"] = format(
        max(
            conciliado_total - conciliado_anterior + conciliado_atual,
            Decimal("0.00"),
        ),
        ".2f",
    )
    cache.set(
        cache_key,
        payload_atualizado,
        getattr(settings, "APP_FILTER_CACHE_SECONDS", 45),
    )
    cache.set(snapshot_key, payload_atualizado, 900)


def dashboard(request):
    prazo_sla = as_positive_int(request.GET.get("sla"), 10)
    filtros = get_dashboard_filters(request)
    force_refresh = request.GET.get("refresh") == "1"
    opcoes_filtro = {
        "convenios": [],
        "prestadores": [],
        "tipos_atendimento": [],
        "motivos_glosa": [],
    }
    prazos_convenio = []
    convenio_options = []
    dashboard_errors = []
    filtros_resumo_follow_up = (
        "tratativa",
        "convenio",
        "prestador",
        "tipo_atendimento",
        "motivo_glosa",
    )
    usar_resumo_follow_up = not any(
        filtros.get(chave) for chave in filtros_resumo_follow_up
    ) and not any(
        chave in request.GET
        for chave in ("periodo_inicio", "periodo_fim")
    )

    with ThreadPoolExecutor(max_workers=5) as executor:
        consultas = {
            "prazos": executor.submit(
                copy_context().run,
                get_cached_dashboard_payload,
                DASHBOARD_PRAZOS_CACHE_KEY,
                PRAZOS_RECURSO_CONVENIO_PATH,
                None,
                force_refresh,
                DASHBOARD_REQUEST_TIMEOUT,
            ),
            "convenios": executor.submit(
                copy_context().run,
                get_convenio_filter_options,
                force_refresh,
                DASHBOARD_REQUEST_TIMEOUT,
            ),
            "tiss": executor.submit(
                copy_context().run,
                get_cached_dashboard_payload,
                DASHBOARD_TISS_CACHE_KEY,
                settings.API_TISS_PATH,
                {"limit": 600},
                force_refresh,
                DASHBOARD_REQUEST_TIMEOUT,
            ),
            "glosas": executor.submit(
                copy_context().run,
                get_cached_dashboard_payload,
                DASHBOARD_GLOSAS_CACHE_KEY,
                settings.API_REGISTRO_GLOSA_PATH,
                {"limit": DASHBOARD_GLOSAS_LIMIT},
                force_refresh,
                DASHBOARD_REQUEST_TIMEOUT,
            ),
        }
        if usar_resumo_follow_up:
            consultas["resumo_follow_up"] = executor.submit(
                copy_context().run,
                get_dashboard_follow_up_summary,
                force_refresh,
            )

    try:
        prazos_payload = consultas["prazos"].result()
        prazos_convenio = prazos_payload.get("convenios", [])
    except ApiError as exc:
        dashboard_errors.append(("Configuração por convênio", exc))

    try:
        convenio_options = consultas["convenios"].result()
    except ApiError as exc:
        dashboard_errors.append(("Convênios", exc))

    tiss_motivos = []
    tiss_rows = []
    try:
        tiss_payload = consultas["tiss"].result()
        tiss_rows = tiss_payload.get("itens", []) if isinstance(tiss_payload, dict) else []
        tiss_motivos = [
            f"{item.get('codigo_termo')} - {item.get('termo')}"
            for item in tiss_rows
            if item.get("codigo_termo") and item.get("termo")
        ]
    except ApiError as exc:
        dashboard_errors.append(("Motivos TISS", exc))

    try:
        payload = consultas["glosas"].result()
        registros = payload.get("glosas", []) if isinstance(payload, dict) else []
        registros = enrich_dashboard_motivos_glosa(registros, tiss_rows)
        opcoes_filtro = build_dashboard_filter_options(registros)
        opcoes_filtro["convenios"] = convenio_options
        if tiss_motivos:
            opcoes_filtro["motivos_glosa"] = tiss_motivos
        registros_filtrados = apply_dashboard_filters(registros, filtros)
        indicadores = build_dashboard_indicadores(
            registros_filtrados,
            prazo_sla,
            prazos_convenio,
            filtros.get("periodo_inicio"),
            filtros.get("periodo_fim"),
        )
        if usar_resumo_follow_up:
            try:
                resumo_follow_up = consultas["resumo_follow_up"].result()
                if resumo_follow_up is None:
                    messages.info(
                        request,
                        "Resumo do Follow-Up em atualização; os totais "
                        "consolidados aparecem ao recarregar em instantes.",
                    )
                    raise _ResumoPendente
                indicadores = apply_follow_up_summary_to_dashboard_indicators(
                    indicadores,
                    resumo_follow_up,
                )
                indicadores["geral"] = build_geral_indicators(
                    registros_filtrados,
                    filtros.get("periodo_inicio"),
                    filtros.get("periodo_fim"),
                    resumo_follow_up.get("cards") or [],
                )
            except _ResumoPendente:
                pass
            except ApiError as exc:
                dashboard_errors.append(("Resumo do Follow-Up", exc))
    except ApiError as exc:
        indicadores = build_dashboard_indicadores(
            [],
            prazo_sla,
            prazos_convenio,
            filtros.get("periodo_inicio"),
            filtros.get("periodo_fim"),
        )
        dashboard_errors.append(("Indicadores", exc))

    auth_errors = [exc for _, exc in dashboard_errors if exc.status_code == 401]
    if auth_errors and len(auth_errors) == len(dashboard_errors):
        messages.error(
            request,
            "Sua sessão não é mais válida. Saia e entre novamente no sistema.",
        )
    else:
        for endpoint_name, exc in dashboard_errors:
            messages.error(request, format_api_error(exc, endpoint_name))
    return render(
        request,
        "dashboard.html",
        {
            "indicadores": indicadores,
            "filtros": filtros,
            "opcoes_filtro": opcoes_filtro,
        },
    )


def _percentual(valor):
    texto = (valor or "").strip().replace("%", "").replace(" ", "")
    if not texto:
        return Decimal("0")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    numero = Decimal(texto)
    if numero < 0 or numero > 100:
        raise InvalidOperation
    return numero


def _salvar_retencoes_convenio(request):
    payload, erros = [], []
    for cd_convenio in request.POST.getlist("ret_cd_convenio"):
        convenio = request.POST.get(f"ret_convenio_{cd_convenio}", "").strip()
        item = {"cd_convenio": int(cd_convenio), "convenio": convenio or cd_convenio}
        try:
            for imposto in IMPOSTOS_RETENCAO:
                item[imposto] = str(_percentual(request.POST.get(f"{imposto}_{cd_convenio}")))
        except (InvalidOperation, ValueError):
            erros.append(convenio or cd_convenio)
            continue
        observacao = (request.POST.get(f"ret_obs_{cd_convenio}") or "").strip()[:300]
        item["observacao"] = observacao or None
        payload.append(item)
    if erros:
        messages.error(request, "Percentual inválido (use de 0 a 100) para: " + ", ".join(erros))
        return
    try:
        resposta = api_put(RETENCOES_CONVENIO_PATH, payload)
        alterados = (resposta or {}).get("alterados", 0)
        messages.success(
            request,
            f"Percentuais de retenção salvos ({alterados} convênio{'s' if alterados != 1 else ''} alterado{'s' if alterados != 1 else ''}).",
        )
    except ApiError as exc:
        messages.error(request, format_api_error(exc, "Retenções por convênio"))


@require_http_methods(["GET", "POST"])
def prazos_recurso_convenio(request):
    if request.method == "POST" and request.POST.get("form_action") == "retencoes":
        _salvar_retencoes_convenio(request)
        return redirect(f"{reverse('prazos_recurso_convenio')}#retencoes")
    if request.method == "POST":
        payload = []
        errors = []
        for cd_convenio in request.POST.getlist("cd_convenio"):
            convenio = request.POST.get(f"convenio_{cd_convenio}", "").strip()
            dias_raw = request.POST.get(f"dias_para_recurso_{cd_convenio}", "").strip()
            if not dias_raw:
                continue

            dias = as_positive_int(dias_raw, None)
            if dias is None:
                errors.append(convenio or cd_convenio)
                continue

            item = {
                "cd_convenio": int(cd_convenio),
                "convenio": convenio,
                "dias_para_recurso": dias,
                "habilitado": (
                    request.POST.get(f"habilitado_{cd_convenio}") == "true"
                ),
            }
            # CNPJ do cabeçalho do PDF de recurso; vazio = CNPJ padrão do hospital.
            campo_empresa = f"empresa_emissora_{cd_convenio}"
            if campo_empresa in request.POST:
                item["empresa_emissora_id"] = as_positive_int(
                    request.POST.get(campo_empresa), None
                )
            payload.append(item)

        if errors:
            messages.error(
                request,
                "Informe uma quantidade de dias válida para: "
                + ", ".join(errors),
            )
        elif not payload:
            messages.warning(request, "Nenhum prazo foi informado para atualização.")
        else:
            try:
                api_put(PRAZOS_RECURSO_CONVENIO_PATH, payload)
                clear_filter_caches()
                messages.success(request, "Configurações por convênio atualizadas.")
                return redirect("prazos_recurso_convenio")
            except ApiError as exc:
                messages.error(
                    request,
                    format_api_error(exc, "Configuração por convênio"),
                )

    empresas = []
    try:
        payload = api_get(PRAZOS_RECURSO_CONVENIO_PATH)
        convenios = payload.get("convenios", [])
        empresas = payload.get("empresas", [])
        for convenio in convenios:
            if convenio.get("habilitado") is None:
                convenio["habilitado"] = True
    except ApiError as exc:
        convenios = []
        messages.error(request, format_api_error(exc, "Configuração por convênio"))

    resumo = {
        "convenios": len(convenios),
        "configurados": sum(
            1 for convenio in convenios if convenio.get("dias_para_recurso") not in (None, "")
        ),
    }
    try:
        retencoes = api_get(RETENCOES_CONVENIO_PATH).get("convenios", [])
    except ApiError as exc:
        retencoes = []
        messages.warning(request, format_api_error(exc, "Retenções por convênio"))
    resumo["retencoes_configuradas"] = sum(1 for item in retencoes if item.get("configurado"))
    return render(
        request,
        "prazos_recurso_convenio.html",
        {
            "convenios": convenios,
            "empresas": empresas,
            "resumo": resumo,
            "retencoes": retencoes,
            "impostos_retencao": (("iss", "ISS"), ("ir", "IR"), ("pis", "PIS"), ("cofins", "COFINS"), ("csll", "CSLL")),
        },
    )


@require_http_methods(["GET", "POST"])
def empresas_emissoras(request):
    form_data = {
        "empresa_id": "",
        "cnpj": "",
        "razao_social": "",
    }
    if request.method == "POST":
        action = (request.POST.get("form_action") or "criar").strip()
        empresa_id = as_int_or_zero(request.POST.get("empresa_id"))
        form_data = {
            "empresa_id": str(empresa_id or ""),
            "cnpj": (request.POST.get("cnpj") or "").strip(),
            "razao_social": (
                request.POST.get("razao_social") or ""
            ).strip(),
        }
        try:
            if action in {"inativar", "reativar"}:
                if empresa_id <= 0:
                    raise ValueError("Empresa emissora inválida.")
                api_patch(
                    f"{EMPRESAS_EMISSORAS_PATH}/{empresa_id}/status",
                    {"ativo": action == "reativar"},
                )
                messages.success(
                    request,
                    "Empresa emissora "
                    f"{'reativada' if action == 'reativar' else 'inativada'} "
                    "com sucesso.",
                )
            else:
                if not form_data["cnpj"] or not form_data["razao_social"]:
                    raise ValueError("Informe o CNPJ e a razão social.")
                payload = {
                    "cnpj": form_data["cnpj"],
                    "razao_social": form_data["razao_social"],
                }
                if action == "editar":
                    if empresa_id <= 0:
                        raise ValueError("Empresa emissora inválida.")
                    api_put(
                        f"{EMPRESAS_EMISSORAS_PATH}/{empresa_id}",
                        payload,
                    )
                    messages.success(
                        request,
                        "Empresa emissora atualizada com sucesso.",
                    )
                else:
                    api_post(EMPRESAS_EMISSORAS_PATH, payload)
                    messages.success(
                        request,
                        "Empresa emissora cadastrada com sucesso.",
                    )
            return redirect("empresas_emissoras")
        except ValueError as exc:
            messages.error(request, str(exc))
        except ApiError as exc:
            messages.error(
                request,
                f"Empresa emissora: {extract_api_error_message(exc)}",
            )

    empresas = _carregar_empresas_emissoras(
        request,
        incluir_inativas=True,
    )
    return render(
        request,
        "empresas_emissoras.html",
        {
            "empresas": empresas,
            "form_data": form_data,
            "resumo": {
                "total": len(empresas),
                "ativas": sum(
                    1 for empresa in empresas if empresa.get("ativo")
                ),
            },
        },
    )


# Botões "Excluir todos os recursos/acatos" do atendimento no Follow-Up e,
# com itens marcados, "Excluir recursos/acatos selecionados".
EXCLUSAO_EM_LOTE = {
    "excluir_todos_recursos": ("recurso", "ids_recursos", "recursos", "do atendimento"),
    "excluir_todos_acatos": ("acato", "ids_acatos", "acatos", "do atendimento"),
    "excluir_recursos_selecionados": (
        "recurso", "ids_recursos_selecionados", "recursos", "dos itens selecionados",
    ),
    "excluir_acatos_selecionados": (
        "acato", "ids_acatos_selecionados", "acatos", "dos itens selecionados",
    ),
}


def _excluir_tratativas_em_lote(request, configuracao):
    tipo, campo, rotulo, escopo = configuracao
    ids = list(
        dict.fromkeys(
            as_int_or_zero(valor) for valor in request.POST.getlist(campo)
        )
    )
    ids = [registro_id for registro_id in ids if registro_id]
    if not ids:
        return modal_action_response(
            request,
            f"Não há {rotulo} {escopo} para excluir.",
            "error",
            status=400,
        )
    try:
        api_post(
            f"{settings.API_REGISTRO_GLOSA_PATH}/excluir-em-lote",
            {"ids": ids, "tipo": tipo},
        )
    except ApiError as exc:
        return modal_action_response(
            request,
            f"Falha ao excluir os {rotulo}: {extract_api_error_message(exc)}",
            "error",
            status=400,
        )
    clear_filter_caches()
    return modal_action_response(
        request,
        f"{rotulo.capitalize()} {escopo} excluídos no Follow-Up de "
        f"Glosas: {len(ids)}.",
        "warning",
    )


@require_http_methods(["GET", "POST"])
def follow_up_glosas(request):
    if request.method == "POST":
        itens_selecionados = request.POST.get("itens_selecionados")
        if itens_selecionados:
            try:
                itens = json.loads(itens_selecionados)
                if not isinstance(itens, list) or len(itens) < 2:
                    raise ValueError(
                        "Selecione pelo menos dois itens do paciente."
                    )
                if len(itens) > 100:
                    raise ValueError(
                        "Selecione no máximo 100 itens por operação."
                    )
                pacientes = {
                    (
                        str(item.get("cd_paciente") or "").strip(),
                        str(item.get("nm_paciente") or "").strip().casefold(),
                    )
                    for item in itens
                }
                if len(pacientes) != 1:
                    raise ValueError(
                        "Selecione itens de um único paciente."
                    )

                is_acatar = request.POST.get("sn_glosado") == "not"
                dt_recurso = str(request.POST.get("dt_recurso") or "").strip()
                processo_recurso = str(
                    request.POST.get("processo_recurso") or ""
                ).strip()
                descricao_comum = str(
                    request.POST.get("descricao_glosa") or ""
                ).strip()
                if not dt_recurso:
                    raise ValueError("Informe a data do recurso.")
                if not descricao_comum:
                    raise ValueError("Informe a justificativa comum.")

                operacoes = []
                for item in itens:
                    dados_item = dict(item)
                    dados_item.update({
                        "sn_glosado": (
                            "not" if is_acatar else "true"
                        ),
                        "dt_recurso": dt_recurso,
                        "processo_recurso": processo_recurso or None,
                        "descricao_glosa": descricao_comum,
                    })
                    payload = build_registro_glosa_payload(dados_item)
                    if payload["qtd_recursado"] is None:
                        raise ValueError(
                            "Um dos itens selecionados não possui quantidade "
                            "glosada válida."
                        )
                    if payload["valor_recursado"] is None:
                        raise ValueError(
                            "Um dos itens selecionados não possui valor "
                            "glosado válido."
                        )
                    registro_id = str(
                        dados_item.get("registro_glosa_id") or ""
                    ).strip()
                    operacoes.append((registro_id, payload))

                resultados = []
                for registro_id, payload in operacoes:
                    resultados.append(
                        api_put(
                            f"{settings.API_REGISTRO_GLOSA_PATH}/"
                            f"{registro_id}",
                            payload,
                        )
                        if registro_id
                        else api_post(
                            settings.API_REGISTRO_GLOSA_PATH,
                            payload,
                        )
                    )
                clear_filter_caches()
                quantidade = len(resultados)
                return modal_action_response(
                    request,
                    (
                        f"{quantidade} itens acatados no Follow-Up de Glosas."
                        if is_acatar
                        else f"{quantidade} itens recursados no Follow-Up de Glosas."
                    ),
                    "warning" if is_acatar else "success",
                    api_payload={
                        "quantidade": quantidade,
                        "itens": resultados,
                        "sn_glosado": "not" if is_acatar else "true",
                    },
                )
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                return modal_action_response(
                    request,
                    f"Falha ao salvar seleção: {exc}",
                    "error",
                    status=400,
                )
            except ApiError as exc:
                action_name = "acato" if is_acatar else "recurso"
                api_error = contextualize_registro_glosa_error(
                    extract_api_error_message(exc),
                    is_acatar,
                )
                return modal_action_response(
                    request,
                    f"Falha ao salvar {action_name} dos itens selecionados: "
                    f"{api_error}",
                    "error",
                    status=400,
                )

        registro_id = request.POST.get("registro_glosa_id")
        form_action = request.POST.get("form_action") or "salvar"
        if form_action == "salvar_descricoes_agrupadas":
            selecionados = list(
                dict.fromkeys(
                    request.POST.getlist("registros_selecionados")
                )
            )
            registros_por_tipo = {"recurso": [], "acato": []}
            tipos_invalidos = set()
            for selecionado in selecionados:
                tipo, _, registro_id_selecionado = selecionado.partition(":")
                registro_id_normalizado = as_int_or_zero(
                    registro_id_selecionado
                )
                if tipo not in registros_por_tipo or not registro_id_normalizado:
                    tipos_invalidos.add(tipo or "pendente")
                    continue
                registros_por_tipo[tipo].append(registro_id_normalizado)
            tipos_selecionados = {
                tipo for tipo, ids in registros_por_tipo.items() if ids
            }
            descricao_lote = (
                request.POST.get("descricao_lote") or ""
            ).strip()
            if tipos_invalidos:
                return modal_action_response(
                    request,
                    "Preencha o recurso ou o acato dos itens selecionados "
                    "antes de salvar a descrição coletiva.",
                    "error",
                    status=400,
                )
            if len(tipos_selecionados) != 1:
                return modal_action_response(
                    request,
                    "Todos os registros selecionados devem ser do mesmo "
                    "tipo: somente recursos ou somente acatos.",
                    "error",
                    status=400,
                )
            if not descricao_lote:
                return modal_action_response(
                    request,
                    "Informe a descrição dos registros selecionados.",
                    "error",
                    status=400,
                )
            tipo_selecionado = tipos_selecionados.pop()
            recursos_ids = registros_por_tipo["recurso"]
            acatos_ids = registros_por_tipo["acato"]
            try:
                api_payload = api_patch(
                    DESCRICOES_AGRUPADAS_GLOSA_PATH,
                    {
                        "recursos_ids": recursos_ids,
                        "descricao_recurso": (
                            descricao_lote
                            if tipo_selecionado == "recurso"
                            else None
                        ),
                        "acatos_ids": acatos_ids,
                        "descricao_acato": (
                            descricao_lote
                            if tipo_selecionado == "acato"
                            else None
                        ),
                    },
                )
                clear_filter_caches()
                return modal_action_response(
                    request,
                    "Descrições dos tratamentos selecionados foram salvas.",
                    "success",
                    api_payload=api_payload,
                )
            except ApiError as exc:
                return modal_action_response(
                    request,
                    "Falha ao salvar as descrições: "
                    + extract_api_error_message(exc),
                    "error",
                    status=400,
                )
        if form_action in EXCLUSAO_EM_LOTE:
            return _excluir_tratativas_em_lote(
                request, EXCLUSAO_EM_LOTE[form_action]
            )
        try:
            if form_action == "desfazer":
                api_delete(f"{settings.API_REGISTRO_GLOSA_PATH}/{registro_id}")
                clear_filter_caches()
                return modal_action_response(
                    request,
                    "Tratamento desfeito no Follow-Up de Glosas.",
                    "warning",
                )

            payload = build_registro_glosa_payload(request.POST)
            is_acatar = payload.get("sn_glosado") == "not"
            if registro_id:
                api_payload = api_put(
                    f"{settings.API_REGISTRO_GLOSA_PATH}/{registro_id}",
                    payload,
                )
            else:
                api_payload = api_post(
                    settings.API_REGISTRO_GLOSA_PATH,
                    payload,
                )
            clear_filter_caches()
            return modal_action_response(
                request,
                (
                    "Valor acatado no Follow-Up de Glosas."
                    if is_acatar
                    else "Recurso registrado no Follow-Up de Glosas."
                ),
                "warning" if is_acatar else "success",
                api_payload=api_payload,
            )
        except ApiError as exc:
            payload = build_registro_glosa_payload(request.POST)
            is_acatar = payload.get("sn_glosado") == "not"
            action_name = "acato" if is_acatar else "recurso"
            api_error = contextualize_registro_glosa_error(
                extract_api_error_message(exc),
                is_acatar,
            )
            return modal_action_response(
                request,
                f"Falha ao salvar {action_name}: {api_error}",
                "error",
                status=400,
            )

    filtros = {
        "nr_guia": (request.GET.get("nr_guia") or "").strip(),
        "numero_lote": (request.GET.get("numero_lote") or "").strip(),
        "processo_original": (
            request.GET.get("processo_original") or ""
        ).strip(),
        "processo_recurso": (
            request.GET.get("processo_recurso") or ""
        ).strip(),
        "numero_protocolo": (
            request.GET.get("numero_protocolo") or ""
        ).strip(),
        "protocolo_petro": (
            request.GET.get("protocolo_petro") or ""
        ).strip(),
        "convenio": (request.GET.get("convenio") or "").strip(),
        "paciente": (request.GET.get("paciente") or "").strip(),
        "cd_remessa": (request.GET.get("cd_remessa") or "").strip(),
        "cd_atendimento": (
            request.GET.get("cd_atendimento") or ""
        ).strip(),
        "tipo_atendimento": (
            request.GET.get("tipo_atendimento") or ""
        ).strip(),
    }
    detalhar_vinculo = as_int_or_zero(
        request.GET.get("detalhar_vinculo")
    )
    detalhar_processo = (
        request.GET.get("detalhar_processo") or ""
    ).strip()
    detalhar_remessa = as_int_or_zero(
        request.GET.get("detalhar_remessa")
    )
    detalhar_card = bool(
        detalhar_vinculo
        or (detalhar_processo and detalhar_remessa)
    )
    detalhe_solicitado = (request.GET.get("detalhe_id") or "").strip()
    if not re.fullmatch(r"(?:[0-9]+|cogestao-[0-9]+-[a-f0-9]{12})", detalhe_solicitado):
        detalhe_solicitado = ""
    page = as_positive_int(request.GET.get("page"), 1)
    limit = 1 if detalhar_card else 10
    offset = (page - 1) * limit
    cards = []
    total = 0
    resumo = {
        "quantidade_glosas": 0,
        "valor_total_glosado": 0,
        "valor_total_pendente": 0,
        "valor_total_tratado": 0,
        "valor_total_recursado": 0,
        "valor_total_acatado": 0,
    }
    consulta_indisponivel = False
    try:
        api_params = {
            "limit": limit,
            "offset": offset,
            "incluir_detalhes": "true" if detalhar_card else "false",
        }
        if detalhar_vinculo:
            api_params["conciliacao_remessa_id"] = detalhar_vinculo
        elif detalhar_card:
            api_params.update({
                "agrupar_por_processo": "true",
                "processo_original": detalhar_processo,
                "cd_remessa": detalhar_remessa,
            })
        else:
            api_params["agrupar_por_processo"] = "true"
            api_params.update(
                {
                    key: value
                    for key, value in filtros.items()
                    if value and key != "protocolo_petro"
                }
            )
        api_params.update({key: filtros[key] for key in FOLLOW_UP_DETAIL_FILTER_KEYS if filtros[key]})
        if filtros["protocolo_petro"] and not detalhar_card:
            # Only Petrobras records carry the payer protocol.
            response = {"cards": [], "total": 0, "limit": limit, "offset": offset}
        else:
            response = api_get(
                FOLLOW_UP_GLOSAS_PATH,
                params=api_params,
                timeout=60,
            )
        cards_api = response.get("cards") or []
        if not detalhar_card:
            cards_api = [
                {
                    **card,
                    # Em cards com processo, a resposta resumida pode conter
                    # somente os pacientes que originaram o card. O detalhe
                    # por processo/remessa é a fonte completa. Cards sem
                    # processo preservam os dados, pois não possuem essa rota.
                    "pacientes": (
                        []
                        if card.get("conciliacao_remessa_id")
                        or str(
                            (card.get("processo") or {}).get(
                                "numero_processo"
                            )
                            or ""
                        ).strip()
                        else card.get("pacientes") or []
                    ),
                }
                for card in cards_api
            ]
        cards = prepare_follow_up_glosas_cards(cards_api)
        for card in cards:
            if detalhar_card and detalhe_solicitado:
                card["detalhe_dom_id"] = detalhe_solicitado
            card["detalhes_carregados"] = (
                detalhar_card or bool(card.get("pacientes"))
            )
        total = as_int_or_zero(response.get("total"))
        limit = as_positive_int(response.get("limit"), limit)
        offset = as_int_or_zero(response.get("offset"))
        resumo = {
            "quantidade_glosas": as_int_or_zero(
                response.get("quantidade_glosas")
            ),
            "valor_total_glosado": as_float_or_zero(
                response.get("valor_total_glosado")
            ),
            "valor_total_pendente": as_float_or_zero(
                response.get("valor_total_pendente")
            ),
            "valor_total_tratado": as_float_or_zero(
                response.get("valor_total_tratado")
            ),
            "valor_total_recursado": as_float_or_zero(
                response.get("valor_total_recursado")
            ),
            "valor_total_acatado": as_float_or_zero(
                response.get("valor_total_acatado")
            ),
        }
    except ApiError as exc:
        if detalhar_card:
            return render(request, "follow_up_glosa_detail_error.html", {
                "detalhe_dom_id": detalhe_solicitado or (str(detalhar_vinculo) if detalhar_vinculo else f"cogestao-{detalhar_remessa}"),
                "retry_url": request.get_full_path(),
                "detail_error": True,
            })
        if is_service_unavailable_error(exc):
            consulta_indisponivel = True
        else:
            messages.error(request, format_api_error(exc, "Follow-Up de Glosas"))

    petrobras_indisponivel = False
    if not detalhar_card and petrobras.follow_up_aplicavel(filtros):
        # Payer cards follow the standard cards in the same paginated list:
        # page N shows the remaining slots after the standard groups.
        processos_padrao = len(group_follow_up_glosas_by_process(cards))
        try:
            dados_petrobras = petrobras.follow_up_pagina(
                filtros,
                max(offset - total, 0),
                max(limit - processos_padrao, 0),
            )
        except ApiError:
            petrobras_indisponivel = True
        else:
            cards.extend(
                petrobras.follow_up_campos_extras(
                    prepare_follow_up_glosas_cards(
                        petrobras.follow_up_cards(dados_petrobras)
                    )
                )
            )
            total += as_int_or_zero(dados_petrobras.get("total"))
            glosado = as_float_or_zero(
                dados_petrobras.get("valor_total_glosado")
            )
            tratado = as_float_or_zero(
                dados_petrobras.get("valor_total_tratado")
            )
            resumo["quantidade_glosas"] += as_int_or_zero(
                dados_petrobras.get("quantidade_glosas")
            )
            resumo["valor_total_glosado"] += glosado
            # Sent appeals and internal acato are reported separately.
            acatado = as_float_or_zero(
                dados_petrobras.get("valor_total_acatado")
            )
            resumo["valor_total_tratado"] += tratado
            resumo["valor_total_recursado"] += tratado - acatado
            resumo["valor_total_acatado"] += acatado
            resumo["valor_total_pendente"] += glosado - tratado

    if detalhar_card and not cards:
        return render(request, "follow_up_glosa_detail_error.html", {
            "detalhe_dom_id": detalhe_solicitado or (str(detalhar_vinculo) if detalhar_vinculo else f"cogestao-{detalhar_remessa}"),
            "retry_url": request.get_full_path(),
            "detail_error": False,
        })

    processos = group_follow_up_glosas_by_process(cards)
    base_query = {key: value for key, value in filtros.items() if value}
    total_pages = max(ceil(total / limit), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if cards and total else 0,
        "end": min(offset + len(processos), total),
        "total": total,
        "query": base_query,
    }
    return render(
        request,
        "follow_up_glosas.html",
        {
            "petrobras_enabled": settings.PETROBRAS_ENABLED,
            "petrobras_indisponivel": petrobras_indisponivel,
            "tem_petrobras": any(c.get("origem") == "petrobras" for c in cards),
            "cards": cards,
            "processos": processos,
            "filtros": filtros,
            "filtros_pdf": urlencode({
                key: filtros[key]
                for key in FOLLOW_UP_PDF_FILTER_KEYS
                if filtros[key]
            }),
            "filtros_detalhe_query": urlencode(
                {
                    key: filtros[key]
                    for key in FOLLOW_UP_DETAIL_FILTER_KEYS
                    if filtros[key]
                }
            ),
            "convenios": get_convenio_dropdown_options(
                filtros["convenio"]
            ),
            "resumo": resumo,
            "pagination": pagination,
            "consulta_indisponivel": consulta_indisponivel,
            "tipos_atendimento": TIPOS_ATENDIMENTO,
        },
    )


@require_http_methods(["GET"])
def follow_up_glosas_recurso_pdf(request):
    processo_original = (
        request.GET.get("processo_original") or ""
    ).strip()
    if not processo_original:
        return HttpResponse(
            "Informe o processo original para gerar o PDF.",
            status=400,
            content_type="text/plain; charset=utf-8",
        )
    filtros = {
        key: value
        for key in FOLLOW_UP_PDF_FILTER_KEYS
        if (value := (request.GET.get(key) or "").strip())
    }
    try:
        upstream = api_get_stream(
            FOLLOW_UP_RECURSO_PDF_PATH,
            {
                **filtros,
                "processo_original": processo_original,
                "download": "false",
            },
            timeout=FOLLOW_UP_RECURSO_PDF_TIMEOUT,
        )
    except ApiError as exc:
        status_code = exc.status_code or 502
        if not 400 <= status_code <= 599:
            status_code = 502
        return HttpResponse(
            "PDF do recurso: " + extract_api_error_message(exc),
            status=status_code,
            content_type="text/plain; charset=utf-8",
        )

    def iter_pdf():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(
        iter_pdf(),
        content_type=(
            upstream.headers.get("Content-Type") or "application/pdf"
        ),
    )
    response["Content-Disposition"] = upstream.headers.get(
        "Content-Disposition"
    ) or (
        'inline; filename="recurso-glosa-processo.pdf"'
    )
    if content_length := upstream.headers.get("Content-Length"):
        response["Content-Length"] = content_length
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_http_methods(["GET"])
def conta_atendimento_recurso_pdf(request):
    processo_original = (
        request.GET.get("processo_original") or ""
    ).strip()
    processos_originais = [
        processo.strip()
        for processo in request.GET.getlist("processos_originais")
        if processo.strip()
    ]
    codigo_paciente = as_int_or_zero(
        request.GET.get("codigo_paciente")
    )
    if not processo_original and not processos_originais:
        return HttpResponse(
            "Informe ao menos um processo original para gerar o PDF.",
            status=400,
            content_type="text/plain; charset=utf-8",
        )
    try:
        upstream = api_get_stream(
            TRIAGEM_RECURSO_PDF_PATH,
            {
                "processo_original": processo_original or None,
                "processos_originais": processos_originais or None,
                "codigo_paciente": codigo_paciente or None,
                "download": "false",
            },
        )
    except ApiError as exc:
        status_code = exc.status_code or 502
        if not 400 <= status_code <= 599:
            status_code = 502
        return HttpResponse(
            "PDF do recurso da Triagem: "
            + extract_api_error_message(exc),
            status=status_code,
            content_type="text/plain; charset=utf-8",
        )

    def iter_pdf():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(
        iter_pdf(),
        content_type=(
            upstream.headers.get("Content-Type") or "application/pdf"
        ),
    )
    response["Content-Disposition"] = upstream.headers.get(
        "Content-Disposition"
    ) or 'inline; filename="recurso-glosa-triagem.pdf"'
    if content_length := upstream.headers.get("Content-Length"):
        response["Content-Length"] = content_length
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_http_methods(["GET", "POST"])
def associacoes_remessas_ipm(request):
    if petrobras.associacao_aplicavel(request):
        return associacoes_petrobras(request)
    origem = request.POST.get("origem") or request.GET.get("origem")
    if origem == ORIGEM_ASSOCIACAO_MAIDA:
        return associacoes_maida(request)
    if origem == "ipm_sem_processo":
        from . import associacao_ipm_sem_processo

        return associacao_ipm_sem_processo.view(request)
    if request.method == "POST":
        acao = (request.POST.get("acao") or "associar").strip()
        associacao_id = as_int_or_zero(request.POST.get("associacao_id"))
        try:
            if acao == "excluir":
                api_delete(
                    f"{ASSOCIACOES_ITENS_IPM_PATH}/{associacao_id}"
                )
                messages.success(request, "Associação do item excluída.")
            else:
                alvo = (request.POST.get("alvo") or "").split("|")
                if len(alvo) == 3:
                    cd_remessa, conta, cd_lancamento = (
                        as_int_or_zero(valor) for valor in alvo
                    )
                else:
                    cd_remessa = as_int_or_zero(
                        request.POST.get("cd_remessa")
                    )
                    conta = as_int_or_zero(request.POST.get("conta"))
                    cd_lancamento = as_int_or_zero(
                        request.POST.get("cd_lancamento")
                    )
                payload = {
                    "glosa_id_registro": request.POST.get(
                        "glosa_id_registro", ""
                    ),
                    "cd_remessa": cd_remessa,
                    "conta": conta,
                    "cd_lancamento": cd_lancamento,
                }
                if associacao_id:
                    api_put(
                        f"{ASSOCIACOES_ITENS_IPM_PATH}/{associacao_id}",
                        {
                            key: payload[key]
                            for key in (
                                "cd_remessa",
                                "conta",
                                "cd_lancamento",
                            )
                        },
                    )
                    messages.success(request, "Associação do item atualizada.")
                else:
                    api_post(ASSOCIACOES_ITENS_IPM_PATH, payload)
                    messages.success(
                        request,
                        "Item associado e disponibilizado no Follow-Up.",
                    )
            clear_filter_caches()
            query = {}
            if request.POST.get("competencia"):
                query["competencia"] = request.POST["competencia"]
            if request.POST.get("numero_processo_filtro"):
                query["numero_processo"] = request.POST[
                    "numero_processo_filtro"
                ]
            if request.POST.get("page"):
                query["page"] = request.POST["page"]
            return redirect(
                f"{request.path}?{urlencode(query)}" if query else request.path
            )
        except ApiError as exc:
            messages.error(
                request,
                format_api_error(exc, "Associação manual de remessa"),
            )

    filtros = {
        "competencia": (request.GET.get("competencia") or "").strip(),
        "numero_processo": (
            request.GET.get("numero_processo") or ""
        ).strip(),
    }
    processos = []
    page = as_positive_int(request.GET.get("page"), 1)
    limit = 5
    offset = (page - 1) * limit
    total = 0
    resumo = {
        "processos_pendentes": 0,
        "nrs_pendentes": 0,
        "associacoes_realizadas": 0,
        "remessas_disponiveis": 0,
    }
    consulta_indisponivel = False
    try:
        payload = api_get(
            ASSOCIACOES_REMESSAS_IPM_PATH,
            params={
                **{key: value for key, value in filtros.items() if value},
                "limit": limit,
                "offset": offset,
            },
            timeout=120,
        )
        processos = payload.get("processos") or []
        total = as_int_or_zero(payload.get("total"))
        limit = as_positive_int(payload.get("limit"), limit)
        offset = as_int_or_zero(payload.get("offset"))
        resumo.update(payload.get("resumo") or {})
        for processo in processos:
            processo["data_abertura_formatada"] = format_api_date(
                processo.get("data_abertura")
            )
            for nr in processo.get("nrs") or []:
                for registro in nr.get("registros_pendentes") or []:
                    registro["data_realizacao_formatada"] = format_api_date(
                        registro.get("data_realizacao")
                    )
                    for correspondencia in (
                        registro.get("correspondencias_oracle") or []
                    ):
                        correspondencia["dt_atendimento_formatada"] = (
                            format_api_date(
                                correspondencia.get("dt_atendimento")
                            )
                        )
                        correspondencia["dt_lancamento_formatada"] = (
                            format_api_date(
                                correspondencia.get("dt_lancamento")
                            )
                        )
                        build_association_item_comparison(
                            registro, correspondencia
                        )
    except ApiError as exc:
        consulta_indisponivel = is_service_unavailable_error(exc)
        if not consulta_indisponivel:
            messages.error(
                request,
                format_api_error(exc, "Associações manuais IPM"),
            )
    base_query = {key: value for key, value in filtros.items() if value}
    total_pages = max(ceil(total / limit), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if processos and total else 0,
        "end": min(offset + len(processos), total),
        "total": total,
        "query": base_query,
    }
    return render(
        request,
        "associacoes_remessas_ipm.html",
        {
            "processos": processos,
            "filtros": filtros,
            "resumo": resumo,
            "pagination": pagination,
            "consulta_indisponivel": consulta_indisponivel,
            "petrobras_enabled": settings.PETROBRAS_ENABLED,
        },
    )


def _maida_query(dados, *, page=None):
    query = {"origem": ORIGEM_ASSOCIACAO_MAIDA}
    for chave in ("lote", "guia", "situacao"):
        valor = (dados.get(chave) or "").strip()
        if valor:
            query[chave] = valor
    if page and page > 1:
        query["page"] = page
    return query


def associacoes_maida(request):
    """Associa itens glosados da Maida (ISSEC) a um lançamento do MV."""
    if request.method == "POST":
        retorno = {
            "lote": request.POST.get("lote_filtro", ""),
            "guia": request.POST.get("guia_filtro", ""),
            "situacao": request.POST.get("situacao_filtro", ""),
        }
        page = as_positive_int(request.POST.get("page"), 1)
        try:
            if request.POST.get("acao") == "excluir":
                api_delete(
                    f"{ASSOCIACOES_MAIDA_PATH}/"
                    f"{as_int_or_zero(request.POST.get('associacao_id'))}"
                )
                messages.success(
                    request,
                    "Associação excluída; o item voltou para o lote da Maida.",
                )
            else:
                alvo = (request.POST.get("alvo") or "").split("|")
                if len(alvo) != 3:
                    messages.error(request, "Escolha um lançamento do MV.")
                    return redirect(
                        f"{request.path}?{urlencode(_maida_query(retorno, page=page))}"
                    )
                cd_remessa, conta, cd_lancamento = (
                    as_int_or_zero(valor) for valor in alvo
                )
                api_post(ASSOCIACOES_MAIDA_PATH, {
                    "glosa_id_registro": request.POST.get("id_registro", ""),
                    "cd_atendimento": as_int_or_zero(
                        request.POST.get("cd_atendimento")
                    ),
                    "cd_remessa": cd_remessa,
                    "conta": conta,
                    "cd_lancamento": cd_lancamento,
                })
                messages.success(
                    request,
                    f"Item associado à remessa {cd_remessa} do MV e "
                    "atualizado no Follow-Up.",
                )
            clear_filter_caches()
        except ApiError as exc:
            messages.error(
                request,
                format_api_error(exc, "Associação de item Maida"),
            )
        return redirect(
            f"{request.path}?{urlencode(_maida_query(retorno, page=page))}"
        )

    filtros = {
        "lote": (request.GET.get("lote") or "").strip(),
        "guia": (request.GET.get("guia") or "").strip(),
        "situacao": (request.GET.get("situacao") or "pendentes").strip(),
    }
    if filtros["situacao"] not in {"pendentes", "associadas", "todas"}:
        filtros["situacao"] = "pendentes"
    page = as_positive_int(request.GET.get("page"), 1)
    limit = 20
    offset = (page - 1) * limit
    itens, total = [], 0
    consulta_indisponivel = False
    try:
        payload = api_get(
            ASSOCIACOES_MAIDA_PATH,
            params={
                "lote": filtros["lote"],
                "guia": filtros["guia"],
                "situacao": filtros["situacao"],
                "limit": limit,
                "offset": offset,
            },
            timeout=60,
        )
        itens = payload.get("itens") or []
        total = as_int_or_zero(payload.get("total"))
    except ApiError as exc:
        consulta_indisponivel = is_service_unavailable_error(exc)
        if not consulta_indisponivel:
            messages.error(
                request, format_api_error(exc, "Itens Maida pendentes")
            )
    for item in itens:
        item["data_realizacao_formatada"] = format_api_date(
            item.get("data_realizacao")
        )

    selecao = None
    item_escolhido = (request.GET.get("item") or "").strip()
    cd_atendimento = as_int_or_zero(request.GET.get("cd_atendimento"))
    if item_escolhido and cd_atendimento:
        try:
            selecao = api_get(
                f"{ASSOCIACOES_MAIDA_PATH}/lancamentos",
                params={
                    "id_registro": item_escolhido,
                    "cd_atendimento": cd_atendimento,
                },
                timeout=60,
            )
            selecao["item"]["data_realizacao_formatada"] = format_api_date(
                selecao["item"].get("data_realizacao")
            )
            for lancamento in selecao.get("lancamentos") or []:
                lancamento["dt_lancamento_formatada"] = format_api_date(
                    lancamento.get("dt_lancamento")
                )
            selecao["selecionaveis"] = sum(
                1 for lancamento in selecao.get("lancamentos") or []
                if lancamento.get("selecionavel")
            )
        except ApiError as exc:
            messages.error(
                request, format_api_error(exc, "Lançamentos do atendimento")
            )

    base_query = _maida_query(filtros)
    if filtros["situacao"] == "pendentes":
        base_query.pop("situacao", None)
    total_pages = max(ceil(total / limit), 1)
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**base_query, 'page': page - 1})}",
        "next_url": f"?{urlencode({**base_query, 'page': page + 1})}",
        "start": offset + 1 if itens else 0,
        "end": offset + len(itens),
        "total": total,
        "query": base_query,
    }
    return render(
        request,
        "associacoes_maida.html",
        {
            "itens": itens,
            "filtros": filtros,
            "pagination": pagination,
            "selecao": selecao,
            "cd_atendimento": cd_atendimento or "",
            "item_escolhido": item_escolhido,
            "consulta_indisponivel": consulta_indisponivel,
            "petrobras_enabled": settings.PETROBRAS_ENABLED,
        },
    )


def associacoes_petrobras(request):
    """Petrobras guides not linked to the MV and the key each one needs."""
    filtros = {
        "protocolo": (
            request.POST.get("protocolo_filtro")
            or request.GET.get("protocolo")
            or ""
        ).strip(),
        "lote": (
            request.POST.get("lote_filtro") or request.GET.get("lote") or ""
        ).strip(),
    }
    base_query = {
        "origem": petrobras.ORIGEM_ASSOCIACAO,
        **{key: value for key, value in filtros.items() if value},
    }
    if request.method == "POST":
        try:
            resultado = petrobras.salvar_chave(request.POST)
            vinculados = as_int_or_zero(resultado.get("conciliados"))
            itens = as_int_or_zero(resultado.get("itens"))
            if vinculados == itens:
                messages.success(
                    request,
                    f"{vinculados} item(ns) vinculado(s) ao MV e "
                    "disponível(is) no Follow-Up.",
                )
            else:
                messages.warning(
                    request,
                    f"Dado salvo: {vinculados} de {itens} item(ns) "
                    "vinculado(s). Confira a pendência restante da guia.",
                )
            clear_filter_caches()
        except ValueError as exc:
            messages.error(request, str(exc))
        except ApiError as exc:
            messages.error(
                request, format_api_error(exc, "Vínculo manual Petrobras")
            )
        query = dict(base_query)
        if request.POST.get("page"):
            query["page"] = request.POST["page"]
        return redirect(f"{request.path}?{urlencode(query)}")

    page = as_positive_int(request.GET.get("page"), 1)
    limit = 10
    offset = (page - 1) * limit
    dados, consulta_indisponivel = {}, False
    try:
        dados = petrobras.vinculos_pendentes(filtros, offset, limit)
    except ApiError as exc:
        consulta_indisponivel = is_service_unavailable_error(exc)
        if not consulta_indisponivel:
            messages.error(
                request, format_api_error(exc, "Vínculos pendentes Petrobras")
            )
    guias = dados.get("guias") or []
    total = as_int_or_zero(dados.get("total"))
    total_pages = max(ceil(total / limit), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**base_query, 'page': page - 1})}",
        "next_url": f"?{urlencode({**base_query, 'page': page + 1})}",
        "start": offset + 1 if guias else 0,
        "end": offset + len(guias),
        "total": total,
        "query": base_query,
    }
    return render(
        request,
        "associacoes_petrobras.html",
        {
            "guias": guias,
            "filtros": filtros,
            "resumo": dados.get("resumo") or {},
            "truncado": dados.get("truncado"),
            "pagination": pagination,
            "consulta_indisponivel": consulta_indisponivel,
            "petrobras_enabled": True,
        },
    )


@require_http_methods(["GET", "POST"])
def conta_atendimento(request):
    if request.method == "POST":
        itens_selecionados = request.POST.get("itens_selecionados")
        if itens_selecionados:
            is_acatar = request.POST.get("sn_glosado") == "not"
            try:
                itens = json.loads(itens_selecionados)
                if not isinstance(itens, list) or len(itens) < 2:
                    raise ValueError(
                        "Selecione pelo menos dois itens do paciente."
                    )
                if len(itens) > 100:
                    raise ValueError(
                        "Selecione no máximo 100 itens por operação."
                    )
                pacientes = {
                    (
                        str(item.get("cd_paciente") or "").strip(),
                        str(item.get("nm_paciente") or "").strip().casefold(),
                    )
                    for item in itens
                }
                atendimentos = {
                    str(item.get("cd_atendimento") or "").strip()
                    for item in itens
                }
                if len(pacientes) != 1 or len(atendimentos) != 1:
                    raise ValueError(
                        "Selecione itens de um único paciente e atendimento."
                    )

                campos_comuns = {
                    "sn_glosado": "not" if is_acatar else "true",
                    "processo_controle_fatura_gab": str(
                        request.POST.get("processo_controle_fatura_gab") or ""
                    ).strip(),
                    "data_glosa": str(
                        request.POST.get("data_glosa") or ""
                    ).strip(),
                    "dt_pagamento": str(
                        request.POST.get("dt_pagamento") or ""
                    ).strip(),
                    "motivo_glosa": str(
                        request.POST.get("motivo_glosa") or ""
                    ).strip(),
                    "numero_lote": str(
                        request.POST.get("numero_lote") or ""
                    ).strip(),
                    "dt_recurso": str(
                        request.POST.get("dt_recurso") or ""
                    ).strip(),
                    "processo_recurso": str(
                        request.POST.get("processo_recurso") or ""
                    ).strip() or None,
                    "descricao_glosa": str(
                        request.POST.get("descricao_glosa") or ""
                    ).strip(),
                }
                obrigatorios = {
                    "processo_controle_fatura_gab": "processo original",
                    "data_glosa": "data da glosa",
                    "dt_pagamento": "data do pagamento",
                    "motivo_glosa": "motivo da glosa",
                    "dt_recurso": "data do recurso",
                    "descricao_glosa": "justificativa comum",
                }
                for campo, rotulo in obrigatorios.items():
                    if not campos_comuns[campo]:
                        raise ValueError(f"Informe {rotulo}.")

                operacoes = []
                for item in itens:
                    dados_item = dict(item)
                    dados_item.update(campos_comuns)
                    dados_item["qtd_registro"] = (
                        item.get("qtd_registro") or item.get("qt_lancamento")
                    )
                    dados_item["valor_registro"] = (
                        item.get("valor_registro") or item.get("vl_total_conta")
                    )
                    dados_item["qtd_glosada"] = (
                        item.get("qtd_glosada") or item.get("qt_lancamento")
                    )
                    dados_item["valor_glosado"] = (
                        item.get("valor_glosado") or item.get("vl_total_conta")
                    )
                    payload = build_registro_glosa_payload(dados_item)
                    item_label = (
                        str(dados_item.get("descricao") or "").strip()
                        or str(dados_item.get("cd_pro_fat") or "").strip()
                        or "sem descrição"
                    )
                    qtd_item = as_float_or_none(
                        dados_item.get("qt_lancamento")
                    )
                    valor_item = as_float_or_zero(
                        dados_item.get("vl_total_conta")
                    )
                    qtd_glosada = payload["qtd_registro"]
                    valor_glosado = payload["valor"]
                    qtd_tratada = payload["qtd_recursado"]
                    valor_tratado = payload["valor_recursado"]
                    if (
                        qtd_glosada is None
                        or qtd_glosada <= 0
                        or valor_glosado <= 0
                        or qtd_tratada is None
                        or qtd_tratada <= 0
                        or valor_tratado is None
                        or valor_tratado <= 0
                    ):
                        raise ValueError(
                            "Informe quantidades e valores maiores que zero "
                            f"para o item {item_label}."
                        )
                    if qtd_item and qtd_glosada > qtd_item:
                        raise ValueError(
                            "A quantidade glosada não pode exceder a "
                            f"quantidade do item {item_label}."
                        )
                    if valor_item and valor_glosado > valor_item:
                        raise ValueError(
                            "O valor glosado não pode exceder o valor do "
                            f"item {item_label}."
                        )
                    if qtd_tratada > qtd_glosada:
                        raise ValueError(
                            "A quantidade recursada/acatada não pode exceder "
                            f"a quantidade glosada do item {item_label}."
                        )
                    if valor_tratado > valor_glosado:
                        raise ValueError(
                            "O valor recursado/acatado não pode exceder o "
                            f"valor glosado do item {item_label}."
                        )
                    registro_id = str(
                        dados_item.get("registro_glosa_id") or ""
                    ).strip()
                    operacoes.append((registro_id, payload))

                resultados = []
                for registro_id, payload in operacoes:
                    resultados.append(
                        api_put(
                            f"{settings.API_REGISTRO_GLOSA_PATH}/{registro_id}",
                            payload,
                        )
                        if registro_id
                        else api_post(settings.API_REGISTRO_GLOSA_PATH, payload)
                    )
                clear_filter_caches()
                quantidade = len(resultados)
                return modal_action_response(
                    request,
                    (
                        f"{quantidade} itens acatados na Triagem."
                        if is_acatar
                        else f"{quantidade} itens recursados na Triagem."
                    ),
                    "warning" if is_acatar else "success",
                    api_payload={
                        "quantidade": quantidade,
                        "itens": resultados,
                        "sn_glosado": "not" if is_acatar else "true",
                    },
                )
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                return modal_action_response(
                    request,
                    f"Falha ao salvar seleção: {exc}",
                    "error",
                    status=400,
                )
            except ApiError as exc:
                action_name = "acato" if is_acatar else "recurso"
                api_error = contextualize_registro_glosa_error(
                    extract_api_error_message(exc),
                    is_acatar,
                )
                return modal_action_response(
                    request,
                    f"Falha ao salvar {action_name} dos itens selecionados: "
                    f"{api_error}",
                    "error",
                    status=400,
                )

        registro_id = request.POST.get("registro_glosa_id")
        form_action = request.POST.get("form_action") or "salvar"
        try:
            if form_action == "desfazer" and registro_id:
                api_delete(f"{settings.API_REGISTRO_GLOSA_PATH}/{registro_id}")
                clear_filter_caches()
                return modal_action_response(
                    request,
                    "Registro desfeito a partir da conta selecionada.",
                    "error",
                )

            payload = build_registro_glosa_payload(request.POST)
            is_acatar = payload.get("sn_glosado") == "not"
            if registro_id:
                api_payload = api_put(f"{settings.API_REGISTRO_GLOSA_PATH}/{registro_id}", payload)
                clear_filter_caches()
                success_message = (
                    "Acato atualizado a partir da conta selecionada."
                    if is_acatar
                    else "Glosa atualizada a partir da conta selecionada."
                )
                return modal_action_response(
                    request,
                    success_message,
                    "warning",
                    api_payload=api_payload,
                )
            else:
                api_payload = api_post(settings.API_REGISTRO_GLOSA_PATH, payload)
                clear_filter_caches()
                success_message = (
                    "Acato registrado a partir da conta selecionada."
                    if is_acatar
                    else "Glosa registrada a partir da conta selecionada."
                )
                return modal_action_response(
                    request,
                    success_message,
                    "success",
                    api_payload=api_payload,
                )
        except ApiError as exc:
            payload = build_registro_glosa_payload(request.POST)
            is_acatar = payload.get("sn_glosado") == "not"
            action_name = "acato" if is_acatar else "glosa"
            if form_action == "desfazer":
                error_message = f"Falha ao desfazer registro: {extract_api_error_message(exc)}"
            else:
                api_error = contextualize_registro_glosa_error(
                    extract_api_error_message(exc),
                    is_acatar,
                )
                error_message = f"Falha ao salvar {action_name}: {api_error}"
            return modal_action_response(
                request,
                error_message,
                "error",
                status=400,
            )

    if request.method == "GET" and request.GET and is_browser_reload(request):
        return redirect(request.path)

    filtros = request.GET.dict()
    filtros.pop("_modal_action", None)
    filtros.pop("limit", None)
    filtros.pop("offset", None)
    # Items and their recourse/acato forms load per attendance on expansion.
    atendimento_solicitado = filtros.pop("triagem_atd", "")
    page = as_positive_int(filtros.pop("page", None), 1)
    search_fields = {
        "processo",
        "processo_recurso",
        "numero_protocolo",
        "cd_remessa",
        "cd_atendimento",
        "nr_guia",
        "numero_lote",
        "nm_paciente",
        "nm_convenio",
        "descricao",
        "tp_atendimento",
    }
    pesquisa_executada = any(
        str(filtros.get(key) or "").strip()
        for key in search_fields
    )
    if request.GET and not pesquisa_executada:
        messages.warning(
            request,
            "Informe pelo menos um critério para realizar a pesquisa.",
        )
    limit = PATIENTS_PER_PAGE
    offset = (page - 1) * limit
    api_filtros = {k: v for k, v in filtros.items() if v}
    api_filtros["limit"] = limit
    api_filtros["offset"] = offset
    consulta_indisponivel = False
    total_pacientes = 0
    processos_pdf_filtro = []
    tiss_motivos = []
    convenios = []
    try:
        convenios = get_convenio_filter_options()
    except ApiError as exc:
        messages.error(request, format_api_error(exc, "Consulta de convênios"))

    try:
        payload_tiss = get_cached_api_payload(
            CONTA_TISS_CACHE_KEY,
            settings.API_TISS_PATH,
            {"limit": 600},
        )
        if isinstance(payload_tiss, dict):
            tiss_motivos = payload_tiss.get("itens", [])
    except ApiError as exc:
        messages.error(request, format_api_error(exc, "Consulta TISS"))

    try:
        if pesquisa_executada:
            payload = get_cached_api_payload(
                "conta-atendimento:contas",
                settings.API_CONTA_ATENDIMENTO_PATH,
                api_filtros,
            )
            contas = as_list(payload)
            if isinstance(payload, dict):
                total_pacientes = as_int_or_zero(payload.get("total"))
                limit = as_positive_int(payload.get("limit"), PATIENTS_PER_PAGE)
                offset = as_int_or_zero(payload.get("offset"))
            else:
                total_pacientes = len(_group_contas(contas))
            try:
                processos_pdf_filtro = attach_registros_glosa(
                    contas, api_filtros
                ) or []
            except ApiError as exc:
                messages.error(
                    request,
                    format_api_error(exc, "Consulta de glosas registradas"),
                )
        else:
            contas = []
    except ApiError as exc:
        contas = []
        if is_service_unavailable_error(exc):
            consulta_indisponivel = True
        else:
            messages.error(request, format_api_error(exc, "Consulta de conta/atendimento"))
    for conta in contas:
        if isinstance(conta, dict):
            conta["dt_atendimento_formatada"] = format_api_date(
                conta.get("dt_atendimento")
            )
            conta["dt_alta_formatada"] = format_api_date(
                conta.get("dt_alta")
            )
            conta["hr_lancamento_formatada"] = format_lancamento_datetime(
                conta.get("dt_lancamento"),
                conta.get("hr_lancamento"),
            )
    grupos = _group_contas(contas)
    processos_pdf_resultado = []
    processos_pdf_vistos = set()
    processo_filtro = str(filtros.get("processo") or "").strip()
    for processo_pdf in (
        [processo_filtro]
        + [
            processo
            for grupo in grupos
            for processo in grupo.get("processos_pdf", [])
        ]
        # Processos com recurso nas outras páginas do mesmo filtro.
        + processos_pdf_filtro
    ):
        processo_pdf = str(processo_pdf or "").strip()
        processo_chave = processo_pdf.casefold()
        if processo_pdf and processo_chave not in processos_pdf_vistos:
            processos_pdf_vistos.add(processo_chave)
            processos_pdf_resultado.append(processo_pdf)
    if pesquisa_executada and not total_pacientes:
        total_pacientes = len(grupos)

    if atendimento_solicitado:
        return _triagem_atendimento_fragment(
            request, grupos, atendimento_solicitado, tiss_motivos
        )

    base_query = {k: v for k, v in filtros.items() if v}
    total_pages = max(ceil(total_pacientes / PATIENTS_PER_PAGE), 1)
    if pesquisa_executada and page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )

    page = min(page, total_pages)
    grupos_pagina = grupos
    page_options = [
        {"number": number, "selected": number == page}
        for number in range(1, total_pages + 1)
    ]
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": page_options,
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if grupos and total_pacientes else 0,
        "end": min(offset + len(grupos), total_pacientes),
        "total": total_pacientes,
        "query": base_query,
    }
    resumo = {
        "agrupamentos": len(grupos),
        "pacientes": len(grupos),
        "atendimentos": sum(g.get("num_atendimentos", 0) for g in grupos),
        "valor_total": sum(g.get("total", 0) for g in grupos),
    }
    return render(
        request,
        "conta_atendimento.html",
        {
            "grupos": grupos_pagina,
            "processos_pdf_resultado": processos_pdf_resultado,
            "filtros": filtros,
            "resumo": resumo,
            "pagination": pagination,
            "consulta_indisponivel": consulta_indisponivel,
            "tipos_atendimento": TIPOS_ATENDIMENTO,
            "tiss_motivos": tiss_motivos,
            "convenios": convenios,
            "pesquisa_executada": pesquisa_executada,
        },
    )


def _triagem_atendimento_fragment(request, grupos, chave, tiss_motivos):
    """Items and forms of one attendance (remessa-atendimento) of the page."""
    for grupo in grupos:
        for rem in grupo.get("remessas") or []:
            for atd in rem.get("atendimentos") or []:
                if f"{rem['cd_remessa']}-{atd['cd_atendimento']}" == chave:
                    return render(
                        request,
                        "partials/triagem_atendimento.html",
                        {
                            "grupo": grupo,
                            "rem": rem,
                            "atd": atd,
                            "tiss_motivos": tiss_motivos,
                        },
                    )
    return HttpResponse(
        '<p class="triagem-atd-missing">Atendimento não encontrado nesta '
        "página. Refaça a pesquisa.</p>"
    )


@require_http_methods(["GET", "POST"])
def acompanhamento(request):
    if request.method == "POST":
        registro_ids = [
            item.strip()
            for item in (request.POST.get("registro_ids") or "").split(",")
            if item.strip()
        ]
        qtd_recebida = as_int_or_none(request.POST.get("qtd_recebida"))
        payload = {
            "dt_recebimento": request.POST.get("dt_recebimento") or None,
            "valor_recebido": as_float_or_zero(request.POST.get("valor_recebido")),
            "qtd_recebida": qtd_recebida,
            "observacao_recebimento": (
                request.POST.get("observacao_recebimento") or None
            ),
        }
        if not registro_ids:
            messages.error(request, "Nenhum registro selecionado para recebimento.")
            return redirect("acompanhamento")
        if qtd_recebida is None or qtd_recebida < 1:
            messages.error(
                request,
                "Informe uma quantidade recebida maior que zero.",
            )
            return redirect(request.POST.get("next") or "acompanhamento")

        try:
            for registro_id in registro_ids:
                api_patch(
                    f"{settings.API_REGISTRO_GLOSA_PATH}/{registro_id}/recebimento",
                    payload,
                )
            clear_filter_caches()
            messages.success(
                request,
                "Recebimento registrado para o processo selecionado.",
            )
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Recebimento de glosa"))

        redirect_url = request.get_full_path()
        if request.POST.get("next"):
            redirect_url = request.POST["next"]
        return redirect(redirect_url)

    filtros = request.GET.dict()
    modo = filtros.pop("modo", "kanban")
    faixa = filtros.pop("faixa", "")
    api_filtros = {
        key: value
        for key, value in filtros.items()
        if key
        in {
            "cd_remessa",
            "cd_atendimento",
            "cd_reg",
            "nm_convenio",
            "processo_original",
            "processo_recurso",
            "nm_paciente",
            "tp_atendimento",
        }
        and value
    }
    convenios = []
    prazos_convenio = []
    try:
        convenios = get_convenio_filter_options()
    except ApiError as exc:
        messages.error(request, format_api_error(exc, "Consulta de convênios"))
    try:
        prazos_payload = get_cached_dashboard_payload(
            DASHBOARD_PRAZOS_CACHE_KEY,
            PRAZOS_RECURSO_CONVENIO_PATH,
        )
        prazos_convenio = prazos_payload.get("convenios", [])
    except ApiError as exc:
        messages.error(request, format_api_error(exc, "Configuração por convênio"))

    try:
        payload = get_cached_dashboard_payload(
            ACOMPANHAMENTO_GLOSAS_CACHE_KEY,
            settings.API_REGISTRO_GLOSA_PATH,
            {"limit": DASHBOARD_GLOSAS_LIMIT},
        )
        registros = payload.get("glosas", []) if isinstance(payload, dict) else []
        registros = [
            registro
            for registro in registros
            if is_recurso_registro(registro)
            and has_internal_treatment(registro)
        ]
        convenios_desabilitados = disabled_convenio_ids(prazos_convenio)
        registros = [
            registro
            for registro in registros
            if is_active_registro(registro)
            and is_enabled_convenio_registro(registro, convenios_desabilitados)
        ]
        registros = apply_acompanhamento_filters(registros, api_filtros)
    except ApiError as exc:
        registros = []
        messages.error(request, format_api_error(exc, "Acompanhamento"))

    rows = build_acompanhamento_rows(registros)
    cards = build_acompanhamento_cards(rows)
    kanban_columns = build_kanban_columns(cards)
    if faixa:
        rows_filtradas = [
            row
            for row in rows
            if (
                "recebidas"
                if row.get("possui_recebimento")
                else row["idade_bucket"]
            )
            == faixa
        ]
    else:
        rows_filtradas = rows

    resumo = build_acompanhamento_resumo(rows_filtradas)

    return render(
        request,
        "acompanhamento.html",
        {
            "filtros": filtros,
            "modo": modo if modo in {"kanban", "tabela"} else "kanban",
            "faixa": faixa,
            "faixas": ACOMPANHAMENTO_BUCKETS,
            "kanban_columns": kanban_columns,
            "rows": rows_filtradas,
            "resumo": resumo,
            "tipos_atendimento": TIPOS_ATENDIMENTO,
            "convenios": convenios,
            "current_full_path": request.get_full_path(),
        },
    )


def glosas(request):
    try:
        registros = get_cached_api_payload("glosas", "/glosas", request.GET.dict())
    except ApiError as exc:
        registros = []
        messages.error(request, format_api_error(exc, "Glosas"))
    return render(request, "glosas.html", {"glosas": registros})


@require_http_methods(["GET", "POST"])
def remessas(request):
    if request.method == "POST":
        try:
            api_post("/remessas", request.POST.dict())
            clear_filter_caches()
            messages.success(request, "Remessa enviada para cadastro.")
            return redirect("remessas")
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Cadastro de remessa"))
    try:
        registros = get_cached_api_payload("remessas", "/remessas")
    except ApiError as exc:
        registros = []
        messages.error(request, format_api_error(exc, "Remessas"))
    return render(request, "remessas.html", {"remessas": registros})


@require_http_methods(["GET", "POST"])
def recursos(request):
    if request.method == "POST":
        processo_original = (request.POST.get("processo_original") or "").strip()
        processo_recurso = (request.POST.get("processo_recurso") or "").strip()
        try:
            api_put(PROCESSOS_RECURSO_PATH, {
                "processo_original": processo_original,
                "processo_recurso": processo_recurso,
            })
            clear_filter_caches()
            messages.success(request, f"Processo do recurso registrado para {processo_original}.")
            retorno = request.POST.get("return_query") or ""
            return redirect(f"{request.path}?{retorno}" if retorno else request.path)
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Processo do recurso"))

    filtros = {
        "processo_original": (request.GET.get("processo_original") or "").strip(),
        "paciente": (request.GET.get("paciente") or "").strip(),
        "periodo": (request.GET.get("periodo") or "").strip(),
    }
    page = as_positive_int(request.GET.get("page"), 1)
    limit = 10
    base_query = {key: value for key, value in filtros.items() if value}
    params = {**base_query, "limit": limit, "offset": (page - 1) * limit}
    expandir = request.GET.get("expandir") == "todos"
    detalhar_processo = (request.GET.get("detalhar_processo") or "").strip()
    if expandir:
        params["incluir_detalhes"] = "true"
    elif detalhar_processo:
        params["detalhar_processo"] = detalhar_processo
    payload = {"processos": [], "total": 0,
               "quantidade_com_processo_recurso": 0,
               "quantidade_sem_processo_recurso": 0}
    try:
        payload = get_cached_api_payload(
            "recursos-processos",
            PROCESSOS_RECURSO_PATH,
            params=params,
            timeout=PROCESSOS_RECURSO_TIMEOUT,
            cache_seconds=PROCESSOS_RECURSO_CACHE_SECONDS,
        )
    except ApiError as exc:
        messages.error(request, format_api_error(exc, "Recursos"))

    processos = []
    for processo_api in payload.get("processos") or []:
        cards = prepare_follow_up_glosas_cards(processo_api.get("cards") or [])
        grupos = group_follow_up_glosas_by_process(cards)
        grupo = grupos[0] if grupos else {"processo": {}, "remessas": []}
        linhas = []
        for remessa in grupo.get("remessas") or []:
            for paciente_item in remessa.get("pacientes") or []:
                for item in paciente_item.get("itens") or []:
                    linhas.append({
                        "paciente": paciente_item.get("nm_paciente") or "-",
                        "atendimento": item.get("cd_atendimento") or "-",
                        "dt_atendimento": item.get("dt_atendimento_formatada") or "-",
                        "dt_alta": item.get("dt_alta_formatada") or "-",
                        "grupo": item.get("ds_gru_fat") or item.get("ds_gru_pro") or "Grupo não informado",
                        "codigo_item": item.get("codigo_item") or "-",
                        "descricao": item.get("descricao") or "-",
                        "valor_processado": as_float_or_zero(item.get("valor_processado")),
                        "valor_glosa": as_float_or_zero(item.get("valor_glosa")),
                        "valor_liberado": as_float_or_zero(item.get("valor_liberado")),
                        "valor_tratado": as_float_or_zero(item.get("valor_total_tratado")),
                    })
        grupo.update({
            "processo_original": processo_api.get("processo_original"),
            "processo_recurso": processo_api.get("processo_recurso") or "",
            "detalhes_carregados": bool(processo_api.get("detalhes_carregados")),
            "linhas": linhas,
        })
        processos.append(grupo)

    total = as_int_or_zero(payload.get("total"))
    total_pages = max(ceil(total / limit), 1)
    pagination = {
        "page": page, "total_pages": total_pages,
        "has_previous": page > 1, "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**base_query, 'page': page - 1})}" if page > 1 else "",
        "next_url": f"?{urlencode({**base_query, 'page': page + 1})}" if page < total_pages else "",
        "page_options": range(1, total_pages + 1), "query": base_query,
        "total": total, "start": (page - 1) * limit + 1 if total else 0,
        "end": min(page * limit, total),
    }
    return render(request, "recursos.html", {
        "processos": processos, "filtros": filtros, "resumo": payload,
        "pagination": pagination, "expandir": expandir,
        "return_query": urlencode({**base_query, "page": page}),
    })


@require_http_methods(["GET", "POST"])
def recebimentos(request):
    if request.method == "POST":
        try:
            api_post("/recebimentos", request.POST.dict())
            clear_filter_caches()
            messages.success(request, "Recebimento enviado para cadastro.")
            return redirect("recebimentos")
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Cadastro de recebimento"))
    try:
        registros = get_cached_api_payload("recebimentos", "/recebimentos")
    except ApiError as exc:
        registros = []
        messages.error(request, format_api_error(exc, "Recebimentos"))
    return render(request, "recebimentos.html", {"recebimentos": registros})


def build_conciliacao_faturamento_payload(data):
    try:
        notas = json.loads(data.get("notas_json") or "[]")
    except (TypeError, ValueError) as exc:
        raise ValueError("A lista de NFS-e informada é inválida.") from exc

    if not isinstance(notas, list):
        raise ValueError("A lista de NFS-e informada é inválida.")
    for nota in notas:
        if not isinstance(nota, dict):
            raise ValueError("A lista de NFS-e informada é inválida.")
        valor_liquido = as_float_or_none(
            nota.pop("valor_liquido_nfse", None)
        )
        valor_bruto_legado = as_float_or_none(
            nota.pop("valor_bruto_remessa", None)
        )
        if valor_liquido is None and valor_bruto_legado is None:
            continue
        valor_glosado = as_float_or_zero(nota.get("valor_glosado"))
        valor_impostos = as_float_or_zero(nota.get("valor_impostos"))
        if valor_impostos < 0:
            raise ValueError("O total das retenções não pode ser negativo.")
        if valor_glosado < 0:
            raise ValueError("O valor glosado não pode ser negativo.")
        if valor_liquido is None:
            valor_liquido = (
                valor_bruto_legado - valor_glosado - valor_impostos
            )
        valor_liquido = round(valor_liquido, 2)
        if valor_liquido <= 0:
            raise ValueError(
                "O valor líquido conciliado da NFS-e deve ser maior que zero."
            )
        nota["valor_alocado"] = f"{valor_liquido:.2f}"
        nota["sn_glosado"] = valor_glosado > 0
    cd_remessa = as_int_or_none(data.get("cd_remessa"))
    if cd_remessa is None or cd_remessa <= 0:
        raise ValueError("Informe uma remessa válida para a conciliação.")

    return {
        "cd_remessa": cd_remessa,
        "processo_recebimento": (data.get("processo_recebimento") or "").strip(),
        "notas": notas,
    }


def build_recebimento_remessa_payload(data):
    conciliacao_id = as_int_or_none(data.get("conciliacao_id"))
    cd_remessa = as_int_or_none(data.get("cd_remessa"))
    conta_bancaria_id = as_int_or_none(data.get("conta_bancaria_id"))
    numero_nfse = (data.get("numero_nfse") or "").strip()
    data_recebimento = data.get("data_recebimento") or None
    valor_recebido = as_float_or_none(data.get("valor_recebido"))
    if cd_remessa is None or cd_remessa <= 0:
        raise ValueError("Informe uma remessa válida para o recebimento.")
    if not numero_nfse:
        raise ValueError("Informe a NFS-e conciliada ao recebimento.")
    if not data_recebimento:
        raise ValueError("Informe a data do recebimento.")
    if valor_recebido is None or valor_recebido <= 0:
        raise ValueError("Informe um valor recebido maior que zero.")
    if conta_bancaria_id is None or conta_bancaria_id <= 0:
        raise ValueError("Selecione a conta bancária do recebimento.")
    return {
        "conciliacao_id": conciliacao_id,
        "cd_remessa": cd_remessa,
        "numero_nfse": numero_nfse,
        "data_recebimento": data_recebimento,
        "valor_recebido": f"{valor_recebido:.2f}",
        "conta_bancaria_id": conta_bancaria_id,
        "conta_plano_contas": (
            data.get("conta_plano_contas") or ""
        ).strip()
        or None,
        "conta_centro_custo": (
            data.get("conta_centro_custo") or ""
        ).strip()
        or None,
        "lancamento_extrato_id": as_int_or_none(
            data.get("lancamento_extrato_id")
        ),
    }


def build_edicao_conciliacao_payload(data):
    processo_recebimento = (
        data.get("processo_recebimento") or ""
    ).strip()
    data_previsao = data.get("data_previsao_recebimento") or None
    if not processo_recebimento:
        raise ValueError("Informe o processo de recebimento.")
    if not data_previsao:
        raise ValueError("Informe a data de previsão de recebimento.")
    payload = {
        "processo_recebimento": processo_recebimento,
        "data_previsao_recebimento": data_previsao,
    }
    codigos = (
        data.getlist("cd_remessa")
        if hasattr(data, "getlist")
        else data.get("cd_remessa", [])
    )
    if isinstance(codigos, str):
        codigos = [codigos]
    remessas = []
    codigos_informados = set()
    for codigo_bruto in codigos:
        cd_remessa = as_int_or_none(codigo_bruto)
        if cd_remessa is None or cd_remessa <= 0:
            raise ValueError("Informe uma remessa válida para a edição.")
        if cd_remessa in codigos_informados:
            raise ValueError("Uma remessa não pode ser informada duas vezes.")
        codigos_informados.add(cd_remessa)
        valor_glosado = as_float_or_none(
            data.get(f"valor_glosado_{cd_remessa}")
        )
        valor_recebido = as_float_or_none(
            data.get(f"valor_recebido_{cd_remessa}")
        )
        valor_impostos = as_float_or_none(
            data.get(f"valor_impostos_{cd_remessa}")
        )
        if valor_impostos is None:
            valor_impostos = 0.0
        if valor_glosado is None or valor_glosado < 0:
            raise ValueError(
                f"Informe um valor de glosa válido para a remessa "
                f"{cd_remessa}."
            )
        if valor_recebido is None or valor_recebido <= 0:
            raise ValueError(
                f"Informe um valor recebido maior que zero para a remessa "
                f"{cd_remessa}."
            )
        if valor_impostos < 0:
            raise ValueError(
                f"Informe um total de retenções válido para a remessa "
                f"{cd_remessa}."
            )
        remessas.append(
            {
                "cd_remessa": cd_remessa,
                "valor_glosado": f"{valor_glosado:.2f}",
                "valor_recebido": f"{valor_recebido:.2f}",
                "valor_impostos": f"{valor_impostos:.2f}",
            }
        )
    if remessas:
        payload["remessas"] = remessas
    return payload


def build_alteracoes_auditoria_conciliacao(evento):
    anteriores = evento.get("dados_anteriores") or {}
    novos = evento.get("dados_novos") or {}
    if evento.get("acao") == "criacao" or not novos:
        return []

    def formatar(valor, tipo="texto"):
        if valor in (None, ""):
            return "-"
        if tipo == "moeda":
            return f"R$ {format_brl_input(valor)}"
        if tipo == "data":
            return format_api_date(valor)
        if tipo == "booleano":
            return "Ativa" if valor else "Inativa"
        return str(valor)

    alteracoes = []

    def adicionar(campo, anterior, novo, tipo="texto"):
        if anterior == novo:
            return
        alteracoes.append(
            {
                "campo": campo,
                "anterior": formatar(anterior, tipo),
                "novo": formatar(novo, tipo),
            }
        )

    adicionar(
        "Processo de recebimento",
        anteriores.get("processo_recebimento"),
        novos.get("processo_recebimento"),
    )
    adicionar(
        "Previsão de recebimento",
        anteriores.get("data_previsao_recebimento"),
        novos.get("data_previsao_recebimento"),
        "data",
    )
    if "ativo" in anteriores and "ativo" in novos:
        adicionar(
            "Situação",
            anteriores.get("ativo"),
            novos.get("ativo"),
            "booleano",
        )

    remessas_anteriores = {
        str(remessa.get("cd_remessa")): remessa
        for remessa in anteriores.get("remessas", [])
    }
    remessas_novas = {
        str(remessa.get("cd_remessa")): remessa
        for remessa in novos.get("remessas", [])
    }
    for cd_remessa in sorted(
        set(remessas_anteriores) | set(remessas_novas)
    ):
        anterior = remessas_anteriores.get(cd_remessa, {})
        novo = remessas_novas.get(cd_remessa, {})
        adicionar(
            f"Valor recebido · remessa {cd_remessa}",
            anterior.get("valor_alocado_nfse"),
            novo.get("valor_alocado_nfse"),
            "moeda",
        )
        adicionar(
            f"Valor glosado · remessa {cd_remessa}",
            anterior.get("valor_glosado"),
            novo.get("valor_glosado"),
            "moeda",
        )
        adicionar(
            f"Total das retenções · remessa {cd_remessa}",
            anterior.get("valor_impostos"),
            novo.get("valor_impostos"),
            "moeda",
        )

    recebimento_anterior = anteriores.get("recebimento") or {}
    recebimento_novo = novos.get("recebimento") or {}
    if recebimento_anterior or recebimento_novo:
        adicionar(
            "Data do recebimento bancário",
            recebimento_anterior.get("data_recebimento"),
            recebimento_novo.get("data_recebimento"),
            "data",
        )
        adicionar(
            "Valor do recebimento bancário",
            recebimento_anterior.get("valor_recebido"),
            recebimento_novo.get("valor_recebido"),
            "moeda",
        )
        adicionar(
            "Conta bancária do recebimento",
            recebimento_anterior.get("conta_bancaria_id"),
            recebimento_novo.get("conta_bancaria_id"),
        )
        adicionar(
            "Conta do plano de contas",
            recebimento_anterior.get("conta_plano_contas"),
            recebimento_novo.get("conta_plano_contas"),
        )
        adicionar(
            "Conta do centro de custo",
            recebimento_anterior.get("conta_centro_custo"),
            recebimento_novo.get("conta_centro_custo"),
        )
        adicionar(
            "Lançamento financeiro",
            recebimento_anterior.get("lancamento_extrato_id"),
            recebimento_novo.get("lancamento_extrato_id"),
        )
    return alteracoes


@require_http_methods(["GET", "POST"])
def conciliacao_faturamento(request):
    (
        page,
        page_size,
        filtros,
        remessas_params,
        remessas_cache_key,
        remessas_snapshot_key,
    ) = _conciliacao_remessas_cache_context(request)
    if request.method == "POST":
        try:
            payload = build_conciliacao_faturamento_payload(request.POST)
            cd_remessa = payload.pop("cd_remessa")
            remessas_cached_payload = cache.get(
                remessas_cache_key
            ) or cache.get(remessas_snapshot_key)
            api_response = api_post(
                f"{CONCILIACAO_FATURAMENTO_PATH}/remessas/"
                f"{cd_remessa}/conciliar",
                payload,
            )
            clear_filter_caches()
            # Keys carry the cache version, which the save just advanced.
            (
                *_,
                remessas_cache_key,
                remessas_snapshot_key,
            ) = _conciliacao_remessas_cache_context(request)
            _restore_conciliacao_remessas_cache(
                remessas_cache_key,
                remessas_snapshot_key,
                remessas_cached_payload,
                api_response,
            )
            messages.success(request, "Remessa conciliada com sucesso.")
            return redirect(request.get_full_path())
        except (ApiError, ValueError) as exc:
            if isinstance(exc, ApiError):
                error_message = extract_api_error_message(exc)
            else:
                error_message = str(exc)
            messages.error(request, error_message)

    offset = remessas_params["offset"]

    try:
        remessas_payload = get_cached_api_payload(
            "financeiro:remessas-conciliacao",
            f"{CONCILIACAO_FATURAMENTO_PATH}/remessas",
            params=remessas_params,
        )
        cache.set(remessas_snapshot_key, deepcopy(remessas_payload), 900)
        remessas = remessas_payload.get("remessas", [])
        total_remessas = int(
            remessas_payload.get("total", len(remessas))
        )
        valor_total_pendente = remessas_payload.get(
            "valor_total_nao_conciliado",
            0,
        )
        valor_total_conciliado = remessas_payload.get(
            "valor_total_conciliado",
            0,
        )
    except ApiError as exc:
        remessas = []
        total_remessas = 0
        valor_total_pendente = 0
        valor_total_conciliado = 0
        messages.error(
            request,
            format_api_error(exc, "Conciliação Manual"),
        )

    try:
        contas_payload = get_cached_api_payload(
            "financeiro:contas-bancarias",
            CONTAS_BANCARIAS_PATH,
        )
        contas_bancarias = contas_payload.get("contas", [])
    except ApiError as exc:
        contas_bancarias = []
        messages.error(request, format_api_error(exc, "Contas bancárias"))

    total_pages = max(ceil(total_remessas / page_size), 1)
    base_query = {
        key: value for key, value in filtros.items() if value
    }
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )

    page_options = [
        {"number": number, "selected": number == page}
        for number in range(1, total_pages + 1)
    ]
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": page_options,
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "start": offset + 1 if remessas and total_remessas else 0,
        "end": min(offset + len(remessas), total_remessas),
        "total": total_remessas,
        "query": base_query,
    }
    return render(
        request,
        "conciliacao_faturamento.html",
        {
            "remessas": remessas,
            "contas_bancarias": contas_bancarias,
            "filtros": filtros,
            "convenios": get_convenio_dropdown_options(
                filtros["convenio"]
            ),
            "total_remessas": total_remessas,
            "valor_total_conciliado": valor_total_conciliado,
            "valor_total_pendente": valor_total_pendente,
            "pagination": pagination,
        },
    )


@require_http_methods(["GET", "POST"])
def conciliacoes_sem_recebimento(request):
    if request.method == "POST":
        form_action = request.POST.get("form_action") or "recebimento"
        try:
            if form_action == "editar_recebimento":
                recebimento_id = as_int_or_none(
                    request.POST.get("recebimento_id")
                )
                if recebimento_id is None:
                    raise ValueError("Informe um recebimento válido.")
                api_patch(
                    f"{CONCILIACAO_FATURAMENTO_PATH}/"
                    f"recebimentos-remessas/{recebimento_id}",
                    build_recebimento_remessa_payload(request.POST),
                )
                clear_filter_caches()
                messages.success(
                    request,
                    "Recebimento financeiro atualizado com sucesso.",
                )
                return redirect(request.get_full_path())
            if form_action == "excluir_recebimento":
                recebimento_id = as_int_or_none(
                    request.POST.get("recebimento_id")
                )
                if recebimento_id is None:
                    raise ValueError("Informe um recebimento válido.")
                api_delete(
                    f"{CONCILIACAO_FATURAMENTO_PATH}/"
                    f"recebimentos-remessas/{recebimento_id}"
                )
                clear_filter_caches()
                messages.success(
                    request,
                    "Recebimento financeiro excluído com sucesso.",
                )
                return redirect(request.get_full_path())
            if form_action == "editar_conciliacao":
                conciliacao_id = as_int_or_none(
                    request.POST.get("conciliacao_id")
                )
                if conciliacao_id is None:
                    raise ValueError("Informe uma conciliação válida.")
                api_put(
                    f"{CONCILIACOES_GERENCIAMENTO_PATH}/{conciliacao_id}",
                    build_edicao_conciliacao_payload(request.POST),
                )
                clear_filter_caches()
                messages.success(
                    request,
                    "Conciliação atualizada com sucesso.",
                )
                return redirect(request.get_full_path())
            if form_action == "inativar_conciliacao":
                conciliacao_id = as_int_or_none(
                    request.POST.get("conciliacao_id")
                )
                if conciliacao_id is None:
                    raise ValueError("Informe uma conciliação válida.")
                api_delete(
                    f"{CONCILIACOES_GERENCIAMENTO_PATH}/{conciliacao_id}"
                )
                clear_filter_caches()
                messages.success(
                    request,
                    "Conciliação inativada com sucesso.",
                )
                return redirect(request.get_full_path())
            recebimento_payload = build_recebimento_remessa_payload(
                request.POST
            )
            api_post(
                f"{CONCILIACAO_FATURAMENTO_PATH}/recebimentos-remessas",
                recebimento_payload,
            )
            clear_filter_caches()
            messages.success(
                request,
                (
                    "Recebimento da NFS-e registrado com sucesso para a "
                    f"remessa {recebimento_payload['cd_remessa']}."
                ),
            )
            return redirect(request.get_full_path())
        except ApiError as exc:
            messages.error(request, extract_api_error_message(exc))
        except ValueError as exc:
            messages.error(request, str(exc))

    try:
        page = max(int(request.GET.get("page") or 1), 1)
    except ValueError:
        page = 1
    page_size = 25
    filtros = {
        "numero_nfse": (request.GET.get("numero_nfse") or "").strip(),
        "cd_remessa": (request.GET.get("cd_remessa") or "").strip(),
        "convenio": (request.GET.get("convenio") or "").strip(),
        "processo_recebimento": (
            request.GET.get("processo_recebimento") or ""
        ).strip(),
    }
    offset = (page - 1) * page_size

    try:
        payload = get_cached_api_payload(
            "financeiro:conciliacoes-sem-recebimento:v3",
            CONCILIACOES_SEM_RECEBIMENTO_PATH,
            params={
                **{key: value or None for key, value in filtros.items()},
                "limit": page_size,
                "offset": offset,
            },
        )
        conciliacoes = payload.get("conciliacoes", [])
        total_conciliacoes = int(payload.get("total", len(conciliacoes)))
        total_remessas_sem_recebimento = int(
            payload.get("total_remessas_sem_recebimento", 0)
        )
        valor_total_pendente = payload.get("valor_total_pendente", 0)
        valor_total_recebido = payload.get("valor_total_recebido", 0)
    except ApiError as exc:
        conciliacoes = []
        total_conciliacoes = 0
        total_remessas_sem_recebimento = 0
        valor_total_pendente = 0
        valor_total_recebido = 0
        messages.error(
            request,
            format_api_error(exc, "Conciliação Financeira"),
        )

    try:
        contas_payload = get_cached_api_payload(
            "financeiro:contas-bancarias",
            CONTAS_BANCARIAS_PATH,
        )
        contas_bancarias = contas_payload.get("contas", [])
    except ApiError as exc:
        contas_bancarias = []
        messages.error(request, format_api_error(exc, "Contas bancárias"))

    contas_por_id = {
        str(conta.get("id")): conta for conta in contas_bancarias
    }
    for remessa in conciliacoes:
        for nota in remessa.get("notas", []):
            for recebimento in nota.get("recebimentos", []):
                conta_bancaria_id = recebimento.get("conta_bancaria_id")
                recebimento["conta_bancaria_label"] = (
                    format_conta_bancaria_label(
                        contas_por_id.get(str(conta_bancaria_id)),
                        conta_bancaria_id,
                    )
                )
                (
                    recebimento["conta_bancaria_banco"],
                    separator,
                    recebimento["conta_bancaria_dados"],
                ) = recebimento["conta_bancaria_label"].partition(" · ")
                if not separator:
                    recebimento["conta_bancaria_dados"] = "-"

    total_pages = max(ceil(total_conciliacoes / page_size), 1)
    base_query = {
        key: value for key, value in filtros.items() if value
    }
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "total": total_conciliacoes,
        "query": base_query,
    }
    return render(
        request,
        "conciliacoes_sem_recebimento.html",
        {
            "conciliacoes": conciliacoes,
            "filtros": filtros,
            "convenios": get_convenio_dropdown_options(
                filtros["convenio"]
            ),
            "total_conciliacoes": total_conciliacoes,
            "total_remessas_sem_recebimento": (
                total_remessas_sem_recebimento
            ),
            "valor_total_pendente": valor_total_pendente,
            "valor_total_recebido": valor_total_recebido,
            "contas_bancarias": contas_bancarias,
            "pagination": pagination,
        },
    )


@require_http_methods(["GET"])
def conciliacoes_financeiras(request):
    try:
        page = max(int(request.GET.get("page") or 1), 1)
    except ValueError:
        page = 1
    page_size = 25
    filtros = {
        "numero_nfse": (
            request.GET.get("numero_nfse") or ""
        ).strip(),
        "cd_remessa": (request.GET.get("cd_remessa") or "").strip(),
        "convenio": (request.GET.get("convenio") or "").strip(),
        "processo_recebimento": (
            request.GET.get("processo_recebimento") or ""
        ).strip(),
        "situacao": (request.GET.get("situacao") or "").strip(),
        "incluir_inativas": (
            "true" if request.GET.get("incluir_inativas") else "false"
        ),
    }
    offset = (page - 1) * page_size
    try:
        payload = api_get(
            CONCILIACOES_GERENCIAMENTO_PATH,
            params={
                "numero_nfse": filtros["numero_nfse"] or None,
                "cd_remessa": filtros["cd_remessa"] or None,
                "convenio": filtros["convenio"] or None,
                "processo_recebimento": (
                    filtros["processo_recebimento"] or None
                ),
                "situacao": filtros["situacao"] or None,
                "incluir_inativas": filtros["incluir_inativas"],
                "limit": page_size,
                "offset": offset,
            },
        )
        conciliacoes = payload.get("conciliacoes", [])
        total = int(payload.get("total", len(conciliacoes)))
        resumo = {
            "ativas": int(payload.get("total_ativas", 0)),
            "inativas": int(payload.get("total_inativas", 0)),
            "recebidas": int(payload.get("total_recebidas", 0)),
            "sem_recebimento": int(
                payload.get("total_sem_recebimento", 0)
            ),
        }
    except ApiError as exc:
        conciliacoes = []
        total = 0
        resumo = {
            "ativas": 0,
            "inativas": 0,
            "recebidas": 0,
            "sem_recebimento": 0,
        }
        messages.error(
            request,
            format_api_error(exc, "Consulta de conciliações"),
        )
    contas_por_id = {}
    if any(
        nota.get("recebimentos")
        for remessa in conciliacoes
        for nota in remessa.get("notas", [])
    ):
        try:
            contas_payload = get_cached_api_payload(
                "financeiro:contas-bancarias",
                CONTAS_BANCARIAS_PATH,
            )
            contas_por_id = {
                str(conta.get("id")): conta
                for conta in contas_payload.get("contas", [])
            }
        except ApiError:
            pass
    for remessa in conciliacoes:
        conciliacoes_ids = {
            nota.get("id") for nota in remessa.get("notas", [])
        }
        for evento in remessa.get("auditoria", []):
            evento["alteracoes"] = build_alteracoes_auditoria_conciliacao(
                evento
            )
            evento["numero_nfse"] = (
                evento.get("numero_nfse")
                or (evento.get("dados_novos") or {}).get("numero_nfse")
                or (evento.get("dados_anteriores") or {}).get(
                    "numero_nfse"
                )
                or "-"
            )
            evento["tipo_acao_label"] = {
                "criacao": "INCLUSÃO",
                "criacao_migrada": "INCLUSÃO",
                "edicao": "MODIFICAÇÃO",
                "inativacao": "EXCLUSÃO",
                "recebimento": "RECEBIMENTO",
                "edicao_recebimento": "MODIFICAÇÃO",
                "exclusao_recebimento": "EXCLUSÃO",
            }.get(evento.get("acao"), "EVENTO")
            evento["vinculo_anterior"] = (
                evento.get("conciliacao_origem_id") is not None
                and evento.get("conciliacao_origem_id")
                not in conciliacoes_ids
            )
        for nota in remessa.get("notas", []):
            for recebimento in nota.get("recebimentos", []):
                conta_bancaria_id = recebimento.get("conta_bancaria_id")
                recebimento["conta_bancaria_label"] = (
                    format_conta_bancaria_label(
                        contas_por_id.get(str(conta_bancaria_id)),
                        conta_bancaria_id,
                    )
                )
    base_query = {
        key: value
        for key, value in filtros.items()
        if value and not (key == "incluir_inativas" and value == "false")
    }
    total_pages = max(ceil(total / page_size), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode({**base_query, 'page': total_pages})}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**base_query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**base_query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "total": total,
        "query": base_query,
    }
    return render(
        request,
        "conciliacoes_financeiras.html",
        {
            "conciliacoes": conciliacoes,
            "filtros": filtros,
            "convenios": get_convenio_dropdown_options(
                filtros["convenio"]
            ),
            "resumo": resumo,
            "pagination": pagination,
        },
    )


def _contas_pagar(request, modo):
    route_name = f"contas_pagar_{modo}"
    if request.method == "POST" and modo == "gestao":
        try:
            if request.POST.get("form_action") != "orcamento_salvar":
                return HttpResponse(status=400)
            if not request.POST.get("competencia"):
                raise ValueError("Competência obrigatória.")
            competencia = month_start(request.POST.get("competencia"))
            api_put(f"{CONTAS_PAGAR_PATH}/orcamento/{competencia}",
                    {"valor": request.POST.get("valor_orcamento") or ""})
            messages.success(request, "Orçamento mensal salvo. Nenhum pagamento foi executado.")
        except ValueError:
            messages.error(request, "Competência inválida.")
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Orçamento mensal"))
        query = request.GET.copy()
        query["competencia"] = request.POST.get("competencia", "")
        return redirect(f"{reverse(route_name)}?{query.urlencode()}")
    if request.method == "POST":
        codigo = as_int_or_none(request.POST.get("codigo_fornecedor"))
        action = request.POST.get("form_action")
        codigo_parcela = as_int_or_none(request.POST.get("codigo_parcela"))
        pagamento_id = as_int_or_none(request.POST.get("pagamento_id"))
        if not codigo:
            messages.error(request, "Fornecedor inválido.")
        else:
            try:
                if action in {
                    "pagamento_salvar",
                    "pagamento_atualizar",
                    "pagamento_excluir",
                } and not codigo_parcela:
                    messages.error(request, "Título inválido.")
                elif action in {
                    "pagamento_atualizar",
                    "pagamento_excluir",
                } and not pagamento_id:
                    messages.error(request, "Pagamento inválido.")
                elif action == "pagamento_excluir" and pagamento_id:
                    api_delete(
                        f"{CONTAS_PAGAR_PATH}/fornecedores/{codigo}"
                        f"/titulos/{codigo_parcela}/pagamentos/{pagamento_id}"
                    )
                    messages.success(request, "Pagamento excluído com sucesso.")
                elif action in {"pagamento_salvar", "pagamento_atualizar"}:
                    pagamento = {
                        "data_pagamento": request.POST.get("data_pagamento"),
                        "valor_pago": as_float_or_zero(
                            request.POST.get("valor_pago")
                        ),
                        "banco": request.POST.get("banco") or "",
                        "agencia": request.POST.get("agencia") or "",
                        "numero_conta": request.POST.get("numero_conta") or "",
                        "observacao": request.POST.get("observacao") or None,
                    }
                    caminho = (
                        f"{CONTAS_PAGAR_PATH}/fornecedores/{codigo}"
                        f"/titulos/{codigo_parcela}/pagamentos"
                    )
                    if action == "pagamento_atualizar" and pagamento_id:
                        api_put(f"{caminho}/{pagamento_id}", pagamento)
                        messages.success(
                            request, "Pagamento atualizado com sucesso."
                        )
                    else:
                        api_post(caminho, pagamento)
                        messages.success(
                            request, "Pagamento informado com sucesso."
                        )
                elif action == "excluir":
                    api_delete(f"{CONTAS_PAGAR_PATH}/fornecedores/{codigo}")
                    messages.success(request, "Dados operacionais excluídos. Os títulos do Oracle foram preservados.")
                else:
                    api_put(
                        f"{CONTAS_PAGAR_PATH}/fornecedores/{codigo}",
                        {
                            "critico": bool(request.POST.get("critico")),
                            "pagamento_imediato": as_float_or_zero(request.POST.get("pagamento_imediato")),
                            "status": request.POST.get("status") or "PENDENTE",
                            "responsavel": request.POST.get("responsavel") or None,
                            "proxima_acao": request.POST.get("proxima_acao") or None,
                            "data_proxima_acao": request.POST.get("data_proxima_acao") or None,
                            "condicao_negociada": request.POST.get("condicao_negociada") or None,
                            "observacao": request.POST.get("observacao") or None,
                        },
                    )
                    messages.success(request, "Tratamento do fornecedor salvo com sucesso.")
            except ApiError as exc:
                messages.error(request, format_api_error(exc, "Contas a Pagar"))
        query = request.GET.urlencode()
        return redirect(f"{reverse(route_name)}{'?' + query if query else ''}")

    page = as_positive_int(request.GET.get("page"), 1)
    filtros = {
        "q": (request.GET.get("q") or "").strip(),
        "criticidade": request.GET.get("criticidade") or "todos",
        "status": (request.GET.get("status") or "").strip(),
        "data_inicio": (request.GET.get("data_inicio") or "").strip(),
        "data_fim": (request.GET.get("data_fim") or "").strip(),
    }
    filtros.update(extra_filters(request.GET))
    # Account classification accepts several values ("A|B", or the
    # parameter repeated); MV names have no "|".
    classificacao = "|".join(sorted({
        nome.strip()
        for valor in request.GET.getlist("classificacao")
        for nome in valor.split("|")
        if nome.strip()
    }))[:2000]
    if classificacao:
        filtros["classificacao"] = classificacao
    if modo in {"operacao", "gestao"}:
        empresa = (request.GET.get("empresa") or "").strip()
        if empresa.isdigit():
            filtros["empresa"] = empresa
    if modo == "operacao":
        recorrencia = (request.GET.get("recorrencia") or "").strip()
        if recorrencia in dict(RECORRENCIA_ATALHOS):
            filtros["recorrencia"] = recorrencia
        # Tipo do título com a regra das Decisões de pagamento.
        tipo = (request.GET.get("tipo") or "").strip()
        if tipo in dict(TIPOS_TITULO):
            filtros["tipo"] = tipo
    if modo in {"operacao", "gestao"}:
        for key in ("fornecedores_ids", "quadrante", "ordenar"):
            value = (request.GET.get(key) or "").strip()
            if value and value not in {"todos", "prioridade"}:
                filtros[key] = value
    if modo == "gestao":
        filtros["criticidade"] = "todos"
    if modo == "operacao":
        filtros.update(summary_card_filters(request.GET))
    # Contas Vencidas lists paid titles beside the open ones, and suppliers
    # whose titles are all paid (list, picker, detail and export); totals and
    # summary stay on open titles.
    from . import provisoes
    params_operacao = (
        {"incluir_pagos": "true", "excluir_provisoes_oc": "true"}
        if modo == "operacao" else {"excluir_provisoes_oc": "true"}
    )

    if modo == "operacao" and request.GET.get("visao") == "provisoes":
        try:
            data = api_get(CONTAS_PAGAR_PATH, params={
                **provisoes.escopo(filtros), "painel_previsoes": "lista", "exportar": "true",
            }, timeout=45)
            return provisoes.painel(request, data, filtros)
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Provisões"))
            return redirect(reverse(route_name))

    faixa_acordo = filtros.get("componente") if filtros.get("componente") in (
        "acordos_vencidos", "acordos_a_vencer"
    ) else None
    if modo == "operacao" and (request.GET.get("export") in ("vencidos","divida")
                               or (faixa_acordo and request.GET.get("export") == "xlsx")):
        try:
            data = api_get(CONTAS_PAGAR_PATH, params={
                **filtros, "exportar": "true", "excluir_provisoes_oc": "true",
            }, timeout=90)
            if int(data.get("total_pages") or 1) != 1 or data.get("dados_mv_em"):
                raise ApiError("Sem leitura atual completa. Tente novamente.")
            return provisoes.vencidos(data, incluir_acordos=request.GET.get("export") == "divida", faixa=faixa_acordo)
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Vencidos"))
            return redirect(f"{reverse(route_name)}?{urlencode(filtros)}")

    if modo in {"operacao", "gestao"} and request.GET.get("export") == "xlsx":
        try:
            result = api_get(
                CONTAS_PAGAR_PATH,
                params={**filtros, "exportar": "true", **params_operacao},
                # Quase 100 mil títulos: a API leva de 38 a 64 s. O restante
                # até os 120 s do gunicorn/nginx é para montar a planilha.
                timeout=90,
            )
            if int(result.get("total_pages") or 1) != 1:
                raise ApiError("A API de exporta??o precisa ser atualizada.")
            fornecedores = result.get("fornecedores", [])
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Exportação de contas vencidas"))
            return redirect(f"{reverse(route_name)}?{urlencode(filtros)}")
        response = HttpResponse(
            build_payables_workbook(fornecedores),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        nome_arquivo = "contas-vencidas" if modo == "operacao" else "contas-a-pagar-gestao"
        response["Content-Disposition"] = f'attachment; filename="{nome_arquivo}.xlsx"'
        response["Cache-Control"] = "private, no-store"
        return response

    if request.method == "GET" and not request.GET.get("fragmento") and "detalhes_fornecedor" not in request.GET:
        response = render(request, "payables_entry.html", {"modo": modo})
        response["Cache-Control"] = "private, no-store"
        return response
    try:
        competencia = month_start(request.GET.get("competencia"))
    except ValueError:
        competencia = month_start(None)
        messages.error(request, "Competência inválida; exibindo o mês atual.")
    if request.method == "GET" and request.GET.get("fragmento") == "matriz":
        if modo != "gestao":
            return HttpResponse("Consulta não disponível.", status=404)
        try:
            matriz = api_get(f"{CONTAS_PAGAR_PATH}/matriz",
                params={**filtros, "competencia": competencia}, timeout=45)
            if "linhas" not in matriz:
                raise ValueError("Resposta incompleta")
            decorate_matrix(matriz, filtros)
        except (ApiError, ValueError):
            return HttpResponse("Matriz indisponível. Tente novamente.", status=503)
        response = render(request, "partials/payables_matrix.html", {
            "matriz": matriz, "filtros": filtros, "competencia_mes": competencia[:7],
        })
        response["Cache-Control"] = "private, no-store"
        response["X-ReceitaCerta-Fragment"] = "payables-matrix"
        return response
    if request.method == "GET" and "detalhes_fornecedor" in request.GET:
        codigo = request.GET.get("detalhes_fornecedor", "")
        selecionados = {item.strip() for item in filtros.get("fornecedores_ids", "").split(",") if item.strip()}
        if not codigo or (selecionados and codigo not in selecionados):
            return HttpResponse("Fornecedor não disponível nesta pesquisa.", status=404)
        try:
            detalhe = api_get(CONTAS_PAGAR_PATH,
                params={**filtros, "fornecedores_ids": codigo, "exportar": "true", **params_operacao},
                timeout=45)
        except ApiError:
            return HttpResponse("Títulos indisponíveis. Tente novamente.", status=503)
        encontrados = [item for item in detalhe.get("fornecedores", []) if str(item.get("codigo_fornecedor")) == codigo]
        if len(encontrados) != 1:
            return HttpResponse("Fornecedor não disponível nesta pesquisa.", status=404)
        decorate_suppliers(encontrados)
        response = render(request, "partials/payables_supplier_details.html", {
            "fornecedor": encontrados[0], "modo": modo,
        })
        response["Cache-Control"] = "private, no-store"
        response["X-ReceitaCerta-Fragment"] = "payables-detail"
        return response
    try:
        payload = api_get(
            CONTAS_PAGAR_PATH,
            params={**filtros, "page": page, "page_size": 20, "incluir_titulos": "false",
                    **({"incluir_opcoes": "true"} if modo in {"operacao", "gestao"} else {}),

                    **params_operacao},
            timeout=45,
        )
    except ApiError as exc:
        if request.GET.get("fragmento") == "resumo":
            return HttpResponse("Consulta ao MV indisponível. Tente novamente.", status=503)
        payload = {"fornecedores": [], "total": 0, "total_pages": 1, "resumo": {}, "historico": []}
        messages.error(request, format_api_error(exc, "Contas a Pagar"))
    decorate_suppliers(payload.get("fornecedores", []))
    matriz = None
    opcoes_fornecedores = payload.get("opcoes_fornecedores", [])
    nomes = {str(item["codigo"]): item["nome"] for item in opcoes_fornecedores}
    selecionados_fornecedores = [
        {"codigo": codigo, "nome": nomes.get(codigo, "Fornecedor " + codigo)}
        for codigo in dict.fromkeys(
            codigo.strip() for codigo in filtros.get("fornecedores_ids", "").split(",")
            if codigo.strip()
        )
    ]
    nomes_classificacao = {
        item["valor"]: item["nome"]
        for item in payload.get("opcoes_classificacao", [])
    }
    selecionados_classificacao = [
        {"codigo": valor, "nome": nomes_classificacao.get(valor, valor)}
        for valor in filtros.get("classificacao", "").split("|")
        if valor
    ]
    total_pages = max(int(payload.get("total_pages") or 1), 1)
    if page > total_pages:
        redirect_filters = {**filtros, "page": total_pages}
        if modo == "gestao":
            redirect_filters["competencia"] = competencia[:7]
        target = f"{reverse(route_name)}?{urlencode(redirect_filters)}"
        if request.GET.get("fragmento") == "resumo":
            return HttpResponse(status=409, headers={"X-ReceitaCerta-Redirect": target})
        return redirect(target)
    query = {key: value for key, value in filtros.items() if value and value != "todos"}
    if modo == "gestao":
        query["competencia"] = competencia[:7]
    pagination = {
        "page": page,
        "total": int(payload.get("total") or 0),
        "total_pages": total_pages,
        "page_options": [{"number": number, "selected": number == page} for number in range(1, total_pages + 1)],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**query, 'page': page - 1})}" if page > 1 else "",
        "next_url": f"?{urlencode({**query, 'page': page + 1})}" if page < total_pages else "",
        "start": ((page - 1) * 20) + 1 if payload.get("fornecedores") else 0,
        "end": min(page * 20, int(payload.get("total") or 0)),
        "query": query,
    }
    response = render(
        request,
        "partials/payables_content.html" if request.GET.get("fragmento") == "resumo" else "contas_pagar.html",
        {
            "modo": modo,
            "opcoes_fornecedores": opcoes_fornecedores,
            "opcoes_classificacao": [
                {"codigo": item["valor"], "nome": item["nome"]}
                for item in payload.get("opcoes_classificacao", [])
            ],
            "selecionados_classificacao": selecionados_classificacao,
            "classificacao_label": ", ".join(
                item["nome"] for item in selecionados_classificacao
            ),
            "selecionados_fornecedores": selecionados_fornecedores,
            "quadrantes": [str(n) for n in range(1, 26)],
            "matriz": matriz,
            "competencia_mes": competencia[:7],
            "niveis_criticidade": priority_options(),
            "faixas_atraso": AGES,
            "evolucao": trend_history(payload.get("historico", [])),
            "export_url": f"?{urlencode({**filtros, 'export': 'xlsx'})}",
            "provisoes": payload.get("provisoes"),
            "link_provisoes": "?" + urlencode({**provisoes.escopo(filtros), "visao":"provisoes"}),
            "faixa_acordo": faixa_acordo,
            "export_divida": "?" + urlencode({**filtros, "export":"divida"}),
            "export_vencidos": "?" + urlencode({**filtros, "export":"vencidos"}),
            "cards_filtro": summary_card_links(filtros) if modo == "operacao" else {},
            "fornecedores": payload.get("fornecedores", []),
            "resumo": payload.get("resumo", {}),
            # Vencidos sem acordos / Acordos (regra do financeiro, 17/12/2026).
            "v2": (payload.get("financeiro_v2") or {}).get("valores", {}),
            "v2_fornecedores": (payload.get("financeiro_v2") or {}).get("fornecedores", {}),
            "historico": payload.get("historico", []),
            "filtros": filtros,
            "pagination": pagination,
            "opcoes_empresa": payload.get("opcoes_empresa", []),
            "recorrencia_info": payload.get("recorrencia") or {},
            "dados_mv_em": horario_dados_mv(payload.get("dados_mv_em")),
            "atalhos_recorrencia": recorrencia_links(filtros) if modo == "operacao" else [],
            "tipos_titulo": TIPOS_TITULO,
            "busca_recorrencia_campos": [
                (k, v) for k, v in filtros.items() if v and v != "todos" and k not in {"q", "page"}
            ] if filtros.get("recorrencia") else [],
        },
    )
    response["Cache-Control"] = "private, no-store"
    if request.GET.get("fragmento") == "resumo":
        response["X-ReceitaCerta-Fragment"] = "payables-summary"
    return response


# Atalhos da Operação (classificação versionada do financeiro). "Todas" é a
# visão inicial e não envia o parâmetro.
# Filtro Tipo da Operação: mesma regra das Decisões de pagamento.
TIPOS_TITULO = (
    ("acordo", "Acordo"),
    ("recorrente", "Recorrente"),
)

RECORRENCIA_ATALHOS = (
    ("recorrentes", "Recorrentes"),
    ("cenario_47", "Comparar · 47 integrais"),
    ("fora", "Fora da recorrência"),
    ("mistos", "Só mistos"),
    ("sem_vinculo", "Em revisão"),
)


def recorrencia_links(filtros):
    base = {k: v for k, v in filtros.items() if v and v != "todos" and k not in {"recorrencia", "page"}}
    atual = filtros.get("recorrencia", "")
    return [
        {"valor": valor, "rotulo": rotulo, "ativo": atual == valor,
         "url": "?" + urlencode({**base, **({"recorrencia": valor} if valor else {})})}
        for valor, rotulo in (("", "Todas"), *RECORRENCIA_ATALHOS)
    ]


def horario_dados_mv(valor):
    """Horário da última leitura boa do MV, quando a API serviu a reserva.

    A API só envia ``dados_mv_em`` quando o MV falhou; a tela avisa que os
    números não são do momento.
    """
    if not valor:
        return ""
    try:
        lido_em = datetime.fromisoformat(str(valor))
    except ValueError:
        return ""
    return lido_em.strftime("%d/%m/%Y às %H:%M")


@require_http_methods(["GET", "POST"])
def contas_pagar_operacao(request):
    return _contas_pagar(request, "operacao")


@require_http_methods(["GET"])
def contas_pagar_acompanhamento(request):
    return _contas_pagar(request, "acompanhamento")


@require_http_methods(["GET", "POST"])
def contas_pagar_gestao(request):
    return _contas_pagar(request, "gestao")


CP_NFSE_PATH = f"{CONTAS_PAGAR_PATH}/nfse"
MV_LOGIN_STATE_KEY = "mv_cas_states"
MV_LOGIN_STATE_TTL_SECONDS = 600
MV_LOGIN_MAX_STATES = 5


def _mv_cas_service_url(request, state):
    base = settings.MV_CAS_SERVICE_URL or request.build_absolute_uri(reverse("mv_login_retorno"))
    return f"{base}?{urlencode({'state': state})}"


def _mv_vinculo():
    try:
        return api_get("/mv/vinculo")
    except ApiError:
        return None


def _mv_states_validos(request):
    """States pendentes (state -> criado), sem os expirados."""
    agora = time.time()
    salvos = request.session.get(MV_LOGIN_STATE_KEY) or {}
    if not isinstance(salvos, dict):
        salvos = {}
    return {
        state: criado
        for state, criado in salvos.items()
        if agora - float(criado or 0) <= MV_LOGIN_STATE_TTL_SECONDS
    }


@require_GET
def mv_login_iniciar(request):
    """Abre o login do CAS da MV (no popup); o CAS volta para mv_login_retorno com um ticket.

    Guarda vários states: o usuário pode clicar mais de uma vez ou ter mais
    de uma janela de login aberta; cada retorno usa o state da sua janela.
    """
    state = secrets.token_urlsafe(24)
    states = _mv_states_validos(request)
    states[state] = time.time()
    mais_recentes = sorted(states.items(), key=lambda item: item[1])[-MV_LOGIN_MAX_STATES:]
    request.session[MV_LOGIN_STATE_KEY] = dict(mais_recentes)
    service = _mv_cas_service_url(request, state)
    return redirect(f"{settings.MV_CAS_BASE_URL}/login?{urlencode({'service': service})}")


@require_GET
def mv_login_retorno(request):
    """Recebe o ticket do CAS, valida na API e vincula o login MV ao usuário."""
    state = request.GET.get("state") or ""
    ticket = request.GET.get("ticket") or ""
    states = _mv_states_validos(request)
    contexto = {"ok": False, "vinculo": None, "erro": None}
    conhecido = any(secrets.compare_digest(state, salvo) for salvo in states)
    if not conhecido:
        contexto["erro"] = "O login MV expirou ou não foi iniciado por esta tela. Tente novamente."
    elif not ticket:
        # Sem ticket o state continua válido: o usuário ainda pode concluir o login.
        contexto["erro"] = "O CAS da MV voltou sem confirmar o login. Entre novamente pela janela da MV."
    else:
        states.pop(state, None)
        request.session[MV_LOGIN_STATE_KEY] = states
        try:
            contexto["vinculo"] = api_post(
                "/mv/cas/validar",
                {"ticket": ticket, "service": _mv_cas_service_url(request, state)},
            )
            contexto["ok"] = True
        except ApiError as exc:
            contexto["erro"] = extract_api_error_message(exc)
    response = render(request, "mv_login_retorno.html", contexto)
    response["Cache-Control"] = "private, no-store"
    return response
CP_NFSE_POR_PAGINA = 10


CP_NFSE_FUSO = ZoneInfo("America/Fortaleza")
# As listagens consultam o MV (lançamentos dos fornecedores); com o MV carregado
# podem passar dos 15 s padrão (API_TIMEOUT). Abaixo dos 120 s do gunicorn/nginx.
CP_NFSE_TIMEOUT = 45


def _cp_nfse_hora_local(valor):
    """atualizado_em vem em UTC (timestamptz); a tela mostra o horário de Fortaleza."""
    if not valor:
        return None
    try:
        momento = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    if momento.tzinfo is None:
        return momento
    return momento.astimezone(CP_NFSE_FUSO).replace(tzinfo=None)


def _cp_nfse_decimal(valor):
    try:
        return Decimal(str(valor if valor not in (None, "") else 0))
    except InvalidOperation:
        return Decimal("0")


# Mesmos perfis de gestão da API (contas_pagar_nfse.PERFIS_GESTAO).
CP_NFSE_PERFIS_GESTAO = {"ti", "administrador"}


CP_NFSE_SITUACOES = (
    ("pendente", "A lançar"),
    # Entrada lançada no MV pelo setor e ainda sem título: sai de "A lançar".
    ("entrada_mv", "Lançadas no MV · sem título"),
    ("pronta", "Prontas para o financeiro"),
    ("lancada", "Já lançadas no MV"),
    ("cancelada", "Canceladas no ISS"),
    ("todas", "Todas"),
)


def _oficinas_por_empresa(oficinas):
    agrupadas = {}
    for oficina in oficinas:
        agrupadas.setdefault(oficina.get("cd_multi_empresa"), []).append(oficina)
    return agrupadas


CP_BOLETO_MAX_BYTES = 5 * 1024 * 1024
CP_SIM_DATA = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?")


def _cp_valor_mv(campo, valor):
    """Valor de um campo da simulação, como o financeiro lê na tela do MV."""
    if valor is None or valor == "":
        return "—"
    texto = str(valor)
    data = CP_SIM_DATA.match(texto)
    if data:
        ano, mes, dia, hora, minuto = data.groups()
        return f"{dia}/{mes}/{ano}" + (f" {hora}:{minuto}" if hora and (hora, minuto) != ("00", "00") else "")
    if campo.startswith("vl_") and "perc" in campo and re.fullmatch(r"-?\d+(\.\d+)?", texto):
        return f"{_cp_nfse_decimal(texto):g}".replace(".", ",") + " %"
    if campo.startswith("vl_") and re.fullmatch(r"-?\d+(\.\d+)?", texto):
        return f"R$ {_cp_nfse_decimal(texto):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return texto


def _cp_formatar_simulacao(resultado):
    for gravacao in resultado.get("gravacoes") or []:
        gravacao["linhas"] = [
            {"campo": campo.upper(), "valor": _cp_valor_mv(campo, dado.get("valor")), "origem": dado.get("origem")}
            for campo, dado in (gravacao.get("campos") or {}).items()
        ]
    titulo = (resultado.get("importacao") or {}).get("titulo_previsto") or {}
    for parcela in titulo.get("parcelas") or []:
        parcela["vencimento_fmt"] = _cp_valor_mv("dt", parcela.get("dt_vencimento"))
        parcela["valor_fmt"] = _cp_valor_mv("vl_duplicata", parcela.get("vl_duplicata"))
    if titulo:
        titulo["valor_fmt"] = _cp_valor_mv("vl_bruto_conta", titulo.get("vl_bruto_conta"))
        titulo["liquido_fmt"] = _cp_valor_mv("vl_liquido", titulo.get("vl_liquido"))
        for imposto in titulo.get("impostos") or []:
            imposto["valor_fmt"] = _cp_valor_mv("vl_imposto", imposto.get("valor"))
    return resultado


CP_NFSE_MANUAL_ACOES = {"ler_nfse_pdf", "confirmar_nfse_pdf", "descartar_nfse_pdf", "excluir_nfse_pdf"}
CP_NFSE_MANUAL_FORM_KEY = "cp_nfse_manual_form"
CP_NFSE_MANUAL_GRUPOS = (
    ("Nota", (
        ("numero_nfse", "Número da NFS-e", "text"), ("data_emissao", "Emissão", "datetime-local"),
        ("competencia_nfse", "Competência", "date"), ("chave_acesso", "Chave de acesso", "text"),
    )),
    ("Prestador (fornecedor)", (
        ("prestador_cnpj", "CNPJ", "text"), ("prestador_razao_social", "Razão social", "text"),
        ("prestador_municipio", "Município/UF", "text"), ("prestador_inscricao_municipal", "Inscrição municipal", "text"),
    )),
    ("Tomador", (
        ("tomador_cnpj", "CNPJ do tomador", "text"), ("tomador_razao_social", "Razão social", "text"),
    )),
    ("Valores e retenções", (
        ("valor_servicos", "Valor do serviço", "money"), ("desconto_incondicionado", "Desconto incondicionado", "money"),
        ("desconto_condicionado", "Desconto condicionado", "money"), ("iss_retido", "ISS retido pelo tomador", "bool"),
        ("valor_iss", "ISS", "money"), ("aliquota", "Alíquota do ISS (%)", "text"), ("valor_ir", "IRRF retido", "money"),
        ("valor_csll", "CSRF retida (PIS/COFINS/CSLL)", "money"), ("valor_inss", "INSS retido", "money"),
        ("outras_retencoes", "Outras retenções", "money"), ("valor_liquido_nfse", "Valor líquido", "money"),
    )),
)
CP_NFSE_MANUAL_CAMPOS = [c for _, campos in CP_NFSE_MANUAL_GRUPOS for c, _, _ in campos] + ["discriminacao", "codigo_tributacao", "codigo_municipio_servico"]


def _cp_erros_api(exc):
    """Lista de erros de validação do cadastro (detail.erros) ou a mensagem da API."""
    try:
        detalhe = json.loads(str(exc)).get("detail")
    except (ValueError, AttributeError):
        detalhe = None
    if isinstance(detalhe, dict) and isinstance(detalhe.get("erros"), list):
        return detalhe["erros"]
    return [extract_api_error_message(exc)]


def _cp_valor_form(campo, valor):
    """Valor lido da API -> valor do input (datas no formato do HTML, dinheiro com vírgula)."""
    if valor in (None, ""):
        return ""
    texto = str(valor)
    if campo == "data_emissao":
        return texto[:16]
    if campo == "competencia_nfse":
        return texto[:10]
    if campo.startswith(("valor_", "desconto_", "outras_")):
        try:
            return f"{Decimal(texto):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        except InvalidOperation:
            return texto
    return texto


def _cp_nfse_manual_post(request, acao):
    # Cadastro por PDF tem menu próprio; a nota confirmada abre na "NFS-e do setor".
    destino = reverse("contas_pagar_nfse_cadastro")
    manual_id = as_int_or_none(request.POST.get("manual_id"))
    if acao == "ler_nfse_pdf":
        arquivo = request.FILES.get("arquivo_nfse")
        if arquivo is None:
            messages.error(request, "Selecione o PDF da NFS-e.")
            return destino
        if arquivo.size > 10 * 1024 * 1024:
            messages.error(request, "O PDF da NFS-e deve ter até 10 MB.")
            return destino
        try:
            resultado = api_post_files(f"{CP_NFSE_PATH}/recebidas/manual/leitura",
                                       {"arquivo": (arquivo.name, arquivo.read(), "application/pdf")}, {})
        except ApiError as exc:
            messages.error(request, f"Não foi possível ler o PDF: {extract_api_error_message(exc)}")
            return destino
        if resultado.get("reconhecido"):
            messages.success(request, "PDF lido. Confira os dados antes de confirmar.")
        return f"{destino}?conferir={resultado['id']}"
    if not manual_id:
        messages.error(request, "Cadastro inválido.")
        return destino
    if acao == "descartar_nfse_pdf":
        api_delete(f"{CP_NFSE_PATH}/recebidas/manual/{manual_id}")
        messages.success(request, "Cadastro descartado.")
        return destino
    if acao == "excluir_nfse_pdf":
        motivo = " ".join((request.POST.get("motivo") or "").split())
        if len(motivo) < 5:
            messages.error(request, "Informe o motivo para excluir o cadastro.")
            return None
        api_post(f"{CP_NFSE_PATH}/recebidas/manual/{manual_id}/excluir", {"motivo": motivo[:300]})
        messages.success(request, "Cadastro da NFS-e excluído. Ela saiu da fila.")
        return None
    dados = {c: (request.POST.get(c) or "").strip() for c in CP_NFSE_MANUAL_CAMPOS}
    dados["iss_retido"] = "1" if request.POST.get("iss_retido") == "1" else "2"
    try:
        resultado = api_post(f"{CP_NFSE_PATH}/recebidas/manual/{manual_id}/confirmar", {"dados": dados})
    except ApiError as exc:
        request.session[CP_NFSE_MANUAL_FORM_KEY] = {"id": manual_id, "dados": dados}
        for erro in _cp_erros_api(exc):
            messages.error(request, erro)
        return f"{destino}?conferir={manual_id}"
    request.session.pop(CP_NFSE_MANUAL_FORM_KEY, None)
    chave = resultado.get("chave")
    messages.success(request, f"NFS-e {resultado.get('numero_nfse')} cadastrada. Anexe o boleto para enviar ao financeiro.")
    lista = reverse("contas_pagar_nfse_setor")
    return f"{lista}?{urlencode({'situacao': 'todas', 'nota': chave})}#nota-{chave}"


def _cp_nfse_manual_contexto(request):
    """Etapa do cadastro: envio do PDF ou conferência do rascunho (?conferir=<id>)."""
    envio = {"etapa": "envio"}
    manual_id = as_int_or_none(request.GET.get("conferir"))
    if not manual_id:
        return envio
    try:
        rascunho = api_get(f"{CP_NFSE_PATH}/recebidas/manual/{manual_id}")
    except ApiError as exc:
        messages.error(request, f"Não foi possível abrir o cadastro: {extract_api_error_message(exc)}")
        return envio
    if rascunho.get("status") != "rascunho":
        return envio
    lidos = rascunho.get("dados") or {}
    salvo = request.session.get(CP_NFSE_MANUAL_FORM_KEY) or {}
    editados = salvo.get("dados") if salvo.get("id") == manual_id else None
    grupos = []
    for titulo, campos in CP_NFSE_MANUAL_GRUPOS:
        itens = []
        for campo, rotulo, tipo in campos:
            valor = editados.get(campo) if editados is not None else _cp_valor_form(campo, lidos.get(campo))
            itens.append({"campo": campo, "rotulo": rotulo, "tipo": tipo, "valor": valor or ""})
        grupos.append({"titulo": titulo, "itens": itens})
    servico = {c: (editados.get(c) if editados is not None else lidos.get(c)) or "" for c in ("discriminacao", "codigo_tributacao", "codigo_municipio_servico")}
    return {"etapa": "conferencia", "id": manual_id, "reconhecido": rascunho.get("reconhecido"), "avisos": rascunho.get("avisos") or [],
            "grupos": grupos, "servico": servico, "nome_arquivo": rascunho.get("nome_arquivo"),
            "municipio_emissor": (rascunho.get("informativos") or {}).get("municipio_emissor"),
            "iss_retido": (editados or lidos).get("iss_retido") in ("1", 1)}


def _contas_pagar_nfse_setor_post(request):
    acao = request.POST.get("acao")
    cnpj = re.sub(r"\D", "", request.POST.get("cnpj") or "")
    numero = re.sub(r"[^0-9A-Za-z]", "", request.POST.get("numero") or "")
    if acao == "anexar_boleto":
        arquivo = request.FILES.get("arquivo")
        if len(cnpj) != 14 or not numero or arquivo is None:
            messages.error(request, "Selecione o PDF do boleto.")
            return
        if arquivo.size > CP_BOLETO_MAX_BYTES:
            messages.error(request, "O PDF do boleto deve ter até 5 MB.")
            return
        dados = {}
        if (request.POST.get("linha_digitavel") or "").strip():
            dados["linha_digitavel"] = request.POST["linha_digitavel"].strip()[:60]
        if (request.POST.get("vencimento") or "").strip():
            dados["vencimento"] = request.POST["vencimento"].strip()
        if (request.POST.get("justificativa_atraso") or "").strip():
            dados["justificativa_atraso"] = request.POST["justificativa_atraso"].strip()[:400]
        observacao = " ".join((request.POST.get("observacao") or "").split())
        if len(observacao) < 20:
            messages.error(request, "Explique na observação do que se trata a NFS-e (mínimo de 20 caracteres) para enviar ao financeiro.")
            return
        dados["observacao"] = observacao[:2000]
        resultado = api_post_files(
            f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/boletos",
            {"arquivo": (arquivo.name, arquivo.read(), "application/pdf")},
            dados,
        )
        divergencias = resultado.get("divergencias") or []
        if divergencias:
            messages.warning(request, "Boleto anexado com divergências: " + " ".join(divergencias))
            return None
        if resultado.get("fora_do_prazo"):
            messages.success(request, f"Boleto anexado fora do prazo de 3 dias úteis, com justificativa. A NFS-e {numero} foi para o financeiro e saiu de \"A lançar\" (veja em \"Prontas para o financeiro\").")
        else:
            messages.success(request, f"Boleto anexado e conferido. A NFS-e {numero} foi para o financeiro e saiu de \"A lançar\" (veja em \"Prontas para o financeiro\").")
        # A nota sai do filtro "A lançar": volta para a lista sem o card dela aberto.
        retorno = {k: v for k, v in request.POST.items() if k in {"situacao", "cd_setor", "cd_oficina", "desde", "fornecedor"} and v}
        destino = reverse("contas_pagar_nfse_setor")
        return f"{destino}?{urlencode(retorno)}" if retorno else destino
    elif acao == "importar_mv":
        assinatura = re.sub(r"[^0-9a-f]", "", request.POST.get("assinatura") or "")
        if len(cnpj) != 14 or not numero or len(assinatura) < 8 or request.POST.get("conferido") != "1":
            messages.error(request, "Confirme que conferiu os valores da simulação antes de importar.")
            return
        try:
            resultado = api_post(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/importacao", {"assinatura": assinatura})
        except ApiError as exc:
            messages.error(request, f"A NFS-e não foi importada: {extract_api_error_message(exc)}")
            return
        messages.success(
            request,
            f"NFS-e {numero} importada no MV por {resultado.get('cd_usuario_mv')}: "
            f"entrada de serviço {resultado.get('cd_ent_serv')} e título {resultado.get('cd_con_pag')} no Contas a Pagar.",
        )
    elif acao == "desfazer_envio":
        if len(cnpj) != 14 or not numero:
            messages.error(request, "Nota inválida.")
            return
        resultado = api_post(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/boletos/desfazer-envio", {})
        quantidade = resultado.get("boletos_removidos") or 0
        messages.success(
            request,
            f"Envio ao financeiro desfeito: {quantidade} boleto{'s' if quantidade != 1 else ''} "
            f"excluído{'s' if quantidade != 1 else ''}. A NFS-e {numero} voltou para \"A lançar\".",
        )
    elif acao == "excluir_boleto":
        boleto_id = as_int_or_none(request.POST.get("boleto_id"))
        if not boleto_id:
            messages.error(request, "Boleto inválido.")
            return
        api_delete(f"{CP_NFSE_PATH}/boletos/{boleto_id}")
        messages.success(request, "Boleto excluído.")
    elif acao in CP_NFSE_MANUAL_ACOES:
        return _cp_nfse_manual_post(request, acao)
    else:
        messages.error(request, "Ação inválida.")
    return None


def _cp_nfse_cnpj_fornecedor(item):
    return re.sub(r"\D", "", str(item.get("prestador_cnpj") or ""))


def _cp_nfse_fornecedores(itens):
    """Fornecedores das notas do filtro (opções do filtro de fornecedor), por nome."""
    grupos = {}
    for item in itens:
        cnpj = _cp_nfse_cnpj_fornecedor(item)
        if not cnpj:
            continue
        grupo = grupos.setdefault(cnpj, {"cnpj": cnpj, "nome": item.get("prestador") or cnpj, "quantidade": 0, "valor": Decimal("0")})
        grupo["quantidade"] += 1
        valor = item.get("valor_liquido") if item.get("valor_liquido") is not None else item.get("valor_servicos")
        grupo["valor"] += _cp_nfse_decimal(valor)
    return sorted(grupos.values(), key=lambda g: (str(g["nome"]).upper(), g["cnpj"]))


@require_http_methods(["GET", "POST"])
def contas_pagar_nfse_setor(request):
    """NFS-e recebidas pelas oficinas do usuário que ainda não foram lançadas no MV."""
    if request.method == "GET":
        # Links antigos: o cadastro por PDF e as notas sem setor ganharam menus próprios.
        if request.GET.get("cadastrar") == "1" or request.GET.get("conferir"):
            conferir = as_int_or_none(request.GET.get("conferir"))
            destino = reverse("contas_pagar_nfse_cadastro")
            return redirect(f"{destino}?conferir={conferir}" if conferir else destino)
        user = request.session.get("api_user") or {}
        if request.GET.get("situacao") == "a_classificar" and can_access_screen(user, "contas_pagar_nfse_regras"):
            return redirect("contas_pagar_nfse_sem_setor")
    return _cp_nfse_lista(request, sem_setor=False)


@require_http_methods(["GET", "POST"])
def contas_pagar_nfse_sem_setor(request):
    """NFS-e de fornecedores ainda sem setor definido (para o financeiro classificar)."""
    return _cp_nfse_lista(request, sem_setor=True)


@require_http_methods(["GET", "POST"])
def contas_pagar_nfse_cadastro(request):
    """Cadastro de NFS-e de outro município pelo PDF da nota (envio e conferência)."""
    if request.method == "POST":
        try:
            destino = _cp_nfse_manual_post(request, request.POST.get("acao"))
        except ApiError as exc:
            destino = None
            messages.error(request, f"Não foi possível salvar o cadastro: {extract_api_error_message(exc)}")
        return redirect(destino or reverse("contas_pagar_nfse_cadastro"))
    response = render(request, "contas_pagar_nfse_cadastro.html", {
        "cadastro_pdf": _cp_nfse_manual_contexto(request),
        "mv_vinculo": _mv_vinculo(),
    })
    response["Cache-Control"] = "private, no-store"
    return response


def _cp_nfse_numero(valor):
    """Número da NFS-e para comparar: só dígitos, sem zeros à esquerda ("0000123" == "123")."""
    digitos = re.sub(r"\D", "", str(valor or ""))
    return digitos.lstrip("0") or ("0" if digitos else "")


def _cp_nfse_lista(request, sem_setor):
    rota = "contas_pagar_nfse_sem_setor" if sem_setor else "contas_pagar_nfse_setor"
    if request.method == "POST":
        try:
            destino_especifico = _contas_pagar_nfse_setor_post(request)
        except ApiError as exc:
            destino_especifico = None
            alvo = {"anexar_boleto": "o boleto", "excluir_boleto": "o boleto",
                    "desfazer_envio": "o desfazer do envio ao financeiro"}.get(request.POST.get("acao"), "a alteração")
            messages.error(request, f"Não foi possível salvar {alvo}: {extract_api_error_message(exc)}")
        if destino_especifico:
            return redirect(destino_especifico)
        retorno = {k: v for k, v in request.POST.items() if k in {"situacao", "cd_setor", "cd_oficina", "desde", "fornecedor", "numero", "page", "nota"} and v}
        destino = reverse(rota)
        return redirect(f"{destino}?{urlencode(retorno)}" if retorno else destino)

    user = request.session.get("api_user") or {}
    pode_classificar = can_access_screen(user, "contas_pagar_nfse_regras")
    if sem_setor and not pode_classificar:
        return redirect("contas_pagar_nfse_setor")
    situacoes = CP_NFSE_SITUACOES
    situacao = request.GET.get("situacao") or "pendente"
    if sem_setor:
        situacao = "a_classificar"
    elif situacao not in {valor for valor, _ in situacoes}:
        situacao = "pendente"
    # O setor é o do MV (OFICINA.CD_SETOR -> SETOR); cd_oficina segue aceito para links antigos.
    filtros = {
        "situacao": situacao,
        "cd_setor": request.GET.get("cd_setor") or "",
        "cd_oficina": request.GET.get("cd_oficina") or "",
        "desde": request.GET.get("desde") or "",
        # Filtro só da tela: a API devolve todas as notas e a lista é filtrada aqui.
        "fornecedor": re.sub(r"\D", "", request.GET.get("fornecedor") or ""),
        # Número da NFS-e (só dígitos, sem zeros à esquerda): também só da tela.
        "numero": _cp_nfse_numero(request.GET.get("numero")),
    }
    payload = {}
    try:
        payload = api_get(
            f"{CP_NFSE_PATH}/recebidas",
            {k: v for k, v in filtros.items() if k not in {"fornecedor", "numero"}},
            timeout=CP_NFSE_TIMEOUT,
        )
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar as NFS-e recebidas: {exc}")
    itens = payload.get("itens", [])
    fornecedores = _cp_nfse_fornecedores(itens)
    if filtros["fornecedor"] and not any(f["cnpj"] == filtros["fornecedor"] for f in fornecedores):
        # Fornecedor sem notas nesta situação/período: mostra todos (o select volta a "Todos").
        filtros["fornecedor"] = ""
    if filtros["fornecedor"]:
        itens = [i for i in itens if _cp_nfse_cnpj_fornecedor(i) == filtros["fornecedor"]]
    if filtros["numero"]:
        itens = [i for i in itens if _cp_nfse_numero(i.get("numero_nfse")) == filtros["numero"]]
        if not itens and situacao != "todas" and not sem_setor:
            messages.info(request, f"Nenhuma NFS-e nº {filtros['numero']} nesta situação. "
                                   "Para procurar em todas, escolha a situação \"Todas\".")
    gestor = user.get("perfil") in CP_NFSE_PERFIS_GESTAO or pode_classificar
    for item in itens:
        item["status_nfse_consultado_em"] = _cp_nfse_hora_local(item.get("status_nfse_consultado_em"))
        boletos = item.get("boletos") or {}
        # Desfazer o envio: só antes de o financeiro dar baixa (nota ainda a lançar)
        # e por quem enviou os boletos ou pelo financeiro. A API confere de novo.
        item["pode_desfazer_envio"] = bool(
            boletos.get("ids") and item.get("situacao") == "pendente"
            and (gestor or set(boletos.get("enviado_por") or []) == {user.get("id")})
        )
        if item.get("importacao_desfeita"):
            item["importacao_desfeita"]["desfeita_em"] = _cp_nfse_hora_local(item["importacao_desfeita"].get("desfeita_em"))
    base_query = {k: v for k, v in filtros.items() if v}
    total = len(itens)
    total_pages = max(ceil(total / CP_NFSE_POR_PAGINA), 1)
    page = min(as_positive_int(request.GET.get("page"), 1), total_pages)
    offset = (page - 1) * CP_NFSE_POR_PAGINA
    itens_pagina = itens[offset:offset + CP_NFSE_POR_PAGINA]
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**base_query, 'page': page - 1})}" if page > 1 else "",
        "next_url": f"?{urlencode({**base_query, 'page': page + 1})}" if page < total_pages else "",
        "start": offset + 1 if itens_pagina else 0,
        "end": offset + len(itens_pagina),
        "total": total,
        "query": base_query,
    }
    nota_aberta = None
    chave = request.GET.get("nota") or ""
    if chave and "itens" in payload:
        chaves = [i.get("chave") for i in itens]
        if chave not in chaves:
            # A nota saiu do filtro (ex.: importada no MV ou enviada ao financeiro):
            # volta para a lista do filtro, sem o card dela.
            retorno = {k: v for k, v in request.GET.items() if k not in {"nota", "simular", "page"} and v}
            destino = reverse(rota)
            return redirect(f"{destino}?{urlencode(retorno)}" if retorno else destino)
        pagina_da_nota = chaves.index(chave) // CP_NFSE_POR_PAGINA + 1
        if pagina_da_nota != page:
            retorno = {k: v for k, v in request.GET.items() if k != "page" and v}
            return redirect(f"{reverse(rota)}?{urlencode({**retorno, 'page': pagina_da_nota})}#nota-{chave}")
    if re.fullmatch(r"\d{14}-[0-9A-Za-z]{1,30}", chave):
        cnpj, numero = chave.split("-", 1)
        try:
            nota_aberta = api_get(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/boletos")
            nota_aberta["chave"] = chave
        except ApiError as exc:
            messages.error(request, f"Não foi possível carregar os boletos da nota: {extract_api_error_message(exc)}")
    simulacao = None
    if nota_aberta and pode_classificar and request.GET.get("simular") == "1":
        cnpj, numero = chave.split("-", 1)
        try:
            simulacao = _cp_formatar_simulacao(
                api_post(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/importacao/simulacao", {})
            )
        except ApiError as exc:
            messages.error(request, f"Não foi possível simular a importação: {extract_api_error_message(exc)}")
    response = render(
        request,
        "contas_pagar_nfse.html",
        {
            "filtros": filtros,
            "situacoes": situacoes,
            "sem_setor": sem_setor,
            "rota": rota,
            "aviso": payload.get("aviso"),
            "desde": payload.get("desde"),
            "oficinas": payload.get("oficinas", []),
            "fornecedores": fornecedores,
            "itens": itens_pagina,
            "pagination": pagination,
            # Histórico só do MV não tem líquido da NFS-e: usa o valor da entrada.
            "valor_total": sum((_cp_nfse_decimal(i.get("valor_liquido") if i.get("valor_liquido") is not None else i.get("valor_servicos")) for i in itens), Decimal("0")),
            "totais": {
                "prontas": sum(1 for i in itens if i.get("pronta")),
                "falta_boleto": sum(
                    1 for i in itens if i.get("situacao") == "pendente" and not i.get("boletos") and not i.get("entrada_mv")
                ),
                "entrada_mv": sum(1 for i in itens if i.get("entrada_mv")),
                "devolvidas": sum(1 for i in itens if i.get("devolvida")),
                "divergencia": sum(1 for i in itens if (i.get("boletos") or {}).get("com_divergencia") and i.get("situacao") == "pendente"),
                "fora_do_prazo": sum(1 for i in itens if (i.get("boletos") or {}).get("fora_do_prazo")),
            },
            "pode_classificar": pode_classificar,
            "nota_aberta": nota_aberta,
            "nota_aberta_na_pagina": bool(nota_aberta) and any(i.get("chave") == nota_aberta.get("chave") for i in itens_pagina),
            "simulacao": simulacao,
            # Passo a passo técnico da importação (INSERT/UPDATE e função do MV): só TI.
            "usuario_ti": user.get("perfil") == "ti",
            "mv_vinculo": _mv_vinculo(),
        },
    )
    response["Cache-Control"] = "private, no-store"
    return response


CP_NFSE_CHAVE_CNPJ = re.compile(r"^\d{14}$")
CP_NFSE_CHAVE_NUMERO = re.compile(r"^[0-9A-Za-z]{1,30}$")


def _cp_nfse_chave_valida(cnpj, numero):
    return bool(CP_NFSE_CHAVE_CNPJ.match(cnpj or "") and CP_NFSE_CHAVE_NUMERO.match(numero or ""))


@require_GET
def contas_pagar_nfse_ver(request, cnpj, numero):
    """Espelho da NFS-e recebida: dados do Emissor Nacional, do XML do ISS Fortaleza ou do PDF cadastrado."""
    if not _cp_nfse_chave_valida(cnpj, numero):
        raise Http404("NFS-e inválida.")
    try:
        nfse = api_get(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/nfse")
    except ApiError as exc:
        if exc.status_code in (403, 404):
            raise Http404(extract_api_error_message(exc)) from exc
        messages.error(request, f"Não foi possível carregar a NFS-e: {extract_api_error_message(exc)}")
        return redirect("contas_pagar_nfse_setor")
    for lado in ("prestador", "tomador"):
        digitos = re.sub(r"\D", "", str(nfse.get(f"{lado}_cnpj") or ""))
        nfse[f"{lado}_cnpj_fmt"] = (
            f"{digitos[:2]}.{digitos[2:5]}.{digitos[5:8]}/{digitos[8:12]}-{digitos[12:]}" if len(digitos) == 14 else digitos
        )
    try:
        aliquota = Decimal(str(nfse.get("aliquota")))
        aliquota = aliquota * 100 if aliquota < 1 else aliquota
        nfse["aliquota_fmt"] = f"{aliquota.normalize():f}".replace(".", ",") + "%"
    except (InvalidOperation, ValueError, TypeError):
        nfse["aliquota_fmt"] = nfse.get("aliquota") or "—"
    competencia = str(nfse.get("competencia_nfse") or "")
    nfse["competencia_fmt"] = f"{competencia[5:7]}/{competencia[:4]}" if len(competencia) >= 7 else competencia
    retencoes = [
        ("PIS", nfse.get("valor_pis")), ("COFINS", nfse.get("valor_cofins")), ("INSS", nfse.get("valor_inss")),
        ("IR", nfse.get("valor_ir")), ("CSLL", nfse.get("valor_csll")), ("Outras retenções", nfse.get("outras_retencoes")),
        ("ISS retido", nfse.get("valor_iss_retido")),
    ]
    response = render(request, "contas_pagar_nfse_ver.html", {
        "nfse": nfse, "retencoes": retencoes, "cnpj": cnpj, "numero": numero,
        "iss_retido": str(nfse.get("iss_retido") or "") == "1",
    })
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
def contas_pagar_nfse_pdf(request, cnpj, numero):
    """PDF da NFS-e: gerado com os dados do Emissor Nacional, o DANFSe do ISS ou o PDF cadastrado (a API decide pela origem)."""
    if not _cp_nfse_chave_valida(cnpj, numero):
        raise Http404("NFS-e inválida.")
    try:
        upstream = api_get_stream(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/nfse/pdf")
    except ApiError as exc:
        if exc.status_code in (403, 404):
            raise Http404(extract_api_error_message(exc)) from exc
        response = render(request, "contas_pagar_nfse_pdf_erro.html", {
            "mensagem": extract_api_error_message(exc), "cnpj": cnpj, "numero": numero,
        }, status=502)
        response["Cache-Control"] = "private, no-store"
        return response
    try:
        conteudo = b"".join(chunk for chunk in upstream.iter_content(chunk_size=64 * 1024) if chunk)
    finally:
        upstream.close()
    response = HttpResponse(conteudo, content_type="application/pdf")
    response["Content-Disposition"] = upstream.headers.get("Content-Disposition") or f'inline; filename="nfse-{cnpj}-{numero}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
def contas_pagar_nfse_xml(request, cnpj, numero):
    if not _cp_nfse_chave_valida(cnpj, numero):
        raise Http404("NFS-e inválida.")
    try:
        upstream = api_get_stream(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/nfse/xml")
    except ApiError as exc:
        status_code = exc.status_code if exc.status_code and 400 <= exc.status_code <= 599 else 502
        return HttpResponse(f"NFS-e: {extract_api_error_message(exc)}", status=status_code,
                            content_type="text/plain; charset=utf-8")
    try:
        conteudo = b"".join(chunk for chunk in upstream.iter_content(chunk_size=64 * 1024) if chunk)
    finally:
        upstream.close()
    response = HttpResponse(conteudo, content_type="application/xml")
    response["Content-Disposition"] = upstream.headers.get("Content-Disposition") or f'attachment; filename="nfse-{cnpj}-{numero}.xml"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
def contas_pagar_boleto_pdf(request, boleto_id):
    try:
        upstream = api_get_stream(f"{CP_NFSE_PATH}/boletos/{int(boleto_id)}/arquivo")
    except ApiError as exc:
        status_code = exc.status_code if exc.status_code and 400 <= exc.status_code <= 599 else 502
        return HttpResponse(
            f"Boleto: {extract_api_error_message(exc)}",
            status=status_code,
            content_type="text/plain; charset=utf-8",
        )

    def iter_pdf():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(iter_pdf(), content_type="application/pdf")
    response["Content-Disposition"] = upstream.headers.get("Content-Disposition") or f'inline; filename="boleto-{boleto_id}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


CP_CONF_POR_PAGINA = 15
CP_CONF_ETAPAS = (
    ("todas", "Todas"),
    ("a_importar", "A importar"),
    ("pendencia", "Com pendência"),
    ("importada", "Importadas"),
    ("paga", "Pagas"),
    ("lancada_mv", "Lançadas pelo MV"),
    ("cancelada", "Canceladas no ISS"),
)
CP_CONF_ROTULOS = dict(CP_CONF_ETAPAS)
CP_CONF_ROTULO_LINHA = {
    "a_importar": "A importar", "pendencia": "Com pendência", "importada": "Importada", "paga": "Paga",
    "lancada_mv": "Lançada pelo MV", "cancelada": "Cancelada no ISS",
}
CP_CONF_CHAVE = re.compile(r"^(\d{14})-([0-9A-Za-z]{1,30})$")


def _cp_conf_data(valor):
    if not valor:
        return None
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


def _cp_conf_enriquecer(item, hoje):
    vencimento = _cp_conf_data(item.get("primeiro_vencimento"))
    item["vencimento_dias"] = (vencimento - hoje).days if vencimento else None
    item["vencimento_atraso"] = -item["vencimento_dias"] if vencimento and item["vencimento_dias"] < 0 else 0
    item["rotulo_etapa"] = CP_CONF_ROTULO_LINHA.get(item.get("etapa"), item.get("etapa"))
    item["retencao"] = _cp_nfse_decimal(item.get("valor_retido"))
    for boleto in item.get("boletos") or []:
        boleto["enviado_em_local"] = _cp_nfse_hora_local(boleto.get("enviado_em"))
    registro = item.get("importacao") or {}
    for campo in ("concluido_em", "desfeita_em"):
        if registro.get(campo):
            registro[f"{campo}_local"] = _cp_nfse_hora_local(registro[campo])
    return item


def _contas_pagar_conferencia_post(request):
    chave = request.POST.get("nota") or ""
    encontrado = CP_CONF_CHAVE.match(chave)
    if request.POST.get("acao") != "desfazer" or not encontrado:
        messages.error(request, "Ação inválida.")
        return
    motivo = " ".join((request.POST.get("motivo") or "").split())
    cd_con_pag = as_int_or_none(request.POST.get("cd_con_pag"))
    confirmacoes = request.POST.getlist("confirmo")
    exige = 2 if request.POST.get("tem_alteracoes") == "1" else 1
    if len(motivo) < 10 or not cd_con_pag or len(confirmacoes) < exige:
        messages.error(request, "Informe o motivo (pelo menos 10 caracteres) e marque as confirmações para desfazer.")
        return
    cnpj, numero = encontrado.groups()
    try:
        resultado = api_post(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/importacao/desfazer",
                             {"motivo": motivo[:400], "cd_con_pag": cd_con_pag})
    except ApiError as exc:
        messages.error(request, f"A importação não foi desfeita: {extract_api_error_message(exc)}")
        return
    impostos = resultado.get("impostos") or []
    extra = f" e {len(impostos)} título(s) de imposto" if impostos else ""
    messages.success(
        request,
        f"Importação da NFS-e {numero} desfeita no MV por {resultado.get('cd_usuario_mv')}: título {resultado.get('cd_con_pag')}{extra} "
        f"e entrada {resultado.get('cd_ent_serv')} excluídos. A nota voltou para \"Pronta para o financeiro\".",
    )


@require_http_methods(["GET", "POST"])
def contas_pagar_conferencia(request):
    """Conferência do financeiro: todas as NFS-e enviadas pelos setores, boletos, prazos e importações."""
    if request.method == "POST":
        _contas_pagar_conferencia_post(request)
        retorno = {k: v for k, v in request.POST.items() if k in {"etapa", "desde", "empresa", "busca", "page"} and v}
        destino = reverse("contas_pagar_conferencia")
        return redirect(f"{destino}?{urlencode(retorno)}" if retorno else destino)

    etapa = request.GET.get("etapa") or "todas"
    if etapa not in CP_CONF_ROTULOS:
        etapa = "todas"
    filtros = {
        "etapa": etapa,
        "desde": request.GET.get("desde") or "",
        "empresa": request.GET.get("empresa") or "",
        "busca": (request.GET.get("busca") or "").strip()[:80],
    }
    params = {"etapa": etapa}
    if filtros["desde"]:
        params["desde"] = filtros["desde"]
    if filtros["empresa"].isdigit():
        params["cd_multi_empresa"] = filtros["empresa"]
    payload = {}
    try:
        payload = api_get(f"{CP_NFSE_PATH}/financeiro/conferencia", params, timeout=CP_NFSE_TIMEOUT)
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar a conferência: {extract_api_error_message(exc)}")
    hoje = datetime.now(CP_NFSE_FUSO).date()
    itens = [_cp_conf_enriquecer(i, hoje) for i in payload.get("itens", [])]
    empresas = sorted({(i.get("cd_multi_empresa"), i.get("empresa")) for i in itens if i.get("cd_multi_empresa")},
                      key=lambda e: e[0])
    if filtros["busca"]:
        termo = filtros["busca"].lower()
        digitos = re.sub(r"\D", "", termo)
        itens = [i for i in itens if termo in (i.get("prestador") or "").lower()
                 or (digitos and (digitos in (i.get("prestador_cnpj") or "") or digitos == str(i.get("numero_nfse"))))]

    base_query = {k: v for k, v in filtros.items() if v and not (k == "etapa" and v == "todas")}
    total = len(itens)
    total_pages = max(ceil(total / CP_CONF_POR_PAGINA), 1)
    page = min(as_positive_int(request.GET.get("page"), 1), total_pages)
    offset = (page - 1) * CP_CONF_POR_PAGINA
    pagina = itens[offset:offset + CP_CONF_POR_PAGINA]
    pagination = {
        "page": page, "total_pages": total_pages,
        "page_options": [{"number": n, "selected": n == page} for n in range(1, total_pages + 1)],
        "has_previous": page > 1, "has_next": page < total_pages,
        "previous_url": f"?{urlencode({**base_query, 'page': page - 1})}" if page > 1 else "",
        "next_url": f"?{urlencode({**base_query, 'page': page + 1})}" if page < total_pages else "",
        "start": offset + 1 if pagina else 0, "end": offset + len(pagina), "total": total, "query": base_query,
    }

    desfazer = None
    chave_desfazer = request.GET.get("desfazer") or ""
    encontrado = CP_CONF_CHAVE.match(chave_desfazer)
    if encontrado:
        cnpj, numero = encontrado.groups()
        try:
            desfazer = api_get(f"{CP_NFSE_PATH}/recebidas/{cnpj}/{numero}/importacao/desfazer")
            desfazer["chave"] = chave_desfazer
            for alteracao in desfazer.get("alteracoes_no_mv") or []:
                alteracao["quando"] = _cp_valor_mv("dt", alteracao.get("dt_modificacao"))
            for parcela in desfazer.get("parcelas") or []:
                parcela["vencimento_fmt"] = _cp_valor_mv("dt", parcela.get("dt_vencimento"))
        except ApiError as exc:
            messages.error(request, f"Não foi possível preparar o desfazer: {extract_api_error_message(exc)}")

    resumo = payload.get("resumo") or {}
    totais = {e: {"quantidade": (resumo.get(e) or {}).get("quantidade", 0),
                  "valor_liquido": (resumo.get(e) or {}).get("valor_liquido", 0)} for e in CP_CONF_ROTULOS if e != "todas"}
    cartoes = [
        {"etapa": e, "rotulo": rotulo, **(resumo.get(e) or {"quantidade": 0, "valor_liquido": 0})}
        for e, rotulo in CP_CONF_ETAPAS if e != "todas"
    ]
    response = render(request, "contas_pagar_conferencia.html", {
        "filtros": filtros,
        "etapas": CP_CONF_ETAPAS,
        "cartoes": cartoes,
        "totais": totais,
        "fora_do_prazo": payload.get("fora_do_prazo") or 0,
        "prazo_minimo_hoje": payload.get("prazo_minimo_hoje"),
        "desde": payload.get("desde"),
        "empresas": empresas,
        "itens": pagina,
        "pagination": pagination,
        "valor_total": sum((_cp_nfse_decimal(i.get("valor_liquido")) for i in itens), Decimal("0")),
        "desfazer": desfazer,
        "mv_vinculo": _mv_vinculo(),
    })
    response["Cache-Control"] = "private, no-store"
    return response


def _contas_pagar_nfse_regras_post(request):
    acao = request.POST.get("acao")
    if acao == "recalcular":
        resultado = api_post(f"{CP_NFSE_PATH}/regras/recalcular", {})
        messages.success(
            request,
            f"Regras recalculadas pelo histórico de {resultado.get('meses_historico')} meses: "
            f"{resultado.get('definida', 0)} definidas e {resultado.get('a_classificar', 0)} a classificar. "
            "Classificações manuais foram mantidas.",
        )
    elif acao == "classificar":
        cnpj = re.sub(r"\D", "", request.POST.get("cnpj") or "")
        empresa = as_int_or_none(request.POST.get("cd_multi_empresa"))
        oficina = as_int_or_none(request.POST.get("cd_oficina"))
        if len(cnpj) != 14 or not empresa or not oficina:
            messages.error(request, "Escolha a oficina do fornecedor.")
        else:
            api_put(
                f"{CP_NFSE_PATH}/regras/{empresa}/{cnpj}",
                {
                    "cd_oficina": oficina,
                    "nm_fornecedor": (request.POST.get("nm_fornecedor") or "")[:200] or None,
                    "observacao": (request.POST.get("observacao") or "")[:500] or None,
                },
            )
            messages.success(request, "Setor do fornecedor definido. As próximas notas dele irão direto para esse setor.")
    elif acao == "vincular_oficinas":
        usuario_id = as_int_or_none(request.POST.get("usuario_id"))
        oficinas = [int(v) for v in request.POST.getlist("oficinas") if v.isdigit()]
        if not usuario_id:
            messages.error(request, "Selecione o usuário.")
        else:
            api_put(f"{CP_NFSE_PATH}/usuarios/{usuario_id}/oficinas", {"oficinas": oficinas})
            messages.success(request, "Oficinas do usuário atualizadas.")
    elif acao == "vincular_mv":
        usuario_id = as_int_or_none(request.POST.get("usuario_id"))
        login_mv = (request.POST.get("cd_usuario_mv") or "").strip()
        if not usuario_id or not login_mv:
            messages.error(request, "Informe o usuário e o login MV.")
        else:
            api_put(f"{CP_NFSE_PATH}/usuarios/{usuario_id}/mv", {"cd_usuario_mv": login_mv})
            messages.success(request, f"Usuário vinculado ao login MV {login_mv.upper()}.")
    else:
        messages.error(request, "Ação inválida.")


@require_http_methods(["GET", "POST"])
def contas_pagar_nfse_regras(request):
    """Financeiro: NFS-e sem setor, regras fornecedor -> oficina e vínculos de usuários."""
    if request.method == "POST":
        try:
            _contas_pagar_nfse_regras_post(request)
        except ApiError as exc:
            messages.error(request, f"Não foi possível salvar: {exc}")
        destino = reverse("contas_pagar_nfse_regras")
        retorno = {k: v for k, v in request.POST.items() if k in {"status", "usuario"} and v}
        return redirect(f"{destino}?{urlencode(retorno)}" if retorno else destino)

    status = request.GET.get("status") or "a_classificar"
    if status not in {"a_classificar", "definida", "todas"}:
        status = "a_classificar"
    contexto = {
        "status": status,
        "notas_sem_setor": [],
        "regras": [],
        "resumo": {},
        "oficinas": [],
        "oficinas_por_empresa": {},
        "usuarios": [],
        "usuario_selecionado": None,
        "oficinas_do_usuario": [],
        "usuario_mv": None,
    }
    try:
        oficinas = api_get(f"{CP_NFSE_PATH}/oficinas").get("oficinas", [])
        contexto["oficinas"] = oficinas
        contexto["oficinas_por_empresa"] = _oficinas_por_empresa(oficinas)
        regras = api_get(f"{CP_NFSE_PATH}/regras", {"status": status})
        contexto["regras"] = regras.get("regras", [])
        contexto["resumo"] = regras.get("resumo", {})
        recebidas = api_get(f"{CP_NFSE_PATH}/recebidas", {"situacao": "a_classificar"})
        contexto["notas_sem_setor"] = recebidas.get("itens", [])
        contexto["aviso"] = recebidas.get("aviso")
        # Cada fornecedor só pode ir para uma oficina da empresa tomadora da nota.
        for item in contexto["notas_sem_setor"] + contexto["regras"]:
            item["oficinas_opcoes"] = contexto["oficinas_por_empresa"].get(item.get("cd_multi_empresa"), [])
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar as regras: {exc}")

    try:
        contexto["usuarios"] = sorted(
            api_get("/usuarios/", {"limit": 200}).get("usuarios", []),
            key=lambda u: (u.get("nome") or "").lower(),
        )
    except ApiError:
        contexto["usuarios"] = []
    usuario_id = as_int_or_none(request.GET.get("usuario"))
    if usuario_id:
        contexto["usuario_selecionado"] = next(
            (u for u in contexto["usuarios"] if u.get("id") == usuario_id), {"id": usuario_id}
        )
        try:
            contexto["oficinas_do_usuario"] = [
                o["cd_oficina"]
                for o in api_get(f"{CP_NFSE_PATH}/usuarios/{usuario_id}/oficinas").get("oficinas", [])
            ]
            contexto["usuario_mv"] = api_get(f"{CP_NFSE_PATH}/usuarios/{usuario_id}/mv").get("cd_usuario_mv")
        except ApiError as exc:
            messages.error(request, f"Não foi possível carregar os vínculos do usuário: {exc}")

    contexto["mv_vinculo"] = _mv_vinculo()
    response = render(request, "contas_pagar_nfse_regras.html", contexto)
    response["Cache-Control"] = "private, no-store"
    return response


@require_http_methods(["GET", "POST"])
def fornecedores_criticos(request):
    if request.method == "POST":
        identificador = (request.POST.get("codigo_fornecedor") or "").strip()
        sem_cadastro = bool(re.fullmatch(r"sem-cadastro-[A-Za-z0-9_-]{1,1987}", identificador))
        codigo = identificador if sem_cadastro else as_int_or_none(identificador)
        if not codigo:
            messages.error(request, "Fornecedor inválido.")
        else:
            try:
                critico = request.POST.get("critico") == "1"
                nivel = request.POST.get("nivel_criticidade")
                if (sem_cadastro or nivel is not None) and nivel not in {"1", "2", "3", "4", "5"}:
                    messages.error(request, "Selecione um nível de 1 a 5.")
                    return redirect(reverse("fornecedores_criticos"))
                classificacao = ({"nivel_criticidade": int(nivel),
                                 "justificativa": request.POST.get("justificativa", "")}
                                if nivel is not None else {"critico": critico})
                api_patch(
                    (f"{CONTAS_PAGAR_PATH}/sem-cadastro/{codigo}/criticidade"
                     if sem_cadastro else f"{CONTAS_PAGAR_PATH}/fornecedores/{codigo}/criticidade"),
                    classificacao,
                )
                messages.success(
                    request,
                    "Classificação atualizada." if nivel is not None else (
                        "Fornecedor marcado como crítico." if critico
                        else "Criticidade removida do fornecedor."),
                )
            except ApiError as exc:
                messages.error(
                    request,
                    format_api_error(exc, "Fornecedores críticos"),
                )
        query = request.GET.urlencode()
        destino = reverse("fornecedores_criticos")
        return redirect(f"{destino}{'?' + query if query else ''}")

    page = as_positive_int(request.GET.get("page"), 1)
    filtros = {
        "q": (request.GET.get("q") or "").strip(),
        "criticidade": request.GET.get("criticidade") or "todos",
    }
    filtros.update({key: value for key, value in extra_filters(request.GET).items() if key == "nivel_criticidade"})
    try:
        payload = api_get(
            CONTAS_PAGAR_PATH,
            params={
                **filtros,
                "status": "",
                "data_inicio": "",
                "data_fim": "",
                "page": page,
                "page_size": 20,
            },
            timeout=60,
        )
    except ApiError as exc:
        payload = {
            "fornecedores": [],
            "total": 0,
            "total_pages": 1,
        }
        messages.error(
            request,
            format_api_error(exc, "Fornecedores críticos"),
        )
    decorate_suppliers(payload.get("fornecedores", []))
    total_pages = max(int(payload.get("total_pages") or 1), 1)
    query = {
        key: value
        for key, value in filtros.items()
        if value and value != "todos"
    }
    pagination = {
        "page": page,
        "total": int(payload.get("total") or 0),
        "total_pages": total_pages,
        "page_options": [
            {"number": number, "selected": number == page}
            for number in range(1, total_pages + 1)
        ],
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": (
            f"?{urlencode({**query, 'page': page - 1})}"
            if page > 1
            else ""
        ),
        "next_url": (
            f"?{urlencode({**query, 'page': page + 1})}"
            if page < total_pages
            else ""
        ),
        "query": query,
    }
    return render(
        request,
        "fornecedores_criticos.html",
        {
            "niveis_criticidade": priority_options(),
            "fornecedores": payload.get("fornecedores", []),
            "filtros": filtros,
            "pagination": pagination,
        },
    )


@require_http_methods(["GET"])
def conciliacao_faturamento_remessas(request, nfse_row_hash):
    try:
        payload = api_get(
            f"{CONCILIACAO_FATURAMENTO_PATH}/notas/{nfse_row_hash}/remessas",
            params={"q": request.GET.get("q")},
        )
        return JsonResponse(payload)
    except ApiError as exc:
        return JsonResponse(
            {"detail": extract_api_error_message(exc)},
            status=exc.status_code or 502,
        )


@require_http_methods(["GET"])
def conciliacao_faturamento_notas(request, cd_remessa):
    try:
        payload = api_get(
            f"{CONCILIACAO_FATURAMENTO_PATH}/remessas/"
            f"{cd_remessa}/notas",
            params={"q": request.GET.get("q")},
        )
        return JsonResponse(payload)
    except ApiError as exc:
        return JsonResponse(
            {"detail": extract_api_error_message(exc)},
            status=exc.status_code or 502,
        )


@require_http_methods(["GET"])
def conciliacao_faturamento_lancamentos(request):
    try:
        payload = api_get(
            LANCAMENTOS_EXTRATO_PATH,
            params={
                "conta_bancaria_id": request.GET.get("conta_bancaria_id"),
                "data_recebimento": request.GET.get("data_recebimento"),
                "incluir_lancamento_id": request.GET.get(
                    "incluir_lancamento_id"
                ),
            },
        )
        return JsonResponse(payload)
    except ApiError as exc:
        return JsonResponse(
            {"detail": extract_api_error_message(exc)},
            status=exc.status_code or 502,
        )


@require_http_methods(["GET", "POST"])
def conciliacao(request):
    if request.method == "POST":
        try:
            divergencias = api_post("/conciliacao/executar", {})
            clear_filter_caches()
            messages.success(request, "Conciliacao executada.")
            return render(request, "conciliacao.html", {"divergencias": divergencias})
        except ApiError as exc:
            messages.error(request, format_api_error(exc, "Execucao da conciliacao"))
    try:
        divergencias = get_cached_api_payload(
            "conciliacao",
            "/conciliacao/divergencias",
        )
    except ApiError as exc:
        divergencias = []
        messages.error(request, format_api_error(exc, "Conciliacao"))
    return render(request, "conciliacao.html", {"divergencias": divergencias})


# ---------------------------------------------------------------- Contas a Pagar · Extratos e baixa (fase 5)

CP_EXTRATOS_PATH = f"{CONTAS_PAGAR_PATH}/extratos"
CP_EXTRATO_MAX_BYTES = 8 * 1024 * 1024
CP_EXTRATO_MAX_ARQUIVOS = 30
CP_EXTRATOS_SESSAO = "cp_extratos_envio"
CP_EXTRATOS_SITUACOES = (
    ("todas", "Todos os débitos"),
    ("unico", "Um título correspondente"),
    ("ambiguo", "Mais de um título"),
    ("sem_titulo", "Sem título de mesmo valor"),
)


def _cp_extratos_post(request):
    acao = request.POST.get("acao")
    if acao == "enviar":
        arquivos = request.FILES.getlist("arquivos")[:CP_EXTRATO_MAX_ARQUIVOS]
        if not arquivos:
            messages.error(request, "Selecione os arquivos dos extratos.")
            return
        resultados = []
        for arquivo in arquivos:
            item = {"nome": arquivo.name}
            if arquivo.size > CP_EXTRATO_MAX_BYTES:
                item["erro"] = "Arquivo maior que 8 MB."
            else:
                try:
                    item.update(api_post_files(
                        CP_EXTRATOS_PATH,
                        {"arquivo": (arquivo.name, arquivo.read(), arquivo.content_type or "application/octet-stream")},
                    ))
                except ApiError as exc:
                    item["erro"] = extract_api_error_message(exc)
            resultados.append(item)
        request.session[CP_EXTRATOS_SESSAO] = resultados
        aceitos = sum(1 for r in resultados if not r.get("erro"))
        if aceitos:
            messages.success(request, f"{aceitos} de {len(resultados)} extrato(s) recebido(s).")
        if aceitos < len(resultados):
            messages.error(request, f"{len(resultados) - aceitos} arquivo(s) não foram aceitos; veja o motivo abaixo.")
        return
    extrato_id = as_int_or_none(request.POST.get("extrato_id"))
    if extrato_id is None:
        messages.error(request, "Ação inválida.")
        return
    if acao == "conta":
        conta = as_int_or_none(request.POST.get("cd_con_cor"))
        api_put(f"{CP_EXTRATOS_PATH}/{extrato_id}/conta", {"cd_con_cor": conta})
        messages.success(request, "Conta corrente do extrato atualizada.")
    elif acao == "excluir":
        api_delete(f"{CP_EXTRATOS_PATH}/{extrato_id}")
        messages.success(request, "Extrato excluído.")
    else:
        messages.error(request, "Ação inválida.")


def _cp_extratos_periodo(request):
    hoje = datetime.now(CP_NFSE_FUSO).date()
    try:
        ate = date.fromisoformat(request.GET.get("ate") or "")
    except ValueError:
        ate = hoje
    try:
        desde = date.fromisoformat(request.GET.get("desde") or "")
    except ValueError:
        desde = ate - timedelta(days=7)
    if desde > ate:
        desde, ate = ate, desde
    return desde, ate


@require_http_methods(["GET", "POST"])
def contas_pagar_extratos(request):
    """Extratos bancários enviados pelo financeiro e sugestão/simulação de baixa (sem gravar no MV)."""
    if request.method == "POST":
        try:
            _cp_extratos_post(request)
        except ApiError as exc:
            messages.error(request, f"Não foi possível concluir: {extract_api_error_message(exc)}")
        retorno = {k: v for k, v in request.POST.items() if k in {"cd_con_cor_filtro", "desde", "ate", "situacao"} and v}
        if "cd_con_cor_filtro" in retorno:
            retorno["conta"] = retorno.pop("cd_con_cor_filtro")
        destino = reverse("contas_pagar_extratos")
        return redirect(f"{destino}?{urlencode(retorno)}" if retorno else destino)

    envio = request.session.pop(CP_EXTRATOS_SESSAO, None)
    contas, extratos = [], []
    try:
        contas = api_get(f"{CP_EXTRATOS_PATH}/contas-mv").get("contas", [])
        extratos = api_get(CP_EXTRATOS_PATH, {"limite": 60}).get("extratos", [])
    except ApiError as exc:
        messages.error(request, f"Não foi possível carregar os extratos: {extract_api_error_message(exc)}")
    contas_por_empresa = sorted(contas, key=lambda c: (c.get("cd_multi_empresa") or 0, c.get("ds_con_cor") or ""))
    contas_com_extrato = []
    vistas = set()
    for extrato in extratos:
        cd = extrato.get("cd_con_cor")
        if cd and cd not in vistas:
            vistas.add(cd)
            contas_com_extrato.append({"cd_con_cor": cd, "ds_con_cor": extrato.get("ds_con_cor") or cd})

    desde, ate = _cp_extratos_periodo(request)
    conta = as_int_or_none(request.GET.get("conta")) or (contas_com_extrato[0]["cd_con_cor"] if contas_com_extrato else None)
    situacao = request.GET.get("situacao") or "todas"
    if situacao not in dict(CP_EXTRATOS_SITUACOES):
        situacao = "todas"
    filtros = {"conta": conta or "", "desde": desde.isoformat(), "ate": ate.isoformat(), "situacao": situacao}
    sugestoes = None
    if conta:
        try:
            sugestoes = api_get(f"{CP_EXTRATOS_PATH}/baixas/sugestoes",
                                {"cd_con_cor": conta, "desde": desde.isoformat(), "ate": ate.isoformat()})
        except ApiError as exc:
            messages.error(request, f"Não foi possível montar as sugestões de baixa: {extract_api_error_message(exc)}")
    debitos = (sugestoes or {}).get("sugestoes", [])
    if situacao != "todas":
        debitos = [d for d in debitos if d.get("situacao") == situacao]

    simulacao = None
    linha_id = as_int_or_none(request.GET.get("simular"))
    titulo = as_int_or_none(request.GET.get("titulo"))
    if linha_id and titulo:
        try:
            simulacao = api_post(f"{CP_EXTRATOS_PATH}/linhas/{linha_id}/simulacao", {"cd_itcon_pag": titulo})
        except ApiError as exc:
            messages.error(request, f"Não foi possível simular a baixa: {extract_api_error_message(exc)}")

    response = render(request, "contas_pagar_extratos.html", {
        "envio": envio,
        "extratos": extratos,
        "contas": contas_por_empresa,
        "contas_com_extrato": contas_com_extrato,
        "filtros": filtros,
        "situacoes": CP_EXTRATOS_SITUACOES,
        "sugestoes": sugestoes,
        "debitos": debitos,
        "simulacao": simulacao,
        "simulando": {"linha": linha_id, "titulo": titulo},
    })
    response["Cache-Control"] = "private, no-store"
    return response


@require_http_methods(["GET"])
def contas_pagar_extrato_arquivo(request, extrato_id):
    try:
        upstream = api_get_stream(f"{CP_EXTRATOS_PATH}/{int(extrato_id)}/arquivo")
    except ApiError as exc:
        status_code = exc.status_code if exc.status_code and 400 <= exc.status_code <= 599 else 502
        return HttpResponse(f"Extrato: {extract_api_error_message(exc)}", status=status_code,
                            content_type="text/plain; charset=utf-8")

    def iter_arquivo():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    response = StreamingHttpResponse(iter_arquivo(), content_type=upstream.headers.get("Content-Type") or "application/pdf")
    response["Content-Disposition"] = upstream.headers.get("Content-Disposition") or f'inline; filename="extrato-{extrato_id}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response
