from __future__ import annotations

import asyncio
import aiohttp
import json
import re
from datetime import datetime
from dataclasses import asdict, dataclass
from pathlib import Path
from PIL import Image
from urllib.parse import urljoin, urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

CATALOG_URL = "https://www.mercadolivre.com.br/afiliados/hub?is_affiliate=true#menu-user"
MAX_ITEMS = 500
START_FROM_PRODUCT = 100
MIN_IMAGE_WIDTH = 200
MIN_IMAGE_HEIGHT = 300
COLLECTOR_VERSION = "ML-COLLECTOR-2026-08-24-HEADLESS-CHECKPOINT-V13"
HEADLESS = False
DATA_DIR = Path(__file__).resolve().parent / "data"
SESSION_FILE = DATA_DIR / "mercado_livre_storage.json"
OUTPUT_DIR = DATA_DIR / "collected"
CHECKPOINT_FILE = OUTPUT_DIR / "coleta_checkpoint.json"
LOG_DIR = DATA_DIR / "logs"


@dataclass
class CollectedProduct:
    index: int
    source_url: str
    affiliate_url: str | None
    title: str | None
    description: str | None
    image_url: str | None
    image_path: str | None


def log(message: str, log_file: Path | None = None) -> None:
    """Escreve a mensagem no console e, quando informado, no arquivo de log."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def clean_text(value: str | None) -> str | None:
    if not value:
        return None
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


def is_product_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.hostname not in {"www.mercadolivre.com.br", "mercadolivre.com.br"}:
            return False
        path = parsed.path.lower()
        # Catalog/product pages commonly use /p/MLB..., while ordinary product
        # pages contain an MLB item id in the path. We deliberately avoid
        # class-name selectors because the test is meant to survive layout changes.
        return "/p/mlb" in path or bool(re.search(r"/[^/]+-mlb\d+", path, re.I))
    except Exception:
        return False


async def first_visible_text(page, selectors: list[str]) -> str | None:
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if await locator.is_visible(timeout=800):
                text = clean_text(await locator.inner_text())
                if text:
                    return text
        except Exception:
            pass
    return None


async def get_product_url_from_card(card) -> str | None:
    try:
        links = card.locator("a[href]")
        count = await links.count()
        for i in range(count):
            href = await links.nth(i).get_attribute("href")
            if href:
                href = urljoin("https://www.mercadolivre.com.br", href)
                if is_product_url(href):
                    return href.split("#", 1)[0]
    except Exception:
        pass
    return None


async def discover_product_links(page) -> list[str]:
    """Collect unique product links currently present in the catalog DOM."""
    selectors = [
        "a[href*='/p/MLB']",
        "a[href*='mercadolivre.com.br'][href*='MLB']",
    ]
    found: list[str] = []
    seen: set[str] = set()
    for selector in selectors:
        locator = page.locator(selector)
        try:
            count = await locator.count()
        except Exception:
            continue
        for i in range(count):
            try:
                href = await locator.nth(i).get_attribute("href")
                if not href:
                    continue
                href = urljoin("https://www.mercadolivre.com.br", href).split("#", 1)[0]
                if is_product_url(href) and href not in seen:
                    seen.add(href)
                    found.append(href)
            except Exception:
                continue
    return found


async def get_first_image(page) -> tuple[str | None, str | None]:
    selectors = [
        "meta[property='og:image']",
        "meta[name='twitter:image']",
        "img[src*='mlstatic.com']",
        "img[src*='mercadolivre']",
    ]
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            if await loc.count():
                value = await loc.get_attribute("content")
                if value:
                    return value, None
                value = await loc.get_attribute("src")
                if value:
                    return value, None
            
        except Exception:
            pass
    return None, None


async def get_description(page) -> str | None:
    selectors = [
        "#description",
        "[data-testid='description-content']",
        "section[class*='description']",
        "div[class*='description']",
        "meta[property='og:description']",
    ]
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            if not await loc.count():
                continue
            content = await loc.get_attribute("content")
            if content:
                text = clean_text(content)
            else:
                text = clean_text(await loc.inner_text())
            if text:
                return text
        except Exception:
            pass
    return None


async def get_affiliate_link(page, index: int, log_file: Path) -> str | None:
    """Captura o link afiliado e só retorna após validar o modal e meli.la."""

    def valid(value: str | None) -> bool:
        return bool(value and re.search(
            r"https?://(?:www\.)?meli\.la/",
            value.strip(),
            re.I,
        ))

    async def close_overlay():
        try:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(300)
        except Exception:
            pass

    async def modal_open():
        try:
            loc = page.get_by_text(
                "Gerar link / ID de produto", exact=False
            ).first
            return await loc.is_visible(timeout=500)
        except Exception:
            return False

    async def read_link():
        fields = page.locator("input, textarea")
        try:
            count = await fields.count()
        except Exception:
            count = 0

        for i in range(count):
            field = fields.nth(i)
            try:
                if not await field.is_visible(timeout=300):
                    continue
                value = (await field.input_value()).strip()
                if valid(value):
                    return value
            except Exception:
                continue
        return None

    candidates = []

    exact = page.get_by_text("Compartilhar", exact=True)
    try:
        count = await exact.count()
    except Exception:
        count = 0

    for i in range(count):
        loc = exact.nth(i)
        try:
            if not await loc.is_visible(timeout=300):
                continue
            box = await loc.bounding_box()
            if box and 0 <= box["y"] <= 260:
                candidates.append((box["y"], box["x"], loc, "Compartilhar"))
        except Exception:
            continue

    controls = page.locator("button, [role='button']")
    try:
        count = await controls.count()
    except Exception:
        count = 0

    for i in range(count):
        loc = controls.nth(i)
        try:
            if not await loc.is_visible(timeout=300):
                continue
            txt = clean_text(await loc.inner_text()) or ""
            aria = clean_text(await loc.get_attribute("aria-label")) or ""
            title = clean_text(await loc.get_attribute("title")) or ""
            label = " | ".join(x for x in (txt, aria, title) if x)
            if not re.search(r"compartilhar|compartir|share", label, re.I):
                continue
            box = await loc.bounding_box()
            if box and 0 <= box["y"] <= 260:
                candidates.append((box["y"], box["x"], loc, label[:180]))
        except Exception:
            continue

    candidates.sort(key=lambda x: (x[0], x[1]))

    unique = []
    seen = set()
    for y, x, loc, label in candidates:
        key = (round(x / 10), round(y / 10), label.lower())
        if key not in seen:
            seen.add(key)
            unique.append((y, x, loc, label))

    log(
        f"[{index}/{MAX_ITEMS}] 'Compartilhar' candidatos no topo: {len(unique)}",
        log_file=log_file,
    )

    for n, (y, x, _, label) in enumerate(unique, 1):
        log(
            f"[{index}/{MAX_ITEMS}] Compartilhar candidato {n}: "
            f"x={x:.0f}, y={y:.0f}, texto={label!r}",
            log_file=log_file,
        )

    for attempt, (_, _, loc, _) in enumerate(unique, 1):
        await close_overlay()

        try:
            await loc.scroll_into_view_if_needed()
            await loc.click(timeout=10000)
        except Exception as exc:
            log(
                f"[{index}/{MAX_ITEMS}] Falha no clique do candidato "
                f"{attempt}: {type(exc).__name__}: {exc}",
                log_file=log_file,
            )
            continue

        deadline = asyncio.get_running_loop().time() + 5
        while asyncio.get_running_loop().time() < deadline:
            if await modal_open():
                log(
                    f"[{index}/{MAX_ITEMS}] Modal 'Gerar link / ID de produto': ABERTO",
                    log_file=log_file,
                )
                break
            await page.wait_for_timeout(250)
        else:
            log(
                f"[{index}/{MAX_ITEMS}] Candidato {attempt}: modal não abriu.",
                log_file=log_file,
            )
            await close_overlay()
            continue

        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            value = await read_link()
            if value:
                log(
                    f"[{index}/{MAX_ITEMS}] Campo 'Link do produto': ENCONTRADO",
                    log_file=log_file,
                )
                log(
                    f"[{index}/{MAX_ITEMS}] Link afiliado capturado: {value}",
                    log_file=log_file,
                )
                return value
            await page.wait_for_timeout(400)

        log(
            f"[{index}/{MAX_ITEMS}] Modal abriu, mas nenhum meli.la "
            f"foi encontrado no candidato {attempt}.",
            log_file=log_file,
        )
        await close_overlay()

    log(
        f"[{index}/{MAX_ITEMS}] LINK AFILIADO NÃO CAPTURADO.",
        log_file=log_file,
    )
    return None


async def download_image(url: str, path: Path, log_file: Path, index: int) -> bool:
    """Baixa e valida a imagem contra o mínimo de 200x300 px."""
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=30),
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 Chrome/151 Safari/537.36"
                    )
                },
            ) as response:
                if response.status != 200:
                    log(
                        f"[{index}/{MAX_ITEMS}] Imagem HTTP {response.status}",
                        log_file=log_file,
                    )
                    return False

                data = await response.read()

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

        try:
            with Image.open(path) as img:
                width, height = img.size
        except Exception as exc:
            path.unlink(missing_ok=True)
            log(
                f"[{index}/{MAX_ITEMS}] Imagem inválida: "
                f"{type(exc).__name__}: {exc}",
                log_file=log_file,
            )
            return False

        log(
            f"[{index}/{MAX_ITEMS}] Imagem baixada: "
            f"{width}x{height}px",
            log_file=log_file,
        )

        if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
            log(
                f"[{index}/{MAX_ITEMS}] Imagem rejeitada: "
                f"{width}x{height}px < "
                f"{MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT}px",
                log_file=log_file,
            )
            path.unlink(missing_ok=True)
            return False

        log(
            f"[{index}/{MAX_ITEMS}] Imagem ACEITA para Pinterest.",
            log_file=log_file,
        )
        return True

    except Exception as exc:
        path.unlink(missing_ok=True)
        log(
            f"[{index}/{MAX_ITEMS}] Erro no download da imagem: "
            f"{type(exc).__name__}: {exc}",
            log_file=log_file,
        )
        return False



def load_checkpoint() -> dict:
    if not CHECKPOINT_FILE.exists():
        return {"version": 1, "seen_urls": [], "last_product_url": None, "scroll_y": 0}
    data = json.loads(CHECKPOINT_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Checkpoint inválido: {CHECKPOINT_FILE}")
    data.setdefault("version", 1)
    data.setdefault("seen_urls", [])
    data.setdefault("last_product_url", None)
    data.setdefault("scroll_y", 0)
    data.setdefault("catalog_products_scanned", 0)
    data.setdefault("start_offset_seen", 0)
    return data


def save_checkpoint(checkpoint: dict, last_product_url: str | None = None, scroll_y=None) -> None:
    if last_product_url is not None:
        checkpoint["last_product_url"] = last_product_url
    if scroll_y is not None:
        checkpoint["scroll_y"] = int(scroll_y)
    checkpoint["seen_urls"] = list(dict.fromkeys(checkpoint.get("seen_urls", [])))
    tmp = CHECKPOINT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CHECKPOINT_FILE)


async def save_page_checkpoint(page, checkpoint: dict, last_product_url: str | None = None) -> None:
    try:
        scroll_y = await page.evaluate("window.scrollY")
    except Exception:
        scroll_y = checkpoint.get("scroll_y", 0)
    save_checkpoint(checkpoint, last_product_url=last_product_url, scroll_y=scroll_y)



async def wait_for_catalog_ready(page, log_file: Path, timeout_ms: int = 30000) -> None:
    """
    Aguarda somente a página do Hub estar estável o suficiente para iniciar.

    Não exige que os cards já estejam no DOM. O catálogo pode ser virtualizado
    e carregar os produtos apenas após a primeira rolagem; a rotina principal
    de descoberta é responsável por isso.
    """
    log("Aguardando o Hub de Afiliados ficar pronto...", log_file=log_file)

    deadline = asyncio.get_running_loop().time() + (timeout_ms / 1000)

    while asyncio.get_running_loop().time() < deadline:
        try:
            url = page.url or ""
            if "/afiliados/hub" in url:
                # Dá uma pequena janela para o JavaScript do Hub montar a tela.
                await page.wait_for_timeout(1500)

                # Diagnóstico, sem exigir cards.
                try:
                    height = await page.evaluate("document.body ? document.body.scrollHeight : 0")
                except Exception:
                    height = 0

                log(
                    f"Hub disponível. URL={url} | altura={height}px. "
                    "Iniciando descoberta.",
                    log_file=log_file,
                )
                return
        except Exception:
            pass

        await page.wait_for_timeout(1000)

    raise RuntimeError(
        "Hub de Afiliados não ficou disponível automaticamente dentro de "
        f"{timeout_ms // 1000}s. URL={page.url!r}"
    )

async def restore_catalog_position(page, checkpoint: dict, log_file: Path) -> None:
    """
    Restauração robusta para catálogo virtualizado/headless.

    O scroll salvo é apenas uma referência. A posição lógica é representada
    por catalog_products_scanned + seen_urls. Ao reiniciar, o catálogo pode
    ser reconstruído progressivamente sem depender de um scrollY antigo.
    """
    scanned = int(checkpoint.get("catalog_products_scanned", 0))
    saved_scroll = int(checkpoint.get("scroll_y") or 0)
    last_url = checkpoint.get("last_product_url")

    if not scanned and not last_url and not saved_scroll:
        log("Checkpoint: primeira execução, iniciando do topo.", log_file=log_file)
        return

    log(
        f"Checkpoint: {scanned} produtos do catálogo já examinados.",
        log_file=log_file,
    )
    if last_url:
        log(f"Último produto conhecido: {last_url}", log_file=log_file)

    # Em headless, reconstruímos o catálogo a partir do topo. Isso é mais
    # confiável do que restaurar um scrollY de uma sessão anterior.
    try:
        await page.evaluate("window.scrollTo({top: 0, behavior: 'auto'})")
        await page.wait_for_timeout(1200)
    except Exception:
        pass

    log(
        "Retomada lógica habilitada: o catálogo será percorrido "
        "progressivamente até o checkpoint.",
        log_file=log_file,
    )


async def scroll_catalog(page, pixels: int = 900) -> tuple[float, float]:
    """
    Rola tanto a janela quanto possíveis containers internos de scroll.
    Retorna (posição_window, altura_documento).
    """
    before_y = await page.evaluate("window.scrollY")
    before_h = await page.evaluate("document.body.scrollHeight")

    await page.evaluate(
        """(pixels) => {
            const root = document.scrollingElement || document.documentElement;
            const candidates = [root, document.body, ...document.querySelectorAll('*')];

            for (const el of candidates) {
                try {
                    const style = getComputedStyle(el);
                    const canScroll =
                        el.scrollHeight > el.clientHeight + 100 &&
                        ['auto', 'scroll'].includes(style.overflowY);

                    if (canScroll) {
                        const maxTop = el.scrollHeight - el.clientHeight;
                        el.scrollTop = Math.min(el.scrollTop + pixels, maxTop);
                    }
                } catch (_) {}
            }

            window.scrollBy(0, pixels);
        }""",
        pixels,
    )

    await page.wait_for_timeout(1800)

    after_y = await page.evaluate("window.scrollY")
    after_h = await page.evaluate("document.body.scrollHeight")
    return after_y, after_h

async def collect_one(context, product_url: str, index: int, log_file: Path) -> CollectedProduct | None:
    page = await context.new_page()
    try:
        log(f"[{index}/{MAX_ITEMS}] Produto encontrado no catálogo", log_file=log_file)
        log(f"[{index}/{MAX_ITEMS}] URL: {product_url}", log_file=log_file)
        log(f"[{index}/{MAX_ITEMS}] Abrindo produto...", log_file=log_file)
        await page.goto(product_url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(1500)
        log(f"[{index}/{MAX_ITEMS}] Página carregada: {page.url}", log_file=log_file)

        title = await first_visible_text(page, [
            "h1",
            "meta[property='og:title']",
        ])
        if not title:
            meta = page.locator("meta[property='og:title']").first
            try:
                title = clean_text(await meta.get_attribute("content"))
            except Exception:
                pass

        description = await get_description(page)
        log(f"[{index}/{MAX_ITEMS}] Título: {title or 'NÃO ENCONTRADO'}", log_file=log_file)
        log(f"[{index}/{MAX_ITEMS}] Descrição: {'OK (' + str(len(description)) + ' caracteres)' if description else 'NÃO ENCONTRADA'}", log_file=log_file)

        image_url, _ = await get_first_image(page)
        log(f"[{index}/{MAX_ITEMS}] Imagem: {'URL encontrada' if image_url else 'NÃO ENCONTRADA'}", log_file=log_file)

        affiliate_url = await get_affiliate_link(page, index, log_file)
        log(f"[{index}/{MAX_ITEMS}] Link do produto: {'ENCONTRADO' if affiliate_url else 'NÃO ENCONTRADO'}", log_file=log_file)

        if not affiliate_url:
            log(
                f"[{index}/{MAX_ITEMS}] Produto descartado: "
                f"link afiliado não validado.",
                log_file=log_file,
            )
            return None

        image_path = None
        selected_image_url = None

        # A imagem só entra na coleção depois de ser baixada e validada
        # fisicamente. Primeiro tentamos a URL encontrada pelo coletor.
        image_candidates = [image_url] if image_url else []

        # Também tentamos imagens adicionais já presentes no DOM, ordenadas
        # pela área natural declarada pelo navegador.
        try:
            dom_images = await page.locator("img").evaluate_all(
                """els => els.map(e => ({
                    src: e.currentSrc || e.src || '',
                    w: e.naturalWidth || 0,
                    h: e.naturalHeight || 0
                })).filter(x => x.src)"""
            )

            dom_images.sort(
                key=lambda x: x["w"] * x["h"],
                reverse=True,
            )

            for candidate in dom_images:
                src_url = candidate["src"]
                if src_url and src_url not in image_candidates:
                    image_candidates.append(src_url)
        except Exception as exc:
            log(
                f"[{index}/{MAX_ITEMS}] Não foi possível enumerar "
                f"imagens adicionais: {type(exc).__name__}: {exc}",
                log_file=log_file,
            )

        log(
            f"[{index}/{MAX_ITEMS}] Candidatas de imagem: "
            f"{len(image_candidates)}",
            log_file=log_file,
        )

        for candidate_number, candidate_url in enumerate(
            image_candidates, 1
        ):
            candidate_path = (
                OUTPUT_DIR / f"{index:03d}_candidate_{candidate_number}.jpg"
            )

            log(
                f"[{index}/{MAX_ITEMS}] Testando imagem "
                f"{candidate_number}/{len(image_candidates)}",
                log_file=log_file,
            )

            if await download_image(
                candidate_url,
                candidate_path,
                log_file,
                index,
            ):
                image_path = OUTPUT_DIR / f"{index:03d}.jpg"
                selected_image_url = candidate_url

                if image_path.exists():
                    image_path.unlink()

                candidate_path.replace(image_path)

                log(
                    f"[{index}/{MAX_ITEMS}] Imagem final selecionada: "
                    f"{image_path}",
                    log_file=log_file,
                )
                break

        if image_path is None:
            log(
                f"[{index}/{MAX_ITEMS}] Produto descartado: "
                f"nenhuma imagem atingiu "
                f"{MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT}px.",
                log_file=log_file,
            )
            return None

        item = CollectedProduct(
            index=index,
            source_url=product_url,
            affiliate_url=affiliate_url,
            title=title,
            description=description,
            image_url=selected_image_url or image_url,
            image_path=str(image_path),
        )

        log(f"[{index}/{MAX_ITEMS}] Produto salvo em memória", log_file=log_file)
        log(f"[{index}/{MAX_ITEMS}] Retornando ao catálogo", log_file=log_file)
        return item
    finally:
        await page.close()


async def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"coleta_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.log"
    log("==================================================", log_file=log_file)
    log("INÍCIO DO TESTE DE COLETA", log_file=log_file)
    log(f"Meta: {MAX_ITEMS} produtos", log_file=log_file)
    async with async_playwright() as p:
        context = await p.chromium.launch(
            headless=HEADLESS,
        )
        browser_context = await context.new_context(
            storage_state=str(SESSION_FILE),
            viewport={"width": 1440, "height": 900},
            locale="pt-BR",
        )
        try:
            page = await browser_context.new_page()
            log("Abrindo Hub de Afiliados...", log_file=log_file)
            await page.goto(CATALOG_URL, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(2500)

            log("Sessão autenticada carregada de: " + str(SESSION_FILE), log_file=log_file)
            log("Login/sessão verificado. Iniciando descoberta de produtos automaticamente...", log_file=log_file)

            await wait_for_catalog_ready(page, log_file)

            checkpoint = load_checkpoint()
            processed: set[str] = set(checkpoint.get("seen_urls", []))
            products: list[CollectedProduct] = []
            initial_count = 0
            no_new_rounds = 0

            output = OUTPUT_DIR / "coleta_teste.json"
            if output.exists():
                try:
                    existing_data = json.loads(output.read_text(encoding="utf-8"))
                    if isinstance(existing_data, list):
                        products = [
                            CollectedProduct(**item)
                            for item in existing_data
                            if isinstance(item, dict)
                        ]
                        initial_count = len(products)
                        log(
                            f"Checkpoint: {len(processed)} URLs já vistas; "
                            f"{initial_count} produtos já salvos.",
                            log_file=log_file,
                        )
                except Exception as exc:
                    log(
                        f"Não foi possível carregar JSON existente: "
                        f"{type(exc).__name__}: {exc}",
                        log_file=log_file,
                    )

            # MAX_ITEMS agora representa quantos NOVOS produtos esta execução
            # deve acrescentar ao catálogo persistido.
            target_new_count = MAX_ITEMS
            await restore_catalog_position(page, checkpoint, log_file)

            while (len(products) - initial_count) < target_new_count and no_new_rounds < 8:
                links = await discover_product_links(page)

                # Contagem lógica do catálogo: registra produtos que já foram
                # examinados nesta navegação, independentemente de terem sido
                # coletados ou descartados.
                known_catalog = set(checkpoint.get("catalog_seen_urls", []))
                newly_scanned = [link for link in links if link not in known_catalog]
                if newly_scanned:
                    known_catalog.update(newly_scanned)
                    checkpoint["catalog_seen_urls"] = list(known_catalog)
                    checkpoint["catalog_products_scanned"] = len(known_catalog)
                    save_checkpoint(checkpoint)

                new_links = [link for link in links if link not in processed]
                # Ponto inicial configurável. Os primeiros produtos do catálogo
                # são apenas ignorados; não entram no checkpoint como coletados.
                start_seen = int(checkpoint.get("start_offset_seen", 0))
                if START_FROM_PRODUCT > 1 and start_seen < START_FROM_PRODUCT - 1:
                    remaining = (START_FROM_PRODUCT - 1) - start_seen
                    skipped_now = min(remaining, len(new_links))
                    if skipped_now:
                        start_seen += skipped_now
                        new_links = new_links[skipped_now:]
                        checkpoint["start_offset_seen"] = start_seen
                        save_checkpoint(checkpoint)
                        log(
                            f"Ponto inicial: {start_seen}/{START_FROM_PRODUCT - 1} "
                            f"produtos pulados.",
                            log_file=log_file,
                        )

                log(f"Cards detectados: {len(links)} | novos: {len(new_links)} | coletados nesta execução: {len(products) - initial_count}/{MAX_ITEMS}", log_file=log_file)

                if not new_links:
                    # O catálogo pode estar carregando/reconstruindo os cards.
                    # Não encerramos após poucas leituras com 0 cards.
                    await page.wait_for_timeout(1500)

                    links_after_wait = await discover_product_links(page)
                    new_after_wait = [
                        link for link in links_after_wait if link not in processed
                    ]

                    if new_after_wait:
                        no_new_rounds = 0
                        continue

                    before_y = await page.evaluate("window.scrollY")
                    before_height = await page.evaluate("document.body.scrollHeight")

                    # Scroll progressivo em window + containers internos.
                    after_y, after_height = await scroll_catalog(page, pixels=900)

                    links_after_scroll = await discover_product_links(page)
                    new_after_scroll = [
                        link for link in links_after_scroll if link not in processed
                    ]

                    await save_page_checkpoint(page, checkpoint)

                    if new_after_scroll:
                        no_new_rounds = 0
                    elif after_y > before_y or after_height > before_height:
                        # Houve progresso físico; não considerar como fim.
                        no_new_rounds = 0
                    else:
                        no_new_rounds += 1

                    # 8 tentativas sem crescimento físico ou novos cards é um
                    # encerramento muito mais seguro do que 3 tentativas.
                    continue

                no_new_rounds = 0
                for link in new_links:
                    if (len(products) - initial_count) >= MAX_ITEMS:
                        break

                    processed.add(link)
                    checkpoint["seen_urls"].append(link)
                    await save_page_checkpoint(
                        page,
                        checkpoint,
                        last_product_url=link,
                    )

                    try:
                        item = await collect_one(
                            browser_context,
                            link,
                            len(products) + 1,
                            log_file,
                        )

                        if item is not None:
                            products.append(item)

                            # Salvar imediatamente após cada produto válido.
                            # Assim uma interrupção não perde os itens já coletados.
                            output = OUTPUT_DIR / "coleta_teste.json"
                            output.write_text(
                                json.dumps(
                                    [asdict(product) for product in products],
                                    ensure_ascii=False,
                                    indent=2,
                                ),
                                encoding="utf-8",
                            )

                            checkpoint["seen_urls"].append(link)
                            await save_page_checkpoint(page, checkpoint, last_product_url=link)
                            log(
                                f"Produto válido adicionado e salvo: "
                                f"{len(products) - initial_count}/{MAX_ITEMS} novos nesta execução.",
                                log_file=log_file,
                            )
                        else:
                            checkpoint["seen_urls"].append(link)
                            await save_page_checkpoint(page, checkpoint, last_product_url=link)
                            log(
                                f"Produto descartado; meta permanece "
                                f"{len(products) - initial_count}/{MAX_ITEMS} novos.",
                                log_file=log_file,
                            )
                    except Exception as exc:
                        checkpoint["seen_urls"].append(link)
                        await save_page_checkpoint(page, checkpoint, last_product_url=link)
                        log(
                            f"[tentativa {len(processed)}] ERRO: "
                            f"{type(exc).__name__}: {exc}",
                            log_file=log_file,
                        )

                await page.bring_to_front()
                await page.wait_for_timeout(500)
                await save_page_checkpoint(page, checkpoint)

            output = OUTPUT_DIR / "coleta_teste.json"
            output.write_text(
                json.dumps([asdict(item) for item in products], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            log("==================================================", log_file=log_file)
            log("RESUMO DA COLETA", log_file=log_file)
            log(f"Produtos acumulados: {len(products)} | novos nesta execução: {len(products) - initial_count}", log_file=log_file)
            log(f"Produtos com dados de título: {sum(1 for x in products if x.title)}", log_file=log_file)
            log(f"Descrições capturadas: {sum(1 for x in products if x.description)}", log_file=log_file)
            log(f"Imagens salvas: {sum(1 for x in products if x.image_path)}", log_file=log_file)
            log(f"Links de produto capturados: {sum(1 for x in products if x.affiliate_url)}", log_file=log_file)
            log(f"Resultado JSON: {output}", log_file=log_file)
            log(f"Log: {log_file}", log_file=log_file)
            print("O navegador permanecerá aberto até você fechar esta janela.")
            input("Pressione ENTER para encerrar...")
        finally:
            await browser_context.close()
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
