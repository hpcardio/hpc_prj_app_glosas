"""Follow-Up: recurso/acato em lote não recarrega a tela."""
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


class FollowUpLoteTests(SimpleTestCase):
    def test_lote_enviado_pelo_alpine_sem_recarregar(self):
        tela = (TEMPLATES / "follow_up_glosas.html").read_text()
        # onsubmit puro não enxerga prepareBatchPayload (método do Alpine): o
        # JS falhava e o navegador fazia POST normal, recarregando a tela.
        self.assertNotIn('onsubmit="prepareBatchPayload()', tela)
        self.assertIn(
            '@submit.prevent="prepareBatchPayload(); window.handleGlosaSubmit($el, $event);" '
            '@glosa-operacao-ok="concludeBatch()"',
            tela,
        )
        self.assertIn("data-lote-tratamento", tela)
        self.assertIn("this.batchFormIds = forms.map((form) => form.id);", tela)
        self.assertIn("concludeBatch() {\n        this.selectedForms = [];", tela)

    def test_retorno_do_lote_atualiza_as_linhas_do_follow_up(self):
        layout = (TEMPLATES / "base.html").read_text()
        self.assertIn("form.closest('.atd-block, [data-lote-tratamento]')", layout)
        self.assertIn("formIds[index] || batchItems[index]?.formId", layout)
