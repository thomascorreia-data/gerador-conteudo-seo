"""
Grafo LangGraph que substitui o par interpretador_descricao + interacao_ia_
descricao como ponto de entrada de geração: classifica o tema, roteia pra
coleta certa por categoria, gera, humaniza e revisa o resultado — voltando
pra geração se algum revisor reprovar, até um teto de tentativas.

Só a coleta (e, pra empresa, a classificação de tipo) é ramificada por
categoria. Gerar, humanizar e os dois revisores são nós únicos,
compartilhados por qualquer categoria — o humanizador já funciona assim
hoje (roda pra qualquer descrição, não só empresa), então não faz sentido
duplicar esse trecho por categoria só porque os revisores são novos.

Existem dois revisores em sequência, barato primeiro:
  1. `revisor` — determinístico (sem LLM): palavra banida, contagem de
     palavras, passagem/viagem (só empresa), estrutura de parágrafos (só
     tom vendas). Roda sempre, é de graça.
  2. `revisor_ia` — só roda se o (1) já tiver aprovado. Usa outro invoke
     pra julgar só o TOM do texto (soa como vendas/informativo/promocional
     mesmo?) — não recebe as instruções/template de geração, então não
     tem como reprovar por regra nenhuma que já não seja checável no
     próprio texto lido isoladamente.

Desenho completo (com o motivo de cada decisão) em:
https://claude.ai/code/artifact/29df91fe-b5f2-4d65-81b8-33f7bb445103
"""

import json
import re
from typing import TypedDict

from langgraph.graph import StateGraph, END
from unidecode import unidecode

from interpretador_descricao import classificar_tema, classificar_abrangencia_feriado
from buscar_data_feriado import obter_mes_dia_via_busca
from base_empresas import coletar_empresa
from base_pontos_turisticos import coletar_ponto_turistico
from base_cidade import coletando_conteudo
from base_rodoviarias import coletar_rodoviaria
from base_lugares_genericos import coletar_lugar_generico
from base_eventos import coletar_evento
from base_feriados import coletar_feriado
from feriados_datas import calcular_data_feriado, calcular_proxima_ocorrencia, formatar_data_extenso, formatar_dia_semana
from interacao_ia_descricao import gerar_texto_bruto, humanizar_texto, modelo, montar_fontes_texto

MAX_TENTATIVAS = 3

# Revisor de IA: só julga o TOM do texto final, lido isoladamente — não
# recebe o template/instruções de geração. As regras de conteúdo (palavra
# banida, passagem/viagem, estrutura de parágrafos) já são checadas pelo
# revisor determinístico; dar o template inteiro pro revisor_ia também fazia
# ele reprovar por interpretação de regras estruturais que não é o papel
# dele julgar (e às vezes de forma equivocada, tipo achar que dois
# parágrafos já separados por linha em branco estavam "misturados").
PROMPT_REVISOR_IA = """Você é um revisor de tom de textos gerados por IA para um site de conteúdo sobre transporte rodoviário (Buser).

Leia o TEXTO FINAL abaixo e diga se o tom dele realmente soa como o tom pedido: "{tom}".

Guia rápido do que cada tom deve soar:
- "vendas": foco em conversão — incentiva a compra/reserva, cita benefícios diretos
- "informativo": neutro e objetivo, sem apelo comercial
- "promocional": envolvente, destaca diferenciais, mas sem apelo de urgência direto

SEJA TOLERANTE: reprove só se o tom estiver claramente errado pra categoria pedida — não é "poderia ser um pouco mais persuasivo" ou achismo de estilo, tem que ser algo que qualquer pessoa lendo reconheceria na hora como o tom errado. Na dúvida, aprove. Não julgue nada além do tom (nem estrutura, nem palavras específicas, nem regras de conteúdo) — isso já é conferido em outra etapa.

TEXTO FINAL:
{texto}

Responda APENAS com um JSON, sem markdown, sem texto adicional, no formato:
{{"tom_ok": true ou false, "motivos": ["motivo 1"]}}
"""

# Lista manual, de propósito (não regex de raiz) — cobre as formas mais
# comuns que já apareceram nos testes; outras conjugações mais raras podem
# passar sem ser pegas, e por ora tá tudo bem.
PALAVRAS_BANIDAS = [
    "memórias inesquecíveis", "não perca"
]

# Pega a alegação de "sede em {cidade}" no texto gerado, pra conferir se
# essa cidade realmente aparece nas fontes coletadas — achado num teste
# real: o modelo alegou "sede em São Paulo" pra uma empresa cujas fontes só
# mencionavam "Ceilândia, DF", confundindo uma rota (conecta ao Sudeste)
# com a sede de fato. Cobre os verbos mais comuns nos exemplos do prompt;
# frase com verbo diferente desses passa sem checar.
PADRAO_SEDE = re.compile(
    r"(?:com sede em|sediada em|localizada em|situada em|baseada em)\s+([^,.\n(]{2,40})",
    re.IGNORECASE,
)

# Palavras que indicam, na FONTE, que a cidade ali perto é mesmo a sede —
# não uma cidade de rota. Sem isso, "cidade aparece em algum lugar das
# fontes" dá falso positivo: testado ao vivo, uma empresa teve "São Paulo"
# citado só como cidade de ROTA na fonte ("conecta São Paulo, Uberlândia,
# Goiânia..."), e o modelo promoveu essa cidade de rota a "sede" — a
# checagem antiga deixava passar porque a string existia na fonte, só que
# no contexto errado.
PALAVRAS_CONTEXTO_SEDE = ["sede", "sediada", "matriz", "localizada", "situada", "baseada", "fundada"]
JANELA_CONTEXTO_SEDE = 60  # caracteres pra cada lado da cidade, na fonte


def _cidade_sede_bate_com_fontes(texto: str, fontes_texto: str) -> bool:
    """True se o texto não alegar sede nenhuma, ou se a cidade alegada
    aparecer nas fontes coletadas PERTO de uma palavra de contexto de sede
    (não só em qualquer lugar — pode ser só uma cidade de rota)."""
    encontrado = PADRAO_SEDE.search(texto)
    if not encontrado:
        return True
    cidade_alegada = unidecode(encontrado.group(1).strip()).lower()
    if not cidade_alegada:
        return True

    fontes_normalizadas = unidecode(fontes_texto).lower()
    for ocorrencia in re.finditer(re.escape(cidade_alegada), fontes_normalizadas):
        inicio = max(0, ocorrencia.start() - JANELA_CONTEXTO_SEDE)
        fim = min(len(fontes_normalizadas), ocorrencia.end() + JANELA_CONTEXTO_SEDE)
        janela = fontes_normalizadas[inicio:fim]
        if any(palavra in janela for palavra in PALAVRAS_CONTEXTO_SEDE):
            return True
    return False


class DescricaoState(TypedDict, total=False):
    # entrada
    tema: str
    tom: str
    media_palavras: int
    palavras_chave: list

    # depois de classificar_tema
    categoria: str
    entidade: str
    cidade: str
    estado: str

    # depois de classificar_abrangencia_feriado (só categoria "feriado")
    abrangencia_feriado: str  # "nacional" | "estadual" | "municipal"

    # depois da coleta
    fontes: dict
    classificacao_tipo: dict  # só populado pra categoria "empresa"

    # geração / humanização
    texto_gerado: str
    texto_humanizado: str
    # True quando a coleta não achou fonte real nenhuma e o texto foi
    # gerado do conhecimento geral do modelo, sem grounding — sinaliza pra
    # quem for usar o resultado que esse item não foi verificado contra
    # dado nenhum, ao contrário do resto (que sempre é checado)
    sem_fontes: bool

    # revisor determinístico
    revisao: dict  # {"aprovado": bool, "motivos": [str, ...]}
    # revisor de IA (só roda se o determinístico já tiver aprovado) — só
    # julga tom, não recebe as instruções de geração
    revisao_ia: dict  # {"tom_ok": bool, "motivos": [str, ...]}
    tentativas: int
    # motivos da última reprovação (de qualquer um dos dois revisores) —
    # injetado como instrução extra na próxima chamada de "gerar", pra não
    # reamostrar às cegas repetindo o mesmo erro
    motivos_reprovacao: list

    # saída
    erro: str


# ---------------------------------------------------------------------------
# Nós
# ---------------------------------------------------------------------------

def no_classificar_tema(state: DescricaoState) -> dict:
    classificacao = classificar_tema(state["tema"])
    return {
        "categoria": classificacao["categoria"],
        "entidade": classificacao.get("entidade"),
        "cidade": classificacao.get("cidade"),
        "estado": classificacao.get("estado"),
    }


def _rotear_por_categoria(state: DescricaoState) -> str:
    return {
        "empresa": "coletar_empresa",
        "ponto_turistico": "coletar_ponto_turistico",
        "cidade": "coletar_cidade",
        "terminal_rodoviaria": "coletar_terminal_rodoviaria",
        "lugar_generico": "coletar_lugar_generico",
        "evento": "coletar_evento",
        "feriado": "classificar_abrangencia_feriado",
    }.get(state["categoria"], "categoria_nao_implementada")


def no_classificar_abrangencia_feriado(state: DescricaoState) -> dict:
    """Nó só pra categoria "feriado": identifica nacional/estadual/
    municipal usando o conhecimento do modelo sobre feriados brasileiros
    reais — classificar_tema só extrai cidade/estado se estiverem escritos
    no tema original, isso aqui complementa com conhecimento próprio (ex:
    tema só "Nossa Senhora dos Navegantes", sem cidade nenhuma no texto,
    ainda assim o modelo pode saber que é de Porto Alegre).

    Nunca trava a descrição inteira se a chamada falhar (erro de rede, de
    parsing) — cai pro default mais seguro ("nacional", sem cidade/estado
    novos) em vez de propagar a exceção."""
    try:
        resultado = classificar_abrangencia_feriado(
            entidade=state["entidade"],
            cidade=state.get("cidade"),
            estado=state.get("estado"),
        )
    except Exception:
        return {"abrangencia_feriado": "nacional"}

    atualizacao = {"abrangencia_feriado": resultado["abrangencia"]}
    # Só preenche cidade/estado se classificar_tema ainda não tiver
    # achado — não sobrescreve o que já veio certo do próprio tema.
    if not state.get("cidade") and resultado.get("cidade"):
        atualizacao["cidade"] = resultado["cidade"]
    if not state.get("estado") and resultado.get("estado"):
        atualizacao["estado"] = resultado["estado"]
    return atualizacao


def no_coletar_empresa(state: DescricaoState) -> dict:
    # coletar_empresa já calcula a classificação de tipo (passagem/viagem)
    # junto da coleta — não existe um nó separado pra isso porque seria só
    # reler um campo que já veio pronto, sem nenhum comportamento novo.
    resultado = coletar_empresa(state["entidade"])
    return {
        "fontes": resultado["fontes"],
        "classificacao_tipo": resultado.get("classificacao_tipo"),
    }


def no_coletar_ponto_turistico(state: DescricaoState) -> dict:
    # Não levanta mais erro aqui mesmo se "erro" vier preenchido (nenhuma
    # fonte trouxe conteúdo) — deixa seguir pra geração, que sabe lidar com
    # fontes vazias (ver "sem_fontes" em no_gerar), em vez de travar a
    # descrição inteira por causa de uma coleta que não achou nada.
    resultado = coletar_ponto_turistico(state["entidade"])
    return {"fontes": resultado["fontes"]}


def no_coletar_cidade(state: DescricaoState) -> dict:
    cidade = state.get("cidade") or state["entidade"]
    fontes = coletando_conteudo(cidade, state.get("estado"))
    return {"fontes": fontes, "entidade": cidade}


def no_coletar_terminal_rodoviaria(state: DescricaoState) -> dict:
    resultado = coletar_rodoviaria(state["entidade"])
    return {"fontes": resultado["fontes"]}


def no_coletar_lugar_generico(state: DescricaoState) -> dict:
    # Coletor só de Wikipédia (ver base_lugares_genericos.py) — se a página
    # não existir/for desambiguação, "fontes" volta com conteudo=None e erro
    # preenchido, o que aciona o fallback "sem_fontes" em no_gerar (texto
    # sai do conhecimento geral do modelo, sinalizado com aviso) em vez de
    # travar a descrição inteira.
    resultado = coletar_lugar_generico(state["entidade"])
    return {"fontes": resultado["fontes"]}


def no_coletar_evento(state: DescricaoState) -> dict:
    # Mesma receita de no_coletar_lugar_generico: coletor só de Wikipédia
    # (ver base_eventos.py) — página ausente/desambiguação vira "sem_fontes"
    # em no_gerar, em vez de travar a descrição inteira. Passa "cidade"
    # também: o classificador às vezes separa o nome genérico do evento da
    # cidade (ex: "Oktoberfest" + "Blumenau"), e sem a cidade a busca cairia
    # na página do evento internacional homônimo mais famoso.
    resultado = coletar_evento(state["entidade"], cidade=state.get("cidade"))
    return {"fontes": resultado["fontes"]}


def no_coletar_feriado(state: DescricaoState) -> dict:
    # Mesma receita de no_coletar_lugar_generico: coletor só de Wikipédia
    # (ver base_feriados.py) — página ausente/desambiguação vira
    # "sem_fontes" em no_gerar, em vez de travar a descrição inteira.
    # Passa "cidade" também (igual no_coletar_evento) — essencial pra
    # feriado MUNICIPAL (ex: "Nossa Senhora dos Navegantes" é padroeira de
    # Porto Alegre; sem a cidade, a busca cai numa página genérica sobre a
    # devoção, sem data nem lugar de verdade).
    resultado = coletar_feriado(state["entidade"], cidade=state.get("cidade"))
    return {"fontes": resultado["fontes"]}


def no_categoria_nao_implementada(state: DescricaoState) -> dict:
    raise NotImplementedError(f"Coleta para '{state['categoria']}' ainda não implementada")


def no_gerar(state: DescricaoState) -> dict:
    instrucao_extra = None
    motivos_reprovacao = state.get("motivos_reprovacao")
    if motivos_reprovacao:
        motivos_str = "; ".join(motivos_reprovacao)
        instrucao_extra = (
            f"ATENÇÃO: a tentativa anterior de gerar este texto foi reprovada "
            f"pelos seguintes motivos: {motivos_str}. Corrija isso especificamente "
            f"nesta nova tentativa, sem repetir o mesmo erro."
        )

    data_calculada = None
    if state["categoria"] == "feriado":
        # Calculado em código (feriados_datas.py), não pelo modelo — ver o
        # motivo no docstring de gerar_texto_bruto (data_calculada).
        data = calcular_data_feriado(state["entidade"])
        if data is None:
            # Não está na tabela verificada (feriado regional/estadual/
            # municipal fora dos grandes nacionais) — busca a data real no
            # Google (SerpApi) em vez de perguntar pro modelo e confiar na
            # "memória" dele. Testado em massa (~300 feriados de
            # aniversário de cidade): perguntar direto pro modelo acertava
            # só ~10-20% das vezes, mesmo com "confiança alta" reportada;
            # buscar de verdade e extrair do texto encontrado (ver
            # buscar_data_feriado.py) acertou ~90%+ nos casos retestados.
            # O ANO/dia-da-semana continuam sempre calculados aqui, em
            # código, nunca pelo modelo.
            try:
                info = obter_mes_dia_via_busca(
                    state["entidade"],
                    cidade=state.get("cidade"),
                    estado=state.get("estado"),
                )
                if info.get("tem_data_fixa") and info.get("mes") and info.get("dia"):
                    data = calcular_proxima_ocorrencia(info["mes"], info["dia"])
            except Exception:
                data = None
        if data:
            data_calculada = f"{formatar_data_extenso(data)} ({formatar_dia_semana(data)})"

    texto = gerar_texto_bruto(
        categoria=state["categoria"],
        entidade=state["entidade"],
        fontes=state["fontes"],
        tom=state.get("tom") or "informativo",
        media_palavras=state.get("media_palavras"),
        palavras_chave=state.get("palavras_chave"),
        classificacao_tipo=state.get("classificacao_tipo"),
        instrucao_extra=instrucao_extra,
        data_calculada=data_calculada,
        cidade=state.get("cidade") if state["categoria"] == "feriado" else None,
        estado=state.get("estado") if state["categoria"] == "feriado" else None,
        abrangencia_feriado=state.get("abrangencia_feriado") if state["categoria"] == "feriado" else None,
    )
    # gerar_texto_bruto não devolve isso (mantém o retorno simples, uma
    # string só) — recalcula aqui, de graça, só pra sinalizar no state.
    sem_fontes = not montar_fontes_texto(state.get("fontes") or {})
    return {"texto_gerado": texto, "sem_fontes": sem_fontes}


def no_humanizar(state: DescricaoState) -> dict:
    instrucao_tipo_empresa = (state.get("classificacao_tipo") or {}).get("instrucao", "")
    texto = humanizar_texto(state["texto_gerado"], instrucao_tipo_empresa)
    return {"texto_humanizado": texto}


def _checar_regras(state: DescricaoState) -> list:
    """Checagens determinísticas (sem LLM) sobre o texto já humanizado.
    Universais: rodam pra qualquer categoria/tom. Condicionais: só rodam
    quando o campo relevante existe no state — é assim que o mesmo nó
    revisor cobre empresa e as outras categorias sem duplicar lógica."""
    texto = state["texto_humanizado"]
    texto_lower = texto.lower()
    motivos = []

    for palavra in PALAVRAS_BANIDAS:
        if palavra in texto_lower:
            motivos.append(f"contém palavra banida: '{palavra}'")

    media_palavras = state.get("media_palavras")
    if media_palavras:
        total_palavras = len(texto.split())
        limite = media_palavras * 1.5
        if total_palavras > limite:
            motivos.append(f"{total_palavras} palavras, acima do limite de {limite:.0f}")

    paragrafos = [p for p in texto.split("\n\n") if p.strip()]

    if state.get("categoria") == "empresa":
        fontes_texto = montar_fontes_texto(state.get("fontes") or {})
        if fontes_texto and not _cidade_sede_bate_com_fontes(texto, fontes_texto):
            motivos.append(
                'a cidade citada como sede não aparece nas fontes coletadas — '
                'não invente a sede, só cite se estiver explícita nas fontes '
                '(cuidado pra não confundir uma cidade de rota com a sede)'
            )

        # Tom "promocional" é usado pra empresa que NÃO é parceira da Buser
        # — o texto é só conteúdo de SEO sobre a empresa em si, citar a
        # Buser aqui seria factualmente errado (backstop determinístico pra
        # regra do prompt, mesmo padrão das outras checagens desta função).
        if state.get("tom") == "promocional" and "buser" in texto_lower:
            motivos.append(
                'tom "promocional" não pode citar a Buser — essas empresas '
                'não são parceiras, o texto é só sobre a empresa (SEO)'
            )

    classificacao_tipo = state.get("classificacao_tipo")
    if classificacao_tipo and classificacao_tipo["palavra"] == "passagem":
        # Checagem 1 (ampla): "passagem" tem que aparecer em algum lugar do
        # texto. O inverso não dá pra checar assim — "viagem" aparece quase
        # sempre em qualquer texto, mesmo correto, porque "Viagem segura" é
        # um dos 7 diferenciais da Buser permitidos no prompt.
        # "passagens" (plural) não contém "passagem" como substring — o
        # plural em português troca o "m" final por "ns" (passagem ->
        # passagens), não é só adicionar "s". Checar os dois evita reprovar
        # texto que já está certo, só porque usou o plural.
        #
        # NÃO roda no tom "promocional": esse tom não tem mais parágrafo
        # nenhum de compra (proibido citar a Buser, ver checagem acima) —
        # a distinção passagem/viagem só existe nesse contexto comercial,
        # exigi-la aqui reprovava um texto correto (testado ao vivo: a
        # Eucatur, linha regular, não tinha motivo pra dizer "passagem" ao
        # falar só de história/rotas/frota, sem nenhum CTA de compra).
        if state.get("tom") != "promocional" and "passagem" not in texto_lower and "passagens" not in texto_lower:
            motivos.append(
                'empresa linha regular/híbrida deveria mencionar "passagem" '
                'pelo menos uma vez, só apareceu "viagem"'
            )
        # Checagem 2 (pontual): no tom vendas, o SUBTÍTULO (parágrafo 1) é
        # a frase de compra ("Reserve sua passagem/viagem...") e é onde a
        # regra mais importa — a checagem 1 sozinha deixa passar um texto
        # que erra exatamente aí (usa "viagem" no subtítulo) desde que
        # "passagem" apareça em qualquer outro parágrafo, como aconteceu
        # num teste real desta conversa.
        if state.get("categoria") == "empresa" and state.get("tom") == "vendas" and paragrafos:
            subtitulo = paragrafos[0].lower()
            if "viagem" in subtitulo and "passagem" not in subtitulo and "passagens" not in subtitulo:
                motivos.append(
                    'o subtítulo usa "viagem" em vez de "passagem" — empresa '
                    'linha regular/híbrida deveria usar "passagem" na frase de compra'
                )
    elif classificacao_tipo and classificacao_tipo["tipo"] == "fretamento":
        # Sentido inverso, só pra fretamento PURO (confirmado) — não
        # "ambíguo": empresa ambígua pode legitimamente usar "passagem" se
        # isso vier como palavra-chave pedida (ver gerar_texto_bruto), então
        # reprovar "passagem apareceu" pra ela seria bloquear um caso válido.
        if "passagem" in texto_lower or "passagens" in texto_lower:
            motivos.append(
                'empresa de fretamento puro deveria usar "viagem", mas apareceu "passagem"'
            )
        # Passagem se compra, viagem (fretamento) se reserva — "compra"/
        # "comprar"/"compre" não deveriam aparecer nesse caso, mesmo
        # combinados com "viagem" (ex: "compra de viagens").
        for termo in ("compra", "comprar", "compre"):
            if termo in texto_lower:
                motivos.append(
                    f'empresa de fretamento puro não deveria usar "{termo}" — '
                    f'viagem se reserva/adquire, não se compra'
                )
                break

    # Contagem de parágrafos é específica de cada template de empresa —
    # outras categorias podem ter estruturas de parágrafo completamente
    # diferentes, então essa checagem não pode valer em geral, só pra
    # empresa, e com o número certo pra cada tom.
    if state.get("categoria") == "empresa":
        # "promocional" virou um texto curto (mesmo formato de "vendas": 3
        # a 4 parágrafos enxutos) — é um teaser que aparece ACIMA do
        # informativo na mesma página, não precisa (nem deve) repetir o
        # nível de detalhe do informativo logo abaixo.
        if state.get("tom") in ("vendas", "promocional") and not (3 <= len(paragrafos) <= 4):
            motivos.append(f"{len(paragrafos)} parágrafos, esperado 3 a 4")
        elif state.get("tom") == "informativo" and len(paragrafos) != 4:
            motivos.append(f"{len(paragrafos)} parágrafos, esperado sempre 4")

    # "feriado" só tem estrutura fixa de parágrafo no tom "informativo"
    # (origem+regra / data exata+oportunidade de viagem+Buser, tudo num
    # parágrafo só) — vendas/promocional são mais livres, igual evento.
    if state.get("categoria") == "feriado" and state.get("tom") == "informativo" and len(paragrafos) != 2:
        motivos.append(f"{len(paragrafos)} parágrafos, esperado sempre 2")

    return motivos


def no_revisor(state: DescricaoState) -> dict:
    motivos = _checar_regras(state)
    # Limpa uma avaliação de IA de uma tentativa anterior — sem isso, se
    # esta rodada for reprovada aqui (antes de chegar no revisor_ia de
    # novo), marcar_erro poderia misturar motivos de uma tentativa velha.
    return {"revisao": {"aprovado": not motivos, "motivos": motivos}, "revisao_ia": None}


def no_revisor_ia(state: DescricaoState) -> dict:
    """Só roda depois do revisor determinístico aprovar — barato descarta
    primeiro, a IA só julga o que já passou nas regras de string/contagem.
    Recebe só o texto e o nome do tom, não o template/instruções — isso é
    de propósito: mantém o julgamento restrito a "isso soa como o tom
    pedido?", sem abrir espaço pra reprovar por regra estrutural/de
    conteúdo que já é responsabilidade do revisor determinístico.

    EXCEÇÃO — empresa/promocional: pula o julgamento de IA e aprova
    direto. Testado ao vivo depois da mudança pra formato curto sem Buser
    (empresa não-parceira): mesmo ajustando o guia de tom, a IA reprovava
    ~2 de cada 3 textos como "informativo demais" — sem nenhum apelo de
    compra pra ancorar o julgamento, a distinção promocional/informativo
    virou subjetiva demais pra esse crivo. As checagens determinísticas
    (sem Buser, 3 a 4 parágrafos curtos, sem palavra banida) já garantem
    objetivamente o que esse formato exige.

    EXCEÇÃO — feriado/informativo: mesmo problema, mesma solução. O
    informativo de feriado inclui de propósito um parágrafo sobre a Buser
    (ver prompts_descricao.json) — testado ao vivo, a IA reprovava 3 de 3
    textos corretos (3 parágrafos, sem inventar data) só porque o guia de
    tom entende "informativo" como "sem apelo comercial", definição que não
    vale mais pra essa categoria específica. A contagem de parágrafos e a
    ausência de palavra banida já bastam aqui."""
    categoria = state.get("categoria")
    tom = (state.get("tom") or "informativo").strip().lower()

    if categoria == "empresa" and tom == "promocional":
        return {"revisao_ia": {"tom_ok": True, "motivos": []}}
    if categoria == "feriado" and tom == "informativo":
        return {"revisao_ia": {"tom_ok": True, "motivos": []}}

    prompt = PROMPT_REVISOR_IA.format(tom=tom, texto=state["texto_humanizado"])
    resposta = modelo.invoke(prompt)
    texto_resposta = resposta.content.strip().replace("```json", "").replace("```", "").strip()

    try:
        avaliacao = json.loads(texto_resposta)
    except json.JSONDecodeError:
        # Se a IA não devolver JSON válido, não trava o pipeline num retry
        # infinito por causa de um erro de formatação dela mesma — trata
        # como aprovado (o determinístico já rodou e aprovou antes disso).
        avaliacao = {
            "tom_ok": True,
            "motivos": [f"revisor_ia devolveu resposta não-JSON: {texto_resposta[:200]}"],
        }

    return {"revisao_ia": avaliacao}


def _decidir_retry_ou_esgotado(state: DescricaoState) -> str:
    if state.get("tentativas", 0) + 1 >= MAX_TENTATIVAS:
        return "esgotado"
    return "tentar_de_novo"


def _apos_revisor(state: DescricaoState) -> str:
    if state["revisao"]["aprovado"]:
        return "aprovado"
    return _decidir_retry_ou_esgotado(state)


def _apos_revisor_ia(state: DescricaoState) -> str:
    avaliacao = state["revisao_ia"]
    if avaliacao["tom_ok"]:
        return "aprovado"
    return _decidir_retry_ou_esgotado(state)


def _motivos_da_reprovacao(state: DescricaoState) -> list:
    """Junta os motivos de quem reprovou desta vez — revisor determinístico
    ou revisor_ia, o outro fica vazio/aprovado nesse ponto, então dá pra
    somar os dois sem checar qual foi."""
    motivos = list((state.get("revisao") or {}).get("motivos") or [])
    revisao_ia = state.get("revisao_ia")
    if revisao_ia and not revisao_ia.get("tom_ok"):
        motivos.extend(revisao_ia.get("motivos") or [])
    return motivos


def no_incrementar_tentativa(state: DescricaoState) -> dict:
    return {
        "tentativas": state.get("tentativas", 0) + 1,
        "motivos_reprovacao": _motivos_da_reprovacao(state),
    }


def no_marcar_erro(state: DescricaoState) -> dict:
    motivos = _motivos_da_reprovacao(state)
    motivos_str = "; ".join(motivos) if motivos else "motivo não registrado"
    return {
        "erro": (
            f"Revisor reprovou {MAX_TENTATIVAS}x seguidas e não foi possível "
            f"corrigir: {motivos_str} (texto abaixo é a última versão gerada, "
            f"não passou por todas as checagens)"
        )
    }


# ---------------------------------------------------------------------------
# Montagem do grafo
# ---------------------------------------------------------------------------

def construir_grafo():
    grafo = StateGraph(DescricaoState)

    grafo.add_node("classificar_tema", no_classificar_tema)
    grafo.add_node("coletar_empresa", no_coletar_empresa)
    grafo.add_node("coletar_ponto_turistico", no_coletar_ponto_turistico)
    grafo.add_node("coletar_cidade", no_coletar_cidade)
    grafo.add_node("coletar_terminal_rodoviaria", no_coletar_terminal_rodoviaria)
    grafo.add_node("coletar_lugar_generico", no_coletar_lugar_generico)
    grafo.add_node("coletar_evento", no_coletar_evento)
    grafo.add_node("classificar_abrangencia_feriado", no_classificar_abrangencia_feriado)
    grafo.add_node("coletar_feriado", no_coletar_feriado)
    grafo.add_node("categoria_nao_implementada", no_categoria_nao_implementada)
    grafo.add_node("gerar", no_gerar)
    grafo.add_node("humanizar", no_humanizar)
    grafo.add_node("revisor", no_revisor)
    grafo.add_node("revisor_ia", no_revisor_ia)
    grafo.add_node("incrementar_tentativa", no_incrementar_tentativa)
    grafo.add_node("marcar_erro", no_marcar_erro)

    grafo.set_entry_point("classificar_tema")

    grafo.add_conditional_edges("classificar_tema", _rotear_por_categoria, {
        "coletar_empresa": "coletar_empresa",
        "coletar_ponto_turistico": "coletar_ponto_turistico",
        "coletar_cidade": "coletar_cidade",
        "coletar_terminal_rodoviaria": "coletar_terminal_rodoviaria",
        "coletar_lugar_generico": "coletar_lugar_generico",
        "coletar_evento": "coletar_evento",
        "classificar_abrangencia_feriado": "classificar_abrangencia_feriado",
        "categoria_nao_implementada": "categoria_nao_implementada",
    })

    # "feriado" passa primeiro pela classificação de abrangência (nacional/
    # estadual/municipal) antes de ir pro coletor de conteúdo de verdade.
    grafo.add_edge("classificar_abrangencia_feriado", "coletar_feriado")

    # Toda coleta converge pro mesmo "gerar" — é aqui que os branches por
    # categoria terminam.
    grafo.add_edge("coletar_empresa", "gerar")
    grafo.add_edge("coletar_ponto_turistico", "gerar")
    grafo.add_edge("coletar_cidade", "gerar")
    grafo.add_edge("coletar_terminal_rodoviaria", "gerar")
    grafo.add_edge("coletar_lugar_generico", "gerar")
    grafo.add_edge("coletar_evento", "gerar")
    grafo.add_edge("coletar_feriado", "gerar")
    # Na prática a exceção sobe antes de chegar no END; a aresta só existe
    # pra o grafo ficar bem-formado (todo nó precisa levar a algum lugar).
    grafo.add_edge("categoria_nao_implementada", END)

    grafo.add_edge("gerar", "humanizar")
    grafo.add_edge("humanizar", "revisor")

    grafo.add_conditional_edges("revisor", _apos_revisor, {
        "aprovado": "revisor_ia",
        "tentar_de_novo": "incrementar_tentativa",
        "esgotado": "marcar_erro",
    })
    grafo.add_conditional_edges("revisor_ia", _apos_revisor_ia, {
        "aprovado": END,
        "tentar_de_novo": "incrementar_tentativa",
        "esgotado": "marcar_erro",
    })
    grafo.add_edge("incrementar_tentativa", "gerar")
    grafo.add_edge("marcar_erro", END)

    return grafo.compile()


_GRAFO = construir_grafo()


def gerar_descricao_via_grafo(
    tema: str,
    tom: str = "informativo",
    media_palavras: int = 100,
    palavras_chave: list = None,
) -> dict:
    """
    Ponto de entrada único: recebe o tema (e os parâmetros de tom/tamanho/
    palavras-chave) e roda o grafo inteiro. Devolve o state final — o texto
    fica em resultado["texto_humanizado"] mesmo se o revisor nunca aprovou
    dentro do teto de tentativas (nesse caso resultado["erro"] também vem
    preenchido, como aviso de que essa última versão não passou por todas
    as checagens — mas ela ainda é devolvida, em vez de nada). Se a
    categoria/coleta falhar, a exceção original sobe normalmente, sem
    passar por "erro" no state.
    """
    estado_inicial = {
        "tema": tema,
        "tom": tom,
        "media_palavras": media_palavras,
        "palavras_chave": palavras_chave or [],
        "tentativas": 0,
    }
    return _GRAFO.invoke(estado_inicial)


if __name__ == "__main__":
    resultado = gerar_descricao_via_grafo("Expresso JK", tom="vendas", media_palavras=100)
    print(f"categoria: {resultado.get('categoria')}")
    print(f"tentativas: {resultado.get('tentativas')}")
    print(f"revisao (determinístico): {resultado.get('revisao')}")
    print(f"revisao_ia: {resultado.get('revisao_ia')}")
    print()
    print(resultado.get("erro") or resultado.get("texto_humanizado"))
