from datetime import date
from unittest.mock import patch

from django.test import TestCase

from core.services import ApiError

URL = '/financeiro/contas-a-pagar/baixas/'
API = '/app_glosas/financeiro/contas-a-pagar/nfse/financeiro/baixas'
PENDENTES = {
    'hoje': '2026-12-09',
    'resumo': {'quantidade': 2, 'valor': 3000.0, 'vencidas': 1, 'valor_vencido': 1500.0, 'bloqueadas': 1},
    'itens': [
        {'cd_itcon_pag': 500001, 'cd_con_pag': 400001, 'nr_parcela': 1, 'dt_vencimento': '2026-12-08', 'dias_para_vencer': -1,
         'vl_duplicata': 1500.0, 'saldo': 1500.0, 'cd_fornecedor': 9001, 'nm_fornecedor': 'CLINICA EXEMPLO LTDA',
         'nr_documento': '123', 'cd_multi_empresa': 2, 'prestador_cnpj': '11222333000181', 'numero_nfse': '123',
         'origem': 'receita_certa', 'bloqueio': None, 'pode_baixar': True},
        {'cd_itcon_pag': 600001, 'cd_con_pag': 700001, 'nr_parcela': 2, 'dt_vencimento': '2027-01-08', 'dias_para_vencer': 30,
         'vl_duplicata': 1500.0, 'saldo': 1500.0, 'cd_fornecedor': 9002, 'nm_fornecedor': 'LABORATORIO EXEMPLO SA',
         'nr_documento': 'DOC-77', 'cd_multi_empresa': 1, 'prestador_cnpj': None, 'numero_nfse': None, 'origem': 'mv',
         'cnpj_fornecedor': '44555666000199', 'ds_con_pag': 'ALUGUEL EXEMPLO', 'cd_tip_doc': 3,
         'bloqueio': 'Em lote de pagamento 31: baixe pelo lote no Soul MV.', 'pode_baixar': False},
    ],
}
REGISTRADAS = {
    'desde': '2026-11-09', 'ate': '2026-12-09',
    'resumo': {'quantidade': 1, 'valor': 1500.0, 'receita_certa': 1, 'soul_mv': 0},
    'itens': [{'cd_pagcon_pag': 97001, 'cd_itcon_pag': 500001, 'cd_con_pag': 400001, 'nr_parcela': 1, 'cd_con_cor': 20,
               'ds_con_cor': '05 BB', 'ds_pagcon_pag': 'PAGAMENTO DÉBITO C/C 20 05 BB CLINICA EXEMPLO LTDA  08/12/2026',
               'cd_fornecedor': 9001, 'nm_fornecedor': 'CLINICA EXEMPLO LTDA', 'nr_documento': '123', 'cd_multi_empresa': 2,
               'cd_mov_concor': 178001, 'dt_pagamento': '2026-12-08', 'dt_vencimento': '2026-12-08', 'vl_pago': 1500.0,
               'vl_acrescimo': 0.0, 'vl_desconto': 0.0, 'forma': 'Débito em conta', 'prestador_cnpj': '11222333000181',
               'numero_nfse': '123', 'origem': 'receita_certa', 'cd_usuario_mv': 'RH000001',
               'registrada_por_nome': 'Financeiro Teste', 'extrato_linha_id': None}],
}
OPCOES = {
    'parcela': {'cd_itcon_pag': 500001, 'cd_con_pag': 400001, 'nr_parcela': 1, 'dt_vencimento': '2026-12-08', 'saldo': 1500.0,
                'nm_fornecedor': 'CLINICA EXEMPLO LTDA', 'nr_documento': '123', 'cd_multi_empresa': 2,
                'prestador_cnpj': '11222333000181', 'numero_nfse': '123', 'bloqueio': None},
    'contas': [{'cd_con_cor': 17, 'ds_con_cor': 'BB-EXEMPLO', 'cd_banco': 1, 'cd_agencia': '1', 'nr_conta': '1', 'baixas_recentes': 40},
               {'cd_con_cor': 20, 'ds_con_cor': '05 BB', 'cd_banco': 1, 'cd_agencia': '1', 'nr_conta': '2', 'baixas_recentes': 9}],
    'linhas_extrato': [{'id': 8, 'data': '2026-12-08', 'historico': 'PAGTO TITULO', 'documento': '77', 'valor': 1500.0, 'extrato_id': 2,
                        'cd_con_cor': 20, 'nome_arquivo': 'extrato.pdf', 'ds_con_cor': '05 BB', 'dias': 0}],
    'hoje': '2026-12-09',
}
SIMULACAO = {
    'simulacao': True, 'gravacao_habilitada': True, 'usuario_mv': 'RH000001', 'apta': True, 'pendencias': [],
    'avisos': ['O fornecedor tem notas de crédito/débito no MV (a O_PAG oferece abatimento).'],
    'assinatura': 'abc123def456abc123de', 'conta': {'cd_con_cor': 20, 'ds_con_cor': '05 BB'},
    'valores': {'saldo': 1500.0, 'vl_acrescimo': 0.0, 'vl_desconto': 0.0, 'vl_pago': 1500.0},
    'gravacoes': {'PAGCON_PAG': {'cd_pagcon_pag': 'SEQ_PAGCON_PAG.NEXTVAL', 'vl_pago': '1500.00', 'tp_pagamento': '5',
                                 'ds_pagcon_pag': 'PAGAMENTO DÉBITO C/C 20 05 BB CLINICA EXEMPLO LTDA  08/12/2026', 'vl_acrescimo': None},
                  'MOV_CONCOR': {'cd_mov_concor': 'SEQ_MOV_CONCOR.NEXTVAL', 'nr_documento_identificacao': 'DEB C/C- 500001'}},
    'efeitos_no_mv': ['TRG_PAGCON_PAG quita a parcela.'],
}


class BaixasTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {'id': 4, 'nome': 'Financeiro Teste', 'perfil': 'usuario',
                               'telas_permitidas': ['contas_pagar_nfse_regras']}
        session.save()
        vinculo = patch('core.contas_pagar_baixas._mv_vinculo',
                        return_value={'pode_gravar_no_mv': True, 'cd_usuario_mv': 'RH000001', 'origem': 'cas'})
        vinculo.start()
        self.addCleanup(vinculo.stop)
        hoje = patch('core.contas_pagar_baixas._hoje', return_value=date(2026, 12, 9))
        hoje.start()
        self.addCleanup(hoje.stop)

    @staticmethod
    def _api_get(path, params=None, **kwargs):
        if path.endswith('/opcoes'):
            return OPCOES
        return PENDENTES if path.endswith('/pendentes') else REGISTRADAS

    @patch('core.contas_pagar_baixas.api_get')
    def test_pendentes_lista_parcelas_e_bloqueio(self, api_get):
        api_get.side_effect = self._api_get
        response = self.client.get(URL, {'empresa': '2', 'fornecedor': 'clinica'})
        # sem vencimento na URL: vencidas + próximos 30 dias
        api_get.assert_called_once_with(f'{API}/pendentes', {'vencimento_ate': '2027-01-08', 'fornecedor': 'clinica',
                                                             'cd_multi_empresa': '2', 'pagina': 1, 'por_pagina': 20}, timeout=45)
        self.assertContains(response, 'Parcelas pendentes de baixa')
        self.assertContains(response, 'CLINICA EXEMPLO LTDA')
        self.assertContains(response, 'LABORATORIO EXEMPLO SA')  # título lançado direto no MV
        self.assertContains(response, 'DOC-77')
        self.assertContains(response, 'title="Lançado pelo Receita Certa">RC</em>', count=1, html=False)
        self.assertContains(response, 'Contas a Pagar do MV, ordenadas pelo vencimento')
        self.assertContains(response, 'Registrar baixa')
        self.assertContains(response, 'Em lote de pagamento 31')
        self.assertContains(response, '4. Baixa')
        self.assertContains(response, 'vencida')

    @patch('core.contas_pagar_baixas.api_get')
    def test_registradas_pesquisa_com_filtros(self, api_get):
        api_get.side_effect = self._api_get
        response = self.client.get(URL, {'aba': 'registradas', 'desde': '2026-12-01', 'conta': '20', 'origem': 'receita_certa',
                                         'documento': '123'})
        api_get.assert_called_once_with(API, {'desde': '2026-12-01', 'documento': '123', 'cd_con_cor': '20',
                                              'origem': 'receita_certa', 'pagina': 1, 'por_pagina': 20}, timeout=45)
        self.assertContains(response, 'Receita Certa · RH000001')
        self.assertContains(response, 'Débito em conta')

    @patch('core.contas_pagar_baixas.api_get')
    def test_janela_sugere_a_linha_do_extrato(self, api_get):
        api_get.side_effect = self._api_get
        response = self.client.get(URL, {'baixar': '500001'})
        self.assertContains(response, 'Registrar baixa')
        self.assertContains(response, 'value="8" checked', html=False)
        self.assertContains(response, '<option value="20" selected>', html=False)  # a conta da linha sugerida
        self.assertContains(response, 'value="2026-12-08"', html=False)
        self.assertNotContains(response, 'Registrar baixa no MV')  # só depois de simular

    @patch('core.contas_pagar_baixas.api_post')
    @patch('core.contas_pagar_baixas.api_get')
    def test_simular_mostra_o_que_sera_gravado(self, api_get, api_post):
        api_get.side_effect = self._api_get
        api_post.return_value = SIMULACAO
        response = self.client.post(URL, {'acao': 'simular', 'aba': 'pendentes', 'cd_itcon_pag': '500001', 'cd_con_cor': '20',
                                          'dt_pagamento': '2026-12-08', 'vl_acrescimo': '1.234,50', 'vl_desconto': '',
                                          'extrato_linha_id': '8'})
        api_post.assert_called_once_with(f'{API}/simulacao', {'cd_itcon_pag': 500001, 'cd_con_cor': 20, 'dt_pagamento': '2026-12-08',
                                                              'vl_acrescimo': '1234.50', 'vl_desconto': '0', 'extrato_linha_id': 8})
        self.assertContains(response, 'PAGCON_PAG')
        self.assertContains(response, 'DEB C/C- 500001')
        self.assertContains(response, 'notas de crédito')
        self.assertContains(response, 'name="assinatura" value="abc123def456abc123de"', html=False)
        self.assertContains(response, 'Registrar baixa no MV')
        self.assertNotContains(response, 'VL_ACRESCIMO')  # campos nulos não aparecem

    @patch('core.contas_pagar_baixas.api_post')
    @patch('core.contas_pagar_baixas.api_get')
    def test_simulacao_com_gravacao_desligada(self, api_get, api_post):
        api_get.side_effect = self._api_get
        api_post.return_value = {**SIMULACAO, 'gravacao_habilitada': False}
        response = self.client.post(URL, {'acao': 'simular', 'cd_itcon_pag': '500001', 'cd_con_cor': '20', 'dt_pagamento': '2026-12-08'})
        self.assertContains(response, 'desligada no servidor')
        self.assertNotContains(response, 'Registrar baixa no MV')

    @patch('core.contas_pagar_baixas.api_post')
    def test_registrar_envia_a_assinatura_e_volta_para_a_lista(self, api_post):
        api_post.return_value = {'registrada': True, 'cd_usuario_mv': 'RH000001', 'cd_pagcon_pag': 97001, 'vl_pago': 1500.0,
                                 'nfse': {'numero_nfse': '123'}}
        response = self.client.post(URL, {'acao': 'registrar', 'aba': 'pendentes', 'cd_itcon_pag': '500001', 'cd_con_cor': '20',
                                          'dt_pagamento': '2026-12-08', 'assinatura': 'abc123def456abc123de', 'confirmo': '1',
                                          'fornecedor': 'clinica'})
        api_post.assert_called_once_with(API, {'cd_itcon_pag': 500001, 'cd_con_cor': 20, 'dt_pagamento': '2026-12-08',
                                               'vl_acrescimo': '0', 'vl_desconto': '0', 'assinatura': 'abc123def456abc123de'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], f'{URL}?aba=pendentes&fornecedor=clinica&vencimento_ate=2027-01-08')

    @patch('core.contas_pagar_baixas.api_post')
    def test_registrar_exige_confirmacao(self, api_post):
        response = self.client.post(URL, {'acao': 'registrar', 'cd_itcon_pag': '500001', 'cd_con_cor': '20',
                                          'dt_pagamento': '2026-12-08', 'assinatura': 'abc123def456abc123de',
                                          'vencimento_ate': ''})
        api_post.assert_not_called()
        self.assertEqual(response['Location'], f'{URL}?aba=pendentes&vencimento_ate=&baixar=500001')

    @patch('core.contas_pagar_baixas.api_post')
    def test_erro_da_api_volta_para_a_janela(self, api_post):
        api_post.side_effect = ApiError('Os dados mudaram desde a simulação.')
        response = self.client.post(URL, {'acao': 'registrar', 'cd_itcon_pag': '500001', 'cd_con_cor': '20',
                                          'dt_pagamento': '2026-12-08', 'assinatura': 'abc123def456abc123de', 'confirmo': '1'})
        self.assertEqual(response['Location'], f'{URL}?aba=pendentes&vencimento_ate=2027-01-08&baixar=500001')

    @patch('core.contas_pagar_baixas.api_post')
    def test_valor_invalido_nao_chega_na_api(self, api_post):
        self.client.post(URL, {'acao': 'simular', 'cd_itcon_pag': '500001', 'cd_con_cor': '20', 'dt_pagamento': '2026-12-08',
                               'vl_acrescimo': 'abc'})
        api_post.assert_not_called()

    @patch('core.contas_pagar_baixas.api_get')
    def test_pagina_e_total_vem_da_api(self, api_get):
        api_get.return_value = {**PENDENTES, 'resumo': {**PENDENTES['resumo'], 'quantidade': 45}}
        response = self.client.get(URL, {'page': '3', 'vencimento_de': '2026-12-01', 'vencimento_ate': '', 'origem': 'mv'})
        api_get.assert_called_once_with(f'{API}/pendentes', {'vencimento_de': '2026-12-01', 'origem': 'mv',
                                                             'pagina': 3, 'por_pagina': 20}, timeout=45)
        self.assertContains(response, '41-42 de 45')
        self.assertContains(response, '<span>de 3</span>', html=False)
        self.assertContains(response, 'vencimento_ate=&amp;page=2', html=False)  # "sem limite" segue na paginação
        self.assertContains(response, 'Lançados no MV')

    @patch('core.contas_pagar_baixas.api_get')
    def test_pagina_alem_do_fim_volta_para_a_ultima(self, api_get):
        api_get.return_value = PENDENTES
        response = self.client.get(URL, {'page': '9', 'vencimento_ate': '2026-12-31'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], f'{URL}?aba=pendentes&vencimento_ate=2026-12-31&page=1')

    @patch('core.contas_pagar_baixas.api_get')
    def test_registradas_de_qualquer_forma_e_origem(self, api_get):
        item = {**REGISTRADAS['itens'][0], 'cd_pagcon_pag': 97002, 'cd_con_pag': 700001, 'forma': 'Desconto Total no Valor Devido',
                'origem': 'soul_mv', 'cd_usuario_mv': None, 'numero_nfse': None, 'nr_documento': 'DOC-77',
                'titulo_receita_certa': False}
        api_get.return_value = {**REGISTRADAS, 'resumo': {'quantidade': 3826, 'valor': 9.0, 'receita_certa': 1, 'soul_mv': 3825},
                                'itens': [item]}
        response = self.client.get(URL, {'aba': 'registradas', 'empresa': '1'})
        self.assertEqual(api_get.call_args.args[1], {'cd_multi_empresa': '1', 'pagina': 1, 'por_pagina': 20})
        self.assertContains(response, 'Desconto Total no Valor Devido')
        self.assertContains(response, 'DOC-77')
        self.assertContains(response, '<span>de 192</span>', html=False)
        self.assertNotContains(response, '>RC</em>', html=False)

    def test_setor_sem_acesso(self):
        session = self.client.session
        session['api_user'] = {'id': 5, 'nome': 'Setor', 'perfil': 'usuario', 'telas_permitidas': ['contas_pagar_nfse_setor']}
        session.save()
        response = self.client.get(URL)
        self.assertNotEqual(response.status_code, 200)
