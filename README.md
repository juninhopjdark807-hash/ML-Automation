# Pinterest Automation

Projeto local em desenvolvimento para coletar produtos do Mercado Livre e, posteriormente, criar rascunhos no Pinterest.

## Estado atual

A coleta via navegador do Mercado Livre está validada em teste real com 3 produtos. O teste conseguiu capturar, para 3/3 produtos:

- URL do produto;
- título;
- descrição;
- primeira imagem;
- link de afiliado `https://meli.la/...` gerado pelo Hub de Afiliados.

A autenticação usa uma sessão persistente criada manualmente no Chrome e reutilizada pelo Playwright.

O coletor ainda está limitado a 3 produtos nesta versão de teste. A próxima etapa é transformá-lo em coleta incremental persistente, com deduplicação e meta configurável (inicialmente 50/100+ produtos).

## Pinterest

A automação de criação de rascunhos no Pinterest ainda não está integrada nesta versão. A API do Mercado Livre também não é usada pelo coletor validado.

## Arquivos do teste Playwright

- `01_login_chrome.bat` — abre o Chrome com o perfil dedicado para login manual.
- `02_salvar_sessao.bat` — salva o estado autenticado.
- `03_testar_coleta_ml.bat` — executa a coleta de 3 produtos.
- `test_coleta_ml.py` — coletor validado.
- `salvar_sessao_ml.py` — persistência da sessão.
- `README_TESTE.md` — instruções do teste.

## Execução

1. Execute `preparar_ambiente.bat`.
2. Execute `01_login_chrome.bat` e faça o login manualmente.
3. Execute `02_salvar_sessao.bat`.
4. Execute `03_testar_coleta_ml.bat`.

Os dados do teste são gravados em `data/collected/` e os logs em `data/logs/`.

## Requisitos

- Windows;
- Python 3.11+;
- Google Chrome instalado;
- conexão com a internet;
- não requer privilégios de administrador.
