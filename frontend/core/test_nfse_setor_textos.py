from unittest.mock import patch

from django.test import TestCase

from core.test_nfse_menu_sem_setor import LISTA, NOTA

PENDENTE = {**NOTA, 'situacao': 'pendente', 'cd_oficina': 2, 'ds_oficina': 'SETOR FICTICIO', 'motivo': None}
REMOVIDOS = (
    'simulação: mostra o que seria gravado e o que impede',
    'O financeiro lê esta observação antes de lançar no MV',
    'Regra do financeiro: o boleto deve vencer pelo menos 3 dias úteis',
    'ISS Fortaleza automático; outros municípios por PDF',
    'cada nota aparece para o setor do fornecedor',
)


class NfseDoSetorTextosTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token'
        session['api_user'] = {'id': 3, 'nome': 'Financeiro', 'perfil': 'usuario',
                               'telas_permitidas': ['contas_pagar_nfse_setor', 'contas_pagar_nfse_regras']}
        session.save()
        vinculo = patch('core.views._mv_vinculo', return_value=None)
        vinculo.start()
        self.addCleanup(vinculo.stop)

    @patch('core.views.api_get', return_value={'oficinas': [], 'itens': [PENDENTE]})
    def test_nfse_do_setor_sem_os_textos_de_orientacao(self, _):
        response = self.client.get(LISTA, {'situacao': 'pendente', 'nota': PENDENTE['chave']})

        self.assertContains(response, 'FORNECEDOR FICTICIO LTDA')
        # O formulário do boleto e a importação continuam na tela.
        self.assertContains(response, 'id="ns-observacao"', html=False)
        self.assertContains(response, 'Importação para o MV')
        for texto in REMOVIDOS:
            self.assertNotContains(response, texto)
