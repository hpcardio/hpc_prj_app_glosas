"""NFS-e do setor: nota devolvida pelo financeiro (importação desfeita)."""

from unittest.mock import patch

from django.test import TestCase

from core.tests_contas_pagar_nfse import NOTA

MOTIVO = 'Boleto anexado errado; o fornecedor vai reenviar'
DESFEITA = {
    'desfeita_em': '2026-12-10T15:07:00+00:00', 'desfeita_por': 'Financeiro Teste',
    'cd_usuario_mv': 'RH000001', 'motivo': MOTIVO,
}
BOLETOS = {'quantidade': 1, 'ids': [1], 'com_divergencia': False, 'enviado_por': [7]}


class NfseDevolvidaTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {
            'id': 7, 'nome': 'Setor TI', 'perfil': 'usuario',
            'telas_permitidas': ['contas_pagar_nfse_setor'],
        }
        session.save()
        vinculo = patch('core.views._mv_vinculo', return_value=None)
        vinculo.start()
        self.addCleanup(vinculo.stop)

    def _abrir(self, api_get, *itens):
        api_get.return_value = {'desde': '2026-10-01', 'situacao': 'pendente', 'oficinas': [], 'itens': list(itens)}
        return self.client.get('/financeiro/contas-a-pagar/nfse-do-setor/')

    @patch('core.views.api_get')
    def test_devolvida_tem_card_proprio_e_motivo(self, api_get):
        item = {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI', 'boletos': BOLETOS, 'pronta': False,
                'devolvida': True, 'importacao_desfeita': dict(DESFEITA)}
        response = self._abrir(api_get, item)

        self.assertContains(response, 'ns-card--devolvida')
        self.assertContains(response, 'Devolvida pelo financeiro</span>')
        self.assertContains(response, f'Motivo: {MOTIVO}')
        self.assertContains(response, 'Financeiro Teste · 10/12/2026 12:07')  # horário de Fortaleza
        self.assertContains(response, '<span>Devolvidas</span><strong>1</strong>', html=False)
        self.assertNotContains(response, 'ns-falta-boleto">A lançar')
        # Sem o aviso no topo da tela.
        self.assertNotContains(response, 'desfez a importação de')

    @patch('core.views.api_get')
    def test_reenviada_mostra_o_historico_sem_sinalizar_devolvida(self, api_get):
        item = {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI', 'boletos': BOLETOS, 'pronta': True,
                'devolvida': False, 'importacao_desfeita': dict(DESFEITA)}
        response = self._abrir(api_get, item)

        self.assertContains(response, 'ns-card--pronta')
        self.assertContains(response, 'Importação desfeita pelo financeiro')
        self.assertNotContains(response, 'ns-card--devolvida')
        self.assertNotContains(response, '<span>Devolvidas</span>')

    @patch('core.views.api_get')
    def test_nota_comum_sem_sinalizacao(self, api_get):
        response = self._abrir(api_get, {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI'})

        self.assertContains(response, 'ns-card--pendente')
        self.assertNotContains(response, 'Devolvida')
        self.assertNotContains(response, 'Importação desfeita')
