# Automação Mercado Livre → Pinterest

Pipeline local para coletar produtos do Hub de Afiliados do Mercado Livre e preparar Pins no Pinterest como rascunhos. A publicação final permanece sempre manual.

## Painel desktop

A operação principal é feita pela interface local em Python:

```bat
iniciar_automacao_desktop.bat
```

O painel utiliza tema escuro e permite:

- iniciar e interromper o coletor;
- configurar meta, tentativas, posição inicial, scroll, headless e nova varredura;
- iniciar e interromper o Pinterest;
- configurar de 1 a 50 rascunhos, board e tempo para login;
- acompanhar produtos, retries, fila e rascunhos;
- visualizar etapa atual, progresso, último produto e onde a execução parou;
- acompanhar os logs dos dois processos em tempo real;
- abrir as pastas locais de dados e diagnóstico.

As configurações do painel são preservadas em `data/ui_config.json`. Consulte [`README_INTERFACE.md`](README_INTERFACE.md).

## Componentes

| Arquivo | Responsabilidade |
|---|---|
| `automation_desktop.py` | Ponto de entrada do painel desktop. |
| `desktop/` | Tela principal, componentes visuais, tema e serviços de processo. |
| `runtime_status.py` | Snapshot atômico de progresso consumido pelo painel. |
| `mercado_livre_session.py` | Salva o estado autenticado do Mercado Livre a partir do Chrome aberto por CDP. |
| `mercado_livre_collector.py` | Coleta incremental, scroll progressivo, deduplicação, checkpoint e retomada. |
| `pinterest_draft_creator.py` | Fila SQLite e criação de rascunhos pelo Pinterest web. |
| `legacy_streamlit_app.py` | Interface Streamlit legada, mantida apenas como referência. |

O coletor e o Pinterest continuam desacoplados. A comunicação ocorre pelo estoque `data/collected/coleta_produtos.json`.

## Preparação no Windows

1. Execute `preparar_ambiente.bat`.
2. Execute `01_abrir_login_mercado_livre.bat`.
3. Faça login manualmente e confirme que o Hub está acessível.
4. Sem fechar esse Chrome, execute `02_salvar_sessao_mercado_livre.bat`.
5. Abra `iniciar_automacao_desktop.bat`.

O projeto não solicita nem armazena senhas. Sessões, perfis dos navegadores e dados operacionais são ignorados pelo Git.

## Coletor Mercado Livre

O coletor:

- classifica o estado do Hub antes de coletar;
- diferencia sessão expirada, página incorreta, carregamento, catálogo vazio, disponível e erro;
- descobre URLs de catálogo e anúncios comuns;
- canonicaliza URLs para deduplicação;
- executa scroll progressivo na janela ou no container relevante;
- salva produtos e checkpoint atomicamente;
- retoma um produto interrompido;
- reconhece catálogo concluído;
- publica progresso em `data/runtime/collector_status.json`;
- aceita todas as opções do painel também pela linha de comando.

Consulte [`README_COLETOR.md`](README_COLETOR.md).

## Pinterest

O criador de rascunhos:

- utiliza contexto persistente do navegador;
- espera o login manual sem bloquear por `input()` no terminal;
- aceita um limite configurável de **1 a 50** tentativas por execução;
- rejeita qualquer configuração acima do limite absoluto de 50;
- reutiliza o editor aberto depois de “Criar novo”;
- permite selecionar uma pasta/board pelo nome;
- preserva `DRAFT_SAVED` se “Criar novo” falhar;
- publica progresso em `data/runtime/pinterest_status.json`;
- não possui clique automático em **Publicar**.

Execução manual equivalente:

```bat
.venv\Scripts\python.exe pinterest_draft_creator.py run --max-drafts 50 --board "Minha pasta"
```

Consulta da fila:

```bat
.venv\Scripts\python.exe pinterest_draft_creator.py status
```

## Testes

```bat
.venv\Scripts\python.exe -m pytest -q
```

Os testes reais no Mercado Livre e Pinterest exigem as sessões autenticadas do usuário.

## Dados locais

- Sessão ML: `data/mercado_livre_storage.json`
- Estoque: `data/collected/coleta_produtos.json`
- Checkpoint: `data/collected/coleta_checkpoint.json`
- Imagens: `data/collected/`
- Progresso em tempo real: `data/runtime/`
- Configuração da interface: `data/ui_config.json`
- Logs e diagnósticos: `data/logs/`
- Fila Pinterest: `data/pinterest_queue.db`
