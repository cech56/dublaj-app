# DUB LAJ MVP

Shared web + Android product foundation. Web: Next.js. API: FastAPI. Android client will use the same API.

## Run
Backend:
`pip install -r requirements.txt && uvicorn app.main:app --reload`

Web:
(Web sitesi bu depoya taşınmadı.)

API docs: http://localhost:8000/docs
Web: http://localhost:3000

Important: this is an MVP scaffold, not a completed dubbing engine. The processing adapters for speech recognition, speaker diarization, translation, Turkish TTS and FFmpeg mixing must be connected to licensed providers. URL ingestion is intentionally not downloading arbitrary links; add a provider-compliant adapter. Only process content you have permission to dub. Add authentication, durable database/queue, cloud storage, quotas and signed downloads before public launch.


## Wallet API (new)

The API now includes an authenticated minute wallet:
- `GET /api/wallet` returns free and paid minute balances.
- `POST /api/wallet/consume` deducts minutes once per unique dubbing job ID.
- Every new account receives 10 free minutes per calendar month (UTC).
- Free minutes are spent before paid minutes.
- A PostgreSQL ledger records monthly grants and usage; clients cannot grant themselves minutes.
- Requests require a valid Supabase Auth access token in `Authorization: Bearer <token>`.

### Required Render environment variables

- `DATABASE_URL`: PostgreSQL connection string (use the provider's pooled connection string where appropriate).
- `SUPABASE_URL`: Supabase project URL, for example `https://YOUR_PROJECT.supabase.co`.

The wallet endpoints return HTTP 503 until both services are configured. The API verifies Supabase JWTs against the project's JWKS endpoint. Configure an asymmetric signing key in Supabase Auth.

### Not yet enabled

Google Play purchase verification and credit grants are not enabled yet. Do not create client-side minute grants. The next step is to connect Google Play Developer API credentials and verify every purchase token on the server before adding subscription or top-up minutes.


## Web account setup

The web app now has an account page at `/account` with Supabase email/password sign-in and a shared wallet display. Configure these Vercel environment variables:
- `NEXT_PUBLIC_SUPABASE_URL`
- `NEXT_PUBLIC_SUPABASE_ANON_KEY`
- `NEXT_PUBLIC_API_URL` (the Render API URL)

Use the same Supabase project URL for the Render API's `SUPABASE_URL`. The web app and Android app must authenticate against the same Supabase project to share one wallet. The backend also needs a PostgreSQL `DATABASE_URL`.


## Automatic video dubbing pipeline

The web upload flow now sends only the video. The backend is designed to:
1. Extract the original audio with FFmpeg.
2. Detect the spoken language and transcribe speech with faster-whisper.
3. Translate each detected speech segment into Turkish through a LibreTranslate-compatible endpoint.
4. Generate Turkish speech for each translated segment using the Pocket TTS Turkish Hugging Face Space.
5. Place generated segments at the detected speech timestamps, mix with quiet original audio, and export MP4.

The web user does not enter a script or select a voice. The initial automatic pipeline uses one consistent Turkish voice for the whole video; speaker diarization and per-speaker voice matching are not yet implemented.

### Backend deployment requirements

Deploy the backend as a Docker service using `backend/Dockerfile` (Render root directory: `backend`, runtime: Docker). FFmpeg and FFprobe are required. The first job downloads the configured Whisper model; the default is `small` and can be changed with `WHISPER_MODEL=tiny` if memory is limited.

Environment variables:
- `LIBRETRANSLATE_URL`: translation endpoint; default is `https://translate.argosopentech.com/translate`.
- `LIBRETRANSLATE_API_KEY`: optional key if the selected translation endpoint requires it.
- `TTS_SPACE_ID`: optional, defaults to `wite-tech/pocket-tts-turkish`.
- `TTS_DEFAULT_VOICE`: optional, defaults to `female_2`.
- `WHISPER_MODEL`: optional, defaults to `small`.

The translation endpoint and public Hugging Face Space are third-party services and may impose availability or rate limits. The automatic pipeline has been committed but must still be deployed and tested with real videos. Jobs currently use in-process memory state and local disk; this is an MVP and needs a durable queue/storage layer before production.


## Link-first source ingestion (2026 update)

The web studio now accepts a source URL before asking for a local upload.

### URL ingestion
- Direct public video-file URLs: HTTP/HTTPS links whose response is a supported video or octet-stream file.
- Public Dropbox shared links: rewritten to request the downloadable file.
- Public Google Drive file links: attempts the public file download endpoint. Private files and quota/confirmation pages may require a different authorized integration.
- OneDrive / SharePoint share links: attempts the Microsoft Graph-compatible public share resource.
- YouTube: shows the official embedded player for preview, but does not download or extract YouTube audiovisual content. The user must provide a video file they own or are authorized to dub.

The backend validates remote hosts and redirect targets, rejects private/local network addresses, limits redirects, streams downloads to disk, and enforces `MAX_VIDEO_BYTES` (default 2 GB). The URL endpoint is `POST /api/jobs/from-url` with JSON `{"url":"https://..." }`. Uploaded files continue to use `POST /api/jobs/auto`.

### Known limitations before production
- Cloud-share links must be publicly accessible to the server or otherwise have a supported authorized integration. A private Drive/Dropbox/OneDrive file cannot be downloaded from a bare URL without OAuth consent.
- Provider anti-abuse interstitials, large-file confirmation screens, expiring links, and tenant restrictions can prevent automatic retrieval; the UI then offers the file-upload fallback.
- YouTube API policies prohibit downloading, importing, caching, or storing YouTube audiovisual content without prior written approval. Do not add unofficial YouTube downloaders or audio extraction to bypass this.
- URL ingestion is an MVP. Before public launch, add OAuth-based cloud connectors, durable job state/queue, object storage, per-user quotas, signed URLs, malware scanning, rate limits, and retention/deletion controls.
- The current job registry is in process memory and local disk. Render restarts or multiple instances can lose job state/files.
- The automatic dubbing engine still depends on external Whisper model downloads, LibreTranslate-compatible translation, and the public Pocket TTS Space. Verify those services with real videos before promising production reliability.


## Speaker-aware dubbing and preview fixes

- The preview endpoint now loads the job record before checking completion and resolving the output path. This fixes the previous undefined `job` reference that could break in-site playback while the download endpoint worked.
- Speaker diarization is implemented with `pyannote/speaker-diarization-community-1`. It requires a Hugging Face access token in Render as `HF_TOKEN`; the account must accept the model's access conditions first.
- Optional voice mapping: `TTS_SPEAKER_1_VOICE=female_2`, `TTS_SPEAKER_2_VOICE=male_1`. Supported Pocket TTS Turkish voices are `female_1`, `female_2`, `female_3`, `male_1`, `male_2`, and `male_3`.
- `DUB_AUDIO_OFFSET_MS` defaults to `250` to move generated dialogue slightly later and reduce audio-leading-lips perception. Tune after watching the output; different source videos may need different offsets.
- Diarization is not available until `HF_TOKEN` is configured and the Render service successfully rebuilds with `pyannote.audio`. Model download and CPU/RAM use may be substantial. Validate on short clips before longer videos.
