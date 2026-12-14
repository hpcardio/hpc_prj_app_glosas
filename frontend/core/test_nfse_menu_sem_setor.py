from unittest.mock import patch

from django.test import TestCase

LISTA = '/financeiro/contas-a-pagar/nfse-do-setor/'
SEM_SETOR = '/financeiro/contas-a-pagar/nfse-sem-setor/'
NOTA = {'chave': '11222333000181-900', 'prestador_cnpj': '11222333000181', 'prestador': 'FORNECEDOR FICTICIO LTDA',
        'numero_nfse': '900', 'data_emissao': '2026-12-01', 'valor_servicos': '100.00', 'valor_liquido': '100.00',
        'situacao': 'a_classificar', 'status_nfse': None, 'boletos': None, 'pronta': False,
        'ds_oficina': None, 'cd_oficina': None, 'empresa': 'HOSPITAL', 'tomador': 'HOSPITAL', 'mv': None,
        'motivo': 'O fornecedor ainda não tem setor definido.'}


class NfseSemSetorMenuTests(TestCase):
    def entrar(self, telas):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {'id': 3, 'nome': 'Financeiro', 'perfil': 'usuario', 'telas_permitidas': telas}
        session.save()
        vinculo = patch('core.views._mv_vinculo', return_value=None)
        vinculo.start()
        self.addCleanup(vinculo.stop)

    @patch('core.views.api_get', return_value={'oficinas': [], 'itens': [NOTA]})
    def test_menu_sem_setor_lista_so_as_notas_sem_setor(self, api_get):
        self.entrar(['contas_pagar_nfse_regras'])
        response = self.client.get(SEM_SETOR)

        self.assertEqual(api_get.call_args.args[1]['situacao'], 'a_classificar')
        self.assertContains(response, '3. Sem setor')
        self.assertContains(response, 'NFS-e de fornecedores sem setor')
        self.assertContains(response, 'FORNECEDOR FICTICIO LTDA')
        self.assertContains(response, 'Classificar')
        # Situação e setor não fazem sentido aqui.
        self.assertNotContains(response, 'id="ns-situacao"', html=False)
        self.assertNotContains(response, 'id="ns-setor"', html=False)

    @patch('core.views.api_get', return_value={'oficinas': [], 'itens': []})
    def test_dropdown_da_nfse_do_setor_nao_tem_sem_setor(self, _):
        self.entrar(['contas_pagar_nfse_regras'])
        response = self.client.get(LISTA)

        self.assertContains(response, 'Prontas para o financeiro</option>', html=False)
        self.assertNotContains(response, 'Sem setor</option>', html=False)

    def test_link_antigo_do_filtro_vai_para_o_menu(self):
        self.entrar(['contas_pagar_nfse_regras'])
        response = self.client.get(LISTA + '?situacao=a_classificar')
        self.assertRedirects(response, SEM_SETOR, fetch_redirect_response=False)

    @patch('core.views.api_get', return_value={'oficinas': [], 'itens': []})
    def test_setor_nao_ve_nem_acessa_sem_setor(self, _):
        self.entrar(['contas_pagar_nfse_setor'])
        html = self.client.get(LISTA).content.decode()
        self.assertNotIn('3. Sem setor', html)
        self.assertIn('2. Cadastro de NFS-e de outro município', html)

        response = self.client.get(SEM_SETOR)
        self.assertNotEqual(response.status_code, 200)

    @patch('core.views.api_post', return_value={'excluido': True})
    @patch('core.views.api_get', return_value={'oficinas': [], 'itens': []})
    def test_acao_no_card_volta_para_sem_setor(self, _, api_post):
        self.entrar(['contas_pagar_nfse_regras'])
        response = self.client.post(SEM_SETOR, {'acao': 'excluir_nfse_pdf', 'manual_id': '41', 'motivo': 'PDF errado'})
        self.assertEqual(response['Location'], SEM_SETOR)
