"""
Testes de enviando/enviando_descricao_feriados/enviando-feriados.py — só
lógica pura (slugify, limpeza de tema, filtragem, distribuição de
títulos), sem chamar a API de produção. Nome do arquivo tem hífen (não é
um identificador Python válido), carregado via importlib.
"""

import importlib.util
import json
import os

_CAMINHO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "enviando", "enviando_descricao_feriados", "enviando-feriados.py",
)
_spec = importlib.util.spec_from_file_location("enviando_feriados", _CAMINHO)
enviando_feriados = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(enviando_feriados)

slugify = enviando_feriados.slugify
limpar_tema = enviando_feriados.limpar_tema
carregar_feriados = enviando_feriados.carregar_feriados
sortear_titulos = enviando_feriados.sortear_titulos
TITULOS = enviando_feriados.TITULOS


def test_slugify_remove_acento_e_normaliza():
    assert slugify("Corpus Christi") == "corpus-christi"
    assert slugify("Nossa Senhora da Apresentação") == "nossa-senhora-da-apresentacao"
    assert slugify("Dia do Trabalho") == "dia-do-trabalho"


def test_limpar_tema_remove_barra_invertida_sobrando():
    # Artefato real do JSON exportado pela interface: todo "tema" vem com
    # uma "\" a mais no final.
    assert limpar_tema("Tiradentes\\") == "Tiradentes"
    assert limpar_tema("Confraternização Universal\\") == "Confraternização Universal"


def test_limpar_tema_sem_barra_nao_mexe():
    assert limpar_tema("Carnaval") == "Carnaval"


def _escrever_json(tmp_path, itens):
    caminho = tmp_path / "descricoes.json"
    caminho.write_text(json.dumps(itens, ensure_ascii=False), encoding="utf-8")
    return str(caminho)


def test_carregar_feriados_filtra_so_categoria_feriado(tmp_path):
    itens = [
        {"tema": "Tiradentes\\", "categoria_identificada": "feriado", "conteudo_gerado": "texto do feriado"},
        {"tema": "São José\\", "categoria_identificada": "cidade", "conteudo_gerado": "texto da cidade"},
    ]
    caminho = _escrever_json(tmp_path, itens)

    feriados, pulados = carregar_feriados(caminho)

    assert len(feriados) == 1
    assert feriados[0] == {"nome": "Tiradentes", "code": "tiradentes", "about_text": "texto do feriado"}
    assert pulados == [("São José", "cidade")]


def test_carregar_feriados_usa_codigo_manual_quando_disponivel(tmp_path):
    # Caso real que motivou isso: o code de página em produção é escolhido
    # à mão (ex: "feriadooutubro"), não segue o slug adivinhado.
    itens = [
        {"tema": "Confraternização Universal\\", "categoria_identificada": "feriado", "conteudo_gerado": "texto"},
        {"tema": "Tiradentes\\", "categoria_identificada": "feriado", "conteudo_gerado": "outro texto"},
    ]
    caminho = _escrever_json(tmp_path, itens)

    feriados, _ = carregar_feriados(caminho, codigos_manuais={"Confraternização Universal": "ano-novo"})

    codigos = {f["nome"]: f["code"] for f in feriados}
    assert codigos["Confraternização Universal"] == "ano-novo"
    assert codigos["Tiradentes"] == "tiradentes"  # sem mapeamento manual, cai pro slug


def test_carregar_feriados_pula_item_sem_conteudo(tmp_path):
    itens = [
        {"tema": "Carnaval\\", "categoria_identificada": "feriado", "conteudo_gerado": ""},
        {"tema": "Natal\\", "categoria_identificada": "feriado", "erro": "Coleta para 'estado' ainda não implementada"},
    ]
    caminho = _escrever_json(tmp_path, itens)

    feriados, pulados = carregar_feriados(caminho)

    assert feriados == []
    assert ("Carnaval", "feriado") in pulados
    assert ("Natal", "feriado") in pulados


def test_sortear_titulos_distribui_igualmente_entre_as_3_variacoes():
    titulos = sortear_titulos(9)
    assert len(titulos) == 9
    for modelo in TITULOS:
        assert titulos.count(modelo) == 3


def test_sortear_titulos_quantidade_nao_multipla_de_3():
    titulos = sortear_titulos(7)
    assert len(titulos) == 7
    contagens = sorted(titulos.count(modelo) for modelo in TITULOS)
    assert contagens == [2, 2, 3]


def test_titulos_formatam_com_o_nome_do_feriado():
    for modelo in TITULOS:
        texto = modelo.format(feriado="Corpus Christi")
        assert "Corpus Christi" in texto
