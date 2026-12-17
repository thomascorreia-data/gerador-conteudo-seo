"""
Busca a data REAL (mês/dia) de um feriado fora da tabela verificada de
feriados_datas.py, via SerpApi (Google AI Overview) — em vez de perguntar
direto pro modelo e confiar na "memória" dele.

Por quê: testado ao vivo (ver sessão de verificação em massa de ~300
feriados de aniversário de cidade), pedir pro modelo "que dia é esse
feriado?" sem nenhuma fonte real tem uma taxa de ACERTO de ~10-20% pra
feriados municipais/estaduais pouco conhecidos — mesmo com "confiança
alta" reportada. O modelo confunde mês, confunde fundação com
emancipação/feriado oficial, ou inventa liso. Isso é esperado: fatos de
cauda longa (cidade pequena, feriado regional) têm pouquíssima repetição
no treino, diferente de feriados nacionais famosos (Tiradentes, Natal),
onde o modelo realmente "sabe".

A solução: em vez de perguntar "que dia é?" (memória pura), busca de
verdade no Google (mesmo mecanismo já usado em base_empresas.py pra achar
informação sobre empresa) e só então pede pro modelo EXTRAIR o mês/dia do
que foi encontrado — isso é extração de um texto real debaixo dos olhos
do modelo, não recordação de treino, e é um problema muito mais fácil e
confiável pra um LLM resolver.

Se a busca não trouxer nada confiável, devolve null em vez de inventar —
mesmo contrato de obter_mes_dia_fixo_feriado (interpretador_descricao.py).
"""

import json
import os

import requests
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

load_dotenv()

if not os.environ.get("OPENAI_API_KEY"):
    raise ValueError(
        "OPENAI_API_KEY não encontrada. Confira se o arquivo .env existe "
        "na raiz do projeto e tem a linha OPENAI_API_KEY=sk-..."
    )

SERPAPI_API_KEY = os.environ.get("SERPAPI_API_KEY")
SERPAPI_URL = "https://serpapi.com/search"

modelo = ChatOpenAI(model="gpt-4o-mini", temperature=0)


def _montar_query(nome_feriado: str, cidade: str = None, estado: str = None) -> str:
    """Frase em formato de pergunta — testado em base_empresas.py que isso
    ativa o AI Overview do Google com muito mais consistência do que só o
    nome sozinho."""
    partes = [f"quando é o feriado/aniversário de {nome_feriado}"]
    if cidade:
        partes.append(f"em {cidade}")
    if estado:
        partes.append(f"- {estado}")
    return " ".join(partes)


def _extrair_texto_ai_overview(dados: dict) -> str:
    """Mesmo formato de bloco usado em base_empresas.py — concatena os
    "text_blocks" do AI Overview num texto só."""
    blocos = (dados.get("ai_overview") or {}).get("text_blocks") or []
    partes = []
    for bloco in blocos:
        tipo = bloco.get("type")
        if tipo == "paragraph":
            partes.append(bloco.get("snippet", ""))
        elif tipo in ("list", "expandable"):
            for item in bloco.get("list", []):
                titulo = item.get("title")
                snippet = item.get("snippet", "")
                partes.append(f"{titulo}: {snippet}" if titulo else snippet)
        elif bloco.get("snippet"):
            partes.append(bloco["snippet"])
    return " ".join(p for p in partes if p)


def _extrair_texto_organico(dados: dict) -> str:
    """Fallback quando não vem AI Overview: concatena os snippets dos
    primeiros resultados orgânicos — ainda é texto real indexado pelo
    Google, não memória do modelo."""
    resultados = dados.get("organic_results") or []
    partes = [r.get("snippet", "") for r in resultados[:5] if r.get("snippet")]
    return " ".join(partes)


def _buscar_serp(nome_feriado: str, cidade: str = None, estado: str = None):
    """Faz a chamada de busca à SerpApi. Devolve (dados, erro)."""
    if not SERPAPI_API_KEY:
        return None, (
            "SERPAPI_API_KEY não encontrada. Confira se o arquivo .env existe "
            "na raiz do projeto e tem a linha SERPAPI_API_KEY=..."
        )

    params = {
        "engine": "google",
        "q": _montar_query(nome_feriado, cidade, estado),
        "hl": "pt-br",
        "gl": "br",
        "api_key": SERPAPI_API_KEY,
    }

    try:
        resp = requests.get(SERPAPI_URL, params=params, timeout=15)
        resp.raise_for_status()
        return resp.json(), None
    except Exception as e:
        return None, f"Erro ao consultar a SerpApi: {e}"


PROMPT_EXTRAIR_DATA = """Abaixo está um texto real, coletado de uma busca no Google, sobre o feriado/aniversário "{entidade}".

Leia o texto e diga se ele menciona um mês e dia FIXOS em que esse feriado/aniversário ocorre (ex: "comemorado em 15 de agosto", "fundada em 3 de março de 1920" — o ANO não importa aqui, só mês/dia).

IMPORTANTE: extraia SÓ o que estiver EXPLÍCITO no texto abaixo — não complete com conhecimento próprio, não invente. Se o texto não mencionar um mês/dia claro pra esse feriado específico, ou se for ambíguo/conflitante, devolva "tem_data_fixa": false.

TEXTO COLETADO:
{texto_busca}

Responda APENAS com um JSON, sem markdown, sem texto adicional, no formato:
{{
  "tem_data_fixa": true ou false,
  "mes": numero de 1 a 12, só se tem_data_fixa for true e estiver claro no texto, senão null,
  "dia": numero do dia, só se tem_data_fixa for true e estiver claro no texto, senão null
}}
"""


def obter_mes_dia_via_busca(nome_feriado: str, cidade: str = None, estado: str = None) -> dict:
    """Busca a data real no Google (SerpApi) e extrai mês/dia do texto
    encontrado — nunca da "memória" do modelo. Devolve
    {"tem_data_fixa": bool, "mes": int|None, "dia": int|None,
    "fonte_encontrada": bool} — "fonte_encontrada" é False quando a busca
    em si falhou ou não trouxe nada (pra quem chama saber se vale tentar
    o fallback de memória do modelo, ou só aceitar "não disponível")."""
    dados, erro = _buscar_serp(nome_feriado, cidade, estado)
    if erro or not dados:
        return {"tem_data_fixa": False, "mes": None, "dia": None, "fonte_encontrada": False}

    texto_busca = _extrair_texto_ai_overview(dados) or _extrair_texto_organico(dados)
    if not texto_busca:
        return {"tem_data_fixa": False, "mes": None, "dia": None, "fonte_encontrada": False}

    resposta = modelo.invoke(PROMPT_EXTRAIR_DATA.format(entidade=nome_feriado, texto_busca=texto_busca))
    texto_resposta = resposta.content.strip().replace("```json", "").replace("```", "").strip()

    try:
        resultado = json.loads(texto_resposta)
    except json.JSONDecodeError:
        return {"tem_data_fixa": False, "mes": None, "dia": None, "fonte_encontrada": True}

    resultado["fonte_encontrada"] = True
    return resultado


if __name__ == "__main__":
    import sys

    nome = sys.argv[1] if len(sys.argv) > 1 else "Aniversário de Mariana"
    cidade = sys.argv[2] if len(sys.argv) > 2 else None
    print(json.dumps(obter_mes_dia_via_busca(nome, cidade=cidade), ensure_ascii=False, indent=2))
