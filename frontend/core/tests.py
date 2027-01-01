from core.payables_lazy_testing import lazy_get
from datetime import date
import json
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, call, patch

from django.contrib.staticfiles import finders
from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings

from core.access import SCREEN_KEYS
from core.services import ApiError
from core.views import (
    ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY,
    ACOMPANHAMENTO_BUCKETS,
    ACOMPANHAMENTO_GLOSAS_CACHE_KEY,
    apply_follow_up_summary_to_dashboard_indicators,
    apply_dashboard_filters,
    attach_registros_glosa,
    build_acompanhamento_cards,
    build_acompanhamento_rows,
    build_acompanhamento_resumo,
    build_api_cache_key,
    build_conciliacao_faturamento_payload,
    build_edicao_conciliacao_payload,
    build_recebimento_remessa_payload,
    build_dashboard_indicadores,
    build_geral_indicators,
    build_kanban_columns,
    build_registro_glosa_payload,
    build_recuperacao_indicators,
    CONCILIACAO_FATURAMENTO_PATH,
    contextualize_registro_glosa_error,
    DASHBOARD_GLOSAS_CACHE_KEY,
    ATENDIMENTO_NOTA_CACHE_NAMESPACE,
    disabled_convenio_ids,
    enrich_dashboard_motivos_glosa,
    extract_api_error_message,
    get_dashboard_filters,
    get_dashboard_follow_up_summary,
    _group_contas,
    group_follow_up_glosas_by_process,
    is_enabled_convenio_registro,
    is_recebido_registro,
    prepare_follow_up_glosas_cards,
    REQUISICOES_NOTA_PATH,
    subtract_months,
)



def triagem_template_text():
    """Triagem page plus the attendance partial loaded on expansion."""
    templates_dir = Path(__file__).resolve().parent.parent / 'templates'
    return (templates_dir / 'conta_atendimento.html').read_text() + (
        templates_dir / 'partials' / 'triagem_atendimento.html'
    ).read_text()

class InvalidacaoSeletivaCacheTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_gravacao_invalida_consultas_e_preserva_resumo_e_listas(self):
        from .views import (
            CONTA_TISS_CACHE_KEY,
            DASHBOARD_CONVENIOS_CACHE_KEY,
            DASHBOARD_FOLLOW_UP_CACHE_KEY,
            DASHBOARD_FOLLOW_UP_LOCK_KEY,
            clear_filter_caches,
        )

        chave_glosas = build_api_cache_key('glosas', '/glosas', {'p': 'x'})
        chave_convenios = build_api_cache_key(
            DASHBOARD_CONVENIOS_CACHE_KEY, '/convenios'
        )
        chave_tiss = build_api_cache_key(
            CONTA_TISS_CACHE_KEY, '/tiss', {'limit': 600}
        )
        cache.set(chave_glosas, {'antigo': True})
        cache.set(chave_convenios, {'convenios': ['IPM']})
        cache.set(chave_tiss, {'itens': [1]})
        cache.set(
            DASHBOARD_FOLLOW_UP_CACHE_KEY,
            {'resumo': {'quantidade_glosas': 3}, 'atualizado_em': 1.0},
        )
        cache.set(DASHBOARD_FOLLOW_UP_LOCK_KEY, True, 60)

        clear_filter_caches()

        nova_chave_glosas = build_api_cache_key('glosas', '/glosas', {'p': 'x'})
        self.assertNotEqual(nova_chave_glosas, chave_glosas)
        self.assertIsNone(cache.get(nova_chave_glosas))
        self.assertEqual(
            build_api_cache_key(DASHBOARD_CONVENIOS_CACHE_KEY, '/convenios'),
            chave_convenios,
        )
        self.assertEqual(cache.get(chave_convenios), {'convenios': ['IPM']})
        self.assertEqual(cache.get(chave_tiss), {'itens': [1]})
        resumo = cache.get(DASHBOARD_FOLLOW_UP_CACHE_KEY)
        self.assertEqual(resumo['resumo'], {'quantidade_glosas': 3})
        self.assertTrue(resumo['obsoleto'])
        # The refresh lock survives: no second full reload in parallel.
        self.assertTrue(cache.get(DASHBOARD_FOLLOW_UP_LOCK_KEY))

    def test_versoes_seguidas_geram_chaves_distintas(self):
        from .views import clear_filter_caches

        chaves = {build_api_cache_key('glosas', '/glosas')}
        for _ in range(3):
            clear_filter_caches()
            chaves.add(build_api_cache_key('glosas', '/glosas'))
        self.assertEqual(len(chaves), 4)


class ContaAtendimentoRegistroTests(TestCase):
    def test_cache_da_api_e_isolado_por_ambiente(self):
        params = {'cd_remessa': 18890, 'limit': 5000}

        with override_settings(API_BASE_URL='https://api-producao.example'):
            chave_producao = build_api_cache_key(
                'conta-atendimento:registros-glosa',
                '/app_glosas/glosas',
                params,
            )
        with override_settings(API_BASE_URL='https://api-teste.example'):
            chave_teste = build_api_cache_key(
                'conta-atendimento:registros-glosa',
                '/app_glosas/glosas',
                params,
            )

        self.assertNotEqual(chave_producao, chave_teste)

    def _conta(self):
        return {
            'cd_remessa': 15588,
            'cd_atendimento': 265501,
            'cd_reg': 326615,
            'cd_pro_fat': '40304361',
            'nr_guia': 'G1',
        }

    def _registro(self, sn_glosado):
        return {
            'id': 77,
            'cd_remessa': 15588,
            'cd_atendimento': 265501,
            'conta': 326615,
            'procedimento': '40304361',
            'guia': 'G1',
            'sn_glosado': sn_glosado,
            'processo_controle_fatura_gab': '131313/2026',
            'processo_recurso': '16161616/2026',
            'data_glosa': '2026-07-03',
            'dt_pagamento': '2026-07-10',
            'dt_recurso': '2026-07-16',
            'motivo_glosa': '1016 - BENEFICIARIO COM ATENDIMENTO SUSPENSO',
            'qtd_glosada': 1,
            'valor_glosado': 31.92,
            'descricao_glosa': 'descricao teste',
        }

    @patch('core.views.get_cached_api_payload')
    def test_recusa_nao_preenche_dados_do_acato(self, get_cached_api_payload):
        contas = [self._conta()]
        get_cached_api_payload.return_value = {'glosas': [self._registro('true')]}

        attach_registros_glosa(contas, {})

        self.assertEqual(contas[0]['registro_recusa']['id'], 77)
        self.assertEqual(contas[0]['registro_acato'], {})
        self.assertEqual(contas[0]['registro_glosa_status'], 'true')

    @patch('core.views.get_cached_api_payload')
    def test_recusa_com_status_booleano_e_identificada(self, get_cached_api_payload):
        contas = [self._conta()]
        get_cached_api_payload.return_value = {'glosas': [self._registro(True)]}

        attach_registros_glosa(contas, {})

        self.assertEqual(contas[0]['registro_recusa']['id'], 77)
        self.assertEqual(contas[0]['registro_glosa_status'], 'true')

    @patch('core.views.get_cached_api_payload')
    def test_acato_nao_preenche_dados_da_recusa(self, get_cached_api_payload):
        contas = [self._conta()]
        get_cached_api_payload.return_value = {'glosas': [self._registro('not')]}

        attach_registros_glosa(contas, {})

        self.assertEqual(contas[0]['registro_acato']['id'], 77)
        self.assertEqual(contas[0]['registro_recusa'], {})
        self.assertEqual(contas[0]['registro_glosa_status'], 'not')

    @patch('core.views.get_cached_api_payload')
    def test_consulta_auxiliar_de_glosas_recebe_filtro_guia(
        self,
        get_cached_api_payload,
    ):
        get_cached_api_payload.return_value = {'glosas': []}

        attach_registros_glosa(
            [self._conta()],
            {'nr_guia': 'GUIA-20'},
        )

        self.assertEqual(
            get_cached_api_payload.call_args.args[2],
            {'nr_guia': 'GUIA-20', 'limit': 5000},
        )

    def test_formularios_nao_exigem_processo_do_recurso(self):
        templates_dir = Path(__file__).resolve().parent.parent / 'templates'

        for template_name in (
            'conta_atendimento.html',
            'follow_up_glosas.html',
        ):
            template = (templates_dir / template_name).read_text()
            self.assertNotIn(
                'Processo do Recurso <span class="required-marker"',
                template,
            )
            self.assertNotIn(
                'name="processo_recurso" class="form-control" required',
                template,
            )
            self.assertNotIn(':required="modal !== \'acatar\'"', template)

    def test_modais_preenchem_datas_padrao_sem_bloquear_edicao(self):
        templates_dir = Path(__file__).resolve().parent.parent / 'templates'
        triagem = triagem_template_text()
        follow_up = (templates_dir / 'follow_up_glosas.html').read_text()
        base = (templates_dir / 'base.html').read_text()

        for template in (triagem, follow_up):
            self.assertIn('{% now "Y-m-d" as data_atual %}', template)
            self.assertIn('+Recursar', template)
            self.assertNotIn('+Recusar', template)
            self.assertNotIn('+RECUSAR', template)

        self.assertEqual(
            triagem.count(
                '@change="window.syncGlosaPaymentDate($event.target)"'
            ),
            3,
        )
        self.assertEqual(
            triagem.count('name="dt_recurso"'),
            3,
        )
        self.assertEqual(
            triagem.count('default:data_atual'),
            2,
        )
        self.assertIn(
            'name="dt_recurso" class="form-control" '
            'value="{{ data_atual }}" required',
            triagem,
        )
        self.assertIn("dataAtual: '{{ data_atual }}'", follow_up)
        self.assertIn(
            'this.dataTratada = (acato ? this.dataAcato : '
            'this.dataRecusa) || this.dataAtual;',
            follow_up,
        )
        self.assertIn(
            'name="dt_recurso" class="form-control" '
            'value="{{ data_atual }}" :min="minimumTreatmentDate"',
            follow_up,
        )
        self.assertIn('window.syncGlosaPaymentDate = function', base)
        self.assertIn(
            'dataPagamento.value = dataGlosaField.value;',
            base,
        )
        self.assertIn(
            'window.validateGlosaDates(form, dataPagamento);',
            base,
        )

    def test_modais_de_triagem_e_follow_up_exibem_lote_opcional(self):
        templates_dir = Path(__file__).resolve().parent.parent / 'templates'
        triagem = triagem_template_text()
        follow_up = (templates_dir / 'follow_up_glosas.html').read_text()

        self.assertEqual(triagem.count('name="numero_lote"'), 4)
        self.assertEqual(follow_up.count('name="numero_lote"'), 2)
        self.assertNotIn('name="numero_lote" required', triagem)
        self.assertNotIn('name="numero_lote" required', follow_up)
        self.assertIn("url 'conta_atendimento_recurso_pdf'", triagem)
        base = (templates_dir / 'base.html').read_text()
        self.assertIn("payload.processo_controle_fatura_gab", base)
        self.assertIn("window.syncTriagemCardPdfLinks", base)

    def test_triagem_exibe_selecao_multipla_e_modais_padronizados(self):
        template = triagem_template_text()

        self.assertIn('Recursar selecionados', template)
        self.assertIn('Acatar selecionados', template)
        self.assertIn('window.triagemBatchTreatment', template)
        self.assertGreaterEqual(template.count('glosa-values-columns'), 3)
        self.assertEqual(template.count('name="processo_recurso"'), 4)
        action_group_start = template.index(
            '<div class="account-action-buttons">'
        )
        selector_position = template.index(
            '<label class="follow-up-item-selector"',
            action_group_start,
        )
        action_group_end = template.index('</div>', action_group_start)
        self.assertLess(selector_position, action_group_end)
        self.assertIn('triagem-batch-item-navigation', template)
        self.assertIn('previousBatchItem()', template)
        self.assertIn('nextBatchItem()', template)
        self.assertIn('currentBatchItem.glosaQuantity', template)
        self.assertIn('currentBatchItem.glosaValue', template)
        self.assertIn('currentBatchItem.treatmentQuantity', template)
        self.assertIn('currentBatchItem.treatmentValue', template)
        self.assertGreaterEqual(
            template.count('conta.cd_prestador|default:0'),
            10,
        )
        self.assertIn(
            '@submit.prevent="prepareBatchPayload(); '
            'window.handleGlosaSubmit($el, $event);"',
            template,
        )
        self.assertIn(
            'name="itens_selecionados" value=""',
            template,
        )
        self.assertNotIn(
            ':value="JSON.stringify(batchItems)"',
            template,
        )
        self.assertNotIn('batchTotals', template)
        self.assertNotIn('selectedDescriptions', template)
        self.assertEqual(template.count('name="qtd_registro"'), 2)
        self.assertEqual(template.count('name="valor_registro"'), 2)

    def test_triagem_atualiza_itens_salvos_sem_recarregar_cards(self):
        templates_dir = Path(__file__).resolve().parent.parent / 'templates'
        triagem = triagem_template_text()
        base = (templates_dir / 'base.html').read_text()

        self.assertIn('formId: form.id', triagem)
        self.assertNotIn(
            'data-reload-on-success="true" @submit.prevent=',
            triagem,
        )
        self.assertIn('const batchResults = data.payload?.itens;', base)
        self.assertIn(
            "const batchRoot = form.closest('.atd-block, [data-lote-tratamento]');",
            base,
        )
        self.assertIn(
            'Array.isArray(batchResults) && batchRoot',
            base,
        )
        self.assertIn('window.applyOperationState(itemForm, {', base)
        self.assertIn('valor_registro: valorRegistro,', base)
        self.assertIn(
            'const actionForms = followUp ? savedForms : rowForms;',
            base,
        )
        self.assertIn(
            "selectionForm.dataset.registroBaseId = payload.id || '';",
            base,
        )
        self.assertNotIn('window.location.reload()', triagem)

    def test_follow_up_exibe_totais_separados_de_recurso_e_acato(self):
        template = (
            Path(__file__).resolve().parent.parent
            / 'templates'
            / 'follow_up_glosas.html'
        ).read_text()
        base = (
            Path(__file__).resolve().parent.parent
            / 'templates'
            / 'base.html'
        ).read_text()

        self.assertIn('Total recursado', template)
        self.assertIn('Total acatado', template)
        self.assertIn('resumo.valor_total_recursado', template)
        self.assertIn('resumo.valor_total_acatado', template)
        self.assertNotIn('data-glosa-summary-treated', template)
        self.assertIn('data-glosa-summary-recursed', base)
        self.assertIn('data-glosa-summary-accepted', base)

    def test_follow_up_atualiza_valor_pendente_ao_salvar_tratativa(self):
        # Sem recarregar a tela, recurso/acato salvo também baixa o pendente
        # dos cards da remessa, do processo e do resumo (max(glosado - tratado, 0)).
        base = (
            Path(__file__).resolve().parent.parent
            / 'templates'
            / 'base.html'
        ).read_text()

        self.assertIn(
            'const pendingOf = (treated) => Math.max(Math.round((glosa - treated) * 100) / 100, 0);',
            base,
        )
        self.assertIn(
            "updateTotal(card?.querySelector('[data-follow-up-total=\"pendente\"]'), pendingDelta);",
            base,
        )
        self.assertIn(
            "updateTotal(window.document?.querySelector('[data-glosa-summary-pending]'), pendingDelta);",
            base,
        )
        self.assertIn('const glosa = Number(glosaText.includes', base)

    @patch('core.views.api_post')
    def test_triagem_registra_tratamento_multiplo_item_a_item(self, api_post):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {'telas_permitidas': list(SCREEN_KEYS)}
        session.save()
        api_post.side_effect = [
            {'id': 201, 'sn_glosado': 'true'},
            {'id': 202, 'sn_glosado': 'true'},
        ]
        itens = [
            {
                'cd_paciente': '51',
                'nm_paciente': 'Maria da Silva',
                'cd_remessa': '987',
                'cd_atendimento': '789',
                'cd_reg': str(conta),
                'cd_lancamento': str(lancamento),
                'cd_prestador': '4',
                'nm_prestador': 'Hospital Prontocardio',
                'cd_convenio': '5',
                'nm_convenio': 'Convênio Teste',
                'tp_atendimento': 'Internação',
                'cd_pro_fat': procedimento,
                'nr_guia': 'GUIA-20',
                'dt_atendimento': '2026-07-01T08:00:00',
                'qt_lancamento': quantidade,
                'vl_total_conta': valor,
                'descricao': descricao,
            }
            for conta, lancamento, procedimento, quantidade, valor, descricao in (
                (456, 3, 'PROC-10', '1', '10.50', 'Primeiro procedimento'),
                (457, 4, 'PROC-11', '2', '20.00', 'Segundo procedimento'),
            )
        ]
        itens[0].update({
            'qtd_registro': '1',
            'valor_registro': '8.00',
            'qtd_glosada': '1',
            'valor_glosado': '7.50',
        })
        itens[1].update({
            'qtd_registro': '2',
            'valor_registro': '18.00',
            'qtd_glosada': '1',
            'valor_glosado': '12.00',
        })

        response = self.client.post(
            '/conta-atendimento/',
            {
                'itens_selecionados': json.dumps(itens),
                'sn_glosado': 'true',
                'processo_controle_fatura_gab': 'PROC-ORIGEM-12',
                'data_glosa': '2026-07-10',
                'dt_pagamento': '2026-07-10',
                'motivo_glosa': '1714 - VALOR DO SERVIÇO SUPERIOR',
                'numero_lote': 'LOTE-42',
                'dt_recurso': '2026-07-11',
                'processo_recurso': 'REC-COMUM-99',
                'descricao_glosa': 'Justificativa compartilhada',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(api_post.call_count, 2)
        payloads = [call.args[1] for call in api_post.call_args_list]
        self.assertEqual(
            [payload['qtd_registro'] for payload in payloads],
            [1.0, 2.0],
        )
        self.assertEqual(
            [payload['valor'] for payload in payloads],
            [8.0, 18.0],
        )
        self.assertEqual(
            [payload['qtd_recursado'] for payload in payloads],
            [1, 1],
        )
        self.assertEqual(
            [payload['valor_recursado'] for payload in payloads],
            [7.5, 12.0],
        )
        self.assertEqual(
            {payload['processo_recurso'] for payload in payloads},
            {'REC-COMUM-99'},
        )
        self.assertEqual(
            {payload['descricao_glosa'] for payload in payloads},
            {'Justificativa compartilhada'},
        )
        self.assertEqual(
            response.json()['message'],
            '2 itens recursados na Triagem.',
        )
        self.assertEqual(
            response.json()['payload']['itens'],
            [
                {'id': 201, 'sn_glosado': 'true'},
                {'id': 202, 'sn_glosado': 'true'},
            ],
        )

    @patch('core.views.api_post')
    def test_triagem_rejeita_tratamento_maior_que_glosa_antes_de_gravar(
        self,
        api_post,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {'telas_permitidas': list(SCREEN_KEYS)}
        session.save()
        itens = [
            {
                'cd_paciente': '51',
                'nm_paciente': 'Maria da Silva',
                'cd_remessa': '987',
                'cd_atendimento': '789',
                'cd_reg': str(conta),
                'cd_lancamento': str(lancamento),
                'cd_pro_fat': procedimento,
                'qt_lancamento': '2',
                'vl_total_conta': '20.00',
                'qtd_registro': '1',
                'valor_registro': '10.00',
                'qtd_glosada': '2',
                'valor_glosado': '12.00',
                'descricao': procedimento,
            }
            for conta, lancamento, procedimento in (
                (456, 3, 'PROC-10'),
                (457, 4, 'PROC-11'),
            )
        ]

        response = self.client.post(
            '/conta-atendimento/',
            {
                'itens_selecionados': json.dumps(itens),
                'sn_glosado': 'true',
                'processo_controle_fatura_gab': 'PROC-ORIGEM-12',
                'data_glosa': '2026-07-10',
                'dt_pagamento': '2026-07-10',
                'motivo_glosa': '1714',
                'dt_recurso': '2026-07-11',
                'descricao_glosa': 'Justificativa compartilhada',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(
            'não pode exceder a quantidade glosada',
            response.json()['message'],
        )
        api_post.assert_not_called()

    def test_triagem_disponibiliza_pdf_unico_no_card_do_paciente(self):
        conta_base = {
            **self._conta(),
            'nm_paciente': 'Paciente Teste',
            'vl_total_conta': 10,
        }
        grupos = _group_contas([
            {
                **conta_base,
                'cd_lancamento': 1,
                'registro_recusa': self._registro('true'),
            },
            {
                **conta_base,
                'cd_lancamento': 2,
                'registro_recusa': {
                    **self._registro('true'),
                    'id': 78,
                },
            },
            {
                **conta_base,
                'cd_lancamento': 3,
                'registro_recusa': {},
            },
        ])

        self.assertEqual(grupos[0]['processos_pdf'], ['131313/2026'])

    def test_triagem_mantem_processos_pdf_distintos_no_mesmo_card(self):
        conta_base = {
            **self._conta(),
            'nm_paciente': 'Paciente Teste',
            'vl_total_conta': 10,
        }
        grupos = _group_contas([
            {
                **conta_base,
                'cd_lancamento': 1,
                'registro_recusa': self._registro('true'),
            },
            {
                **conta_base,
                'cd_lancamento': 2,
                'registro_recusa': {
                    **self._registro('true'),
                    'id': 78,
                    'processo_controle_fatura_gab': '141414/2026',
                },
            },
        ])

        self.assertEqual(
            grupos[0]['processos_pdf'],
            ['131313/2026', '141414/2026'],
        )

    def test_triagem_nao_agrupa_pacientes_homonimos(self):
        grupos = _group_contas([
            {
                **self._conta(),
                'cd_paciente': 10,
                'nm_paciente': 'Paciente Homônimo',
            },
            {
                **self._conta(),
                'cd_paciente': 20,
                'nm_paciente': 'Paciente Homônimo',
            },
        ])

        self.assertEqual(len(grupos), 2)
        self.assertEqual(
            [grupo['codigo_paciente'] for grupo in grupos],
            [10, 20],
        )

    def _triagem_pagina_sem_recurso(self, get_convenio_filter_options, get_cached_api_payload, filtro):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {'telas_permitidas': list(SCREEN_KEYS)}
        session.save()
        get_convenio_filter_options.return_value = []
        conta = {
            **self._conta(),
            'cd_paciente': 77,
            'cd_lancamento': 1,
            'nm_paciente': 'Paciente da Pagina 1',
            'nm_convenio': 'CAMED',
            'ds_gru_fat': 'Exames',
            'vl_total_conta': 10,
            'qt_lancamento': 1,
        }
        # O recurso é de um paciente de outra página (outra conta/atendimento).
        registro_outra_pagina = {
            **self._registro('true'),
            'id': 90,
            'cd_atendimento': 999001,
            'conta': 999002,
            'cd_lancamento': 5,
            'processo_controle_fatura_gab': '19798588',
        }
        get_cached_api_payload.side_effect = [
            {'itens': []},
            {'atendimentos': [conta], 'total': 31, 'limit': 10, 'offset': 0},
            {'glosas': [registro_outra_pagina]},
        ]
        return self.client.get('/conta-atendimento/', filtro)

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.get_convenio_filter_options')
    def test_pdf_do_processo_aparece_com_recurso_em_outra_pagina_da_remessa(
        self,
        get_convenio_filter_options,
        get_cached_api_payload,
    ):
        response = self._triagem_pagina_sem_recurso(
            get_convenio_filter_options, get_cached_api_payload, {'cd_remessa': '19618'}
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'class="pac-action-pdf"')
        self.assertContains(
            response,
            'class="btn btn-outline-secondary triagem-process-pdf-link"',
            count=1,
        )
        self.assertContains(response, 'processo_original=19798588')

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.get_convenio_filter_options')
    def test_pdf_do_processo_nao_usa_registros_sem_filtro_delimitador(
        self,
        get_convenio_filter_options,
        get_cached_api_payload,
    ):
        response = self._triagem_pagina_sem_recurso(
            get_convenio_filter_options, get_cached_api_payload, {'nm_paciente': 'Paciente'}
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'triagem-process-pdf-link"')

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.get_convenio_filter_options')
    def test_triagem_renderiza_pdf_no_card_do_paciente(
        self,
        get_convenio_filter_options,
        get_cached_api_payload,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()
        get_convenio_filter_options.return_value = []
        conta = {
            **self._conta(),
            'cd_paciente': 77,
            'cd_lancamento': 1,
            'nm_paciente': 'Paciente Teste',
            'nm_convenio': 'CAFAZ',
            'ds_gru_fat': 'Exames',
            'vl_total_conta': 10,
            'qt_lancamento': 1,
        }
        get_cached_api_payload.side_effect = [
            {'itens': []},
            {
                'atendimentos': [
                    conta,
                    {**conta, 'cd_lancamento': 2},
                ],
                'total': 1,
                'limit': 10,
                'offset': 0,
            },
            {
                'glosas': [
                    {**self._registro('true'), 'cd_lancamento': 1},
                    {
                        **self._registro('true'),
                        'id': 78,
                        'cd_lancamento': 2,
                        'processo_controle_fatura_gab': '141414/2026',
                    },
                ]
            },
        ]

        response = self.client.get(
            '/conta-atendimento/',
            {'cd_remessa': '15588'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="pac-action-pdf"', count=1)
        self.assertContains(
            response,
            'class="btn btn-outline-secondary triagem-process-pdf-link"',
            count=2,
        )
        self.assertContains(response, 'PDF do processo 131313/2026')
        self.assertContains(response, 'PDF do processo 141414/2026')
        self.assertContains(
            response,
            'codigo_paciente=77',
        )
        self.assertContains(
            response,
            'processos_originais=131313/2026',
        )
        self.assertContains(
            response,
            'processos_originais=141414/2026',
        )
        self.assertNotContains(response, 'class="account-action-pdf"')

    def test_pdf_da_triagem_e_renderizado_no_card_e_nao_na_linha(self):
        template = triagem_template_text()

        self.assertIn('data-triagem-pdf-actions', template)
        self.assertIn('data-triagem-card-pdf-link', template)
        self.assertIn('data-patient-code', template)
        self.assertIn('processos_originais=', template)
        self.assertNotIn('PDF {{ processo_pdf }}', template)
        self.assertNotIn('data-triagem-pdf-link', template)

    def test_triagem_exibe_processo_como_primeiro_filtro_e_pdf(self):
        template = triagem_template_text()

        self.assertLess(
            template.index('name="processo"'),
            template.index('name="cd_remessa"'),
        )
        self.assertIn("'processo', 'processo_recurso', 'numero_protocolo'", template)
        self.assertIn('PDF do processo', template)
        self.assertIn(
            "processos_pdf_resultado",
            template,
        )
        self.assertIn('data-triagem-process-pdf-actions', template)

    def test_triagem_substitui_filtro_conta_por_guia(self):
        template = triagem_template_text()

        self.assertIn('<label>Guia</label>', template)
        self.assertIn('name="nr_guia"', template)
        self.assertIn('value="{{ filtros.nr_guia }}"', template)
        self.assertNotIn('name="cd_reg" value="{{ filtros.cd_reg }}"', template)
        self.assertIn("'cd_atendimento', 'nr_guia'", template)

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.get_convenio_filter_options')
    def test_triagem_encaminha_guia_para_consultas_da_api(
        self,
        get_convenio_filter_options,
        get_cached_api_payload,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()
        get_convenio_filter_options.return_value = []
        get_cached_api_payload.side_effect = [
            {'itens': []},
            {'atendimentos': [], 'total': 0, 'limit': 10, 'offset': 0},
        ]

        response = self.client.get(
            '/conta-atendimento/',
            {'nr_guia': 'GUIA-20'},
        )

        self.assertEqual(response.status_code, 200)
        chamadas = get_cached_api_payload.call_args_list
        self.assertEqual(chamadas[1].args[2]['nr_guia'], 'GUIA-20')

    @patch('core.views.attach_registros_glosa')
    @patch('core.views.get_cached_api_payload')
    @patch('core.views.get_convenio_filter_options')
    def test_triagem_carrega_itens_e_modais_por_atendimento(
        self,
        get_convenio_filter_options,
        get_cached_api_payload,
        attach_registros_glosa,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {'telas_permitidas': list(SCREEN_KEYS)}
        session.save()
        get_convenio_filter_options.return_value = []

        def item(atd, reg, processo=None):
            return {
                'cd_paciente': 7, 'nm_paciente': 'PACIENTE TESTE',
                'cd_remessa': 30, 'cd_atendimento': atd, 'cd_reg': reg,
                'cd_lancamento': 1, 'cd_prestador': 0, 'cd_pro_fat': '10101012',
                'descricao': f'ITEM {reg}', 'vl_total_conta': 10, 'qt_lancamento': 1,
                'nm_convenio': 'ISSEC',
                'registro_recusa': {'id': 5, 'processo_controle_fatura_gab': processo} if processo else {},
            }

        contas = [item(100, 1, 'PROC-1'), item(100, 2), item(200, 3)]

        def payload(cache_key, path, params):
            return {'itens': []} if 'tiss' in cache_key else {
                'atendimentos': [dict(c) for c in contas], 'total': 1,
                'limit': 10, 'offset': 0,
            }

        get_cached_api_payload.side_effect = payload
        page = self.client.get('/conta-atendimento/', {'cd_remessa': '30'})
        html = page.content.decode()
        self.assertEqual(page.status_code, 200)
        # The page carries no item forms: they load per attendance.
        self.assertNotIn('class="glosa-modal-form"', html)
        self.assertEqual(html.count('triagem_atd=30-'), 2)
        self.assertIn('data-processos-recurso="PROC-1"', html)

        fragment = self.client.get(
            '/conta-atendimento/', {'cd_remessa': '30', 'triagem_atd': '30-100'}
        )
        frag = fragment.content.decode()
        self.assertEqual(fragment.status_code, 200)
        # Two per item (recurso and acato) plus the batch form.
        self.assertEqual(frag.count('class="glosa-modal-form"'), 5)
        self.assertIn('ITEM 1', frag)
        self.assertNotIn('ITEM 3', frag)
        self.assertIn('Recursar selecionados', frag)
        self.assertIn('data-triagem-recurso-processo="PROC-1"', frag)
        # Same cached query as the page; the attendance key is not a filter.
        params = get_cached_api_payload.call_args_list[-1].args[2]
        self.assertNotIn('triagem_atd', params)
        self.assertEqual(params['cd_remessa'], '30')
        missing = self.client.get(
            '/conta-atendimento/', {'cd_remessa': '30', 'triagem_atd': '30-999'}
        )
        self.assertContains(missing, 'Atendimento não encontrado')

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.get_convenio_filter_options')
    def test_triagem_encaminha_lote_para_consulta_e_paginacao(
        self,
        get_convenio_filter_options,
        get_cached_api_payload,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()
        get_convenio_filter_options.return_value = []
        get_cached_api_payload.side_effect = [
            {'itens': []},
            {'atendimentos': [], 'total': 0, 'limit': 10, 'offset': 0},
        ]

        response = self.client.get(
            '/conta-atendimento/',
            {'numero_lote': '30700'},
        )

        self.assertEqual(response.status_code, 200)
        chamadas = get_cached_api_payload.call_args_list
        self.assertEqual(chamadas[1].args[2]['numero_lote'], '30700')
        self.assertEqual(response.context['pagination']['query']['numero_lote'], '30700')
        self.assertContains(response, 'Lote ISSEC')

    def test_payload_normaliza_lote_sem_torna_lo_obrigatorio(self):
        com_lote = build_registro_glosa_payload(
            {'numero_lote': '  LOTE-MAIDA-42  '}
        )
        sem_lote = build_registro_glosa_payload({'numero_lote': '   '})

        self.assertEqual(com_lote['numero_lote'], 'LOTE-MAIDA-42')
        self.assertIsNone(sem_lote['numero_lote'])

    def test_payload_remove_datas_nulas_renderizadas_pelo_template(self):
        payload = build_registro_glosa_payload({
            'dt_atendimento': '2026-05-02T10:30:00',
            'dt_alta': 'None',
            'dt_lancamento': '-',
            'data_glosa': '2026-09-11',
            'dt_pagamento': '2026-09-11',
            'dt_recurso': '2026-09-11',
        })

        self.assertEqual(
            payload['data_atendimento'],
            '2026-05-02T10:30:00',
        )
        self.assertIsNone(payload['data_alta'])
        self.assertIsNone(payload['data_lancamento'])
        self.assertEqual(payload['data_glosa'], '2026-09-11')
        self.assertEqual(payload['dt_pagamento'], '2026-09-11')
        self.assertEqual(payload['dt_recurso'], '2026-09-11')

    @patch('core.views.get_cached_api_payload')
    def test_guia_vazia_e_hifen_casam_mesmo_registro(self, get_cached_api_payload):
        conta = {
            **self._conta(),
            'cd_pro_fat': '90438787',
            'nr_guia': '-',
        }
        registro = {
            **self._registro('true'),
            'id': 781,
            'procedimento': '90438787',
            'guia': None,
            'valor_glosado': 0.45,
        }
        get_cached_api_payload.return_value = {'glosas': [registro]}

        attach_registros_glosa([conta], {})

        self.assertEqual(conta['registro_recusa']['id'], 781)
        self.assertEqual(conta['registro_glosa_status'], 'true')

    @patch('core.views.get_cached_api_payload')
    def test_guia_divergente_casa_por_conta_atendimento_e_procedimento(
        self,
        get_cached_api_payload,
    ):
        conta = {**self._conta(), 'nr_guia': 'GUIA-CONTA'}
        registro = {**self._registro('true'), 'guia': 'GUIA-REGISTRO'}
        get_cached_api_payload.return_value = {'glosas': [registro]}

        attach_registros_glosa([conta], {})

        self.assertEqual(conta['registro_recusa']['id'], 77)
        self.assertEqual(conta['registro_glosa_status'], 'true')

    @patch('core.views.get_cached_api_payload')
    def test_guia_divergente_nao_casa_quando_chave_sem_guia_e_ambigua(
        self,
        get_cached_api_payload,
    ):
        conta = {**self._conta(), 'nr_guia': 'GUIA-CONTA'}
        get_cached_api_payload.return_value = {
            'glosas': [
                {**self._registro('true'), 'id': 77, 'guia': 'GUIA-1'},
                {**self._registro('true'), 'id': 78, 'guia': 'GUIA-2'},
            ]
        }

        attach_registros_glosa([conta], {})

        self.assertNotIn('registro_glosa_id', conta)
        self.assertEqual(conta['registro_recusa'], {})

    @patch('core.views.get_cached_api_payload')
    def test_lancamento_diferencia_itens_da_mesma_conta(
        self,
        get_cached_api_payload,
    ):
        contas = [
            {**self._conta(), 'cd_lancamento': 1},
            {**self._conta(), 'cd_lancamento': 2},
        ]
        get_cached_api_payload.return_value = {
            'glosas': [
                {**self._registro('true'), 'id': 91, 'cd_lancamento': 1},
                {**self._registro('true'), 'id': 92, 'cd_lancamento': 2},
            ]
        }

        attach_registros_glosa(contas, {})

        self.assertEqual(contas[0]['registro_glosa_id'], 91)
        self.assertEqual(contas[1]['registro_glosa_id'], 92)

    @patch('core.views.get_cached_api_payload')
    def test_prestador_diferencia_honorarios_do_mesmo_lancamento(
        self,
        get_cached_api_payload,
    ):
        contas = [
            {**self._conta(), 'cd_lancamento': 7, 'cd_prestador': 15148},
            {**self._conta(), 'cd_lancamento': 7, 'cd_prestador': 5151},
        ]
        get_cached_api_payload.return_value = {
            'glosas': [
                {
                    **self._registro('true'),
                    'id': 101,
                    'cd_lancamento': 7,
                    'cd_prestador': 15148,
                },
                {
                    **self._registro('not'),
                    'id': 102,
                    'cd_lancamento': 7,
                    'cd_prestador': 5151,
                },
            ]
        }

        attach_registros_glosa(contas, {})

        self.assertEqual(contas[0]['registro_glosa_id'], 101)
        self.assertEqual(contas[0]['registro_glosa_status'], 'true')
        self.assertEqual(contas[1]['registro_glosa_id'], 102)
        self.assertEqual(contas[1]['registro_glosa_status'], 'not')


class AcompanhamentoRowsTests(TestCase):
    def test_glosa_aguardando_tratativa_nao_aparece_no_acompanhamento(self):
        registros = [
            {
                'id': item_id,
                'sn_glosado': 'true',
                'conciliacao_remessa_id': 45,
                'cd_remessa': 987,
                'cd_atendimento': atendimento,
                'conta': conta,
                'cd_lancamento': lancamento,
                'data_glosa': '2026-07-15',
                'qtd_registro': 1,
                'valor': 60,
                'valor_glosa_origem': 20,
                'valor_glosa_pendente': 20,
            }
            for item_id, atendimento, conta, lancamento in (
                (1, 101, 1001, 1),
                (2, 102, 1002, 2),
            )
        ]

        rows = build_acompanhamento_rows(registros)
        resumo = build_acompanhamento_resumo(rows)

        self.assertEqual(rows, [])
        self.assertEqual(resumo['processos'], 0)
        self.assertEqual(resumo['em_aberto'], 0)
        self.assertEqual(resumo['valor_em_aberto_total'], 0)
        self.assertNotIn('aguardando_tratativa', ACOMPANHAMENTO_BUCKETS)

        template = Path(
            finders.find('css/app.css')
        ).parent.parent.parent / 'templates' / 'acompanhamento.html'
        self.assertNotIn('Aguardando tratativa', template.read_text())

    def test_convenio_desabilitado_exclui_registro_do_acompanhamento(self):
        convenios_desabilitados = disabled_convenio_ids(
            [{'cd_convenio': 7, 'habilitado': False}]
        )

        self.assertFalse(
            is_enabled_convenio_registro(
                {'cd_convenio': 7},
                convenios_desabilitados,
            )
        )
        self.assertTrue(
            is_enabled_convenio_registro(
                {'cd_convenio': 8},
                convenios_desabilitados,
            )
        )

    def test_recebido_exige_data_valor_e_quantidade(self):
        self.assertTrue(
            is_recebido_registro(
                {
                    'dt_recebimento': '2026-07-20',
                    'valor_recebido': 10,
                    'qtd_recebida': 1,
                }
            )
        )
        self.assertFalse(
            is_recebido_registro(
                {
                    'dt_recebimento': '2026-07-20',
                    'valor_recebido': 10,
                    'qtd_recebida': None,
                }
            )
        )

    def test_build_acompanhamento_rows_inclui_campos_da_tabela(self):
        rows = build_acompanhamento_rows(
            [
                {
                    'id': 10,
                    'sn_glosado': 'true',
                    'processo_recurso': None,
                    'dt_recurso': '2026-07-04',
                    'processo_controle_fatura_gab': 'ORI-1',
                    'nm_paciente': 'Paciente Teste',
                    'data_glosa': '2026-07-03',
                    'dt_recebimento': '2026-07-15',
                    'qtd_registro': 4,
                    'qtd_glosada': 2,
                    'qtd_recebida': 1,
                    'valor': 200,
                    'valor_glosado': 80,
                    'valor_recebido': 50,
                }
            ]
        )

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['data_glosa_formatada'], '03/07/2026')
        self.assertEqual(row['recebido_label'], 'Parcial')
        self.assertFalse(row['recebido'])
        self.assertTrue(row['recebimento_parcial'])
        self.assertEqual(row['valor_em_aberto'], 30)
        self.assertEqual(row['valor_glosado_total_formatado'], 'R$ 200,00')
        self.assertEqual(row['valor_recurso_formatado'], 'R$ 80,00')
        self.assertEqual(row['valor_recebido_formatado'], 'R$ 50,00')
        self.assertEqual(row['qtd_glosada'], 4)
        self.assertEqual(row['qtd_recurso'], 2)
        self.assertEqual(row['qtd_recebida'], 1)
        self.assertEqual(row['dt_recebimento_modal'], '2026-07-15')
        self.assertEqual(row['valor_recebido_modal'], 'R$ 50,00')
        self.assertEqual(row['qtd_recebida_modal'], '1')

    def test_modal_de_recebimento_ignora_recebimento_incompleto(self):
        rows = build_acompanhamento_rows(
            [
                {
                    'id': 10,
                    'sn_glosado': 'true',
                    'processo_recurso': 'REC-1',
                    'dt_recurso': '2026-07-04',
                    'processo_controle_fatura_gab': 'ORI-1',
                    'nm_paciente': 'Paciente Teste',
                    'data_glosa': '2026-07-03',
                    'dt_recebimento': '2026-07-15',
                    'qtd_recebida': 0,
                    'valor': 200,
                    'valor_glosado': 80,
                    'valor_recebido': 50,
                    'observacao_recebimento': 'Recebimento parcial inválido',
                }
            ]
        )

        row = rows[0]

        self.assertFalse(row['recebido'])
        self.assertEqual(row['recebido_label'], 'Não')
        self.assertEqual(row['dt_recebimento_formatada'], '15/07/2026')
        self.assertEqual(row['valor_recebido_formatado'], 'R$ 50,00')
        self.assertEqual(row['qtd_recebida'], 0)
        self.assertEqual(row['dt_recebimento_modal'], '')
        self.assertEqual(row['valor_recebido_modal'], '')
        self.assertEqual(row['qtd_recebida_modal'], '')
        self.assertEqual(row['observacao_recebimento_modal'], '')

    def test_resumo_em_aberto_exige_recebimento_completo(self):
        rows = [
            {
                'processo_recurso': 'REC-1',
                'processo_controle_fatura_gab': 'ORI-1',
                'valor_recurso': 100,
                'valor_recebido': 0,
                'qtd_recurso': 1,
                'data_glosa_formatada': '01/07/2026',
                'paciente_label': 'Paciente 1',
                'dt_recebimento': '',
            },
            {
                'processo_recurso': 'REC-2',
                'processo_controle_fatura_gab': 'ORI-2',
                'valor_recurso': 0.45,
                'valor_recebido': 0.45,
                'qtd_recurso': 1,
                'data_glosa_formatada': '01/07/2026',
                'paciente_label': 'Paciente 2',
                'dt_recebimento': '2026-07-20',
            },
            {
                'processo_recurso': 'REC-3',
                'processo_controle_fatura_gab': 'ORI-3',
                'valor_recurso': 20,
                'valor_recebido': 20,
                'qtd_recebida': 1,
                'qtd_recurso': 1,
                'data_glosa_formatada': '01/07/2026',
                'paciente_label': 'Paciente 3',
                'dt_recebimento': '2026-07-20',
            },
            {
                'processo_recurso': 'REC-4',
                'processo_controle_fatura_gab': 'ORI-4',
                'valor_recurso': 30,
                'valor_recebido': 30,
                'qtd_recebida': 1,
                'qtd_recurso': 1,
                'data_glosa_formatada': '01/07/2026',
                'paciente_label': 'Paciente 4',
                'dt_recebimento': '',
            },
        ]

        resumo = build_acompanhamento_resumo(rows)

        self.assertEqual(resumo['em_aberto'], 3)
        self.assertEqual(resumo['valor_em_aberto_total'], 130.45)
        self.assertEqual(resumo['recebidos'], 1)

    def test_recebimento_parcial_usa_mesma_regra_dos_indicadores(self):
        registros = [
            {
                'id': 10,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'processo_recurso': 'REC-PARCIAL',
                'dt_recurso': '2026-07-04',
                'processo_controle_fatura_gab': 'ORI-1',
                'data_glosa': '2026-07-03',
                'qtd_registro': 1,
                'qtd_recursado': 1,
                'qtd_recebida': 1,
                'valor': 100,
                'valor_recursado': 100,
                'valor_recebido': 40,
                'dt_recebimento': '2026-07-15',
            }
        ]
        rows = build_acompanhamento_rows(registros)

        resumo = build_acompanhamento_resumo(rows)
        indicadores = build_dashboard_indicadores(registros)
        colunas = build_kanban_columns(build_acompanhamento_cards(rows))
        recebidas = next(
            coluna for coluna in colunas if coluna['key'] == 'recebidas'
        )

        self.assertEqual(resumo['em_aberto'], 0)
        self.assertEqual(resumo['recebidos'], 1)
        self.assertEqual(resumo['valor_em_aberto_total'], 0)
        self.assertEqual(resumo['valor_recebido_total'], 40)
        self.assertEqual(len(recebidas['cards']), 1)
        self.assertEqual(recebidas['valor_total'], 40)
        self.assertEqual(
            recebidas['valor_total'],
            indicadores['kpis']['total_recebido'],
        )
        self.assertEqual(
            resumo['recebidos'],
            indicadores['kpis']['total_recuperado'],
        )


class DashboardIndicadoresTests(TestCase):
    def test_dashboard_e_acompanhamento_compartilham_cache_de_glosas(self):
        self.assertEqual(ACOMPANHAMENTO_GLOSAS_CACHE_KEY, DASHBOARD_GLOSAS_CACHE_KEY)

    def test_cards_usam_resumo_unificado_do_follow_up(self):
        indicadores = build_dashboard_indicadores(
            [
                {
                    'sn_ativo': 'true',
                    'sn_glosado': 'true',
                    'conciliacao_remessa_id': 10,
                    'valor_indicador': 25,
                    'valor_glosa_pendente': 25,
                    'data_glosa': '2026-07-10',
                    'convenio': 'IPM',
                    'motivo_glosa': '1714',
                }
            ]
        )

        apply_follow_up_summary_to_dashboard_indicators(
            indicadores,
            {
                'quantidade_glosas': 6732,
                'valor_total_glosado': '344100.86',
                'valor_total_pendente': '344100.86',
                'valor_total_tratado': '0.00',
            },
        )

        self.assertEqual(indicadores['kpis']['total_registros'], 6732)
        self.assertEqual(indicadores['kpis']['total_glosado'], 344100.86)
        self.assertEqual(
            indicadores['kpis']['total_glosado_formatado'],
            'R$ 344.100,86',
        )
        self.assertEqual(
            indicadores['kpis']['total_glosas_sem_processo'],
            6732,
        )
        self.assertEqual(
            indicadores['kpis']['total_glosas_sem_processo_valor_formatado'],
            'R$ 344.100,86',
        )

    def test_funil_usa_fatura_e_glosa_das_remessas_do_follow_up(self):
        indicadores = build_geral_indicators(
            [
                {
                    'sn_ativo': 'true',
                    'sn_glosado': 'true',
                    'processo_recurso': 'REC-1',
                    'dt_recurso': '2026-07-11',
                    'data_glosa': '2026-07-10',
                    'convenio': 'IPM',
                    'valor': 30,
                    'valor_glosado': 20,
                    'valor_recebido': 10,
                    'qtd_recebida': 1,
                    'dt_recebimento': '2026-07-20',
                }
            ],
            '2026-07-01',
            '2026-07-31',
            [
                {
                    'convenio': 'IPM',
                    'valor_itens': '500.00',
                    'valor_glosado': '100.00',
                },
                {
                    'convenio': 'Outro',
                    'valor_itens': '300.00',
                    'valor_glosado': '50.00',
                },
            ],
        )

        self.assertEqual(indicadores['totals']['fatura'], 800)
        self.assertEqual(indicadores['totals']['glosa'], 150)
        self.assertEqual(indicadores['totals']['recursado'], 20)
        self.assertEqual(indicadores['totals']['sucesso'], 10)
        self.assertEqual(indicadores['funnel'][1]['conversion'], 18.8)
        self.assertEqual(indicadores['funnel'][1]['share'], 18.8)
        self.assertEqual(len(indicadores['convenio_table']), 2)

    @patch('core.views.api_get')
    def test_resumo_follow_up_usa_paginas_de_1000_em_sequencia(self, api_get):
        from .views import load_dashboard_follow_up_summary

        api_get.side_effect = [
            {
                'cards': [{'cd_remessa': 1}],
                'total': 1500,
                'quantidade_glosas': 2,
                'valor_total_glosado': '30.00',
            },
            {'cards': [{'cd_remessa': 2}], 'total': 1500},
        ]
        resumo = load_dashboard_follow_up_summary()
        self.assertEqual([c['cd_remessa'] for c in resumo['cards']], [1, 2])
        self.assertEqual(resumo['quantidade_glosas'], 2)
        self.assertEqual(
            [call.args[1]['offset'] for call in api_get.call_args_list],
            [0, 1000],
        )
        self.assertTrue(
            all(call.args[1]['limit'] == 1000 for call in api_get.call_args_list)
        )
        self.assertEqual(api_get.call_args_list[0].kwargs['timeout'], 180)

    @patch('core.views.threading.Thread')
    @patch('core.views.load_dashboard_follow_up_summary')
    def test_resumo_follow_up_nao_bloqueia_e_atualiza_em_segundo_plano(
        self, load, thread
    ):
        import time as clock
        from .views import (
            DASHBOARD_FOLLOW_UP_CACHE_KEY,
            DASHBOARD_FOLLOW_UP_LOCK_KEY,
            DASHBOARD_FOLLOW_UP_MIN_REFRESH_SECONDS,
            clear_dashboard_cache,
        )

        cache.delete(DASHBOARD_FOLLOW_UP_CACHE_KEY)
        cache.delete(DASHBOARD_FOLLOW_UP_LOCK_KEY)
        started = []
        thread.side_effect = lambda target, args, daemon: Mock(
            start=lambda: started.append(target(*args))
        )
        load.return_value = {'cards': [], 'quantidade_glosas': 7}

        # First visit: nothing cached yet, page does not wait for the API.
        self.assertIsNone(get_dashboard_follow_up_summary())
        self.assertEqual(len(started), 1)
        self.assertEqual(load.call_count, 1)
        # Fresh cache: served without any refresh.
        self.assertEqual(get_dashboard_follow_up_summary()['quantidade_glosas'], 7)
        self.assertEqual(len(started), 1)
        # A write marks it stale: still served. A burst of writes right
        # after a refresh does not reload the whole listing again...
        clear_dashboard_cache()
        load.return_value = {'cards': [], 'quantidade_glosas': 9}
        self.assertEqual(get_dashboard_follow_up_summary()['quantidade_glosas'], 7)
        self.assertEqual(len(started), 1)
        # ...but once the minimum window passes, it refreshes in background.
        entry = cache.get(DASHBOARD_FOLLOW_UP_CACHE_KEY)
        entry['atualizado_em'] -= DASHBOARD_FOLLOW_UP_MIN_REFRESH_SECONDS + 1
        cache.set(DASHBOARD_FOLLOW_UP_CACHE_KEY, entry)
        self.assertEqual(get_dashboard_follow_up_summary()['quantidade_glosas'], 7)
        self.assertEqual(len(started), 2)
        self.assertEqual(get_dashboard_follow_up_summary()['quantidade_glosas'], 9)
        # A refresh in progress (lock held) is not started twice.
        cache.set(DASHBOARD_FOLLOW_UP_CACHE_KEY, {'resumo': {}, 'atualizado_em': clock.time() - 999})
        cache.set(DASHBOARD_FOLLOW_UP_LOCK_KEY, True, 60)
        calls = load.call_count
        get_dashboard_follow_up_summary()
        self.assertEqual(load.call_count, calls)
        cache.delete(DASHBOARD_FOLLOW_UP_LOCK_KEY)

    @patch('core.views.threading.Thread')
    @patch('core.views.load_dashboard_follow_up_summary')
    def test_falha_no_resumo_mantem_o_anterior(self, load, thread):
        from .services import ApiError
        from .views import DASHBOARD_FOLLOW_UP_CACHE_KEY

        thread.side_effect = lambda target, args, daemon: Mock(
            start=lambda: target(*args)
        )
        cache.set(DASHBOARD_FOLLOW_UP_CACHE_KEY, {'resumo': {'quantidade_glosas': 3}, 'atualizado_em': 0})
        load.side_effect = ApiError('tempo limite')
        self.assertEqual(get_dashboard_follow_up_summary()['quantidade_glosas'], 3)
        self.assertEqual(
            cache.get(DASHBOARD_FOLLOW_UP_CACHE_KEY)['resumo']['quantidade_glosas'], 3
        )

    def test_limite_do_dashboard_comporta_dataset_consolidado(self):
        from .views import DASHBOARD_GLOSAS_LIMIT

        self.assertGreaterEqual(DASHBOARD_GLOSAS_LIMIT, 17166)

    def test_menu_lateral_rola_quando_os_grupos_abertos_passam_da_tela(self):
        import re

        css = Path(finders.find('css/app.css')).read_text()
        regra = re.search(r'\n\.sidebar nav \{(.*?)\}', css, re.S).group(1)
        self.assertIn('overflow-y: auto;', regra)
        self.assertIn('min-height: 0;', regra)
        base = Path(settings.BASE_DIR, 'templates', 'base.html').read_text()
        # 9 grupos: inclui o submenu "5. Renegociação" do Contas a Pagar.
        self.assertEqual(base.count("scrollIntoView({ block: 'nearest', behavior: 'smooth' })"), 9)

    def test_acoes_dos_filtros_permanecem_dentro_do_painel(self):
        css = Path(finders.find('css/app.css')).read_text()

        self.assertIn(
            'repeat(4, minmax(145px, 1fr));',
            css,
        )
        self.assertNotIn(
            'repeat(4, minmax(145px, 1fr))\n    max-content;',
            css,
        )
        self.assertIn(
            '.indicator-filter-actions {\n  grid-column: 1 / -1;',
            css,
        )

    def test_extract_api_error_message_remove_payload_bruto_da_validacao(self):
        exc = ApiError(
            '{"detail":[{"type":"value_error","loc":["body"],'
            '"msg":"Value error, O valor glosado/acatado nao pode exceder o valor do registro.",'
            '"input":{"codigo_paciente":107821,"valor_glosado":86.0}}]}',
            422,
        )

        self.assertEqual(
            extract_api_error_message(exc),
            'O valor glosado/acatado nao pode exceder o valor do registro.',
        )

    def test_contextualize_registro_glosa_error_usa_valor_recursado(self):
        self.assertEqual(
            contextualize_registro_glosa_error(
                'O valor glosado/acatado nao pode exceder o valor do registro.',
                is_acatar=False,
            ),
            'O valor recursado nao pode exceder o valor do registro.',
        )

    def test_contextualize_registro_glosa_error_usa_valor_acatado(self):
        self.assertEqual(
            contextualize_registro_glosa_error(
                'O valor glosado/acatado nao pode exceder o valor do registro.',
                is_acatar=True,
            ),
            'O valor acatado nao pode exceder o valor do registro.',
        )

    def test_dashboard_filters_aplica_periodo_padrao_de_doze_meses(self):
        request = RequestFactory().get('/indicadores/')
        today = date.today()

        filtros = get_dashboard_filters(request)

        self.assertEqual(
            filtros['periodo_inicio'],
            subtract_months(today, 11).strftime('%Y-%m-%d'),
        )
        self.assertEqual(filtros['periodo_fim'], today.strftime('%Y-%m-%d'))

    def test_dashboard_filters_preserva_periodo_informado(self):
        request = RequestFactory().get(
            '/indicadores/',
            {
                'periodo_inicio': '2026-01-10',
                'periodo_fim': '2026-03-20',
            },
        )

        filtros = get_dashboard_filters(request)

        self.assertEqual(filtros['periodo_inicio'], '2026-01-10')
        self.assertEqual(filtros['periodo_fim'], '2026-03-20')

    def test_dashboard_filters_aceita_multiplos_valores(self):
        request = RequestFactory().get(
            '/indicadores/',
            {
                'convenio': ['AMIL', 'BACEN'],
                'prestador': ['Prestador A', 'Prestador B'],
                'tipo_atendimento': ['Urgência', 'Internação'],
                'motivo_glosa': ['Motivo A', 'Motivo B'],
            },
        )

        filtros = get_dashboard_filters(request)

        self.assertEqual(filtros['convenio'], ['AMIL', 'BACEN'])
        self.assertEqual(filtros['prestador'], ['Prestador A', 'Prestador B'])
        self.assertEqual(filtros['tipo_atendimento'], ['Urgência', 'Internação'])
        self.assertEqual(filtros['motivo_glosa'], ['Motivo A', 'Motivo B'])

    def test_dashboard_filters_aplica_multiplos_valores(self):
        rows = [
            {
                'data_glosa': '2026-01-10',
                'convenio': 'AMIL',
                'prestador': 'Prestador A',
                'tp_atendimento': 'Urgência',
                'motivo_glosa': 'Motivo A',
                'sn_glosado': 'true',
            },
            {
                'data_glosa': '2026-01-10',
                'convenio': 'BACEN',
                'prestador': 'Prestador B',
                'tp_atendimento': 'Internação',
                'motivo_glosa': 'Motivo B',
                'sn_glosado': 'true',
            },
            {
                'data_glosa': '2026-01-10',
                'convenio': 'BRADESCO',
                'prestador': 'Prestador C',
                'tp_atendimento': 'Externo',
                'motivo_glosa': 'Motivo C',
                'sn_glosado': 'true',
            },
        ]

        filtered = apply_dashboard_filters(
            rows,
            {
                'periodo_inicio': '2026-01-01',
                'periodo_fim': '2026-01-31',
                'convenio': ['AMIL', 'BACEN'],
                'prestador': ['Prestador A', 'Prestador B'],
                'tipo_atendimento': ['Urgência', 'Internação'],
                'motivo_glosa': ['Motivo A', 'Motivo B'],
                'tratativa': '',
            },
        )

        self.assertEqual(len(filtered), 2)
        self.assertEqual([row['convenio'] for row in filtered], ['AMIL', 'BACEN'])

    def test_dashboard_soma_glosa_pendente_da_conciliacao_uma_unica_vez(self):
        registros = [
            {
                'id': 1,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'conciliacao_remessa_id': 10,
                'status_tratativa': 'pendente',
                'valor_indicador': 40,
                'valor_glosa_pendente': 40,
                'data_glosa': '2026-07-10',
                'convenio': 'Convenio A',
                'motivo_glosa': 'Glosa da conciliacao',
                'valor': 100,
            },
            {
                'id': 2,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'conciliacao_remessa_id': 10,
                'status_tratativa': 'pendente',
                'valor_indicador': 0,
                'valor_glosa_pendente': 40,
                'data_glosa': '2026-07-10',
                'convenio': 'Convenio A',
                'motivo_glosa': 'Glosa da conciliacao',
                'valor': 100,
            },
            {
                'id': 3,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'processo_recurso': 'REC-1',
                'dt_recurso': '2026-07-11',
                'valor_indicador': 60,
                'valor_recursado': 60,
                'data_glosa': '2026-07-10',
                'convenio': 'Convenio A',
                'motivo_glosa': 'Glosa tratada',
                'valor': 60,
            },
        ]

        indicadores = build_dashboard_indicadores(registros)

        self.assertEqual(indicadores['kpis']['total_registros'], 2)
        self.assertEqual(indicadores['kpis']['total_glosado'], 100)
        self.assertEqual(indicadores['kpis']['total_recursos'], 1)
        self.assertEqual(indicadores['kpis']['total_recursos_valor'], 60)
        self.assertEqual(indicadores['kpis']['total_glosas_sem_processo'], 1)
        self.assertEqual(
            indicadores['kpis']['total_glosas_sem_processo_valor'],
            40,
        )

    def test_recuperacao_exibe_todos_motivos_com_valor(self):
        rows = [
            {
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'processo_recurso': f'REC-{index}',
                'dt_recurso': '2026-01-10',
                'data_glosa': '2026-01-01',
                'motivo_glosa': f'Motivo {index:02d}',
	                'convenio': 'Convenio A',
	                'valor_glosado': 1000 + index,
	                'valor_recebido': 500,
	                'qtd_recebida': 1,
	                'dt_recebimento': '2026-01-20',
	            }
            for index in range(13)
        ]

        indicadores = build_recuperacao_indicators(rows)

        self.assertEqual(indicadores['total_motivos'], 13)
        self.assertEqual(len(indicadores['scatter']), 13)
        self.assertTrue(indicadores['tem_dados'])

    def test_dashboard_enriquece_codigo_da_glosa_com_descricao_tiss(self):
        registros = enrich_dashboard_motivos_glosa(
            [
                {'id': 1, 'motivo_glosa': '1714'},
                {'id': 2, 'motivo_glosa': '1437 - descrição antiga'},
                {'id': 3, 'motivo_glosa': 'Motivo sem código'},
            ],
            [
                {
                    'codigo_termo': '1714',
                    'termo': 'VALOR DO SERVIÇO SUPERIOR AO VALOR DE TABELA',
                },
                {
                    'codigo_termo': '1437',
                    'termo': 'SENHA DE AUTORIZAÇÃO CANCELADA',
                },
            ],
        )

        self.assertEqual(
            registros[0]['motivo_glosa'],
            '1714 - VALOR DO SERVIÇO SUPERIOR AO VALOR DE TABELA',
        )
        self.assertEqual(
            registros[1]['motivo_glosa'],
            '1437 - SENHA DE AUTORIZAÇÃO CANCELADA',
        )
        self.assertEqual(registros[2]['motivo_glosa'], 'Motivo sem código')

    def test_recuperacao_mensal_usa_periodo_informado(self):
        indicadores = build_recuperacao_indicators(
            [
                {
                    'sn_ativo': 'true',
                    'sn_glosado': 'true',
                    'processo_recurso': 'REC-1',
                    'dt_recurso': '2026-02-10',
                    'data_glosa': '2026-02-01',
                    'motivo_glosa': 'Motivo teste',
	                    'convenio': 'Convenio A',
	                    'valor_glosado': 1000,
	                    'valor_recebido': 500,
	                    'qtd_recebida': 1,
	                    'dt_recebimento': '2026-02-20',
	                }
            ],
            '2026-01-10',
            '2026-03-20',
        )

        self.assertEqual(
            indicadores['mensal']['months'],
            ['01/2026', '02/2026', '03/2026'],
        )
        self.assertEqual(indicadores['mensal']['month_count'], 3)
        self.assertEqual(indicadores['mensal']['period_label'], '01/2026 a 03/2026')

    def test_dashboard_kpi_em_aberto_usa_mesma_regra_do_acompanhamento(self):
        registros = [
            {
                'id': 1,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'processo_recurso': 'REC-1',
                'dt_recurso': '2026-01-10',
                'data_glosa': '2026-01-01',
                'valor_glosado': 100,
            },
            {
                'id': 2,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'processo_recurso': 'REC-2',
                'dt_recurso': '2026-01-10',
                'data_glosa': '2026-01-01',
                'valor_glosado': 0.45,
                'valor_recebido': 0.45,
                'dt_recebimento': '2026-01-20',
            },
            {
                'id': 3,
                'sn_ativo': 'true',
                'sn_glosado': 'true',
                'processo_recurso': 'REC-3',
                'dt_recurso': '2026-01-10',
                'data_glosa': '2026-01-01',
                'valor_glosado': 20,
                'valor_recebido': 20,
                'qtd_recebida': 1,
                'dt_recebimento': '2026-01-20',
            },
        ]

        indicadores = build_dashboard_indicadores(registros)
        resumo = build_acompanhamento_resumo(build_acompanhamento_rows(registros))

        self.assertEqual(
            indicadores['kpis']['total_sem_recuperacao'],
            resumo['em_aberto'],
        )
        self.assertEqual(
            indicadores['kpis']['total_sem_recuperacao_valor'],
            resumo['valor_em_aberto_total'],
        )
        self.assertEqual(resumo['valor_em_aberto_total'], 100.45)

    def test_recuperacao_tooltip_usa_legenda_de_eficiencia_operacional(self):
        indicadores = build_recuperacao_indicators(
            [
                {
                    'sn_ativo': 'true',
                    'sn_glosado': 'true',
                    'processo_recurso': 'REC-1',
                    'dt_recurso': '2026-01-10',
                    'data_glosa': '2026-01-01',
                    'motivo_glosa': 'Motivo teste',
	                    'convenio': 'Convenio A',
	                    'valor_glosado': 1000,
	                    'valor_recebido': 500,
	                    'qtd_recebida': 1,
	                    'dt_recebimento': '2026-01-20',
	                }
            ]
        )

        tooltip = indicadores['scatter'][0]['tooltip']

        self.assertIn(
            'Taxa Eficiência Op. (vl. recuperado / vl. recursado): 50.0%',
            tooltip,
        )
        self.assertNotIn('Taxa de sucesso do recurso', tooltip)

    def test_geral_consolida_funil_por_convenio_e_taxas_mensais(self):
        indicadores = build_geral_indicators(
            [
                {
                    'sn_ativo': 'true',
                    'sn_glosado': 'true',
                    'processo_recurso': 'REC-1',
                    'dt_recurso': '2026-01-10',
                    'data_glosa': '2026-01-01',
                    'motivo_glosa': 'Motivo A',
                    'convenio': 'Convenio A',
	                    'valor': 10000,
	                    'valor_glosado': 1000,
	                    'valor_recebido': 500,
	                    'qtd_recebida': 1,
	                    'dt_recebimento': '2026-01-20',
	                },
                {
                    'sn_ativo': 'true',
                    'sn_glosado': 'not',
                    'processo_recurso': 'AC-1',
                    'dt_recurso': '2026-01-12',
                    'data_glosa': '2026-01-01',
                    'motivo_glosa': 'Motivo B',
                    'convenio': 'Convenio B',
                    'valor': 5000,
                    'valor_glosado': 250,
                    'valor_recebido': 0,
                },
            ],
            '2026-01-01',
            '2026-01-31',
        )

        self.assertEqual(indicadores['totals']['fatura'], 15000)
        self.assertEqual(indicadores['totals']['glosa'], 1250)
        self.assertEqual(indicadores['totals']['recursado'], 1000)
        self.assertEqual(indicadores['totals']['acato'], 250)
        self.assertEqual(indicadores['funnel'][0]['label'], '1. Fatura Total')
        self.assertEqual(len(indicadores['funnel'][0]['segments']), 2)
        self.assertEqual(indicadores['funnel'][3]['reference_key'], 'recursado')
        self.assertEqual(indicadores['funnel'][3]['reference_label'], 'Recursos')
        self.assertEqual(indicadores['funnel'][3]['conversion'], 50.0)
        self.assertEqual(indicadores['funnel'][4]['reference_key'], 'recursado')
        self.assertEqual(indicadores['funnel'][4]['reference_label'], 'Recursos')
        self.assertEqual(indicadores['funnel'][4]['conversion'], 25.0)
        self.assertEqual(indicadores['mensal'][0]['taxa_glosa'], 8.3)
        self.assertEqual(indicadores['mensal'][0]['taxa_acato'], 20.0)
        self.assertIn('Motivo B: 1 acato', indicadores['mensal'][0]['motivos_tooltip'])


class ContasPagarTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 7,
            'nome': 'Usuário Financeiro',
            'email': 'financeiro@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': [
                'contas_pagar_operacao',
                'contas_pagar_acompanhamento',
                'contas_pagar_gestao',
                'fornecedores_criticos',
            ],
        }
        session.save()

    @staticmethod
    def payload():
        return {
            'fornecedores': [{
                'codigo_fornecedor': 10,
                'nome_fornecedor': 'Fornecedor Essencial',
                'valor_vencido': '500000.00',
                'valor_total': '650000.00',
                'valor_total_vencido': '500000.00',
                'valor_vencidos_sem_acordo_v2': '500000.00',
                'valor_acordos_v2': '0.00',
                'valor_total_honrado': '150000.00',
                'total_dias_vencidos': 250,
                'saldo_a_pagar': '500000.00',
                'valor_corrente': '25000.00',
                'vencimento_mais_antigo': '2026-06-09',
                'dias_atraso': 100,
                'novos_vencidos_7d': '12000.00',
                'titulos_vencidos': 4,
                'critico': True,
                'pagamento_imediato': '100000.00',
                'saldo_negociar': '400000.00',
                'status': 'NEGOCIACAO',
                'responsavel': 'Ana',
                'titulos': [{
                    'codigo_parcela': 99,
                    'codigo_contas_pagar': 88,
                    'numero_documento': 'NF-10',
                    'numero_parcela': 1,
                    'descricao_conta': 'Medicamentos',
                    'data_lancamento': '2026-05-20',
                    'data_emissao': '2026-05-18',
                    'data_vencimento': '2026-06-09',
                    'tipo_quitacao': 'parcialmente pago',
                    'valor_total': '650000.00',
                    'valor_honrado_oracle': '100000.00',
                    'valor_honrado_manual': '50000.00',
                    'valor_total_honrado': '150000.00',
                    'saldo_a_pagar': '500000.00',
                    'dias_vencidos': 100,
                    'grupo_financeiro_v2': 'vencidos_sem_acordo',
                    'pagamentos': [{
                        'id': 31,
                        'data_pagamento': '2026-09-17',
                        'valor_pago': '50000.00',
                        'banco': 'Banco Pronto',
                        'agencia': '0001',
                        'numero_conta': '12345-6',
                        'observacao': 'Parcial',
                        'usuario_nome': 'Ana',
                    }],
                }],
            }],
            'total': 1,
            'page': 1,
            'total_pages': 1,
            'resumo': {
                'valor_vencido_inicial': '6000000.00',
                'valor_vencido_atual': '5000000.00',
                'novos_vencidos_7d': '12000.00',
                'pagamento_imediato': '100000.00',
                'saldo_negociar': '4900000.00',
                'valor_corrente': '900000.00',
                'fornecedores_vencidos': 1,
            },
            'financeiro_v2': {
                'valores': {
                    'vencidos_sem_acordo': '4100000.00',
                    'acordos': '1300000.00',
                    'acordos_vencidos': '900000.00',
                    'acordos_a_vencer': '400000.00',
                    'acordos_so_observacao': '0.00',
                    'demais_a_vencer': '500000.00',
                    'total_dois_grupos': '5400000.00',
                },
                'fornecedores': {'vencidos_sem_acordo': 1, 'acordos': 0},
            },
            'historico': [],
        }

    @patch('core.views.api_get')
    def test_operacao_exibe_fila_e_campos_editaveis(self, api_get):
        api_get.return_value = self.payload()

        response = lazy_get(self.client, '/financeiro/contas-a-pagar/operacao/', details=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Fornecedor Essencial')
        self.assertContains(response, 'Pagar agora')
        self.assertNotContains(response, 'Excluir dados operacionais')
        self.assertNotContains(response, 'Salvar tratamento')
        self.assertNotContains(response, 'Fornecedor crítico para a operação hospitalar')
        self.assertNotContains(response, 'name="responsavel"')
        self.assertNotContains(response, 'name="condicao_negociada"')
        self.assertNotContains(response, 'Operações do registro')
        self.assertNotContains(response, 'VALOR TOTAL HONRADO')
        self.assertContains(response, 'Maior atraso')
        self.assertContains(response, 'Crítico')
        self.assertContains(response, 'Saldo a negociar')
        self.assertContains(response, 'Contas vencidas')
        self.assertContains(response, 'Fornecedores por prioridade')
        self.assertContains(response, 'TOTAL A PAGAR')
        self.assertContains(response, 'DIVIDA VENCIDA')
        self.assertContains(response, 'NOVA DIVIDA VENCIDA - 7 DIAS')
        self.assertContains(response, 'PAGAR AGORA')
        self.assertContains(response, 'SALDO A NEGOCIAR')
        self.assertContains(response, 'Restante após o pagamento previsto')
        content = response.content.decode()
        self.assertLess(content.index('payables-filters'), content.index('payables-kpis'))
        self.assertContains(response, 'Títulos do fornecedor')
        self.assertContains(response, 'Banco Pronto')
        self.assertContains(response, '0001')
        self.assertContains(response, '12345-6')
        self.assertNotContains(response, 'Informar pagamento')
        self.assertNotContains(response, 'CONTA A PAGAR')
        self.assertNotContains(response, 'SITUAÇÃO ORACLE')
        self.assertNotContains(response, 'HONRADO NO ORACLE')
        self.assertNotContains(response, 'HONRADO INFORMADO')
        self.assertContains(response, 'DESCRIÇÃO')
        self.assertContains(response, 'EMISSÃO')
        self.assertContains(response, '18/05/2026')
        self.assertContains(response, 'LANÇAMENTO')
        self.assertContains(response, '20/05/2026')
        self.assertContains(response, 'value="pagamento_salvar"')
        self.assertContains(response, 'Salvar pagamento')
        self.assertContains(
            response, 'data-money-input autocomplete="off"', count=2
        )
        self.assertContains(response, 'name="valor_pago"', count=2)
        self.assertContains(response, 'inputmode="numeric"', count=2)
        self.assertNotContains(response, 'inputmode="decimal"')
        self.assertContains(response, 'payables-record-card')
        self.assertContains(response, '1-1 de 1 fornecedores exibidos')
        self.assertContains(response, 'id="payables-page"')
        self.assertContains(response, 'Priorizar, editar e excluir dados operacionais')
        self.assertEqual(api_get.call_args_list[0].kwargs['params']['page_size'], 20)

    @patch('core.views.api_get')
    def test_gestao_separa_contas_correntes_da_divida(self, api_get):
        api_get.return_value = self.payload()

        response = lazy_get(self.client, '/financeiro/contas-a-pagar/gestao/', details=True)

        self.assertContains(response, 'CONTAS CORRENTES')
        self.assertContains(response, '3 · VENCIDOS SEM ACORDOS')
        self.assertContains(response, '2 · ACORDOS')
        self.assertContains(response, 'Regra de decisão')
        self.assertNotContains(response, 'Análise gerencial do registro')
        self.assertContains(response, 'Títulos do fornecedor')
        self.assertContains(response, 'Página')
        self.assertEqual(api_get.call_args_list[0].kwargs['params']['page_size'], 20)

    @patch('core.views.api_get')
    def test_acompanhamento_exibe_operacao_do_card(self, api_get):
        api_get.return_value = self.payload()

        response = lazy_get(
            self.client, '/financeiro/contas-a-pagar/acompanhamento/', details=True
        )

        self.assertNotContains(response, 'Acompanhamento do registro')
        self.assertContains(response, 'Pagamentos informados')
        self.assertContains(
            response,
            'Consultar responsáveis, ações e negociações',
        )

    @patch('core.views.api_put')
    def test_operacao_salva_dados_complementares(self, api_put):
        response = self.client.post(
            '/financeiro/contas-a-pagar/operacao/',
            {
                'codigo_fornecedor': '10',
                'critico': '1',
                'pagamento_imediato': '100.000,00',
                'status': 'NEGOCIACAO',
                'responsavel': 'Ana',
            },
        )

        self.assertEqual(response.status_code, 302)
        api_put.assert_called_once()
        self.assertEqual(api_put.call_args.args[1]['pagamento_imediato'], 100000.0)

    @patch('core.views.api_post')
    def test_operacao_informa_pagamento_do_titulo(self, api_post):
        response = self.client.post(
            '/financeiro/contas-a-pagar/operacao/',
            {
                'form_action': 'pagamento_salvar',
                'codigo_fornecedor': '10',
                'codigo_parcela': '99',
                'data_pagamento': '2026-09-17',
                'valor_pago': '1.250,50',
                'banco': 'Banco Pronto',
                'agencia': '0001',
                'numero_conta': '12345-6',
                'observacao': 'Pagamento parcial',
            },
        )

        self.assertEqual(response.status_code, 302)
        api_post.assert_called_once_with(
            '/app_glosas/financeiro/contas-a-pagar/fornecedores/10'
            '/titulos/99/pagamentos',
            {
                'data_pagamento': '2026-09-17',
                'valor_pago': 1250.5,
                'banco': 'Banco Pronto',
                'agencia': '0001',
                'numero_conta': '12345-6',
                'observacao': 'Pagamento parcial',
            },
        )

    @patch('core.views.api_get')
    def test_filtro_entre_datas_e_enviado_para_api(self, api_get):
        api_get.return_value = self.payload()

        response = lazy_get(
            self.client,
            '/financeiro/contas-a-pagar/operacao/',
            {'data_inicio': '2026-06-01', 'data_fim': '2026-06-30'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="2026-06-01"')
        self.assertContains(response, 'value="2026-06-30"')
        self.assertContains(response, 'Período de vencimento aplicado')
        self.assertContains(response, '01/06/2026 a 30/06/2026')
        self.assertContains(response, 'DIVIDA VENCIDA')
        self.assertNotContains(response, 'TOTAL A PAGAR')
        self.assertEqual(
            api_get.call_args.kwargs['params']['data_inicio'],
            '2026-06-01',
        )

    @patch('core.views.api_patch')
    @patch('core.views.api_get')
    def test_administrativo_cadastra_fornecedor_critico(
        self, api_get, api_patch
    ):
        api_get.return_value = self.payload()
        response = self.client.get(
            '/administrativo/fornecedores-criticos/',
            {'q': 'Essencial'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Cadastro de criticidade')
        self.assertContains(response, 'Fornecedor Essencial')

        response = self.client.post(
            '/administrativo/fornecedores-criticos/',
            {'codigo_fornecedor': '10', 'critico': '1'},
        )

        self.assertEqual(response.status_code, 302)
        api_patch.assert_called_once_with(
            '/app_glosas/financeiro/contas-a-pagar/fornecedores/10/criticidade',
            {'critico': True},
        )


@override_settings(
    SPU_NOVNC_PASSWORD='vnc12345',
    SPU_RECAPTCHA_POLL_SECONDS=5,
)
class SpuRecaptchaModalTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 7,
            'nome': 'Usuário SPU',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    @patch('core.views.get_spu_recaptcha_status')
    def test_status_expõe_desafio_ao_usuario_logado(self, get_status):
        get_status.return_value = {
            'active': True,
            'challenge_id': 'desafio-123',
            'dag_id': 'extracao_processos_virtuais_spu',
            'task_id': 'carregar_processos',
            'started_at': '2026-08-24T08:00:00+00:00',
            'expires_at': '2099-08-24T08:30:00+00:00',
        }

        response = self.client.get('/automacao/spu/recaptcha/status/')

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['active'])
        self.assertTrue(payload['configured'])
        self.assertEqual(payload['challenge_id'], 'desafio-123')
        self.assertEqual(response['Cache-Control'], 'no-store, private')

    @patch('core.views.get_spu_recaptcha_status')
    def test_tela_conecta_sem_exibir_prompt_de_senha(self, get_status):
        get_status.return_value = {
            'active': True,
            'challenge_id': 'desafio-123',
        }

        response = self.client.get('/automacao/spu/recaptcha/tela/')

        self.assertEqual(response.status_code, 302)
        location = response['Location']
        self.assertIn('/automacao/spu/vnc/vnc.html?', location)
        self.assertIn('autoconnect=true', location)
        self.assertIn('path=automacao%2Fspu%2Fvnc%2Fwebsockify', location)
        self.assertIn('#password=vnc12345', location)
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')

    @patch('core.views.requests.get')
    def test_assets_novnc_passam_pelo_frontend_autenticado(self, get):
        upstream = Mock()
        upstream.content = b'export const client = true;'
        upstream.status_code = 200
        upstream.headers = {'Content-Type': 'text/javascript'}
        get.return_value = upstream

        response = self.client.get('/automacao/spu/vnc/app/ui.js')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'export const client = true;')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        get.assert_called_once()
        self.assertEqual(
            get.call_args.args[0],
            'http://spu-novnc:6080/app/ui.js',
        )
        upstream.close.assert_called_once_with()

    def test_rotas_do_modal_exigem_login(self):
        session = self.client.session
        session.flush()

        response = self.client.get('/automacao/spu/recaptcha/status/')

        self.assertRedirects(
            response,
            '/login/?next=%2Fautomacao%2Fspu%2Frecaptcha%2Fstatus%2F',
            fetch_redirect_response=False,
        )

    def test_template_base_contem_modal_minimizavel(self):
        template = (
            Path(__file__).resolve().parent.parent / 'templates' / 'base.html'
        ).read_text(encoding='utf-8')

        self.assertIn('id="spu-recaptcha-layer"', template)
        self.assertIn('id="spu-recaptcha-frame"', template)
        self.assertIn('Resolver reCAPTCHA do SPU', template)
        self.assertIn("window.setTimeout(poll, pollDelay)", template)

    def test_template_troca_textos_para_o_desafio_do_issec(self):
        template = (
            Path(__file__).resolve().parent.parent / 'templates' / 'base.html'
        ).read_text(encoding='utf-8')

        self.assertIn("'extracao_processos_portal_issec'", template)
        self.assertIn('clique em Acessar no portal ISSEC', template)
        self.assertIn('Conclua o desafio e clique em <strong>Entrar</strong> no SPU.', template)


class LoginFlowTests(TestCase):
    def test_renderiza_tela_de_login(self):
        response = self.client.get('/login/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Gestão de Glosas')
        self.assertContains(response, 'login-brand-slogan')
        self.assertContains(response, 'Hospital Prontocardio')
        self.assertIsNotNone(finders.find('img/roger.jpeg'))

    def test_redireciona_visitante_para_login(self):
        response = self.client.get('/')

        self.assertRedirects(
            response,
            '/login/?next=%2F',
            fetch_redirect_response=False,
        )

    def test_login_sem_barra_nao_e_tratado_como_tela_restrita(self):
        response = self.client.get('/login')

        self.assertRedirects(
            response,
            '/login/',
            status_code=301,
            fetch_redirect_response=False,
        )
        self.assertNotIn('acesso_negado', response.url)
        self.assertNotIn('next=', response.url)

    @patch('core.views.api_get')
    @patch('core.views.api_authenticate')
    def test_login_armazena_token_e_usuario(self, authenticate, api_get):
        authenticate.return_value = {
            'access_token': 'token-seguro',
            'token_type': 'Bearer',
        }
        api_get.return_value = {
            'id': 1,
            'nome': 'Usuário Teste',
            'email': 'usuario@teste.com',
        }

        response = self.client.post(
            '/login/',
            {
                'email': 'usuario@teste.com',
                'password': 'senha',
                'next': '/',
            },
        )

        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertEqual(
            self.client.session['api_access_token'],
            'token-seguro',
        )
        self.assertEqual(
            self.client.session['api_user']['nome'],
            'Usuário Teste',
        )
        api_get.assert_called_once_with('/usuarios/me', token='token-seguro')

    @patch('core.views.api_get')
    @patch('core.views.api_authenticate')
    def test_login_abre_primeira_tela_permitida_sem_alerta_falso(
        self,
        authenticate,
        api_get,
    ):
        authenticate.return_value = {
            'access_token': 'token-seguro',
            'token_type': 'Bearer',
        }
        api_get.return_value = {
            'id': 10,
            'nome': 'Solicitante',
            'email': 'solicitante@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': ['solicitar_nota'],
        }

        response = self.client.post(
            '/login/',
            {
                'email': 'solicitante@teste.com',
                'password': 'senha',
                'next': '/',
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/solicitacao-nota/',
            fetch_redirect_response=False,
        )
        self.assertNotIn('acesso_negado', response.url)

    @patch('core.views.api_get')
    @patch('core.views.api_authenticate')
    def test_login_nao_redireciona_para_tela_sem_permissao(
        self,
        authenticate,
        api_get,
    ):
        authenticate.return_value = {
            'access_token': 'token-seguro',
            'token_type': 'Bearer',
        }
        api_get.return_value = {
            'id': 10,
            'nome': 'Solicitante',
            'email': 'solicitante@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': ['solicitar_nota'],
        }

        response = self.client.post(
            '/login/',
            {
                'email': 'solicitante@teste.com',
                'password': 'senha',
                'next': '/acompanhamento/',
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/solicitacao-nota/',
            fetch_redirect_response=False,
        )
        self.assertNotIn('acesso_negado', response.url)

    @patch('core.views.api_get')
    @patch('core.views.api_authenticate')
    def test_login_remove_alerta_antigo_da_tela_permitida(
        self,
        authenticate,
        api_get,
    ):
        authenticate.return_value = {
            'access_token': 'token-seguro',
            'token_type': 'Bearer',
        }
        api_get.return_value = {
            'id': 10,
            'nome': 'Solicitante',
            'email': 'solicitante@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': ['solicitar_nota'],
        }

        response = self.client.post(
            '/login/',
            {
                'email': 'solicitante@teste.com',
                'password': 'senha',
                'next': (
                    '/requisicao/solicitacao-nota/'
                    '?acesso_negado=1&origem=login'
                ),
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/solicitacao-nota/?origem=login',
            fetch_redirect_response=False,
        )
        self.assertNotIn('acesso_negado', response.url)

    @patch('core.views.api_get')
    @patch('core.views.api_authenticate')
    def test_login_rejeita_redirecionamento_externo(self, authenticate, api_get):
        authenticate.return_value = {'access_token': 'token-seguro'}
        api_get.return_value = {
            'id': 1,
            'nome': 'Usuário Teste',
            'email': 'usuario@teste.com',
        }

        response = self.client.post(
            '/login/',
            {
                'email': 'usuario@teste.com',
                'password': 'senha',
                'next': 'https://site-malicioso.example',
            },
        )

        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_logout_limpa_sessao(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {'nome': 'Usuário Teste'}
        session.save()

        response = self.client.post('/logout/')

        self.assertRedirects(
            response,
            '/login/',
            fetch_redirect_response=False,
        )
        self.assertNotIn('api_access_token', self.client.session)

    @patch('core.views.api_post')
    def test_solicita_recuperacao_de_senha(self, api_post):
        response = self.client.post(
            '/esqueci-senha/', {'email': 'usuario@teste.com'}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Verifique seu e-mail')
        api_post.assert_called_once_with(
            '/autenticacao/esqueci-senha',
            {'email': 'usuario@teste.com'},
        )

    @patch('core.views.api_post')
    def test_redefine_senha_com_token(self, api_post):
        response = self.client.post(
            '/redefinir-senha/',
            {
                'token': 'token-seguro-com-tamanho-suficiente',
                'password': 'nova-senha-segura',
                'password_confirmation': 'nova-senha-segura',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Senha atualizada')
        api_post.assert_called_once()

    def test_rota_redefinicao_compativel_com_api(self):
        response = self.client.get(
            '/autenticacao/redefinir-senha/',
            {'token': 'token-seguro-com-tamanho-suficiente'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Crie uma nova senha')

    def test_bloqueia_gestao_de_acessos_para_usuario_comum(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'nome': 'Usuário',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

        response = self.client.get('/administrativo/acessos/')

        self.assertRedirects(
            response,
            '/?acesso_negado=1',
            fetch_redirect_response=False,
        )

    def test_bloqueia_url_e_oculta_menus_sem_permissao(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 7,
            'nome': 'Solicitante',
            'perfil': 'usuario',
            'telas_permitidas': ['solicitar_nota'],
        }
        session.save()

        response = self.client.get('/')

        self.assertRedirects(
            response,
            '/requisicao/solicitacao-nota/?acesso_negado=1',
            fetch_redirect_response=False,
        )
        response = self.client.get('/requisicao/solicitacao-nota/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Solicitar Nota')
        self.assertNotContains(
            response,
            '<span class="nav-label">Indicadores</span>',
        )
        self.assertNotContains(
            response,
            '<span class="nav-label">Financeiro</span>',
        )
        self.assertNotContains(
            response,
            '<span class="nav-label">Administrativo</span>',
        )

    @patch('core.middleware.api_get')
    def test_atualiza_permissoes_da_sessao_para_exibir_acompanhamento(
        self,
        api_get,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 7,
            'nome': 'Financeiro',
            'perfil': 'usuario',
            'telas_permitidas': [
                'solicitar_nota',
                'emissao_nfse',
            ],
        }
        session.save()
        api_get.return_value = {
            **session['api_user'],
            'telas_permitidas': [
                'solicitar_nota',
                'emissao_nfse',
                'acompanhamento_particular',
            ],
        }

        response = self.client.get('/requisicao/solicitacao-nota/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<span class="nav-label">Acompanhamento Particular</span>',
        )
        self.assertIn(
            'acompanhamento_particular',
            self.client.session['api_user']['telas_permitidas'],
        )
        api_get.assert_called_once_with(
            '/usuarios/me',
            token='token-seguro',
        )

    @patch('core.views.api_get_stream')
    def test_usuario_das_solicitacoes_visualiza_pdf_emitido(
        self,
        api_get_stream,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 7,
            'nome': 'Solicitante',
            'perfil': 'usuario',
            'telas_permitidas': ['solicitacoes_cadastradas'],
        }
        session.save()
        upstream = Mock()
        upstream.headers = {
            'Content-Type': 'application/pdf',
            'Content-Disposition': 'inline; filename="nfse-42.pdf"',
        }
        upstream.iter_content.return_value = [b'%PDF-1.4']
        api_get_stream.return_value = upstream

        response = self.client.get(
            '/requisicao/emissao-nfse/itens/42/pdf/?download=false'
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertNotIn('Location', response)
        self.assertEqual(
            b''.join(response.streaming_content),
            b'%PDF-1.4',
        )
        api_get_stream.assert_called_once_with(
            '/app_glosas/requisicoes/emissoes-nfse/itens/42/pdf',
            {'download': 'false'},
        )

    def test_permissao_do_pdf_nao_libera_tela_de_emissao(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 7,
            'nome': 'Solicitante',
            'perfil': 'usuario',
            'telas_permitidas': ['solicitacoes_cadastradas'],
        }
        session.save()

        response = self.client.get('/requisicao/emissao-nfse/')

        self.assertRedirects(
            response,
            '/requisicao/solicitacoes-cadastradas/?acesso_negado=1',
            fetch_redirect_response=False,
        )

    def test_usuario_sem_telas_recebe_orientacao(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 8,
            'nome': 'Sem acesso',
            'perfil': 'usuario',
            'telas_permitidas': [],
        }
        session.save()

        response = self.client.get('/')
        self.assertRedirects(
            response,
            '/acesso-negado/?acesso_negado=1',
            fetch_redirect_response=False,
        )
        response = self.client.get('/acesso-negado/')
        self.assertEqual(response.status_code, 403)
        self.assertContains(
            response,
            'Seu usuário ainda não possui telas liberadas.',
            status_code=403,
        )

    @patch('core.views.api_get')
    def test_ti_visualiza_cadastro_e_selecao_de_telas(self, api_get):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Administrador',
            'perfil': 'ti',
            'telas_permitidas': [],
        }
        session.save()
        api_get.return_value = {
            'usuarios': [
                {
                    'id': 9,
                    'nome': 'Usuário Financeiro',
                    'email': 'financeiro@teste.com',
                    'perfil': 'usuario',
                    'ativo': True,
                    'telas_permitidas': [
                        'conciliacao_manual',
                        'consultar_conciliacoes',
                    ],
                }
            ]
        }

        response = self.client.get('/administrativo/acessos/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Novo acesso')
        self.assertContains(response, 'Telas visíveis')
        self.assertContains(
            response,
            'access-permission-groups--create',
        )
        self.assertContains(
            response,
            'aria-label="Telas disponíveis para o novo usuário"',
        )
        self.assertContains(response, 'Criar acesso')
        self.assertContains(response, 'Fornecedores críticos')
        self.assertContains(response, 'value="fornecedores_criticos"')
        self.assertContains(
            response,
            'name="access-user-management"',
            count=1,
        )
        self.assertContains(response, 'Salvar telas visíveis')
        # O painel "Gerenciar" fecha sem salvar: botão ×, Esc e clique fora.
        self.assertContains(response, 'data-access-close aria-label="Fechar"')
        self.assertContains(response, "event.key === 'Escape'")
        self.assertContains(
            response, "if (!details.contains(event.target)) details.removeAttribute('open');"
        )
        self.assertContains(
            response,
            'value="conciliacao_manual"',
        )
        self.assertContains(response, 'Gestão de acessos')
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.access-admin-page {\n'
            '  display: grid;\n'
            '  flex: 1;',
            css,
        )
        self.assertIn('  overflow-y: auto;', css)

    @patch('core.views.api_patch')
    def test_ti_salva_telas_visiveis_do_usuario(self, api_patch):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Administrador',
            'perfil': 'ti',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

        response = self.client.post(
            '/administrativo/acessos/',
            {
                'action': 'permissions',
                'user_id': '9',
                'telas_permitidas': [
                    'indicadores',
                    'follow_up_solicitacoes',
                ],
            },
        )

        self.assertRedirects(
            response,
            '/administrativo/acessos/',
            fetch_redirect_response=False,
        )
        api_patch.assert_called_once_with(
            '/usuarios/9/permissoes',
            {
                'telas_permitidas': [
                    'indicadores',
                    'follow_up_solicitacoes',
                ]
            },
        )

    @patch('core.views.api_post')
    def test_somente_ti_cadastra_usuario_com_telas_marcadas(
        self,
        api_post,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Administrador',
            'perfil': 'ti',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

        response = self.client.post(
            '/administrativo/acessos/',
            {
                'action': 'create',
                'nome': 'Novo usuário',
                'email': 'novo@teste.com',
                'senha': 'senha-segura',
                'perfil': 'usuario',
                'telas_permitidas': [
                    'triagem',
                    'acompanhamento',
                ],
            },
        )

        self.assertRedirects(
            response,
            '/administrativo/acessos/',
            fetch_redirect_response=False,
        )
        api_post.assert_called_once_with(
            '/usuarios/',
            {
                'nome': 'Novo usuário',
                'email': 'novo@teste.com',
                'senha': 'senha-segura',
                'perfil': 'usuario',
                'telas_permitidas': [
                    'triagem',
                    'acompanhamento',
                ],
            },
        )

    @patch('core.views.api_get')
    @patch('core.middleware.api_get')
    def test_atualiza_sessao_antiga_e_exibe_gestao_de_acessos(
        self,
        middleware_api_get,
        view_api_get,
    ):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Administrador',
            'perfil': 'usuario',
        }
        session.save()
        middleware_api_get.return_value = {
            'id': 1,
            'nome': 'Administrador',
            'email': 'admin@teste.com',
            'perfil': 'ti',
            'ativo': True,
            'telas_permitidas': list(SCREEN_KEYS),
        }
        view_api_get.return_value = {'usuarios': []}

        response = self.client.get('/administrativo/acessos/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Novo acesso')
        self.assertEqual(self.client.session['api_user']['perfil'], 'ti')
        middleware_api_get.assert_called_once_with(
            '/usuarios/me',
            token='token-seguro',
        )


class FollowUpGlosasTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Núcleo de Glosas',
            'email': 'glosas@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    @patch('core.views.api_get')
    def test_guide_lot_filters_reach_api_and_detail(self, api_get):
        api_get.return_value = {'cards': [], 'total': 0}
        filters = {'nr_guia': '00123', 'numero_lote': '30700'}
        response = self.client.get('/follow-up-glosas/', filters)
        self.assertContains(response, 'name="nr_guia"')
        self.assertContains(response, 'name="numero_lote"')
        calls = [c for c in api_get.call_args_list if c.kwargs.get('params', {}).get('agrupar_por_processo')]
        self.assertEqual(calls[0].kwargs['params']['nr_guia'], '00123')
        self.assertEqual(response.context['pagination']['query']['numero_lote'], '30700')
        api_get.reset_mock()
        self.client.get('/follow-up-glosas/', {**filters, 'detalhar_processo': '2600033271', 'detalhar_remessa': '19848'})
        self.assertTrue(any(c.kwargs.get('params', {}).get('numero_lote') == '30700' for c in api_get.call_args_list))

    @patch('core.views.api_get')
    def test_detail_timeout_preserves_htmx_target_and_retry(self, api_get):
        from core.services import ApiError
        api_get.side_effect = ApiError('timeout', 504)
        for query, target in [
            ({'detalhar_processo': '2600033103', 'detalhar_remessa': '19697'}, 'cogestao-19697'),
            ({'detalhar_vinculo': '12'}, '12'),
        ]:
            response = self.client.get('/follow-up-glosas/', query, HTTP_HX_REQUEST='true')
            self.assertContains(response, f'id="follow-up-glosa-detail-{target}"')
            self.assertContains(response, 'Tentar novamente')
            self.assertNotContains(response, 'Nenhum processo com glosa')

    @patch('core.views.api_get')
    def test_detail_empty_then_retry_renders_patient(self, api_get):
        query = {'detalhar_processo': '2600033103', 'detalhar_remessa': '19697', 'detalhe_id': 'cogestao-19697-abcdef012345'}
        api_get.return_value = {'cards': [], 'total': 0}
        response = self.client.get('/follow-up-glosas/', query, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'id="follow-up-glosa-detail-cogestao-19697-abcdef012345"')
        self.assertContains(response, 'Tentar novamente')
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['cd_remessa'] = 19697
        card['processo']['numero_processo'] = '2600033103'
        api_get.return_value = payload
        with patch('core.views.get_cached_api_payload', return_value={'itens': []}):
            response = self.client.get('/follow-up-glosas/', query, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'id="follow-up-glosa-detail-cogestao-19697-abcdef012345"')
        self.assertContains(response, 'Maria da Silva')
        self.assertNotContains(response, 'Tentar novamente')

    def test_payload_preserva_identidade_da_linha_do_demonstrativo(self):
        payload = build_registro_glosa_payload(
            {
                'demonstrativo_id_registro': '  linha-303-48  ',
            }
        )

        self.assertEqual(
            payload['demonstrativo_id_registro'],
            'linha-303-48',
        )

    @patch('core.views.get_cached_api_payload', return_value={'itens': []})
    @patch('core.views.api_get')
    def test_modal_preserva_campos_originais_visiveis(self, api_get, cached):
        from html.parser import HTMLParser

        class Fields(HTMLParser):
            def __init__(self):
                super().__init__()
                self.inputs = []

            def handle_starttag(self, tag, attrs):
                if tag == 'input':
                    self.inputs.append(dict(attrs))

        api_get.return_value = self._api_payload()
        response = self.client.get('/follow-up-glosas/', {'detalhar_vinculo': '12'})
        self.assertContains(response, 'Processo original')
        parser = Fields()
        parser.feed(response.content.decode())
        for name in ('processo_controle_fatura_gab', 'data_glosa', 'dt_pagamento'):
            fields = [field for field in parser.inputs if field.get('name') == name
                      and 'form-control' in field.get('class', '')]
            self.assertTrue(fields, name)
            self.assertTrue(all(field.get('type') != 'hidden' for field in fields), name)
            if name == 'dt_pagamento':
                self.assertTrue(all('readonly' not in field for field in fields))
                self.assertTrue(all(field.get('x-model') == 'pagamentoTratado' for field in fields))
        self.assertEqual(
            build_registro_glosa_payload({'dt_pagamento': '2026-10-20'})['dt_pagamento'],
            '2026-10-20',
        )


    @patch('core.views.get_cached_api_payload', return_value={'itens': []})
    @patch('core.views.api_get')
    def test_grouped_glosa_submits_total_without_changing_display_value(self, api_get, cached):
        from html.parser import HTMLParser
        class Inputs(HTMLParser):
            def __init__(self):
                super().__init__()
                self.fields = {}
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'input' and attrs.get('name'):
                    self.fields[attrs['name']] = attrs.get('value', '')
        payload = self._api_payload()
        item = payload['cards'][0]['pacientes'][0]['itens'][0]
        item.update(vl_total_conta='3.23', valor_glosa='51.68', qt_lancamento='16', qtd_glosada='16')
        api_get.return_value = payload
        response = self.client.get('/follow-up-glosas/', {'detalhar_vinculo': '12'})
        parser = Inputs()
        parser.feed(response.content.decode())
        self.assertEqual(parser.fields['vl_total_conta'], '51.68')
        parser.fields.update(valor_glosado='51.68', qtd_glosada='16')
        sent = build_registro_glosa_payload(parser.fields)
        self.assertEqual(sent['valor'], 51.68)
        self.assertEqual(sent['valor_recursado'], 51.68)
        self.assertEqual(sent['qtd_registro'], 16)
        self.assertContains(response, 'R$ 3,23')
        self.assertContains(response, 'data-max-value="51.68"')
        self.assertEqual(item['vl_total_conta'], '3.23')

    def _api_payload(self):
        return {
            'cards': [
                {
                    'conciliacao_remessa_id': 12,
                    'cd_remessa': 987,
                    'numero_protocolo': '6094970',
                    'convenio': 'Convênio Teste',
                    'data_competencia': '2026-07-01',
                    'data_entrega': '2026-07-10',
                    'numero_nfse': 'NFS-5333',
                    'valor_remessa': '1000.00',
                    'valor_itens': '150.00',
                    'valor_glosado': '150.00',
                    'valor_glosa_pendente': '100.00',
                    'valor_total_tratado': '50.00',
                    'possui_recurso': True,
                    'processo': {
                        'numero_processo': 'CONC-12',
                        'data_abertura': '2026-07-09',
                        'status_processo': 'Em análise',
                        'motivo_finalizacao': None,
                    },
                    'recebimentos': [
                        {
                            'banco': 'Banco Teste',
                            'conta': '12345-6',
                            'codigo_agencia': '0001',
                            'empenho': 'EMPENHO-12.pdf',
                        }
                    ],
                    'fiscal': {
                        'numero_nfse': 'NFS-5333',
                        'valor_servicos': '1000.00',
                        'impostos': '50.00',
                        'valor_liquido_nfse': '950.00',
                        'data_emissao': '2026-07-10T12:30:00',
                    },
                    'pacientes': [
                        {
                            'codigo_paciente': 51,
                            'nm_paciente': 'Maria da Silva',
                            'valor_itens': '150.00',
                            'valor_glosado': '150.00',
                            'valor_total_tratado': '50.00',
                            'itens': [
                                {
                                    'cd_paciente': 51,
                                    'nm_paciente': 'Maria da Silva',
                                    'cd_remessa': 987,
                                    'cd_atendimento': 789,
                                    'cd_reg': 456,
                                    'cd_lancamento': 3,
                                    'demonstrativo_id_registro': (
                                        'linha-demonstrativo-15000'
                                    ),
                                    'cd_prestador': 4,
                                    'nm_prestador': 'Hospital Prontocardio',
                                    'cd_convenio': 5,
                                    'nm_convenio': 'Convênio Teste',
                                    'tp_atendimento': 'Internação',
                                    'cd_pro_fat': 'PROC-10',
                                    'cd_tuss': '1714',
                                    'codigo_servico': '1714',
                                    'numero_lote': 'LOTE-MAIDA-42',
                                    'cd_gru_pro': 10,
                                    'ds_gru_pro': 'Diagnóstico',
                                    'cd_gru_fat': 1,
                                    'ds_gru_fat': 'EXAMES E DIAGNÓSTICOS',
                                    'descricao': 'Procedimento analítico',
                                    'nr_guia': 'GUIA-20',
                                    'dt_atendimento': '2026-07-01T08:00:00',
                                    'dt_alta': '2026-07-03T10:00:00',
                                    'dt_lancamento': '2026-07-02T09:30:00',
                                    'qt_lancamento': '2.00',
                                    'vl_total_conta': '150.00',
                                    'valor_processado': '150.00',
                                    'valor_glosa': '150.00',
                                    'valor_liberado': '0.00',
                                    'valor_total_tratado': '50.00',
                                    'valor_pendente': '100.00',
                                    'motivo_glosa_codigo': '1714',
                                    'motivo_glosa_descricao': (
                                        'VALOR GLOSADO INDEVIDAMENTE'
                                    ),
                                    'criterios_correspondencia': [
                                        'competencia_tuss_carteira_valor'
                                    ],
                                    'registro_glosa': {
                                        'id': 71,
                                        'sn_ativo': 'true',
                                        'sn_glosado': 'true',
                                        'processo_controle_fatura_gab': 'CONC-12',
                                        'processo_recurso': None,
                                        'data_glosa': '2026-07-10',
                                        'motivo_glosa': '1714',
                                        'descricao_glosa': '',
                                        'qtd_recursado': None,
                                        'valor_recursado': None,
                                        'dt_recurso': None,
                                        'dt_pagamento': None,
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
            'total': 1,
            'quantidade_glosas': 1,
            'valor_total_glosado': '150.00',
            'valor_total_pendente': '100.00',
            'valor_total_tratado': '50.00',
            'valor_total_recursado': '40.00',
            'valor_total_acatado': '10.00',
            'limit': 10,
            'offset': 0,
        }

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_formulario_envia_identidade_da_linha_do_demonstrativo(
        self,
        api_get,
        get_cached_api_payload,
    ):
        api_get.return_value = self._api_payload()
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_vinculo': '12'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'name="demonstrativo_id_registro" '
            'value="linha-demonstrativo-15000"',
        )
        self.assertContains(response, 'name="numero_lote"')
        self.assertContains(
            response,
            r"loteRecusa: 'LOTE\u002DMAIDA\u002D42'",
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_item_legado_sem_numero_lote_renderiza_modal(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        item = payload['cards'][0]['pacientes'][0]['itens'][0]
        item.pop('numero_lote')
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_vinculo': '12'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="numero_lote"')
        self.assertContains(response, "loteRecusa: ''")

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_card_do_processo_exibe_acao_para_gerar_pdf_do_recurso(
        self,
        api_get,
        get_cached_api_payload,
    ):
        api_get.return_value = self._api_payload()
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get('/follow-up-glosas/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '>PDF</a>')
        self.assertContains(
            response,
            '/follow-up-glosas/recurso-pdf/?processo_original=CONC-12',
        )
        self.assertEqual(response.content.count(b'>PDF</a>'), 1)

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_pdf_do_recurso_leva_os_filtros_da_tela(
        self,
        api_get,
        get_cached_api_payload,
    ):
        api_get.return_value = self._api_payload()
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {'numero_protocolo': '6913698', 'paciente': 'José & Ana'},
        )

        self.assertContains(
            response,
            '?processo_original=CONC-12&amp;numero_protocolo=6913698'
            '&amp;paciente=Jos%C3%A9+%26+Ana"',
        )
        self.assertContains(response, 'somente com os itens filtrados')

    @patch('core.views.api_get_stream')
    def test_proxy_do_pdf_repassa_os_filtros(self, api_get_stream):
        upstream = Mock()
        upstream.headers = {}
        upstream.iter_content.return_value = [b'%PDF']
        api_get_stream.return_value = upstream

        self.client.get(
            '/follow-up-glosas/recurso-pdf/',
            {
                'processo_original': 'CONC-12',
                'numero_protocolo': '6913698',
                'paciente': ' ',
                'outro': 'x',
            },
        )

        self.assertEqual(
            api_get_stream.call_args.args[1],
            {
                'numero_protocolo': '6913698',
                'processo_original': 'CONC-12',
                'download': 'false',
            },
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_card_sem_recurso_nao_exibe_acao_de_pdf(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        payload['cards'][0]['possui_recurso'] = False
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get('/follow-up-glosas/')

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '>PDF</a>')

    @patch('core.views.api_get_stream')
    def test_proxy_entrega_pdf_do_recurso_autenticado(
        self,
        api_get_stream,
    ):
        upstream = Mock()
        upstream.headers = {
            'Content-Type': 'application/pdf',
            'Content-Disposition': (
                'inline; filename="recurso-glosa-CONC-12.pdf"'
            ),
            'Content-Length': '17',
        }
        upstream.iter_content.return_value = [b'%PDF-1.7\nrecurso']
        api_get_stream.return_value = upstream

        response = self.client.get(
            '/follow-up-glosas/recurso-pdf/',
            {'processo_original': 'CONC-12'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(
            b''.join(response.streaming_content),
            b'%PDF-1.7\nrecurso',
        )
        api_get_stream.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/'
            'glosas-pendentes/recurso.pdf',
            {
                'processo_original': 'CONC-12',
                'download': 'false',
            },
            timeout=120,
        )
        upstream.close.assert_called_once()

    @patch('core.views.api_get_stream')
    def test_pdf_do_recurso_exige_processo(self, api_get_stream):
        response = self.client.get('/follow-up-glosas/recurso-pdf/')

        self.assertEqual(response.status_code, 400)
        api_get_stream.assert_not_called()

    @patch('core.views.api_get_stream')
    def test_proxy_da_triagem_entrega_pdf_do_mesmo_gerador(
        self,
        api_get_stream,
    ):
        upstream = Mock()
        upstream.headers = {
            'Content-Type': 'application/pdf',
            'Content-Disposition': (
                'inline; filename="recurso-glosa-TRIAGEM-12.pdf"'
            ),
        }
        upstream.iter_content.return_value = [b'%PDF-1.7\ntriagem']
        api_get_stream.return_value = upstream

        response = self.client.get(
            '/conta-atendimento/recurso-pdf/',
            {'processo_original': 'TRIAGEM-12'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b''.join(response.streaming_content),
            b'%PDF-1.7\ntriagem',
        )
        api_get_stream.assert_called_once_with(
            '/app_glosas/glosas/recurso.pdf',
            {
                'processo_original': 'TRIAGEM-12',
                'processos_originais': None,
                'codigo_paciente': None,
                'download': 'false',
            },
        )
        upstream.close.assert_called_once()

    @patch('core.views.api_get_stream')
    def test_proxy_da_triagem_encaminha_pdf_unico_do_paciente(
        self,
        api_get_stream,
    ):
        upstream = Mock()
        upstream.headers = {'Content-Type': 'application/pdf'}
        upstream.iter_content.return_value = [b'%PDF-1.7\npaciente']
        api_get_stream.return_value = upstream

        response = self.client.get(
            '/conta-atendimento/recurso-pdf/',
            {
                'codigo_paciente': '77',
                'processos_originais': [
                    'PROC-1/2026',
                    'PROC-2/2026',
                ],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b''.join(response.streaming_content),
            b'%PDF-1.7\npaciente',
        )
        api_get_stream.assert_called_once_with(
            '/app_glosas/glosas/recurso.pdf',
            {
                'processo_original': None,
                'processos_originais': [
                    'PROC-1/2026',
                    'PROC-2/2026',
                ],
                'codigo_paciente': 77,
                'download': 'false',
            },
        )
        upstream.close.assert_called_once()

    def test_ordena_processos_e_remessas_por_competencia_decrescente(self):
        cards = [
            {
                'cd_remessa': 1,
                'data_competencia': '2026-04-01',
                'processo': {'numero_processo': 'P-ANTIGO'},
            },
            {
                'cd_remessa': 2,
                'data_competencia': '2026-05-01',
                'processo': {'numero_processo': 'P-RECENTE'},
            },
            {
                'cd_remessa': 3,
                'data_competencia': '2026-07-01',
                'processo': {'numero_processo': 'P-RECENTE'},
            },
        ]

        processos = group_follow_up_glosas_by_process(cards)

        self.assertEqual(
            [item['processo']['numero_processo'] for item in processos],
            ['P-RECENTE', 'P-ANTIGO'],
        )
        self.assertEqual(
            [item['cd_remessa'] for item in processos[0]['remessas']],
            [3, 2],
        )

    def test_nao_agrupa_remessas_analiticas_sem_processo(self):
        cards = [
            {
                'conciliacao_remessa_id': None,
                'cd_remessa': 24683,
                'processo': {'numero_processo': None},
            },
            {
                'conciliacao_remessa_id': None,
                'cd_remessa': 25226,
                'processo': {'numero_processo': None},
            },
        ]

        processos = group_follow_up_glosas_by_process(cards)

        self.assertEqual(len(processos), 2)
        self.assertEqual(
            [grupo['remessas'][0]['cd_remessa'] for grupo in processos],
            [24683, 25226],
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_listagem_carrega_detalhamento_somente_ao_expandir(
        self,
        api_get,
        get_cached_api_payload,
    ):
        api_get.return_value = self._api_payload()
        get_cached_api_payload.return_value = {
            'convenios': [
                {
                    'cd_convenio': 5,
                    'nm_convenio': 'Convênio Teste',
                },
            ],
            'itens': [
                {
                    'codigo_termo': '1016',
                    'termo': 'BENEFICIARIO COM ATENDIMENTO SUSPENSO',
                },
                {
                    'codigo_termo': '1305',
                    'termo': 'CONTA SEM ASSINATURA DO PACIENTE',
                },
            ]
        }

        response = self.client.get('/follow-up-glosas/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '#987')
        self.assertContains(response, 'name="processo_original"')
        self.assertContains(response, 'name="processo_recurso"')
        self.assertContains(response, 'name="paciente"')
        self.assertContains(response, 'name="cd_remessa"')
        self.assertContains(response, 'name="cd_atendimento"')
        self.assertContains(response, 'name="tipo_atendimento"')
        self.assertContains(
            response,
            'id="follow-up-glosa-convenio" '
            'name="convenio" class="form-select"',
        )
        self.assertContains(
            response,
            '<option value="Convênio Teste" >Convênio Teste</option>',
        )
        self.assertNotContains(response, 'name="q"')
        self.assertContains(
            response,
            'hx-get="/follow-up-glosas/?detalhar_vinculo=12&amp;detalhe_id=12"',
        )
        self.assertContains(response, 'hx-trigger="follow-up-load once"')
        self.assertContains(response, '>Expandir</button>')
        self.assertContains(response, '>Colapsar todos</button>')
        self.assertContains(response, '@expand-follow-up-level-1.window')
        self.assertContains(response, 'id="follow-up-page-select"')
        self.assertContains(response, '<option value="1" selected>1</option>')
        self.assertContains(response, '<span>de 1</span>')
        self.assertContains(response, 'Total recursado')
        self.assertContains(response, 'Total acatado')
        self.assertContains(response, 'R$ 40,00')
        self.assertContains(response, 'R$ 10,00')
        self.assertEqual(
            response.context['resumo']['valor_total_recursado'],
            40.0,
        )
        self.assertEqual(
            response.context['resumo']['valor_total_acatado'],
            10.0,
        )
        self.assertContains(
            response,
            'Carregando detalhamento da remessa...',
        )
        self.assertNotContains(response, 'Maria da Silva')
        self.assertEqual(response.context['cards'][0]['pacientes'], [])
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/glosas-pendentes',
            timeout=60,
            params={
                'limit': 10,
                'offset': 0,
                'incluir_detalhes': 'false',
                'agrupar_por_processo': 'true',
            },
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_card_cogestao_sem_demonstrativo_exibe_aviso(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = 'P249767/2026'
        card['processo']['status_processo'] = 'TRAMITANDO'
        card['pacientes'] = []
        card['possui_pendencia_associacao_manual'] = True
        payload['valor_total_tratado'] = '0.00'
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {
                'detalhar_processo': 'P249767/2026',
                'detalhar_remessa': '987',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'P249767/2026')
        self.assertContains(
            response,
            'Os dados do portal IPM ainda não estão vinculados '
            'a lançamentos do MV.',
        )
        self.assertContains(response, 'Abrir Associação Manual')
        self.assertContains(
            response,
            '/associacoes-remessas-ipm/?numero_processo=P249767/2026',
        )
        self.assertNotContains(response, 'detalhar_vinculo=')
        self.assertRegex(
            response.context['cards'][0]['detalhe_dom_id'],
            r'^cogestao-987-[0-9a-f]{12}$',
        )
        self.assertTrue(
            response.context['cards'][0]['detalhes_carregados']
        )
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/glosas-pendentes',
            timeout=60,
            params={
                'limit': 1,
                'offset': 0,
                'incluir_detalhes': 'true',
                'agrupar_por_processo': 'true',
                'processo_original': 'P249767/2026',
                'cd_remessa': 987,
            },
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_card_sem_pendencia_nao_oferece_associacao_manual(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = 'P142201/2026'
        card['pacientes'] = []
        card['possui_pendencia_associacao_manual'] = False
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {
                'detalhar_processo': 'P142201/2026',
                'detalhar_remessa': '987',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Não foram encontrados itens vinculados para esta remessa.',
        )
        self.assertNotContains(response, 'Abrir Associação Manual')

    def test_cards_da_mesma_remessa_em_processos_distintos_tem_ids_unicos(
        self,
    ):
        payload = self._api_payload()['cards'][0]
        primeiro = {
            **payload,
            'conciliacao_remessa_id': None,
            'processo': {
                **payload['processo'],
                'numero_processo': 'P142201/2026',
            },
        }
        segundo = {
            **payload,
            'conciliacao_remessa_id': None,
            'processo': {
                **payload['processo'],
                'numero_processo': 'P129288/2026',
            },
        }

        cards = prepare_follow_up_glosas_cards([primeiro, segundo])

        self.assertNotEqual(
            cards[0]['detalhe_dom_id'],
            cards[1]['detalhe_dom_id'],
        )
        self.assertTrue(cards[0]['detalhe_dom_id'].startswith('cogestao-987-'))
        self.assertTrue(cards[1]['detalhe_dom_id'].startswith('cogestao-987-'))

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_processo_original_provisorio_maida_fica_editavel(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        card = payload['cards'][0]
        card['processo']['numero_processo'] = 'MAIDA-33210'
        item = card['pacientes'][0]['itens'][0]
        item['registro_glosa']['processo_controle_fatura_gab'] = 'MAIDA-33210'
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/', {'detalhar_vinculo': '12'}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<input name="processo_controle_fatura_gab" value="" '
            'class="form-control" placeholder="Informe o processo do '
            'convênio" required>',
            html=False,
        )
        self.assertNotContains(response, 'value="MAIDA-33210"')

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_processo_original_real_continua_somente_leitura(
        self,
        api_get,
        get_cached_api_payload,
    ):
        api_get.return_value = self._api_payload()
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/', {'detalhar_vinculo': '12'}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<input name="processo_controle_fatura_gab" value="CONC-12" '
            'class="form-control form-control-readonly" readonly',
            html=False,
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_filtro_de_paciente_chega_ao_detalhe_do_card(
        self,
        api_get,
        get_cached_api_payload,
    ):
        # Ao expandir o card, o detalhe deve trazer só o paciente filtrado,
        # e não todos os pacientes da remessa.
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = 'P335842/2026'
        card['cd_remessa'] = 19257
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}
        filtros = {
            'paciente': 'PACIENTE TESTE',
            'cd_atendimento': '900001',
            'tipo_atendimento': 'Urgência',
        }

        response = self.client.get('/follow-up-glosas/', filtros)

        self.assertContains(
            response,
            'detalhar_remessa=19257&amp;detalhe_id=',
        )
        self.assertContains(
            response,
            '&amp;paciente=PACIENTE+TESTE&amp;cd_atendimento=900001'
            '&amp;tipo_atendimento=Urg%C3%AAncia"',
        )

        api_get.reset_mock()
        self.client.get(
            '/follow-up-glosas/',
            {
                **filtros,
                'detalhar_processo': 'P335842/2026',
                'detalhar_remessa': '19257',
            },
            HTTP_HX_REQUEST='true',
        )
        params = api_get.call_args_list[0].kwargs['params']
        self.assertEqual(params['incluir_detalhes'], 'true')
        self.assertEqual(params['processo_original'], 'P335842/2026')
        self.assertEqual(params['cd_remessa'], 19257)
        self.assertEqual(params['paciente'], 'PACIENTE TESTE')
        self.assertEqual(params['cd_atendimento'], '900001')
        self.assertEqual(params['tipo_atendimento'], 'Urgência')

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_card_cogestao_carrega_detalhes_por_processo_e_remessa(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = 'P058752/2026'
        card['cd_remessa'] = 16425
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get('/follow-up-glosas/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'hx-get="/follow-up-glosas/?detalhar_processo='
            'P058752/2026&amp;detalhar_remessa=16425&amp;detalhe_id=',
        )
        self.assertContains(response, 'Carregando detalhamento da remessa...')
        self.assertNotContains(response, 'Maria da Silva')
        self.assertEqual(response.context['cards'][0]['pacientes'], [])
        self.assertFalse(
            response.context['cards'][0]['detalhes_carregados']
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_cards_levam_totais_da_remessa_para_corrigir_ao_abrir(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = 'P341651/2026'
        card['cd_remessa'] = 19540
        card['valor_total_recursado'] = '40.00'
        card['valor_total_acatado'] = '10.00'
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get('/follow-up-glosas/')

        self.assertContains(response, 'data-total-glosado="150.00"')
        self.assertContains(response, 'data-total-tratado="50.00"')
        self.assertContains(response, 'data-total-pendente="100.00"')
        self.assertContains(response, 'data-total-recursado="40.00"')
        self.assertContains(response, 'data-total-acatado="10.00"')
        self.assertContains(response, 'data-glosa-summary-glosado')
        self.assertContains(response, 'data-glosa-summary-pending')
        self.assertContains(response, 'data-follow-up-total="tratado"', count=2)
        self.assertContains(response, 'window.syncFollowUpTotals')
        # Na listagem o detalhe ainda não veio: nada a sincronizar.
        self.assertNotContains(response, 'data-follow-up-fresh-totals\n')

        api_get.reset_mock()
        card['valor_total_tratado'] = '65.37'
        card['valor_glosa_pendente'] = '84.63'
        card['valor_total_recursado'] = '55.37'
        card['valor_total_acatado'] = None
        api_get.return_value = payload
        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_processo': 'P341651/2026', 'detalhar_remessa': '19540'},
            HTTP_HX_REQUEST='true',
        )

        html = response.content.decode()
        inicio = html.index('id="follow-up-glosa-detail-')
        detalhe = html[inicio:html.index('>', inicio)]
        self.assertIn('data-follow-up-fresh-totals', detalhe)
        self.assertIn('data-total-tratado="65.37"', detalhe)
        self.assertIn('data-total-pendente="84.63"', detalhe)
        self.assertIn('data-total-recursado="55.37"', detalhe)
        self.assertIn('data-total-acatado=""', detalhe)

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_processo_aberto_preserva_detalhes_do_demonstrativo(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = 'P249767/2026'
        card['processo']['status_processo'] = 'TRAMITANDO'
        item = card['pacientes'][0]['itens'][0]
        item['registro_glosa'] = None
        item['registro_recusa'] = None
        item['registro_acato'] = None
        item['tratativa_disponivel'] = True
        item['data_glosa'] = '2026-05-10'
        item['dt_pagamento'] = None
        item['valor_limite_tratativa'] = '25.00'
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {
                'detalhar_processo': 'P249767/2026',
                'detalhar_remessa': '987',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'P249767/2026')
        self.assertContains(response, 'Maria da Silva')
        self.assertNotContains(
            response,
            'Os dados do portal IPM ainda não estão vinculados '
            'a lançamentos do MV.',
        )
        self.assertContains(response, '>+Recursar</button>')
        self.assertContains(response, '>+Acatar</button>')
        self.assertContains(
            response,
            '<th class="account-col-label-qtd">QTD. ITEM</th>',
            html=True,
        )
        self.assertContains(
            response,
            '<td class="cell-mono cell-center">2</td>',
            html=True,
        )
        self.assertContains(
            response,
            'name="processo_controle_fatura_gab" value="P249767/2026"',
        )
        self.assertContains(
            response,
            'name="data_glosa" value="2026-05-10"',
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_pagina_dois_renderiza_item_sem_processo_e_sem_registro(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        payload['total'] = 11
        payload['offset'] = 10
        card = payload['cards'][0]
        card['conciliacao_remessa_id'] = None
        card['processo']['numero_processo'] = None
        item = card['pacientes'][0]['itens'][0]
        item['registro_glosa'] = None
        item['registro_recusa'] = None
        item['registro_acato'] = None
        item['tratativa_disponivel'] = True
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get('/follow-up-glosas/?page=2')

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'name="processo_controle_fatura_gab" value=""',
        )
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/glosas-pendentes',
            timeout=60,
            params={
                'limit': 10,
                'offset': 10,
                'incluir_detalhes': 'false',
                'agrupar_por_processo': 'true',
            },
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_agrupa_remessas_do_mesmo_processo_e_totaliza_itens_no_cabecalho(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        segunda_remessa = {
            **payload['cards'][0],
            'conciliacao_remessa_id': 13,
            'cd_remessa': 988,
            'numero_nfse': 'NFS-5444',
            'valor_remessa': '2000.00',
            'valor_itens': '75.00',
            'valor_glosado': '25.00',
            'valor_glosa_pendente': '15.00',
            'valor_total_tratado': '10.00',
            'pacientes': [],
        }
        payload['cards'].append(segunda_remessa)
        payload['total'] = 1
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get('/follow-up-glosas/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['processos']), 1)
        processo = response.context['processos'][0]
        self.assertEqual(processo['processo']['numero_processo'], 'CONC-12')
        self.assertEqual(processo['total_remessas'], 2)
        self.assertEqual(processo['valor_total'], 225.0)
        self.assertEqual(processo['valor_glosado'], 175.0)
        self.assertEqual(processo['valor_total_tratado'], 60.0)
        self.assertEqual(processo['valor_glosa_pendente'], 115.0)
        cabecalho = response.content.decode().split(
            'class="follow-up-glosa-card-header"',
            1,
        )[1].split('</div>', 1)[0]
        rotulos = (
            'PROCESSO',
            'CONVÊNIO',
            'COMP. PROD.',
            'DT. ABERTURA',
            'STATUS',
            'VALOR TOTAL',
            'VALOR GLOSADO',
            'VALOR TRATADO',
            'VALOR PENDENTE',
        )
        self.assertEqual(
            [cabecalho.index(rotulo) for rotulo in rotulos],
            sorted(cabecalho.index(rotulo) for rotulo in rotulos),
        )
        self.assertContains(response, '#987')
        self.assertContains(response, '#988')
        self.assertContains(
            response,
            '<small>COMP. PROD.</small><strong>07/2026</strong>',
            html=True,
        )
        self.assertContains(
            response,
            '<small>DT. ABERTURA</small><strong>09/07/2026</strong>',
            html=True,
        )
        self.assertContains(
            response,
            '<small>STATUS</small><strong>Em análise</strong>',
            html=True,
        )
        self.assertContains(response, 'R$ 225,00')
        self.assertContains(response, 'R$ 175,00')
        self.assertContains(response, 'R$ 60,00')
        self.assertContains(response, 'R$ 115,00')
        self.assertContains(response, 'VALOR TRATADO')
        self.assertContains(response, 'VALOR PENDENTE')

    def test_lista_follow_up_preserva_altura_natural_dos_cards(self):
        css = Path(finders.find('css/app.css')).read_text()

        self.assertIn(
            '.follow-up-glosa-list {\n  display: block;\n}',
            css,
        )
        self.assertIn(
            '.follow-up-glosa-card {\n  margin-bottom: 12px;',
            css,
        )

        base_template = Path(
            finders.find('css/app.css')
        ).parent.parent.parent / 'templates' / 'base.html'
        self.assertIn(
            '?v=20261103-protocolo-petro',
            base_template.read_text(),
        )

    def test_filtros_follow_up_compactos_em_duas_linhas(self):
        css = Path(finders.find('css/app.css')).read_text()
        bloco = css[css.index('/* Follow-Up: compact filters'):css.index('/* Triagem: filtros ordenados')]

        self.assertIn('grid-template-columns: repeat(7, minmax(0, 1fr));', bloco)
        self.assertIn('height: 32px;', bloco)
        self.assertIn('.follow-up-glosa-page .filter-actions {\n  grid-column: span 3;', bloco)

    def test_cards_follow_up_compactos_somente_na_tela(self):
        css = Path(finders.find('css/app.css')).read_text()
        bloco = css[css.index('/* Follow-Up: compact record cards'):]
        template = (Path(finders.find('css/app.css')).parent.parent.parent / 'templates' / 'follow_up_glosas.html').read_text()

        self.assertIn('results-summary-panel follow-up-glosa-results', template)
        self.assertIn('.follow-up-glosa-results .follow-up-glosa-card {\n  margin-bottom: 6px;', bloco)
        self.assertIn('.follow-up-glosa-results .account-table td {\n  padding: 4px 6px;', bloco)

    def test_pagina_follow_up_compacta_somente_na_tela(self):
        css = Path(finders.find('css/app.css')).read_text()
        bloco = css[css.index('/* Follow-Up: compact page chrome'):]
        template = (Path(finders.find('css/app.css')).parent.parent.parent / 'templates' / 'follow_up_glosas.html').read_text()

        self.assertIn('{% block content_class %}follow-up-compact{% endblock %}', template)
        self.assertIn('.content.follow-up-compact {\n  padding: 8px 14px;', bloco)
        self.assertIn('.follow-up-compact .result-total {\n  min-height: 34px;', bloco)

    def test_lista_follow_up_reserva_coluna_fixa_para_pdf(self):
        css = Path(finders.find('css/app.css')).read_text()

        self.assertIn(
            'grid-template-columns: minmax(0, 1fr) 64px;',
            css,
        )
        self.assertIn(
            '.follow-up-glosa-pdf-slot {\n'
            '  display: flex;\n'
            '  width: 64px;\n'
            '  min-width: 64px;',
            css,
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_paginacao_preserva_filtro_e_exibe_navegacao_superior_e_inferior(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        payload.update({'total': 25, 'limit': 10, 'offset': 10})
        api_get.return_value = payload
        get_cached_api_payload.return_value = {
            'itens': [
                {
                    'codigo_termo': '1016',
                    'termo': 'BENEFICIARIO COM ATENDIMENTO SUSPENSO',
                },
                {
                    'codigo_termo': '1305',
                    'termo': 'CONTA SEM ASSINATURA DO PACIENTE',
                },
            ]
        }

        response = self.client.get(
            '/follow-up-glosas/',
            {
                'processo_original': 'CONC-12',
                'processo_recurso': 'REC-71',
                'numero_protocolo': '5028418',
                'paciente': 'Maria',
                'cd_remessa': '987',
                'convenio': 'IPM',
                'cd_atendimento': '789',
                'tipo_atendimento': 'Internação',
                'page': '2',
            },
        )

        self.assertEqual(response.status_code, 200)
        pagination = response.context['pagination']
        query = (
            'processo_original=CONC-12&processo_recurso=REC-71&'
            'numero_protocolo=5028418&convenio=IPM&paciente=Maria&'
            'cd_remessa=987&'
            'cd_atendimento=789&tipo_atendimento=Interna%C3%A7%C3%A3o'
        )
        self.assertEqual(pagination['previous_url'], f'?{query}&page=1')
        self.assertEqual(pagination['next_url'], f'?{query}&page=3')
        self.assertContains(response, '<option value="2" selected>2</option>')
        self.assertContains(
            response,
            '<option value="IPM" selected>IPM</option>',
        )
        self.assertContains(
            response,
            'name="numero_protocolo" value="5028418"',
        )
        self.assertContains(response, 'Página 2 de 3')
        escaped_query = query.replace('&', '&amp;')
        self.assertContains(
            response,
            f'href="?{escaped_query}&amp;page=1"',
            count=2,
        )
        self.assertContains(
            response,
            f'href="?{escaped_query}&amp;page=3"',
            count=2,
        )
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/glosas-pendentes',
            timeout=60,
            params={
                'limit': 10,
                'offset': 10,
                'incluir_detalhes': 'false',
                'agrupar_por_processo': 'true',
                'processo_original': 'CONC-12',
                'processo_recurso': 'REC-71',
                'numero_protocolo': '5028418',
                'paciente': 'Maria',
                'cd_remessa': '987',
                'convenio': 'IPM',
                'cd_atendimento': '789',
                'tipo_atendimento': 'Internação',
            },
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_renderiza_remessa_pacientes_itens_e_menu(
        self,
        api_get,
        get_cached_api_payload,
    ):
        api_get.return_value = self._api_payload()
        get_cached_api_payload.return_value = {
            'itens': [
                {
                    'codigo_termo': '1016',
                    'termo': 'BENEFICIARIO COM ATENDIMENTO SUSPENSO',
                },
                {
                    'codigo_termo': '1305',
                    'termo': 'CONTA SEM ASSINATURA DO PACIENTE',
                },
            ]
        }

        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_vinculo': '12'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<span class="nav-label">Núcleo Gestor de Glosas</span>',
        )
        for hidden_menu in (
            'Glosas',
            'Remessas',
            'Recebimentos',
        ):
            self.assertNotContains(
                response,
                f'<span class="nav-label">{hidden_menu}</span>',
            )
        self.assertContains(
            response,
            '<span class="nav-label">Recursos</span>',
        )
        css = Path(finders.find('css/app.css')).read_text()
        nav_group_rule = css.split('.nav-group-toggle {', 1)[1].split(
            '}',
            1,
        )[0]
        self.assertIn('text-transform: none;', nav_group_rule)
        self.assertNotIn('text-transform: uppercase;', nav_group_rule)
        self.assertIn('font-family: inherit;', nav_group_rule)
        self.assertIn('font-size: inherit;', nav_group_rule)
        self.assertIn('font-weight: 400;', nav_group_rule)
        content = response.content.decode()
        self.assertLess(
            content.index('Follow-Up de Glosas'),
            content.index('title="Triagem"'),
        )
        for expected in (
            'REMESSA',
            'PROTOCOLO TRUE',
            '6094970',
            'COMPETÊNCIA',
            '07/2026',
            '#987',
            'CONVÊNIO',
            'Convênio Teste',
            'PROCESSO',
            'VALOR GLOSADO',
            'R$ 150,00',
            'TOTAL TRATADO',
            'R$ 50,00',
            'Maria da Silva',
            'Procedimento analítico',
            'CÓD. ATENDIMENTO',
            'DT. ATENDIMENTO',
            'DT. ALTA',
            'TIPO ATENDIMENTO',
            'EXAMES E DIAGNÓSTICOS',
            'CÓD. ITEM',
            'VALOR PROCESSADO',
            'VALOR LIBERADO',
            'Motivo da glosa',
            'VALOR GLOSADO INDEVIDAMENTE',
            'Processo original',
            'Qtd item',
            'Valor item',
            'Qtd glosada',
            'Valor glosado',
            'Recursar selecionados',
            'Acatar selecionados',
            'Descrição dos registros selecionados',
            '+Recursar',
            '+Acatar',
            'follow-up-glosa-records-scroll',
            '<template x-if="patientOpen">',
        ):
            self.assertContains(response, expected)
        self.assertNotContains(response, 'GRUPO DO PROCEDIMENTO ·')
        for removed_detail in (
            'Dados do Processo',
            'Dados do Recebimento',
            'Dados Fiscais',
            'EMPENHO-12.pdf',
            'Valor líquido NFS-e',
        ):
            self.assertNotContains(response, removed_detail)
        self.assertContains(
            response,
            'name="registros_selecionados"',
            count=1,
        )
        self.assertContains(response, '<span>Selecionar</span>', count=1)
        self.assertNotContains(response, 'Selecionar para tratar')
        self.assertNotContains(response, 'atdOpen')
        remessa_header = content.split(
            'class="follow-up-glosa-remessa-header"',
            1,
        )[1].split('</div>', 1)[0]
        remessa_rotulos = (
            'REMESSA',
            'PROTOCOLO TRUE',
            'COMPETÊNCIA',
            'VALOR TOTAL',
            'VALOR GLOSADO',
            'VALOR TRATADO',
            'TOTAL PENDENTE',
        )
        self.assertEqual(
            [remessa_header.index(rotulo) for rotulo in remessa_rotulos],
            sorted(remessa_header.index(rotulo) for rotulo in remessa_rotulos),
        )
        self.assertIn(
            '<small>VALOR TOTAL</small><strong>R$ 150,00</strong>',
            remessa_header,
        )
        self.assertNotIn('NFS-E', remessa_header)
        self.assertNotIn('R$ 1.000,00', remessa_header)
        paciente_header = content.split(
            'class="follow-up-glosa-patient-header"',
            1,
        )[1].split('</div>', 1)[0]
        paciente_rotulos = (
            'PACIENTE',
            'CÓD. ATENDIMENTO',
            'TIPO ATENDIMENTO',
            'DT. ATENDIMENTO',
            'DT. ALTA',
        )
        self.assertEqual(
            [paciente_header.index(rotulo) for rotulo in paciente_rotulos],
            sorted(
                paciente_header.index(rotulo)
                for rotulo in paciente_rotulos
            ),
        )
        self.assertIn('cell-mono">1714</td>', content)
        self.assertContains(
            response,
            'class="col-valor follow-up-glosa-value-heading"',
            count=2,
        )
        self.assertContains(
            response,
            'value="1714 - VALOR GLOSADO INDEVIDAMENTE" readonly',
        )
        self.assertNotContains(
            response,
            '<textarea class="form-control form-control-readonly"',
        )
        self.assertContains(
            response,
            "editingExisting ? 'Salvar alterações' : "
            "(modal === 'acatar' ? 'Registrar acato' : 'Registrar recurso')",
        )
        self.assertNotContains(response, 'list="tiss-motivo-options"')
        self.assertContains(
            response,
            'Processo / N Controle / N Fatura / N GAB (Processo Original)',
        )
        self.assertContains(response, '<label>Data da glosa')
        self.assertContains(response, '<label>Dt pagamento')
        self.assertContains(
            response,
            'name="processo_controle_fatura_gab" value="CONC-12"',
        )
        self.assertContains(
            response,
            'name="data_glosa" value="2026-07-10"',
        )
        self.assertContains(
            response,
            'name="dt_pagamento" value="2026-07-10"',
        )
        self.assertContains(
            response,
            'name="qt_lancamento" value="2.00"',
        )
        self.assertContains(
            response,
            'name="vl_total_conta" value="150.00"',
        )
        self.assertContains(response, 'data-max-quantity="2.00"')
        self.assertContains(response, 'data-max-value="150.00"')
        paciente = response.context['cards'][0]['pacientes'][0]
        atendimentos_paciente = response.context['cards'][0][
            'atendimentos_paciente'
        ]
        self.assertEqual(paciente['total_atendimentos'], 1)
        self.assertEqual(len(atendimentos_paciente), 1)
        self.assertEqual(atendimentos_paciente[0]['nm_paciente'], 'Maria da Silva')
        self.assertEqual(atendimentos_paciente[0]['cd_atendimento'], 789)
        self.assertEqual(paciente['atendimentos'][0]['total_grupos'], 1)
        self.assertEqual(
            paciente['atendimentos'][0]['grupos_procedimento'][0][
                'cd_gru_fat'
            ],
            1,
        )
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/glosas-pendentes',
            timeout=60,
            params={
                'limit': 1,
                'offset': 0,
                'incluir_detalhes': 'true',
                'conciliacao_remessa_id': 12,
            },
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_separa_cards_por_atendimento_e_codigo_item_tem_fallback(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        paciente = payload['cards'][0]['pacientes'][0]
        item_original = paciente['itens'][0]
        segundo_item = {
            **item_original,
            'cd_atendimento': 790,
            'cd_pro_fat': 'PROC-20',
            'cd_tuss': '',
            'codigo_servico': '',
            'descricao': 'Procedimento sem código TUSS',
            'dt_atendimento': '2026-07-05T08:00:00',
            'dt_alta': '2026-07-06T10:00:00',
            'tp_atendimento': 'Urgência',
            'cd_gru_fat': 2,
            'ds_gru_fat': 'PROCEDIMENTOS CLÍNICOS',
            'registro_glosa': {
                **item_original['registro_glosa'],
                'id': 72,
            },
        }
        paciente['itens'].append(segundo_item)
        paciente['valor_itens'] = '300.00'
        payload['cards'][0]['valor_itens'] = '300.00'
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_vinculo': '12'},
        )

        self.assertEqual(response.status_code, 200)
        agrupamentos = response.context['cards'][0][
            'atendimentos_paciente'
        ]
        self.assertEqual(len(agrupamentos), 2)
        self.assertEqual(
            [item['cd_atendimento'] for item in agrupamentos],
            [789, 790],
        )
        self.assertEqual(
            agrupamentos[1]['dt_atendimento_formatada'],
            '05/07/2026',
        )
        self.assertEqual(agrupamentos[1]['dt_alta_formatada'], '06/07/2026')
        self.assertEqual(agrupamentos[1]['tp_atendimento'], 'Urgência')
        codigos = [
            item['codigo_item']
            for atendimento in agrupamentos
            for grupo in atendimento['grupos_procedimento']
            for item in grupo['itens']
        ]
        self.assertEqual(codigos, ['1714', 'PROC-20'])
        self.assertContains(response, 'PROCEDIMENTOS CLÍNICOS')
        self.assertContains(response, 'cell-mono">PROC-20</td>')

    @patch('core.views.api_put')
    def test_recursar_sem_processo_atualiza_registro_analitico(self, api_put):
        api_put.return_value = {'id': 71, 'sn_glosado': 'true'}
        response = self.client.post(
            '/follow-up-glosas/',
            {
                'registro_glosa_id': '71',
                'cd_paciente': '51',
                'nm_paciente': 'Maria da Silva',
                'cd_remessa': '987',
                'cd_atendimento': '789',
                'cd_reg': '456',
                'cd_lancamento': '3',
                'cd_prestador': '4',
                'nm_prestador': 'Hospital Prontocardio',
                'cd_convenio': '5',
                'nm_convenio': 'Convênio Teste',
                'tp_atendimento': 'Internação',
                'cd_pro_fat': 'PROC-10',
                'cd_gru_pro': '10',
                'ds_gru_pro': 'Diagnóstico',
                'cd_gru_fat': '1',
                'ds_gru_fat': 'EXAMES E DIAGNÓSTICOS',
                'descricao': 'Procedimento analítico',
                'nr_guia': 'GUIA-20',
                'dt_atendimento': '2026-07-01T08:00:00',
                'dt_alta': '2026-07-03T10:00:00',
                'dt_lancamento': '2026-07-02T09:30:00',
                'qt_lancamento': '2',
                'vl_total_conta': '150.00',
                'sn_glosado': 'true',
                'processo_controle_fatura_gab': 'CONC-12',
                'data_glosa': '2026-07-10',
                'dt_pagamento': '2026-07-10',
                'motivo_glosa': '1016 - Motivo TISS',
                'cd_tuss': '1714',
                'dt_recurso': '2026-07-11',
                'qtd_glosada': '1.00',
                'valor_glosado': 'R$ 75,00',
                'descricao_glosa': 'Recurso enviado',
                'form_action': 'salvar',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            response.content,
            {
                'ok': True,
                'message': 'Recurso registrado no Follow-Up de Glosas.',
                'tag': 'success',
                'payload': {'id': 71, 'sn_glosado': 'true'},
            },
        )
        path, payload = api_put.call_args.args
        self.assertTrue(path.endswith('/71'))
        self.assertEqual(payload['processo_controle_fatura_gab'], 'CONC-12')
        self.assertEqual(payload['data_glosa'], '2026-07-10')
        self.assertEqual(payload['dt_pagamento'], '2026-07-10')
        self.assertEqual(payload['descricao_item'], 'Procedimento analítico')
        self.assertEqual(payload['cd_gru_pro'], 10)
        self.assertEqual(payload['ds_gru_pro'], 'Diagnóstico')
        self.assertEqual(payload['cd_gru_fat'], 1)
        self.assertEqual(payload['ds_gru_fat'], 'EXAMES E DIAGNÓSTICOS')
        self.assertEqual(payload['cd_tuss'], '1714')
        self.assertEqual(payload['motivo_glosa'], '1016')
        self.assertIsNone(payload['processo_recurso'])
        self.assertEqual(payload['valor_recursado'], 75.0)

    @patch('core.views.api_put')
    def test_registra_recurso_em_varios_itens_do_mesmo_paciente(
        self,
        api_put,
    ):
        api_put.side_effect = [
            {'id': 101, 'sn_glosado': 'true'},
            {'id': 102, 'sn_glosado': 'true'},
        ]
        base = {
            'cd_paciente': '51',
            'nm_paciente': 'Maria da Silva',
            'cd_remessa': '987',
            'cd_atendimento': '789',
            'cd_prestador': '4',
            'nm_prestador': 'Hospital Prontocardio',
            'cd_convenio': '5',
            'nm_convenio': 'Convênio Teste',
            'tp_atendimento': 'Internação',
            'cd_pro_fat': 'PROC-10',
            'nr_guia': 'GUIA-20',
            'dt_atendimento': '2026-07-01T08:00:00',
            'qt_lancamento': '1',
            'sn_glosado': 'true',
            'processo_controle_fatura_gab': 'CONC-12',
            'data_glosa': '2026-07-10',
            'motivo_glosa': '1714',
        }
        itens = [
            {
                **base,
                'registro_glosa_id': '81',
                'cd_reg': '456',
                'cd_lancamento': '3',
                'demonstrativo_id_registro': 'linha-1',
                'descricao': 'Primeiro procedimento',
                'vl_total_conta': '10.50',
                'qtd_glosada': '1.00',
                'valor_glosado': '2.50',
            },
            {
                **base,
                'registro_glosa_id': '82',
                'cd_reg': '457',
                'cd_lancamento': '4',
                'demonstrativo_id_registro': 'linha-2',
                'descricao': 'Segundo procedimento',
                'vl_total_conta': '20.00',
                'qtd_glosada': '2.00',
                'qt_lancamento': '2',
                'valor_glosado': '4.75',
            },
        ]

        response = self.client.post(
            '/follow-up-glosas/',
            {
                'itens_selecionados': json.dumps(itens),
                'sn_glosado': 'true',
                'dt_recurso': '2026-07-11',
                'processo_recurso': 'REC-COMUM-99',
                'descricao_glosa': 'Justificativa compartilhada',
                'form_action': 'salvar',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(api_put.call_count, 2)
        self.assertEqual(
            [call.args[0] for call in api_put.call_args_list],
            [
                f'{settings.API_REGISTRO_GLOSA_PATH}/81',
                f'{settings.API_REGISTRO_GLOSA_PATH}/82',
            ],
        )
        payloads = [call.args[1] for call in api_put.call_args_list]
        self.assertEqual(
            [payload['qtd_recursado'] for payload in payloads],
            [1, 2],
        )
        self.assertEqual(
            [payload['valor_recursado'] for payload in payloads],
            [2.5, 4.75],
        )
        self.assertEqual(
            {payload['descricao_glosa'] for payload in payloads},
            {'Justificativa compartilhada'},
        )
        self.assertEqual(
            {payload['dt_recurso'] for payload in payloads},
            {'2026-07-11'},
        )
        self.assertEqual(
            {payload['processo_recurso'] for payload in payloads},
            {'REC-COMUM-99'},
        )
        self.assertEqual(
            [payload['descricao_item'] for payload in payloads],
            ['Primeiro procedimento', 'Segundo procedimento'],
        )
        self.assertEqual(
            response.json()['message'],
            '2 itens recursados no Follow-Up de Glosas.',
        )

    @patch('core.views.api_post')
    def test_registra_acato_multiplo_em_novos_itens(self, api_post):
        api_post.side_effect = [
            {'id': 201, 'sn_glosado': 'not'},
            {'id': 202, 'sn_glosado': 'not'},
        ]
        itens = [
            {
                'cd_paciente': '51',
                'nm_paciente': 'Maria da Silva',
                'cd_remessa': '987',
                'cd_atendimento': '789',
                'cd_reg': str(conta),
                'cd_lancamento': str(lancamento),
                'cd_prestador': '4',
                'cd_convenio': '5',
                'tp_atendimento': 'Internação',
                'cd_pro_fat': 'PROC-10',
                'nm_convenio': 'Convênio Teste',
                'nm_prestador': 'Hospital Prontocardio',
                'nr_guia': 'GUIA-20',
                'dt_atendimento': '2026-07-01T08:00:00',
                'qt_lancamento': '1',
                'vl_total_conta': valor,
                'processo_controle_fatura_gab': 'CONC-12',
                'data_glosa': '2026-07-10',
                'motivo_glosa': motivo,
                'qtd_glosada': '1.00',
                'valor_glosado': valor,
                'descricao': f'Item {lancamento}',
            }
            for conta, lancamento, motivo, valor in (
                (456, 3, '1714', '2.50'),
                (457, 4, '1305', '4.75'),
            )
        ]

        response = self.client.post(
            '/follow-up-glosas/',
            {
                'itens_selecionados': json.dumps(itens),
                'sn_glosado': 'not',
                'dt_recurso': '2026-07-11',
                'descricao_glosa': 'Acato conjunto',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(api_post.call_count, 2)
        self.assertEqual(
            [call.args[1]['motivo_glosa'] for call in api_post.call_args_list],
            ['1714', '1305'],
        )
        self.assertTrue(all(
            call.args[1]['sn_glosado'] == 'not'
            for call in api_post.call_args_list
        ))
        self.assertEqual(
            {call.args[1]['descricao_glosa'] for call in api_post.call_args_list},
            {'Acato conjunto'},
        )
        self.assertEqual(
            {call.args[1]['dt_recurso'] for call in api_post.call_args_list},
            {'2026-07-11'},
        )
        self.assertEqual(
            response.json()['message'],
            '2 itens acatados no Follow-Up de Glosas.',
        )

    @patch('core.views.api_post')
    def test_selecao_multipla_rejeita_itens_de_pacientes_diferentes(
        self,
        api_post,
    ):
        response = self.client.post(
            '/follow-up-glosas/',
            {
                'itens_selecionados': json.dumps([
                    {'cd_paciente': '1', 'nm_paciente': 'Paciente A'},
                    {'cd_paciente': '2', 'nm_paciente': 'Paciente B'},
                ]),
                'sn_glosado': 'not',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('único paciente', response.json()['message'])
        api_post.assert_not_called()

    @patch('core.views.api_put')
    def test_selecao_multipla_valida_todos_os_itens_antes_de_gravar(
        self,
        api_put,
    ):
        itens = [
            {
                'cd_paciente': '51',
                'nm_paciente': 'Maria da Silva',
                'registro_glosa_id': str(registro_id),
                'qtd_glosada': quantidade,
                'valor_glosado': '2.50',
            }
            for registro_id, quantidade in ((81, '1'), (82, ''))
        ]

        response = self.client.post(
            '/follow-up-glosas/',
            {
                'itens_selecionados': json.dumps(itens),
                'sn_glosado': 'true',
                'dt_recurso': '2026-07-11',
                'descricao_glosa': 'Justificativa compartilhada',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('quantidade glosada válida', response.json()['message'])
        api_put.assert_not_called()

    @patch('core.views.api_put')
    def test_acatar_registra_tratamento_no_item_existente(self, api_put):
        api_put.return_value = {'id': 72, 'sn_glosado': 'not'}

        response = self.client.post(
            '/follow-up-glosas/',
            {
                'registro_glosa_id': '71',
                'sn_glosado': 'not',
                'motivo_glosa': '1714',
                'dt_recurso': '2026-07-11',
                'qtd_glosada': '1',
                'valor_glosado': 'R$ 25,00',
                'descricao_glosa': 'Valor acatado pelo hospital',
                'form_action': 'salvar',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            response.content,
            {
                'ok': True,
                'message': 'Valor acatado no Follow-Up de Glosas.',
                'tag': 'warning',
                'payload': {'id': 72, 'sn_glosado': 'not'},
            },
        )
        path, payload = api_put.call_args.args
        self.assertTrue(path.endswith('/71'))
        self.assertEqual(payload['sn_glosado'], 'not')
        self.assertEqual(payload['motivo_glosa'], '1714')
        self.assertEqual(payload['qtd_recursado'], 1)
        self.assertEqual(payload['valor_recursado'], 25.0)

    @patch('core.views.api_delete')
    def test_excluir_tratamento_desfaz_registro_existente(self, api_delete):
        response = self.client.post(
            '/follow-up-glosas/',
            {
                'registro_glosa_id': '72',
                'form_action': 'desfazer',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            response.content,
            {
                'ok': True,
                'message': 'Tratamento desfeito no Follow-Up de Glosas.',
                'tag': 'warning',
                'payload': None,
            },
        )
        api_delete.assert_called_once()
        self.assertTrue(api_delete.call_args.args[0].endswith('/72'))

    def _registro_do_item(self, payload):
        return payload['cards'][0]['pacientes'][0]['itens'][0][
            'registro_glosa'
        ]

    @patch('core.views.get_cached_api_payload', return_value={'itens': []})
    @patch('core.views.api_get')
    def test_excluir_todos_so_aparece_com_recursos_ou_acatos(
        self, api_get, _termos
    ):
        api_get.return_value = self._api_payload()
        response = self.client.get(
            '/follow-up-glosas/', {'detalhar_vinculo': '12'}
        )
        self.assertContains(response, 'Recursar selecionados')
        self.assertNotContains(response, 'excluir_todos_recursos')
        self.assertNotContains(response, 'excluir_todos_acatos')

        payload = self._api_payload()
        self._registro_do_item(payload)['dt_recurso'] = '2026-07-20'
        api_get.return_value = payload
        cache.clear()
        response = self.client.get(
            '/follow-up-glosas/', {'detalhar_vinculo': '12'}
        )
        self.assertContains(response, 'Excluir todos os recursos (1)')
        self.assertContains(
            response, '<input type="hidden" name="ids_recursos" value="71">'
        )
        self.assertContains(response, 'data-recarregar-apos-ok="true"')
        self.assertNotContains(response, 'excluir_todos_acatos')

        payload = self._api_payload()
        registro = self._registro_do_item(payload)
        registro.update(dt_recurso='2026-07-20', sn_glosado='not')
        api_get.return_value = payload
        cache.clear()
        response = self.client.get(
            '/follow-up-glosas/', {'detalhar_vinculo': '12'}
        )
        self.assertContains(response, 'Excluir todos os acatos (1)')
        self.assertContains(
            response, '<input type="hidden" name="ids_acatos" value="71">'
        )
        self.assertNotContains(response, 'excluir_todos_recursos')

    @patch('core.views.api_post')
    def test_excluir_todos_os_recursos_chama_a_api_em_lote(self, api_post):
        api_post.return_value = {'tipo': 'recurso', 'excluidos': 2}
        response = self.client.post(
            '/follow-up-glosas/',
            {
                'form_action': 'excluir_todos_recursos',
                'ids_recursos': ['72', '73', '72'],
                'ids_acatos': ['90'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        path, payload = api_post.call_args.args
        self.assertTrue(path.endswith('/glosas/excluir-em-lote'))
        self.assertEqual(payload, {'ids': [72, 73], 'tipo': 'recurso'})

    @patch('core.views.api_post')
    def test_excluir_todos_os_acatos_mostra_erro_da_api(self, api_post):
        api_post.side_effect = ApiError(
            'Registros que nao sao acato: [5]. Atualize a tela e tente de novo.'
        )
        response = self.client.post(
            '/follow-up-glosas/',
            {'form_action': 'excluir_todos_acatos', 'ids_acatos': ['5']},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('Falha ao excluir os acatos', response.json()['message'])
        self.assertEqual(
            api_post.call_args.args[1], {'ids': [5], 'tipo': 'acato'}
        )

    @patch('core.views.api_post')
    def test_excluir_todos_sem_ids_nao_chama_a_api(self, api_post):
        response = self.client.post(
            '/follow-up-glosas/',
            {'form_action': 'excluir_todos_recursos'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 400)
        api_post.assert_not_called()

    @patch('core.views.api_post')
    def test_excluir_acatos_selecionados_usa_so_os_marcados(self, api_post):
        api_post.return_value = {'tipo': 'acato', 'excluidos': 1}
        response = self.client.post(
            '/follow-up-glosas/',
            {
                'form_action': 'excluir_acatos_selecionados',
                'ids_acatos': ['90', '91'],
                'ids_acatos_selecionados': ['91', '91'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn('dos itens selecionados', response.json()['message'])
        self.assertEqual(
            api_post.call_args.args[1], {'ids': [91], 'tipo': 'acato'}
        )

    @patch('core.views.api_post')
    def test_excluir_selecionados_sem_marcados_nao_chama_a_api(self, api_post):
        response = self.client.post(
            '/follow-up-glosas/',
            {'form_action': 'excluir_recursos_selecionados', 'ids_recursos': ['72']},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(
            'Não há recursos dos itens selecionados', response.json()['message']
        )
        api_post.assert_not_called()

    def test_botoes_de_excluir_selecionados_seguem_a_selecao(self):
        tela = (
            Path(settings.BASE_DIR) / 'templates' / 'follow_up_glosas.html'
        ).read_text()
        for trecho in (
            'value="excluir_recursos_selecionados"',
            'value="excluir_acatos_selecionados"',
            'name="ids_recursos_selecionados"',
            'name="ids_acatos_selecionados"',
            "x-show=\"!selectedForms.length\"",
            "selectedIds(tipo) {",
        ):
            self.assertIn(trecho, tela)

    def test_confirmacao_propria_e_recarga_apos_excluir_todos(self):
        layout = (Path(settings.BASE_DIR) / 'templates' / 'base.html').read_text()
        self.assertIn(
            "state.message = confirmMessage || (action === 'desfazer'", layout
        )
        self.assertIn(
            "if (form?.dataset.recarregarAposOk === 'true')", layout
        )

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_modal_nao_reutiliza_valor_ao_trocar_tipo_de_tratativa(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        registro = payload['cards'][0]['pacientes'][0]['itens'][0][
            'registro_glosa'
        ]
        registro.update(
            {
                'processo_recurso': 'REC-71',
                'dt_recurso': '2026-07-11',
                'qtd_recursado': '1.00',
                'valor_recursado': '75.00',
                'motivo_glosa': '3021 - MOTIVO DO RECURSO',
                'sn_glosado': 'true',
            }
        )
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_vinculo': '12'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "registroRecusaId: '71'")
        self.assertContains(response, "registroAcatoId: ''")
        self.assertContains(response, "valorRecusado: 'R$ 75,00'")
        self.assertContains(response, "valorAcatado: ''")
        item_context = response.context['cards'][0]['pacientes'][0][
            'itens'
        ][0]
        self.assertEqual(
            item_context['registro_recusa']['motivo_glosa'],
            '3021 - MOTIVO DO RECURSO',
        )
        self.assertFalse(
            item_context['registro_acato'].get('motivo_glosa')
        )
        self.assertContains(response, "motivoAcato: ''")
        self.assertContains(response, "@click=\"openTreatment('acatar')\"")
        self.assertContains(response, 'x-model="qtdTratada"')
        self.assertContains(
            response,
            "this.valorTratado = acato ? "
            "this.valorAcatado : this.valorRecusado;",
        )
        self.assertContains(
            response,
            "this.motivoTratado = (acato ? "
            "this.motivoAcato : this.motivoRecusa) || this.motivoOrigem;",
        )
        self.assertNotContains(response, ':required="modal !== \'acatar\'"')

    @patch('core.views.get_cached_api_payload')
    @patch('core.views.api_get')
    def test_item_pendente_nao_aparece_como_recurso_salvo(
        self,
        api_get,
        get_cached_api_payload,
    ):
        payload = self._api_payload()
        api_get.return_value = payload
        get_cached_api_payload.return_value = {'itens': []}

        response = self.client.get(
            '/follow-up-glosas/',
            {'detalhar_vinculo': '12'},
        )

        self.assertEqual(response.status_code, 200)
        item_context = response.context['cards'][0]['pacientes'][0][
            'itens'
        ][0]
        self.assertFalse(item_context['registro_recusa'].get('id'))
        self.assertContains(response, "registroRecusaId: ''")
        self.assertNotContains(
            response,
            'class="btn-glosar btn-glosar--filled"',
        )


class RecursosProcessosTests(TestCase):
    def setUp(self):
        cache.clear()
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Núcleo de Glosas',
            'email': 'glosas@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    def _api_payload(self):
        return FollowUpGlosasTests._api_payload(self)

    def test_cabecalho_clicavel_nao_sublinha_os_dados_do_processo(self):
        css = Path(finders.find('css/app.css')).read_text()

        self.assertIn(
            '.follow-up-glosa-card-header:hover {\n'
            '  background: #f4f9fb;\n'
            '  text-decoration: none;\n'
            '}',
            css,
        )

    @patch('core.views.api_get')
    def test_renderiza_recursos_por_processo_com_cards_e_itens(self, api_get):
        api_get.return_value = {
            'processos': [{
                'processo_original': 'CONC-12',
                'processo_recurso': 'REC-99',
                'detalhes_carregados': True,
                'cards': self._api_payload()['cards'],
            }],
            'total': 1,
            'quantidade_com_processo_recurso': 1,
            'quantidade_sem_processo_recurso': 0,
        }

        response = self.client.get('/recursos/', {'periodo': '07/2026'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'REC-99')
        self.assertContains(response, 'Maria da Silva')
        self.assertContains(response, 'EXAMES E DIAGNÓSTICOS')
        self.assertContains(response, 'Procedimento analítico')
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/'
            'recursos-processos',
            {
                'periodo': '07/2026',
                'limit': 10,
                'offset': 0,
            },
            timeout=60,
        )

    @patch('core.views.api_get')
    def test_limpar_reutiliza_listagem_recente(self, api_get):
        api_get.return_value = {
            'processos': [],
            'total': 0,
            'quantidade_com_processo_recurso': 0,
            'quantidade_sem_processo_recurso': 0,
        }

        primeira = self.client.get('/recursos/')
        segunda = self.client.get('/recursos/')

        self.assertEqual(primeira.status_code, 200)
        self.assertEqual(segunda.status_code, 200)
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/'
            'recursos-processos',
            {'limit': 10, 'offset': 0},
            timeout=60,
        )

    @patch('core.views.api_put')
    def test_salva_processo_recurso_uma_vez_por_processo(self, api_put):
        response = self.client.post('/recursos/', {
            'processo_original': 'CONC-12',
            'processo_recurso': 'REC-99',
        })

        self.assertRedirects(
            response,
            '/recursos/',
            fetch_redirect_response=False,
        )
        api_put.assert_called_once_with(
            '/app_glosas/financeiro/conciliacao-faturamento/'
            'recursos-processos',
            {
                'processo_original': 'CONC-12',
                'processo_recurso': 'REC-99',
            },
        )


class AssociacoesRemessasIpmTests(TestCase):
    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Núcleo de Glosas',
            'email': 'glosas@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    @patch('core.views.api_get')
    def test_renderiza_selecao_de_glosa_e_item_oracle(self, api_get):
        api_get.return_value = {
            'total': 1,
            'limit': 10,
            'offset': 0,
            'resumo': {
                'processos_pendentes': 1,
                'nrs_pendentes': 1,
                'associacoes_realizadas': 0,
                'remessas_disponiveis': 1,
            },
            'processos': [
                {
                    'numero_processo': 'P123/2026',
                    'competencia_producao': '05/2026',
                    'data_abertura': '2026-06-01',
                    'convenio': 'IPM',
                    'status': 'FINALIZADO',
                    'valor_protocolado': '1000.00',
                    'valor_aprovado': '900.00',
                    'valor_glosado': '100.00',
                    'nrs': [
                        {
                            'nr': 'NR-100',
                            'valor_protocolado': '1000.00',
                            'valor_aprovado': '900.00',
                            'valor_glosado': '100.00',
                            'associacoes_itens': 0,
                            'registros_pendentes': [
                                {
                                    'id_registro': 'registro-1',
                                    'data_realizacao': '2026-05-20',
                                    'numero_guia_senha': '389690',
                                    'codigo_beneficiario': '1106530000',
                                    'codigo_servico': '90222377',
                                    'codigo_glosa': '1714',
                                    'valor_processado': '10.95',
                                    'valor_glosa': '0.88',
                                    'correspondencia_unica': True,
                                    'correspondencias_oracle': [
                                        {
                                            'cd_remessa': 16425,
                                            'conta': 343332,
                                            'cd_lancamento': 9,
                                            'cd_atendimento': 279139,
                                            'cd_paciente': 107036,
                                            'nm_paciente': (
                                                'PHABYANE FRANCA RIBEIRO'
                                            ),
                                            'nr_guia': '363150',
                                            'cd_senha': '389690',
                                            'nr_carteira': '1106530000',
                                            'cd_pro_fat': '90222377',
                                            'cd_tuss': '',
                                            'descricao': (
                                                'CLORETO SODIO 0,9% '
                                                'BOLS C/100ML'
                                            ),
                                            'dt_atendimento': '2025-12-21',
                                            'dt_lancamento': '2025-12-21',
                                            'valor_item': '10.95',
                                        }
                                    ],
                                }
                            ],
                            'associacoes': [],
                            'remessas': [
                                {
                                    'cd_remessa': 16040,
                                    'competencia': '05/2026',
                                    'nm_convenio': 'IPM',
                                    'valor_total': '1000.00',
                                    'associacao_id': None,
                                    'indicada_pelo_portal': True,
                                }
                            ],
                        }
                    ],
                }
            ],
        }

        response = self.client.get('/associacoes-remessas-ipm/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1>Associação Manual</h1>')
        self.assertNotContains(response, 'Associações de Remessas IPM')
        self.assertContains(response, 'P123/2026')
        self.assertNotContains(response, '#16040')
        self.assertContains(response, 'Confirmar associação')
        self.assertContains(response, '<small>NR</small>')
        self.assertContains(response, 'NR-100')
        self.assertContains(response, 'Associação de itens')
        self.assertContains(response, 'Item pendente')
        self.assertContains(response, '389690')
        self.assertContains(response, '90222377')
        self.assertContains(response, 'R$ 0,88')
        self.assertContains(response, 'Escolha o lançamento MV')
        self.assertContains(response, 'PHABYANE FRANCA RIBEIRO')
        self.assertContains(response, '>343332</strong>')
        self.assertContains(response, '>9</strong>')
        self.assertContains(response, '#16425')
        self.assertContains(response, 'Comparação entre portal IPM e MV')
        self.assertContains(response, '>Guia</strong>')
        self.assertNotContains(response, 'GUIA / SENHA')
        self.assertNotContains(response, 'Guia / senha')
        self.assertNotContains(response, 'Guia 363150')
        self.assertContains(response, '>363150 · Senha 389690</span>')
        self.assertNotContains(response, 'Oracle')
        self.assertContains(response, 'Beneficiário / carteira')
        self.assertContains(response, '4 de 5 critérios coincidem')
        self.assertContains(response, 'Coincide', count=4)
        self.assertContains(response, 'Diverge', count=1)
        self.assertContains(
            response,
            'Combinação segura de dados assistenciais e financeiros',
        )
        self.assertContains(response, 'name="confirmar_origem"')
        self.assertContains(
            response,
            'name="alvo" value="16425|343332|9"',
        )
        self.assertContains(response, 'Processos pendentes')
        self.assertContains(response, 'NRs pendentes')
        self.assertContains(response, 'Associações realizadas')
        self.assertContains(response, 'Remessas disponíveis')
        self.assertContains(response, '>Expandir</button>')
        self.assertContains(response, '>Colapsar todos</button>')
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-remessas-ipm',
            params={'limit': 5, 'offset': 0},
            timeout=120,
        )
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn('content--natural-scroll', response.content.decode())
        self.assertIn(
            '.content.content--natural-scroll {\n'
            '  overflow-x: hidden;\n'
            '  overflow-y: auto;',
            css,
        )
        self.assertIn(
            '.results-summary-panel.ipm-association-page {\n'
            '  display: flex;\n'
            '  flex: 0 0 auto;',
            css,
        )
        self.assertIn(
            '.ipm-association-list {\n'
            '  flex: 0 0 auto;\n'
            '  min-height: auto;\n'
            '  align-content: start;\n'
            '  grid-auto-rows: max-content;\n'
            '  padding-right: 0;\n'
            '  overflow-x: hidden;\n'
            '  overflow-y: visible;',
            css,
        )
        self.assertIn(
            '@media (min-width: 1201px) and (max-height: 1100px)',
            css,
        )
        self.assertIn(
            '.association-detail-panel .association-source-card {\n'
            '    grid-template-columns: minmax(185px, 0.22fr) minmax(0, 1fr);',
            css,
        )
        self.assertIn(
            'grid-template-columns: repeat(5, minmax(100px, 1fr)) '
            'repeat(2, minmax(90px, 0.8fr));',
            css,
        )
        self.assertIn(
            '.association-detail-panel .association-comparison__row {\n'
            '    font-size: 11px;',
            css,
        )

    @patch('core.views.api_get')
    def test_oferece_lancamento_da_mesma_guia_com_codigo_divergente(
        self, api_get
    ):
        api_get.return_value = {
            'total': 1,
            'limit': 5,
            'offset': 0,
            'processos': [
                {
                    'numero_processo': 'P000001/2026',
                    'competencia_producao': '07/2026',
                    'convenio': 'IPM',
                    'nrs': [
                        {
                            'nr': '7000001',
                            'associacoes_itens': 0,
                            'registros_pendentes': [
                                {
                                    'id_registro': 'registro-divergente',
                                    'data_realizacao': '2026-07-01',
                                    'numero_guia_senha': '700001',
                                    'codigo_beneficiario': '1000000001',
                                    'codigo_servico': '998320762',
                                    'codigo_glosa': '1707',
                                    'valor_processado': '0.78',
                                    'valor_glosa': '0.78',
                                    'correspondencias_oracle': [
                                        {
                                            'cd_remessa': 19001,
                                            'conta': 400001,
                                            'cd_lancamento': 7,
                                            'cd_atendimento': 900001,
                                            'nm_paciente': 'PACIENTE TESTE',
                                            'nr_guia': '700001',
                                            'nr_carteira': '1000000001',
                                            'cd_pro_fat': '79167772',
                                            'cd_tuss': '99830762',
                                            'descricao': 'SERINGA TESTE',
                                            'dt_atendimento': '2026-07-01',
                                            'dt_lancamento': '2026-07-01',
                                            'valor_item': '0.78',
                                            'criterio_correspondencia': (
                                                'guia_carteira_'
                                                'conferencia_manual'
                                            ),
                                        }
                                    ],
                                }
                            ],
                            'associacoes': [],
                            'remessas': [],
                        }
                    ],
                }
            ],
        }

        response = self.client.get('/associacoes-remessas-ipm/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Escolha o lançamento MV')
        self.assertContains(response, 'name="alvo" value="19001|400001|7"')
        self.assertContains(response, '4 de 5 critérios coincidem')
        self.assertContains(
            response,
            'Mesma guia/senha e carteira; procedimento a conferir',
        )
        self.assertContains(response, 'association-review-warning')

    @patch('core.views.api_get')
    def test_pagina_processos_preservando_filtros(self, api_get):
        api_get.return_value = {
            'total': 21,
            'limit': 5,
            'offset': 5,
            'processos': [
                {
                    'numero_processo': 'P456/2026',
                    'competencia_producao': '06/2026',
                    'nrs': [],
                }
            ],
        }

        response = self.client.get(
            '/associacoes-remessas-ipm/',
            {'page': 2, 'competencia': '06/2026'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '6-6 de 21 processos exibidos')
        self.assertContains(response, 'Página 2 de 5')
        api_get.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-remessas-ipm',
            params={
                'competencia': '06/2026',
                'limit': 5,
                'offset': 5,
            },
            timeout=120,
        )

    @patch('core.views.api_post')
    def test_associa_item_glosado_ao_lancamento_oracle(self, api_post):
        response = self.client.post(
            '/associacoes-remessas-ipm/',
            {
                'acao': 'associar',
                'glosa_id_registro': 'registro-1',
                'alvo': '16425|343332|9',
                'confirmar_origem': '1',
            },
        )

        self.assertEqual(response.status_code, 302)
        api_post.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-itens-ipm',
            {
                'glosa_id_registro': 'registro-1',
                'cd_remessa': 16425,
                'conta': 343332,
                'cd_lancamento': 9,
            },
        )

    @patch('core.views.api_put')
    def test_edita_associacao(self, api_put):
        response = self.client.post(
            '/associacoes-remessas-ipm/',
            {
                'acao': 'editar',
                'associacao_id': '9',
                'glosa_id_registro': 'registro-1',
                'alvo': '16426|343333|10',
            },
        )

        self.assertEqual(response.status_code, 302)
        api_put.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-itens-ipm/9',
            {
                'cd_remessa': 16426,
                'conta': 343333,
                'cd_lancamento': 10,
            },
        )

    @patch('core.views.api_delete')
    def test_exclui_associacao(self, api_delete):
        response = self.client.post(
            '/associacoes-remessas-ipm/',
            {'acao': 'excluir', 'associacao_id': '9'},
        )

        self.assertEqual(response.status_code, 302)
        api_delete.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-itens-ipm/9'
        )


class ConciliacaoFaturamentoTests(TestCase):
    def setUp(self):
        cache.clear()
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Financeiro',
            'email': 'financeiro@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    def test_monta_payload_com_remessa_e_notas(self):
        payload = build_conciliacao_faturamento_payload(
            {
                'cd_remessa': '10',
                'processo_recebimento': ' PROC-1 ',
                'notas_json': (
                    '[{"nfse_row_hash": "hash-1", '
                    '"valor_liquido_nfse": "100.00", '
                    '"sn_glosado": false, "valor_glosado": "20.00", '
                    '"valor_impostos": "5.00", '
                    '"data_previsao_recebimento": "2026-08-10"}]'
                ),
            }
        )

        self.assertEqual(payload['cd_remessa'], 10)
        self.assertEqual(payload['processo_recebimento'], 'PROC-1')
        self.assertEqual(payload['notas'][0]['nfse_row_hash'], 'hash-1')
        self.assertEqual(payload['notas'][0]['valor_alocado'], '100.00')
        self.assertEqual(payload['notas'][0]['valor_impostos'], '5.00')
        self.assertTrue(payload['notas'][0]['sn_glosado'])
        self.assertNotIn('valor_liquido_nfse', payload['notas'][0])

    def test_impede_valor_liquido_zerado(self):
        with self.assertRaisesRegex(
            ValueError,
            'valor líquido conciliado da NFS-e deve ser maior que zero',
        ):
            build_conciliacao_faturamento_payload(
                {
                    'cd_remessa': '10',
                    'processo_recebimento': 'PROC-1',
                    'notas_json': (
                        '[{"nfse_row_hash": "hash-1", '
                        '"valor_liquido_nfse": "0.00", '
                        '"valor_glosado": "20.00"}]'
                    ),
                }
            )

    @patch('core.views.api_get')
    def test_renderiza_remessas_pendentes_e_menu_financeiro(self, api_get):
        def resposta(path, params=None):
            if path.endswith('/remessas'):
                return {
                    'remessas': [
                        {
                            'cd_remessa': 987,
                            'data_competencia': '2026-07-01',
                            'convenio': 'Convênio Teste',
                            'cnpj_convenio': '12345678000190',
                            'valor_remessa': '120.00',
                            'valor_conciliado': '80.00',
                            'valor_acatado': '0.00',
                            'valor_nao_conciliado': '40.00',
                            'valor_recurso_disponivel': '20.00',
                            'valor_disponivel_conciliacao': '20.00',
                            'processo_recebimento': 'PROC-987',
                            'historico': [
                                {
                                    'numero_nfse': '12345',
                                    'data_emissao': '2026-07-10T10:00:00',
                                    'valor_alocado': '80.00',
                                    'valor_glosado': '20.00',
                                    'data_previsao_recebimento': '2026-08-10',
                                    'data_recebimento': None,
                                }
                            ],
                        }
                    ],
                    'total': 250,
                    'valor_total_conciliado': '98765.43',
                    'valor_total_nao_conciliado': '123456.78',
                    'limit': 25,
                    'offset': 0,
                }
            if path.endswith('/convenios'):
                return {
                    'convenios': [
                        {
                            'cd_convenio': 5,
                            'nm_convenio': 'Convênio Teste',
                        },
                    ],
                }
            return {'contas': []}

        api_get.side_effect = resposta

        response = self.client.get(
            '/financeiro/conciliacao-fiscal-faturamento/'
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertContains(response, 'Conciliação Manual')
        self.assertNotContains(
            response,
            'Conciliação (Faturamento X Fiscal)',
        )
        self.assertContains(response, '987')
        self.assertContains(response, '12345')
        self.assertContains(response, 'Convênio Teste')
        self.assertContains(response, 'Financeiro')
        self.assertContains(response, '<span>TOTAL REMESSAS</span>')
        self.assertContains(response, '<span>TOTAL CONCILIADO</span>')
        self.assertContains(response, '<span>SALDO NÃO CONCILIADO</span>')
        self.assertContains(response, '<strong>R$ 98.765,43</strong>')
        self.assertContains(response, '<strong>R$ 123.456,78</strong>')
        self.assertLess(
            content.index('<span>TOTAL REMESSAS</span>'),
            content.index('<span>TOTAL CONCILIADO</span>'),
        )
        self.assertLess(
            content.index('<span>TOTAL CONCILIADO</span>'),
            content.index('<span>SALDO NÃO CONCILIADO</span>'),
        )
        self.assertNotContains(response, '250 pendentes')
        self.assertNotContains(response, 'Página atual')
        self.assertNotContains(response, 'Regra da conciliação')
        self.assertContains(response, '<div class="pagination-control">')
        self.assertContains(response, 'class="page-select-form"')
        self.assertContains(response, '<option value="1" selected>1</option>')
        self.assertContains(response, '<span>Pagina 1 de 10</span>')
        self.assertContains(response, 'href="?page=2">Proxima</a>')
        self.assertContains(response, 'Operação Não Permitida')
        self.assertContains(response, 'novalidate')
        self.assertContains(response, 'form.checkValidity()')
        self.assertContains(
            response,
            '<button class="btn btn-primary" type="submit">'
            'Conciliar remessa</button>',
        )
        self.assertContains(response, 'panel filter-panel finance-search-bar')
        self.assertContains(response, 'name="numero_nfse"')
        self.assertContains(response, 'placeholder="Número da NFS-e"')
        self.assertContains(response, 'name="cd_remessa"')
        self.assertContains(response, 'placeholder="Código da remessa"')
        self.assertContains(
            response,
            '<select class="form-select" name="convenio">',
        )
        self.assertContains(
            response,
            '<option value="Convênio Teste" >Convênio Teste</option>',
        )
        self.assertNotContains(response, 'name="q"')
        self.assertContains(response, '>Expandir</button>')
        self.assertContains(response, '>Colapsar todos</button>')
        self.assertContains(
            response,
            '@expand-all-fiscal-reconciliations.window="open = true"',
        )
        self.assertContains(
            response,
            '@collapse-all-fiscal-reconciliations.window="open = false"',
        )
        self.assertLess(
            content.index('class="collapse-actions"'),
            content.index('class="results-toolbar finance-results-toolbar"'),
        )
        self.assertLess(
            content.index('>Expandir</button>'),
            content.index('>Colapsar todos</button>'),
        )
        self.assertContains(response, 'panel finance-results-panel')
        self.assertContains(response, 'results-toolbar finance-results-toolbar')
        self.assertContains(response, '<small>Número remessa</small>')
        self.assertContains(response, '<small>Data competência</small>')
        self.assertContains(response, '<small>Valor remessa</small>')
        self.assertContains(response, '<small>Valor conciliado</small>')
        self.assertContains(response, '<small>Valor não conciliado</small>')
        self.assertNotContains(response, 'GLOSAR?')
        self.assertNotContains(response, 'RECURSO DISPONÍVEL')
        self.assertNotContains(response, 'VALOR ACATADO')
        self.assertNotContains(response, 'DISPONÍVEL PARA ESTA CONCILIAÇÃO')
        self.assertContains(response, 'Conciliações anteriores da remessa')
        self.assertContains(response, '<small>Valor impostos</small>')
        self.assertContains(response, '<small>Valor glosa</small>')
        self.assertContains(response, 'Valor líquido NFS-e *')
        self.assertContains(response, 'Imposto na remessa *')
        self.assertContains(response, 'Previsão recebimento *')
        self.assertContains(response, '<span>Recebimento</span>')
        self.assertContains(response, 'Impostos NFS-e')
        self.assertContains(response, 'Saldo impostos')
        self.assertContains(
            response,
            'Total das retenções presente na nota fiscal.',
        )
        self.assertContains(
            response,
            'Saldo de impostos da nota disponível para esta remessa.',
        )
        self.assertContains(response, 'finance-money-input')
        self.assertContains(
            response,
            "updateMoney(nota, 'valor_liquido_nfse'",
        )
        self.assertContains(response, 'Valor bruto NFS-e')
        self.assertContains(response, 'Valor líquido NFS-e (conciliado)')
        self.assertContains(response, 'Saldo após conciliação')
        self.assertContains(response, 'normalizeOneCentExcess()')
        self.assertContains(response, 'if (excessCents !== 1) return false;')
        self.assertContains(
            response,
            'Number(nota.saldo_nfse || 0) - '
            'Number(nota.valor_liquido_nfse || 0)',
        )
        self.assertNotContains(
            response,
            'return Math.max(this.valorDisponivel - '
            'this.totalComprometido',
        )
        self.assertContains(response, 'this.notaResults.filter(')
        self.assertContains(response, "this.searchTerm = '';")
        self.assertContains(
            response,
            'A soma das parcelas conciliadas excede o saldo '
            'disponível da remessa.',
        )

    @patch('core.views.api_get')
    def test_paginacao_mantem_filtro_da_pesquisa(self, api_get):
        def resposta(path, params=None):
            if path.endswith('/remessas'):
                return {
                    'remessas': [],
                    'total': 250,
                    'valor_total_nao_conciliado': '123456.78',
                    'limit': 25,
                    'offset': 25,
                }
            return {'contas': []}

        api_get.side_effect = resposta

        response = self.client.get(
            '/financeiro/conciliacao-fiscal-faturamento/',
            {
                'numero_nfse': '12345',
                'cd_remessa': '987',
                'convenio': 'Convênio A',
                'page': 2,
            },
        )

        self.assertEqual(response.status_code, 200)
        pagination = response.context['pagination']
        self.assertEqual(
            pagination['previous_url'],
            '?numero_nfse=12345&cd_remessa=987&'
            'convenio=Conv%C3%AAnio+A&page=1',
        )
        self.assertEqual(
            pagination['next_url'],
            '?numero_nfse=12345&cd_remessa=987&'
            'convenio=Conv%C3%AAnio+A&page=3',
        )
        self.assertEqual(
            api_get.call_args_list[0].args[1],
            {
                'numero_nfse': '12345',
                'cd_remessa': '987',
                'convenio': 'Convênio A',
                'limit': 25,
                'offset': 25,
            },
        )
        self.assertContains(
            response,
            '<input type="hidden" name="numero_nfse" value="12345">',
        )
        self.assertContains(
            response,
            '<input type="hidden" name="cd_remessa" value="987">',
        )
        self.assertContains(
            response,
            '<input type="hidden" name="convenio" value="Convênio A">',
        )
        self.assertContains(response, '<option value="2" selected>2</option>')

    @patch('core.views.api_post')
    def test_envia_conciliacao_para_api(self, api_post):
        response = self.client.post(
            '/financeiro/conciliacao-fiscal-faturamento/',
            {
                'cd_remessa': '10',
                'processo_recebimento': 'PROC-1',
                'notas_json': (
                    '[{"nfse_row_hash": "hash-1", '
                    '"valor_liquido_nfse": "80.00", '
                    '"sn_glosado": false, "valor_glosado": "20.00", '
                    '"data_previsao_recebimento": "2026-08-10"}]'
                ),
            },
        )

        self.assertRedirects(
            response,
            '/financeiro/conciliacao-fiscal-faturamento/',
            fetch_redirect_response=False,
        )
        path, sent_payload = api_post.call_args.args
        self.assertTrue(path.endswith('/remessas/10/conciliar'))
        self.assertEqual(sent_payload['notas'][0]['nfse_row_hash'], 'hash-1')
        self.assertEqual(sent_payload['notas'][0]['valor_alocado'], '80.00')
        self.assertEqual(sent_payload['notas'][0]['valor_glosado'], '20.00')

    @patch('core.views.api_get')
    def test_reutiliza_cache_na_listagem_de_remessas(self, api_get):
        api_get.side_effect = lambda path, params=None: (
            {
                'remessas': [],
                'total': 0,
                'valor_total_nao_conciliado': '0.00',
                'limit': 25,
                'offset': 0,
            }
            if path.endswith('/remessas')
            else {'contas': []}
        )

        self.client.get('/financeiro/conciliacao-fiscal-faturamento/')
        self.client.get('/financeiro/conciliacao-fiscal-faturamento/')

        self.assertEqual(api_get.call_count, 3)
        paths = [call.args[0] for call in api_get.call_args_list]
        self.assertEqual(paths.count(CONCILIACAO_FATURAMENTO_PATH + '/remessas'), 1)
        self.assertEqual(paths.count('/app_glosas/financeiro/contas-bancarias'), 1)
        self.assertEqual(paths.count('/app_glosas/convenios'), 1)

    @patch('core.views.api_post')
    @patch('core.views.api_get')
    def test_atualiza_card_em_cache_apos_conciliar(
        self,
        api_get,
        api_post,
    ):
        api_get.side_effect = lambda path, params=None: (
            {
                'remessas': [
                    {
                        'cd_remessa': 987,
                        'valor_nao_conciliado': '100.00',
                    }
                ],
                'total': 1,
                'valor_total_nao_conciliado': '100.00',
                'limit': 25,
                'offset': 0,
            }
            if path.endswith('/remessas')
            else {'contas': []}
        )
        url = (
            '/financeiro/conciliacao-fiscal-faturamento/'
            '?cd_remessa=987&page=1'
        )
        self.client.get(url)
        api_get.reset_mock()
        api_post.return_value = {
            'cd_remessa': 987,
            'valor_nao_conciliado': '0.00',
            'remessa': {
                'cd_remessa': 987,
                'valor_nao_conciliado': '0.00',
            },
        }

        response = self.client.post(
            url,
            {
                'cd_remessa': '987',
                'processo_recebimento': 'PROC-987',
                'notas_json': (
                    '[{"nfse_row_hash": "hash-1", '
                    '"valor_bruto_remessa": "100.00", '
                    '"sn_glosado": false, "valor_glosado": "0.00", '
                    '"data_previsao_recebimento": "2026-08-10"}]'
                ),
            },
        )

        self.assertRedirects(
            response,
            url,
            fetch_redirect_response=False,
        )
        refreshed = self.client.get(url)
        remessas_paths = [
            call.args[0]
            for call in api_get.call_args_list
            if call.args[0].endswith('/remessas')
        ]
        self.assertEqual(remessas_paths, [])
        self.assertEqual(refreshed.context['remessas'], [])
        self.assertEqual(refreshed.context['total_remessas'], 0)
        self.assertEqual(refreshed.context['valor_total_pendente'], '0.00')


class ConciliacoesSemRecebimentoTests(TestCase):
    def setUp(self):
        cache.clear()
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Financeiro',
            'email': 'financeiro@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    @patch('core.views.api_get')
    def test_renderiza_conciliacoes_sem_recebimento(self, api_get):
        conciliacoes_payload = {
            'conciliacoes': [
                {
                    'cd_remessa': 987,
                    'convenio': 'Convênio Teste',
                    'cnpj_convenio': '98765432000110',
                    'processo_recebimento': 'PROC-100',
                    'data_competencia': '2026-07-01',
                    'valor_remessa': '140.00',
                    'quantidade_nfses_sem_recebimento': 2,
                    'valor_total_glosas': '20.00',
                    'valor_total_impostos': '15.00',
                    'valor_liquido': '120.00',
                    'valor_recebido': '50.00',
                    'valor_pendente': '70.00',
                    'situacao': 'recebimento_parcial',
                    'em_atraso': True,
                    'dias_em_atraso': 3,
                    'notas': [
                        {
                            'id': 10,
                            'numero_nfse': 'NF-100',
                            'tp_conciliacao': 'faturamento',
                            'data_previsao_recebimento': '2026-07-10',
                            'data_criacao': '2026-07-01T10:00:00',
                            'valor_nfse': '100.00',
                            'valor_vinculado_remessa': '80.00',
                            'valor_alocado_nfse': '80.00',
                            'valor_impostos': '0.00',
                            'valor_glosado': '20.00',
                            'valor_recebido': '50.00',
                            'valor_pendente': '30.00',
                            'situacao': 'recebimento_parcial',
                            'em_atraso': True,
                            'dias_em_atraso': 3,
                            'recebimentos': [
                                {
                                    'id': 51,
                                    'data_recebimento': '2026-07-08',
                                    'valor_recebido': '45.00',
                                    'saldo_financeiro': '35.00',
                                    'conta_bancaria_id': 7,
                                    'conta_plano_contas': '1.1.1',
                                    'conta_centro_custo': 'CC-10',
                                    'lancamento_extrato_id': 501,
                                    'lancamento_extrato': {
                                        'id': 501,
                                        'conta_bancaria_id': 7,
                                        'data_lancamento': '2026-07-08',
                                        'valor': '45.00',
                                        'descricao': 'Crédito NFS-e NF-100',
                                        'documento': 'DOC-501',
                                    },
                                    'data_registro': (
                                        '2026-07-08T10:00:00'
                                    ),
                                },
                                {
                                    'id': 52,
                                    'data_recebimento': '2026-07-09',
                                    'valor_recebido': '5.00',
                                    'saldo_financeiro': '30.00',
                                    'conta_bancaria_id': 7,
                                    'conta_plano_contas': '1.1.2',
                                    'conta_centro_custo': 'CC-11',
                                    'lancamento_extrato_id': None,
                                    'lancamento_extrato': None,
                                    'data_registro': (
                                        '2026-07-09T10:00:00'
                                    ),
                                },
                            ],
                        },
                        {
                            'id': 11,
                            'numero_nfse': 'NF-101',
                            'tp_conciliacao': 'faturamento',
                            'data_previsao_recebimento': '2026-07-11',
                            'data_criacao': '2026-07-02T10:00:00',
                            'valor_nfse': '40.00',
                            'valor_vinculado_remessa': '40.00',
                            'valor_alocado_nfse': '40.00',
                            'valor_impostos': '0.00',
                            'valor_glosado': '0.00',
                            'valor_recebido': '0.00',
                            'valor_pendente': '40.00',
                            'situacao': 'sem_recebimento',
                            'em_atraso': True,
                            'dias_em_atraso': 2,
                            'recebimentos': [],
                        },
                    ],
                }
            ],
            'total': 1,
            'total_remessas_sem_recebimento': 1,
            'valor_total_recebido': '50.00',
            'valor_total_pendente': '70.00',
            'limit': 25,
            'offset': 0,
        }
        def resposta(path, params=None):
            if path.endswith('/sem-recebimento'):
                return conciliacoes_payload
            if path.endswith('/convenios'):
                return {
                    'convenios': [
                        {
                            'cd_convenio': 5,
                            'nm_convenio': 'Convênio Teste',
                        },
                    ],
                }
            return {
                'contas': [
                    {
                        'id': 7,
                        'banco': 'Banco Teste',
                        'agencia': '1234',
                        'conta': '56789',
                    }
                ]
            }

        api_get.side_effect = resposta

        response = self.client.get(
            '/financeiro/conciliacoes-sem-recebimento/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1>Conciliação Financeira</h1>')
        self.assertNotContains(response, '<h1>Conciliação Recebimento</h1>')
        self.assertContains(response, 'name="numero_nfse"')
        self.assertContains(response, 'placeholder="Número da NFS-e"')
        self.assertContains(response, 'name="cd_remessa"')
        self.assertContains(response, 'placeholder="Código da remessa"')
        self.assertContains(
            response,
            '<select class="form-select" name="convenio">',
        )
        self.assertContains(
            response,
            '<option value="Convênio Teste" >Convênio Teste</option>',
        )
        self.assertContains(response, 'name="processo_recebimento"')
        self.assertContains(
            response,
            'placeholder="Processo de recebimento"',
        )
        self.assertContains(response, '>Expandir</button>')
        self.assertContains(response, '>Colapsar todos</button>')
        self.assertContains(
            response,
            '@expand-all-financial-reconciliations.window',
        )
        self.assertContains(
            response,
            '@collapse-all-financial-reconciliations.window',
        )
        content = response.content.decode()
        self.assertLess(
            content.index('class="collapse-actions"'),
            content.index('class="results-toolbar finance-results-toolbar"'),
        )
        self.assertLess(
            content.index('>Expandir</button>'),
            content.index('>Colapsar todos</button>'),
        )
        self.assertContains(response, '<span>REMESSAS PENDENTES</span>')
        self.assertContains(response, '<span>TOTAL RECEBIDO</span>')
        self.assertContains(response, '<span>VALOR PENDENTE</span>')
        self.assertContains(response, '<strong>R$ 50,00</strong>')
        self.assertLess(
            content.index('<span>REMESSAS PENDENTES</span>'),
            content.index('<span>TOTAL RECEBIDO</span>'),
        )
        self.assertLess(
            content.index('<span>TOTAL RECEBIDO</span>'),
            content.index('<span>VALOR PENDENTE</span>'),
        )
        self.assertContains(response, 'NF-100')
        self.assertContains(response, 'NF-101')
        self.assertContains(response, 'Convênio Teste')
        self.assertContains(response, 'PROC-100')
        self.assertContains(response, '<small>Remessa</small>')
        self.assertContains(response, '<strong>987</strong>')
        self.assertContains(response, '<small>NFS-e pendentes</small>')
        self.assertContains(response, '<strong>2</strong>')
        summary_start = content.index('class="finance-pending-summary"')
        summary_end = content.index('</button>', summary_start)
        summary_content = content[summary_start:summary_end]
        summary_labels = (
            'Remessa',
            'Competência',
            'Convênio',
            'NFS-e pendentes',
            'Valor remessa',
            'Valor glosa',
            'Total das retenções',
            'Valor líquido',
        )
        summary_positions = [
            summary_content.index(f'<small>{label}</small>')
            for label in summary_labels
        ]
        self.assertEqual(summary_positions, sorted(summary_positions))
        self.assertNotIn('Valor recebido', summary_content)
        self.assertNotIn('Valor pendente', summary_content)
        self.assertNotIn('finance-pending-statuses', summary_content)
        self.assertContains(response, '<strong>R$ 20,00</strong>')
        self.assertContains(response, '<strong>R$ 15,00</strong>')
        self.assertContains(
            response,
            '<small>Valor conciliado</small><strong>R$ 80,00</strong>',
            count=2,
            html=True,
        )
        self.assertContains(
            response,
            '<small>Valor recebido</small><strong>R$ 45,00</strong>',
            html=True,
        )
        self.assertContains(
            response,
            '<small>Saldo financeiro</small><strong>R$ 35,00</strong>',
            html=True,
        )
        self.assertContains(response, '<strong>R$ 120,00</strong>')
        self.assertContains(
            response,
            'finance-pending-meta finance-pending-meta--process',
        )
        self.assertContains(
            response,
            '<small>Processo de recebimento</small>',
        )
        self.assertNotContains(response, '<small>CNPJ do convênio</small>')
        self.assertNotContains(response, '<small>Total de glosas</small>')
        self.assertContains(response, 'R$ 100,00')
        self.assertContains(
            response,
            'class="finance-note-card finance-pending-card"',
            count=1,
        )
        self.assertNotContains(response, '>Receber</button>')
        self.assertNotContains(response, '>Novo recebimento</button>')
        self.assertContains(response, 'Novo recebimento financeiro')
        self.assertContains(
            response,
            'Informe o saldo de R$ 30,00 ou qualquer valor inferior.',
        )
        self.assertContains(
            response,
            'class="finance-pending-receipt-form '
            'finance-new-receipt-record"',
        )
        new_receipt_form = content.index(
            'class="finance-pending-receipt-form '
            'finance-new-receipt-record"'
        )
        self.assertNotIn(
            'x-show=',
            content[new_receipt_form:content.index('>', new_receipt_form)],
        )
        self.assertContains(response, 'RECEBIMENTO *')
        self.assertContains(response, 'Valor recebido *')
        self.assertNotContains(response, 'readonly aria-readonly="true"')
        self.assertContains(response, '@input="updateMoney($event)"')
        self.assertNotContains(response, 'Valor já recebido')
        self.assertNotContains(response, '<small>Tipo</small>')
        self.assertNotContains(response, '<small>Valor do recebimento</small>')
        self.assertNotContains(response, 'Recebimentos financeiros anteriores')
        self.assertContains(
            response,
            'finance-pending-invoice finance-pending-invoice--history',
            count=3,
        )
        combined_row = content.index(
            'finance-pending-invoice finance-pending-invoice--history'
        )
        receipt_edit_form = content.index(
            'finance-previous-receipt-edit-form',
            combined_row,
        )
        combined_content = content[combined_row:receipt_edit_form]
        detail_labels = (
            'NFS-e',
            'Valor NFS-e',
            'Previsão',
            'Valor conciliado',
            'Valor recebido',
            'Saldo financeiro',
            'RECEBIMENTO',
            'CONTA BANCÁRIA',
            'CONTA PLANO CONTAS',
            'CONTA CENTRO CUSTO',
            'LANÇAMENTO FINANCEIRO',
        )
        for label in detail_labels:
            self.assertIn(f'<small>{label}</small>', combined_content)
        detail_positions = [
            combined_content.index(f'<small>{label}</small>')
            for label in detail_labels
        ]
        self.assertEqual(detail_positions, sorted(detail_positions))
        self.assertContains(response, '<small>RECEBIMENTO</small>', count=3)
        self.assertContains(response, '<small>CONTA BANCÁRIA</small>', count=3)
        self.assertContains(response, '<small>CONTA PLANO CONTAS</small>', count=3)
        self.assertContains(response, '<small>CONTA CENTRO CUSTO</small>', count=3)
        self.assertContains(response, '<small>LANÇAMENTO FINANCEIRO</small>', count=3)
        self.assertContains(response, 'R$ 45,00')
        self.assertContains(response, 'R$ 35,00')
        self.assertContains(response, 'R$ 5,00')
        self.assertContains(response, '08/07/2026')
        self.assertContains(response, 'Banco Teste · Ag. 1234 · C/C 56789')
        self.assertContains(response, 'class="finance-bank-data"')
        self.assertContains(
            response,
            '<span>Banco Teste</span><em>Ag. 1234 · C/C 56789</em>',
        )
        self.assertContains(response, '1.1.1')
        self.assertContains(response, 'CC-10')
        self.assertContains(response, 'Crédito NFS-e NF-100')
        self.assertNotContains(response, 'RECEBIDA FINANCEIRAMENTE')
        self.assertNotContains(response, 'class="finance-pending-statuses"')
        self.assertContains(response, '<small>Saldo financeiro</small>')
        self.assertContains(response, 'name="form_action" value="editar_recebimento"')
        self.assertContains(response, 'name="form_action" value="excluir_recebimento"')
        self.assertContains(response, 'Salvar recebimento')
        self.assertContains(
            response,
            'O valor recebido não pode exceder o saldo',
        )
        self.assertContains(response, 'Conta bancária *')
        self.assertContains(response, 'CONTA PLANO CONTAS')
        self.assertContains(response, 'CONTA CENTRO CUSTO')
        self.assertContains(response, 'Lançamento no extrato')
        self.assertContains(response, 'Banco Teste · Ag. 1234 · C/C 56789')
        self.assertContains(response, 'recebimentoPendenteForm(')
        self.assertContains(response, 'loadLancamentos()')
        self.assertContains(response, 'Editar conciliação')
        self.assertNotContains(response, 'Inativar conciliação')
        self.assertContains(response, '>Excluir</button>')
        self.assertContains(
            response,
            'class="nav-subitem is-active" '
            'href="/financeiro/conciliacoes-sem-recebimento/"',
        )
        self.assertEqual(
            api_get.call_args_list[0].args[1],
            {
                'numero_nfse': None,
                'cd_remessa': None,
                'convenio': None,
                'processo_recebimento': None,
                'limit': 25,
                'offset': 0,
            },
        )

    @patch('core.views.api_get')
    def test_paginacao_mantem_filtro(self, api_get):
        conciliacoes_payload = {
            'conciliacoes': [],
            'total': 250,
            'total_remessas_sem_recebimento': 250,
            'valor_total_pendente': '5000.00',
            'limit': 25,
            'offset': 25,
        }
        api_get.side_effect = lambda path, params=None: (
            conciliacoes_payload
            if path.endswith('/sem-recebimento')
            else {'contas': []}
        )

        response = self.client.get(
            '/financeiro/conciliacoes-sem-recebimento/',
            {
                'numero_nfse': '5032',
                'cd_remessa': '987',
                'convenio': 'BRADESCO',
                'processo_recebimento': 'PROC-987',
                'page': 2,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['pagination']['previous_url'],
            '?numero_nfse=5032&cd_remessa=987&convenio=BRADESCO&'
            'processo_recebimento=PROC-987&page=1',
        )
        self.assertEqual(
            response.context['pagination']['next_url'],
            '?numero_nfse=5032&cd_remessa=987&convenio=BRADESCO&'
            'processo_recebimento=PROC-987&page=3',
        )
        self.assertEqual(
            api_get.call_args_list[0].args[1],
            {
                'numero_nfse': '5032',
                'cd_remessa': '987',
                'convenio': 'BRADESCO',
                'processo_recebimento': 'PROC-987',
                'limit': 25,
                'offset': 25,
            },
        )
        self.assertContains(
            response,
            '<input type="hidden" name="numero_nfse" value="5032">',
        )
        self.assertContains(
            response,
            '<input type="hidden" name="cd_remessa" value="987">',
        )
        self.assertContains(
            response,
            '<input type="hidden" name="convenio" value="BRADESCO">',
        )
        self.assertContains(
            response,
            '<input type="hidden" name="processo_recebimento" '
            'value="PROC-987">',
        )
        self.assertContains(response, '<option value="2" selected>2</option>')

    def test_monta_payload_de_recebimento(self):
        payload = build_recebimento_remessa_payload(
            {
                'cd_remessa': '987',
                'numero_nfse': ' NF-100 ',
                'data_recebimento': '2026-07-13',
                'valor_recebido': 'R$ 1.234,56',
                'conta_bancaria_id': '7',
                'conta_plano_contas': ' 1.1.1 ',
                'conta_centro_custo': ' CC-10 ',
                'lancamento_extrato_id': '22',
            }
        )

        self.assertEqual(payload['cd_remessa'], 987)
        self.assertEqual(payload['numero_nfse'], 'NF-100')
        self.assertEqual(payload['valor_recebido'], '1234.56')
        self.assertEqual(payload['conta_bancaria_id'], 7)
        self.assertEqual(payload['conta_plano_contas'], '1.1.1')
        self.assertEqual(payload['conta_centro_custo'], 'CC-10')
        self.assertEqual(payload['lancamento_extrato_id'], 22)

    def test_monta_payload_de_edicao(self):
        payload = build_edicao_conciliacao_payload(
            {
                'processo_recebimento': ' PROC-EDITADO ',
                'data_previsao_recebimento': '2026-08-15',
                'cd_remessa': ['987'],
                'valor_glosado_987': 'R$ 10,00',
                'valor_impostos_987': 'R$ 5,00',
                'valor_recebido_987': 'R$ 90,00',
            }
        )

        self.assertEqual(payload['processo_recebimento'], 'PROC-EDITADO')
        self.assertEqual(
            payload['data_previsao_recebimento'],
            '2026-08-15',
        )
        self.assertEqual(
            payload['remessas'],
            [
                {
                    'cd_remessa': 987,
                    'valor_glosado': '10.00',
                    'valor_impostos': '5.00',
                    'valor_recebido': '90.00',
                }
            ],
        )

    @patch('core.views.clear_filter_caches')
    @patch('core.views.api_patch')
    def test_edita_recebimento_financeiro(
        self,
        api_patch,
        clear_filter_caches,
    ):
        response = self.client.post(
            '/financeiro/conciliacoes-sem-recebimento/?q=987',
            {
                'form_action': 'editar_recebimento',
                'recebimento_id': '51',
                'conciliacao_id': '10',
                'cd_remessa': '987',
                'numero_nfse': 'NF-100',
                'data_recebimento': '2026-07-13',
                'valor_recebido': 'R$ 52,85',
                'conta_bancaria_id': '7',
                'conta_plano_contas': '1.1.1',
                'conta_centro_custo': 'CC-10',
                'lancamento_extrato_id': '501',
            },
        )

        self.assertRedirects(
            response,
            '/financeiro/conciliacoes-sem-recebimento/?q=987',
            fetch_redirect_response=False,
        )
        api_patch.assert_called_once_with(
            CONCILIACAO_FATURAMENTO_PATH + '/recebimentos-remessas/51',
            {
                'conciliacao_id': 10,
                'cd_remessa': 987,
                'numero_nfse': 'NF-100',
                'data_recebimento': '2026-07-13',
                'valor_recebido': '52.85',
                'conta_bancaria_id': 7,
                'conta_plano_contas': '1.1.1',
                'conta_centro_custo': 'CC-10',
                'lancamento_extrato_id': 501,
            },
        )
        clear_filter_caches.assert_called_once_with()

    @patch('core.views.clear_filter_caches')
    @patch('core.views.api_delete')
    def test_exclui_recebimento_financeiro(
        self,
        api_delete,
        clear_filter_caches,
    ):
        response = self.client.post(
            '/financeiro/conciliacoes-sem-recebimento/?q=987',
            {
                'form_action': 'excluir_recebimento',
                'recebimento_id': '51',
            },
        )

        self.assertRedirects(
            response,
            '/financeiro/conciliacoes-sem-recebimento/?q=987',
            fetch_redirect_response=False,
        )
        api_delete.assert_called_once_with(
            CONCILIACAO_FATURAMENTO_PATH + '/recebimentos-remessas/51'
        )
        clear_filter_caches.assert_called_once_with()

    @patch('core.views.clear_filter_caches')
    @patch('core.views.api_put')
    def test_edita_conciliacao_pendente(
        self,
        api_put,
        clear_filter_caches,
    ):
        response = self.client.post(
            '/financeiro/conciliacoes-sem-recebimento/?q=987',
            {
                'form_action': 'editar_conciliacao',
                'conciliacao_id': '10',
                'processo_recebimento': 'PROC-NOVO',
                'data_previsao_recebimento': '2026-08-15',
                'cd_remessa': '987',
                'valor_glosado_987': 'R$ 10,00',
                'valor_impostos_987': 'R$ 5,00',
                'valor_recebido_987': 'R$ 90,00',
            },
        )

        self.assertRedirects(
            response,
            '/financeiro/conciliacoes-sem-recebimento/?q=987',
            fetch_redirect_response=False,
        )
        api_put.assert_called_once_with(
            CONCILIACAO_FATURAMENTO_PATH + '/conciliacoes/10',
            {
                'processo_recebimento': 'PROC-NOVO',
                'data_previsao_recebimento': '2026-08-15',
                'remessas': [
                    {
                        'cd_remessa': 987,
                        'valor_glosado': '10.00',
                        'valor_impostos': '5.00',
                        'valor_recebido': '90.00',
                    }
                ],
            },
        )
        clear_filter_caches.assert_called_once_with()

    @patch('core.views.api_get')
    def test_edicao_exibe_valores_da_remessa(self, api_get):
        api_get.side_effect = lambda path, params=None: (
            {
                'conciliacoes': [
                    {
                        'cd_remessa': 987,
                        'convenio': 'Convênio Teste',
                        'cnpj_convenio': '98765432000110',
                        'processo_recebimento': 'PROC-100',
                        'data_competencia': '2026-07-01',
                        'valor_remessa': '100.00',
                        'quantidade_nfses_sem_recebimento': 1,
                        'valor_total_glosas': '10.00',
                        'valor_total_impostos': '5.00',
                        'valor_liquido': '85.00',
                        'valor_recebido': '0.00',
                        'valor_pendente': '90.00',
                        'situacao': 'sem_recebimento',
                        'em_atraso': False,
                        'dias_em_atraso': 0,
                        'notas': [
                            {
                                'id': 10,
                                'numero_nfse': 'NF-100',
                                'tp_conciliacao': 'faturamento',
                                'data_previsao_recebimento': '2026-08-15',
                                'data_criacao': '2026-07-01T10:00:00',
                                'valor_nfse': '100.00',
                                'valor_vinculado_remessa': '100.00',
                                'valor_alocado_nfse': '85.00',
                                'valor_impostos': '5.00',
                                'valor_glosado': '10.00',
                                'valor_pendente': '85.00',
                                'situacao': 'sem_recebimento',
                                'em_atraso': False,
                                'dias_em_atraso': 0,
                            }
                        ],
                    }
                ],
                'total': 1,
                'total_remessas_sem_recebimento': 1,
                'valor_total_pendente': '90.00',
            }
            if path.endswith('/sem-recebimento')
            else {'contas': []}
        )

        response = self.client.get(
            '/financeiro/conciliacoes-sem-recebimento/'
        )

        self.assertContains(response, 'finance-pending-invoice-actions')
        self.assertNotContains(response, '>Receber</button>')
        self.assertContains(
            response,
            'class="finance-pending-receipt-form '
            'finance-new-receipt-record"',
        )
        self.assertContains(response, "'Editar'")
        self.assertContains(response, '>Excluir</button>')
        self.assertNotContains(response, 'Registrar recebimento')
        self.assertNotContains(response, 'Editar conciliação</button>')
        self.assertNotContains(response, 'Inativar conciliação')
        self.assertContains(response, 'Valor glosa *')
        self.assertContains(response, 'Total das retenções *')
        self.assertContains(response, 'Valor líquido conciliado *')
        self.assertContains(response, 'Valor recebido *', count=1)
        self.assertContains(response, 'name="valor_glosado_987"')
        self.assertContains(response, 'value="R$ 10,00"')
        self.assertContains(response, 'name="valor_impostos_987"')
        self.assertContains(response, 'value="R$ 5,00"')
        self.assertContains(response, 'name="valor_recebido_987"')
        self.assertContains(response, 'value="R$ 85,00"')

    @patch('core.views.clear_filter_caches')
    @patch('core.views.api_delete')
    def test_inativa_conciliacao_pendente(
        self,
        api_delete,
        clear_filter_caches,
    ):
        response = self.client.post(
            '/financeiro/conciliacoes-sem-recebimento/?page=2',
            {
                'form_action': 'inativar_conciliacao',
                'conciliacao_id': '10',
            },
        )

        self.assertRedirects(
            response,
            '/financeiro/conciliacoes-sem-recebimento/?page=2',
            fetch_redirect_response=False,
        )
        api_delete.assert_called_once_with(
            CONCILIACAO_FATURAMENTO_PATH + '/conciliacoes/10'
        )
        clear_filter_caches.assert_called_once_with()

    @patch('core.views.api_post')
    def test_registra_recebimento_e_preserva_filtros(self, api_post):
        response = self.client.post(
            '/financeiro/conciliacoes-sem-recebimento/?q=987&page=2',
            {
                'cd_remessa': '987',
                'numero_nfse': 'NF-100',
                'data_recebimento': '2026-07-13',
                'valor_recebido': 'R$ 100,00',
                'conta_bancaria_id': '7',
                'conta_plano_contas': '1.1.1',
                'conta_centro_custo': 'CC-10',
                'lancamento_extrato_id': '22',
            },
        )

        self.assertRedirects(
            response,
            '/financeiro/conciliacoes-sem-recebimento/?q=987&page=2',
            fetch_redirect_response=False,
        )
        path, payload = api_post.call_args.args
        self.assertTrue(path.endswith('/recebimentos-remessas'))
        self.assertEqual(payload['cd_remessa'], 987)
        self.assertEqual(payload['valor_recebido'], '100.00')
        self.assertEqual(payload['conta_bancaria_id'], 7)
        self.assertEqual(payload['lancamento_extrato_id'], 22)


class ConciliacoesFinanceirasTests(TestCase):
    def setUp(self):
        cache.clear()
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Financeiro',
            'email': 'financeiro@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    @patch('core.views.api_get')
    def test_consulta_conciliacao_recebimento_e_auditoria(self, api_get):
        api_get.side_effect = lambda path, params=None: (
            {
                'conciliacoes': [
                    {
                        'cd_remessa': 987,
                        'data_competencia': '2026-06-01',
                        'valor_remessa': '120.00',
                        'valor_alocado_nfse': '100.00',
                        'valor_glosado': '20.00',
                        'convenio': 'Convênio Teste',
                        'cnpj_convenio': '98765432000110',
                        'processo_recebimento': 'PROC-100',
                        'ativo': True,
                        'situacao_recebimento': 'recebido',
                        'notas': [
                            {
                                'id': 10,
                                'numero_nfse': 'NF-100',
                                'tipo_conciliacao': 'faturamento',
                                'valor_nfse': '100.00',
                                'valor_vinculado_remessa': '120.00',
                                'valor_alocado_nfse': '100.00',
                                'valor_glosado': '20.00',
                                'data_previsao_recebimento': '2026-07-10',
                                'data_recebimento': '2026-07-13',
                                'data_criacao': '2026-07-01T10:00:00',
                                'data_atualizacao': '2026-07-13T09:30:00',
                                'data_inativacao': None,
                                'ativo': True,
                                'situacao_recebimento': 'recebido',
                                'usuario_criacao': {
                                    'id': 1,
                                    'nome': 'Ana Financeiro',
                                    'email': 'ana@teste.com',
                                },
                                'usuario_atualizacao': {
                                    'id': 2,
                                    'nome': 'Bruno Recebimento',
                                    'email': 'bruno@teste.com',
                                },
                                'usuario_inativacao': None,
                                'recebimentos': [
                                    {
                                        'id': 5,
                                        'cd_remessa': 987,
                                        'data_recebimento': '2026-07-13',
                                        'valor_recebido': '100.00',
                                        'conta_bancaria_id': 7,
                                        'conta_plano_contas': '1.1.1',
                                        'conta_centro_custo': 'CC-10',
                                        'lancamento_extrato_id': 22,
                                        'data_registro': (
                                            '2026-07-13T09:30:00'
                                        ),
                                        'usuario': {
                                            'id': 2,
                                            'nome': 'Bruno Recebimento',
                                            'email': 'bruno@teste.com',
                                        },
                                    }
                                ],
                            }
                        ],
                        'auditoria': [
                            {
                                'id': 1,
                                'conciliacao_origem_id': 9,
                                'numero_nfse': 'NF-100',
                                'acao': 'criacao',
                                'usuario': {
                                    'id': 1,
                                    'nome': 'Ana Financeiro',
                                    'email': 'ana@teste.com',
                                },
                                'data_operacao': '2026-07-01T10:00:00',
                            },
                            {
                                'id': 2,
                                'conciliacao_origem_id': 10,
                                'numero_nfse': 'NF-100',
                                'acao': 'edicao',
                                'usuario': {
                                    'id': 2,
                                    'nome': 'Bruno Recebimento',
                                    'email': 'bruno@teste.com',
                                },
                                'dados_anteriores': {
                                    'processo_recebimento': 'PROC-ANTIGO',
                                    'data_previsao_recebimento': '2026-07-09',
                                    'ativo': True,
                                    'remessas': [
                                        {
                                            'cd_remessa': 987,
                                            'valor_alocado_nfse': '90.00',
                                            'valor_glosado': '30.00',
                                        }
                                    ],
                                },
                                'dados_novos': {
                                    'processo_recebimento': 'PROC-100',
                                    'data_previsao_recebimento': '2026-07-10',
                                    'ativo': True,
                                    'remessas': [
                                        {
                                            'cd_remessa': 987,
                                            'valor_alocado_nfse': '100.00',
                                            'valor_glosado': '20.00',
                                        }
                                    ],
                                },
                                'data_operacao': '2026-07-10T08:30:00',
                            },
                            {
                                'id': 3,
                                'conciliacao_origem_id': 10,
                                'numero_nfse': 'NF-100',
                                'acao': 'recebimento',
                                'usuario': {
                                    'id': 2,
                                    'nome': 'Bruno Recebimento',
                                    'email': 'bruno@teste.com',
                                },
                                'data_operacao': '2026-07-13T09:30:00',
                            },
                            {
                                'id': 4,
                                'conciliacao_origem_id': 9,
                                'numero_nfse': 'NF-100',
                                'acao': 'inativacao',
                                'usuario': {
                                    'id': 1,
                                    'nome': 'Ana Financeiro',
                                    'email': 'ana@teste.com',
                                },
                                'data_operacao': '2026-07-14T11:00:00',
                            },
                        ],
                    }
                ],
                'total': 30,
                'total_ativas': 1,
                'total_inativas': 0,
                'total_recebidas': 1,
                'total_sem_recebimento': 0,
                'limit': 25,
                'offset': 0,
            }
            if path.endswith('/conciliacoes')
            else {
                'contas': [
                    {
                        'id': 7,
                        'banco': 'Banco Teste',
                        'agencia': '1234',
                        'conta': '56789',
                        'digito': '0',
                    }
                ]
            }
        )

        response = self.client.get(
            '/financeiro/conciliacoes/',
            {
                'numero_nfse': 'NF-100',
                'cd_remessa': '987',
                'convenio': 'Convênio Teste',
                'processo_recebimento': 'PROC-100',
                'situacao': 'recebido',
                'incluir_inativas': '1',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Consultar conciliações')
        self.assertContains(response, '<span class="nav-label">Auditória</span>')
        self.assertContains(response, 'name="numero_nfse"')
        self.assertContains(response, 'name="cd_remessa"')
        self.assertContains(
            response,
            '<select class="form-select" name="convenio">',
        )
        self.assertContains(
            response,
            '<option value="Convênio Teste" selected>'
            'Convênio Teste</option>',
        )
        self.assertContains(response, 'name="processo_recebimento"')
        self.assertContains(response, '>Expandir</button>')
        self.assertContains(response, '>Colapsar todos</button>')
        self.assertContains(response, '@expand-all-finance-history.window')
        self.assertContains(response, '@collapse-all-finance-history.window')
        self.assertContains(response, 'id="finance-history-page-select"')
        self.assertContains(response, '<option value="1" selected>1</option>')
        self.assertContains(response, '<span>de 2</span>')
        self.assertNotContains(response, 'class="pagination-footer"')
        content = response.content.decode()
        self.assertLess(
            content.index('class="collapse-actions"'),
            content.index('class="results-toolbar finance-results-toolbar"'),
        )
        self.assertLess(
            content.index('>Expandir</button>'),
            content.index('>Colapsar todos</button>'),
        )
        self.assertLess(
            content.index('finance-history-totals'),
            content.index('id="finance-history-page-select"'),
        )
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.finance-list-heading > div:not(.collapse-actions),',
            css,
        )
        self.assertContains(response, 'Remessa 987')
        self.assertContains(response, 'Notas fiscais conciliadas')
        self.assertContains(response, 'NF-100')
        self.assertNotContains(response, '<small>TIPO</small>')
        self.assertContains(
            response,
            'class="finance-history-data-grid finance-history-note-grid"',
        )
        self.assertContains(
            response,
            'class="finance-history-data-grid finance-history-receipt-grid"',
        )
        for label in (
            'VALOR NFS-e',
            'VALOR CONCILIADO',
            'VALOR ALOCADO NA NFS-e',
            'VALOR GLOSADO',
            'PREVISÃO',
            'SITUAÇÃO',
            'CRIADA EM',
            'CRIADA POR',
            'ÚLTIMA ALTERAÇÃO',
        ):
            self.assertContains(response, f'<small>{label}</small>')
        self.assertIn(
            '.finance-history-note-grid {\n  grid-template-columns:',
            css,
        )
        self.assertIn(
            '.finance-history-receipt-grid {\n  grid-template-columns:',
            css,
        )
        self.assertContains(response, 'PROC-100')
        self.assertContains(response, 'Ana Financeiro')
        self.assertContains(response, 'Bruno Recebimento')
        self.assertContains(response, 'Banco Teste · Ag. 1234 · C/C 56789-0')
        self.assertContains(response, 'Conciliação criada')
        self.assertContains(response, 'Conciliação editada')
        self.assertContains(response, 'Recebimento registrado')
        self.assertContains(response, 'Conciliação inativada')
        self.assertContains(response, 'finance-history-event is-created')
        self.assertContains(response, 'finance-history-event is-updated')
        self.assertContains(response, 'finance-history-event is-received')
        self.assertContains(response, 'finance-history-event is-deleted')
        self.assertContains(response, '>INCLUSÃO</small>')
        self.assertContains(response, '>MODIFICAÇÃO</small>')
        self.assertContains(response, '>RECEBIMENTO</small>')
        self.assertContains(response, '>EXCLUSÃO</small>')
        self.assertContains(
            response,
            'class="finance-history-event-context"',
            count=4,
        )
        self.assertContains(response, '<small>NFS-e</small>')
        self.assertContains(response, '<small>USUÁRIO</small>', count=4)
        self.assertContains(response, '<small>TIPO DE AÇÃO</small>', count=4)
        self.assertContains(response, 'Campos alterados')
        self.assertContains(response, 'CONCILIAÇÃO ANTERIOR')
        self.assertContains(response, 'Valor recebido · remessa 987')
        self.assertContains(response, 'R$ 90,00')
        self.assertContains(response, 'R$ 100,00')
        self.assertContains(
            response,
            'class="nav-subitem is-active" '
            'href="/financeiro/conciliacoes/"',
        )
        self.assertEqual(
            api_get.call_args_list[0].kwargs['params'],
            {
                'numero_nfse': 'NF-100',
                'cd_remessa': '987',
                'convenio': 'Convênio Teste',
                'processo_recebimento': 'PROC-100',
                'situacao': 'recebido',
                'incluir_inativas': 'true',
                'limit': 25,
                'offset': 0,
            },
        )
        self.assertEqual(
            response.context['pagination']['next_url'],
            '?numero_nfse=NF-100&cd_remessa=987&'
            'convenio=Conv%C3%AAnio+Teste&'
            'processo_recebimento=PROC-100&situacao=recebido&'
            'incluir_inativas=true&page=2',
        )
        response_page_2 = self.client.get(
            '/financeiro/conciliacoes/',
            {
                'numero_nfse': 'NF-100',
                'cd_remessa': '987',
                'convenio': 'Convênio Teste',
                'processo_recebimento': 'PROC-100',
                'situacao': 'recebido',
                'incluir_inativas': '1',
                'page': '2',
            },
        )
        self.assertContains(
            response_page_2,
            '<option value="2" selected>2</option>',
        )
        chamadas_historico = [
            chamada
            for chamada in api_get.call_args_list
            if chamada.args[0].endswith('/conciliacoes')
        ]
        self.assertEqual(len(chamadas_historico), 2)
        self.assertEqual(
            chamadas_historico[1].kwargs['params'],
            {
                'numero_nfse': 'NF-100',
                'cd_remessa': '987',
                'convenio': 'Convênio Teste',
                'processo_recebimento': 'PROC-100',
                'situacao': 'recebido',
                'incluir_inativas': 'true',
                'limit': 25,
                'offset': 25,
            },
        )


class CadastrarNotaTests(TestCase):
    def setUp(self):
        cache.clear()
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 4,
            'nome': 'Amoras',
            'email': 'raffaekk@gmail.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    def atendimento_payload(self):
        return {
            'codigo_atendimento': 123456,
            'codigo_paciente': 789,
            'codigo_convenio': 20,
            'nm_paciente': 'MARIA DA SILVA',
            'convenio': 'CONVÊNIO TESTE',
            'nr_cpf': '12345678901',
            'nr_cep': '60000000',
            'ds_endereco': 'RUA TESTE',
            'nr_endereco': '100',
            'nm_bairro': 'CENTRO',
            'ds_complemento': 'APTO 10',
            'email': 'maria@example.com',
            'nr_fone': '85999999999',
            'tipo_atendimento': 'Ambulatório',
            'procedimentos_atendimento': [
                {
                    'codigo': '40304361',
                    'descricao': 'ECOCARDIOGRAMA TRANSTORÁCICO',
                    'grupo': 'EXAMES CARDIOLÓGICOS',
                    'convenio': 'PARTICULAR',
                    'convenio_elegivel_nfse': True,
                    'quantidade': '1',
                    'valor_total': '385.50',
                    'realizado_em': '2026-07-23T10:30:00',
                    'prestador': 'DR. TESTE',
                },
            ],
            'procedimentos_atendimento_disponiveis': True,
            'valor_total_procedimentos': '385.50',
            'valor_total_procedimentos_elegiveis_nfse': '385.50',
            'solicitacoes_existentes': [],
        }

    def lista_payload(
        self,
        solicitacoes=None,
        total=0,
        offset=0,
        resumo_status=None,
    ):
        return {
            'solicitacoes': solicitacoes or [],
            'resumo_status': resumo_status or [],
            'total': total,
            'limit': 10,
            'offset': offset,
        }

    def workflow_payload(self, status='PENDENTE_VALIDACAO'):
        return {
            **self.atendimento_payload(),
            'id': 7,
            'local': 'Clinica 1',
            'procedimento': 'Consulta cardiológica',
            'valor_nota': '60.75',
            'empresa_emissora_id': 3,
            'cnpj_emissor': '05613278000158',
            'razao_social_emissor': (
                'PRONTOCARDIO PRONTOATENDIMENTO CARDIOLOGICO LTDA'
            ),
            'usuario_id': 4,
            'cadastrado_por': 'Amoras',
            'data_criacao': '2026-07-23T14:30:00',
            'workflow_id': 9,
            'status': status,
            'validacao': (
                status if status in {'VALIDADA', 'RECUSADA'} else None
            ),
            'motivo_recusa': None,
            'validado_por_id': 4 if status != 'PENDENTE_VALIDACAO' else None,
            'validado_por': (
                'Amoras' if status != 'PENDENTE_VALIDACAO' else None
            ),
            'validado_em': (
                '2026-07-23T15:00:00'
                if status != 'PENDENTE_VALIDACAO'
                else None
            ),
            'workflow_atualizado_em': '2026-07-23T14:30:00',
            'procedimentos_atendimento': [],
            'procedimentos_atendimento_disponiveis': True,
        }

    def empresas_payload(self):
        return {
            'empresas': [
                {
                    'id': 3,
                    'cnpj': '05613278000158',
                    'razao_social': (
                        'PRONTOCARDIO PRONTOATENDIMENTO CARDIOLOGICO LTDA'
                    ),
                    'ativo': True,
                    'atualizado_por': 'Amoras',
                    'data_atualizacao': '2026-07-26T18:30:00',
                },
                {
                    'id': 4,
                    'cnpj': '08711085000128',
                    'razao_social': (
                        'PRONTOCARDIO SERVICOS MEDICOS HOSPITALARES LTDA'
                    ),
                    'ativo': True,
                    'atualizado_por': None,
                    'data_atualizacao': '2026-07-26T18:30:00',
                },
            ],
            'total': 2,
        }

    def acompanhamento_particular_payload(self):
        solicitacao_pendente = {
            **self.workflow_payload('PENDENTE_VALIDACAO'),
            'id': 17,
            'codigo_atendimento': 123456,
            'codigo_paciente': 789,
            'nm_paciente': 'MARIA DA SILVA',
            'tipo_atendimento': 'Ambulatório',
        }
        solicitacao_processando = {
            **self.workflow_payload('EMISSAO_SOLICITADA'),
            'id': 18,
            'codigo_atendimento': 123457,
            'codigo_paciente': 790,
            'nm_paciente': 'JOÃO EM PROCESSAMENTO',
            'tipo_atendimento': 'Urgência',
        }
        solicitacao_emitida = {
            **self.workflow_payload('EMITIDA'),
            'id': 19,
            'codigo_atendimento': 123458,
            'codigo_paciente': 791,
            'nm_paciente': 'ANA COM NOTA',
            'tipo_atendimento': 'Externo',
        }
        return {
            'atendimentos': [
                {
                    'codigo_atendimento': 123456,
                    'codigo_paciente': 789,
                    'codigo_convenio': 3,
                    'nome_paciente': 'MARIA DA SILVA',
                    'convenio': 'PARTICULAR',
                    'tipo_atendimento': 'Ambulatório',
                    'data_atendimento': '2026-07-29T00:00:00',
                    'data_alta': None,
                    'valor_conta': '385.50',
                    'quantidade_lancamentos': 2,
                    'status': 'PENDENTE_VALIDACAO',
                    'solicitacao_id': 17,
                    'workflow_status': 'PENDENTE_VALIDACAO',
                    'emissao_id': None,
                    'emissao_status': None,
                    'numero_nfse': None,
                    'erro_emissao': None,
                    'arquivo_disponivel': False,
                    'solicitada_em': None,
                    'atualizada_em': None,
                    'solicitacao': solicitacao_pendente,
                },
                {
                    'codigo_atendimento': 123457,
                    'codigo_paciente': 790,
                    'codigo_convenio': 3,
                    'nome_paciente': 'JOÃO EM PROCESSAMENTO',
                    'convenio': 'PARTICULAR',
                    'tipo_atendimento': 'Urgência',
                    'data_atendimento': '2026-07-29T00:00:00',
                    'data_alta': None,
                    'valor_conta': '120.00',
                    'quantidade_lancamentos': 1,
                    'status': 'PROCESSANDO',
                    'solicitacao_id': 18,
                    'workflow_status': 'EMISSAO_SOLICITADA',
                    'emissao_id': 41,
                    'emissao_status': 'PROCESSANDO',
                    'numero_nfse': None,
                    'erro_emissao': None,
                    'arquivo_disponivel': False,
                    'solicitada_em': '2026-07-29T10:00:00',
                    'atualizada_em': '2026-07-29T10:05:00',
                    'solicitacao': solicitacao_processando,
                },
                {
                    'codigo_atendimento': 123458,
                    'codigo_paciente': 791,
                    'codigo_convenio': 3,
                    'nome_paciente': 'ANA COM NOTA',
                    'convenio': 'PARTICULAR',
                    'tipo_atendimento': 'Externo',
                    'data_atendimento': '2026-07-29T00:00:00',
                    'data_alta': None,
                    'valor_conta': '210.00',
                    'quantidade_lancamentos': 1,
                    'status': 'EMITIDA',
                    'solicitacao_id': 19,
                    'workflow_status': 'EMITIDA',
                    'emissao_id': 42,
                    'lote_id': 25,
                    'emissao_status': 'EMITIDA',
                    'numero_nfse': '98765',
                    'protocolo': 'PROTOCOLO-98765',
                    'cnpj_emissor': '08711085000128',
                    'razao_social_emissor': (
                        'PRONTOCARDIO SERVICOS MEDICOS HOSPITALARES LTDA'
                    ),
                    'erro_emissao': None,
                    'arquivo_disponivel': True,
                    'solicitada_em': '2026-07-29T09:00:00',
                    'atualizada_em': '2026-07-29T09:10:00',
                    'emissao_atualizada_em': '2026-07-29T09:10:00',
                    'solicitacao': solicitacao_emitida,
                },
            ],
            'resumo_status': [
                {
                    'status': 'PENDENTE_VALIDACAO',
                    'quantidade': 1,
                    'valor_total': '385.50',
                },
                {
                    'status': 'PROCESSANDO',
                    'quantidade': 1,
                    'valor_total': '120.00',
                },
                {
                    'status': 'EMITIDA',
                    'quantidade': 1,
                    'valor_total': '210.00',
                },
            ],
            'resumo_diario': [
                {
                    'data': '2026-07-29',
                    'total': 3,
                    'emitidas': 1,
                    'pendentes': 2,
                    'valor_total': '715.50',
                    'resumo_status': [],
                    'pacientes': [
                        {
                            'nome': 'MARIA DA SILVA',
                            'inicial': 'M',
                            'status': 'PENDENTE_VALIDACAO',
                        },
                        {
                            'nome': 'JOÃO EM PROCESSAMENTO',
                            'inicial': 'J',
                            'status': 'PROCESSANDO',
                        },
                        {
                            'nome': 'ANA COM NOTA',
                            'inicial': 'A',
                            'status': 'EMITIDA',
                        },
                    ],
                    'pacientes_restantes': 0,
                },
            ],
            'data_inicio': '2026-07-01',
            'data_fim': '2026-07-29',
            'total_periodo': 3,
            'total': 3,
            'valor_total_periodo': '715.50',
            'limit': 25,
            'offset': 0,
        }

    def configurar_api_acompanhamento(self, api_get, payload=None):
        payload = payload or self.acompanhamento_particular_payload()

        def responder(path, _params=None):
            if path == '/app_glosas/requisicoes/empresas-emissoras':
                return self.empresas_payload()
            return payload

        api_get.side_effect = responder
        return payload

    @patch('core.views.api_get')
    def test_renderiza_novo_menu_e_formulario(self, api_get):
        response = self.client.get('/requisicao/solicitacao-nota/')

        self.assertEqual(response.status_code, 200)
        api_get.assert_not_called()
        self.assertContains(
            response,
            '<strong>Receita Certa</strong>',
        )
        self.assertNotContains(
            response,
            '<strong>Glosas MV</strong>',
        )
        self.assertNotContains(
            response,
            '<span class="nav-label">Requisição</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Financeiro</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Solicitações Notas</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Solicitação</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Solicitar Nota</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Solicitações cadastradas</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Follow-Up Solicitações</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Solicitações Recusas</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Emissão NFS-e</span>',
        )
        self.assertContains(
            response,
            '<span class="nav-label">Acompanhamento Particular</span>',
        )
        html = response.content.decode()
        self.assertLess(
            html.index('<span class="nav-label">Financeiro</span>'),
            html.index('<span class="nav-label">Solicitações Notas</span>'),
        )
        self.assertLess(
            html.index('<span class="nav-label">Solicitações Notas</span>'),
            html.index(
                '<span class="nav-label">Follow-Up Solicitações</span>'
            ),
        )
        self.assertLess(
            html.index('<span class="nav-label">Emissão NFS-e</span>'),
            html.index(
                '<span class="nav-label">Acompanhamento Particular</span>'
            ),
        )
        self.assertLess(
            html.index(
                '<span class="nav-label">Acompanhamento Particular</span>'
            ),
            html.index('<span class="nav-label">Solicitação</span>'),
        )
        self.assertLess(
            html.index('<span class="nav-label">Solicitação</span>'),
            html.index('<span class="nav-label">Solicitar Nota</span>'),
        )
        self.assertLess(
            html.index('<span class="nav-label">Solicitação</span>'),
            html.index('<span class="nav-label">Solicitações Recusas</span>'),
        )
        self.assertContains(response, '<h1>Solicitar Nota</h1>')
        self.assertNotContains(response, '<span class="panel-title">Solicitações cadastradas</span>')
        self.assertContains(response, 'Código atendimento *')
        self.assertContains(response, 'Nome do paciente')
        self.assertContains(response, 'Convênio')
        self.assertContains(response, 'Telefone / Celular')
        self.assertContains(response, 'Tipo atendimento')
        self.assertContains(response, 'Valor da nota')
        self.assertContains(response, 'data-money-input')
        self.assertContains(response, 'inputmode="numeric"')
        self.assertContains(response, 'Clínica 1')
        self.assertContains(response, 'Clínica 2')
        self.assertContains(response, 'Emergência')
        self.assertContains(response, 'Procedimento *')
        self.assertContains(response, 'Procedimentos e exames realizados')
        self.assertContains(
            response,
            'Consulte um atendimento para visualizar os procedimentos',
        )
        self.assertContains(response, 'loadAttendance')
        cache_control = response.headers['Cache-Control']
        self.assertIn('no-cache', cache_control)
        self.assertIn('no-store', cache_control)
        self.assertIn('must-revalidate', cache_control)
        self.assertIn('private', cache_control)
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.note-request-page {\n'
            '  flex: 1 1 auto;\n'
            '  min-height: 0;\n'
            '  overflow: hidden;',
            css,
        )
        self.assertIn(
            '.note-request-form-scroll {\n'
            '  min-height: 0;\n'
            '  overflow-y: auto;',
            css,
        )
        self.assertIn(
            '.note-request-actions {\n'
            '  position: static;',
            css,
        )
        self.assertIn(
            'width: 100%;\n'
            '  margin: 0;\n'
            '  padding: 0.65rem 1.3rem;',
            css,
        )
        self.assertIn(
            'grid-template-columns: minmax(14rem, 0.42fr) max-content;',
            css,
        )
        self.assertIn(
            'grid-template-columns: minmax(14rem, 26rem) '
            'minmax(16rem, 1fr);',
            css,
        )

    @patch('core.views.api_get')
    def test_acompanhamento_particular_exibe_status_do_periodo_e_acoes(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        payload['atendimentos'][0]['solicitacao']['local'] = None
        solicitacao_emitida = payload['atendimentos'][2]['solicitacao']
        solicitacao_emitida['procedimentos_atendimento'] = [
            {
                'codigo': '40304361',
                'descricao': 'ECOCARDIOGRAMA DE ACOMPANHAMENTO',
                'grupo': 'EXAMES CARDIOLÓGICOS',
                'quantidade': '1',
                'valor_total': '385.50',
                'realizado_em': '2026-07-29T08:30:00',
                'prestador': 'DRA. TESTE',
            },
        ]
        solicitacao_emitida['valor_total_procedimentos'] = '385.50'
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15'
            '&data_selecionada=2026-07-29'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1>Acompanhamento Particular</h1>')
        self.assertContains(
            response,
            'Painel de emissão Particular, Prontorede e Pronto Check Up',
        )
        self.assertContains(
            response,
            'name="selecionar_dia_resultado" value="1"',
        )
        self.assertContains(response, '07/2026')
        self.assertContains(response, '29/07/2026')
        self.assertNotContains(
            response,
            'Visão operacional dos atendimentos do convênio Particular',
        )
        self.assertNotContains(response, 'Exibir hoje')
        self.assertContains(response, 'Mapa diário do período')
        self.assertNotContains(response, 'Posição da emissão')
        self.assertContains(
            response,
            'Fila de atendimentos Particular, Prontorede e Pronto Check Up',
        )
        self.assertContains(response, 'particular-patient-bubble')
        self.assertContains(response, 'particular-patient-bubble--cor-')
        self.assertContains(response, '>M</span>')
        self.assertContains(response, '>J</span>')
        self.assertContains(response, '>A</span>')
        dia_selecionado = next(
            dia
            for dia in response.context['dias_grade']
            if dia['selecionado']
        )
        self.assertEqual(
            len({
                paciente['cor']
                for paciente in dia_selecionado['pacientes']
            }),
            3,
        )
        self.assertContains(
            response,
            'workflow-request-card--acompanhamento',
        )
        self.assertContains(response, 'Confirmar validação')
        self.assertContains(response, 'Recusar dados')
        self.assertContains(response, 'CNPJ emissor *')
        self.assertContains(response, 'Paciente e atendimento')
        self.assertContains(response, 'Dados da solicitação')
        self.assertContains(
            response,
            'Procedimentos e exames realizados',
            count=3,
        )
        self.assertContains(
            response,
            '<section class="workflow-attendance-items">',
            count=3,
        )
        self.assertContains(response, 'ECOCARDIOGRAMA DE ACOMPANHAMENTO')
        self.assertContains(response, 'EXAMES CARDIOLÓGICOS')
        self.assertContains(response, 'DRA. TESTE')
        self.assertContains(response, 'Atendimento')
        self.assertContains(response, '<small>Valor</small>')
        self.assertNotContains(
            response,
            '<small>Valor da nota</small>',
        )
        self.assertContains(response, 'MARIA DA SILVA')
        self.assertContains(response, 'JOÃO EM PROCESSAMENTO')
        self.assertContains(response, 'ANA COM NOTA')
        self.assertContains(response, 'Aguardando validação')
        self.assertContains(response, 'Em processamento')
        self.assertContains(response, 'NFS-e emitida')
        self.assertContains(response, 'Empresa emissora')
        self.assertContains(
            response,
            'workflow-detail-sections--emitted',
        )
        self.assertContains(response, 'Paciente e contato')
        self.assertContains(response, 'Atendimento e solicitação')
        self.assertContains(response, 'Emissão da NFS-e')
        self.assertContains(response, '08.711.085/0001-28')
        self.assertContains(
            response,
            'PRONTOCARDIO SERVICOS MEDICOS HOSPITALARES LTDA',
        )
        self.assertContains(response, '#25')
        self.assertContains(response, '98765')
        self.assertContains(response, 'PROTOCOLO-98765')
        self.assertContains(response, 'R$ 715,50')
        self.assertNotContains(response, '<small>CPF</small>')
        self.assertNotContains(
            response,
            '<small>Solicitada em</small>',
        )
        self.assertNotContains(
            response,
            '<small>Data do atendimento</small>',
        )
        self.assertContains(
            response,
            '<small>Número da NFS-e</small>',
        )
        self.assertContains(
            response,
            '/requisicao/emissao-nfse/itens/42/pdf/?download=false',
        )
        self.assertContains(
            response,
            'window.setTimeout(() => window.location.reload(), 10000)',
        )
        html = response.content.decode()
        cabecalho_inicio = html.index('class="workflow-request-header"')
        cabecalho_fim = html.index('</div>', cabecalho_inicio)
        cabecalho_html = html[cabecalho_inicio:cabecalho_fim]
        paciente_inicio = html.index('<h3>Paciente e atendimento</h3>')
        paciente_fim = html.index('</section>', paciente_inicio)
        dados_inicio = html.index('<h3>Dados da solicitação</h3>')
        dados_fim = html.index('</section>', dados_inicio)
        emitido_inicio = html.index('<h3>Atendimento e solicitação</h3>')
        emitido_fim = html.index('</section>', emitido_inicio)
        paciente_html = html[paciente_inicio:paciente_fim]
        dados_html = html[dados_inicio:dados_fim]
        emitido_html = html[emitido_inicio:emitido_fim]
        self.assertIn('<small>Convênio</small>', cabecalho_html)
        self.assertIn(
            '<strong title="Sem recebimento no MV">Não</strong>',
            cabecalho_html,
        )
        self.assertLess(
            cabecalho_html.index('<small>Convênio</small>'),
            cabecalho_html.index('<small>Recebido no MV</small>'),
        )
        self.assertIn('<small>Convênio</small>', paciente_html)
        self.assertIn('<small>CEP</small>', paciente_html)
        self.assertIn('<small>Telefone / Celular</small>', paciente_html)
        self.assertIn('<small>E-mail</small>', paciente_html)
        self.assertIn('<small>Endereço</small>', paciente_html)
        self.assertNotIn('<small>Procedimento</small>', paciente_html)
        self.assertNotIn('<small>Procedimento</small>', emitido_html)
        self.assertIn('<small>Solicitada por</small>', dados_html)
        self.assertIn('CNPJ emissor *', dados_html)
        self.assertLess(paciente_inicio, dados_inicio)
        self.assertLess(
            html.index('CNPJ emissor *'),
            html.index('Procedimentos e exames realizados'),
        )
        self.assertLess(
            html.index('Procedimentos e exames realizados'),
            html.index('>Confirmar validação</button>'),
        )
        self.assertLess(
            html.index('Procedimentos e exames realizados'),
            html.index('>Recusar dados</button>'),
        )
        self.assertIn(
            'workflow-request-detail--address is-wide',
            html,
        )
        self.assertNotIn(
            'workflow-request-detail--procedure is-wide',
            html,
        )
        self.assertEqual(
            response.context['anterior_url'],
            '?data_referencia=2026-06-30'
            '&data_selecionada=2026-06-29',
        )
        self.assertEqual(
            response.context['proxima_url'],
            '?data_referencia=2026-08-01'
            '&data_selecionada=2026-08-29',
        )
        self.assertCountEqual(
            api_get.call_args_list,
            [
                call(
                    '/app_glosas/requisicoes/'
                    'acompanhamento-particular',
                    {
                        'data_inicio': '2026-07-01',
                        'data_fim': '2026-07-31',
                        'codigo_atendimento': '',
                        'nome_paciente': '',
                        'tipo_atendimento': '',
                        'convenio': '',
                        'status': '',
                        'limit': 1,
                        'offset': 0,
                    },
                ),
                call(
                    '/app_glosas/requisicoes/'
                    'acompanhamento-particular',
                    {
                        'data_inicio': '2026-07-29',
                        'data_fim': '2026-07-29',
                        'codigo_atendimento': '',
                        'nome_paciente': '',
                        'tipo_atendimento': '',
                        'convenio': '',
                        'status': '',
                        'limit': 10,
                        'offset': 0,
                    },
                ),
                call(
                    '/app_glosas/requisicoes/empresas-emissoras',
                    None,
                ),
            ],
        )

    @patch('core.views.api_get')
    def test_acompanhamento_solicitar_nota_preserva_dia_para_retorno(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        atendimento = payload['atendimentos'][0]
        atendimento['status'] = 'SEM_SOLICITACAO'
        atendimento['solicitacao_id'] = None
        atendimento['workflow_status'] = None
        atendimento['solicitacao'] = None
        payload['atendimentos'] = [atendimento]
        payload['total'] = 1
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15'
            '&data_selecionada=2026-07-29'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Sem solicitação')
        self.assertContains(response, '>Solicitar nota</a>')
        html = response.content.decode()
        acao_fim = html.index('>Solicitar nota</a>')
        href_inicio = html.rfind('href="', 0, acao_fim) + len('href="')
        href_fim = html.index('"', href_inicio)
        solicitar_nota_url = html[href_inicio:href_fim]
        self.assertIn(
            '/requisicao/solicitacao-nota/'
            '?codigo_atendimento=123456',
            solicitar_nota_url,
        )
        self.assertIn('retorno=', solicitar_nota_url)
        self.assertIn('data_referencia%3D2026-07-15', solicitar_nota_url)
        self.assertIn('data_selecionada%3D2026-07-29', solicitar_nota_url)

    @patch('core.views.api_get')
    def test_acompanhamento_particular_atualiza_resumo_pelo_dia_selecionado(
        self,
        api_get,
    ):
        payload_mes = self.acompanhamento_particular_payload()
        payload_mes['total_periodo'] = 10
        payload_mes['valor_total_periodo'] = '2250.75'
        payload_mes['resumo_status'] = [
            {
                'status': 'SEM_SOLICITACAO',
                'quantidade': 4,
                'valor_total': '650.25',
            },
            {
                'status': 'PENDENTE_VALIDACAO',
                'quantidade': 1,
                'valor_total': '75.00',
            },
            {
                'status': 'VALIDADA',
                'quantidade': 3,
                'valor_total': '725.50',
            },
            {
                'status': 'EMITIDA',
                'quantidade': 2,
                'valor_total': '800.00',
            },
        ]
        payload_dia = self.acompanhamento_particular_payload()
        payload_dia['total_periodo'] = 3
        payload_dia['valor_total_periodo'] = '715.50'
        payload_dia['resumo_status'] = [
            {
                'status': 'PENDENTE_EMISSAO',
                'quantidade': 1,
                'valor_total': '385.50',
            },
            {
                'status': 'AGUARDANDO_RECEBIMENTO',
                'quantidade': 1,
                'valor_total': '120.00',
            },
            {
                'status': 'EMITIDA_AMBIENTE_NACIONAL',
                'quantidade': 1,
                'valor_total': '210.00',
            },
        ]

        def responder(path, params=None):
            if path.endswith('/empresas-emissoras'):
                return self.empresas_payload()
            if params['data_inicio'] == '2026-07-01':
                return payload_mes
            return payload_dia

        api_get.side_effect = responder

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
            },
        )

        self.assertEqual(response.status_code, 200)
        cards = {
            card['label']: card for card in response.context['resumo_cards']
        }
        self.assertEqual(
            cards['Total Particular, Prontorede e Pronto Check Up'],
            {
                'label': 'Total Particular, Prontorede e Pronto Check Up',
                'quantidade': 3,
                'detalhe': 'Valor total: R$ 715,50',
                'classe': 'total',
            },
        )
        self.assertEqual(
            cards['Recebidos sem NFS-e'],
            {
                'label': 'Recebidos sem NFS-e',
                'quantidade': 1,
                'detalhe': 'Valor total: R$ 385,50',
                'classe': 'erro',
            },
        )
        self.assertEqual(
            cards['Aguardando recebimento no MV']['quantidade'],
            1,
        )
        self.assertEqual(
            cards['NFS-e no Ambiente Nacional']['detalhe'],
            'Valor total: R$ 210,00',
        )
        self.assertNotIn('NFS-e localizada no ISS', cards)
        self.assertNotIn('NFS-e emitida pelo sistema', cards)
        self.assertNotIn('Sem solicitação', cards)
        self.assertNotIn('Aguardando validação', cards)
        self.assertEqual(
            sum(
                card['quantidade']
                for label, card in cards.items()
                if label != 'Total Particular, Prontorede e Pronto Check Up'
            ),
            cards['Total Particular, Prontorede e Pronto Check Up']['quantidade'],
        )
        self.assertEqual(
            response.context['emissao_dia'],
            {
                'percentual': 33.3,
                'angulo': 60.0,
                'valor_emitido': 'R$ 210,00',
                'valor_nao_emitido': 'R$ 505,50',
                'quantidade_emitida': 1,
                'quantidade_nao_emitida': 2,
            },
        )
        self.assertContains(response, 'Total Particular, Prontorede e Pronto Check Up')
        self.assertContains(response, 'Recebidos sem NFS-e')
        self.assertContains(response, 'Aguardando recebimento no MV')
        self.assertContains(response, 'NFS-e no Ambiente Nacional')
        self.assertNotContains(response, 'Atendimentos validados')
        self.assertContains(response, 'Resumo do dia 29/07/2026')
        self.assertContains(response, 'Emissão de NFS-e')
        self.assertContains(response, 'Progresso por quantidade no dia')
        self.assertNotContains(response, 'Progresso financeiro do mês')
        self.assertContains(response, 'Emitido em NFS-e')
        self.assertContains(response, 'Não emitido em NFS-e')
        self.assertContains(response, '<span>NFS-e emitidas</span>')
        self.assertContains(response, '<strong>1 atendimento</strong>')
        self.assertContains(response, '<span>Valor: R$ 210,00</span>')
        self.assertContains(response, '<strong>2 atendimentos</strong>')
        self.assertContains(response, '<span>Valor: R$ 505,50</span>')
        self.assertNotContains(response, '<span>emitido</span>')
        self.assertNotContains(response, 'Faturamento NFS-e')
        self.assertNotContains(response, 'Faturado em NFS-e')
        self.assertNotContains(response, 'Não faturado')
        self.assertContains(
            response,
            'class="particular-billing-gauge-progress"',
        )
        self.assertContains(response, 'stroke-dasharray: 33.3 100;')
        self.assertContains(response, 'rotate(60.0 60 58)')
        html = response.content.decode()
        self.assertLess(
            html.index('<span>Recebidos sem NFS-e</span>'),
            html.index('<span>Aguardando recebimento no MV</span>'),
        )
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.particular-month-overview\n'
            '  .particular-summary-card--erro {\n'
            '  grid-row: 3;\n'
            '  grid-column: 2;',
            css,
        )
        self.assertContains(
            response,
            'Selecione um dia para atualizar os indicadores e a fila.',
        )
        self.assertNotContains(
            response,
            'Selecione um dia para atualizar a fila.',
        )

    def acompanhamento_pendencias_payload(self):
        payload = self.acompanhamento_particular_payload()
        base = {
            'codigo_convenio': 59,
            'convenio': 'PRONTO_CHECKUP',
            'tipo_atendimento': 'Externo',
            'data_atendimento': '2026-07-29T00:00:00',
            'data_alta': None,
            'quantidade_lancamentos': 1,
            'solicitacao_id': None,
            'solicitacao': None,
            'arquivo_disponivel': False,
        }
        payload['atendimentos'] = [
            {
                **base,
                'codigo_atendimento': 555001,
                'codigo_paciente': 1,
                'nome_paciente': 'PACIENTE RECEBIDO FICTICIO',
                'valor_conta': '150.00',
                'status': 'PENDENTE_EMISSAO',
                'recebido_mv': True,
                'recebimento_origem': 'TESOURARIA',
                'recebimento_data': '2026-07-29T09:40:00',
                'recebimento_valor': '150.00',
            },
            {
                **base,
                'codigo_atendimento': 555002,
                'codigo_paciente': 2,
                'nome_paciente': 'PACIENTE SEM RECEBIMENTO FICTICIO',
                'valor_conta': '80.00',
                'status': 'AGUARDANDO_RECEBIMENTO',
                'recebido_mv': False,
            },
        ]
        payload['total'] = 2
        return payload

    @patch('core.views.api_get')
    def test_acompanhamento_exibe_recebimento_no_mv(self, api_get):
        self.configurar_api_acompanhamento(
            api_get,
            self.acompanhamento_pendencias_payload(),
        )

        response = self.client.get(
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15&data_selecionada=2026-07-29'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<small>Recebido no MV</small>')
        self.assertContains(response, 'Recebido sem NFS-e')
        self.assertContains(response, 'Aguardando recebimento no MV')
        self.assertContains(response, 'Tesouraria (contas a receber)')
        self.assertContains(response, 'R$ 150,00')
        self.assertContains(
            response,
            'Sem recebimento registrado no MV para este atendimento.',
        )
        self.assertContains(response, 'Pronto Check Up')
        self.assertNotContains(response, 'Dados da solicitação')
        self.assertNotContains(response, '>Solicitar nota</a>')
        solicitacoes = response.context['solicitacoes']
        self.assertEqual(
            solicitacoes[0]['recebimento_data_formatada'],
            '29/07/2026',
        )
        self.assertEqual(solicitacoes[1]['recebido_mv'], False)

    @patch('core.views.api_get')
    def test_acompanhamento_exibe_nfse_do_ambiente_nacional(self, api_get):
        payload = self.acompanhamento_pendencias_payload()
        chave = '2304400' + '9' * 41 + 'AB'
        payload['atendimentos'][0].update({
            'status': 'EMITIDA_AMBIENTE_NACIONAL',
            'nfse_origem': 'AMBIENTE_NACIONAL',
            'chave_acesso_nfse': chave,
            'numero_nfse': '1234',
            'valor_nfse': '150.00',
            'cnpj_emissor': '00000000000191',
            'razao_social_emissor': 'EMPRESA FICTICIA LTDA',
            'nfse_externa_row_hash': 'nacional-1',
            'arquivo_disponivel': True,
        })
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15&data_selecionada=2026-07-29'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NFS-e emitida no Ambiente Nacional')
        self.assertContains(response, 'Emissor Nacional (nfse.gov.br)')
        self.assertContains(response, chave)
        self.assertContains(response, '1234')
        self.assertContains(response, '>Visualizar NFS-e do Nacional</a>')
        self.assertContains(
            response,
            '/requisicao/nfse-externas/nacional-1/pdf/?download=true',
        )
        self.assertNotContains(response, 'Baixar PDF do ISS')
        self.assertNotContains(response, 'o download pede captcha')
        self.assertTrue(response.context['solicitacoes'][0]['nfse_emitida'])

    @patch('core.views.api_get')
    def test_acompanhamento_filtros_de_convenio_e_status(self, api_get):
        self.configurar_api_acompanhamento(
            api_get,
            self.acompanhamento_pendencias_payload(),
        )

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
                'convenio': 'PRONTO_CHECKUP',
                'status': 'AGUARDANDO_RECEBIMENTO',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<option value="PRONTO_CHECKUP" selected>'
            'Pronto Check Up</option>',
        )
        self.assertEqual(
            [status for status, _label in response.context[
                'status_options'
            ]],
            [
                'PENDENTE_EMISSAO',
                'AGUARDANDO_RECEBIMENTO',
                'EMITIDA_AMBIENTE_NACIONAL',
                'EMITIDA_DIRETAMENTE_ISS',
                'EMITIDA',
            ],
        )
        chamadas = [
            chamada.args[1]
            for chamada in api_get.call_args_list
            if chamada.args[0].endswith('/acompanhamento-particular')
        ]
        self.assertTrue(chamadas)
        self.assertTrue(
            all(
                params['convenio'] == 'PRONTO_CHECKUP'
                and params['status'] == 'AGUARDANDO_RECEBIMENTO'
                for params in chamadas
                if 'status' in params
            )
        )

    @patch('core.views.api_get')
    def test_acompanhamento_particular_encaminha_filtros(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        payload['atendimentos'] = [payload['atendimentos'][1]]
        payload['total'] = 1
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
                'codigo_atendimento': '123457',
                'nome_paciente': 'João',
                'tipo_atendimento': 'Urgência',
                'convenio': 'PRONTOREDE',
                'status': 'PENDENTE_EMISSAO',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'JOÃO EM PROCESSAMENTO')
        self.assertContains(
            response,
            '<option value="PENDENTE_EMISSAO" selected>',
        )
        self.assertContains(
            response,
            '<option value="PRONTOREDE" selected>Prontorede</option>',
        )
        hoje = date.today().isoformat()
        self.assertEqual(
            response.context['limpar_url'],
            f'?data_referencia={hoje}&data_selecionada={hoje}',
        )
        self.assertNotIn(
            'codigo_atendimento',
            response.context['limpar_url'],
        )
        self.assertNotIn(
            'nome_paciente',
            response.context['limpar_url'],
        )
        self.assertNotIn(
            'tipo_atendimento',
            response.context['limpar_url'],
        )
        self.assertNotIn(
            'convenio',
            response.context['limpar_url'],
        )
        self.assertNotIn(
            'status',
            response.context['limpar_url'],
        )
        self.assertContains(
            response,
            f'href="?data_referencia={hoje}&amp;'
            f'data_selecionada={hoje}">Limpar</a>',
        )
        api_get.assert_has_calls(
            [
                call(
                    '/app_glosas/requisicoes/'
                    'acompanhamento-particular',
                    {
                        'data_inicio': '2026-07-01',
                        'data_fim': '2026-07-31',
                        'codigo_atendimento': 123457,
                        'nome_paciente': 'João',
                        'tipo_atendimento': 'Urgência',
                        'convenio': 'PRONTOREDE',
                        'status': 'PENDENTE_EMISSAO',
                        'limit': 1,
                        'offset': 0,
                    },
                ),
                call(
                    '/app_glosas/requisicoes/'
                    'acompanhamento-particular',
                    {
                        'data_inicio': '2026-07-29',
                        'data_fim': '2026-07-29',
                        'codigo_atendimento': 123457,
                        'nome_paciente': 'João',
                        'tipo_atendimento': 'Urgência',
                        'convenio': 'PRONTOREDE',
                        'status': 'PENDENTE_EMISSAO',
                        'limit': 10,
                        'offset': 0,
                    },
                ),
            ],
            any_order=True,
        )

    @patch('core.views.api_get')
    def test_filtro_por_atendimento_seleciona_dia_com_resultado(
        self,
        api_get,
    ):
        payload_calendario = self.acompanhamento_particular_payload()
        payload_calendario['resumo_diario'] = [{
            'data': '2026-07-30',
            'total': 1,
            'emitidas': 0,
            'pendentes': 1,
            'valor_total': '1155.00',
            'resumo_status': [],
            'pacientes': [{
                'nome': 'MANOEL ARRUDA CAVALCANTE',
                'inicial': 'M',
                'status': 'ERRO_EMISSAO',
            }],
            'pacientes_restantes': 0,
        }]
        payload_dia_vazio = {
            **payload_calendario,
            'atendimentos': [],
            'total': 0,
            'limit': 10,
            'offset': 0,
        }

        def responder(path, params=None):
            if path.endswith('/empresas-emissoras'):
                return self.empresas_payload()
            if params['data_inicio'] == '2026-07-01':
                return payload_calendario
            return payload_dia_vazio

        api_get.side_effect = responder

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'codigo_atendimento': '340080',
                'data_referencia': '2026-07-31',
                'data_selecionada': '2026-07-31',
                'selecionar_dia_resultado': '1',
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/acompanhamento-particular/'
            '?codigo_atendimento=340080'
            '&data_referencia=2026-07-31'
            '&data_selecionada=2026-07-30',
            fetch_redirect_response=False,
        )

    @patch('core.views.api_get')
    def test_filtro_por_erro_seleciona_dia_com_status(
        self,
        api_get,
    ):
        payload_calendario = self.acompanhamento_particular_payload()
        payload_calendario['resumo_diario'] = [{
            'data': '2026-07-30',
            'total': 40,
            'emitidas': 0,
            'pendentes': 40,
            'valor_total': '42000.00',
            'resumo_status': [{
                'status': 'ERRO_EMISSAO',
                'quantidade': 1,
                'valor_total': '1155.00',
            }],
            'pacientes': [],
            'pacientes_restantes': 40,
        }]
        payload_dia_vazio = {
            **payload_calendario,
            'atendimentos': [],
            'total': 0,
            'limit': 10,
            'offset': 0,
        }

        def responder(path, params=None):
            if path.endswith('/empresas-emissoras'):
                return self.empresas_payload()
            if params['data_inicio'] == '2026-07-01':
                return payload_calendario
            return payload_dia_vazio

        api_get.side_effect = responder

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'status': 'ERRO_EMISSAO',
                'data_referencia': '2026-07-31',
                'data_selecionada': '2026-07-31',
                'selecionar_dia_resultado': '1',
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/acompanhamento-particular/'
            '?status=ERRO_EMISSAO'
            '&data_referencia=2026-07-31'
            '&data_selecionada=2026-07-30',
            fetch_redirect_response=False,
        )
        self.assertNotIn(
            'selecionar_dia_resultado',
            response['Location'],
        )

    @patch('core.views.api_get')
    def test_acompanhamento_particular_monta_visao_mensal(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        payload['resumo_diario'][0]['pacientes_restantes'] = 2
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-label="Mês anterior"')
        self.assertContains(response, 'aria-label="Próximo mês"')
        self.assertContains(response, 'rel="prev"')
        self.assertContains(response, 'rel="next"')
        self.assertContains(response, '07/2026')
        self.assertContains(response, '>Dom</span>')
        self.assertContains(response, '>Sáb</span>')
        self.assertContains(
            response,
            'class="particular-calendar-day-total"',
        )
        self.assertContains(response, '>Atendimentos</span>')
        self.assertContains(response, 'aria-label="3 atendimentos"')
        self.assertContains(response, '>+2</span>')
        self.assertContains(response, 'aria-current="date"')

    @patch('core.views.api_get')
    def test_acompanhamento_particular_consulta_mes_e_dia_em_paralelo(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        barreira = Barrier(3)

        def responder(path, _params=None):
            barreira.wait(timeout=1)
            if path == '/app_glosas/requisicoes/empresas-emissoras':
                return self.empresas_payload()
            return payload

        api_get.side_effect = responder

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '07/2026')

    @patch('core.views.api_get')
    def test_acompanhamento_particular_reutiliza_resumo_ao_trocar_dia(
        self,
        api_get,
    ):
        self.configurar_api_acompanhamento(api_get)
        url = '/requisicao/acompanhamento-particular/'

        primeira_resposta = self.client.get(
            url,
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
            },
        )
        self.assertEqual(primeira_resposta.status_code, 200)

        api_get.reset_mock()
        segunda_resposta = self.client.get(
            url,
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-30',
            },
        )

        self.assertEqual(segunda_resposta.status_code, 200)
        self.assertEqual(api_get.call_count, 2)
        self.assertNotIn(
            call(
                '/app_glosas/requisicoes/'
                'acompanhamento-particular',
                {
                    'data_inicio': '2026-07-01',
                    'data_fim': '2026-07-31',
                    'codigo_atendimento': '',
                    'nome_paciente': '',
                    'tipo_atendimento': '',
                    'convenio': '',
                    'status': '',
                    'limit': 1,
                    'offset': 0,
                },
            ),
            api_get.call_args_list,
        )
        self.assertIn(
            call(
                '/app_glosas/requisicoes/'
                'acompanhamento-particular',
                {
                    'data_inicio': '2026-07-30',
                    'data_fim': '2026-07-30',
                    'codigo_atendimento': '',
                    'nome_paciente': '',
                    'tipo_atendimento': '',
                    'convenio': '',
                    'status': '',
                    'limit': 10,
                    'offset': 0,
                },
            ),
            api_get.call_args_list,
        )

    def test_acompanhamento_particular_ajusta_cards_sem_scroll_horizontal(
        self,
    ):
        css = Path(finders.find('css/app.css')).read_text()

        self.assertIn('margin-left: -0.42rem;', css)
        self.assertIn('.particular-patient-bubble--cor-8 {', css)
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .particular-calendar-day-count {\n'
            '  position: absolute;\n'
            '  top: 46%;\n'
            '  left: 50%;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .particular-calendar-day-count > span {\n'
            '  color: #718791;\n'
            '  font-size: 0.58rem;\n'
            '  font-weight: 850;',
            css,
        )
        self.assertIn(
            '.particular-calendar-day.is-selected {\n'
            '  border: 3px solid #e38a16;\n'
            '  background: #fff8ed;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.particular-calendar-day {\n'
            '  position: relative;\n'
            '  display: block;\n'
            '  min-height: 5.6rem;\n'
            '  padding: 0.42rem;\n'
            '  border-width: 2px;',
            css,
        )
        self.assertIn(
            '.particular-patient-bubbles {\n'
            '  position: absolute;\n'
            '  bottom: 0.3rem;\n'
            '  left: 0.4rem;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.particular-queue-scroll {\n'
            '  overflow-x: hidden;\n'
            '  overflow-y: auto;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.workflow-request-card {\n'
            '  width: 100%;\n'
            '  min-width: 0;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .particular-queue-panel .results-heading {\n'
            '  display: grid;\n'
            '  width: 100%;\n'
            '  grid-template-columns: minmax(0, 1fr) auto;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .particular-queue-panel .collapse-actions {\n'
            '  align-items: center;\n'
            '  flex-direction: row;\n'
            '  justify-self: end;',
            css,
        )
        self.assertIn(
            '"chevron attendance patient type convenio location value status";',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.workflow-request-field--convenio {\n'
            '  grid-area: convenio;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.workflow-request-header strong {\n'
            '  overflow: hidden;\n'
            '  font-size: 0.56rem;',
            css,
        )
        self.assertIn(
            '  text-overflow: ellipsis;\n'
            '  white-space: nowrap;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.workflow-request-details {\n'
            '  grid-template-columns: repeat(7, minmax(0, 1fr));',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .workflow-particular-patient-details {\n'
            '  grid-template-columns: repeat(4, minmax(0, 1fr));',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .workflow-particular-request-details {\n'
            '  grid-template-columns: repeat(3, minmax(0, 1fr));',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .workflow-detail-sections--emitted '
            '.workflow-request-details {\n'
            '  grid-template-columns: repeat(6, minmax(0, 1fr));',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .workflow-request-details > span.is-wide {\n'
            '  grid-column: span 1;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .workflow-attendance-items-table table {\n'
            '  min-width: 0;\n'
            '  table-layout: fixed;',
            css,
        )
        self.assertNotIn(
            '.particular-dashboard-page--daily '
            '.workflow-request-list {\n'
            '  min-width: 68rem;',
            css,
        )

    @patch('core.views.api_get')
    def test_acompanhamento_particular_usa_paginacao_padrao_com_filtros(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        payload['atendimentos'] = [payload['atendimentos'][1]]
        payload['total'] = 21
        payload['limit'] = 10
        payload['offset'] = 10
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
                'codigo_atendimento': '123457',
                'nome_paciente': 'João',
                'tipo_atendimento': 'Urgência',
                'convenio': 'PRONTOREDE',
                'status': 'PROCESSANDO',
                'page': '2',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="particular-page-select"')
        self.assertContains(
            response,
            'results-toolbar workflow-request-toolbar '
            'particular-queue-toolbar',
        )
        self.assertContains(response, 'Página 2 de 3')
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.particular-dashboard-page--daily '
            '.particular-queue-toolbar {\n'
            '  align-items: center;\n'
            '  flex-direction: row;\n'
            '  justify-content: flex-end;',
            css,
        )
        self.assertIn(
            '.particular-dashboard-page--daily\n'
            '  .particular-queue-toolbar .pagination-control {\n'
            '  align-items: center;\n'
            '  flex-direction: row;\n'
            '  margin-left: auto;',
            css,
        )
        pagination = response.context['pagination']
        query = (
            'codigo_atendimento=123457&nome_paciente=Jo%C3%A3o'
            '&tipo_atendimento=Urg%C3%AAncia&convenio=PRONTOREDE'
            '&status=PROCESSANDO'
            '&data_referencia=2026-07-15'
            '&data_selecionada=2026-07-29'
        )
        self.assertEqual(
            pagination['previous_url'],
            f'?{query}&page=1',
        )
        self.assertEqual(
            pagination['next_url'],
            f'?{query}&page=3',
        )
        self.assertIn(
            call(
                '/app_glosas/requisicoes/acompanhamento-particular',
                {
                    'data_inicio': '2026-07-29',
                    'data_fim': '2026-07-29',
                    'codigo_atendimento': 123457,
                    'nome_paciente': 'João',
                    'tipo_atendimento': 'Urgência',
                    'convenio': 'PRONTOREDE',
                    'status': 'PROCESSANDO',
                    'limit': 10,
                    'offset': 10,
                },
            ),
            api_get.call_args_list,
        )

    @patch('core.views.api_post')
    @patch('core.views.api_put')
    def test_acompanhamento_particular_valida_sem_perder_selecao_do_dia(
        self,
        api_put,
        api_post,
    ):
        url = (
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15'
            '&data_selecionada=2026-07-29'
        )

        response = self.client.post(
            url,
            {
                'solicitacao_id': '17',
                'decisao': 'VALIDADA',
                'empresa_emissora_id': '3',
            },
        )

        self.assertRedirects(
            response,
            url,
            fetch_redirect_response=False,
        )
        api_put.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/'
            '17/empresa-emissora',
            {'empresa_emissora_id': 3},
        )
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/17/validacao',
            {
                'decisao': 'VALIDADA',
                'motivo_recusa': None,
            },
        )

    @patch('core.views.api_post')
    def test_acompanhamento_particular_recusa_sem_perder_selecao_do_dia(
        self,
        api_post,
    ):
        url = (
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15'
            '&data_selecionada=2026-07-29'
        )

        response = self.client.post(
            url,
            {
                'solicitacao_id': '17',
                'decisao': 'RECUSADA',
                'motivo_recusa': 'CPF precisa ser corrigido.',
            },
        )

        self.assertRedirects(
            response,
            url,
            fetch_redirect_response=False,
        )
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/17/validacao',
            {
                'decisao': 'RECUSADA',
                'motivo_recusa': 'CPF precisa ser corrigido.',
            },
        )

    @patch('core.views.api_get')
    def test_acompanhamento_mantem_validadas_e_recusadas_na_fila(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        payload['atendimentos'][0]['status'] = 'VALIDADA'
        payload['atendimentos'][0]['workflow_status'] = 'VALIDADA'
        payload['atendimentos'][0]['solicitacao']['status'] = 'VALIDADA'
        payload['atendimentos'][1]['status'] = 'RECUSADA'
        payload['atendimentos'][1]['workflow_status'] = 'RECUSADA'
        payload['atendimentos'][1]['solicitacao']['status'] = 'RECUSADA'
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/',
            {
                'data_referencia': '2026-07-15',
                'data_selecionada': '2026-07-29',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'MARIA DA SILVA')
        self.assertContains(response, 'JOÃO EM PROCESSAMENTO')
        self.assertContains(response, 'Validada para emissão')
        self.assertContains(response, 'Solicitação recusada')
        self.assertNotContains(response, 'Confirmar validação')
        self.assertNotContains(response, 'Recusar dados')

    def test_consulta_atendimento_exibe_erros_amigaveis(self):
        response = self.client.get('/requisicao/solicitacao-nota/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Number.isSafeInteger(numericCode)')
        self.assertContains(response, 'response.json().catch(() => null)')
        self.assertContains(
            response,
            'Não foi possível consultar o atendimento agora.',
        )
        self.assertContains(
            response,
            'Sua sessão expirou. Atualize a página e entre novamente.',
        )
        self.assertContains(
            response,
            'Atendimento não encontrado. Confira o código informado.',
        )
        self.assertNotContains(response, 'setStatus(error.message')

    def test_campos_monetarios_livres_usam_mascara_compartilhada(self):
        templates_dir = Path(__file__).resolve().parent.parent / 'templates'
        fields = (
            ('solicitacao_nota.html', 'name="valor_nota"'),
            ('solicitacoes_nota.html', 'name="valor_nota"'),
            ('recebimentos.html', 'name="valor_recebido"'),
            ('remessas.html', 'name="valor_total"'),
            (
                'conciliacoes_sem_recebimento.html',
                'name="valor_glosado_{{ remessa.cd_remessa }}"',
            ),
            (
                'conciliacoes_sem_recebimento.html',
                'name="valor_recebido_{{ remessa.cd_remessa }}"',
            ),
        )

        for template_name, field_name in fields:
            with self.subTest(
                template=template_name,
                field=field_name,
            ):
                template = (templates_dir / template_name).read_text()
                field_position = template.index(field_name)
                input_start = template.rfind('<input', 0, field_position)
                input_end = template.index('>', field_position)
                input_html = template[input_start : input_end + 1]

                self.assertIn('data-money-input', input_html)
                self.assertIn('inputmode="numeric"', input_html)

        base_template = (templates_dir / 'base.html').read_text()
        self.assertIn("const selector = '[data-money-input]';", base_template)
        self.assertIn(".replace(/\\D/g, '')", base_template)
        self.assertIn(
            "document.addEventListener('formdata'",
            base_template,
        )

    @patch('core.views.api_get')
    def test_workflow_e_emissao_usam_a_mesma_nova_navbar(self, api_get):
        api_get.return_value = self.lista_payload()

        for path in (
            '/requisicao/workflow-solicitacoes/',
            '/requisicao/emissao-nfse/',
        ):
            with self.subTest(path=path):
                response = self.client.get(path)

                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                financeiro_inicio = html.index(
                    '<span class="nav-label">Financeiro</span>'
                )
                solicitacao_inicio = html.index(
                    '<span class="nav-label">Solicitação</span>'
                )
                administrativo_inicio = html.index(
                    '<span class="nav-label">Administrativo</span>'
                )
                menu_financeiro = html[
                    financeiro_inicio:solicitacao_inicio
                ]
                menu_solicitacao = html[
                    solicitacao_inicio:administrativo_inicio
                ]

                self.assertIn(
                    '<span class="nav-label">Solicitações Notas</span>',
                    menu_financeiro,
                )
                self.assertIn(
                    '<span class="nav-label">Follow-Up Solicitações</span>',
                    menu_financeiro,
                )
                self.assertIn(
                    '<span class="nav-label">Emissão NFS-e</span>',
                    menu_financeiro,
                )
                self.assertNotIn(
                    '<span class="nav-label">Solicitar Nota</span>',
                    menu_financeiro,
                )
                self.assertNotIn(
                    '<span class="nav-label">Solicitações cadastradas</span>',
                    menu_financeiro,
                )
                self.assertNotIn(
                    '<span class="nav-label">Solicitações Recusas</span>',
                    menu_financeiro,
                )
                self.assertIn(
                    '<span class="nav-label">Solicitar Nota</span>',
                    menu_solicitacao,
                )
                self.assertIn(
                    '<span class="nav-label">Solicitações cadastradas</span>',
                    menu_solicitacao,
                )
                self.assertIn(
                    '<span class="nav-label">Solicitações Recusas</span>',
                    menu_solicitacao,
                )

    @patch('core.views.api_get')
    def test_consulta_atendimento_para_preenchimento_automatico(
        self,
        api_get,
    ):
        api_get.return_value = self.atendimento_payload()

        response = self.client.get(
            '/requisicao/solicitacao-nota/atendimentos/123456/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.atendimento_payload())
        api_get.assert_has_calls(
            [
                call('/app_glosas/requisicoes/atendimentos/123456'),
                call(
                    '/app_glosas/requisicoes/atendimentos/'
                    '123456/solicitacoes'
                ),
            ]
        )

    @patch('core.views.api_get')
    def test_consulta_reutiliza_cache_por_codigo_de_atendimento(
        self,
        api_get,
    ):
        api_get.return_value = self.atendimento_payload()

        primeira = self.client.get(
            '/requisicao/solicitacao-nota/atendimentos/123456/'
        )
        segunda = self.client.get(
            '/requisicao/solicitacao-nota/atendimentos/123456/'
        )

        self.assertEqual(primeira.status_code, 200)
        self.assertEqual(segunda.status_code, 200)
        self.assertEqual(segunda.json(), self.atendimento_payload())
        self.assertEqual(
            api_get.call_args_list.count(
                call('/app_glosas/requisicoes/atendimentos/123456')
            ),
            1,
        )
        self.assertEqual(
            api_get.call_args_list.count(
                call(
                    '/app_glosas/requisicoes/atendimentos/'
                    '123456/solicitacoes'
                )
            ),
            2,
        )

    @patch('core.views.api_get')
    def test_formulario_e_ajax_compartilham_cache_do_atendimento(
        self,
        api_get,
    ):
        atendimento = self.atendimento_payload()
        atendimento['procedimentos_atendimento'].append(
            {
                'codigo': '10101039',
                'descricao': 'CONSULTA EM PRONTO SOCORRO',
                'grupo': 'HONORÁRIOS MÉDICOS',
                'convenio': 'ISSEC',
                'convenio_elegivel_nfse': False,
                'quantidade': '1',
                'valor_total': '210.00',
                'realizado_em': '2026-07-23T09:45:00',
                'prestador': 'DR. CONVÊNIO',
            }
        )
        atendimento['valor_total_procedimentos'] = '595.50'
        api_get.return_value = atendimento

        ajax = self.client.get(
            '/requisicao/solicitacao-nota/atendimentos/123456/'
        )
        pagina = self.client.get(
            '/requisicao/solicitacao-nota/?codigo_atendimento=123456'
        )

        self.assertEqual(ajax.status_code, 200)
        self.assertEqual(pagina.status_code, 200)
        self.assertContains(pagina, 'MARIA DA SILVA')
        self.assertContains(pagina, 'CONVÊNIO TESTE')
        self.assertContains(pagina, 'name="valor_nota"')
        self.assertContains(pagina, 'Procedimentos e exames realizados')
        self.assertContains(pagina, 'ECOCARDIOGRAMA TRANSTORÁCICO')
        self.assertContains(pagina, 'CONSULTA EM PRONTO SOCORRO')
        self.assertContains(pagina, 'EXAMES CARDIOLÓGICOS')
        self.assertContains(pagina, '<th>Convênio</th>', html=True)
        self.assertContains(
            pagina,
            'note-request-convenio--elegivel',
        )
        self.assertContains(pagina, 'PARTICULAR')
        self.assertContains(pagina, 'note-request-convenio--outro')
        self.assertContains(pagina, 'ISSEC')
        self.assertContains(pagina, 'R$ 385,50')
        self.assertContains(pagina, 'R$ 595,50')
        self.assertContains(pagina, 'Total geral')
        self.assertIn(
            'value="R$ 385,50"',
            pagina.content.decode(),
        )
        self.assertContains(
            pagina,
            'O valor da nota soma somente os procedimentos dos convênios '
            'Particular e Prontorede.',
        )
        self.assertContains(pagina, '23/07/2026 10:30')
        self.assertContains(pagina, 'DR. TESTE')
        self.assertNotContains(
            pagina,
            'Informações recuperadas da view HPC_V_PACIENTES.',
        )
        html = pagina.content.decode()
        cabecalho_tabela_inicio = html.index('<th>Código</th>')
        cabecalho_tabela_fim = html.index('</tr>', cabecalho_tabela_inicio)
        cabecalho_tabela = html[
            cabecalho_tabela_inicio:cabecalho_tabela_fim
        ]
        self.assertLess(
            cabecalho_tabela.index('<th>Convênio</th>'),
            cabecalho_tabela.index('<th>Quantidade</th>'),
        )
        procedimento_inicio = html.index('id="procedimento"')
        procedimento_fim = html.index('</textarea>', procedimento_inicio)
        procedimento_textarea = html[
            procedimento_inicio:procedimento_fim
        ]
        self.assertIn(
            'ECOCARDIOGRAMA TRANSTORÁCICO',
            procedimento_textarea,
        )
        self.assertNotIn('40304361', procedimento_textarea)
        self.assertNotIn(
            '10101039 - CONSULTA EM PRONTO SOCORRO',
            procedimento_textarea,
        )
        self.assertIn(
            'eligibleAttendanceTotal(payload)',
            html,
        )
        self.assertIn(
            'const items = eligibleAttendanceItems(payload);',
            html,
        )
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.note-request-convenio--elegivel {\n'
            '  background: #eaf9f1;\n'
            '  color: #176c4b;',
            css,
        )
        self.assertIn(
            '.note-request-convenio--outro {\n'
            '  background: #fff1ef;\n'
            '  color: #a33127;',
            css,
        )
        codigo_posicao = html.index('id="codigo-atendimento"')
        codigo_input = html[codigo_posicao - 100 : codigo_posicao + 300]
        self.assertIn('type="text"', codigo_input)
        self.assertNotIn('type="number"', codigo_input)
        self.assertLess(
            html.index('name="local"'),
            html.index('name="valor_nota"'),
        )
        self.assertLess(
            html.index('name="valor_nota"'),
            html.index('name="procedimento"'),
        )
        self.assertLess(
            html.index('name="procedimento"'),
            html.index('class="note-request-actions"'),
        )
        self.assertEqual(
            api_get.call_args_list.count(
                call('/app_glosas/requisicoes/atendimentos/123456')
            ),
            1,
        )
        self.assertEqual(
            api_get.call_args_list.count(
                call(
                    '/app_glosas/requisicoes/atendimentos/'
                    '123456/solicitacoes'
                )
            ),
            2,
        )

    @patch('core.views.api_get')
    def test_solicitar_nota_exibe_historico_emitido_e_link_do_pdf(
        self,
        api_get,
    ):
        atendimento = self.atendimento_payload()
        historico = {
            'solicitacoes': [
                {
                    'id': 17,
                    'local': 'Clinica 1',
                    'procedimento': (
                        '40304361 - ECOCARDIOGRAMA TRANSTORÁCICO'
                    ),
                    'valor_nota': '385.50',
                    'cadastrado_por': 'Beatriz Financeiro',
                    'status': 'EMITIDA',
                    'ativo': True,
                    'data_criacao': '2026-07-25T14:30:00',
                    'validado_em': '2026-07-25T15:00:00',
                    'emissao_id': 42,
                    'status_emissao': 'EMITIDA',
                    'numero_nfse': '98765',
                    'arquivo_disponivel': True,
                }
            ],
            'total': 1,
        }
        api_get.side_effect = lambda path, params=None: (
            historico
            if path.endswith('/solicitacoes')
            else atendimento
        )

        response = self.client.get(
            '/requisicao/solicitacao-nota/?codigo_atendimento=123456'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Solicitações anteriores deste atendimento',
        )
        self.assertContains(response, 'Solicitação #17')
        self.assertContains(response, 'Solicitada por')
        self.assertContains(response, 'Beatriz Financeiro')
        self.assertContains(response, 'NFS-e emitida')
        self.assertContains(response, '98765')
        self.assertContains(response, 'Visualizar NFS-e')
        self.assertContains(
            response,
            '/requisicao/emissao-nfse/itens/42/pdf/?download=false',
        )

    @patch('core.views.api_post')
    def test_cadastra_solicitacao_e_redireciona(self, api_post):
        api_post.return_value = {
            **self.atendimento_payload(),
            'id': 1,
            'local': 'Clinica 1',
            'procedimento': 'Consulta cardiológica',
            'valor_nota': '60.75',
            'cadastrado_por': 'Amoras',
        }

        response = self.client.post(
            '/requisicao/solicitacao-nota/',
            {
                'codigo_atendimento': '123456',
                'local': 'Clinica 1',
                'procedimento': 'Consulta cardiológica',
                'valor_nota': 'R$ 60,75',
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Solicitação de nota cadastrada com sucesso.',
        )
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota',
            {
                'codigo_atendimento': 123456,
                'local': 'Clinica 1',
                'procedimento': 'Consulta cardiológica',
                'valor_nota': '60.75',
            },
        )

    @patch('core.views.api_post')
    def test_cadastro_originado_no_acompanhamento_retorna_para_card(
        self,
        api_post,
    ):
        retorno = (
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15'
            '&data_selecionada=2026-07-29'
            '&convenio=PARTICULAR'
        )
        session = self.client.session
        session[ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY] = {
            'key': 'resumo-anterior',
            'payload': {'total_periodo': 1},
        }
        session.save()
        atendimento_path = (
            f'{REQUISICOES_NOTA_PATH}/atendimentos/123456'
        )
        atendimento_cache_key = build_api_cache_key(
            ATENDIMENTO_NOTA_CACHE_NAMESPACE,
            atendimento_path,
        )
        cache.set(
            atendimento_cache_key,
            {'codigo_atendimento': 123456},
            300,
        )

        response = self.client.post(
            '/requisicao/solicitacao-nota/',
            {
                'codigo_atendimento': '123456',
                'local': 'Clinica 1',
                'procedimento': 'Consulta cardiológica',
                'valor_nota': 'R$ 60,75',
                'retorno': retorno,
            },
        )

        self.assertRedirects(
            response,
            retorno,
            fetch_redirect_response=False,
        )
        self.assertNotIn(
            ACOMPANHAMENTO_PARTICULAR_CALENDARIO_SESSION_KEY,
            self.client.session,
        )
        self.assertIsNone(cache.get(atendimento_cache_key))
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota',
            {
                'codigo_atendimento': 123456,
                'local': 'Clinica 1',
                'procedimento': 'Consulta cardiológica',
                'valor_nota': '60.75',
            },
        )

    @patch('core.views.get_cached_atendimento_nota')
    @patch('core.views.api_post')
    def test_cadastro_exige_valor_informado_pelo_usuario(
        self,
        api_post,
        get_cached_atendimento,
    ):
        get_cached_atendimento.return_value = self.atendimento_payload()

        response = self.client.post(
            '/requisicao/solicitacao-nota/',
            {
                'codigo_atendimento': '123456',
                'local': 'Clinica 1',
                'procedimento': 'Consulta cardiológica',
                'valor_nota': '',
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Informe um valor da nota maior que zero.',
        )
        api_post.assert_not_called()

    @patch('core.views.api_get')
    def test_lista_exibe_expansao_e_paginacao_no_padrao_triagem(
        self,
        api_get,
    ):
        solicitacao = {
            **self.atendimento_payload(),
            'id': 7,
            'local': 'Clinica 1',
            'procedimento': 'Consulta cardiológica',
            'valor_nota': '60.75',
            'usuario_id': 4,
            'cadastrado_por': 'Amoras',
            'status': 'EMITIDA',
            'data_criacao': '2026-07-23T14:30:00',
            'emissao_id': 42,
            'numero_nfse': '5333',
            'protocolo': 'PROTO-5333',
            'arquivo_disponivel': True,
        }
        api_get.return_value = self.lista_payload(
            [solicitacao],
            total=12,
            offset=10,
            resumo_status=[
                {
                    'status': 'PENDENTE_VALIDACAO',
                    'quantidade': 4,
                    'valor_total': '240.00',
                },
                {
                    'status': 'EMITIDA',
                    'quantidade': 8,
                    'valor_total': '486.00',
                },
            ],
        )

        response = self.client.get(
            '/requisicao/solicitacoes-cadastradas/?page=2'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '>Expandir</button>')
        self.assertContains(response, '>Colapsar todos</button>')
        self.assertContains(
            response,
            'class="results-list note-request-records"',
        )
        self.assertContains(response, 'Pagina</label>')
        self.assertContains(response, 'de 2</span>')
        self.assertContains(response, 'Atendimento')
        self.assertContains(response, '123456')
        self.assertContains(response, 'Consulta cardiológica')
        self.assertContains(response, 'R$ 60,75')
        self.assertContains(response, 'Amoras')
        self.assertContains(response, 'NFS-e emitida')
        self.assertContains(response, 'Resumo das solicitações por status')
        self.assertContains(response, 'R$ 240,00')
        self.assertContains(response, 'R$ 486,00')
        self.assertContains(response, 'Paciente e atendimento')
        self.assertContains(response, 'Dados da solicitação')
        self.assertContains(response, '5333')
        self.assertContains(response, 'PROTO-5333')
        self.assertContains(response, 'Visualizar NFS-e')
        self.assertContains(response, 'Baixar PDF')
        self.assertContains(
            response,
            '/requisicao/emissao-nfse/itens/42/pdf/?download=false',
        )
        self.assertNotContains(response, '>Editar solicitação</button>')
        self.assertNotContains(response, '>Inativar solicitação</button>')
        self.assertNotContains(response, '<small>Código paciente</small>')
        self.assertNotContains(response, '<small>Código convênio</small>')
        self.assertNotContains(
            response,
            '<span class="panel-title">Solicitações cadastradas</span>',
        )
        api_get.assert_any_call(
            '/app_glosas/requisicoes/solicitacoes-nota',
            {'limit': 10, 'offset': 10},
        )
        api_get.assert_any_call('/app_glosas/convenios', None)

    @patch('core.views.api_get')
    def test_lista_filtra_e_preserva_criterios_na_paginacao(
        self,
        api_get,
    ):
        solicitacao = {
            **self.atendimento_payload(),
            'id': 7,
            'local': 'Clinica 2',
            'procedimento': 'Consulta cardiológica',
            'valor_nota': '60.75',
            'usuario_id': 4,
            'cadastrado_por': 'Amoras',
            'status': 'PENDENTE_VALIDACAO',
            'data_criacao': '2026-07-23T14:30:00',
        }
        api_get.return_value = self.lista_payload(
            [solicitacao],
            total=11,
            resumo_status=[
                {
                    'status': 'PENDENTE_VALIDACAO',
                    'quantidade': 11,
                    'valor_total': '668.25',
                },
            ],
        )

        response = self.client.get(
            '/requisicao/solicitacoes-cadastradas/',
            {
                'codigo_atendimento': '123456',
                'nome_paciente': 'Maria',
                'convenio': 'Teste',
                'local': 'Clinica 2',
                'status': 'PENDENTE_VALIDACAO',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="codigo_atendimento"')
        self.assertContains(response, 'type="search"')
        self.assertContains(response, 'pattern="[0-9]*"')
        self.assertNotContains(response, 'type="number"')
        self.assertContains(response, 'value="123456"')
        self.assertContains(response, 'name="nome_paciente"')
        self.assertContains(response, 'value="Maria"')
        self.assertContains(
            response,
            '<select name="convenio" class="form-select">',
        )
        self.assertContains(
            response,
            '<option value="Teste" selected>Teste</option>',
        )
        self.assertContains(response, 'R$ 668,25')
        self.assertContains(response, '>Editar solicitação</button>')
        self.assertContains(response, '>Inativar solicitação</button>')
        self.assertContains(response, 'name="action" value="editar"')
        self.assertContains(response, 'name="action" value="inativar"')
        self.assertContains(
            response,
            'name="status" value="PENDENTE_VALIDACAO"',
        )
        api_get.assert_any_call(
            '/app_glosas/requisicoes/solicitacoes-nota',
            {
                'codigo_atendimento': '123456',
                'nome_paciente': 'Maria',
                'convenio': 'Teste',
                'local': 'Clinica 2',
                'status': 'PENDENTE_VALIDACAO',
                'limit': 10,
                'offset': 0,
            },
        )
        api_get.assert_any_call('/app_glosas/convenios', None)

    @patch('core.views.api_get')
    def test_lista_bloqueia_edicao_e_inativacao_de_validada(
        self,
        api_get,
    ):
        solicitacao = {
            **self.atendimento_payload(),
            'id': 7,
            'local': 'Clinica 1',
            'procedimento': 'Consulta cardiológica',
            'valor_nota': '60.75',
            'usuario_id': 4,
            'cadastrado_por': 'Amoras',
            'status': 'VALIDADA',
            'data_criacao': '2026-07-23T14:30:00',
        }
        api_get.return_value = self.lista_payload(
            [solicitacao],
            total=1,
        )

        response = self.client.get(
            '/requisicao/solicitacoes-cadastradas/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '>Editar solicitação</button>')
        self.assertNotContains(response, '>Inativar solicitação</button>')
        self.assertContains(
            response,
            'Edição e inativação indisponíveis após a validação.',
        )

    @patch('core.views.api_patch')
    def test_lista_edita_solicitacao_e_preserva_filtros(
        self,
        api_patch,
    ):
        response = self.client.post(
            (
                '/requisicao/solicitacoes-cadastradas/'
                '?status=RECUSADA&page=2'
            ),
            {
                'action': 'editar',
                'solicitacao_id': '7',
                'local': 'Emergencia',
                'valor_nota': 'R$ 99,90',
                'procedimento': 'Procedimento corrigido',
            },
        )

        self.assertRedirects(
            response,
            (
                '/requisicao/solicitacoes-cadastradas/'
                '?status=RECUSADA&page=2'
            ),
            fetch_redirect_response=False,
        )
        api_patch.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/7',
            {
                'local': 'Emergencia',
                'procedimento': 'Procedimento corrigido',
                'valor_nota': '99.90',
            },
        )

    @patch('core.views.api_delete')
    def test_lista_inativa_solicitacao(self, api_delete):
        response = self.client.post(
            '/requisicao/solicitacoes-cadastradas/',
            {
                'action': 'inativar',
                'solicitacao_id': '7',
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/solicitacoes-cadastradas/',
            fetch_redirect_response=False,
        )
        api_delete.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/7'
        )

    @patch('core.views.api_get')
    def test_workflow_lista_pendentes_com_acoes_de_validacao(
        self,
        api_get,
    ):
        workflow = self.workflow_payload()
        workflow['procedimentos_atendimento'] = [
            {
                'codigo': '40304361',
                'descricao': 'ECOCARDIOGRAMA TRANSTORÁCICO',
                'grupo': 'EXAMES CARDIOLÓGICOS',
                'convenio': 'PARTICULAR',
                'convenio_elegivel_nfse': True,
                'quantidade': '1',
                'valor_total': '385.50',
                'realizado_em': '2026-07-23T10:30:00',
                'prestador': 'DR. TESTE',
            },
            {
                'codigo': '10101012',
                'descricao': 'CONSULTA EM CARDIOLOGIA',
                'grupo': 'PROCEDIMENTOS',
                'convenio': 'ISSEC',
                'convenio_elegivel_nfse': False,
                'quantidade': '1',
                'valor_total': '210.00',
                'realizado_em': '2026-07-23T09:45:00',
                'prestador': None,
            },
        ]
        workflow['valor_total_procedimentos'] = '595.50'
        workflow['solicitacoes_anteriores'] = [
            {
                'id': 3,
                'local': 'Clinica 2',
                'procedimento': 'Consulta anterior',
                'valor_nota': '210.00',
                'cadastrado_por': 'Beatriz Financeiro',
                'status': 'VALIDADA',
                'ativo': True,
                'data_criacao': '2026-07-22T08:30:00',
                'validado_em': '2026-07-22T09:00:00',
                'emissao_id': None,
                'status_emissao': None,
                'numero_nfse': None,
                'arquivo_disponivel': False,
            },
            {
                'id': 2,
                'local': 'Clinica 1',
                'procedimento': 'PROCEDIMENTO RECUSADO OCULTO',
                'valor_nota': '180.00',
                'cadastrado_por': 'Carlos Auditoria',
                'motivo': 'CPF divergente.',
                'status': 'RECUSADA',
                'ativo': True,
                'data_criacao': '2026-07-21T08:30:00',
                'validado_em': '2026-07-21T09:00:00',
                'emissao_id': None,
                'status_emissao': None,
                'numero_nfse': None,
                'arquivo_disponivel': False,
            },
            {
                'id': 1,
                'local': 'Clinica 1',
                'procedimento': 'PROCEDIMENTO INATIVO OCULTO',
                'valor_nota': '160.00',
                'cadastrado_por': 'Daniela Financeiro',
                'motivo': (
                    'Solicitação inativada no status '
                    'PENDENTE_VALIDACAO.'
                ),
                'status': 'PENDENTE_VALIDACAO',
                'ativo': False,
                'data_criacao': '2026-07-20T08:30:00',
                'validado_em': None,
                'emissao_id': None,
                'status_emissao': None,
                'numero_nfse': None,
                'arquivo_disponivel': False,
            },
        ]
        api_get.side_effect = lambda path, params=None: (
            self.empresas_payload()
            if path.endswith('/empresas-emissoras')
            else self.lista_payload([workflow], total=1)
        )

        response = self.client.get(
            '/requisicao/workflow-solicitacoes/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1>Follow-Up Solicitações</h1>')
        self.assertNotContains(response, 'Workflow Solicitações')
        self.assertContains(
            response,
            'class="results-list workflow-request-list"',
        )
        self.assertContains(response, 'Confirmar validação')
        self.assertContains(response, 'Recusar dados')
        self.assertContains(response, 'Consulta cardiológica')
        self.assertContains(response, 'R$ 60,75')
        self.assertContains(response, 'Amoras')
        self.assertContains(response, 'Procedimentos e exames realizados')
        self.assertContains(response, 'ECOCARDIOGRAMA TRANSTORÁCICO')
        self.assertContains(response, 'EXAMES CARDIOLÓGICOS')
        self.assertContains(response, '<th>Convênio</th>')
        self.assertContains(response, 'PARTICULAR')
        self.assertContains(response, 'ISSEC')
        self.assertContains(
            response,
            'workflow-procedure-convenio--elegivel',
        )
        self.assertContains(response, 'workflow-procedure-convenio--outro')
        self.assertContains(response, 'R$ 385,50')
        self.assertContains(response, 'R$ 210,00')
        self.assertContains(response, 'R$ 595,50')
        self.assertContains(response, 'Total geral')
        self.assertContains(
            response,
            'Solicitações anteriores deste atendimento',
        )
        self.assertContains(response, 'Solicitação #3')
        self.assertContains(response, 'Solicitada por')
        self.assertContains(response, 'Beatriz Financeiro')
        self.assertContains(response, 'Consulta anterior')
        self.assertContains(response, 'CPF divergente.')
        self.assertContains(
            response,
            'Solicitação inativada no status PENDENTE_VALIDACAO.',
        )
        self.assertNotContains(response, 'PROCEDIMENTO RECUSADO OCULTO')
        self.assertNotContains(response, 'PROCEDIMENTO INATIVO OCULTO')
        self.assertContains(response, 'Validada')
        self.assertContains(
            response,
            'workflow-previous-request-status--validada',
        )
        self.assertContains(response, '23/07/2026 10:30:00')
        self.assertContains(response, 'DR. TESTE')
        self.assertContains(response, '2 itens')
        self.assertContains(response, 'CNPJ emissor *')
        self.assertContains(response, '05.613.278/0001-58')
        html = response.content.decode()
        cabecalho_inicio = html.index('class="workflow-request-header"')
        cabecalho_fim = html.index('</div>', cabecalho_inicio)
        cabecalho = html[cabecalho_inicio:cabecalho_fim]
        self.assertIn('<small>Tipo</small>', cabecalho)
        self.assertNotIn('<small>Tipo atendimento</small>', cabecalho)
        self.assertIn('<small>Valor</small>', cabecalho)
        self.assertNotIn('<small>Valor da nota</small>', cabecalho)
        self.assertLess(
            cabecalho.index('<small>Tipo</small>'),
            cabecalho.index('<small>Convênio</small>'),
        )
        self.assertLess(
            cabecalho.index('<small>Convênio</small>'),
            cabecalho.index('<small>Local</small>'),
        )
        self.assertIn('CONVÊNIO TESTE', cabecalho)
        self.assertLess(
            html.index('CNPJ emissor *'),
            html.index('Procedimentos e exames realizados'),
        )
        self.assertGreater(
            html.index('>Confirmar validação</button>'),
            html.index('Procedimentos e exames realizados'),
        )
        self.assertGreater(
            html.index('>Recusar dados</button>'),
            html.index('Procedimentos e exames realizados'),
        )
        self.assertIn(
            'form="workflow-approval-form-7"',
            html,
        )
        self.assertIn(
            '<td colspan="5"><strong>Total geral</strong></td>',
            html,
        )
        tabela_inicio = html.index('<th>Código</th>')
        tabela_fim = html.index('</tr>', tabela_inicio)
        cabecalho_tabela = html[tabela_inicio:tabela_fim]
        self.assertLess(
            cabecalho_tabela.index('<th>Convênio</th>'),
            cabecalho_tabela.index('<th>Quantidade</th>'),
        )
        self.assertIn('x-show="!recusar"', html)
        self.assertIn('@click="recusar = true"', html)
        self.assertContains(response, 'Confirmar recusa')
        self.assertNotContains(response, '<small>Código paciente</small>')
        self.assertNotContains(response, '<small>Código convênio</small>')
        self.assertContains(response, '<small>Convênio</small>')
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.workflow-approval-form {\n'
            '  display: flex;\n'
            '  gap: 0.55rem;\n'
            '  align-items: flex-end;\n'
            '  margin-right: auto !important;',
            css,
        )
        self.assertIn(
            '.workflow-attendance-total-row td:first-child {\n'
            '  text-align: left;',
            css,
        )
        self.assertIn(
            '.workflow-procedure-convenio--elegivel {\n'
            '  background: #eaf9f1;\n'
            '  color: #176c4b;',
            css,
        )
        self.assertIn(
            '.workflow-procedure-convenio--outro {\n'
            '  background: #fff1ef;\n'
            '  color: #a33127;',
            css,
        )
        self.assertIn(
            '.workflow-request-card--validacao,\n'
            '.workflow-request-card--emissao {\n'
            '  min-width: 0;',
            css,
        )
        self.assertIn(
            '.workflow-request-card--validacao '
            '.workflow-request-header {\n'
            '  grid-template-columns:',
            css,
        )
        self.assertIn(
            '.workflow-request-card--validacao '
            '.workflow-request-field,\n'
            '.workflow-request-card--validacao '
            '.workflow-request-field small,\n'
            '.workflow-request-card--emissao '
            '.workflow-request-field,\n'
            '.workflow-request-card--emissao '
            '.workflow-request-field small {\n'
            '  overflow: hidden;\n'
            '  text-overflow: ellipsis;\n'
            '  white-space: nowrap;',
            css,
        )
        api_get.assert_any_call(
            '/app_glosas/requisicoes/solicitacoes-nota/workflow',
            {
                'status': 'PENDENTE_VALIDACAO',
                'limit': 10,
                'offset': 0,
            },
        )

    @patch('core.views.api_get')
    def test_workflow_encaminha_filtros_e_preserva_paginacao(
        self,
        api_get,
    ):
        def responder(path, params=None):
            if path.endswith('/empresas-emissoras'):
                return self.empresas_payload()
            if path.endswith('/convenios'):
                return {
                    'convenios': [
                        {'nm_convenio': 'CONVÊNIO TESTE'},
                    ],
                }
            return self.lista_payload(
                [self.workflow_payload()],
                total=12,
                offset=10,
            )

        api_get.side_effect = responder
        response = self.client.get(
            '/requisicao/workflow-solicitacoes/',
            {
                'codigo_atendimento': '123456',
                'nome_paciente': 'Maria',
                'cpf': '12345678901',
                'convenio': 'CONVÊNIO TESTE',
                'tipo_atendimento': 'Ambulatório',
                'local': 'Clinica 1',
                'data_inicio': '2026-07-01',
                'data_fim': '2026-07-31',
                'page': '2',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="123456"')
        self.assertContains(response, 'value="Maria"')
        self.assertContains(response, 'value="12345678901"')
        self.assertContains(
            response,
            '<option value="CONVÊNIO TESTE" selected>',
        )
        self.assertContains(
            response,
            '<option value="Ambulatório" selected>',
        )
        self.assertContains(
            response,
            '<option value="Clinica 1" selected>',
        )
        self.assertContains(response, '<label>Data inicial</label>')
        self.assertContains(response, '<label>Data final</label>')
        self.assertContains(
            response,
            'class="workflow-request-date-filters"',
        )
        self.assertContains(
            response,
            'name="data_inicio"\n          value="2026-07-01"',
        )
        self.assertContains(
            response,
            'name="data_fim"\n          value="2026-07-31"',
        )
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.workflow-request-date-filters {\n'
            '  display: grid;\n'
            '  grid-template-columns: repeat(2, minmax(0, 1fr));\n'
            '  grid-column: 1 / span 2;',
            css,
        )
        self.assertContains(
            response,
            'href="/requisicao/workflow-solicitacoes/"',
        )
        api_get.assert_any_call(
            '/app_glosas/requisicoes/solicitacoes-nota/workflow',
            {
                'status': 'PENDENTE_VALIDACAO',
                'limit': 10,
                'offset': 10,
                'codigo_atendimento': '123456',
                'nome_paciente': 'Maria',
                'cpf': '12345678901',
                'convenio': 'CONVÊNIO TESTE',
                'tipo_atendimento': 'Ambulatório',
                'local': 'Clinica 1',
                'data_inicio': '2026-07-01',
                'data_fim': '2026-07-31',
            },
        )
        self.assertEqual(
            response.context['pagination']['query'],
            {
                'codigo_atendimento': '123456',
                'nome_paciente': 'Maria',
                'cpf': '12345678901',
                'convenio': 'CONVÊNIO TESTE',
                'tipo_atendimento': 'Ambulatório',
                'local': 'Clinica 1',
                'data_inicio': '2026-07-01',
                'data_fim': '2026-07-31',
            },
        )

    def test_cards_expansiveis_preservam_altura_natural_da_triagem(self):
        css = Path(finders.find('css/app.css')).read_text()

        self.assertIn(
            '.results-list {\n'
            '  flex: 1 1 auto;\n'
            '  min-height: 0;\n'
            '  overflow-y: auto;',
            css,
        )
        self.assertIn(
            '.note-request-records {\n'
            '  display: block;',
            css,
        )
        self.assertIn(
            '.note-request-record + .note-request-record {\n'
            '  margin-top: 0.62rem;',
            css,
        )
        self.assertIn(
            '.workflow-request-list {\n'
            '  display: block;',
            css,
        )
        self.assertIn(
            '.workflow-request-card + .workflow-request-card {\n'
            '  margin-top: 0.65rem;',
            css,
        )

    @patch('core.views.api_post')
    @patch('core.views.api_put')
    def test_workflow_confirma_validacao(self, api_put, api_post):
        api_post.return_value = {
            **self.workflow_payload('VALIDADA'),
            'validacao': 'VALIDADA',
        }

        response = self.client.post(
            '/requisicao/workflow-solicitacoes/',
            {
                'solicitacao_id': '7',
                'decisao': 'VALIDADA',
                'empresa_emissora_id': '3',
            },
        )

        self.assertEqual(response.status_code, 302)
        api_put.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/'
            '7/empresa-emissora',
            {'empresa_emissora_id': 3},
        )
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/7/validacao',
            {
                'decisao': 'VALIDADA',
                'motivo_recusa': None,
            },
        )

    @patch('core.views.api_get')
    def test_solicitacoes_recusas_exibe_recusa_e_inativacao(self, api_get):
        recusada = {
            **self.workflow_payload('RECUSADA'),
            'validacao': 'RECUSADA',
            'motivo_recusa': 'CPF divergente.',
            'validado_por_id': 4,
            'validado_por': 'Amoras',
            'validado_em': '2026-07-23T15:00:00',
        }
        inativada = {
            **self.workflow_payload('PENDENTE_VALIDACAO'),
            'id': 8,
            'ativo': False,
            'procedimento': 'Solicitação cancelada',
            'inativado_por_id': 5,
            'inativado_por': 'Gestor Operação',
            'inativado_em': '2026-07-23T16:30:00',
        }
        api_get.return_value = self.lista_payload(
            [recusada, inativada],
            total=2,
        )

        response = self.client.get(
            '/requisicao/solicitacoes-recusas/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Solicitações recusadas ou inativadas',
        )
        self.assertContains(response, 'CPF divergente.')
        self.assertContains(response, 'Amoras')
        self.assertContains(
            response,
            'workflow-request-status--recusa',
        )
        self.assertContains(
            response,
            'workflow-request-status--inativo',
        )
        self.assertContains(response, 'Solicitação cancelada')
        self.assertContains(response, 'Inativado por')
        self.assertContains(response, 'Gestor Operação')
        self.assertContains(response, 'Inativado em')
        self.assertContains(response, '23/07/2026 16:30')
        self.assertNotContains(
            response,
            '<small>Código paciente</small>',
        )
        self.assertNotContains(
            response,
            '<small>Código convênio</small>',
        )
        self.assertContains(response, '<small>Convênio</small>')
        api_get.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/workflow',
            {
                'status': 'RECUSADA',
                'limit': 10,
                'offset': 0,
                'incluir_inativas': 'true',
            },
        )

    @patch('core.views.api_get')
    def test_emissao_filtra_solicitacoes_e_exibe_acoes(self, api_get):
        api_get.side_effect = lambda path, params=None: (
            self.empresas_payload()
            if path.endswith('/empresas-emissoras')
            else self.lista_payload(
                [self.workflow_payload('VALIDADA')],
                total=1,
            )
        )

        response = self.client.get(
            '/requisicao/emissao-nfse/'
            '?nome_paciente=Maria&cpf=123&'
            'tipo_atendimento=Ambulat%C3%B3rio&local=Clinica+1&'
            'cnpj_emissor=05613278000158'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="workflow-emission-page"')
        self.assertContains(
            response,
            'class="results-list workflow-request-list"',
        )
        self.assertContains(response, 'Emitir selecionadas')
        self.assertContains(response, 'Emitir esta NFS-e')
        self.assertContains(response, 'Reverter para recusa')
        self.assertContains(response, 'Confirmar reversão')
        html = response.content.decode()
        cabecalho_inicio = html.index('class="workflow-request-header"')
        cabecalho_fim = html.index('</div>', cabecalho_inicio)
        cabecalho = html[cabecalho_inicio:cabecalho_fim]
        self.assertIn('<small>Tipo</small>', cabecalho)
        self.assertNotIn('<small>Tipo atendimento</small>', cabecalho)
        self.assertIn('<small>Valor</small>', cabecalho)
        self.assertNotIn('<small>Valor da nota</small>', cabecalho)
        self.assertLess(
            cabecalho.index('<small>Tipo</small>'),
            cabecalho.index('<small>Convênio</small>'),
        )
        self.assertLess(
            cabecalho.index('<small>Convênio</small>'),
            cabecalho.index('<small>Local</small>'),
        )
        self.assertIn('CONVÊNIO TESTE', cabecalho)
        reverter_inicio = html.index('>Reverter para recusa</button>')
        reverter_botao = html[reverter_inicio - 180 : reverter_inicio]
        self.assertIn('x-show="!recusar"', reverter_botao)
        self.assertIn('@click="recusar = true"', reverter_botao)
        self.assertContains(
            response,
            'name="form_action" value="recusar"',
        )
        self.assertContains(response, 'R$ 60,75')
        self.assertContains(response, 'Validada por')
        self.assertContains(response, 'Amoras')
        self.assertContains(response, 'form="batch-emission-form"')
        self.assertContains(response, 'Empresa emissora')
        self.assertContains(response, '05.613.278/0001-58')
        self.assertNotContains(response, '<small>Código paciente</small>')
        self.assertNotContains(response, '<small>Código convênio</small>')
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.workflow-request-card--validacao,\n'
            '.workflow-request-card--emissao {\n'
            '  min-width: 0;',
            css,
        )
        self.assertIn(
            '.workflow-request-card--emissao '
            '.workflow-request-header {\n'
            '  grid-template-columns:',
            css,
        )
        self.assertIn(
            '.workflow-request-card--validacao '
            '.workflow-request-field,\n'
            '.workflow-request-card--validacao '
            '.workflow-request-field small,\n'
            '.workflow-request-card--emissao '
            '.workflow-request-field,\n'
            '.workflow-request-card--emissao '
            '.workflow-request-field small {\n'
            '  overflow: hidden;\n'
            '  text-overflow: ellipsis;\n'
            '  white-space: nowrap;',
            css,
        )
        api_get.assert_any_call(
            '/app_glosas/requisicoes/emissoes-nfse',
            {
                'limit': 10,
                'offset': 0,
                'nome_paciente': 'Maria',
                'cpf': '123',
                'tipo_atendimento': 'Ambulatório',
                'local': 'Clinica 1',
                'cnpj_emissor': '05613278000158',
            },
        )

    @patch('core.views.api_get')
    def test_emissao_mantem_cards_e_exibe_resultado_real(self, api_get):
        validada = {
            **self.workflow_payload('VALIDADA'),
            'emissao_id': None,
            'lote_id': None,
            'status_emissao': None,
            'numero_nfse': None,
            'protocolo': None,
            'erro_emissao': None,
            'emissao_criada_em': None,
            'emissao_atualizada_em': None,
            'arquivo_disponivel': False,
        }
        processando = {
            **self.workflow_payload('EMISSAO_SOLICITADA'),
            'id': 8,
            'validacao': 'VALIDADA',
            'emissao_id': 41,
            'lote_id': 12,
            'status_emissao': 'PROCESSANDO',
            'numero_nfse': None,
            'protocolo': None,
            'erro_emissao': None,
            'emissao_criada_em': '2026-07-23T16:00:00',
            'emissao_atualizada_em': '2026-07-23T16:01:00',
            'arquivo_disponivel': False,
        }
        emitida = {
            **self.workflow_payload('EMITIDA'),
            'id': 9,
            'validacao': 'VALIDADA',
            'emissao_id': 42,
            'lote_id': 13,
            'status_emissao': 'EMITIDA',
            'numero_nfse': '5333',
            'protocolo': 'PROTO-5333',
            'erro_emissao': None,
            'emissao_criada_em': '2026-07-23T16:02:00',
            'emissao_atualizada_em': '2026-07-23T16:04:00',
            'arquivo_disponivel': True,
        }
        erro = {
            **self.workflow_payload('ERRO_EMISSAO'),
            'id': 10,
            'validacao': 'VALIDADA',
            'emissao_id': 43,
            'lote_id': 14,
            'status_emissao': 'ERRO',
            'numero_nfse': None,
            'protocolo': None,
            'erro_emissao': 'Falha de comunicação com o portal.',
            'emissao_criada_em': '2026-07-23T16:05:00',
            'emissao_atualizada_em': '2026-07-23T16:06:00',
            'arquivo_disponivel': False,
        }
        api_get.return_value = self.lista_payload(
            [validada, processando, emitida, erro],
            total=4,
        )

        response = self.client.get('/requisicao/emissao-nfse/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="solicitacao_ids"', count=2)
        self.assertContains(response, 'Emitir esta NFS-e', count=1)
        self.assertContains(response, 'Tentar emitir novamente', count=1)
        self.assertContains(response, 'Emissão solicitada')
        self.assertContains(response, 'Em processamento')
        self.assertContains(response, 'NFS-e emitida')
        self.assertContains(response, '5333')
        self.assertContains(response, 'PROTO-5333')
        self.assertContains(response, 'Falha de comunicação com o portal.')
        self.assertContains(
            response,
            '/requisicao/emissao-nfse/itens/42/pdf/?download=false',
        )
        self.assertContains(
            response,
            '/requisicao/emissao-nfse/itens/42/pdf/?download=true',
        )
        self.assertContains(response, 'Visualizar NFS-e')
        self.assertContains(response, 'Baixar PDF')
        self.assertContains(response, 'workflow-emission-spinner', count=4)
        self.assertContains(
            response,
            'window.setTimeout(() => window.location.reload(), 5000)',
        )

    @patch('core.views.api_get')
    def test_cadastro_empresas_exibe_dados_iniciais_e_estado(self, api_get):
        api_get.return_value = self.empresas_payload()

        response = self.client.get('/administrativo/empresas-emissoras/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1>Empresas (Emissão NFS-e)</h1>')
        self.assertContains(response, '05.613.278/0001-58')
        self.assertContains(response, '08.711.085/0001-28')
        self.assertContains(response, 'Ativa', count=2)
        self.assertContains(
            response,
            'class="admin-table issuer-admin-table"',
        )
        self.assertContains(response, '>Editar</a>', count=2)
        self.assertContains(
            response,
            'name="form_action" value="inativar"',
            count=2,
        )
        self.assertContains(response, 'Sistema')
        css = Path(finders.find('css/app.css')).read_text()
        self.assertIn(
            '.issuer-admin-table th:first-child,\n'
            '.issuer-admin-table td:first-child {\n'
            '  width: 190px;\n'
            '  padding-right: 18px;\n'
            '  text-align: left;',
            css,
        )
        self.assertIn(
            '.issuer-admin-table th:nth-child(2),\n'
            '.issuer-admin-table td:nth-child(2) {\n'
            '  padding-left: 18px;\n'
            '  overflow-wrap: anywhere;',
            css,
        )
        api_get.assert_called_once_with(
            '/app_glosas/requisicoes/empresas-emissoras',
            {'incluir_inativas': 'true'},
        )

    @patch('core.views.api_post')
    def test_emissao_em_lote_encaminha_ids_ao_airflow(self, api_post):
        api_post.return_value = {
            'lote_id': 12,
            'message': 'DAG acionada.',
        }

        response = self.client.post(
            '/requisicao/emissao-nfse/',
            {'solicitacao_ids': ['7', '8']},
        )

        self.assertEqual(response.status_code, 302)
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/emissoes-nfse',
            {'solicitacao_ids': [7, 8]},
        )

    @patch('core.views.api_post')
    def test_emissao_reverte_validada_para_recusa(self, api_post):
        api_post.return_value = {
            **self.workflow_payload('RECUSADA'),
            'motivo_recusa': 'Convênio divergente.',
        }

        response = self.client.post(
            '/requisicao/emissao-nfse/?nome_paciente=Maria',
            {
                'form_action': 'recusar',
                'solicitacao_id': '7',
                'motivo_recusa': 'Convênio divergente.',
            },
        )

        self.assertRedirects(
            response,
            '/requisicao/emissao-nfse/?nome_paciente=Maria',
            fetch_redirect_response=False,
        )
        api_post.assert_called_once_with(
            '/app_glosas/requisicoes/solicitacoes-nota/7/validacao',
            {
                'decisao': 'RECUSADA',
                'motivo_recusa': 'Convênio divergente.',
            },
        )

    @patch('core.views.api_get_stream')
    def test_proxy_pdf_encaminha_modo_e_entrega_stream(
        self,
        api_get_stream,
    ):
        for download, disposition in (
            ('false', 'inline; filename="nfse-42.pdf"'),
            ('true', 'attachment; filename="nfse-42.pdf"'),
        ):
            with self.subTest(download=download):
                upstream = Mock()
                upstream.headers = {
                    'Content-Type': 'application/pdf',
                    'Content-Disposition': disposition,
                    'Content-Length': '17',
                }
                upstream.iter_content.return_value = [
                    b'%PDF-1.4',
                    b' conteudo',
                ]
                api_get_stream.return_value = upstream

                response = self.client.get(
                    '/requisicao/emissao-nfse/itens/42/pdf/'
                    f'?download={download}'
                )

                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.streaming)
                self.assertEqual(
                    response['Content-Type'],
                    'application/pdf',
                )
                self.assertEqual(
                    response['Content-Disposition'],
                    disposition,
                )
                self.assertEqual(
                    b''.join(response.streaming_content),
                    b'%PDF-1.4 conteudo',
                )
                api_get_stream.assert_called_once_with(
                    '/app_glosas/requisicoes/'
                    'emissoes-nfse/itens/42/pdf',
                    {'download': download},
                )
                upstream.close.assert_called_once_with()
                api_get_stream.reset_mock()

    @patch('core.views.api_get_stream')
    def test_proxy_pdf_preserva_erro_da_api(self, api_get_stream):
        api_get_stream.side_effect = ApiError(
            '{"detail":"PDF da NFS-e não encontrado."}',
            404,
        )

        response = self.client.get(
            '/requisicao/emissao-nfse/itens/42/pdf/'
        )

        self.assertEqual(response.status_code, 404)
        self.assertContains(
            response,
            'PDF da NFS-e não encontrado.',
            status_code=404,
        )

    @patch('core.views.api_get')
    def test_acompanhamento_exibe_nfse_emitida_diretamente_no_iss(
        self,
        api_get,
    ):
        payload = self.acompanhamento_particular_payload()
        atendimento = {
            'codigo_atendimento': 123459,
            'codigo_paciente': 792,
            'codigo_convenio': 3,
            'nome_paciente': 'CLARA NOTA EXTERNA',
            'nr_cpf': '12345678901',
            'convenio': 'PARTICULAR',
            'tipo_atendimento': 'Ambulatório',
            'data_atendimento': '2026-07-29T08:00:00',
            'data_alta': None,
            'valor_conta': '385.50',
            'quantidade_lancamentos': 1,
            'status': 'EMITIDA_DIRETAMENTE_ISS',
            'solicitacao_id': None,
            'workflow_status': None,
            'emissao_id': None,
            'emissao_status': None,
            'cnpj_emissor': '59932105000121',
            'razao_social_emissor': 'CLINICA PRONTOCARDIO LTDA',
            'numero_nfse': '54321',
            'codigo_verificacao_nfse': '123456789',
            'valor_nfse': '385.50',
            'nfse_externa_row_hash': 'nfse-externa-iss',
            'arquivo_disponivel': True,
            'emissao_atualizada_em': '2026-07-29T10:15:00',
            'solicitacao': None,
        }
        payload['atendimentos'] = [atendimento]
        payload['total'] = 1
        payload['total_periodo'] = 1
        payload['valor_total_periodo'] = '385.50'
        payload['resumo_status'] = [{
            'status': 'EMITIDA_DIRETAMENTE_ISS',
            'quantidade': 1,
            'valor_total': '385.50',
        }]
        payload['resumo_diario'] = [{
            'data': '2026-07-29',
            'total': 1,
            'emitidas': 1,
            'pendentes': 0,
            'valor_total': '385.50',
            'resumo_status': payload['resumo_status'],
            'pacientes': [{
                'nome': 'CLARA NOTA EXTERNA',
                'inicial': 'C',
                'status': 'EMITIDA_DIRETAMENTE_ISS',
            }],
            'pacientes_restantes': 0,
        }]
        self.configurar_api_acompanhamento(api_get, payload)

        response = self.client.get(
            '/requisicao/acompanhamento-particular/'
            '?data_referencia=2026-07-15&data_selecionada=2026-07-29'
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'NFS-e localizada')
        self.assertContains(
            response,
            'NFS-e emitida diretamente no ISS Fortaleza',
        )
        self.assertContains(response, '12345678901')
        self.assertContains(response, '54321')
        self.assertContains(response, '123456789')
        self.assertContains(response, 'R$ 385,50')
        self.assertContains(
            response,
            '/requisicao/nfse-externas/nfse-externa-iss/pdf/'
            '?download=false',
        )
        self.assertContains(response, 'Baixar PDF do ISS')
        self.assertNotContains(response, '>Solicitar nota</a>')

    @patch('core.views.api_get_stream')
    def test_proxy_pdf_nfse_externa_encaminha_hash_e_entrega_stream(
        self,
        api_get_stream,
    ):
        upstream = Mock()
        upstream.headers = {
            'Content-Type': 'application/pdf',
            'Content-Disposition': 'inline; filename="nfse-iss.pdf"',
            'Content-Length': '17',
        }
        upstream.iter_content.return_value = [
            b'%PDF-1.7',
            b' externa',
        ]
        api_get_stream.return_value = upstream

        response = self.client.get(
            '/requisicao/nfse-externas/nfse-externa-iss/pdf/'
            '?download=false'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b''.join(response.streaming_content),
            b'%PDF-1.7 externa',
        )
        api_get_stream.assert_called_once_with(
            '/app_glosas/requisicoes/'
            'nfse-externas/nfse-externa-iss/pdf',
            {'download': 'false'},
        )
        upstream.close.assert_called_once_with()


class MotivoGlosaDisplayTests(TestCase):
    def test_descricao_tiss_preserva_codigo_e_texto_existente(self):
        from core.templatetags.core_extras import motivo_com_descricao
        options = [{'codigo_termo': '2601', 'termo': 'CODIFICAÇÃO INCORRETA'}]
        label = '2601 - CODIFICAÇÃO INCORRETA'
        self.assertEqual(motivo_com_descricao('2601', options), label)
        self.assertEqual(motivo_com_descricao('2601', 'CODIFICAÇÃO INCORRETA'), label)
        self.assertEqual(motivo_com_descricao(label, options), label)
        self.assertEqual(motivo_com_descricao('9999', options), '9999')
        self.assertEqual(motivo_com_descricao(None, options), '')
        self.assertEqual(build_registro_glosa_payload({'motivo_glosa': label})['motivo_glosa'], '2601')


class ReceitaCertaLayoutTests(TestCase):
    def test_titulo_e_ordem_filtros_triagem(self):
        templates = Path(__file__).resolve().parent.parent / 'templates'
        self.assertIn('<title>Receita Certa</title>', (templates / 'base.html').read_text())
        template = triagem_template_text()
        fields = ['processo', 'processo_recurso', 'numero_lote', 'numero_protocolo',
                  'cd_remessa', 'cd_atendimento', 'nr_guia', 'nm_paciente', 'nm_convenio']
        positions = [template.index('name="' + field + '"') for field in fields]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('triagem-filter-grid', template)
        self.assertIn('name="descricao"', template)
        self.assertIn('name="tp_atendimento"', template)

    def test_totais_operacao_e_gestao_preservam_historico(self):
        from django.template.loader import render_to_string
        from decimal import Decimal

        resumo = {
            'valor_a_pagar_ate_hoje': Decimal('123.45'),
            'valor_vencido_inicial': Decimal('999.99'),
            'valor_vencido_atual': Decimal('100.00'),
            'novos_vencidos_7d': Decimal('25.00'),
            'pagamento_imediato': Decimal('10.00'),
            'saldo_negociar': Decimal('90.00'),
        }
        for filtros in ({}, {'data_inicio': '2026-10-01', 'data_fim': '2026-10-27'}):
            for modo in ('operacao', 'gestao'):
                with self.subTest(modo=modo, filtros=filtros):
                    html = render_to_string('contas_pagar.html', {
                        'modo': modo, 'filtros': filtros, 'resumo': resumo,
                        'v2': {'vencidos_sem_acordo': '100.00', 'acordos': '55.00'},
                    })
                    # Operação: vencidos e acordos em destaque e os demais
                    # indicadores em "Outros indicadores"; Gestão: um bloco só.
                    if modo == 'operacao':
                        kpis = html.split('<section aria-label="Dívida registrada">', 1)[1].split('</section>', 1)[0]
                        self.assertIn('ACORDOS VENCIDOS', kpis)
                        self.assertIn('ACORDOS A VENCER', kpis)
                        self.assertIn('Outros indicadores e decisões de pagamento', kpis)
                    else:
                        kpis = html.split('<div class="payables-kpis', 1)[1].split('\n  </div>', 1)[0]
                        self.assertNotIn('Dívida registrada', html)
                    self.assertNotIn('999,99', kpis)
                    for label in ('VENCIDOS SEM ACORDOS', 'ACORDOS — VENCIDOS E A VENCER',
                                  'NOVA DIVIDA VENCIDA - 7 DIAS',
                                  'PAGAR AGORA', 'SALDO A NEGOCIAR'):
                        self.assertIn(label, kpis)
                    for amount in ('100,00', '55,00', '25,00', '10,00', '90,00'):
                        self.assertIn(amount, kpis)
                    if not filtros:
                        self.assertIn('TOTAL A PAGAR', kpis)
                        self.assertIn('123,45', kpis)
                    else:
                        self.assertNotIn('TOTAL A PAGAR', kpis)
        html = render_to_string('contas_pagar.html', {
            'modo': 'acompanhamento', 'filtros': {}, 'resumo': resumo,
        })
        self.assertIn('999,99', html)
        self.assertNotIn('TOTAL A PAGAR', html)
        self.assertNotIn('payables-kpis--operational', html)


class AssociacaoMaidaTests(TestCase):
    ITEM = {
        'id_registro': 'demo-1',
        'lote': '33210',
        'guia': '613630',
        'beneficiario': 'BENEFICIARIO TESTE',
        'codigo_servico': '20010176',
        'descricao_servico': 'ECODOPPLER VERTEBRAL',
        'data_realizacao': '2026-09-28',
        'valor_processado': '106.40',
        'valor_glosa': '2.00',
        'registro_cd_remessa': 33210,
        'registro_cd_atendimento': 0,
        'associacao_id': None,
    }

    def setUp(self):
        session = self.client.session
        session['api_access_token'] = 'token-seguro'
        session['api_user'] = {
            'id': 1,
            'nome': 'Núcleo de Glosas',
            'email': 'glosas@teste.com',
            'perfil': 'usuario',
            'telas_permitidas': list(SCREEN_KEYS),
        }
        session.save()

    @patch('core.views.api_get')
    def test_lista_itens_maida_pendentes(self, api_get):
        api_get.return_value = {'itens': [dict(self.ITEM)], 'total': 1}

        response = self.client.get(
            '/associacoes-remessas-ipm/',
            {'origem': 'maida', 'lote': '33210'},
        )

        self.assertEqual(response.status_code, 200)
        api_get.assert_called_once()
        self.assertEqual(
            api_get.call_args.args[0],
            '/app_glosas/financeiro/associacoes-maida',
        )
        self.assertEqual(api_get.call_args.kwargs['params']['lote'], '33210')
        self.assertContains(response, 'Maida (ISSEC)')
        self.assertContains(response, 'aria-current="page">Maida (ISSEC)')
        self.assertContains(response, '(lote Maida)')
        self.assertContains(response, 'name="cd_atendimento"')
        self.assertContains(response, 'value="demo-1"')

    @patch('core.views.api_get')
    def test_busca_lancamentos_do_atendimento_informado(self, api_get):
        lancamentos = {
            'item': dict(self.ITEM),
            'cd_atendimento': 357834,
            'lancamentos': [
                {
                    'cd_remessa': 20452, 'conta': 26313, 'cd_lancamento': 44,
                    'nr_guia': '313630', 'cd_pro_fat': '20010176',
                    'descricao': 'ECODOPPLER VERTEBRAL',
                    'dt_lancamento': '2026-09-28', 'qt_lancamento': '1',
                    'valor_item': '106.40', 'selecionavel': True,
                    'issec': True, 'faturado': True,
                },
                {
                    'cd_remessa': 20452, 'conta': 26313, 'cd_lancamento': 1,
                    'cd_pro_fat': '10101012', 'valor_item': '66.00',
                    'selecionavel': False, 'issec': True, 'faturado': True,
                },
            ],
        }
        api_get.side_effect = lambda path, **_: (
            lancamentos if path.endswith('/lancamentos')
            else {'itens': [dict(self.ITEM)], 'total': 1}
        )

        response = self.client.get('/associacoes-remessas-ipm/', {
            'origem': 'maida', 'item': 'demo-1', 'cd_atendimento': '357834',
        })

        chamada = [
            c for c in api_get.call_args_list
            if c.args[0].endswith('/lancamentos')
        ][0]
        self.assertEqual(chamada.kwargs['params'], {
            'id_registro': 'demo-1', 'cd_atendimento': 357834,
        })
        self.assertContains(
            response,
            'name="alvo" value="20452|26313|44" required '
            'aria-label="Escolher lançamento 44" checked',
        )
        self.assertNotContains(response, 'value="20452|26313|1"')
        self.assertContains(response, 'Outro procedimento')
        self.assertContains(response, '>Associar</button>')

    @patch('core.views.api_post')
    def test_associa_lancamento_escolhido(self, api_post):
        api_post.return_value = {'associacao_id': 9}

        response = self.client.post('/associacoes-remessas-ipm/', {
            'origem': 'maida',
            'acao': 'associar',
            'id_registro': 'demo-1',
            'cd_atendimento': '357834',
            'alvo': '20452|26313|44',
            'lote_filtro': '33210',
        })

        api_post.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-maida',
            {
                'glosa_id_registro': 'demo-1',
                'cd_atendimento': 357834,
                'cd_remessa': 20452,
                'conta': 26313,
                'cd_lancamento': 44,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('origem=maida', response['Location'])
        self.assertIn('lote=33210', response['Location'])

    @patch('core.views.api_delete')
    def test_exclui_associacao_maida(self, api_delete):
        response = self.client.post('/associacoes-remessas-ipm/', {
            'origem': 'maida', 'acao': 'excluir', 'associacao_id': '9',
        })

        api_delete.assert_called_once_with(
            '/app_glosas/financeiro/associacoes-maida/9'
        )
        self.assertEqual(response.status_code, 302)

    @patch('core.views.api_get')
    def test_aba_ipm_continua_ativa_por_padrao(self, api_get):
        api_get.return_value = {'processos': [], 'total': 0}

        response = self.client.get('/associacoes-remessas-ipm/')

        self.assertContains(response, 'aria-current="page">IPM</a>')
        self.assertContains(response, '?origem=maida')
