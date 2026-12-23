"""Acordos pela regra do financeiro (classificação ou observação do MV).

O card "Acordos — vencidos e a vencer" fica ao lado de "Vencidos sem
acordos". A prorrogação de vencimento no MV, sozinha, não é acordo: o título
mostra o vencimento original só como histórico.
"""
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from core.payables_export import ACORDO_HEADERS, HEADERS, build_payables_workbook
from core.payables_lazy_testing import lazy_get
from core.payables_priority import summary_card_filters
from core import tests as existing_tests

URL = "/financeiro/contas-a-pagar/operacao/"


def payload_com_acordo():
    data = existing_tests.ContasPagarTests.payload()
    fornecedor = data["fornecedores"][0]
    fornecedor.update({"valor_acordos_v2": "580.00"})
    base = {**fornecedor["titulos"][0], "pagamentos": [], "dias_vencidos": 0}
    fornecedor["titulos"] += [
        # Acordo pela classificação da conta no MV.
        {**base, "codigo_parcela": 225814, "numero_parcela": 2,
         "data_vencimento": "2026-12-21", "valor_total": "580.00",
         "saldo_a_pagar": "580.00", "classificacao": "ACORDO",
         "grupo_financeiro_v2": "acordos", "acordo_identificado_v2": True,
         "origem_acordo_v2": "classificacao_mv"},
        # Só prorrogado no MV: continua a vencer, com o histórico.
        {**base, "codigo_parcela": 225900, "numero_parcela": 3,
         "data_vencimento": "2026-12-28", "valor_total": "300.00",
         "saldo_a_pagar": "300.00", "data_vencimento_original": "2026-04-10",
         "data_acordo": "2026-11-12", "situacao_acordo": "a_vencer",
         "grupo_financeiro_v2": "demais_a_vencer"},
    ]
    data["financeiro_v2"]["valores"].update({
        "acordos": "580.00", "acordos_vencidos": "0.00", "acordos_a_vencer": "580.00",
    })
    return data


class AcordosTests(TestCase):
    setUp = existing_tests.ContasPagarTests.setUp

    @patch("core.views.api_get")
    def test_cards_e_titulos_seguem_a_regra_do_financeiro(self, api_get):
        api_get.return_value = payload_com_acordo()

        response = lazy_get(self.client, URL, details=True)

        self.assertContains(response, "ACORDOS — VENCIDOS E A VENCER")
        self.assertContains(response, "VENCIDOS SEM ACORDOS")
        self.assertContains(response, "R$ 4.100.000,00")
        self.assertContains(response, "componente=acordos")
        self.assertContains(response, "componente=vencidos_sem_acordo")
        self.assertContains(response, "R$ 580,00 em acordos</b>")
        self.assertContains(response, 'class="payables-title-card is-agreement"', count=1)
        self.assertContains(response, ">Acordo</strong>")
        self.assertContains(response, "Pela classificação da conta no MV")
        # Prorrogação: só histórico.
        self.assertContains(response, "Vencimento prorrogado no MV")
        self.assertContains(response, "orig. 10/04/2026")
        self.assertContains(response, "NOVO VENCIMENTO")
        self.assertNotContains(response, "Dívida vencida em acordo")

    @patch("core.views.api_get")
    def test_acordo_so_pela_observacao_fica_sinalizado(self, api_get):
        data = payload_com_acordo()
        titulo = data["fornecedores"][0]["titulos"][1]
        titulo.update({"classificacao": None, "origem_acordo_v2": "observacao_mv",
                       "pendencia_classificacao_v2": "somente_observacao"})
        data["financeiro_v2"]["valores"]["acordos_so_observacao"] = "580.00"
        api_get.return_value = data

        response = lazy_get(self.client, URL, details=True)

        self.assertContains(response, "R$ 580,00 identificados só pela observação: validar")
        self.assertContains(response, ">Acordo *</strong>")
        self.assertContains(response, "Só pela observação: validar a classificação no MV")

    @patch("core.views.api_get")
    def test_sem_acordo_nao_destaca_titulo(self, api_get):
        api_get.return_value = existing_tests.ContasPagarTests.payload()
        response = lazy_get(self.client, URL, details=True)
        self.assertNotContains(response, "payables-title-card is-agreement")
        self.assertNotContains(response, "em acordos</b>")
        self.assertNotContains(response, "identificados só pela observação")

    def test_cards_novos_filtram_pela_api(self):
        for componente in ("vencidos_sem_acordo", "acordos", "demais_a_vencer"):
            self.assertEqual(
                summary_card_filters({"componente": componente}),
                {"componente": componente},
            )

    def test_planilha_traz_grupo_status_e_prorrogacao(self):
        fornecedor = payload_com_acordo()["fornecedores"][0]
        sheet = load_workbook(BytesIO(build_payables_workbook([fornecedor])))["Contas vencidas"]
        linhas = {
            sheet.cell(row=r, column=HEADERS.index("Título") + 1).value: r
            for r in (2, 3, 4)
        }
        valor = lambda titulo, header: sheet.cell(
            row=linhas[titulo], column=HEADERS.index(header) + 1
        ).value
        self.assertEqual(HEADERS[-3:], ACORDO_HEADERS)
        self.assertEqual(valor("225814", "Status"), "Acordo")
        self.assertEqual(valor("225814", "Grupo financeiro"), "Acordo")
        self.assertEqual(valor("225814", "Origem do acordo"), "Classificação do MV")
        self.assertEqual(valor("225814", "Acordos do fornecedor"), 580)
        self.assertEqual(valor("99", "Status"), "Em atraso")
        self.assertEqual(valor("99", "Grupo financeiro"), "Vencido sem acordo")
        self.assertEqual(valor("99", "Vencidos sem acordos do fornecedor"), 500000)
        self.assertIsNone(valor("99", "Vencimento original (prorrogação)"))
        self.assertEqual(valor("225900", "Status"), "A vencer")
        self.assertEqual(valor("225900", "Grupo financeiro"), "A vencer sem acordo")
        self.assertEqual(
            valor("225900", "Vencimento original (prorrogação)").date().isoformat(), "2026-04-10"
        )


class ExportacaoFiltroTests(TestCase):
    setUp = existing_tests.ContasPagarTests.setUp

    @patch("core.views.api_get")
    def test_botao_exportar_mostra_o_filtro_do_card(self, api_get):
        api_get.return_value = payload_com_acordo()
        response = lazy_get(self.client, URL + "?componente=em_acordo")
        self.assertContains(response, "Exportar Excel · Dívida vencida em acordo")
        self.assertIn("componente=em_acordo", response.context["export_url"])

    @patch("core.views.api_get")
    def test_botao_exportar_sem_filtro_de_card(self, api_get):
        api_get.return_value = payload_com_acordo()
        response = lazy_get(self.client, URL)
        self.assertContains(response, "Exportar Excel</a>")


class LoginComExportacaoTests(TestCase):
    @patch("core.views.api_get")
    @patch("core.views.api_authenticate")
    def test_login_volta_para_a_tela_e_nao_para_o_download(self, authenticate, api_get):
        authenticate.return_value = {"access_token": "token-seguro"}
        api_get.return_value = {
            "id": 10, "nome": "Financeiro", "email": "fin@teste.com",
            "perfil": "usuario", "telas_permitidas": ["contas_pagar_operacao"],
        }
        response = self.client.post("/login/", {
            "email": "fin@teste.com", "password": "senha",
            "next": URL + "?q=&componente=em_acordo&export=xlsx",
        })
        self.assertRedirects(
            response, URL + "?q=&componente=em_acordo", fetch_redirect_response=False,
        )


class VencimentoAnteriorTests(TestCase):
    """Vencimento alterado no MV fora da regra de acordo legada."""

    setUp = existing_tests.ContasPagarTests.setUp

    @staticmethod
    def payload():
        data = payload_com_acordo()
        data["fornecedores"][0]["titulos"][1].update({
            "data_vencimento": "2026-12-15",
            "data_vencimento_anterior": "2026-11-17",
            "data_alteracao_vencimento": "2026-11-17",
        })
        return data

    @patch("core.views.api_get")
    def test_listagem_mostra_orig_antes_de_expandir(self, api_get):
        api_get.return_value = self.payload()

        response = lazy_get(self.client, URL, details=True)

        self.assertContains(
            response,
            '<strong>15/12/2026</strong><em title="Vencimento original, antes da '
            'alteração no MV em 17/11/2026">orig. 17/11/2026</em>',
        )
        self.assertContains(response, "Vencimento alterado no MV")
        # O acordo legado continua com o próprio texto.
        self.assertContains(response, "orig. 10/04/2026")

    def test_acordo_legado_tem_precedencia(self):
        data = self.payload()
        titulo = data["fornecedores"][0]["titulos"][2]
        titulo.update({"data_vencimento_anterior": "2026-03-01",
                       "data_alteracao_vencimento": "2026-03-02"})
        sheet = load_workbook(BytesIO(build_payables_workbook(data["fornecedores"])))[
            "Contas vencidas"
        ]
        linhas = {
            sheet.cell(row=r, column=HEADERS.index("Título") + 1).value: r
            for r in (2, 3, 4)
        }
        valor = lambda titulo, header: sheet.cell(
            row=linhas[titulo], column=HEADERS.index(header) + 1
        ).value
        self.assertEqual(
            valor("225814", "Vencimento original (prorrogação)").date().isoformat(),
            "2026-11-17",
        )
        self.assertEqual(
            valor("225814", "Data da prorrogação no MV").date().isoformat(), "2026-11-17"
        )
        self.assertEqual(
            valor("225900", "Vencimento original (prorrogação)").date().isoformat(),
            "2026-04-10",
        )
        self.assertEqual(
            valor("225900", "Data da prorrogação no MV").date().isoformat(), "2026-11-12"
        )


class AvisoDadosDoMvTests(TestCase):
    """MV sem resposta: a API serve a última leitura boa (dados_mv_em)."""

    setUp = existing_tests.ContasPagarTests.setUp

    @patch("core.views.api_get")
    def test_operacao_avisa_o_horario_da_ultima_leitura(self, api_get):
        api_get.return_value = {
            **payload_com_acordo(), "dados_mv_em": "2026-12-23T09:00:00-03:00",
        }
        response = lazy_get(self.client, URL)
        self.assertContains(response, 'class="payables-stale-notice" role="status"')
        self.assertContains(response, "O MV não respondeu agora.")
        self.assertContains(response, "dados lidos em 23/12/2026 às 09:00")

    @patch("core.views.api_get")
    def test_sem_reserva_nao_mostra_aviso(self, api_get):
        for valor in (None, "", "data-invalida"):
            api_get.return_value = {**payload_com_acordo(), "dados_mv_em": valor}
            response = lazy_get(self.client, URL)
            self.assertNotContains(response, "payables-stale-notice")
