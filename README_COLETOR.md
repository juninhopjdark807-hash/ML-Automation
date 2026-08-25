# Coletor Mercado Livre

## Objetivo

`mercado_livre_collector.py` percorre progressivamente o Hub de Afiliados, coleta produtos válidos e persiste o resultado imediatamente. Uma interrupção não deve transformar um produto ainda não salvo em produto concluído.

## Execução

Pelo painel principal:

```bat
iniciar_automacao_desktop.bat
```

Ou pelos scripts individuais:

```bat
01_abrir_login_mercado_livre.bat
02_salvar_sessao_mercado_livre.bat
03_executar_coletor_mercado_livre.bat
```

O segundo script deve ser executado enquanto o Chrome aberto pelo primeiro ainda estiver em execução.

## Configurações centralizadas

No início de `mercado_livre_collector.py`:

- `MAX_NEW_PRODUCTS_PER_RUN`: máximo de produtos válidos novos por execução;
- `MAX_PRODUCT_ATTEMPTS_PER_RUN`: máximo de produtos tentados por execução;
- `START_FROM_PRODUCT`: posição inicial lógica, contando apenas URLs únicas;
- `MAX_EMPTY_SCROLLS`: tentativas sem crescimento antes de concluir o catálogo;
- `SCROLL_STEP_PIXELS`: tamanho do scroll progressivo;
- `CATALOG_READY_TIMEOUT_MS`: limite global da detecção por estado;
- `SCROLL_GROWTH_TIMEOUT_MS`: janela de polling por crescimento após scroll;
- `HEADLESS`: navegador visível ou headless;
- `FORCE_RESCAN_COMPLETED_CATALOG`: força nova varredura de um catálogo marcado como concluído.

Os limites de produtos coletados e tentados são independentes da quantidade de Pins. As mesmas opções podem ser passadas pela linha de comando (`python mercado_livre_collector.py --help`) e são usadas pela interface desktop.

Durante a execução, o coletor atualiza `data/runtime/collector_status.json` com etapa, contadores, URL atual, último produto, último erro e motivo do encerramento.

## Estados do Hub

A detecção combina URL, documento, login, loaders, mensagens de erro/vazio, estrutura semântica e links de produto:

```text
HUB_CARREGANDO
SESSAO_EXPIRADA
PAGINA_INCORRETA
CATALOGO_INICIALIZANDO
CATALOGO_DISPONIVEL
CATALOGO_VAZIO
ERRO_CATALOGO
```

A URL do Hub isoladamente não é considerada prova de que o catálogo está pronto.

## Checkpoint

`data/collected/coleta_checkpoint.json` usa a versão 2 e registra:

- `in_progress_url`;
- `completed_urls`;
- `discarded_urls`;
- `retryable_errors` com tentativas e último erro;
- `catalog_seen_urls`;
- `catalog_products_scanned`;
- `start_offset_urls`;
- `last_product_url`;
- `scroll_y`;
- `catalog_complete` e data de conclusão.

A ordem de confirmação é:

```text
in_progress_url
    ↓
coleta e validação
    ↓
coleta_produtos.json salvo atomicamente
    ↓
completed_urls
```

Se o processo parar depois de salvar o produto e antes de atualizar o checkpoint, a retomada reconcilia `completed_urls` pelas URLs existentes no estoque.

Checkpoints antigos com `seen_urls`, `catalog_products_scanned` e `catalog_seen_urls` continuam sendo lidos. Uma URL antiga sem produto persistido volta como retry em vez de desaparecer.

## Persistência

O estoque oficial é:

```text
data/collected/coleta_produtos.json
```

Se existir o arquivo legado `coleta_teste.json`, ele é lido e migrado sem excluir o original. O estoque e o checkpoint são gravados por arquivo temporário e substituição atômica.

Um JSON inválido ou um registro incompatível interrompe a execução antes de qualquer sobrescrita, preservando o arquivo original para diagnóstico.

## Scroll e encerramento

Cada rodada registra:

- produtos presentes no DOM;
- URLs novas no catálogo;
- elegíveis;
- duplicados ou já decididos;
- posição da janela;
- altura do documento;
- containers internos movimentados;
- produtos surgidos após scroll;
- contador de rodadas sem novidades.

O catálogo só é marcado como concluído depois de `MAX_EMPTY_SCROLLS` sem produto novo e sem progresso físico. Uma execução posterior reutiliza o marcador, processa retries pendentes diretamente e evita uma varredura completa desnecessária.

## Diagnóstico

Falhas de estado geram em `data/logs/`:

- screenshot PNG;
- HTML da página;
- JSON com estado, URL, motivo e quantidade detectada;
- log textual da execução.

## Testes

```bat
.venv\Scripts\python.exe -m pytest -q
```

Cobertura automatizada inicial:

- canonicalização e deduplicação de URL;
- `START_FROM_PRODUCT` sem recontar cards;
- recuperação de `in_progress_url`;
- reconciliação após produto persistido;
- proteção de estoque parcialmente inválido;
- gravação atômica;
- classificação dos estados do catálogo;
- progresso por container interno.

O teste real headful/headless depende de uma conta e sessão válidas do usuário e não é executado automaticamente.
