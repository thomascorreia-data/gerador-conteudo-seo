"""
Testes de enviando/enviando_faq_feriados/enviando-faq-feriados.py — só
carregar_itens() e o formato do payload (lógica pura, sem chamar a API de
produção). Carregado via importlib (nome de arquivo com hífen não é um
identificador Python válido).
"""

import importlib.util
import json
import os

_CAMINHO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "enviando", "enviando_faq_feriados", "enviando-faq-feriados.py",
)
_spec = importlib.util.spec_from_file_location("enviando_faq_feriados", _CAMINHO)
enviando_faq_feriados = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(enviando_faq_feriados)

carregar_itens = enviando_faq_feriados.carregar_itens
arquivar = enviando_faq_feriados.arquivar


def _escrever_json(tmp_path, dados):
    caminho = tmp_path / "descricoes-geradas.json"
    caminho.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    return str(caminho)


def test_carrega_item_com_code_e_faqs(tmp_path):
    caminho = _escrever_json(tmp_path, [
        {
            "tema": "https://www.buser.com.br/feriados/corpus-christi",
            "company_slug": "corpus-christi",
            "faqs": [{"question": "Quando ocorre o feriado?", "answer": "Em maio ou junho, data móvel."}],
        },
    ])

    itens = carregar_itens(caminho)

    assert len(itens) == 1
    assert itens[0]["code"] == "corpus-christi"
    assert itens[0]["faqs"] == [{"question": "Quando ocorre o feriado?", "answer": "Em maio ou junho, data móvel."}]
    assert itens[0]["nome"] == "https://www.buser.com.br/feriados/corpus-christi"


def test_carrega_varios_feriados_do_mesmo_arquivo(tmp_path):
    caminho = _escrever_json(tmp_path, [
        {"tema": "a", "company_slug": "tiradentes", "faqs": [{"question": "P1", "answer": "R1"}]},
        {"tema": "b", "company_slug": "ano-novo", "faqs": [{"question": "P2", "answer": "R2"}]},
    ])

    itens = carregar_itens(caminho)

    assert [i["code"] for i in itens] == ["tiradentes", "ano-novo"]


def test_pula_item_sem_company_slug_ou_sem_faqs(tmp_path):
    caminho = _escrever_json(tmp_path, [
        {"tema": "Descrição qualquer", "formato": "Descrição", "conteudo_gerado": "texto"},
        {"tema": "FAQ que deu erro", "formato": "FAQ", "erro": "não gerou nada"},
        {"tema": "ok", "company_slug": "natal", "faqs": [{"question": "P", "answer": "R"}]},
    ])

    itens = carregar_itens(caminho)

    assert len(itens) == 1
    assert itens[0]["code"] == "natal"


def test_arquivo_sem_itens_validos_devolve_lista_vazia(tmp_path):
    caminho = _escrever_json(tmp_path, [
        {"tema": "Descrição qualquer", "conteudo_gerado": "texto"},
    ])

    assert carregar_itens(caminho) == []


def test_enviar_dry_run_monta_faq_items_como_string_json(capsys):
    # Contrato da API (diferente do FAQ de empresa): "faq_items" é uma
    # STRING JSON, não uma lista direta.
    item = {
        "nome": "https://www.buser.com.br/feriados/natal",
        "code": "natal",
        "faqs": [{"question": "Quando é o Natal?", "answer": "25 de dezembro."}],
    }

    enviando_faq_feriados.enviar(item, dry_run=True)

    saida = capsys.readouterr().out
    linhas = saida.strip().split("\n", 1)
    payload = json.loads(linhas[1])
    assert isinstance(payload["faq_items"], str)
    assert json.loads(payload["faq_items"]) == item["faqs"]
    assert "faq_title" not in payload
    assert "about_text" not in payload


def test_arquivar_move_arquivo_pra_pasta_jsons_enviados(tmp_path, monkeypatch):
    pasta_destino = tmp_path / "jsons_enviados"
    monkeypatch.setattr(enviando_faq_feriados, "PASTA_JSONS_ENVIADOS", str(pasta_destino))

    origem = tmp_path / "descricoes-geradas.json"
    origem.write_text("[]", encoding="utf-8")

    arquivar(str(origem))

    assert not origem.exists()
    assert (pasta_destino / "descricoes-geradas.json").exists()
