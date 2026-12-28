"""Decisões de pagamento · vencidos a decidir e cards com filtros (dados fictícios)."""

from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from core.contas_pagar_decisoes import resumo_filtrado
from core.test_contas_pagar_decisoes import API_GET, HOJE, URL, _decisao, _item, payload


def com_vencidos(quantidade=1):
    dados = payload()
    dados["vencidos_a_decidir"] = [
        _item(90 + n, 900 + n, f"FORNECEDOR VENCIDO {n:02d}", None, "normal", "2026-12-10", "200.00",
              vencido_a_decidir=True)
        for n in range(quantidade)
    ]
    dados["resumo"]["vencidos_a_decidir"] = f"{200 * quantidade}.00"
    dados["resumo"]["vencidos_a_decidir_titulos"] = quantidade
    return dados


class VencidosADecidirTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Direção", "perfil": "usuario",
                               "telas_permitidas": ["contas_pagar_operacao"]}
        session.save()

    def _get(self, params=None, dados=None):
        with patch(API_GET, return_value=dados or com_vencidos()), \
                patch("core.contas_pagar_decisoes.datetime") as relogio:
            relogio.now.return_value.date.return_value = date(2026, 12, 23)
            return self.client.get(URL, {"data": HOJE, **(params or {})})

    def test_secao_recolhida_com_total_proprio_e_selecao(self):
        response = self._get()
        self.assertContains(response, 'id="dp-vencidos"')
        self.assertContains(response, "x-data=\"{ aberto: false }\"")
        self.assertContains(response, "1 título · 1 fornecedor")
        self.assertContains(response, '<strong class="dp-vencidos-total">R$ 200,00</strong>', html=False)
        self.assertContains(response, "FORNECEDOR VENCIDO 00")
        # A direção marca o vencido no mesmo formulário da pauta.
        self.assertContains(response, 'name="parcelas" value="90"')
        self.assertContains(response, 'aria-controls="dp-vencido-1"')
        # O vencido não entra no Devido do dia (vem da API) nem nos totais da lista.
        self.assertContains(response, "<small>Devido no dia</small><strong>R$ 50,00</strong>", html=False)
        self.assertContains(response, "<span>Títulos</span><strong>4</strong>", html=False)

    def test_sem_vencidos_nao_mostra_a_secao(self):
        response = self._get(dados=payload())
        self.assertNotContains(response, 'id="dp-vencidos"')

    def test_filtros_valem_para_os_vencidos(self):
        response = self._get({"tipo": "acordo"})
        self.assertNotContains(response, 'id="dp-vencidos"')
        response = self._get({"vencimento": "do_dia"})
        self.assertNotContains(response, 'id="dp-vencidos"')
        response = self._get({"q": "vencido"})
        self.assertContains(response, 'id="dp-vencidos"')

    def test_vencidos_paginados_sem_perder_a_pagina_da_pauta(self):
        response = self._get({"vpage": "2"}, com_vencidos(25))
        self.assertContains(response, "x-data=\"{ aberto: true }\"")
        self.assertContains(response, "Página 2 de 2")
        self.assertContains(response, "FORNECEDOR VENCIDO 24")
        self.assertNotContains(response, "FORNECEDOR VENCIDO 00")
        self.assertContains(response, "&amp;page=1&amp;vpage=1#dp-vencidos")

    def test_excel_tem_aba_de_vencidos(self):
        with patch(API_GET, return_value=com_vencidos(2)):
            response = self.client.get(URL, {"data": HOJE, "exportar": "xlsx"})
        wb = load_workbook(BytesIO(response.content))
        self.assertEqual(wb.sheetnames, ["Títulos", "Filtros", "Vencidos a decidir"])
        vencidos = wb["Vencidos a decidir"]
        self.assertEqual(vencidos.max_row, 3)
        self.assertEqual(vencidos["A2"].value, "FORNECEDOR VENCIDO 00")
        filtros = {linha[0]: linha[1] for linha in wb["Filtros"].iter_rows(values_only=True) if linha and linha[0]}
        self.assertEqual(filtros["Vencidos a decidir"], 2)
        self.assertEqual(filtros["Saldo vencido a decidir"], 400)


class CardsComFiltrosTests(TestCase):
    def setUp(self):
        VencidosADecidirTests.setUp(self)

    def _get(self, params):
        return VencidosADecidirTests._get(self, params, payload())

    def test_sem_filtros_os_cards_sao_os_da_api(self):
        response = self._get({})
        self.assertNotContains(response, "dp-cards-filtrados")
        self.assertContains(response, "<small>Decidido pagar</small><strong>R$ 100,00</strong>", html=False)

    def test_cards_seguem_os_filtros_de_conteudo(self):
        # Só acordo: devido 50 (o do dia), realizado 30 (pago sem decisão), nada decidido.
        response = self._get({"tipo": "acordo"})
        self.assertContains(response, "dp-cards-filtrados")
        self.assertContains(response, "<small>Devido no dia</small><strong>R$ 50,00</strong>", html=False)
        self.assertContains(response, "<small>Decidido pagar</small><strong>R$ 0,00</strong>", html=False)
        self.assertContains(response, "<small>Realizado (MV)</small><strong>R$ 30,00</strong>", html=False)
        # Calendário da semana continua com o total.
        self.assertContains(response, "R$ 230,00")
        # Busca pela lavanderia: só a decisão dela.
        response = self._get({"q": "lavanderia"})
        self.assertContains(response, "<small>Devido no dia</small><strong>R$ 0,00</strong>", html=False)
        self.assertContains(response, "<small>Decidido pagar</small><strong>R$ 100,00</strong>", html=False)

    def test_situacao_e_vencimento_nao_mudam_os_cards(self):
        response = self._get({"situacao": "pago", "vencimento": "do_dia"})
        self.assertNotContains(response, "dp-cards-filtrados")
        self.assertContains(response, "<small>Decidido pagar</small><strong>R$ 100,00</strong>", html=False)

    def test_resumo_filtrado_soma_decidido_pago_e_pendente(self):
        itens = [
            _item(1, 10, "A", 5, "normal", HOJE, "100.00",
                  {**_decisao(7, HOJE, "100.00", "parcial"), "pago": "40.00"}, pago_no_dia="40.00"),
            _item(2, 10, "A", 5, "normal", HOJE, "0.00", pago_no_dia="25.00"),
            _item(3, 20, "B", None, "normal", "2026-12-30", "70.00", _decisao(8, "2026-12-30", "70.00", "aguardando")),
        ]
        self.assertEqual(resumo_filtrado(itens, HOJE), {
            "devido": "100.00", "decidido": "100.00", "decidido_pago": "40.00", "realizado": "65.00",
            "pago_sem_decisao": "25.00", "decidido_pendente": "60.00", "decisoes": 1,
        })
