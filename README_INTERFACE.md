# Painel desktop

## Iniciar

Depois de executar `preparar_ambiente.bat`:

```bat
iniciar_automacao_desktop.bat
```

A interface é local, construída em Python com CustomTkinter. Nenhum servidor web é iniciado.

## Visão geral

O dashboard apresenta:

- total de produtos coletados;
- produtos aguardando retry;
- Pins prontos na fila;
- rascunhos confirmados;
- estado e progresso do coletor;
- estado e progresso do Pinterest;
- último checkpoint;
- URL ou produto onde a automação parou.

Os dados vêm diretamente de:

- `coleta_produtos.json`;
- `coleta_checkpoint.json`;
- `pinterest_queue.db`;
- snapshots em `data/runtime/`.

## Coleta Mercado Livre

A própria tela oferece botões para abrir o Chrome de login e salvar a sessão do Mercado Livre. Opções disponíveis:

- novos produtos válidos por execução;
- máximo de tentativas;
- posição inicial lógica;
- scrolls consecutivos sem crescimento;
- distância do scroll;
- modo headless;
- forçar nova varredura.

O botão **Interromper** encerra o processo e seus navegadores filhos. O checkpoint já persistido é mantido e um `in_progress_url` volta como retry na execução seguinte.

## Pinterest

Opções disponíveis:

- quantidade máxima por execução;
- pasta/board;
- tempo para concluir login manual.

A quantidade aceita fica obrigatoriamente entre 1 e 50. O backend repete essa validação, portanto o limite não depende apenas da interface.

Quando a sessão não estiver autenticada, o painel exibirá `WAITING_LOGIN`. Basta realizar o login na janela do Pinterest; não é necessário retornar ao terminal ou pressionar Enter.

## Progresso e logs

Cada processo grava um snapshot atômico contendo:

- estado;
- etapa;
- mensagem;
- contadores;
- item atual;
- último item salvo;
- último erro;
- motivo do encerramento;
- data de atualização.

A aba **Logs** também mostra stdout e stderr em tempo real, com prefixos `ML` e `PIN`.

## Segurança operacional

- Coleta e Pinterest não são iniciados simultaneamente pela interface.
- O limite de 50 do Pinterest é aplicado no backend.
- Um rascunho confirmado não volta a `SKIPPED` se apenas “Criar novo” falhar.
- Não existe automação do botão **Publicar**.
- Sessões, configurações e dados operacionais permanecem fora do Git.
