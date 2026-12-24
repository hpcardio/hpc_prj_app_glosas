"""Provisões e exportações de vencidos/acordos da Operação (dados fictícios)."""

from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from . import tests as existing_tests

URL = "/financeiro/contas-a-pagar/operacao/"
CORTE = "2026-12-23"


def previsao(parcela, faixa, tipo="V", vencimento="2026-12-20", saldo="10.00"):
    return {
        "parcela": parcela, "titulo": 900 + parcela, "numero": 1, "empresa": 1,
        "codigo": 10, "fornecedor": "FORNECEDOR FICTICIO", "documento": f"DOC-{parcela}",
        "descricao": "PREVISAO DE TESTE", "classe": "SERVICOS", "vencimento": vencimento,
        "oc": None, "tipo": tipo, "saldo": saldo, "faixa": faixa,
    }


def provisoes():
    return {
        "provisoes": {
            "anterior": "10.00", "futuro": "25.00", "sem_data": "0.00",
            "revisao": "25.00", "total": "35.00", "quantidade": 2,
            "itens": [
                previsao(2, "futuro", tipo="C", vencimento="2026-12-30", saldo="25.00"),
                previsao(1, "anterior"),
            ],
        },
        "gerado_em": CORTE,
    }


def titulo(parcela, vencimento, grupo, faixa, saldo="50.00"):
    return {
        "codigo_parcela": parcela, "codigo_contas_pagar": 700 + parcela,
        "numero_parcela": 1, "cd_multi_empresa": 1, "numero_documento": f"NF-{parcela}",
        "data_vencimento": vencimento, "saldo_a_pagar": saldo,
        "grupo_financeiro_v2": grupo, "faixa_vencimento_v2": faixa,
        "tipo_quitacao": "aberto", "classificacao": "SERVICOS",
        "descricao_conta": "SERVICO FICTICIO",
    }


def vencidos():
    return {
        "gerado_em": CORTE, "total_pages": 1,
        "fornecedores": [{
            "nome_fornecedor": "FORNECEDOR FICTICIO",
            "titulos": [
                titulo(1, "2026-12-20", "vencidos_sem_acordo", "vencido"),
                titulo(2, "2026-12-21", "acordos", "vencido", "30.00"),
                titulo(3, "2026-12-28", "acordos", "a_vencer", "20.00"),
                titulo(4, "2026-12-29", "vencidos_sem_acordo", "a_vencer"),
                titulo(5, "2026-12-19", "vencidos_sem_acordo", "vencido", "0.00"),
            ],
        }],
    }


def planilha(response):
    wb = load_workbook(BytesIO(response.content), read_only=True)
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb}


class ProvisoesTests(TestCase):
    setUp = existing_tests.ContasPagarTests.setUp

    @patch("core.views.api_get")
    def test_painel_de_provisoes_lista_e_filtra_por_prazo(self, api_get):
        api_get.return_value = provisoes()
        response = self.client.get(URL, {"visao": "provisoes", "q": "fict"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        params = api_get.call_args.kwargs["params"]
        self.assertEqual(params["painel_previsoes"], "lista")
        self.assertEqual(params["q"], "fict")
        self.assertContains(response, "Previsão MV · Data passada")
        self.assertContains(response, "A validar · Hoje e futuras")
        self.assertContains(response, "Todas · 2 parcelas")
        response = self.client.get(URL, {"visao": "provisoes", "prazo": "futuro"})
        self.assertContains(response, "Hoje e futuras · 1 parcelas")
        self.assertNotContains(response, "Previsão MV · Data passada")

    @patch("core.views.api_get")
    def test_exporta_provisoes_ordenadas_por_vencimento(self, api_get):
        api_get.return_value = provisoes()
        response = self.client.get(URL, {"visao": "provisoes", "export": "xlsx"})
        self.assertIn("provisoes-2026-12-23.xlsx", response["Content-Disposition"])
        abas = planilha(response)
        self.assertEqual([r[3] for r in abas["Provisões"][1:]], [1, 2])
        self.assertEqual(abas["Resumo"][-1][:2], ["Total", 35.0])

    @patch("core.views.api_get")
    def test_exporta_vencidos_e_divida(self, api_get):
        api_get.return_value = vencidos()
        response = self.client.get(URL, {"export": "vencidos"})
        self.assertEqual(api_get.call_args.kwargs["params"]["excluir_provisoes_oc"], "true")
        linhas = planilha(response)["Vencidos"][1:]
        # Só o que venceu antes do corte e tem saldo.
        self.assertEqual([r[3] for r in linhas], [1, 2])
        self.assertEqual([r[8] for r in linhas], ["Vencido sem acordo", "Acordo vencido"])
        response = self.client.get(URL, {"export": "divida"})
        self.assertIn("divida-2026-12-23.xlsx", response["Content-Disposition"])
        linhas = planilha(response)["Dívida"][1:]
        # A dívida soma os acordos a vencer.
        self.assertEqual([r[3] for r in linhas], [1, 2, 3])

    @patch("core.views.api_get")
    def test_leitura_incompleta_nao_exporta(self, api_get):
        dados = vencidos()
        dados["dados_mv_em"] = "2026-12-23T08:00:00"
        api_get.return_value = dados
        response = self.client.get(URL, {"export": "vencidos"})
        self.assertEqual(response.status_code, 302)
