"""Tela Contas a Pagar · Juros pagos (MV), com dados fictícios."""

from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from core.services import ApiError

URL = "/financeiro/contas-a-pagar/juros/"
API = "/app_glosas/financeiro/contas-a-pagar/juros"
API_GET = "core.contas_pagar_juros.api_get"


def _baixa(codigo, juros, **extra):
    return {
        "cd_pagcon_pag": codigo, "cd_itcon_pag": codigo + 1000, "cd_con_pag": codigo + 2000, "parcela": 1,
        "empresa": 1, "cd_fornecedor": 10, "fornecedor": "FORNECEDOR TESTE", "documento": f"NF{codigo}",
        "data_pagamento": "2026-03-05", "vencimento": "2026-02-01", "cd_con_cor": 1, "valor_pago": "1000.00",
        "valor_acrescimo": juros, "juros_1": juros, "juros_7": "0.00", "juros_rateio": "0.00",
        "rateio_bruto": "0.00", "juros": juros, "mencao": True, "multa": False, "excecao": False,
        "criterio": "ACRESCIMO", "criterio_descricao": "Acréscimo de juros na baixa", **extra,
    }


def payload():
    return {
        "inicio": "2026-01-01", "data_corte": "2026-12-18", "filtros": {"empresa": None, "q": None},
        "empresas": [{"codigo": 1, "nome": "HOSPITAL"}, {"codigo": 2, "nome": "CLINICA"}],
        "total": "1234.56", "baixas_com_juros": 2,
        "composicao": {
            "codigo_1": {"valor": "1200.00", "baixas": 1}, "codigo_7": {"valor": "0.00", "baixas": 0},
            "rateio": {"valor": "34.56", "baixas": 1},
        },
        "sobreposicao": 0,
        "por_empresa": [{"empresa": 1, "nome": "HOSPITAL", "valor": "1234.56", "baixas": 2}],
        "fornecedores": [{
            "empresa": 1, "cd_fornecedor": 10, "fornecedor": "FORNECEDOR TESTE", "valor": "1234.56",
            "juros_1": "1200.00", "juros_7": "0.00", "juros_rateio": "34.56", "revisar": 0,
            "baixas": [
                _baixa(1, "1200.00"),
                _baixa(2, "34.56", juros_1="0.00", juros_rateio="34.56", rateio_bruto="34.56",
                       criterio="RATEIO E TEXTO", criterio_descricao="Rateio de juros com texto que cita juros"),
            ],
        }],
        "pendencias": [_baixa(3, "0.00", juros_1="0.00", criterio="REVISAR TEXTO",
                              criterio_descricao="Só o texto cita juros: sem valor atribuído")],
    }


class JurosPagosTests(TestCase):
    def _entrar(self, telas=("contas_pagar_gestao",), perfil="usuario"):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Financeiro", "perfil": perfil, "telas_permitidas": list(telas)}
        session.save()

    def setUp(self):
        self._entrar()

    def test_indicador_composicao_e_pendencias(self):
        with patch(API_GET, return_value=payload()) as api_get:
            response = self.client.get(URL, {"inicio": "2026-01-01", "fim": "2026-12-18", "empresa": "1", "q": " teste "})
        api_get.assert_called_once_with(
            API, {"inicio": "2026-01-01", "fim": "2026-12-18", "empresa": "1", "q": "teste"}, timeout=90
        )
        self.assertContains(response, "JUROS PAGOS NO MV")
        self.assertContains(response, "R$ 1.234,56")
        self.assertContains(response, "2 baixas com juros · 01/01/2026 a 18/12/2026 (corte)")
        self.assertContains(response, "não somar ao contas a pagar em aberto")
        self.assertContains(response, "RATEIO DE JUROS")
        self.assertContains(response, "Para revisão · 1 baixa sem valor atribuído")
        self.assertContains(response, '<span class="nav-label">6. Juros pagos</span>')

    def test_parametros_invalidos_nao_vao_para_a_api(self):
        with patch(API_GET, return_value=payload()) as api_get:
            self.client.get(URL, {"inicio": "01/01/2026", "empresa": "x"})
        api_get.assert_called_once_with(API, {}, timeout=90)

    def test_excel_tem_resumo_baixas_e_pendencias(self):
        with patch(API_GET, return_value=payload()):
            response = self.client.get(URL, {"exportar": "xlsx"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("juros_pagos_mv_", response["Content-Disposition"])
        wb = load_workbook(BytesIO(response.content))
        self.assertEqual(wb.sheetnames, ["Resumo", "Baixas com juros", "Pendências"])
        self.assertEqual(wb["Resumo"]["B3"].value, 1234.56)
        baixas = list(wb["Baixas com juros"].iter_rows(min_row=2, values_only=True))
        self.assertEqual([b[7] for b in baixas], [1, 2])
        self.assertEqual(sum(b[14] for b in baixas), 1234.56)
        self.assertEqual(wb["Pendências"].max_row, 2)

    def test_erro_da_api_mostra_mensagem(self):
        with patch(API_GET, side_effect=ApiError("fora", status_code=None)):
            response = self.client.get(URL)
        self.assertContains(response, "Não foi possível carregar os juros")
        self.assertNotContains(response, "JUROS PAGOS NO MV")

    def test_sem_acesso_a_gestao(self):
        self._entrar(("contas_pagar_operacao",))
        with patch(API_GET) as api_get:
            response = self.client.get(URL)
        api_get.assert_not_called()
        self.assertNotEqual(response.status_code, 200)
