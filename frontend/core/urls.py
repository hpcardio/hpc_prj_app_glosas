from django.urls import path

from . import views, petrobras, openfinance, contas_receber
from . import supplier_updates
from . import supplier_payments
from . import supplier_bulk
from . import contas_pagar_baixas
from . import contas_pagar_fluxo_caixa
from . import contas_pagar_decisoes, contas_pagar_juros
from . import contas_pagar_recorrentes

urlpatterns = [
    path('financeiro/contas-a-pagar/envios-em-massa/preparar/',supplier_bulk.create,name='supplier_bulk_create'),
    path('financeiro/contas-a-pagar/envios-em-massa/historico/',supplier_bulk.history,name='supplier_bulk_history'),
    path('financeiro/contas-a-pagar/envios-em-massa/<str:id>/',supplier_bulk.detail,name='supplier_bulk_detail'),
    path('financeiro/contas-a-pagar/confirmacao-pagamentos/',supplier_payments.listing,name='supplier_payments'),
    path('financeiro/contas-a-pagar/confirmacao-pagamentos/confirmar/',supplier_payments.confirm,name='supplier_payment_confirm'),
    path('financeiro/contas-a-pagar/confirmacao-pagamentos/avisos/<str:id>/',supplier_payments.notice,name='supplier_payment_notice'),
    path('financeiro/contas-a-pagar/confirmacao-pagamentos/avisos/<str:id>/arquivos/<str:file>/',supplier_payments.document,name='supplier_payment_document'),
    path('fornecedor/pagamento/',supplier_payments.portal,name='supplier_payment_portal'),
    path('financeiro/contas-a-pagar/fornecedores/', supplier_updates.listing, name='supplier_updates'),
    path('financeiro/contas-a-pagar/fornecedores/selecionar/', supplier_updates.catalog, name='supplier_update_catalog'),
    path('financeiro/contas-a-pagar/fornecedores/<int:case_id>/mensagem/', supplier_updates.compose, name='supplier_update_message'),
    path('financeiro/contas-a-pagar/fornecedores/<int:case_id>/', supplier_updates.detail, name='supplier_update_detail'),
    path('financeiro/contas-a-pagar/fornecedores/<int:case_id>/anexos/<uuid:attachment_id>/', supplier_updates.attachment, name='supplier_update_attachment'),
    path('fornecedor/atualizacao/', supplier_updates.portal, name='supplier_portal'),
    path("follow-up-glosas/petrobras/<path:endpoint>", petrobras.bridge, name="petrobras_bridge"),
    path('financeiro/saldos-extratos/', openfinance.screen, name='openfinance'),
    path('financeiro/saldos-extratos/titulares/<uuid:owner_id>/conectar/', openfinance.connect_token, name='openfinance_connect'),
    path('financeiro/saldos-extratos/titulares/<uuid:owner_id>/vincular/', openfinance.attach, name='openfinance_attach'),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path(
        "automacao/spu/recaptcha/status/",
        views.spu_recaptcha_status,
        name="spu_recaptcha_status",
    ),
    path(
        "automacao/spu/recaptcha/tela/",
        views.spu_recaptcha_viewer,
        name="spu_recaptcha_viewer",
    ),
    path(
        "automacao/spu/vnc/<path:asset_path>",
        views.spu_novnc_asset,
        name="spu_novnc_asset",
    ),
    path("acesso-negado/", views.access_denied, name="access_denied"),
    path("primeiro-acesso/", views.primeiro_acesso, name="primeiro_acesso"),
    path("esqueci-senha/", views.forgot_password, name="forgot_password"),
    path("redefinir-senha/", views.reset_password, name="reset_password"),
    path(
        "autenticacao/redefinir-senha/",
        views.reset_password,
        name="reset_password_auth",
    ),
    path("", views.dashboard, name="dashboard"),
    path("administrativo/prazos-recurso/", views.prazos_recurso_convenio, name="prazos_recurso_convenio"),
    path(
        "administrativo/empresas-emissoras/",
        views.empresas_emissoras,
        name="empresas_emissoras",
    ),
    path(
        "administrativo/acessos/",
        views.user_access_management,
        name="user_access_management",
    ),
    path("follow-up-glosas/", views.follow_up_glosas, name="follow_up_glosas"),
    path(
        "follow-up-glosas/recurso-pdf/",
        views.follow_up_glosas_recurso_pdf,
        name="follow_up_glosas_recurso_pdf",
    ),
    path(
        "associacoes-remessas-ipm/",
        views.associacoes_remessas_ipm,
        name="associacoes_remessas_ipm",
    ),
    path("conta-atendimento/", views.conta_atendimento, name="conta_atendimento"),
    path(
        "conta-atendimento/recurso-pdf/",
        views.conta_atendimento_recurso_pdf,
        name="conta_atendimento_recurso_pdf",
    ),
    path("acompanhamento/", views.acompanhamento, name="acompanhamento"),
    path(
        "requisicao/solicitacao-nota/",
        views.solicitacao_nota,
        name="solicitacao_nota",
    ),
    path(
        "requisicao/solicitacao-nota/atendimentos/"
        "<int:codigo_atendimento>/",
        views.consultar_atendimento_nota,
        name="consultar_atendimento_nota",
    ),
    path(
        "requisicao/solicitacoes-cadastradas/",
        views.solicitacoes_nota,
        name="solicitacoes_nota",
    ),
    path(
        "requisicao/workflow-solicitacoes/",
        views.workflow_solicitacoes,
        name="workflow_solicitacoes",
    ),
    path(
        "requisicao/solicitacoes-recusas/",
        views.solicitacoes_recusas,
        name="solicitacoes_recusas",
    ),
    path(
        "requisicao/emissao-nfse/",
        views.emissao_nfse,
        name="emissao_nfse",
    ),
    path(
        "requisicao/acompanhamento-particular/",
        views.acompanhamento_particular,
        name="acompanhamento_particular",
    ),
    path(
        "requisicao/emissao-nfse/itens/<int:emissao_id>/pdf/",
        views.emissao_nfse_pdf,
        name="emissao_nfse_pdf",
    ),
    path(
        "requisicao/nfse-externas/<str:row_hash>/pdf/",
        views.nfse_externa_pdf,
        name="nfse_externa_pdf",
    ),
    path(
        "requisicao/cadastrar-nota/",
        views.solicitacao_nota,
        name="cadastrar_nota",
    ),
    path(
        "requisicao/cadastrar-nota/atendimentos/"
        "<int:codigo_atendimento>/",
        views.consultar_atendimento_nota,
        name="consultar_atendimento_nota_legacy",
    ),
    path("glosas/", views.glosas, name="glosas"),
    path("remessas/", views.remessas, name="remessas"),
    path("recursos/", views.recursos, name="recursos"),
    path("recebimentos/", views.recebimentos, name="recebimentos"),
    path(
        "financeiro/conciliacao-fiscal-faturamento/",
        views.conciliacao_faturamento,
        name="conciliacao_faturamento",
    ),
    path(
        "financeiro/conciliacoes-sem-recebimento/",
        views.conciliacoes_sem_recebimento,
        name="conciliacoes_sem_recebimento",
    ),
    path(
        "financeiro/conciliacoes/",
        views.conciliacoes_financeiras,
        name="conciliacoes_financeiras",
    ),
    path(
        "financeiro/contas-a-pagar/operacao/",
        views.contas_pagar_operacao,
        name="contas_pagar_operacao",
    ),
    path(
        "financeiro/contas-a-pagar/acompanhamento/",
        views.contas_pagar_acompanhamento,
        name="contas_pagar_acompanhamento",
    ),
    path(
        "financeiro/contas-a-pagar/gestao/",
        views.contas_pagar_gestao,
        name="contas_pagar_gestao",
    ),
    path(
        "financeiro/contas-a-pagar/nfse-do-setor/",
        views.contas_pagar_nfse_setor,
        name="contas_pagar_nfse_setor",
    ),
    path(
        "financeiro/contas-a-pagar/nfse-sem-setor/",
        views.contas_pagar_nfse_sem_setor,
        name="contas_pagar_nfse_sem_setor",
    ),
    path(
        "financeiro/contas-a-pagar/nfse-de-outro-municipio/",
        views.contas_pagar_nfse_cadastro,
        name="contas_pagar_nfse_cadastro",
    ),
    path("mv/login/", views.mv_login_iniciar, name="mv_login_iniciar"),
    path("mv/login/retorno/", views.mv_login_retorno, name="mv_login_retorno"),
    path(
        "financeiro/contas-a-pagar/conferencia/",
        views.contas_pagar_conferencia,
        name="contas_pagar_conferencia",
    ),
    path(
        "financeiro/contas-a-pagar/juros/",
        contas_pagar_juros.contas_pagar_juros,
        name="contas_pagar_juros",
    ),
    path(
        "financeiro/contas-a-pagar/decisoes/",
        contas_pagar_decisoes.contas_pagar_decisoes,
        name="contas_pagar_decisoes",
    ),
    path(
        "financeiro/contas-a-pagar/decisoes/vencimentos/<int:codigo_parcela>/",
        contas_pagar_decisoes.contas_pagar_decisoes_vencimento,
        name="contas_pagar_decisoes_vencimento",
    ),
    path(
        "financeiro/contas-a-pagar/recorrentes/historico/",
        contas_pagar_recorrentes.historico,
        name="contas_pagar_recorrentes_historico",
    ),
    path(
        "financeiro/contas-a-pagar/recorrentes/historico/titulos/",
        contas_pagar_recorrentes.historico_titulos,
        name="contas_pagar_recorrentes_historico_titulos",
    ),
    path(
        "financeiro/contas-a-pagar/recorrentes/versoes/",
        contas_pagar_recorrentes.versoes,
        name="contas_pagar_recorrentes_versoes",
    ),
    path(
        "financeiro/contas-a-pagar/recorrentes/revisao/",
        contas_pagar_recorrentes.revisao,
        name="contas_pagar_recorrentes_revisao",
    ),
    path(
        "financeiro/contas-a-pagar/baixas/",
        contas_pagar_baixas.contas_pagar_baixas,
        name="contas_pagar_baixas",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/",
        contas_pagar_fluxo_caixa.pagina,
        name="contas_pagar_fluxo_caixa",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/dados/",
        contas_pagar_fluxo_caixa.dados,
        name="contas_pagar_fluxo_caixa_dados",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/mensal/",
        contas_pagar_fluxo_caixa.mensal,
        name="contas_pagar_fluxo_caixa_mensal",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/matriz/",
        contas_pagar_fluxo_caixa.matriz,
        name="contas_pagar_fluxo_caixa_matriz",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/lancamentos/",
        contas_pagar_fluxo_caixa.lancamentos,
        name="contas_pagar_fluxo_caixa_lancamentos",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/lancamentos/exportar/",
        contas_pagar_fluxo_caixa.exportar,
        name="contas_pagar_fluxo_caixa_exportar",
    ),
    path(
        "financeiro/contas-a-pagar/fluxo-de-caixa/lancamentos/<str:evento_id>/",
        contas_pagar_fluxo_caixa.lancamento,
        name="contas_pagar_fluxo_caixa_lancamento",
    ),
    path(
        "financeiro/contas-a-pagar/extratos/",
        views.contas_pagar_extratos,
        name="contas_pagar_extratos",
    ),
    path(
        "financeiro/contas-a-pagar/extratos/<int:extrato_id>/arquivo/",
        views.contas_pagar_extrato_arquivo,
        name="contas_pagar_extrato_arquivo",
    ),
    path(
        "financeiro/contas-a-pagar/nfse/<str:cnpj>/<str:numero>/",
        views.contas_pagar_nfse_ver,
        name="contas_pagar_nfse_ver",
    ),
    path(
        "financeiro/contas-a-pagar/nfse/<str:cnpj>/<str:numero>/pdf/",
        views.contas_pagar_nfse_pdf,
        name="contas_pagar_nfse_pdf",
    ),
    path(
        "financeiro/contas-a-pagar/nfse/<str:cnpj>/<str:numero>/xml/",
        views.contas_pagar_nfse_xml,
        name="contas_pagar_nfse_xml",
    ),
    path(
        "financeiro/contas-a-pagar/boletos/<int:boleto_id>/pdf/",
        views.contas_pagar_boleto_pdf,
        name="contas_pagar_boleto_pdf",
    ),
    path(
        "financeiro/contas-a-pagar/setores-dos-fornecedores/",
        views.contas_pagar_nfse_regras,
        name="contas_pagar_nfse_regras",
    ),
    path(
        "financeiro/contas-a-receber/fluxo/",
        contas_receber.fluxo,
        name="contas_receber_fluxo",
    ),
    path(
        "financeiro/contas-a-receber/nfse/<str:cnpj>/<str:numero>/pdf/",
        contas_receber.nfse_pdf,
        name="contas_receber_nfse_pdf",
    ),
    path(
        "administrativo/fornecedores-criticos/",
        views.fornecedores_criticos,
        name="fornecedores_criticos",
    ),
    path(
        "financeiro/conciliacao-fiscal-faturamento/remessas/<str:nfse_row_hash>/",
        views.conciliacao_faturamento_remessas,
        name="conciliacao_faturamento_remessas",
    ),
    path(
        "financeiro/conciliacao-fiscal-faturamento/"
        "remessas/<int:cd_remessa>/notas/",
        views.conciliacao_faturamento_notas,
        name="conciliacao_faturamento_notas",
    ),
    path(
        "financeiro/conciliacao-fiscal-faturamento/lancamentos-extrato/",
        views.conciliacao_faturamento_lancamentos,
        name="conciliacao_faturamento_lancamentos",
    ),
    path("conciliacao/", views.conciliacao, name="conciliacao"),
]
