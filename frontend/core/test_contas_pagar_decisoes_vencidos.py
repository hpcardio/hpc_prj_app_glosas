"""Decisões de pagamento · vencidos a decidir e cards com filtros (dados fictícios)."""

import re
from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from core.contas_pagar_decisoes import resumo_filtrado
from core.test_contas_pagar_decisoes import API_GET, HOJE, URL, _decisao, _item, _no_dia, payload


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
        # A direção marca o vencido no mesmo formulário da pauta (card Devido).
        self.assertNotContains(response, 'name="parcelas" value="90"')
        devido = self._get({"faixa": "devido"})
        self.assertContains(devido, 'name="parcelas" value="90" data-saldo="200.00" data-vencido="1"')
        self.assertContains(response, 'aria-controls="dp-vencido-1"')
        # O vencido não entra no Devido do dia (vem da API) nem nos totais da lista.
        self.assertContains(response, "<small>Devido</small><strong>R$ 50,00</strong>", html=False)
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
        self.assertContains(response, "<small>Decidido</small><strong>R$ 100,00</strong>", html=False)

    def test_cards_seguem_os_filtros_de_conteudo(self):
        # Só acordo: devido 50 (o do dia), realizado 30 (pago sem decisão), nada decidido.
        response = self._get({"tipo": "acordo"})
        self.assertContains(response, "dp-cards-filtrados")
        self.assertContains(response, "<small>Devido</small><strong>R$ 50,00</strong>", html=False)
        self.assertContains(response, "<small>Decidido</small><strong>R$ 0,00</strong>", html=False)
        self.assertContains(response, "<small>Realizado (MV)</small><strong>R$ 30,00</strong>", html=False)
        # Calendário da semana continua com o total.
        self.assertContains(response, "R$ 230,00")
        # Busca pela lavanderia: só a decisão dela.
        response = self._get({"q": "lavanderia"})
        self.assertContains(response, "<small>Devido</small><strong>R$ 0,00</strong>", html=False)
        self.assertContains(response, "<small>Decidido</small><strong>R$ 100,00</strong>", html=False)

    def test_situacao_e_vencimento_nao_mudam_os_cards(self):
        response = self._get({"situacao": "pago", "vencimento": "do_dia"})
        self.assertNotContains(response, "dp-cards-filtrados")
        self.assertContains(response, "<small>Decidido</small><strong>R$ 100,00</strong>", html=False)

    def test_resumo_filtrado_soma_o_que_cada_titulo_traz_no_dia(self):
        itens = [
            # Decidido hoje: 40 já baixados, 60 aguardando.
            _item(1, 10, "A", 5, "normal", HOJE, "60.00",
                  {**_decisao(7, HOJE, "100.00", "parcial"), "pago": "40.00"}, pago_no_dia="40.00",
                  no_dia=_no_dia(valor="100.00", decidido="60.00", realizado="40.00", pago_decidido="40.00")),
            # Pago hoje sem decisão.
            _item(2, 10, "A", 5, "normal", HOJE, "0.00", pago_no_dia="25.00", no_dia=_no_dia(valor="25.00", realizado="25.00", realizado_no_vencimento="25.00")),
            # Vence hoje sem decisão.
            _item(4, 10, "A", 5, "normal", HOJE, "15.00", no_dia=_no_dia(valor="15.00", devido="15.00")),
            # Vence hoje, mas foi decidido para 30/12: soma lá.
            _item(3, 20, "B", None, "normal", HOJE, "70.00", _decisao(8, "2026-12-30", "70.00", "aguardando"),
                  no_dia=_no_dia()),
            # Venceu em 17/12 e foi pago hoje: só no realizado.
            _item(5, 30, "C", None, "normal", "2026-12-17", "0.00", pago_no_dia="10.00",
                  no_dia=_no_dia(realizado="10.00")),
        ]
        self.assertEqual(resumo_filtrado(itens, HOJE), {
            "valor": "140.00", "devido": "15.00", "decidido": "60.00", "decidido_pago": "40.00",
            "realizado": "75.00", "pago_sem_decisao": "35.00", "decidido_pendente": "60.00", "decisoes": 1,
            "realizado_no_vencimento": "25.00", "realizado_outros_vencimentos": "50.00",
        })


class CardsFiltramAPautaTests(TestCase):
    def setUp(self):
        VencidosADecidirTests.setUp(self)

    def _get(self, params, dados=None):
        return VencidosADecidirTests._get(self, params, dados or com_vencidos())

    def _parcelas(self, response):
        return [int(v) for v in re.findall(r'name="parcelas" value="(\d+)"', response.content.decode())]

    def _titulos(self, response):
        return [int(v) for v in re.findall(r'id="dp-hist-(\d+)"', response.content.decode())]

    def test_cada_card_mostra_so_os_titulos_da_faixa(self):
        casos = {
            # Devido + decidido + pago dos títulos do dia: o 5 venceu antes
            # (só realizado) e o 3 foi decidido para outro dia.
            "valor": [1, 2],
            "devido": [2],
            "decidido": [1],
            "realizado": [5],
            "sem_decisao": [5],
        }
        for faixa, parcelas in casos.items():
            with self.subTest(faixa=faixa):
                response = self._get({"faixa": faixa})
                titulos = [t for t in self._titulos(response) if t < 90]
                self.assertEqual(titulos, parcelas)
                self.assertContains(response, f'<span>Títulos</span><strong>{len(parcelas)}</strong>', html=False)
                # Só o Devido marca para pagar; os outros cards só consultam
                # (no Decidido, só desfazer).
                editaveis = [p for p in self._parcelas(response) if p < 90]
                self.assertEqual(editaveis, parcelas if faixa == "devido" else [])
                # Vencidos a decidir não somam no dia: a seção só aparece no
                # Devido, para a direção decidir.
                if faixa == "devido":
                    self.assertContains(response, 'id="dp-vencidos"')
                else:
                    self.assertNotContains(response, 'id="dp-vencidos"')
                # Os valores dos cards continuam os do dia.
                self.assertContains(response, "<small>Devido</small><strong>R$ 50,00</strong>", html=False)
                self.assertContains(response, "Filtrada pelo card")
                self.assertContains(response, "<span>Devido + decidido + pago dos títulos do dia</span>", html=False)

    def test_card_ativo_desliga_o_filtro_e_mantem_os_outros(self):
        response = self._get({"faixa": "devido", "tipo": "acordo"})
        conteudo = response.content.decode()
        self.assertIn('class="dp-card is-active" href="?data=2026-12-23&amp;tipo=acordo&amp;situacao=aberto"', conteudo)
        self.assertIn('href="?data=2026-12-23&amp;tipo=acordo&amp;situacao=aberto&amp;faixa=realizado"', conteudo)
        self.assertIn('<input type="hidden" name="faixa" value="devido">', conteudo)
        self.assertIn("faixa=devido&amp;exportar=xlsx", conteudo)
        sem_card = self._get({})
        self.assertIsNone(re.search(r'class="dp-card[^"]*is-active', sem_card.content.decode()))
        self.assertNotContains(sem_card, 'name="faixa"')
        self.assertContains(sem_card, 'href="?data=2026-12-23&amp;situacao=aberto&amp;faixa=devido"')

    def test_card_realizado_mostra_quitado_mesmo_com_situacao_em_aberto(self):
        dados = com_vencidos()
        quitado = dados["itens"][1]
        quitado.update(saldo="0.00", quitado=True)
        self.assertEqual(quitado["codigo_parcela"], 5)
        # Sem o card, "Em aberto" esconde o quitado.
        self.assertNotIn(5, self._parcelas(self._get({}, dados)))
        response = self._get({"faixa": "realizado"}, dados)
        self.assertContains(response, "<span>Títulos</span><strong>1</strong>", html=False)
        self.assertContains(response, "CLINICA BETA")
        self.assertNotContains(response, "LAVANDERIA ALFA")

    def test_excel_leva_o_card(self):
        with patch(API_GET, return_value=com_vencidos()):
            response = self.client.get(URL, {"data": HOJE, "faixa": "decidido", "exportar": "xlsx"})
        wb = load_workbook(BytesIO(response.content))
        linhas = list(wb["Títulos"].iter_rows(min_row=2, values_only=True))
        self.assertEqual([l[3] for l in linhas], ["1001/1"])
        resumo = {l[0]: l[1] for l in wb["Filtros"].iter_rows(values_only=True) if l and l[0]}
        self.assertEqual(resumo["Card"], "Decidido")
        self.assertNotIn("Vencidos a decidir", wb.sheetnames)
