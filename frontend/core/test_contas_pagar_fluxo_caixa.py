"""Tela Contas a Pagar · Fluxo de Caixa, com dados fictícios."""

import csv
import io
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from core.access import RESTRICTED_KEYS, ROUTE_PERMISSIONS, SCREEN_KEYS, allowed_screen_keys
from core.services import ApiError

URL = "/financeiro/contas-a-pagar/fluxo-de-caixa/"
API = "/app_glosas/financeiro/contas-a-pagar/fluxo-de-caixa"
API_GET = "core.contas_pagar_fluxo_caixa.api_get"


def _evento(**extra):
    return {
        "id": "CP-1", "empresa_nome": "ALFA", "nome": "FORNECEDOR TESTE", "documento": "123", "titulo": 10,
        "parcela": 1, "data": "2026-12-20", "vencimento": "2026-12-20", "fase": "projetado", "natureza": "Operação",
        "direcao": "saida", "valor": 123405, "recorrente": True, "acordo": False, "interno": False,
        "estimado": False, "criterio": "Classificação do MV", "origem": "Contas a pagar · MV", **extra,
    }


class FluxoCaixaTests(TestCase):
    def _entrar(self, telas=("fluxo_caixa",), perfil="usuario"):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Financeiro", "perfil": perfil, "telas_permitidas": list(telas)}
        session.save()

    def setUp(self):
        self._entrar()

    def test_pagina_abre_sem_consultar_a_api(self):
        with patch(API_GET) as api_get:
            response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        api_get.assert_not_called()
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, 'id="fluxo-caixa"')
        self.assertContains(response, f'data-url-dados="{URL}dados/"')

    def test_item_proprio_no_menu_financeiro(self):
        html = self.client.get(URL).content.decode()
        self.assertIn('<span class="nav-label">Fluxo de Caixa</span>', html)
        self.assertNotIn("6. Fluxo de Caixa", html)
        # Só com o Fluxo de Caixa, o submenu Contas a Pagar nem aparece.
        self.assertNotIn('<span class="nav-label">Contas a Pagar</span>', html)
        self.assertNotIn("1. Operação", html)
        self._entrar(("fluxo_caixa", "contas_pagar_gestao"))
        html = self.client.get(URL).content.decode()
        self.assertIn('<span class="nav-label">6. Juros pagos</span>', html)
        # Um único link, direto em Financeiro (não aninhado em Contas a Pagar).
        self.assertEqual(html.count(f'href="{URL}"'), 1)
        self.assertIn(f'<a class="nav-subitem is-active" href="{URL}"', html)

    def test_link_do_extrato_so_para_quem_tem_acesso(self):
        self.assertNotContains(self.client.get(URL), "data-url-extrato=")
        self._entrar(("fluxo_caixa", "contas_pagar_nfse_regras"))
        self.assertContains(self.client.get(URL), "data-url-extrato=")

    def test_tela_restrita_ate_ser_liberada(self):
        self.assertIn("fluxo_caixa", SCREEN_KEYS)
        self.assertIn("fluxo_caixa", RESTRICTED_KEYS)
        self.assertNotIn("fluxo_caixa", allowed_screen_keys({"telas_permitidas": None}))
        self._entrar(("contas_pagar_operacao",))
        for rota in ("", "dados/", "mensal/", "matriz/", "lancamentos/", "lancamentos/exportar/", "lancamentos/CP-1/"):
            with self.subTest(rota=rota), patch(API_GET) as api_get:
                response = self.client.get(URL + rota)
                self.assertEqual(response.status_code, 302)
                self.assertIn("acesso_negado=1", response["Location"])
                api_get.assert_not_called()
        self.assertNotContains(self.client.get("/acesso-negado/", follow=True), "6. Fluxo de Caixa", status_code=403)

    def test_todas_as_rotas_exigem_a_permissao(self):
        rotas = [r for r in ROUTE_PERMISSIONS if r.startswith("contas_pagar_fluxo_caixa")]
        self.assertEqual(len(rotas), 7)
        self.assertEqual({ROUTE_PERMISSIONS[r] for r in rotas}, {"fluxo_caixa"})

    def test_dados_repassam_so_os_filtros_conhecidos(self):
        with patch(API_GET, return_value={"indicadores": {"saldo_inicial": None}}) as api_get:
            response = self.client.get(f"{URL}dados/", {"empresa": "0", "horizonte": "30", "estimativas": "true", "x": "1"})
        self.assertEqual(api_get.call_args.args, (API, {"empresa": "0", "horizonte": "30", "estimativas": "true"}))
        self.assertIsNone(response.json()["indicadores"]["saldo_inicial"])
        self.assertIn("no-store", response["Cache-Control"])

    def test_mensal_repassa_meses_e_filtros(self):
        with patch(API_GET, return_value={"meses": []}) as api_get:
            response = self.client.get(f"{URL}mensal/", {"meses": "12", "empresa": "1", "estimativas": "true", "agrupar": "mes", "x": "1"})
        self.assertEqual(api_get.call_args.args, (
            f"{API}/mensal", {"empresa": "1", "agrupar": "mes", "estimativas": "true", "meses": "12"},
        ))
        self.assertEqual(response.json(), {"meses": []})
        self.assertIn("no-store", response["Cache-Control"])

    def test_layout_2027_na_pagina(self):
        html = self.client.get(URL).content.decode()
        self.assertIn(f'data-url-mensal="{URL}mensal/"', html)
        for trecho in (
            "Composição do fluxo", "Comparar meses", "Por mês", "Matriz anual", "Exportar CSV",
            "Evolução do caixa", 'id="fx-meses"', "Bases e critérios", "Saídas previstas",
            "Provisão × realizado.", "Diferente da provisão (⚠).", 'id="fx-aviso-provisao"',
        ):
            self.assertIn(trecho, html)
        # A matriz semanal antiga saiu; Lançamentos, Saldos e Pendências continuam.
        self.assertNotIn('id="fx-agrupar"', html)
        for secao in ("fx-lancamentos", "fx-saldos", "fx-pendencias"):
            self.assertIn(f'id="{secao}"', html)

    def test_matriz_lancamentos_e_detalhe(self):
        with patch(API_GET, return_value={}) as api_get:
            self.client.get(f"{URL}matriz/", {"caminhos": '[["saida"]]'})
            self.assertEqual(api_get.call_args.args, (f"{API}/matriz", {"caminhos": '[["saida"]]'}))
            self.client.get(f"{URL}lancamentos/", {"fase": "aberto", "q": "alfa", "page": "2"})
            self.assertEqual(api_get.call_args.args, (f"{API}/lancamentos", {"fase": "aberto", "q": "alfa", "page": "2"}))
            self.client.get(f"{URL}lancamentos/CP-1/")
            self.assertEqual(api_get.call_args.args[0], f"{API}/lancamentos/CP-1")

    def test_erro_da_api_chega_legivel(self):
        with patch(API_GET, side_effect=ApiError('{"detail": "O MV não respondeu."}', 503)):
            response = self.client.get(f"{URL}dados/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["erro"], "O MV não respondeu.")

    def test_queda_da_api_nao_expoe_endereco_interno(self):
        with patch(API_GET, side_effect=ApiError("tempo limite excedido em http://interno:8000/x")):
            response = self.client.get(f"{URL}dados/")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("interno", response.json()["erro"])

    def test_login_vencido_leva_ao_login_e_volta_para_a_tela(self):
        with patch(API_GET, side_effect=ApiError("{}", 401)), patch(
            "core.contas_pagar_fluxo_caixa.token_api_recusado", return_value=True,
        ):
            response = self.client.get(f"{URL}dados/", headers={"referer": f"http://testserver{URL}?aba=saldos"})
        self.assertEqual(response.status_code, 401)
        self.assertIn("/login/?next=%2Ffinanceiro%2Fcontas-a-pagar%2Ffluxo-de-caixa%2F%3Faba%3Dsaldos", response.json()["login"])
        self.assertNotIn("api_access_token", self.client.session)

    def test_csv_neutraliza_formula_e_usa_virgula(self):
        itens = [_evento(), _evento(id="CP-2", nome="=HYPERLINK(1)", documento=" +55", direcao="entrada", valor=5)]
        with patch(API_GET, return_value={"itens": itens}) as api_get:
            response = self.client.get(f"{URL}lancamentos/exportar/", {"natureza": "Operação", "page": "3"})
        self.assertEqual(api_get.call_args.args[1], {"natureza": "Operação", "exportar": "true"})
        self.assertIn("attachment", response["Content-Disposition"])
        linhas = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(linhas), 3)
        self.assertEqual(linhas[1][6:12], ["20/12/2026", "20/12/2026", "Provisão", "Operação", "Saída", "1234,05"])
        self.assertEqual(linhas[2][2:4], ["'=HYPERLINK(1)", "' +55"])
        self.assertEqual(linhas[2][11], "0,05")

    def test_origem_dos_recorrentes_no_filtro_e_no_csv(self):
        item = _evento(origem_recorrencia="recorrente_acordo", grupo_recorrencia="FOLHA PJ")
        with patch(API_GET, return_value={"itens": [item]}) as api_get:
            self.client.get(f"{URL}lancamentos/", {"origem": "recorrente", "page": "1"})
            self.assertEqual(api_get.call_args.args[1], {"origem": "recorrente", "page": "1"})
            response = self.client.get(f"{URL}lancamentos/exportar/", {"origem": "recorrente_acordo"})
        linhas = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(linhas[0][18:20], ["Classificação de recorrentes", "Grupo de recorrência"])
        self.assertEqual(linhas[1][18:20], ["Recorrente em acordo", "FOLHA PJ"])
        pagina = self.client.get(URL)
        self.assertContains(pagina, 'id="fx-origem"')
        self.assertContains(pagina, '<option value="sem_vinculo">Em revisão</option>', html=True)

    def test_pagamento_diferente_da_provisao_no_filtro_e_no_csv(self):
        pago = _evento(id="PG-3", fase="realizado", divergencia={
            "tipos": ["valor", "data"], "valor_provisao": 100000, "diferenca": -1050, "dias": -3,
            "vencimento": "2026-12-17", "acrescimo": 0, "desconto": 1050,
        })
        with patch(API_GET, return_value={"itens": [pago, _evento()]}) as api_get:
            response = self.client.get(f"{URL}lancamentos/exportar/", {"tipo": "divergente"})
        self.assertEqual(api_get.call_args.args[1], {"tipo": "divergente", "exportar": "true"})
        linhas = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(linhas[0][-4:], ["Diferente da provisão", "Valor da provisão (R$)", "Diferença da provisão (R$)", "Dias do vencimento"])
        self.assertEqual(linhas[1][-4:], ["Valor e Data", "1000,00", "-10,50", "-3"])
        self.assertEqual(linhas[2][-4:], ["", "", "", ""])
        self.assertContains(self.client.get(URL), '<option value="divergente">Pago diferente da provisão</option>', html=True)

    def test_coluna_a_realizar_virou_provisao(self):
        js = Path(settings.BASE_DIR, "static/js/fluxo-caixa.js").read_text(encoding="utf-8")
        self.assertNotIn("A realizar", js)
        self.assertNotIn("a realizar", js)
        self.assertIn("'Provisão'", js)
        self.assertIn("tipo: 'divergente'", js)

    def test_erro_na_exportacao(self):
        with patch(API_GET, side_effect=ApiError("{}", 503)):
            self.assertEqual(self.client.get(f"{URL}lancamentos/exportar/").status_code, 503)


class FluxoCaixaScriptTests(SimpleTestCase):
    def test_csv_da_composicao_neutraliza_formula(self):
        script = Path(settings.BASE_DIR, "static/js/fluxo-caixa.js").read_text()
        self.assertIn("/^[=+\\-@\\t\\r]/.test(t) ? `'${t}` : t", script)
        self.assertIn("raiz.dataset.urlMensal", script)

    def test_textos_do_mv_nunca_entram_como_html(self):
        script = Path(settings.BASE_DIR, "static/js/fluxo-caixa.js").read_text()
        for proibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(proibido, script)
