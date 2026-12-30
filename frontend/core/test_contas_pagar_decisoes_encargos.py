"""Decisões de pagamento · encargos lançados no MV (dados fictícios)."""

from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from core.test_contas_pagar_decisoes import API_GET, HOJE, URL, _decisao, _item, _no_dia, payload


def com_encargos():
    dados = payload()
    decisao = {
        **_decisao(7, HOJE, "100.00", "aguardando"),
        "valor_atual": "120.00",
        "acrescimo_apos_decisao": "20.00",
    }
    dados["itens"][0] = _item(
        1, 10, "LAVANDERIA ALFA", 5, "normal", "2026-12-20", "120.00", decisao,
        no_dia=_no_dia(valor="120.00", decidido="120.00"),
        encargos={
            "valor_lancado": "100.00", "valor_atual": "120.00", "valor": "20.00",
            "alteracoes": [{
                "em": "2026-12-23T14:28:19", "login_mv": "RH0001", "usuario_nome": "OPERADOR FICTICIO",
                "de": "100.00", "para": "120.00",
            }],
        },
    )
    return dados


class EncargosTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Direção", "perfil": "usuario",
                               "telas_permitidas": ["contas_pagar_operacao"]}
        session.save()

    def _get(self, params=None, dados=None):
        with patch(API_GET, return_value=dados or com_encargos()):
            return self.client.get(URL, {"data": HOJE, **(params or {})})

    def test_titulo_mostra_os_encargos_com_quem_e_quando(self):
        response = self._get({"faixa": "decidido"})
        self.assertContains(response, '+ encargos <span class="dp-rs">R$ </span>20,00</small>', html=False)
        conteudo = response.content.decode()
        self.assertIn("Valor lançado: R$ 100,00.", conteudo)
        self.assertIn("RH0001 OPERADOR FICTICIO: R$ 100,00 → R$ 120,00", conteudo)
        # A decisão cobre os encargos lançados depois dela.
        self.assertIn("R$ 100,00 + R$ 20,00 de encargos lançados no MV depois", conteudo)
        self.assertContains(response, '<small>DECIDIDO</small><strong>R$ 120,00</strong>', html=False)

    def test_sem_encargos_nao_mostra_a_marca(self):
        response = self._get(dados=payload())
        self.assertNotContains(response, "dp-encargos")
        self.assertNotContains(response, "de encargos lançados no MV depois")

    def test_aviso_quando_o_log_do_mv_falha(self):
        dados = payload()
        dados["encargos_indisponiveis"] = True
        response = self._get(dados=dados)
        self.assertContains(response, "O log do MV não respondeu: os encargos")

    def test_excel_traz_os_encargos_e_o_valor_coberto(self):
        with patch(API_GET, return_value=com_encargos()):
            response = self.client.get(URL, {"data": HOJE, "exportar": "xlsx", "faixa": "decidido"})
        wb = load_workbook(BytesIO(response.content))
        titulos = wb["Títulos"]
        cabecalho = [c.value for c in titulos[1]]
        (linha,) = list(titulos.iter_rows(min_row=2, values_only=True))
        dados = dict(zip(cabecalho, linha))
        self.assertEqual(dados["Encargos no MV"], 20.0)
        self.assertEqual(dados["Valor decidido"], 120.0)
        self.assertEqual(dados["Encargos após a decisão"], 20.0)
        resumo = {l[0]: l[1] for l in wb["Filtros"].iter_rows(values_only=True) if l and l[0]}
        self.assertEqual(resumo["Decidido no dia"], 120.0)
