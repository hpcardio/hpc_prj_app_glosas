"""Exportações financeiras com um saldo por parcela."""
from datetime import date
from decimal import Decimal
from io import BytesIO

import xlsxwriter
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import render
from urllib.parse import urlencode

from .payables_export import HEADER_STYLE, MONEY, DATE, _write, _write_header
from .services import ApiError

FAIXAS = {"anterior": "Data passada", "futuro": "Hoje e futuras", "sem_data": "Sem data"}


def exportar(nome, linhas, corte):
    saida = BytesIO()
    wb = xlsxwriter.Workbook(saida, {"constant_memory": True, "strings_to_formulas": False,
                                      "strings_to_urls": False})
    ws = wb.add_worksheet(nome)
    header = wb.add_format(HEADER_STYLE)
    moeda = wb.add_format({"num_format": MONEY})
    data = wb.add_format({"num_format": DATE})
    _write_header(ws, header, ["Empresa", "Fornecedor", "Título MV", "ID parcela", "Parc.",
        "Documento", "Vencimento", "Saldo previsto" if nome == "Provisões" else ("Saldo aberto" if nome != "Vencidos" else "Saldo vencido"),
        "Grupo", "Classificação MV", "Descrição", "OC", "Data de corte"],
        [12, 45, 15, 15, 10, 22, 16, 21, 33, 25, 60, 14, 17])
    ws.freeze_panes(1, 2)
    totais = {}
    vistos = set()
    for i, r in enumerate(linhas, 1):
        k = r["parcela"]
        if k in vistos or not k:
            raise ApiError("Identificação de parcela ausente ou repetida.")
        vistos.add(k)
        grupo = r["grupo"]
        saldo = Decimal(str(r["saldo"]))
        totais[grupo] = totais.get(grupo, Decimal(0)) + saldo
        for j, v in enumerate([r["empresa"], r["fornecedor"], r["titulo"], k, r["numero"],
                               str(r["documento"] or ""), date.fromisoformat(r["vencimento"]) if r["vencimento"] else None,
                               saldo, grupo, r["classe"], r["descricao"], r.get("oc"), date.fromisoformat(corte)]):
            _write(ws, i, j, v, moeda if j == 7 else data if j in (6, 12) else None)
    ws.autofilter(0, 0, len(linhas), 12)
    res = wb.add_worksheet("Resumo")
    _write_header(res, header, ["Grupo", "Saldo em R$", "Data de corte"], [49, 23, 19])
    for i, (label, valor) in enumerate([*sorted(totais.items()), ("Total", sum(totais.values()))], 1):
        res.write_string(i, 0, label)
        res.write_number(i, 1, float(valor), moeda)
        res.write_datetime(i, 2, date.fromisoformat(corte), data)
    wb.close()
    response = HttpResponse(saida.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    slug = "provisoes" if nome == "Provisões" else ("divida" if nome == "Dívida" else "vencidos")
    if nome.startswith("Acordos "):
        slug = nome.lower().replace(" ", "-")
    response["Content-Disposition"] = f'attachment; filename="{slug}-{corte}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    return response


def vencidos(payload, incluir_acordos=False, faixa=None):
    corte = payload["gerado_em"]
    linhas = []
    for f in payload["fornecedores"]:
        for t in f["titulos"]:
            venc = t.get("data_vencimento")
            if not venc or Decimal(str(t["saldo_a_pagar"])) <= 0:
                continue
            if faixa:
                esperado = "vencido" if faixa == "acordos_vencidos" else "a_vencer"
                if (t.get("grupo_financeiro_v2") != "acordos"
                        or t.get("faixa_vencimento_v2") != esperado
                        or (venc < corte) != (esperado == "vencido")):
                    raise ApiError("Filtro de acordos inconsistente. Atualize a consulta.")
            if venc >= corte and not (faixa or incluir_acordos and t.get("grupo_financeiro_v2") == "acordos"):
                continue
            g = t.get("grupo_financeiro_v2")
            if g not in {"acordos", "vencidos_sem_acordo"} or t.get("tipo_quitacao") == "previsto":
                raise ApiError("Grupo do vencido inválido. Atualize a consulta.")
            linhas.append(dict(empresa=t["cd_multi_empresa"], fornecedor=f["nome_fornecedor"],
                titulo=t["codigo_contas_pagar"], parcela=t["codigo_parcela"], numero=t["numero_parcela"],
                documento=t.get("numero_documento"), vencimento=venc, saldo=t["saldo_a_pagar"],
                grupo=("Acordo vencido" if venc < corte else "Acordo a vencer") if g == "acordos" else "Vencido sem acordo",
                classe=t.get("classificacao"), descricao=t.get("descricao_conta")))
    if faixa:
        return exportar("Acordos vencidos" if faixa == "acordos_vencidos" else "Acordos a vencer", linhas, corte)
    return exportar("Dívida" if incluir_acordos else "Vencidos", linhas, corte)


def escopo(filtros):
    return {k: v for k,v in filtros.items() if k in (
        "q", "data_inicio", "data_fim", "empresa", "classificacao", "fornecedores_ids") and v}


def painel(request, resultado, filtros):
    resumo = resultado.get("provisoes")
    if resumo is None:
        raise ApiError("A API de provisões está indisponível.")
    faixa = request.GET.get("prazo", "")
    itens = []
    for r in resumo["itens"]:
        if faixa in FAIXAS and r["faixa"] != faixa:
            continue
        motivo = "Previsão MV" if r["tipo"] == "V" else "A validar"
        itens.append(dict(r, grupo=motivo + " · " + FAIXAS[r["faixa"]]))
    itens.sort(key=lambda r: (r["vencimento"] or "9999", r["parcela"]))
    if request.GET.get("export") == "xlsx":
        return exportar("Provisões", itens, resultado["gerado_em"])
    base = {"visao": "provisoes", **escopo(filtros)}
    response = render(request, "provisoes.html", {
        "p": resumo, "pagina": Paginator(itens, 40).get_page(request.GET.get("page")),
        "voltar": "?" + urlencode(escopo(filtros)), "base": "?" + urlencode(base),
        "link": "?" + urlencode(dict(base, prazo=faixa)),
        "total": sum((Decimal(r["saldo"]) for r in itens), Decimal(0)),
        "prazo": FAIXAS.get(faixa,"Todas"), "corte": resultado["gerado_em"],
    })
    response["Cache-Control"] = "private, no-store"
    return response

