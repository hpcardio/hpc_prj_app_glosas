"""Configuração por Convênio: CNPJ do cabeçalho do PDF de recurso e Triagem compacta."""
from pathlib import Path
from unittest.mock import patch

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse

from core import views

EMPRESAS = [
    {"id": 2, "cnpj": "08.711.085/0001-28",
     "razao_social": "PRONTOCARDIO SERVICOS MEDICOS HOSPITALARES LTDA"},
    {"id": 1, "cnpj": "05.613.278/0001-58",
     "razao_social": "PRONTOCARDIO PRONTOATENDIMENTO CARDIOLOGICO LTDA"},
]


def _api_get(path, *args, **kwargs):
    if path == views.RETENCOES_CONVENIO_PATH:
        return {"convenios": []}
    return {
        "convenios": [
            {"cd_convenio": 11, "convenio": "CAMED", "dias_para_recurso": 10,
             "configurado": True, "habilitado": True, "empresa_emissora_id": 1},
            {"cd_convenio": 10, "convenio": "IPM", "dias_para_recurso": 30,
             "configurado": True, "habilitado": True, "empresa_emissora_id": None},
        ],
        "empresas": EMPRESAS,
    }


class CnpjRecursoConvenioTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token-seguro"
        session["api_user"] = {"id": 7, "nome": "Faturamento", "email": "fat@teste.com",
                               "perfil": "usuario", "telas_permitidas": ["configuracao_convenio"]}
        session.save()
        self.url = reverse("prazos_recurso_convenio")

    @patch("core.views.api_get", side_effect=_api_get)
    def test_lista_empresas_e_marca_a_escolhida(self, _api_get):
        response = self.client.get(self.url)
        self.assertContains(response, "CNPJ no recurso")
        self.assertContains(response, 'name="empresa_emissora_11"')
        self.assertContains(
            response,
            '<option value="1" selected>05.613.278/0001-58 · '
            "PRONTOCARDIO PRONTOATENDIMENTO CARDIOLOGICO LTDA</option>",
            html=True,
        )
        self.assertContains(response, "Padrão (08.711.085/0001-28)")

    @patch("core.views.clear_filter_caches")
    @patch("core.views.api_put", return_value={"convenios": []})
    def test_salva_empresa_por_convenio_e_vazio_volta_ao_padrao(self, api_put, _clear):
        self.client.post(self.url, {
            "cd_convenio": ["11", "10"],
            "convenio_11": "CAMED", "dias_para_recurso_11": "10", "habilitado_11": "true",
            "empresa_emissora_11": "1",
            "convenio_10": "IPM", "dias_para_recurso_10": "30", "habilitado_10": "true",
            "empresa_emissora_10": "",
        })
        path, payload = api_put.call_args.args
        self.assertEqual(path, views.PRAZOS_RECURSO_CONVENIO_PATH)
        self.assertEqual(payload[0]["empresa_emissora_id"], 1)
        self.assertIsNone(payload[1]["empresa_emissora_id"])

    @patch("core.views.clear_filter_caches")
    @patch("core.views.api_put", return_value={"convenios": []})
    def test_sem_campo_de_empresa_nao_envia_a_chave(self, api_put, _clear):
        self.client.post(self.url, {
            "cd_convenio": ["11"], "convenio_11": "CAMED", "dias_para_recurso_11": "10",
        })
        _path, payload = api_put.call_args.args
        self.assertNotIn("empresa_emissora_id", payload[0])


class LayoutCnpjRecursoTests(TestCase):
    def test_coluna_cnpj_nao_sobrepoe_o_toggle_habilitado(self):
        css = Path(finders.find("css/app.css")).read_text()
        template = (
            Path(finders.find("css/app.css")).parent.parent.parent
            / "templates" / "prazos_recurso_convenio.html"
        ).read_text()
        bloco = css[css.index("/* Configuração por Convênio: empresa (CNPJ)"):]

        self.assertIn('class="admin-table admin-table--prazos"', template)
        self.assertIn(".admin-table--prazos td:nth-child(5) {\n  width: 300px;", bloco)
        self.assertIn(".admin-table--prazos td:nth-child(6) {\n  width: 110px;", bloco)
        self.assertNotIn("min-width: 260px", bloco)


class TriagemCompactaTests(TestCase):
    def test_triagem_usa_a_configuracao_compacta_da_follow_up(self):
        css = Path(finders.find("css/app.css")).read_text()
        template = (
            Path(finders.find("css/app.css")).parent.parent.parent
            / "templates" / "conta_atendimento.html"
        ).read_text()
        bloco = css[css.index("/* Triagem: mesma configuração compacta da Follow-Up"):]

        self.assertIn("{% block content_class %}triagem-compact{% endblock %}", template)
        self.assertIn('class="panel filter-panel triagem-page"', template)
        self.assertIn('class="panel results-summary-panel triagem-results"', template)
        self.assertIn("grid-template-columns: repeat(7, minmax(0, 1fr));", bloco)
        self.assertIn(".content.triagem-compact {\n  padding: 8px 14px;", bloco)
        self.assertIn(".triagem-results .pac-card {\n  margin-bottom: 6px;", bloco)
