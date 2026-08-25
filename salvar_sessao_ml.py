from __future__ import annotations

import asyncio
from pathlib import Path
from playwright.async_api import async_playwright

CDP_URL = "http://127.0.0.1:9222"
DATA_DIR = Path(__file__).resolve().parent / "data"
SESSION_FILE = DATA_DIR / "mercado_livre_storage.json"


async def main() -> None:
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        try:
            browser = await p.chromium.connect_over_cdp(CDP_URL)
        except Exception as exc:
            print("Nao foi possivel conectar ao Chrome aberto.")
            print("Confirme que o 01_login_chrome.bat ainda esta aberto e o Chrome nao foi fechado.")
            print(f"Detalhe: {exc}")
            return

        try:
            contexts = browser.contexts
            if not contexts:
                print("Nenhum contexto do Chrome foi encontrado.")
                return

            context = contexts[0]
            pages = context.pages
            if not pages:
                print("Nenhuma pagina aberta no Chrome.")
                return

            page = pages[0]
            print(f"Pagina atual: {page.url}")
            await context.storage_state(path=str(SESSION_FILE), indexed_db=True)
            print()
            print("Sessao salva com sucesso:")
            print(SESSION_FILE)
            print()
            print("Agora voce pode fechar o Chrome normal.")
            print("Depois execute 03_testar_coleta_ml.bat")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
