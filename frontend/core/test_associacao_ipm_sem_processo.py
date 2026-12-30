from unittest.mock import patch

from django.test import TestCase

from core.access import SCREEN_KEYS
from core.services import ApiError

URL = "/associacoes-remessas-ipm/"
MODULO = "core.associacao_ipm_sem_processo"

# Dados fictícios.
PENDENTE = {
    "nr": "7000001",
    "competencia_producao": "08/2026",
    "quantidade_glosas": 9,
    "quantidade_guias": 1,
    "valor_glosado": "9.43",
    "valor_protocolo": "1500.00",
    "realizacao_inicio": "2026-08-18",
    "realizacao_fim": "2026-08-20",
    "associacao": None,
    "remessas_sugeridas": [
        {
            "cd_remessa": 201,
            "competencia": "08/2026",
            "valor_total": "1500.00",
            "guias_encontradas": 1,
            "valor_igual_protocolo": True,
            "processos": ["P100001/2026"],
        },
        {
            "cd_remessa": 202,
            "competencia": "08/2026",
            "valor_total": "900.00",
            "guias_encontradas": 1,
            "valor_igual_protocolo": False,
            "processos": [],
        },
    ],
}
ASSOCIADO = {
    **PENDENTE,
    "nr": "7000002",
    "associacao": {
        "id": 5,
        "numero_processo": "P100002/2026",
        "cd_remessa": 101,
        "usuario_nome": "Usuária Teste",
        "data_criacao": "2026-12-30T10:00:00",
    },
}


def payload(*protocolos):
    return {
        "protocolos": [dict(p) for p in protocolos],
        "total": len(protocolos),
        "limit": 10,
        "offset": 0,
        "resumo": {
            "protocolos": len(protocolos),
            "associados": 1,
            "valor_glosado": "79.66",
        },
    }


class AssociacaoIpmSemProcessoTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token-seguro"
        session["api_user"] = {
            "id": 1,
            "nome": "Núcleo de Glosas",
            "email": "glosas@teste.com",
            "perfil": "usuario",
            "telas_permitidas": list(SCREEN_KEYS),
        }
        session.save()

    @patch("core.views.api_get")
    def test_aba_aparece_na_associacao_manual(self, api_get):
        api_get.return_value = {"processos": [], "total": 0}

        response = self.client.get(URL)

        self.assertContains(
            response,
            '<a href="/associacoes-remessas-ipm/?origem=ipm_sem_processo" '
            'class="association-origin-tab " >IPM sem processo</a>',
            html=False,
        )

    @patch(f"{MODULO}.api_get")
    def test_lista_protocolos_com_remessas_sugeridas(self, api_get):
        api_get.return_value = payload(PENDENTE, ASSOCIADO)

        response = self.client.get(
            URL, {"origem": "ipm_sem_processo", "nr": "7000"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            api_get.call_args.args[0],
            "/app_glosas/financeiro/associacoes-remessas-ipm/sem-processo",
        )
        self.assertEqual(
            api_get.call_args.kwargs["params"],
            {"nr": "7000", "limit": 10, "offset": 0},
        )
        self.assertContains(response, 'aria-current="page">IPM sem processo')
        self.assertContains(response, "<strong>7000001</strong>")
        self.assertContains(response, "18/08/2026 a 20/08/2026")
        self.assertContains(response, "Remessa #201")
        self.assertContains(response, "Valor igual ao do protocolo")
        self.assertContains(response, "Já citada em: P100001/2026")
        # Um único processo citado pelas remessas vem preenchido.
        self.assertContains(response, 'value="P100001/2026"')
        self.assertContains(
            response,
            '<input type="radio" name="cd_remessa" value="201" required checked>',
        )
        self.assertContains(response, "Associar protocolo")
        # Já associado: mostra o vínculo e permite excluir.
        self.assertContains(response, "P100002/2026 · remessa 101")
        self.assertContains(response, "por Usuária Teste em 30/12/2026")
        self.assertContains(response, "Excluir associação")
        self.assertContains(response, "R$ 79,66")

    @patch(f"{MODULO}.api_get")
    def test_lista_vazia(self, api_get):
        api_get.return_value = payload()

        response = self.client.get(URL, {"origem": "ipm_sem_processo"})

        self.assertContains(response, "Nenhum protocolo sem processo")

    @patch(f"{MODULO}.api_post")
    def test_associa_protocolo_ao_processo_e_remessa(self, api_post):
        response = self.client.post(
            URL,
            {
                "origem": "ipm_sem_processo",
                "acao": "associar",
                "nr": "7000001",
                "competencia": "08/2026",
                "numero_processo": " p100001/2026 ",
                "cd_remessa": "201",
                "nr_filtro": "7000",
                "page": "1",
            },
        )

        api_post.assert_called_once_with(
            "/app_glosas/financeiro/associacoes-remessas-ipm",
            {
                "numero_processo": "P100001/2026",
                "competencia_producao": "08/2026",
                "nr": "7000001",
                "cd_remessa": 201,
            },
        )
        self.assertRedirects(
            response,
            f"{URL}?origem=ipm_sem_processo&nr=7000",
            fetch_redirect_response=False,
        )

    @patch(f"{MODULO}.api_delete")
    def test_exclui_associacao(self, api_delete):
        self.client.post(
            URL,
            {
                "origem": "ipm_sem_processo",
                "acao": "excluir",
                "associacao_id": "5",
            },
        )

        api_delete.assert_called_once_with(
            "/app_glosas/financeiro/associacoes-remessas-ipm/5"
        )

    @patch(f"{MODULO}.api_get")
    @patch(f"{MODULO}.api_post")
    def test_erro_da_api_aparece_para_o_usuario(self, api_post, api_get):
        api_post.side_effect = ApiError(
            '{"detail": "A remessa 999 não tem nenhuma guia das glosas '
            'do protocolo 7000001."}',
            422,
        )
        api_get.return_value = payload(PENDENTE)

        response = self.client.post(
            URL,
            {
                "origem": "ipm_sem_processo",
                "acao": "associar",
                "nr": "7000001",
                "competencia": "08/2026",
                "numero_processo": "P100001/2026",
                "cd_remessa": "999",
            },
            follow=True,
        )

        self.assertContains(
            response, "A remessa 999 não tem nenhuma guia das glosas"
        )
