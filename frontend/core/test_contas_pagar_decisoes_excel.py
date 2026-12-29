"""Decisões de pagamento · exportação para Excel com os filtros aplicados (dados fictícios)."""

from datetime import datetime
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from openpyxl import load_workbook

from core.test_contas_pagar_decisoes import API_GET, HOJE, URL, _decisao, _item, payload


class DecisoesExcelTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Financeiro", "perfil": "usuario",
                               "telas_permitidas": ["contas_pagar_operacao"]}
        session.save()

    def _exportar(self, params, dados=None):
        with patch(API_GET, return_value=dados or payload()):
            response = self.client.get(URL, {"data": HOJE, "exportar": "xlsx", **params})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        self.assertIn(f'filename="decisoes_pagamento_{HOJE}_', response["Content-Disposition"])
        wb = load_workbook(BytesIO(response.content))
        return wb["Títulos"], wb["Filtros"]

    def test_botao_leva_os_filtros_da_tela(self):
        with patch(API_GET, return_value=payload()):
            response = self.client.get(URL, {"data": HOJE, "tipo": "acordo", "centro_custo": "7"})
        self.assertContains(
            response,
            'href="?data=2026-12-23&amp;tipo=acordo&amp;situacao=aberto&amp;centro_custo=7&amp;exportar=xlsx"',
        )
        self.assertContains(response, ">Exportar Excel</a>")

    def test_planilha_so_com_os_titulos_filtrados(self):
        titulos, filtros = self._exportar({"tipo": "acordo"})
        linhas = list(titulos.iter_rows(min_row=2, values_only=True))
        self.assertEqual([(l[0], l[3], l[11]) for l in linhas],
                         [("CLINICA BETA", "1005/1", "Acordo"), ("CLINICA BETA", "1002/1", "Acordo")])
        cabecalho = [c.value for c in titulos[1]]
        saldo = cabecalho.index("Saldo")
        self.assertEqual([l[saldo] for l in linhas], [30.0, 50.0])
        self.assertEqual(linhas[1][cabecalho.index("Vencimento")], datetime(2026, 12, 23))
        self.assertEqual(titulos.auto_filter.ref, titulos.dimensions)
        resumo = {l[0]: l[1] for l in filtros.iter_rows(values_only=True) if l and l[0]}
        self.assertEqual(resumo["Pauta de"], "23/12/2026")
        self.assertEqual(resumo["Tipo"], "Acordo")
        self.assertEqual(resumo["Situação"], "Em aberto")
        self.assertEqual(resumo["Centro de custo"], "Todos")
        self.assertEqual((resumo["Títulos"], resumo["Saldo em aberto"]), (2, 80.0))

    def test_decisao_e_centros_de_custo_na_linha(self):
        titulos, filtros = self._exportar({"centro_custo": "3"})
        cabecalho = [c.value for c in titulos[1]]
        (linha,) = list(titulos.iter_rows(min_row=2, values_only=True))
        dados = dict(zip(cabecalho, linha))
        self.assertEqual(dados["Fornecedor"], "LAVANDERIA ALFA")
        self.assertEqual(dados["Centro de custo"], "3 · CENTRO CIRURGICO; 7 · UTI ADULTO")
        self.assertEqual(dados["Conta contábil"], "4101 · SERVICOS DE LAVANDERIA")
        self.assertEqual(dados["Processo"], "12 · Fornecedores")
        self.assertEqual((dados["Valor decidido"], dados["Decidido por"]), (100.0, "Diretora Financeira"))
        self.assertEqual(dados["Decidido em"], datetime(2026, 12, 23, 9, 10))
        self.assertEqual(dados["Em atraso"], "Sim")
        resumo = {l[0]: l[1] for l in filtros.iter_rows(values_only=True) if l and l[0]}
        self.assertEqual(resumo["Centro de custo"], "3 · CENTRO CIRURGICO")
        self.assertEqual(resumo["Decidido no dia"], 100.0)

    def test_exporta_todas_as_paginas(self):
        dados = payload()
        dados["itens"] = [
            _item(100 + n, 500 + n, f"FORNECEDOR {n:02d}", 1, "recorrente", HOJE, "10.00",
                  _decisao(n, HOJE, "10.00", "aguardando") if n == 0 else None)
            for n in range(45)
        ]
        titulos, filtros = self._exportar({}, dados)
        self.assertEqual(titulos.max_row - 1, 45)
        resumo = {l[0]: l[1] for l in filtros.iter_rows(values_only=True) if l and l[0]}
        self.assertEqual((resumo["Fornecedores"], resumo["Títulos"]), (45, 45))
