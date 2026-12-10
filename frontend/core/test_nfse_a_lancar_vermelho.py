"""Cards "A lançar · falta boleto" da tela NFS-e do setor usam tom vermelho."""

from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

CSS = Path(settings.BASE_DIR) / "static" / "css" / "app.css"


class NfseALancarVermelhoTests(SimpleTestCase):
    def setUp(self):
        self.css = CSS.read_text(encoding="utf-8")

    def regra(self, seletor):
        inicio = self.css.index(seletor + " {")
        return self.css[inicio:self.css.index("}", inicio)]

    def test_card_pendente_em_vermelho(self):
        self.assertIn("#c8372d", self.regra(".ns-card--pendente .follow-up-glosa-card-header"))
        self.assertIn("#fdf0ee", self.regra(".ns-card--pendente .follow-up-glosa-card-header-row"))
        self.assertIn("#b02a21", self.regra(".ns-card--pendente .ns-situacao"))
        self.assertIn("#c8372d", self.regra(".ns-falta-boleto::before"))

    def test_sem_tom_ambar_no_card_pendente(self):
        for seletor in (
            ".ns-card--pendente",
            ".ns-card--pendente .follow-up-glosa-card-header",
            ".ns-card--pendente .follow-up-glosa-card-header-row",
            ".ns-card--pendente .ns-situacao",
        ):
            for ambar in ("#d98c2b", "#fff8ec", "#efcf9b", "#a8650f"):
                self.assertNotIn(ambar, self.regra(seletor))
