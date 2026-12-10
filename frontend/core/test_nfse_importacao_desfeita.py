"""NFS-e do setor: aviso de importação desfeita pelo financeiro, com o motivo."""

from unittest.mock import patch

from django.test import TestCase

from core.tests_contas_pagar_nfse import NOTA

MOTIVO = 'Boleto anexado errado; o fornecedor vai reenviar'
DESFEITA = {
    'desfeita_em': '2026-12-10T15:07:00+00:00', 'desfeita_por': 'Financeiro Teste',
    'cd_usuario_mv': 'RH000001', 'motivo': MOTIVO,
}
NOTIFICACAO = {
    'chave': '11111111000111-123', 'numero_nfse': '123', 'prestador': 'Software SA',
    'nm_setor': 'TI', 'pronta': True, **DESFEITA,
}


class NfseImportacaoDesfeitaTests(TestCase):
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

    def _payload(self, itens=(), notificacoes=()):
        return {'desde': '2026-10-01', 'situacao': 'pendente', 'oficinas': [],
                'itens': list(itens), 'notificacoes': list(notificacoes)}

    @patch('core.views.api_get')
    def test_aviso_no_topo_mesmo_com_a_nota_fora_do_filtro(self, api_get):
        # Filtro "A lançar": a nota (pronta) não está na lista, mas o aviso aparece.
        api_get.return_value = self._payload(notificacoes=[NOTIFICACAO])

        response = self.client.get('/financeiro/contas-a-pagar/nfse-do-setor/')

        self.assertContains(response, 'O financeiro desfez a importação de 1 nota no MV')
        self.assertContains(response, MOTIVO)
        self.assertContains(response, 'Financeiro Teste')
        self.assertContains(response, '10/12/2026 12:07')  # horário de Fortaleza
        self.assertContains(response, '?situacao=pronta&amp;nota=11111111000111-123#nota-11111111000111-123')

    @patch('core.views.api_get')
    def test_card_da_nota_mostra_o_motivo(self, api_get):
        item = {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI', 'importacao_desfeita': dict(DESFEITA)}
        api_get.return_value = self._payload(itens=[item], notificacoes=[NOTIFICACAO])

        response = self.client.get('/financeiro/contas-a-pagar/nfse-do-setor/')

        self.assertContains(response, 'Importação desfeita pelo financeiro')
        self.assertContains(response, f'Motivo: {MOTIVO}')

    @patch('core.views.api_get')
    def test_sem_importacao_desfeita_nao_mostra_aviso(self, api_get):
        api_get.return_value = self._payload(itens=[{**NOTA, 'cd_setor': 12, 'nm_setor': 'TI'}])

        response = self.client.get('/financeiro/contas-a-pagar/nfse-do-setor/')

        self.assertNotContains(response, 'desfez a importação')
        self.assertNotContains(response, 'Importação desfeita pelo financeiro')
