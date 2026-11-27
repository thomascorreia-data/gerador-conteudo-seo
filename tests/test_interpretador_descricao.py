"""
Testes de interpretador_descricao.py — foco em obter_mes_dia_fixo_feriado(),
que pede ao modelo só o mês/dia (fato de calendário) pra feriados fora da
tabela fixa de feriados_datas.py, deixando o ANO sempre ser calculado em
código (nunca pelo modelo).
"""

from interpretador_descricao import obter_mes_dia_fixo_feriado


class _FakeModelo:
    """Substitui o ChatOpenAI inteiro (não dá pra sobrescrever só o método
    ".invoke" de uma instância pydantic — ChatOpenAI bloqueia atribuir
    atributo que não é um field declarado)."""

    def __init__(self, resposta):
        self._resposta = resposta
        self.chamadas = []

    def invoke(self, prompt, **kwargs):
        self.chamadas.append(prompt)
        return type("_Resposta", (), {"content": self._resposta})()


def test_feriado_de_data_fixa_devolve_mes_e_dia(monkeypatch):
    fake = _FakeModelo('{"tem_data_fixa": true, "mes": 11, "dia": 17, "confianca": "alta"}')
    monkeypatch.setattr("interpretador_descricao.modelo", fake)

    resultado = obter_mes_dia_fixo_feriado("Tratado de Petrópolis")

    assert resultado == {"tem_data_fixa": True, "mes": 11, "dia": 17, "confianca": "alta"}


def test_feriado_movel_devolve_sem_data_fixa(monkeypatch):
    fake = _FakeModelo('{"tem_data_fixa": false, "mes": null, "dia": null, "confianca": "alta"}')
    monkeypatch.setattr("interpretador_descricao.modelo", fake)

    resultado = obter_mes_dia_fixo_feriado("Corpus Christi")

    assert resultado["tem_data_fixa"] is False
    assert resultado["mes"] is None
    assert resultado["dia"] is None


def test_feriado_incerto_devolve_null_em_vez_de_chutar(monkeypatch):
    fake = _FakeModelo('{"tem_data_fixa": false, "mes": null, "dia": null, "confianca": "baixa"}')
    monkeypatch.setattr("interpretador_descricao.modelo", fake)

    resultado = obter_mes_dia_fixo_feriado("Dia de Cabralzinho")

    assert resultado["mes"] is None
    assert resultado["confianca"] == "baixa"


def test_resposta_com_bloco_markdown_e_interpretada(monkeypatch):
    fake = _FakeModelo('```json\n{"tem_data_fixa": true, "mes": 3, "dia": 6, "confianca": "alta"}\n```')
    monkeypatch.setattr("interpretador_descricao.modelo", fake)

    resultado = obter_mes_dia_fixo_feriado("Revolução Pernambucana de 1817")

    assert resultado["mes"] == 3
    assert resultado["dia"] == 6
