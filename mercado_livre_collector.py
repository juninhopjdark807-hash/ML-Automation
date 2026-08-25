from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import aiohttp
from PIL import Image
from playwright.async_api import async_playwright

from runtime_status import RuntimeStatusReporter

# Configurações do coletor ficam centralizadas neste bloco.
CATALOG_URL = "https://www.mercadolivre.com.br/afiliados/hub?is_affiliate=true#menu-user"
MAX_NEW_PRODUCTS_PER_RUN = 500
MAX_PRODUCT_ATTEMPTS_PER_RUN = 1_000
START_FROM_PRODUCT = 100
MAX_EMPTY_SCROLLS = 8
SCROLL_STEP_PIXELS = 900
CATALOG_READY_TIMEOUT_MS = 45_000
PRODUCT_NAVIGATION_TIMEOUT_MS = 30_000
SCROLL_GROWTH_TIMEOUT_MS = 5_000
STATE_POLL_INTERVAL_MS = 500
MIN_IMAGE_WIDTH = 200
MIN_IMAGE_HEIGHT = 300
COLLECTOR_VERSION = "ML-COLLECTOR-2026-08-25-STATEFUL-CHECKPOINT-V14"
HEADLESS = False
FORCE_RESCAN_COMPLETED_CATALOG = False

DATA_DIR = Path(__file__).resolve().parent / "data"
SESSION_FILE = DATA_DIR / "mercado_livre_storage.json"
OUTPUT_DIR = DATA_DIR / "collected"
PRODUCTS_FILE = OUTPUT_DIR / "coleta_produtos.json"
LEGACY_PRODUCTS_FILE = OUTPUT_DIR / "coleta_teste.json"
CHECKPOINT_FILE = OUTPUT_DIR / "coleta_checkpoint.json"
LOG_DIR = DATA_DIR / "logs"


def positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("O valor deve ser maior que zero.")
    return number


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Coletor incremental do Hub de Afiliados do Mercado Livre.",
    )
    parser.add_argument(
        "--max-new-products",
        type=positive_integer,
        default=MAX_NEW_PRODUCTS_PER_RUN,
        help="Máximo de produtos válidos novos nesta execução.",
    )
    parser.add_argument(
        "--max-attempts",
        type=positive_integer,
        default=MAX_PRODUCT_ATTEMPTS_PER_RUN,
        help="Máximo de produtos tentados nesta execução.",
    )
    parser.add_argument(
        "--start-from-product",
        type=positive_integer,
        default=START_FROM_PRODUCT,
        help="Posição lógica inicial do catálogo.",
    )
    parser.add_argument(
        "--max-empty-scrolls",
        type=positive_integer,
        default=MAX_EMPTY_SCROLLS,
        help="Scrolls sem crescimento antes de concluir o catálogo.",
    )
    parser.add_argument(
        "--scroll-step",
        type=positive_integer,
        default=SCROLL_STEP_PIXELS,
        help="Distância de cada scroll em pixels.",
    )
    parser.add_argument("--headless", action="store_true", help="Executa sem janela.")
    parser.add_argument(
        "--force-rescan",
        action="store_true",
        help="Ignora o marcador de catálogo concluído.",
    )
    return parser.parse_args()


def configure_from_arguments(arguments: argparse.Namespace) -> None:
    global MAX_NEW_PRODUCTS_PER_RUN
    global MAX_PRODUCT_ATTEMPTS_PER_RUN
    global START_FROM_PRODUCT
    global MAX_EMPTY_SCROLLS
    global SCROLL_STEP_PIXELS
    global HEADLESS
    global FORCE_RESCAN_COMPLETED_CATALOG

    MAX_NEW_PRODUCTS_PER_RUN = arguments.max_new_products
    MAX_PRODUCT_ATTEMPTS_PER_RUN = arguments.max_attempts
    START_FROM_PRODUCT = arguments.start_from_product
    MAX_EMPTY_SCROLLS = arguments.max_empty_scrolls
    SCROLL_STEP_PIXELS = arguments.scroll_step
    HEADLESS = arguments.headless
    FORCE_RESCAN_COMPLETED_CATALOG = arguments.force_rescan


class StructuralCollectorError(RuntimeError):
    """Falha estrutural que exige encerrar a etapa com checkpoint preservado."""


class CatalogState(str, Enum):
    HUB_CARREGANDO = "HUB_CARREGANDO"
    SESSAO_EXPIRADA = "SESSAO_EXPIRADA"
    PAGINA_INCORRETA = "PAGINA_INCORRETA"
    CATALOGO_INICIALIZANDO = "CATALOGO_INICIALIZANDO"
    CATALOGO_DISPONIVEL = "CATALOGO_DISPONIVEL"
    CATALOGO_VAZIO = "CATALOGO_VAZIO"
    ERRO_CATALOGO = "ERRO_CATALOGO"


@dataclass(frozen=True)
class CatalogSignals:
    url: str
    ready_state: str = ""
    product_count: int = 0
    login_visible: bool = False
    loader_visible: bool = False
    empty_visible: bool = False
    error_visible: bool = False
    catalog_structure_visible: bool = False


@dataclass(frozen=True)
class CatalogSnapshot:
    state: CatalogState
    reason: str
    url: str
    product_count: int = 0


@dataclass(frozen=True)
class ScrollMetrics:
    before_window_y: float
    after_window_y: float
    before_document_height: float
    after_document_height: float
    internal_containers_moved: int = 0

    @property
    def progressed(self) -> bool:
        return (
            self.after_window_y > self.before_window_y
            or self.after_document_height > self.before_document_height
            or self.internal_containers_moved > 0
        )


@dataclass
class CollectedProduct:
    index: int
    source_url: str
    affiliate_url: str | None
    title: str | None
    description: str | None
    image_url: str | None
    image_path: str | None
    product_id: str | None = None
    collected_at: str | None = None
    status: str = "COLETADO"


@dataclass
class CollectionOutcome:
    product: CollectedProduct | None
    status: str
    error_code: str | None = None
    message: str | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(message: str, log_file: Path | None = None, level: str = "INFO") -> None:
    """Escreve uma mensagem estruturada no console e no arquivo de log."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    prefix = "" if level == "INFO" else f"[{level}] "
    line = f"[{timestamp}] {prefix}{message}"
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


def canonicalize_product_url(url: str) -> str:
    """Normaliza uma URL de produto para checkpoint e deduplicação."""
    absolute = urljoin("https://www.mercadolivre.com.br", (url or "").strip())
    parsed = urlparse(absolute)
    host = (parsed.hostname or "").lower()
    if host == "mercadolivre.com.br":
        host = "www.mercadolivre.com.br"
    path = re.sub(r"/{2,}", "/", parsed.path).rstrip("/") or "/"
    return urlunparse(("https", host, path, "", "", ""))


def is_product_url(url: str) -> bool:
    try:
        parsed = urlparse(urljoin("https://www.mercadolivre.com.br", url))
        if (parsed.hostname or "").lower() not in {
            "www.mercadolivre.com.br",
            "mercadolivre.com.br",
        }:
            return False
        path = parsed.path.lower()
        return "/p/mlb" in path or bool(re.search(r"(?:^|[-/])mlb-?\d+", path, re.I))
    except (TypeError, ValueError):
        return False


def extract_product_id(url: str) -> str | None:
    match = re.search(r"(?:^|[-/])(MLB-?\d+)", urlparse(url).path, re.I)
    return match.group(1).replace("-", "").upper() if match else None


def unique_urls(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value:
            continue
        normalized = canonicalize_product_url(str(value))
        if is_product_url(normalized) and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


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
    """Extrai a primeira URL de produto válida de uma estrutura de card."""
    try:
        links = card.locator("a[href]")
        for i in range(await links.count()):
            href = await links.nth(i).get_attribute("href")
            if href and is_product_url(href):
                return canonicalize_product_url(href)
    except Exception:
        return None
    return None


async def discover_product_links(page) -> list[str]:
    """Descobre URLs de produto presentes no DOM, mantendo a ordem visual."""
    selectors = [
        "a[href*='/p/MLB' i]",
        "a[href*='-MLB' i]",
        "a[href*='/MLB' i]",
        "a[href]",  # fallback estrutural; is_product_url elimina outros links.
    ]
    found: list[str] = []
    seen: set[str] = set()
    for selector in selectors:
        try:
            locator = page.locator(selector)
            count = await locator.count()
        except Exception:
            continue
        for i in range(count):
            try:
                href = await locator.nth(i).get_attribute("href")
                if not href or not is_product_url(href):
                    continue
                normalized = canonicalize_product_url(href)
                if normalized not in seen:
                    seen.add(normalized)
                    found.append(normalized)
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
        f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] 'Compartilhar' candidatos no topo: {len(unique)}",
        log_file=log_file,
    )

    for n, (y, x, _, label) in enumerate(unique, 1):
        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Compartilhar candidato {n}: "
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
                f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Falha no clique do candidato "
                f"{attempt}: {type(exc).__name__}: {exc}",
                log_file=log_file,
            )
            continue

        deadline = asyncio.get_running_loop().time() + 5
        while asyncio.get_running_loop().time() < deadline:
            if await modal_open():
                log(
                    f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Modal 'Gerar link / ID de produto': ABERTO",
                    log_file=log_file,
                )
                break
            await page.wait_for_timeout(250)
        else:
            log(
                f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Candidato {attempt}: modal não abriu.",
                log_file=log_file,
            )
            await close_overlay()
            continue

        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            value = await read_link()
            if value:
                log(
                    f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Campo 'Link do produto': ENCONTRADO",
                    log_file=log_file,
                )
                log(
                    f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Link afiliado capturado: {value}",
                    log_file=log_file,
                )
                return value
            await page.wait_for_timeout(400)

        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Modal abriu, mas nenhum meli.la "
            f"foi encontrado no candidato {attempt}.",
            log_file=log_file,
        )
        await close_overlay()

    log(
        f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] LINK AFILIADO NÃO CAPTURADO.",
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
                        f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem HTTP {response.status}",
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
                f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem inválida: "
                f"{type(exc).__name__}: {exc}",
                log_file=log_file,
            )
            return False

        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem baixada: "
            f"{width}x{height}px",
            log_file=log_file,
        )

        if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
            log(
                f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem rejeitada: "
                f"{width}x{height}px < "
                f"{MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT}px",
                log_file=log_file,
            )
            path.unlink(missing_ok=True)
            return False

        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem ACEITA para Pinterest.",
            log_file=log_file,
        )
        return True

    except Exception as exc:
        path.unlink(missing_ok=True)
        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Erro no download da imagem: "
            f"{type(exc).__name__}: {exc}",
            log_file=log_file,
        )
        return False



def atomic_write_json(path: Path, payload: Any) -> None:
    """Grava JSON por arquivo temporário para evitar truncamento em interrupções."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


def validate_session_file(path: Path = SESSION_FILE) -> None:
    if not path.exists():
        raise RuntimeError(
            f"Sessão do Mercado Livre não encontrada: {path}. "
            "Execute primeiro os scripts 01 e 02 de autenticação."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Arquivo de sessão inválido: {path}: {exc}") from exc
    if not isinstance(data, dict) or not {"cookies", "origins"}.intersection(data):
        raise RuntimeError(f"Formato de sessão Playwright inválido: {path}")


def products_file_for_reading() -> Path:
    if PRODUCTS_FILE.exists():
        return PRODUCTS_FILE
    return LEGACY_PRODUCTS_FILE if LEGACY_PRODUCTS_FILE.exists() else PRODUCTS_FILE


def load_products(path: Path | None = None) -> list[CollectedProduct]:
    """Carrega o estoque sem permitir que um item inválido apague os demais."""
    source = path or products_file_for_reading()
    if not source.exists():
        return []
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Estoque inválido; o arquivo foi preservado sem alterações: {source}: {exc}"
        ) from exc
    if not isinstance(raw, list):
        raise RuntimeError(f"Estoque precisa ser uma lista JSON: {source}")

    products: list[CollectedProduct] = []
    seen: set[str] = set()
    allowed = set(CollectedProduct.__dataclass_fields__)
    for position, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise RuntimeError(
                f"Produto inválido na posição {position}; estoque preservado: {source}"
            )
        try:
            record = CollectedProduct(**{key: value for key, value in item.items() if key in allowed})
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Produto inválido na posição {position}; estoque preservado: {source}: {exc}"
            ) from exc
        record.source_url = canonicalize_product_url(record.source_url)
        if not is_product_url(record.source_url):
            raise RuntimeError(
                f"URL de produto inválida na posição {position}; estoque preservado: {source}"
            )
        record.product_id = record.product_id or extract_product_id(record.source_url)
        if record.source_url in seen:
            continue
        seen.add(record.source_url)
        products.append(record)
    return products


def save_products(products: list[CollectedProduct], path: Path = PRODUCTS_FILE) -> None:
    atomic_write_json(path, [asdict(product) for product in products])


def default_checkpoint() -> dict[str, Any]:
    return {
        "version": 2,
        "collector_version": COLLECTOR_VERSION,
        "completed_urls": [],
        "discarded_urls": [],
        "retryable_errors": {},
        "in_progress_url": None,
        "catalog_seen_urls": [],
        "catalog_products_scanned": 0,
        "start_offset_urls": [],
        "last_product_url": None,
        "scroll_y": 0,
        "catalog_complete": False,
        "catalog_completed_at": None,
        # Compatibilidade de leitura com checkpoints V12/V13.
        "seen_urls": [],
    }


def load_checkpoint(product_urls: set[str] | None = None) -> dict[str, Any]:
    checkpoint = default_checkpoint()
    if CHECKPOINT_FILE.exists():
        try:
            loaded = json.loads(CHECKPOINT_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Checkpoint inválido; arquivo preservado: {CHECKPOINT_FILE}: {exc}"
            ) from exc
        if not isinstance(loaded, dict):
            raise RuntimeError(f"Checkpoint precisa ser um objeto JSON: {CHECKPOINT_FILE}")
        checkpoint.update(loaded)

    product_urls = {canonicalize_product_url(url) for url in (product_urls or set())}
    legacy_seen = unique_urls(list(checkpoint.get("seen_urls") or []))
    completed = unique_urls(list(checkpoint.get("completed_urls") or []) + list(product_urls))
    discarded = unique_urls(list(checkpoint.get("discarded_urls") or []))
    raw_retryable = checkpoint.get("retryable_errors") or {}
    retryable: dict[str, dict[str, Any]] = {}
    if isinstance(raw_retryable, dict):
        for raw_url, details in raw_retryable.items():
            normalized = canonicalize_product_url(str(raw_url))
            if is_product_url(normalized):
                retryable[normalized] = details if isinstance(details, dict) else {
                    "attempts": 0,
                    "error_code": "UNKNOWN",
                    "message": str(details),
                    "updated_at": utc_now(),
                }

    # URLs antigas sem produto persistido são incertas e devem ser tentadas de
    # novo, em vez de desaparecerem para sempre após uma interrupção.
    for url in legacy_seen:
        if url not in completed and url not in discarded:
            retryable.setdefault(url, {
                "attempts": 0,
                "error_code": "LEGACY_UNVERIFIED",
                "message": "URL de checkpoint antigo sem produto persistido.",
                "updated_at": utc_now(),
            })
    for resolved_url in completed + discarded:
        retryable.pop(resolved_url, None)

    in_progress = checkpoint.get("in_progress_url")
    if in_progress:
        in_progress = canonicalize_product_url(str(in_progress))
        if in_progress not in completed and in_progress not in discarded:
            entry = retryable.setdefault(in_progress, {})
            entry.update({
                "attempts": int(entry.get("attempts", 0)),
                "error_code": "INTERRUPTED",
                "message": "Execução anterior interrompida durante este produto.",
                "updated_at": utc_now(),
            })
        in_progress = None

    checkpoint.update({
        "version": 2,
        "collector_version": COLLECTOR_VERSION,
        "completed_urls": completed,
        "discarded_urls": discarded,
        "retryable_errors": retryable,
        "in_progress_url": in_progress,
        "catalog_seen_urls": unique_urls(list(checkpoint.get("catalog_seen_urls") or [])),
        "start_offset_urls": unique_urls(list(checkpoint.get("start_offset_urls") or [])),
    })
    checkpoint["catalog_products_scanned"] = len(checkpoint["catalog_seen_urls"])
    return checkpoint


def save_checkpoint(
    checkpoint: dict[str, Any],
    last_product_url: str | None = None,
    scroll_y: float | None = None,
) -> None:
    if last_product_url is not None:
        checkpoint["last_product_url"] = canonicalize_product_url(last_product_url)
    if scroll_y is not None:
        checkpoint["scroll_y"] = int(scroll_y)

    checkpoint["completed_urls"] = unique_urls(list(checkpoint.get("completed_urls") or []))
    checkpoint["discarded_urls"] = unique_urls(list(checkpoint.get("discarded_urls") or []))
    checkpoint["catalog_seen_urls"] = unique_urls(list(checkpoint.get("catalog_seen_urls") or []))
    checkpoint["start_offset_urls"] = unique_urls(list(checkpoint.get("start_offset_urls") or []))
    checkpoint["catalog_products_scanned"] = len(checkpoint["catalog_seen_urls"])
    checkpoint["collector_version"] = COLLECTOR_VERSION
    checkpoint["version"] = 2
    checkpoint["seen_urls"] = unique_urls(
        checkpoint["completed_urls"] + checkpoint["discarded_urls"]
    )
    atomic_write_json(CHECKPOINT_FILE, checkpoint)


async def save_page_checkpoint(
    page,
    checkpoint: dict[str, Any],
    last_product_url: str | None = None,
) -> None:
    try:
        scroll_y = await page.evaluate("window.scrollY")
    except Exception:
        scroll_y = checkpoint.get("scroll_y", 0)
    save_checkpoint(checkpoint, last_product_url=last_product_url, scroll_y=scroll_y)


def mark_in_progress(checkpoint: dict[str, Any], url: str) -> None:
    checkpoint["in_progress_url"] = canonicalize_product_url(url)
    save_checkpoint(checkpoint, last_product_url=url)


def mark_completed(checkpoint: dict[str, Any], url: str) -> None:
    url = canonicalize_product_url(url)
    if url not in checkpoint["completed_urls"]:
        checkpoint["completed_urls"].append(url)
    checkpoint["retryable_errors"].pop(url, None)
    checkpoint["in_progress_url"] = None
    save_checkpoint(checkpoint, last_product_url=url)


def mark_retryable_error(
    checkpoint: dict[str, Any],
    url: str,
    error_code: str,
    message: str,
) -> None:
    url = canonicalize_product_url(url)
    previous = checkpoint["retryable_errors"].get(url, {})
    checkpoint["retryable_errors"][url] = {
        "attempts": int(previous.get("attempts", 0)) + 1,
        "error_code": error_code,
        "message": message,
        "updated_at": utc_now(),
    }
    checkpoint["in_progress_url"] = None
    save_checkpoint(checkpoint, last_product_url=url)


def register_catalog_links(checkpoint: dict[str, Any], links: list[str]) -> int:
    known = set(checkpoint["catalog_seen_urls"])
    new_count = 0
    for url in links:
        if url not in known:
            known.add(url)
            checkpoint["catalog_seen_urls"].append(url)
            new_count += 1
    if new_count:
        save_checkpoint(checkpoint)
    return new_count


def apply_start_offset(links: list[str], checkpoint: dict[str, Any]) -> tuple[list[str], int]:
    """Pula os primeiros N produtos únicos sem recontar cards repetidos."""
    target = max(0, START_FROM_PRODUCT - 1)
    skipped = checkpoint["start_offset_urls"]
    effective_skipped = skipped[:target]
    skipped_set = set(effective_skipped)
    added = 0
    for url in links:
        if len(effective_skipped) >= target:
            break
        if url not in skipped_set:
            skipped.append(url)
            effective_skipped.append(url)
            skipped_set.add(url)
            added += 1
    if added:
        save_checkpoint(checkpoint)
    return [url for url in links if url not in skipped_set], added


def classify_catalog_state(signals: CatalogSignals) -> CatalogSnapshot:
    """Classifica sinais do DOM sem depender de um único seletor ou timeout."""
    url = signals.url or ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()

    if signals.login_visible or any(token in path for token in ("/login", "/auth", "/registration")):
        return CatalogSnapshot(
            CatalogState.SESSAO_EXPIRADA,
            "Tela ou redirecionamento de autenticação detectado.",
            url,
            signals.product_count,
        )
    if host not in {"www.mercadolivre.com.br", "mercadolivre.com.br"} or "/afiliados/hub" not in path:
        state = CatalogState.HUB_CARREGANDO if signals.ready_state != "complete" else CatalogState.PAGINA_INCORRETA
        return CatalogSnapshot(state, "A URL atual não corresponde ao Hub de Afiliados.", url)
    if signals.error_visible:
        return CatalogSnapshot(CatalogState.ERRO_CATALOGO, "Mensagem de erro do catálogo detectada.", url)
    if signals.product_count > 0:
        return CatalogSnapshot(
            CatalogState.CATALOGO_DISPONIVEL,
            f"{signals.product_count} produtos detectados no DOM.",
            url,
            signals.product_count,
        )
    if signals.empty_visible and not signals.loader_visible:
        return CatalogSnapshot(CatalogState.CATALOGO_VAZIO, "Estado vazio explícito detectado.", url)
    if signals.ready_state != "complete":
        return CatalogSnapshot(CatalogState.HUB_CARREGANDO, "Documento ainda está carregando.", url)
    if signals.loader_visible:
        return CatalogSnapshot(CatalogState.CATALOGO_INICIALIZANDO, "Indicador de carregamento visível.", url)
    if signals.catalog_structure_visible:
        return CatalogSnapshot(CatalogState.CATALOGO_INICIALIZANDO, "Estrutura do catálogo existe, ainda sem produtos.", url)
    return CatalogSnapshot(CatalogState.CATALOGO_INICIALIZANDO, "Hub carregado, aguardando estrutura de produtos.", url)


async def any_visible(page, selectors: list[str]) -> bool:
    for selector in selectors:
        try:
            locator = page.locator(selector)
            count = min(await locator.count(), 10)
            for index in range(count):
                if await locator.nth(index).is_visible(timeout=200):
                    return True
        except Exception:
            continue
    return False


async def inspect_catalog_state(page) -> CatalogSnapshot:
    try:
        ready_state = await page.evaluate("document.readyState")
    except Exception:
        ready_state = ""
    links = await discover_product_links(page)
    login_visible = await any_visible(page, [
        "input[type='password']",
        "form[action*='login' i]",
        "text=/iniciar sess[aã]o|entrar na sua conta/i",
    ])
    loader_visible = await any_visible(page, [
        "[role='progressbar']",
        "[aria-busy='true']",
        "text=/carregando|aguarde/i",
    ])
    empty_visible = await any_visible(page, [
        "text=/nenhum produto|não encontramos produtos|nao encontramos produtos/i",
        "text=/catálogo vazio|catalogo vazio/i",
    ])
    error_visible = await any_visible(page, [
        "text=/algo deu errado|não foi possível carregar|nao foi possivel carregar/i",
        "text=/tente novamente mais tarde|erro ao carregar/i",
    ])
    catalog_structure_visible = await any_visible(page, [
        "main",
        "[data-testid*='catalog' i]",
        "[aria-label*='produto' i]",
        "section:has(a[href*='MLB' i])",
    ])
    return classify_catalog_state(CatalogSignals(
        url=page.url or "",
        ready_state=ready_state,
        product_count=len(links),
        login_visible=login_visible,
        loader_visible=loader_visible,
        empty_visible=empty_visible,
        error_visible=error_visible,
        catalog_structure_visible=catalog_structure_visible,
    ))


async def save_catalog_diagnostics(
    page,
    log_file: Path,
    snapshot: CatalogSnapshot,
    reason: str,
) -> None:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    base = LOG_DIR / f"mercado_livre_diagnostico_{stamp}"
    screenshot = base.with_suffix(".png")
    html = base.with_suffix(".html")
    metadata = base.with_suffix(".json")
    try:
        await page.screenshot(path=str(screenshot), full_page=True)
    except Exception as exc:
        log(f"Screenshot de diagnóstico falhou: {exc}", log_file, "ERRO")
    try:
        html.write_text(await page.content(), encoding="utf-8")
    except Exception as exc:
        log(f"HTML de diagnóstico falhou: {exc}", log_file, "ERRO")
    atomic_write_json(metadata, {
        "reason": reason,
        "state": snapshot.state.value,
        "state_reason": snapshot.reason,
        "url": snapshot.url,
        "product_count": snapshot.product_count,
        "created_at": utc_now(),
    })
    log(f"Diagnóstico do catálogo salvo com prefixo: {base}", log_file, "ERRO")


async def wait_for_catalog_ready(
    page,
    log_file: Path,
    timeout_ms: int = CATALOG_READY_TIMEOUT_MS,
    reporter: RuntimeStatusReporter | None = None,
) -> CatalogSnapshot:
    log("Aguardando estado utilizável do Hub de Afiliados...", log_file)
    deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
    last_snapshot = CatalogSnapshot(CatalogState.HUB_CARREGANDO, "Sem leitura inicial.", page.url)
    same_fatal_state = 0
    empty_readings = 0
    polls = 0

    while asyncio.get_running_loop().time() < deadline:
        snapshot = await inspect_catalog_state(page)
        polls += 1
        if reporter is not None:
            reporter.update(
                state="RUNNING",
                phase="CATALOG_STATE",
                catalog_state=snapshot.state.value,
                message=snapshot.reason,
                current_url=snapshot.url,
                products_on_screen=snapshot.product_count,
            )
        if snapshot.state != last_snapshot.state or snapshot.product_count != last_snapshot.product_count:
            log(
                f"Estado do Hub: {snapshot.state.value} | {snapshot.reason} "
                f"| URL={snapshot.url}",
                log_file,
            )
        if snapshot.state == CatalogState.CATALOGO_DISPONIVEL:
            return snapshot
        if snapshot.state == CatalogState.CATALOGO_VAZIO:
            empty_readings += 1
            if empty_readings >= 3:
                return snapshot
        else:
            empty_readings = 0

        if snapshot.state in {
            CatalogState.SESSAO_EXPIRADA,
            CatalogState.PAGINA_INCORRETA,
            CatalogState.ERRO_CATALOGO,
        }:
            same_fatal_state = same_fatal_state + 1 if snapshot.state == last_snapshot.state else 1
            if same_fatal_state >= 2:
                await save_catalog_diagnostics(page, log_file, snapshot, snapshot.reason)
                raise RuntimeError(
                    f"{snapshot.state.value}: {snapshot.reason} URL={snapshot.url}"
                )
        else:
            same_fatal_state = 0

        # Alguns catálogos só inicializam após uma pequena rolagem. O gatilho é
        # periódico e condicionado ao estado, não uma espera fixa como solução.
        if polls % 6 == 0 and snapshot.state == CatalogState.CATALOGO_INICIALIZANDO:
            try:
                await page.mouse.wheel(0, 400)
            except Exception:
                pass

        last_snapshot = snapshot
        await page.wait_for_timeout(STATE_POLL_INTERVAL_MS)

    await save_catalog_diagnostics(page, log_file, last_snapshot, "Timeout de estado do catálogo")
    raise RuntimeError(
        f"Catálogo não ficou utilizável em {timeout_ms // 1000}s. "
        f"Estado={last_snapshot.state.value} | motivo={last_snapshot.reason} "
        f"| URL={last_snapshot.url}"
    )


async def restore_catalog_position(page, checkpoint: dict[str, Any], log_file: Path) -> None:
    scanned = len(checkpoint.get("catalog_seen_urls", []))
    completed = len(checkpoint.get("completed_urls", []))
    last_url = checkpoint.get("last_product_url")
    if not scanned and not completed and not last_url:
        log("Checkpoint: primeira execução, iniciando do topo.", log_file)
        return
    log(
        f"Checkpoint carregado: catálogo={scanned}, concluídos={completed}, "
        f"erros para retry={len(checkpoint.get('retryable_errors', {}))}.",
        log_file,
    )
    if last_url:
        log(f"Último produto registrado: {last_url}", log_file)
    try:
        await page.evaluate("window.scrollTo({top: 0, behavior: 'auto'})")
    except Exception:
        pass
    log(
        "Retomada lógica ativa: URLs concluídas serão ignoradas e a posição "
        "será reconstruída progressivamente.",
        log_file,
    )


async def wait_for_link_growth(
    page,
    previous_links: set[str],
    timeout_ms: int = SCROLL_GROWTH_TIMEOUT_MS,
) -> list[str]:
    deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
    latest: list[str] = []
    while asyncio.get_running_loop().time() < deadline:
        latest = await discover_product_links(page)
        if any(link not in previous_links for link in latest):
            return latest
        snapshot = await inspect_catalog_state(page)
        if snapshot.state in {
            CatalogState.SESSAO_EXPIRADA,
            CatalogState.PAGINA_INCORRETA,
            CatalogState.ERRO_CATALOGO,
        }:
            raise RuntimeError(f"{snapshot.state.value}: {snapshot.reason}")
        if not snapshot.state == CatalogState.CATALOGO_INICIALIZANDO:
            # Continua fazendo polling enquanto a página está estável para dar
            # tempo à resposta de rede, mas sem um sleep único arbitrário.
            pass
        await page.wait_for_timeout(250)
    return latest


async def scroll_catalog(
    page,
    pixels: int = SCROLL_STEP_PIXELS,
    known_links: set[str] | None = None,
) -> tuple[ScrollMetrics, list[str]]:
    """Rola janela/container relevante e aguarda crescimento observável."""
    raw = await page.evaluate(
        """(pixels) => {
            const beforeWindowY = window.scrollY;
            const beforeHeight = document.body ? document.body.scrollHeight : 0;
            const productLink = document.querySelector(
                "a[href*='/p/MLB' i], a[href*='-MLB' i], a[href*='/MLB' i]"
            );
            const candidates = [];
            let current = productLink ? productLink.parentElement : null;
            while (current) {
                try {
                    const style = getComputedStyle(current);
                    if (
                        current.scrollHeight > current.clientHeight + 100 &&
                        ['auto', 'scroll'].includes(style.overflowY)
                    ) candidates.push(current);
                } catch (_) {}
                current = current.parentElement;
            }
            if (!candidates.length) {
                for (const el of document.querySelectorAll('*')) {
                    try {
                        const style = getComputedStyle(el);
                        const rect = el.getBoundingClientRect();
                        if (
                            rect.width > 300 && rect.height > 300 &&
                            el.scrollHeight > el.clientHeight + 100 &&
                            ['auto', 'scroll'].includes(style.overflowY)
                        ) candidates.push(el);
                    } catch (_) {}
                }
            }
            candidates.sort((a, b) =>
                (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight)
            );
            let moved = 0;
            for (const el of candidates.slice(0, 2)) {
                const before = el.scrollTop;
                el.scrollTop = Math.min(before + pixels, el.scrollHeight - el.clientHeight);
                if (el.scrollTop > before) moved += 1;
            }
            window.scrollBy(0, pixels);
            return {
                beforeWindowY,
                afterWindowY: window.scrollY,
                beforeHeight,
                afterHeight: document.body ? document.body.scrollHeight : 0,
                moved,
            };
        }""",
        pixels,
    )
    links = await wait_for_link_growth(page, known_links or set())
    try:
        after_height = await page.evaluate("document.body ? document.body.scrollHeight : 0")
        after_y = await page.evaluate("window.scrollY")
    except Exception:
        after_height = raw["afterHeight"]
        after_y = raw["afterWindowY"]
    metrics = ScrollMetrics(
        before_window_y=float(raw["beforeWindowY"]),
        after_window_y=float(after_y),
        before_document_height=float(raw["beforeHeight"]),
        after_document_height=float(after_height),
        internal_containers_moved=int(raw["moved"]),
    )
    return metrics, links


async def collect_one(
    context,
    product_url: str,
    index: int,
    log_file: Path,
) -> CollectionOutcome:
    page = await context.new_page()
    product_url = canonicalize_product_url(product_url)
    try:
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Produto encontrado no catálogo", log_file)
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] URL: {product_url}", log_file)
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Abrindo produto...", log_file)
        await page.goto(
            product_url,
            wait_until="domcontentloaded",
            timeout=PRODUCT_NAVIGATION_TIMEOUT_MS,
        )
        current_path = urlparse(page.url).path.lower()
        password_visible = await any_visible(page, ["input[type='password']"])
        if password_visible or any(
            token in current_path for token in ("/login", "/auth", "/registration")
        ):
            raise StructuralCollectorError(
                f"SESSAO_EXPIRADA ao abrir produto. URL={page.url}"
            )
        try:
            await page.locator("h1, meta[property='og:title']").first.wait_for(
                state="attached",
                timeout=10_000,
            )
        except Exception:
            # A ausência será classificada abaixo com dados de diagnóstico.
            pass
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Página carregada: {page.url}", log_file)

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
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Título: {title or 'NÃO ENCONTRADO'}", log_file)
        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Descrição: "
            f"{'OK (' + str(len(description)) + ' caracteres)' if description else 'NÃO ENCONTRADA'}",
            log_file,
        )
        if not title:
            return CollectionOutcome(
                product=None,
                status="RETRYABLE_ERROR",
                error_code="ERRO_COLETA",
                message="Título do produto não foi encontrado.",
            )

        image_url, _ = await get_first_image(page)
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem: {'URL encontrada' if image_url else 'NÃO ENCONTRADA'}", log_file=log_file)

        affiliate_url = await get_affiliate_link(page, index, log_file)
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Link do produto: {'ENCONTRADO' if affiliate_url else 'NÃO ENCONTRADO'}", log_file=log_file)

        if not affiliate_url:
            message = "Link afiliado não foi gerado ou validado."
            log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] {message}", log_file, "ERRO")
            return CollectionOutcome(
                product=None,
                status="RETRYABLE_ERROR",
                error_code="ERRO_LINK",
                message=message,
            )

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
                if (
                    src_url
                    and "mlstatic.com" in src_url
                    and candidate["w"] >= MIN_IMAGE_WIDTH
                    and candidate["h"] >= MIN_IMAGE_WIDTH
                    and src_url not in image_candidates
                ):
                    image_candidates.append(src_url)
        except Exception as exc:
            log(
                f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Não foi possível enumerar "
                f"imagens adicionais: {type(exc).__name__}: {exc}",
                log_file=log_file,
            )

        log(
            f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Candidatas de imagem: "
            f"{len(image_candidates)}",
            log_file=log_file,
        )

        product_file_key = extract_product_id(product_url) or hashlib.sha1(
            product_url.encode("utf-8")
        ).hexdigest()[:16]
        for candidate_number, candidate_url in enumerate(image_candidates, 1):
            candidate_path = OUTPUT_DIR / (
                f"{product_file_key}_candidate_{candidate_number}.jpg"
            )

            log(
                f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Testando imagem "
                f"{candidate_number}/{len(image_candidates)}",
                log_file=log_file,
            )

            if await download_image(
                candidate_url,
                candidate_path,
                log_file,
                index,
            ):
                image_path = OUTPUT_DIR / f"{product_file_key}.jpg"
                selected_image_url = candidate_url

                if image_path.exists():
                    image_path.unlink()

                candidate_path.replace(image_path)

                log(
                    f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Imagem final selecionada: "
                    f"{image_path}",
                    log_file=log_file,
                )
                break

        if image_path is None:
            message = (
                "Nenhuma imagem adequada atingiu "
                f"{MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT}px."
            )
            log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] {message}", log_file, "ERRO")
            return CollectionOutcome(
                product=None,
                status="RETRYABLE_ERROR",
                error_code="ERRO_IMAGEM",
                message=message,
            )

        item = CollectedProduct(
            index=index,
            source_url=product_url,
            affiliate_url=affiliate_url,
            title=title,
            description=description,
            image_url=selected_image_url or image_url,
            image_path=str(image_path),
            product_id=extract_product_id(product_url),
            collected_at=utc_now(),
            status="COLETADO",
        )

        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Produto pronto para persistência", log_file)
        log(f"[{index}/{MAX_NEW_PRODUCTS_PER_RUN}] Retornando ao catálogo", log_file)
        return CollectionOutcome(product=item, status="COLLECTED")
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def process_product_url(
    browser_context,
    catalog_page,
    product_url: str,
    products: list[CollectedProduct],
    checkpoint: dict[str, Any],
    log_file: Path,
    reporter: RuntimeStatusReporter | None = None,
) -> bool:
    """Processa e confirma um produto na ordem checkpoint -> estoque -> concluído."""
    product_url = canonicalize_product_url(product_url)
    mark_in_progress(checkpoint, product_url)
    index = len(products) + 1
    if reporter is not None:
        reporter.update(
            state="RUNNING",
            phase="PRODUCT",
            message=f"Coletando produto {index}",
            current_url=product_url,
            last_product_url=checkpoint.get("last_product_url"),
        )
    try:
        outcome = await collect_one(browser_context, product_url, index, log_file)
    except StructuralCollectorError as exc:
        message = f"{type(exc).__name__}: {exc}"
        mark_retryable_error(checkpoint, product_url, "ERRO_NAVEGACAO", message)
        if reporter is not None:
            reporter.update(last_error=message, message="Falha estrutural na coleta.")
        log(f"Falha estrutural durante produto: {message}", log_file, "ERRO")
        raise
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        mark_retryable_error(checkpoint, product_url, "ERRO_NAVEGACAO", message)
        if reporter is not None:
            reporter.update(last_error=message, message="Produto registrado para retry.")
        log(
            f"Produto {product_url} registrado para retry: {message}",
            log_file,
            "ERRO",
        )
        if catalog_page.is_closed():
            raise RuntimeError("Navegador ou página do catálogo foi fechado.") from exc
        return False

    if outcome.product is None:
        mark_retryable_error(
            checkpoint,
            product_url,
            outcome.error_code or "ERRO_COLETA",
            outcome.message or "Produto não pôde ser coletado.",
        )
        if reporter is not None:
            reporter.update(
                last_error=f"{outcome.error_code}: {outcome.message}",
                message="Produto mantido para retry.",
            )
        log(
            f"Produto mantido para retry: {product_url} | "
            f"{outcome.error_code}: {outcome.message}",
            log_file,
            "ERRO",
        )
        return False

    products.append(outcome.product)
    try:
        # O estoque é confirmado antes de completed_urls. Se houver interrupção
        # entre os dois passos, load_checkpoint reconcilia pela source_url.
        save_products(products)
    except Exception:
        products.pop()
        raise
    mark_completed(checkpoint, product_url)
    await save_page_checkpoint(catalog_page, checkpoint, last_product_url=product_url)
    if reporter is not None:
        reporter.update(
            phase="PRODUCT_SAVED",
            message="Produto persistido com sucesso.",
            current_url=None,
            last_product_url=product_url,
            total_products=len(products),
            last_error=None,
        )
    log(
        f"Produto persistido atomicamente: {len(products)} acumulados | {product_url}",
        log_file,
    )
    return True


async def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"coleta_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.log"
    reporter = RuntimeStatusReporter("collector")
    reporter.update(
        state="STARTING",
        phase="PREFLIGHT",
        message="Validando configuração e sessão.",
        max_new_products=MAX_NEW_PRODUCTS_PER_RUN,
        max_attempts=MAX_PRODUCT_ATTEMPTS_PER_RUN,
        start_from_product=START_FROM_PRODUCT,
        max_empty_scrolls=MAX_EMPTY_SCROLLS,
        headless=HEADLESS,
        force_rescan=FORCE_RESCAN_COMPLETED_CATALOG,
        new_products=0,
        attempts=0,
        scrolls=0,
        last_error=None,
    )

    log("=" * 64, log_file)
    log("INÍCIO DO TESTE DE COLETA", log_file)
    log(f"Versão: {COLLECTOR_VERSION}", log_file)
    log(
        "Configuração: "
        f"headless={HEADLESS} | meta_novos={MAX_NEW_PRODUCTS_PER_RUN} | "
        f"máx_tentativas={MAX_PRODUCT_ATTEMPTS_PER_RUN} | "
        f"início={START_FROM_PRODUCT} | scroll={SCROLL_STEP_PIXELS}px | "
        f"máx_sem_novidades={MAX_EMPTY_SCROLLS}",
        log_file,
    )
    log(f"Checkpoint: {CHECKPOINT_FILE}", log_file)
    log(f"Estoque: {PRODUCTS_FILE}", log_file)

    validate_session_file()
    log(f"Arquivo de sessão validado: {SESSION_FILE}", log_file)

    products = load_products()
    initial_count = len(products)
    existing_urls = {product.source_url for product in products}
    checkpoint = load_checkpoint(existing_urls)
    save_checkpoint(checkpoint)

    if LEGACY_PRODUCTS_FILE.exists() and not PRODUCTS_FILE.exists():
        save_products(products)
        log(
            f"Estoque legado migrado de {LEGACY_PRODUCTS_FILE.name} "
            f"para {PRODUCTS_FILE.name}.",
            log_file,
        )

    log(
        f"Retomada: {initial_count} produtos persistidos | "
        f"{len(checkpoint['completed_urls'])} concluídos | "
        f"{len(checkpoint['retryable_errors'])} aguardando retry.",
        log_file,
    )
    reporter.update(
        state="STARTING",
        phase="OPENING_BROWSER",
        message="Abrindo o Hub de Afiliados.",
        total_products=initial_count,
        completed_urls=len(checkpoint["completed_urls"]),
        retryable_errors=len(checkpoint["retryable_errors"]),
        last_product_url=checkpoint.get("last_product_url"),
        catalog_complete=bool(checkpoint.get("catalog_complete")),
    )

    new_count = 0
    attempt_count = 0
    duplicate_urls: set[str] = set()
    scroll_count = 0
    no_new_rounds = 0
    attempted_this_run: set[str] = set()
    finish_reason = "META_ATINGIDA"

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=HEADLESS)
        browser_context = await browser.new_context(
            storage_state=str(SESSION_FILE),
            viewport={"width": 1440, "height": 900},
            locale="pt-BR",
        )
        try:
            page = await browser_context.new_page()
            log("Abrindo Hub de Afiliados...", log_file)
            await page.goto(
                CATALOG_URL,
                wait_until="domcontentloaded",
                timeout=CATALOG_READY_TIMEOUT_MS,
            )
            catalog_snapshot = await wait_for_catalog_ready(
                page,
                log_file,
                reporter=reporter,
            )
            log(
                f"Hub detectado: {catalog_snapshot.state.value} | "
                f"produtos={catalog_snapshot.product_count}",
                log_file,
            )
            await restore_catalog_position(page, checkpoint, log_file)
            if FORCE_RESCAN_COMPLETED_CATALOG:
                checkpoint["catalog_complete"] = False
                checkpoint["catalog_completed_at"] = None
                save_checkpoint(checkpoint)

            # Erros de execuções anteriores são reprocessados diretamente pela
            # URL, uma vez por execução, sem obrigar uma varredura completa.
            retry_urls = [
                url for url in checkpoint["retryable_errors"]
                if url not in checkpoint["completed_urls"]
                and url not in checkpoint["discarded_urls"]
            ]
            if retry_urls:
                log(f"Retomando {len(retry_urls)} produtos com erro/interrupção.", log_file)
            for url in retry_urls:
                if (
                    new_count >= MAX_NEW_PRODUCTS_PER_RUN
                    or attempt_count >= MAX_PRODUCT_ATTEMPTS_PER_RUN
                ):
                    break
                attempted_this_run.add(url)
                attempt_count += 1
                if await process_product_url(
                    browser_context,
                    page,
                    url,
                    products,
                    checkpoint,
                    log_file,
                    reporter,
                ):
                    new_count += 1
                reporter.update(
                    new_products=new_count,
                    attempts=attempt_count,
                    total_products=len(products),
                    retryable_errors=len(checkpoint["retryable_errors"]),
                )
                await page.bring_to_front()

            catalog_already_complete = (
                checkpoint.get("catalog_complete", False)
                and not FORCE_RESCAN_COMPLETED_CATALOG
            )
            if catalog_already_complete:
                finish_reason = "CATALOGO_JA_CONCLUIDO"
                log(
                    "Checkpoint informa catálogo concluído. Varredura integral "
                    "dispensada; use FORCE_RESCAN_COMPLETED_CATALOG para revisar.",
                    log_file,
                )
            elif catalog_snapshot.state == CatalogState.CATALOGO_VAZIO:
                finish_reason = "CATALOGO_VAZIO"
                checkpoint["catalog_complete"] = True
                checkpoint["catalog_completed_at"] = utc_now()
                save_checkpoint(checkpoint)
            else:
                while (
                    new_count < MAX_NEW_PRODUCTS_PER_RUN
                    and attempt_count < MAX_PRODUCT_ATTEMPTS_PER_RUN
                    and no_new_rounds < MAX_EMPTY_SCROLLS
                ):
                    links = await discover_product_links(page)
                    newly_scanned = register_catalog_links(checkpoint, links)
                    eligible_links, skipped_added = apply_start_offset(links, checkpoint)
                    if skipped_added:
                        log(
                            f"Ponto inicial: {len(checkpoint['start_offset_urls'])}/"
                            f"{max(0, START_FROM_PRODUCT - 1)} URLs únicas puladas.",
                            log_file,
                        )

                    processed = set(checkpoint["completed_urls"]) | set(
                        checkpoint["discarded_urls"]
                    )
                    new_links = [
                        link for link in eligible_links
                        if link not in processed and link not in attempted_this_run
                    ]
                    round_duplicates = [
                        link for link in eligible_links if link not in new_links
                    ]
                    duplicate_urls.update(round_duplicates)
                    log(
                        f"Produtos na tela: {len(links)} | novos no catálogo: "
                        f"{newly_scanned} | elegíveis: {len(new_links)} | "
                        f"duplicados/decididos: {len(round_duplicates)} | "
                        f"coletados nesta execução: {new_count}/"
                        f"{MAX_NEW_PRODUCTS_PER_RUN}",
                        log_file,
                    )
                    reporter.update(
                        state="RUNNING",
                        phase="CATALOG_SCAN",
                        message=f"{len(new_links)} produtos elegíveis na tela.",
                        products_on_screen=len(links),
                        catalog_scanned=len(checkpoint["catalog_seen_urls"]),
                        completed_urls=len(checkpoint["completed_urls"]),
                        retryable_errors=len(checkpoint["retryable_errors"]),
                        new_products=new_count,
                        attempts=attempt_count,
                        duplicate_products=len(duplicate_urls),
                    )

                    if new_links:
                        no_new_rounds = 0
                        for link in new_links:
                            if (
                                new_count >= MAX_NEW_PRODUCTS_PER_RUN
                                or attempt_count >= MAX_PRODUCT_ATTEMPTS_PER_RUN
                            ):
                                break
                            attempted_this_run.add(link)
                            attempt_count += 1
                            if await process_product_url(
                                browser_context,
                                page,
                                link,
                                products,
                                checkpoint,
                                log_file,
                                reporter,
                            ):
                                new_count += 1
                            reporter.update(
                                new_products=new_count,
                                attempts=attempt_count,
                                total_products=len(products),
                                retryable_errors=len(checkpoint["retryable_errors"]),
                            )
                            await page.bring_to_front()
                        await save_page_checkpoint(page, checkpoint)
                        continue

                    scroll_count += 1
                    before_links = set(links)
                    metrics, links_after_scroll = await scroll_catalog(
                        page,
                        pixels=SCROLL_STEP_PIXELS,
                        known_links=before_links,
                    )
                    register_catalog_links(checkpoint, links_after_scroll)
                    eligible_after, skipped_after = apply_start_offset(
                        links_after_scroll,
                        checkpoint,
                    )
                    if skipped_after:
                        log(
                            f"Ponto inicial atualizado após scroll: "
                            f"{len(checkpoint['start_offset_urls'])}/"
                            f"{max(0, START_FROM_PRODUCT - 1)}.",
                            log_file,
                        )
                    processed = set(checkpoint["completed_urls"]) | set(
                        checkpoint["discarded_urls"]
                    )
                    discovered_after = [
                        link for link in eligible_after
                        if link not in processed and link not in attempted_this_run
                    ]
                    if discovered_after or metrics.progressed:
                        no_new_rounds = 0
                    else:
                        no_new_rounds += 1

                    log(
                        f"Scroll #{scroll_count} | janela "
                        f"{metrics.before_window_y:.0f}->{metrics.after_window_y:.0f} | "
                        f"altura {metrics.before_document_height:.0f}->"
                        f"{metrics.after_document_height:.0f} | "
                        f"containers movidos={metrics.internal_containers_moved} | "
                        f"novos após scroll={len(discovered_after)} | "
                        f"sem novidades={no_new_rounds}/{MAX_EMPTY_SCROLLS}",
                        log_file,
                    )
                    reporter.update(
                        state="RUNNING",
                        phase="SCROLL",
                        message=f"Scroll {scroll_count}; aguardando novos produtos.",
                        scrolls=scroll_count,
                        empty_scrolls=no_new_rounds,
                        products_on_screen=len(links_after_scroll),
                        catalog_scanned=len(checkpoint["catalog_seen_urls"]),
                        new_products=new_count,
                        attempts=attempt_count,
                    )
                    await save_page_checkpoint(page, checkpoint)

                if no_new_rounds >= MAX_EMPTY_SCROLLS:
                    finish_reason = "CATALOGO_SEM_CRESCIMENTO"
                    checkpoint["catalog_complete"] = True
                    checkpoint["catalog_completed_at"] = utc_now()
                    save_checkpoint(checkpoint)
                elif attempt_count >= MAX_PRODUCT_ATTEMPTS_PER_RUN:
                    finish_reason = "LIMITE_DE_PROCESSAMENTO_ATINGIDO"
                else:
                    finish_reason = "META_ATINGIDA"

            log("=" * 64, log_file)
            log("RESUMO DA COLETA", log_file)
            log(f"Motivo do encerramento: {finish_reason}", log_file)
            log(
                f"Produtos acumulados: {len(products)} | novos nesta execução: "
                f"{new_count}",
                log_file,
            )
            log(f"Produtos tentados nesta execução: {attempt_count}", log_file)
            log(f"Produtos duplicados/decididos ignorados: {len(duplicate_urls)}", log_file)
            log(f"Produtos aguardando retry: {len(checkpoint['retryable_errors'])}", log_file)
            log(f"Scrolls executados: {scroll_count}", log_file)
            log(f"Checkpoint final: {CHECKPOINT_FILE}", log_file)
            log(f"Estoque final: {PRODUCTS_FILE}", log_file)
            log(f"Log: {log_file}", log_file)
            reporter.update(
                state="COMPLETED",
                phase="FINISHED",
                message=f"Coleta encerrada: {finish_reason}.",
                finish_reason=finish_reason,
                current_url=None,
                total_products=len(products),
                new_products=new_count,
                attempts=attempt_count,
                duplicate_products=len(duplicate_urls),
                retryable_errors=len(checkpoint["retryable_errors"]),
                scrolls=scroll_count,
                last_product_url=checkpoint.get("last_product_url"),
                catalog_complete=bool(checkpoint.get("catalog_complete")),
            )
        finally:
            try:
                await browser_context.close()
            except Exception:
                pass
            try:
                await browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    configure_from_arguments(parse_arguments())
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        RuntimeStatusReporter("collector").update(
            state="STOPPED",
            phase="INTERRUPTED",
            message="Coleta interrompida pelo usuário; checkpoint preservado.",
        )
        print("\n[AVISO] Coleta interrompida pelo usuário; checkpoint preservado.")
    except Exception as exc:
        error_message = f"{type(exc).__name__}: {exc}"
        RuntimeStatusReporter("collector").update(
            state="ERROR",
            phase="FAILED",
            message="Coleta encerrada com segurança.",
            last_error=error_message,
        )
        print(f"\n[ERRO] Coleta encerrada com segurança: {error_message}")
        raise
