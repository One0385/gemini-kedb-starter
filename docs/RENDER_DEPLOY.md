# Hybrid Deployment: Public Render Free Docker + Private Cloud Run

This repository uses a **Hybrid Hosting** architecture so the exact same Docker container powers both:

1. **Private GCP Cloud Run (`kedb-demo-loki`)** — stays `--no-allow-unauthenticated` (`403` to unauthenticated traffic) for IAM-gated Cloud Platform operations, Artifact Registry cleanup policies, and budget-controlled GCP engineering practice. See [`docs/CLOUD_RUN_DEPLOY.md`](CLOUD_RUN_DEPLOY.md).
2. **Public Render Free Docker (`*.onrender.com`)** — deploys the same [Dockerfile](../Dockerfile) in Render's `singapore` region on the `$0/month` Free plan (`512 MB RAM`, `750` free instance hours/month, automatic HTTPS, and auto-deploy on push to `main`) with **no credit card required upfront**.

Both targets share the same [Dockerfile](../Dockerfile) (`DATABASE_URL=sqlite:////tmp/kedb.db`, `RATE_LIMIT_PER_MINUTE=60`, non-root UID `1000` `appuser`, `${PORT:-8080}` binding) and pass Render's [`/health`](../render.yaml) check automatically.

---

## 1-Click Blueprint Deployment (`render.yaml`)

1. Open the Render Blueprint deploy URL for this repository:
   `https://render.com/deploy?repo=https://github.com/One0385/gemini-kedb-starter`
2. Sign in with **GitHub** (no credit card required to start on the Free tier).
3. Confirm the service details from [`render.yaml`](../render.yaml) (`gemini-kedb-starter`, **Singapore**, **Free** tier) and click **Deploy Blueprint** (or **Apply**).

Once the container finishes building, Render exposes a live `https://gemini-kedb-starter.onrender.com` (or workspace-scoped `*.onrender.com`) URL with `/`, `/docs`, `/health`, and `/assets/architecture-animated.svg` publicly reachable.

---

## Free-Tier Behavior & Notes

- **Spin-Down on Idle:** Render Free web services automatically sleep after **15 minutes** without traffic. The first request after sleep takes roughly **45–60 seconds** for a cold start before responding normally.
- **Ephemeral SQLite Demo Storage:** `/tmp/kedb.db` resets cleanly on cold start and automatically re-seeds the 100% synthetic sample Known Error records on boot.
- **Zero-Cost Offline Demo Mode:** Omitting `GEMINI_API_KEY` runs `OfflineBM25TriageEngine` + `OfflineDraftExtractor` (`RATE_LIMIT_PER_MINUTE=60`) with zero external API billing.
- **Optional Live Gemini Mode:** If you ever want live Gemini reasoning and extraction on `/api/triage/search` and `/api/known-errors/extract`, add `GEMINI_API_KEY` (and optionally `GEMINI_EXTRACT_MODEL=gemini-3.5-flash-lite`) inside the Render Dashboard under **Environment**. Never commit API keys to GitHub.
