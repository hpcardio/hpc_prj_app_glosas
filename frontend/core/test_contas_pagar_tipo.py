"""Filtro Tipo (Acordo / Recorrente) da Operação do Contas a Pagar (dados fictícios)."""

from unittest.mock import patch

from django.test import TestCase

from core import tests as existing_tests
from core.payables_lazy_testing import lazy_get

OPERACAO = "/financeiro/contas-a-pagar/operacao/"
GESTAO = "/financeiro/contas-a-pagar/gestao/"


class OperacaoFiltroTipoTests(TestCase):
    setUp = existing_tests.ContasPagarTests.setUp

    @patch("core.views.api_get")
    def test_select_tipo_com_acordo_e_recorrente(self, api_get):
        api_get.return_value = existing_tests.ContasPagarTests.payload()
        response = lazy_get(self.client, OPERACAO, {"tipo": "acordo"})
        self.assertContains(response, '<select class="form-select" name="tipo"')
        self.assertContains(response, '<option value="acordo" selected>Acordo</option>', html=False)
        self.assertContains(response, '<option value="recorrente" >Recorrente</option>', html=False)

    @patch("core.views.api_get")
    def test_tipo_vai_para_a_api(self, api_get):
        api_get.return_value = existing_tests.ContasPagarTests.payload()
        lazy_get(self.client, OPERACAO, {"tipo": "recorrente", "empresa": "2"})
        params = api_get.call_args.kwargs["params"]
        self.assertEqual((params["tipo"], params["empresa"]), ("recorrente", "2"))
        # Valor desconhecido não vai para a API.
        lazy_get(self.client, OPERACAO, {"tipo": "normal"})
        self.assertNotIn("tipo", api_get.call_args.kwargs["params"])

    @patch("core.views.api_get")
    def test_gestao_nao_tem_o_filtro_tipo(self, api_get):
        api_get.return_value = existing_tests.ContasPagarTests.payload()
        response = lazy_get(self.client, GESTAO, {"tipo": "acordo"})
        self.assertNotContains(response, 'name="tipo"')
        self.assertNotIn("tipo", api_get.call_args.kwargs.get("params") or {})
