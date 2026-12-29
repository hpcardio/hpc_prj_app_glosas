"""NFS-e do setor: nota com entrada já lançada no MV e sem título no financeiro."""

from unittest.mock import patch

from django.test import TestCase

from core.tests_contas_pagar_nfse import NOTA

MV = {'cd_ent_serv': 500, 'cd_con_pag': None, 'lancado_por': ['RH000001'],
      'lancado_por_nome': 'Setor Fictício', 'lancado_em': '2026-12-01T10:00:00'}
BOLETOS = {'quantidade': 1, 'ids': [1], 'com_divergencia': False, 'enviado_por': [7]}


class NfseEntradaNoMvTests(TestCase):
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
    def test_pendente_com_entrada_no_mv_mostra_etiqueta_e_quem_lancou(self, api_get):
        item = {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI', 'mv': dict(MV), 'entrada_mv': True}
        response = self._abrir(api_get, item)

        # Já lançada no MV pelo setor: situação própria, fora de "A lançar".
        self.assertContains(response, 'ns-card--entrada')
        self.assertNotContains(response, 'ns-card--pendente')
        self.assertContains(response, 'Lançada no MV · falta boleto')
        self.assertNotContains(response, 'A lançar · falta boleto')
        self.assertContains(response, 'title="Entrada 500 lançada no MV; o financeiro ainda não gerou o título"')
        self.assertContains(response, '<span>Lançadas no MV s/ título</span><strong>1</strong>', html=False)
        self.assertContains(response, '<span>Falta boleto</span><strong>0</strong>', html=False)
        self.assertContains(response, 'ns-entrada-mv')
        self.assertContains(response, 'Entrada 500 · sem título')
        self.assertContains(response, 'Setor Fictício · 01/12/2026')
        self.assertContains(response, 'A entrada desta nota já foi lançada no MV')

    @patch('core.views.api_get')
    def test_pronta_com_entrada_no_mv_continua_pronta(self, api_get):
        item = {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI', 'mv': dict(MV), 'entrada_mv': True,
                'boletos': BOLETOS, 'pronta': True}
        response = self._abrir(api_get, item)

        self.assertContains(response, 'ns-card--pronta')
        self.assertContains(response, 'ns-entrada-mv')
        self.assertContains(response, 'Lançada no MV · aguardando importação')

    @patch('core.views.api_get')
    def test_nota_comum_sem_etiqueta(self, api_get):
        response = self._abrir(api_get, {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI'})

        self.assertNotContains(response, 'class="ns-entrada-mv"')
        self.assertNotContains(response, 'Lançadas no MV s/ título</span>')
        self.assertContains(response, 'A lançar · falta boleto')

    @patch('core.views.api_get')
    def test_filtro_lancadas_no_mv_sem_titulo(self, api_get):
        item = {**NOTA, 'cd_setor': 12, 'nm_setor': 'TI', 'mv': dict(MV), 'entrada_mv': True}
        api_get.return_value = {'desde': '2026-10-01', 'situacao': 'entrada_mv', 'oficinas': [], 'itens': [item]}
        response = self.client.get('/financeiro/contas-a-pagar/nfse-do-setor/', {'situacao': 'entrada_mv'})

        self.assertContains(response, '<option value="entrada_mv" selected>Lançadas no MV · sem título</option>', html=False)
        self.assertEqual(api_get.call_args_list[0].args[1]['situacao'], 'entrada_mv')


SIMULACAO_ENTRADA = {
    'simulacao': True, 'apta': True, 'assinatura': 'abc123', 'gravacao_habilitada': True,
    'importacao_registrada': None, 'pendencias': [], 'avisos': [],
    'escolhas': {
        'modo': 'entrada_existente', 'usuario_mv': 'RH000001',
        'entrada': {'cd_ent_serv': 500, 'nr_documento': '777', 'nr_serie': 'A', 'cd_usuario': 'RH000002',
                    'dt_entrada': '2026-12-01'},
        'duplicatas_antigas': [{'cd_parcela': 1, 'dt_vencimento': '2026-12-20', 'vl_parcela': '1000.00'}],
    },
    'gravacoes': [
        {'ordem': 1, 'tabela': 'DUPLICATA', 'operacao': 'DELETE', 'campos': {
            'qt_parcelas': {'valor': 1, 'origem': 'duplicatas lançadas no MV'}}},
        {'ordem': 2, 'tabela': 'DUPLICATA', 'operacao': 'INSERT', 'campos': {
            'vl_parcela': {'valor': '1000.00', 'origem': 'boleto 1'}}},
    ],
    'importacao': {'chamada': 'DBAMV.FNC_IMPORTA_MGES_FNFI_SERV',
                   'parametros': {'p_cd_fornecedor': 1, 'p_nr_documento': '777', 'p_nr_serie': 'A', 'p_cd_multi_empresa': 2},
                   'titulo_previsto': {'tabela': 'CON_PAG', 'tp_con_pag': 'ES', 'vl_bruto_conta': '1000.00',
                                       'cd_usuario_ins': 'RH000001', 'cd_ent_serv': 500,
                                       'parcelas': [{'nr_parcela': 1, 'dt_vencimento': '2026-12-28', 'vl_duplicata': '1000.00'}]}},
}
NOTA_ENTRADA = {**NOTA, 'chave': '12345678000190-777', 'prestador_cnpj': '12345678000190', 'numero_nfse': '777',
                'pronta': True, 'mv': dict(MV), 'entrada_mv': True}
BOLETOS_ENTRADA = {'nota': {'prestador_cnpj': '12345678000190', 'numero_nfse': '777', 'prestador_razao_social': 'Fornecedor Fictício'},
                   'boletos': [], 'resumo': {'quantidade': 1, 'soma': '1000.00', 'valor_liquido': '1000.00', 'pronta': True}}


class SimulacaoEntradaNoMvTests(TestCase):
    URL = '/financeiro/contas-a-pagar/nfse-do-setor/?situacao=pronta&nota=12345678000190-777&simular=1'

    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {'id': 4, 'nome': 'Financeiro Teste', 'perfil': 'ti',
                               'telas_permitidas': ['contas_pagar_nfse_setor', 'contas_pagar_nfse_regras']}
        session.save()

    @patch('core.views._mv_vinculo', return_value={'pode_gravar_no_mv': True})
    @patch('core.views.api_post', return_value=SIMULACAO_ENTRADA)
    @patch('core.views.api_get')
    def test_simulacao_mostra_a_entrada_e_as_duplicatas_trocadas(self, api_get, api_post, _):
        api_get.side_effect = lambda path, params=None, **kw: (
            BOLETOS_ENTRADA if path.endswith('/boletos') else {'oficinas': [], 'itens': [NOTA_ENTRADA]})

        response = self.client.get(self.URL)

        self.assertContains(response, 'Apta para importar.')
        self.assertContains(response, 'Esta nota já tem entrada no MV')
        self.assertContains(response, '500 · documento 777 série A')
        self.assertContains(response, 'RH000002 · 01/12/2026')
        self.assertContains(response, '1ª 20/12/2026 R$ 1.000,00')
        self.assertContains(response, 'DELETE DUPLICATA')
        self.assertContains(response, 'As duplicatas da entrada 500 serão trocadas pelos boletos')
        self.assertNotContains(response, 'MODELO USADO')


class ConferenciaEntradaNoMvTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {'id': 4, 'nome': 'Financeiro Teste', 'perfil': 'usuario',
                               'telas_permitidas': ['contas_pagar_nfse_setor', 'contas_pagar_nfse_regras']}
        session.save()
        vinculo = patch('core.views._mv_vinculo', return_value={'pode_gravar_no_mv': True, 'cd_usuario_mv': 'RH000001', 'origem': 'cas'})
        vinculo.start()
        self.addCleanup(vinculo.stop)

    @patch('core.views.api_get')
    def test_a_importar_e_importada_mostram_que_a_entrada_e_do_setor(self, api_get):
        from core.tests_contas_pagar_conferencia import ITENS, PAYLOAD

        a_importar = {**ITENS[0], 'mv': dict(MV), 'entrada_mv': True}
        importada = {**ITENS[1], 'pode_desfazer': False,
                     'importacao': {**ITENS[1]['importacao'], 'modo': 'entrada_existente'}}
        api_get.return_value = {**PAYLOAD, 'itens': [a_importar, importada]}

        response = self.client.get('/financeiro/contas-a-pagar/conferencia/')

        self.assertContains(response, 'Entrada 500 lançada pelo setor · sem título')
        self.assertContains(response, 'a entrada foi lançada pelo setor, então desfazer só pelo MV')
