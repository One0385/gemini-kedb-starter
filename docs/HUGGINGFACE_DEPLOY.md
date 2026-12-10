# Hybrid Deployment: Public Hugging Face Space + Private Cloud Run

This repository uses a **Hybrid Hosting** architecture so the exact same Docker container powers both:

1. **Private GCP Cloud Run (`kedb-demo-loki`)** — stays `--no-allow-unauthenticated` (`403` to unauthenticated traffic) for IAM-gated Cloud Platform operations, Artifact Registry cleanup policies, and budget-controlled GCP engineering practice.
2. **Public Hugging Face Space (`sdk: docker`)** — hosts a `$0` flat, zero-credit-card live demo on port `8080` so recruiters and hiring managers can inspect the UI, Swagger docs, and synthetic KEDB engine without IAM login.

Both targets share the same [Dockerfile](../Dockerfile) with UID `1000` (`appuser`), `DATABASE_URL=sqlite:////tmp/kedb.db`, and `RATE_LIMIT_PER_MINUTE=60`.

## Automatic Sync Workflow

The [Sync Hugging Face Space](../.github/workflows/sync-hf-space.yml) workflow runs on every push to `main` (and manually via `workflow_dispatch`):

- Stages only runtime assets (`Dockerfile`, `.dockerignore`, `pyproject.toml`, `uv.lock`, `src/`, `data/`, `docs/assets/`) into a clean workspace without committing `.agents/` or local `.db` files.
- Prepends the Hugging Face Docker Space YAML frontmatter (`sdk: docker`, `app_port: 8080`, `license: mit`) above `README.md` so the GitHub repository stays clean.
- Skips cleanly with exit code `0` if `HF_TOKEN` or `HF_SPACE_REPO` secrets are not yet configured.

## 3-Step Setup

1. **Create a Docker Space** at `https://huggingface.co/new-space`:
   - **Space name:** `gemini-kedb-starter`
   - **License:** `MIT`
   - **Select the Space SDK:** **Docker** -> **Blank**
   - **Visibility:** **Public**

2. **Create a scoped Hugging Face token**:
   - Open `https://huggingface.co/settings/tokens` -> **Create new token** -> **Fine-grained**.
   - Grant **Write access to contents/settings of selected repos** for `<your-hf-username>/gemini-kedb-starter`.

3. **Add GitHub Repository Secrets** in `Settings -> Secrets and variables -> Actions`:
   - `HF_SPACE_REPO` = `<your-hf-username>/gemini-kedb-starter`
   - `HF_TOKEN` = `<your-fine-grained-hf-token>`

Once saved, run **Actions -> Sync Hugging Face Space -> Run workflow** (or push to `main`). Your public demo will build and boot at `https://<your-hf-username>-gemini-kedb-starter.hf.space`.

## Optional: Enable Live Gemini Mode on the Public Demo

By default, omitting `GEMINI_API_KEY` runs the public Space in zero-cost **Offline Demo Mode** (`OfflineBM25TriageEngine` + `OfflineDraftExtractor`, `RATE_LIMIT_PER_MINUTE=60`) with 100% synthetic incident data. If you want live Gemini reasoning and extraction on `/api/triage/search` and `/api/known-errors/extract`, add `GEMINI_API_KEY` (and optionally `GEMINI_EXTRACT_MODEL=gemini-3.5-flash-lite`) inside the Hugging Face Space **Settings -> Variables and secrets**. Never commit API keys to GitHub or Spaces.
