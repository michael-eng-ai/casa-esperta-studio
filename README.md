# casa-esperta-studio

> 🇧🇷 Português · [🇺🇸 English](README.en.md)

Estúdio local de vídeos curtos para o TikTok com agentes de IA, feito para **gastar o mínimo**: usa primeiro as camadas grátis dos provedores diretos (Gemini, Groq, Z.ai, Cloudflare), suas próprias fotos e o ffmpeg, e só paga quando não tem alternativa. Ele roda **3 ou 4 canais do mesmo nicho (Casa Esperta)** com **estilos e roteiros diferentes** para testar qual formato o público prefere, e passa **toda chamada de LLM e de geração de vídeo por um único gateway** com orçamento, limites, alertas e relatório de FinOps. O mesmo painel mostra métricas dos vídeos, comissões e ROI.

- **Só provedores diretos, grátis primeiro:** nada de revendedor/agregador (fal.ai, OpenRouter). O roteador tenta a camada grátis, respeita os limites por minuto e por dia, e em caso de 429 troca sozinho para o próximo provedor. As chaves ficam só no `.env` (nunca vão pro git).
- **Canais a US$0:** `maos_macro`, `curiosidade` e `lista_3_achados` rodam sem gastar nada (foto real ou FLUX grátis + movimento de câmera no ffmpeg + voz grátis + LLM grátis).
- **Governança de tokens:** cada chamada é registrada (canal, agente, provedor, modelo, tokens, custo em US$ e R$, vídeo). Limite por dia e por mês, por canal, por agente e global. Ao chegar em 80% há um alerta, e a chamada que passaria do teto é **bloqueada**.
- **Teste A/B justo:** cada tema da fila vira 1 vídeo em **cada** canal. Mesmo assunto, formato diferente.
- **Duas aprovações humanas:** você aprova os quadros (imagens) **antes** de pagar pelo vídeo e aprova o vídeo final. **O estúdio nunca posta no TikTok.** Ele entrega uma pasta pronta com vídeo, legenda e checklist.
- **Modo `--mock`:** roda tudo sem chave nenhuma (LLM falso, vídeo de exemplo e ffmpeg de verdade), pra você testar na hora.

## Como funciona

```mermaid
flowchart TD
  G[Garimpo: fila de temas compartilhada] -->|1 tema = 1 video por canal| L[Lina: roteiro no estilo do canal<br/>rascunho com modelo barato]
  L --> C[Regras automaticas: selo IA, sem depoimento falso,<br/>sem escassez falsa, sem alcool, CTA da fase 1]
  C --> R[Revisor Claude Haiku: OUTRO fabricante]
  R --> LF[Lina: versao final]
  LF --> D{Validador Gemini Decision 1<br/>sim/nao, escolha e nota}
  D -- abaixo do limite --> LF
  D -- ok --> V[Diretor visual: prompts dos quadros 9:16]
  V --> I[Produtor: suas fotos > FLUX gratis > Nano Banana]
  I --> H1{{Voce aprova os quadros}}
  H1 -- rejeita --> I
  H1 -- aprova --> P[Produtor: movimento ffmpeg gratis ou Gemini Omni<br/>voz gratis; ffmpeg: legenda, selo de IA desde 0 s]
  P --> H2{{Voce aprova o video final}}
  H2 -- aprova --> D2{Validador de novo<br/>antes de exportar}
  D2 -- reprova --> L
  D2 -- ok --> OUT[output/ready/canal/video: video.mp4 + caption.txt + checklist.md]
  OUT --> YOU[Voce posta pelo app do TikTok]
  YOU --> N[Nexo: importa CSV do TikTok Studio e do TikTok Shop<br/>compara formatos, decide cortar / manter / escalar]
  subgraph GW[Gateway: toda chamada passa aqui]
    B[rota gratis primeiro, troca no 429, cota gratis do dia<br/>orcamento global / canal / agente, alerta 80%, bloqueio no teto, cache]
  end
  L -.-> GW
  R -.-> GW
  LF -.-> GW
  V -.-> GW
  I -.-> GW
  P -.-> GW
```

### Os agentes (espelham os bots da plataforma)

| Agente local | Bot equivalente | O que faz | Rota (config/providers.yaml) |
|---|---|---|---|
| `garimpo` | Garimpo | Tema de curiosidade ligado a um produto que pode ser vendido depois. Começa pelas 20 ideias do plano | `text_draft` |
| `lina` | Lina Conteúdo | Roteiro: gancho de 0 a 2 s, demonstração, prova e CTA ("segue pra parte 2" na fase 1) | rascunho `text_draft`, final `text_final` |
| `revisor` | Revisor de outra IA | Confere fatos, produto real e regras. Padrão: **Claude Haiku 5.5** (Anthropic, barato). **Nunca do mesmo fabricante** do autor do rascunho (o roteador exclui a família de quem escreveu) | `text_review` |
| `validador` | Jev (mesmas primitivas) | **Não escreve.** Gemini Decision 1 responde perguntas sim/não (`noul`), escolha (`choice`) e nota (`score`) com probabilidade, depois do roteiro e de novo antes da aprovação final. Abaixo do limite (padrão 0,7), o roteiro volta para retrabalho | `decision` |
| `visual` | Lina (visual) | Prompt de cada quadro em 9:16, respeitando as zonas seguras | `text_draft` |
| `produtor` | — | Imagem, vídeo e voz pelas rotas do canal, montagem no ffmpeg | `image`, `video_*`, `tts_free` |
| `nexo` | Nexo Métricas | Importa exportações, compara canais e decide | regras determinísticas |

### Provedores e roteamento (preços conferidos nas páginas oficiais em 29/11/2026)

Cada tarefa tem uma lista de candidatos em `config/providers.yaml`; o catálogo com preços, cotas e links fica em `config/prices.yaml`. **Regra: dentro de cada provedor, o modelo mais novo vem primeiro**; as versões antigas só entram como reserva depois de 429/503 (há um teste que garante isso). As rotas de texto e a da apresentadora seguem **exatamente a ordem escrita** (`keep_order`). As outras usam **grátis/local primeiro**, depois os pagos **do mais barato ao mais caro**. Ele pula quem não tem chave no `.env`, quem recebeu 429 há pouco (espera ~1 min; se o limite for diário, espera até o reset do provedor) e quem já gastou a cota grátis do dia, contada pelo próprio ledger.

| Rota | Ordem | Custo |
|---|---|---|
| `text_draft` (escritor) | **Gemini 4 Hydrogen** (o mais novo com camada grátis) → **Gemini 3.8 Flash** → **Claude Haiku 5.5** (o Claude barato mais novo). Falhou (503, 429, timeout ou resposta vazia) → pula na hora para o próximo. **Não usa mais os Flash-Lite (3.5/3.1/2.5) para escrever** | grátis no Gemini; ~US$0,001 por chamada se cair no Claude |
| `text_final` | igual ao rascunho. Hydrogen e 3.8 Flash raciocinam (recebem no mínimo 4.096 tokens de saída). Em 01/12/2026 os dois davam 503 (alta demanda): o roteador pula na hora e não insiste nesse modelo por 5 min (`cooldown_s_on_503`). Gemini 4 Argon/Neon/Carbon não têm camada grátis e ficam fora | igual |
| `text_review` (revisor) | **sempre de outro fabricante**: escritor Gemini → revisor **Claude Haiku 5.5**; escritor Claude → revisor **Gemini 4 Hydrogen** → **3.8 Flash**. Se nenhum servir, **a revisão é pulada** (fica no ledger como `skipped`, com o motivo) e o validador Decision 1 roda mesmo assim. Nunca revisa com o mesmo fabricante | ~US$0,0003 por roteiro no Claude; grátis no Gemini |
| `decision` (validador) | Gemini Decision 1 (`POST /v1beta/decisions`; 0 tokens de saída) | grátis na camada grátis; pago US$0,10 por 1M tokens de entrada |
| `decision_fallback` | **Claude Haiku 5.5** com as MESMAS perguntas, só se o Decision 1 falhar (timeout, 5xx, 429, auth ou resposta inválida). Resposta só em JSON, mesmos limites. Ledger: `kind=decision_fallback`, `calibrated=0` (as probabilidades do Claude não são calibradas como as do Decision 1) e `independent=0` quando o escritor também foi o Claude. Se os dois falharem, **não conta como aprovado**: o vídeo fica em `needs_fix` | ~US$0,001 por checagem |
| `image` | suas fotos (`assets/stills/`) → FLUX.1 schnell (Cloudflare, ~57/dia grátis) → Nano Banana 2 Lite (US$0,0336) → Nano Banana (US$0,039) | US$0 com fotos/FLUX |
| `video_free` | ken-burns (movimento de câmera no ffmpeg) | US$0 |
| `video_presenter` | Gemini Omni 1.2 Flash 720p (US$0,07/s, com fala nativa) → ken-burns | pago (só a apresentadora) |
| `tts_free` | Gemini 3.8 Flash-Lite TTS (grátis) → Edge TTS (grátis, não oficial) → Kokoro (local, voz pt-BR) → silêncio | US$0 |

- **`GEMINI_TIER`**: a mesma chave do Gemini serve a camada grátis e a paga; quem decide é o projeto no AI Studio (com ou sem faturamento). Se você ativar o faturamento, ponha `GEMINI_TIER=paid` para o FinOps cobrar certo. O escritor continua no Gemini Flash-Lite (agora cobrado, centavos por mês nesse volume).
- **`STUDIO_FREE_ONLY=1`**: nunca chama nada pago. A apresentadora cai no ken-burns com voz grátis.
- **Imagem e vídeo do Gemini não têm camada grátis.** Num projeto sem faturamento o Google responde 429 com "limit: 0 ... Free Tier"; o roteador entende isso, pula o modelo até o reset do dia e segue para o próximo candidato.
- Para trocar ou reordenar provedores, edite só `config/providers.yaml`. `uv run studio check-config` mostra cada rota, quem está disponível e por quê.

### Os 4 canais (`config/channels.yaml`)

| Canal | Formato | Voz | Vídeo | Estimativa por vídeo* | Se as cotas grátis acabarem |
|---|---|---|---|---|---|
| `apresentadora` | Apresentadora de IA falando para a câmera | nativa do Gemini Omni | Omni 720p no corte da apresentadora, ken-burns nos outros | ~US$0,84 (R$4,62) | ~US$1,00 |
| `maos_macro` | Sem rosto: mãos e produto em close, texto grande, ASMR | sem voz | ken-burns | **~US$0,0003** (só a revisão do Claude) | ~US$0,15 |
| `curiosidade` | Narração "por que...?" com b-roll | TTS grátis | ken-burns | **~US$0,0003** | ~US$0,16 |
| `lista_3_achados` | Lista rápida com "3 achados", cortes de 1,5 a 2 s | TTS grátis | ken-burns | **~US$0,0003** | ~US$0,21 |

\*Pre-flight com refação de 50% dos cortes. Com `STUDIO_FREE_ONLY=1` só o Gemini escreve (o Claude é pago) e, como não sobra revisor de outro fabricante grátis, a revisão é pulada e registrada; o custo vira US$0 exato e o Decision 1 continua checando. Os valores supõem fotos suas em `assets/stills/` ou o FLUX grátis da Cloudflare; sem nenhum dos dois, as imagens saem pelo Nano Banana 2 Lite (~US$0,15 a US$0,20 por vídeo). A apresentadora em 360p custaria ~US$0,28. Rode `uv run studio produce --dry-run` para ver os números com as suas chaves. Para usar só 3 canais, ponha `enabled: false` em um deles.

## Início rápido no Mac (5 minutos)

```bash
git clone https://github.com/michael-eng-ai/casa-esperta-studio.git
cd casa-esperta-studio
./install.sh                        # instala uv e ffmpeg-full (Homebrew) se faltarem, roda uv sync e cria o .env

uv run studio --mock demo           # teste completo SEM chaves: gera 4 videos (1 por canal) e o relatorio de FinOps
open output/mock/ready              # os videos prontos, com legenda e checklist
uv run studio --mock dashboard      # painel em http://localhost:8501
```

> **ffmpeg no Mac:** a legenda e o selo de IA usam o filtro `drawtext`, que a fórmula padrão `ffmpeg` do Homebrew não traz mais. O instalador usa o `ffmpeg-full` (keg-only, fica ao lado do seu ffmpeg) e o estúdio o encontra sozinho. Se o `ffmpeg` antigo parar de abrir depois da instalação (o brew atualiza bibliotecas compartilhadas como o x265), rode `brew upgrade ffmpeg`. Para fixar outro binário, defina `STUDIO_FFMPEG` no `.env`.

### Ligando de verdade

1. Abra o `.env` e preencha as chaves grátis: `GEMINI_API_KEY` ([AI Studio](https://aistudio.google.com/apikey)) e `ANTHROPIC_API_KEY` (Claude Haiku 5.5: reserva do escritor e revisor cruzado, centavos) bastam para texto, revisão cruzada e voz. Opcionais: `ZAI_API_KEY` (GLM grátis), `CLOUDFLARE_ACCOUNT_ID` + `CLOUDFLARE_API_TOKEN` (imagens grátis), `GROQ_API_KEY` / `DEEPSEEK_API_KEY` (ficam configuradas para outras rotas, mas não entram na rota de texto).
2. Coloque fotos reais dos produtos em `assets/stills/` (veja o `LEIA-ME.md` lá). Para voz offline: `uv sync --extra kokoro` ou `uv sync --extra freetts`.
3. Os preços mudam: confira os links `source:` em `config/prices.yaml`.
4. Ajuste os orçamentos em `config/channels.yaml`, `config/agents.yaml` e `config/budgets.yaml`.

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

**Um gateway para tudo** (`src/casa_studio/gateway.py`). Os agentes não chamam nenhum provedor direto. Em cada chamada o gateway:

1. **Escolhe o provedor pela rota:** grátis primeiro, troca no 429, respeita a cota grátis do dia. O rascunho usa a rota barata e só a versão final, que vai pra sua aprovação, usa a mais forte. Se o canal passar de 60% do orçamento (`downgrade_at_ratio`), até a versão final passa a usar o barato, e isso fica registrado como `downgraded`.
2. **Consulta o cache.** Um prompt idêntico devolve a resposta salva com custo zero (`cache_hit`). Com Claude, o guia de estilo longo usa o prompt caching da Anthropic.
3. **Estima o custo** antes de chamar: tokens estimados vezes a tabela de preços, ou unidades de imagem, segundos de vídeo e caracteres de voz.
4. **Confere todos os limites aplicáveis:** global (dia e mês), canal (dia e mês) e agente (dia e mês). Em 80% grava um alerta suave. Se a chamada fosse passar do teto, ela é **bloqueada**: nada é cobrado, o bloqueio entra no ledger com `status=blocked` e aquele canal para nessa rodada. Os outros canais seguem com o orçamento deles. Se o limite estourado for global ou de agente, a rodada inteira para.
5. **Registra tudo** no SQLite (`data/studio.db`): timestamp, canal, agente, provedor, modelo, rota, cobrança (`free`, `local` ou `paid`), tokens, unidades, US$, vídeo e status. Chamada grátis entra com **US$0 e os tokens contados**, mais o **custo sombra** (quanto teria custado no preço pago). 429 entra como `rate_limited`. O `finops report` e o painel mostram a economia das camadas grátis e quanto de cada cota grátis você já usou hoje.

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

## Validador (Gemini Decision 1)

**Nunca fica sem validação.** Se o Decision 1 falhar, as mesmas perguntas vão para o Claude Haiku 5.5 (JSON: `noul` → `{"p"}`, `choice` → `{"choice", "probs"}`, `score` → `{"level", "p"}`), com os mesmos limites. O ledger marca `calibrated=0` e, se o escritor também foi o Claude, `independent=0`. Se o fallback também falhar, o roteiro vai para `needs_fix` (falha nunca vira aprovação).

O `validador` não gera texto: manda o roteiro para `POST https://generativelanguage.googleapis.com/v1beta/decisions` (modelo `gemini-decision-1`) com perguntas tipadas, e a resposta vem com probabilidades calibradas. As perguntas ficam em `config/agents.yaml` (`validador.questions`) e você pode editar, criar ou mudar o limite de cada uma:

| Pergunta | Tipo | Quando | Passa se |
|---|---|---|---|
| `claims_true` | sim/não | roteiro e final | ≥ 0,7 |
| `no_fake_testimonial` | sim/não | roteiro e final | ≥ 0,7 |
| `no_fake_scarcity` | sim/não | roteiro e final | ≥ 0,7 |
| `ai_label_present` | sim/não | final | ≥ 0,7 |
| `product_shown` | sim/não | roteiro e final | ≥ 0,7 |
| `hook_in_first_3s` | nota (4 níveis) | roteiro e final | nota normalizada ≥ 0,6 |
| `portuguese_natural` | escolha (natural / formal / traduzido / outro idioma) | roteiro e final | prob. de "natural" ≥ 0,6 |

- **Depois do roteiro:** se alguma checagem ficar abaixo do limite, a Lina refaz uma vez com o motivo (`max_rework: 1`). Se continuar reprovado, o vídeo fica `needs_fix`.
- **Antes da aprovação final:** `studio approve <id> --gate final` roda o validador de novo, com a legenda final e o selo de IA. Reprovou: o vídeo volta para `needs_fix` e nada é exportado. `--force` aprova mesmo assim (fica registrado).
- **FinOps:** cada chamada entra no ledger como `kind=decision`, agente `validador`, com tokens de entrada, 0 de saída, `billing=free` e o custo sombra (US$0,10 por 1M tokens de entrada no pago).

## Cuidados com as camadas grátis

- **Camada grátis do Gemini usa seus prompts para treinar modelos** ("Content used to improve our products"). Não mande dados de clientes nem segredos. Com faturamento ativo isso não acontece.
- O Google não publica os limites grátis por modelo; os números em `prices.yaml` (ex.: Flash-Lite 15 req/min e 500 req/dia, Flash 20 req/dia) foram observados por terceiros e estão marcados como não verificados. O roteador usa o 429 real como fonte da verdade.
- Os limites do Gemini são por **projeto** e o dia vira à meia-noite do Pacífico (5h em Fortaleza).
- **Edge TTS** é um serviço não oficial da Microsoft: pode parar sem aviso (o roteador cai para o Kokoro).
- Os limites grátis do **Decision 1** não estão publicados; `prices.yaml` usa 10 req/min e 250 req/dia (conservador, não verificado).
- **Veo** não está mais disponível no Gemini API (desligado em 22/10/2026); o vídeo do Google agora é o Gemini Omni, só pago.
- Disponibilidade no Brasil não foi confirmada explicitamente para Groq, Z.ai e Cloudflare Workers AI.

## O que é real e o que é simulado no `--mock`

| Parte | `--mock` | Modo real |
|---|---|---|
| LLM (Garimpo, Lina, revisor, visual) | respostas fixas em `mock_llm.py` | LiteLLM com as suas chaves |
| Imagens | quadros de exemplo feitos no ffmpeg | suas fotos, Cloudflare FLUX ou Gemini (Nano Banana) |
| Vídeo | ken-burns no ffmpeg | ken-burns, ou Gemini Omni para a apresentadora |
| Voz | silêncio (o custo é simulado) | Gemini TTS grátis, Edge TTS ou Kokoro |
| Montagem, legenda e selo de IA | **ffmpeg de verdade**, 1080x1920 | igual |
| Ledger, orçamentos, bloqueios e relatório | **reais**, com custo simulado pela tabela (banco separado `data/studio-mock.db`) | reais (`data/studio.db`) |

## Estrutura

```
config/          providers.yaml (rotas), prices.yaml (catalogo, cotas gratis e precos), channels.yaml, agents.yaml, budgets.yaml
assets/stills/   suas fotos de produto (imagem gratis)
src/casa_studio/ gateway.py (governanca), pipeline.py (orquestrador e aprovacoes), media.py (adaptadores de imagem/video/voz),
                 assemble.py (ffmpeg), compliance.py, metrics.py (Nexo), finops.py, web.py (painel), cli.py
examples/        CSVs de exemplo (TikTok Studio pt/en, afiliado, gastos da plataforma)
tests/           pytest com mocks (inclui o fluxo de ponta a ponta com ffmpeg)
ci/              workflow do GitHub Actions (mova para .github/workflows/ para ativar)
```

## Testes

```bash
uv run pytest -q          # 108 testes (inclui o validador Decision 1 e retomada de video interrompido): roteamento (429, cota gratis, revisor de outro fabricante), tetos, alertas, cache,
                          # regras, metricas, FinOps, Gemini/Cloudflare/LiteLLM com rede simulada, canal a US$0 de ponta a ponta
uv run ruff check src tests
```

Docker é opcional (`docker compose up`). O caminho recomendado é o `./install.sh`. No Windows: `powershell -ExecutionPolicy Bypass -File install.ps1`.

Licença MIT.
