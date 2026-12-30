"""Associação Manual: protocolos do IPM sem processo.

As glosas do demonstrativo do IPM cujo protocolo (NR/TRUE) não tem
processo identificado não chegam ao Follow-Up. Nesta aba o usuário
informa o processo e confirma a remessa do MV sugerida pelas guias.
"""

from math import ceil
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render

from .services import ApiError, api_delete, api_get, api_post
from .views import (
    ASSOCIACOES_REMESSAS_IPM_PATH,
    as_int_or_zero,
    as_positive_int,
    clear_filter_caches,
    format_api_date,
    format_api_datetime,
    format_api_error,
    is_service_unavailable_error,
)

ORIGEM = "ipm_sem_processo"
SEM_PROCESSO_PATH = f"{ASSOCIACOES_REMESSAS_IPM_PATH}/sem-processo"
LIMITE = 10


def _filtros(dados) -> dict:
    return {
        "nr": (dados.get("nr") or "").strip(),
        "competencia": (dados.get("competencia") or "").strip(),
    }


def _query(filtros: dict, page: int | None = None) -> dict:
    query = {"origem": ORIGEM}
    query.update({chave: valor for chave, valor in filtros.items() if valor})
    if page and page > 1:
        query["page"] = page
    return query


def _gravar(request) -> None:
    acao = (request.POST.get("acao") or "associar").strip()
    if acao == "excluir":
        api_delete(
            f"{ASSOCIACOES_REMESSAS_IPM_PATH}/"
            f"{as_int_or_zero(request.POST.get('associacao_id'))}"
        )
        messages.success(
            request,
            "Associação excluída; o protocolo voltou a ficar sem processo.",
        )
        return
    processo = (request.POST.get("numero_processo") or "").strip().upper()
    cd_remessa = as_int_or_zero(request.POST.get("cd_remessa"))
    if not processo or not cd_remessa:
        messages.error(request, "Informe o processo e escolha a remessa.")
        return
    api_post(
        ASSOCIACOES_REMESSAS_IPM_PATH,
        {
            "numero_processo": processo,
            "competencia_producao": request.POST.get("competencia", ""),
            "nr": request.POST.get("nr", ""),
            "cd_remessa": cd_remessa,
        },
    )
    messages.success(
        request,
        f"Protocolo {request.POST.get('nr', '')} associado ao processo "
        f"{processo} (remessa {cd_remessa}). As glosas entram no Follow-Up "
        "na próxima atualização do IPM.",
    )


def _formatar(protocolo: dict) -> dict:
    protocolo["realizacao_inicio_formatada"] = format_api_date(
        protocolo.get("realizacao_inicio")
    )
    protocolo["realizacao_fim_formatada"] = format_api_date(
        protocolo.get("realizacao_fim")
    )
    associacao = protocolo.get("associacao")
    if associacao:
        associacao["data_criacao_formatada"] = format_api_datetime(
            associacao.get("data_criacao")
        )
    sugestoes = protocolo.get("remessas_sugeridas") or []
    processos = sorted({p for r in sugestoes for p in r.get("processos") or []})
    # Só sugere o processo quando as remessas apontam um único.
    protocolo["processo_sugerido"] = processos[0] if len(processos) == 1 else ""
    return protocolo


def view(request):
    if request.method == "POST":
        filtros = {
            "nr": (request.POST.get("nr_filtro") or "").strip(),
            "competencia": (
                request.POST.get("competencia_filtro") or ""
            ).strip(),
        }
        page = as_positive_int(request.POST.get("page"), 1)
        try:
            _gravar(request)
            clear_filter_caches()
        except ApiError as exc:
            messages.error(
                request, format_api_error(exc, "Associação do protocolo")
            )
        return redirect(f"{request.path}?{urlencode(_query(filtros, page))}")

    filtros = _filtros(request.GET)
    page = as_positive_int(request.GET.get("page"), 1)
    offset = (page - 1) * LIMITE
    protocolos: list[dict] = []
    total = 0
    resumo = {"protocolos": 0, "associados": 0, "valor_glosado": "0.00"}
    consulta_indisponivel = False
    try:
        payload = api_get(
            SEM_PROCESSO_PATH,
            params={
                **{chave: valor for chave, valor in filtros.items() if valor},
                "limit": LIMITE,
                "offset": offset,
            },
            timeout=60,
        )
        protocolos = [_formatar(p) for p in payload.get("protocolos") or []]
        total = as_int_or_zero(payload.get("total"))
        resumo.update(payload.get("resumo") or {})
    except ApiError as exc:
        consulta_indisponivel = is_service_unavailable_error(exc)
        if not consulta_indisponivel:
            messages.error(
                request, format_api_error(exc, "Protocolos IPM sem processo")
            )
    total_pages = max(ceil(total / LIMITE), 1)
    if page > total_pages:
        return redirect(
            f"{request.path}?{urlencode(_query(filtros, total_pages))}"
        )
    pagination = {
        "page": page,
        "total_pages": total_pages,
        "has_previous": page > 1,
        "has_next": page < total_pages,
        "previous_url": f"?{urlencode(_query(filtros, page - 1))}",
        "next_url": f"?{urlencode(_query(filtros, page + 1))}",
        "start": offset + 1 if protocolos else 0,
        "end": offset + len(protocolos),
        "total": total,
    }
    return render(
        request,
        "associacoes_ipm_sem_processo.html",
        {
            "protocolos": protocolos,
            "filtros": filtros,
            "resumo": resumo,
            "pagination": pagination,
            "consulta_indisponivel": consulta_indisponivel,
            "petrobras_enabled": settings.PETROBRAS_ENABLED,
        },
    )
