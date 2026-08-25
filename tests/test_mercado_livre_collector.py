import argparse
import json
from dataclasses import asdict

import pytest

import mercado_livre_collector as collector


def product_url(number: int, query: str = "") -> str:
    return f"https://www.mercadolivre.com.br/produto-MLB{number}{query}"


def test_collector_accepts_interface_configuration(monkeypatch):
    for name in (
        "MAX_NEW_PRODUCTS_PER_RUN",
        "MAX_PRODUCT_ATTEMPTS_PER_RUN",
        "START_FROM_PRODUCT",
        "MAX_EMPTY_SCROLLS",
        "SCROLL_STEP_PIXELS",
        "HEADLESS",
        "FORCE_RESCAN_COMPLETED_CATALOG",
    ):
        monkeypatch.setattr(collector, name, getattr(collector, name))
    collector.configure_from_arguments(
        argparse.Namespace(
            max_new_products=12,
            max_attempts=30,
            start_from_product=4,
            max_empty_scrolls=6,
            scroll_step=700,
            headless=True,
            force_rescan=True,
        )
    )
    assert collector.MAX_NEW_PRODUCTS_PER_RUN == 12
    assert collector.MAX_PRODUCT_ATTEMPTS_PER_RUN == 30
    assert collector.START_FROM_PRODUCT == 4
    assert collector.MAX_EMPTY_SCROLLS == 6
    assert collector.SCROLL_STEP_PIXELS == 700
    assert collector.HEADLESS is True
    assert collector.FORCE_RESCAN_COMPLETED_CATALOG is True


def test_canonicalize_and_recognize_product_urls():
    raw = "http://mercadolivre.com.br/produto-MLB123/?tracking=abc#section"
    assert collector.canonicalize_product_url(raw) == (
        "https://www.mercadolivre.com.br/produto-MLB123"
    )
    assert collector.is_product_url(raw)
    assert collector.is_product_url("/p/MLB987")
    assert not collector.is_product_url("https://example.com/produto-MLB123")


def test_unique_urls_deduplicates_tracking_variations():
    assert collector.unique_urls([
        product_url(1, "?a=1"),
        product_url(1, "?a=2"),
        product_url(2),
    ]) == [product_url(1), product_url(2)]


def test_start_offset_counts_each_url_only_once(tmp_path, monkeypatch):
    monkeypatch.setattr(collector, "CHECKPOINT_FILE", tmp_path / "checkpoint.json")
    monkeypatch.setattr(collector, "START_FROM_PRODUCT", 4)
    checkpoint = collector.default_checkpoint()

    first_cards = [product_url(1), product_url(2)]
    eligible, added = collector.apply_start_offset(first_cards, checkpoint)
    assert eligible == []
    assert added == 2

    # Os mesmos cards não podem representar as posições 3 e 4.
    eligible, added = collector.apply_start_offset(first_cards, checkpoint)
    assert eligible == []
    assert added == 0
    assert checkpoint["start_offset_urls"] == first_cards

    with_next_card = first_cards + [product_url(3), product_url(4)]
    eligible, added = collector.apply_start_offset(with_next_card, checkpoint)
    assert added == 1
    assert eligible == [product_url(4)]


def test_session_preflight_rejects_missing_or_invalid_file(tmp_path):
    missing = tmp_path / "missing-session.json"
    with pytest.raises(RuntimeError, match="não encontrada"):
        collector.validate_session_file(missing)

    invalid = tmp_path / "invalid-session.json"
    invalid.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Formato de sessão"):
        collector.validate_session_file(invalid)


def test_session_preflight_accepts_playwright_storage_state(tmp_path):
    session = tmp_path / "session.json"
    session.write_text(
        json.dumps({"cookies": [], "origins": []}),
        encoding="utf-8",
    )
    collector.validate_session_file(session)


def test_interrupted_product_returns_as_retry(tmp_path, monkeypatch):
    checkpoint_file = tmp_path / "checkpoint.json"
    monkeypatch.setattr(collector, "CHECKPOINT_FILE", checkpoint_file)
    checkpoint = collector.default_checkpoint()
    url = product_url(10)

    collector.mark_in_progress(checkpoint, url)
    restored = collector.load_checkpoint(set())

    assert restored["in_progress_url"] is None
    assert url in restored["retryable_errors"]
    assert restored["retryable_errors"][url]["error_code"] == "INTERRUPTED"
    assert url not in restored["completed_urls"]


def test_persisted_product_wins_over_interrupted_checkpoint(tmp_path, monkeypatch):
    checkpoint_file = tmp_path / "checkpoint.json"
    monkeypatch.setattr(collector, "CHECKPOINT_FILE", checkpoint_file)
    checkpoint = collector.default_checkpoint()
    url = product_url(11)
    collector.mark_in_progress(checkpoint, url)

    restored = collector.load_checkpoint({url})

    assert url in restored["completed_urls"]
    assert url not in restored["retryable_errors"]
    assert restored["in_progress_url"] is None


def test_invalid_stock_is_not_overwritten(tmp_path):
    stock = tmp_path / "products.json"
    valid = collector.CollectedProduct(
        index=1,
        source_url=product_url(1),
        affiliate_url="https://meli.la/example",
        title="Produto",
        description="Descrição",
        image_url="https://http2.mlstatic.com/image.jpg",
        image_path="image.jpg",
    )
    original = json.dumps([asdict(valid), 42], ensure_ascii=False)
    stock.write_text(original, encoding="utf-8")

    with pytest.raises(RuntimeError, match="posição 2"):
        collector.load_products(stock)

    assert stock.read_text(encoding="utf-8") == original


def test_save_products_is_atomic_and_load_deduplicates(tmp_path):
    stock = tmp_path / "products.json"
    first = collector.CollectedProduct(
        index=1,
        source_url=product_url(1, "?tracking=one"),
        affiliate_url="https://meli.la/one",
        title="Produto",
        description=None,
        image_url=None,
        image_path="one.jpg",
    )
    duplicate = collector.CollectedProduct(
        index=2,
        source_url=product_url(1, "?tracking=two"),
        affiliate_url="https://meli.la/two",
        title="Produto duplicado",
        description=None,
        image_url=None,
        image_path="two.jpg",
    )
    collector.save_products([first, duplicate], stock)

    loaded = collector.load_products(stock)
    assert len(loaded) == 1
    assert loaded[0].source_url == product_url(1)
    assert not stock.with_suffix(".json.tmp").exists()


@pytest.mark.parametrize(
    ("signals", "expected"),
    [
        (
            collector.CatalogSignals(
                url="https://www.mercadolivre.com.br/login",
                ready_state="complete",
                login_visible=True,
            ),
            collector.CatalogState.SESSAO_EXPIRADA,
        ),
        (
            collector.CatalogSignals(
                url="https://www.mercadolivre.com.br/afiliados/hub",
                ready_state="complete",
                product_count=12,
            ),
            collector.CatalogState.CATALOGO_DISPONIVEL,
        ),
        (
            collector.CatalogSignals(
                url="https://www.mercadolivre.com.br/afiliados/hub",
                ready_state="complete",
                loader_visible=True,
            ),
            collector.CatalogState.CATALOGO_INICIALIZANDO,
        ),
        (
            collector.CatalogSignals(
                url="https://www.mercadolivre.com.br/afiliados/hub",
                ready_state="complete",
                empty_visible=True,
            ),
            collector.CatalogState.CATALOGO_VAZIO,
        ),
        (
            collector.CatalogSignals(
                url="https://www.mercadolivre.com.br/afiliados/hub",
                ready_state="complete",
                error_visible=True,
            ),
            collector.CatalogState.ERRO_CATALOGO,
        ),
        (
            collector.CatalogSignals(
                url="https://www.mercadolivre.com.br/ofertas",
                ready_state="complete",
            ),
            collector.CatalogState.PAGINA_INCORRETA,
        ),
    ],
)
def test_catalog_state_classification(signals, expected):
    assert collector.classify_catalog_state(signals).state == expected


def test_scroll_metrics_include_internal_container_progress():
    metrics = collector.ScrollMetrics(
        before_window_y=100,
        after_window_y=100,
        before_document_height=1000,
        after_document_height=1000,
        internal_containers_moved=1,
    )
    assert metrics.progressed
