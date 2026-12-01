# casa-esperta-studio

> [🇧🇷 Português](README.md) · 🇺🇸 English

A local short-video studio for TikTok, run by AI agents and built to **spend as little as possible**: it uses the free tiers of direct providers (Gemini, Groq, Z.ai, Cloudflare), your own product photos and ffmpeg first, and pays only when there is no free option. It runs **3–4 channels in the same niche ("Casa Esperta": home finds, tricks and curiosities)**, each with its **own style and script format**, to A/B test which format the audience prefers. **Every LLM call and every paid generation call goes through one gateway** with budgets, hard caps, soft alerts and a FinOps report. The same dashboard shows video metrics, affiliate commissions and ROI.

- **Direct providers only, free first:** no resellers or aggregators (fal.ai, OpenRouter). The router tries free tiers first, respects per-minute and per-day limits, and on a 429 falls back to the next provider automatically. Keys live only in `.env` (never committed).
- **$0 channels:** `maos_macro`, `curiosidade` and `lista_3_achados` run at $0 (real photo or free FLUX + ffmpeg camera motion + free TTS + free LLM tiers).
- **Token governance:** every call is logged (channel, agent, provider, model, tokens, USD/BRL cost, video). There are daily and monthly caps per channel, per agent and globally. You get a soft alert at 80%, and any call that would exceed a cap is **blocked**.
- **Fair A/B test:** each queued topic becomes one video in **every** channel. Same topic, different format.
- **Two human gates:** you approve the frames **before** paying for video, then you approve the final cut. **The studio never posts to TikTok.** It writes a ready-to-post folder (video, caption with AI disclosure, checklist).
- **`--mock` mode:** runs end to end with no keys (fake LLM, placeholder generation, real ffmpeg).

## Agents (mirroring the cloud platform bots)

| Local agent | Role | Route |
|---|---|---|
| `garimpo` | Topic planner: curiosity topics tied to a product that can be sold later | `text_draft` |
| `lina` | Scriptwriter: 0–2 s hook, demo, proof, CTA ("follow for part 2" in phase 1) | `text_draft`, final `text_final` |
| `revisor` | Reviewer: **Claude Haiku 5.5** by default, never the same vendor as the draft's author | `text_review` |
| `validador` | Validator: Gemini Decision 1 (Decisions API). Writes nothing; answers yes/no, choice and score checks after the script and again before final approval. Below threshold (0.7) → rework | `decision` |
| `visual` | Frame prompts per shot (9:16, safe zones) | `text_draft` |
| `produtor` | Image, video and voice through the channel's routes, then ffmpeg assembly | `image`, `video_*`, `tts_free` |
| `nexo` | Ingests TikTok Studio and TikTok Shop exports, compares formats, decides kill/keep/scale | deterministic rules |

## Providers and routing (prices checked on official pages, 2026-11-29)

Rule: within each provider the **newest model comes first**; older versions are only fallbacks after 429/503 (enforced by a test). Routes live in `config/providers.yaml`; the catalog (prices, free quotas, source links) is `config/prices.yaml`.

| Route | Order |
|---|---|
| `text_draft` | Gemini 4 Hydrogen (newest with a free tier) → Gemini 3.8 Flash → Claude Haiku 5.5 (newest cheap Claude). 503/429/timeout/empty reply → next one immediately. No Flash-Lite for writing |
| `text_final` | same. A 503 (high demand) skips the model immediately and cools it for 5 min; Gemini 4 Argon/Neon/Carbon have no free tier and are excluded |
| `text_review` | Always a different vendor: Gemini writer → Claude Haiku 5.5; Claude writer → Gemini 4 Hydrogen → 3.8 Flash. If none is available the review is skipped (ledger status `skipped` with the reason) and Decision 1 still runs |
| `decision` | Gemini Decision 1 (free tier; paid $0.10 per 1M input tokens, 0 output tokens) |
| `decision_fallback` | Claude Haiku 5.5 with the SAME questions, only when Decision 1 fails (timeout/5xx/429/auth/parse). JSON-only, same thresholds; ledger `kind=decision_fallback`, `calibrated=0`, `independent=0` if the writer was Claude too. If both fail it is never a pass: the video goes to `needs_fix` |
| `image` | your photos (`assets/stills/`) → Cloudflare FLUX.1 schnell (~57 free/day) → Nano Banana 2 Lite ($0.0336) → Nano Banana ($0.039) |
| `video_free` | ken-burns (ffmpeg camera motion, $0) |
| `video_presenter` | Gemini Omni 1.2 Flash 720p ($0.07/s, native speech) → ken-burns |
| `tts_free` | Gemini 3.8 Flash-Lite TTS (free) → Edge TTS (free, unofficial) → Kokoro (local, pt-BR voices) → silence |

Estimated cost per video (50% retakes): `apresentadora` ~$0.84, the other three channels **~$0.0003** (only the Claude review; exactly $0 with `STUDIO_FREE_ONLY=1`) (paid fallback ~$0.15–0.21 if every free quota is gone). `GEMINI_TIER=paid` tells FinOps your AI Studio project has billing on; `STUDIO_FREE_ONLY=1` never calls anything paid. Gemini image and video have no free tier (a project without billing gets a 429 "limit: 0 ... Free Tier", which the router treats as "skip until the daily reset"). Veo is no longer served by the Gemini API (shut down 2026-10-22); Omni replaces it.

**Caveat:** Gemini's free tier uses your prompts to improve Google's products. Free limits are not published per model; the numbers in `prices.yaml` are observed values marked as unverified, and the router treats real 429s as the source of truth.

## Quickstart (Mac, 5 minutes)

```bash
git clone https://github.com/michael-eng-ai/casa-esperta-studio.git
cd casa-esperta-studio
./install.sh                     # installs uv + ffmpeg-full (Homebrew) if missing, runs uv sync, creates .env
uv run studio --mock demo        # full run without keys: 4 videos (one per channel) + FinOps report
open output/mock/ready
uv run studio --mock dashboard   # http://localhost:8501
```

**ffmpeg on macOS:** captions and the AI label need the `drawtext` filter, which Homebrew's default `ffmpeg` formula no longer ships. The installer uses the keg-only `ffmpeg-full` (installed next to your current ffmpeg) and the studio finds it on its own. If your old `ffmpeg` stops loading afterwards (brew upgrades shared libraries such as x265), run `brew upgrade ffmpeg`. Set `STUDIO_FFMPEG` in `.env` to pin another binary.

To go live, add the free keys to `.env`: `GEMINI_API_KEY` and `GROQ_API_KEY` are enough for text, cross-vendor review and voice. Optional: `ZAI_API_KEY`, Cloudflare (`CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`) for free images, `ANTHROPIC_API_KEY`/`DEEPSEEK_API_KEY` as cheap paid fallbacks. Drop product photos in `assets/stills/`. Then run:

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

1. **Routes the provider:** free first, falls back on 429, respects today's free quota. Cheap route for drafts, stronger route only for the final version you approve. Above 60% of a channel's budget, final calls fall back to the cheap model, logged as `downgraded`.
2. **Checks the cache:** an identical prompt returns the cached reply at $0. Long system prompts use Anthropic prompt caching.
3. **Estimates the cost** before calling.
4. **Checks every applicable limit:** global, channel and agent, each daily and monthly. It writes a soft alert at 80%. If the call would exceed a cap, it is **blocked**: nothing is charged, the block is logged (`status=blocked`) and that channel stops for this run while the other channels keep their own budgets. A global or agent cap stops the whole run.
5. **Records everything** in SQLite, including billing class (`free`/`local`/`paid`). Free calls are logged at $0 with token counts plus a *shadow cost* (what they would have cost on the paid tier); 429s are logged as `rate_limited`. The FinOps report shows savings and today's free-quota usage per provider.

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

The LLM replies (`mock_llm.py`), image generation (ffmpeg placeholders), paid video (replaced by ken-burns) and TTS (silence) are simulated. Assembly, captions, the AI label, the ledger, budgets, blocking and reports are **real**, with costs simulated from the price table in a separate database (`data/studio-mock.db`).

## Tests

```bash
uv run pytest -q
uv run ruff check src tests
```

There are 108 tests (including the Decision 1 validator): routing (429 fallback, free quotas, cross-vendor reviewer), caps, a $0 channel run end to end with real ffmpeg, and Gemini/Cloudflare/LiteLLM with the network mocked. CI lives in `ci/`; move it to `.github/workflows/` to enable it.

MIT License.
