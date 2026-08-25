# Teste de coleta Mercado Livre — v4

Este teste mantém o fluxo anterior e corrige especificamente a captura do link de afiliado.

## O que mudou

Na página do produto existem vários botões `Compartilhar`. O teste agora:

1. enumera os botões/elementos `button` e `[role="button"]` visíveis;
2. identifica os que contêm `Compartilhar`/`Share`;
3. registra posição e texto de cada candidato no log;
4. seleciona o candidato mais alto na página (menor coordenada Y), que corresponde ao `Compartilhar` do header de Afiliados mostrado no teste;
5. abre o modal `Gerar link / ID de produto`;
6. procura o valor de um campo visível contendo `https://meli.la/...`;
7. salva esse valor como `affiliate_url`.

O script continua limitado a 3 produtos e não acessa a API do Mercado Livre.

## Execução

Use a mesma sessão autenticada da versão anterior:

```bat
01_login_chrome.bat
02_salvar_sessao.bat
03_testar_coleta_ml.bat
```

O resultado fica em `data/collected/coleta_teste.json` e os logs em `data/logs/`.


## v6 — espera do link afiliado

O clique no Compartilhar do header agora aguarda até 20 segundos pelo modal/campo contendo `https://meli.la/`. O teste não avança imediatamente para o próximo produto enquanto o link ainda estiver sendo gerado.
