"""Recorrentes no Contas a Pagar: atalhos da Operação, histórico e versões (dados fictícios)."""

import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from core import tests as existing_tests
from core.payables_lazy_testing import lazy_get
from core.services import ApiError

OPERACAO = "/financeiro/contas-a-pagar/operacao/"
HISTORICO = "/financeiro/contas-a-pagar/recorrentes/historico/"
VERSOES = "/financeiro/contas-a-pagar/recorrentes/versoes/"
API_REC = "/app_glosas/financeiro/contas-a-pagar/recorrentes"


def payload_operacao(habilitada=True, versao="rec-20261218-v1"):
    data = existing_tests.ContasPagarTests.payload()
    data["recorrencia"] = {"habilitada": habilitada, "versao": versao, "filtro": "todas", "empresa": None}
    data["opcoes_empresa"] = [{"codigo": 1, "nome": "HOSPITAL"}, {"codigo": 2, "nome": "CLINICA"}]
    fornecedor = data["fornecedores"][0]
    fornecedor["recorrencia"] = {
        "selo": "Misto", "grupos": ["FOLHA PJ"], "titulos": {"recorrentes": 1, "fora": 1, "sem_vinculo": 0},
        "saldo_recorrente_operacao": "500.00", "saldo_recorrente_acordo": "0.00", "saldo_demais": "90.00",
    }
    base = fornecedor["titulos"][0]
    base["recorrencia"] = {"vinculo": True, "recorrente": 1, "cenario_47": 1, "grupo": "G001",
                           "nome_grupo": "FOLHA PJ", "origem_grupo": "Analice", "motivo": "Operação mensal"}
    fornecedor["titulos"].append({**base, "codigo_parcela": 77, "recorrencia": {
        "vinculo": True, "recorrente": 0, "cenario_47": 0, "grupo": "F010", "nome_grupo": "AVULSOS",
        "origem_grupo": "Revisão", "motivo": "Ajuste ou multa"}})
    return data


class OperacaoRecorrentesTests(TestCase):
    setUp = existing_tests.ContasPagarTests.setUp

    @patch("core.views.api_get")
    def test_atalhos_so_com_recurso_ligado_e_versao_ativa(self, api_get):
        api_get.return_value = payload_operacao()
        response = lazy_get(self.client, OPERACAO)
        self.assertContains(response, 'class="payables-recurrence-tabs"')
        self.assertContains(response, "?recorrencia=cenario_47")
        self.assertContains(response, "Histórico por mês")
        self.assertContains(response, '<option value="2" >2 · CLINICA</option>', html=False)
        api_get.return_value = payload_operacao(habilitada=False)
        self.assertNotContains(lazy_get(self.client, OPERACAO), "payables-recurrence-tabs")
        api_get.return_value = payload_operacao(versao=None)
        self.assertNotContains(lazy_get(self.client, OPERACAO), "payables-recurrence-tabs")

    @patch("core.views.api_get")
    def test_filtros_vao_para_a_api_e_ficam_nos_links(self, api_get):
        api_get.return_value = payload_operacao()
        response = lazy_get(self.client, OPERACAO, {"recorrencia": "recorrentes", "empresa": "2"})
        params = api_get.call_args.kwargs["params"]
        self.assertEqual((params["recorrencia"], params["empresa"]), ("recorrentes", "2"))
        self.assertContains(response, "Recorrência aplicada")
        self.assertContains(response, '<input type="hidden" name="recorrencia" value="recorrentes">')
        self.assertContains(response, "?empresa=2&amp;recorrencia=mistos")
        # Valor desconhecido não vai para a API.
        lazy_get(self.client, OPERACAO, {"recorrencia": "qualquer", "empresa": "x"})
        params = api_get.call_args.kwargs["params"]
        self.assertNotIn("recorrencia", params)
        self.assertNotIn("empresa", params)

    @patch("core.views.api_get")
    def test_detalhe_mostra_selo_subtotais_e_classificacao(self, api_get):
        api_get.return_value = payload_operacao()
        response = lazy_get(self.client, OPERACAO, details=True)
        self.assertContains(response, 'payables-recurrence-badge is-misto')
        self.assertContains(response, "RECORRENTE (OPERAÇÃO)")
        self.assertContains(response, "Recorrentes · 1")
        self.assertContains(response, "Fora do subtotal recorrente · AVULSOS · Ajuste ou multa")
        self.assertContains(response, "is-non-recurring")


def historico_payload():
    return {
        "versao": "rec-v1", "inicio": "2026-01-01", "fim": "2026-12-21", "cenario": "recorrente",
        "meses": ["2026-01", "2026-02"], "totais_mes": {"2026-01": [2, 150000, 149000], "2026-02": [1, 50000, 49900]},
        "total": [3, 200000, 198900],
        "fornecedores": [{"empresa": 1, "fornecedor": 10, "nome": "FORNECEDOR TESTE", "selo": "Misto",
                          "grupos": ["FOLHA PJ"], "meses": {"2026-01": [2, 150000, 149000], "2026-02": [1, 50000, 49900]},
                          "total": [3, 200000, 198900]}],
    }


class HistoricoVersoesTests(TestCase):
    def _entrar(self, perfil="usuario", telas=("contas_pagar_operacao",)):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Financeiro", "perfil": perfil, "telas_permitidas": list(telas)}
        session.save()

    def setUp(self):
        self._entrar()

    @patch("core.contas_pagar_recorrentes.api_get")
    def test_historico_por_mes_liquido_e_bruto(self, api_get):
        api_get.return_value = historico_payload()
        response = self.client.get(HISTORICO, {"cenario": "cenario_47", "empresa": "1", "q": "folha"})
        api_get.assert_called_once_with(
            f"{API_REC}/historico", {"empresa": "1", "cenario": "cenario_47", "q": "folha"}, timeout=90
        )
        self.assertContains(response, "jan/26")
        self.assertContains(response, "1.490,00")  # líquido de janeiro
        self.assertContains(response, "Bruto R$ 2.000,00 · Líquido R$ 1.989,00")
        self.assertNotContains(response, "Versões da classificação")
        response = self.client.get(HISTORICO, {"valor": "bruto"})
        self.assertContains(response, "1.500,00")

    @patch("core.contas_pagar_recorrentes.api_get")
    def test_titulos_do_fornecedor(self, api_get):
        api_get.return_value = {"titulos": [{
            "titulo": 100, "documento": "NF1", "lancamento": "2026-01-05", "bruto_cent": 50000, "liquido_cent": 49900,
            "parcelas": 1, "recorrencia": {"vinculo": False, "recorrente": 0, "nome_grupo": None, "motivo": "Sem classificação na versão ativa"},
        }]}
        response = self.client.get(f"{HISTORICO}titulos/", {"empresa": "1", "fornecedor": "10"})
        self.assertContains(response, "Em revisão · Sem classificação na versão ativa")
        self.assertEqual(self.client.get(f"{HISTORICO}titulos/", {"empresa": "x", "fornecedor": "10"}).status_code, 400)

    def test_versoes_so_para_ti_e_administrador(self):
        self.assertEqual(self.client.get(VERSOES).status_code, 403)

    @patch("core.contas_pagar_recorrentes.api_request")
    @patch("core.contas_pagar_recorrentes.api_get")
    def test_carga_envia_os_tres_arquivos(self, api_get, api_request):
        self._entrar(perfil="ti")
        api_request.return_value.json.return_value = {"grupos": 3, "titulos": 5, "ja_carregada": False}
        arquivos = {nome: SimpleUploadedFile(f"{nome}.json", json.dumps([{"n": nome}]).encode(), "application/json")
                    for nome in ("grupos", "titulos", "controle")}
        response = self.client.post(VERSOES, {"acao": "carregar", "versao": "rec-v1", **arquivos})
        self.assertRedirects(response, f"{VERSOES}?conferir=rec-v1", fetch_redirect_response=False)
        args, kwargs = api_request.call_args
        self.assertEqual(args, ("POST", f"{API_REC}/versoes"))
        self.assertEqual(kwargs["json"]["titulos"], [{"n": "titulos"}])
        self.assertEqual(kwargs["timeout"], 120)

    @patch("core.contas_pagar_recorrentes.api_request")
    def test_pacote_recusado_mostra_os_erros(self, api_request):
        self._entrar(perfil="administrador")
        erro = json.dumps({"detail": {"mensagem": "Pacote recusado.", "erros": ["Título repetido: empresa 1, título 2"]}})
        api_request.side_effect = ApiError(erro, 422)
        arquivos = {nome: SimpleUploadedFile(f"{nome}.json", b"[]") for nome in ("grupos", "titulos", "controle")}
        with patch("core.contas_pagar_recorrentes.api_get", return_value={"habilitada": False, "versoes": []}):
            response = self.client.post(VERSOES, {"acao": "carregar", "versao": "rec-v1", **arquivos}, follow=True)
        self.assertContains(response, "Pacote recusado. Título repetido: empresa 1, título 2")

    @patch("core.contas_pagar_recorrentes.api_get")
    def test_conferencia_no_mv(self, api_get):
        self._entrar(perfil="ti")
        conferencia = {
            "versao": "rec-v1", "inicio": "2026-01-01", "corte": "2026-12-18", "titulos_pacote": 5, "conferem": 4,
            "quantidades": {"valor_divergente": 1, "fornecedor_divergente": 0, "sem_parcelas": 0, "ausentes": 0},
            "situacoes": {"valor_divergente": [{"empresa": 1, "titulo": 100, "fornecedor": 10, "fornecedor_mv": 10,
                                                "grupo": "G001", "lancamento": "2026-01-05", "bruto_cent_pacote": 50000,
                                                "bruto_cent_mv": 51000, "liquido_cent_pacote": 49900, "liquido_cent_mv": 50900}]},
            "cenarios": {"recorrente": {"pacote": [3, 170000, 169700], "mv": [3, 171000, 170700]},
                         "cenario_47": {"pacote": [4, 200000, 199600], "mv": [4, 201000, 200600]}},
            "fora_do_pacote": {"quantidade": 0, "soma": [0, 0, 0], "titulos": []},
            "posteriores_ao_corte": {"quantidade": 1, "soma": [1, 7000, 7000], "titulos": [
                {"empresa": 1, "fornecedor": 10, "nome_fornecedor": "FORNECEDOR TESTE", "titulo": 888, "documento": "X",
                 "lancamento": "2026-12-19", "bruto_cent": 7000, "liquido_cent": 7000, "parcelas": 1}]},
            "grupos": 3,
        }
        api_get.side_effect = [{"habilitada": False, "versoes": [{"versao": "rec-v1", "ativa": False, "grupos": 3, "titulos": 5,
                                                                  "carregada_em": "2026-12-21T10:00:00", "carregada_por": 4}]}, conferencia]
        response = self.client.get(VERSOES, {"conferir": "rec-v1"})
        self.assertContains(response, "4 de 5")
        self.assertContains(response, "1.710,00")
        self.assertContains(response, "Lançados depois do corte (precisam de classificação) · 1")
        self.assertContains(response, "desligado")
