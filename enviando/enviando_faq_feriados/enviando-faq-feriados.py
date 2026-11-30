"""
Envia o FAQ gerado pra API de páginas de feriado da Buser (produção): só
PATCH — mesmo padrão de enviando_descricao_feriados/enviando-feriados.py
(a página já existe, só atualiza; "code" é só path param).

Diferente do FAQ de empresa (ver enviando_faq_empresas/enviando-faq.py,
que usa POST /company-pages/<slug>/faqs com "faqs" como lista direta), a
rota de feriado usa o MESMO formato da descrição — PATCH
/feriado-pages/<code> — e o campo "faq_items" é uma STRING JSON (não uma
lista direta), conforme o contrato passado pelo time: "faq_items":
"[{\\"question\\": \\"...\\", \\"answer\\": \\"...\\"}]".

Por pedido explícito, manda só "faq_items" (nenhum outro campo — nem
about_title/about_text, que já foram enviados antes por
enviando-feriados.py, nem faq_title).

Entrada: o JSON exportado da interface (formato FAQ) — cada item já vem
com "company_slug" (o code do feriado, extraído do link em "tema" — ver
formatos/gerando.py:_slug_do_link) e "faqs" (lista de
{"question", "answer"}) prontos.

Uso:
    ./venv/bin/python enviando-faq-feriados.py caminho.json --dry-run
    ./venv/bin/python enviando-faq-feriados.py caminho.json --dry-run --limite 1
    ./venv/bin/python enviando-faq-feriados.py caminho.json --limite 1   # 1 de verdade
    ./venv/bin/python enviando-faq-feriados.py caminho.json             # envia tudo, de verdade
"""

import argparse
import json
import os
import shutil
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://www.buser.com.br"
ENDPOINT = f"{BASE_URL}/api/pages/integration/feriado-pages"

API_KEY = os.getenv("BUSER_API_KEY")

_DIR_SCRIPT = os.path.dirname(os.path.abspath(__file__))
PASTA_JSONS_ENVIADOS = os.path.join(_DIR_SCRIPT, "jsons_enviados")


def _headers():
    return {"X-API-KEY": API_KEY, "Content-Type": "application/json"}


def carregar_itens(caminho: str) -> list:
    """Lê o JSON exportado da interface e devolve só os itens prontos pra
    enviar: precisa ter "company_slug" (o code do feriado) e "faqs" (lista
    não vazia) — item de outro formato, ou de FAQ que deu erro na geração,
    não tem esses campos e é ignorado aqui (não trava o resto do
    arquivo)."""
    with open(caminho, encoding="utf-8") as arquivo:
        dados = json.load(arquivo)

    itens = []
    for item in dados:
        code = item.get("company_slug")
        faqs = item.get("faqs")
        if not code or not faqs:
            continue
        itens.append({
            "nome": item.get("tema") or code,
            "code": code,
            "faqs": faqs,
        })
    return itens


def enviar(item: dict, dry_run: bool) -> bool:
    """Devolve True se deu certo (2xx) ou é dry-run, False se deu erro."""
    code = item["code"]
    payload = {"faq_items": json.dumps(item["faqs"], ensure_ascii=False)}

    if dry_run:
        print(f"[DRY-RUN] {item['nome']!r} -> code={code!r} ({len(item['faqs'])} pergunta(s))")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return True

    resposta = requests.patch(f"{ENDPOINT}/{code}", headers=_headers(), json=payload, timeout=30)

    print(f"{item['nome']} ({code}): {resposta.status_code}")
    if resposta.status_code >= 400:
        print(f"  -> {resposta.text[:300]}")
        return False
    return True


def arquivar(caminho: str) -> None:
    os.makedirs(PASTA_JSONS_ENVIADOS, exist_ok=True)
    destino = os.path.join(PASTA_JSONS_ENVIADOS, os.path.basename(caminho))
    shutil.move(caminho, destino)
    print(f"-> arquivo 100% sem erro, movido pra {destino}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("json", metavar="CAMINHO", help="JSON exportado da interface (baixar .json)")
    parser.add_argument("--dry-run", action="store_true", help="só mostra o que seria enviado, não chama a API")
    parser.add_argument("--limite", type=int, default=None, help="processa só os N primeiros feriados (pra teste)")
    parser.add_argument("--delay", type=float, default=0.5, help="segundos de espera entre cada envio (default 0.5; suba se tomar 429/bloqueio)")
    args = parser.parse_args()

    if not args.dry_run and not API_KEY:
        sys.exit("BUSER_API_KEY não configurada no .env")

    itens = carregar_itens(args.json)
    if args.limite:
        itens = itens[: args.limite]

    if not itens:
        print("Nenhum item com company_slug + faqs encontrado nesse JSON.")
        return

    print(f"{len(itens)} feriado(s) a processar ({'dry-run' if args.dry_run else 'ENVIO REAL para ' + BASE_URL}).\n")

    sucesso = 0
    falhas_429_seguidas = 0
    for item in itens:
        ok = enviar(item, dry_run=args.dry_run)
        if ok:
            sucesso += 1
            falhas_429_seguidas = 0
        elif not args.dry_run:
            falhas_429_seguidas += 1
            if falhas_429_seguidas >= 2:
                print("\nParando: 2 bloqueios/erros seguidos — espera um pouco e roda de novo.")
                break
        if not args.dry_run:
            time.sleep(args.delay)

    if not args.dry_run:
        print(f"\n{sucesso}/{len(itens)} FAQ(s) enviado(s) com sucesso.")
        if sucesso == len(itens):
            arquivar(args.json)


if __name__ == "__main__":
    main()
