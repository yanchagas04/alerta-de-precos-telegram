# Alerta de preços no Telegram

Bot de uso pessoal que lê os grupos de promoção dos quais você participa, avisa quando um produto da sua lista aparece e compara o preço com o histórico.

## Comandos

| Comando | O que faz |
|---|---|
| `/adicionar_produto <nome>` | Passa a monitorar o produto |
| `/remover_produto <nome>` | Para de monitorar, mantendo o histórico |
| `/listar_produtos` | Mostra os produtos monitorados |
| `/historico_de_preco <nome>` | Menor, maior e último preço, com datas |
| `/economia` | Total gasto e economizado |
| `/adicionar_grupo <link>` | Passa a ler o grupo (enviar só o link também funciona) |
| `/remover_grupo <número>` | Para de ler o grupo |
| `/listar_grupos` | Mostra os grupos e seus números |

Use nomes específicos: todas as palavras precisam aparecer no post. `iPhone 15` não casa com `iPhone 15 Pro` nem com capinhas, mas aceita qualquer capacidade; `iPhone 15 128GB` só aceita a de 128 GB.

## Como funciona

- **Leitura:** um bot não lê grupos em que você é só membro. Por isso a API conecta também a sua conta (Telethon), que só lê os grupos cadastrados.
- **Extração:** um filtro local escolhe os posts com o nome do produto. Com `GEMINI_API_KEY`, só esses posts vão para o Gemini; sem a chave, ou se ele falhar, a extração é por regex.
- **Repetidas:** mesma oferta (produto, loja e preços) em 24 horas não é gravada nem avisada.
- **Veredito:** compara o menor preço do post com o histórico anterior a ele.
- **Economia:** preço médio visto antes da oferta comprada menos o valor pago.

## Riscos a conhecer

- `TELEGRAM_SESSION` **dá acesso à sua conta do Telegram.** Trate-a como senha. Para revogá-la: Telegram > Configurações > Dispositivos.
- No nível gratuito do Gemini, o Google pode usar os posts enviados para melhorar os produtos dele, e os [termos da API do Telegram](https://core.telegram.org/api/terms) (1.5) proíbem usar dados da plataforma para treinar IA. Para evitar esse risco, deixe `GEMINI_API_KEY` vazia.
- Contas que usam bibliotecas de terceiros podem ser limitadas pelo Telegram. Prefira uma conta antiga e em uso normal.

## Configuração

1. **Bot:** no [@BotFather](https://t.me/BotFather), use `/newbot` e guarde o token. Depois abra a conversa com o bot e envie `/start`; sem isso ele não consegue escrever para você.
2. **API do Telegram:** em [my.telegram.org](https://my.telegram.org), abra *API development tools* e crie um app para obter o `api_id` e o `api_hash`.
3. **Sessão:** no seu computador, com o [uv](https://docs.astral.sh/uv/) instalado:
   ```sh
   uv run python scripts/login.py
   ```
   O script mostra `OWNER_TELEGRAM_ID` e `TELEGRAM_SESSION`. Digite o código de login só no terminal.
4. **Gemini (opcional):** crie uma chave no [Google AI Studio](https://aistudio.google.com/apikey).

## Rodar localmente

Use **outro bot e outra sessão**, nunca os de produção: duas conexões com a mesma sessão fazem o Telegram encerrá-la.

```sh
cp .env.example .env   # preencha os valores
docker compose up --build
```

O compose sobe a API e um Postgres próprio. Sem `PUBLIC_URL`, o bot recebe comandos por polling.

## Produção

O Render não executa o `docker-compose.yaml`: ele constrói o `Dockerfile`.

1. **Supabase:** crie o projeto e copie a URL em *Connect > Session pooler* (porta **5432**). A conexão direta usa IPv6, que o Render não acessa, e a porta 6543 não mantém a trava do leitor. Se a senha tiver caracteres especiais, codifique-os (`@` vira `%40`).
2. **Render:** crie um *Web Service* a partir do repositório, com ambiente *Docker* e plano *Free*. Em *Health Check Path*, use `/health`.
3. **Variáveis:** cadastre as do `.env.example`, sem `PUBLIC_URL`. As tabelas são criadas no primeiro deploy.
4. **Cron:** em um serviço como o [cron-job.org](https://cron-job.org), crie um job a cada 10 minutos:
   - `POST https://SEU-SERVICO.onrender.com/cron/sync`
   - cabeçalho `Authorization: Bearer <CRON_SECRET>`
5. Confira em `/health` se `reader_connected` é `true` e envie o link de um grupo ao bot.

O Render suspende serviços gratuitos após 15 minutos sem tráfego; o cron evita isso e recupera posts perdidos. A cota gratuita é de 750 horas por mês, e este serviço usa até 744, então evite outro serviço gratuito na mesma conta.

## Testes

```sh
docker compose up -d db
uv run pytest
uv run ruff check .
```

Os testes criam um banco separado (`precos_test`).
