"""
Envia as descrições de feriado geradas pra API de páginas de feriado da
Buser (produção): só PATCH — mesmo padrão de cidade/ponto turístico,
nenhuma dessas rotas tem POST (a página do feriado já existe, só
atualiza; "code" é só path param, não dá pra mudar via essa rota).

Por pedido explícito, manda só "about_title" e "about_text" — a rota
aceita mais campos (highlighted_destinations_title, faq_title,
faq_items), mas não fazem parte desse envio.

O "code" (slug) é derivado do nome do feriado (campo "tema" do JSON
exportado pela interface) — ex: "Corpus Christi" -> "corpus-christi". MAS
isso é só um palpite: visto ao vivo que os codes de página de feriado em
produção são escolhidos à mão, sem seguir um padrão fixo (ex:
"feriadooutubro", "9dejulho", "consciencia") — então sempre que houver um
--codigos (JSON tema -> code real, conferido contra o admin), ele tem
prioridade sobre o slug adivinhado.

Só envia itens que o classificador identificou como "feriado"
(categoria_identificada) — outras categorias (ponto_turistico, cidade,
evento) não têm a estrutura de 3 parágrafos de feriado nem fazem sentido
nessa rota; ficam listadas como "pulado" no resumo final, pra conferência
manual (ex: nomes de santo/Nossa Senhora que o classificador confundiu
com cidade/ponto turístico).

O título é sorteado entre 3 variações (ver TITULOS), distribuído de
forma equilibrada entre os itens — cada variação aparece ~1/3 das vezes,
em vez de um random.choice() puro item a item (que com poucos itens
podia deixar uma variação sumir ou dominar só por acaso).

Uso:
    ./venv/bin/python enviando-feriados.py --dry-run caminho.json
    ./venv/bin/python enviando-feriados.py --dry-run --limite 3 caminho.json
    ./venv/bin/python enviando-feriados.py caminho.json             # envio real
"""

import argparse
import json
import os
import random
import re
import sys
import time
import unicodedata

import requests
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://www.buser.com.br"
ENDPOINT = f"{BASE_URL}/api/pages/integration/feriado-pages"

API_KEY = os.getenv("BUSER_API_KEY")

TITULOS = [
    "{feriado}: viaje com conforto, preço baixo e segurança.",
    "{feriado}: quando é e como aproveitar o feriado",
    "Feriado de {feriado}: viaje de Buser",
]


def slugify(nome: str) -> str:
    """Sem acento, minúsculo, qualquer sequência de não-alfanumérico vira
    um único '-' — mesma receita usada em enviando--buser.py, sem a parte
    de remover "empresa"/"onibus" (não se aplica aqui)."""
    texto = unicodedata.normalize("NFKD", nome)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.lower().strip()
    texto = re.sub(r"[^a-z0-9]+", "-", texto).strip("-")
    return texto


def limpar_tema(tema: str) -> str:
    """O JSON exportado pela interface traz uma barra invertida sobrando
    no final de todo "tema" (artefato da exportação, ex: "Tiradentes\\\\")
    — remove isso e espaços antes de usar pra título/slug."""
    return (tema or "").rstrip("\\").strip()


def carregar_codigos_manuais(caminho: str) -> dict:
    """Lê um JSON {"tema": "code real conferido no admin", ...} — usado
    quando o slug adivinhado (slugify) não bate com o code de verdade da
    página (ver motivo no docstring do módulo)."""
    if not caminho:
        return {}
    with open(caminho, encoding="utf-8") as arquivo:
        return json.load(arquivo)


def carregar_feriados(caminho: str, codigos_manuais: dict = None) -> tuple:
    """Lê o JSON exportado da interface. Devolve (feriados, pulados):
    feriados é a lista pronta pra enviar (só categoria_identificada ==
    "feriado", com conteúdo gerado), pulados é só pra conferência manual
    (outras categorias, ou item sem conteúdo). O "code" de cada feriado
    vem de codigos_manuais quando o tema está lá (code real, conferido),
    senão cai pro slug adivinhado (slugify)."""
    codigos_manuais = codigos_manuais or {}
    with open(caminho, encoding="utf-8") as arquivo:
        itens = json.load(arquivo)

    feriados = []
    pulados = []
    for item in itens:
        tema = limpar_tema(item.get("tema"))
        categoria = item.get("categoria_identificada")
        texto = (item.get("conteudo_gerado") or "").strip()
        if categoria != "feriado" or not texto:
            pulados.append((tema, categoria or "sem categoria"))
            continue
        code = codigos_manuais.get(tema) or slugify(tema)
        feriados.append({"nome": tema, "code": code, "about_text": texto})
    return feriados, pulados


def sortear_titulos(quantidade: int) -> list:
    """Um título por item, distribuído de forma equilibrada entre as 3
    variações de TITULOS (cada uma ~quantidade/3 vezes) e embaralhado."""
    pool = [TITULOS[i % len(TITULOS)] for i in range(quantidade)]
    random.shuffle(pool)
    return pool


def _headers():
    return {"X-API-KEY": API_KEY, "Content-Type": "application/json"}


def enviar(feriado: dict, titulo_modelo: str, dry_run: bool):
    """Devolve o status code HTTP da tentativa, ou None se for dry-run
    (nada foi chamado de verdade)."""
    code = feriado["code"]
    payload = {
        "about_title": titulo_modelo.format(feriado=feriado["nome"]),
        "about_text": feriado["about_text"],
    }

    if dry_run:
        print(f"[DRY-RUN] {feriado['nome']!r} -> code={code!r}")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return None

    resposta = requests.patch(f"{ENDPOINT}/{code}", headers=_headers(), json=payload, timeout=30)

    print(f"{feriado['nome']} ({code}): {resposta.status_code}")
    if resposta.status_code >= 400:
        print(f"  -> {resposta.text[:300]}")
    return resposta.status_code


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("json", help="caminho do .json exportado pela interface")
    parser.add_argument("--dry-run", action="store_true", help="só mostra o que seria enviado, não chama a API")
    parser.add_argument("--limite", type=int, default=None, help="processa só os N primeiros feriados (pra teste)")
    parser.add_argument("--codigos", metavar="CAMINHO", help="JSON {tema: code real} — tem prioridade sobre o slug adivinhado")
    parser.add_argument("--delay", type=float, default=0.5, help="segundos de espera entre cada envio (default 0.5; suba se tomar 429/bloqueio)")
    parser.add_argument("--so-temas", metavar="CAMINHO", help="limita o envio aos temas listados nas chaves desse mesmo JSON de --codigos (pra não reenviar o que já foi feito)")
    args = parser.parse_args()

    if not args.dry_run and not API_KEY:
        sys.exit("BUSER_API_KEY não configurada no .env")

    codigos_manuais = carregar_codigos_manuais(args.codigos)
    feriados, pulados = carregar_feriados(args.json, codigos_manuais=codigos_manuais)

    if args.so_temas:
        temas_permitidos = set(carregar_codigos_manuais(args.so_temas).keys())
        feriados = [f for f in feriados if f["nome"] in temas_permitidos]

    if args.limite:
        feriados = feriados[: args.limite]

    titulos = sortear_titulos(len(feriados))

    print(f"{len(feriados)} feriado(s) a processar ({'dry-run' if args.dry_run else 'ENVIO REAL para ' + BASE_URL}).")
    if pulados:
        print(f"{len(pulados)} item(ns) pulado(s) (categoria != 'feriado' ou sem conteúdo):")
        for nome, categoria in pulados:
            print(f"  - {nome!r} (categoria: {categoria})")
    print()

    erros = 0
    falhas_429_seguidas = 0
    for feriado, titulo_modelo in zip(feriados, titulos):
        status = enviar(feriado, titulo_modelo, dry_run=args.dry_run)
        if status is not None and status >= 400:
            erros += 1
        # 429 seguido (2x) normalmente é bloqueio do Cloudflare, não erro
        # de dado — insistir só piora (ou provoca bloqueio maior), então
        # para o lote inteiro em vez de queimar o resto tentando.
        if status == 429:
            falhas_429_seguidas += 1
            if falhas_429_seguidas >= 2:
                print("\nParando: 2 bloqueios (429) seguidos — espera um pouco e roda de novo com --delay maior.")
                break
        else:
            falhas_429_seguidas = 0
        if not args.dry_run:
            time.sleep(args.delay)

    if erros:
        print(f"\n{erros} erro(s) — confira acima.")


if __name__ == "__main__":
    main()
