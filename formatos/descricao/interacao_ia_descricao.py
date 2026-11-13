import json
import os
import sys
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from interpretador_descricao import interpretador

if sys.stdout.encoding is None or sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

load_dotenv()

if not os.environ.get("OPENAI_API_KEY"):
    raise ValueError(
        "OPENAI_API_KEY não encontrada. Confira se o arquivo .env existe "
        "na raiz do projeto e tem a linha OPENAI_API_KEY=sk-..."
    )

modelo = ChatOpenAI(model="gpt-4o-mini", temperature=0.7)

# ---------------------------------------------------------------------------
# PROMPTS POR CATEGORIA x TOM, carregados de prompts_descricao.json
# (uma categoria sem template preenchido para o tom pedido lança
# NotImplementedError — hoje só "cidade" e "ponto_turistico" estão prontos)
# ---------------------------------------------------------------------------

CAMINHO_PROMPTS = os.path.join(os.path.dirname(__file__), "prompts_descricao.json")

with open(CAMINHO_PROMPTS, encoding="utf-8") as arquivo:
    PROMPTS_POR_CATEGORIA = json.load(arquivo)


def montar_fontes_texto(fontes: dict) -> str:
    """Junta o conteúdo coletado de cada fonte (ignorando as que deram erro
    ou vieram sem conteúdo) em um único bloco de texto para o prompt.
    Aceita tanto o formato {"paragrafos": [...]} (ex: base_cidade) quanto
    {"conteudo": "..."} (ex: base_pontos_turisticos)."""
    blocos = []
    for nome_fonte, dados in fontes.items():
        if dados.get("erro"):
            continue
        if dados.get("paragrafos"):
            texto = " ".join(dados["paragrafos"])
        elif dados.get("conteudo"):
            texto = dados["conteudo"]
        else:
            continue
        blocos.append(f"[{nome_fonte}]\n{texto}")
    return "\n\n".join(blocos)


def gerar_texto_bruto(
    categoria: str,
    entidade: str,
    fontes: dict,
    tom: str = "informativo",
    media_palavras: int = None,
    palavras_chave: list = None,
    classificacao_tipo: dict = None,
    instrucao_extra: str = None,
    data_calculada: str = None,
    cidade: str = None,
    estado: str = None,
    abrangencia_feriado: str = None,
) -> str:
    """
    Monta o prompt certo (categoria x tom) a partir de prompts_descricao.json
    e chama o modelo — só a geração bruta, SEM passar pelo humanizador.
    Separada de gerar_descricao() pra poder ser chamada isoladamente pelo
    grafo (formatos/descricao/grafo_descricao.py), que roda humanizar e
    revisor como nós próprios e pode voltar a chamar só esta função de novo
    se o revisor reprovar.

    instrucao_extra: usado pelo grafo numa nova tentativa depois de uma
    reprovação — carrega o motivo específico da reprovação anterior, pra
    não repetir o mesmo erro às cegas numa reamostragem sem nenhuma pista
    do que falhou da vez passada.

    data_calculada: só usado pela categoria "feriado" — a data exata da
    PRÓXIMA ocorrência do feriado, já calculada em código (ver
    feriados_datas.py), não adivinhada pelo modelo. O modelo não é
    confiável pra aritmética de calendário (testado ao vivo: afirmou que
    Carnaval é "60 dias antes da Páscoa" numa rodada e "47 dias" em outra
    — só o segundo está certo), então essa conta nunca é feita por ele,
    só repetida. Vazio/None pra feriado não reconhecido (ver
    calcular_data_feriado) ou pra qualquer outra categoria — nesse caso o
    template não cita data nenhuma, mesmo comportamento de antes.

    cidade: só usado pela categoria "feriado" — a cidade já extraída na
    classificação (ver interpretador_descricao.py), quando o feriado é
    MUNICIPAL/regional (ex: "Nossa Senhora dos Navegantes" + "Porto
    Alegre"). É sempre repassada tal como veio da classificação, não
    depende do conteúdo coletado estar claro sobre qual cidade é — mesmo
    se a fonte misturar informação de várias cidades diferentes (visto ao
    vivo: artigo genérico sobre uma devoção cita datas de cidades
    diferentes juntas), a cidade em si nunca fica ambígua. None pra
    feriado nacional ou pra qualquer outra categoria.

    estado, abrangencia_feriado: também só "feriado" — vêm de
    classificar_abrangencia_feriado (nó próprio em grafo_descricao.py).
    Usados pra decidir o texto certo quando NÃO há cidade (feriado
    estadual, ou municipal/estadual com local desconhecido) — sem isso, o
    template assumia "nacional" sempre que não tinha cidade, o que é
    errado pra um feriado estadual sem cidade (ex: visto ao vivo:
    "Nossa Senhora da Apresentação" é estadual do RN, mas saía descrito
    como "feriado nacional" no texto gerado).
    """
    dados_categoria = PROMPTS_POR_CATEGORIA.get(categoria)
    if not dados_categoria:
        raise NotImplementedError(
            f"Categoria '{categoria}' não existe em prompts_descricao.json"
        )

    tom_normalizado = tom.strip().lower()
    dados_tom = dados_categoria.get(tom_normalizado)
    if not dados_tom or not dados_tom.get("template"):
        raise NotImplementedError(
            f"Prompt para categoria '{categoria}' com tom '{tom}' ainda não foi "
            "cadastrado em prompts_descricao.json"
        )

    fontes_texto = montar_fontes_texto(fontes)
    sem_fontes = not fontes_texto
    if sem_fontes:
        # Antes, isso travava a geração inteira (ValueError). Agora deixa o
        # modelo escrever com o que ele já sabe sobre {entidade}, em vez de
        # falhar por causa de uma coleta que não achou nada (site fora do
        # ar, geocodificação errada, nome sem página em lugar nenhum) — o
        # texto ainda sai, só que sem grounding nenhum, e isso é sinalizado
        # de volta pro chamador (ver no_gerar em grafo_descricao.py) pra
        # quem for revisar saber que esse item não foi verificado contra
        # fonte real nenhuma.
        fontes_texto = (
            f"(nenhuma fonte real foi coletada sobre {entidade} — as buscas "
            f"não encontraram conteúdo aproveitável)"
        )

    # Só a categoria "empresa" tem {instrucao_tipo_empresa} no template — nas
    # demais, o .format() simplesmente ignora esse kwarg (não é KeyError
    # passar um nome a mais que não aparece na string).
    instrucao_tipo_empresa = (classificacao_tipo or {}).get("instrucao", "")

    # Só o template de "feriado" tem {data_calculada_texto} — nos demais,
    # .format() simplesmente ignora esse kwarg (mesmo caso de
    # instrucao_tipo_empresa, que só "empresa" usa).
    if data_calculada:
        data_calculada_texto = (
            f"DATA EXATA CALCULADA (já conferida, não é palpite — use tal como está, "
            f"não recalcule nem corrija): {data_calculada}"
        )
    else:
        data_calculada_texto = (
            "DATA EXATA CALCULADA: não disponível pra este feriado (não está na tabela "
            "verificada) — NÃO cite o ANO (isso o modelo não tem como calcular direito), "
            "mas se você souber o DIA e o MÊS exatos desse feriado (fato de calendário, "
            "não arredonde nem seja vago com isso), cite-os no parágrafo 2 como um FATO "
            "RECORRENTE, não como a próxima ocorrência específica — ex: \"esse feriado é "
            "celebrado todos os anos em 17 de novembro\" ou \"ocorre sempre no dia 17 de "
            "novembro\", NUNCA no formato \"a próxima celebração será em 17 de novembro\" "
            "(esse formato implica um ano específico que não temos, e soa estranho/"
            "incompleto sem ele). Sem citar nenhum ano específico. NÃO escreva de forma "
            "vaga tipo \"não há um dia específico definido\" ou só \"geralmente em agosto\" "
            "se você sabe o dia exato — só fique vago (explicando só a regra/período) se "
            "você REALMENTE não souber o dia e mês exatos."
        )

    # Só o template de "feriado" tem {cidade_texto} — mesmo caso dos
    # outros kwargs acima. A cidade vem PRONTA da classificação (não
    # depende de o conteúdo coletado deixar claro de qual cidade se trata
    # — testado ao vivo: artigo genérico mistura datas de cidades
    # diferentes, mas a cidade em si, vinda da classificação, nunca é
    # ambígua).
    if cidade:
        cidade_texto = (
            f"CIDADE RELACIONADA: este é um feriado MUNICIPAL/regional, específico "
            f"de {cidade} — cite essa cidade explicitamente no texto (ex: \"é feriado "
            f"municipal em {cidade}\")."
        )
    elif estado:
        cidade_texto = (
            f"CIDADE RELACIONADA: não aplicável — mas este é um feriado ESTADUAL, "
            f"específico do estado de {estado}, NÃO um feriado nacional. Deixe isso "
            f"claro no texto (ex: \"é feriado no estado de {estado}\"), sem mencionar "
            f"uma cidade específica."
        )
    elif abrangencia_feriado in ("municipal", "estadual"):
        cidade_texto = (
            "CIDADE RELACIONADA: não foi possível identificar com certeza a cidade/"
            "estado exatos, mas este feriado NÃO é nacional (é municipal ou estadual "
            "de abrangência limitada) — NÃO descreva como \"feriado nacional\" nem "
            "invente uma cidade/estado; fale de forma genérica que é um feriado "
            "regional, sem precisar o local."
        )
    else:
        cidade_texto = (
            "CIDADE RELACIONADA: não aplicável — este é um feriado nacional, não "
            "mencione nenhuma cidade específica."
        )

    prompt = dados_tom["template"].format(
        entidade=entidade,
        fontes_texto=fontes_texto,
        instrucao_tipo_empresa=instrucao_tipo_empresa,
        data_calculada_texto=data_calculada_texto,
        cidade_texto=cidade_texto,
    )

    kwargs_modelo = {}
    if media_palavras:
        # "Aproximadamente" no fim do prompt era ignorado pelo modelo (ele
        # prioriza cobrir todos os aspectos pedidos acima em vez do tamanho).
        # Agora é um limite rígido, reforçado, e complementado por um teto
        # de max_tokens de verdade — sem isso o modelo não tinha nenhum freio
        # técnico e podia gerar um texto de qualquer tamanho.
        prompt += (
            f"\n\nRESTRIÇÃO DE TAMANHO (obrigatória): o texto final deve ter "
            f"NO MÁXIMO {media_palavras} palavras. Esse é um limite rígido, não "
            f"uma sugestão — prefira cortar detalhes secundários a ultrapassá-lo."
        )
        # ~1.8 tokens por palavra em português (acentos/palavras longas
        # tokenizam em mais partes que em inglês) + margem pro texto fechar
        # a última frase sem ser cortado no meio.
        kwargs_modelo["max_tokens"] = int(media_palavras * 1.8) + 40

    if palavras_chave:
        palavras_chave_efetivas = palavras_chave
        if classificacao_tipo and classificacao_tipo.get("tipo") == "fretamento":
            # Só fretamento PURO (confirmado, não "ambíguo") não pode ter
            # "passagem" de jeito nenhum — pra linha regular, híbrida ou
            # ambígua, "passagem" como palavra-chave é permitido normalmente.
            # Sem esse filtro, pedir "passagem" como palavra-chave pra uma
            # empresa de fretamento puro conflita direto com a instrução de
            # tipo de empresa ("use viagem, não passagem") no mesmo prompt —
            # e o modelo tende a priorizar a palavra-chave pedida. Troca
            # "passagem"/"passagens" por "viagem" na lista antes de montar a
            # instrução, só nesse caso específico.
            palavras_chave_efetivas = [
                "viagem" if p.strip().lower() in ("passagem", "passagens") else p
                for p in palavras_chave
            ]
        prompt += (
            "\n\nInclua de forma natural, sem forçar, as seguintes palavras-chave: "
            + ", ".join(palavras_chave_efetivas)
            + "."
        )

    if sem_fontes:
        # As instruções do template inteiro pressupõem que existem fontes
        # coletadas pra se basear ("não invente dados", "priorize
        # informações verificáveis", etc.) — sem isso, precisa de uma
        # instrução que suspenda essa exigência explicitamente, senão o
        # modelo fica preso entre "escreva o texto" e "não invente nada",
        # o que é impossível de cumprir junto sem nenhuma fonte.
        prompt += (
            f"\n\nATENÇÃO: não foi possível coletar nenhuma fonte real sobre "
            f"{entidade}. As instruções acima que pedem pra basear tudo nas "
            f"fontes coletadas NÃO se aplicam aqui, porque não há fontes "
            f"nenhuma. Em vez disso, escreva com base no que você já sabe "
            f"sobre esse assunto — evite datas, números e detalhes muito "
            f"específicos que você não tenha certeza absoluta de estarem "
            f"corretos, e não mencione em nenhum momento que faltam fontes "
            f"ou que a informação é incerta."
        )

    if instrucao_extra:
        # Fica por último de propósito: é a última coisa que o modelo lê
        # antes de escrever, então tem mais peso que uma correção enterrada
        # no meio do prompt.
        prompt += f"\n\n{instrucao_extra}"

    resposta = modelo.invoke(prompt, **kwargs_modelo)
    return resposta.content.strip()


def gerar_descricao(
    categoria: str,
    entidade: str,
    fontes: dict,
    tom: str = "informativo",
    media_palavras: int = None,
    palavras_chave: list = None,
    classificacao_tipo: dict = None,
) -> str:
    """
    Ponto de entrada de geração completo (gera + humaniza), mantido pra quem
    ainda chama direto (CLI, testes manuais). O grafo não usa esta função —
    ele chama gerar_texto_bruto() e humanizar_texto() como nós separados,
    com o revisor entre eles decidindo se repete a geração.
    """
    texto_gerado = gerar_texto_bruto(
        categoria=categoria,
        entidade=entidade,
        fontes=fontes,
        tom=tom,
        media_palavras=media_palavras,
        palavras_chave=palavras_chave,
        classificacao_tipo=classificacao_tipo,
    )

    # Repassa a mesma instrução de tipo de empresa pro humanizador: sem
    # isso, ele tinha sua própria regra de auto-classificação (menos
    # informada) e podia desfazer a escolha de "passagem"/"viagem" que a
    # geração acima já acertou.
    instrucao_tipo_empresa = (classificacao_tipo or {}).get("instrucao", "")
    return humanizar_texto(texto_gerado, instrucao_tipo_empresa)


def humanizar_texto(texto_gerado: str, instrucao_tipo_empresa: str = "") -> str:
    """
    Etapa final de revisão: reescreve o texto gerado pra soar mais natural
    e menos "de IA", preservando fatos e diferenciais da Buser já citados.
    Roda pra qualquer categoria/tom, sempre — o prompt vem do bloco
    "humanizador" (fora das categorias) em prompts_descricao.json.
    """
    dados_humanizador = PROMPTS_POR_CATEGORIA.get("humanizador")
    if not dados_humanizador or not dados_humanizador.get("template"):
        return texto_gerado

    prompt = dados_humanizador["template"].format(
        texto_gerado=texto_gerado,
        instrucao_tipo_empresa=instrucao_tipo_empresa,
    )

    # Mesmo problema que a geração original tinha antes de ganhar max_tokens:
    # "mantenha o tamanho aproximado" no prompt é só uma sugestão, o modelo
    # pode ignorá-la e devolver um texto bem maior que o original — mesmo
    # que a geração já tivesse respeitado media_palavras. O teto aqui usa o
    # tamanho do PRÓPRIO texto de entrada (não media_palavras), porque o
    # contrato do humanizador é preservar o tamanho, não mirar um alvo novo.
    palavras_originais = len(texto_gerado.split())
    max_tokens = int(palavras_originais * 1.8) + 40

    try:
        resposta = modelo.invoke(prompt, max_tokens=max_tokens)
        return resposta.content.strip()
    except Exception:
        # Se a humanização falhar por qualquer motivo (rate limit, etc.),
        # não trava a geração inteira — devolve o texto original, que já
        # é válido, em vez de propagar o erro.
        return texto_gerado


TOM_PADRAO = "informativo"
MEDIA_PALAVRAS_PADRAO = 100
PALAVRAS_CHAVE_PADRAO = ["viagem"]


def gerar_descricao_por_tema(
    tema: str,
    tom: str = TOM_PADRAO,
    media_palavras: int = MEDIA_PALAVRAS_PADRAO,
    palavras_chave: list = None,
) -> str:
    """
    Único ponto de entrada necessário: recebe só o tema (ex: "Salvador",
    "Hopi Hari"). O interpretador classifica a categoria, coleta as fontes
    certas e devolve entidade/fontes já prontos para o prompt — aqui só
    aplicamos o tom e os valores padrão de media_palavras/palavras_chave.
    """
    if palavras_chave is None:
        palavras_chave = PALAVRAS_CHAVE_PADRAO

    resultado = interpretador(tema)
    return gerar_descricao(
        categoria=resultado["categoria"],
        entidade=resultado["entidade"],
        fontes=resultado["fontes"],
        tom=tom,
        media_palavras=media_palavras,
        palavras_chave=palavras_chave,
        classificacao_tipo=resultado.get("classificacao_tipo"),
    )


if __name__ == "__main__":
    texto = gerar_descricao_por_tema("Expresso JK", tom="vendas", media_palavras=100)
    print(texto)
