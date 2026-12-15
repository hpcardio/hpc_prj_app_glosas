from unittest.mock import patch

from django.test import TestCase

from core.test_nfse_menu_sem_setor import LISTA, NOTA
from core.views import _cp_nfse_numero

BASE = {**NOTA, 'situacao': 'pendente', 'cd_oficina': 2, 'ds_oficina': 'SETOR FICTICIO', 'motivo': None}
NOTA_4457 = {**BASE, 'chave': '11222333000181-0004457', 'numero_nfse': '0004457', 'prestador': 'FORNECEDOR A FICTICIO'}
NOTA_4449 = {**BASE, 'chave': '11222333000181-4449', 'numero_nfse': '4449', 'prestador': 'FORNECEDOR B FICTICIO'}
PAYLOAD = {'oficinas': [], 'itens': [NOTA_4457, NOTA_4449]}


class NfseFiltroNumeroTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {'id': 3, 'nome': 'Financeiro', 'perfil': 'usuario',
                               'telas_permitidas': ['contas_pagar_nfse_setor']}
        session.save()
        vinculo = patch('core.views._mv_vinculo', return_value=None)
        vinculo.start()
        self.addCleanup(vinculo.stop)

    def test_numero_ignora_zeros_e_pontuacao(self):
        self.assertEqual(_cp_nfse_numero('0004457'), '4457')
        self.assertEqual(_cp_nfse_numero(' 4.457 '), '4457')
        self.assertEqual(_cp_nfse_numero('000'), '0')
        self.assertEqual(_cp_nfse_numero(None), '')

    @patch('core.views.api_get', return_value=PAYLOAD)
    def test_filtra_pelo_numero_da_nfse(self, api_get):
        response = self.client.get(LISTA, {'numero': '4457'})

        self.assertContains(response, 'FORNECEDOR A FICTICIO')
        self.assertNotContains(response, 'FORNECEDOR B FICTICIO')
        self.assertContains(response, 'id="ns-numero"', html=False)
        self.assertContains(response, 'name="numero" value="4457"', html=False)
        # O número é filtro só da tela: não vai para a API.
        self.assertNotIn('numero', api_get.call_args.args[1])

    @patch('core.views.api_get', return_value=PAYLOAD)
    def test_sem_numero_mostra_todas(self, _):
        response = self.client.get(LISTA)

        self.assertContains(response, 'FORNECEDOR A FICTICIO')
        self.assertContains(response, 'FORNECEDOR B FICTICIO')

    @patch('core.views.api_get', return_value=PAYLOAD)
    def test_numero_fora_da_situacao_sugere_todas(self, _):
        response = self.client.get(LISTA, {'numero': '999'})

        self.assertNotContains(response, 'FICTICIO</', html=False)
        self.assertContains(response, 'Nenhuma NFS-e nº 999 nesta situação')

    @patch('core.views.api_post', return_value={})
    def test_acao_no_card_mantem_o_filtro_de_numero(self, _):
        response = self.client.post(LISTA, {'acao': 'x', 'situacao': 'pendente', 'numero': '4457'})

        self.assertIn('numero=4457', response['Location'])


class NfseOrdemFiltrosTests(NfseFiltroNumeroTests):
    @patch('core.views.api_get', return_value=PAYLOAD)
    def test_ordem_dos_filtros(self, _):
        html = self.client.get(LISTA).content.decode()
        ids = ['ns-situacao', 'ns-desde', 'ns-numero', 'ns-fornecedor', 'ns-setor']
        posicoes = [html.index(f'id="{i}"') for i in ids]
        self.assertEqual(posicoes, sorted(posicoes))
