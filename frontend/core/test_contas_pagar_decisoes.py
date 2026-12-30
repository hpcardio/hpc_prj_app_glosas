"""Tela Contas a Pagar · Decisões de pagamento, com dados fictícios."""

import re
from datetime import date
from unittest.mock import patch

from django.test import TestCase

from core.access import RESTRICTED_KEYS
from core.services import ApiError

URL = "/financeiro/contas-a-pagar/decisoes/"
API = "/app_glosas/financeiro/contas-a-pagar/decisoes"
API_GET = "core.contas_pagar_decisoes.api_get"
API_POST = "core.contas_pagar_decisoes.api_post"
HOJE = "2026-12-23"


def _item(parcela, fornecedor, nome, nivel, tipo, vencimento, saldo, decisao=None, **extra):
    return {
        "codigo_parcela": parcela, "codigo_fornecedor": fornecedor, "nome_fornecedor": nome,
        "codigo_contas_pagar": parcela + 1000, "numero_documento": f"NF-{parcela}", "numero_parcela": 1,
        "descricao_conta": "Serviço", "empresa": "HOSPITAL", "classificacao": None,
        "data_vencimento": vencimento, "data_vencimento_original": None, "valor": saldo, "saldo": saldo,
        "quitado": saldo == "0.00", "atrasado": vencimento < HOJE and saldo != "0.00", "tipo": tipo,
        "recorrente": tipo == "recorrente", "nivel_criticidade": nivel,
        "criticidade_label": {5: "Extrema", 1: "Não crítica"}.get(nivel, "Sem classificação"),
        "pago_no_dia": "0.00", "decisao": decisao, **extra,
    }


def _decisao(id_, data, valor, situacao):
    return {
        "id": id_, "codigo_parcela": 0, "data_pagamento": data, "valor": valor, "situacao": situacao,
        "pago": "0.00", "decidido_por_nome": "Diretora Financeira", "decidido_em": "2026-12-23T09:10:00",
        "observacao": "Reunião 23/12",
    }


def _no_dia(valor="0.00", devido="0.00", decidido="0.00", realizado="0.00", pago_decidido="0.00",
            realizado_no_vencimento="0.00"):
    """Quanto o título soma em cada faixa do dia (como a API envia).

    Valor: devido + decidido + o pago do título do dia (vencimento ou
    decisão); a baixa de título de outro dia só soma no realizado.
    """
    return {"valor": valor, "devido": devido, "decidido": decidido, "realizado": realizado,
            "pago_decidido": pago_decidido, "realizado_no_vencimento": realizado_no_vencimento}


def _dia(data, devido="0.00", decidido="0.00", realizado="0.00", pendente="0.00"):
    valor = sum(float(v) for v in (devido, decidido, realizado))
    return {
        "data": data, "valor": f"{valor:.2f}", "devido": devido, "decidido": decidido, "decidido_pago": "0.00",
        "decidido_pendente": pendente, "realizado": realizado, "titulos": 1, "decisoes": 0,
    }


def payload(pode_decidir=True):
    return {
        "data": HOJE, "hoje": HOJE, "inicio": "2026-12-21", "fim": "2026-12-27", "pode_decidir": pode_decidir,
        "resumo": {
            "valor": "180.00", "devido": "50.00", "decidido": "100.00", "decidido_pago": "0.00",
            "decidido_pendente": "100.00", "realizado": "30.00", "pago_sem_decisao": "30.00", "decisoes": 1,
            "realizado_no_vencimento": "10.00", "realizado_outros_vencimentos": "20.00",
        },
        "calendario": [
            _dia("2026-12-21"),
            _dia("2026-12-22", devido="40.00", realizado="40.00", decidido="70.00", pendente="70.00"),
            _dia(HOJE, devido="50.00", decidido="100.00", realizado="30.00", pendente="100.00"),
            _dia("2026-12-24", devido="80.00"),
            _dia("2026-12-25"), _dia("2026-12-26"), _dia("2026-12-27"),
        ],
        "totais_periodo": {
            "valor": "470.00", "devido": "230.00", "decidido": "170.00", "decidido_pago": "0.00",
            "decidido_pendente": "170.00", "realizado": "70.00", "titulos": 4, "decisoes": 2,
        },
        "itens": [
            _item(1, 10, "LAVANDERIA ALFA", 5, "normal", "2026-12-20", "100.00",
                  _decisao(7, HOJE, "100.00", "aguardando"), no_dia=_no_dia(valor="100.00", decidido="100.00"),
                  codigo_conta_contabil=4101, conta_contabil="SERVICOS DE LAVANDERIA",
                  codigo_processo=12, processo="Fornecedores",
                  centros_custo=[{"codigo": 3, "nome": "CENTRO CIRURGICO"}, {"codigo": 7, "nome": "UTI ADULTO"}]),
            _item(5, 20, "CLINICA BETA", None, "acordo", "2026-12-21", "30.00", pago_no_dia="30.00",
                  no_dia=_no_dia(realizado="30.00")),
            _item(2, 20, "CLINICA BETA", None, "acordo", HOJE, "50.00", no_dia=_no_dia(valor="50.00", devido="50.00"),
                  codigo_conta_contabil=4200, conta_contabil="SERVICOS MEDICOS",
                  centros_custo=[{"codigo": 7, "nome": "UTI ADULTO"}]),
            _item(3, 30, "ENERGIA GAMA", 1, "recorrente", HOJE, "80.00",
                  _decisao(8, "2026-12-24", "80.00", "aguardando"), no_dia=_no_dia()),
        ],
    }


class DecisoesPagamentoTests(TestCase):
    def _entrar(self, telas=("contas_pagar_operacao",), perfil="usuario"):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Financeiro", "perfil": perfil, "telas_permitidas": list(telas)}
        session.save()

    def setUp(self):
        self._entrar()

    def _get(self, params=None, dados=None):
        with patch(API_GET, return_value=dados or payload()) as api_get, \
                patch("core.contas_pagar_decisoes.datetime") as relogio:
            relogio.now.return_value.date.return_value = date(2026, 12, 23)
            response = self.client.get(URL, params or {})
        return response, api_get

    def test_tela_mostra_calendario_resumo_e_pauta_por_fornecedor(self):
        # Operacional: vê tudo, sem marcar nem desfazer.
        response, api_get = self._get({"data": HOJE}, payload(pode_decidir=False))
        api_get.assert_called_once_with(API, {"data": HOJE}, timeout=90)
        self.assertContains(response, '<span class="nav-label">7. Decisões de pagamento</span>')
        self.assertContains(response, "Qua, 23/12/2026 · hoje")
        # Atalhos e semana com devido, decidido e realizado.
        self.assertContains(response, '>Ontem</a>')
        self.assertContains(response, 'href="?data=2026-12-22"')
        self.assertContains(response, "Próxima semana ›")
        # Dia passado: o que ficou sem baixa = devido 40 + decidido 70.
        self.assertContains(response, '⚠ <i class="dp-moeda">R$ </i>110,00 não pago', html=False)
        self.assertContains(response, "R$ 230,00")
        # Valor do dia em cada dia da semana e o total da semana.
        self.assertContains(response, '<small>Valor do dia</small><b><i class="dp-moeda">R$ </i>180,00</b>', html=False)
        self.assertContains(response, '<small>Valor na semana</small><strong>R$ 470,00</strong>', html=False)
        self.assertNotContains(response, "Decidido ainda não pago")
        # Resumo do dia como a API envia.
        self.assertContains(response, '<small>Valor do dia</small><strong>R$ 180,00</strong>', html=False)
        self.assertContains(response, '<small>Devido</small><strong>R$ 50,00</strong>', html=False)
        self.assertContains(response, '<small>Decidido</small><strong>R$ 100,00</strong>', html=False)
        self.assertContains(response, '<small>Realizado (MV)</small><strong>R$ 30,00</strong>', html=False)
        # Realizado dividido: vencimento do dia x outros vencimentos.
        self.assertContains(response, 'Vencimento do dia <b>R$ 10,00</b>', html=False)
        self.assertContains(response, 'Outros vencimentos <b>R$ 20,00</b>', html=False)
        self.assertNotContains(response, "<span>Pagamentos baixados</span>", html=False)
        # Cada dia só com os vencimentos do dia: sem card de atraso.
        self.assertNotContains(response, "Em atraso na pauta")
        self.assertContains(response, "Pago sem decisão")
        # Pauta: fornecedor, essencialidade, tipo e situação da decisão.
        conteudo = response.content.decode()
        self.assertLess(conteudo.index("LAVANDERIA ALFA"), conteudo.index("CLINICA BETA"))
        self.assertContains(response, "5 · Extrema")
        self.assertContains(response, 'dp-tipo dp-tipo--acordo')
        self.assertContains(response, "Pagar · aguardando")
        self.assertContains(response, "Pagar em 24/12")
        self.assertContains(response, "Pago sem decisão")
        self.assertContains(response, "Diretora Financeira")
        self.assertNotContains(response, 'name="parcelas"')
        self.assertContains(response, "Somente a direção financeira registra decisões")

    def test_direcao_marca_titulos_e_desfaz(self):
        # Marcar para pagar: só na visão do card Devido.
        response, _ = self._get({"data": HOJE, "faixa": "devido"})
        self.assertContains(response, 'name="parcelas" value="2" data-saldo="50.00"')
        self.assertContains(response, 'name="data_decisao" value="2026-12-23"')
        self.assertContains(response, 'name="marcar"')
        # Decidido: título já autorizado, só desfazer (ou alterar o
        # vencimento); marcar de novo seria uma segunda autorização.
        response, _ = self._get({"data": HOJE, "faixa": "decidido"})
        self.assertContains(response, 'name="desfazer_id" value="7"')
        self.assertNotContains(response, 'name="parcelas"')
        self.assertNotContains(response, 'name="data_decisao"')
        self.assertNotContains(response, 'name="marcar"')
        self.assertNotContains(response, 'class="dp-todos"')
        self.assertContains(response, "Títulos já autorizados")
        self.assertRegex(response.content.decode(), r'dp-check-leitura" disabled checked title="Já decidido')

    def test_fora_de_devido_e_decidido_a_pauta_e_so_consulta(self):
        for params in ({}, {"faixa": "valor"}, {"faixa": "realizado"}):
            with self.subTest(params=params):
                response, _ = self._get({"data": HOJE, **params})
                conteudo = response.content.decode()
                self.assertNotContains(response, 'name="parcelas"')
                self.assertNotContains(response, 'name="desfazer_id"')
                self.assertNotContains(response, 'name="data_decisao"')
                self.assertNotContains(response, 'class="dp-todos"')
                self.assertContains(response, "Visão só para consulta")
                self.assertIn("faixa=devido", conteudo)
                # Decidido aparece marcado e travado; sem decisão, travado.
                for caixa in re.findall(r'<input type="checkbox" class="form-check-input dp-check-leitura"[^>]*>', conteudo):
                    self.assertIn(" disabled", caixa)
        response, _ = self._get({"data": HOJE, "faixa": "valor"})
        conteudo = response.content.decode()
        self.assertRegex(conteudo, r'dp-check-leitura" disabled checked title="Já decidido: Pagar · aguardando"')
        self.assertRegex(conteudo, r'dp-check-leitura" disabled title="Sem decisão')

    def test_somente_leitura_quando_a_api_nao_permite(self):
        response, _ = self._get({"data": HOJE}, payload(pode_decidir=False))
        self.assertNotContains(response, 'name="parcelas"')
        self.assertNotContains(response, 'name="desfazer_id"')

    def test_dia_passado_nao_permite_decidir(self):
        dados = payload()
        dados["data"] = "2026-12-22"
        response, _ = self._get({"data": "2026-12-22"}, dados)
        self.assertContains(response, "· dia anterior")
        self.assertContains(response, "Decidido e não pago")
        self.assertNotContains(response, 'name="parcelas"')

    def test_filtros_recortam_a_pauta(self):
        response, api_get = self._get({"data": HOJE, "tipo": "acordo", "essencialidade": "sem", "q": "beta"})
        api_get.assert_called_once_with(API, {"data": HOJE}, timeout=90)
        self.assertContains(response, "CLINICA BETA")
        self.assertNotContains(response, "LAVANDERIA ALFA")
        self.assertContains(response, "1-1 de 1 fornecedores exibidos")
        self.assertContains(response, "<span>Saldo em aberto</span><strong>R$ 80,00</strong>", html=False)
        response, _ = self._get({"data": HOJE, "situacao": "decidido"})
        self.assertContains(response, "LAVANDERIA ALFA")
        self.assertNotContains(response, "ENERGIA GAMA")
        response, _ = self._get({"data": HOJE, "situacao": "pago"})
        self.assertContains(response, "<span>Títulos</span><strong>1</strong>", html=False)

    def test_filtros_por_centro_de_custo_e_conta_contabil(self):
        response, _ = self._get({"data": HOJE})
        self.assertContains(response, '<option value="3" >3 · CENTRO CIRURGICO</option>', html=False)
        self.assertContains(response, '<option value="7" >7 · UTI ADULTO</option>', html=False)
        self.assertContains(response, '<option value="4101" >4101 · SERVICOS DE LAVANDERIA</option>', html=False)
        self.assertContains(response, "Conta 4101 · SERVICOS DE LAVANDERIA")
        self.assertContains(response, "C. custo: CENTRO CIRURGICO, UTI ADULTO")
        self.assertContains(response, "Processo: 12 · Fornecedores")
        self.assertContains(response, "Processo:", count=1)
        response, _ = self._get({"data": HOJE, "q": "fornecedores"})
        self.assertContains(response, "LAVANDERIA ALFA")
        self.assertNotContains(response, "CLINICA BETA")
        response, _ = self._get({"data": HOJE, "centro_custo": "7"})
        self.assertContains(response, "LAVANDERIA ALFA")
        self.assertContains(response, "CLINICA BETA")
        self.assertNotContains(response, "ENERGIA GAMA")
        self.assertContains(response, '<option value="7" selected>7 · UTI ADULTO</option>', html=False)
        self.assertContains(response, "<span>Títulos</span><strong>2</strong>", html=False)
        response, _ = self._get({"data": HOJE, "centro_custo": "3", "conta": "4200"})
        self.assertContains(response, "Nenhum título na pauta deste dia com esses filtros")
        response, _ = self._get({"data": HOJE, "conta": "4200"})
        self.assertContains(response, "CLINICA BETA")
        self.assertNotContains(response, "LAVANDERIA ALFA")
        response, api_get = self._get({"data": HOJE, "centro_custo": "abc", "conta": "1;x"})
        self.assertContains(response, "<span>Títulos</span><strong>4</strong>", html=False)
        api_get.assert_called_once_with(API, {"data": HOJE}, timeout=90)

    def test_filtro_de_vencimento_e_pauta_de_outro_dia(self):
        # "Em atraso" saiu: o valor antigo é ignorado (sem filtro).
        response, _ = self._get({"data": HOJE, "vencimento": "em_atraso"})
        self.assertNotContains(response, '<option value="em_atraso"')
        self.assertContains(response, "ENERGIA GAMA")
        self.assertContains(response, "Somente saldos em aberto. Para consultar quitados")
        response, _ = self._get({"data": HOJE, "vencimento": "do_dia"})
        self.assertNotContains(response, "LAVANDERIA ALFA")
        self.assertContains(response, "ENERGIA GAMA")
        self.assertContains(response, "<span>Títulos</span><strong>2</strong>", html=False)
        dados = payload()
        dados["data"] = "2026-12-24"
        dados["itens"] = dados["itens"][3:]
        response, _ = self._get({"data": "2026-12-24"}, dados)
        self.assertNotContains(response, "Em atraso na pauta")
        self.assertContains(response, "Somente saldos em aberto. Para consultar quitados")

    def test_aviso_quando_centro_de_custo_indisponivel(self):
        dados = payload()
        dados["centros_custo_indisponiveis"] = True
        response, _ = self._get({"data": HOJE}, dados)
        self.assertContains(response, "O MV não respondeu ao consultar os centros de custo")
        self.assertContains(response, 'name="centro_custo" class="form-select" disabled')
        response, _ = self._get({"data": HOJE})
        self.assertNotContains(response, "O MV não respondeu ao consultar os centros de custo")

    def test_pauta_em_cards_recolhidos_com_expandir_e_colapsar(self):
        response, _ = self._get({"data": HOJE})
        self.assertContains(response, 'class="follow-up-glosa-card dp-fornecedor" x-data="{ open: false }"', count=3)
        self.assertContains(response, "expand-dp-pauta")
        self.assertContains(response, ">Expandir</button>")
        self.assertContains(response, ">Colapsar todos</button>")
        self.assertContains(response, "<small>FORNECEDOR</small>")
        self.assertContains(response, "(1 em atraso)")
        self.assertContains(response, "<small>1º VENCIMENTO</small><strong>20/12/2026</strong>", html=False)
        self.assertContains(response, 'x-show="open" x-cloak')
        self.assertNotContains(response, "pagination-footer")
        self.assertContains(response, '<main class="content follow-up-compact content--natural-scroll">')
        self.assertContains(response, 'class="results-list follow-up-glosa-list dp-pauta-lista"')

    def test_pauta_paginada_por_fornecedor(self):
        dados = payload()
        dados["itens"] = [
            _item(100 + n, 500 + n, f"FORNECEDOR {n:02d}", 1, "normal", HOJE, "10.00") for n in range(45)
        ]
        response, _ = self._get({"data": HOJE, "tipo": "recorrente"}, dados)
        self.assertContains(response, "1-20 de 45 fornecedores exibidos")
        self.assertContains(response, "FORNECEDOR 19")
        self.assertNotContains(response, "FORNECEDOR 20")
        self.assertContains(response, 'href="?data=2026-12-23&amp;tipo=recorrente&amp;situacao=aberto&amp;page=2"')
        self.assertContains(response, "<span>Títulos</span><strong>45</strong>", html=False)
        self.assertContains(response, "Página 1 de 3")
        response, _ = self._get({"data": HOJE, "tipo": "recorrente", "page": "3"}, dados)
        self.assertContains(response, "41-45 de 45 fornecedores exibidos")
        self.assertContains(response, "FORNECEDOR 44")
        self.assertContains(response, 'name="voltar" value="?data=2026-12-23&amp;tipo=recorrente&amp;situacao=aberto&amp;page=3"')
        response, _ = self._get({"data": HOJE, "page": "99"}, dados)
        self.assertContains(response, "41-45 de 45 fornecedores exibidos")
        response, _ = self._get({"data": HOJE, "page": "abc"}, dados)
        self.assertContains(response, "1-20 de 45 fornecedores exibidos")

    def test_parametros_invalidos_usam_hoje(self):
        _, api_get = self._get({"data": "23/12/2026", "tipo": "x"})
        api_get.assert_called_once_with(API, {"data": HOJE}, timeout=90)

    def test_post_decidir_envia_titulos_e_volta_ao_dia(self):
        with patch(API_POST, return_value={"detail": "2 título(s) marcado(s) para pagar em 23/12/2026."}) as api_post:
            response = self.client.post(URL, {
                "parcelas": ["1", "2", "x"], "data_decisao": HOJE, "observacao": " prioridade ",
                "voltar": "?data=2026-12-23&tipo=acordo",
            })
        # Gravar confere o MV inteiro: espera os 90 s, não o API_TIMEOUT.
        api_post.assert_called_once_with(
            API, {"data": HOJE, "parcelas": [1, 2], "observacao": "prioridade"}, timeout=90
        )
        self.assertRedirects(response, URL + "?data=2026-12-23&tipo=acordo", fetch_redirect_response=False)

    def test_post_por_fetch_responde_json(self):
        with patch(API_POST, return_value={"detail": "1 título(s) marcado(s) para pagar em 23/12/2026."}):
            response = self.client.post(
                URL, {"parcelas": ["2"], "data_decisao": HOJE}, HTTP_ACCEPT="application/json"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"detail": "1 título(s) marcado(s) para pagar em 23/12/2026."})
        with patch(API_POST, side_effect=ApiError("tempo", status_code=None)):
            response = self.client.post(
                URL, {"parcelas": ["2"], "data_decisao": HOJE}, HTTP_ACCEPT="application/json"
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("Confira a tela antes de repetir", response.json()["detail"])
        response = self.client.post(URL, {"data_decisao": HOJE}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 422)

    def test_tipo_so_acordo_ou_recorrente(self):
        dados = payload()
        dados["itens"].append(_item(9, 90, "AGUA DELTA", 1, "recorrente", HOJE, "15.00"))
        response, _ = self._get({"data": HOJE}, dados)
        self.assertContains(response, '<option value="recorrente" >Recorrente</option>', html=False)
        self.assertNotContains(response, '<option value="normal"')
        self.assertNotContains(response, "dp-tipo--normal")
        self.assertNotContains(response, ">Normal<")
        response, _ = self._get({"data": HOJE, "tipo": "recorrente"}, dados)
        self.assertContains(response, "LAVANDERIA ALFA")  # "normal" na API
        self.assertContains(response, "AGUA DELTA")
        self.assertNotContains(response, "CLINICA BETA")

    def test_rotulo_criticidade(self):
        response, _ = self._get({"data": HOJE})
        self.assertContains(response, '<label for="dp-essencialidade">Criticidade</label>', html=False)
        self.assertContains(response, "<small>CRITICIDADE</small>")
        self.assertNotContains(response, "ESSENCIALIDADE")

    def test_filtro_por_classificacao_do_mv(self):
        dados = payload()
        dados["itens"][1]["classificacao"] = "ACORDO"
        dados["itens"][2]["classificacao"] = "CORRENTE EM ACORDO"
        response, _ = self._get({"data": HOJE}, dados)
        self.assertContains(response, '<option value="__sem__" >Sem classificação</option>', html=False)
        conteudo = response.content.decode()
        self.assertLess(conteudo.index('<option value="ACORDO" >'), conteudo.index('<option value="CORRENTE EM ACORDO" >'))
        self.assertContains(response, "Classif.: ACORDO")
        response, _ = self._get({"data": HOJE, "classificacao": "ACORDO"}, dados)
        self.assertContains(response, "CLINICA BETA")
        self.assertNotContains(response, "LAVANDERIA ALFA")
        self.assertContains(response, "<span>Títulos</span><strong>1</strong>", html=False)
        self.assertContains(response, '<option value="ACORDO" selected>ACORDO</option>', html=False)
        response, _ = self._get({"data": HOJE, "classificacao": "__sem__"}, dados)
        self.assertContains(response, "LAVANDERIA ALFA")
        self.assertNotContains(response, "Classif.: ACORDO")

    def test_cada_titulo_tem_historico_de_vencimento(self):
        response, _ = self._get({"data": HOJE})
        self.assertContains(response, "dpHistorico('/financeiro/contas-a-pagar/decisoes/vencimentos/1/')")
        self.assertContains(response, 'aria-controls="dp-hist-1"')
        self.assertContains(response, 'class="dp-hist-row" id="dp-hist-1" x-show="aberto" x-cloak')
        # Histórico em linha do tempo compacta; sem formulário de alteração.
        self.assertContains(response, 'class="dp-linha-tempo"')
        self.assertNotContains(response, "dp-hist-form")
        # Com a gravação desligada, nem botão nem modal.
        self.assertNotContains(response, "dp-prorrogar-btn")
        self.assertNotContains(response, 'x-data="dpProrrogar()"')
        self.assertNotContains(response, "dp-col-acao")
        # Coluna "Pago em" (data de pagamento/baixa) entra na tabela.
        self.assertContains(response, '<td colspan="10">')

    def test_historico_de_vencimento_vem_da_api(self):
        historico = {"codigo_parcela": 1, "historico": [], "historico_mv_indisponivel": False,
                     "motivos": [], "pode_alterar_vencimento": False}
        with patch(API_GET, return_value=historico) as api_get:
            response = self.client.get(URL + "vencimentos/1/")
        api_get.assert_called_once_with(API + "/vencimentos/1", timeout=90)
        self.assertEqual(response.json(), historico)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        with patch(API_GET, side_effect=ApiError("fora", status_code=None)):
            response = self.client.get(URL + "vencimentos/1/")
        self.assertEqual(response.status_code, 502)
        self.assertIn("demorou", response.json()["detail"])

    def test_alteracao_de_vencimento_valida_antes_de_chamar_a_api(self):
        with patch(API_POST) as api_post:
            response = self.client.post(URL + "vencimentos/1/", {
                "vencimento_novo": "2026-12-30", "codigo_motivo": "3", "justificativa": "curta",
            })
        self.assertEqual(response.status_code, 422)
        api_post.assert_not_called()
        with patch(API_POST, return_value={"detail": "ok"}) as api_post:
            response = self.client.post(URL + "vencimentos/1/", {
                "vencimento_novo": "2026-12-30", "codigo_motivo": "3",
                "justificativa": "  Fornecedor pediu para pagar no fim do mês  ",
            })
        api_post.assert_called_once_with(API + "/vencimentos/1", {
            "vencimento_atual": None, "vencimento_novo": "2026-12-30", "codigo_motivo": 3,
            "justificativa": "Fornecedor pediu para pagar no fim do mês",
        })
        self.assertEqual(response.json(), {"detail": "ok"})
        with patch(API_POST, side_effect=ApiError("proibido", status_code=403)), \
                patch("core.views.extract_api_error_message", return_value="Só a direção financeira."):
            response = self.client.post(URL + "vencimentos/1/", {
                "vencimento_novo": "2026-12-30", "codigo_motivo": "3", "justificativa": "Justificativa válida",
            })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "Só a direção financeira.")

    def test_historico_exige_acesso_a_tela(self):
        self._entrar(("follow_up_glosas",))
        with patch(API_GET) as api_get:
            response = self.client.get(URL + "vencimentos/1/")
        api_get.assert_not_called()
        self.assertNotEqual(response.status_code, 200)

    def test_post_desfazer_e_erro_da_api(self):
        with patch(API_POST, side_effect=ApiError("proibido", status_code=403)) as api_post, \
                patch("core.views.extract_api_error_message", return_value="Só a direção financeira registra decisões de pagamento."):
            response = self.client.post(URL, {"desfazer_id": "7", "voltar": "//externo"}, follow=False)
        api_post.assert_called_once_with(API + "/cancelar", {"ids": [7]}, timeout=90)
        self.assertRedirects(response, URL + "?", fetch_redirect_response=False)

    def test_post_sem_titulos_nao_chama_a_api(self):
        with patch(API_POST) as api_post:
            self.client.post(URL, {"data_decisao": HOJE})
        api_post.assert_not_called()

    def test_erro_da_api_mostra_mensagem(self):
        with patch(API_GET, side_effect=ApiError("fora", status_code=None)):
            response = self.client.get(URL)
        self.assertContains(response, "Não foi possível carregar as decisões")

    def test_acesso(self):
        self.assertIn("contas_pagar_decisoes_direcao", RESTRICTED_KEYS)
        for telas in (("contas_pagar_gestao",), ("contas_pagar_decisoes_direcao",)):
            self._entrar(telas)
            response, _ = self._get({"data": HOJE})
            self.assertEqual(response.status_code, 200)
        self._entrar(("follow_up_glosas",))
        with patch(API_GET) as api_get:
            response = self.client.get(URL)
        api_get.assert_not_called()
        self.assertNotEqual(response.status_code, 200)


class CalendarioEstreitoTests(TestCase):
    """Com o menu lateral aberto o calendário fica estreito: os valores do
    dia descem para baixo do rótulo em vez de vazar do card."""

    def test_css_empilha_rotulo_e_valor_no_calendario_estreito(self):
        from pathlib import Path

        from django.conf import settings

        css = (Path(settings.BASE_DIR) / "static" / "css" / "decisoes-pagamento.css").read_text()
        self.assertIn(".dp-semana { container-type: inline-size; }", css)
        # Primeiro compacta (sem "R$") na mesma linha; só bem estreito empilha.
        self.assertIn("@container (max-width: 1440px) {\n  .dp-moeda { display: none; }", css)
        self.assertIn("@container (max-width: 1080px) {\n  .dp-dia-linha { display: grid;", css)
        self.assertIn(".dp-dia-linha { flex-wrap: wrap;", css)
        template = (Path(settings.BASE_DIR) / "templates" / "contas_pagar_decisoes.html").read_text()
        self.assertIn("decisoes-pagamento.css' %}?v=20261230-44", template)
        self.assertIn('<b><i class="dp-moeda">R$ </i>{{ cel.valor|br_currency }}</b>', template)


class DicasDosCardsTests(TestCase):
    """"!" no canto dos cards Realizado (MV) e Pago sem decisão."""

    def setUp(self):
        session = self.client.session
        session["api_access_token"] = "token"
        session["api_user"] = {"id": 4, "nome": "Direção", "perfil": "usuario",
                               "telas_permitidas": ["contas_pagar_operacao"]}
        session.save()

    def _get(self, dados):
        with patch(API_GET, return_value=dados), patch("core.contas_pagar_decisoes.datetime") as relogio:
            relogio.now.return_value.date.return_value = date(2026, 12, 23)
            return self.client.get(URL, {"data": HOJE})

    def test_cards_tem_o_icone_com_a_explicacao(self):
        dados = payload()
        dados["resumo"].update(realizado="200.00", decidido_pago="50.00", pago_sem_decisao="150.00")
        conteudo = self._get(dados).content.decode()
        self.assertEqual(conteudo.count('class="dp-card-info"'), 2)
        self.assertIn("sem uma decisão “Pagar” registrada no Receita Certa", conteudo)
        self.assertIn("Mostra a aderência às decisões da reunião", conteudo)
        self.assertIn("Aderência do dia: 25,0% do realizado teve decisão no Receita Certa.", conteudo)
        self.assertIn("Vencimento do dia: baixas de títulos que vencem neste dia.", conteudo)
        self.assertIn("Outros vencimentos: baixas neste dia de títulos com outro vencimento", conteudo)
        # O clique no "!" não aciona o filtro do card.
        self.assertIn('@click.prevent.stop="aberta = !aberta"', conteudo)

    def test_sem_baixa_no_dia_nao_mostra_aderencia(self):
        dados = payload()
        dados["resumo"].update(realizado="0.00", decidido_pago="0.00")
        self.assertNotContains(self._get(dados), "Aderência do dia")


class AderenciaTests(TestCase):
    def test_percentual_do_realizado_com_decisao(self):
        from core.contas_pagar_decisoes import aderencia

        self.assertEqual(aderencia({"realizado": "674100.12", "decidido_pago": "57922.11"}), "8,6%")
        self.assertEqual(aderencia({"realizado": "100.00", "decidido_pago": "100.00"}), "100,0%")
        self.assertIsNone(aderencia({"realizado": "0.00", "decidido_pago": "0.00"}))
        self.assertIsNone(aderencia({}))


class PagoEmELinhagemTests(TestCase):
    """Pauta com a data de pagamento/baixa e histórico com a linhagem."""

    def setUp(self):
        DicasDosCardsTests.setUp(self)

    def _get(self, dados, params=None):
        with patch(API_GET, return_value=dados), patch("core.contas_pagar_decisoes.datetime") as relogio:
            relogio.now.return_value.date.return_value = date(2026, 12, 23)
            return self.client.get(URL, {"data": HOJE, "situacao": "todas", **(params or {})})

    def test_pauta_mostra_a_data_de_pagamento_baixa(self):
        dados = payload()
        item = next(i for i in dados["itens"] if i["codigo_parcela"] == 5)
        item["pagamentos"] = [{"data": "2026-12-23", "valor": "30.00", "processo": "Débito C/C"}]
        conteudo = self._get(dados).content.decode()
        self.assertIn('<th title="Data de pagamento/baixa no MV">Pago em</th>', conteudo)
        self.assertIn('<span title="Baixa no MV: R$ 30,00 · Débito C/C">23/12/2026</span>', conteudo)

    def test_varias_baixas_mostram_data_e_valor(self):
        dados = payload()
        item = next(i for i in dados["itens"] if i["codigo_parcela"] == 5)
        item["pagamentos"] = [
            {"data": "2026-12-20", "valor": "10.00", "processo": None},
            {"data": "2026-12-23", "valor": "20.00", "processo": None},
        ]
        conteudo = self._get(dados).content.decode()
        self.assertIn("20/12/2026 <small>R$ 10,00</small>", conteudo)
        self.assertIn("23/12/2026 <small>R$ 20,00</small>", conteudo)

    def test_historico_tem_a_linhagem_com_matricula_e_nome(self):
        conteudo = self._get(payload()).content.decode()
        self.assertIn('aria-label="Linhagem do título"', conteudo)
        self.assertIn('x-for="(e, i) in dados.linhagem"', conteudo)
        self.assertIn('title="Matrícula (login MV)" x-text="e.login_mv', conteudo)
        self.assertIn("rotulo(tipo)", conteudo)
        self.assertIn("dados.linhagem_mv_indisponivel", conteudo)

    def test_excel_leva_a_data_da_baixa(self):
        from io import BytesIO

        from openpyxl import load_workbook

        dados = payload()
        for item in dados["itens"]:
            item["pagamentos"] = []
        item = next(i for i in dados["itens"] if i["codigo_parcela"] == 5)
        item["pagamentos"] = [
            {"data": "2026-12-20", "valor": "10.00", "processo": None},
            {"data": "2026-12-23", "valor": "20.00", "processo": None},
        ]
        with patch(API_GET, return_value=dados):
            response = self.client.get(URL, {"data": HOJE, "situacao": "todas", "exportar": "xlsx"})
        ws = load_workbook(BytesIO(response.content))["Títulos"]
        cabecalho = [c.value for c in ws[1]]
        coluna = cabecalho.index("Pago em (baixa)")
        self.assertEqual(cabecalho[coluna - 1], "Pago no dia")
        valores = {linha[3]: linha[coluna] for linha in ws.iter_rows(min_row=2, values_only=True)}
        self.assertEqual(valores["1005/1"], "20/12/2026; 23/12/2026")


class ColunaDecisaoTests(TestCase):
    """A coluna Decisão não pode ser encoberta pelo botão da coluna Ação."""

    def setUp(self):
        DicasDosCardsTests.setUp(self)

    def test_colunas_fixas_deixam_espaco_para_decisao_e_acao(self):
        import re
        from pathlib import Path

        from django.conf import settings

        base = Path(settings.BASE_DIR)
        parcial = (base / "templates" / "partials" / "dp_fornecedor.html").read_text(encoding="utf-8")
        css = (base / "static" / "css" / "decisoes-pagamento.css").read_text(encoding="utf-8")
        self.assertIn('<col class="dp-c-titulo"><col class="dp-c-doc">', parcial)
        self.assertNotIn('<col style="width:', parcial)
        self.assertIn("col.dp-col-acao { width: 130px; }", css)
        self.assertIn("  col.dp-c-doc { width: auto; }", css)
        # Sem rolagem horizontal: a tabela se acomoda e compacta no card estreito.
        self.assertNotIn("dp-titulos-rolagem", parcial)
        self.assertNotIn("min-width: 1280px", css)
        self.assertIn(".dp-titulos-secao { container-type: inline-size; }", css)
        self.assertIn("@container (max-width: 1240px) {\n  .dp-titulos { font-size: .76rem; }", css)
        self.assertIn("  .dp-titulos .dp-rs { display: none; }", css)
        self.assertIn("white-space: normal; text-align: center; cursor: pointer; }", css)

    def test_decisao_mostra_so_o_selo_sem_valor_e_data(self):
        dados = payload()
        with patch(API_GET, return_value=dados), patch("core.contas_pagar_decisoes.datetime") as relogio:
            relogio.now.return_value.date.return_value = date(2026, 12, 23)
            response = self.client.get(URL, {"data": HOJE})
        html = response.content.decode()
        self.assertNotIn("<small title=", html)
        self.assertIn("· Diretora Financeira em 23/12/2026 09:10", html)  # só no title do selo
        self.assertIn("(detalhes no Histórico)", html)
        self.assertIn('<td class="dp-num"><span class="dp-rs">R$ </span>', html)
