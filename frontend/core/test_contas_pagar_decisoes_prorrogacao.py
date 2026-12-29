"""Decisões de pagamento · alterar vencimento no MV pela tela (dados fictícios)."""

from datetime import date
from unittest.mock import patch

from django.test import TestCase

from core.test_contas_pagar_decisoes import API, API_GET, API_POST, HOJE, URL, _item, payload

VINCULO = "core.contas_pagar_decisoes._mv_vinculo"


class ProrrogacaoNaTelaTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Financeiro", "perfil": "usuario",
                               "telas_permitidas": ["contas_pagar_operacao"]}
        session.save()

    def _get(self, dados, vinculo=None):
        with patch(API_GET, return_value=dados), patch(VINCULO, return_value=vinculo) as mv, \
                patch("core.contas_pagar_decisoes.datetime") as relogio:
            relogio.now.return_value.date.return_value = date(2026, 12, 23)
            response = self.client.get(URL, {"data": HOJE})
        return response, mv

    def test_desligado_nao_consulta_o_login_mv(self):
        response, mv = self._get(payload())
        mv.assert_not_called()
        self.assertNotContains(response, "data-mv-login")

    def test_ligado_mostra_login_mv_limites_e_aviso_de_acordo(self):
        dados = payload()
        dados["pode_alterar_vencimento"] = True
        dados["itens"].append(_item(9, 40, "FORNECEDOR ACORDO", None, "normal", HOJE, "10.00", classificacao="ACORDO"))
        response, mv = self._get(dados, {"cd_usuario_mv": "OPERADOR1", "origem": "cas", "pode_gravar_no_mv": True})
        mv.assert_called_once_with()
        self.assertContains(response, "<strong>OPERADOR1</strong>", html=False)
        # Modal único na página; sem limite para frente (como no MV).
        self.assertContains(response, 'x-data="dpProrrogar()"', count=1)
        self.assertContains(response, 'min="2026-11-22"')
        self.assertNotContains(response, 'max="2027-12-24"')
        # Botão por título com saldo, com os dados do título para o modal.
        self.assertContains(response, 'class="dp-prorrogar-btn"')
        self.assertContains(
            response,
            'data-url="/financeiro/contas-a-pagar/decisoes/vencimentos/9/" data-titulo="1009/1" '
            'data-fornecedor="FORNECEDOR ACORDO" data-vencimento="2026-12-23" data-saldo="10,00" data-acordo="1"',
        )
        self.assertContains(response, 'data-vencimento="2026-12-20" data-saldo="100,00" data-acordo=""')
        self.assertContains(response, "passa a contar como Acordo", count=1)
        # O botão fica numa coluna própria ("Ação"), no fim da linha do título.
        self.assertContains(response, '<th class="dp-col-acao">Ação</th>')
        self.assertContains(response, '<td class="dp-col-acao"><button type="button" class="dp-prorrogar-btn"')
        self.assertContains(response, '<td colspan="10">')
        # Legenda atualizada: cards seguem os filtros de conteúdo.
        self.assertContains(response, "também recalculam os cards do dia")
        self.assertNotContains(response, "Os filtros afetam somente a lista")

    def test_post_envia_o_vencimento_que_o_usuario_viu(self):
        with patch(API_POST, return_value={"detail": "Vencimento alterado no MV", "vencimento_novo": "2027-01-04"}) as api_post:
            response = self.client.post(URL + "vencimentos/9/", {
                "vencimento_atual": "2027-01-02", "vencimento_novo": "2027-01-04", "codigo_motivo": "3",
                "justificativa": "Fornecedor pediu nova data",
            })
        api_post.assert_called_once_with(API + "/vencimentos/9", {
            "vencimento_atual": "2027-01-02", "vencimento_novo": "2027-01-04", "codigo_motivo": 3,
            "justificativa": "Fornecedor pediu nova data",
        })
        self.assertEqual(response.json()["vencimento_novo"], "2027-01-04")
