"""Desfazer recurso/acato mantém o cabeçalho "Processo original" do modal."""
from pathlib import Path

from django.test import SimpleTestCase

BASE = Path(__file__).resolve().parent.parent / "templates" / "base.html"


class DesfazerCabecalhoTests(SimpleTestCase):
    def test_desfazer_limpa_so_a_tratativa(self):
        layout = BASE.read_text()
        inicio = layout.index("window.clearGlosaFormFields = function (form) {")
        corpo = layout[inicio:layout.index("};", inicio)]
        for campo in ("processo_recurso", "numero_lote", "dt_recurso", "qtd_glosada",
                      "valor_glosado", "descricao_glosa"):
            self.assertIn(f"'{campo}'", corpo)
        # Origem da glosa: vinha vazia ao tratar de novo o mesmo item.
        for campo in ("processo_controle_fatura_gab", "data_glosa", "dt_pagamento", "motivo_glosa"):
            self.assertNotIn(f"'{campo}'", corpo)
