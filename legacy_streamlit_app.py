import streamlit as st
from pathlib import Path
from src.database import init_db, list_pins, list_logs
from src.mercadolivre_oauth import (
    MercadoLivreOAuthError,
    build_authorization_url,
    complete_authorization,
    get_connection_status,
)
from src.mercadolivre import normalize_mercadolivre_url, parse_mercadolivre_reference
from src.services import process_product, create_draft

st.set_page_config(page_title="Pinterest Automation", layout="wide")
init_db()

st.title("Pinterest Automation")
st.caption("MVP local • Mercado Livre → Rascunho de Pin")


def render_mercadolivre_connection():
    """Render the small OAuth section needed before private API calls."""
    st.subheader("Mercado Livre")
    callback_error = st.query_params.get("error")
    authorization_code = st.query_params.get("code")

    if callback_error:
        st.error(f"A autorização do Mercado Livre não foi concluída: {callback_error}.")
        st.query_params.clear()
    elif authorization_code:
        try:
            with st.spinner("Validando a conexão do Mercado Livre..."):
                profile = complete_authorization(authorization_code)
        except MercadoLivreOAuthError as exc:
            st.error(str(exc))
            st.query_params.clear()
        else:
            st.session_state.ml_connection_message = (
                "success",
                f"Conta conectada: {profile['user_id']}"
                + (f" ({profile['nickname']})" if profile.get("nickname") else ""),
            )
            st.query_params.clear()
            st.rerun()

    message = st.session_state.pop("ml_connection_message", None)
    if message:
        st.success(message[1])

    try:
        authorization_url = build_authorization_url()
    except RuntimeError as exc:
        st.warning(str(exc))
        return

    status = get_connection_status()
    if status:
        details = f"Conectado • usuário {status['user_id'] or 'não identificado'}"
        if status["nickname"]:
            details += f" • {status['nickname']}"
        st.success(details)
    else:
        st.info("Nenhuma conta do Mercado Livre conectada.")

    st.link_button("Conectar Mercado Livre", authorization_url, type="primary")


with st.container(border=True):
    render_mercadolivre_connection()

if "product" not in st.session_state:
    st.session_state.product = None
if "images" not in st.session_state:
    st.session_state.images = []
if "selected" not in st.session_state:
    st.session_state.selected = None

tab1, tab2, tab3 = st.tabs(["Criar rascunho", "Rascunhos", "Logs"])

with tab1:
    with st.form("import"):
        ml_url = st.text_input("URL do anúncio do Mercado Livre")
        affiliate = st.text_input("Link de afiliado")
        submitted = st.form_submit_button("Importar produto")

    if submitted:
        reference = None
        try:
            reference = parse_mercadolivre_reference(ml_url)
            st.caption(f"URL recebida: {normalize_mercadolivre_url(ml_url)}")
            if reference.kind == "catalog_product":
                st.info("Produto de catálogo identificado")
                st.info(f"Catalog Product ID: {reference.catalog_product_id}")
            else:
                st.info("Tipo identificado: Anúncio")
                st.info(f"ITEM_ID identificado: {reference.item_id}")
            with st.spinner("Consultando Mercado Livre..."):
                p, imgs = process_product(ml_url, affiliate, reference=reference)
            if reference.kind == "catalog_product":
                st.info("Anúncio selecionado")
                st.info(f"Item ID: {p.item_id}")
            st.session_state.product = p
            st.session_state.images = imgs
            valid = [i for i in imgs if i.local_path]
            st.session_state.selected = valid[0].local_path if valid else None
            st.success(f"Produto importado: {p.title}")
        except Exception as exc:
            st.error(str(exc))
            if reference and reference.kind == "item":
                st.info(f"ID identificado: {reference.item_id}")

    if st.session_state.product:
        p = st.session_state.product
        st.subheader(p.title)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("ID", p.item_id)
        c2.metric("Preço", f"R$ {p.price:.2f}" if p.price is not None else "N/D")
        c3.metric("Categoria", p.category_id or "N/D")
        c4.metric("Vendedor", str(p.seller_id) if p.seller_id is not None else "N/D")
        st.caption(f"Quantidade de imagens: {len(st.session_state.images)}")

        valid_imgs = [i for i in st.session_state.images if i.local_path]
        if valid_imgs:
            st.write("Selecione a imagem principal do Pin:")
            cols = st.columns(min(4, len(valid_imgs)))
            for idx, img in enumerate(valid_imgs):
                with cols[idx % len(cols)]:
                    st.image(img.local_path, use_container_width=True)
                    if st.button(f"Usar #{idx+1}", key=f"img_{idx}"):
                        st.session_state.selected = img.local_path

            st.divider()
            if st.session_state.selected:
                st.image(st.session_state.selected, width=280)
                if st.button("Gerar rascunho"):
                    pin, content = create_draft(p, st.session_state.selected)
                    st.success("Rascunho salvo com sucesso.")
                    st.session_state.generated_pin = pin
                    st.session_state.generated_content = content

        if "generated_pin" in st.session_state:
            st.divider()
            st.subheader("Prévia")
            pin = st.session_state.generated_pin
            content = st.session_state.generated_content
            col1, col2 = st.columns([1,1])
            with col1:
                st.image(pin.image_path, use_container_width=True)
            with col2:
                st.text_input("Título", value=content["title"])
                st.text_area("Descrição", value=content["description"], height=180)
                st.text_input("Palavras-chave", value=content["keywords"])
                st.text_input("Hashtags", value=content["hashtags"])
                st.text_input("Board sugerido", value=content["board"])
                st.text_input("Link de afiliado", value=pin.affiliate_url)

with tab2:
    rows = list_pins()
    if not rows:
        st.info("Nenhum rascunho criado.")
    for row in rows:
        with st.container(border=True):
            col1, col2 = st.columns([1,2])
            with col1:
                if row["image_path"] and Path(row["image_path"]).exists():
                    st.image(row["image_path"], use_container_width=True)
            with col2:
                st.subheader(row["title"])
                st.caption(f'{row["product_title"]} • {row["item_id"]}')
                st.write(row["description"])
                st.write("**Board:**", row["board"])
                st.write("**Status:**", row["status"])

with tab3:
    for row in list_logs():
        st.write(f'**[{row["level"]}]** {row["operation"]} — {row["message"]}')
        if row["details"]:
            st.caption(row["details"])
