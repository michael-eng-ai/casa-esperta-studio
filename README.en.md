# casa-esperta-studio

> [🇧🇷 Português](README.md) · 🇺🇸 English

A local short-video studio for TikTok, run by AI agents. It runs **3–4 channels in the same niche ("Casa Esperta": home finds, tricks and curiosities)**, each with its **own style and script format**, to A/B test which format the audience prefers. **Every LLM call and every paid generation call goes through one gateway** with budgets, hard caps, soft alerts and a FinOps report. The same dashboard shows video metrics, affiliate commissions and ROI.

- **Your keys, your control:** keys live only in `.env` (never committed). LiteLLM covers Anthropic, OpenAI, Gemini and OpenRouter.
- **Token governance:** every call is logged (channel, agent, provider, model, tokens, USD/BRL cost, video). There are daily and monthly caps per channel, per agent and globally. You get a soft alert at 80%, and any call that would exceed a cap is **blocked**.
- **Fair A/B test:** each queued topic becomes one video in **every** channel. Same topic, different format.
- **Two human gates:** you approve the frames **before** paying for video, then you approve the final cut. **The studio never posts to TikTok.** It writes a ready-to-post folder (video, caption with AI disclosure, checklist).
- **`--mock` mode:** runs end to end with no keys (fake LLM, placeholder generation, real ffmpeg).

## Agents (mirroring the cloud platform bots)

| Local agent | Role | Default model |
|---|---|---|
| `garimpo` | Topic planner: curiosity topics tied to a product that can be sold later. Starts from the plan's 20 ideas | `gemini/gemini-flash-latest` |
| `lina` | Scriptwriter: 0–2 s hook, demo, proof, CTA ("follow for part 2" in phase 1) | draft `gemini-flash`, final `anthropic/claude-sonnet-5-5` |
| `revisor` | Reviewer on a **different provider**. The studio refuses to start otherwise | `openai/gpt-6.2-sol` |
| `visual` | Frame prompts per shot (9:16, safe zones) | `gemini-flash` |
| `produtor` | fal.ai image, video and TTS, then ffmpeg assembly | `config/prices.yaml` |
| `nexo` | Ingests TikTok Studio and TikTok Shop exports, compares formats, decides kill/keep/scale | deterministic rules |

## Quickstart (Mac, 5 minutes)

```bash
git clone https://github.com/michael-eng-ai/casa-esperta-studio.git
cd casa-esperta-studio
./install.sh                     # installs uv + ffmpeg (Homebrew) if missing, runs uv sync, creates .env
uv run studio --mock demo        # full run without keys: 4 videos (one per channel) + FinOps report
open output/mock/ready
uv run studio --mock dashboard   # http://localhost:8501
```

To go live, add at least two different LLM providers plus `FAL_KEY` to `.env`. Check the `fal_id`s and prices in `config/prices.yaml` against [fal.ai/models](https://fal.ai/models), then run:

```bash
uv run studio check-config
uv run studio plan --n 1
uv run studio produce --dry-run          # pre-flight cost estimate + remaining budget
uv run studio produce                    # script -> review -> frames (asks before spending)
uv run studio approve v001-apresentadora --gate frames
uv run studio produce                    # video only for approved frames
uv run studio approve v001-apresentadora --gate final
uv run studio ingest export.csv --channel apresentadora            # TikTok Studio metrics
uv run studio ingest orders.csv --channel maos_macro --kind sales  # TikTok Shop affiliate commissions
uv run studio report                     # A/B ranking and per-video decisions
uv run studio finops report
uv run studio finops add-platform --agent "Lina Conteudo" --usd 1.20
```

## Governance & FinOps

`gateway.py` is the single choke point. For each call it does the following:

1. **Routes the model:** cheap model for drafts, strong model only for the final version you approve. Above 60% of a channel's budget, final calls fall back to the cheap model, logged as `downgraded`.
2. **Checks the cache:** an identical prompt returns the cached reply at $0. Long system prompts use Anthropic prompt caching.
3. **Estimates the cost** before calling.
4. **Checks every applicable limit:** global, channel and agent, each daily and monthly. It writes a soft alert at 80%. If the call would exceed a cap, it is **blocked**: nothing is charged, the block is logged (`status=blocked`) and that channel stops for this run while the other channels keep their own budgets. A global or agent cap stops the whole run.
5. **Records the real cost** in SQLite. The cost comes from LiteLLM when it knows the model, otherwise from the editable price table.

A LiteLLM callback also logs any call made outside the gateway as `agent=untracked`.

Spend from the cloud agent platform (Grok Bot and its bots) **cannot be pulled automatically**. Record it manually or import it from CSV, so total spend lives in one place.

## Compliance

The studio enforces these rules in code and in the posting checklist:

- AI label burned in from the first frame; also turn on TikTok's AI-generated content label when posting.
- The real product only. AI is used only for the presenter and the set.
- No fake testimonials, scarcity or sales counts, and no health claims.
- Commercial Music Library tracks only, chosen in the app.
- No alcohol shown on screen.
- No shop CTA in phase 1.

## Multiple TikTok accounts

- **Multiple accounts are allowed**, but not to deceive or to break the rules. Automation that runs many accounts or posts repetitive content counts as spam ([Community Guidelines](https://www.tiktok.com/community-guidelines/en/integrity-authenticity)). That's why each channel has its own format and posting stays manual.
- **One email or phone number per account** ([TikTok Help](https://www.tiktok.com/support/faq_detail?id=7581820709597583928)).
- **Associated accounts can be banned together** after severe violations or ban evasion ([Accounts and Features](https://www.tiktok.com/safety/en/policies-and-engagement/accounts-features)).
- **TikTok Shop affiliate eligibility is per account:** 1,000 followers, age 18+, and CPF plus ID verification. Accounts under 2,000 followers go through a 30-day pilot with up to 10 product videos per day ([Creator Eligibility Policy BR, 2026-07-01](https://seller-br.tiktok.com/university/essay?knowledge_id=1396756526679824)). Policies were checked on 2026-11-29 and change often.

## What `--mock` simulates

The LLM replies (`mock_llm.py`), the image and video generation (ffmpeg placeholders) and the TTS (silence) are simulated. Assembly, captions, the AI label, the ledger, budgets, blocking and reports are **real**, with costs simulated from the price table in a separate database (`data/studio-mock.db`).

## Tests

```bash
uv run pytest -q
uv run ruff check src tests
```

There are 24 tests, including an end-to-end run with real ffmpeg, plus LiteLLM and fal.ai with the network mocked. CI lives in `ci/`; move it to `.github/workflows/` to enable it.

MIT License.
