"""
Testes de formatos/descricao/buscar_data_feriado.py — busca a data real
via SerpApi (Google) em vez de perguntar direto pro modelo. Sem chamar a
SerpApi/OpenAI de verdade: requests.get e modelo.invoke são sempre
monkeypatchados.
"""

from buscar_data_feriado import obter_mes_dia_via_busca


class _RespostaFalsa:
    def __init__(self, dados):
        self._dados = dados

    def raise_for_status(self):
        pass

    def json(self):
        return self._dados


class _FakeModelo:
    def __init__(self, resposta):
        self._resposta = resposta
        self.chamadas = []

    def invoke(self, prompt, **kwargs):
        self.chamadas.append(prompt)
        return type("_Resposta", (), {"content": self._resposta})()


def _dados_com_ai_overview(texto):
    return {
        "ai_overview": {
            "text_blocks": [{"type": "paragraph", "snippet": texto}],
        }
    }


def test_extrai_mes_dia_do_ai_overview(monkeypatch):
    monkeypatch.setattr(
        "buscar_data_feriado.requests.get",
        lambda url, params=None, timeout=None: _RespostaFalsa(
            _dados_com_ai_overview("A cidade de Mariana foi fundada em 16 de julho de 1696.")
        ),
    )
    monkeypatch.setattr(
        "buscar_data_feriado.modelo",
        _FakeModelo('{"tem_data_fixa": true, "mes": 7, "dia": 16}'),
    )

    resultado = obter_mes_dia_via_busca("Aniversário de Mariana", cidade="Mariana", estado="MG")

    assert resultado == {"tem_data_fixa": True, "mes": 7, "dia": 16, "fonte_encontrada": True}


def test_cai_pro_resultado_organico_sem_ai_overview(monkeypatch):
    dados = {"organic_results": [{"snippet": "O feriado municipal é comemorado em 8 de abril."}]}
    monkeypatch.setattr(
        "buscar_data_feriado.requests.get",
        lambda url, params=None, timeout=None: _RespostaFalsa(dados),
    )
    monkeypatch.setattr(
        "buscar_data_feriado.modelo",
        _FakeModelo('{"tem_data_fixa": true, "mes": 4, "dia": 8}'),
    )

    resultado = obter_mes_dia_via_busca("Aniversário de Santo André")

    assert resultado["mes"] == 4
    assert resultado["dia"] == 8


def test_sem_api_key_devolve_fonte_nao_encontrada(monkeypatch):
    monkeypatch.setattr("buscar_data_feriado.SERPAPI_API_KEY", None)

    resultado = obter_mes_dia_via_busca("Qualquer Feriado")

    assert resultado == {"tem_data_fixa": False, "mes": None, "dia": None, "fonte_encontrada": False}


def test_busca_sem_resultado_nenhum_devolve_fonte_nao_encontrada(monkeypatch):
    monkeypatch.setattr(
        "buscar_data_feriado.requests.get",
        lambda url, params=None, timeout=None: _RespostaFalsa({}),
    )

    resultado = obter_mes_dia_via_busca("Feriado Muito Obscuro")

    assert resultado == {"tem_data_fixa": False, "mes": None, "dia": None, "fonte_encontrada": False}


def test_erro_de_rede_devolve_fonte_nao_encontrada(monkeypatch):
    def _explode(url, params=None, timeout=None):
        raise Exception("falha de conexão")
    monkeypatch.setattr("buscar_data_feriado.requests.get", _explode)

    resultado = obter_mes_dia_via_busca("Qualquer Feriado")

    assert resultado == {"tem_data_fixa": False, "mes": None, "dia": None, "fonte_encontrada": False}


def test_texto_encontrado_mas_sem_data_clara_devolve_tem_data_fixa_false(monkeypatch):
    monkeypatch.setattr(
        "buscar_data_feriado.requests.get",
        lambda url, params=None, timeout=None: _RespostaFalsa(
            _dados_com_ai_overview("Essa é uma celebração tradicional da região, sem data fixa conhecida.")
        ),
    )
    monkeypatch.setattr(
        "buscar_data_feriado.modelo",
        _FakeModelo('{"tem_data_fixa": false, "mes": null, "dia": null}'),
    )

    resultado = obter_mes_dia_via_busca("Festa Qualquer")

    assert resultado["tem_data_fixa"] is False
    assert resultado["fonte_encontrada"] is True


def test_resposta_nao_json_do_modelo_devolve_tem_data_fixa_false(monkeypatch):
    monkeypatch.setattr(
        "buscar_data_feriado.requests.get",
        lambda url, params=None, timeout=None: _RespostaFalsa(_dados_com_ai_overview("Algum texto.")),
    )
    monkeypatch.setattr("buscar_data_feriado.modelo", _FakeModelo("isso não é json"))

    resultado = obter_mes_dia_via_busca("Festa Qualquer")

    assert resultado["tem_data_fixa"] is False
    assert resultado["fonte_encontrada"] is True
