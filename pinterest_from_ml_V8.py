from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image
from urllib.parse import urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
COLLECTED_JSON = DATA_DIR / "collected" / "coleta_teste.json"
DB_PATH = DATA_DIR / "pinterest_queue.db"
BROWSER_DIR = DATA_DIR / "pinterest_browser"
LOG_DIR = DATA_DIR / "logs"
SCRIPT_VERSION = "PINTEST-2026-08-24-STATIC-TAGS-V8"

# ============================================================
# TAGS PADRÃO
# Aplicadas a todos os Pins. Alterar somente esta lista para
# mudar a estratégia de tags sem modificar o fluxo do Pinterest.
# ============================================================
DEFAULT_PIN_TAGS = [
    "Ofertas",
    "Achadinhos",
    "Compras Online",
    "Promoções",
    "Produtos em Oferta",
    "Dicas de Compras",
]
MIN_IMAGE_WIDTH = 200
MIN_IMAGE_HEIGHT = 300

STATUS_READY = "READY"
STATUS_STARTING = "STARTING"
STATUS_IMAGE_LOADED = "IMAGE_LOADED"
STATUS_FIELDS_VALIDATED = "FIELDS_VALIDATED"
STATUS_DRAFT_SAVED = "DRAFT_SAVED"
STATUS_DONE = "DONE"
STATUS_RETRY = "RETRY"
STATUS_SKIPPED = "SKIPPED"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_key TEXT NOT NULL UNIQUE,
            source_url TEXT,
            affiliate_url TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            image_path TEXT NOT NULL,
            image_sha256 TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'READY',
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            saved_at TEXT
        )
    """)
    conn.commit()
    return conn

def load_collected():
    if not COLLECTED_JSON.exists():
        raise FileNotFoundError(
            f"Arquivo não encontrado: {COLLECTED_JSON}\n"
            "Execute primeiro a coleta do Mercado Livre."
        )

    data = json.loads(COLLECTED_JSON.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("coleta_teste.json precisa conter uma lista.")

    return data

def resolve_image(raw: str) -> Path:
    p = Path(raw)

    candidates = []
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.extend([
            ROOT / p,
            ROOT.parent / p,
            Path.cwd() / p,
        ])

    for candidate in candidates:
        candidate = candidate.resolve()
        if candidate.exists():
            return candidate

    raise FileNotFoundError(f"Imagem coletada não encontrada: {raw}")

def validate_collected(item, index: int):
    required = ["source_url", "affiliate_url", "title", "image_path"]
    missing = [x for x in required if not item.get(x)]
    if missing:
        raise ValueError(
            f"Produto {index}: campos ausentes no JSON: {', '.join(missing)}"
        )

    affiliate = str(item["affiliate_url"]).strip()
    parsed = urlparse(affiliate)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Produto {index}: affiliate_url inválida: {affiliate}")

    image = resolve_image(str(item["image_path"]))

    title = str(item["title"]).strip()
    description = str(item.get("description") or "").strip()

    return {
        "product_key": f"{index:06d}:{item['source_url']}",
        "source_url": str(item["source_url"]).strip(),
        "affiliate_url": affiliate,
        "title": title[:100],
        "description": description[:800],
        "image_path": str(image),
        "image_sha256": sha256_file(image),
    }

def import_queue(conn, items):
    for index, item in enumerate(items, start=1):
        record = validate_collected(item, index)

        existing = conn.execute(
            "SELECT * FROM pins WHERE product_key=?",
            (record["product_key"],)
        ).fetchone()

        if existing:
            # Nunca substitui silenciosamente um item já processado.
            continue

        ts = now()
        conn.execute("""
            INSERT INTO pins (
                product_key, source_url, affiliate_url, title, description,
                image_path, image_sha256, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            record["product_key"],
            record["source_url"],
            record["affiliate_url"],
            record["title"],
            record["description"],
            record["image_path"],
            record["image_sha256"],
            STATUS_READY,
            ts,
            ts,
        ))

    conn.commit()

def next_item(conn):
    return conn.execute("""
        SELECT * FROM pins
        WHERE status = 'READY'
        ORDER BY id
        LIMIT 1
    """).fetchone()

def set_status(conn, pin_id, status, error=None, saved_at=None):
    conn.execute("""
        UPDATE pins
        SET status=?,
            last_error=?,
            saved_at=COALESCE(?, saved_at),
            updated_at=?
        WHERE id=?
    """, (status, error, saved_at, now(), pin_id))
    conn.commit()

def get_text_locator(page, text: str):
    return page.get_by_text(text, exact=True).first

async def _visible_click(page, loc, description, timeout=8000):
    """Clica somente se o locator realmente estiver visível e habilitado."""
    try:
        await loc.wait_for(state="visible", timeout=timeout)
        if not await loc.is_enabled():
            raise RuntimeError(f"{description} encontrado, mas está desabilitado.")
        await loc.click()
        logging.info("Clique realizado: %s", description)
        return True
    except Exception:
        return False


async def _diagnose_pinterest(page, reason: str):
    """Salva evidências do DOM quando um seletor não é encontrado."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    screenshot = LOG_DIR / f"pinterest_diagnostico_{stamp}.png"
    html = LOG_DIR / f"pinterest_diagnostico_{stamp}.html"

    try:
        await page.screenshot(path=str(screenshot), full_page=True)
    except Exception:
        screenshot = None

    try:
        await html.write_text(await page.content(), encoding="utf-8")
    except Exception:
        html = None

    try:
        buttons = await page.locator("button").all_inner_texts()
    except Exception:
        buttons = []

    try:
        links = await page.locator("a").all_inner_texts()
    except Exception:
        links = []

    logging.error("DIAGNÓSTICO PINTEREST: %s", reason)
    logging.error("URL atual: %s", page.url)
    logging.error("Título: %s", await page.title())
    logging.error("Botões visíveis/textos: %s", [x.strip() for x in buttons if x.strip()][:80])
    logging.error("Links/textos: %s", [x.strip() for x in links if x.strip()][:80])
    if screenshot:
        logging.error("Screenshot: %s", screenshot)
    if html:
        logging.error("HTML: %s", html)


async def click_create_pin(page):
    """
    Localiza o menu Criar de forma tolerante à variação do DOM do Pinterest.

    Para conta Business, o fluxo oficial é:
    Criar -> Criar Pin.
    """

    # Primeiro garantimos que estamos em uma página estável do Pinterest.
    if "pinterest.com" not in page.url:
        await page.goto("https://www.pinterest.com/", wait_until="domcontentloaded")

    # Estratégia 1: elemento com role/menu/button e texto Criar.
    create_candidates = [
        page.get_by_role("button", name=re.compile(r"^Criar$", re.I)).first,
        page.get_by_role("link", name=re.compile(r"^Criar$", re.I)).first,
        page.get_by_text(re.compile(r"^Criar$", re.I)).first,
    ]

    clicked = False
    for candidate in create_candidates:
        if await _visible_click(page, candidate, "menu Criar", timeout=5000):
            clicked = True
            break

    # Estratégia 2: localizar qualquer elemento visível cujo texto seja
    # exatamente Criar, evitando depender do tipo do elemento.
    if not clicked:
        candidates = page.locator("text=/^Criar$/i")
        count = await candidates.count()
        for i in range(count):
            candidate = candidates.nth(i)
            if await _visible_click(page, candidate, f"menu Criar (DOM #{i})", timeout=2500):
                clicked = True
                break

    if not clicked:
        await _diagnose_pinterest(page, "Não foi possível localizar o menu 'Criar'.")
        raise RuntimeError(
            "Pinterest: menu 'Criar' não localizado. "
            "Veja o screenshot/HTML em data/logs para identificar a UI real."
        )

    # Depois de abrir Criar, o Pinterest pode apresentar "Criar Pin"
    # como botão, link ou item de menu.
    pin_candidates = [
        page.get_by_role("button", name=re.compile(r"^Criar Pin$", re.I)).first,
        page.get_by_role("link", name=re.compile(r"^Criar Pin$", re.I)).first,
        page.get_by_text(re.compile(r"^Criar Pin$", re.I)).first,
    ]

    clicked_pin = False
    for candidate in pin_candidates:
        if await _visible_click(page, candidate, "opção Criar Pin", timeout=5000):
            clicked_pin = True
            break

    if not clicked_pin:
        # Algumas variações exibem "Pin" em vez de "Criar Pin".
        pin_fallbacks = [
            page.get_by_role("button", name=re.compile(r"^Pin$", re.I)).first,
            page.get_by_role("link", name=re.compile(r"^Pin$", re.I)).first,
            page.get_by_text(re.compile(r"^Pin$", re.I)).first,
        ]

        for candidate in pin_fallbacks:
            if await _visible_click(page, candidate, "opção Pin", timeout=3000):
                clicked_pin = True
                break

    if not clicked_pin:
        await _diagnose_pinterest(
            page,
            "Menu 'Criar' abriu, mas a opção 'Criar Pin'/'Pin' não foi localizada."
        )
        raise RuntimeError(
            "Pinterest: opção 'Criar Pin' não localizada. "
            "Veja o diagnóstico salvo em data/logs."
        )

    # A tela de criação pode ter "Criar Pin" como título ou simplesmente
    # apresentar o input de arquivo. Esperamos qualquer um dos sinais.
    try:
        await page.get_by_text(re.compile(r"^Criar Pin$", re.I)).first.wait_for(
            state="visible", timeout=12000
        )
    except PlaywrightTimeoutError:
        try:
            await page.locator('input[type="file"]').first.wait_for(
                state="attached", timeout=5000
            )
        except PlaywrightTimeoutError:
            await _diagnose_pinterest(
                page,
                "O menu foi acionado, mas a tela de criação não apareceu."
            )
            raise RuntimeError(
                "Pinterest: tela de criação do Pin não foi detectada."
            )

def validate_image_for_pinterest(image_path: Path):
    """
    Valida a imagem local antes de abrir/enviar o Pin.

    Pinterest exige pelo menos 200x300 px para este fluxo.
    Retorna (width, height) quando válida; lança ValueError quando inválida.
    """
    image_path = image_path.resolve()

    if not image_path.exists():
        raise FileNotFoundError(f"Imagem não encontrada: {image_path}")

    try:
        with Image.open(image_path) as img:
            width, height = img.size
    except Exception as exc:
        raise ValueError(
            f"Não foi possível ler as dimensões da imagem: {image_path}"
        ) from exc

    logging.info(
        "Imagem %s: %dx%d px",
        image_path.name,
        width,
        height,
    )

    if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
        raise ValueError(
            f"Imagem muito pequena para o Pinterest: "
            f"{width}x{height}px. Mínimo: "
            f"{MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT}px."
        )

    return width, height


async def upload_exact_image(page, image_path: Path):
    """
    Faz o upload da imagem sem depender de um input[type=file] já presente.

    O Pinterest pode inserir o input somente depois que a área de upload
    é acionada. Por isso:
      1. procura input[type=file] existente;
      2. se não existir, tenta acionar os controles de upload;
      3. usa file chooser quando o controle cria um seletor de arquivos;
      4. depois confirma que o editor avançou.
    """
    image_path = image_path.resolve()

    # 1) Caso o input já esteja no DOM, mesmo oculto.
    inputs = page.locator('input[type="file"]')
    count = await inputs.count()

    if count:
        for i in range(count):
            loc = inputs.nth(i)
            try:
                await loc.set_input_files(str(image_path))
                logging.info("Imagem carregada diretamente pelo input[type=file].")
                return
            except Exception as exc:
                logging.debug("Input de upload #%d recusado: %s", i, exc)

    # 2) Em algumas versões da UI o input só aparece após clicar na área
    # de upload. Procuramos candidatos por texto/aria-label.
    upload_patterns = [
        r"escolher arquivos?",
        r"selecionar arquivos?",
        r"selecionar imagem",
        r"adicionar (imagem|mídia|fotos?)",
        r"adicionar mídia",
        r"carregar",
        r"upload",
        r"escolha um arquivo",
    ]

    candidates = []
    for pattern in upload_patterns:
        candidates.extend([
            page.get_by_role("button", name=re.compile(pattern, re.I)).first,
            page.get_by_role("link", name=re.compile(pattern, re.I)).first,
            page.get_by_text(re.compile(pattern, re.I)).first,
            page.locator(f'[aria-label*="{pattern}" i]').first,
        ])

    for candidate in candidates:
        try:
            if not await candidate.is_visible():
                continue

            # Se o clique abrir o seletor de arquivos, capturamos o file chooser.
            try:
                async with page.expect_file_chooser(timeout=2500) as chooser_info:
                    await candidate.click()
                chooser = await chooser_info.value
                await chooser.set_files(str(image_path))
                logging.info("Imagem carregada pelo file chooser.")
                return
            except PlaywrightTimeoutError:
                # O clique não abriu file chooser; pode ter apenas criado
                # o input dinamicamente. Verificamos novamente.
                pass
            except Exception as exc:
                logging.debug("Candidato de upload falhou: %s", exc)

            inputs = page.locator('input[type="file"]')
            count = await inputs.count()
            if count:
                for i in range(count):
                    try:
                        await inputs.nth(i).set_input_files(str(image_path))
                        logging.info("Imagem carregada após acionar a área de upload.")
                        return
                    except Exception:
                        pass
        except Exception:
            continue

    # 3) Última tentativa: procurar elementos semanticamente associados
    # a upload pelo HTML/atributos, sem depender do texto em português.
    semantic = page.locator(
        '[aria-label*="upload" i], '
        '[aria-label*="image" i], '
        '[aria-label*="media" i], '
        '[data-test-id*="upload" i], '
        '[data-test-id*="image" i]'
    )
    count = await semantic.count()

    for i in range(count):
        candidate = semantic.nth(i)
        try:
            if not await candidate.is_visible():
                continue

            try:
                async with page.expect_file_chooser(timeout=2500) as chooser_info:
                    await candidate.click()
                chooser = await chooser_info.value
                await chooser.set_files(str(image_path))
                logging.info("Imagem carregada por controle semântico de upload.")
                return
            except PlaywrightTimeoutError:
                pass

            inputs = page.locator('input[type="file"]')
            count_inputs = await inputs.count()
            for j in range(count_inputs):
                try:
                    await inputs.nth(j).set_input_files(str(image_path))
                    logging.info("Imagem carregada após controle semântico.")
                    return
                except Exception:
                    pass
        except Exception:
            continue

    await _diagnose_pinterest(
        page,
        "Nenhum input[type=file] ou controle de upload utilizável foi encontrado."
    )
    raise RuntimeError(
        "Pinterest não apresentou um mecanismo de upload utilizável. "
        "O screenshot e o HTML de diagnóstico foram salvos em data/logs."
    )

async def find_title_input(page):
    candidates = [
        page.locator('input[placeholder*="título" i]').first,
        page.locator('input[placeholder*="title" i]').first,
        page.get_by_label("Título", exact=False).first,
        page.locator('input').first,
    ]
    for loc in candidates:
        try:
            await loc.wait_for(state="visible", timeout=2500)
            return loc
        except PlaywrightTimeoutError:
            pass
    raise RuntimeError("Campo Título não encontrado.")

async def find_description_input(page):
    """Localiza o campo de descrição em diferentes versões da UI do Pinterest."""
    candidates = [
        page.get_by_label(re.compile(r"descri", re.I)).first,
        page.locator('[aria-label*="descri" i]').first,
        page.locator('[placeholder*="descri" i]').first,
        page.locator('[data-placeholder*="descri" i]').first,
    ]

    for loc in candidates:
        try:
            await loc.wait_for(state="visible", timeout=3000)
            return loc
        except PlaywrightTimeoutError:
            pass

    textareas = page.locator("textarea")
    count = await textareas.count()
    for i in range(count):
        loc = textareas.nth(i)
        try:
            if await loc.is_visible():
                return loc
        except Exception:
            pass

    editables = page.locator('[contenteditable="true"]')
    count = await editables.count()
    for i in range(count):
        loc = editables.nth(i)
        try:
            if not await loc.is_visible():
                continue
            attrs = " ".join([
                (await loc.get_attribute("aria-label")) or "",
                (await loc.get_attribute("data-placeholder")) or "",
                (await loc.get_attribute("placeholder")) or "",
                (await loc.get_attribute("class")) or "",
            ]).lower()
            if any(x in attrs for x in ("descri", "description", "caption")):
                return loc
        except Exception:
            pass

    # Último recurso: contenteditable visível que não pareça ser o título.
    for i in range(count):
        loc = editables.nth(i)
        try:
            if not await loc.is_visible():
                continue
            attrs = " ".join([
                (await loc.get_attribute("aria-label")) or "",
                (await loc.get_attribute("data-placeholder")) or "",
                (await loc.get_attribute("placeholder")) or "",
            ]).lower()
            if not any(x in attrs for x in ("título", "titulo", "title")):
                return loc
        except Exception:
            pass

    await _diagnose_pinterest(page,
        "Campo Descrição não localizado em label, textarea ou contenteditable.")
    raise RuntimeError(
        "Campo Descrição não encontrado. Consulte o diagnóstico salvo em data/logs."
    )

async def find_link_input(page):
    # Procuramos somente inputs que aparentem ser o campo de destino.
    candidates = [
        page.locator('input[placeholder*="link" i]').first,
        page.locator('input[placeholder*="url" i]').first,
        page.locator('input[type="url"]').first,
    ]
    for loc in candidates:
        try:
            await loc.wait_for(state="visible", timeout=3000)
            return loc
        except PlaywrightTimeoutError:
            pass

    # Fallback: procurar inputs visíveis que tenham aria-label/title relacionado.
    inputs = page.locator("input")
    count = await inputs.count()
    for i in range(count):
        loc = inputs.nth(i)
        try:
            if not await loc.is_visible():
                continue
            attrs = " ".join([
                (await loc.get_attribute("placeholder")) or "",
                (await loc.get_attribute("aria-label")) or "",
                (await loc.get_attribute("name")) or "",
            ]).lower()
            if any(x in attrs for x in ("link", "url", "destino", "website")):
                return loc
        except Exception:
            pass

    raise RuntimeError("Campo Link não encontrado.")

async def _read_field_value(locator):
    """
    Lê corretamente campos nativos e editores contenteditable.
    input_value() só funciona em input/textarea/select; o Pinterest
    pode usar contenteditable para a descrição.
    """
    tag = (await locator.evaluate("(el) => el.tagName")).lower()

    if tag in ("input", "textarea", "select"):
        return (await locator.input_value()).strip()

    # contenteditable / editor rico
    return (await locator.inner_text()).strip()


async def fill_default_tags(page):
    """
    Preenche as tags/interesses padrão, quando o editor do Pinterest
    disponibilizar esse campo.

    Esta etapa é opcional: se o Pinterest não apresentar o campo,
    o Pin continua pelo fluxo normal sem alterar os demais dados.
    """
    if not DEFAULT_PIN_TAGS:
        return

    # Seletores conservadores. Não altera título, descrição ou link.
    candidates = [
        page.get_by_label(re.compile(r"tags?|interesses?", re.I)).first,
        page.locator(
            'input[placeholder*="tag" i], '
            'input[placeholder*="interesse" i], '
            'input[aria-label*="tag" i], '
            'input[aria-label*="interesse" i]'
        ).first,
    ]

    field = None
    for candidate in candidates:
        try:
            if await candidate.is_visible(timeout=1000) and await candidate.is_enabled(timeout=1000):
                field = candidate
                break
        except Exception:
            continue

    # Pinterest pode não expor um campo de tags nesse fluxo. Nesse caso,
    # simplesmente não fazemos nada.
    if field is None:
        logging.info("Tags padrão: campo não disponível nesta tela.")
        return

    for tag in DEFAULT_PIN_TAGS:
        try:
            await field.fill(tag)
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(150)
        except Exception as exc:
            logging.warning(
                "Tags padrão: falha ao adicionar %r: %s",
                tag,
                exc,
            )
            break

    logging.info(
        "Tags padrão processadas: %s",
        ", ".join(DEFAULT_PIN_TAGS),
    )


async def fill_and_validate(page, item):
    title = await find_title_input(page)
    await title.fill(item["title"])

    description = await find_description_input(page)
    await description.fill(item["description"])

    link = await find_link_input(page)
    await link.fill(item["affiliate_url"])

    # A regra de segurança: ler os valores de volta.
    # Não usamos input_value() cegamente porque a descrição pode ser
    # um elemento contenteditable.
    title_value = await _read_field_value(title)
    description_value = await _read_field_value(description)
    link_value = await _read_field_value(link)

    if title_value != item["title"]:
        raise RuntimeError(
            f"TÍTULO DIVERGENTE.\n"
            f"Esperado: {item['title']}\n"
            f"Encontrado: {title_value}"
        )

    if description_value != item["description"]:
        raise RuntimeError(
            f"DESCRIÇÃO DIVERGENTE.\n"
            f"Esperado: {item['description']}\n"
            f"Encontrado: {description_value}"
        )

    if link_value != item["affiliate_url"]:
        raise RuntimeError(
            f"LINK DIVERGENTE.\n"
            f"Esperado: {item['affiliate_url']}\n"
            f"Encontrado: {link_value}"
        )

    logging.info("[%s] Título, descrição e link validados.", item["id"])

    await fill_default_tags(page)

async def wait_for_saved(page):
    await page.get_by_text(
        "As alterações foram armazenadas.", exact=True
    ).wait_for(state="visible", timeout=30000)

async def click_new(page):
    novo = get_text_locator(page, "Criar novo")
    await novo.wait_for(state="visible", timeout=10000)
    await novo.click()

    await page.get_by_text("Criar Pin", exact=True).wait_for(
        state="visible", timeout=15000
    )

async def process_item(page, conn, item):
    """
    Processa UM produto.

    Erros de validação/associação são tratados pelo run() e o item
    é marcado como SKIPPED para impedir loops infinitos.
    """
    image = Path(item["image_path"])

    if not image.exists():
        raise FileNotFoundError(f"Imagem não encontrada: {image}")

    current_hash = sha256_file(image)
    if current_hash != item["image_sha256"]:
        raise RuntimeError(
            "A imagem coletada foi alterada desde a preparação. "
            f"Hash esperado={item['image_sha256']} | hash atual={current_hash}. "
            "Processamento bloqueado para evitar associação errada."
        )

    logging.info("[%s] %s", item["id"], item["title"])
    set_status(conn, item["id"], STATUS_STARTING)

    # Última barreira antes do upload: validar dimensão real do arquivo.
    # Se for menor que 200x300, o item falha e o run() o pula.
    validate_image_for_pinterest(image)

    await click_create_pin(page)
    await upload_exact_image(page, image)
    set_status(conn, item["id"], STATUS_IMAGE_LOADED)

    await fill_and_validate(page, item)
    set_status(conn, item["id"], STATUS_FIELDS_VALIDATED)

    await wait_for_saved(page)
    set_status(conn, item["id"], STATUS_DRAFT_SAVED, saved_at=now())

    await click_new(page)
    set_status(conn, item["id"], STATUS_DONE)

    logging.info("[%s] RASCUNHO CONFIRMADO", item["id"])
    return True

async def run():
    conn = db()
    items = load_collected()
    import_queue(conn, items)

    logging.info("SCRIPT_VERSION: %s", SCRIPT_VERSION)
    logging.info("Arquivo carregado: %s", COLLECTED_JSON)
    logging.info("Produtos encontrados: %d", len(items))

    failures = []

    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_DIR),
            headless=False,
            viewport={"width": 1600, "height": 900},
            locale="pt-BR",
        )

        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://www.pinterest.com/", wait_until="domcontentloaded")

        input(
            "\nFaça login no Pinterest, se necessário. "
            "Quando estiver na página inicial, pressione ENTER aqui...\n"
        )

        while True:
            item = next_item(conn)
            if not item:
                logging.info("FILA CONCLUÍDA.")
                break

            try:
                await process_item(page, conn, item)

            except Exception as exc:
                # IMPORTANTE: erro em um produto NÃO interrompe a fila.
                # O item é marcado como SKIPPED para nunca ser selecionado
                # novamente automaticamente nesta execução.
                error_text = f"{type(exc).__name__}: {exc}"

                logging.exception(
                    "[%s] ERRO — item será pulado e a fila continuará.",
                    item["id"],
                )

                set_status(
                    conn,
                    item["id"],
                    STATUS_SKIPPED,
                    error=error_text,
                )

                if "Imagem muito pequena para o Pinterest" in error_text:
                    failure_stage = "imagem"
                elif "Imagem não encontrada" in error_text:
                    failure_stage = "imagem"
                elif "imagem" in error_text.lower():
                    failure_stage = "imagem"
                else:
                    failure_stage = "processamento"

                failures.append({
                    "id": item["id"],
                    "title": item["title"],
                    "stage": failure_stage,
                    "error": error_text,
                })

                # Tenta recuperar a página para o próximo item.
                try:
                    await page.goto(
                        "https://www.pinterest.com/",
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    await page.wait_for_timeout(1000)
                except Exception as recovery_error:
                    recovery_text = (
                        f"{type(recovery_error).__name__}: "
                        f"{recovery_error}"
                    )
                    logging.error(
                        "Falha ao recuperar a página após item %s: %s",
                        item["id"],
                        recovery_text,
                    )

                    # Se a página não puder ser recuperada, aí sim
                    # interrompemos para evitar uma sequência de associações
                    # potencialmente incorretas.
                    break

        # Relatório final da execução.
        logging.info("=" * 60)
        logging.info("RESUMO FINAL DO PROCESSAMENTO")

        if failures:
            logging.info(
                "Itens com erro/pulados: %d",
                len(failures),
            )

            for failure in failures:
                logging.info(
                    "ERRO | ID=%s | %s | etapa=%s | %s",
                    failure["id"],
                    failure["title"],
                    failure["stage"],
                    failure["error"],
                )
        else:
            logging.info("Nenhum item apresentou erro.")

        logging.info("=" * 60)

        await context.close()

    conn.close()

def status():
    conn = db()
    rows = conn.execute("""
        SELECT status, COUNT(*) total
        FROM pins
        GROUP BY status
        ORDER BY status
    """).fetchall()

    print("\nFila Pinterest")
    print("-" * 35)
    for row in rows:
        print(f"{row['status']:20} {row['total']}")
    conn.close()

if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1].lower() == "status":
        status()
    else:
        asyncio.run(run())
