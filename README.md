# casa-esperta-studio

> 🇧🇷 Português · [🇺🇸 English](README.en.md)

Estúdio local de vídeos curtos para o TikTok com agentes de IA. Ele roda **3 ou 4 canais do mesmo nicho (Casa Esperta)** com **estilos e roteiros diferentes** para testar qual formato o público prefere, e passa **toda chamada de LLM e de geração de vídeo por um único gateway** com orçamento, limites, alertas e relatório de FinOps. O mesmo painel mostra métricas dos vídeos, comissões e ROI.

- **Suas chaves, seu controle:** as chaves ficam só no `.env` (nunca vão pro git). LiteLLM aceita Anthropic, OpenAI, Gemini e OpenRouter.
- **Governança de tokens:** cada chamada é registrada (canal, agente, provedor, modelo, tokens, custo em US$ e R$, vídeo). Limite por dia e por mês, por canal, por agente e global. Ao chegar em 80% há um alerta, e a chamada que passaria do teto é **bloqueada**.
- **Teste A/B justo:** cada tema da fila vira 1 vídeo em **cada** canal. Mesmo assunto, formato diferente.
- **Duas aprovações humanas:** você aprova os quadros (imagens) **antes** de pagar pelo vídeo e aprova o vídeo final. **O estúdio nunca posta no TikTok.** Ele entrega uma pasta pronta com vídeo, legenda e checklist.
- **Modo `--mock`:** roda tudo sem chave nenhuma (LLM falso, vídeo de exemplo e ffmpeg de verdade), pra você testar na hora.

## Como funciona

```mermaid
flowchart TD
  G[Garimpo: fila de temas compartilhada] -->|1 tema = 1 video por canal| L[Lina: roteiro no estilo do canal<br/>rascunho com modelo barato]
  L --> C[Regras automaticas: selo IA, sem depoimento falso,<br/>sem escassez falsa, sem alcool, CTA da fase 1]
  C --> R[Revisor de OUTRO provedor]
  R --> LF[Lina: versao final com modelo forte]
  LF --> V[Diretor visual: prompts dos quadros 9:16]
  V --> I[Produtor: imagens no fal.ai]
  I --> H1{{Voce aprova os quadros}}
  H1 -- rejeita --> I
  H1 -- aprova --> P[Produtor: video + voz no fal.ai<br/>ffmpeg: legenda, texto grande, selo de IA desde 0 s]
  P --> H2{{Voce aprova o video final}}
  H2 -- aprova --> OUT[output/ready/canal/video: video.mp4 + caption.txt + checklist.md]
  OUT --> YOU[Voce posta pelo app do TikTok]
  YOU --> N[Nexo: importa CSV do TikTok Studio e do TikTok Shop<br/>compara formatos, decide cortar / manter / escalar]
  subgraph GW[Gateway: toda chamada paga passa aqui]
    B[orcamento global / canal / agente, dia e mes<br/>alerta 80%, bloqueio no teto, cache, downgrade]
  end
  L -.-> GW
  R -.-> GW
  LF -.-> GW
  V -.-> GW
  I -.-> GW
  P -.-> GW
```

### Os agentes (espelham os bots da plataforma)

| Agente local | Bot equivalente | O que faz | Modelo padrão |
|---|---|---|---|
| `garimpo` | Garimpo | Tema de curiosidade ligado a um produto que pode ser vendido depois. Começa pelas 20 ideias do plano | `gemini/gemini-flash-latest` |
| `lina` | Lina Conteúdo | Roteiro: gancho de 0 a 2 s, demonstração, prova e CTA ("segue pra parte 2" na fase 1) | rascunho `gemini-flash`, final `anthropic/claude-sonnet-5-5` |
| `revisor` | Revisor de outra IA | Confere fatos, produto real e regras. **Tem que ser de outro provedor**, senão o programa não inicia | `openai/gpt-6.2-sol` |
| `visual` | Lina (visual) | Prompt de cada quadro em 9:16, respeitando as zonas seguras | `gemini-flash` |
| `produtor` | — | fal.ai (imagem, vídeo e voz) e montagem no ffmpeg | preços em `config/prices.yaml` |
| `nexo` | Nexo Métricas | Importa exportações, compara canais e decide | regras determinísticas |

Os ids dos modelos são do LiteLLM. Troque pelo `.env` (`DRAFT_MODEL`, `FINAL_MODEL`, `REVIEWER_MODEL`, `LINA_FINAL_MODEL`...) ou em `config/agents.yaml`. Confira os nomes atuais na documentação de cada provedor.

### Os 4 canais (`config/channels.yaml`)

| Canal | Formato | Voz | Vídeo padrão | Estimativa por vídeo* |
|---|---|---|---|---|
| `apresentadora` | Apresentadora de IA falando para a câmera | nativa do modelo | `grok-imagine` | ~US$1,55 |
| `maos_macro` | Sem rosto: mãos e produto em close, texto grande, ASMR | sem voz | `pixverse-v6` | ~US$0,30 |
| `curiosidade` | Narração "por que...?" com b-roll | TTS | `pixverse-v6` | ~US$0,34 |
| `lista_3_achados` | Lista rápida com "3 achados", cortes de 1,5 a 2 s | TTS | `pixverse-v6` | ~US$0,40 |

\*Estimativa do pre-flight com a tabela de preços atual, incluindo refação de 50% dos cortes. Rode `uv run studio produce --dry-run` para ver os números atualizados. Cada canal tem estilo, modelo de roteiro, banco de ganchos, cadência, modelos e orçamento próprios. Para usar só 3 canais, ponha `enabled: false` em um deles.

## Início rápido no Mac (5 minutos)

```bash
git clone https://github.com/michael-eng-ai/casa-esperta-studio.git
cd casa-esperta-studio
./install.sh                        # instala uv e ffmpeg (Homebrew) se faltarem, roda uv sync e cria o .env

uv run studio --mock demo           # teste completo SEM chaves: gera 4 videos (1 por canal) e o relatorio de FinOps
open output/mock/ready              # os videos prontos, com legenda e checklist
uv run studio --mock dashboard      # painel em http://localhost:8501
```

### Ligando de verdade

1. Abra o `.env` e preencha **pelo menos 2 provedores de LLM diferentes** (ex.: `GEMINI_API_KEY` + `ANTHROPIC_API_KEY` + `OPENAI_API_KEY`, ou só `OPENROUTER_API_KEY` com modelos de vendors diferentes) e a `FAL_KEY` (crédito em [fal.ai](https://fal.ai)).
2. Confira em [fal.ai/models](https://fal.ai/models) se os `fal_id` e preços em `config/prices.yaml` ainda batem. Eles mudam com frequência.
3. Ajuste os orçamentos em `config/channels.yaml`, `config/agents.yaml` e `config/budgets.yaml`.

```bash
uv run studio check-config                    # valida configs e revisao cruzada, mostra quais chaves existem
uv run studio plan --n 1                      # 1 tema -> 4 videos (1 por canal)
uv run studio produce --dry-run               # pre-flight: custo estimado por video e saldo de cada orcamento
uv run studio produce                         # roteiro, revisao e quadros (pergunta antes de gastar)
uv run studio pending                         # o que espera sua aprovacao
open output/videos/v001-apresentadora/frames  # olhe os quadros
uv run studio approve v001-apresentadora --gate frames     # ou --reject --note "rosto estranho"
uv run studio produce                         # gera o video so dos quadros aprovados
uv run studio approve v001-apresentadora --gate final      # vai para output/ready/apresentadora/v001-apresentadora
```

Depois de postar e o vídeo rodar alguns dias:

```bash
uv run studio ingest ~/Downloads/tiktok_studio_ana.csv --channel apresentadora
uv run studio followers --channel apresentadora --count 312
uv run studio report                          # Nexo: ranking de formato, vitorias por tema, cortar/manter/escalar
uv run studio ingest ~/Downloads/afiliado.csv --channel maos_macro --kind sales   # fase 2: comissoes
uv run studio finops report                   # gastos, orcamentos, custo por video, plataforma, ROI
uv run studio finops add-platform --agent "Lina Conteudo" --usd 1.20 --note "uso do dia"
uv run studio finops import-platform gastos_plataforma.csv
uv run studio dashboard
```

O painel também permite aprovar e rejeitar quadros e vídeos com um clique.

## Governança e FinOps

**Um gateway para tudo** (`src/casa_studio/gateway.py`). Os agentes não chamam LLM nem fal.ai direto. Em cada chamada o gateway:

1. **Escolhe o modelo pela política de roteamento.** O rascunho usa o modelo barato e só a versão final, que vai pra sua aprovação, usa o forte. Se o canal passar de 60% do orçamento (`downgrade_at_ratio`), até a versão final passa a usar o barato, e isso fica registrado como `downgraded`.
2. **Consulta o cache.** Um prompt idêntico devolve a resposta salva com custo zero (`cache_hit`). Com Claude, o guia de estilo longo usa o prompt caching da Anthropic.
3. **Estima o custo** antes de chamar: tokens estimados vezes a tabela de preços, ou unidades de imagem, segundos de vídeo e caracteres de voz.
4. **Confere todos os limites aplicáveis:** global (dia e mês), canal (dia e mês) e agente (dia e mês). Em 80% grava um alerta suave. Se a chamada fosse passar do teto, ela é **bloqueada**: nada é cobrado, o bloqueio entra no ledger com `status=blocked` e aquele canal para nessa rodada. Os outros canais seguem com o orçamento deles. Se o limite estourado for global ou de agente, a rodada inteira para.
5. **Registra o custo real** no SQLite (`data/studio.db`): timestamp, canal, agente, provedor, modelo, tokens de entrada e saída, unidades, US$, vídeo e status. O custo vem do LiteLLM quando ele conhece o modelo, senão da tabela `config/prices.yaml`.

Também tem um **callback do LiteLLM** que pega qualquer chamada feita fora do gateway e registra como `agent=untracked`, pra nada gastar escondido.

**Pre-flight:** todo `studio produce` mostra antes quanto cada vídeo deve custar e o saldo de cada orçamento. No modo real ele pergunta antes de gastar (`--yes` pula a pergunta).

**Bots da plataforma na nuvem (Grok Bot, Lina, Todd etc.):** não existe API para puxar esse gasto automaticamente. Registre à mão (`finops add-platform`) ou importe um CSV `date,agent,usd,note` (`finops import-platform`; veja `examples/platform_spend_sample.csv`). Assim o gasto total fica num lugar só.

**Vendas e ROI:** importe a exportação de pedidos de afiliado do TikTok Shop (`--kind sales`). O ROI por canal é `(comissão - gasto em R$) / gasto em R$`, com o câmbio de `STUDIO_FX_BRL_PER_USD`.

## Métricas e decisão (Nexo)

As colunas das exportações do TikTok Studio mudam e vêm em português ou inglês. O importador reconhece os dois (`metrics.py`, `ALIASES`) e casa cada linha com o vídeo pelo título, que é a primeira linha do `caption.txt`. As metas iniciais vêm do plano e o Nexo recalibra depois de 2 semanas:

| Métrica | Meta |
|---|---|
| Passou dos 2 s | 70% |
| Assistiu até o fim | 30% |
| Compartilhamentos a cada 1.000 views | 5 |
| Salvamentos a cada 1.000 views | 10 |
| Novos seguidores a cada 1.000 views | 3 (é a meta principal da fase 1) |

- Vídeo com menos de 1.000 views: **aguardar**. Fraco em 2 pontos (gancho, ritmo ou valor): **cortar**. Seguidores e conclusão acima da meta: **escalar** com 3 a 5 variações de gancho ou uma parte 2.
- **Formato vencedor:** só é declarado com cerca de 3.000 views por canal. Além do ranking geral, o relatório conta as **vitórias por tema**, comparando o mesmo assunto entre canais.
- **Marcos de seguidores:** 100, 500, **1.000** (libera o afiliado do TikTok Shop) e 2.000 (fim do programa piloto).

## Regras de conformidade (checadas no código e no checklist)

- **Selo de IA desde o 1º segundo**, gravado no vídeo ("Apresentadora gerada por IA" ou "Conteúdo gerado por IA"). Ative também o rótulo de conteúdo de IA do TikTok ao postar. A [política do TikTok](https://support.tiktok.com/en/using-tiktok/creating-videos/ai-generated-content) exige rótulo em conteúdo realista gerado por IA.
- **Produto real:** a IA faz só a apresentadora e o cenário. O produto mostrado tem que ser o de verdade, com mesmo tamanho, cor e funções.
- **Sem depoimento, unboxing ou "comprei e amei" inventado. Sem escassez nem número de vendas falso. Sem promessa de saúde.** O CDC proíbe publicidade enganosa (art. 37).
- **Música só da Biblioteca de Música Comercial do TikTok**, escolhida no app na hora de postar. O estúdio não coloca música, porque ela é exigida depois para vincular o produto.
- **Nada de álcool em cena:** nos vídeos de bar e drinks, sempre drink sem álcool.
- **Fase 1 sem link:** o CTA é "segue pra parte 2" ou "salva pra lembrar". As frases de carrinho e cupom são bloqueadas até `phase: 2`.

## Várias contas no TikTok: o que as regras dizem

- **Pode ter mais de uma conta.** As [Diretrizes da Comunidade](https://www.tiktok.com/community-guidelines/en/integrity-authenticity) dizem: *"You can have multiple accounts... but not to deceive others or break the rules"*. Na lista de spam estão *"using automation to run many accounts or send repetitive content"* e o conteúdo reaproveitado sem edição criativa. Por isso cada canal tem roteiro e formato próprios, e **a postagem é manual**.
- **Um e-mail ou telefone por conta** ([Ajuda do TikTok](https://www.tiktok.com/support/faq_detail?id=7581820709597583928)). Crie cada canal com e-mail próprio. Dá pra alternar entre as contas no mesmo app.
- **Contas associadas pagam juntas:** se uma conta for banida por fugir de regra, o TikTok pode banir as associadas ([Accounts and Features](https://www.tiktok.com/safety/en/policies-and-engagement/accounts-features)). Nunca crie uma conta pra contornar restrição de outra.
- **Afiliado do TikTok Shop é por conta:** cada conta precisa de **1.000 seguidores**, ter 18 anos ou mais e verificação com CPF e documento ([Creator Eligibility Policy, 01/07/2026](https://seller-br.tiktok.com/university/essay?knowledge_id=1396756526679824)). A política também cita contas "associadas" (mesmo login, por exemplo) que tiveram a permissão revogada. Abaixo de 2.000 seguidores a conta fica num piloto de 30 dias, com até 10 vídeos com produto por dia. Segundo guias de setembro de 2026, um mesmo documento verifica até 5 contas de criador. Confirme isso na tela de verificação.
- As políticas mudam. Confira as páginas acima antes de abrir as contas (consultadas em 29/11/2026).

## O que é real e o que é simulado no `--mock`

| Parte | `--mock` | Modo real |
|---|---|---|
| LLM (Garimpo, Lina, revisor, visual) | respostas fixas em `mock_llm.py` | LiteLLM com as suas chaves |
| Imagens e vídeos | quadros de exemplo e zoom feitos no ffmpeg | fila do fal.ai (`queue.fal.run`) |
| Voz | silêncio (o custo é simulado) | TTS no fal.ai (ElevenLabs) |
| Montagem, legenda e selo de IA | **ffmpeg de verdade**, 1080x1920 | igual |
| Ledger, orçamentos, bloqueios e relatório | **reais**, com custo simulado pela tabela (banco separado `data/studio-mock.db`) | reais (`data/studio.db`) |

## Estrutura

```
config/          channels.yaml (canais A/B), agents.yaml (modelos e roteamento), budgets.yaml, prices.yaml, topics_seed.yaml
src/casa_studio/ gateway.py (governanca), pipeline.py (orquestrador e aprovacoes), media.py (fal.ai e mock),
                 assemble.py (ffmpeg), compliance.py, metrics.py (Nexo), finops.py, web.py (painel), cli.py
examples/        CSVs de exemplo (TikTok Studio pt/en, afiliado, gastos da plataforma)
tests/           pytest com mocks (inclui o fluxo de ponta a ponta com ffmpeg)
ci/              workflow do GitHub Actions (mova para .github/workflows/ para ativar)
```

## Testes

```bash
uv run pytest -q          # 24 testes: config, gateway (tetos, alertas, cache, downgrade), regras, metricas, FinOps,
                          # LiteLLM e fal.ai com rede simulada, fluxo completo com ffmpeg, CLI e painel
uv run ruff check src tests
```

Docker é opcional (`docker compose up`). O caminho recomendado é o `./install.sh`. No Windows: `powershell -ExecutionPolicy Bypass -File install.ps1`.

Licença MIT.
